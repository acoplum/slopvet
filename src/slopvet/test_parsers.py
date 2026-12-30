"""Honest test runner output parsers (JUnit XML, pytest, vitest, jest, go, cargo, bun).

Honest degradation invariant: if output does not strictly match a known runner
format, return ``status="unparsed"``, ``method="none"``, and ``None`` counts.
Never guess or fabricate test counts.
"""

from __future__ import annotations

import json
import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

TestSummaryStatus = Literal["parsed", "unparsed"]
TestParserMethod = Literal[
    "junit",
    "pytest",
    "vitest",
    "jest",
    "go-test-json",
    "cargo-test",
    "bun-test",
    "none",
]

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

_GO_TEST_ACTIONS: frozenset[str] = frozenset(
    {
        "start",
        "run",
        "pause",
        "cont",
        "bench",
        "output",
        "pass",
        "fail",
        "skip",
        "build-output",
        "build-fail",
    }
)

_CARGO_RUNNING_LINE_RE = re.compile(r"^\s*running\s+\d+\s+tests?\s*$")
_CARGO_COMPILE_ERROR_RE = re.compile(r"^\s*error:\s+could not compile\b")
_CARGO_RESULT_PREFIX_RE = re.compile(r"^\s*test result:\s*")
_CARGO_RESULT_LINE_RE = re.compile(
    r"^\s*test result:\s+(?P<status>ok|FAILED)\.\s+"
    r"(?P<passed>\d+)\s+passed;\s+"
    r"(?P<failed>\d+)\s+failed;\s+"
    r"(?P<ignored>\d+)\s+ignored;\s+"
    r"(?P<measured>\d+)\s+measured;\s+"
    r"(?P<filtered>\d+)\s+filtered out"
    r"(?:;\s+finished in\s+\d+(?:\.\d+)?s)?\s*$"
)

_BUN_RAN_LINE_RE = re.compile(
    r"^\s*Ran\s+(?P<total>\d+)\s+tests?\s+across\s+(?P<files>\d+)\s+files?\."
    r"(?:\s+\[(?:\d+(?:\.\d+)?(?:ns|us|\u00b5s|\u03bcs|ms|s)|\d+m\s+\d+(?:\.\d+)?s)\])?\s*$"
)
_BUN_COUNT_LINE_RE = re.compile(
    r"^\s*(?P<count>\d+)\s+(?P<kind>pass|fail|skip|todo|errors?|filtered out)\s*$"
)
_BUN_META_TOKEN_RE = re.compile(
    r"^(?:\d+\s+expect\(\)\s+calls?"
    r"|\d+\s+snapshots?(?:\s+(?:passed|failed|added|updated|removed|obsolete))?)$"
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


def parse_go_test_json_output(output: str) -> TestSummary | None:
    """Parse ``go test -json`` NDJSON events into ``TestSummary``.

    Counts terminal test-level events (non-empty ``"Test"`` with ``"Action"`` in
    ``{"pass", "fail", "skip"}``) without double-counting package-level summary
    events that omit ``"Test"``. Degrades honestly to ``None`` on truncated JSON,
    build failures, unfinished test runs, or streams with zero test-level events.
    """
    clean = strip_ansi(output)
    passed = 0
    failed = 0
    skipped = 0
    running_tests: dict[tuple[str, str], int] = {}
    started_packages: dict[str, int] = {}
    failed_packages: set[str] = set()
    packages_with_test_failures: set[str] = set()

    for raw_line in clean.splitlines():
        stripped = raw_line.strip()
        if not stripped or not stripped.startswith("{"):
            continue

        try:
            obj = json.loads(stripped)
        except json.JSONDecodeError:
            # Lines beginning with '{"' (or '{ "') that fail JSON decoding indicate
            # truncated/corrupted NDJSON output rather than plain-text stderr noise.
            if stripped[1:].lstrip().startswith('"'):
                return None
            continue

        if not isinstance(obj, dict):
            continue

        action = obj.get("Action")
        if not isinstance(action, str) or action not in _GO_TEST_ACTIONS:
            continue

        if action == "build-fail":
            return None
        if action == "build-output":
            continue

        pkg = obj.get("Package")
        if not isinstance(pkg, str) or not pkg.strip():
            continue

        time_val = obj.get("Time")
        if time_val is not None and not isinstance(time_val, str):
            return None
        elapsed_val = obj.get("Elapsed")
        if elapsed_val is not None and (
            isinstance(elapsed_val, bool) or not isinstance(elapsed_val, (int, float))
        ):
            return None
        output_val = obj.get("Output")
        if output_val is not None and not isinstance(output_val, str):
            return None
        failed_build = obj.get("FailedBuild")
        if isinstance(failed_build, str) and failed_build.strip():
            return None

        test_val = obj.get("Test")
        if test_val is not None and not isinstance(test_val, str):
            return None
        test_name = test_val.strip() if isinstance(test_val, str) else ""

        if not test_name:
            if action == "start":
                started_packages[pkg] = started_packages.get(pkg, 0) + 1
            elif action in ("pass", "fail", "skip"):
                if started_packages.get(pkg, 0) > 0:
                    started_packages[pkg] -= 1
                if action == "fail":
                    failed_packages.add(pkg)
            continue

        key = (pkg, test_name)
        if action == "run":
            running_tests[key] = running_tests.get(key, 0) + 1
        elif action == "pass":
            passed += 1
            if running_tests.get(key, 0) > 0:
                running_tests[key] -= 1
        elif action == "fail":
            failed += 1
            packages_with_test_failures.add(pkg)
            if running_tests.get(key, 0) > 0:
                running_tests[key] -= 1
        elif action == "skip":
            skipped += 1
            if running_tests.get(key, 0) > 0:
                running_tests[key] -= 1

    if passed == 0 and failed == 0 and skipped == 0:
        return None
    if any(count > 0 for count in running_tests.values()):
        return None
    if any(count > 0 for count in started_packages.values()):
        return None
    if failed_packages - packages_with_test_failures:
        return None

    return TestSummary(
        status="parsed",
        method="go-test-json",
        passed=passed,
        failed=failed,
        skipped=skipped,
    )


def parse_cargo_test_output(output: str) -> TestSummary | None:
    """Parse ``cargo test`` summary lines, summing across all test binaries and doc-tests."""
    clean = strip_ansi(output)
    passed = 0
    failed = 0
    skipped = 0
    matched_any = False
    pending_run = False

    for line in clean.splitlines():
        if _CARGO_COMPILE_ERROR_RE.match(line):
            return None
        if _CARGO_RUNNING_LINE_RE.match(line):
            pending_run = True
            continue

        if _CARGO_RESULT_PREFIX_RE.match(line):
            match = _CARGO_RESULT_LINE_RE.match(line)
            if match is None:
                return None

            status = match.group("status")
            run_passed = int(match.group("passed"))
            run_failed = int(match.group("failed"))
            run_ignored = int(match.group("ignored"))

            if (status == "ok" and run_failed > 0) or (status == "FAILED" and run_failed == 0):
                return None

            passed += run_passed
            failed += run_failed
            skipped += run_ignored
            matched_any = True
            pending_run = False

    if not matched_any or pending_run:
        return None

    return TestSummary(
        status="parsed",
        method="cargo-test",
        passed=passed,
        failed=failed,
        skipped=skipped,
    )


def _is_bun_meta_line(line: str) -> bool:
    parts = [part.strip() for part in line.split(",") if part.strip()]
    return bool(parts) and all(_BUN_META_TOKEN_RE.match(part) is not None for part in parts)


def parse_bun_test_output(output: str) -> TestSummary | None:
    """Parse ``bun test`` footer counts anchored by ``Ran N tests across M files.``."""
    clean = strip_ansi(output)
    lines = clean.splitlines()

    for idx in range(len(lines) - 1, -1, -1):
        ran_match = _BUN_RAN_LINE_RE.match(lines[idx])
        if ran_match is None:
            continue

        ran_total = int(ran_match.group("total"))
        counts: dict[str, int] = {}
        valid = True

        for j in range(idx - 1, -1, -1):
            line = lines[j]
            if not line.strip():
                break

            count_match = _BUN_COUNT_LINE_RE.match(line)
            if count_match is not None:
                raw_kind = count_match.group("kind")
                kind = "error" if raw_kind == "errors" else raw_kind
                if kind in counts:
                    valid = False
                    break
                counts[kind] = int(count_match.group("count"))
                continue

            if _is_bun_meta_line(line):
                continue

            break

        if not valid or "pass" not in counts or "fail" not in counts:
            continue

        raw_passed = counts["pass"]
        raw_failed = counts["fail"]
        raw_skipped = counts.get("skip", 0)
        raw_todo = counts.get("todo", 0)
        raw_errors = counts.get("error", 0)
        raw_filtered = counts.get("filtered out", 0)

        min_total = raw_passed + raw_failed
        max_total = min_total + raw_skipped + raw_todo + raw_filtered
        if not (min_total <= ran_total <= max_total):
            continue

        return TestSummary(
            status="parsed",
            method="bun-test",
            passed=raw_passed,
            failed=raw_failed + raw_errors,
            skipped=raw_skipped + raw_todo,
        )

    return None


def parse_test_output(
    combined_output: str,
    *,
    junit_path: Path | None = None,
) -> TestSummary:
    """Parse test results in priority order with honest degradation to ``unparsed``.

    Priority: JUnit XML -> pytest -> vitest -> jest -> go test -json -> cargo test -> bun test.
    """
    if junit_path is not None:
        junit_res = parse_junit_file(junit_path)
        if junit_res is not None:
            return junit_res

    for parser in (
        parse_pytest_output,
        parse_vitest_output,
        parse_jest_output,
        parse_go_test_json_output,
        parse_cargo_test_output,
        parse_bun_test_output,
    ):
        parsed = parser(combined_output)
        if parsed is not None:
            return parsed

    return TestSummary.unparsed()
