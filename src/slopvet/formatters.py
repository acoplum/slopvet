"""Output formatters (text, json, sarif, markdown) for ``slopvet check``."""

from __future__ import annotations

import json
from collections.abc import Sequence

from .models import AnalysisResult
from .sarif import build_sarif_report


def format_text(results: Sequence[AnalysisResult], *, fail_above: float) -> str:
    """Render concise, grep-friendly terminal diagnostics for prose and AST findings."""
    lines: list[str] = []
    total_errors = 0
    total_warnings = 0

    for res in results:
        errors = sum(1 for f in res.findings if f.severity == "error")
        warnings = sum(1 for f in res.findings if f.severity == "warning")
        total_errors += errors
        total_warnings += warnings

        if not res.findings and not res.exceeds_threshold(fail_above):
            if res.kind == "code":
                lines.append(f"{res.file_path}: OK (0 findings, {res.duration_ms:.1f}ms)")
            else:
                lines.append(
                    f"{res.file_path}: OK "
                    f"(score={res.synthetic_score:.1f}/100, threshold={fail_above:.1f}, "
                    f"0 findings, {res.duration_ms:.1f}ms)"
                )
            continue

        for finding in res.findings:
            lines.append(
                f"{finding.file_path}:{finding.start_line}:{finding.start_column} "
                f"[{finding.severity}] {finding.rule_id} {finding.message}"
            )
        status = "FAIL" if res.exceeds_threshold(fail_above) else "PASS"
        if res.kind == "code":
            lines.append(
                f"{res.file_path}: {status} "
                f"({errors} error(s), {warnings} warning(s), {res.duration_ms:.1f}ms)"
            )
        else:
            lines.append(
                f"{res.file_path}: {status} "
                f"(score={res.synthetic_score:.1f}/100, threshold={fail_above:.1f}, "
                f"{errors} error(s), {warnings} warning(s), {res.duration_ms:.1f}ms)"
            )

    failed = any(res.exceeds_threshold(fail_above) for res in results)
    exit_code = 1 if failed else 0
    lines.append(
        f"Summary: {len(results)} file(s) checked | "
        f"{total_errors} error(s), {total_warnings} warning(s) | exit {exit_code}"
    )
    return "\n".join(lines)


def format_json(results: Sequence[AnalysisResult], *, fail_above: float) -> str:
    """Render machine-readable JSON diagnostics."""
    failed = any(res.exceeds_threshold(fail_above) for res in results)
    payload = {
        "threshold": fail_above,
        "passed": not failed,
        "file_count": len(results),
        "error_count": sum(
            1 for res in results for f in res.findings if f.severity == "error"
        ),
        "warning_count": sum(
            1 for res in results for f in res.findings if f.severity == "warning"
        ),
        "results": [res.to_dict() for res in results],
    }
    return json.dumps(payload, indent=2, ensure_ascii=False)


def format_sarif(
    results: Sequence[AnalysisResult],
    *,
    tool_version: str = "0.2.0",
) -> str:
    """Render a SARIF 2.1.0 JSON report."""
    report = build_sarif_report(results, tool_version=tool_version)
    return json.dumps(report, indent=2, ensure_ascii=False)


def format_markdown(results: Sequence[AnalysisResult], *, fail_above: float) -> str:
    """Render a compact Markdown report suitable for PR comments."""
    failed = any(res.exceeds_threshold(fail_above) for res in results)
    status_label = "FAIL" if failed else "PASS"
    lines: list[str] = [
        f"## SlopVet Report ({status_label})",
        "",
        "| File | Type | Score | Errors | Warnings | Status |",
        "| --- | --- | ---: | ---: | ---: | --- |",
    ]
    for res in results:
        errors = sum(1 for f in res.findings if f.severity == "error")
        warnings = sum(1 for f in res.findings if f.severity == "warning")
        row_status = "FAIL" if res.exceeds_threshold(fail_above) else "PASS"
        score_cell = "-" if res.kind == "code" else f"{res.synthetic_score:.1f}/{fail_above:.1f}"
        lines.append(
            f"| `{res.file_path}` | `{res.lang}` | {score_cell} "
            f"| {errors} | {warnings} | {row_status} |"
        )

    all_findings = [f for res in results for f in res.findings]
    if all_findings:
        lines.extend(["", "### Findings", ""])
        for f in all_findings:
            lines.append(
                f"- `{f.file_path}:{f.start_line}:{f.start_column}` "
                f"**[{f.severity}]** `{f.rule_id}` — {f.message}"
            )

    return "\n".join(lines)
