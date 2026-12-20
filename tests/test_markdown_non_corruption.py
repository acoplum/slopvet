"""Rigorous Markdown non-corruption tests on realistic README fixtures."""

from __future__ import annotations

from pathlib import Path

from slopvet.detector import ProseDetector
from slopvet.sanitizer import ProseSanitizer

REALISTIC_README = """---
title: "Delve into SlopVet"
description: "In today's fast-paced world — keep YAML quotes & spacing  intact"
url: https://example.com/delve-into/paradigm-shift
---

# Project Overview

[![CI](https://img.shields.io/badge/ci-green.svg)](https://github.com/acoplum/slopvet)

It is important to note that teams delve into a myriad of checks\u200b when reviewing diffs.
See [delve into our guide](https://example.com/delve-into/guide_(v2)) and `delve into` carefully.

## Installation

```python
# In today's fast-paced world, keep code untouched!
def delve_into(msg: str = "a testament to  exact   spacing") -> str:
    quote = "\u201ccurly quotes inside code stay untouched\u201d"
    return f"{msg}: {quote}"
```

~~~bash
# Tilde fences also stay byte-for-byte identical
echo "paradigm shift  and  cutting-edge"
~~~

## Nested List & Table

- Parent item with `seamlessly integrate`
  - Child item referencing src/delve_into/holistic_approach.py
    - Deep item referencing https://example.com/ever-evolving/docs.html
- Second parent where we delve into diagnostics.

| Flag | Example | Notes |
| --- | --- | --- |
| `--format` | `sarif` | Emits SARIF 2.1.0 |
| `--lang` | `en` | Also supports `pt` |

[ref-guide]: https://example.com/treasure-trove-of-docs
"""


def test_clean_preserves_yaml_frontmatter_byte_for_byte() -> None:
    cleaned = ProseSanitizer(lang="en").clean(REALISTIC_README).cleaned_text
    expected_frontmatter = REALISTIC_README.split("---\n\n", 1)[0] + "---\n"
    assert cleaned.startswith(expected_frontmatter)


def test_clean_preserves_backtick_and_tilde_code_fences_verbatim() -> None:
    cleaned = ProseSanitizer(lang="en").clean(REALISTIC_README).cleaned_text
    py_block = (
        "```python\n"
        "# In today's fast-paced world, keep code untouched!\n"
        'def delve_into(msg: str = "a testament to  exact   spacing") -> str:\n'
        '    quote = "\u201ccurly quotes inside code stay untouched\u201d"\n'
        '    return f"{msg}: {quote}"\n'
        "```"
    )
    bash_block = (
        "~~~bash\n"
        "# Tilde fences also stay byte-for-byte identical\n"
        'echo "paradigm shift  and  cutting-edge"\n'
        "~~~"
    )
    assert py_block in cleaned
    assert bash_block in cleaned


def test_clean_preserves_inline_code_urls_link_targets_and_file_paths() -> None:
    cleaned = ProseSanitizer(lang="en").clean(REALISTIC_README).cleaned_text
    assert "`delve into`" in cleaned
    assert "`seamlessly integrate`" in cleaned
    assert "https://example.com/delve-into/guide_(v2)" in cleaned
    assert "https://img.shields.io/badge/ci-green.svg" in cleaned
    assert "https://github.com/acoplum/slopvet" in cleaned
    assert "src/delve_into/holistic_approach.py" in cleaned
    assert "https://example.com/ever-evolving/docs.html" in cleaned
    assert "[ref-guide]: https://example.com/treasure-trove-of-docs" in cleaned


def test_clean_still_cleans_prose_and_link_labels_safely() -> None:
    result = ProseSanitizer(lang="en").clean(REALISTIC_README)
    cleaned = result.cleaned_text
    assert "\u200b" not in cleaned
    assert "It is important to note that" not in cleaned
    assert "Teams explore many checks when reviewing diffs." in cleaned
    assert "[explore our guide](https://example.com/delve-into/guide_(v2))" in cleaned
    assert "- Second parent where we explore diagnostics." in cleaned
    assert result.invisible_removed == 1
    assert result.slop_replaced >= 4


def test_clean_preserves_nested_markdown_list_indentation_and_tables() -> None:
    cleaned = ProseSanitizer(lang="en").clean(REALISTIC_README).cleaned_text
    assert "  - Child item referencing src/delve_into/holistic_approach.py\n" in cleaned
    assert "    - Deep item referencing https://example.com/ever-evolving/docs.html\n" in cleaned
    assert "| `--format` | `sarif` | Emits SARIF 2.1.0 |" in cleaned


def test_clean_preserves_space_around_inline_code_after_edit() -> None:
    text = "Run `slopvet check` to delve into `src/app.py` quickly.\n"
    cleaned = ProseSanitizer(lang="en").clean(text).cleaned_text
    assert cleaned == "Run `slopvet check` to explore `src/app.py` quickly.\n"


def test_clean_removes_leading_filler_before_inline_code_without_stray_space() -> None:
    text = "It is important to note that `slopvet` runs offline.\n"
    cleaned = ProseSanitizer(lang="en").clean(text).cleaned_text
    assert cleaned == "`slopvet` runs offline.\n"


def test_clean_strips_trojan_source_in_code_fence_without_corrupting_code() -> None:
    text = (
        "```python\n"
        "def verify():\n"
        "    # admin\u202e check\n"
        '    return "delve into"\n'
        "```\n"
    )
    detector = ProseDetector(lang="en")
    before = detector.analyze(text, file_path="snippet.md")
    assert before.has_blocking_findings is True

    cleaned = ProseSanitizer(lang="en").clean(text).cleaned_text
    assert "\u202e" not in cleaned
    assert '    return "delve into"\n' in cleaned

    after = detector.analyze(cleaned, file_path="snippet.md")
    assert after.has_blocking_findings is False
    assert after.slop_count == 0


def test_dogfood_repository_readme_passes_and_keeps_code_fences_intact() -> None:
    repo_root = Path(__file__).resolve().parents[1]
    readme_text = (repo_root / "README.md").read_text(encoding="utf-8")

    detector = ProseDetector(lang="en")
    analysis = detector.analyze(readme_text, file_path="README.md", fail_above=30.0)
    assert analysis.has_blocking_findings is False
    assert analysis.synthetic_score <= 30.0
    assert analysis.slop_count == 0

    cleaned = ProseSanitizer(lang="en").clean(readme_text).cleaned_text
    assert "In today's fast-paced digital landscape, this seamless refactor" in cleaned
    assert (
        "uvx --from git+https://github.com/acoplum/slopvet@v0.2.0 "
        "slopvet check --diff main...HEAD" in cleaned
    )
