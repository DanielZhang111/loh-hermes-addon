# Technical Design Document: LangGraph Orchestration Harness for Hermes

## 1. Purpose

The LangGraph Orchestration Harness (LOH) provides a deterministic bridge between Hermes and Codex for headless software execution. It replaces open-ended conversational execution with a bounded subprocess contract, compact persisted graph state, structured artifact storage, and security controls around command execution and logs.

## 2. Scope

This foundational implementation covers:

- A metadata-only `ProjectState` Pydantic model.
- An async `SubprocessRunner` for `CODEX_NON_INTERACTIVE=1 codex exec --timeout 300 "<prompt>"`.
- Strict 300-second subprocess enforcement with process-tree cleanup.
- Line-by-line log streaming through `asyncio.subprocess`.
- Cancellation handling through SIGINT to preserve repository locks.
- Local artifact logs under `.loh/logs/`.
- Secret redaction before logs or summaries are persisted.
- Error summary extraction for compact graph metadata.

The `StrictEvaluator` described in the product spec is intentionally left as a future module because the current implementation request is limited to state, subprocess execution, and redaction.

## 3. Architecture

LOH separates short-lived execution artifacts from durable orchestration metadata.

`ProjectState` is the persisted graph state. It records only project identity, ticket identity, lifecycle status, the most recent exit code, a pointer to the log artifact, and a concise metadata summary. It does not allow raw stdout, stderr, or traceback payloads.

`SubprocessRunner` is the process boundary. It builds a fixed argv command for Codex, validates the executable and working directory, starts Codex in non-interactive mode, streams stdout and stderr through an async queue, writes redacted log artifacts, and returns a compact `RunResult`.

`redaction` is the logging safety layer. It removes common credential patterns before text is written to disk or returned to graph state, then extracts bounded error metadata such as `ModuleNotFoundError`.

## 4. Data Contracts

### ProjectState

Required fields:

- `project_root`: canonical local project root.
- `active_ticket_id`: ticket identifier safe for artifact naming.
- `iteration_counter`: non-negative orchestration loop counter.
- `status_flag`: one of `planning`, `coding`, `fixing`, or `complete`.
- `last_run_exit_code`: integer process exit code or `None`.
- `artifact_log_path`: path pointer to the log file or `None`.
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

## 5. Execution Flow

1. Hermes or a LangGraph node calls `SubprocessRunner.run_codex_exec(prompt, ticket_id=...)`.
2. The runner validates the project root, working directory, and command vector.
3. The process starts with `CODEX_NON_INTERACTIVE=1`.
4. Stdout and stderr are streamed line-by-line into an `asyncio.Queue`.
5. Queue events are redacted and written to `.loh/logs/{ticket_id}_{timestamp}.log`.
6. If cancellation is requested, the runner sends SIGINT to the process group.
7. If the 300-second deadline is reached, the runner sends SIGINT, escalates to SIGKILL if needed, and raises `TimeoutExpired`.
8. On normal exit, the log artifact is parsed for redacted error metadata and returned with the exit code.

## 6. Security Controls

Command execution never uses `shell=True`. The first argv token must resolve to an allowed binary: `codex`, `pytest`, `git`, or `black`. Shell chaining characters are rejected in command arguments that are meant to be interpreted structurally. Codex prompts are passed as opaque argv payloads, not shell fragments.

All path checks use real paths and require targets to stay inside the configured `project_root`. Log files are written only under `.loh/logs/` by default.

Secrets are scrubbed before persistence. Covered patterns include AWS access keys, OpenAI keys, GitHub tokens, Slack tokens, bearer tokens, private key blocks, and common `password`, `secret`, `token`, and API key assignments.

## 7. Failure Modes

- Invalid binary or unsafe command vector: raise `SecurityAbort`.
- Working directory outside project root: raise `SecurityAbort`.
- Process timeout at 300 seconds: terminate the process tree and raise `subprocess.TimeoutExpired`.
- Graph cancellation event: send SIGINT, continue draining logs, and return a cancelled `RunResult`.
- Non-zero Codex exit: return the exit code and extracted error metadata for the validation layer to evaluate.

## 8. Future Work

- Add `StrictEvaluator` with JUnit XML and JSON test report parsing.
- Add configurable success criteria such as coverage thresholds and zero-failure gates.
- Add integration tests with a fake executable to exercise timeout and cancellation behavior without invoking Codex.
- Add optional host-level network isolation hooks for environments that can enforce firewall rules.
