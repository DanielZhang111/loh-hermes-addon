## LOH_Final_Spec.md

Product Spec: LangGraph Orchestration Harness (LOH) for Hermes
1. Core Invocation & Process Contract
To eliminate fuzzy execution, the bridge between Hermes and Codex must operate on a deterministic, headless protocol.
1.1 The Execution Engine (SubprocessRunner)
Command Shape: Commands sent from Hermes down to Codex must skip the interactive TUI (Terminal User Interface) and utilize the non-interactive automation flags:
CODEX_NON_INTERACTIVE=1 codex exec --timeout 300 "Prompt text here"
Timeouts & Sandbox Limits: Every node execution has a hard cap of 300 seconds (5 minutes). If Codex hangs or becomes unresponsive, the underlying Python subprocess must raise a TimeoutExpired exception, kill the process tree, and route the failure state back to Hermes.
Log Streaming & Interruption: Execution logs must be streamed line-by-line using a non-blocking queue (asyncio.subprocess). If the master graph triggers a cancellation event (e.g., budget exceeded or human override), the framework must send a SIGINT to cleanly close the repository lock.

2. Robust Evaluation Layer
The system must not rely on fragile string matching like "100% passed" to verify code. It requires structured validation.
2.1 The Validation Gate (StrictEvaluator)
Exit Codes: The graph edge must enforce that an execution path is valid only if the terminal returns an explicit exit code 0.
Test Result Parsing: The evaluator must read structured test exports (e.g., pytest --junitxml=report.xml or JSON logs). The graph state will parse this file programmatically to extract exact metrics: passed, failed, and errors.
Configurable Success Criteria: Success metrics must be dynamic. For instance, a ticket can define its threshold as: min_coverage=80% and failed_tests==0.
3. State Schema & Artifact Architecture
To resolve the conflict between saving state data and avoiding token bloat (context cleansing), the system splits data into Graph States (small, metadata-only) and File Artifacts (heavy text logs).
3.1 The Persisted State Schema (ProjectState)
The core ProjectState data object is intentionally stripped of raw terminal outputs to prevent context windows from expanding out of control.
2. Robust Evaluation Layer
The system must not rely on fragile string matching like "100% passed" to verify code. It requires structured validation.
2.1 The Validation Gate (StrictEvaluator)
Exit Codes: The graph edge must enforce that an execution path is valid only if the terminal returns an explicit exit code 0.
Test Result Parsing: The evaluator must read structured test exports (e.g., pytest --junitxml=report.xml or JSON logs). The graph state will parse this file programmatically to extract exact metrics: passed, failed, and errors.
Configurable Success Criteria: Success metrics must be dynamic. For instance, a ticket can define its threshold as: min_coverage=80% and failed_tests==0.
3. State Schema & Artifact Architecture
To resolve the conflict between saving state data and avoiding token bloat (context cleansing), the system splits data into Graph States (small, metadata-only) and File Artifacts (heavy text logs).
3.1 The Persisted State Schema (ProjectState)
The core ProjectState data object is intentionally stripped of raw terminal outputs to prevent context windows from expanding out of control.
2. Robust Evaluation Layer
The system must not rely on fragile string matching like "100% passed" to verify code. It requires structured validation.
2.1 The Validation Gate (StrictEvaluator)
Exit Codes: The graph edge must enforce that an execution path is valid only if the terminal returns an explicit exit code 0.
Test Result Parsing: The evaluator must read structured test exports (e.g., pytest --junitxml=report.xml or JSON logs). The graph state will parse this file programmatically to extract exact metrics: passed, failed, and errors.
Configurable Success Criteria: Success metrics must be dynamic. For instance, a ticket can define its threshold as: min_coverage=80% and failed_tests==0.
3. State Schema & Artifact Architecture
To resolve the conflict between saving state data and avoiding token bloat (context cleansing), the system splits data into Graph States (small, metadata-only) and File Artifacts (heavy text logs).
3.1 The Persisted State Schema (ProjectState)
The core ProjectState data object is intentionally stripped of raw terminal outputs to prevent context windows from expanding out of control.
2. Robust Evaluation Layer
The system must not rely on fragile string matching like "100% passed" to verify code. It requires structured validation.
2.1 The Validation Gate (StrictEvaluator)
Exit Codes: The graph edge must enforce that an execution path is valid only if the terminal returns an explicit exit code 0.
Test Result Parsing: The evaluator must read structured test exports (e.g., pytest --junitxml=report.xml or JSON logs). The graph state will parse this file programmatically to extract exact metrics: passed, failed, and errors.
Configurable Success Criteria: Success metrics must be dynamic. For instance, a ticket can define its threshold as: min_coverage=80% and failed_tests==0.
3. State Schema & Artifact Architecture
To resolve the conflict between saving state data and avoiding token bloat (context cleansing), the system splits data into Graph States (small, metadata-only) and File Artifacts (heavy text logs).
3.1 The Persisted State Schema (ProjectState)
The core ProjectState data object is intentionally stripped of raw terminal outputs to prevent context windows from expanding out of control.
2. Robust Evaluation Layer
The system must not rely on fragile string matching like "100% passed" to verify code. It requires structured validation.
2.1 The Validation Gate (StrictEvaluator)
Exit Codes: The graph edge must enforce that an execution path is valid only if the terminal returns an explicit exit code 0.
Test Result Parsing: The evaluator must read structured test exports (e.g., pytest --junitxml=report.xml or JSON logs). The graph state will parse this file programmatically to extract exact metrics: passed, failed, and errors.
Configurable Success Criteria: Success metrics must be dynamic. For instance, a ticket can define its threshold as: min_coverage=80% and failed_tests==0.
3. State Schema & Artifact Architecture
To resolve the conflict between saving state data and avoiding token bloat (context cleansing), the system splits data into Graph States (small, metadata-only) and File Artifacts (heavy text logs).
3.1 The Persisted State Schema (ProjectState)
The core ProjectState data object is intentionally stripped of raw terminal outputs to prevent context windows from expanding out of control.
from pydantic import BaseModel
from typing import Optional, Dict

class ProjectState(BaseModel):
    project_root: str
    active_ticket_id: str
    iteration_counter: int
    status_flag: str                      # "planning" | "coding" | "fixing" | "complete"
    last_run_exit_code: Optional[int]
    artifact_log_path: Optional[str]      # Pointer to local file storage, NOT the log text itself
    metadata_summary: Dict[str, str]      # Redacted summary (e.g., {"error_type": "KeyError"})

3.2 Artifact Redaction Policy
When Codex finishes a run, the complete terminal backtrace is piped into a local logs folder: .loh/logs/{ticket_id}_{timestamp}.log.
A lightweight regex filter parses the log file, extracts the specific error type (e.g., ModuleNotFoundError), and appends only that single string to the metadata_summary dictionary before returning control to Hermes.
4. Cyber Security Guardrails
Because this harness permits an LLM to run system commands headlessly on a local drive, it must be locked down to prevent destructive or unauthorized operations.
4.1 Command and Path Boundaries
Command Allowlists: The SubprocessRunner will match commands against a strict regex allowlist. It can only execute authorized binaries: ['codex', 'pytest', 'git', 'black']. Any attempt to insert chain characters like ; rm -rf or && outside the scope will trigger an instant security abort.
Path Validation: The runner must evaluate all path targets using os.path.realpath. If Codex attempts to manipulate a directory outside the explicit project_root boundary, the execution is blocked.
Secret Redaction & Network Policy: The logging layer must automatically scrub common credential pattern signatures (matching standard regex for AWS keys, Bearer tokens, passwords) before writing them to the log file or graph state. The sandbox should isolate the runtime environment network configuration via local firewalls (iptables or system filters) unless explicitly configured.
5. Research, Validation & Target Workflow
The User Problem: Software developers and data analysts lose massive amounts of time manually checking syntax, waiting for scripts to finish, tracking down errors, and committing boilerplate code.
Why LangGraph over Hermes Alone: Native Hermes handles open-ended human-to-AI chat incredibly well. However, when executing a 10-step enterprise software build, open conversational histories inevitably suffer from context dilution. LangGraph forces the process to adhere to a predictable assembly line, turning a generic assistant into a reliable software factory.



