"""Tests for test-runner output parsers and Deterministic Proof Receipts (stamp/verify/keygen)."""

from __future__ import annotations

import io
import json
import subprocess
import sys
from pathlib import Path

import pytest

from slopvet.cli import main
from slopvet.receipt import (
    extract_receipt_payload,
    generate_ed25519_keypair,
    stamp_proof,
    verify_receipt,
)
from slopvet.test_parsers import (
    parse_jest_output,
    parse_junit_xml,
    parse_pytest_output,
    parse_test_output,
    parse_vitest_output,
)


def _git(repo: Path, *args: str) -> str:
    proc = subprocess.run(
        ["git", *args],
        cwd=str(repo),
        capture_output=True,
        text=True,
        check=True,
    )
    return proc.stdout.strip()


def _init_repo(repo: Path) -> None:
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.name", "SlopVet Tester")
    _git(repo, "config", "user.email", "tester@example.com")
    (repo / "src").mkdir(exist_ok=True)
    (repo / "tests").mkdir(exist_ok=True)
    (repo / "src" / "math_ops.py").write_text(
        "def add(a: int, b: int) -> int:\n    return a + b\n",
        encoding="utf-8",
    )
    (repo / "tests" / "test_math_ops.py").write_text(
        "from src.math_ops import add\n\ndef test_add() -> None:\n    assert add(2, 3) == 5\n",
        encoding="utf-8",
    )
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "initial commit")


def _run_cli(argv: list[str], *, stdin_text: str = "") -> tuple[int, str, str]:
    in_buf = io.StringIO(stdin_text)
    out_buf = io.StringIO()
    err_buf = io.StringIO()
    code = main(argv, stdin=in_buf, stdout=out_buf, stderr=err_buf)
    return code, out_buf.getvalue(), err_buf.getvalue()


# ---- Honest test runner parsers ----


def test_parse_pytest_output_variants() -> None:
    res1 = parse_pytest_output("....\n42 passed in 1.38s\n")
    assert res1 is not None
    assert res1.to_dict() == {
        "status": "parsed",
        "method": "pytest",
        "passed": 42,
        "failed": 0,
        "skipped": 0,
    }

    res2 = parse_pytest_output(
        "\x1b[31m=== 2 failed, 10 passed, 1 skipped, 1 error, 3 warnings in 0.84s ===\x1b[0m\n"
    )
    assert res2 is not None
    assert res2.passed == 10
    assert res2.failed == 3
    assert res2.skipped == 1

    res3 = parse_pytest_output("no tests ran in 0.01s\n")
    assert res3 is not None
    assert res3.passed == 0 and res3.failed == 0 and res3.skipped == 0


def test_parse_vitest_output_variants() -> None:
    out = """
 \x1b[32m✓\x1b[39m src/calc.test.ts (13)
 Test Files  1 passed (1)
      Tests  2 failed | 10 passed | 1 skipped (13)
   Start at  12:00:00
   Duration  210ms
"""
    res = parse_vitest_output(out)
    assert res is not None
    assert res.to_dict() == {
        "status": "parsed",
        "method": "vitest",
        "passed": 10,
        "failed": 2,
        "skipped": 1,
    }


def test_parse_jest_output_variants() -> None:
    out = """
Test Suites: 1 failed, 2 passed, 3 total
Tests:       1 failed, 2 skipped, 15 passed, 18 total
Snapshots:   0 total
Time:        1.234 s
"""
    res = parse_jest_output(out)
    assert res is not None
    assert res.to_dict() == {
        "status": "parsed",
        "method": "jest",
        "passed": 15,
        "failed": 1,
        "skipped": 2,
    }


def test_parse_junit_xml_suites_and_testcases() -> None:
    xml_suites = """<?xml version="1.0" encoding="utf-8"?>
<testsuites>
  <testsuite name="unit" tests="10" failures="1" errors="1" skipped="2" />
  <testsuite name="integration" tests="5" failures="0" errors="0" skipped="0" />
</testsuites>
"""
    res = parse_junit_xml(xml_suites)
    assert res is not None
    assert res.to_dict() == {
        "status": "parsed",
        "method": "junit",
        "passed": 11,
        "failed": 2,
        "skipped": 2,
    }

    xml_cases = """<testsuite name="only-cases">
  <testcase name="a" />
  <testcase name="b"><failure message="boom" /></testcase>
  <testcase name="c"><skipped /></testcase>
</testsuite>"""
    res2 = parse_junit_xml(xml_cases)
    assert res2 is not None
    assert res2.passed == 1 and res2.failed == 1 and res2.skipped == 1


def test_unknown_runner_degrades_honestly_without_guessing() -> None:
    summary = parse_test_output("All tests look great! Done in 0.2s.\nOK\n")
    assert summary.to_dict() == {
        "status": "unparsed",
        "method": "none",
        "passed": None,
        "failed": None,
        "skipped": None,
    }


# ---- End-to-end stamp & verify in real git repos ----


def test_stamp_and_verify_sha256_and_1_byte_diff_tamper_detection(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    _init_repo(repo)

    # Create a feature branch with a clean change
    _git(repo, "checkout", "-b", "feat/mul")
    math_file = repo / "src" / "math_ops.py"
    math_file.write_text(
        "def add(a: int, b: int) -> int:\n    return a + b\n\n"
        "def mul(a: int, b: int) -> int:\n    return a * b\n",
        encoding="utf-8",
    )
    _git(repo, "add", "src/math_ops.py")
    _git(repo, "commit", "-m", "add mul")

    receipt_file = tmp_path / "receipt.md"
    code, out, err = _run_cli(
        [
            "stamp",
            "--repo",
            str(repo),
            "--base",
            "main",
            "--out",
            str(receipt_file),
            "--",
            sys.executable,
            "-c",
            "print('12 passed in 0.14s')",
        ]
    )
    assert code == 0
    assert "Wrote SlopVet Proof Receipt" in err
    assert "<!-- slopvet:receipt:v1" in out
    assert receipt_file.is_file()

    payload = extract_receipt_payload(receipt_file.read_text(encoding="utf-8"))
    assert payload is not None
    assert payload["schema_version"] == "1"
    assert payload["trust_level"] == "sha256-hash-only"
    assert payload["exit_code"] == 0
    assert payload["test_summary"] == {
        "status": "parsed",
        "method": "pytest",
        "passed": 12,
        "failed": 0,
        "skipped": 0,
    }
    assert payload["slopvet_findings"]["error_count"] == 0

    # Verify succeeds before any modification
    v_code, v_out, v_err = _run_cli(
        ["verify", "--repo", str(repo), "--receipt", str(receipt_file), "--base", "main"]
    )
    assert v_code == 0, v_out + v_err
    assert "VERIFIED:" in v_out

    # CRITICAL: Modify exactly 1 BYTE in the tracked file after stamp -> verify MUST exit 1!
    original_bytes = math_file.read_bytes()
    tampered_bytes = original_bytes.replace(b"return a * b", b"return a + b", 1)
    assert len(tampered_bytes) == len(original_bytes)
    assert sum(a != b for a, b in zip(original_bytes, tampered_bytes, strict=True)) == 1
    math_file.write_bytes(tampered_bytes)

    t_code, t_out, _ = _run_cli(
        ["verify", "--repo", str(repo), "--receipt", str(receipt_file), "--base", "main"]
    )
    assert t_code == 1
    assert "diff_sha256 mismatch" in t_out

    # Restore file and test 1-byte tamper of embedded receipt payload JSON -> verify MUST exit 1!
    math_file.write_bytes(original_bytes)
    ok_again, _, _ = _run_cli(["verify", "--repo", str(repo), "--receipt", str(receipt_file)])
    assert ok_again == 0

    raw_receipt = receipt_file.read_text(encoding="utf-8")
    tampered_receipt = raw_receipt.replace('"passed":12', '"passed":99', 1)
    tampered_file = tmp_path / "tampered_receipt.md"
    tampered_file.write_text(tampered_receipt, encoding="utf-8")

    p_code, p_out, _ = _run_cli(
        ["verify", "--repo", str(repo), "--receipt", str(tampered_file)]
    )
    assert p_code == 1
    assert "integrity hash mismatch" in p_out


def test_stamp_and_verify_ed25519_signing_and_tamper_rejection(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    _init_repo(repo)

    priv_key = tmp_path / "keys" / "slopvet.key"
    pub_key = tmp_path / "keys" / "slopvet.pub"
    k_code, k_out, k_err = _run_cli(
        ["keygen", "--out-private", str(priv_key), "--out-public", str(pub_key)]
    )
    assert k_code == 0, k_err
    assert "Generated Ed25519 keypair" in k_out
    assert priv_key.is_file() and pub_key.is_file()

    # Stamp with Ed25519 private key + JUnit XML
    junit_xml = tmp_path / "junit.xml"
    junit_xml.write_text(
        '<testsuite name="ci" tests="7" failures="0" skipped="1" />',
        encoding="utf-8",
    )
    pr_body = tmp_path / "PR_BODY.md"
    receipt, md = stamp_proof(
        [sys.executable, "-c", "print('custom runner ok')"],
        private_key_path=priv_key,
        junit_path=junit_xml,
        cwd=repo,
    )
    assert receipt.trust_level == "ed25519-signed"
    assert receipt.signature.startswith("ed25519:")
    assert receipt.test_summary.method == "junit"
    assert receipt.test_summary.passed == 6
    assert receipt.test_summary.skipped == 1

    pr_body.write_text("# Summary\n\nImplemented math ops.\n\n" + md + "\n", encoding="utf-8")

    # 1. Valid Ed25519 verification via --pr-body + --pubkey
    v_code, v_out, _ = _run_cli(
        [
            "verify",
            "--repo",
            str(repo),
            "--pr-body",
            str(pr_body),
            "--pubkey",
            str(pub_key),
            "--format",
            "json",
        ]
    )
    assert v_code == 0
    v_json = json.loads(v_out)
    assert v_json["valid"] is True
    assert v_json["trust_level"] == "ed25519-signed"

    # 2. Wrong public key MUST fail with exit 1
    other_priv = tmp_path / "keys" / "other.key"
    other_pub = tmp_path / "keys" / "other.pub"
    generate_ed25519_keypair(private_key_path=other_priv, public_key_path=other_pub)
    bad_key_res = verify_receipt(
        pr_body.read_text(encoding="utf-8"),
        public_key_path=other_pub,
        cwd=repo,
    )
    assert bad_key_res.valid is False
    assert any("Ed25519 signature verification failed" in e for e in bad_key_res.errors)

    # 3. Missing --pubkey on an ed25519-signed receipt MUST fail with exit 1
    no_key_res = verify_receipt(pr_body.read_text(encoding="utf-8"), cwd=repo)
    assert no_key_res.valid is False
    assert any("--pubkey" in e for e in no_key_res.errors)

    # 4. Downgrade attack: sha256-hash-only receipt checked with --pubkey MUST fail
    _, hash_md = stamp_proof([sys.executable, "-c", "print('ok')"], cwd=repo)
    downgrade_res = verify_receipt(hash_md, public_key_path=pub_key, cwd=repo)
    assert downgrade_res.valid is False
    assert any("ed25519-signed" in e for e in downgrade_res.errors)

    # 5. New commit changes git_head -> verify MUST fail
    (repo / "src" / "extra.py").write_text("X = 1\n", encoding="utf-8")
    _git(repo, "add", "src/extra.py")
    _git(repo, "commit", "-m", "extra commit after stamp")
    head_res = verify_receipt(
        pr_body.read_text(encoding="utf-8"),
        public_key_path=pub_key,
        cwd=repo,
    )
    assert head_res.valid is False
    assert any("git_head mismatch" in e for e in head_res.errors)


def test_stamp_honestly_records_unparsed_and_nonzero_exit(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    _init_repo(repo)

    receipt_file = tmp_path / "fail_receipt.md"
    code, out, _ = _run_cli(
        [
            "stamp",
            "--repo",
            str(repo),
            "--out",
            str(receipt_file),
            "--",
            sys.executable,
            "-c",
            "import sys; print('custom opaque output'); sys.exit(1)",
        ]
    )
    assert code == 1
    payload = extract_receipt_payload(out)
    assert payload is not None
    assert payload["exit_code"] == 1
    assert payload["test_summary"] == {
        "status": "unparsed",
        "method": "none",
        "passed": None,
        "failed": None,
        "skipped": None,
    }

    # Default verify rejects exit_code != 0
    v_fail, _, _ = _run_cli(["verify", "--repo", str(repo), "--receipt", str(receipt_file)])
    assert v_fail == 1

    # --allow-nonzero-exit accepts cryptographic integrity even when exit_code == 1
    v_allow, _, _ = _run_cli(
        [
            "verify",
            "--repo",
            str(repo),
            "--receipt",
            str(receipt_file),
            "--allow-nonzero-exit",
        ]
    )
    assert v_allow == 0


def test_cli_check_diff_pr_body_and_all_output_formats(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    _init_repo(repo)

    _git(repo, "checkout", "-b", "feat/sloppy")
    (repo / "src" / "math_ops.py").write_text(
        "def add(a: int, b: int) -> int:\n"
        "    return a + b\n\n"
        "def buggy(x: int) -> int:\n"
        "    try:\n"
        "        breakpoint()\n"
        "        return x  # type: ignore\n"
        "    except Exception:\n"
        "        pass\n"
        "    return 0\n",
        encoding="utf-8",
    )
    _git(repo, "add", "src/math_ops.py")
    _git(repo, "commit", "-m", "add buggy function")

    pr_body = tmp_path / "PR_BODY.md"
    pr_body.write_text(
        "In today's fast-paced digital landscape, we delve into a paradigm shift.\n",
        encoding="utf-8",
    )

    for fmt in ("text", "json", "sarif", "markdown"):
        code, out, err = _run_cli(
            [
                "check",
                "--repo",
                str(repo),
                "--diff",
                "main...HEAD",
                "--pr-body",
                str(pr_body),
                "--format",
                fmt,
            ]
        )
        assert code == 1
        assert err == ""
        assert "SV003" in out
        assert "SV004" in out
        assert "SV005" in out
        assert "SV006" in out
        if fmt == "sarif":
            sarif = json.loads(out)
            assert sarif["version"] == "2.1.0"
            rule_ids = {r["id"] for r in sarif["runs"][0]["tool"]["driver"]["rules"]}
            assert {"SV001", "SV002", "SV003", "SV004", "SV005", "SV006"}.issubset(rule_ids)
        elif fmt == "json":
            parsed = json.loads(out)
            assert parsed["passed"] is False
            assert parsed["file_count"] == 2
            assert parsed["error_count"] >= 3


@pytest.mark.parametrize(
    "bad_argv",
    [
        ["check", "--diff", "main...HEAD", "--staged"],
        ["check", "--stdin", "--diff", "main...HEAD"],
        ["check", "--config", "/nonexistent/.slopvet.toml", "--stdin"],
        ["stamp"],
        ["stamp", "--"],
        ["verify"],
        ["verify", "--receipt", "a.md", "--pr-body", "b.md"],
        ["verify", "--receipt", "/nonexistent/receipt.md"],
    ],
)
def test_week2_cli_argument_errors_return_exit_2(bad_argv: list[str]) -> None:
    code, _, err = _run_cli(bad_argv)
    assert code == 2
    assert err != ""


def test_cli_check_staged_and_slopvet_toml_overrides(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    _init_repo(repo)

    # Auto-discovered .slopvet.toml downgrading SV005 to warn, disabling SV003, ignoring generated/
    (repo / ".slopvet.toml").write_text(
        """
ignore = ["generated/**"]

[rules]
SV003 = "off"
SV005 = "warn"
""".strip(),
        encoding="utf-8",
    )
    (repo / "generated").mkdir()
    (repo / "generated" / "auto.py").write_text(
        "def stub():\n    raise NotImplementedError\n",
        encoding="utf-8",
    )
    (repo / "src" / "math_ops.py").write_text(
        "def add(a: int, b: int) -> int:\n"
        "    breakpoint()\n"
        "    try:\n"
        "        return a + b\n"
        "    except Exception:\n"
        "        pass\n"
        "    return 0\n",
        encoding="utf-8",
    )
    _git(repo, "add", "generated/auto.py", "src/math_ops.py")

    # Add an UNSTAGED SV004 error after staging — --staged must NOT see it!
    (repo / "src" / "math_ops.py").write_text(
        (repo / "src" / "math_ops.py").read_text(encoding="utf-8") + "BAD = 1  # type: ignore\n",
        encoding="utf-8",
    )

    code, out, err = _run_cli(["check", "--repo", str(repo), "--staged", "--format", "json"])
    assert code == 0, out + err
    parsed = json.loads(out)
    assert parsed["passed"] is True
    assert parsed["file_count"] == 1
    assert parsed["error_count"] == 0
    assert parsed["warning_count"] == 1
    assert parsed["results"][0]["findings"][0]["rule_id"] == "SV005"
    assert parsed["results"][0]["findings"][0]["severity"] == "warning"


def test_verify_stdin_and_staged_1_byte_tamper_detection(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    _init_repo(repo)

    _, receipt_md = stamp_proof([sys.executable, "-c", "print('5 passed in 0.05s')"], cwd=repo)

    ok_code, ok_out, _ = _run_cli(
        ["verify", "--repo", str(repo), "--stdin"],
        stdin_text=receipt_md,
    )
    assert ok_code == 0
    assert "VERIFIED:" in ok_out

    # Modify 1 byte and stage it -> verify MUST exit 1
    f = repo / "src" / "math_ops.py"
    f.write_bytes(f.read_bytes().replace(b"a + b", b"a - b", 1))
    _git(repo, "add", "src/math_ops.py")

    fail_code, fail_out, _ = _run_cli(
        ["verify", "--repo", str(repo), "--stdin"],
        stdin_text=receipt_md,
    )
    assert fail_code == 1
    assert "diff_sha256 mismatch" in fail_out
