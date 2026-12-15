"""Typed data models for SlopVet prose detection, masking, sanitization, and findings."""

from __future__ import annotations

import re
from bisect import bisect_right
from dataclasses import dataclass, field
from typing import Any, Literal

Severity = Literal["error", "warning", "note"]
AnalysisKind = Literal["prose", "code"]

SV001_RULE_ID = "SV001"
SV002_RULE_ID = "SV002"
SV003_RULE_ID = "SV003"
SV004_RULE_ID = "SV004"
SV005_RULE_ID = "SV005"
SV006_RULE_ID = "SV006"

ALL_RULE_IDS: tuple[str, ...] = (
    SV001_RULE_ID,
    SV002_RULE_ID,
    SV003_RULE_ID,
    SV004_RULE_ID,
    SV005_RULE_ID,
    SV006_RULE_ID,
)


@dataclass(frozen=True, slots=True)
class ProtectedSpan:
    """A half-open character span [start, end) protected from prose rules."""

    start: int
    end: int
    kind: str


@dataclass(frozen=True, slots=True)
class MaskedDocument:
    """Result of linear Markdown masking with exact length and newline preservation."""

    original: str
    masked: str
    spans: tuple[ProtectedSpan, ...]
    _span_starts: tuple[int, ...] = field(init=False, repr=False)

    def __post_init__(self) -> None:
        object.__setattr__(self, "_span_starts", tuple(s.start for s in self.spans))

    def span_kind_at(self, position: int) -> str | None:
        """Return the protected span kind containing ``position``, or None if unmasked."""
        idx = bisect_right(self._span_starts, position) - 1
        if idx >= 0:
            span = self.spans[idx]
            if span.start <= position < span.end:
                return span.kind
        return None


@dataclass(frozen=True, slots=True)
class SlopRule:
    """A compiled high-precision AI slop cliche pattern."""

    rule_id: str
    label: str
    pattern: str
    compiled: re.Pattern[str]
    required_literals: tuple[str, ...] = ()
    any_literals: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class StructuralRule:
    """A compiled structural AI prose pattern (flagged, not mechanically deleted)."""

    rule_id: str
    name: str
    pattern: str
    compiled: re.Pattern[str]
    required_literals: tuple[str, ...] = ()
    any_literals: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class ReplacementRule:
    """A compiled deterministic replacement rule for safe prose sanitization."""

    pattern: str
    replacement: str
    compiled: re.Pattern[str]
    required_literals: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class RulePack:
    """Declarative language rule pack loaded from ``rules/<lang>.yaml``."""

    lang: str
    name: str
    version: int
    slop_rules: tuple[SlopRule, ...]
    structural_rules: tuple[StructuralRule, ...]
    replacement_rules: tuple[ReplacementRule, ...]


@dataclass(frozen=True, slots=True)
class InvisibleCharMatch:
    """A hidden, zero-width, bidirectional, or stray variation-selector character."""

    char_code: str
    codepoint: str
    name: str
    position: int
    line: int
    column: int
    is_bidi: bool
    protected_kind: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "char_code": self.char_code,
            "codepoint": self.codepoint,
            "name": self.name,
            "position": self.position,
            "line": self.line,
            "column": self.column,
            "is_bidi": self.is_bidi,
            "protected_kind": self.protected_kind,
        }


@dataclass(frozen=True, slots=True)
class PatternMatch:
    """A regex match for an AI slop cliche or structural prose pattern."""

    rule_id: str
    label: str
    term: str
    start: int
    end: int
    line: int
    column: int
    end_line: int
    end_column: int
    pattern: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "rule_id": self.rule_id,
            "label": self.label,
            "term": self.term,
            "start": self.start,
            "end": self.end,
            "line": self.line,
            "column": self.column,
            "end_line": self.end_line,
            "end_column": self.end_column,
            "pattern": self.pattern,
        }


@dataclass(frozen=True, slots=True)
class SentenceMetrics:
    """Sentence-length distribution and burstiness metrics."""

    sentence_count: int
    avg_words_per_sentence: float
    std_dev_words: float
    burstiness: float

    def to_dict(self) -> dict[str, Any]:
        return {
            "sentence_count": self.sentence_count,
            "avg_words_per_sentence": self.avg_words_per_sentence,
            "std_dev_words": self.std_dev_words,
            "burstiness": self.burstiness,
        }


@dataclass(frozen=True, slots=True)
class TypographyMetrics:
    """Typographic markers associated with LLM-generated prose."""

    em_dash_count: int
    em_dash_per_100_words: float
    curly_quote_count: int
    ellipsis_char_count: int
    space_lookalike_count: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "em_dash_count": self.em_dash_count,
            "em_dash_per_100_words": self.em_dash_per_100_words,
            "curly_quote_count": self.curly_quote_count,
            "ellipsis_char_count": self.ellipsis_char_count,
            "space_lookalike_count": self.space_lookalike_count,
        }


@dataclass(frozen=True, slots=True)
class FormattingMetrics:
    """Markdown formatting signals common in synthetic listicles."""

    bold_segment_count: int
    bold_bullet_count: int
    emoji_heading_count: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "bold_segment_count": self.bold_segment_count,
            "bold_bullet_count": self.bold_bullet_count,
            "emoji_heading_count": self.emoji_heading_count,
        }


@dataclass(frozen=True, slots=True)
class Finding:
    """A structured diagnostic finding mapped to exact 1-based line and column offsets."""

    rule_id: str
    severity: Severity
    category: str
    message: str
    file_path: str
    start_line: int
    start_column: int
    end_line: int
    end_column: int
    properties: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "rule_id": self.rule_id,
            "severity": self.severity,
            "category": self.category,
            "message": self.message,
            "file_path": self.file_path,
            "start_line": self.start_line,
            "start_column": self.start_column,
            "end_line": self.end_line,
            "end_column": self.end_column,
            "properties": self.properties,
        }


@dataclass(frozen=True, slots=True)
class AnalysisResult:
    """Complete deterministic prose and Unicode analysis report for one document."""

    file_path: str
    lang: str
    word_count: int
    synthetic_score: float
    slop_count: int
    slop_density_per_100_words: float
    invisible_char_count: int
    structural_count: int
    sentence_metrics: SentenceMetrics
    typography: TypographyMetrics
    formatting: FormattingMetrics
    invisible_chars: tuple[InvisibleCharMatch, ...]
    slop_matches: tuple[PatternMatch, ...]
    structural_matches: tuple[PatternMatch, ...]
    findings: tuple[Finding, ...]
    protected_spans_count: int
    duration_ms: float
    kind: AnalysisKind = "prose"
    score_enabled: bool = True

    @classmethod
    def for_code(
        cls,
        *,
        file_path: str,
        lang: str,
        findings: tuple[Finding, ...],
        invisible_chars: tuple[InvisibleCharMatch, ...] = (),
        duration_ms: float = 0.0,
    ) -> AnalysisResult:
        """Build an ``AnalysisResult`` representing AST/Unicode checks on a source code file."""
        return cls(
            file_path=file_path,
            lang=lang,
            word_count=0,
            synthetic_score=0.0,
            slop_count=0,
            slop_density_per_100_words=0.0,
            invisible_char_count=len(invisible_chars),
            structural_count=0,
            sentence_metrics=SentenceMetrics(
                sentence_count=0,
                avg_words_per_sentence=0.0,
                std_dev_words=0.0,
                burstiness=0.0,
            ),
            typography=TypographyMetrics(
                em_dash_count=0,
                em_dash_per_100_words=0.0,
                curly_quote_count=0,
                ellipsis_char_count=0,
                space_lookalike_count=0,
            ),
            formatting=FormattingMetrics(
                bold_segment_count=0,
                bold_bullet_count=0,
                emoji_heading_count=0,
            ),
            invisible_chars=invisible_chars,
            slop_matches=(),
            structural_matches=(),
            findings=findings,
            protected_spans_count=0,
            duration_ms=duration_ms,
            kind="code",
            score_enabled=False,
        )

    @property
    def has_blocking_findings(self) -> bool:
        """True if at least one finding has ``error`` severity."""
        return any(f.severity == "error" for f in self.findings)

    def exceeds_threshold(self, fail_above: float) -> bool:
        """True if this document fails either blocking checks or the prose score threshold."""
        if self.has_blocking_findings:
            return True
        return self.kind == "prose" and self.score_enabled and self.synthetic_score > fail_above

    def to_dict(self) -> dict[str, Any]:
        return {
            "kind": self.kind,
            "file_path": self.file_path,
            "lang": self.lang,
            "word_count": self.word_count,
            "synthetic_score": self.synthetic_score,
            "slop_count": self.slop_count,
            "slop_density_per_100_words": self.slop_density_per_100_words,
            "invisible_char_count": self.invisible_char_count,
            "structural_count": self.structural_count,
            "protected_spans_count": self.protected_spans_count,
            "duration_ms": self.duration_ms,
            "has_blocking_findings": self.has_blocking_findings,
            "sentence_metrics": self.sentence_metrics.to_dict(),
            "typography": self.typography.to_dict(),
            "formatting": self.formatting.to_dict(),
            "invisible_chars": [m.to_dict() for m in self.invisible_chars],
            "slop_matches": [m.to_dict() for m in self.slop_matches],
            "structural_matches": [m.to_dict() for m in self.structural_matches],
            "findings": [f.to_dict() for f in self.findings],
        }


@dataclass(frozen=True, slots=True)
class CleanResult:
    """Result of deterministic Markdown-safe sanitization."""

    cleaned_text: str
    invisible_removed: int
    typography_normalized: int
    slop_replaced: int
    protected_spans_count: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "cleaned_text": self.cleaned_text,
            "invisible_removed": self.invisible_removed,
            "typography_normalized": self.typography_normalized,
            "slop_replaced": self.slop_replaced,
            "protected_spans_count": self.protected_spans_count,
        }
