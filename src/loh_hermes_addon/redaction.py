"""Secret redaction and compact error extraction for LOH logs."""

from __future__ import annotations

import logging
import re
from pathlib import Path
from typing import Dict, Iterable, Pattern, Tuple

_SECRET_REPLACEMENT = "[REDACTED]"

_PRIVATE_KEY_RE = re.compile(
    r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----.*?-----END [A-Z0-9 ]*PRIVATE KEY-----",
    re.DOTALL,
)
_ASSIGNMENT_SECRET_RE = re.compile(
    r"(?i)\b(password|passwd|pwd|secret|token|api[_-]?key|access[_-]?key)"
    r"(\s*[:=]\s*)"
    r"("
    r"\"(?:\\.|[^\"\\])*\""
    r"|'(?:\\.|[^'\\])*'"
    r"|\{[^}\r\n]*\}"
    r"|[^\s'\";,]+"
    r")"
)

_SECRET_PATTERNS: Tuple[Tuple[str, Pattern[str]], ...] = (
    ("private_key", _PRIVATE_KEY_RE),
    ("aws_access_key", re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b")),
    ("openai_key", re.compile(r"\bsk-[A-Za-z0-9_-]{20,}\b")),
    ("github_token", re.compile(r"\bgh[pousr]_[A-Za-z0-9_]{36,255}\b")),
    ("slack_token", re.compile(r"\bxox[baprs]-[A-Za-z0-9-]{10,}\b")),
    (
        "bearer_token",
        re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._~+/=-]{16,}"),
    ),
)

_PYTHON_EXCEPTION_RE = re.compile(
    r"^(?:E\s+)?"
    r"(?P<type>(?:[A-Za-z_][\w]*\.)*[A-Z][A-Za-z0-9_]*"
    r"(?:Error|Exception|Warning|Interrupt|Exit|Expired))"
    r"(?::\s*(?P<message>.*))?$"
)
_ERROR_PREFIX_RE = re.compile(r"(?i)\b(error|failed|fatal):\s*(?P<message>.+)")
_EXIT_CODE_RE = re.compile(
    r"(?i)\b(?:exit code|returncode|returned)\s*[:=]?\s*(?P<code>-?\d+)\b"
)
_RUNNER_LOG_PREFIX_RE = re.compile(
    r"^(?:\d{4}-\d{2}-\d{2}T[^\s]+\s+)?"
    r"(?:stdout|stderr|system):\s*(?P<line>.*)$",
    re.IGNORECASE,
)

_MAX_SUMMARY_CHARS = 300


def redact_text(text: str) -> str:
    """Return text with common credential patterns removed."""

    redacted = text
    for name, pattern in _SECRET_PATTERNS:
        redacted = pattern.sub(f"[REDACTED:{name}]", redacted)

    def replace_assignment(match: re.Match[str]) -> str:
        key = match.group(1)
        separator = match.group(2)
        return f"{key}{separator}{_SECRET_REPLACEMENT}"

    return _ASSIGNMENT_SECRET_RE.sub(replace_assignment, redacted)


def compact_line(line: str, *, max_chars: int = _MAX_SUMMARY_CHARS) -> str:
    """Normalize whitespace and bound a log line for graph metadata."""

    compacted = " ".join(line.strip().split())
    if len(compacted) <= max_chars:
        return compacted
    return f"{compacted[: max_chars - 3]}..."


def strip_runner_prefix(line: str) -> str:
    """Remove the runner timestamp and stream prefix from one log line."""

    match = _RUNNER_LOG_PREFIX_RE.match(line.strip())
    if match:
        return match.group("line").strip()
    return line.strip()


def extract_error_summary(
    text: str,
    *,
    include_message: bool = True,
    max_summary_chars: int = _MAX_SUMMARY_CHARS,
) -> Dict[str, str]:
    """Extract a small redacted error summary from log text.

    Python exception lines are preferred because they provide stable error
    classes for graph metadata. Generic error and exit-code lines are used as
    fallbacks when no exception class is present.
    """

    redacted = redact_text(text)
    lines = [line.strip() for line in redacted.splitlines() if line.strip()]

    for line in reversed(lines):
        candidate = strip_runner_prefix(line)
        match = _PYTHON_EXCEPTION_RE.match(candidate)
        if match:
            error_type = match.group("type").split(".")[-1]
            metadata = {"error_type": error_type}
            message = match.group("message")
            if include_message and message:
                metadata["error_summary"] = compact_line(
                    f"{error_type}: {message}", max_chars=max_summary_chars
                )
            return metadata

    for line in reversed(lines):
        match = _ERROR_PREFIX_RE.search(line)
        if match:
            metadata = {"error_type": match.group(1).capitalize()}
            if include_message:
                metadata["error_summary"] = compact_line(
                    match.group("message"), max_chars=max_summary_chars
                )
            return metadata

    for line in reversed(lines):
        match = _EXIT_CODE_RE.search(line)
        if match:
            return {"error_type": f"ExitCode{match.group('code')}"}

    return {}


def summarize_log_file(
    path: str | Path,
    *,
    include_message: bool = True,
    max_bytes: int = 512_000,
) -> Dict[str, str]:
    """Read a bounded tail of a redacted log artifact and summarize errors."""

    log_path = Path(path)
    if not log_path.exists():
        return {}

    size = log_path.stat().st_size
    with log_path.open("rb") as handle:
        if size > max_bytes:
            handle.seek(size - max_bytes)
        payload = handle.read().decode("utf-8", errors="replace")

    return extract_error_summary(payload, include_message=include_message)


class RedactingLogFilter(logging.Filter):
    """Logging filter that scrubs secrets before handlers persist records."""

    def filter(self, record: logging.LogRecord) -> bool:
        if not hasattr(record, "original_msg"):
            record.original_msg = record.msg
        if not hasattr(record, "original_args"):
            record.original_args = record.args
        if record.exc_text and not hasattr(record, "original_exc_text"):
            record.original_exc_text = record.exc_text

        record.msg = redact_text(record.getMessage())
        record.args = ()
        if record.exc_text:
            record.exc_text = redact_text(record.exc_text)
        return True


def redact_lines(lines: Iterable[str]) -> Iterable[str]:
    """Yield redacted lines without materializing a whole log in memory."""

    for line in lines:
        yield redact_text(line)
