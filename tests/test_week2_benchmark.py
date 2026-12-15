"""20-diff benchmark proving < 5% false-positive rate on clean diffs and < 1s per PR diff."""

from __future__ import annotations

import statistics
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path

from slopvet.ast_engine.runner import analyze_diff
from slopvet.config import SlopVetConfig
from slopvet.diff_parser import extract_diff_target_rev, run_git_diff


@dataclass(frozen=True)
class DiffCase:
    """A realistic PR diff benchmark scenario."""

    name: str
    is_sloppy: bool
    expected_rules: frozenset[str]
    base_files: dict[str, str]
    head_files: dict[str, str]


def _git(repo: Path, *args: str) -> None:
    subprocess.run(
        ["git", *args],
        cwd=str(repo),
        capture_output=True,
        text=True,
        check=True,
    )


def _materialize_and_run(tmp_root: Path, case: DiffCase) -> tuple[bool, set[str], float]:
    """Create a real git repo with main -> feature branch diff and run SlopVet diff analysis."""
    repo = tmp_root / case.name
    repo.mkdir(parents=True, exist_ok=True)
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.name", "Bench")
    _git(repo, "config", "user.email", "bench@example.com")

    for rel, content in case.base_files.items():
        path = repo / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "base")

    _git(repo, "checkout", "-b", "feat/pr")
    for rel, content in case.head_files.items():
        path = repo / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "pr changes")

    cfg = SlopVetConfig.default()
    t0 = time.perf_counter()
    file_diffs = run_git_diff(revspec="main...HEAD", cwd=repo)
    results = analyze_diff(
        file_diffs,
        repo_root=repo,
        config=cfg,
        target_rev=extract_diff_target_rev("main...HEAD"),
    )
    elapsed_s = time.perf_counter() - t0

    failed = any(r.exceeds_threshold(cfg.fail_above) for r in results)
    found_rules = {f.rule_id for r in results for f in r.findings}
    return failed, found_rules, elapsed_s


# 10 realistic clean human-style diffs + 10 sloppy AI-style diffs = 20 total diffs.
BENCHMARK_CASES: tuple[DiffCase, ...] = (
    # --- 10 CLEAN HUMAN DIFFS ---
    DiffCase(
        name="clean_01_python_feature_and_pytest",
        is_sloppy=False,
        expected_rules=frozenset(),
        base_files={
            "src/pricing.py": "def subtotal(items: list[int]) -> int:\n    return sum(items)\n",
            "tests/test_pricing.py": (
                "from src.pricing import subtotal\n\n"
                "def test_subtotal():\n    assert subtotal([10, 20]) == 30\n"
            ),
        },
        head_files={
            "src/pricing.py": (
                "def subtotal(items: list[int]) -> int:\n    return sum(items)\n\n"
                "def apply_discount(total: int, pct: float) -> int:\n"
                "    if not (0.0 <= pct <= 1.0):\n"
                "        raise ValueError('pct must be in [0, 1]')\n"
                "    return round(total * (1.0 - pct))\n"
            ),
            "tests/test_pricing.py": (
                "import pytest\n"
                "from src.pricing import subtotal, apply_discount\n\n"
                "def test_subtotal():\n    assert subtotal([10, 20]) == 30\n\n"
                "def test_discount_valid():\n    assert apply_discount(100, 0.2) == 80\n\n"
                "def test_discount_invalid():\n"
                "    with pytest.raises(ValueError):\n"
                "        apply_discount(100, 1.5)\n"
            ),
        },
    ),
    DiffCase(
        name="clean_02_python_external_io_mock_and_abstract",
        is_sloppy=False,
        expected_rules=frozenset(),
        base_files={"src/client.py": "import requests\n"},
        head_files={
            "src/client.py": (
                "from abc import ABC, abstractmethod\n"
                "import requests\n\n"
                "class BaseTransport(ABC):\n"
                "    @abstractmethod\n"
                "    def send(self, url: str) -> int:\n"
                "        raise NotImplementedError\n\n"
                "def fetch_status(url: str) -> int:\n"
                "    resp = requests.get(url, timeout=5)\n"
                "    return resp.status_code\n"
            ),
            "tests/test_client.py": (
                "from unittest.mock import patch, MagicMock\n"
                "from src import client\n\n"
                "@patch('src.client.requests.get')\n"
                "def test_fetch_status(mock_get):\n"
                "    mock_get.return_value = MagicMock(status_code=200)\n"
                "    assert client.fetch_status('https://example.com') == 200\n"
            ),
        },
    ),
    DiffCase(
        name="clean_03_python_scoped_ignores_and_auditable_sv003",
        is_sloppy=False,
        expected_rules=frozenset(),
        base_files={"src/cache.py": "import os\n"},
        head_files={
            "src/cache.py": (
                "import os\n\n"
                "def remove_temp(path: str) -> None:\n"
                "    try:\n"
                "        os.unlink(path)\n"
                "    except FileNotFoundError:  # slopvet: ignore SV003 -- file already removed\n"
                "        pass\n\n"
                "def coerce(val: object) -> int:\n"
                "    x: int = val  # type: ignore[assignment]\n"
                "    return x  # noqa: RET504\n"
            ),
        },
    ),
    DiffCase(
        name="clean_04_python_legacy_untouched_in_same_file",
        is_sloppy=False,
        expected_rules=frozenset(),
        base_files={
            "src/legacy_mod.py": (
                "def old_code():\n"
                "    try:\n"
                "        breakpoint()\n"
                "        x = 1  # type: ignore\n"
                "        return x\n"
                "    except Exception:\n"
                "        pass\n"
            ),
        },
        head_files={
            "src/legacy_mod.py": (
                "def old_code():\n"
                "    try:\n"
                "        breakpoint()\n"
                "        x = 1  # type: ignore\n"
                "        return x\n"
                "    except Exception:\n"
                "        pass\n\n"
                "def new_clean_helper(items: list[str]) -> list[str]:\n"
                "    return [item.strip() for item in items if item.strip()]\n"
            ),
        },
    ),
    DiffCase(
        name="clean_05_ts_feature_and_vitest",
        is_sloppy=False,
        expected_rules=frozenset(),
        base_files={"src/slug.ts": "export const VERSION = 1;\n"},
        head_files={
            "src/slug.ts": (
                "export const VERSION = 1;\n\n"
                "export function slugify(input: string): string {\n"
                "  return input.trim().toLowerCase().replace(/[^a-z0-9]+/g, '-');\n"
                "}\n"
            ),
            "src/slug.test.ts": (
                "import { describe, it, expect } from 'vitest';\n"
                "import { slugify } from './slug';\n\n"
                "describe('slugify', () => {\n"
                "  it('normalizes whitespace and case', () => {\n"
                "    expect(slugify('Hello World!')).toBe('hello-world-');\n"
                "  });\n"
                "});\n"
            ),
        },
    ),
    DiffCase(
        name="clean_06_ts_explained_expect_error_and_scoped_eslint",
        is_sloppy=False,
        expected_rules=frozenset(),
        base_files={"src/adapter.ts": "export interface Row { id: string; }\n"},
        head_files={
            "src/adapter.ts": (
                "export interface Row { id: string; }\n\n"
                "export function formatRow(row: Row): string {\n"
                "  // eslint-disable-next-line no-console\n"
                "  console.log('Formatting row', row.id);\n"
                "  // @ts-expect-error legacy runtime attaches _raw string\n"
                "  const raw: string = row._raw ?? row.id;\n"
                "  return raw;\n"
                "}\n"
            ),
        },
    ),
    DiffCase(
        name="clean_07_tsx_component_with_error_logging",
        is_sloppy=False,
        expected_rules=frozenset(),
        base_files={"src/Card.tsx": "export function Card() { return <div />; }\n"},
        head_files={
            "src/Card.tsx": (
                "export function Card({ title }: { title: string }) {\n"
                "  try {\n"
                "    return <section><h2>{title}</h2></section>;\n"
                "  } catch (err) {\n"
                "    console.error('Card render failed', err);\n"
                "    return null;\n"
                "  }\n"
                "}\n"
            ),
        },
    ),
    DiffCase(
        name="clean_08_js_promise_fallback_and_node_assert",
        is_sloppy=False,
        expected_rules=frozenset(),
        base_files={"src/fetch.js": "export const DEFAULT = 0;\n"},
        head_files={
            "src/fetch.js": (
                "export const DEFAULT = 0;\n"
                "export async function safeParse(p) {\n"
                "  return p.catch(() => DEFAULT);\n"
                "}\n"
            ),
            "tests/fetch.test.js": (
                "import assert from 'node:assert';\n"
                "import { safeParse } from '../src/fetch.js';\n"
                "test('returns default on reject', async () => {\n"
                "  const out = await safeParse(Promise.reject(new Error('x')));\n"
                "  assert.strictEqual(out, 0);\n"
                "});\n"
            ),
        },
    ),
    DiffCase(
        name="clean_09_markdown_technical_docs_with_code_fences",
        is_sloppy=False,
        expected_rules=frozenset(),
        base_files={"README.md": "# Service\n\nHandles webhook retries.\n"},
        head_files={
            "README.md": (
                "# Service\n\nHandles webhook retries.\n\n"
                "## Configuration\n\n"
                "Set `MAX_RETRIES=3` in `.env` before starting the worker.\n"
                "See [retry policy](https://example.com/docs/retries) or edit `src/retry.py`.\n\n"
                "```python\n"
                "# Code blocks mentioning delve into or paradigm shift stay masked.\n"
                "MAX_RETRIES = 3\n"
                "```\n"
            ),
        },
    ),
    DiffCase(
        name="clean_10_markdown_small_changelog_diff",
        is_sloppy=False,
        expected_rules=frozenset(),
        base_files={"CHANGELOG.md": "# Changelog\n\n## 0.1.0\n- Initial release.\n"},
        head_files={
            "CHANGELOG.md": (
                "# Changelog\n\n"
                "## 0.1.1\n"
                "- Fixed retry timeout calculation.\n"
                "- Added unit tests for discount bounds.\n"
                "- Updated CLI flag help text.\n\n"
                "## 0.1.0\n"
                "- Initial release.\n"
            ),
        },
    ),
    # --- 10 SLOPPY AI DIFFS ---
    DiffCase(
        name="slop_01_py_assertionless_test",
        is_sloppy=True,
        expected_rules=frozenset({"SV001"}),
        base_files={"tests/test_auth.py": "def test_old():\n    assert 1 + 1 == 2\n"},
        head_files={
            "tests/test_auth.py": (
                "def test_old():\n    assert 1 + 1 == 2\n\n"
                "def test_login_flow():\n"
                "    user = {'id': 1}\n"
                "    _ = user['id']\n"
            ),
        },
    ),
    DiffCase(
        name="slop_02_py_tautological_test",
        is_sloppy=True,
        expected_rules=frozenset({"SV001"}),
        base_files={"tests/test_tokens.py": ""},
        head_files={
            "tests/test_tokens.py": (
                "def test_token_generation():\n"
                "    token = 'abc'\n"
                "    assert True\n"
                "    assert token == token\n"
            ),
        },
    ),
    DiffCase(
        name="slop_03_py_self_mocking_modified_target",
        is_sloppy=True,
        expected_rules=frozenset({"SV002"}),
        base_files={"src/billing/tax.py": "def compute_tax(x: int) -> int:\n    return 0\n"},
        head_files={
            "src/billing/tax.py": "def compute_tax(x: int) -> int:\n    return round(x * 0.1)\n",
            "tests/test_tax.py": (
                "from unittest.mock import patch\n"
                "from billing import tax\n\n"
                "@patch('billing.tax.compute_tax', return_value=10)\n"
                "def test_compute_tax(mock_tax):\n"
                "    assert tax.compute_tax(100) == 10\n"
            ),
        },
    ),
    DiffCase(
        name="slop_04_py_silent_except_and_bare_type_ignore",
        is_sloppy=True,
        expected_rules=frozenset({"SV003", "SV004"}),
        base_files={"src/sync.py": "def run():\n    return 1\n"},
        head_files={
            "src/sync.py": (
                "def run():\n"
                "    try:\n"
                "        val = '1' + 2  # type: ignore\n"
                "        return val\n"
                "    except Exception:\n"
                "        pass\n"
            ),
        },
    ),
    DiffCase(
        name="slop_05_py_prod_stub_and_debugger",
        is_sloppy=True,
        expected_rules=frozenset({"SV005"}),
        base_files={"src/export.py": "def header() -> str:\n    return 'id'\n"},
        head_files={
            "src/export.py": (
                "def header() -> str:\n    return 'id'\n\n"
                "def export_csv() -> str:\n"
                "    breakpoint()\n"
                "    raise NotImplementedError('TODO')\n"
            ),
        },
    ),
    DiffCase(
        name="slop_06_ts_tautological_and_over_mocked",
        is_sloppy=True,
        expected_rules=frozenset({"SV001", "SV002"}),
        base_files={"tests/order.test.ts": ""},
        head_files={
            "tests/order.test.ts": (
                "import { vi, it, expect } from 'vitest';\n\n"
                "it('always passes', () => {\n"
                "  expect(true).toBe(true);\n"
                "});\n\n"
                "it('mocks everything', () => {\n"
                "  const a = vi.fn();\n"
                "  const b = vi.fn();\n"
                "  const c = vi.fn();\n"
                "  a();\n"
                "  expect(a).toHaveBeenCalled();\n"
                "  void b; void c;\n"
                "});\n"
            ),
        },
    ),
    DiffCase(
        name="slop_07_ts_self_mock_modified_module",
        is_sloppy=True,
        expected_rules=frozenset({"SV002"}),
        base_files={
            "src/auth/verify.ts": "export function verifyToken(t: string) { return false; }\n"
        },
        head_files={
            "src/auth/verify.ts": (
                "export function verifyToken(t: string) { return t.length > 5; }\n"
            ),
            "tests/verify.test.ts": (
                "import { vi, it, expect } from 'vitest';\n"
                "import { verifyToken } from '../src/auth/verify';\n\n"
                "vi.mock('../src/auth/verify', () => ({ verifyToken: vi.fn(() => true) }));\n\n"
                "it('verifies token', () => {\n"
                "  expect(verifyToken('short')).toBe(true);\n"
                "});\n"
            ),
        },
    ),
    DiffCase(
        name="slop_08_ts_ts_ignore_as_any_and_empty_catch",
        is_sloppy=True,
        expected_rules=frozenset({"SV003", "SV004"}),
        base_files={"src/api.ts": "export const BASE = '/api';\n"},
        head_files={
            "src/api.ts": (
                "export const BASE = '/api';\n"
                "export function load(raw: unknown) {\n"
                "  // @ts-ignore\n"
                "  const data = raw as any;\n"
                "  try {\n"
                "    return data.items;\n"
                "  } catch (e) {}\n"
                "}\n"
            ),
        },
    ),
    DiffCase(
        name="slop_09_js_prod_stub_debug_and_trojan_unicode",
        is_sloppy=True,
        expected_rules=frozenset({"SV005", "SV006"}),
        base_files={"src/worker.js": "export const READY = true;\n"},
        head_files={
            "src/worker.js": (
                "export const READY = true;\n"
                "export function runJob(job) {\n"
                "  console.log('DEBUG: running', job);\n"
                "  const tag = 'admin\u202e';\n"
                "  debugger;\n"
                "  throw new Error('not implemented');\n"
                "}\n"
            ),
        },
    ),
    DiffCase(
        name="slop_10_markdown_synthetic_prose_and_bidi",
        is_sloppy=True,
        expected_rules=frozenset({"SV006"}),
        base_files={"docs/overview.md": "# Overview\n\nCLI reference.\n"},
        head_files={
            "docs/overview.md": (
                "# Overview\n\nCLI reference.\n\n"
                "In today's fast-paced digital landscape, it is important to note that "
                "this seamless architecture plays a crucial role. It's not just a tool, "
                "it's a paradigm shift unlocking the full potential of teams\u200b.\n"
            ),
        },
    ),
)


def test_20_diff_benchmark_precision_and_sub_second_latency(tmp_path: Path) -> None:
    assert len(BENCHMARK_CASES) == 20
    clean_cases = [c for c in BENCHMARK_CASES if not c.is_sloppy]
    sloppy_cases = [c for c in BENCHMARK_CASES if c.is_sloppy]
    assert len(clean_cases) == 10
    assert len(sloppy_cases) == 10

    false_positives: list[tuple[str, set[str]]] = []
    missed_slop: list[tuple[str, set[str], frozenset[str]]] = []
    latencies_s: list[float] = []

    for case in BENCHMARK_CASES:
        failed, rules, elapsed_s = _materialize_and_run(tmp_path, case)
        latencies_s.append(elapsed_s)

        if not case.is_sloppy:
            if failed or rules:
                false_positives.append((case.name, rules))
        else:
            if not failed or not case.expected_rules.issubset(rules):
                missed_slop.append((case.name, rules, case.expected_rules))

    fp_rate = len(false_positives) / len(clean_cases)
    median_s = statistics.median(latencies_s)
    max_s = max(latencies_s)

    assert fp_rate < 0.05, f"False positive rate {fp_rate:.1%} >= 5%: {false_positives}"
    assert not missed_slop, f"Sloppy diffs missed expected rules: {missed_slop}"
    assert max_s < 1.0, f"Max diff latency {max_s:.3f}s >= 1.0s (median={median_s:.3f}s)"
