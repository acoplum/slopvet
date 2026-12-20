"""Lightweight JSON-RPC 2.0 MCP server over ``stdio`` (zero external MCP runtime deps).

Exposes three deterministic, zero-LLM tools for coding agents:
- ``vet_diff``: diff-scoped AST + prose + Unicode check (SV001-SV006)
- ``vet_prose``: Markdown-safe prose slop + invisible Unicode check (with optional ``clean``)
- ``stamp_proof``: runs a real test/lint argv command (``shell=False``) and stamps a Proof Receipt
"""

from __future__ import annotations

import json
import sys
from collections.abc import Mapping
from pathlib import Path
from typing import Any, TextIO

from .ast_engine.runner import analyze_diff
from .config import ConfigError, load_config
from .detector import ProseDetector
from .diff_parser import GitError, extract_diff_target_rev, get_git_root, run_git_diff
from .formatters import format_text
from .receipt import ReceiptError, stamp_proof
from .rules import RuleLoadError, normalize_lang
from .sanitizer import ProseSanitizer

JSONRPC_VERSION = "2.0"
DEFAULT_PROTOCOL_VERSION = "2024-11-05"
SUPPORTED_PROTOCOL_VERSIONS: frozenset[str] = frozenset(
    {"2024-11-05", "2025-03-26", "2025-06-18"}
)

PARSE_ERROR = -32700
INVALID_REQUEST = -32600
METHOD_NOT_FOUND = -32601
INVALID_PARAMS = -32602
INTERNAL_ERROR = -32603

SERVER_NAME = "slopvet"
DEFAULT_SERVER_VERSION = "0.2.0"


class _InvalidParamsError(ValueError):
    """Raised when JSON-RPC tool/method parameters fail schema validation (-32602)."""


class _ToolExecutionError(RuntimeError):
    """Raised when a valid tool call fails at runtime (returned with ``isError=True``)."""


TOOL_DEFINITIONS: tuple[dict[str, Any], ...] = (
    {
        "name": "vet_diff",
        "description": (
            "Run diff-scoped SlopVet AST (Python, TS/TSX/JS/JSX), Markdown-safe prose, "
            "and invisible/bidirectional Unicode checks (SV001-SV006) with zero LLM calls."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "repo_path": {
                    "type": "string",
                    "description": (
                        "Path to the git repository working directory (defaults to cwd)."
                    ),
                },
                "diff_ref": {
                    "type": "string",
                    "description": (
                        "Git diff revspec such as 'main...HEAD'. "
                        "Cannot be combined with staged=true."
                    ),
                },
                "staged": {
                    "type": "boolean",
                    "default": False,
                    "description": "When true, inspect staged changes ('git diff --cached').",
                },
                "lang": {
                    "type": "string",
                    "enum": ["en", "pt"],
                    "description": (
                        "Prose rule pack language ('en' or 'pt'). Overrides .slopvet.toml."
                    ),
                },
                "fail_above": {
                    "type": "number",
                    "minimum": 0,
                    "maximum": 100,
                    "description": (
                        "Fail when prose synthetic score exceeds this threshold (0-100)."
                    ),
                },
                "config": {
                    "type": "string",
                    "description": "Optional path to .slopvet.toml configuration file.",
                },
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "vet_prose",
        "description": (
            "Analyze raw text or a UTF-8 file for synthetic AI prose patterns and hidden/bidi "
            "Unicode characters without corrupting Markdown code fences, inline code, or URLs. "
            "Optionally return deterministically cleaned text."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "text": {
                    "type": "string",
                    "description": (
                        "Raw prose or Markdown text to analyze (mutually exclusive with path)."
                    ),
                },
                "path": {
                    "type": "string",
                    "description": (
                        "Path to a UTF-8 file to analyze (mutually exclusive with text)."
                    ),
                },
                "lang": {
                    "type": "string",
                    "enum": ["en", "pt"],
                    "default": "en",
                    "description": "Prose rule pack language ('en' or 'pt').",
                },
                "fail_above": {
                    "type": "number",
                    "minimum": 0,
                    "maximum": 100,
                    "default": 30,
                    "description": (
                        "Fail when synthetic prose score exceeds this threshold (0-100)."
                    ),
                },
                "clean": {
                    "type": "boolean",
                    "default": False,
                    "description": (
                        "When true, also return Markdown-safe cleaned text and cleaning counts."
                    ),
                },
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "stamp_proof",
        "description": (
            "Execute a real test or lint command directly (argv list, shell=False), bind the "
            "result to the current git HEAD and canonical diff SHA-256, and return a verifiable "
            "SlopVet Proof Receipt (Markdown block + JSON payload)."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "command": {
                    "type": "array",
                    "items": {"type": "string", "minLength": 1},
                    "minItems": 1,
                    "description": (
                        "Command argv list executed with shell=False (e.g. ['pytest', '-q'])."
                    ),
                },
                "repo_path": {
                    "type": "string",
                    "description": (
                        "Path to the git repository working directory (defaults to cwd)."
                    ),
                },
                "base_ref": {
                    "type": "string",
                    "description": "Base git ref (e.g. 'main') used to compute diff_sha256.",
                },
                "key_path": {
                    "type": "string",
                    "description": (
                        "Optional Ed25519 private key PEM path for 'ed25519-signed' receipts."
                    ),
                },
                "junit_path": {
                    "type": "string",
                    "description": "Optional JUnit XML path produced by the test command.",
                },
                "config": {
                    "type": "string",
                    "description": "Optional path to .slopvet.toml for diff findings summary.",
                },
            },
            "required": ["command"],
            "additionalProperties": False,
        },
    },
)


def _check_allowed_keys(
    arguments: Mapping[str, Any],
    allowed: frozenset[str],
    tool_name: str,
) -> None:
    unknown = sorted(set(arguments.keys()) - allowed)
    if unknown:
        joined = ", ".join(unknown)
        raise _InvalidParamsError(f"Unknown parameter(s) for {tool_name}: {joined}.")


def _optional_str(
    arguments: Mapping[str, Any],
    key: str,
    *,
    allow_empty: bool = False,
) -> str | None:
    if key not in arguments or arguments[key] is None:
        return None
    val = arguments[key]
    if not isinstance(val, str):
        raise _InvalidParamsError(f"Parameter '{key}' must be a string.")
    if not allow_empty and not val.strip():
        raise _InvalidParamsError(f"Parameter '{key}' must be a non-empty string.")
    return val


def _optional_bool(arguments: Mapping[str, Any], key: str, *, default: bool = False) -> bool:
    if key not in arguments or arguments[key] is None:
        return default
    val = arguments[key]
    if not isinstance(val, bool):
        raise _InvalidParamsError(f"Parameter '{key}' must be a boolean.")
    return val


def _optional_threshold(
    arguments: Mapping[str, Any],
    key: str,
    *,
    default: float | None = None,
) -> float | None:
    if key not in arguments or arguments[key] is None:
        return default
    val = arguments[key]
    if isinstance(val, bool) or not isinstance(val, (int, float)):
        raise _InvalidParamsError(f"Parameter '{key}' must be a number between 0 and 100.")
    num = float(val)
    if not (0.0 <= num <= 100.0):
        raise _InvalidParamsError(f"Parameter '{key}' must be between 0 and 100.")
    return num


def _resolve_repo_dir(raw_repo: str | None) -> Path:
    if raw_repo is None:
        return Path.cwd().resolve()
    path = Path(raw_repo)
    if not path.exists() or not path.is_dir():
        raise _ToolExecutionError(f"Repository directory not found: {raw_repo}")
    return path.resolve()


def _make_jsonrpc_result(req_id: Any, result: Any) -> dict[str, Any]:
    return {
        "jsonrpc": JSONRPC_VERSION,
        "id": req_id,
        "result": result,
    }


def _make_jsonrpc_error(
    req_id: Any,
    code: int,
    message: str,
    *,
    data: Any = None,
) -> dict[str, Any]:
    error_obj: dict[str, Any] = {"code": code, "message": message}
    if data is not None:
        error_obj["data"] = data
    return {
        "jsonrpc": JSONRPC_VERSION,
        "id": req_id,
        "error": error_obj,
    }


def _make_tool_result(payload: dict[str, Any], *, is_error: bool = False) -> dict[str, Any]:
    return {
        "content": [
            {
                "type": "text",
                "text": json.dumps(payload, indent=2, ensure_ascii=False),
            }
        ],
        "structuredContent": payload,
        "isError": is_error,
    }


class SlopVetMCPServer:
    """Stateful JSON-RPC 2.0 dispatcher implementing the SlopVet MCP tool surface."""

    def __init__(self, *, server_version: str = DEFAULT_SERVER_VERSION) -> None:
        self.server_version = server_version
        self.initialized = False

    def handle_message(self, message: Any) -> dict[str, Any] | None:
        """Process one decoded JSON-RPC 2.0 object and return a response or ``None``."""
        if not isinstance(message, Mapping):
            return _make_jsonrpc_error(None, INVALID_REQUEST, "JSON-RPC request must be an object.")

        has_id = "id" in message
        req_id = message.get("id")
        if has_id and req_id is not None and not isinstance(req_id, (str, int)):
            return _make_jsonrpc_error(
                None,
                INVALID_REQUEST,
                "JSON-RPC 'id' must be a string, integer, or null.",
            )
        if isinstance(req_id, bool):
            return _make_jsonrpc_error(
                None,
                INVALID_REQUEST,
                "JSON-RPC 'id' must not be a boolean.",
            )

        if message.get("jsonrpc") != JSONRPC_VERSION:
            if not has_id:
                return None
            return _make_jsonrpc_error(
                req_id,
                INVALID_REQUEST,
                "Field 'jsonrpc' must be '2.0'.",
            )

        method = message.get("method")
        if not isinstance(method, str) or not method:
            if not has_id:
                return None
            return _make_jsonrpc_error(
                req_id,
                INVALID_REQUEST,
                "Field 'method' must be a non-empty string.",
            )

        params = message.get("params")

        # Notifications carry no 'id' and must never produce a response.
        if not has_id:
            if method == "notifications/initialized":
                self.initialized = True
            return None

        try:
            if method == "initialize":
                result = self._handle_initialize(params)
            elif method == "ping":
                result = {}
            elif method == "tools/list":
                result = {"tools": list(TOOL_DEFINITIONS)}
            elif method == "tools/call":
                result = self._handle_tools_call(params)
            else:
                return _make_jsonrpc_error(
                    req_id,
                    METHOD_NOT_FOUND,
                    f"Method not found: {method}",
                )
        except _InvalidParamsError as exc:
            return _make_jsonrpc_error(req_id, INVALID_PARAMS, str(exc))
        except Exception as exc:  # pragma: no cover - defensive guard
            return _make_jsonrpc_error(req_id, INTERNAL_ERROR, f"Internal server error: {exc}")

        return _make_jsonrpc_result(req_id, result)

    def _handle_initialize(self, params: Any) -> dict[str, Any]:
        if params is not None and not isinstance(params, Mapping):
            raise _InvalidParamsError("Initialize 'params' must be an object.")

        requested_version = params.get("protocolVersion") if isinstance(params, Mapping) else None
        if isinstance(requested_version, str) and requested_version in SUPPORTED_PROTOCOL_VERSIONS:
            protocol_version = requested_version
        else:
            protocol_version = DEFAULT_PROTOCOL_VERSION

        return {
            "protocolVersion": protocol_version,
            "capabilities": {
                "tools": {"listChanged": False},
            },
            "serverInfo": {
                "name": SERVER_NAME,
                "version": self.server_version,
            },
        }

    def _handle_tools_call(self, params: Any) -> dict[str, Any]:
        if not isinstance(params, Mapping):
            raise _InvalidParamsError("'tools/call' params must be an object.")

        name = params.get("name")
        if not isinstance(name, str) or not name.strip():
            raise _InvalidParamsError("'tools/call' requires a non-empty string 'name'.")

        raw_arguments = params.get("arguments", {})
        if raw_arguments is None:
            raw_arguments = {}
        if not isinstance(raw_arguments, Mapping):
            raise _InvalidParamsError("'tools/call' field 'arguments' must be an object.")

        try:
            if name == "vet_diff":
                payload = self._tool_vet_diff(raw_arguments)
            elif name == "vet_prose":
                payload = self._tool_vet_prose(raw_arguments)
            elif name == "stamp_proof":
                payload = self._tool_stamp_proof(raw_arguments)
            else:
                raise _InvalidParamsError(f"Unknown tool: {name}")
        except _ToolExecutionError as exc:
            return _make_tool_result({"error": str(exc)}, is_error=True)

        return _make_tool_result(payload, is_error=False)

    def _tool_vet_diff(self, arguments: Mapping[str, Any]) -> dict[str, Any]:
        _check_allowed_keys(
            arguments,
            frozenset({"repo_path", "diff_ref", "staged", "lang", "fail_above", "config"}),
            "vet_diff",
        )
        repo_path = _optional_str(arguments, "repo_path")
        diff_ref = _optional_str(arguments, "diff_ref")
        staged = _optional_bool(arguments, "staged", default=False)
        raw_lang = _optional_str(arguments, "lang")
        fail_above = _optional_threshold(arguments, "fail_above", default=None)
        config_path = _optional_str(arguments, "config")

        if diff_ref is not None and staged:
            raise _InvalidParamsError("Cannot combine 'diff_ref' with 'staged=true'.")

        lang_override: str | None = None
        if raw_lang is not None:
            try:
                lang_override = normalize_lang(raw_lang)
            except RuleLoadError as exc:
                raise _InvalidParamsError(str(exc)) from exc

        work_dir = _resolve_repo_dir(repo_path)
        try:
            repo_root = get_git_root(cwd=work_dir)
            cfg = load_config(config_path, start_dir=work_dir).with_overrides(
                lang=lang_override,
                fail_above=fail_above,
            )
            file_diffs = run_git_diff(revspec=diff_ref, staged=staged, cwd=repo_root)
        except (GitError, ConfigError) as exc:
            raise _ToolExecutionError(str(exc)) from exc

        target_rev = extract_diff_target_rev(diff_ref) if diff_ref is not None else None
        results = analyze_diff(
            file_diffs,
            repo_root=repo_root,
            config=cfg,
            staged=staged,
            target_rev=target_rev,
        )

        all_findings = [finding.to_dict() for res in results for finding in res.findings]
        error_count = sum(1 for res in results for f in res.findings if f.severity == "error")
        warning_count = sum(1 for res in results for f in res.findings if f.severity == "warning")
        failed = any(res.exceeds_threshold(cfg.fail_above) for res in results)
        summary = format_text(results, fail_above=cfg.fail_above)

        return {
            "passed": not failed,
            "repo_root": repo_root.as_posix(),
            "diff_ref": diff_ref,
            "staged": staged,
            "lang": cfg.lang,
            "fail_above": cfg.fail_above,
            "file_count": len(results),
            "error_count": error_count,
            "warning_count": warning_count,
            "findings_count": len(all_findings),
            "summary": summary,
            "findings": all_findings,
            "results": [res.to_dict() for res in results],
        }

    def _tool_vet_prose(self, arguments: Mapping[str, Any]) -> dict[str, Any]:
        _check_allowed_keys(
            arguments,
            frozenset({"text", "path", "lang", "fail_above", "clean"}),
            "vet_prose",
        )
        text = _optional_str(arguments, "text", allow_empty=True)
        path_raw = _optional_str(arguments, "path")
        raw_lang = _optional_str(arguments, "lang")
        fail_above = _optional_threshold(arguments, "fail_above", default=30.0)
        assert fail_above is not None
        should_clean = _optional_bool(arguments, "clean", default=False)

        if (text is None and path_raw is None) or (text is not None and path_raw is not None):
            raise _InvalidParamsError("Provide exactly one of 'text' or 'path'.")

        try:
            lang = normalize_lang(raw_lang if raw_lang is not None else "en")
        except RuleLoadError as exc:
            raise _InvalidParamsError(str(exc)) from exc

        if path_raw is not None:
            file_path = Path(path_raw)
            if not file_path.exists() or not file_path.is_file():
                raise _ToolExecutionError(f"File not found: {path_raw}")
            try:
                content = file_path.read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError) as exc:
                raise _ToolExecutionError(f"Failed to read UTF-8 file {path_raw}: {exc}") from exc
            file_label = file_path.as_posix()
        else:
            assert text is not None
            content = text
            file_label = "<inline>"

        detector = ProseDetector(lang=lang)
        analysis = detector.analyze(content, file_path=file_label, fail_above=fail_above)
        passed = not analysis.exceeds_threshold(fail_above)
        summary = format_text([analysis], fail_above=fail_above)

        payload: dict[str, Any] = {
            "passed": passed,
            "file_path": file_label,
            "lang": lang,
            "synthetic_score": analysis.synthetic_score,
            "fail_above": fail_above,
            "word_count": analysis.word_count,
            "slop_count": analysis.slop_count,
            "invisible_char_count": analysis.invisible_char_count,
            "structural_count": analysis.structural_count,
            "findings_count": len(analysis.findings),
            "findings": [f.to_dict() for f in analysis.findings],
            "summary": summary,
        }

        if should_clean:
            clean_res = ProseSanitizer(lang=lang).clean(content)
            payload["cleaned_text"] = clean_res.cleaned_text
            payload["clean_stats"] = {
                "invisible_removed": clean_res.invisible_removed,
                "typography_normalized": clean_res.typography_normalized,
                "slop_replaced": clean_res.slop_replaced,
                "protected_spans_count": clean_res.protected_spans_count,
            }

        return payload

    def _tool_stamp_proof(self, arguments: Mapping[str, Any]) -> dict[str, Any]:
        _check_allowed_keys(
            arguments,
            frozenset({"command", "repo_path", "base_ref", "key_path", "junit_path", "config"}),
            "stamp_proof",
        )
        raw_command = arguments.get("command")
        if (
            not isinstance(raw_command, list)
            or not raw_command
            or not all(isinstance(arg, str) and arg != "" for arg in raw_command)
        ):
            raise _InvalidParamsError(
                "Parameter 'command' must be a non-empty list of non-empty strings "
                "(argv list executed with shell=False, e.g. ['pytest', '-q'])."
            )
        argv: list[str] = list(raw_command)

        repo_path = _optional_str(arguments, "repo_path")
        base_ref = _optional_str(arguments, "base_ref")
        key_path_raw = _optional_str(arguments, "key_path")
        junit_path_raw = _optional_str(arguments, "junit_path")
        config_path = _optional_str(arguments, "config")

        work_dir = _resolve_repo_dir(repo_path)
        try:
            cfg = load_config(config_path, start_dir=work_dir)
            receipt, markdown = stamp_proof(
                argv,
                base_ref=base_ref,
                private_key_path=Path(key_path_raw) if key_path_raw is not None else None,
                junit_path=Path(junit_path_raw) if junit_path_raw is not None else None,
                config=cfg,
                cwd=work_dir,
            )
        except (GitError, ReceiptError, ConfigError) as exc:
            raise _ToolExecutionError(str(exc)) from exc

        return {
            "passed": receipt.exit_code == 0,
            "exit_code": receipt.exit_code,
            "trust_level": receipt.trust_level,
            "git_head": receipt.git_head,
            "git_base": receipt.git_base,
            "diff_sha256": receipt.diff_sha256,
            "dirty_tree": receipt.dirty_tree,
            "duration_ms": receipt.duration_ms,
            "receipt_markdown": markdown,
            "receipt": receipt.to_dict(),
        }


def _write_framed_message(
    stdout: TextIO,
    payload: Mapping[str, Any],
    *,
    use_content_length: bool,
) -> None:
    encoded = json.dumps(payload, separators=(",", ":"), ensure_ascii=use_content_length)
    if use_content_length:
        byte_len = len(encoded.encode("utf-8"))
        stdout.write(f"Content-Length: {byte_len}\r\n\r\n{encoded}")
    else:
        stdout.write(encoded + "\n")
    stdout.flush()


def _read_next_message(stdin: TextIO) -> tuple[str | None, bool]:
    """Read the next JSON-RPC payload from ``stdin``.

    Supports standard MCP newline-delimited JSON as well as ``Content-Length`` framing.
    Returns ``(raw_json_or_none_on_eof, used_content_length_framing)``.
    """
    while True:
        line = stdin.readline()
        if line == "":
            return None, False
        stripped = line.strip()
        if not stripped:
            continue

        if stripped.lower().startswith("content-length:"):
            raw_len = stripped.split(":", 1)[1].strip()
            try:
                content_length = int(raw_len)
            except ValueError:
                return stripped, False
            # Consume remaining headers up to the blank separator line.
            while True:
                hdr = stdin.readline()
                if hdr == "" or hdr.strip() == "":
                    break
            if content_length <= 0:
                return "", True
            body = stdin.read(content_length)
            return body, True

        return stripped, False


def run_mcp_stdio(
    *,
    stdin: TextIO | None = None,
    stdout: TextIO | None = None,
    stderr: TextIO | None = None,
    server_version: str = DEFAULT_SERVER_VERSION,
) -> int:
    """Run the SlopVet MCP JSON-RPC 2.0 loop on ``stdio`` until EOF."""
    in_stream = stdin if stdin is not None else sys.stdin
    out_stream = stdout if stdout is not None else sys.stdout
    _ = stderr if stderr is not None else sys.stderr

    server = SlopVetMCPServer(server_version=server_version)

    while True:
        raw_payload, use_content_length = _read_next_message(in_stream)
        if raw_payload is None:
            return 0

        try:
            decoded = json.loads(raw_payload)
        except json.JSONDecodeError as exc:
            err_resp = _make_jsonrpc_error(None, PARSE_ERROR, f"Parse error: {exc.msg}")
            _write_framed_message(out_stream, err_resp, use_content_length=use_content_length)
            continue

        response = server.handle_message(decoded)
        if response is not None:
            _write_framed_message(out_stream, response, use_content_length=use_content_length)
