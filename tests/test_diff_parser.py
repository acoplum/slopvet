"""Unit and git integration tests for unified diff parsing."""

from __future__ import annotations

import subprocess
from pathlib import Path

from slopvet.diff_parser import (
    extract_diff_target_rev,
    parse_unified_diff,
    run_git_diff,
)


def _git(repo: Path, *args: str) -> str:
    proc = subprocess.run(
        ["git", *args],
        cwd=str(repo),
        capture_output=True,
        text=True,
        check=True,
    )
    return proc.stdout


def test_parse_unified_diff_zero_and_three_context_hunks() -> None:
    diff_text = """diff --git a/src/app.py b/src/app.py
index 1111111..2222222 100644
--- a/src/app.py
+++ b/src/app.py
@@ -10,3 +10,5 @@ def existing():
 context_line_10
-removed_line
+added_line_11
+added_line_12
 context_line_13
+added_line_14
@@ -30,0 +33,2 @@ def footer():
+footer_33
+footer_34
diff --git a/old_name.ts b/new_name.ts
similarity index 90%
rename from old_name.ts
rename to new_name.ts
--- a/old_name.ts
+++ b/new_name.ts
@@ -1,1 +1,2 @@
 export const a = 1;
+export const b = 2;
diff --git a/deleted.py b/deleted.py
deleted file mode 100644
--- a/deleted.py
+++ /dev/null
@@ -1,2 +0,0 @@
-x = 1
-y = 2
diff --git a/logo.png b/logo.png
new file mode 100644
Binary files /dev/null and b/logo.png differ
"""
    parsed = parse_unified_diff(diff_text)
    assert len(parsed) == 4

    app = parsed[0]
    assert app.path == "src/app.py"
    assert app.status == "modified"
    assert not app.is_binary
    assert app.added_lines == frozenset({11, 12, 14, 33, 34})
    assert len(app.hunks) == 2

    renamed = parsed[1]
    assert renamed.path == "new_name.ts"
    assert renamed.old_path == "old_name.ts"
    assert renamed.status == "renamed"
    assert renamed.added_lines == frozenset({2})

    deleted = parsed[2]
    assert deleted.status == "deleted"
    assert deleted.added_lines == frozenset()

    binary = parsed[3]
    assert binary.path == "logo.png"
    assert binary.is_binary is True


def test_extract_diff_target_rev() -> None:
    assert extract_diff_target_rev("main...HEAD") == "HEAD"
    assert extract_diff_target_rev("origin/main..feature") == "feature"
    assert extract_diff_target_rev("main..") == "HEAD"
    assert extract_diff_target_rev("main") is None


def test_run_git_diff_revspec_and_staged(tmp_path: Path) -> None:
    _git(tmp_path, "init", "-b", "main")
    _git(tmp_path, "config", "user.name", "Test Dev")
    _git(tmp_path, "config", "user.email", "dev@example.com")

    f = tmp_path / "calc.py"
    f.write_text("def add(a: int, b: int) -> int:\n    return a + b\n", encoding="utf-8")
    _git(tmp_path, "add", "calc.py")
    _git(tmp_path, "commit", "-m", "initial")

    _git(tmp_path, "checkout", "-b", "feat/sub")
    f.write_text(
        "def add(a: int, b: int) -> int:\n    return a + b\n\n"
        "def sub(a: int, b: int) -> int:\n    return a - b\n",
        encoding="utf-8",
    )
    _git(tmp_path, "add", "calc.py")
    _git(tmp_path, "commit", "-m", "add sub")

    rev_diffs = run_git_diff(revspec="main...HEAD", cwd=tmp_path)
    assert len(rev_diffs) == 1
    assert rev_diffs[0].path == "calc.py"
    assert 4 in rev_diffs[0].added_lines
    assert 5 in rev_diffs[0].added_lines
    assert 1 not in rev_diffs[0].added_lines

    # Stage an additional line and verify --staged
    f.write_text(
        f.read_text(encoding="utf-8") + "\ndef mul(a: int, b: int) -> int:\n    return a * b\n",
        encoding="utf-8",
    )
    _git(tmp_path, "add", "calc.py")
    staged_diffs = run_git_diff(staged=True, cwd=tmp_path)
    assert len(staged_diffs) == 1
    assert 7 in staged_diffs[0].added_lines
    assert 8 in staged_diffs[0].added_lines
    assert 4 not in staged_diffs[0].added_lines
