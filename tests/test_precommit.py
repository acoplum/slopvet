"""Schema and command-invocation tests for ``.pre-commit-hooks.yaml``."""

from __future__ import annotations

import shlex
import subprocess
import sys
from pathlib import Path

import yaml

REPO_ROOT = Path(__file__).resolve().parent.parent
HOOKS_PATH = REPO_ROOT / ".pre-commit-hooks.yaml"

_ALLOWED_PRECOMMIT_KEYS: frozenset[str] = frozenset(
    {
        "id",
        "name",
        "description",
        "entry",
        "language",
        "files",
        "exclude",
        "types",
        "types_or",
        "exclude_types",
        "always_run",
        "fail_fast",
        "pass_filenames",
        "require_serial",
        "stages",
        "args",
        "minimum_pre_commit_version",
        "verbose",
    }
)


def _git(repo: Path, *args: str) -> None:
    subprocess.run(
        ["git", *args],
        cwd=str(repo),
        capture_output=True,
        text=True,
        shell=False,
        check=True,
    )


def _invoke_hook_entry(
    entry: str,
    extra_args: list[str],
    *,
    cwd: Path,
) -> subprocess.CompletedProcess[str]:
    tokens = shlex.split(entry)
    assert tokens[0] == "slopvet"
    argv = [sys.executable, "-m", "slopvet", *tokens[1:], *extra_args]
    return subprocess.run(
        argv,
        cwd=str(cwd),
        capture_output=True,
        text=True,
        shell=False,
        check=False,
    )


def test_precommit_hooks_yaml_schema() -> None:
    assert HOOKS_PATH.is_file(), ".pre-commit-hooks.yaml must exist at repo root"
    raw = yaml.safe_load(HOOKS_PATH.read_text(encoding="utf-8"))
    assert isinstance(raw, list) and len(raw) == 2

    by_id: dict[str, dict[str, object]] = {}
    for hook in raw:
        assert isinstance(hook, dict)
        unknown_keys = set(hook.keys()) - _ALLOWED_PRECOMMIT_KEYS
        assert not unknown_keys, f"Unexpected pre-commit hook key(s): {unknown_keys}"
        for req_key in ("id", "name", "entry", "language"):
            assert isinstance(hook.get(req_key), str) and str(hook[req_key]).strip()
        assert hook["language"] == "python"
        by_id[str(hook["id"])] = hook

    assert set(by_id.keys()) == {"slopvet-diff", "slopvet-docs"}

    diff_hook = by_id["slopvet-diff"]
    assert diff_hook["entry"] == "slopvet check --staged"
    assert diff_hook["pass_filenames"] is False
    assert diff_hook["stages"] == ["pre-commit"]

    docs_hook = by_id["slopvet-docs"]
    assert docs_hook["entry"] == "slopvet check"
    assert docs_hook["types"] == ["markdown"]


def test_precommit_slopvet_diff_hook_execution(tmp_path: Path) -> None:
    hooks = {h["id"]: h for h in yaml.safe_load(HOOKS_PATH.read_text(encoding="utf-8"))}
    entry = str(hooks["slopvet-diff"]["entry"])

    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.name", "SlopVet Tester")
    _git(repo, "config", "user.email", "tester@example.com")
    (repo / "app.py").write_text("def double(x: int) -> int:\n    return x * 2\n", encoding="utf-8")
    _git(repo, "add", "app.py")
    _git(repo, "commit", "-m", "Initial commit")

    # Clean staged change passes with exit code 0.
    (repo / "app.py").write_text(
        "def double(x: int) -> int:\n    return x * 2\n\n"
        "def triple(x: int) -> int:\n    return x * 3\n",
        encoding="utf-8",
    )
    _git(repo, "add", "app.py")
    clean_proc = _invoke_hook_entry(entry, [], cwd=repo)
    assert clean_proc.returncode == 0
    assert "exit 0" in clean_proc.stdout

    # Sloppy staged change (SV003 silent catch) fails with exit code 1.
    (repo / "app.py").write_text(
        "def parse(raw: str) -> int:\n"
        "    try:\n"
        "        return int(raw)\n"
        "    except Exception:\n"
        "        pass\n"
        "    return 0\n",
        encoding="utf-8",
    )
    _git(repo, "add", "app.py")
    bad_proc = _invoke_hook_entry(entry, [], cwd=repo)
    assert bad_proc.returncode == 1
    assert "SV003" in bad_proc.stdout


def test_precommit_slopvet_docs_hook_execution(tmp_path: Path) -> None:
    hooks = {h["id"]: h for h in yaml.safe_load(HOOKS_PATH.read_text(encoding="utf-8"))}
    entry = str(hooks["slopvet-docs"]["entry"])

    clean_md = tmp_path / "CLEAN.md"
    clean_md.write_text(
        "# Architecture\n\nRun pytest locally and verify exit codes.\n",
        encoding="utf-8",
    )

    ok_proc = _invoke_hook_entry(entry, [str(clean_md)], cwd=tmp_path)
    assert ok_proc.returncode == 0
    assert "OK" in ok_proc.stdout

    bad_md = tmp_path / "SLOP.md"
    bad_md.write_text(
        "In today's fast-paced digital landscape, it is important to note that we delve into "
        "a paradigm shift\u202e.\n",
        encoding="utf-8",
    )

    fail_proc = _invoke_hook_entry(entry, [str(bad_md)], cwd=tmp_path)
    assert fail_proc.returncode == 1
    assert "SV006" in fail_proc.stdout
