"""Unit tests for Unicode character tables and Fatuus Layer 0 invariants."""

from __future__ import annotations

import pytest

from slopvet.detector import ProseDetector
from slopvet.sanitizer import ProseSanitizer
from slopvet.unicode_tables import (
    BIDI_CONTROL_CHARS,
    LINE_SEPARATOR_CHARS,
    SPACE_LOOKALIKE_CHARS,
    TYPOGRAPHIC_REPLACEMENTS,
    VARIATION_SELECTORS,
    ZERO_WIDTH_CHARS,
    format_codepoint,
    is_emoji_base,
)


def test_unicode_table_exact_counts() -> None:
    assert len(ZERO_WIDTH_CHARS) == 22
    assert len(VARIATION_SELECTORS) == 16
    assert len(SPACE_LOOKALIKE_CHARS) == 15
    assert len(LINE_SEPARATOR_CHARS) == 2
    assert len(TYPOGRAPHIC_REPLACEMENTS) == 9
    assert BIDI_CONTROL_CHARS.issubset(ZERO_WIDTH_CHARS.keys())


@pytest.mark.parametrize("char,expected_name", list(ZERO_WIDTH_CHARS.items()))
def test_every_invisible_or_bidi_char_detected_and_removed(
    char: str, expected_name: str
) -> None:
    detector = ProseDetector(lang="en")
    sanitizer = ProseSanitizer(lang="en")
    sample = f"alpha{char}beta"

    found = detector.detect_invisible_chars(sample)
    assert len(found) == 1
    assert found[0].name == expected_name
    assert found[0].position == 5
    assert found[0].line == 1
    assert found[0].column == 6
    assert found[0].codepoint == format_codepoint(char)
    assert found[0].is_bidi is (char in BIDI_CONTROL_CHARS)

    cleaned, removed = sanitizer.remove_invisible_chars(sample)
    assert cleaned == "alphabeta"
    assert removed == 1


@pytest.mark.parametrize("vs_char", list(VARIATION_SELECTORS.keys()))
def test_variation_selectors_outside_emoji_detected_and_removed(vs_char: str) -> None:
    detector = ProseDetector(lang="en")
    sanitizer = ProseSanitizer(lang="en")
    sample = f"word{vs_char} next"

    found = detector.detect_invisible_chars(sample)
    assert len(found) == 1
    assert "Variation Selector" in found[0].name

    cleaned, removed = sanitizer.remove_invisible_chars(sample)
    assert cleaned == "word next"
    assert removed == 1


@pytest.mark.parametrize("emoji_base", ["\u2714", "\U0001f680", "\u00a9", "1", "#"])
def test_variation_selector_after_emoji_base_is_preserved(emoji_base: str) -> None:
    assert is_emoji_base(emoji_base)
    detector = ProseDetector(lang="en")
    sanitizer = ProseSanitizer(lang="en")
    sample = f"Done {emoji_base}\ufe0f ok."

    assert detector.detect_invisible_chars(sample) == []
    cleaned, removed = sanitizer.remove_invisible_chars(sample)
    assert cleaned == sample
    assert removed == 0


def test_all_15_space_lookalikes_counted_and_normalized() -> None:
    detector = ProseDetector(lang="en")
    sanitizer = ProseSanitizer(lang="en")
    sample = "x".join(SPACE_LOOKALIKE_CHARS.keys())

    typo = detector.calculate_typography(sample, word_count=16)
    assert typo.space_lookalike_count == 15

    normalized, count = sanitizer.normalize_typography(sample)
    assert count == 15
    assert normalized == "x".join([" "] * 15)


def test_line_separators_normalized_to_newline() -> None:
    sanitizer = ProseSanitizer(lang="en")
    sample = "line1\u2028line2\u2029line3"
    normalized, count = sanitizer.normalize_typography(sample)
    assert normalized == "line1\nline2\nline3"
    assert count == 2


def test_typographic_replacements_preserve_em_and_en_dashes() -> None:
    sanitizer = ProseSanitizer(lang="en")
    sample = "\u201cQuoted\u201d \u2018single\u2019 \u2026 keep \u2014 em and \u2013 en."
    normalized, count = sanitizer.normalize_typography(sample)
    assert normalized == '"Quoted" \'single\' ... keep \u2014 em and \u2013 en.'
    assert count == 5
