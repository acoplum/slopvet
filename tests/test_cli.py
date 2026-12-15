"""CLI integration tests for ``slopvet check`` and ``slopvet clean``."""

from __future__ import annotations

import io
import json
from pathlib import Path

import pytest

from slopvet.cli import __version__, main


def _run_cli(
    argv: list[str],
    *,
    stdin_text: str = "",
) -> tuple[int, str, str]:
    in_buf = io.StringIO(stdin_text)
    out_buf = io.StringIO()
    err_buf = io.StringIO()
    code = main(argv, stdin=in_buf, stdout=out_buf, stderr=err_buf)
    return code, out_buf.getvalue(), err_buf.getvalue()


def test_cli_check_clean_file_exits_0(tmp_path: Path) -> None:
    doc = tmp_path / "clean.md"
    doc.write_text("# Setup\n\nRun pytest locally. Check exit codes.\n", encoding="utf-8")

    code, out, err = _run_cli(["check", str(doc)])
    assert code == 0
    assert err == ""
    assert "OK" in out
    assert "exit 0" in out


def test_cli_check_sloppy_file_exceeds_threshold_exits_1(tmp_path: Path) -> None:
    doc = tmp_path / "slop.md"
    doc.write_text(
        (
            "In today's fast-paced digital landscape, it is important to note that "
            "we delve into a vibrant ecosystem. It's not just a refactor, it's a paradigm shift.\n"
        ),
        encoding="utf-8",
    )

    code, out, err = _run_cli(["check", str(doc), "--fail-above", "30"])
    assert code == 1
    assert err == ""
    assert "SV006" in out
    assert "exit 1" in out


def test_cli_check_respects_custom_fail_above(tmp_path: Path) -> None:
    doc = tmp_path / "mild.md"
    doc.write_text(
        (
            "Short sentence. "
            "This longer technical paragraph explains how the parser reads files, "
            "masks code blocks, computes offsets, and writes diagnostics before we "
            "delve into one small edge case in the final step. "
            "Done.\n"
        ),
        encoding="utf-8",
    )

    code_strict, _, _ = _run_cli(["check", str(doc), "--fail-above", "20"])
    code_lenient, _, _ = _run_cli(["check", str(doc), "--fail-above", "90"])
    assert code_strict == 1
    assert code_lenient == 0


def test_cli_check_trojan_source_blocks_even_when_fail_above_is_100() -> None:
    code, out, err = _run_cli(
        ["check", "--stdin", "--fail-above", "100", "--format", "text"],
        stdin_text="```python\nx = 'ok\u202e'\n```\n",
    )
    assert code == 1
    assert err == ""
    assert "[error] SV006" in out
    assert "U+202E" in out


def test_cli_check_stdin_json_and_sarif_and_markdown() -> None:
    sample = "Let us delve into a paradigm shift today.\n"

    code_json, out_json, _ = _run_cli(["check", "--stdin", "--format", "json"], stdin_text=sample)
    assert code_json == 1
    parsed_json = json.loads(out_json)
    assert parsed_json["passed"] is False
    assert parsed_json["results"][0]["slop_count"] == 2

    code_sarif, out_sarif, _ = _run_cli(
        ["check", "--stdin", "--format", "sarif"], stdin_text=sample
    )
    assert code_sarif == 1
    parsed_sarif = json.loads(out_sarif)
    assert parsed_sarif["version"] == "2.1.0"
    assert len(parsed_sarif["runs"][0]["results"]) == 2

    code_md, out_md, _ = _run_cli(["check", "--stdin", "--format", "markdown"], stdin_text=sample)
    assert code_md == 1
    assert "## SlopVet Report (FAIL)" in out_md
    assert "`SV006`" in out_md


def test_cli_check_pt_language() -> None:
    sample_pt = "É importante ressaltar que no cenário atual é um divisor de águas.\n"
    code, out, _ = _run_cli(
        ["check", "--stdin", "--lang", "pt", "--format", "json"],
        stdin_text=sample_pt,
    )
    assert code == 1
    parsed = json.loads(out)
    assert parsed["results"][0]["lang"] == "pt"
    assert parsed["results"][0]["slop_count"] == 3


def test_cli_check_directory_scans_docs_and_skips_ignored_dirs(tmp_path: Path) -> None:
    (tmp_path / "README.md").write_text("Clean prose here.\n", encoding="utf-8")
    git_dir = tmp_path / ".git"
    git_dir.mkdir()
    (git_dir / "ignored.md").write_text("Bad \u202e char.\n", encoding="utf-8")

    code, out, _ = _run_cli(["check", str(tmp_path), "--format", "json"])
    assert code == 0
    parsed = json.loads(out)
    assert parsed["file_count"] == 1


@pytest.mark.parametrize(
    "bad_argv",
    [
        [],
        ["check"],
        ["check", "--stdin", "README.md"],
        ["check", "nonexistent-file-xyz.md"],
        ["check", "--stdin", "--lang", "xx"],
        ["check", "--stdin", "--fail-above", "-5"],
        ["check", "--stdin", "--fail-above", "105"],
        ["check", "--stdin", "--format", "xml"],
        ["clean"],
        ["clean", "--stdin", "file.md"],
        ["clean", "missing-file-xyz.md"],
        ["clean", "--stdin", "--lang", "zz"],
    ],
)
def test_cli_invalid_arguments_return_exit_code_2(bad_argv: list[str]) -> None:
    code, _, err = _run_cli(bad_argv)
    assert code == 2
    assert err != ""


def test_cli_clean_stdin_to_stdout() -> None:
    raw = "It\u2019s worth noting that we delve into `delve into`\u200b.\n"
    code, out, err = _run_cli(["clean", "--stdin", "--lang", "en"], stdin_text=raw)
    assert code == 0
    assert err == ""
    assert out == "We explore `delve into`.\n"


def test_cli_clean_file_to_output_path(tmp_path: Path) -> None:
    src = tmp_path / "draft.md"
    dst = tmp_path / "cleaned.md"
    src.write_text(
        "É importante ressaltar que `no cenário atual` fica intacto.\n",
        encoding="utf-8",
    )

    code, out, err = _run_cli(["clean", str(src), "--lang", "pt", "-o", str(dst)])
    assert code == 0
    assert out == ""
    assert "Cleaned" in err
    assert dst.read_text(encoding="utf-8") == "`no cenário atual` fica intacto.\n"


def test_cli_clean_rejects_directory_input(tmp_path: Path) -> None:
    code, _, err = _run_cli(["clean", str(tmp_path)])
    assert code == 2
    assert "directory" in err.lower()


def test_cli_version_flag(capsys: pytest.CaptureFixture[str]) -> None:
    code = main(["--version"])
    captured = capsys.readouterr()
    assert code == 0
    assert __version__ in captured.out
