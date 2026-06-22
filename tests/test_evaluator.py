"""Tests for strict test-report evaluation."""

from __future__ import annotations

import math
from dataclasses import FrozenInstanceError
from pathlib import Path

import pytest

from loh_hermes_addon.evaluator import EvaluationResult, StrictEvaluator
from loh_hermes_addon.runner import SecurityAbort


def _write_report(path: Path, text: str) -> Path:
    """Write a report file and return its path."""

    path.write_text(text, encoding="utf-8")
    return path


def test_strict_evaluator_default_min_coverage() -> None:
    """The default evaluator has no coverage requirement."""

    evaluator = StrictEvaluator()

    assert evaluator.min_coverage == 0.0


def test_strict_evaluator_percentage_threshold() -> None:
    """Percentage thresholds are stored unchanged."""

    evaluator = StrictEvaluator(min_coverage=80.0)

    assert evaluator.min_coverage == 80.0


def test_strict_evaluator_ratio_threshold() -> None:
    """Ratio thresholds are normalized to percentages."""

    evaluator = StrictEvaluator(min_coverage=0.8)

    assert evaluator.min_coverage == 80.0


@pytest.mark.parametrize("threshold", [-1.0, 101.0, math.nan])
def test_strict_evaluator_rejects_invalid_threshold(threshold: float) -> None:
    """Invalid coverage thresholds are rejected at construction."""

    with pytest.raises(ValueError):
        StrictEvaluator(min_coverage=threshold)


def test_evaluate_with_junit_xml_all_pass(
    tmp_project_root: Path, sample_junit_xml_pass: str
) -> None:
    """A passing JUnit report and zero exit code passes evaluation."""

    report = _write_report(tmp_project_root / "report.xml", sample_junit_xml_pass)

    result = StrictEvaluator().evaluate(report, 0, project_root=tmp_project_root)

    assert result.passed is True
    assert result.total == 2
    assert result.passed_count == 2


def test_evaluate_with_junit_xml_failures(
    tmp_project_root: Path, sample_junit_xml_fail: str
) -> None:
    """JUnit failures fail evaluation."""

    report = _write_report(tmp_project_root / "report.xml", sample_junit_xml_fail)

    result = StrictEvaluator().evaluate(report, 0, project_root=tmp_project_root)

    assert result.passed is False
    assert result.failed_count == 1
    assert "failed tests: 1" in result.violations


def test_evaluate_with_junit_xml_errors(tmp_project_root: Path) -> None:
    """JUnit errors fail evaluation."""

    report = _write_report(
        tmp_project_root / "report.xml",
        """<testsuite tests="1" failures="0" errors="1" skipped="0">
  <testcase name="test_error"><error message="boom"/></testcase>
</testsuite>
""",
    )

    result = StrictEvaluator().evaluate(report, 0, project_root=tmp_project_root)

    assert result.passed is False
    assert result.error_count == 1
    assert "test errors: 1" in result.violations


def test_evaluate_with_junit_xml_testcase_level_counting(
    tmp_project_root: Path, sample_junit_xml_no_attrs: str
) -> None:
    """JUnit testcase children are counted when suite attributes are missing."""

    report = _write_report(tmp_project_root / "report.xml", sample_junit_xml_no_attrs)

    result = StrictEvaluator().evaluate(report, 0, project_root=tmp_project_root)

    assert result.total == 4
    assert result.passed_count == 1
    assert result.failed_count == 1
    assert result.error_count == 1


def test_evaluate_with_json_summary_format(
    tmp_project_root: Path, sample_json_pass: str
) -> None:
    """JSON summary reports are parsed into counts."""

    report = _write_report(tmp_project_root / "report.json", sample_json_pass)

    result = StrictEvaluator().evaluate(report, 0, project_root=tmp_project_root)

    assert result.passed is True
    assert result.total == 2


def test_evaluate_with_json_per_test_status_array(
    tmp_project_root: Path, sample_json_per_test: str
) -> None:
    """JSON per-test arrays are counted by status."""

    report = _write_report(tmp_project_root / "report.json", sample_json_per_test)

    result = StrictEvaluator().evaluate(report, 0, project_root=tmp_project_root)

    assert result.total == 3
    assert result.passed_count == 1
    assert result.failed_count == 1
    assert result.error_count == 1


def test_evaluate_with_json_with_coverage(tmp_project_root: Path) -> None:
    """JSON coverage values are surfaced on the evaluation result."""

    report = _write_report(
        tmp_project_root / "report.json",
        '{"total": 1, "passed": 1, "failed": 0, "errors": 0, "coverage": 0.91}',
    )

    result = StrictEvaluator(min_coverage=90.0).evaluate(
        report, 0, project_root=tmp_project_root
    )

    assert result.passed is True
    assert result.coverage == 91.0


def test_evaluate_with_non_zero_exit_code(
    tmp_project_root: Path, sample_junit_xml_pass: str
) -> None:
    """A non-zero terminal exit code fails evaluation even with passing tests."""

    report = _write_report(tmp_project_root / "report.xml", sample_junit_xml_pass)

    result = StrictEvaluator().evaluate(report, 2, project_root=tmp_project_root)

    assert result.passed is False
    assert "terminal exit code" in result.violations[0]


def test_evaluate_with_none_report_path() -> None:
    """A missing report path fails evaluation."""

    result = StrictEvaluator().evaluate(None, 0)

    assert result.passed is False
    assert "test report path was not provided" in result.violations


def test_evaluate_with_missing_report_file(tmp_project_root: Path) -> None:
    """A nonexistent report file fails evaluation with a clear violation."""

    result = StrictEvaluator().evaluate(
        tmp_project_root / "missing.xml", 0, project_root=tmp_project_root
    )

    assert result.passed is False
    assert any("test report not found" in item for item in result.violations)


def test_evaluate_with_unsupported_file_format(tmp_project_root: Path) -> None:
    """Unsupported report suffixes fail evaluation."""

    report = _write_report(tmp_project_root / "report.txt", "ok")

    result = StrictEvaluator().evaluate(report, 0, project_root=tmp_project_root)

    assert result.passed is False
    assert any("unsupported test report format" in item for item in result.violations)


def test_evaluate_with_coverage_below_threshold(tmp_project_root: Path) -> None:
    """Coverage below the configured threshold fails evaluation."""

    report = _write_report(
        tmp_project_root / "report.json",
        '{"total": 1, "passed": 1, "failed": 0, "errors": 0, "coverage": 79.5}',
    )

    result = StrictEvaluator(min_coverage=80.0).evaluate(
        report, 0, project_root=tmp_project_root
    )

    assert result.passed is False
    assert any("below 80.00%" in item for item in result.violations)


def test_evaluate_with_coverage_above_threshold(tmp_project_root: Path) -> None:
    """Coverage above the configured threshold passes when tests pass."""

    report = _write_report(
        tmp_project_root / "report.json",
        '{"total": 1, "passed": 1, "failed": 0, "errors": 0, "coverage": 82.0}',
    )

    result = StrictEvaluator(min_coverage=80.0).evaluate(
        report, 0, project_root=tmp_project_root
    )

    assert result.passed is True


def test_evaluate_with_coverage_unavailable_but_threshold_set(
    tmp_project_root: Path, sample_junit_xml_pass: str
) -> None:
    """Coverage thresholds require report coverage data."""

    report = _write_report(tmp_project_root / "report.xml", sample_junit_xml_pass)

    result = StrictEvaluator(min_coverage=80.0).evaluate(
        report, 0, project_root=tmp_project_root
    )

    assert result.passed is False
    assert any("coverage was unavailable" in item for item in result.violations)


def test_evaluate_with_multiple_violations(
    tmp_project_root: Path, sample_junit_xml_fail: str
) -> None:
    """Evaluation reports all applicable violations together."""

    report = _write_report(tmp_project_root / "report.xml", sample_junit_xml_fail)

    result = StrictEvaluator(min_coverage=80.0).evaluate(
        report, 1, project_root=tmp_project_root
    )

    assert result.passed is False
    assert len(result.violations) >= 3
    assert any("terminal exit code" in item for item in result.violations)
    assert any("failed tests" in item for item in result.violations)
    assert any("coverage was unavailable" in item for item in result.violations)


def test_evaluation_result_is_frozen() -> None:
    """EvaluationResult is immutable after creation."""

    result = EvaluationResult(
        passed=True,
        total=1,
        passed_count=1,
        failed_count=0,
        error_count=0,
        coverage=None,
        violations=[],
        report_path=None,
    )

    with pytest.raises(FrozenInstanceError):
        result.passed = False


def test_path_boundary_enforcement(tmp_project_root: Path) -> None:
    """Report paths outside project_root raise SecurityAbort."""

    outside_report = tmp_project_root.parent / "outside.xml"

    with pytest.raises(SecurityAbort):
        StrictEvaluator().evaluate(outside_report, 0, project_root=tmp_project_root)
    with pytest.raises(SecurityAbort):
        StrictEvaluator().parse_report(outside_report, project_root=tmp_project_root)
