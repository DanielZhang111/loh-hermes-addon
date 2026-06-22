"""Tests for secret redaction and compact log summarization."""

from __future__ import annotations

import logging
from pathlib import Path

from loh_hermes_addon.redaction import (
    RedactingLogFilter,
    compact_line,
    extract_error_summary,
    redact_lines,
    redact_text,
    summarize_log_file,
)


def test_redact_text_with_aws_key() -> None:
    """AWS access key IDs are redacted."""

    redacted = redact_text("key=AKIA1234567890ABCDEF")

    assert "AKIA1234567890ABCDEF" not in redacted
    assert "[REDACTED:aws_access_key]" in redacted


def test_redact_text_with_openai_key() -> None:
    """OpenAI API keys are redacted."""

    secret = "sk-" + "a" * 20
    redacted = redact_text(f"openai key {secret}")

    assert secret not in redacted
    assert "[REDACTED:openai_key]" in redacted


def test_redact_text_with_github_token() -> None:
    """GitHub tokens are redacted."""

    secret = "ghp_" + "a" * 36
    redacted = redact_text(f"github token {secret}")

    assert secret not in redacted
    assert "[REDACTED:github_token]" in redacted


def test_redact_text_with_slack_token() -> None:
    """Slack xox tokens are redacted."""

    secret = "xoxb-1234567890abcdef"
    redacted = redact_text(f"slack token {secret}")

    assert secret not in redacted
    assert "[REDACTED:slack_token]" in redacted


def test_redact_text_with_bearer_token() -> None:
    """Bearer tokens are redacted."""

    secret = "Bearer abcdefghijklmnop"
    redacted = redact_text(secret)

    assert secret not in redacted
    assert "[REDACTED:bearer_token]" in redacted


def test_redact_text_with_pem_private_key_block() -> None:
    """PEM private key blocks are redacted as a whole."""

    private_key = """-----BEGIN RSA PRIVATE KEY-----
abc123
-----END RSA PRIVATE KEY-----"""

    redacted = redact_text(private_key)

    assert "abc123" not in redacted
    assert "[REDACTED:private_key]" in redacted


def test_redact_text_with_bare_password_assignment() -> None:
    """Bare password assignments are redacted."""

    redacted = redact_text("password=secret")

    assert redacted == "password=[REDACTED]"


def test_redact_text_with_double_quoted_password_assignment() -> None:
    """Quoted password assignments are redacted."""

    redacted = redact_text('password="hunter2"')

    assert "hunter2" not in redacted
    assert redacted == "password=[REDACTED]"


def test_redact_text_with_single_quoted_api_key_assignment() -> None:
    """Single-quoted API key assignments are redacted."""

    redacted = redact_text("api_key='abc123'")

    assert "abc123" not in redacted
    assert redacted == "api_key=[REDACTED]"


def test_redact_text_with_quoted_value_containing_spaces() -> None:
    """Quoted assignment values may contain spaces and are still redacted."""

    redacted = redact_text('password="my pass word"')

    assert "my pass word" not in redacted
    assert redacted == "password=[REDACTED]"


def test_redact_text_with_braced_token_assignment() -> None:
    """Braced assignment values are redacted."""

    redacted = redact_text("token:{secret}")

    assert "secret" not in redacted
    assert redacted == "token:[REDACTED]"


def test_extract_error_summary_with_module_not_found_error() -> None:
    """Python exception lines produce stable error metadata."""

    metadata = extract_error_summary("ModuleNotFoundError: No module named 'missing'")

    assert metadata["error_type"] == "ModuleNotFoundError"
    assert "missing" in metadata["error_summary"]


def test_extract_error_summary_with_generic_error_prefix() -> None:
    """Generic error prefixes are used as a fallback."""

    metadata = extract_error_summary("error: command failed badly")

    assert metadata == {"error_type": "Error", "error_summary": "command failed badly"}


def test_extract_error_summary_with_exit_code_line() -> None:
    """Exit-code lines produce an ExitCode error type."""

    metadata = extract_error_summary("process returned 7")

    assert metadata == {"error_type": "ExitCode7"}


def test_extract_error_summary_with_empty_text() -> None:
    """Empty or no-error text returns no metadata."""

    assert extract_error_summary("") == {}
    assert extract_error_summary("all good") == {}


def test_extract_error_summary_with_runner_log_prefix_stripping() -> None:
    """Runner stream prefixes are stripped before Python exception matching."""

    metadata = extract_error_summary(
        "2026-06-22T12:00:00Z stderr: ModuleNotFoundError: missing"
    )

    assert metadata["error_type"] == "ModuleNotFoundError"


def test_summarize_log_file_on_nonexistent_file(tmp_path: Path) -> None:
    """Missing log files produce no summary metadata."""

    assert summarize_log_file(tmp_path / "missing.log") == {}


def test_summarize_log_file_on_real_log_file_with_secrets(
    tmp_path: Path, sample_log_with_secrets: str
) -> None:
    """Log summaries redact secrets before extracting metadata."""

    path = tmp_path / "run.log"
    path.write_text(sample_log_with_secrets, encoding="utf-8")

    metadata = summarize_log_file(path)

    assert metadata["error_type"] == "ModuleNotFoundError"
    assert "hunter2" not in str(metadata)


def test_redacting_log_filter_preserves_original_message_and_args() -> None:
    """RedactingLogFilter stores original record fields before redacting."""

    record = logging.makeLogRecord({"msg": "password=%s", "args": ("hunter2",)})

    assert RedactingLogFilter().filter(record) is True
    assert record.original_msg == "password=%s"
    assert record.original_args == ("hunter2",)
    assert record.msg == "password=[REDACTED]"
    assert record.args == ()


def test_redact_lines_generator() -> None:
    """redact_lines yields redacted text lazily."""

    lines = list(redact_lines(["password=secret\n", "plain\n"]))

    assert lines == ["password=[REDACTED]\n", "plain\n"]


def test_compact_line_truncation() -> None:
    """compact_line normalizes whitespace and truncates long values."""

    compacted = compact_line("  one   two three four  ", max_chars=12)

    assert compacted == "one two t..."
    assert len(compacted) == 12
