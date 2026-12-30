"""Unit and integration tests for Go, Cargo, and Bun test-runner parsers."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from slopvet.receipt import stamp_proof
from slopvet.test_parsers import (
    parse_bun_test_output,
    parse_cargo_test_output,
    parse_go_test_json_output,
    parse_test_output,
)


def _ndjson(*events: dict[str, object]) -> str:
    return "\n".join(json.dumps(ev) for ev in events) + "\n"


# ---- go test -json ----


def test_parse_go_test_json_passing_single_package_no_package_double_count() -> None:
    pkg = "example.com/math"
    ts = "2026-01-01T10:00:00Z"
    out = _ndjson(
        {"Time": ts, "Action": "start", "Package": pkg},
        {"Time": ts, "Action": "run", "Package": pkg, "Test": "TestAdd"},
        {
            "Time": ts,
            "Action": "output",
            "Package": pkg,
            "Test": "TestAdd",
            "Output": "=== RUN   TestAdd\n",
        },
        {"Time": ts, "Action": "pass", "Package": pkg, "Test": "TestAdd", "Elapsed": 0.01},
        {"Time": ts, "Action": "run", "Package": pkg, "Test": "TestSub"},
        {"Time": ts, "Action": "pass", "Package": pkg, "Test": "TestSub", "Elapsed": 0.0},
        {"Time": ts, "Action": "pass", "Package": pkg, "Elapsed": 0.02},
    )
    res = parse_go_test_json_output(out)
    assert res is not None
    assert res.to_dict() == {
        "status": "parsed",
        "method": "go-test-json",
        "passed": 2,
        "failed": 0,
        "skipped": 0,
    }
    assert parse_test_output(out) == res


def test_parse_go_test_json_multi_package_pass_fail_skip_and_parallel() -> None:
    pkg_a = "example.com/pkg/a"
    pkg_b = "example.com/pkg/b"
    pkg_empty = "example.com/pkg/empty"
    out = _ndjson(
        {"Action": "start", "Package": pkg_a},
        {"Action": "start", "Package": pkg_b},
        {"Action": "run", "Package": pkg_a, "Test": "TestSharedName"},
        {"Action": "pause", "Package": pkg_a, "Test": "TestSharedName"},
        {"Action": "run", "Package": pkg_b, "Test": "TestSharedName"},
        {"Action": "run", "Package": pkg_a, "Test": "TestSkipped"},
        {"Action": "skip", "Package": pkg_a, "Test": "TestSkipped", "Elapsed": 0.0},
        {"Action": "cont", "Package": pkg_a, "Test": "TestSharedName"},
        {"Action": "pass", "Package": pkg_a, "Test": "TestSharedName", "Elapsed": 0.01},
        {"Action": "pass", "Package": pkg_a, "Elapsed": 0.02},
        {"Action": "fail", "Package": pkg_b, "Test": "TestSharedName", "Elapsed": 0.03},
        {"Action": "fail", "Package": pkg_b, "Elapsed": 0.04},
        # Empty package with no test files emits only package-level skip
        {
            "Action": "output",
            "Package": pkg_empty,
            "Output": f"?\t{pkg_empty}\t[no test files]\n",
        },
        {"Action": "skip", "Package": pkg_empty, "Elapsed": 0.0},
    )
    res = parse_go_test_json_output(out)
    assert res is not None
    assert res.to_dict() == {
        "status": "parsed",
        "method": "go-test-json",
        "passed": 1,
        "failed": 1,
        "skipped": 1,
    }


def test_parse_go_test_json_subtests_and_repeated_count() -> None:
    pkg = "example.com/math"
    out = _ndjson(
        {"Action": "run", "Package": pkg, "Test": "TestTable"},
        {"Action": "run", "Package": pkg, "Test": "TestTable/case_1"},
        {"Action": "pass", "Package": pkg, "Test": "TestTable/case_1", "Elapsed": 0.0},
        {"Action": "run", "Package": pkg, "Test": "TestTable/case_2"},
        {"Action": "skip", "Package": pkg, "Test": "TestTable/case_2", "Elapsed": 0.0},
        {"Action": "pass", "Package": pkg, "Test": "TestTable", "Elapsed": 0.01},
        # -count=2 re-runs the same test name cleanly
        {"Action": "run", "Package": pkg, "Test": "TestQuick"},
        {"Action": "pass", "Package": pkg, "Test": "TestQuick", "Elapsed": 0.0},
        {"Action": "run", "Package": pkg, "Test": "TestQuick"},
        {"Action": "pass", "Package": pkg, "Test": "TestQuick", "Elapsed": 0.0},
        {"Action": "pass", "Package": pkg, "Elapsed": 0.02},
    )
    res = parse_go_test_json_output(out)
    assert res is not None
    assert res.passed == 4
    assert res.failed == 0
    assert res.skipped == 1


def test_parse_go_test_json_with_benchmarks_does_not_discard_suite() -> None:
    pkg = "example.com/math"
    out = _ndjson(
        {"Action": "start", "Package": pkg},
        {"Action": "run", "Package": pkg, "Test": "TestAdd"},
        {"Action": "pass", "Package": pkg, "Test": "TestAdd", "Elapsed": 0.0},
        {"Action": "run", "Package": pkg, "Test": "TestSub"},
        {"Action": "skip", "Package": pkg, "Test": "TestSub", "Elapsed": 0.0},
        # `go test -json -bench=.` emits run/output for Benchmark* without terminal pass
        {"Action": "run", "Package": pkg, "Test": "BenchmarkAdd"},
        {
            "Action": "output",
            "Package": pkg,
            "Test": "BenchmarkAdd",
            "Output": "BenchmarkAdd-8   \t100000000\t10.2 ns/op\n",
        },
        {"Action": "run", "Package": pkg, "Test": "BenchmarkAdd/small"},
        {
            "Action": "output",
            "Package": pkg,
            "Test": "BenchmarkAdd/small",
            "Output": "BenchmarkAdd/small-8   \t200000000\t5.1 ns/op\n",
        },
        {"Action": "pass", "Package": pkg, "Elapsed": 1.23},
    )
    res = parse_go_test_json_output(out)
    assert res is not None
    assert res.to_dict() == {
        "status": "parsed",
        "method": "go-test-json",
        "passed": 1,
        "failed": 0,
        "skipped": 1,
    }
    assert parse_test_output(out) == res


def test_parse_go_test_json_ignores_stderr_noise_and_unrelated_json() -> None:
    out = (
        "go: downloading golang.org/x/sys v0.20.0\n"
        '{"level":"info","msg":"startup"}\n'
        "{debug struct print}\n"
        + _ndjson(
            {"Action": "run", "Package": "example.com/a", "Test": "TestOne"},
            {"Action": "pass", "Package": "example.com/a", "Test": "TestOne", "Elapsed": 0.01},
            {"Action": "pass", "Package": "example.com/a", "Elapsed": 0.02},
        )
    )
    res = parse_go_test_json_output(out)
    assert res is not None
    assert res.passed == 1
    assert res.failed == 0
    assert res.skipped == 0


@pytest.mark.parametrize(
    "bad_output",
    [
        # Plain go test output without -json
        "=== RUN   TestAdd\n--- PASS: TestAdd (0.00s)\nPASS\nok  \texample.com/math\t0.002s\n",
        # Package-level events only (no test-level evidence)
        _ndjson(
            {"Action": "start", "Package": "example.com/a"},
            {"Action": "pass", "Package": "example.com/a", "Elapsed": 0.01},
        ),
        # Truncated JSON line
        '{"Action":"run","Package":"example.com/a","Test":"TestOne"}\n'
        '{"Action":"pass","Package":"example.com/a","Test":"TestOne"\n',
        # Truncated stream: test finished, but no terminal package event emitted
        _ndjson(
            {"Action": "run", "Package": "example.com/a", "Test": "TestOne"},
            {"Action": "pass", "Package": "example.com/a", "Test": "TestOne", "Elapsed": 0.01},
        ),
        # Truncated multi-package stream: pkg a finished, pkg b cut off before package event
        _ndjson(
            {"Action": "run", "Package": "example.com/a", "Test": "TestOne"},
            {"Action": "pass", "Package": "example.com/a", "Test": "TestOne"},
            {"Action": "pass", "Package": "example.com/a"},
            {"Action": "run", "Package": "example.com/b", "Test": "TestTwo"},
            {"Action": "pass", "Package": "example.com/b", "Test": "TestTwo"},
        ),
        # Truncated stream: test started with run but never finished
        _ndjson(
            {"Action": "run", "Package": "example.com/a", "Test": "TestOne"},
            {"Action": "pass", "Package": "example.com/a", "Test": "TestOne"},
            {"Action": "run", "Package": "example.com/a", "Test": "TestHung"},
            {"Action": "pass", "Package": "example.com/a"},
        ),
        # Truncated stream: second package started but never finished
        _ndjson(
            {"Action": "start", "Package": "example.com/a"},
            {"Action": "run", "Package": "example.com/a", "Test": "TestOne"},
            {"Action": "pass", "Package": "example.com/a", "Test": "TestOne"},
            {"Action": "pass", "Package": "example.com/a"},
            {"Action": "start", "Package": "example.com/b"},
        ),
        # Build failure (Go 1.24 build-fail)
        _ndjson(
            {"Action": "pass", "Package": "example.com/a", "Test": "TestOne"},
            {"Action": "pass", "Package": "example.com/a"},
            {"Action": "build-fail", "ImportPath": "example.com/b"},
        ),
        # FailedBuild field on package fail
        _ndjson(
            {"Action": "pass", "Package": "example.com/a", "Test": "TestOne"},
            {"Action": "pass", "Package": "example.com/a"},
            {"Action": "fail", "Package": "example.com/b", "FailedBuild": "example.com/b"},
        ),
        # Package failed (e.g. panic or TestMain os.Exit(1)) without any test-level failure
        _ndjson(
            {"Action": "run", "Package": "example.com/a", "Test": "TestOne"},
            {"Action": "pass", "Package": "example.com/a", "Test": "TestOne"},
            {"Action": "pass", "Package": "example.com/a"},
            {"Action": "fail", "Package": "example.com/b", "Elapsed": 0.01},
        ),
        # Benchmarks only (zero tests)
        _ndjson(
            {"Action": "start", "Package": "example.com/a"},
            {"Action": "run", "Package": "example.com/a", "Test": "BenchmarkAdd"},
            {"Action": "pass", "Package": "example.com/a", "Elapsed": 1.0},
        ),
        # Arbitrary JSON missing Package or invalid field types
        _ndjson({"Action": "pass", "Test": "TestFake"}),
        _ndjson({"Action": "pass", "Package": "example.com/a", "Test": 123}),
        _ndjson({"Action": "pass", "Package": "example.com/a", "Test": "TestX", "Elapsed": True}),
        # Non-Go NDJSON logs
        _ndjson({"event": "pass", "name": "TestFake"}),
    ],
)
def test_parse_go_test_json_unparsed_on_malformed_or_ambiguous(bad_output: str) -> None:
    assert parse_go_test_json_output(bad_output) is None
    assert parse_test_output(bad_output).to_dict() == {
        "status": "unparsed",
        "method": "none",
        "passed": None,
        "failed": None,
        "skipped": None,
    }


# ---- cargo test ----


def test_parse_cargo_test_single_binary_passing_filtered_and_ansi() -> None:
    summary = (
        "test result: \x1b[32mok\x1b[0m. "
        "3 passed; 0 failed; 1 ignored; 0 measured; 2 filtered out; finished in 0.00s"
    )
    out = (
        "   Compiling demo v0.1.0 (/workspace/demo)\n"
        "    Finished `test` profile [unoptimized + debuginfo] target(s) in 0.42s\n"
        "     Running unittests src/lib.rs (target/debug/deps/demo-1234abcd)\n\n"
        "running 4 tests\n"
        "test math::add ... ok\n"
        "test math::sub ... ok\n"
        "test math::mul ... ok\n"
        "test math::slow ... ignored\n\n"
        f"{summary}\n"
    )
    res = parse_cargo_test_output(out)
    assert res is not None
    assert res.to_dict() == {
        "status": "parsed",
        "method": "cargo-test",
        "passed": 3,
        "failed": 0,
        "skipped": 1,
    }
    assert parse_test_output(out) == res


def test_parse_cargo_test_multi_binary_integration_and_doctests_with_failures() -> None:
    out = """
     Running unittests src/lib.rs (target/debug/deps/mycrate-aaa111)

running 5 tests
test a ... ok
test b ... ok
test c ... ok
test d ... ignored
test e ... FAILED

failures:
    e

test result: FAILED. 3 passed; 1 failed; 1 ignored; 0 measured; 0 filtered out; finished in 0.02s

     Running tests/integration.rs (target/debug/deps/integration-bbb222)

running 2 tests
test it_one ... ok
test it_two ... ok

test result: ok. 2 passed; 0 failed; 0 ignored; 0 measured; 0 filtered out; finished in 0.01s

   Doc-tests mycrate

running 2 tests
test src/lib.rs - add (line 4) ... ok
test src/lib.rs - sub (line 12) ... ignored

test result: ok. 1 passed; 0 failed; 1 ignored; 0 measured; 0 filtered out; finished in 0.14s
error: test failed, to rerun pass `--lib`
error: 1 target failed:
    `--lib`
"""
    res = parse_cargo_test_output(out)
    assert res is not None
    assert res.to_dict() == {
        "status": "parsed",
        "method": "cargo-test",
        "passed": 6,
        "failed": 1,
        "skipped": 2,
    }
    assert parse_test_output(out) == res


def test_parse_cargo_test_legacy_format_without_finished_duration_and_zero_tests() -> None:
    legacy = (
        "running 5 tests\n"
        "test result: ok. 4 passed; 0 failed; 0 ignored; 1 measured; 0 filtered out\n"
    )
    res = parse_cargo_test_output(legacy)
    assert res is not None
    assert res.passed == 4 and res.failed == 0 and res.skipped == 0

    zero = (
        "running 0 tests\n\n"
        "test result: ok. 0 passed; 0 failed; 0 ignored; 0 measured; "
        "0 filtered out; finished in 0.00s\n"
    )
    res_zero = parse_cargo_test_output(zero)
    assert res_zero is not None
    assert res_zero.passed == 0 and res_zero.failed == 0 and res_zero.skipped == 0


@pytest.mark.parametrize(
    "bad_output",
    [
        # Stray `test result:` line in arbitrary log without `running N tests` header
        "test result: ok. 42 passed; 0 failed; 0 ignored; 0 measured; 0 filtered out\n",
        # Spoofed `println!("test result: ...")` inside failing test stdout (mismatched count)
        (
            "running 1 test\n"
            "test spoof ... FAILED\n\n"
            "failures:\n\n"
            "---- spoof stdout ----\n"
            "test result: ok. 500 passed; 0 failed; 0 ignored; 0 measured; 0 filtered out\n"
            "thread 'spoof' panicked at src/lib.rs:5:1:\nboom\n\n"
            "failures:\n    spoof\n\n"
            "test result: FAILED. 0 passed; 1 failed; 0 ignored; 0 measured; "
            "4 filtered out; finished in 0.00s\n"
            "error: test failed, to rerun pass `-p a --lib`\n"
        ),
        # Spoofed `println!("test result: ...")` matching N=1 followed by real test result
        (
            "running 1 test\n"
            "test spoof ... FAILED\n"
            "---- spoof stdout ----\n"
            "test result: ok. 1 passed; 0 failed; 0 ignored; 0 measured; 0 filtered out\n"
            "test result: FAILED. 0 passed; 1 failed; 0 ignored; 0 measured; "
            "0 filtered out; finished in 0.00s\n"
        ),
        # Aborted crate `d` BEFORE passing crate `a` under `--no-fail-fast`
        (
            "running 1 test\n"
            "running 4 tests\n"
            "test result: ok. 3 passed; 0 failed; 1 ignored; 0 measured; "
            "0 filtered out; finished in 0.00s\n"
            "error: test failed, to rerun pass `-p d --lib`\n"
            "Caused by:\n"
            "  process didn't exit successfully: `target/debug/deps/d-abc` (signal: 6, SIGABRT)\n"
            "error: 1 target failed:\n    `-p d --lib`\n"
        ),
        # Passing crate `a` BEFORE aborted crate `d` under `--no-fail-fast`
        (
            "running 2 tests\n"
            "test result: ok. 1 passed; 0 failed; 1 ignored; 0 measured; "
            "0 filtered out; finished in 0.00s\n"
            "running 1 test\n"
            "error: test failed, to rerun pass `-p d --lib`\n"
            "Caused by:\n"
            "  process didn't exit successfully: `target/debug/deps/d-abc` (signal: 6, SIGABRT)\n"
            "error: 1 target failed:\n    `-p d --lib`\n"
        ),
        # `harness = false` target exiting 1 alongside passing unit/doc tests
        (
            "running 2 tests\n"
            "test result: ok. 1 passed; 0 failed; 1 ignored; 0 measured; "
            "0 filtered out; finished in 0.00s\n"
            "running 0 tests\n"
            "test result: ok. 0 passed; 0 failed; 0 ignored; 0 measured; "
            "0 filtered out; finished in 0.00s\n"
            "error: test failed, to rerun pass `-p a --test custom_harness`\n"
            "Caused by:\n"
            "  process didn't exit successfully: `target/debug/deps/custom_harness` "
            "(exit status: 1)\n"
            "error: 1 target failed:\n    `-p a --test custom_harness`\n"
        ),
        # `harness = false` error marker without `Caused by` line and zero libtest failures
        (
            "running 0 tests\n"
            "test result: ok. 0 passed; 0 failed; 0 ignored; 0 measured; "
            "0 filtered out; finished in 0.00s\n"
            "error: test failed, to rerun pass `--test custom_harness`\n"
        ),
        # Compilation error with no test results
        "error[E0425]: cannot find value `x`\nerror: could not compile `demo` (lib test)\n",
        # Partial workspace failure where second crate failed to compile
        (
            "running 2 tests\n"
            "test result: ok. 2 passed; 0 failed; 0 ignored; 0 measured; "
            "0 filtered out; finished in 0.00s\n"
            "error: could not compile `other_crate` (lib test)\n"
        ),
        # Truncated / crashed second binary (running header with no test result line)
        (
            "running 2 tests\n"
            "test result: ok. 2 passed; 0 failed; 0 ignored; 0 measured; "
            "0 filtered out; finished in 0.00s\n"
            "running 3 tests\n"
            "test x ... ok\n"
        ),
        # Malformed summary line
        "running 3 tests\ntest result: ok. 3 passed; 0 failed\n",
        # Contradictory ok with nonzero failed
        (
            "running 4 tests\n"
            "test result: ok. 3 passed; 1 failed; 0 ignored; 0 measured; "
            "0 filtered out; finished in 0.00s\n"
        ),
        # Contradictory FAILED with zero failed
        (
            "running 3 tests\n"
            "test result: FAILED. 3 passed; 0 failed; 0 ignored; 0 measured; "
            "0 filtered out; finished in 0.00s\n"
        ),
        # cargo test -- --list
        "math::add: test\n1 test, 0 benchmarks\n",
    ],
)
def test_parse_cargo_test_unparsed_on_malformed_or_truncated(bad_output: str) -> None:
    assert parse_cargo_test_output(bad_output) is None
    assert parse_test_output(bad_output).to_dict() == {
        "status": "unparsed",
        "method": "none",
        "passed": None,
        "failed": None,
        "skipped": None,
    }


# ---- bun test ----


def test_parse_bun_test_single_file_passing() -> None:
    out = """
bun test v1.1.38 (bf2f153f)

math.test.ts:
✓ adds numbers [0.42ms]
✓ subtracts numbers [0.05ms]

 2 pass
 0 fail
 2 expect() calls
Ran 2 tests across 1 file. [14.00ms]
"""
    res = parse_bun_test_output(out)
    assert res is not None
    assert res.to_dict() == {
        "status": "parsed",
        "method": "bun-test",
        "passed": 2,
        "failed": 0,
        "skipped": 0,
    }
    assert parse_test_output(out) == res


def test_parse_bun_test_multi_file_fail_skip_todo_error_no_double_count_and_ansi() -> None:
    out = """
bun test v1.2.4 (fd9a5ea6)

tests/math.test.ts:
(pass) math > adds [0.12ms]
(fail) math > divides [0.30ms]
(skip) math > pending feature
(todo) math > future feature

\x1b[32m 1 pass\x1b[0m
\x1b[33m 1 skip\x1b[0m
\x1b[35m 1 todo\x1b[0m
\x1b[31m 1 fail\x1b[0m
\x1b[31m 1 error\x1b[0m
\x1b[2m 1 snapshot, 3 expect() calls\x1b[0m
Ran 4 tests across 2 files. \x1b[2m[28.00ms]\x1b[0m
"""
    res = parse_bun_test_output(out)
    assert res is not None
    assert res.to_dict() == {
        "status": "parsed",
        "method": "bun-test",
        "passed": 1,
        "failed": 1,
        "skipped": 2,
    }
    assert parse_test_output(out) == res


def test_parse_bun_test_filtered_snapshots_zero_and_various_durations() -> None:
    out_filtered = """
 3 pass
 0 fail
 2 filtered out
 2 snapshots passed
 4 expect() calls
Ran 3 tests across 1 file. [1.25s]
"""
    res = parse_bun_test_output(out_filtered)
    assert res is not None
    assert res.passed == 3 and res.failed == 0 and res.skipped == 0

    out_zero = " 0 pass\n 0 fail\nRan 0 tests across 1 file. [450.00µs]\n"
    res_zero = parse_bun_test_output(out_zero)
    assert res_zero is not None
    assert res_zero.passed == 0 and res_zero.failed == 0 and res_zero.skipped == 0

    out_minutes = " 1 pass\n 0 fail\n 1 expect() call\nRan 1 test across 1 file. [1m 2.50s]\n"
    res_min = parse_bun_test_output(out_minutes)
    assert res_min is not None
    assert res_min.passed == 1 and res_min.failed == 0 and res_min.skipped == 0

    # Variant where skip/todo appear after fail and Ran only counts executed pass+fail
    out_alt = " 2 pass\n 0 fail\n 1 skip\nRan 2 tests across 1 file. [9.50ms]\n"
    res_alt = parse_bun_test_output(out_alt)
    assert res_alt is not None
    assert res_alt.passed == 2 and res_alt.failed == 0 and res_alt.skipped == 1


@pytest.mark.parametrize(
    "bad_output",
    [
        # Missing Ran anchor line (ambiguous plain text)
        " 2 pass\n 0 fail\n",
        # Missing pass line
        " 0 fail\nRan 0 tests across 1 file. [2.00ms]\n",
        # Missing fail line
        " 2 pass\nRan 2 tests across 1 file. [10.00ms]\n",
        # Ran line with no count lines above it
        "Ran 3 tests across 1 file. [10.00ms]\n",
        # Contradictory total (Ran > pass + fail + skip + todo)
        " 2 pass\n 0 fail\nRan 9 tests across 1 file. [10.00ms]\n",
        # Contradictory total (Ran < pass + fail)
        " 5 pass\n 1 fail\nRan 3 tests across 1 file. [10.00ms]\n",
        # Duplicate pass line in same footer block
        " 2 pass\n 1 pass\n 0 fail\nRan 3 tests across 1 file. [10.00ms]\n",
        # Invalid duration bracket
        " 2 pass\n 0 fail\nRan 2 tests across 1 file. [not-a-duration]\n",
        # Ambiguous error outside tests (module load error with 0 fail)
        " 0 pass\n 0 fail\n 1 error\nRan 0 tests across 1 file. [8.00ms]\n",
        # Ambiguous error outside tests alongside passing tests
        " 2 pass\n 0 fail\n 1 error\nRan 2 tests across 2 files. [12.00ms]\n",
        # Ambiguous errors count exceeding fail count
        " 1 pass\n 1 fail\n 2 errors\nRan 2 tests across 1 file. [12.00ms]\n",
        # Spoofed earlier footer followed by real --bail termination (must never fall back)
        (
            " 9 pass\n"
            " 0 fail\n"
            "Ran 9 tests across 1 file. [5.00ms]\n\n"
            "Bailed out after 1 failure\n"
            " 0 pass\n"
            " 1 fail\n"
            "Ran 1 test across 1 file. [8.00ms]\n"
        ),
        # Spoofed earlier footer followed by --bail without a second Ran line
        (
            " 9 pass\n"
            " 0 fail\n"
            "Ran 9 tests across 1 file. [5.00ms]\n\n"
            "Bailed out after 1 failure\n"
        ),
        # Valid earlier footer followed by corrupted/invalid final Ran block (must not fall back)
        (
            " 9 pass\n"
            " 0 fail\n"
            "Ran 9 tests across 1 file. [5.00ms]\n\n"
            " 1 fail\n"
            "Ran 1 test across 1 file. [8.00ms]\n"
        ),
    ],
)
def test_parse_bun_test_unparsed_on_malformed_or_ambiguous(bad_output: str) -> None:
    assert parse_bun_test_output(bad_output) is None
    assert parse_test_output(bad_output).to_dict() == {
        "status": "unparsed",
        "method": "none",
        "passed": None,
        "failed": None,
        "skipped": None,
    }


# ---- Priority, cross-runner collision / ambiguity, and stamp integration ----


def test_existing_runners_unaffected_and_junit_takes_priority(tmp_path: Path) -> None:
    junit = tmp_path / "junit.xml"
    junit.write_text('<testsuite name="ci" tests="9" failures="1" skipped="2" />', encoding="utf-8")

    cargo_out = (
        "running 1 test\n"
        "test result: ok. 1 passed; 0 failed; 0 ignored; 0 measured; "
        "0 filtered out; finished in 0.00s\n"
    )
    res_junit = parse_test_output(cargo_out, junit_path=junit)
    assert res_junit.to_dict() == {
        "status": "parsed",
        "method": "junit",
        "passed": 6,
        "failed": 1,
        "skipped": 2,
    }

    assert parse_test_output("5 passed in 0.10s\n").method == "pytest"
    assert parse_test_output(" Tests  4 passed (4)\n").method == "vitest"
    assert parse_test_output("Tests:  4 passed, 4 total\n").method == "jest"


@pytest.mark.parametrize(
    "ambiguous_output",
    [
        # Bun test printing a pytest-like line via console.log while another test fails
        (
            "bun test v1.2.4\n\n"
            "5 passed in 0.1s\n"
            "(pass) logs fake pytest line [0.10ms]\n"
            "(fail) real failure [0.20ms]\n\n"
            " 1 pass\n"
            " 1 fail\n"
            "Ran 2 tests across 1 file. [12.00ms]\n"
        ),
        # Mixed Go JSON + Bun footer in one combined output
        (
            _ndjson(
                {"Action": "run", "Package": "example.com/a", "Test": "TestOk"},
                {"Action": "pass", "Package": "example.com/a", "Test": "TestOk", "Elapsed": 0.01},
                {"Action": "pass", "Package": "example.com/a", "Elapsed": 0.02},
            )
            + "\n 2 pass\n 0 fail\nRan 2 tests across 1 file. [10.00ms]\n"
        ),
        # Mixed Cargo + pytest summaries in one combined output
        (
            "running 2 tests\n"
            "test result: ok. 2 passed; 0 failed; 0 ignored; 0 measured; "
            "0 filtered out; finished in 0.00s\n"
            "3 passed in 0.10s\n"
        ),
    ],
)
def test_multi_runner_or_colliding_output_degrades_honestly_to_unparsed(
    ambiguous_output: str,
) -> None:
    assert parse_test_output(ambiguous_output).to_dict() == {
        "status": "unparsed",
        "method": "none",
        "passed": None,
        "failed": None,
        "skipped": None,
    }


@pytest.mark.parametrize(
    ("script", "expected_method", "expected_counts"),
    [
        (
            'print(\'{"Action":"run","Package":"example.com/a","Test":"TestOk"}\')\n'
            'print(\'{"Action":"pass","Package":"example.com/a","Test":"TestOk","Elapsed":0.01}\')\n'
            'print(\'{"Action":"pass","Package":"example.com/a","Elapsed":0.02}\')\n',
            "go-test-json",
            (1, 0, 0),
        ),
        (
            "print('running 2 tests')\n"
            "print('test result: ok. 1 passed; 0 failed; 1 ignored; 0 measured; "
            "0 filtered out; finished in 0.00s')\n",
            "cargo-test",
            (1, 0, 1),
        ),
        (
            "print(' 3 pass')\n"
            "print(' 1 skip')\n"
            "print(' 0 fail')\n"
            "print('Ran 4 tests across 2 files. [12.00ms]')\n",
            "bun-test",
            (3, 0, 1),
        ),
    ],
)
def test_stamp_proof_end_to_end_with_go_cargo_and_bun_outputs(
    tmp_path: Path,
    script: str,
    expected_method: str,
    expected_counts: tuple[int, int, int],
) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-b", "main"], cwd=str(repo), check=True, capture_output=True)
    subprocess.run(
        ["git", "config", "user.name", "SlopVet Tester"],
        cwd=str(repo),
        check=True,
        capture_output=True,
    )
    subprocess.run(
        ["git", "config", "user.email", "tester@example.com"],
        cwd=str(repo),
        check=True,
        capture_output=True,
    )
    (repo / "README.md").write_text("# Demo\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=str(repo), check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=str(repo), check=True, capture_output=True)

    receipt, md = stamp_proof([sys.executable, "-c", script], cwd=repo)
    passed, failed, skipped = expected_counts
    assert receipt.test_summary.to_dict() == {
        "status": "parsed",
        "method": expected_method,
        "passed": passed,
        "failed": failed,
        "skipped": skipped,
    }
    assert f"(`{expected_method}`)" in md
