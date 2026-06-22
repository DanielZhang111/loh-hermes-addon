"""Persisted graph state for LOH.

The state model intentionally stores only compact metadata. Terminal output,
tracebacks, and other heavy artifacts must be written to files and referenced
through ``artifact_log_path``.
"""

from __future__ import annotations

import os
import re
from typing import Dict, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

StatusFlag = Literal["planning", "coding", "fixing", "complete", "failed"]

_TICKET_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$")
_FORBIDDEN_METADATA_KEYS = {
    "full_log",
    "log_text",
    "raw_log",
    "raw_stderr",
    "raw_stdout",
    "stderr",
    "stdout",
    "terminal_output",
    "traceback",
}
_MAX_METADATA_KEY_CHARS = 64
_MAX_METADATA_VALUE_CHARS = 500


class ProjectState(BaseModel):
    """Small, serializable state object passed between graph nodes."""

    model_config = ConfigDict(
        extra="forbid",
        frozen=False,
        str_strip_whitespace=True,
        validate_assignment=True,
    )

    project_root: str = Field(..., min_length=1)
    active_ticket_id: str = Field(..., min_length=1)
    iteration_counter: int = Field(default=0, ge=0)
    status_flag: StatusFlag = "planning"
    last_run_exit_code: Optional[int] = None
    artifact_log_path: Optional[str] = None
    evaluation_passed: Optional[bool] = None
    metadata_summary: Dict[str, str] = Field(default_factory=dict)

    @field_validator("project_root")
    @classmethod
    def normalize_project_root(cls, value: str) -> str:
        root = os.path.realpath(os.path.abspath(os.path.expanduser(value)))
        if not root:
            raise ValueError("project_root cannot be empty")
        return root

    @field_validator("active_ticket_id")
    @classmethod
    def validate_ticket_id(cls, value: str) -> str:
        if not _TICKET_ID_RE.fullmatch(value):
            raise ValueError(
                "active_ticket_id must start with an alphanumeric character and "
                "contain only alphanumeric characters, '_', '.', or '-'"
            )
        return value

    @field_validator("metadata_summary")
    @classmethod
    def validate_metadata_summary(cls, value: Dict[str, str]) -> Dict[str, str]:
        clean: Dict[str, str] = {}
        for key, item in value.items():
            if not isinstance(key, str) or not key.strip():
                raise ValueError("metadata_summary keys must be non-empty strings")
            normalized_key = key.strip()
            if len(normalized_key) > _MAX_METADATA_KEY_CHARS:
                raise ValueError(
                    f"metadata_summary key '{normalized_key}' exceeds "
                    f"{_MAX_METADATA_KEY_CHARS} characters"
                )
            if normalized_key.lower() in _FORBIDDEN_METADATA_KEYS:
                raise ValueError(
                    f"metadata_summary cannot store raw artifact field '{normalized_key}'"
                )
            if not isinstance(item, str):
                raise ValueError("metadata_summary values must be strings")
            normalized_item = item.strip()
            if len(normalized_item) > _MAX_METADATA_VALUE_CHARS:
                raise ValueError(
                    f"metadata_summary value for '{normalized_key}' exceeds "
                    f"{_MAX_METADATA_VALUE_CHARS} characters"
                )
            clean[normalized_key] = normalized_item
        return clean

    @model_validator(mode="after")
    def validate_artifact_path_boundary(self) -> "ProjectState":
        if self.artifact_log_path is None:
            return self

        artifact_path = os.path.realpath(
            os.path.abspath(os.path.expanduser(self.artifact_log_path))
        )
        if os.path.commonpath([self.project_root, artifact_path]) != self.project_root:
            raise ValueError("artifact_log_path must stay inside project_root")
        object.__setattr__(self, "artifact_log_path", artifact_path)
        return self

    def with_run_result(
        self,
        *,
        exit_code: int,
        artifact_log_path: str,
        metadata_summary: Optional[Dict[str, str]] = None,
        status_flag: Optional[StatusFlag] = None,
    ) -> "ProjectState":
        """Return a validated copy updated with the latest run metadata."""

        data = self.model_dump()
        data["last_run_exit_code"] = exit_code
        data["artifact_log_path"] = artifact_log_path
        if status_flag is not None:
            data["status_flag"] = status_flag
        if metadata_summary:
            data["metadata_summary"] = {
                **self.metadata_summary,
                **metadata_summary,
            }
        return self.__class__.model_validate(data)
