"""Unit tests for TypeScript/TSX/JavaScript/JSX AST rules (SV001-SV006) and diff-scoping."""

from __future__ import annotations

from slopvet.ast_engine.common import ModifiedTargetIndex
from slopvet.ast_engine.ts_js_analyzer import analyze_ts_js_source
from slopvet.config import SlopVetConfig
from slopvet.models import (
    SV001_RULE_ID,
    SV002_RULE_ID,
    SV003_RULE_ID,
    SV004_RULE_ID,
    SV005_RULE_ID,
    SV006_RULE_ID,
)

# ---- SV001: Assertionless or Tautological Test ----


def test_sv001_flags_assertionless_and_tautological_ts_tests() -> None:
    code = """
import { describe, it, test, expect } from "vitest";

describe("billing", () => {
  it("does nothing", () => {
    const x = 1 + 1;
    void x;
  });

  test("tautological bool", () => {
    expect(true).toBe(true);
  });

  it("tautological equality", () => {
    expect(1).toEqual(1);
    expect("ok").toBe("ok");
  });
});
"""
    res = analyze_ts_js_source(code, file_path="src/billing.test.ts", file_kind="typescript")
    sv001 = [f for f in res.findings if f.rule_id == SV001_RULE_ID]
    assert len(sv001) == 3
    names = {f.properties["testName"] for f in sv001}
    assert names == {"does nothing", "tautological bool", "tautological equality"}


def test_sv001_allows_real_ts_assertions_throws_skip_and_helpers() -> None:
    code = """
import { describe, it, test, expect } from "vitest";
import assert from "node:assert";

function checkInvoice(total: number) {
  expect(total).toBeGreaterThan(0);
}

describe("billing", () => {
  it("computes total", () => {
    const total = 15 + 5;
    expect(total).toBe(20);
  });

  it("throws on negative input", async () => {
    expect(() => { throw new Error("bad"); }).toThrow("bad");
    await expect(Promise.reject(new Error("boom"))).rejects.toThrow("boom");
  });

  test("uses node assert", () => {
    const val = "hello";
    assert.strictEqual(val.length, 5);
  });

  it("delegates to helper", () => {
    checkInvoice(42);
  });

  it.skip("skipped wip", () => {
    const placeholder = 1;
    void placeholder;
  });

  test.todo("implement later");
});
"""
    res = analyze_ts_js_source(code, file_path="src/billing.test.ts", file_kind="typescript")
    assert res.findings == ()


# ---- SV002: Self-Mocking / Over-Mocked Test ----


def test_sv002_flags_vi_mock_and_jest_mock_of_modified_module() -> None:
    cfg = SlopVetConfig.default()
    targets = ModifiedTargetIndex.from_modified_files(
        [("src/billing/invoice.ts", "export function computeTotal(x: number) { return x * 2; }")],
        config=cfg,
    )

    test_code = """
import { vi, it, expect } from "vitest";
import { computeTotal } from "../src/billing/invoice";

vi.mock("../src/billing/invoice", () => ({
  computeTotal: vi.fn(() => 20),
}));

vi.mock("axios", () => ({ default: { get: vi.fn() } }));

it("checks mocked target", () => {
  expect(computeTotal(10)).toBe(20);
});
"""
    res = analyze_ts_js_source(
        test_code,
        file_path="tests/invoice.test.ts",
        file_kind="typescript",
        config=cfg,
        modified_targets=targets,
    )
    sv002 = [f for f in res.findings if f.rule_id == SV002_RULE_ID]
    assert len(sv002) == 1
    assert sv002[0].properties["modifiedModule"] == "src/billing/invoice.ts"

    # Same-directory relative jest.mock("./invoice") also caught.
    jest_code = """
jest.mock("./invoice");
test("runs", () => {
  expect(computeTotal(2)).toBe(4);
});
"""
    res_jest = analyze_ts_js_source(
        jest_code,
        file_path="src/billing/invoice.spec.js",
        file_kind="javascript",
        config=cfg,
        modified_targets=targets,
    )
    sv002_jest = [f for f in res_jest.findings if f.rule_id == SV002_RULE_ID]
    assert len(sv002_jest) == 1


def test_sv002_flags_over_mocked_ts_test_and_allows_behavioral_assert() -> None:
    code = """
import { vi, it, expect } from "vitest";

it("over mocked", () => {
  const db = vi.fn();
  const cache = vi.fn();
  const queue = vi.fn();
  db("a");
  expect(db).toHaveBeenCalledOnce();
  void cache;
  void queue;
});

it("mocked with behavioral assert", () => {
  const db = vi.fn().mockReturnValue(10);
  const cache = vi.fn();
  const queue = vi.fn();
  const out = db() + 5;
  expect(out).toBe(15);
  void cache;
  void queue;
});
"""
    res = analyze_ts_js_source(code, file_path="tests/service.test.ts", file_kind="typescript")
    sv002 = [f for f in res.findings if f.rule_id == SV002_RULE_ID]
    assert len(sv002) == 1
    assert sv002[0].properties["testName"] == "over mocked"


# ---- SV003: Silent Exception Swallowing ----


def test_sv003_flags_empty_catch_and_promise_catch_and_respects_auditable_ignore() -> None:
    code = """
export async function run(p: Promise<void>) {
  try {
    doWork();
  } catch (e) {}

  try {
    doWork();
  } catch (err) {
    // plain comment is NOT an auditable slopvet ignore
  }

  try {
    doWork();
  } catch (err) {
    // slopvet: ignore SV003
  }

  try {
    doWork();
  } catch (err) {
    // slopvet: ignore SV003 -- benign cleanup on closed handle
  }

  try {
    doWork();
  } catch (err) {
    console.error(err);
  }

  await p.catch(() => {});
  await p.catch(() => null);
}
"""
    res = analyze_ts_js_source(code, file_path="src/runner.ts", file_kind="typescript")
    sv003 = [f for f in res.findings if f.rule_id == SV003_RULE_ID]
    assert len(sv003) == 4
    assert [f.start_line for f in sv003] == [5, 9, 15, 31]


# ---- SV004: Type & Lint Suppressions ----


def test_sv004_flags_ts_ignore_nocheck_bare_expect_error_as_any_and_bare_eslint() -> None:
    code = """
// @ts-nocheck
// @ts-ignore
// @ts-expect-error
// @ts-expect-error legacy SDK returns string instead of Date
/* eslint-disable */
// eslint-disable-next-line -- temporary workaround without rule name
// eslint-disable-next-line no-console
export function parse(input: unknown) {
  const unsafe = input as any;
  const safe = input as unknown as string;
  const literal = "never write @ts-ignore or as any in code";
  return { unsafe, safe, literal };
}
"""
    res = analyze_ts_js_source(code, file_path="src/parse.ts", file_kind="typescript")
    sv004 = [f for f in res.findings if f.rule_id == SV004_RULE_ID]
    assert len(sv004) == 6
    assert [f.start_line for f in sv004] == [2, 3, 4, 6, 7, 10]


# ---- SV005: Production Stubs & Debug Leftovers ----


def test_sv005_flags_ts_js_stubs_and_debug_leftovers_in_prod_only() -> None:
    code = """
export function Component() {
  console.debug("state dump");
  console.log("DEBUG: payload", { a: 1 });
  console.log("Server listening on port 3000");
  debugger;
  if (false) {
    throw new Error("not implemented");
  }
  if (false) {
    throw new Error("Invalid user ID");
  }
  return <div>Hello</div>;
}
"""
    res_prod = analyze_ts_js_source(code, file_path="src/Component.tsx", file_kind="tsx")
    sv005 = [f for f in res_prod.findings if f.rule_id == SV005_RULE_ID]
    assert len(sv005) == 4
    assert [f.start_line for f in sv005] == [3, 4, 6, 8]

    # Excluded in test files
    res_test = analyze_ts_js_source(code, file_path="src/Component.test.tsx", file_kind="tsx")
    assert all(f.rule_id != SV005_RULE_ID for f in res_test.findings)


# ---- SV006: Invisible / Bidi Unicode in TS/JS ----


def test_sv006_flags_trojan_source_in_ts_as_error() -> None:
    code = 'export const role = "guest\u202e";\n'
    res = analyze_ts_js_source(code, file_path="src/auth.ts", file_kind="typescript")
    assert len(res.findings) == 1
    assert res.findings[0].rule_id == SV006_RULE_ID
    assert res.findings[0].severity == "error"


# ---- Diff-scoping proof ----


def test_ts_diff_scoping_ignores_untouched_legacy_code() -> None:
    code = """
// @ts-ignore
export function legacy() {
  const x = ({} as any);
  debugger;
  try {
    return x;
  } catch (e) {}
}

export function cleanAdded(a: number, b: number): number {
  return a + b;
}
"""
    res = analyze_ts_js_source(
        code,
        file_path="src/legacy.ts",
        file_kind="typescript",
        changed_lines=frozenset({11, 12, 13}),
    )
    assert res.findings == ()
    assert not res.has_blocking_findings
