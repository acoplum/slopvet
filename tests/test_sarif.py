"""SARIF 2.1.0 schema conformance and GitHub Code Scanning compatibility tests."""

from __future__ import annotations

import json
from typing import Any

from slopvet.detector import ProseDetector
from slopvet.formatters import format_sarif
from slopvet.models import SV006_RULE_ID
from slopvet.sarif import SARIF_SCHEMA_URI, SARIF_VERSION, build_sarif_report


def _assert_valid_sarif_210(payload: dict[str, Any]) -> None:
    assert payload["$schema"] == SARIF_SCHEMA_URI
    assert payload["version"] == SARIF_VERSION
    assert isinstance(payload["runs"], list) and len(payload["runs"]) >= 1

    for run in payload["runs"]:
        driver = run["tool"]["driver"]
        assert isinstance(driver["name"], str) and driver["name"] == "SlopVet"
        assert isinstance(driver["version"], str) and driver["version"]
        assert isinstance(driver["informationUri"], str) and driver["informationUri"].startswith(
            "https://"
        )
        rules = driver["rules"]
        assert isinstance(rules, list) and len(rules) >= 1
        rule_ids = {r["id"] for r in rules}
        assert SV006_RULE_ID in rule_ids

        results = run["results"]
        assert isinstance(results, list)
        for item in results:
            assert item["ruleId"] in rule_ids
            assert item["level"] in {"error", "warning", "note"}
            assert isinstance(item["message"]["text"], str) and item["message"]["text"]
            assert isinstance(item["locations"], list) and len(item["locations"]) >= 1

            phys = item["locations"][0]["physicalLocation"]
            uri = phys["artifactLocation"]["uri"]
            assert isinstance(uri, str) and uri
            assert "\\" not in uri
            assert not uri.startswith("/")

            region = phys["region"]
            assert isinstance(region["startLine"], int) and region["startLine"] >= 1
            assert isinstance(region["startColumn"], int) and region["startColumn"] >= 1
            assert isinstance(region["endLine"], int) and region["endLine"] >= region["startLine"]
            assert isinstance(region["endColumn"], int) and region["endColumn"] >= 1
            if region["endLine"] == region["startLine"]:
                assert region["endColumn"] >= region["startColumn"]


def test_sarif_valid_with_mixed_error_and_warning_findings() -> None:
    detector = ProseDetector(lang="en")
    text = (
        "---\n"
        "title: Ignored delve into\n"
        "---\n"
        "Line four has delve into here.\n"
        "Line five has bidi\u202e override.\n"
    )
    analysis = detector.analyze(text, file_path="./docs/README.md")
    report = build_sarif_report([analysis])
    _assert_valid_sarif_210(report)

    results = report["runs"][0]["results"]
    assert len(results) == 2

    error_res = [r for r in results if r["level"] == "error"][0]
    assert error_res["ruleId"] == SV006_RULE_ID
    phys_err = error_res["locations"][0]["physicalLocation"]
    assert phys_err["artifactLocation"]["uri"] == "docs/README.md"
    assert phys_err["region"]["startLine"] == 5
    assert phys_err["region"]["startColumn"] == 19
    assert phys_err["region"]["endColumn"] == 20

    warn_res = [r for r in results if r["level"] == "warning"][0]
    phys_warn = warn_res["locations"][0]["physicalLocation"]
    assert phys_warn["region"]["startLine"] == 4
    assert phys_warn["region"]["startColumn"] == 15
    assert phys_warn["region"]["endColumn"] == 25


def test_sarif_clean_document_emits_empty_results_and_valid_schema() -> None:
    detector = ProseDetector(lang="en")
    analysis = detector.analyze("Short technical note.", file_path="notes.md")
    raw = format_sarif([analysis])
    parsed = json.loads(raw)
    _assert_valid_sarif_210(parsed)
    assert parsed["runs"][0]["results"] == []


def test_sarif_normalizes_stdin_and_windows_paths() -> None:
    detector = ProseDetector(lang="en")
    a1 = detector.analyze("We delve into code.", file_path="<stdin>")
    a2 = detector.analyze("We delve into code.", file_path=r"docs\guides\intro.md")
    report = build_sarif_report([a1, a2])
    _assert_valid_sarif_210(report)

    uris = [
        r["locations"][0]["physicalLocation"]["artifactLocation"]["uri"]
        for r in report["runs"][0]["results"]
    ]
    assert uris == ["stdin", "docs/guides/intro.md"]


def test_sarif_threshold_exceeded_without_cliches_still_emits_finding() -> None:
    detector = ProseDetector(lang="en")
    uniform = (
        "The server parses every request cleanly now. "
        "The worker stores every record cleanly now. "
        "The router checks every header cleanly now. "
        "The logger writes every metric cleanly now."
    )
    analysis = detector.analyze(uniform, file_path="uniform.md", fail_above=20.0)
    assert analysis.synthetic_score > 20.0
    report = build_sarif_report([analysis])
    _assert_valid_sarif_210(report)
    assert len(report["runs"][0]["results"]) == 1
    assert report["runs"][0]["results"][0]["properties"]["category"] == "synthetic-score"


def test_sarif_includes_ast_rules_sv001_through_sv006_with_accurate_locations() -> None:
    from slopvet.ast_engine.python_analyzer import analyze_python_source
    from slopvet.ast_engine.ts_js_analyzer import analyze_ts_js_source

    py_res = analyze_python_source(
        "def f():\n    breakpoint()\n    try:\n        x = 1  # type: ignore\n"
        "    except Exception:\n        pass\n",
        file_path="src/app.py",
    )
    ts_res = analyze_ts_js_source(
        "it('empty', () => { expect(true).toBe(true); });\n",
        file_path="tests/app.test.ts",
        file_kind="typescript",
    )
    prose_res = ProseDetector(lang="en").analyze(
        "Let us delve into a paradigm shift.\n",
        file_path="README.md",
    )
    report = build_sarif_report([py_res, ts_res, prose_res])
    _assert_valid_sarif_210(report)

    driver_rules = {r["id"] for r in report["runs"][0]["tool"]["driver"]["rules"]}
    assert {"SV001", "SV002", "SV003", "SV004", "SV005", "SV006"}.issubset(driver_rules)

    emitted_ids = {r["ruleId"] for r in report["runs"][0]["results"]}
    assert {"SV001", "SV003", "SV004", "SV005", "SV006"}.issubset(emitted_ids)
