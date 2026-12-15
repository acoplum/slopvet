"""Tests for ``.slopvet.toml`` loading, glob matching, and auditable inline ignores."""

from __future__ import annotations

from pathlib import Path

import pytest

from slopvet.config import (
    ConfigError,
    SlopVetConfig,
    discover_config,
    glob_match,
    is_suppressed_by_inline_ignore,
    load_config,
    load_config_file,
    parse_inline_ignore_comment,
    parse_inline_ignores_from_text,
)


@pytest.mark.parametrize(
    ("path", "pattern", "expected"),
    [
        ("dist/bundle.js", "dist/**", True),
        ("dist/nested/app.js", "dist/**", True),
        ("src/dist/app.js", "dist/**", False),
        ("tests/unit/test_auth.py", "**/test_*.py", True),
        ("test_root.py", "**/test_*.py", True),
        ("src/auth.py", "**/test_*.py", False),
        ("web/components/Button.spec.tsx", "*.spec.tsx", True),
        ("src/Button.tsx", "*.spec.tsx", False),
        ("src/__tests__/billing.ts", "**/__tests__/**", True),
        ("a/b/c.py", "a/?/c.py", True),
        ("a/bb/c.py", "a/?/c.py", False),
    ],
)
def test_glob_match_posix_patterns(path: str, pattern: str, expected: bool) -> None:
    assert glob_match(path, pattern) is expected


def test_load_config_file_parses_all_sections(tmp_path: Path) -> None:
    cfg_file = tmp_path / ".slopvet.toml"
    cfg_file.write_text(
        """
lang = "pt"
fail_above = 45.5
ignore = ["vendor/**", "*.generated.ts"]
test_paths = ["specs/**", "**/*_spec.py"]

[rules]
SV001 = "error"
SV002 = "warn"
SV003 = "off"
SV004 = "warning"
SV005 = "error"
SV006 = "warn"

[sv002]
mock_ratio_threshold = 2.0
min_mocks_for_ratio = 1
""".strip(),
        encoding="utf-8",
    )

    cfg = load_config_file(cfg_file)
    assert cfg.lang == "pt"
    assert cfg.fail_above == 45.5
    assert cfg.rule_severity("SV001") == "error"
    assert cfg.rule_severity("SV002") == "warn"
    assert cfg.rule_severity("SV003") == "off"
    assert cfg.rule_severity("SV004") == "warn"
    assert cfg.rule_severity("SV006") == "warn"
    assert cfg.resolve_finding_severity("SV003", "error") is None
    assert cfg.resolve_finding_severity("SV002", "error") == "warning"
    assert cfg.resolve_finding_severity("SV001", "error") == "error"
    assert cfg.is_ignored("vendor/lib/a.py")
    assert cfg.is_ignored("src/schema.generated.ts")
    assert cfg.is_ignored(".git/config")
    assert cfg.is_test_file("specs/auth.py")
    assert cfg.is_test_file("pkg/billing_spec.py")
    assert not cfg.is_test_file("tests/test_billing.py")
    assert cfg.mock_ratio_threshold == 2.0
    assert cfg.min_mocks_for_ratio == 1
    assert cfg.source_path == cfg_file


def test_discover_config_walks_up_and_stops_at_git_root(tmp_path: Path) -> None:
    outer_cfg = tmp_path / ".slopvet.toml"
    outer_cfg.write_text("fail_above = 88.0\n", encoding="utf-8")

    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    nested = repo / "src" / "pkg"
    nested.mkdir(parents=True)

    # Stops at repo/.git so outer_cfg is NOT picked up.
    discovered_default = discover_config(nested)
    assert discovered_default.source_path is None
    assert discovered_default.fail_above == 30.0

    # Putting .slopvet.toml in repo root IS picked up from nested directory.
    repo_cfg = repo / ".slopvet.toml"
    repo_cfg.write_text("fail_above = 15.0\n[rules]\nSV005 = 'warn'\n", encoding="utf-8")
    discovered_repo = load_config(start_dir=nested)
    assert discovered_repo.source_path == repo_cfg.resolve()
    assert discovered_repo.fail_above == 15.0
    assert discovered_repo.rule_severity("SV005") == "warn"


@pytest.mark.parametrize(
    "bad_toml",
    [
        "fail_above = 150\n",
        "fail_above = -1\n",
        "lang = 'de'\n",
        "[rules]\nSV999 = 'error'\n",
        "[rules]\nSV001 = 'critical'\n",
        "ignore = 'not-a-list'\n",
        "test_paths = [123]\n",
        "[sv002]\nmock_ratio_threshold = 0.1\n",
        "[sv002]\nmin_mocks_for_ratio = 0\n",
        "not valid toml === [",
    ],
)
def test_invalid_config_raises_config_error(tmp_path: Path, bad_toml: str) -> None:
    cfg_file = tmp_path / ".slopvet.toml"
    cfg_file.write_text(bad_toml, encoding="utf-8")
    with pytest.raises(ConfigError):
        load_config_file(cfg_file)


def test_missing_explicit_config_raises_config_error(tmp_path: Path) -> None:
    with pytest.raises(ConfigError):
        load_config(tmp_path / "missing.toml")


def test_inline_ignore_requires_non_empty_reason() -> None:
    # Valid auditable ignores
    py_ok = parse_inline_ignore_comment(
        5, "# slopvet: ignore SV003 -- intentional best-effort cleanup", style="python"
    )
    assert py_ok is not None
    assert py_ok.rules == frozenset({"SV003"})
    assert py_ok.reason == "intentional best-effort cleanup"

    py_multi = parse_inline_ignore_comment(
        8, "# slopvet: ignore SV003, SV004 -- legacy adapter shim", style="python"
    )
    assert py_multi is not None
    assert py_multi.rules == frozenset({"SV003", "SV004"})

    js_line = parse_inline_ignore_comment(
        10, "// slopvet: ignore SV004 -- third-party typings broken", style="js"
    )
    assert js_line is not None
    assert js_line.rules == frozenset({"SV004"})

    js_block = parse_inline_ignore_comment(
        12, "/* slopvet: ignore SV003 -- benign socket close */", style="js"
    )
    assert js_block is not None
    assert js_block.rules == frozenset({"SV003"})

    # Invalid bare ignores (missing reason or empty reason) MUST NOT suppress
    assert parse_inline_ignore_comment(1, "# slopvet: ignore SV003", style="python") is None
    assert parse_inline_ignore_comment(2, "# slopvet: ignore SV003 --", style="python") is None
    assert parse_inline_ignore_comment(3, "# slopvet: ignore SV003 --   ", style="python") is None
    assert parse_inline_ignore_comment(4, "// slopvet: ignore SV003", style="js") is None
    assert parse_inline_ignore_comment(5, "// slopvet: ignore SV003 --  ", style="js") is None
    assert parse_inline_ignore_comment(6, "/* slopvet: ignore SV003 --  */", style="js") is None
    assert (
        parse_inline_ignore_comment(7, "# slopvet: ignore SV999 -- unknown", style="python")
        is None
    )


def test_inline_ignore_adjacency_does_not_leak_across_blank_lines() -> None:
    source = "\n".join(
        [
            "# slopvet: ignore SV003 -- applies only to immediate next block",
            "try:",
            "    work()",
            "except Exception:",
            "    pass",
            "",
            "# slopvet: ignore SV003 -- separated by blank line below",
            "",
            "except Exception:",
            "    pass",
        ]
    )
    lines = source.splitlines()
    ignores = parse_inline_ignores_from_text(source, style="python")

    # Line 9 is separated from line 7 by blank line 8 -> MUST NOT suppress.
    assert (
        is_suppressed_by_inline_ignore(
            rule_id="SV003",
            start_line=9,
            end_line=10,
            ignores_by_line=ignores,
            source_lines=lines,
            style="python",
            check_block_lines=True,
        )
        is None
    )

    # Line 2 is immediately below line 1 -> suppresses.
    hit = is_suppressed_by_inline_ignore(
        rule_id="SV003",
        start_line=2,
        end_line=5,
        ignores_by_line=ignores,
        source_lines=lines,
        style="python",
        check_block_lines=True,
    )
    assert hit is not None
    assert hit.reason == "applies only to immediate next block"


def test_default_config_test_paths() -> None:
    cfg = SlopVetConfig.default()
    assert cfg.is_test_file("tests/test_cli.py")
    assert cfg.is_test_file("src/billing/invoice.test.ts")
    assert cfg.is_test_file("src/ui/App.spec.tsx")
    assert cfg.is_test_file("pkg/__tests__/parser.js")
    assert not cfg.is_test_file("src/billing/invoice.ts")
    assert not cfg.is_test_file("src/slopvet/cli.py")
