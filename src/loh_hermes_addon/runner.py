"""Async subprocess runner for deterministic Codex execution."""

from __future__ import annotations

import asyncio
import inspect
import os
import re
import signal
import subprocess
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import (
    Awaitable,
    Callable,
    Dict,
    FrozenSet,
    Iterable,
    Literal,
    Optional,
    Sequence,
)
from uuid import uuid4

from .redaction import redact_text, summarize_log_file

LogStream = Literal["stdout", "stderr", "system"]
LineCallback = Callable[["LogEvent"], Awaitable[None] | None]


class SecurityAbort(RuntimeError):
    """Raised when a command or path violates the LOH execution boundary."""


@dataclass(frozen=True)
class LogEvent:
    """Single redacted or unredacted process log event."""

    stream: LogStream
    line: str
    timestamp: datetime


@dataclass(frozen=True)
class RunResult:
    """Compact result returned after a non-timeout subprocess run."""

    command: tuple[str, ...]
    exit_code: int
    artifact_log_path: Path
    metadata_summary: Dict[str, str]
    duration_seconds: float
    cancelled: bool = False


class SubprocessRunner:
    """Run Codex headlessly with bounded time, logs, and path access."""

    MAX_EXECUTION_SECONDS = 300
    SIGINT_GRACE_SECONDS = 10
    ALLOWED_BINARIES: FrozenSet[str] = frozenset({"black", "codex", "git", "pytest"})
    ENV_WHITELIST: FrozenSet[str] = frozenset(
        {"PATH", "HOME", "LANG", "LC_ALL", "CODEX_NON_INTERACTIVE"}
    )

    _SHELL_META_RE = re.compile(r"(?:;|&&|\|\||`|\$\(|\n|\r)")
    _SAFE_BINARY_RE = re.compile(r"^[A-Za-z0-9_.-]+$")
    _SAFE_TICKET_RE = re.compile(r"[^A-Za-z0-9_.-]+")

    def __init__(
        self,
        project_root: str | Path,
        *,
        logs_dir: str | Path = ".loh/logs",
        allowed_binaries: Optional[Iterable[str]] = None,
    ) -> None:
        self.project_root = Path(project_root).expanduser().resolve()
        self.allowed_binaries = frozenset(allowed_binaries or self.ALLOWED_BINARIES)
        self.logs_dir = self.validate_path(logs_dir)

    async def run_codex_exec(
        self,
        prompt: str,
        *,
        ticket_id: str,
        cwd: str | Path | None = None,
        cancellation_event: asyncio.Event | None = None,
        line_callback: LineCallback | None = None,
        extra_env: Optional[Dict[str, str]] = None,
    ) -> RunResult:
        """Run ``codex exec --timeout 300`` and persist redacted logs.

        Raises:
            SecurityAbort: command or path violates configured boundaries.
            subprocess.TimeoutExpired: execution exceeds 300 seconds.
            asyncio.CancelledError: caller cancels this coroutine.
        """

        if not isinstance(prompt, str) or not prompt.strip():
            raise ValueError("prompt must be a non-empty string")

        command = self._build_codex_command(prompt)
        self.validate_command(command, opaque_arg_indices=frozenset({4}))

        run_cwd = self.validate_path(cwd or self.project_root)
        log_path = self._new_log_path(ticket_id)
        log_path.parent.mkdir(parents=True, exist_ok=True)
        env = self._build_environment(extra_env)

        started = time.monotonic()
        queue: asyncio.Queue[LogEvent] = asyncio.Queue()
        process = await asyncio.create_subprocess_exec(
            *command,
            cwd=str(run_cwd),
            env=env,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            start_new_session=os.name == "posix",
        )

        readers = [
            asyncio.create_task(self._read_stream(process.stdout, "stdout", queue)),
            asyncio.create_task(self._read_stream(process.stderr, "stderr", queue)),
        ]
        wait_task = asyncio.create_task(process.wait())
        cancellation_task = (
            asyncio.create_task(cancellation_event.wait())
            if cancellation_event is not None
            else None
        )
        cancelled_by_event = False

        try:
            with log_path.open("a", encoding="utf-8") as log_file:
                await self._write_event(
                    log_file,
                    LogEvent(
                        stream="system",
                        line=f"started command: {self._display_command(command)}",
                        timestamp=datetime.now(timezone.utc),
                    ),
                    line_callback,
                )

                cancelled_by_event = await self._monitor_process(
                    process=process,
                    command=command,
                    queue=queue,
                    wait_task=wait_task,
                    reader_tasks=readers,
                    cancellation_task=cancellation_task,
                    log_file=log_file,
                    line_callback=line_callback,
                )

                exit_code = wait_task.result()
                await self._write_event(
                    log_file,
                    LogEvent(
                        stream="system",
                        line=f"finished exit_code={exit_code}",
                        timestamp=datetime.now(timezone.utc),
                    ),
                    line_callback,
                )
        except asyncio.CancelledError:
            await self._interrupt_then_kill(process)
            raise
        except BaseException:
            for task in readers:
                task.cancel()
            if cancellation_task is not None:
                cancellation_task.cancel()
            raise
        finally:
            await asyncio.gather(*readers, return_exceptions=True)
            if cancellation_task is not None:
                cancellation_task.cancel()
                await asyncio.gather(cancellation_task, return_exceptions=True)

        duration = time.monotonic() - started
        return RunResult(
            command=tuple(command),
            exit_code=exit_code,
            artifact_log_path=log_path,
            metadata_summary=summarize_log_file(log_path, include_message=True),
            duration_seconds=duration,
            cancelled=cancelled_by_event,
        )

    def validate_command(
        self,
        command: Sequence[str],
        *,
        opaque_arg_indices: FrozenSet[int] = frozenset(),
    ) -> tuple[str, ...]:
        """Validate a subprocess argv vector against LOH command boundaries."""

        if not command:
            raise SecurityAbort("empty command is not allowed")

        binary = Path(command[0]).name
        if binary not in self.allowed_binaries:
            raise SecurityAbort(f"binary '{binary}' is not allowed")
        if not self._SAFE_BINARY_RE.fullmatch(binary):
            raise SecurityAbort(f"binary '{binary}' contains invalid characters")

        for index, arg in enumerate(command):
            if not isinstance(arg, str) or "\x00" in arg:
                raise SecurityAbort("command arguments must be non-null strings")
            if index not in opaque_arg_indices and self._SHELL_META_RE.search(arg):
                raise SecurityAbort(f"unsafe shell metacharacter in argument {index}")

        return tuple(command)

    def validate_path(self, path: str | Path) -> Path:
        """Resolve a path and ensure it stays inside ``project_root``."""

        candidate = Path(path).expanduser()
        if not candidate.is_absolute():
            candidate = self.project_root / candidate
        resolved = candidate.resolve()
        try:
            resolved.relative_to(self.project_root)
        except ValueError as exc:
            raise SecurityAbort(f"path '{resolved}' escapes project_root") from exc
        return resolved

    def _build_codex_command(self, prompt: str) -> tuple[str, str, str, str, str]:
        return (
            "codex",
            "exec",
            "--timeout",
            str(self.MAX_EXECUTION_SECONDS),
            prompt,
        )

    def _build_environment(self, extra_env: Optional[Dict[str, str]]) -> Dict[str, str]:
        env = {
            key: value
            for key, value in os.environ.items()
            if key in self.ENV_WHITELIST and key != "CODEX_NON_INTERACTIVE"
        }
        if extra_env:
            for key, value in extra_env.items():
                if not key or "=" in key or "\x00" in key or "\x00" in value:
                    raise SecurityAbort(f"unsafe environment override: {key!r}")
                env[key] = value
        env["CODEX_NON_INTERACTIVE"] = "1"
        return env

    def _new_log_path(self, ticket_id: str) -> Path:
        safe_ticket = self._SAFE_TICKET_RE.sub("_", ticket_id).strip("._")
        if not safe_ticket:
            safe_ticket = "ticket"
        timestamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        filename = f"{safe_ticket}_{timestamp}_{uuid4().hex[:8]}.log"
        return self.validate_path(self.logs_dir / filename)

    async def _monitor_process(
        self,
        *,
        process: asyncio.subprocess.Process,
        command: Sequence[str],
        queue: asyncio.Queue[LogEvent],
        wait_task: asyncio.Task[int],
        reader_tasks: Sequence[asyncio.Task[None]],
        cancellation_task: asyncio.Task[bool] | None,
        log_file,
        line_callback: LineCallback | None,
    ) -> bool:
        loop = asyncio.get_running_loop()
        deadline = loop.time() + self.MAX_EXECUTION_SECONDS
        cancelled_by_event = False

        while True:
            if (
                wait_task.done()
                and all(task.done() for task in reader_tasks)
                and queue.empty()
            ):
                return cancelled_by_event

            remaining = deadline - loop.time()
            if remaining <= 0:
                await self._write_event(
                    log_file,
                    LogEvent(
                        stream="system",
                        line=f"timeout after {self.MAX_EXECUTION_SECONDS} seconds",
                        timestamp=datetime.now(timezone.utc),
                    ),
                    line_callback,
                )
                await self._kill_process_tree(process)
                await asyncio.gather(*reader_tasks, return_exceptions=True)
                await self._drain_queue(queue, log_file, line_callback)
                raise subprocess.TimeoutExpired(command, self.MAX_EXECUTION_SECONDS)

            get_task = asyncio.create_task(queue.get())
            wait_set: set[asyncio.Task[object]] = {get_task}
            if not wait_task.done():
                wait_set.add(wait_task)
            for reader_task in reader_tasks:
                if not reader_task.done():
                    wait_set.add(reader_task)
            if cancellation_task is not None and not cancellation_task.done():
                wait_set.add(cancellation_task)

            done, _pending = await asyncio.wait(
                wait_set,
                timeout=min(0.25, remaining),
                return_when=asyncio.FIRST_COMPLETED,
            )

            if not done:
                get_task.cancel()
                await asyncio.gather(get_task, return_exceptions=True)
                continue

            if get_task in done:
                event = get_task.result()
                await self._write_event(log_file, event, line_callback)
            else:
                get_task.cancel()
                await asyncio.gather(get_task, return_exceptions=True)

            if (
                cancellation_task is not None
                and cancellation_task in done
                and not cancelled_by_event
            ):
                cancelled_by_event = True
                await self._write_event(
                    log_file,
                    LogEvent(
                        stream="system",
                        line="cancellation requested; sending SIGINT",
                        timestamp=datetime.now(timezone.utc),
                    ),
                    line_callback,
                )
                await self._send_signal(process, signal.SIGINT)

    async def _read_stream(
        self,
        stream: asyncio.StreamReader | None,
        stream_name: Literal["stdout", "stderr"],
        queue: asyncio.Queue[LogEvent],
    ) -> None:
        if stream is None:
            return
        while True:
            chunk = await stream.readline()
            if not chunk:
                return
            await queue.put(
                LogEvent(
                    stream=stream_name,
                    line=chunk.decode("utf-8", errors="replace").rstrip("\r\n"),
                    timestamp=datetime.now(timezone.utc),
                )
            )

    async def _write_event(
        self,
        log_file,
        event: LogEvent,
        line_callback: LineCallback | None,
    ) -> None:
        redacted_event = LogEvent(
            stream=event.stream,
            line=redact_text(event.line),
            timestamp=event.timestamp,
        )
        log_file.write(
            f"{redacted_event.timestamp.isoformat()} "
            f"{redacted_event.stream}: {redacted_event.line}\n"
        )
        log_file.flush()
        if line_callback is not None:
            maybe_awaitable = line_callback(redacted_event)
            if inspect.isawaitable(maybe_awaitable):
                await maybe_awaitable

    async def _drain_queue(
        self,
        queue: asyncio.Queue[LogEvent],
        log_file,
        line_callback: LineCallback | None,
    ) -> None:
        while not queue.empty():
            event = queue.get_nowait()
            await self._write_event(log_file, event, line_callback)

    async def _interrupt_then_kill(self, process: asyncio.subprocess.Process) -> None:
        if process.returncode is not None:
            return

        await self._send_signal(process, signal.SIGINT)
        try:
            await asyncio.wait_for(process.wait(), timeout=self.SIGINT_GRACE_SECONDS)
            return
        except asyncio.TimeoutError:
            pass

        await self._kill_process_tree(process)

    async def _kill_process_tree(self, process: asyncio.subprocess.Process) -> None:
        if process.returncode is not None:
            return
        try:
            if os.name == "posix":
                os.killpg(process.pid, signal.SIGKILL)
            else:
                process.kill()
        except ProcessLookupError:
            return
        await process.wait()

    async def _send_signal(
        self,
        process: asyncio.subprocess.Process,
        sig: signal.Signals,
    ) -> None:
        if process.returncode is not None:
            return
        try:
            if os.name == "posix":
                os.killpg(process.pid, sig)
            else:
                process.send_signal(sig)
        except ProcessLookupError:
            return

    def _display_command(self, command: Sequence[str]) -> str:
        if len(command) >= 5 and command[:4] == (
            "codex",
            "exec",
            "--timeout",
            str(self.MAX_EXECUTION_SECONDS),
        ):
            return "codex exec --timeout 300 [prompt]"
        return " ".join(command)
