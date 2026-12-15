"""Unit tests for ProseDetector (Fatuus Layer 0 invariants + Markdown + Trojan Source)."""

from __future__ import annotations

import pytest

from slopvet.detector import ProseDetector
from slopvet.models import SV006_RULE_ID


def test_detect_invisible_chars_basic() -> None:
    detector = ProseDetector(lang="pt")
    text = "Texto com marca\u200b invisível e\ufeff zero-width."
    invisibles = detector.detect_invisible_chars(text)
    assert len(invisibles) == 2
    assert invisibles[0].name == "Zero Width Space (ZWSP)"
    assert invisibles[1].name == "Zero Width No-Break Space (BOM)"


def test_detect_bidi_and_word_joiner_chars() -> None:
    detector = ProseDetector(lang="pt")
    text = "Texto\u202e com override\u202c, word joiner\u2060 e isolate\u2066."
    invisibles = detector.detect_invisible_chars(text)
    names = [i.name for i in invisibles]
    assert "Right-to-Left Override (RLO)" in names
    assert "Pop Directional Formatting (PDF)" in names
    assert "Word Joiner (WJ)" in names
    assert "Left-to-Right Isolate (LRI)" in names


def test_trojan_source_inside_fenced_code_still_caught_as_sv006_error() -> None:
    detector = ProseDetector(lang="en")
    text = (
        "# Safe Heading\n\n"
        "```python\n"
        "access_level = 'user'\n"
        "# Check if admin \u202e ⁦if is_admin⁩ ⁦\n"
        "```\n"
    )
    res = detector.analyze(text, file_path="README.md")
    assert res.invisible_char_count >= 1
    assert res.has_blocking_findings is True

    error_findings = [f for f in res.findings if f.severity == "error"]
    assert len(error_findings) == res.invisible_char_count
    rlo = [f for f in error_findings if f.properties.get("codepoint") == "U+202E"]
    assert len(rlo) == 1
    assert rlo[0].rule_id == SV006_RULE_ID
    assert rlo[0].start_line == 5
    assert rlo[0].properties["protectedKind"] == "fenced_code"
    assert rlo[0].properties["isBidi"] is True


def test_invisible_char_inside_inline_code_and_frontmatter_still_caught() -> None:
    detector = ProseDetector(lang="en")
    text = "---\ntitle: ok\u200b\n---\nRun `cmd\u202e` now.\n"
    res = detector.analyze(text, file_path="doc.md")
    assert res.invisible_char_count == 2
    assert res.has_blocking_findings is True
    kinds = {m.protected_kind for m in res.invisible_chars}
    assert kinds == {"frontmatter", "inline_code"}


def test_slop_inside_protected_markdown_spans_is_ignored() -> None:
    detector = ProseDetector(lang="en")
    text = (
        "---\n"
        "title: Delve into today's fast-paced world\n"
        "---\n\n"
        "Plain technical note.\n\n"
        "```python\n"
        "msg = \"Let us delve into a vibrant ecosystem and paradigm shift.\"\n"
        "```\n\n"
        "Use `delve into` and see https://example.com/delve-into/game-changer.\n"
        "File: src/delve_into/paradigm_shift.py\n"
    )
    res = detector.analyze(text, file_path="README.md")
    assert res.slop_count == 0
    assert res.structural_count == 0
    assert res.invisible_char_count == 0


def test_find_slop_pt() -> None:
    detector = ProseDetector(lang="pt")
    text = (
        "É importante ressaltar que no cenário atual a tecnologia desempenha um papel fundamental. "
        "Podemos mergulhar fundo em uma ampla gama de tópicos para desvendar os segredos."
    )
    slops = detector.find_slop(text)
    assert len(slops) >= 4
    terms = [s.term.lower() for s in slops]
    assert any("é importante ressaltar" in t for t in terms)
    assert any("no cenário atual" in t for t in terms)
    assert any("desempenha um papel fundamental" in t for t in terms)


def test_find_slop_en() -> None:
    detector = ProseDetector(lang="en")
    text = (
        "Let us delve into the vibrant ecosystem. This is a testament to the crucial role of AI. "
        "In conclusion, we are navigating the landscape of modern tech."
    )
    slops = detector.find_slop(text)
    assert len(slops) >= 4
    terms = [s.term.lower() for s in slops]
    assert any("delve into" in t for t in terms)
    assert any("a testament to" in t for t in terms)
    assert any("crucial role" in t for t in terms)


def test_find_slop_matches_curly_apostrophes_with_exact_offsets() -> None:
    detector = ProseDetector(lang="en")
    text = "Line 1.\nIt\u2019s worth noting that this works.\n"
    slops = detector.find_slop(text)
    assert len(slops) == 1
    assert slops[0].term == "It\u2019s worth noting"
    assert slops[0].line == 2
    assert slops[0].column == 1


@pytest.mark.parametrize(
    "sample,expected_id",
    [
        ("This is not only fast but also secure.", "EN_STRUCT_001"),
        ("It's not just about speed, it's about trust.", "EN_STRUCT_002"),
        ("It's not just a linter, it's a workflow shift.", "EN_STRUCT_002"),
        ("Whether you're a maintainer or a contributor, run checks.", "EN_STRUCT_003"),
        ("More than just a tool, it's a safeguard.", "EN_STRUCT_004"),
        ("It is less about syntax and more about clarity.", "EN_STRUCT_005"),
        ("In a world where agents ship diffs daily, verification counts.", "EN_STRUCT_006"),
        ("As we navigate distributed teams, tests matter.", "EN_STRUCT_007"),
        ("Build fast, scalable, and reliable services.", "EN_STRUCT_008"),
        ("Tools that streamline, optimize, and elevate CI.", "EN_STRUCT_009"),
        ("Here's why that matters: diffs drift fast.", "EN_STRUCT_010"),
        ("Let's dive in and inspect the parser.", "EN_STRUCT_011"),
        ("Gone are the days of manual copy-paste reviews.", "EN_STRUCT_012"),
        ("Think of it as a compiler for PR hygiene.", "EN_STRUCT_013"),
        ("Overall, this change represents a clean upgrade.", "EN_STRUCT_014"),
        ("While speed helps, correctness is what truly matters.", "EN_STRUCT_015"),
    ],
)
def test_en_structural_patterns_detected(sample: str, expected_id: str) -> None:
    detector = ProseDetector(lang="en")
    matches = detector.find_structural(sample)
    ids = [m.rule_id for m in matches]
    assert expected_id in ids


@pytest.mark.parametrize(
    "sample,expected_id",
    [
        ("Não é apenas rápido, é confiável.", "PT_STRUCT_001"),
        ("Não apenas melhora o tempo, mas também reduz erros.", "PT_STRUCT_002"),
        ("Não se trata de velocidade, mas de segurança do processo.", "PT_STRUCT_003"),
        ("Mais do que um script, é uma barreira técnica.", "PT_STRUCT_004"),
        ("Seja você um autor ou um revisor, rode os testes.", "PT_STRUCT_005"),
        ("Sistema rápido, escalável e confiável para produção.", "PT_STRUCT_006"),
    ],
)
def test_pt_structural_patterns_detected(sample: str, expected_id: str) -> None:
    detector = ProseDetector(lang="pt")
    matches = detector.find_structural(sample)
    ids = [m.rule_id for m in matches]
    assert expected_id in ids


def test_typography_metrics() -> None:
    detector = ProseDetector(lang="pt")
    text = (
        "O tempo mudou \u2014 e muito \u2014 nas \u201cúltimas\u201d "
        "semanas\u2026 com espaço\u00a0duro."
    )
    result = detector.analyze(text)
    assert result.typography.em_dash_count == 2
    assert result.typography.curly_quote_count == 2
    assert result.typography.ellipsis_char_count == 1
    assert result.typography.space_lookalike_count == 1


def test_formatting_metrics_ignore_code_blocks() -> None:
    detector = ProseDetector(lang="en")
    text = (
        "# \U0001f680 Launch Heading\n"
        "- **Point one:** detail\n"
        "- **Point two:** detail\n"
        "Paragraph with **bold** word.\n"
        "```python\n"
        "# \U0001f680 Comment inside code must not count\n"
        "- **Fake bullet in code:** ignored\n"
        "```\n"
    )
    result = detector.analyze(text)
    assert result.formatting.emoji_heading_count == 1
    assert result.formatting.bold_bullet_count == 2
    assert result.formatting.bold_segment_count == 3


def test_structural_matches_raise_synthetic_score() -> None:
    detector = ProseDetector(lang="en")
    clean_text = "The parser runs locally in under five milliseconds."
    structural_text = "It is not only fast but also secure for everyone involved."
    clean_score = detector.analyze(clean_text).synthetic_score
    structural_score = detector.analyze(structural_text).synthetic_score
    assert structural_score > clean_score


def test_burstiness_metric_uniform_vs_varied() -> None:
    detector = ProseDetector(lang="pt")
    uniform_text = (
        "Esta é a primeira frase do teste. Esta é a segunda frase do teste. "
        "Esta é a terceira frase do teste. Esta é a quarta frase do teste."
    )
    m_uniform = detector.calculate_sentence_metrics(uniform_text)
    assert m_uniform.std_dev_words < 1.0
    assert m_uniform.burstiness < 0.0

    varied_text = (
        "Sim. Absolutamente tudo mudou quando a arquitetura foi completamente reescrita "
        "após semanas de análise minuciosa. Não foi fácil. O time persistiu até o fim."
    )
    m_varied = detector.calculate_sentence_metrics(varied_text)
    assert m_varied.std_dev_words > 3.0
    assert m_varied.burstiness > m_uniform.burstiness


def test_empty_and_single_sentence_metrics() -> None:
    detector = ProseDetector(lang="en")
    empty = detector.analyze("")
    assert empty.word_count == 0
    assert empty.synthetic_score == 0.0
    assert empty.sentence_metrics.sentence_count == 0

    single = detector.analyze("Just one short sentence.")
    assert single.sentence_metrics.sentence_count == 1
    assert single.sentence_metrics.burstiness == 0.0
