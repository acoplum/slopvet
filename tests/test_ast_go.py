"""Unit tests for Go AST rules (SV001, SV003, SV004, SV006) and diff-scoping."""

from __future__ import annotations

from pathlib import Path

from slopvet.ast_engine import analyze_file_content, analyze_go_source, classify_file
from slopvet.ast_engine.runner import analyze_diff
from slopvet.config import SlopVetConfig
from slopvet.diff_parser import FileDiff
from slopvet.models import (
    SV001_RULE_ID,
    SV003_RULE_ID,
    SV004_RULE_ID,
    SV006_RULE_ID,
)

# ---- SV001: Assertionless or Tautological Go Tests ----


def test_sv001_flags_assertionless_and_tautological_go_tests() -> None:
    code = """package billing

import (
	"testing"

	"github.com/stretchr/testify/assert"
	"github.com/stretchr/testify/require"
)

func TestAssertionless(t *testing.T) {
	total := 10 + 20
	_ = total
}

func TestEmptySubtest(t *testing.T) {
	t.Run("noop", func(t *testing.T) {
		val := compute()
		_ = val
	})
}

func TestTautologicalAssert(t *testing.T) {
	assert.True(t, true)
	require.False(t, false)
	require.Equal(t, 1, 1)
	assert.NoError(t, nil)
	assert.NotEqual(t, 1, 2)
}

func TestTautologicalInstanceAndSelfEq(t *testing.T) {
	a := assert.New(t)
	x := compute()
	a.Equal(x, x)
}

func TestAlwaysFalseGuard(t *testing.T) {
	if 1 != 1 {
		t.Fatal("unreachable")
	}
	if false {
		t.Errorf("also unreachable")
	}
}

func TestConditionalSkipWithoutAssertions(t *testing.T) {
	if testing.Short() {
		t.Skip("skipping in short mode")
	}
	_ = compute()
}
"""
    res = analyze_go_source(code, file_path="pkg/billing/billing_test.go")
    sv001 = [f for f in res.findings if f.rule_id == SV001_RULE_ID]
    assert len(sv001) == 6
    by_name = {f.properties["testName"]: f for f in sv001}
    assert set(by_name.keys()) == {
        "TestAssertionless",
        "TestEmptySubtest",
        "TestTautologicalAssert",
        "TestTautologicalInstanceAndSelfEq",
        "TestAlwaysFalseGuard",
        "TestConditionalSkipWithoutAssertions",
    }
    assert by_name["TestAssertionless"].category == "assertionless-test"
    assert by_name["TestEmptySubtest"].category == "assertionless-test"
    assert by_name["TestTautologicalAssert"].category == "tautological-test"
    assert by_name["TestTautologicalInstanceAndSelfEq"].category == "tautological-test"
    assert by_name["TestAlwaysFalseGuard"].category == "tautological-test"
    assert by_name["TestConditionalSkipWithoutAssertions"].category == "assertionless-test"


def test_sv001_allows_idiomatic_go_tests_testmain_table_driven_testify_and_helpers() -> None:
    code = """package billing

import (
	"os"
	"testing"

	"github.com/google/go-cmp/cmp"
	"github.com/stretchr/testify/assert"
	"github.com/stretchr/testify/require"
)

func TestMain(m *testing.M) {
	os.Exit(m.Run())
}

func BenchmarkTotal(b *testing.B) {
	for i := 0; i < b.N; i++ {
		_ = i + 1
	}
}

func ExampleTotal() {
	_ = 1 + 1
}

func FuzzTotal(f *testing.F) {
	f.Add(1)
}

func TestHelperEntry(t *testing.T) {
	t.Helper()
	_ = 1
}

func checkTotal(t *testing.T, got, want int) {
	t.Helper()
	if got != want {
		t.Fatalf("got %d, want %d", got, want)
	}
}

func wrappedCheck(t *testing.T, got, want int) {
	checkTotal(t, got, want)
}

func TestTableDriven(t *testing.T) {
	tests := []struct {
		name string
		in   int
		want int
	}{
		{name: "double", in: 2, want: 4},
	}
	for _, tc := range tests {
		t.Run(tc.name, func(tt *testing.T) {
			got := tc.in * 2
			if got != tc.want {
				tt.Errorf("got %d, want %d", got, tc.want)
			}
		})
	}
}

func TestWithTestify(t *testing.T) {
	got, err := computeTotal(10)
	require.NoError(t, err)
	assert.Equal(t, 20, got)
}

func TestWithAssertInstance(t *testing.T) {
	a := assert.New(t)
	r := require.New(t)
	got, err := computeTotal(5)
	r.NoError(err)
	a.Equal(10, got)
}

func TestWithCmpDiff(t *testing.T) {
	got := []int{1, 2}
	want := []int{1, 2}
	if diff := cmp.Diff(want, got); diff != "" {
		t.Errorf("mismatch (-want +got):\\n%s", diff)
	}
}

func TestWithHelper(t *testing.T) {
	wrappedCheck(t, 4, 4)
}

func TestUnconditionalSkip(t *testing.T) {
	t.Skip("waiting for upstream fixture")
}

// slopvet: ignore SV001 -- smoke test ensures constructor does not panic
func TestAuditableIgnore(t *testing.T) {
	_ = newClient()
}
"""
    res = analyze_go_source(code, file_path="pkg/billing/billing_test.go")
    assert res.findings == ()


def test_sv001_supports_aliased_testing_import() -> None:
    code = """package billing

import tpkg "testing"

func TestEmptyAliased(t *tpkg.T) {
	x := 1
	_ = x
}

func TestValidAliased(t *tpkg.T) {
	if 1+1 != 2 {
		t.FailNow()
	}
}
"""
    res = analyze_go_source(code, file_path="pkg/billing/alias_test.go")
    sv001 = [f for f in res.findings if f.rule_id == SV001_RULE_ID]
    assert len(sv001) == 1
    assert sv001[0].properties["testName"] == "TestEmptyAliased"


# ---- SV003: Silent Error Swallowing in Go ----


def test_sv003_flags_ignored_errors_and_empty_if_err_blocks() -> None:
    code = """package worker

import (
	"errors"
	"io"
	"os"
)

func badHandlers(f *os.File, dst io.Writer, src io.Reader) error {
	_ = os.Remove("/tmp/demo")
	_, _ = io.Copy(dst, src)

	err := f.Sync()
	_ = err

	readErr := f.Close()
	_ = readErr

	if err != nil {
	}

	if err := f.Sync(); err != nil {
		// plain comment is NOT an auditable slopvet ignore
	}

	if nil != err {
	}

	if err != nil && !errors.Is(err, io.EOF) {
	}

	// slopvet: ignore SV003
	_ = f.Close()

	return nil
}
"""
    res = analyze_go_source(code, file_path="pkg/worker/worker.go")
    sv003 = [f for f in res.findings if f.rule_id == SV003_RULE_ID]
    assert len(sv003) == 9
    assert [f.start_line for f in sv003] == [10, 11, 14, 17, 19, 22, 26, 29, 33]


def test_sv003_allows_idiomatic_go_patterns_and_auditable_ignores() -> None:
    code = """package worker

import (
	"io"
	"log"
	"os"
)

type myReader struct{}

func (*myReader) Read(p []byte) (int, error) { return 0, io.EOF }

var _ io.Reader = (*myReader)(nil)

func cleanHandlers(f *os.File, m map[string]int, ch chan int, v any, items []string) error {
	defer f.Close()

	_, ok1 := v.(string)
	_, ok2 := m["key"]
	_, ok3 := <-ch
	_ = ok1
	_ = ok2
	_ = ok3

	_ = int(len(items))
	for _, item := range items {
		_ = item
	}

	if err := f.Sync(); err != nil {
		return err
	}

	if err := f.Sync(); err != nil {
		log.Println(err)
	}

	// slopvet: ignore SV003 -- intentional best-effort temp cleanup
	_ = os.Remove("/tmp/demo")

	if err := f.Close(); err != nil {
		// slopvet: ignore SV003 -- idempotent close during shutdown
	}

	/* slopvet: ignore SV003 -- best-effort flush */
	_, _ = f.Write([]byte("bye"))

	return nil
}
"""
    res = analyze_go_source(code, file_path="pkg/worker/worker.go")
    assert res.findings == ()


def test_sv003_test_file_allows_blank_cleanup_but_flags_empty_if_err() -> None:
    code = """package worker

import (
	"os"
	"testing"
)

func TestCleanup(t *testing.T) {
	_ = os.Remove("/tmp/demo")
	if err := os.Remove("/tmp/demo2"); err != nil {
	}
	if 1 == 2 {
		t.Fatal("fail")
	}
}
"""
    res = analyze_go_source(code, file_path="pkg/worker/worker_test.go")
    sv003 = [f for f in res.findings if f.rule_id == SV003_RULE_ID]
    assert len(sv003) == 1
    assert sv003[0].properties["construct"] == "empty_if_err"
    assert sv003[0].start_line == 10


# ---- SV004: New Bare or Unexplained //nolint Directives ----


def test_sv004_flags_bare_and_unexplained_nolint_directives() -> None:
    code = """package lint

//nolint
// nolint
//nolint:
//nolint // missing linter name
//nolint:all // blanket all linters
//nolint:errcheck
//nolint:errcheck,gosec
//nolint:errcheck //
/* nolint */
//nolint:errcheck // intentional best-effort close
//nolint:errcheck,gosec // bounded input verified by caller
// nolint:revive // exported method satisfies external interface
// Do not add nolint directives without review.
// slopvet: ignore SV004 -- legacy lint exemption pending refactor
//nolint:errcheck
func run() string {
	return "//nolint"
}
"""
    res = analyze_go_source(code, file_path="pkg/lint/run.go")
    sv004 = [f for f in res.findings if f.rule_id == SV004_RULE_ID]
    assert len(sv004) == 9
    assert [f.start_line for f in sv004] == [3, 4, 5, 6, 7, 8, 9, 10, 11]


# ---- SV006 & Generated Go Files ----


def test_sv006_flags_trojan_source_in_go_even_in_generated_files() -> None:
    code = (
        "// Code generated by protoc-gen-go. DO NOT EDIT.\n"
        "package pb\n\n"
        "//nolint\n"
        "func init() { _ = doWork() }\n"
        'const role = "guest\u202e"\n'
    )
    res = analyze_go_source(code, file_path="pkg/pb/model.pb.go")
    # Generated file skips SV003/SV004, but SV006 security check still runs.
    assert len(res.findings) == 1
    assert res.findings[0].rule_id == SV006_RULE_ID
    assert res.findings[0].severity == "error"
    assert res.findings[0].start_line == 6


# ---- Strict Diff-Scoping & Runner Integration ----


def test_go_diff_scoping_ignores_untouched_legacy_lines() -> None:
    code = """package legacy

//nolint
func legacyHandler(err error) {
	_ = err
	if err != nil {
	}
}

func cleanAdded(a, b int) int {
	return a + b
}
"""
    res = analyze_go_source(
        code,
        file_path="pkg/legacy/legacy.go",
        changed_lines=frozenset({10, 11, 12}),
    )
    assert res.findings == ()
    assert not res.has_blocking_findings


def test_go_runner_classification_config_and_diff_integration(tmp_path: Path) -> None:
    cfg = SlopVetConfig.default()
    assert classify_file("pkg/service.go") == "go"
    assert classify_file("pkg/service_test.go") == "go"
    assert cfg.is_test_file("pkg/service_test.go")
    assert cfg.is_test_file("service_test.go")
    assert not cfg.is_test_file("pkg/service.go")
    assert cfg.is_ignored("vendor/github.com/pkg/errors/errors.go")

    # Direct analyze_file_content routing
    direct = analyze_file_content(
        "package svc\n\n//nolint\nfunc run() {}\n",
        file_path="pkg/svc/run.go",
        config=cfg,
    )
    assert direct is not None
    assert direct.lang == "go"
    assert len(direct.findings) == 1
    assert direct.findings[0].rule_id == SV004_RULE_ID

    # End-to-end analyze_diff with changed lines + vendor exclusion
    go_file = tmp_path / "pkg" / "svc" / "handler.go"
    go_file.parent.mkdir(parents=True)
    go_file.write_text(
        "package svc\n\n"
        "//nolint\n"
        "func legacy() {}\n\n"
        "func added() {\n"
        "\t_ = closeConn()\n"
        "}\n",
        encoding="utf-8",
    )
    vendor_file = tmp_path / "vendor" / "dep" / "dep.go"
    vendor_file.parent.mkdir(parents=True)
    vendor_file.write_text("package dep\n\n//nolint\nfunc f() { _ = x() }\n", encoding="utf-8")

    diffs = [
        FileDiff(
            path="pkg/svc/handler.go",
            old_path=None,
            status="modified",
            is_binary=False,
            hunks=(),
            added_lines=frozenset({6, 7, 8}),
        ),
        FileDiff(
            path="vendor/dep/dep.go",
            old_path=None,
            status="added",
            is_binary=False,
            hunks=(),
            added_lines=frozenset({1, 2, 3, 4}),
        ),
    ]
    results = analyze_diff(diffs, repo_root=tmp_path, config=cfg)
    assert len(results) == 1
    assert results[0].file_path == "pkg/svc/handler.go"
    assert len(results[0].findings) == 1
    assert results[0].findings[0].rule_id == SV003_RULE_ID
    assert results[0].findings[0].start_line == 7
