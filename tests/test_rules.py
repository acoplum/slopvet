"""Unit tests for declarative YAML rule packs and prefilter soundness."""

from __future__ import annotations

from pathlib import Path

import pytest

from slopvet.detector import ProseDetector
from slopvet.rules import (
    RuleLoadError,
    load_rule_pack,
    load_rule_pack_from_file,
    normalize_lang,
    parse_rule_pack,
)


def test_en_rule_pack_counts_exceed_week1_target() -> None:
    pack = load_rule_pack("en")
    assert pack.lang == "en"
    assert len(pack.slop_rules) >= 35
    assert len(pack.structural_rules) >= 12
    assert len(pack.slop_rules) + len(pack.structural_rules) >= 50
    assert len(pack.replacement_rules) >= len(pack.slop_rules)


def test_pt_rule_pack_ports_all_36_fatuus_patterns() -> None:
    pack = load_rule_pack("pt")
    assert pack.lang == "pt"
    assert len(pack.slop_rules) == 36
    assert len(pack.structural_rules) >= 3
    assert len(pack.replacement_rules) >= 36


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("en", "en"),
        ("EN", "en"),
        ("en-US", "en"),
        ("en_GB", "en"),
        ("pt", "pt"),
        ("pt-BR", "pt"),
        ("pt_BR", "pt"),
    ],
)
def test_normalize_lang_valid(raw: str, expected: str) -> None:
    assert normalize_lang(raw) == expected


@pytest.mark.parametrize("bad_lang", ["", "fr", "es", "de", "unknown"])
def test_normalize_lang_rejects_unsupported(bad_lang: str) -> None:
    with pytest.raises(RuleLoadError):
        normalize_lang(bad_lang)


def test_parse_rule_pack_rejects_invalid_structures() -> None:
    with pytest.raises(RuleLoadError):
        parse_rule_pack(["not", "a", "dict"])

    with pytest.raises(RuleLoadError):
        parse_rule_pack({"name": "missing lang"})

    with pytest.raises(RuleLoadError):
        parse_rule_pack({"lang": "pt"}, expected_lang="en")

    with pytest.raises(RuleLoadError):
        parse_rule_pack(
            {
                "lang": "en",
                "slop_patterns": [
                    {"id": "DUP", "pattern": r"\bfoo\b"},
                    {"id": "DUP", "pattern": r"\bbar\b"},
                ],
            }
        )

    with pytest.raises(RuleLoadError):
        parse_rule_pack(
            {
                "lang": "en",
                "slop_patterns": [{"id": "BAD_RE", "pattern": "[unclosed"}],
            }
        )


def test_load_rule_pack_from_custom_yaml(tmp_path: Path) -> None:
    yaml_file = tmp_path / "custom.yaml"
    yaml_file.write_text(
        (
            "version: 1\n"
            "lang: en\n"
            "name: Custom\n"
            "slop_patterns:\n"
            "  - id: CUSTOM_1\n"
            "    label: magic phrase\n"
            "    pattern: '\\bmagic phrase\\b'\n"
            "    replacement: 'plain phrase'\n"
            "structural_patterns: []\n"
        ),
        encoding="utf-8",
    )
    pack = load_rule_pack_from_file(yaml_file)
    assert len(pack.slop_rules) == 1
    assert pack.slop_rules[0].rule_id == "CUSTOM_1"


def test_load_rule_pack_from_missing_or_invalid_file(tmp_path: Path) -> None:
    with pytest.raises(RuleLoadError):
        load_rule_pack_from_file(tmp_path / "missing.yaml")

    broken = tmp_path / "broken.yaml"
    broken.write_text("lang: [\n", encoding="utf-8")
    with pytest.raises(RuleLoadError):
        load_rule_pack_from_file(broken)


@pytest.mark.parametrize("lang", ["en", "pt"])
def test_literal_prefilter_soundness_matches_full_regex_scan(lang: str) -> None:
    """Prefiltered detection must produce exact parity with unprefiltered regex scanning."""
    pack = load_rule_pack(lang)
    detector = ProseDetector(lang=lang, rule_pack=pack)

    corpus = (
        "Let us delve into this cutting-edge seamless refactor. "
        "It's not just about speed, it's about reliability. "
        "Here's why that matters: fast, scalable, and reliable systems "
        "streamline, optimize, and elevate workflows. "
        "Imagine a world where gone are the days of manual checks. "
        "Overall, this change represents a paradigm shift. "
        "É importante ressaltar que no cenário atual não se trata de sorte, mas de método. "
        "Mais do que um ajuste, é um divisor de águas rápido, moderno e escalável."
    )

    prefiltered_slop = {(m.rule_id, m.start, m.end) for m in detector.find_slop(corpus)}
    direct_slop = {
        (rule.rule_id, m.start(), m.end())
        for rule in pack.slop_rules
        for m in rule.compiled.finditer(corpus)
    }
    assert prefiltered_slop == direct_slop

    prefiltered_struct = {
        (m.rule_id, m.start, m.end) for m in detector.find_structural(corpus)
    }
    direct_struct = {
        (rule.rule_id, m.start(), m.end())
        for rule in pack.structural_rules
        for m in rule.compiled.finditer(corpus)
    }
    assert prefiltered_struct == direct_struct
