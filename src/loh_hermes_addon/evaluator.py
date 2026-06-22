"""Strict test-report evaluation for LOH graph edges."""

from __future__ import annotations

import json
import math
import os
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping, Sequence

from .runner import SecurityAbort


class EvaluationReportError(ValueError):
    """Raised when a test report cannot be parsed into evaluation counts."""


@dataclass(frozen=True)
class _ReportCounts:
    total: int
    passed: int
    failed: int
    errors: int
    coverage: float | None = None


@dataclass(frozen=True)
class EvaluationResult:
    """Result of validating one terminal run and its test report."""

    passed: bool
    total: int
    passed_count: int
    failed_count: int
    error_count: int
    coverage: float | None
    violations: list[str]
    report_path: Path | None


class StrictEvaluator:
    """Validate subprocess success using test reports and coverage criteria.

    Coverage values are represented as percentages on a 0-100 scale. Thresholds
    may be provided either as percentages (80.0) or ratios (0.8). JUnit XML
    reports do not usually contain coverage, but this evaluator will consume a
    coverage-like attribute or property if a producer includes one.
    """

    _JSON_PASS_STATUSES = frozenset({"ok", "pass", "passed", "success"})
    _JSON_FAIL_STATUSES = frozenset({"fail", "failed", "failure"})
    _JSON_ERROR_STATUSES = frozenset({"error", "errored", "exception"})
    _JSON_TEST_COLLECTION_KEYS = ("tests", "testResults", "results")
    _JSON_COUNT_CONTAINERS = ("summary", "stats", "totals")
    _XML_COVERAGE_ATTRIBUTE_NAMES = (
        "coverage",
        "line-rate",
        "line_coverage",
        "percent-covered",
        "percent_covered",
    )

    def __init__(self, min_coverage: float = 0.0) -> None:
        if not math.isfinite(min_coverage):
            raise ValueError("min_coverage must be finite")
        if min_coverage < 0.0 or min_coverage > 100.0:
            raise ValueError("min_coverage must be between 0.0 and 100.0")
        self.min_coverage = self._normalize_threshold(min_coverage)

    def evaluate(
        self,
        report_path: str | os.PathLike[str] | None,
        terminal_exit_code: int | None,
        *,
        project_root: str | os.PathLike[str] | None = None,
    ) -> EvaluationResult:
        """Return whether a run may advance across the graph edge.

        A run passes only when the terminal exit code is zero, the report can be
        parsed, no failed or errored tests are present, and the configured
        coverage threshold is satisfied. When ``project_root`` is provided, the
        report path must resolve inside that root.
        """

        violations: list[str] = []
        if terminal_exit_code != 0:
            violations.append(
                f"terminal exit code was {terminal_exit_code!r}, expected 0"
            )

        counts = _ReportCounts(total=0, passed=0, failed=0, errors=0)
        resolved_report_path: Path | None = None
        if report_path is None:
            violations.append("test report path was not provided")
        else:
            resolved_report_path = self._resolve_report_path(
                report_path, project_root=project_root
            )
            try:
                counts = self.parse_report(
                    resolved_report_path, project_root=project_root
                )
            except EvaluationReportError as exc:
                violations.append(str(exc))

        if counts.failed:
            violations.append(f"failed tests: {counts.failed}")
        if counts.errors:
            violations.append(f"test errors: {counts.errors}")

        if self.min_coverage > 0.0:
            if counts.coverage is None:
                violations.append(
                    f"coverage was unavailable; required >= {self.min_coverage:.2f}%"
                )
            elif counts.coverage < self.min_coverage:
                violations.append(
                    f"coverage {counts.coverage:.2f}% was below "
                    f"{self.min_coverage:.2f}%"
                )

        return EvaluationResult(
            passed=not violations,
            total=counts.total,
            passed_count=counts.passed,
            failed_count=counts.failed,
            error_count=counts.errors,
            coverage=counts.coverage,
            violations=violations,
            report_path=resolved_report_path,
        )

    def parse_report(
        self,
        report_path: str | os.PathLike[str],
        *,
        project_root: str | os.PathLike[str] | None = None,
    ) -> _ReportCounts:
        """Parse a JUnit XML or JSON test report.

        When ``project_root`` is provided, the report path must resolve inside
        that root.
        """

        path = self._resolve_report_path(report_path, project_root=project_root)
        if not path.exists():
            raise EvaluationReportError(f"test report not found: {path}")
        if not path.is_file():
            raise EvaluationReportError(f"test report is not a file: {path}")

        suffix = path.suffix.lower()
        if suffix == ".xml":
            return self._parse_junit_xml(path)
        if suffix == ".json":
            return self._parse_json_report(path)
        raise EvaluationReportError(
            f"unsupported test report format '{suffix or '<none>'}' for {path}"
        )

    def _resolve_report_path(
        self,
        report_path: str | os.PathLike[str],
        *,
        project_root: str | os.PathLike[str] | None,
    ) -> Path:
        path = Path(report_path).expanduser()
        if project_root is None:
            return path.resolve()

        root = Path(project_root).expanduser().resolve()
        if not path.is_absolute():
            path = root / path
        resolved = path.resolve()
        try:
            resolved.relative_to(root)
        except ValueError as exc:
            raise SecurityAbort(f"test report path '{resolved}' escapes project_root") from exc
        return resolved

    def _parse_junit_xml(self, path: Path) -> _ReportCounts:
        try:
            root = ET.parse(path).getroot()
        except ET.ParseError as exc:
            raise EvaluationReportError(
                f"invalid JUnit XML report {path}: {exc}"
            ) from exc
        except OSError as exc:
            raise EvaluationReportError(
                f"could not read JUnit XML report {path}: {exc}"
            ) from exc

        if self._strip_namespace(root.tag) not in {"testsuite", "testsuites"}:
            raise EvaluationReportError(f"XML report is not JUnit XML: {path}")

        suites = self._junit_suites(root)
        total = failed = errors = skipped = 0
        for suite in suites:
            total += self._xml_int(suite.attrib.get("tests"))
            failed += self._xml_int(suite.attrib.get("failures"))
            errors += self._xml_int(suite.attrib.get("errors"))
            skipped += self._xml_int(suite.attrib.get("skipped"))

        if total == 0:
            total, failed, errors, skipped = self._count_junit_testcases(root)

        passed = max(total - failed - errors - skipped, 0)
        return _ReportCounts(
            total=total,
            passed=passed,
            failed=failed,
            errors=errors,
            coverage=self._extract_xml_coverage(root),
        )

    def _parse_json_report(self, path: Path) -> _ReportCounts:
        try:
            with path.open("r", encoding="utf-8") as handle:
                payload = json.load(handle)
        except json.JSONDecodeError as exc:
            raise EvaluationReportError(
                f"invalid JSON test report {path}: {exc}"
            ) from exc
        except OSError as exc:
            raise EvaluationReportError(
                f"could not read JSON test report {path}: {exc}"
            ) from exc

        if not isinstance(payload, Mapping):
            raise EvaluationReportError(
                f"JSON test report root must be an object: {path}"
            )

        counts = self._counts_from_json_mapping(payload)
        if counts is None:
            counts = self._counts_from_json_tests(payload)
        if counts is None:
            raise EvaluationReportError(
                "JSON test report did not contain recognizable passed, failed, "
                f"and error counts: {path}"
            )

        coverage = self._extract_json_coverage(payload)
        return _ReportCounts(
            total=counts.total,
            passed=counts.passed,
            failed=counts.failed,
            errors=counts.errors,
            coverage=coverage,
        )

    def _junit_suites(self, root: ET.Element) -> list[ET.Element]:
        if self._strip_namespace(root.tag) == "testsuite":
            return [root]

        direct_suites = [
            child
            for child in root
            if self._strip_namespace(child.tag) == "testsuite"
            and "tests" in child.attrib
        ]
        if direct_suites:
            return direct_suites

        if "tests" in root.attrib:
            return [root]
        return []

    def _count_junit_testcases(self, root: ET.Element) -> tuple[int, int, int, int]:
        total = failed = errors = skipped = 0
        for testcase in root.iter():
            if self._strip_namespace(testcase.tag) != "testcase":
                continue
            total += 1
            has_failure = False
            has_error = False
            has_skipped = False
            for child in testcase:
                tag = self._strip_namespace(child.tag)
                has_failure = has_failure or tag == "failure"
                has_error = has_error or tag == "error"
                has_skipped = has_skipped or tag == "skipped"
            failed += int(has_failure)
            errors += int(has_error)
            skipped += int(has_skipped)
        return total, failed, errors, skipped

    def _counts_from_json_mapping(
        self, payload: Mapping[str, Any]
    ) -> _ReportCounts | None:
        candidates: list[Mapping[str, Any]] = [payload]
        for key in self._JSON_COUNT_CONTAINERS:
            value = payload.get(key)
            if isinstance(value, Mapping):
                candidates.append(value)

        for candidate in candidates:
            passed = self._first_int(
                candidate,
                "passed",
                "passes",
                "numPassedTests",
                "num_passed_tests",
                "passed_count",
            )
            failed = self._first_int(
                candidate,
                "failed",
                "failures",
                "numFailedTests",
                "num_failed_tests",
                "failed_count",
            )
            errors = self._first_int(
                candidate,
                "errors",
                "error",
                "numRuntimeErrorTestSuites",
                "num_runtime_error_test_suites",
                "error_count",
            )
            total = self._first_int(
                candidate,
                "total",
                "tests",
                "numTotalTests",
                "num_total_tests",
                "total_count",
            )

            has_any_count = any(value is not None for value in (passed, failed, errors, total))
            if not has_any_count:
                continue

            passed = passed or 0
            failed = failed or 0
            errors = errors or 0
            total = total if total is not None else passed + failed + errors
            return _ReportCounts(total=total, passed=passed, failed=failed, errors=errors)

        return None

    def _counts_from_json_tests(self, payload: Mapping[str, Any]) -> _ReportCounts | None:
        tests = self._find_json_test_collection(payload)
        if tests is None:
            return None

        total = passed = failed = errors = 0
        for item in tests:
            if not isinstance(item, Mapping):
                continue
            total += 1
            status = self._json_status(item)
            if status in self._JSON_PASS_STATUSES:
                passed += 1
            elif status in self._JSON_FAIL_STATUSES:
                failed += 1
            elif status in self._JSON_ERROR_STATUSES:
                errors += 1

        return _ReportCounts(total=total, passed=passed, failed=failed, errors=errors)

    def _find_json_test_collection(
        self, payload: Mapping[str, Any]
    ) -> Sequence[Any] | None:
        for key in self._JSON_TEST_COLLECTION_KEYS:
            value = payload.get(key)
            if isinstance(value, Sequence) and not isinstance(value, (str, bytes, bytearray)):
                return value
        return None

    def _json_status(self, item: Mapping[str, Any]) -> str:
        for key in ("outcome", "status", "result"):
            value = item.get(key)
            if isinstance(value, str):
                return value.strip().lower()
        return ""

    def _extract_xml_coverage(self, root: ET.Element) -> float | None:
        for element in root.iter():
            for name in self._XML_COVERAGE_ATTRIBUTE_NAMES:
                value = element.attrib.get(name)
                if value is not None:
                    return self._normalize_coverage(value, ratio_hint="rate" in name)

            if self._strip_namespace(element.tag) != "property":
                continue
            property_name = element.attrib.get("name", "").lower()
            if "coverage" not in property_name and "percent" not in property_name:
                continue
            value = element.attrib.get("value")
            if value is not None:
                return self._normalize_coverage(value, ratio_hint=False)
        return None

    def _extract_json_coverage(self, payload: Mapping[str, Any]) -> float | None:
        direct = self._coverage_from_mapping(payload)
        if direct is not None:
            return direct

        for key in ("coverage", "totals", "summary"):
            value = payload.get(key)
            if isinstance(value, Mapping):
                nested = self._coverage_from_mapping(value)
                if nested is not None:
                    return nested
        return None

    def _coverage_from_mapping(self, payload: Mapping[str, Any]) -> float | None:
        for key in (
            "percent_covered",
            "percent-covered",
            "coverage_percent",
            "covered_percent",
            "line_percent",
        ):
            if key in payload:
                return self._normalize_coverage(payload[key], ratio_hint=False)

        for key in ("line-rate", "line_rate"):
            if key in payload:
                return self._normalize_coverage(payload[key], ratio_hint=True)

        value = payload.get("coverage")
        if isinstance(value, (int, float, str)):
            return self._normalize_coverage(value, ratio_hint=False)
        if isinstance(value, Mapping):
            return self._coverage_from_mapping(value)
        return None

    def _normalize_coverage(self, value: Any, *, ratio_hint: bool) -> float | None:
        parsed = self._to_float(value)
        if parsed is None:
            return None
        if ratio_hint or 0.0 <= parsed <= 1.0:
            parsed *= 100.0
        return max(0.0, min(parsed, 100.0))

    def _normalize_threshold(self, value: float) -> float:
        parsed = float(value)
        if 0.0 < parsed <= 1.0:
            return parsed * 100.0
        return parsed

    def _first_int(self, payload: Mapping[str, Any], *keys: str) -> int | None:
        for key in keys:
            if key not in payload:
                continue
            value = self._to_int(payload[key])
            if value is not None:
                return value
        return None

    def _to_int(self, value: Any) -> int | None:
        if isinstance(value, bool):
            return None
        if isinstance(value, int):
            return max(value, 0)
        if isinstance(value, float) and value.is_integer():
            return max(int(value), 0)
        if isinstance(value, str):
            stripped = value.strip()
            if stripped.isdigit():
                return int(stripped)
        return None

    def _to_float(self, value: Any) -> float | None:
        if isinstance(value, bool):
            return None
        if isinstance(value, (int, float)):
            parsed = float(value)
        elif isinstance(value, str):
            stripped = value.strip().removesuffix("%")
            try:
                parsed = float(stripped)
            except ValueError:
                return None
        else:
            return None

        if not math.isfinite(parsed):
            return None
        return parsed

    def _xml_int(self, value: str | None) -> int:
        if value is None:
            return 0
        try:
            return max(int(value), 0)
        except ValueError:
            return 0

    def _strip_namespace(self, tag: str) -> str:
        if "}" in tag:
            return tag.rsplit("}", 1)[1]
        return tag
