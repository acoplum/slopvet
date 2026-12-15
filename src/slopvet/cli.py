"""Command-line interface for SlopVet (check, clean, stamp, verify, keygen, mcp)."""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import TextIO

from .ast_engine.common import ALL_SUPPORTED_EXTENSIONS
from .ast_engine.runner import analyze_diff, analyze_file_content, analyze_pr_body
from .config import ConfigError, SlopVetConfig, load_config
from .detector import ProseDetector
from .diff_parser import GitError, extract_diff_target_rev, get_git_root, run_git_diff
from .formatters import format_json, format_markdown, format_sarif, format_text
from .mcp_server import run_mcp_stdio
from .models import AnalysisResult
from .receipt import (
    ReceiptError,
    generate_ed25519_keypair,
    stamp_proof,
    verify_receipt,
)
from .rules import RuleLoadError, normalize_lang
from .sanitizer import ProseSanitizer

__version__ = "0.1.0"

_IGNORED_DIRS: frozenset[str] = frozenset(
    {
        ".git",
        ".hg",
        ".svn",
        ".venv",
        "venv",
        "node_modules",
        "__pycache__",
        ".pytest_cache",
        ".mypy_cache",
        ".ruff_cache",
        "dist",
        "build",
    }
)


class _CLIArgumentError(Exception):
    """Raised on invalid CLI arguments, config, git, or I/O errors (mapped to exit code 2)."""


class _SlopVetArgumentParser(argparse.ArgumentParser):
    """ArgumentParser that raises ``_CLIArgumentError`` instead of exiting directly."""

    def error(self, message: str) -> None:  # type: ignore[override]
        raise _CLIArgumentError(message)


def _expand_paths(raw_paths: Sequence[str], *, config: SlopVetConfig) -> list[Path]:
    """Expand explicit files and directories deterministically."""
    resolved: list[Path] = []
    seen: set[Path] = set()
    for raw in raw_paths:
        path = Path(raw)
        if not path.exists():
            raise _CLIArgumentError(f"Path not found: {raw}")
        if path.is_file():
            key = path.resolve()
            if key not in seen:
                seen.add(key)
                resolved.append(path)
        elif path.is_dir():
            for candidate in sorted(path.rglob("*")):
                if any(
                    part in _IGNORED_DIRS or part.endswith(".egg-info")
                    for part in candidate.parts
                ):
                    continue
                if candidate.is_file() and candidate.suffix.lower() in ALL_SUPPORTED_EXTENSIONS:
                    rel_for_ignore = candidate.relative_to(path).as_posix()
                    if config.is_ignored(rel_for_ignore):
                        continue
                    key = candidate.resolve()
                    if key not in seen:
                        seen.add(key)
                        resolved.append(candidate)
        else:
            raise _CLIArgumentError(f"Unsupported path type: {raw}")
    return resolved


def _read_utf8(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise _CLIArgumentError(f"Failed to read UTF-8 file {path}: {exc}") from exc


def _resolve_repo_dir(raw_repo: str | None) -> Path:
    if raw_repo is None:
        return Path.cwd()
    path = Path(raw_repo)
    if not path.exists() or not path.is_dir():
        raise _CLIArgumentError(f"Repository directory not found: {raw_repo}")
    return path.resolve()


def _build_parser() -> _SlopVetArgumentParser:
    parser = _SlopVetArgumentParser(
        prog="slopvet",
        description=(
            "Deterministic (<1s, zero-LLM) AST diff linter, prose/Unicode scanner, "
            "and cryptographic proof-receipt engine for AI-generated PR slop."
        ),
    )
    parser.add_argument(
        "--version",
        action="version",
        version=f"slopvet {__version__}",
    )

    subparsers = parser.add_subparsers(dest="command", metavar="COMMAND")

    # slopvet check
    check_parser = subparsers.add_parser(
        "check",
        help="Analyze files, git diffs, PR bodies, or stdin for AST/prose/Unicode slop.",
    )
    check_parser.add_argument(
        "paths",
        nargs="*",
        help="File or directory paths to analyze.",
    )
    check_parser.add_argument(
        "--stdin",
        action="store_true",
        help="Read input text from standard input instead of file paths.",
    )
    check_parser.add_argument(
        "--diff",
        metavar="REVSPEC",
        help="Analyze only changed hunks/functions in 'git diff REVSPEC' (e.g. main...HEAD).",
    )
    check_parser.add_argument(
        "--staged",
        action="store_true",
        help="Analyze only staged changes in 'git diff --cached'.",
    )
    check_parser.add_argument(
        "--pr-body",
        metavar="FILE",
        help="Analyze a pull request description Markdown file for SV006 prose & Unicode slop.",
    )
    check_parser.add_argument(
        "--config",
        metavar="FILE",
        help="Path to .slopvet.toml (auto-discovered from repo root when omitted).",
    )
    check_parser.add_argument(
        "--repo",
        metavar="DIR",
        help="Repository working directory for --diff / --staged (defaults to current directory).",
    )
    check_parser.add_argument(
        "--lang",
        default=None,
        help="Prose rule pack language: en (default) or pt (overrides .slopvet.toml).",
    )
    check_parser.add_argument(
        "--fail-above",
        type=float,
        default=None,
        metavar="SCORE",
        help="Fail with exit code 1 if prose synthetic score exceeds SCORE (0-100, default: 30).",
    )
    check_parser.add_argument(
        "--format",
        choices=("text", "json", "sarif", "markdown"),
        default="text",
        help="Output format: text (default), json, sarif, or markdown.",
    )

    # slopvet clean
    clean_parser = subparsers.add_parser(
        "clean",
        help=(
            "Remove hidden/bidi Unicode, normalize lookalike spaces/typography, "
            "and replace safe cliches without corrupting Markdown code or URLs."
        ),
    )
    clean_parser.add_argument(
        "file",
        nargs="?",
        help="Input file to clean (omit when using --stdin).",
    )
    clean_parser.add_argument(
        "--stdin",
        action="store_true",
        help="Read input text from standard input.",
    )
    clean_parser.add_argument(
        "--lang",
        default="en",
        help="Prose rule pack language: en (default) or pt.",
    )
    clean_parser.add_argument(
        "-o",
        "--output",
        metavar="OUT",
        help="Write cleaned output to OUT instead of stdout.",
    )

    # slopvet stamp
    stamp_parser = subparsers.add_parser(
        "stamp",
        help="Run a test command and emit a verifiable Proof Receipt bound to the git diff.",
    )
    stamp_parser.add_argument(
        "--base",
        metavar="REF",
        help="Base git ref (e.g. main) used to compute canonical diff_sha256.",
    )
    stamp_parser.add_argument(
        "--key",
        metavar="FILE",
        help="Path to Ed25519 private key PEM for 'ed25519-signed' receipts.",
    )
    stamp_parser.add_argument(
        "--out",
        metavar="FILE",
        help="Also save the Markdown proof receipt to FILE.",
    )
    stamp_parser.add_argument(
        "--junit",
        metavar="FILE",
        help="Optional JUnit XML report generated by the test command.",
    )
    stamp_parser.add_argument(
        "--config",
        metavar="FILE",
        help="Path to .slopvet.toml for diff-scoped SlopVet findings summary.",
    )
    stamp_parser.add_argument(
        "--repo",
        metavar="DIR",
        help="Repository working directory (defaults to current directory).",
    )
    stamp_parser.add_argument(
        "stamp_command",
        nargs=argparse.REMAINDER,
        metavar="-- COMMAND...",
        help="Command to execute after '--' (e.g. -- pytest -q).",
    )

    # slopvet verify
    verify_parser = subparsers.add_parser(
        "verify",
        help="Verify a Proof Receipt against the current git HEAD, diff SHA-256, and signature.",
    )
    verify_parser.add_argument(
        "--pr-body",
        metavar="FILE",
        help="Path to PR description Markdown containing the embedded receipt.",
    )
    verify_parser.add_argument(
        "--receipt",
        metavar="FILE",
        help="Path to standalone receipt Markdown file.",
    )
    verify_parser.add_argument(
        "--stdin",
        action="store_true",
        help="Read receipt or PR body Markdown from standard input.",
    )
    verify_parser.add_argument(
        "--pubkey",
        metavar="FILE",
        help="Path to Ed25519 public key PEM (requires an 'ed25519-signed' receipt).",
    )
    verify_parser.add_argument(
        "--base",
        metavar="REF",
        help="Expected base git ref to verify against the receipt.",
    )
    verify_parser.add_argument(
        "--repo",
        metavar="DIR",
        help="Repository working directory (defaults to current directory).",
    )
    verify_parser.add_argument(
        "--allow-nonzero-exit",
        action="store_true",
        help="Allow verifying receipts whose recorded test command exited non-zero.",
    )
    verify_parser.add_argument(
        "--format",
        choices=("text", "json"),
        default="text",
        help="Verification output format: text (default) or json.",
    )

    # slopvet keygen
    keygen_parser = subparsers.add_parser(
        "keygen",
        help="Generate an Ed25519 PEM keypair for signing and verifying SlopVet Proof Receipts.",
    )
    keygen_parser.add_argument(
        "--out-private",
        required=True,
        metavar="FILE",
        help="Output path for the Ed25519 private key PEM (mode 0600).",
    )
    keygen_parser.add_argument(
        "--out-public",
        required=True,
        metavar="FILE",
        help="Output path for the Ed25519 public key PEM.",
    )

    # slopvet mcp
    subparsers.add_parser(
        "mcp",
        help="Start the lightweight JSON-RPC 2.0 MCP server over stdio.",
    )

    return parser


def _resolve_check_config(args: argparse.Namespace) -> SlopVetConfig:
    start_dir: Path | None = None
    if args.repo is not None:
        start_dir = _resolve_repo_dir(args.repo)
    elif args.paths:
        first = Path(args.paths[0])
        if first.exists():
            start_dir = first.resolve() if first.is_dir() else first.resolve().parent

    try:
        config = load_config(args.config, start_dir=start_dir)
    except ConfigError as exc:
        raise _CLIArgumentError(str(exc)) from exc

    lang_override: str | None = None
    if args.lang is not None:
        try:
            lang_override = normalize_lang(args.lang)
        except RuleLoadError as exc:
            raise _CLIArgumentError(str(exc)) from exc

    fail_above_override: float | None = args.fail_above
    if fail_above_override is not None and not (0.0 <= fail_above_override <= 100.0):
        raise _CLIArgumentError("--fail-above must be between 0 and 100.")

    return config.with_overrides(lang=lang_override, fail_above=fail_above_override)


def _run_check(
    args: argparse.Namespace,
    *,
    stdin: TextIO,
    stdout: TextIO,
) -> int:
    has_diff_mode = bool(args.diff or args.staged)
    if args.diff and args.staged:
        raise _CLIArgumentError("Cannot combine --diff with --staged.")
    if args.stdin and (args.paths or has_diff_mode or args.pr_body):
        raise _CLIArgumentError(
            "Cannot combine --stdin with file paths, --diff, --staged, or --pr-body."
        )
    if not args.stdin and not args.paths and not has_diff_mode and not args.pr_body:
        raise _CLIArgumentError(
            "Provide paths, --diff <revspec>, --staged, --pr-body FILE, or --stdin."
        )

    config = _resolve_check_config(args)
    results: list[AnalysisResult] = []

    if args.stdin:
        text = stdin.read()
        detector = ProseDetector(lang=config.lang)
        results.append(
            detector.analyze(text, file_path="<stdin>", fail_above=config.fail_above)
        )
    else:
        if has_diff_mode:
            work_dir = _resolve_repo_dir(args.repo)
            try:
                repo_root = get_git_root(cwd=work_dir)
                file_diffs = run_git_diff(
                    revspec=args.diff,
                    staged=bool(args.staged),
                    cwd=repo_root,
                )
            except GitError as exc:
                raise _CLIArgumentError(str(exc)) from exc

            target_rev = extract_diff_target_rev(args.diff) if args.diff else None
            results.extend(
                analyze_diff(
                    file_diffs,
                    repo_root=repo_root,
                    config=config,
                    staged=bool(args.staged),
                    target_rev=target_rev,
                )
            )

        if args.paths:
            targets = _expand_paths(args.paths, config=config)
            if not targets:
                raise _CLIArgumentError(
                    "No supported text/Markdown or Python/TS/JS files found in given path(s)."
                )
            for target in targets:
                text = _read_utf8(target)
                res = analyze_file_content(
                    text,
                    file_path=target.as_posix(),
                    config=config,
                )
                if res is not None:
                    results.append(res)

        if args.pr_body:
            pr_path = Path(args.pr_body)
            if not pr_path.exists() or not pr_path.is_file():
                raise _CLIArgumentError(f"PR body file not found: {args.pr_body}")
            pr_text = _read_utf8(pr_path)
            results.append(
                analyze_pr_body(
                    pr_text,
                    file_path=pr_path.as_posix(),
                    config=config,
                )
            )

    if args.format == "text":
        output = format_text(results, fail_above=config.fail_above)
    elif args.format == "json":
        output = format_json(results, fail_above=config.fail_above)
    elif args.format == "sarif":
        output = format_sarif(results, tool_version=__version__)
    elif args.format == "markdown":
        output = format_markdown(results, fail_above=config.fail_above)
    else:  # pragma: no cover - guarded by argparse choices
        raise _CLIArgumentError(f"Unsupported format: {args.format}")

    stdout.write(output + "\n")
    failed = any(res.exceeds_threshold(config.fail_above) for res in results)
    return 1 if failed else 0


def _run_clean(
    args: argparse.Namespace,
    *,
    stdin: TextIO,
    stdout: TextIO,
    stderr: TextIO,
) -> int:
    if args.stdin and args.file:
        raise _CLIArgumentError("Cannot combine --stdin with an input file path.")
    if not args.stdin and not args.file:
        raise _CLIArgumentError("Provide an input file path or pass --stdin.")

    try:
        lang = normalize_lang(args.lang)
        sanitizer = ProseSanitizer(lang=lang)
    except RuleLoadError as exc:
        raise _CLIArgumentError(str(exc)) from exc

    if args.stdin:
        raw_text = stdin.read()
    else:
        input_path = Path(args.file)
        if not input_path.exists():
            raise _CLIArgumentError(f"File not found: {args.file}")
        if not input_path.is_file():
            raise _CLIArgumentError(f"Expected a file path, got directory: {args.file}")
        raw_text = _read_utf8(input_path)

    result = sanitizer.clean(raw_text)

    if args.output:
        out_path = Path(args.output)
        try:
            out_path.write_text(result.cleaned_text, encoding="utf-8")
        except OSError as exc:
            raise _CLIArgumentError(f"Failed to write output file {out_path}: {exc}") from exc
        stderr.write(
            f"Cleaned {out_path} "
            f"(invisible={result.invisible_removed}, "
            f"typography={result.typography_normalized}, "
            f"slop={result.slop_replaced}, "
            f"protected_spans={result.protected_spans_count})\n"
        )
    else:
        stdout.write(result.cleaned_text)

    return 0


def _run_stamp(
    args: argparse.Namespace,
    *,
    stdout: TextIO,
    stderr: TextIO,
) -> int:
    cmd = list(args.stamp_command)
    if cmd and cmd[0] == "--":
        cmd = cmd[1:]
    if not cmd:
        raise _CLIArgumentError(
            "Provide a test command after '--' (e.g. slopvet stamp -- pytest -q)."
        )

    work_dir = _resolve_repo_dir(args.repo)
    try:
        config = load_config(args.config, start_dir=work_dir)
    except ConfigError as exc:
        raise _CLIArgumentError(str(exc)) from exc

    key_path = Path(args.key) if args.key else None
    junit_path = Path(args.junit) if args.junit else None

    try:
        receipt, markdown = stamp_proof(
            cmd,
            base_ref=args.base,
            private_key_path=key_path,
            junit_path=junit_path,
            config=config,
            cwd=work_dir,
        )
    except (GitError, ReceiptError) as exc:
        raise _CLIArgumentError(str(exc)) from exc

    if args.out:
        out_path = Path(args.out)
        try:
            out_path.parent.mkdir(parents=True, exist_ok=True)
            out_path.write_text(markdown + "\n", encoding="utf-8")
        except OSError as exc:
            raise _CLIArgumentError(f"Failed to write receipt to {out_path}: {exc}") from exc
        stderr.write(f"Wrote SlopVet Proof Receipt to {out_path}\n")

    stdout.write(markdown + "\n")
    return 0 if receipt.exit_code == 0 else 1


def _run_verify(
    args: argparse.Namespace,
    *,
    stdin: TextIO,
    stdout: TextIO,
) -> int:
    sources = sum(bool(x) for x in (args.pr_body, args.receipt, args.stdin))
    if sources != 1:
        raise _CLIArgumentError(
            "Provide exactly one of --pr-body FILE, --receipt FILE, or --stdin."
        )

    if args.stdin:
        raw_text = stdin.read()
    else:
        src_raw = args.pr_body or args.receipt
        src_path = Path(src_raw)
        if not src_path.exists() or not src_path.is_file():
            raise _CLIArgumentError(f"Receipt file not found: {src_raw}")
        raw_text = _read_utf8(src_path)

    work_dir = _resolve_repo_dir(args.repo)
    pubkey_path = Path(args.pubkey) if args.pubkey else None

    try:
        result = verify_receipt(
            raw_text,
            public_key_path=pubkey_path,
            base_ref=args.base,
            require_zero_exit=not bool(args.allow_nonzero_exit),
            cwd=work_dir,
        )
    except (GitError, ReceiptError) as exc:
        raise _CLIArgumentError(str(exc)) from exc

    if args.format == "json":
        stdout.write(json.dumps(result.to_dict(), indent=2, ensure_ascii=False) + "\n")
    else:
        if result.valid:
            short_diff = (
                f"{result.diff_sha256[:8]}...{result.diff_sha256[-6:]}"
                if result.diff_sha256
                else "unknown"
            )
            stdout.write(
                f"VERIFIED: SlopVet Proof Receipt ({result.trust_level}, "
                f"head={str(result.git_head)[:12]}, diff=sha256:{short_diff}, "
                f"exit={result.exit_code})\n"
            )
        else:
            stdout.write("FAILED: SlopVet Proof Receipt verification failed:\n")
            for err in result.errors:
                stdout.write(f"  - {err}\n")

    return 0 if result.valid else 1


def _run_keygen(
    args: argparse.Namespace,
    *,
    stdout: TextIO,
) -> int:
    try:
        priv_path, pub_path = generate_ed25519_keypair(
            private_key_path=Path(args.out_private),
            public_key_path=Path(args.out_public),
        )
    except ReceiptError as exc:
        raise _CLIArgumentError(str(exc)) from exc

    stdout.write(
        f"Generated Ed25519 keypair:\n  private: {priv_path}\n  public:  {pub_path}\n"
    )
    return 0


def main(
    argv: Sequence[str] | None = None,
    *,
    stdin: TextIO | None = None,
    stdout: TextIO | None = None,
    stderr: TextIO | None = None,
) -> int:
    """Entry point for the ``slopvet`` CLI.

    Exit codes:
    - ``0``: passed / cleaned / stamped (exit 0) / verified
    - ``1``: blocking finding, prose score > threshold, failing stamped command, or invalid receipt
    - ``2``: invalid argument, configuration, git, key, or I/O error
    """
    in_stream = stdin if stdin is not None else sys.stdin
    out_stream = stdout if stdout is not None else sys.stdout
    err_stream = stderr if stderr is not None else sys.stderr

    parser = _build_parser()
    try:
        args = parser.parse_args(list(argv) if argv is not None else None)
        if args.command == "check":
            return _run_check(args, stdin=in_stream, stdout=out_stream)
        if args.command == "clean":
            return _run_clean(args, stdin=in_stream, stdout=out_stream, stderr=err_stream)
        if args.command == "stamp":
            return _run_stamp(args, stdout=out_stream, stderr=err_stream)
        if args.command == "verify":
            return _run_verify(args, stdin=in_stream, stdout=out_stream)
        if args.command == "keygen":
            return _run_keygen(args, stdout=out_stream)
        if args.command == "mcp":
            return run_mcp_stdio(
                stdin=in_stream,
                stdout=out_stream,
                stderr=err_stream,
                server_version=__version__,
            )
        parser.print_help(err_stream)
        return 2
    except _CLIArgumentError as exc:
        err_stream.write(f"slopvet: error: {exc}\n")
        return 2
    except SystemExit as exc:
        code = exc.code
        if code is None:
            return 0
        return int(code) if isinstance(code, int) else 2
