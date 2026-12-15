"""Unit tests for linear Markdown masking and exact offset preservation."""

from __future__ import annotations

import pytest

from slopvet.markdown_mask import LineIndex, mask_markdown


def _assert_mask_invariants(text: str) -> None:
    doc = mask_markdown(text)
    assert len(doc.masked) == len(text)
    for idx, ch in enumerate(text):
        if ch in ("\n", "\r"):
            assert doc.masked[idx] == ch


def test_empty_text() -> None:
    doc = mask_markdown("")
    assert doc.masked == ""
    assert doc.spans == ()


def test_yaml_frontmatter_masked_and_newlines_preserved() -> None:
    text = (
        "---\n"
        "title: Delve into today's fast-paced world\n"
        "tags: [ai, lint]\n"
        "---\n"
        "Plain prose here.\n"
    )
    _assert_mask_invariants(text)
    doc = mask_markdown(text)
    assert len(doc.spans) == 1
    assert doc.spans[0].kind == "frontmatter"
    assert "Delve" not in doc.masked
    assert "Plain prose here." in doc.masked


def test_yaml_frontmatter_with_dot_closer_and_bom() -> None:
    text = "\ufeff---\ntitle: Test\n...\nBody line.\n"
    _assert_mask_invariants(text)
    doc = mask_markdown(text)
    assert any(s.kind == "frontmatter" and s.start == 1 for s in doc.spans)
    assert "title:" not in doc.masked
    assert "Body line." in doc.masked


def test_unclosed_dashes_not_treated_as_frontmatter() -> None:
    text = "---\nThis is a thematic break, not frontmatter.\n"
    _assert_mask_invariants(text)
    doc = mask_markdown(text)
    assert all(s.kind != "frontmatter" for s in doc.spans)
    assert "thematic break" in doc.masked


def test_fenced_code_backticks_and_tildes() -> None:
    text = (
        "Intro prose.\n"
        "```python\n"
        "# delve into crucial role\n"
        "x = 1\n"
        "```\n"
        "Middle prose.\n"
        "~~~bash\n"
        "echo 'in conclusion'\n"
        "~~~\n"
        "End prose.\n"
    )
    _assert_mask_invariants(text)
    doc = mask_markdown(text)
    fenced = [s for s in doc.spans if s.kind == "fenced_code"]
    assert len(fenced) == 2
    assert "delve into" not in doc.masked
    assert "in conclusion" not in doc.masked
    assert "Intro prose." in doc.masked
    assert "Middle prose." in doc.masked
    assert "End prose." in doc.masked


def test_four_backtick_fence_contains_triple_backticks() -> None:
    text = (
        "Before.\n"
        "````markdown\n"
        "```python\n"
        "print('delve into')\n"
        "```\n"
        "````\n"
        "After.\n"
    )
    _assert_mask_invariants(text)
    doc = mask_markdown(text)
    fenced = [s for s in doc.spans if s.kind == "fenced_code"]
    assert len(fenced) == 1
    assert "delve into" not in doc.masked
    assert "After." in doc.masked


def test_inline_triple_backticks_not_confused_with_fenced_block() -> None:
    text = "```inline delve into``` followed by real prose.\n"
    _assert_mask_invariants(text)
    doc = mask_markdown(text)
    assert [s.kind for s in doc.spans] == ["inline_code"]
    assert "inline delve into" not in doc.masked
    assert "followed by real prose." in doc.masked


def test_inline_code_single_and_double_backticks() -> None:
    text = "Run `delve into` or ``use `crucial role` safely`` now.\n"
    _assert_mask_invariants(text)
    doc = mask_markdown(text)
    assert [s.kind for s in doc.spans] == ["inline_code", "inline_code"]
    assert "delve into" not in doc.masked
    assert "crucial role" not in doc.masked
    assert "Run" in doc.masked and "now." in doc.masked


def test_unclosed_backtick_does_not_mask_rest_of_document() -> None:
    text = "Dangling `backtick here.\n\nWe still catch delve into later.\n"
    _assert_mask_invariants(text)
    doc = mask_markdown(text)
    assert doc.spans == ()
    assert "delve into" in doc.masked


def test_markdown_link_masks_url_but_preserves_label() -> None:
    text = "Read [delve into docs](https://example.com/delve-into/guide) today.\n"
    _assert_mask_invariants(text)
    doc = mask_markdown(text)
    assert len(doc.spans) == 1
    assert doc.spans[0].kind == "markdown_link_url"
    assert "delve into docs" in doc.masked
    assert "https://example.com" not in doc.masked


def test_markdown_link_balanced_parens_and_angle_brackets() -> None:
    text = (
        "See [Wiki](https://en.wikipedia.org/wiki/Foo_(bar)) and "
        "[Local](<docs/my guide/file.md>).\n"
    )
    _assert_mask_invariants(text)
    doc = mask_markdown(text)
    link_spans = [s for s in doc.spans if s.kind == "markdown_link_url"]
    assert len(link_spans) == 2
    assert text[link_spans[0].start : link_spans[0].end] == (
        "https://en.wikipedia.org/wiki/Foo_(bar)"
    )
    assert text[link_spans[1].start : link_spans[1].end] == "<docs/my guide/file.md>"


def test_nested_badge_link_masks_both_urls() -> None:
    text = "[![CI](https://img.shields.io/badge/ci-green.svg)](https://github.com/acoplum/slopvet)\n"
    _assert_mask_invariants(text)
    doc = mask_markdown(text)
    link_spans = [s for s in doc.spans if s.kind == "markdown_link_url"]
    assert len(link_spans) == 2
    assert "img.shields.io" not in doc.masked
    assert "github.com" not in doc.masked


def test_reference_link_definition_masked() -> None:
    text = "[guide]: https://example.com/delve-into\nBody.\n"
    _assert_mask_invariants(text)
    doc = mask_markdown(text)
    assert len(doc.spans) == 1
    assert doc.spans[0].kind == "markdown_link_url"
    assert "https://example.com/delve-into" not in doc.masked


def test_bare_urls_keep_trailing_sentence_punctuation() -> None:
    text = "Visit https://example.com/delve-into. Next sentence.\n"
    _assert_mask_invariants(text)
    doc = mask_markdown(text)
    assert len(doc.spans) == 1
    assert doc.spans[0].kind == "url"
    assert text[doc.spans[0].start : doc.spans[0].end] == "https://example.com/delve-into"
    assert ". Next sentence." in doc.masked


@pytest.mark.parametrize(
    "path_token",
    [
        "./scripts/check.sh",
        "../docs/guide.md",
        "/usr/local/bin/slopvet",
        "~/config/settings.yaml",
        "src/slopvet/cli.py",
        ".github/workflows/ci.yml",
        "rules/en.yaml",
        r"C:\repo\slopvet\cli.py",
    ],
)
def test_file_paths_are_masked(path_token: str) -> None:
    text = f"Edit {path_token} before committing.\n"
    _assert_mask_invariants(text)
    doc = mask_markdown(text)
    assert any(s.kind == "file_path" for s in doc.spans)
    assert path_token not in doc.masked


@pytest.mark.parametrize(
    "prose_token",
    ["and/or", "CI/CD", "input/output", "yes/no", "12/14/2026", "0/1/2"],
)
def test_prose_slash_tokens_not_falsely_masked_as_paths(prose_token: str) -> None:
    text = f"Check {prose_token} behavior.\n"
    _assert_mask_invariants(text)
    doc = mask_markdown(text)
    assert doc.spans == ()
    assert prose_token in doc.masked


def test_crlf_line_endings_preserve_exact_offsets() -> None:
    text = "---\r\ntitle: test\r\n---\r\nLine four has delve into here.\r\n"
    _assert_mask_invariants(text)
    doc = mask_markdown(text)
    pos = doc.masked.index("delve into")
    line, col = LineIndex(text).offset_to_line_col(pos)
    assert (line, col) == (4, 15)


def test_span_kind_at_lookup() -> None:
    text = "Run `cmd` on src/app.py now.\n"
    doc = mask_markdown(text)
    assert doc.span_kind_at(0) is None
    assert doc.span_kind_at(text.index("cmd")) == "inline_code"
    assert doc.span_kind_at(text.index("src/app.py")) == "file_path"
