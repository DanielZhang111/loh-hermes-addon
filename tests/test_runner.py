"""Tests for the bounded async subprocess runner."""

from __future__ import annotations

import asyncio
import os
import re
import subprocess
from pathlib import Path

import pytest

from loh_hermes_addon.runner import SecurityAbort, SubprocessRunner


def _make_script(project_root: Path, name: str, content: str) -> Path:
    """Create an executable script inside the temporary project."""

    script = project_root / name
    script.write_text(content, encoding="utf-8")
    script.chmod(0o755)
    return script


def _runner_for_script(
    project_root: Path, script: Path, monkeypatch: pytest.MonkeyPatch
) -> SubprocessRunner:
    """Return a runner whose Codex command is replaced by the fake script."""

    runner = SubprocessRunner(project_root, allowed_binaries={script.name})
    monkeypatch.setattr(
        runner,
        "_build_codex_command",
        lambda prompt: (str(script), prompt),
    )
    return runner


def test_subprocess_runner_init_with_project_root(tmp_project_root: Path) -> None:
    """The runner normalizes the project root and default logs directory."""

    runner = SubprocessRunner(tmp_project_root)

    assert runner.project_root == tmp_project_root.resolve()
    assert runner.logs_dir == tmp_project_root.resolve() / ".loh" / "logs"


def test_allowed_binaries_default_set() -> None:
    """The default executable allowlist contains only intended tools."""

    assert SubprocessRunner.ALLOWED_BINARIES == frozenset(
        {"black", "codex", "git", "pytest"}
    )


def test_max_execution_seconds_is_300() -> None:
    """The default subprocess deadline is 300 seconds."""

    assert SubprocessRunner.MAX_EXECUTION_SECONDS == 300


def test_validate_command_rejects_disallowed_binary(tmp_project_root: Path) -> None:
    """Commands using binaries outside the allowlist are rejected."""

    runner = SubprocessRunner(tmp_project_root)

    with pytest.raises(SecurityAbort, match="not allowed"):
        runner.validate_command(("rm", "-rf", "."))


@pytest.mark.parametrize("meta", [";", "&&", "||", "`whoami`", "$(whoami)", "\n"])
def test_validate_command_rejects_shell_metacharacters(
    tmp_project_root: Path, meta: str
) -> None:
    """Structural command arguments reject shell metacharacters."""

    runner = SubprocessRunner(tmp_project_root)

    with pytest.raises(SecurityAbort, match="unsafe shell metacharacter"):
        runner.validate_command(("codex", "exec", f"bad{meta}arg"))


def test_validate_command_accepts_clean_codex_command(tmp_project_root: Path) -> None:
    """A clean Codex argv vector is accepted."""

    runner = SubprocessRunner(tmp_project_root)
    command = ("codex", "exec", "--timeout", "300", "fix the bug")

    assert runner.validate_command(command, opaque_arg_indices=frozenset({4})) == command


def test_validate_command_with_opaque_arg_indices_allows_prompt_special_chars(
    tmp_project_root: Path,
) -> None:
    """Opaque prompt arguments may contain characters unsafe in structural args."""

    runner = SubprocessRunner(tmp_project_root)
    command = ("codex", "exec", "--timeout", "300", "fix; && $(whoami)")

    assert runner.validate_command(command, opaque_arg_indices=frozenset({4})) == command


def test_validate_path_rejects_external_path(tmp_project_root: Path) -> None:
    """Path validation rejects locations outside project_root."""

    runner = SubprocessRunner(tmp_project_root)

    with pytest.raises(SecurityAbort, match="escapes"):
        runner.validate_path(tmp_project_root.parent / "outside")


def test_validate_path_accepts_internal_path(tmp_project_root: Path) -> None:
    """Path validation accepts project-internal paths."""

    runner = SubprocessRunner(tmp_project_root)

    assert runner.validate_path("subdir/file.txt") == (
        tmp_project_root.resolve() / "subdir" / "file.txt"
    )


def test_build_codex_command_structure(tmp_project_root: Path) -> None:
    """The Codex command uses fixed argv slots and timeout value."""

    runner = SubprocessRunner(tmp_project_root)

    assert runner._build_codex_command("do work") == (
        "codex",
        "exec",
        "--timeout",
        "300",
        "do work",
    )


def test_build_environment_sets_noninteractive_and_minimal_env(
    tmp_project_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The runner whitelists environment variables and prevents secret leakage."""

    monkeypatch.setenv("SECRET_TOKEN", "hunter2")
    monkeypatch.setenv("PATH", os.environ.get("PATH", ""))
    runner = SubprocessRunner(tmp_project_root)

    env = runner._build_environment({"CUSTOM_FLAG": "yes"})

    assert env["CODEX_NON_INTERACTIVE"] == "1"
    assert env["CUSTOM_FLAG"] == "yes"
    assert "SECRET_TOKEN" not in env
    assert set(env) <= SubprocessRunner.ENV_WHITELIST | {"CUSTOM_FLAG"}


@pytest.mark.parametrize(
    "extra_env",
    [
        {"BAD=KEY": "value"},
        {"BAD": "bad\x00value"},
        {"": "value"},
    ],
)
def test_build_environment_rejects_unsafe_env_vars(
    tmp_project_root: Path, extra_env: dict[str, str]
) -> None:
    """Unsafe environment override keys or values are rejected."""

    runner = SubprocessRunner(tmp_project_root)

    with pytest.raises(SecurityAbort, match="unsafe environment override"):
        runner._build_environment(extra_env)


def test_new_log_path_generates_correct_filename_format(tmp_project_root: Path) -> None:
    """Log artifact names include sanitized ticket, UTC timestamp, and suffix."""

    runner = SubprocessRunner(tmp_project_root)
    log_path = runner._new_log_path("TICKET-1")

    assert log_path.parent == tmp_project_root.resolve() / ".loh" / "logs"
    assert re.fullmatch(r"TICKET-1_\d{8}T\d{6}Z_[0-9a-f]{8}\.log", log_path.name)


def test_display_command_masks_prompt(tmp_project_root: Path) -> None:
    """Displayed Codex commands hide the opaque prompt payload."""

    runner = SubprocessRunner(tmp_project_root)

    assert (
        runner._display_command(("codex", "exec", "--timeout", "300", "secret prompt"))
        == "codex exec --timeout 300 [prompt]"
    )


def test_run_codex_exec_with_mock_command(
    tmp_project_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """run_codex_exec works with a fake allowed executable that exits zero."""

    script = _make_script(
        tmp_project_root,
        "fake_codex",
        "#!/bin/sh\necho ok\nexit 0\n",
    )
    runner = _runner_for_script(tmp_project_root, script, monkeypatch)

    result = asyncio.run(runner.run_codex_exec("prompt", ticket_id="TICKET-1"))

    assert result.exit_code == 0
    assert result.cancelled is False
    assert result.artifact_log_path.exists()


def test_run_codex_exec_timeout_behavior(
    tmp_project_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A long-running fake command is killed when the deadline is reached."""

    script = _make_script(
        tmp_project_root,
        "slow_codex",
        "#!/bin/sh\nsleep 10\n",
    )
    runner = _runner_for_script(tmp_project_root, script, monkeypatch)
    monkeypatch.setattr(runner, "MAX_EXECUTION_SECONDS", 1)

    with pytest.raises(subprocess.TimeoutExpired):
        asyncio.run(runner.run_codex_exec("prompt", ticket_id="TICKET-1"))


def test_run_codex_exec_cancellation_via_asyncio_event(
    tmp_project_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A cancellation event sends SIGINT and returns a cancelled RunResult."""

    script = _make_script(
        tmp_project_root,
        "cancel_codex",
        """#!/usr/bin/env python3
import signal
import sys
import time

def handle_sigint(signum, frame):
    print("cancelled", flush=True)
    sys.exit(0)

signal.signal(signal.SIGINT, handle_sigint)
print("ready", flush=True)
while True:
    time.sleep(0.1)
""",
    )
    runner = _runner_for_script(tmp_project_root, script, monkeypatch)

    async def run_with_cancellation():
        cancellation_event = asyncio.Event()
        task = asyncio.create_task(
            runner.run_codex_exec(
                "prompt",
                ticket_id="TICKET-1",
                cancellation_event=cancellation_event,
            )
        )
        await asyncio.sleep(0.2)
        cancellation_event.set()
        return await task

    result = asyncio.run(run_with_cancellation())

    assert result.cancelled is True
    assert result.exit_code != 0  # cancelled process is interrupted, not clean


def test_run_codex_exec_captures_stdout_and_stderr(
    tmp_project_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """stdout and stderr lines are persisted in the redacted artifact log."""

    script = _make_script(
        tmp_project_root,
        "capture_codex",
        "#!/bin/sh\necho stdout-line\necho stderr-line >&2\n",
    )
    runner = _runner_for_script(tmp_project_root, script, monkeypatch)

    result = asyncio.run(runner.run_codex_exec("prompt", ticket_id="TICKET-1"))
    log_text = result.artifact_log_path.read_text(encoding="utf-8")

    assert result.exit_code == 0
    assert "stdout: stdout-line" in log_text
    assert "stderr: stderr-line" in log_text
