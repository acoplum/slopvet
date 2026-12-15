"""Linear Markdown-aware masking scanner that preserves exact line and column offsets.

Before prose or cliche rules run, this scanner replaces protected regions with
same-length ASCII spaces while keeping ``\\n`` and ``\\r`` intact:
- YAML frontmatter (``--- ... ---``)
- Fenced code blocks (`` ``` `` and `` ~~~ ``)
- Inline code spans (`` `...` ``)
- Markdown link and image destinations (``[label](url)`` -> masks ``url``, keeps ``label``)
- Reference link definitions (``[id]: url``)
- Bare URLs (``https://...``, ``http://...``, ``ftp://...``, ``mailto:...``)
- POSIX and Windows file paths
"""

from __future__ import annotations

import re
from bisect import bisect_right

from .models import MaskedDocument, ProtectedSpan

# Bare URLs and autolink URLs (excludes quotes, angle brackets, whitespace, backticks)
_URL_RE = re.compile(
    r"(?:https?://|ftp://|mailto:)[^\s<>\"'`]+",
    re.IGNORECASE,
)

# Reference link definition: optional indent (0-3), [label]: destination
_REF_LINK_RE = re.compile(
    r"^[ ]{0,3}\[[^\]]+\]:[ \t]+(?:<([^>\n]+)>|([^\s<>]+))",
    re.MULTILINE,
)

# Explicit relative/home/absolute POSIX paths, multi-segment paths (containing at least
# one ASCII letter), single-slash paths with a file extension or dot-directory, and Windows paths.
_FILE_PATH_RE = re.compile(
    r"(?:"
    r"(?<![A-Za-z0-9_])(?:~|\.\.?)/[A-Za-z0-9._/@-]+"
    r"|(?<![A-Za-z0-9_:])/(?:[A-Za-z0-9._-]+/)+[A-Za-z0-9._-]*"
    r"|(?<![A-Za-z0-9_:])/[A-Za-z0-9._-]+\.[A-Za-z0-9]{1,10}"
    r"|(?<![A-Za-z0-9_./])(?=[A-Za-z0-9._/-]*[A-Za-z])[A-Za-z0-9._-]+(?:/[A-Za-z0-9._-]+){2,}"
    r"|(?<![A-Za-z0-9_./])\.[A-Za-z0-9_-]+/[A-Za-z0-9._-]+"
    r"|(?<![A-Za-z0-9_./])[A-Za-z0-9_-]+/[A-Za-z0-9._-]+\.[A-Za-z0-9]{1,10}"
    r"|(?<![A-Za-z0-9_])[A-Za-z]:\\[^\s\"'`<>|*?]*"
    r")"
)

_TRAILING_PUNCT = frozenset(".,;:!?")


class LineIndex:
    """Fast O(log L) mapping from 0-based character offsets to 1-based (line, column)."""

    __slots__ = ("_starts", "_length")

    def __init__(self, text: str) -> None:
        starts: list[int] = [0]
        pos = text.find("\n")
        while pos != -1:
            starts.append(pos + 1)
            pos = text.find("\n", pos + 1)
        self._starts = starts
        self._length = len(text)

    def offset_to_line_col(self, offset: int) -> tuple[int, int]:
        """Return 1-based ``(line, column)`` for a 0-based character offset."""
        clamped = max(0, min(offset, self._length))
        line_idx = bisect_right(self._starts, clamped) - 1
        line_start = self._starts[line_idx]
        return line_idx + 1, (clamped - line_start) + 1


def _strip_trailing_delimiters(text: str, start: int, end: int) -> int:
    """Trim sentence-ending punctuation and unmatched closing brackets from a URL/path match."""
    while end > start:
        ch = text[end - 1]
        if ch in _TRAILING_PUNCT:
            end -= 1
            continue
        if ch == ")":
            segment = text[start:end]
            if segment.count(")") > segment.count("("):
                end -= 1
                continue
        if ch == "]":
            segment = text[start:end]
            if segment.count("]") > segment.count("["):
                end -= 1
                continue
        if ch == "}":
            segment = text[start:end]
            if segment.count("}") > segment.count("{"):
                end -= 1
                continue
        break
    return end


def _scan_frontmatter(text: str) -> ProtectedSpan | None:
    """Detect YAML frontmatter at document start (with optional leading UTF-8 BOM)."""
    start = 1 if text.startswith("\ufeff") else 0
    if not text.startswith("---", start):
        return None
    first_nl = text.find("\n", start)
    if first_nl == -1:
        return None
    opening_rest = text[start + 3 : first_nl].rstrip("\r")
    if opening_rest.strip(" \t") != "":
        return None

    pos = first_nl + 1
    n = len(text)
    while pos < n:
        next_nl = text.find("\n", pos)
        line_end = n if next_nl == -1 else next_nl
        line = text[pos:line_end].rstrip("\r")
        stripped = line.rstrip(" \t")
        if stripped in ("---", "..."):
            span_end = line_end + 1 if next_nl != -1 else line_end
            return ProtectedSpan(start=start, end=span_end, kind="frontmatter")
        if next_nl == -1:
            break
        pos = next_nl + 1
    return None


def _match_fence_open(line: str) -> tuple[str, int, str] | None:
    """Parse an opening fenced code line, returning ``(fence_char, length, prefix)``."""
    # Allow optional leading spaces and optional blockquote prefix(es) like "> "
    i = 0
    n = len(line)
    while i < n and line[i] in " \t>":
        i += 1
    prefix = line[:i]
    if i >= n or line[i] not in ("`", "~"):
        return None
    fence_char = line[i]
    j = i
    while j < n and line[j] == fence_char:
        j += 1
    fence_len = j - i
    if fence_len < 3:
        return None
    info = line[j:]
    # Per CommonMark: info string for backtick fences cannot contain backticks.
    if fence_char == "`" and "`" in info:
        return None
    return fence_char, fence_len, prefix


def _is_fence_close(line: str, fence_char: str, min_len: int) -> bool:
    """Return True if ``line`` closes an active fenced code block."""
    i = 0
    n = len(line)
    while i < n and line[i] in " \t>":
        i += 1
    if i >= n or line[i] != fence_char:
        return False
    j = i
    while j < n and line[j] == fence_char:
        j += 1
    if j - i < min_len:
        return False
    return line[j:].strip(" \t") == ""


def _scan_fenced_code_blocks(text: str, start_offset: int) -> list[ProtectedSpan]:
    """Scan all fenced code blocks (`` ``` `` and `` ~~~ ``) starting at ``start_offset``."""
    spans: list[ProtectedSpan] = []
    pos = start_offset
    n = len(text)
    in_fence = False
    fence_char = ""
    fence_len = 0
    block_start = 0

    while pos < n:
        next_nl = text.find("\n", pos)
        line_end = n if next_nl == -1 else next_nl
        line = text[pos:line_end].rstrip("\r")

        if not in_fence:
            opened = _match_fence_open(line)
            if opened is not None:
                fence_char, fence_len, _ = opened
                in_fence = True
                block_start = pos
        elif _is_fence_close(line, fence_char, fence_len):
            span_end = line_end + 1 if next_nl != -1 else line_end
            spans.append(ProtectedSpan(start=block_start, end=span_end, kind="fenced_code"))
            in_fence = False

        if next_nl == -1:
            break
        pos = next_nl + 1

    if in_fence:
        spans.append(ProtectedSpan(start=block_start, end=n, kind="fenced_code"))

    return spans


def _scan_inline_code_and_links(text: str, seg_start: int, seg_end: int) -> list[ProtectedSpan]:
    """Single-pass linear scan for inline code spans and Markdown link destinations."""
    if text.find("`", seg_start, seg_end) == -1 and text.find("](", seg_start, seg_end) == -1:
        return []
    spans: list[ProtectedSpan] = []
    i = seg_start

    while i < seg_end:
        ch = text[i]

        # Inline code span: k backticks closed by exact k backticks before a blank line.
        if ch == "`":
            tick_start = i
            while i < seg_end and text[i] == "`":
                i += 1
            tick_len = i - tick_start

            # Search forward for matching run of exact length `tick_len`.
            j = i
            found_end = -1
            while j < seg_end:
                if text[j] == "\n":
                    # Stop at blank line (CommonMark paragraph boundary).
                    k = j + 1
                    while k < seg_end and text[k] in " \t\r":
                        k += 1
                    if k < seg_end and text[k] == "\n":
                        break
                    j += 1
                    continue
                if text[j] == "`":
                    close_start = j
                    while j < seg_end and text[j] == "`":
                        j += 1
                    if j - close_start == tick_len:
                        found_end = j
                        break
                    continue
                j += 1

            if found_end != -1:
                spans.append(ProtectedSpan(start=tick_start, end=found_end, kind="inline_code"))
                i = found_end
            continue

        # Markdown inline link or image destination: `](destination)`
        if ch == "]" and i + 1 < seg_end and text[i + 1] == "(":
            dest_start = i + 2
            while dest_start < seg_end and text[dest_start] in " \t":
                dest_start += 1
            if dest_start < seg_end and text[dest_start] == "<":
                close_angle = text.find(">", dest_start + 1, seg_end)
                nl_pos = text.find("\n", dest_start + 1, seg_end)
                if close_angle != -1 and (nl_pos == -1 or close_angle < nl_pos):
                    close_paren = text.find(")", close_angle + 1, seg_end)
                    if close_paren != -1 and (nl_pos == -1 or close_paren < nl_pos):
                        spans.append(
                            ProtectedSpan(
                                start=dest_start,
                                end=close_angle + 1,
                                kind="markdown_link_url",
                            )
                        )
                        i = close_paren + 1
                        continue
            else:
                j = dest_start
                paren_depth = 0
                dest_end = -1
                close_paren_pos = -1
                while j < seg_end:
                    c = text[j]
                    if c == "\n":
                        break
                    if c == "\\" and j + 1 < seg_end:
                        j += 2
                        continue
                    if c == "(":
                        paren_depth += 1
                    elif c == ")":
                        if paren_depth == 0:
                            if dest_end == -1:
                                dest_end = j
                            close_paren_pos = j
                            break
                        paren_depth -= 1
                    elif c in " \t" and paren_depth == 0 and dest_end == -1:
                        dest_end = j
                    j += 1

                if close_paren_pos != -1 and dest_end > dest_start:
                    spans.append(
                        ProtectedSpan(
                            start=dest_start,
                            end=dest_end,
                            kind="markdown_link_url",
                        )
                    )
                    i = close_paren_pos + 1
                    continue

        i += 1

    return spans


def _unmasked_gaps(total_len: int, spans: list[ProtectedSpan]) -> list[tuple[int, int]]:
    """Return sorted half-open unmasked intervals covering ``[0, total_len)``."""
    gaps: list[tuple[int, int]] = []
    cursor = 0
    for span in spans:
        if span.start > cursor:
            gaps.append((cursor, span.start))
        cursor = max(cursor, span.end)
    if cursor < total_len:
        gaps.append((cursor, total_len))
    return gaps


def _merge_spans(spans: list[ProtectedSpan]) -> tuple[ProtectedSpan, ...]:
    """Sort spans by start offset and drop/merge any overlaps deterministically."""
    if not spans:
        return ()
    ordered = sorted(spans, key=lambda s: (s.start, -(s.end - s.start)))
    merged: list[ProtectedSpan] = []
    for span in ordered:
        if span.end <= span.start:
            continue
        if not merged or span.start >= merged[-1].end:
            merged.append(span)
        elif span.end > merged[-1].end:
            prev = merged[-1]
            merged[-1] = ProtectedSpan(start=prev.start, end=span.end, kind=prev.kind)
    return tuple(merged)


def _apply_mask(text: str, spans: tuple[ProtectedSpan, ...]) -> str:
    """Replace non-newline characters inside ``spans`` with same-length spaces."""
    if not spans:
        return text
    parts: list[str] = []
    cursor = 0
    for span in spans:
        if span.start > cursor:
            parts.append(text[cursor : span.start])
        segment = text[span.start : span.end]
        if "\n" not in segment and "\r" not in segment:
            parts.append(" " * len(segment))
        else:
            parts.append("".join(ch if ch in ("\n", "\r") else " " for ch in segment))
        cursor = span.end
    if cursor < len(text):
        parts.append(text[cursor:])
    return "".join(parts)


def mask_markdown(text: str) -> MaskedDocument:
    """Mask Markdown code/frontmatter/URL/path spans with same-length space sentinels.

    Guarantees:
    - ``len(result.masked) == len(text)``
    - Every ``\\n`` and ``\\r`` stays at its original index so line/column offsets match.
    """
    if not text:
        return MaskedDocument(original=text, masked=text, spans=())

    block_spans: list[ProtectedSpan] = []
    scan_start = 0

    # 1. YAML frontmatter at top of file.
    frontmatter = _scan_frontmatter(text)
    if frontmatter is not None:
        block_spans.append(frontmatter)
        scan_start = frontmatter.end

    # 2. Fenced code blocks (``` and ~~~).
    block_spans.extend(_scan_fenced_code_blocks(text, scan_start))
    merged_blocks = list(_merge_spans(block_spans))

    # 3. Inline code spans and Markdown link destinations within non-block gaps.
    inline_spans: list[ProtectedSpan] = []
    for gap_start, gap_end in _unmasked_gaps(len(text), merged_blocks):
        inline_spans.extend(_scan_inline_code_and_links(text, gap_start, gap_end))

    all_spans = list(_merge_spans(merged_blocks + inline_spans))

    # 4. Reference link definitions, bare URLs, and file paths in remaining prose gaps.
    extra_spans: list[ProtectedSpan] = []
    for gap_start, gap_end in _unmasked_gaps(len(text), all_spans):
        segment = text[gap_start:gap_end]

        if "]:" in segment:
            for m in _REF_LINK_RE.finditer(segment):
                grp = 1 if m.group(1) is not None else 2
                abs_start = gap_start + m.start(grp)
                abs_end = gap_start + m.end(grp)
                extra_spans.append(
                    ProtectedSpan(start=abs_start, end=abs_end, kind="markdown_link_url")
                )

        if "://" in segment or "mailto:" in segment.lower():
            for m in _URL_RE.finditer(segment):
                abs_start = gap_start + m.start()
                abs_end = _strip_trailing_delimiters(text, abs_start, gap_start + m.end())
                if abs_end > abs_start:
                    extra_spans.append(ProtectedSpan(start=abs_start, end=abs_end, kind="url"))

    all_spans = list(_merge_spans(all_spans + extra_spans))

    path_spans: list[ProtectedSpan] = []
    for gap_start, gap_end in _unmasked_gaps(len(text), all_spans):
        segment = text[gap_start:gap_end]
        if "/" not in segment and "\\" not in segment:
            continue
        for m in _FILE_PATH_RE.finditer(segment):
            abs_start = gap_start + m.start()
            abs_end = _strip_trailing_delimiters(text, abs_start, gap_start + m.end())
            if abs_end > abs_start:
                path_spans.append(ProtectedSpan(start=abs_start, end=abs_end, kind="file_path"))

    final_spans = _merge_spans(all_spans + path_spans)
    masked = _apply_mask(text, final_spans)
    return MaskedDocument(original=text, masked=masked, spans=final_spans)
