"""Shared pytest fixtures for LOH component tests."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))


@pytest.fixture
def tmp_project_root(tmp_path: Path) -> Path:
    """Return an isolated project root for path-boundary tests."""

    project_root = tmp_path / "project"
    project_root.mkdir()
    return project_root


@pytest.fixture
def sample_junit_xml_pass() -> str:
    """Return a passing JUnit XML report."""

    return """<?xml version="1.0" encoding="utf-8"?>
<testsuite name="suite" tests="2" failures="0" errors="0" skipped="0">
  <testcase classname="tests.test_sample" name="test_one"/>
  <testcase classname="tests.test_sample" name="test_two"/>
</testsuite>
"""


@pytest.fixture
def sample_junit_xml_fail() -> str:
    """Return a JUnit XML report with one failing testcase."""

    return """<?xml version="1.0" encoding="utf-8"?>
<testsuite name="suite" tests="2" failures="1" errors="0" skipped="0">
  <testcase classname="tests.test_sample" name="test_one"/>
  <testcase classname="tests.test_sample" name="test_two">
    <failure message="assertion failed">assert False</failure>
  </testcase>
</testsuite>
"""


@pytest.fixture
def sample_junit_xml_no_attrs() -> str:
    """Return testcase-only JUnit XML without testsuite count attributes."""

    return """<?xml version="1.0" encoding="utf-8"?>
<testsuite name="suite">
  <testcase classname="tests.test_sample" name="test_pass"/>
  <testcase classname="tests.test_sample" name="test_fail">
    <failure message="assertion failed">assert False</failure>
  </testcase>
  <testcase classname="tests.test_sample" name="test_error">
    <error message="boom">RuntimeError</error>
  </testcase>
  <testcase classname="tests.test_sample" name="test_skip">
    <skipped/>
  </testcase>
</testsuite>
"""


@pytest.fixture
def sample_json_pass() -> str:
    """Return a passing JSON summary report."""

    return json.dumps({"total": 2, "passed": 2, "failed": 0, "errors": 0})


@pytest.fixture
def sample_json_fail() -> str:
    """Return a failing JSON summary report."""

    return json.dumps({"summary": {"total": 3, "passed": 1, "failed": 1, "errors": 1}})


@pytest.fixture
def sample_json_per_test() -> str:
    """Return a JSON report with per-test status objects."""

    return json.dumps(
        {
            "tests": [
                {"name": "test_ok", "status": "passed"},
                {"name": "test_fail", "status": "failed"},
                {"name": "test_error", "status": "error"},
            ]
        }
    )


@pytest.fixture
def sample_log_with_secrets() -> str:
    """Return a representative log containing errors and credentials."""

    return "\n".join(
        [
            "2026-06-22T12:00:00Z stdout: starting",
            "2026-06-22T12:00:01Z stderr: password=\"hunter2\"",
            "2026-06-22T12:00:02Z stderr: ModuleNotFoundError: No module named 'missing'",
        ]
    )
