"""Orchestration layer for file-scoped, diff-scoped, and PR-body SlopVet analysis."""

from __future__ import annotations

import time
from collections.abc import Sequence
from pathlib import Path

from ..config import (
    SlopVetConfig,
    normalize_posix_path,
    parse_inline_ignores_from_text,
)
from ..detector import ProseDetector
from ..diff_parser import (
    FileDiff,
    read_git_rev_file_text,
    read_staged_file_text,
)
from ..markdown_mask import LineIndex, mask_markdown
from ..models import (
    SV006_RULE_ID,
    AnalysisResult,
    Finding,
)
from ..unicode_tables import MATCH_NORMALIZATION
from .common import (
    ModifiedTargetIndex,
    classify_file,
    finalize_findings,
    line_range_intersects,
    scan_code_unicode,
)
from .go_analyzer import analyze_go_source
from .python_analyzer import analyze_python_source
from .ts_js_analyzer import analyze_ts_js_source

_OTHER_TEXT_CODE_EXTENSIONS: frozenset[str] = frozenset(
    {
        ".rs",
        ".java",
        ".kt",
        ".kts",
        ".c",
        ".h",
        ".cpp",
        ".hpp",
        ".cs",
        ".rb",
        ".php",
        ".swift",
        ".scala",
        ".sh",
        ".bash",
        ".zsh",
        ".yaml",
        ".yml",
        ".toml",
        ".json",
        ".xml",
        ".html",
        ".css",
        ".scss",
        ".sql",
    }
)


def _analyze_prose_document(
    text: str,
    *,
    file_path: str,
    config: SlopVetConfig,
    changed_lines: frozenset[int] | None = None,
) -> AnalysisResult:
    """Analyze a Markdown/text document with optional diff-scoping and ``SV006`` config."""
    started = time.perf_counter()
    sv006_cfg = config.rule_severity(SV006_RULE_ID)

    # If SV006 is explicitly disabled, return a clean zero-finding result.
    if sv006_cfg == "off":
        detector = ProseDetector(lang=config.lang)
        base = detector.analyze("", file_path=file_path)
        return AnalysisResult(
            file_path=file_path,
            lang=config.lang,
            word_count=0,
            synthetic_score=0.0,
            slop_count=0,
            slop_density_per_100_words=0.0,
            invisible_char_count=0,
            structural_count=0,
            sentence_metrics=base.sentence_metrics,
            typography=base.typography,
            formatting=base.formatting,
            invisible_chars=(),
            slop_matches=(),
            structural_matches=(),
            findings=(),
            protected_spans_count=0,
            duration_ms=round((time.perf_counter() - started) * 1000.0, 3),
            kind="prose",
            score_enabled=False,
        )

    detector = ProseDetector(lang=config.lang)
    ignores_by_line = parse_inline_ignores_from_text(text, style="markdown")
    source_lines = text.splitlines()

    if changed_lines is None:
        raw_res = detector.analyze(text, file_path=file_path, fail_above=config.fail_above)
        final_findings = finalize_findings(
            raw_res.findings,
            config=config,
            ignores_by_line=ignores_by_line,
            source_lines=source_lines,
            style="markdown",
        )
        score_enabled = sv006_cfg == "error"
        if final_findings == raw_res.findings and score_enabled == raw_res.score_enabled:
            return raw_res
        return AnalysisResult(
            file_path=raw_res.file_path,
            lang=raw_res.lang,
            word_count=raw_res.word_count,
            synthetic_score=raw_res.synthetic_score,
            slop_count=raw_res.slop_count,
            slop_density_per_100_words=raw_res.slop_density_per_100_words,
            invisible_char_count=raw_res.invisible_char_count,
            structural_count=raw_res.structural_count,
            sentence_metrics=raw_res.sentence_metrics,
            typography=raw_res.typography,
            formatting=raw_res.formatting,
            invisible_chars=raw_res.invisible_chars,
            slop_matches=raw_res.slop_matches,
            structural_matches=raw_res.structural_matches,
            findings=final_findings,
            protected_spans_count=raw_res.protected_spans_count,
            duration_ms=raw_res.duration_ms,
            kind="prose",
            score_enabled=score_enabled,
        )

    # Diff-scoped Markdown analysis: mask full document so multi-line fences stay protected,
    # then filter matches and score strictly on lines introduced/modified in the diff.
    masked_doc = mask_markdown(text)
    line_index = LineIndex(text)
    normalized_masked = masked_doc.masked.translate(MATCH_NORMALIZATION)
    lower_masked = normalized_masked.lower()

    all_invisible = detector.detect_invisible_chars(
        text, masked_doc=masked_doc, line_index=line_index
    )
    all_slop = detector.find_slop(
        text,
        masked_doc=masked_doc,
        line_index=line_index,
        _normalized_masked=normalized_masked,
        _lower_masked=lower_masked,
    )
    all_structural = detector.find_structural(
        text,
        masked_doc=masked_doc,
        line_index=line_index,
        _normalized_masked=normalized_masked,
        _lower_masked=lower_masked,
    )

    invisible = [inv for inv in all_invisible if inv.line in changed_lines]
    slop_matches = [
        m for m in all_slop if line_range_intersects(m.line, m.end_line, changed_lines)
    ]
    structural_matches = [
        m for m in all_structural if line_range_intersects(m.line, m.end_line, changed_lines)
    ]

    masked_lines = masked_doc.masked.splitlines()
    changed_masked_text = "\n".join(
        masked_lines[ln - 1] for ln in sorted(changed_lines) if 1 <= ln <= len(masked_lines)
    )
    changed_masked_doc = mask_markdown(changed_masked_text)

    word_count = sum(
        1 for tok in changed_masked_text.split() if any(ch.isalnum() for ch in tok)
    )
    sentence_metrics = detector.calculate_sentence_metrics(
        changed_masked_text, masked_doc=changed_masked_doc
    )
    typography = detector.calculate_typography(
        changed_masked_text, word_count, masked_doc=changed_masked_doc
    )
    formatting = detector.calculate_formatting(
        changed_masked_text, masked_doc=changed_masked_doc
    )

    slop_density = (len(slop_matches) / max(word_count, 1)) * 100.0 if word_count else 0.0
    # Avoid burstiness false positives on tiny bullet/changelog diffs (<25 words).
    burstiness_penalty = (
        max(0.0, (0.0 - sentence_metrics.burstiness) * 40.0)
        if word_count >= 25 and sentence_metrics.sentence_count >= 4
        else 0.0
    )
    invisible_penalty = float(min(len(invisible) * 15, 30))
    structural_penalty = float(min(len(structural_matches) * 8, 24))
    em_dash_penalty = min(max(0.0, typography.em_dash_per_100_words - 1.0) * 5.0, 10.0)
    formatting_penalty = float(
        min(formatting.bold_bullet_count * 2 + formatting.emoji_heading_count * 3, 10)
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

    raw_findings: list[Finding] = []
    for inv in invisible:
        context = f" inside {inv.protected_kind}" if inv.protected_kind else ""
        kind_label = (
            "bidirectional control (Trojan Source)"
            if inv.is_bidi
            else "hidden/invisible Unicode"
        )
        raw_findings.append(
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
        raw_findings.append(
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
        raw_findings.append(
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

    if synthetic_score > config.fail_above and not raw_findings:
        first_line = min(changed_lines) if changed_lines else 1
        raw_findings.append(
            Finding(
                rule_id=SV006_RULE_ID,
                severity="warning",
                category="synthetic-score",
                message=(
                    f"Synthetic prose score {synthetic_score:.1f} exceeds "
                    f"threshold {config.fail_above:.1f}"
                ),
                file_path=file_path,
                start_line=first_line,
                start_column=1,
                end_line=first_line,
                end_column=1,
                properties={
                    "category": "synthetic-score",
                    "syntheticScore": synthetic_score,
                    "threshold": config.fail_above,
                },
            )
        )

    final_findings = finalize_findings(
        raw_findings,
        config=config,
        ignores_by_line=ignores_by_line,
        source_lines=source_lines,
        style="markdown",
    )
    duration_ms = round((time.perf_counter() - started) * 1000.0, 3)

    return AnalysisResult(
        file_path=file_path,
        lang=config.lang,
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
        findings=final_findings,
        protected_spans_count=len(masked_doc.spans),
        duration_ms=duration_ms,
        kind="prose",
        score_enabled=(sv006_cfg == "error"),
    )


def analyze_file_content(
    text: str,
    *,
    file_path: str,
    config: SlopVetConfig | None = None,
    changed_lines: frozenset[int] | None = None,
    modified_targets: ModifiedTargetIndex | None = None,
) -> AnalysisResult | None:
    """Analyze one file's text using the appropriate Python, TS/JS, prose, or Unicode scanner."""
    cfg = config if config is not None else SlopVetConfig.default()
    kind = classify_file(file_path)

    if kind == "python":
        return analyze_python_source(
            text,
            file_path=file_path,
            config=cfg,
            changed_lines=changed_lines,
            modified_targets=modified_targets,
        )
    if kind in ("typescript", "tsx", "javascript"):
        return analyze_ts_js_source(
            text,
            file_path=file_path,
            file_kind=kind,
            config=cfg,
            changed_lines=changed_lines,
            modified_targets=modified_targets,
        )
    if kind == "go":
        return analyze_go_source(
            text,
            file_path=file_path,
            config=cfg,
            changed_lines=changed_lines,
        )
    if kind == "prose":
        return _analyze_prose_document(
            text,
            file_path=file_path,
            config=cfg,
            changed_lines=changed_lines,
        )

    # Other text source files: scan for Trojan Source / invisible Unicode (SV006).
    suffix = Path(file_path).suffix.lower()
    if suffix in _OTHER_TEXT_CODE_EXTENSIONS:
        started = time.perf_counter()
        raw_findings, invisible_chars = scan_code_unicode(
            text,
            file_path=file_path,
            changed_lines=changed_lines,
        )
        ignores = parse_inline_ignores_from_text(text, style="js")
        final = finalize_findings(
            raw_findings,
            config=cfg,
            ignores_by_line=ignores,
            source_lines=text.splitlines(),
            style="js",
        )
        return AnalysisResult.for_code(
            file_path=file_path,
            lang=suffix.lstrip(".") or "code",
            findings=final,
            invisible_chars=tuple(invisible_chars),
            duration_ms=round((time.perf_counter() - started) * 1000.0, 3),
        )

    return None


def analyze_pr_body(
    pr_body_text: str,
    *,
    file_path: str = "PR_BODY.md",
    config: SlopVetConfig | None = None,
) -> AnalysisResult:
    """Analyze a PR description body in full for synthetic prose and invisible Unicode (SV006)."""
    cfg = config if config is not None else SlopVetConfig.default()
    return _analyze_prose_document(
        pr_body_text,
        file_path=file_path,
        config=cfg,
        changed_lines=None,
    )


def _load_diff_file_text(
    rel_path: str,
    *,
    repo_root: Path,
    staged: bool,
    target_rev: str | None,
) -> str | None:
    if staged:
        return read_staged_file_text(rel_path, cwd=repo_root)
    if target_rev is not None:
        return read_git_rev_file_text(target_rev, rel_path, cwd=repo_root)
    full_path = repo_root / rel_path
    if not full_path.is_file():
        return None
    try:
        return full_path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return None


def analyze_diff(
    file_diffs: Sequence[FileDiff],
    *,
    repo_root: Path,
    config: SlopVetConfig | None = None,
    staged: bool = False,
    target_rev: str | None = None,
) -> list[AnalysisResult]:
    """Run diff-scoped AST + prose + Unicode analysis across all files in ``file_diffs``."""
    cfg = config if config is not None else SlopVetConfig.default()

    loaded_entries: list[tuple[FileDiff, str]] = []
    for fd in file_diffs:
        if fd.status == "deleted" or fd.is_binary:
            continue
        if not fd.added_lines:
            continue
        norm_path = normalize_posix_path(fd.path)
        if cfg.is_ignored(norm_path):
            continue
        text = _load_diff_file_text(
            norm_path,
            repo_root=repo_root,
            staged=staged,
            target_rev=target_rev,
        )
        if text is None:
            continue
        loaded_entries.append((fd, text))

    # Build modified production module index for SV002 self-mock detection.
    modified_targets = ModifiedTargetIndex.from_modified_files(
        [(fd.path, text) for fd, text in loaded_entries],
        config=cfg,
    )

    results: list[AnalysisResult] = []
    for fd, text in loaded_entries:
        norm_path = normalize_posix_path(fd.path)
        res = analyze_file_content(
            text,
            file_path=norm_path,
            config=cfg,
            changed_lines=fd.added_lines,
            modified_targets=modified_targets,
        )
        if res is not None:
            results.append(res)

    return results


def analyze_paths(
    paths: Sequence[Path],
    *,
    config: SlopVetConfig | None = None,
) -> list[AnalysisResult]:
    """Analyze explicit file paths (prose and/or code) in full-file mode."""
    cfg = config if config is not None else SlopVetConfig.default()
    loaded: list[tuple[Path, str]] = []
    for path in paths:
        norm = path.as_posix()
        if cfg.is_ignored(norm):
            continue
        text = path.read_text(encoding="utf-8")
        loaded.append((path, text))

    modified_targets = ModifiedTargetIndex.from_modified_files(
        [(p.as_posix(), text) for p, text in loaded],
        config=cfg,
    )

    results: list[AnalysisResult] = []
    for path, text in loaded:
        res = analyze_file_content(
            text,
            file_path=path.as_posix(),
            config=cfg,
            changed_lines=None,
            modified_targets=modified_targets,
        )
        if res is not None:
            results.append(res)
    return results
