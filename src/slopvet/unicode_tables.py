"""Unicode character tables for invisible, bidirectional, spacing, and typographic checks.

Prose detection layer originated from acoplum/fatuus Layer 0 (Apache-2.0).
"""

from __future__ import annotations

# 22 invisible, zero-width, bidirectional control, and invisible math characters.
ZERO_WIDTH_CHARS: dict[str, str] = {
    "\u200b": "Zero Width Space (ZWSP)",
    "\u200c": "Zero Width Non-Joiner (ZWNJ)",
    "\u200d": "Zero Width Joiner (ZWJ)",
    "\u200e": "Left-to-Right Mark (LRM)",
    "\u200f": "Right-to-Left Mark (RLM)",
    "\ufeff": "Zero Width No-Break Space (BOM)",
    "\u00ad": "Soft Hyphen",
    "\u2060": "Word Joiner (WJ)",
    "\u180e": "Mongolian Vowel Separator (MVS)",
    # Bidirectional controls (Trojan Source vectors: CVE-2021-42574)
    "\u202a": "Left-to-Right Embedding (LRE)",
    "\u202b": "Right-to-Left Embedding (RLE)",
    "\u202c": "Pop Directional Formatting (PDF)",
    "\u202d": "Left-to-Right Override (LRO)",
    "\u202e": "Right-to-Left Override (RLO)",
    "\u2066": "Left-to-Right Isolate (LRI)",
    "\u2067": "Right-to-Left Isolate (RLI)",
    "\u2068": "First Strong Isolate (FSI)",
    "\u2069": "Pop Directional Isolate (PDI)",
    # Invisible mathematical operators
    "\u2061": "Function Application",
    "\u2062": "Invisible Times",
    "\u2063": "Invisible Separator",
    "\u2064": "Invisible Plus",
}

# Subset of ZERO_WIDTH_CHARS that alter bidirectional text rendering (Trojan Source).
BIDI_CONTROL_CHARS: frozenset[str] = frozenset(
    {
        "\u200e",
        "\u200f",
        "\u202a",
        "\u202b",
        "\u202c",
        "\u202d",
        "\u202e",
        "\u2066",
        "\u2067",
        "\u2068",
        "\u2069",
    }
)

# 16 variation selectors (U+FE00-U+FE0F). Legitimate immediately after an emoji base;
# outside emoji context they are a common steganographic watermark channel.
VARIATION_SELECTORS: dict[str, str] = {
    chr(cp): f"Variation Selector-{cp - 0xFE00 + 1} (VS)" for cp in range(0xFE00, 0xFE10)
}

# 15 non-ASCII space lookalikes normalized to ASCII space " ".
SPACE_LOOKALIKE_CHARS: dict[str, str] = {
    "\u00a0": "No-Break Space (NBSP)",
    "\u202f": "Narrow No-Break Space (NNBSP)",
    "\u2000": "En Quad",
    "\u2001": "Em Quad",
    "\u2002": "En Space",
    "\u2003": "Em Space",
    "\u2004": "Three-Per-Em Space",
    "\u2005": "Four-Per-Em Space",
    "\u2006": "Six-Per-Em Space",
    "\u2007": "Figure Space",
    "\u2008": "Punctuation Space",
    "\u2009": "Thin Space",
    "\u200a": "Hair Space",
    "\u205f": "Medium Mathematical Space",
    "\u3000": "Ideographic Space",
}

# 2 Unicode line/paragraph separators normalized to "\n".
LINE_SEPARATOR_CHARS: dict[str, str] = {
    "\u2028": "Line Separator (LS)",
    "\u2029": "Paragraph Separator (PS)",
}

# Typographic normalization (curly quotes, primes, and ellipsis -> ASCII).
# Em-dash and en-dash are deliberately excluded from blind replacement and
# tracked as typography density metrics instead.
TYPOGRAPHIC_REPLACEMENTS: dict[str, str] = {
    "\u2018": "'",  # left single quotation mark
    "\u2019": "'",  # right single quotation mark
    "\u201a": "'",  # single low-9 quotation mark
    "\u2032": "'",  # prime
    "\u201c": '"',  # left double quotation mark
    "\u201d": '"',  # right double quotation mark
    "\u201e": '"',  # double low-9 quotation mark
    "\u2033": '"',  # double prime
    "\u2026": "...",  # horizontal ellipsis
}

# Single-codepoint quote translation preserving exact string length for offset-safe regex matching.
MATCH_NORMALIZATION = str.maketrans(
    {
        "\u2018": "'",
        "\u2019": "'",
        "\u201c": '"',
        "\u201d": '"',
    }
)

# Character ranges that may legitimately precede a variation selector.
_EMOJI_BASE_RANGES: tuple[tuple[int, int], ...] = (
    (0x2190, 0x2BFF),  # arrows, misc symbols, dingbats
    (0x1F000, 0x1FAFF),  # emoji blocks
    (0x3030, 0x303D),
    (0x3297, 0x3299),
    (0x00A9, 0x00A9),  # copyright sign
    (0x00AE, 0x00AE),  # registered sign
    (0x2122, 0x2122),  # trade mark sign
)
_KEYCAP_BASES: frozenset[str] = frozenset("0123456789#*")


def is_emoji_base(char: str) -> bool:
    """Return True if ``char`` can legitimately precede a Unicode variation selector."""
    if char in _KEYCAP_BASES:
        return True
    cp = ord(char)
    return any(lo <= cp <= hi for lo, hi in _EMOJI_BASE_RANGES)


def format_codepoint(char: str) -> str:
    """Format a character as a canonical Unicode code point string (e.g. ``U+202E``)."""
    return f"U+{ord(char):04X}"
