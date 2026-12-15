"""Loader and validator for declarative YAML rule packs (``rules/en.yaml``, ``rules/pt.yaml``)."""

from __future__ import annotations

import re
from functools import lru_cache
from importlib import resources
from pathlib import Path
from typing import Any

import yaml

from .models import ReplacementRule, RulePack, SlopRule, StructuralRule

SUPPORTED_LANGS: frozenset[str] = frozenset({"en", "pt"})


class RuleLoadError(ValueError):
    """Raised when a requested language or YAML rule pack is invalid."""


def normalize_lang(lang: str) -> str:
    """Normalize language codes such as ``en-US`` or ``pt-BR`` to ``en`` / ``pt``."""
    raw = lang.strip().lower().replace("_", "-")
    primary = raw.split("-", 1)[0]
    if primary not in SUPPORTED_LANGS:
        supported = ", ".join(sorted(SUPPORTED_LANGS))
        raise RuleLoadError(
            f"Unsupported language {lang!r}. Supported languages: {supported}."
        )
    return primary


def _compile_regex(pattern: str, context: str) -> re.Pattern[str]:
    try:
        return re.compile(pattern, re.IGNORECASE)
    except re.error as exc:
        raise RuleLoadError(f"Invalid regex in {context}: {pattern!r} ({exc})") from exc


def _extract_required_literals(pattern: str) -> tuple[str, ...]:
    """Soundly extract top-level required lowercase literal substrings from a regex.

    Every returned literal is guaranteed to appear (lowercased) in any match of
    ``pattern``, enabling fast C-level ``in`` prefiltering with zero false negatives.
    """
    literals: list[str] = []
    current: list[str] = []
    depth_paren = 0
    in_class = False
    i = 0
    n = len(pattern)

    while i < n:
        ch = pattern[i]
        if in_class:
            if ch == "\\" and i + 1 < n:
                i += 2
                continue
            if ch == "]":
                in_class = False
            i += 1
            continue

        if ch == "\\":
            if current:
                literals.append("".join(current))
                current = []
            if i + 1 < n:
                nxt = pattern[i + 1]
                if nxt == "u":
                    i += 6
                elif nxt == "U":
                    i += 10
                elif nxt == "x":
                    i += 4
                else:
                    i += 2
            else:
                i += 1
            continue

        if ch == "[":
            if current:
                literals.append("".join(current))
                current = []
            in_class = True
            i += 1
            continue

        if ch == "(":
            if current:
                literals.append("".join(current))
                current = []
            depth_paren += 1
            i += 1
            continue

        if ch == ")":
            depth_paren = max(0, depth_paren - 1)
            i += 1
            continue

        if depth_paren > 0:
            i += 1
            continue

        if ch == "|":
            return ()

        if ch in "?*":
            if current:
                current.pop()
                if current:
                    literals.append("".join(current))
                    current = []
            i += 1
            continue

        if ch == "{":
            close = pattern.find("}", i)
            if close != -1 and pattern[i + 1 : close].startswith("0") and current:
                current.pop()
            if current:
                literals.append("".join(current))
                current = []
            i = close + 1 if close != -1 else i + 1
            continue

        if ch in ".^$+":
            if current:
                literals.append("".join(current))
                current = []
            i += 1
            continue

        low = ch.lower()
        if low == ch.casefold() and len(low) == 1:
            current.append(low)
        else:
            if current:
                literals.append("".join(current))
                current = []
        i += 1

    if current:
        literals.append("".join(current))

    unique = sorted({lit for lit in literals if len(lit) >= 2}, key=len, reverse=True)
    return tuple(unique)


def _parse_any_anchors(item: dict[str, Any], context: str) -> tuple[str, ...]:
    raw = item.get("any_anchors")
    if raw is None:
        return ()
    if not isinstance(raw, list) or not all(isinstance(x, str) and x for x in raw):
        raise RuleLoadError(f"{context}: 'any_anchors' must be a list of non-empty strings.")
    return tuple(x.lower() for x in raw)


def parse_rule_pack(data: Any, expected_lang: str | None = None) -> RulePack:
    """Validate and compile a deserialized YAML rule pack dictionary."""
    if not isinstance(data, dict):
        raise RuleLoadError("Rule pack root must be a YAML mapping.")

    lang = str(data.get("lang", "")).strip().lower()
    if not lang:
        raise RuleLoadError("Rule pack is missing required field 'lang'.")
    if expected_lang is not None and lang != expected_lang:
        raise RuleLoadError(
            f"Rule pack language mismatch: expected {expected_lang!r}, got {lang!r}."
        )

    name = str(data.get("name", lang)).strip()
    version = int(data.get("version", 1))

    slop_entries = data.get("slop_patterns", [])
    structural_entries = data.get("structural_patterns", [])
    if not isinstance(slop_entries, list) or not isinstance(structural_entries, list):
        raise RuleLoadError("'slop_patterns' and 'structural_patterns' must be lists.")

    slop_rules: list[SlopRule] = []
    replacement_rules: list[ReplacementRule] = []
    seen_ids: set[str] = set()

    for idx, item in enumerate(slop_entries):
        if not isinstance(item, dict):
            raise RuleLoadError(f"slop_patterns[{idx}] must be a mapping.")
        rule_id = str(item.get("id", "")).strip()
        pattern = str(item.get("pattern", ""))
        label = str(item.get("label", rule_id)).strip()
        if not rule_id or not pattern:
            raise RuleLoadError(f"slop_patterns[{idx}] requires 'id' and 'pattern'.")
        if rule_id in seen_ids:
            raise RuleLoadError(f"Duplicate rule id {rule_id!r} in {lang} rule pack.")
        seen_ids.add(rule_id)

        compiled = _compile_regex(pattern, f"{lang}:{rule_id}")
        slop_rules.append(
            SlopRule(
                rule_id=rule_id,
                label=label,
                pattern=pattern,
                compiled=compiled,
                required_literals=_extract_required_literals(pattern),
                any_literals=_parse_any_anchors(item, f"{lang}:{rule_id}"),
            )
        )

        # Ordered multi-variant replacements take precedence when provided.
        variants = item.get("replacements")
        if variants is not None:
            if not isinstance(variants, list):
                raise RuleLoadError(f"{rule_id}: 'replacements' must be a list.")
            for v_idx, variant in enumerate(variants):
                if not isinstance(variant, dict) or "pattern" not in variant:
                    raise RuleLoadError(
                        f"{rule_id}: replacements[{v_idx}] must be a mapping with 'pattern'."
                    )
                v_pat = str(variant["pattern"])
                v_rep = str(variant.get("replacement", ""))
                replacement_rules.append(
                    ReplacementRule(
                        pattern=v_pat,
                        replacement=v_rep,
                        compiled=_compile_regex(v_pat, f"{lang}:{rule_id}[{v_idx}]"),
                        required_literals=_extract_required_literals(v_pat),
                    )
                )
        elif "replacement" in item and item["replacement"] is not None:
            rep = str(item["replacement"])
            replacement_rules.append(
                ReplacementRule(
                    pattern=pattern,
                    replacement=rep,
                    compiled=compiled,
                    required_literals=_extract_required_literals(pattern),
                )
            )

    # Optional top-level ordered replacements appended after per-rule replacements.
    extra_replacements = data.get("extra_replacements", [])
    if not isinstance(extra_replacements, list):
        raise RuleLoadError("'extra_replacements' must be a list.")
    for idx, item in enumerate(extra_replacements):
        if not isinstance(item, dict) or "pattern" not in item:
            raise RuleLoadError(f"extra_replacements[{idx}] requires 'pattern'.")
        e_pat = str(item["pattern"])
        e_rep = str(item.get("replacement", ""))
        replacement_rules.append(
            ReplacementRule(
                pattern=e_pat,
                replacement=e_rep,
                compiled=_compile_regex(e_pat, f"{lang}:extra_replacements[{idx}]"),
                required_literals=_extract_required_literals(e_pat),
            )
        )

    structural_rules: list[StructuralRule] = []
    for idx, item in enumerate(structural_entries):
        if not isinstance(item, dict):
            raise RuleLoadError(f"structural_patterns[{idx}] must be a mapping.")
        rule_id = str(item.get("id", "")).strip()
        rule_name = str(item.get("name", "")).strip()
        pattern = str(item.get("pattern", ""))
        if not rule_id or not rule_name or not pattern:
            raise RuleLoadError(
                f"structural_patterns[{idx}] requires 'id', 'name', and 'pattern'."
            )
        if rule_id in seen_ids:
            raise RuleLoadError(f"Duplicate rule id {rule_id!r} in {lang} rule pack.")
        seen_ids.add(rule_id)

        structural_rules.append(
            StructuralRule(
                rule_id=rule_id,
                name=rule_name,
                pattern=pattern,
                compiled=_compile_regex(pattern, f"{lang}:{rule_id}"),
                required_literals=_extract_required_literals(pattern),
                any_literals=_parse_any_anchors(item, f"{lang}:{rule_id}"),
            )
        )

    return RulePack(
        lang=lang,
        name=name,
        version=version,
        slop_rules=tuple(slop_rules),
        structural_rules=tuple(structural_rules),
        replacement_rules=tuple(replacement_rules),
    )


def load_rule_pack_from_file(path: Path) -> RulePack:
    """Load and validate a rule pack from an arbitrary YAML file path."""
    try:
        raw_text = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise RuleLoadError(f"Could not read rule pack {path}: {exc}") from exc
    try:
        data = yaml.safe_load(raw_text)
    except yaml.YAMLError as exc:
        raise RuleLoadError(f"Invalid YAML in {path}: {exc}") from exc
    return parse_rule_pack(data)


@lru_cache(maxsize=8)
def load_rule_pack(lang: str = "en") -> RulePack:
    """Load a bundled declarative rule pack (``en`` or ``pt``) with LRU caching."""
    normalized = normalize_lang(lang)
    rule_file = resources.files("slopvet").joinpath("rules").joinpath(f"{normalized}.yaml")
    try:
        raw_text = rule_file.read_text(encoding="utf-8")
    except (FileNotFoundError, OSError) as exc:
        raise RuleLoadError(
            f"Bundled rule pack for language {normalized!r} not found: {exc}"
        ) from exc
    try:
        data = yaml.safe_load(raw_text)
    except yaml.YAMLError as exc:
        raise RuleLoadError(
            f"Invalid YAML in bundled rule pack {normalized}.yaml: {exc}"
        ) from exc
    return parse_rule_pack(data, expected_lang=normalized)
