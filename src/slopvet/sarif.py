"""SARIF 2.1.0 report builder compatible with GitHub Code Scanning."""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import PurePath
from typing import Any

from .models import (
    SV001_RULE_ID,
    SV002_RULE_ID,
    SV003_RULE_ID,
    SV004_RULE_ID,
    SV005_RULE_ID,
    SV006_RULE_ID,
    AnalysisResult,
    Finding,
)

SARIF_SCHEMA_URI = "https://json.schemastore.org/sarif-2.1.0.json"
SARIF_VERSION = "2.1.0"
TOOL_NAME = "SlopVet"
TOOL_INFO_URI = "https://github.com/acoplum/slopvet"

_RULE_DESCRIPTORS: dict[str, dict[str, Any]] = {
    SV001_RULE_ID: {
        "id": SV001_RULE_ID,
        "name": "AssertionlessOrTautologicalTest",
        "shortDescription": {
            "text": "Test function has no real assertions or contains only tautological assertions."
        },
        "fullDescription": {
            "text": (
                "Detects newly added or modified test functions that lack real assertions "
                "(assert, expect, pytest.raises, assertRaises, t.Error/t.Fatal, "
                "assert.*/require.*) or only execute trivial tautologies such as 'assert True', "
                "'expect(1).toBe(1)', or 'assert.True(t, true)'."
            )
        },
        "helpUri": f"{TOOL_INFO_URI}#sv001",
        "defaultConfiguration": {"level": "error"},
        "properties": {
            "tags": ["testing", "quality", "correctness"],
            "precision": "high",
        },
    },
    SV002_RULE_ID: {
        "id": SV002_RULE_ID,
        "name": "SelfMockingOrOverMockedTest",
        "shortDescription": {
            "text": (
                "Test mocks the modified target module or over-mocks without behavioral assertions."
            )
        },
        "fullDescription": {
            "text": (
                "Detects tests in a diff that mock the exact production module modified in the "
                "same diff (vi.mock, jest.mock, unittest.mock.patch, monkeypatch.setattr) or "
                "exceed the configured mock ratio with zero real behavioral assertions."
            )
        },
        "helpUri": f"{TOOL_INFO_URI}#sv002",
        "defaultConfiguration": {"level": "error"},
        "properties": {
            "tags": ["testing", "quality", "mocking"],
            "precision": "high",
        },
    },
    SV003_RULE_ID: {
        "id": SV003_RULE_ID,
        "name": "SilentExceptionSwallowing",
        "shortDescription": {
            "text": "Exception or promise rejection is silently swallowed without handling."
        },
        "fullDescription": {
            "text": (
                "Detects newly introduced silent exception handlers (Python 'except: pass'/'...', "
                "JS/TS empty 'catch {}' / '.catch(() => {})', or Go ignored errors / empty "
                "'if err != nil {}') lacking logging, rethrow, structured error return, or an "
                "auditable inline ignore with a reason."
            )
        },
        "helpUri": f"{TOOL_INFO_URI}#sv003",
        "defaultConfiguration": {"level": "error"},
        "properties": {
            "tags": ["reliability", "error-handling", "maintainability"],
            "precision": "high",
        },
    },
    SV004_RULE_ID: {
        "id": SV004_RULE_ID,
        "name": "NewTypeOrLintSuppression",
        "shortDescription": {
            "text": "Unscoped type or linter suppression introduced in diff."
        },
        "fullDescription": {
            "text": (
                "Detects newly added blanket type/lint suppressions: '@ts-ignore', '@ts-nocheck', "
                "unexplained '@ts-expect-error', 'as any', bare '# type: ignore', bare '# noqa', "
                "bare 'eslint-disable', and bare or unexplained '//nolint'."
            )
        },
        "helpUri": f"{TOOL_INFO_URI}#sv004",
        "defaultConfiguration": {"level": "error"},
        "properties": {
            "tags": ["typing", "lint", "maintainability"],
            "precision": "high",
        },
    },
    SV005_RULE_ID: {
        "id": SV005_RULE_ID,
        "name": "ProductionStubOrDebugLeftover",
        "shortDescription": {
            "text": "Unimplemented stub or debugging statement introduced in production code."
        },
        "fullDescription": {
            "text": (
                "Detects production stubs ('NotImplementedError' outside abstract methods, "
                "'throw new Error(\"not implemented\")') and debug leftovers ('breakpoint()', "
                "'pdb.set_trace()', 'debugger;', 'console.debug', 'console.log(\"DEBUG\"...)') "
                "in non-test production files."
            )
        },
        "helpUri": f"{TOOL_INFO_URI}#sv005",
        "defaultConfiguration": {"level": "error"},
        "properties": {
            "tags": ["reliability", "debugging", "quality"],
            "precision": "high",
        },
    },
    SV006_RULE_ID: {
        "id": SV006_RULE_ID,
        "name": "SyntheticProseAndInvisibleUnicode",
        "shortDescription": {
            "text": "Synthetic AI prose or hidden/bidirectional Unicode character detected."
        },
        "fullDescription": {
            "text": (
                "Detects invisible and bidirectional Unicode control characters "
                "(Trojan Source / steganographic watermarks), AI slop cliches, and "
                "structural synthetic prose patterns without using an LLM."
            )
        },
        "helpUri": f"{TOOL_INFO_URI}#sv006",
        "defaultConfiguration": {"level": "warning"},
        "properties": {
            "tags": ["security", "maintainability", "prose", "unicode"],
            "precision": "high",
        },
    },
}


def _normalize_artifact_uri(file_path: str) -> str:
    """Normalize a local path or ``<stdin>`` into a POSIX-style relative SARIF artifact URI."""
    if file_path in ("<stdin>", "-"):
        return "stdin"
    posix = PurePath(file_path.replace("\\", "/")).as_posix()
    while posix.startswith("./"):
        posix = posix[2:]
    return posix.lstrip("/") or "stdin"


def _finding_to_sarif_result(finding: Finding) -> dict[str, Any]:
    start_line = max(1, finding.start_line)
    start_col = max(1, finding.start_column)
    end_line = max(start_line, finding.end_line)
    end_col = max(1, finding.end_column)
    if end_line == start_line and end_col < start_col:
        end_col = start_col

    result: dict[str, Any] = {
        "ruleId": finding.rule_id,
        "level": finding.severity,
        "message": {"text": finding.message},
        "locations": [
            {
                "physicalLocation": {
                    "artifactLocation": {
                        "uri": _normalize_artifact_uri(finding.file_path),
                    },
                    "region": {
                        "startLine": start_line,
                        "startColumn": start_col,
                        "endLine": end_line,
                        "endColumn": end_col,
                    },
                }
            }
        ],
    }
    if finding.properties:
        result["properties"] = dict(finding.properties)
    return result


def build_sarif_report(
    results: Sequence[AnalysisResult],
    *,
    tool_version: str = "0.2.0",
) -> dict[str, Any]:
    """Build a valid SARIF 2.1.0 log object from one or more ``AnalysisResult`` items."""
    sarif_results: list[dict[str, Any]] = []
    seen_rule_ids: set[str] = {SV006_RULE_ID}

    has_code = any(res.kind == "code" for res in results)
    if has_code:
        seen_rule_ids.update(_RULE_DESCRIPTORS.keys())

    for analysis in results:
        for finding in analysis.findings:
            seen_rule_ids.add(finding.rule_id)
            sarif_results.append(_finding_to_sarif_result(finding))

    rules: list[dict[str, Any]] = []
    for rule_id in sorted(seen_rule_ids):
        if rule_id in _RULE_DESCRIPTORS:
            rules.append(_RULE_DESCRIPTORS[rule_id])
        else:
            rules.append(
                {
                    "id": rule_id,
                    "shortDescription": {"text": f"SlopVet rule {rule_id}."},
                }
            )

    return {
        "$schema": SARIF_SCHEMA_URI,
        "version": SARIF_VERSION,
        "runs": [
            {
                "tool": {
                    "driver": {
                        "name": TOOL_NAME,
                        "version": tool_version,
                        "informationUri": TOOL_INFO_URI,
                        "rules": rules,
                    }
                },
                "results": sarif_results,
            }
        ],
    }
