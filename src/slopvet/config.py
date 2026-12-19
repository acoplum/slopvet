"""Configuration loading (``.slopvet.toml``), glob matching, and auditable inline ignores."""

from __future__ import annotations

import re
import sys
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path, PurePosixPath
from typing import Any, Literal

if sys.version_info >= (3, 11):
    import tomllib
else:  # pragma: no cover - Python 3.10 fallback
    import tomli as tomllib

from .models import ALL_RULE_IDS, Severity
from .rules import RuleLoadError, normalize_lang

RuleSeverityConfig = Literal["error", "warn", "off"]

CONFIG_FILENAME = ".slopvet.toml"

DEFAULT_IGNORE_GLOBS: tuple[str, ...] = (
    ".git/**",
    ".hg/**",
    ".svn/**",
    ".venv/**",
    "venv/**",
    "node_modules/**",
    "vendor/**",
    "__pycache__/**",
    "**/*.egg-info/**",
    "dist/**",
    "build/**",
)

DEFAULT_TEST_PATH_GLOBS: tuple[str, ...] = (
    "tests/**",
    "test/**",
    "**/tests/**",
    "**/test/**",
    "**/__tests__/**",
    "**/test_*.py",
    "**/*_test.py",
    "**/*_test.go",
    "**/conftest.py",
    "**/*.test.ts",
    "**/*.test.tsx",
    "**/*.test.js",
    "**/*.test.jsx",
    "**/*.test.mts",
    "**/*.test.cts",
    "**/*.test.mjs",
    "**/*.test.cjs",
    "**/*.spec.ts",
    "**/*.spec.tsx",
    "**/*.spec.js",
    "**/*.spec.jsx",
    "**/*.spec.mts",
    "**/*.spec.cts",
    "**/*.spec.mjs",
    "**/*.spec.cjs",
)

_VALID_SEVERITIES: dict[str, RuleSeverityConfig] = {
    "error": "error",
    "warn": "warn",
    "warning": "warn",
    "off": "off",
}

_RULE_ID_SET: frozenset[str] = frozenset(ALL_RULE_IDS)

_PYTHON_IGNORE_RE = re.compile(
    r"#\s*slopvet\s*:\s*ignore\s+([A-Za-z0-9_,\s]+?)\s+--\s+(.*)$",
    re.IGNORECASE,
)
_JS_LINE_IGNORE_RE = re.compile(
    r"//\s*slopvet\s*:\s*ignore\s+([A-Za-z0-9_,\s]+?)\s+--\s+(.*)$",
    re.IGNORECASE,
)
_JS_BLOCK_IGNORE_RE = re.compile(
    r"/\*\s*slopvet\s*:\s*ignore\s+([A-Za-z0-9_,\s]+?)\s+--\s+(.*?)\*/",
    re.IGNORECASE | re.DOTALL,
)
_HTML_IGNORE_RE = re.compile(
    r"<!--\s*slopvet\s*:\s*ignore\s+([A-Za-z0-9_,\s]+?)\s+--\s+(.*?)-->",
    re.IGNORECASE | re.DOTALL,
)


class ConfigError(ValueError):
    """Raised when ``.slopvet.toml`` cannot be read or contains invalid settings."""


@dataclass(frozen=True, slots=True)
class InlineIgnore:
    """An auditable inline suppression directive with a mandatory non-empty reason."""

    line: int
    rules: frozenset[str]
    reason: str
    raw_comment: str


def normalize_posix_path(path: str) -> str:
    """Normalize a local or relative path to clean POSIX form without leading ``./``."""
    raw = path.replace("\\", "/").strip()
    while raw.startswith("./"):
        raw = raw[2:]
    return raw.lstrip("/")


@lru_cache(maxsize=512)
def _compile_glob_pattern(pattern: str) -> re.Pattern[str]:
    """Compile a POSIX glob supporting ``**``, ``*``, and ``?`` into a regex."""
    norm = normalize_posix_path(pattern)
    parts: list[str] = ["^"]
    i = 0
    n = len(norm)
    while i < n:
        ch = norm[i]
        if ch == "*":
            if i + 1 < n and norm[i + 1] == "*":
                # Handle **/ (zero or more directory segments)
                if i + 2 < n and norm[i + 2] == "/":
                    parts.append("(?:.*/)?")
                    i += 3
                else:
                    parts.append(".*")
                    i += 2
            else:
                parts.append("[^/]*")
                i += 1
        elif ch == "?":
            parts.append("[^/]")
            i += 1
        else:
            parts.append(re.escape(ch))
            i += 1
    parts.append("$")
    return re.compile("".join(parts))


def glob_match(path: str, pattern: str) -> bool:
    """Return True if ``path`` matches POSIX glob ``pattern``."""
    norm_path = normalize_posix_path(path)
    norm_pat = normalize_posix_path(pattern)
    if not norm_pat:
        return False

    if "/" not in norm_pat:
        compiled = _compile_glob_pattern(norm_pat)
        basename = PurePosixPath(norm_path).name
        return bool(compiled.match(norm_path) or compiled.match(basename))

    return bool(_compile_glob_pattern(norm_pat).match(norm_path))


def _default_rules() -> dict[str, RuleSeverityConfig]:
    return {rule_id: "error" for rule_id in ALL_RULE_IDS}


@dataclass(frozen=True, slots=True)
class SlopVetConfig:
    """Resolved SlopVet configuration from ``.slopvet.toml`` and built-in defaults."""

    lang: str = "en"
    fail_above: float = 30.0
    rules: Mapping[str, RuleSeverityConfig] = field(default_factory=_default_rules)
    ignore: tuple[str, ...] = DEFAULT_IGNORE_GLOBS
    test_paths: tuple[str, ...] = DEFAULT_TEST_PATH_GLOBS
    mock_ratio_threshold: float = 3.0
    min_mocks_for_ratio: int = 2
    source_path: Path | None = None

    @classmethod
    def default(cls) -> SlopVetConfig:
        """Return default configuration with all rules enabled."""
        return cls()

    def rule_severity(self, rule_id: str) -> RuleSeverityConfig:
        """Return configured severity (``error``, ``warn``, or ``off``) for a rule."""
        return self.rules.get(rule_id.upper(), "error")

    def is_rule_enabled(self, rule_id: str) -> bool:
        """Return False if ``rule_id`` is configured as ``off``."""
        return self.rule_severity(rule_id) != "off"

    def resolve_finding_severity(
        self,
        rule_id: str,
        default_severity: Severity,
    ) -> Severity | None:
        """Map a finding's default severity through the configured rule override.

        Returns ``None`` when the rule is turned ``off``.
        """
        override = self.rule_severity(rule_id)
        if override == "off":
            return None
        if override == "warn":
            return "warning"
        return default_severity

    def is_ignored(self, file_path: str) -> bool:
        """Return True if ``file_path`` matches any configured ignore glob."""
        return any(glob_match(file_path, pat) for pat in self.ignore)

    def is_test_file(self, file_path: str) -> bool:
        """Return True if ``file_path`` matches any configured test-path glob."""
        return any(glob_match(file_path, pat) for pat in self.test_paths)

    def with_overrides(
        self,
        *,
        lang: str | None = None,
        fail_above: float | None = None,
    ) -> SlopVetConfig:
        """Return a copy with explicit CLI overrides applied."""
        return SlopVetConfig(
            lang=lang if lang is not None else self.lang,
            fail_above=fail_above if fail_above is not None else self.fail_above,
            rules=dict(self.rules),
            ignore=self.ignore,
            test_paths=self.test_paths,
            mock_ratio_threshold=self.mock_ratio_threshold,
            min_mocks_for_ratio=self.min_mocks_for_ratio,
            source_path=self.source_path,
        )


def _validate_string_list(value: Any, field_name: str) -> tuple[str, ...]:
    if not isinstance(value, list) or not all(
        isinstance(item, str) and item.strip() for item in value
    ):
        raise ConfigError(f"Config field '{field_name}' must be a list of non-empty strings.")
    return tuple(item.strip() for item in value)


def _validate_float(value: Any, field_name: str, *, lo: float, hi: float | None = None) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ConfigError(f"Config field '{field_name}' must be a number.")
    num = float(value)
    if num < lo or (hi is not None and num > hi):
        bound = f"between {lo} and {hi}" if hi is not None else f">= {lo}"
        raise ConfigError(f"Config field '{field_name}' must be {bound}.")
    return num


def parse_config_dict(data: Mapping[str, Any], *, source_path: Path | None = None) -> SlopVetConfig:
    """Validate and construct a ``SlopVetConfig`` from parsed TOML mapping data."""
    if not isinstance(data, Mapping):
        raise ConfigError("Configuration root must be a TOML table.")

    lang_raw = data.get("lang")
    prose_table = data.get("prose", {})
    if not isinstance(prose_table, Mapping):
        raise ConfigError("Config section '[prose]' must be a table.")

    if lang_raw is None:
        lang_raw = prose_table.get("lang", "en")
    if not isinstance(lang_raw, str):
        raise ConfigError("Config field 'lang' must be a string.")
    try:
        lang = normalize_lang(lang_raw)
    except RuleLoadError as exc:
        raise ConfigError(str(exc)) from exc

    fail_above_raw = data.get("fail_above")
    if fail_above_raw is None:
        fail_above_raw = prose_table.get("fail_above", 30.0)
    fail_above = _validate_float(fail_above_raw, "fail_above", lo=0.0, hi=100.0)

    rules: dict[str, RuleSeverityConfig] = _default_rules()
    rules_table = data.get("rules", {})
    if not isinstance(rules_table, Mapping):
        raise ConfigError("Config section '[rules]' must be a table.")
    for raw_rule, raw_sev in rules_table.items():
        rule_id = str(raw_rule).strip().upper()
        if rule_id not in _RULE_ID_SET:
            known = ", ".join(ALL_RULE_IDS)
            raise ConfigError(f"Unknown rule ID {raw_rule!r} in [rules]. Valid rules: {known}.")
        if not isinstance(raw_sev, str):
            raise ConfigError(f"Severity for {rule_id} must be 'error', 'warn', or 'off'.")
        sev_key = raw_sev.strip().lower()
        if sev_key not in _VALID_SEVERITIES:
            raise ConfigError(
                f"Invalid severity {raw_sev!r} for {rule_id}. Expected 'error', 'warn', or 'off'."
            )
        rules[rule_id] = _VALID_SEVERITIES[sev_key]

    ignore = DEFAULT_IGNORE_GLOBS
    if "ignore" in data:
        custom_ignore = _validate_string_list(data["ignore"], "ignore")
        # Always preserve VCS/cache defaults while adding user globs.
        merged_ignore: list[str] = list(DEFAULT_IGNORE_GLOBS)
        for pat in custom_ignore:
            if pat not in merged_ignore:
                merged_ignore.append(pat)
        ignore = tuple(merged_ignore)

    test_paths = DEFAULT_TEST_PATH_GLOBS
    if "test_paths" in data:
        test_paths = _validate_string_list(data["test_paths"], "test_paths")

    sv002_table = data.get("sv002", {})
    if not isinstance(sv002_table, Mapping):
        raise ConfigError("Config section '[sv002]' must be a table.")

    mock_ratio_raw = data.get("mock_ratio_threshold")
    if mock_ratio_raw is None:
        mock_ratio_raw = sv002_table.get(
            "mock_ratio_threshold",
            sv002_table.get("max_mock_to_assert_ratio", 3.0),
        )
    mock_ratio_threshold = _validate_float(mock_ratio_raw, "mock_ratio_threshold", lo=0.5)

    min_mocks_raw = sv002_table.get("min_mocks_for_ratio", 2)
    if isinstance(min_mocks_raw, bool) or not isinstance(min_mocks_raw, int) or min_mocks_raw < 1:
        raise ConfigError("Config field 'sv002.min_mocks_for_ratio' must be an integer >= 1.")

    return SlopVetConfig(
        lang=lang,
        fail_above=fail_above,
        rules=rules,
        ignore=ignore,
        test_paths=test_paths,
        mock_ratio_threshold=mock_ratio_threshold,
        min_mocks_for_ratio=min_mocks_raw,
        source_path=source_path,
    )


def load_config_file(path: Path) -> SlopVetConfig:
    """Load and validate an explicit ``.slopvet.toml`` file."""
    if not path.exists():
        raise ConfigError(f"Config file not found: {path}")
    if not path.is_file():
        raise ConfigError(f"Config path is not a file: {path}")
    try:
        raw_bytes = path.read_bytes()
    except OSError as exc:
        raise ConfigError(f"Failed to read config file {path}: {exc}") from exc
    try:
        parsed = tomllib.loads(raw_bytes.decode("utf-8"))
    except (UnicodeDecodeError, tomllib.TOMLDecodeError) as exc:
        raise ConfigError(f"Invalid TOML in {path}: {exc}") from exc
    return parse_config_dict(parsed, source_path=path)


def discover_config(start_dir: Path | None = None) -> SlopVetConfig:
    """Auto-discover ``.slopvet.toml`` walking upward to the git repo root or filesystem root."""
    current = (start_dir if start_dir is not None else Path.cwd()).resolve()
    if current.is_file():
        current = current.parent

    for directory in (current, *current.parents):
        candidate = directory / CONFIG_FILENAME
        if candidate.is_file():
            return load_config_file(candidate)
        if (directory / ".git").exists():
            break
    return SlopVetConfig.default()


def load_config(
    config_path: Path | str | None = None,
    *,
    start_dir: Path | None = None,
) -> SlopVetConfig:
    """Load an explicit config file if given, otherwise auto-discover ``.slopvet.toml``."""
    if config_path is not None:
        return load_config_file(Path(config_path))
    return discover_config(start_dir=start_dir)


def _parse_rule_tokens(raw_rules: str) -> frozenset[str]:
    tokens = [tok.strip().upper() for tok in re.split(r"[\s,]+", raw_rules.strip()) if tok.strip()]
    valid = {tok for tok in tokens if tok in _RULE_ID_SET}
    return frozenset(valid)


def parse_inline_ignore_comment(
    line: int,
    comment_text: str,
    *,
    style: Literal["python", "js", "markdown"],
) -> InlineIgnore | None:
    """Parse an auditable inline ignore directive from a single comment string.

    Requires ``-- <non-empty reason>``. Bare ignores without a reason return ``None``.
    """
    match: re.Match[str] | None = None
    if style == "python":
        match = _PYTHON_IGNORE_RE.search(comment_text)
    elif style == "js":
        match = _JS_LINE_IGNORE_RE.search(comment_text) or _JS_BLOCK_IGNORE_RE.search(comment_text)
    else:
        match = _HTML_IGNORE_RE.search(comment_text)

    if match is None:
        return None

    rules = _parse_rule_tokens(match.group(1))
    reason = match.group(2).strip()
    if not rules or not reason:
        return None

    return InlineIgnore(
        line=line,
        rules=rules,
        reason=reason,
        raw_comment=comment_text,
    )


def collect_inline_ignores(
    comments: Iterable[tuple[int, str]],
    *,
    style: Literal["python", "js", "markdown"],
) -> dict[int, tuple[InlineIgnore, ...]]:
    """Index valid auditable inline ignores by 1-based line number."""
    by_line: dict[int, list[InlineIgnore]] = {}
    for line_no, text in comments:
        parsed = parse_inline_ignore_comment(line_no, text, style=style)
        if parsed is not None:
            by_line.setdefault(line_no, []).append(parsed)
    return {ln: tuple(items) for ln, items in by_line.items()}


def parse_inline_ignores_from_text(
    text: str,
    *,
    style: Literal["python", "js", "markdown"],
) -> dict[int, tuple[InlineIgnore, ...]]:
    """Scan raw text line-by-line for inline ignore comments (used for Markdown and tests)."""
    comments = [(idx, line) for idx, line in enumerate(text.splitlines(), start=1)]
    return collect_inline_ignores(comments, style=style)


def _is_comment_or_decorator_line(
    line_text: str,
    style: Literal["python", "js", "markdown"],
) -> bool:
    stripped = line_text.strip()
    if not stripped:
        return False
    if style == "python":
        return stripped.startswith("#") or stripped.startswith("@")
    if style == "js":
        return (
            stripped.startswith("//")
            or stripped.startswith("/*")
            or stripped.startswith("*")
            or stripped.startswith("@")
        )
    return stripped.startswith("<!--")


def is_suppressed_by_inline_ignore(
    *,
    rule_id: str,
    start_line: int,
    end_line: int,
    ignores_by_line: Mapping[int, tuple[InlineIgnore, ...]],
    source_lines: SequenceLikeLines,
    style: Literal["python", "js", "markdown"],
    check_block_lines: bool = False,
) -> InlineIgnore | None:
    """Return the matching ``InlineIgnore`` if a finding is auditably suppressed, else ``None``.

    Checks:
    1. ``start_line`` itself (and ``start_line..end_line`` when ``check_block_lines=True``).
    2. Contiguous comment/decorator lines immediately above ``start_line``.
    """
    target_rule = rule_id.upper()
    if not ignores_by_line:
        return None

    scan_end = end_line if check_block_lines else start_line
    for line_no in range(start_line, scan_end + 1):
        for directive in ignores_by_line.get(line_no, ()):
            if target_rule in directive.rules:
                return directive

    # Walk upward through immediately adjacent comment/decorator lines.
    cursor = start_line - 1
    while cursor >= 1:
        line_text = source_lines[cursor - 1] if cursor - 1 < len(source_lines) else ""
        if not _is_comment_or_decorator_line(line_text, style):
            break
        for directive in ignores_by_line.get(cursor, ()):
            if target_rule in directive.rules:
                return directive
        cursor -= 1

    return None


SequenceLikeLines = tuple[str, ...] | list[str]
