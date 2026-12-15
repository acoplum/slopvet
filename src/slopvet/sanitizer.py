"""Deterministic Markdown-safe sanitizer for invisible chars, typography, and cliches.

Prose detection layer originated from acoplum/fatuus Layer 0 (Apache-2.0).
"""

from __future__ import annotations

import re

from .markdown_mask import mask_markdown
from .models import CleanResult, RulePack
from .rules import load_rule_pack
from .unicode_tables import (
    LINE_SEPARATOR_CHARS,
    SPACE_LOOKALIKE_CHARS,
    TYPOGRAPHIC_REPLACEMENTS,
    VARIATION_SELECTORS,
    ZERO_WIDTH_CHARS,
    is_emoji_base,
)

_SENTENCE_END_CHARS = frozenset(".!?\n")
_INLINE_MULTI_SPACE_RE = re.compile(r"(?<=\S) {2,}")
_SPACE_BEFORE_PUNCT_RE = re.compile(r" +([,.!?;:])")
_DUPLICATE_COMMA_RE = re.compile(r",\s*,")


class ProseSanitizer:
    """Deterministic sanitizer that cleans prose without corrupting Markdown code/URLs."""

    def __init__(self, lang: str = "en", rule_pack: RulePack | None = None) -> None:
        self.rule_pack = rule_pack if rule_pack is not None else load_rule_pack(lang)
        self.lang = self.rule_pack.lang

    def remove_invisible_chars(
        self,
        text: str,
        *,
        prev_char: str | None = None,
    ) -> tuple[str, int]:
        """Remove invisible, zero-width, bidirectional, and stray variation-selector chars.

        Variation selectors immediately following an emoji base are preserved.
        """
        count = 0
        cleaned: list[str] = []
        last_char = prev_char
        for char in text:
            if char in ZERO_WIDTH_CHARS or (
                char in VARIATION_SELECTORS
                and not (last_char is not None and is_emoji_base(last_char))
            ):
                count += 1
            else:
                cleaned.append(char)
                last_char = char
        return "".join(cleaned), count

    def normalize_typography(self, text: str) -> tuple[str, int]:
        """Normalize space lookalikes, Unicode line separators, curly quotes, and ellipses."""
        count = 0
        cleaned: list[str] = []
        for char in text:
            if char in SPACE_LOOKALIKE_CHARS:
                cleaned.append(" ")
                count += 1
            elif char in LINE_SEPARATOR_CHARS:
                cleaned.append("\n")
                count += 1
            elif char in TYPOGRAPHIC_REPLACEMENTS:
                cleaned.append(TYPOGRAPHIC_REPLACEMENTS[char])
                count += 1
            else:
                cleaned.append(char)
        return "".join(cleaned), count

    @staticmethod
    def _apply_pattern(
        text: str,
        regex: re.Pattern[str],
        replacement: str,
    ) -> tuple[str, list[int], int]:
        """Apply a regex replacement and record output offsets of each edit."""
        parts: list[str] = []
        positions: list[int] = []
        out_len = 0
        last = 0
        made = 0
        for match in regex.finditer(text):
            head = text[last : match.start()]
            parts.append(head)
            out_len += len(head)
            positions.append(out_len)
            expanded = match.expand(replacement)
            parts.append(expanded)
            out_len += len(expanded)
            last = match.end()
            made += 1
        if made == 0:
            return text, positions, 0
        parts.append(text[last:])
        return "".join(parts), positions, made

    @staticmethod
    def _capitalize_at(
        text: str,
        positions: list[int],
        *,
        allow_start_of_chunk: bool = True,
    ) -> str:
        """Capitalize fully lowercase sentence-initial words at edit sites.

        Mixed-case identifiers and product names (e.g., ``iPhone``, ``macOS``)
        are left untouched.
        """
        chars = list(text)
        n = len(chars)
        for pos in positions:
            i = pos
            while i < n and chars[i] in " \t":
                i += 1
            if i >= n or not chars[i].islower():
                continue
            j = pos - 1
            while j >= 0 and chars[j] in " \t":
                j -= 1
            if j < 0 and not allow_start_of_chunk:
                continue
            if j >= 0 and chars[j] not in _SENTENCE_END_CHARS:
                continue
            word_end = i
            while word_end < n and chars[word_end].isalpha():
                word_end += 1
            word = "".join(chars[i:word_end])
            if word == word.lower():
                chars[i] = chars[i].upper()
        return "".join(chars)

    def _deslop_chunk(
        self,
        chunk: str,
        *,
        at_line_start: bool,
        preceded_by_protected: bool,
        followed_by_protected: bool,
    ) -> tuple[str, int]:
        """Apply declarative slop replacements to a single unmasked prose chunk safely."""
        cleaned = chunk
        lower_cleaned = cleaned.lower()
        replacements_made = 0
        edited_lines: set[int] = set()

        for rule in self.rule_pack.replacement_rules:
            if rule.required_literals and not all(
                lit in lower_cleaned for lit in rule.required_literals
            ):
                continue
            cleaned, positions, made = self._apply_pattern(
                cleaned, rule.compiled, rule.replacement
            )
            if made:
                replacements_made += made
                for pos in positions:
                    edited_lines.add(cleaned.count("\n", 0, pos))
                cleaned = self._capitalize_at(
                    cleaned,
                    positions,
                    allow_start_of_chunk=at_line_start,
                )
                lower_cleaned = cleaned.lower()

        if replacements_made == 0:
            return cleaned, 0

        # Clean up spacing ONLY on lines that actually had a replacement, preserving
        # Markdown indentation (nested lists, blockquotes) and inter-span spaces.
        orig_lines = chunk.splitlines(keepends=True)
        new_lines = cleaned.splitlines(keepends=True)
        fixed_lines: list[str] = []

        for idx, line in enumerate(new_lines):
            if idx not in edited_lines:
                fixed_lines.append(line)
                continue

            # Preserve trailing newline ending (\n or \r\n).
            if line.endswith("\r\n"):
                body, ending = line[:-2], "\r\n"
            elif line.endswith("\n"):
                body, ending = line[:-1], "\n"
            else:
                body, ending = line, ""

            # Preserve original leading indentation if the line was indented before editing.
            orig_body = orig_lines[idx].rstrip("\r\n") if idx < len(orig_lines) else ""
            orig_indent_len = len(orig_body) - len(orig_body.lstrip(" \t"))
            orig_indent = orig_body[:orig_indent_len]

            # Preserve leading space at chunk start if chunk follows a protected span (e.g. `code`).
            keep_chunk_lead_space = (
                idx == 0 and preceded_by_protected and body.startswith(" ")
            )

            body = _INLINE_MULTI_SPACE_RE.sub(" ", body)
            body = _SPACE_BEFORE_PUNCT_RE.sub(r"\1", body)
            body = _DUPLICATE_COMMA_RE.sub(",", body)

            if keep_chunk_lead_space:
                stripped_lead = body.lstrip(" ")
                body = f" {stripped_lead}" if stripped_lead else " "
            elif orig_indent:
                body = orig_indent + body.lstrip(" \t")
            else:
                # Line originally had no leading indent: trim any space left by a leading deletion.
                body = body.lstrip(" ")

            # If a deletion at the end of a line-start chunk left only spaces before inline code,
            # remove them so "`cmd` works" has no stray leading space.
            if (
                idx == len(new_lines) - 1
                and followed_by_protected
                and not preceded_by_protected
                and body == ""
                and ending == ""
            ):
                body = ""

            fixed_lines.append(body + ending)

        return "".join(fixed_lines), replacements_made

    def deslop_text(self, text: str) -> tuple[str, int]:
        """Replace obvious AI cliches in plain or Markdown text while respecting protected spans."""
        masked_doc = mask_markdown(text)
        if not masked_doc.spans:
            return self._deslop_chunk(
                text,
                at_line_start=True,
                preceded_by_protected=False,
                followed_by_protected=False,
            )

        out_parts: list[str] = []
        total_replaced = 0
        cursor = 0
        n = len(text)

        for span in masked_doc.spans:
            if span.start > cursor:
                at_line_start = cursor == 0 or text[cursor - 1] == "\n"
                cleaned_chunk, made = self._deslop_chunk(
                    text[cursor : span.start],
                    at_line_start=at_line_start,
                    preceded_by_protected=cursor > 0 and not at_line_start,
                    followed_by_protected=True,
                )
                out_parts.append(cleaned_chunk)
                total_replaced += made
            out_parts.append(text[span.start : span.end])
            cursor = span.end

        if cursor < n:
            at_line_start = cursor == 0 or text[cursor - 1] == "\n"
            cleaned_chunk, made = self._deslop_chunk(
                text[cursor:n],
                at_line_start=at_line_start,
                preceded_by_protected=cursor > 0 and not at_line_start,
                followed_by_protected=False,
            )
            out_parts.append(cleaned_chunk)
            total_replaced += made

        return "".join(out_parts), total_replaced

    def clean(self, text: str) -> CleanResult:
        """Run full deterministic Markdown-safe sanitization.

        Guarantees:
        - Frontmatter, fenced code blocks, inline code, URLs, Markdown link destinations,
          and file paths are never altered by typography normalization or cliche rules.
        - Literal hidden/bidirectional Unicode characters (Trojan Source / watermarks)
          are stripped safely everywhere.
        """
        masked_doc = mask_markdown(text)
        if not masked_doc.spans:
            no_invisible, inv_count = self.remove_invisible_chars(text)
            normalized, typo_count = self.normalize_typography(no_invisible)
            deslopped, slop_count = self._deslop_chunk(
                normalized,
                at_line_start=True,
                preceded_by_protected=False,
                followed_by_protected=False,
            )
            return CleanResult(
                cleaned_text=deslopped,
                invisible_removed=inv_count,
                typography_normalized=typo_count,
                slop_replaced=slop_count,
                protected_spans_count=0,
            )

        out_parts: list[str] = []
        total_inv = 0
        total_typo = 0
        total_slop = 0
        cursor = 0
        n = len(text)

        for span in masked_doc.spans:
            if span.start > cursor:
                raw_chunk = text[cursor : span.start]
                prev_ch = text[cursor - 1] if cursor > 0 else None
                at_line_start = cursor == 0 or text[cursor - 1] == "\n"
                no_inv, inv_count = self.remove_invisible_chars(raw_chunk, prev_char=prev_ch)
                normalized, typo_count = self.normalize_typography(no_inv)
                deslopped, slop_count = self._deslop_chunk(
                    normalized,
                    at_line_start=at_line_start,
                    preceded_by_protected=cursor > 0 and not at_line_start,
                    followed_by_protected=True,
                )
                out_parts.append(deslopped)
                total_inv += inv_count
                total_typo += typo_count
                total_slop += slop_count

            # Protected span: strip ONLY literal invisible/bidi chars (if any); never touch
            # valid code, YAML frontmatter, quotes, spaces, ellipses, URLs, or file paths.
            raw_protected = text[span.start : span.end]
            prev_ch = text[span.start - 1] if span.start > 0 else None
            clean_protected, p_inv = self.remove_invisible_chars(
                raw_protected, prev_char=prev_ch
            )
            out_parts.append(clean_protected)
            total_inv += p_inv
            cursor = span.end

        if cursor < n:
            raw_chunk = text[cursor:n]
            prev_ch = text[cursor - 1] if cursor > 0 else None
            at_line_start = cursor == 0 or text[cursor - 1] == "\n"
            no_inv, inv_count = self.remove_invisible_chars(raw_chunk, prev_char=prev_ch)
            normalized, typo_count = self.normalize_typography(no_inv)
            deslopped, slop_count = self._deslop_chunk(
                normalized,
                at_line_start=at_line_start,
                preceded_by_protected=cursor > 0 and not at_line_start,
                followed_by_protected=False,
            )
            out_parts.append(deslopped)
            total_inv += inv_count
            total_typo += typo_count
            total_slop += slop_count

        return CleanResult(
            cleaned_text="".join(out_parts),
            invisible_removed=total_inv,
            typography_normalized=total_typo,
            slop_replaced=total_slop,
            protected_spans_count=len(masked_doc.spans),
        )
