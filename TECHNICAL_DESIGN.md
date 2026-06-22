# Technical Design Document: LangGraph Orchestration Harness for Hermes

## 1. Purpose

The LangGraph Orchestration Harness (LOH) provides a deterministic bridge between Hermes and Codex for headless software execution. It replaces open-ended conversational execution with a bounded subprocess contract, compact persisted graph state, structured artifact storage, strict report evaluation, and security controls around command execution and logs.

## 2. Scope

This foundational implementation covers:

- A metadata-only `ProjectState` Pydantic model.
- A compiled LangGraph workflow with planning, execution, evaluation, and fix phases.
- An async `SubprocessRunner` for `CODEX_NON_INTERACTIVE=1 codex exec --timeout 300 "<prompt>"`.
- Strict 300-second subprocess enforcement with process-tree cleanup.
- Line-by-line log streaming through `asyncio.subprocess`.
- Cancellation handling through SIGINT to preserve repository locks.
- Local artifact logs under `.loh/logs/`.
- Secret redaction before logs or summaries are persisted.
- Error summary extraction for compact graph metadata.
- `StrictEvaluator` parsing for JUnit XML and JSON reports.
- Configurable coverage thresholds and zero-failure gates.

## 3. Architecture

LOH separates short-lived execution artifacts from durable orchestration metadata.

`ProjectState` is the persisted graph state. It records only project identity, ticket identity, lifecycle status, the most recent exit code, a pointer to the log artifact, structured evaluation outcome, and a concise metadata summary. It does not allow raw stdout, stderr, or traceback payloads.

`SubprocessRunner` is the process boundary. It builds a fixed argv command for Codex, validates the executable and working directory, starts Codex in non-interactive mode with a minimal environment, streams stdout and stderr through an async queue, writes redacted log artifacts, and returns a compact `RunResult`.

`StrictEvaluator` is the validation gate. It reads structured JUnit XML or JSON reports, enforces a zero-failure and zero-error policy, checks terminal exit code `0`, optionally enforces minimum coverage, and rejects report paths that escape `project_root`.

`graph.py` is the orchestration layer. It wires `plan_node`, `execute_node`, `evaluate_node`, and `fix_node` into a compiled LangGraph state machine. Routing uses the structured `ProjectState.evaluation_passed` field rather than metadata strings.

`redaction` is the logging safety layer. It removes common credential patterns before text is written to disk or returned to graph state, then extracts bounded error metadata such as `ModuleNotFoundError`.

## 4. Data Contracts

### ProjectState

Required and persisted fields:

- `project_root`: canonical local project root.
- `active_ticket_id`: ticket identifier safe for artifact naming.
- `iteration_counter`: non-negative orchestration loop counter.
- `status_flag`: one of `planning`, `coding`, `fixing`, `complete`, or `failed`.
- `last_run_exit_code`: integer process exit code or `None`.
- `artifact_log_path`: path pointer to the log file or `None`.
- `evaluation_passed`: structured boolean evaluation result or `None`.
- `metadata_summary`: compact dictionary of redacted metadata strings.

Raw terminal output belongs only in artifact files and is rejected from state metadata.

### RunResult

Runner results include:

- command argv used for execution.
- process exit code.
- log artifact path.
- redacted metadata summary.
- duration.
- cancellation flag.

Timeouts raise `subprocess.TimeoutExpired` after the process tree is terminated.

### EvaluationResult

Evaluator results include:

- pass/fail decision.
- total, passed, failed, and errored test counts.
- optional coverage percentage.
- bounded violation messages.
- resolved report path.

## 5. Graph Flow

1. `plan_node` validates that prompt context exists and records planning metadata.
2. `execute_node` runs Codex through `SubprocessRunner`, stores the log artifact path, and records compact run metadata.
3. `evaluate_node` resolves the configured or default test report path, enforces the project-root boundary, evaluates the report through `StrictEvaluator`, and sets `evaluation_passed`.
4. `route_after_evaluate` ends on pass or exhausted execute attempts, otherwise routes to `fix_node`.
5. `fix_node` increments `iteration_counter` and returns to execution.

`max_iterations` is treated as a cap on total execute attempts, with one initial execute attempt always allowed.

## 6. Evaluator Architecture

`StrictEvaluator` supports JUnit XML and JSON reports. XML reports may provide aggregate `tests`, `failures`, `errors`, and `skipped` attributes, or testcase-level children when aggregate attributes are absent. JSON reports may provide summary counts directly or a per-test status array.

Coverage values are normalized to percentages. Thresholds may be configured as ratios such as `0.8` or percentages such as `80.0`.

## 7. Security Controls

Command execution never uses `shell=True`. The first argv token must resolve to an allowed binary: `codex`, `pytest`, `git`, or `black`. Shell chaining characters are rejected in command arguments that are meant to be interpreted structurally. Codex prompts are passed as opaque argv payloads, not shell fragments.

All path checks use real paths and require targets to stay inside the configured `project_root`. Log files are written only under `.loh/logs/` by default. Test report resolution in both `graph.py` and `StrictEvaluator` enforces the same boundary and raises `SecurityAbort` on escape attempts.

Subprocess environments are minimal by default. LOH passes only `PATH`, `HOME`, `LANG`, `LC_ALL`, and `CODEX_NON_INTERACTIVE`, then applies explicitly supplied safe overrides.

Secrets are scrubbed before persistence. Covered patterns include AWS access keys, OpenAI keys, GitHub tokens, Slack tokens, bearer tokens, private key blocks, and common `password`, `secret`, `token`, and API key assignments including quoted and braced values.

## 8. Failure Modes

- Invalid binary or unsafe command vector: raise `SecurityAbort`.
- Working directory outside project root: raise `SecurityAbort`.
- Test report path outside project root: raise `SecurityAbort`.
- Process timeout at 300 seconds: terminate the process tree and raise `subprocess.TimeoutExpired`.
- Graph cancellation event: send SIGINT, continue draining logs, and return a cancelled `RunResult`.
- Non-zero Codex exit: return the exit code and extracted error metadata for the validation layer to evaluate.
- Unexpected node exceptions in planning, evaluation, or fixing: return a `failed` state with compact error metadata.

## 9. Future Work

- Add integration tests that invoke a real Codex installation in a disposable repository.
- Add optional host-level network isolation hooks for environments that can enforce firewall rules.
