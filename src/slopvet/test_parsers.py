"""Honest test runner output parsers (JUnit XML, pytest, vitest, jest).

Honest degradation invariant: if output does not strictly match a known runner
format, return ``status="unparsed"``, ``method="none"``, and ``None`` counts.
Never guess or fabricate test counts.
"""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

TestSummaryStatus = Literal["parsed", "unparsed"]
TestParserMethod = Literal["junit", "pytest", "vitest", "jest", "none"]

_ANSI_ESCAPE_RE = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")

_PYTEST_SUMMARY_LINE_RE = re.compile(
    r"^=*\s*(?P<body>.+?)\s+in\s+\d+(?:\.\d+)?s(?:\s*\([^)]+\))?\s*=*$"
)
_PYTEST_TOKEN_RE = re.compile(
    r"^(?P<count>\d+)\s+(?P<kind>passed|failed|errors?|skipped|xfailed|xpassed|deselected|warnings?|reruns?)$"
)
_PYTEST_STATUS_KINDS: frozenset[str] = frozenset(
    {"passed", "failed", "error", "errors", "skipped", "xfailed", "xpassed"}
)

_VITEST_LINE_RE = re.compile(r"^\s*Tests\s+(?P<body>.+?)\s*\(\d+\)\s*$")
_VITEST_TOKEN_RE = re.compile(
    r"^(?P<count>\d+)\s+(?P<kind>passed|failed|skipped|todo|errors?)$"
)

_JEST_LINE_RE = re.compile(r"^\s*Tests:\s+(?P<body>.+)\s*$")
_JEST_TOKEN_RE = re.compile(
    r"^(?P<count>\d+)\s+(?P<kind>passed|failed|skipped|pending|todo|total)$"
)


@dataclass(frozen=True, slots=True)
class TestSummary:
    """Structured test execution counts with explicit parser provenance."""

    status: TestSummaryStatus
    method: TestParserMethod
    passed: int | None
    failed: int | None
    skipped: int | None

    @classmethod
    def unparsed(cls) -> TestSummary:
        """Return honest unparsed summary when runner output is unrecognized."""
        return cls(
            status="unparsed",
            method="none",
            passed=None,
            failed=None,
            skipped=None,
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "method": self.method,
            "passed": self.passed,
            "failed": self.failed,
            "skipped": self.skipped,
        }


def strip_ansi(text: str) -> str:
    """Remove ANSI terminal escape sequences from captured runner output."""
    return _ANSI_ESCAPE_RE.sub("", text)


def _strip_xml_ns(tag: str) -> str:
    if "}" in tag:
        return tag.rsplit("}", 1)[1]
    return tag


def _parse_int_attr(elem: ET.Element, name: str) -> int | None:
    raw = elem.attrib.get(name)
    if raw is None:
        return None
    try:
        return int(raw.strip())
    except ValueError:
        return None


def parse_junit_xml(xml_text: str) -> TestSummary | None:
    """Parse standard JUnit XML (``<testsuites>`` or ``<testsuite>``) into ``TestSummary``."""
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError:
        return None

    root_tag = _strip_xml_ns(root.tag).lower()
    if root_tag == "testsuite":
        suites = [root]
    elif root_tag == "testsuites":
        suites = [elem for elem in root.iter() if _strip_xml_ns(elem.tag).lower() == "testsuite"]
        if not suites:
            suites = [root]
    else:
        return None

    total_tests = 0
    total_failed = 0
    total_skipped = 0
    parsed_any = False

    for suite in suites:
        tests_attr = _parse_int_attr(suite, "tests")
        if tests_attr is not None:
            failures = _parse_int_attr(suite, "failures") or 0
            errors = _parse_int_attr(suite, "errors") or 0
            skipped = (_parse_int_attr(suite, "skipped") or 0) + (
                _parse_int_attr(suite, "disabled") or 0
            )
            total_tests += tests_attr
            total_failed += failures + errors
            total_skipped += skipped
            parsed_any = True
            continue

        cases = [
            child for child in list(suite) if _strip_xml_ns(child.tag).lower() == "testcase"
        ]
        if cases:
            parsed_any = True
            total_tests += len(cases)
            for case in cases:
                child_tags = {_strip_xml_ns(c.tag).lower() for c in list(case)}
                if "failure" in child_tags or "error" in child_tags:
                    total_failed += 1
                elif "skipped" in child_tags:
                    total_skipped += 1

    if not parsed_any:
        return None

    total_passed = max(0, total_tests - total_failed - total_skipped)
    return TestSummary(
        status="parsed",
        method="junit",
        passed=total_passed,
        failed=total_failed,
        skipped=total_skipped,
    )


def parse_junit_file(path: Path) -> TestSummary | None:
    """Load and parse a JUnit XML file, returning ``None`` if unreadable or invalid."""
    try:
        xml_text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return None
    return parse_junit_xml(xml_text)


def parse_pytest_output(output: str) -> TestSummary | None:
    """Parse pytest's canonical summary footer (``N passed, M failed in X.XXs``)."""
    clean = strip_ansi(output)
    for line in reversed(clean.splitlines()):
        stripped = line.strip()
        if not stripped:
            continue
        match = _PYTEST_SUMMARY_LINE_RE.match(stripped)
        if match is None:
            continue

        body = match.group("body").strip()
        if body.lower() == "no tests ran":
            return TestSummary(status="parsed", method="pytest", passed=0, failed=0, skipped=0)

        parts = [p.strip() for p in body.split(",") if p.strip()]
        if not parts:
            continue

        passed = 0
        failed = 0
        skipped = 0
        saw_status = False
        valid = True

        for part in parts:
            tok = _PYTEST_TOKEN_RE.match(part)
            if tok is None:
                valid = False
                break
            count = int(tok.group("count"))
            kind = tok.group("kind")
            if kind in _PYTEST_STATUS_KINDS:
                saw_status = True
            if kind in ("passed", "xpassed"):
                passed += count
            elif kind in ("failed", "error", "errors"):
                failed += count
            elif kind in ("skipped", "xfailed"):
                skipped += count

        if valid and saw_status:
            return TestSummary(
                status="parsed",
                method="pytest",
                passed=passed,
                failed=failed,
                skipped=skipped,
            )

    return None


def parse_vitest_output(output: str) -> TestSummary | None:
    """Parse Vitest's ``Tests  N passed | M failed (T)`` summary line."""
    clean = strip_ansi(output)
    for line in reversed(clean.splitlines()):
        match = _VITEST_LINE_RE.match(line)
        if match is None:
            continue
        parts = [p.strip() for p in match.group("body").split("|") if p.strip()]
        if not parts:
            continue

        passed = 0
        failed = 0
        skipped = 0
        valid = True
        for part in parts:
            tok = _VITEST_TOKEN_RE.match(part)
            if tok is None:
                valid = False
                break
            count = int(tok.group("count"))
            kind = tok.group("kind")
            if kind == "passed":
                passed += count
            elif kind in ("failed", "error", "errors"):
                failed += count
            elif kind in ("skipped", "todo"):
                skipped += count

        if valid:
            return TestSummary(
                status="parsed",
                method="vitest",
                passed=passed,
                failed=failed,
                skipped=skipped,
            )
    return None


def parse_jest_output(output: str) -> TestSummary | None:
    """Parse Jest's ``Tests:  N failed, M passed, T total`` summary line."""
    clean = strip_ansi(output)
    for line in reversed(clean.splitlines()):
        match = _JEST_LINE_RE.match(line)
        if match is None:
            continue
        parts = [p.strip() for p in match.group("body").split(",") if p.strip()]
        if not parts:
            continue

        passed = 0
        failed = 0
        skipped = 0
        saw_total = False
        valid = True
        for part in parts:
            tok = _JEST_TOKEN_RE.match(part)
            if tok is None:
                valid = False
                break
            count = int(tok.group("count"))
            kind = tok.group("kind")
            if kind == "passed":
                passed += count
            elif kind == "failed":
                failed += count
            elif kind in ("skipped", "pending", "todo"):
                skipped += count
            elif kind == "total":
                saw_total = True

        if valid and saw_total:
            return TestSummary(
                status="parsed",
                method="jest",
                passed=passed,
                failed=failed,
                skipped=skipped,
            )
    return None


def parse_test_output(
    combined_output: str,
    *,
    junit_path: Path | None = None,
) -> TestSummary:
    """Parse test results in priority order (JUnit XML -> pytest -> vitest -> jest -> unparsed)."""
    if junit_path is not None:
        junit_res = parse_junit_file(junit_path)
        if junit_res is not None:
            return junit_res

    for parser in (parse_pytest_output, parse_vitest_output, parse_jest_output):
        parsed = parser(combined_output)
        if parsed is not None:
            return parsed

    return TestSummary.unparsed()
