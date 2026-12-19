"""Shared helpers for diff-scoped AST analysis (SV001-SV006)."""

from __future__ import annotations

import ast
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import Literal

from ..config import (
    InlineIgnore,
    SlopVetConfig,
    is_suppressed_by_inline_ignore,
    normalize_posix_path,
)
from ..detector import ProseDetector
from ..markdown_mask import LineIndex
from ..models import (
    SV001_RULE_ID,
    SV002_RULE_ID,
    SV003_RULE_ID,
    SV006_RULE_ID,
    Finding,
    InvisibleCharMatch,
)

FileKind = Literal["python", "typescript", "tsx", "javascript", "go", "prose", "other"]

PYTHON_EXTENSIONS: frozenset[str] = frozenset({".py", ".pyi"})
TYPESCRIPT_EXTENSIONS: frozenset[str] = frozenset({".ts", ".mts", ".cts"})
TSX_EXTENSIONS: frozenset[str] = frozenset({".tsx"})
JAVASCRIPT_EXTENSIONS: frozenset[str] = frozenset({".js", ".jsx", ".mjs", ".cjs"})
GO_EXTENSIONS: frozenset[str] = frozenset({".go"})
PROSE_EXTENSIONS: frozenset[str] = frozenset({".md", ".markdown", ".mdx", ".txt", ".rst"})

ALL_CODE_EXTENSIONS: frozenset[str] = (
    PYTHON_EXTENSIONS
    | TYPESCRIPT_EXTENSIONS
    | TSX_EXTENSIONS
    | JAVASCRIPT_EXTENSIONS
    | GO_EXTENSIONS
)
ALL_SUPPORTED_EXTENSIONS: frozenset[str] = ALL_CODE_EXTENSIONS | PROSE_EXTENSIONS

_SEVERITY_RANK: dict[str, int] = {"error": 0, "warning": 1, "note": 2}
_BLOCK_IGNORE_RULES: frozenset[str] = frozenset({SV001_RULE_ID, SV002_RULE_ID, SV003_RULE_ID})

_GENERIC_BASENAMES: frozenset[str] = frozenset(
    {
        "__init__",
        "index",
        "main",
        "__main__",
        "utils",
        "util",
        "helpers",
        "helper",
        "common",
        "types",
        "models",
        "config",
        "constants",
        "errors",
        "exceptions",
    }
)

_EXTERNAL_IO_MODULES: frozenset[str] = frozenset(
    {
        "os",
        "sys",
        "time",
        "datetime",
        "subprocess",
        "pathlib",
        "shutil",
        "tempfile",
        "socket",
        "ssl",
        "urllib",
        "http",
        "requests",
        "httpx",
        "aiohttp",
        "sqlite3",
        "psycopg2",
        "pymysql",
        "redis",
        "boto3",
        "logging",
        "random",
        "uuid",
        "open",
        "print",
        "input",
        "sleep",
        "getenv",
        "environ",
        "builtins",
    }
)


def classify_file(file_path: str) -> FileKind:
    """Classify a file path into Python, TypeScript, TSX, JavaScript, Go, prose, or other."""
    suffix = PurePosixPath(normalize_posix_path(file_path)).suffix.lower()
    if suffix in PYTHON_EXTENSIONS:
        return "python"
    if suffix in TYPESCRIPT_EXTENSIONS:
        return "typescript"
    if suffix in TSX_EXTENSIONS:
        return "tsx"
    if suffix in JAVASCRIPT_EXTENSIONS:
        return "javascript"
    if suffix in GO_EXTENSIONS:
        return "go"
    if suffix in PROSE_EXTENSIONS:
        return "prose"
    return "other"


def line_range_intersects(
    start_line: int,
    end_line: int,
    changed_lines: frozenset[int] | None,
) -> bool:
    """Return True if ``changed_lines`` is None (full-file mode) or intersects the range."""
    if changed_lines is None:
        return True
    if not changed_lines:
        return False
    return any(line in changed_lines for line in range(start_line, end_line + 1))


def extract_python_top_level_symbols(source: str) -> frozenset[str]:
    """Extract top-level defined function, class, and variable names from Python source."""
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return frozenset()

    symbols: set[str] = set()
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            symbols.add(node.name)
        elif isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name):
                    symbols.add(target.id)
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            symbols.add(node.target.id)
    return frozenset(symbols)


def _strip_code_extension(posix_path: str) -> str:
    norm = normalize_posix_path(posix_path)
    p = PurePosixPath(norm)
    if p.suffix.lower() in ALL_CODE_EXTENSIONS:
        return norm[: -len(p.suffix)]
    return norm


def _resolve_posix_relative(base_dir: str, relative_spec: str) -> str:
    """Resolve a JS/TS relative import specifier against ``base_dir`` without filesystem I/O."""
    parts: list[str] = [seg for seg in base_dir.split("/") if seg and seg != "."]
    for seg in relative_spec.split("/"):
        if not seg or seg == ".":
            continue
        if seg == "..":
            if parts:
                parts.pop()
        else:
            parts.append(seg)
    return "/".join(parts)


@dataclass(frozen=True, slots=True)
class ModifiedModuleInfo:
    """Normalized identifiers for a production code file modified in the current diff."""

    file_path: str
    kind: FileKind
    stem_path: str
    canonical_paths: frozenset[str]
    dotted_suffixes: frozenset[str]
    basename: str
    defined_symbols: frozenset[str] = frozenset()


class ModifiedTargetIndex:
    """Index of production source files modified in a diff, used by SV002 self-mock checks."""

    def __init__(self, modules: Sequence[ModifiedModuleInfo] = ()) -> None:
        self._modules: tuple[ModifiedModuleInfo, ...] = tuple(modules)

    @property
    def is_empty(self) -> bool:
        return len(self._modules) == 0

    @classmethod
    def from_modified_files(
        cls,
        files: Sequence[tuple[str, str | None]],
        *,
        config: SlopVetConfig,
    ) -> ModifiedTargetIndex:
        """Build an index from ``(file_path, optional_source_text)`` pairs in the diff."""
        modules: list[ModifiedModuleInfo] = []
        for raw_path, source in files:
            norm = normalize_posix_path(raw_path)
            if config.is_test_file(norm):
                continue
            kind = classify_file(norm)
            if kind not in ("python", "typescript", "tsx", "javascript"):
                continue

            stem_path = _strip_code_extension(norm)
            segments = [s for s in stem_path.split("/") if s]
            if not segments:
                continue

            basename = segments[-1]
            # Handle package __init__.py and index.ts/js cleanly.
            effective_segments = (
                segments[:-1]
                if basename in ("__init__", "index") and len(segments) > 1
                else segments
            )
            effective_basename = effective_segments[-1] if effective_segments else basename

            # Generate canonical path suffixes (e.g. src/billing/calc, billing/calc).
            canonical_paths: set[str] = {stem_path}
            if effective_segments:
                canonical_paths.add("/".join(effective_segments))
            for idx in range(len(effective_segments)):
                suffix_parts = effective_segments[idx:]
                if len(suffix_parts) >= 2:
                    canonical_paths.add("/".join(suffix_parts))

            # Generate dotted module suffixes for Python matching.
            dotted_suffixes: set[str] = set()
            if kind == "python":
                for idx in range(len(effective_segments)):
                    suffix_parts = effective_segments[idx:]
                    if len(suffix_parts) >= 2 or suffix_parts[0] not in _GENERIC_BASENAMES:
                        dotted_suffixes.add(".".join(suffix_parts))

            defined_symbols = (
                extract_python_top_level_symbols(source)
                if kind == "python" and source is not None
                else frozenset()
            )
            modules.append(
                ModifiedModuleInfo(
                    file_path=norm,
                    kind=kind,
                    stem_path=stem_path,
                    canonical_paths=frozenset(canonical_paths),
                    dotted_suffixes=frozenset(dotted_suffixes),
                    basename=effective_basename,
                    defined_symbols=defined_symbols,
                )
            )
        return cls(modules)

    def match_python_target(self, target_dotted: str) -> str | None:
        """Return modified file path if ``target_dotted`` self-mocks a modified Python module."""
        cleaned = target_dotted.strip().strip(".")
        if not cleaned:
            return None
        parts = cleaned.split(".")
        if parts[0] in _EXTERNAL_IO_MODULES:
            return None

        for mod in self._modules:
            if mod.kind != "python":
                continue

            # Exact module match (e.g. patching the module object itself)
            if cleaned in mod.dotted_suffixes:
                return mod.file_path

            # Target is `<module_suffix>.<attr>[.<subattr>...]`
            for suffix in mod.dotted_suffixes:
                prefix = suffix + "."
                if cleaned.startswith(prefix):
                    remainder = cleaned[len(prefix) :]
                    attr = remainder.split(".", 1)[0]
                    if attr in _EXTERNAL_IO_MODULES:
                        continue
                    if mod.defined_symbols:
                        if attr in mod.defined_symbols:
                            return mod.file_path
                    else:
                        return mod.file_path

        return None

    def match_js_specifier(self, specifier: str, *, from_file: str) -> str | None:
        """Return modified file path if JS/TS mock specifier targets a modified module."""
        spec = specifier.strip()
        if not spec:
            return None

        norm_from = normalize_posix_path(from_file)
        from_parent = PurePosixPath(norm_from).parent.as_posix()
        if from_parent == ".":
            from_parent = ""

        candidates: set[str] = set()
        if spec.startswith("."):
            resolved = _resolve_posix_relative(from_parent, spec)
            stripped = _strip_code_extension(resolved)
            candidates.add(stripped)
            if stripped.endswith("/index"):
                candidates.add(stripped[: -len("/index")])
        else:
            # Handle path aliases like "@/billing/calc" or "~/billing/calc" or "src/billing/calc"
            aliased = spec
            for prefix in ("@/", "~/", "#/"):
                if aliased.startswith(prefix):
                    aliased = aliased[len(prefix) :]
                    break
            stripped = _strip_code_extension(aliased)
            if "/" in stripped:
                candidates.add(stripped)
                if stripped.endswith("/index"):
                    candidates.add(stripped[: -len("/index")])

        if not candidates:
            return None

        for mod in self._modules:
            if mod.kind not in ("typescript", "tsx", "javascript"):
                continue
            if candidates & mod.canonical_paths:
                return mod.file_path

        return None


def scan_code_unicode(
    text: str,
    *,
    file_path: str,
    changed_lines: frozenset[int] | None = None,
) -> tuple[list[Finding], list[InvisibleCharMatch]]:
    """Scan raw source code for invisible/bidi/Trojan Source Unicode (``SV006`` error)."""
    detector = ProseDetector(lang="en")
    line_index = LineIndex(text)
    raw_matches = detector.detect_invisible_chars(text, line_index=line_index)

    filtered = [
        m for m in raw_matches if changed_lines is None or m.line in changed_lines
    ]
    findings: list[Finding] = []
    for inv in filtered:
        kind_label = (
            "bidirectional control (Trojan Source)"
            if inv.is_bidi
            else "hidden/invisible Unicode"
        )
        findings.append(
            Finding(
                rule_id=SV006_RULE_ID,
                severity="error",
                category="unicode-bidi" if inv.is_bidi else "unicode-invisible",
                message=(
                    f"Critical {kind_label} character in source code: "
                    f"{inv.name} ({inv.codepoint})"
                ),
                file_path=file_path,
                start_line=inv.line,
                start_column=inv.column,
                end_line=inv.line,
                end_column=inv.column + 1,
                properties={
                    "category": "unicode-bidi" if inv.is_bidi else "unicode-invisible",
                    "codepoint": inv.codepoint,
                    "charCode": inv.char_code,
                    "isBidi": inv.is_bidi,
                },
            )
        )
    return findings, filtered


def finalize_findings(
    raw_findings: Sequence[Finding],
    *,
    config: SlopVetConfig,
    ignores_by_line: Mapping[int, tuple[InlineIgnore, ...]],
    source_lines: list[str] | tuple[str, ...],
    style: Literal["python", "js", "markdown"],
) -> tuple[Finding, ...]:
    """Apply ``.slopvet.toml`` severity overrides, inline ignores, and deterministic sorting."""
    resolved: list[Finding] = []
    for finding in raw_findings:
        mapped_severity = config.resolve_finding_severity(finding.rule_id, finding.severity)
        if mapped_severity is None:
            continue

        suppressed = is_suppressed_by_inline_ignore(
            rule_id=finding.rule_id,
            start_line=finding.start_line,
            end_line=finding.end_line,
            ignores_by_line=ignores_by_line,
            source_lines=source_lines,
            style=style,
            check_block_lines=finding.rule_id in _BLOCK_IGNORE_RULES,
        )
        if suppressed is not None:
            continue

        if mapped_severity != finding.severity:
            finding = Finding(
                rule_id=finding.rule_id,
                severity=mapped_severity,
                category=finding.category,
                message=finding.message,
                file_path=finding.file_path,
                start_line=finding.start_line,
                start_column=finding.start_column,
                end_line=finding.end_line,
                end_column=finding.end_column,
                properties=finding.properties,
            )
        resolved.append(finding)

    resolved.sort(
        key=lambda f: (
            _SEVERITY_RANK.get(f.severity, 9),
            f.start_line,
            f.start_column,
            f.rule_id,
            f.category,
        )
    )
    return tuple(resolved)
