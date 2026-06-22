"""LangGraph orchestration for one LOH execution/evaluation cycle."""

from __future__ import annotations

import asyncio
import os
import subprocess
from pathlib import Path
from typing import Any, Literal, TypedDict

from langgraph.graph import END, StateGraph
from langgraph.graph.state import CompiledStateGraph
from langgraph.runtime import Runtime

from .evaluator import EvaluationResult, StrictEvaluator
from .redaction import compact_line
from .runner import SecurityAbort, SubprocessRunner
from .state import ProjectState

DEFAULT_MAX_ITERATIONS = 3
DEFAULT_REPORT_CANDIDATES = (
    "report.xml",
    "junit.xml",
    "report.json",
    ".loh/report.xml",
    ".loh/report.json",
)
_RUNNER_TIMEOUT_EXIT_CODE = 124
_RUNNER_ERROR_EXIT_CODE = 1


class LOHGraphContext(TypedDict, total=False):
    """Run-scoped values that are intentionally kept out of ProjectState."""

    prompt: str
    report_path: str | os.PathLike[str]
    min_coverage: float
    max_iterations: int


RouteName = Literal["fix", "__end__"]


def build_loh_graph() -> CompiledStateGraph:
    """Build and compile the LOH execution graph."""

    graph = StateGraph(ProjectState, context_schema=LOHGraphContext)
    graph.add_node("plan_node", plan_node)
    graph.add_node("execute_node", execute_node)
    graph.add_node("evaluate_node", evaluate_node)
    graph.add_node("fix_node", fix_node)

    graph.set_entry_point("plan_node")
    graph.add_edge("plan_node", "execute_node")
    graph.add_edge("execute_node", "evaluate_node")
    graph.add_conditional_edges(
        "evaluate_node",
        route_after_evaluate,
        {"fix": "fix_node", END: END},
    )
    graph.add_edge("fix_node", "execute_node")
    return graph.compile()


async def run_loh_cycle(
    project_root: str | os.PathLike[str],
    ticket_id: str,
    prompt: str,
    *,
    report_path: str | os.PathLike[str] | None = None,
    min_coverage: float = 0.0,
    max_iterations: int = DEFAULT_MAX_ITERATIONS,
) -> ProjectState:
    """Run one LOH graph cycle and return the validated final state."""

    if not isinstance(prompt, str) or not prompt.strip():
        raise ValueError("prompt must be a non-empty string")

    initial_state = ProjectState(
        project_root=str(project_root),
        active_ticket_id=ticket_id,
        status_flag="planning",
    )
    context: LOHGraphContext = {
        "prompt": prompt,
        "min_coverage": min_coverage,
        "max_iterations": max_iterations,
    }
    if report_path is not None:
        context["report_path"] = report_path

    final_state = await build_loh_graph().ainvoke(initial_state, context=context)
    return ProjectState.model_validate(final_state)


def plan_node(
    state: ProjectState, runtime: Runtime[LOHGraphContext]
) -> dict[str, Any]:
    """Mark the graph as ready to execute the current ticket."""

    try:
        _require_prompt(runtime)
        return _state_update(
            state,
            status_flag="planning",
            metadata={
                "loh_phase": "planning",
                "max_iterations": str(_max_iterations(runtime)),
            },
        )
    except ValueError:
        raise
    except Exception as exc:
        return _node_error_update(state, "planning", exc)


async def execute_node(
    state: ProjectState, runtime: Runtime[LOHGraphContext]
) -> dict[str, Any]:
    """Run Codex headlessly and persist compact run metadata."""

    prompt = _require_prompt(runtime)
    runner = SubprocessRunner(state.project_root)

    try:
        result = await runner.run_codex_exec(prompt, ticket_id=state.active_ticket_id)
    except asyncio.CancelledError:
        raise
    except subprocess.TimeoutExpired as exc:
        return _state_update(
            state,
            status_flag="coding",
            last_run_exit_code=_RUNNER_TIMEOUT_EXIT_CODE,
            metadata={
                "loh_phase": "coding",
                "error_type": "TimeoutExpired",
                "error_summary": compact_line(str(exc)),
            },
        )
    except SecurityAbort as exc:
        return _state_update(
            state,
            status_flag="coding",
            last_run_exit_code=_RUNNER_ERROR_EXIT_CODE,
            metadata={
                "loh_phase": "coding",
                "error_type": "SecurityAbort",
                "error_summary": compact_line(str(exc)),
            },
        )
    except Exception as exc:
        return _state_update(
            state,
            status_flag="coding",
            last_run_exit_code=_RUNNER_ERROR_EXIT_CODE,
            metadata={
                "loh_phase": "coding",
                "error_type": exc.__class__.__name__,
                "error_summary": compact_line(str(exc) or repr(exc)),
            },
        )

    return state.with_run_result(
        exit_code=result.exit_code,
        artifact_log_path=str(result.artifact_log_path),
        metadata_summary={
            **result.metadata_summary,
            "loh_phase": "coding",
            "run_duration_seconds": f"{result.duration_seconds:.2f}",
            "run_cancelled": str(result.cancelled).lower(),
        },
        status_flag="coding",
    ).model_dump()


def evaluate_node(
    state: ProjectState, runtime: Runtime[LOHGraphContext]
) -> dict[str, Any]:
    """Evaluate the latest terminal run and parsed test report."""

    try:
        evaluator = StrictEvaluator(min_coverage=_min_coverage(runtime))
        report_path = _resolve_report_path(state.project_root, runtime)
        result = evaluator.evaluate(
            report_path,
            terminal_exit_code=state.last_run_exit_code,
            project_root=state.project_root,
        )
        exhausted = not result.passed and _execute_attempts_exhausted(state, runtime)
        status_flag = (
            "complete" if result.passed else "failed" if exhausted else state.status_flag
        )

        return _state_update(
            state,
            status_flag=status_flag,
            evaluation_passed=result.passed,
            metadata=_evaluation_metadata(result, exhausted=exhausted),
        )
    except SecurityAbort:
        raise
    except Exception as exc:
        return _node_error_update(state, "evaluating", exc)


def fix_node(
    state: ProjectState, runtime: Runtime[LOHGraphContext]
) -> dict[str, Any]:
    """Prepare a retry attempt after a failed strict evaluation."""

    try:
        next_iteration = state.iteration_counter + 1
        return _state_update(
            state,
            status_flag="fixing",
            iteration_counter=next_iteration,
            metadata={
                "loh_phase": "fixing",
                "retry_iteration": str(next_iteration),
                "max_iterations": str(_max_iterations(runtime)),
            },
        )
    except Exception as exc:
        return _node_error_update(state, "fixing", exc)


def route_after_evaluate(
    state: ProjectState, runtime: Runtime[LOHGraphContext]
) -> RouteName:
    """Route to END on success or exhausted retries; otherwise request a fix."""

    if state.evaluation_passed is True:
        return END
    if _execute_attempts_exhausted(state, runtime):
        return END
    return "fix"


def _require_prompt(runtime: Runtime[LOHGraphContext]) -> str:
    prompt = runtime.context.get("prompt")
    if not isinstance(prompt, str) or not prompt.strip():
        raise ValueError("graph context requires a non-empty prompt")
    return prompt


def _max_iterations(runtime: Runtime[LOHGraphContext]) -> int:
    raw_value = runtime.context.get("max_iterations", DEFAULT_MAX_ITERATIONS)
    try:
        max_iterations = int(raw_value)
    except (TypeError, ValueError) as exc:
        raise ValueError("max_iterations must be an integer") from exc
    if max_iterations < 0:
        raise ValueError("max_iterations must be >= 0")
    return max_iterations


def _max_execute_attempts(runtime: Runtime[LOHGraphContext]) -> int:
    return max(1, _max_iterations(runtime))


def _execute_attempts_exhausted(
    state: ProjectState, runtime: Runtime[LOHGraphContext]
) -> bool:
    return state.iteration_counter + 1 >= _max_execute_attempts(runtime)


def _min_coverage(runtime: Runtime[LOHGraphContext]) -> float:
    raw_value = runtime.context.get("min_coverage", 0.0)
    try:
        return float(raw_value)
    except (TypeError, ValueError) as exc:
        raise ValueError("min_coverage must be a float") from exc


def _resolve_report_path(
    project_root: str, runtime: Runtime[LOHGraphContext]
) -> Path | None:
    configured = runtime.context.get("report_path")
    root = Path(project_root).expanduser().resolve()

    if configured is not None:
        path = Path(configured).expanduser()
        if not path.is_absolute():
            path = root / path
        return _ensure_path_inside_root(path.resolve(), root)

    for candidate in DEFAULT_REPORT_CANDIDATES:
        path = (root / candidate).resolve()
        if path.exists():
            return _ensure_path_inside_root(path, root)
    return root / DEFAULT_REPORT_CANDIDATES[0]


def _ensure_path_inside_root(path: Path, root: Path) -> Path:
    try:
        path.relative_to(root)
    except ValueError as exc:
        raise SecurityAbort(f"test report path '{path}' escapes project_root") from exc
    return path


def _evaluation_metadata(
    result: EvaluationResult, *, exhausted: bool
) -> dict[str, str]:
    violation_summary = "; ".join(result.violations)
    metadata = {
        "loh_phase": "complete" if result.passed else "evaluating",
        "evaluation_passed": str(result.passed).lower(),
        "evaluation_total": str(result.total),
        "evaluation_passed_count": str(result.passed_count),
        "evaluation_failed_count": str(result.failed_count),
        "evaluation_error_count": str(result.error_count),
        "evaluation_exhausted": str(exhausted).lower(),
        "evaluation_violations": compact_line(violation_summary),
    }
    if result.coverage is not None:
        metadata["evaluation_coverage"] = f"{result.coverage:.2f}"
    if result.report_path is not None:
        metadata["evaluation_report_path"] = str(result.report_path)
    return metadata


def _state_update(
    state: ProjectState,
    *,
    status_flag: str | None = None,
    iteration_counter: int | None = None,
    last_run_exit_code: int | None = None,
    artifact_log_path: str | None = None,
    evaluation_passed: bool | None = None,
    metadata: dict[str, str] | None = None,
) -> dict[str, Any]:
    data = state.model_dump()
    if status_flag is not None:
        data["status_flag"] = status_flag
    if iteration_counter is not None:
        data["iteration_counter"] = iteration_counter
    if last_run_exit_code is not None:
        data["last_run_exit_code"] = last_run_exit_code
    if artifact_log_path is not None:
        data["artifact_log_path"] = artifact_log_path
    if evaluation_passed is not None:
        data["evaluation_passed"] = evaluation_passed
    if metadata:
        data["metadata_summary"] = {**state.metadata_summary, **metadata}
    return ProjectState.model_validate(data).model_dump()


def _node_error_update(
    state: ProjectState, phase: str, exc: Exception
) -> dict[str, Any]:
    return _state_update(
        state,
        status_flag="failed",
        metadata={
            "loh_phase": phase,
            "error_type": exc.__class__.__name__,
            "error_summary": compact_line(str(exc) or repr(exc)),
        },
    )
