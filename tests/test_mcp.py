"""End-to-end subprocess and unit tests for the SlopVet stdio MCP server."""

from __future__ import annotations

import io
import json
import subprocess
import sys
from pathlib import Path
from typing import Any

from slopvet import __version__
from slopvet.mcp_server import (
    INVALID_PARAMS,
    INVALID_REQUEST,
    METHOD_NOT_FOUND,
    PARSE_ERROR,
    run_mcp_stdio,
)
from slopvet.receipt import verify_receipt


def _git(repo: Path, *args: str) -> str:
    proc = subprocess.run(
        ["git", *args],
        cwd=str(repo),
        capture_output=True,
        text=True,
        shell=False,
        check=True,
    )
    return proc.stdout.strip()


def _init_repo(repo: Path) -> None:
    repo.mkdir(parents=True, exist_ok=True)
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.name", "SlopVet Tester")
    _git(repo, "config", "user.email", "tester@example.com")
    (repo / "src").mkdir(exist_ok=True)
    (repo / "src" / "calc.py").write_text(
        "def add(a: int, b: int) -> int:\n    return a + b\n",
        encoding="utf-8",
    )
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "Initial commit")


class _MCPSubprocessClient:
    """Thin stdio JSON-RPC 2.0 client driving ``python -m slopvet mcp``."""

    def __init__(self, cwd: Path | None = None) -> None:
        self.proc = subprocess.Popen(
            [sys.executable, "-m", "slopvet", "mcp"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            cwd=str(cwd) if cwd is not None else None,
        )

    def send_raw(self, raw_line: str) -> None:
        assert self.proc.stdin is not None
        self.proc.stdin.write(raw_line)
        self.proc.stdin.flush()

    def send(self, payload: dict[str, Any]) -> None:
        self.send_raw(json.dumps(payload, separators=(",", ":")) + "\n")

    def read_response(self) -> dict[str, Any]:
        assert self.proc.stdout is not None
        line = self.proc.stdout.readline()
        assert line != "", "MCP server closed stdout unexpectedly"
        parsed = json.loads(line)
        assert isinstance(parsed, dict)
        return parsed

    def request(self, payload: dict[str, Any]) -> dict[str, Any]:
        self.send(payload)
        return self.read_response()

    def close(self) -> tuple[int, str]:
        assert self.proc.stdin is not None
        self.proc.stdin.close()
        stderr = self.proc.stderr.read() if self.proc.stderr is not None else ""
        rc = self.proc.wait(timeout=10)
        return rc, stderr


def test_mcp_subprocess_lifecycle_and_all_three_tools(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    _init_repo(repo)

    # Create a feature branch with sloppy code (SV001 + SV003) and stage a doc change too.
    _git(repo, "checkout", "-b", "feat/demo")
    (repo / "src" / "calc.py").write_text(
        "def add(a: int, b: int) -> int:\n"
        "    try:\n"
        "        return a + b\n"
        "    except Exception:\n"
        "        pass\n"
        "    return 0\n",
        encoding="utf-8",
    )
    (repo / "tests").mkdir()
    (repo / "tests" / "test_calc.py").write_text(
        "def test_add() -> None:\n    assert True\n",
        encoding="utf-8",
    )
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "Add sloppy diff")

    draft_doc = tmp_path / "draft_pt.md"
    draft_doc.write_text(
        "É importante ressaltar que no cenário atual é um divisor de águas.\n",
        encoding="utf-8",
    )

    client = _MCPSubprocessClient(cwd=repo)
    try:
        # 1. initialize
        init_resp = client.request(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {
                    "protocolVersion": "2025-03-26",
                    "capabilities": {},
                    "clientInfo": {"name": "pytest-client", "version": "1.0"},
                },
            }
        )
        assert init_resp["jsonrpc"] == "2.0"
        assert init_resp["id"] == 1
        init_res = init_resp["result"]
        assert init_res["protocolVersion"] == "2025-03-26"
        assert init_res["serverInfo"] == {"name": "slopvet", "version": __version__}
        assert "tools" in init_res["capabilities"]

        # 2. notifications/initialized must NOT emit any response; ping immediately follows.
        client.send({"jsonrpc": "2.0", "method": "notifications/initialized"})
        ping_resp = client.request({"jsonrpc": "2.0", "id": 2, "method": "ping"})
        assert ping_resp == {"jsonrpc": "2.0", "id": 2, "result": {}}

        # 3. tools/list
        list_resp = client.request({"jsonrpc": "2.0", "id": 3, "method": "tools/list"})
        tools = list_resp["result"]["tools"]
        tool_names = [t["name"] for t in tools]
        assert tool_names == ["vet_diff", "vet_prose", "stamp_proof"]
        for tool in tools:
            assert tool["inputSchema"]["type"] == "object"
            assert isinstance(tool["description"], str) and tool["description"]

        # 4. vet_diff against main...HEAD catches SV001 and SV003
        diff_resp = client.request(
            {
                "jsonrpc": "2.0",
                "id": 4,
                "method": "tools/call",
                "params": {
                    "name": "vet_diff",
                    "arguments": {
                        "repo_path": str(repo),
                        "diff_ref": "main...HEAD",
                        "lang": "en",
                        "fail_above": 30,
                    },
                },
            }
        )
        diff_result = diff_resp["result"]
        assert diff_result["isError"] is False
        diff_payload = json.loads(diff_result["content"][0]["text"])
        assert diff_payload == diff_result["structuredContent"]
        assert diff_payload["passed"] is False
        rule_ids = {f["rule_id"] for f in diff_payload["findings"]}
        assert {"SV001", "SV003"}.issubset(rule_ids)
        assert "Summary:" in diff_payload["summary"]

        # 5. vet_prose on inline text with clean=True (Markdown code preserved!)
        prose_resp = client.request(
            {
                "jsonrpc": "2.0",
                "id": 5,
                "method": "tools/call",
                "params": {
                    "name": "vet_prose",
                    "arguments": {
                        "text": (
                            "It\u2019s worth noting that we delve into "
                            "`delve into`\u200b today.\n"
                        ),
                        "lang": "en",
                        "clean": True,
                    },
                },
            }
        )
        prose_payload = prose_resp["result"]["structuredContent"]
        assert prose_resp["result"]["isError"] is False
        assert prose_payload["passed"] is False
        assert prose_payload["invisible_char_count"] == 1
        assert prose_payload["synthetic_score"] > 0.0
        assert "`delve into`" in prose_payload["cleaned_text"]
        assert "\u200b" not in prose_payload["cleaned_text"]
        assert prose_payload["clean_stats"]["invisible_removed"] == 1

        # 6. vet_prose on a UTF-8 Portuguese file path
        pt_resp = client.request(
            {
                "jsonrpc": "2.0",
                "id": 6,
                "method": "tools/call",
                "params": {
                    "name": "vet_prose",
                    "arguments": {
                        "path": str(draft_doc),
                        "lang": "pt",
                    },
                },
            }
        )
        pt_payload = pt_resp["result"]["structuredContent"]
        assert pt_payload["lang"] == "pt"
        assert pt_payload["passed"] is False
        assert pt_payload["slop_count"] == 3

        # Fix the repo diff cleanly, commit, then test vet_diff (pass) + stamp_proof!
        (repo / "src" / "calc.py").write_text(
            "def add(a: int, b: int) -> int:\n    return a + b\n\n"
            "def mul(a: int, b: int) -> int:\n    return a * b\n",
            encoding="utf-8",
        )
        (repo / "tests" / "test_calc.py").write_text(
            "from src.calc import mul\n\ndef test_mul() -> None:\n    assert mul(2, 3) == 6\n",
            encoding="utf-8",
        )
        _git(repo, "add", ".")
        _git(repo, "commit", "-m", "Fix slop findings")

        clean_diff_resp = client.request(
            {
                "jsonrpc": "2.0",
                "id": 7,
                "method": "tools/call",
                "params": {
                    "name": "vet_diff",
                    "arguments": {"repo_path": str(repo), "diff_ref": "main...HEAD"},
                },
            }
        )
        clean_diff_payload = clean_diff_resp["result"]["structuredContent"]
        assert clean_diff_payload["passed"] is True
        assert clean_diff_payload["findings_count"] == 0

        # 7. stamp_proof using shell=False with shell metacharacters in an argument
        marker_file = tmp_path / "must_not_exist.txt"
        stamp_resp = client.request(
            {
                "jsonrpc": "2.0",
                "id": 8,
                "method": "tools/call",
                "params": {
                    "name": "stamp_proof",
                    "arguments": {
                        "repo_path": str(repo),
                        "base_ref": "main",
                        "command": [
                            sys.executable,
                            "-c",
                            "import sys; print('7 passed in 0.04s'); print(sys.argv[1])",
                            f"literal; touch {marker_file}",
                        ],
                    },
                },
            }
        )
        assert not marker_file.exists(), "shell metacharacters must never execute via shell=True"
        stamp_result = stamp_resp["result"]
        assert stamp_result["isError"] is False
        stamp_payload = stamp_result["structuredContent"]
        assert stamp_payload["passed"] is True
        assert stamp_payload["exit_code"] == 0
        assert stamp_payload["trust_level"] == "sha256-hash-only"
        assert stamp_payload["receipt"]["test_summary"]["passed"] == 7
        assert "<!-- slopvet:receipt:v1" in stamp_payload["receipt_markdown"]

        # Verify the stamped receipt against the live repository
        verified = verify_receipt(
            stamp_payload["receipt_markdown"],
            base_ref="main",
            cwd=repo,
        )
        assert verified.valid is True
        assert verified.errors == ()
    finally:
        rc, stderr = client.close()

    assert rc == 0
    assert stderr == ""


def test_mcp_subprocess_staged_vet_diff_and_error_paths(tmp_path: Path) -> None:
    repo = tmp_path / "repo_staged"
    _init_repo(repo)
    (repo / "src" / "calc.py").write_text(
        "def add(a: int, b: int) -> int:\n    breakpoint()\n    return a + b\n",
        encoding="utf-8",
    )
    _git(repo, "add", "src/calc.py")

    non_git = tmp_path / "not_a_repo"
    non_git.mkdir()

    client = _MCPSubprocessClient(cwd=repo)
    try:
        # Staged check detects SV005
        staged_resp = client.request(
            {
                "jsonrpc": "2.0",
                "id": "s1",
                "method": "tools/call",
                "params": {
                    "name": "vet_diff",
                    "arguments": {"repo_path": str(repo), "staged": True},
                },
            }
        )
        staged_payload = staged_resp["result"]["structuredContent"]
        assert staged_payload["passed"] is False
        assert staged_payload["staged"] is True
        assert staged_payload["findings"][0]["rule_id"] == "SV005"

        # Parse error (-32700)
        client.send_raw("{broken json\n")
        parse_err = client.read_response()
        assert parse_err["error"]["code"] == PARSE_ERROR
        assert parse_err["id"] is None

        # Invalid Request (-32600)
        inv_req = client.request({"jsonrpc": "1.0", "id": 10, "method": "ping"})
        assert inv_req["error"]["code"] == INVALID_REQUEST

        # Method not found (-32601)
        not_found = client.request({"jsonrpc": "2.0", "id": 11, "method": "unknown/method"})
        assert not_found["error"]["code"] == METHOD_NOT_FOUND

        # Unknown tool (-32602)
        unknown_tool = client.request(
            {
                "jsonrpc": "2.0",
                "id": 12,
                "method": "tools/call",
                "params": {"name": "does_not_exist", "arguments": {}},
            }
        )
        assert unknown_tool["error"]["code"] == INVALID_PARAMS

        # stamp_proof rejects string command (must be argv list[str], shell=False)
        bad_cmd_str = client.request(
            {
                "jsonrpc": "2.0",
                "id": 13,
                "method": "tools/call",
                "params": {"name": "stamp_proof", "arguments": {"command": "pytest -q"}},
            }
        )
        assert bad_cmd_str["error"]["code"] == INVALID_PARAMS

        # stamp_proof rejects empty command list
        bad_cmd_empty = client.request(
            {
                "jsonrpc": "2.0",
                "id": 14,
                "method": "tools/call",
                "params": {"name": "stamp_proof", "arguments": {"command": []}},
            }
        )
        assert bad_cmd_empty["error"]["code"] == INVALID_PARAMS

        # vet_prose rejects missing both text and path
        prose_none = client.request(
            {
                "jsonrpc": "2.0",
                "id": 15,
                "method": "tools/call",
                "params": {"name": "vet_prose", "arguments": {"lang": "en"}},
            }
        )
        assert prose_none["error"]["code"] == INVALID_PARAMS

        # vet_prose rejects both text and path together
        prose_both = client.request(
            {
                "jsonrpc": "2.0",
                "id": 16,
                "method": "tools/call",
                "params": {
                    "name": "vet_prose",
                    "arguments": {"text": "hi", "path": "README.md"},
                },
            }
        )
        assert prose_both["error"]["code"] == INVALID_PARAMS

        # vet_diff rejects diff_ref + staged=True together
        diff_conflict = client.request(
            {
                "jsonrpc": "2.0",
                "id": 17,
                "method": "tools/call",
                "params": {
                    "name": "vet_diff",
                    "arguments": {"diff_ref": "main...HEAD", "staged": True},
                },
            }
        )
        assert diff_conflict["error"]["code"] == INVALID_PARAMS

        # vet_prose rejects unsupported lang
        bad_lang = client.request(
            {
                "jsonrpc": "2.0",
                "id": 18,
                "method": "tools/call",
                "params": {"name": "vet_prose", "arguments": {"text": "hello", "lang": "zz"}},
            }
        )
        assert bad_lang["error"]["code"] == INVALID_PARAMS

        # Execution errors return MCP isError=True
        missing_file = client.request(
            {
                "jsonrpc": "2.0",
                "id": 19,
                "method": "tools/call",
                "params": {
                    "name": "vet_prose",
                    "arguments": {"path": str(tmp_path / "missing.md")},
                },
            }
        )
        assert missing_file["result"]["isError"] is True
        assert "not found" in missing_file["result"]["structuredContent"]["error"].lower()

        not_git_resp = client.request(
            {
                "jsonrpc": "2.0",
                "id": 20,
                "method": "tools/call",
                "params": {
                    "name": "vet_diff",
                    "arguments": {"repo_path": str(non_git)},
                },
            }
        )
        assert not_git_resp["result"]["isError"] is True
    finally:
        rc, stderr = client.close()

    assert rc == 0
    assert stderr == ""


def test_mcp_content_length_framing_in_memory() -> None:
    req = json.dumps({"jsonrpc": "2.0", "id": 99, "method": "ping"})
    framed = f"Content-Length: {len(req.encode('utf-8'))}\r\n\r\n{req}"
    in_buf = io.StringIO(framed)
    out_buf = io.StringIO()
    err_buf = io.StringIO()

    code = run_mcp_stdio(stdin=in_buf, stdout=out_buf, stderr=err_buf)
    assert code == 0
    assert err_buf.getvalue() == ""

    raw_out = out_buf.getvalue()
    assert raw_out.startswith("Content-Length: ")
    header, body = raw_out.split("\r\n\r\n", 1)
    declared_len = int(header.split(":", 1)[1].strip())
    assert declared_len == len(body.encode("utf-8"))
    assert json.loads(body) == {"jsonrpc": "2.0", "id": 99, "result": {}}


def test_mcp_console_script_entrypoint() -> None:
    console_bin = Path(sys.executable).parent / "slopvet"
    assert console_bin.is_file(), f"Expected installed console script at {console_bin}"

    proc = subprocess.Popen(
        [str(console_bin), "mcp"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
    )
    assert proc.stdin is not None and proc.stdout is not None and proc.stderr is not None
    try:
        proc.stdin.write(
            json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}) + "\n"
        )
        proc.stdin.write(json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/list"}) + "\n")
        proc.stdin.flush()
        proc.stdin.close()

        init_resp = json.loads(proc.stdout.readline())
        list_resp = json.loads(proc.stdout.readline())
        stderr = proc.stderr.read()
        rc = proc.wait(timeout=10)
    finally:
        if proc.poll() is None:
            proc.kill()

    assert rc == 0
    assert stderr == ""
    assert init_resp["result"]["serverInfo"]["name"] == "slopvet"
    assert [t["name"] for t in list_resp["result"]["tools"]] == [
        "vet_diff",
        "vet_prose",
        "stamp_proof",
    ]
