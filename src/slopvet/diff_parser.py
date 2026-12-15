"""Unified git diff parser and deterministic git subprocess helpers."""

from __future__ import annotations

import re
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

DiffStatus = Literal["added", "modified", "renamed", "deleted"]

_DIFF_GIT_HEADER_RE = re.compile(r"^diff --git a/(.*?) b/(.*)$")
_HUNK_HEADER_RE = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")


class GitError(RuntimeError):
    """Raised when a required git invocation fails."""


@dataclass(frozen=True, slots=True)
class DiffHunk:
    """A single unified diff hunk with 1-based added/modified line numbers in the new file."""

    old_start: int
    old_count: int
    new_start: int
    new_count: int
    added_lines: frozenset[int]


@dataclass(frozen=True, slots=True)
class FileDiff:
    """Parsed unified diff metadata for a single file."""

    path: str
    old_path: str | None
    status: DiffStatus
    is_binary: bool
    hunks: tuple[DiffHunk, ...]
    added_lines: frozenset[int]


def _unquote_git_path(raw: str) -> str:
    """Strip git's ``a/`` or ``b/`` prefix and surrounding quotes if present."""
    path = raw.strip()
    if len(path) >= 2 and path[0] == '"' and path[-1] == '"':
        path = path[1:-1]
    if path.startswith(("a/", "b/")):
        path = path[2:]
    return path


def parse_unified_diff(diff_text: str) -> list[FileDiff]:
    """Parse a unified ``git diff`` string into structured per-file hunk line numbers.

    Works with any context size (``--unified=0``, ``--unified=3``, etc.).
    """
    files: list[FileDiff] = []

    current_old_path: str | None = None
    current_new_path: str | None = None
    current_status: DiffStatus = "modified"
    current_binary = False
    current_hunks: list[DiffHunk] = []
    in_file = False

    in_hunk = False
    hunk_old_start = 0
    hunk_old_count = 0
    hunk_new_start = 0
    hunk_new_count = 0
    hunk_new_line = 0
    hunk_added: list[int] = []

    def _flush_hunk() -> None:
        nonlocal in_hunk, hunk_added
        if in_hunk:
            current_hunks.append(
                DiffHunk(
                    old_start=hunk_old_start,
                    old_count=hunk_old_count,
                    new_start=hunk_new_start,
                    new_count=hunk_new_count,
                    added_lines=frozenset(hunk_added),
                )
            )
            hunk_added = []
            in_hunk = False

    def _flush_file() -> None:
        nonlocal in_file, current_old_path, current_new_path, current_status
        nonlocal current_binary, current_hunks
        _flush_hunk()
        if not in_file:
            return
        resolved_path = current_new_path or current_old_path or ""
        if resolved_path:
            all_added: set[int] = set()
            for hunk in current_hunks:
                all_added.update(hunk.added_lines)
            files.append(
                FileDiff(
                    path=resolved_path,
                    old_path=current_old_path if current_old_path != resolved_path else None,
                    status=current_status,
                    is_binary=current_binary,
                    hunks=tuple(current_hunks),
                    added_lines=frozenset(all_added),
                )
            )
        in_file = False
        current_old_path = None
        current_new_path = None
        current_status = "modified"
        current_binary = False
        current_hunks = []

    for raw_line in diff_text.splitlines():
        header_match = _DIFF_GIT_HEADER_RE.match(raw_line)
        if header_match:
            _flush_file()
            in_file = True
            current_old_path = _unquote_git_path(header_match.group(1))
            current_new_path = _unquote_git_path(header_match.group(2))
            current_status = "modified"
            current_binary = False
            continue

        if not in_file:
            continue

        if raw_line.startswith("new file mode "):
            current_status = "added"
            continue
        if raw_line.startswith("deleted file mode "):
            current_status = "deleted"
            continue
        if raw_line.startswith("rename from "):
            current_old_path = _unquote_git_path(raw_line[len("rename from ") :])
            current_status = "renamed"
            continue
        if raw_line.startswith("rename to "):
            current_new_path = _unquote_git_path(raw_line[len("rename to ") :])
            current_status = "renamed"
            continue
        if raw_line.startswith("Binary files ") or raw_line == "GIT binary patch":
            current_binary = True
            continue
        if raw_line.startswith("--- "):
            src = raw_line[4:].strip()
            if src == "/dev/null":
                current_status = "added"
                current_old_path = None
            else:
                current_old_path = _unquote_git_path(src)
            continue
        if raw_line.startswith("+++ "):
            dst = raw_line[4:].strip()
            if dst == "/dev/null":
                current_status = "deleted"
            else:
                current_new_path = _unquote_git_path(dst)
            continue

        hunk_match = _HUNK_HEADER_RE.match(raw_line)
        if hunk_match:
            _flush_hunk()
            in_hunk = True
            hunk_old_start = int(hunk_match.group(1))
            hunk_old_count = int(hunk_match.group(2)) if hunk_match.group(2) is not None else 1
            hunk_new_start = int(hunk_match.group(3))
            hunk_new_count = int(hunk_match.group(4)) if hunk_match.group(4) is not None else 1
            hunk_new_line = hunk_new_start
            hunk_added = []
            continue

        if in_hunk:
            if raw_line.startswith("+"):
                hunk_added.append(hunk_new_line)
                hunk_new_line += 1
            elif raw_line.startswith(" "):
                hunk_new_line += 1
            elif raw_line.startswith("-"):
                pass
            elif raw_line.startswith("\\"):
                # "\ No newline at end of file"
                pass

    _flush_file()
    return files


def _run_git_bytes(args: list[str], *, cwd: Path | None = None) -> bytes:
    cmd = ["git", "-c", "core.quotepath=false", *args]
    try:
        proc = subprocess.run(
            cmd,
            cwd=str(cwd) if cwd is not None else None,
            capture_output=True,
            check=False,
        )
    except OSError as exc:
        raise GitError(f"Failed to execute git: {exc}") from exc

    if proc.returncode != 0:
        err_msg = proc.stderr.decode("utf-8", errors="replace").strip()
        raise GitError(f"git {' '.join(args)} failed (exit {proc.returncode}): {err_msg}")
    return proc.stdout


def get_git_root(cwd: Path | None = None) -> Path:
    """Return the top-level directory of the git repository containing ``cwd``."""
    out = _run_git_bytes(["rev-parse", "--show-toplevel"], cwd=cwd)
    return Path(out.decode("utf-8").strip()).resolve()


def get_git_head(cwd: Path | None = None) -> str:
    """Return the canonical 40-character ``HEAD`` commit SHA."""
    out = _run_git_bytes(["rev-parse", "HEAD"], cwd=cwd)
    return out.decode("utf-8").strip()


def resolve_git_ref(ref: str, *, cwd: Path | None = None) -> str:
    """Resolve a git ref/revision to its canonical 40-character commit SHA."""
    out = _run_git_bytes(["rev-parse", "--verify", f"{ref}^{{commit}}"], cwd=cwd)
    return out.decode("utf-8").strip()


def is_dirty_tree(cwd: Path | None = None) -> bool:
    """Return True if the working tree has staged, unstaged, or untracked changes."""
    out = _run_git_bytes(["status", "--porcelain", "--untracked-files=normal"], cwd=cwd)
    return bool(out.strip())


def run_git_diff(
    *,
    revspec: str | None = None,
    staged: bool = False,
    cwd: Path | None = None,
) -> list[FileDiff]:
    """Run ``git diff`` and parse unified hunks into ``FileDiff`` objects."""
    if staged and revspec is not None:
        raise GitError("Cannot specify both staged=True and a diff revspec.")

    args = ["diff", "--unified=0", "--no-color", "--no-ext-diff"]
    if staged:
        args.append("--cached")
    elif revspec is not None:
        args.append(revspec)
    else:
        args.append("HEAD")

    raw = _run_git_bytes(args, cwd=cwd)
    return parse_unified_diff(raw.decode("utf-8", errors="replace"))


def get_canonical_diff_bytes(
    *,
    base_sha: str | None = None,
    cwd: Path | None = None,
) -> bytes:
    """Return canonical raw ``git diff --binary`` bytes for SHA-256 tamper verification.

    When ``base_sha`` is provided, diffs ``base_sha`` directly against the current working
    tree (covering committed, staged, and unstaged tracked modifications). Otherwise diffs
    ``HEAD`` against the working tree (covering staged and unstaged tracked changes).
    """
    target = base_sha if base_sha is not None else "HEAD"
    return _run_git_bytes(
        ["diff", "--binary", "--no-color", "--no-ext-diff", target],
        cwd=cwd,
    )


def read_staged_file_text(rel_path: str, *, cwd: Path | None = None) -> str | None:
    """Read staged index content (``git show :path``) for accurate ``--staged`` analysis."""
    try:
        raw = _run_git_bytes(["show", f":{rel_path}"], cwd=cwd)
    except GitError:
        return None
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return None


def read_git_rev_file_text(
    rev: str,
    rel_path: str,
    *,
    cwd: Path | None = None,
) -> str | None:
    """Read file content at a specific git revision (``git show <rev>:<path>``)."""
    try:
        raw = _run_git_bytes(["show", f"{rev}:{rel_path}"], cwd=cwd)
    except GitError:
        return None
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return None


def extract_diff_target_rev(revspec: str) -> str | None:
    """Return the target commit rev for range revspecs like ``main...HEAD`` or ``A..B``.

    Returns ``None`` when ``revspec`` compares a single commit against the working tree.
    """
    if "..." in revspec:
        _, rhs = revspec.split("...", 1)
        return rhs.strip() or "HEAD"
    if ".." in revspec:
        _, rhs = revspec.split("..", 1)
        return rhs.strip() or "HEAD"
    return None
