"""Deterministic Markdown-safe prose, structural, and Unicode detector.

Prose detection layer originated from acoplum/fatuus Layer 0 (Apache-2.0).
"""

from __future__ import annotations

import math
import re
import time

from .markdown_mask import LineIndex, mask_markdown
from .models import (
    SV006_RULE_ID,
    AnalysisResult,
    Finding,
    FormattingMetrics,
    InvisibleCharMatch,
    MaskedDocument,
    PatternMatch,
    RulePack,
    SentenceMetrics,
    TypographyMetrics,
)
from .rules import load_rule_pack
from .unicode_tables import (
    BIDI_CONTROL_CHARS,
    MATCH_NORMALIZATION,
    SPACE_LOOKALIKE_CHARS,
    TYPOGRAPHIC_REPLACEMENTS,
    VARIATION_SELECTORS,
    ZERO_WIDTH_CHARS,
    format_codepoint,
    is_emoji_base,
)

_EM_DASH_RE = re.compile(r"[\u2013\u2014]")
_BOLD_SEGMENT_RE = re.compile(r"\*\*[^*\n]+\*\*")
_BOLD_BULLET_RE = re.compile(r"^[ \t]*[-*\u2022][ \t]+\*\*[^*\n]+\*\*", re.MULTILINE)
_HEADING_RE = re.compile(r"^#{1,6}[ \t]+(.+)$", re.MULTILINE)
_SENTENCE_SPLIT_RE = re.compile(r"(?:[.!?]+(?:\s+|$)|\n[ \t]*\n+)")
_MD_LINE_PREFIX_RE = re.compile(r"^[ \t]*(?:#{1,6}[ \t]+|[-*\u2022>]+[ \t]+)", re.MULTILINE)

_SEVERITY_RANK: dict[str, int] = {"error": 0, "warning": 1, "note": 2}


def _has_emoji(text: str) -> bool:
    return any(is_emoji_base(char) and not char.isascii() for char in text)


def _count_prose_words(text: str) -> int:
    """Count words in masked prose while ignoring bare Markdown punctuation tokens."""
    return sum(1 for token in text.split() if any(ch.isalnum() for ch in token))


class ProseDetector:
    """Deterministic (<50 ms/doc, zero-LLM) prose and Unicode synthetic marker detector."""

    def __init__(self, lang: str = "en", rule_pack: RulePack | None = None) -> None:
        self.rule_pack = rule_pack if rule_pack is not None else load_rule_pack(lang)
        self.lang = self.rule_pack.lang

    def detect_invisible_chars(
        self,
        text: str,
        *,
        masked_doc: MaskedDocument | None = None,
        line_index: LineIndex | None = None,
    ) -> list[InvisibleCharMatch]:
        """Detect invisible, zero-width, bidi control, and stray variation-selector chars.

        Always scans RAW ``text`` (never masked) so Trojan Source bidirectional controls
        and Unicode watermarks inside code blocks, inline code, frontmatter, or URLs
        are reported as critical ``SV006`` findings.
        """
        index = line_index if line_index is not None else LineIndex(text)
        found: list[InvisibleCharMatch] = []
        for i, char in enumerate(text):
            if char in ZERO_WIDTH_CHARS:
                name = ZERO_WIDTH_CHARS[char]
            elif char in VARIATION_SELECTORS and not (i > 0 and is_emoji_base(text[i - 1])):
                name = VARIATION_SELECTORS[char]
            else:
                continue

            line, col = index.offset_to_line_col(i)
            protected_kind = masked_doc.span_kind_at(i) if masked_doc is not None else None
            found.append(
                InvisibleCharMatch(
                    char_code=hex(ord(char)),
                    codepoint=format_codepoint(char),
                    name=name,
                    position=i,
                    line=line,
                    column=col,
                    is_bidi=char in BIDI_CONTROL_CHARS,
                    protected_kind=protected_kind,
                )
            )
        return found

    def find_slop(
        self,
        text: str,
        *,
        masked_doc: MaskedDocument | None = None,
        line_index: LineIndex | None = None,
        _normalized_masked: str | None = None,
        _lower_masked: str | None = None,
    ) -> list[PatternMatch]:
        """Find AI slop cliches in Markdown-masked prose with exact original offsets."""
        doc = masked_doc if masked_doc is not None else mask_markdown(text)
        index = line_index if line_index is not None else LineIndex(text)
        normalized = (
            _normalized_masked
            if _normalized_masked is not None
            else doc.masked.translate(MATCH_NORMALIZATION)
        )
        lower_masked = _lower_masked if _lower_masked is not None else normalized.lower()

        matches: list[PatternMatch] = []
        for rule in self.rule_pack.slop_rules:
            if rule.required_literals and not all(
                lit in lower_masked for lit in rule.required_literals
            ):
                continue
            if rule.any_literals and not any(lit in lower_masked for lit in rule.any_literals):
                continue
            for match in rule.compiled.finditer(normalized):
                start, end = match.start(), match.end()
                line, col = index.offset_to_line_col(start)
                end_line, end_col = index.offset_to_line_col(end)
                matches.append(
                    PatternMatch(
                        rule_id=rule.rule_id,
                        label=rule.label,
                        term=text[start:end],
                        start=start,
                        end=end,
                        line=line,
                        column=col,
                        end_line=end_line,
                        end_column=end_col,
                        pattern=rule.pattern,
                    )
                )
        matches.sort(key=lambda m: (m.start, m.end, m.rule_id))
        return matches

    def find_structural(
        self,
        text: str,
        *,
        masked_doc: MaskedDocument | None = None,
        line_index: LineIndex | None = None,
        _normalized_masked: str | None = None,
        _lower_masked: str | None = None,
    ) -> list[PatternMatch]:
        """Find structural AI prose patterns in Markdown-masked prose."""
        doc = masked_doc if masked_doc is not None else mask_markdown(text)
        index = line_index if line_index is not None else LineIndex(text)
        normalized = (
            _normalized_masked
            if _normalized_masked is not None
            else doc.masked.translate(MATCH_NORMALIZATION)
        )
        lower_masked = _lower_masked if _lower_masked is not None else normalized.lower()

        matches: list[PatternMatch] = []
        for rule in self.rule_pack.structural_rules:
            if rule.required_literals and not all(
                lit in lower_masked for lit in rule.required_literals
            ):
                continue
            if rule.any_literals and not any(lit in lower_masked for lit in rule.any_literals):
                continue
            for match in rule.compiled.finditer(normalized):
                start, end = match.start(), match.end()
                line, col = index.offset_to_line_col(start)
                end_line, end_col = index.offset_to_line_col(end)
                matches.append(
                    PatternMatch(
                        rule_id=rule.rule_id,
                        label=rule.name,
                        term=text[start:end],
                        start=start,
                        end=end,
                        line=line,
                        column=col,
                        end_line=end_line,
                        end_column=end_col,
                        pattern=rule.pattern,
                    )
                )
        matches.sort(key=lambda m: (m.start, m.end, m.rule_id))
        return matches

    def calculate_typography(
        self,
        text: str,
        word_count: int,
        *,
        masked_doc: MaskedDocument | None = None,
    ) -> TypographyMetrics:
        """Compute typographic signals (em-dash density, curly quotes, ellipsis, spaces)."""
        prose = masked_doc.masked if masked_doc is not None else mask_markdown(text).masked
        em_dash_count = len(_EM_DASH_RE.findall(prose))
        curly_count = sum(
            prose.count(char) for char in TYPOGRAPHIC_REPLACEMENTS if char != "\u2026"
        )
        ellipsis_count = prose.count("\u2026")
        space_lookalike_count = sum(prose.count(char) for char in SPACE_LOOKALIKE_CHARS)
        per_100 = (em_dash_count / max(word_count, 1)) * 100.0 if word_count else 0.0
        return TypographyMetrics(
            em_dash_count=em_dash_count,
            em_dash_per_100_words=round(per_100, 2),
            curly_quote_count=curly_count,
            ellipsis_char_count=ellipsis_count,
            space_lookalike_count=space_lookalike_count,
        )

    def calculate_formatting(
        self,
        text: str,
        *,
        masked_doc: MaskedDocument | None = None,
    ) -> FormattingMetrics:
        """Compute Markdown listicle formatting signals on masked prose."""
        prose = masked_doc.masked if masked_doc is not None else mask_markdown(text).masked
        headings = _HEADING_RE.findall(prose)
        return FormattingMetrics(
            bold_segment_count=len(_BOLD_SEGMENT_RE.findall(prose)),
            bold_bullet_count=len(_BOLD_BULLET_RE.findall(prose)),
            emoji_heading_count=sum(1 for heading in headings if _has_emoji(heading)),
        )

    def calculate_sentence_metrics(
        self,
        text: str,
        *,
        masked_doc: MaskedDocument | None = None,
    ) -> SentenceMetrics:
        """Compute sentence distribution and burstiness ``B = (std - mean) / (std + mean)``."""
        prose = masked_doc.masked if masked_doc is not None else mask_markdown(text).masked
        word_counts: list[int] = []
        for raw_sentence in _SENTENCE_SPLIT_RE.split(prose):
            cleaned = _MD_LINE_PREFIX_RE.sub("", raw_sentence).strip()
            if not cleaned:
                continue
            words_in_sentence = _count_prose_words(cleaned)
            if words_in_sentence > 0:
                word_counts.append(words_in_sentence)

        if not word_counts:
            return SentenceMetrics(
                sentence_count=0,
                avg_words_per_sentence=0.0,
                std_dev_words=0.0,
                burstiness=0.0,
            )

        count = len(word_counts)
        avg = sum(word_counts) / count

        if count < 2:
            return SentenceMetrics(
                sentence_count=count,
                avg_words_per_sentence=round(avg, 2),
                std_dev_words=0.0,
                burstiness=0.0,
            )

        variance = sum((x - avg) ** 2 for x in word_counts) / count
        std_dev = math.sqrt(variance)
        burstiness = (std_dev - avg) / (std_dev + avg) if (std_dev + avg) > 0 else 0.0

        return SentenceMetrics(
            sentence_count=count,
            avg_words_per_sentence=round(avg, 2),
            std_dev_words=round(std_dev, 2),
            burstiness=round(burstiness, 3),
        )

    def analyze(
        self,
        text: str,
        *,
        file_path: str = "<stdin>",
        fail_above: float | None = None,
    ) -> AnalysisResult:
        """Run full Markdown-safe prose + raw Unicode/Trojan Source analysis."""
        started = time.perf_counter()

        masked_doc = mask_markdown(text)
        line_index = LineIndex(text)
        normalized_masked = masked_doc.masked.translate(MATCH_NORMALIZATION)
        lower_masked = normalized_masked.lower()

        word_count = _count_prose_words(masked_doc.masked)
        invisible = self.detect_invisible_chars(
            text, masked_doc=masked_doc, line_index=line_index
        )
        slop_matches = self.find_slop(
            text,
            masked_doc=masked_doc,
            line_index=line_index,
            _normalized_masked=normalized_masked,
            _lower_masked=lower_masked,
        )
        structural_matches = self.find_structural(
            text,
            masked_doc=masked_doc,
            line_index=line_index,
            _normalized_masked=normalized_masked,
            _lower_masked=lower_masked,
        )
        sentence_metrics = self.calculate_sentence_metrics(text, masked_doc=masked_doc)
        typography = self.calculate_typography(text, word_count, masked_doc=masked_doc)
        formatting = self.calculate_formatting(text, masked_doc=masked_doc)

        # Synthetic score (0 = organic, 100 = artificial), ported from Fatuus Layer 0.
        slop_density = (len(slop_matches) / max(word_count, 1)) * 100.0 if word_count else 0.0
        burstiness_penalty = max(0.0, (0.0 - sentence_metrics.burstiness) * 40.0)
        invisible_penalty = float(min(len(invisible) * 15, 30))
        structural_penalty = float(min(len(structural_matches) * 8, 24))
        em_dash_penalty = min(
            max(0.0, typography.em_dash_per_100_words - 1.0) * 5.0,
            10.0,
        )
        formatting_penalty = float(
            min(
                formatting.bold_bullet_count * 2 + formatting.emoji_heading_count * 3,
                10,
            )
        )

        raw_score = (
            (slop_density * 20.0)
            + burstiness_penalty
            + invisible_penalty
            + structural_penalty
            + em_dash_penalty
            + formatting_penalty
        )
        synthetic_score = min(100.0, round(raw_score, 1))

        findings: list[Finding] = []
        for inv in invisible:
            context = f" inside {inv.protected_kind}" if inv.protected_kind else ""
            kind_label = (
                "bidirectional control (Trojan Source)"
                if inv.is_bidi
                else "hidden/invisible Unicode"
            )
            findings.append(
                Finding(
                    rule_id=SV006_RULE_ID,
                    severity="error",
                    category="unicode-bidi" if inv.is_bidi else "unicode-invisible",
                    message=(
                        f"Critical {kind_label} character detected{context}: "
                        f"{inv.name} ({inv.codepoint})"
                    ),
                    file_path=file_path,
                    start_line=inv.line,
                    start_column=inv.column,
                    end_line=inv.line,
                    end_column=inv.column + 1,
                    properties={
                        "category": "unicode-bidi" if inv.is_bidi else "unicode-invisible",
                        "codepoint": inv.codepoint,
                        "charCode": inv.char_code,
                        "isBidi": inv.is_bidi,
                        "protectedKind": inv.protected_kind,
                    },
                )
            )

        for match in slop_matches:
            findings.append(
                Finding(
                    rule_id=SV006_RULE_ID,
                    severity="warning",
                    category="prose-slop",
                    message=f'AI slop cliche ({match.rule_id}): "{match.term}"',
                    file_path=file_path,
                    start_line=match.line,
                    start_column=match.column,
                    end_line=match.end_line,
                    end_column=match.end_column,
                    properties={
                        "category": "prose-slop",
                        "patternId": match.rule_id,
                        "label": match.label,
                        "term": match.term,
                    },
                )
            )

        for match in structural_matches:
            findings.append(
                Finding(
                    rule_id=SV006_RULE_ID,
                    severity="warning",
                    category="prose-structural",
                    message=f'Structural AI prose pattern ({match.label}): "{match.term}"',
                    file_path=file_path,
                    start_line=match.line,
                    start_column=match.column,
                    end_line=match.end_line,
                    end_column=match.end_column,
                    properties={
                        "category": "prose-structural",
                        "patternId": match.rule_id,
                        "label": match.label,
                        "term": match.term,
                    },
                )
            )

        if fail_above is not None and synthetic_score > fail_above and not findings:
            findings.append(
                Finding(
                    rule_id=SV006_RULE_ID,
                    severity="warning",
                    category="synthetic-score",
                    message=(
                        f"Synthetic prose score {synthetic_score:.1f} exceeds "
                        f"threshold {fail_above:.1f}"
                    ),
                    file_path=file_path,
                    start_line=1,
                    start_column=1,
                    end_line=1,
                    end_column=1,
                    properties={
                        "category": "synthetic-score",
                        "syntheticScore": synthetic_score,
                        "threshold": fail_above,
                    },
                )
            )

        findings.sort(
            key=lambda f: (
                _SEVERITY_RANK.get(f.severity, 9),
                f.start_line,
                f.start_column,
                f.category,
            )
        )

        duration_ms = round((time.perf_counter() - started) * 1000.0, 3)

        return AnalysisResult(
            file_path=file_path,
            lang=self.lang,
            word_count=word_count,
            synthetic_score=synthetic_score,
            slop_count=len(slop_matches),
            slop_density_per_100_words=round(slop_density, 2),
            invisible_char_count=len(invisible),
            structural_count=len(structural_matches),
            sentence_metrics=sentence_metrics,
            typography=typography,
            formatting=formatting,
            invisible_chars=tuple(invisible),
            slop_matches=tuple(slop_matches),
            structural_matches=tuple(structural_matches),
            findings=tuple(findings),
            protected_spans_count=len(masked_doc.spans),
            duration_ms=duration_ms,
        )
