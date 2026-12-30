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


class _RejectedType:
    """Sentinel indicating a runner signature was detected, but counts were rejected."""

    def __repr__(self) -> str:
        return "_REJECTED"


_REJECTED = _RejectedType()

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

_CARGO_RUNNER_HEADER_RE = re.compile(
    r"^\s*Running\s+\S+(?:\s+\S+)?\s+\([^)]*target[/\\][^)]*\)\s*$"
)
_CARGO_RUNNING_LINE_RE = re.compile(r"^\s*running\s+(?P<count>\d+)\s+tests?\s*$")
_CARGO_COMPILE_ERROR_RE = re.compile(r"^\s*error:\s+could not compile\b")
_CARGO_ABORT_ERROR_RE = re.compile(r"^\s*(?:error:\s+)?process didn't exit successfully:")
_CARGO_TEST_FAILED_RE = re.compile(r"^\s*error:\s+(?:test|doctest) failed\b")
_CARGO_TARGETS_FAILED_RE = re.compile(r"^\s*error:\s+(?P<count>\d+)\s+targets?\s+failed\b")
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

_BUN_HEADER_LINE_RE = re.compile(
    r"^\s*bun test v\d+\.\d+(?:\.\d+)?(?:-[A-Za-z0-9._-]+)?(?:\s+\([^)]+\))?\s*$"
)
_BUN_BAILED_OUT_RE = re.compile(r"^\s*Bailed out after\s+\d+\s+failures?\b")
_BUN_RAN_PREFIX_RE = re.compile(r"^\s*Ran\s+\d+\s+tests?\s+across\s+\d+\s+files?\.")
_BUN_RAN_LINE_RE = re.compile(
    r"^\s*Ran\s+(?P<total>\d+)\s+tests?\s+across\s+(?P<files>\d+)\s+files?\."
    r"(?:\s+\[(?:\d+(?:\.\d+)?(?:ns|us|\u00b5s|\u03bcs|ms|s)|\d+m\s+\d+(?:\.\d+)?s)\])?\s*$"
)
_BUN_COUNT_LINE_RE = re.compile(
    r"^\s*(?P<count>\d+)\s+(?P<kind>pass|fail|skip|todo|errors?|filtered out)\s*$"
)
_BUN_SNAPSHOTS_LINE_RE = re.compile(r"^\s*snapshots:\s*(?P<body>.+?)\s*$")
_BUN_SNAPSHOT_PART_RE = re.compile(
    r"^[+-]?(?P<count>\d+)\s+"
    r"(?P<kind>passed|failed|added|updated|removed|obsolete|unchecked)$"
)
_BUN_META_TOKEN_RE = re.compile(
    r"^(?:\d+\s+expect\(\)\s+calls?"
    r"|[+-]?(?P<snap_count>\d+)\s+snapshots?"
    r"(?:\s+(?P<snap_kind>passed|failed|added|updated|removed|obsolete|unchecked))?)$"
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


def _is_go_benchmark_name(test_name: str) -> bool:
    """Return True when ``test_name`` is a Go ``Benchmark*`` (or sub-benchmark) name."""
    top = test_name.split("/", 1)[0]
    if not top.startswith("Benchmark"):
        return False
    return len(top) == len("Benchmark") or not top[len("Benchmark")].islower()


def _parse_go_test_json_outcome(output: str) -> TestSummary | _RejectedType | None:
    clean = strip_ansi(output)
    passed = 0
    failed = 0
    skipped = 0
    saw_go_signature = False
    saw_truncated_json_obj = False
    running_tests: dict[tuple[str, str], int] = {}
    started_packages: dict[str, int] = {}
    completed_packages: set[str] = set()
    packages_with_tests: set[str] = set()
    failed_packages: set[str] = set()
    packages_with_test_failures: set[str] = set()

    for raw_line in clean.splitlines():
        stripped = raw_line.strip()
        if not stripped or not stripped.startswith("{"):
            continue

        try:
            obj = json.loads(stripped)
        except json.JSONDecodeError:
            if stripped[1:].lstrip().startswith('"'):
                if saw_go_signature or '"Action"' in stripped or '"Package"' in stripped:
                    return _REJECTED
                saw_truncated_json_obj = True
                continue
            # A truncated line starting with `{` (e.g. a lone `{`) after valid Go JSON
            # events indicates a mid-line stream cut rather than a `{struct}` debug print.
            if saw_go_signature and not stripped.endswith("}"):
                return _REJECTED
            continue

        if not isinstance(obj, dict):
            continue

        action = obj.get("Action")
        if not isinstance(action, str) or action not in _GO_TEST_ACTIONS:
            continue

        if action == "build-fail":
            return _REJECTED
        if action == "build-output":
            saw_go_signature = True
            continue

        pkg = obj.get("Package")
        if not isinstance(pkg, str) or not pkg.strip():
            continue

        saw_go_signature = True
        if saw_truncated_json_obj:
            return _REJECTED

        time_val = obj.get("Time")
        if time_val is not None and not isinstance(time_val, str):
            return _REJECTED
        elapsed_val = obj.get("Elapsed")
        if elapsed_val is not None and (
            isinstance(elapsed_val, bool) or not isinstance(elapsed_val, (int, float))
        ):
            return _REJECTED
        output_val = obj.get("Output")
        if output_val is not None and not isinstance(output_val, str):
            return _REJECTED
        failed_build = obj.get("FailedBuild")
        if isinstance(failed_build, str) and failed_build.strip():
            return _REJECTED

        test_val = obj.get("Test")
        if test_val is not None and not isinstance(test_val, str):
            return _REJECTED
        test_name = test_val.strip() if isinstance(test_val, str) else ""

        if not test_name:
            if action == "start":
                started_packages[pkg] = started_packages.get(pkg, 0) + 1
            elif action in ("pass", "fail", "skip"):
                completed_packages.add(pkg)
                if started_packages.get(pkg, 0) > 0:
                    started_packages[pkg] -= 1
                if action == "fail":
                    failed_packages.add(pkg)
            continue

        key = (pkg, test_name)
        is_bench = _is_go_benchmark_name(test_name)
        if action == "run":
            # Go benchmarks under `go test -json -bench=.` emit `run`/`output` without
            # terminal `pass` events, so only track non-benchmark runs for truncation.
            if not is_bench:
                packages_with_tests.add(pkg)
                running_tests[key] = running_tests.get(key, 0) + 1
        elif action == "pass":
            packages_with_tests.add(pkg)
            passed += 1
            if running_tests.get(key, 0) > 0:
                running_tests[key] -= 1
        elif action == "fail":
            packages_with_tests.add(pkg)
            failed += 1
            packages_with_test_failures.add(pkg)
            if running_tests.get(key, 0) > 0:
                running_tests[key] -= 1
        elif action == "skip":
            packages_with_tests.add(pkg)
            skipped += 1
            if running_tests.get(key, 0) > 0:
                running_tests[key] -= 1

    if not saw_go_signature:
        return None
    if passed == 0 and failed == 0 and skipped == 0:
        return _REJECTED
    if not completed_packages or not packages_with_tests.issubset(completed_packages):
        return _REJECTED
    if any(count > 0 for count in running_tests.values()):
        return _REJECTED
    if any(count > 0 for count in started_packages.values()):
        return _REJECTED
    if failed_packages - packages_with_test_failures:
        return _REJECTED

    return TestSummary(
        status="parsed",
        method="go-test-json",
        passed=passed,
        failed=failed,
        skipped=skipped,
    )


def parse_go_test_json_output(output: str) -> TestSummary | None:
    """Parse ``go test -json`` NDJSON events into ``TestSummary``.

    Counts terminal test-level events (non-empty ``"Test"`` with ``"Action"`` in
    ``{"pass", "fail", "skip"}``) without double-counting package-level summary
    events that omit ``"Test"``. Parent tests and ``t.Run`` subtests are each
    counted as individual test events. Degrades honestly to ``None`` on
    truncated JSON, build failures, unfinished non-benchmark test runs, missing
    terminal package events, or streams with zero test-level events.
    """
    outcome = _parse_go_test_json_outcome(output)
    return outcome if isinstance(outcome, TestSummary) else None


def _parse_cargo_test_outcome(output: str) -> TestSummary | _RejectedType | None:
    clean = strip_ansi(output)
    passed = 0
    failed = 0
    skipped = 0
    matched_any = False
    saw_cargo_signature = False
    pending_expected: int | None = None
    failed_runs = 0
    saw_test_failed_marker = False
    reported_failed_targets: int | None = None

    for line in clean.splitlines():
        if _CARGO_COMPILE_ERROR_RE.match(line) or _CARGO_ABORT_ERROR_RE.match(line):
            return _REJECTED

        if _CARGO_RUNNER_HEADER_RE.match(line):
            saw_cargo_signature = True
            continue

        if _CARGO_TEST_FAILED_RE.match(line):
            saw_cargo_signature = True
            saw_test_failed_marker = True
            continue

        targets_match = _CARGO_TARGETS_FAILED_RE.match(line)
        if targets_match is not None:
            saw_cargo_signature = True
            reported_failed_targets = int(targets_match.group("count"))
            continue

        run_match = _CARGO_RUNNING_LINE_RE.match(line)
        if run_match is not None:
            saw_cargo_signature = True
            # A new `running N tests` before the previous binary printed `test result:`
            # means the previous binary aborted or crashed (e.g. under `--no-fail-fast`).
            if pending_expected is not None:
                return _REJECTED
            pending_expected = int(run_match.group("count"))
            continue

        if _CARGO_RESULT_PREFIX_RE.match(line):
            saw_cargo_signature = True
            if pending_expected is None:
                return _REJECTED
            match = _CARGO_RESULT_LINE_RE.match(line)
            if match is None:
                return _REJECTED

            status = match.group("status")
            run_passed = int(match.group("passed"))
            run_failed = int(match.group("failed"))
            run_ignored = int(match.group("ignored"))
            run_measured = int(match.group("measured"))

            if (status == "ok" and run_failed > 0) or (status == "FAILED" and run_failed == 0):
                return _REJECTED

            # In libtest, `running N tests` equals passed + failed + ignored + measured
            # (filtered-out tests are excluded from N).
            if run_passed + run_failed + run_ignored + run_measured != pending_expected:
                return _REJECTED

            passed += run_passed
            failed += run_failed
            skipped += run_ignored
            if status == "FAILED":
                failed_runs += 1
            matched_any = True
            pending_expected = None

    if not saw_cargo_signature:
        return None
    if not matched_any or pending_expected is not None:
        return _REJECTED
    if saw_test_failed_marker and failed == 0:
        return _REJECTED
    if reported_failed_targets is not None and reported_failed_targets != failed_runs:
        return _REJECTED

    return TestSummary(
        status="parsed",
        method="cargo-test",
        passed=passed,
        failed=failed,
        skipped=skipped,
    )


def parse_cargo_test_output(output: str) -> TestSummary | None:
    """Parse ``cargo test`` summary lines strictly paired 1-to-1 with ``running N tests``."""
    outcome = _parse_cargo_test_outcome(output)
    return outcome if isinstance(outcome, TestSummary) else None


def _classify_bun_meta_line(line: str) -> Literal["meta", "snapshot_failed", "other"]:
    snap_line = _BUN_SNAPSHOTS_LINE_RE.match(line)
    if snap_line is not None:
        parts = [part.strip() for part in snap_line.group("body").split(",") if part.strip()]
        if not parts:
            return "other"
        has_failed = False
        for part in parts:
            pm = _BUN_SNAPSHOT_PART_RE.match(part)
            if pm is None:
                return "other"
            if pm.group("kind") == "failed" and int(pm.group("count")) > 0:
                has_failed = True
        return "snapshot_failed" if has_failed else "meta"

    parts = [part.strip() for part in line.split(",") if part.strip()]
    if not parts:
        return "other"
    has_failed = False
    for part in parts:
        tm = _BUN_META_TOKEN_RE.match(part)
        if tm is None:
            return "other"
        if tm.group("snap_kind") == "failed" and int(tm.group("snap_count")) > 0:
            has_failed = True
    return "snapshot_failed" if has_failed else "meta"


def _parse_bun_footer_block(
    lines: list[str],
    ran_idx: int,
    min_idx: int,
) -> tuple[int, int, int] | None:
    ran_match = _BUN_RAN_LINE_RE.match(lines[ran_idx])
    if ran_match is None:
        return None

    ran_total = int(ran_match.group("total"))
    counts: dict[str, int] = {}
    saw_snapshot_failed = False

    for j in range(ran_idx - 1, min_idx - 1, -1):
        line = lines[j]
        if not line.strip():
            break

        count_match = _BUN_COUNT_LINE_RE.match(line)
        if count_match is not None:
            raw_kind = count_match.group("kind")
            kind = "error" if raw_kind == "errors" else raw_kind
            if kind in counts:
                return None
            counts[kind] = int(count_match.group("count"))
            continue

        meta_kind = _classify_bun_meta_line(line)
        if meta_kind == "meta":
            continue
        if meta_kind == "snapshot_failed":
            saw_snapshot_failed = True
            continue

        break

    if "pass" not in counts or "fail" not in counts:
        return None

    raw_passed = counts["pass"]
    raw_failed = counts["fail"]
    raw_skipped = counts.get("skip", 0)
    raw_todo = counts.get("todo", 0)
    raw_errors = counts.get("error", 0)
    raw_filtered = counts.get("filtered out", 0)

    # In Bun, `N error` indicates errors outside test() (e.g. module/describe top-level
    # throws) where tests in that block/module may never have executed -> degrade honestly.
    if raw_errors > 0:
        return None

    # Never report a false green when Bun reported snapshot failures with 0 failed tests.
    if saw_snapshot_failed and raw_failed == 0:
        return None

    min_total = raw_passed + raw_failed
    max_total = min_total + raw_skipped + raw_todo + raw_filtered
    if not (min_total <= ran_total <= max_total):
        return None

    return raw_passed, raw_failed, raw_skipped + raw_todo


def _parse_bun_test_outcome(output: str) -> TestSummary | _RejectedType | None:
    clean = strip_ansi(output)
    lines = clean.splitlines()

    header_indices = [
        idx for idx, line in enumerate(lines) if _BUN_HEADER_LINE_RE.match(line) is not None
    ]
    ran_indices = [
        idx for idx, line in enumerate(lines) if _BUN_RAN_PREFIX_RE.match(line) is not None
    ]
    has_bailout = any(_BUN_BAILED_OUT_RE.match(line) is not None for line in lines)

    if not header_indices and not ran_indices and not has_bailout:
        return None
    if has_bailout or not ran_indices:
        return _REJECTED

    total_passed = 0
    total_failed = 0
    total_skipped = 0

    if header_indices:
        # Every `bun test vX.Y` header must pair strictly 1-to-1 with a following
        # `Ran ...` footer before the next header so aborted runs never go unnoticed.
        if len(header_indices) != len(ran_indices):
            return _REJECTED
        for k, (hdr_idx, ran_idx) in enumerate(zip(header_indices, ran_indices, strict=True)):
            if ran_idx <= hdr_idx:
                return _REJECTED
            if k + 1 < len(header_indices) and ran_idx >= header_indices[k + 1]:
                return _REJECTED
            block = _parse_bun_footer_block(lines, ran_idx, hdr_idx + 1)
            if block is None:
                return _REJECTED
            p, f, s = block
            total_passed += p
            total_failed += f
            total_skipped += s
    else:
        # Without `bun test vX.Y` headers, multiple `Ran ...` footers cannot be safely
        # paired (e.g. a printed footer followed by an aborted tail) -> reject honestly.
        if len(ran_indices) != 1:
            return _REJECTED
        block = _parse_bun_footer_block(lines, ran_indices[0], 0)
        if block is None:
            return _REJECTED
        total_passed, total_failed, total_skipped = block

    return TestSummary(
        status="parsed",
        method="bun-test",
        passed=total_passed,
        failed=total_failed,
        skipped=total_skipped,
    )


def parse_bun_test_output(output: str) -> TestSummary | None:
    """Parse ``bun test`` footer block(s) anchored by ``Ran N tests across M files.``."""
    outcome = _parse_bun_test_outcome(output)
    return outcome if isinstance(outcome, TestSummary) else None


def parse_test_output(
    combined_output: str,
    *,
    junit_path: Path | None = None,
) -> TestSummary:
    """Parse test results with explicit JUnit XML priority and multi-runner ambiguity checks.

    When ``junit_path`` yields a valid JUnit XML summary, it is authoritative.
    Otherwise all stdout/stderr parsers (pytest, vitest, jest, go test -json,
    cargo test, bun test) are evaluated. If any runner signature is detected
    but rejected (aborted, truncated, build/harness error, or malformed) or if
    more than one distinct runner matches, degrade honestly to ``unparsed``.
    """
    if junit_path is not None:
        junit_res = parse_junit_file(junit_path)
        if junit_res is not None:
            return junit_res

    matches: list[TestSummary] = []
    for parser in (
        parse_pytest_output,
        parse_vitest_output,
        parse_jest_output,
        _parse_go_test_json_outcome,
        _parse_cargo_test_outcome,
        _parse_bun_test_outcome,
    ):
        outcome = parser(combined_output)
        if outcome is _REJECTED:
            return TestSummary.unparsed()
        if isinstance(outcome, TestSummary):
            matches.append(outcome)

    if len(matches) == 1:
        return matches[0]

    return TestSummary.unparsed()
