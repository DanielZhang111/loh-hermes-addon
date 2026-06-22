"""Tests for LangGraph orchestration nodes and routing helpers."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
from langgraph.graph import END
from langgraph.graph.state import CompiledStateGraph

from loh_hermes_addon import graph as graph_module
from loh_hermes_addon.evaluator import EvaluationResult
from loh_hermes_addon.graph import (
    _evaluation_metadata,
    _resolve_report_path,
    _state_update,
    build_loh_graph,
    evaluate_node,
    fix_node,
    plan_node,
    route_after_evaluate,
)
from loh_hermes_addon.runner import SecurityAbort
from loh_hermes_addon.state import ProjectState


@dataclass
class DummyRuntime:
    """Small runtime stub that provides graph context."""

    context: dict[str, Any]


def _state(project_root: Path, **overrides: Any) -> ProjectState:
    """Create a ProjectState with test defaults."""

    data: dict[str, Any] = {
        "project_root": str(project_root),
        "active_ticket_id": "TICKET-123",
        "status_flag": "coding",
    }
    data.update(overrides)
    return ProjectState(**data)


def _runtime(**context: Any) -> DummyRuntime:
    """Create a runtime stub with a default prompt."""

    data = {"prompt": "fix the ticket"}
    data.update(context)
    return DummyRuntime(data)


def test_build_loh_graph_returns_compiled_graph() -> None:
    """build_loh_graph returns a compiled LangGraph graph."""

    compiled = build_loh_graph()

    assert isinstance(compiled, CompiledStateGraph)


def test_plan_node_sets_status_flag_to_planning(tmp_project_root: Path) -> None:
    """plan_node marks the state as planning."""

    update = plan_node(_state(tmp_project_root), _runtime())
    state = ProjectState.model_validate(update)

    assert state.status_flag == "planning"
    assert state.metadata_summary["loh_phase"] == "planning"


def test_plan_node_stores_max_iterations_in_metadata(tmp_project_root: Path) -> None:
    """plan_node records the configured max_iterations."""

    update = plan_node(_state(tmp_project_root), _runtime(max_iterations=5))
    state = ProjectState.model_validate(update)

    assert state.metadata_summary["max_iterations"] == "5"


def test_plan_node_raises_on_missing_prompt(tmp_project_root: Path) -> None:
    """plan_node rejects missing prompt context."""

    with pytest.raises(ValueError, match="prompt"):
        plan_node(_state(tmp_project_root), DummyRuntime({}))


def test_evaluate_node_with_no_report_sets_evaluation_passed_false(
    tmp_project_root: Path,
) -> None:
    """evaluate_node sets structured evaluation_passed=False when report is absent."""

    update = evaluate_node(_state(tmp_project_root, last_run_exit_code=0), _runtime())
    state = ProjectState.model_validate(update)

    assert state.evaluation_passed is False
    assert state.metadata_summary["evaluation_passed"] == "false"


def test_evaluate_node_with_passing_report_sets_evaluation_passed_true(
    tmp_project_root: Path, sample_junit_xml_pass: str
) -> None:
    """evaluate_node sets structured evaluation_passed=True on passing reports."""

    report = tmp_project_root / "report.xml"
    report.write_text(sample_junit_xml_pass, encoding="utf-8")

    update = evaluate_node(_state(tmp_project_root, last_run_exit_code=0), _runtime())
    state = ProjectState.model_validate(update)

    assert state.evaluation_passed is True


def test_evaluate_node_sets_status_complete_on_pass(
    tmp_project_root: Path, sample_junit_xml_pass: str
) -> None:
    """Passing strict evaluation completes the graph state."""

    (tmp_project_root / "report.xml").write_text(sample_junit_xml_pass, encoding="utf-8")

    update = evaluate_node(_state(tmp_project_root, last_run_exit_code=0), _runtime())
    state = ProjectState.model_validate(update)

    assert state.status_flag == "complete"


def test_evaluate_node_sets_status_failed_when_iterations_exhausted(
    tmp_project_root: Path, sample_junit_xml_fail: str
) -> None:
    """Failed evaluation becomes terminal when the execute-attempt budget is spent."""

    (tmp_project_root / "report.xml").write_text(sample_junit_xml_fail, encoding="utf-8")

    update = evaluate_node(
        _state(tmp_project_root, last_run_exit_code=0),
        _runtime(max_iterations=1),
    )
    state = ProjectState.model_validate(update)

    assert state.status_flag == "failed"
    assert state.metadata_summary["evaluation_exhausted"] == "true"


def test_fix_node_increments_iteration_counter(tmp_project_root: Path) -> None:
    """fix_node increments the retry counter."""

    update = fix_node(_state(tmp_project_root, iteration_counter=2), _runtime())
    state = ProjectState.model_validate(update)

    assert state.iteration_counter == 3


def test_fix_node_sets_status_flag_to_fixing(tmp_project_root: Path) -> None:
    """fix_node marks the state as fixing."""

    update = fix_node(_state(tmp_project_root), _runtime())
    state = ProjectState.model_validate(update)

    assert state.status_flag == "fixing"
    assert state.metadata_summary["loh_phase"] == "fixing"


def test_route_after_evaluate_routes_to_end_on_structured_pass(
    tmp_project_root: Path,
) -> None:
    """Routing uses ProjectState.evaluation_passed instead of metadata strings."""

    state = _state(
        tmp_project_root,
        evaluation_passed=True,
        metadata_summary={"evaluation_passed": "false"},
    )

    assert route_after_evaluate(state, _runtime(max_iterations=3)) == END


def test_route_after_evaluate_routes_to_fix_on_fail(tmp_project_root: Path) -> None:
    """A failed evaluation routes to fix while attempts remain."""

    state = _state(tmp_project_root, evaluation_passed=False, iteration_counter=0)

    assert route_after_evaluate(state, _runtime(max_iterations=3)) == "fix"


def test_route_after_evaluate_routes_to_end_when_iterations_exhausted(
    tmp_project_root: Path,
) -> None:
    """A failed evaluation routes to END after the final allowed execute attempt."""

    state = _state(tmp_project_root, evaluation_passed=False, iteration_counter=2)

    assert route_after_evaluate(state, _runtime(max_iterations=3)) == END


def test_max_iterations_zero_means_only_initial_execute_attempt(
    tmp_project_root: Path,
) -> None:
    """max_iterations=0 still permits the initial execute but no fix route."""

    state = _state(tmp_project_root, evaluation_passed=False, iteration_counter=0)

    assert route_after_evaluate(state, _runtime(max_iterations=0)) == END


def test_max_iterations_one_means_one_total_execute_attempt(
    tmp_project_root: Path,
) -> None:
    """max_iterations=1 ends after the first failed execute attempt."""

    state = _state(tmp_project_root, evaluation_passed=False, iteration_counter=0)

    assert route_after_evaluate(state, _runtime(max_iterations=1)) == END


def test_max_iterations_three_caps_total_execute_attempts_at_three(
    tmp_project_root: Path,
) -> None:
    """max_iterations counts total execute attempts, not retry attempts."""

    after_second_attempt = _state(
        tmp_project_root, evaluation_passed=False, iteration_counter=1
    )
    after_third_attempt = _state(
        tmp_project_root, evaluation_passed=False, iteration_counter=2
    )

    assert route_after_evaluate(after_second_attempt, _runtime(max_iterations=3)) == "fix"
    assert route_after_evaluate(after_third_attempt, _runtime(max_iterations=3)) == END


def test_node_error_handling_sets_failed_status(
    tmp_project_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Unexpected node exceptions are converted into failed state metadata."""

    class FailingEvaluator:
        def __init__(self, min_coverage: float) -> None:
            self.min_coverage = min_coverage

        def evaluate(self, *args: Any, **kwargs: Any) -> EvaluationResult:
            raise RuntimeError("evaluator exploded")

    monkeypatch.setattr(graph_module, "StrictEvaluator", FailingEvaluator)

    update = evaluate_node(_state(tmp_project_root, last_run_exit_code=0), _runtime())
    state = ProjectState.model_validate(update)

    assert state.status_flag == "failed"
    assert state.metadata_summary["error_type"] == "RuntimeError"
    assert "evaluator exploded" in state.metadata_summary["error_summary"]


def test_resolve_report_path_with_configured_path(tmp_project_root: Path) -> None:
    """Configured report paths resolve relative to project_root."""

    path = _resolve_report_path(
        str(tmp_project_root),
        _runtime(report_path="custom/report.xml"),
    )

    assert path == tmp_project_root.resolve() / "custom" / "report.xml"


def test_resolve_report_path_with_default_candidates(tmp_project_root: Path) -> None:
    """Default report candidates are selected in configured order."""

    report = tmp_project_root / ".loh" / "report.json"
    report.parent.mkdir()
    report.write_text("{}", encoding="utf-8")

    path = _resolve_report_path(str(tmp_project_root), _runtime())

    assert path == report.resolve()


def test_resolve_report_path_rejects_path_outside_project_root(
    tmp_project_root: Path,
) -> None:
    """Report paths outside project_root raise SecurityAbort."""

    with pytest.raises(SecurityAbort):
        _resolve_report_path(
            str(tmp_project_root),
            _runtime(report_path=tmp_project_root.parent / "outside.xml"),
        )


def test_evaluation_metadata_produces_expected_fields(tmp_project_root: Path) -> None:
    """Evaluation metadata summarizes counts, coverage, and violations."""

    result = EvaluationResult(
        passed=False,
        total=3,
        passed_count=1,
        failed_count=1,
        error_count=1,
        coverage=77.7,
        violations=["failed tests: 1", "test errors: 1"],
        report_path=tmp_project_root / "report.xml",
    )

    metadata = _evaluation_metadata(result, exhausted=True)

    assert metadata["loh_phase"] == "evaluating"
    assert metadata["evaluation_passed"] == "false"
    assert metadata["evaluation_total"] == "3"
    assert metadata["evaluation_coverage"] == "77.70"
    assert metadata["evaluation_exhausted"] == "true"
    assert "failed tests: 1" in metadata["evaluation_violations"]


def test_state_update_preserves_existing_metadata(tmp_project_root: Path) -> None:
    """_state_update merges new metadata into existing metadata."""

    state = _state(tmp_project_root, metadata_summary={"existing": "yes"})

    update = _state_update(
        state,
        status_flag="failed",
        evaluation_passed=False,
        metadata={"new": "value"},
    )
    updated = ProjectState.model_validate(update)

    assert updated.status_flag == "failed"
    assert updated.evaluation_passed is False
    assert updated.metadata_summary == {"existing": "yes", "new": "value"}
