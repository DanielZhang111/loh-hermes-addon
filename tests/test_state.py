"""Tests for the persisted LOH project state model."""

from __future__ import annotations

from pathlib import Path

import pytest
from pydantic import ValidationError

from loh_hermes_addon.state import ProjectState


def test_project_state_construction_with_all_fields(tmp_project_root: Path) -> None:
    """ProjectState accepts all supported fields and normalizes paths."""

    log_path = tmp_project_root / ".loh" / "logs" / "run.log"
    state = ProjectState(
        project_root=str(tmp_project_root),
        active_ticket_id="TICKET-123",
        iteration_counter=2,
        status_flag="fixing",
        last_run_exit_code=1,
        artifact_log_path=str(log_path),
        evaluation_passed=False,
        metadata_summary={"error_type": "AssertionError"},
    )

    assert state.project_root == str(tmp_project_root.resolve())
    assert state.artifact_log_path == str(log_path.resolve())
    assert state.evaluation_passed is False
    assert state.metadata_summary == {"error_type": "AssertionError"}


def test_artifact_log_path_rejects_external_path(tmp_project_root: Path) -> None:
    """artifact_log_path must stay inside project_root."""

    outside_log = tmp_project_root.parent / "outside.log"

    with pytest.raises(ValidationError, match="artifact_log_path"):
        ProjectState(
            project_root=str(tmp_project_root),
            active_ticket_id="TICKET-123",
            artifact_log_path=str(outside_log),
        )


def test_metadata_forbidden_key_rejection(tmp_project_root: Path) -> None:
    """Raw terminal-output metadata keys are rejected."""

    with pytest.raises(ValidationError, match="raw artifact"):
        ProjectState(
            project_root=str(tmp_project_root),
            active_ticket_id="TICKET-123",
            metadata_summary={"stdout": "raw terminal output"},
        )


def test_metadata_size_limit_enforcement(tmp_project_root: Path) -> None:
    """Oversized metadata values are rejected to keep graph state compact."""

    with pytest.raises(ValidationError, match="exceeds"):
        ProjectState(
            project_root=str(tmp_project_root),
            active_ticket_id="TICKET-123",
            metadata_summary={"error_summary": "x" * 501},
        )


@pytest.mark.parametrize("ticket_id", ["A", "ABC-123_test.1", "ticket_001"])
def test_ticket_id_format_validation_accepts_valid_ids(
    tmp_project_root: Path, ticket_id: str
) -> None:
    """Ticket IDs accept alphanumeric starts and safe filename characters."""

    state = ProjectState(project_root=str(tmp_project_root), active_ticket_id=ticket_id)

    assert state.active_ticket_id == ticket_id


@pytest.mark.parametrize("ticket_id", ["", "-bad", "bad space", "bad/slash"])
def test_ticket_id_format_validation_rejects_invalid_ids(
    tmp_project_root: Path, ticket_id: str
) -> None:
    """Ticket IDs reject empty or unsafe values."""

    with pytest.raises(ValidationError):
        ProjectState(project_root=str(tmp_project_root), active_ticket_id=ticket_id)


def test_with_run_result_returns_correct_copy(tmp_project_root: Path) -> None:
    """with_run_result returns a validated copy and preserves the original."""

    state = ProjectState(
        project_root=str(tmp_project_root),
        active_ticket_id="TICKET-123",
        metadata_summary={"existing": "yes"},
    )
    log_path = tmp_project_root / ".loh" / "logs" / "run.log"

    updated = state.with_run_result(
        exit_code=7,
        artifact_log_path=str(log_path),
        metadata_summary={"error_type": "RuntimeError"},
        status_flag="coding",
    )

    assert state.last_run_exit_code is None
    assert updated.last_run_exit_code == 7
    assert updated.artifact_log_path == str(log_path.resolve())
    assert updated.status_flag == "coding"
    assert updated.metadata_summary == {"existing": "yes", "error_type": "RuntimeError"}


def test_evaluation_passed_field(tmp_project_root: Path) -> None:
    """ProjectState stores structured evaluation_passed separately from metadata."""

    state = ProjectState(
        project_root=str(tmp_project_root),
        active_ticket_id="TICKET-123",
        evaluation_passed=True,
    )

    assert state.evaluation_passed is True


def test_status_flag_failed_is_valid(tmp_project_root: Path) -> None:
    """The failed lifecycle status is part of the state contract."""

    state = ProjectState(
        project_root=str(tmp_project_root),
        active_ticket_id="TICKET-123",
        status_flag="failed",
    )

    assert state.status_flag == "failed"


def test_model_is_mutable_but_assignment_is_validated(tmp_project_root: Path) -> None:
    """The model is not frozen, but invalid assignment is still rejected."""

    state = ProjectState(project_root=str(tmp_project_root), active_ticket_id="TICKET-123")
    state.status_flag = "complete"

    assert state.status_flag == "complete"
    with pytest.raises(ValidationError):
        state.iteration_counter = -1
