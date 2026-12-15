"""TypeScript / TSX / JavaScript / JSX AST analyzer (rules SV001-SV006) via ``tree-sitter``."""

from __future__ import annotations

import re
import time
from functools import lru_cache
from typing import Literal

import tree_sitter_javascript as ts_javascript
import tree_sitter_typescript as ts_typescript
from tree_sitter import Language, Node, Parser

from ..config import SlopVetConfig, collect_inline_ignores
from ..models import (
    SV001_RULE_ID,
    SV002_RULE_ID,
    SV003_RULE_ID,
    SV004_RULE_ID,
    SV005_RULE_ID,
    AnalysisResult,
    Finding,
)
from .common import (
    FileKind,
    ModifiedTargetIndex,
    finalize_findings,
    line_range_intersects,
    scan_code_unicode,
)

_TS_IGNORE_RE = re.compile(r"@ts-ignore\b")
_TS_NOCHECK_RE = re.compile(r"@ts-nocheck\b")
_TS_EXPECT_ERROR_RE = re.compile(r"@ts-expect-error\b(.*)$")
_ESLINT_DISABLE_RE = re.compile(r"\beslint-disable(?:-(?:next-line|line))?\b(.*)$")

_NOT_IMPLEMENTED_RE = re.compile(
    r"\b(?:not\s+implemented|unimplemented|todo\s*:\s*implement)\b",
    re.IGNORECASE,
)
_DEBUG_LOG_RE = re.compile(r"(?:^|\b|\[)debug(?:\b|\]|:)", re.IGNORECASE)

_TEST_CALLEE_ROOTS: frozenset[str] = frozenset({"it", "test"})
_TEST_SKIP_MODIFIERS: frozenset[str] = frozenset({"skip", "todo", "skipIf"})
_TEST_ACTIVE_MODIFIERS: frozenset[str] = frozenset(
    {"only", "concurrent", "sequential", "fails", "each", "for"}
)

_MOCK_ONLY_MATCHERS: frozenset[str] = frozenset(
    {
        "toHaveBeenCalled",
        "toHaveBeenCalledTimes",
        "toHaveBeenCalledWith",
        "toHaveBeenLastCalledWith",
        "toHaveBeenNthCalledWith",
        "toHaveBeenCalledOnce",
        "toHaveReturned",
        "toHaveReturnedTimes",
        "toHaveReturnedWith",
        "toHaveLastReturnedWith",
        "toHaveNthReturnedWith",
        "toBeCalled",
        "toBeCalledTimes",
        "toBeCalledWith",
        "lastCalledWith",
        "nthCalledWith",
    }
)

_EQUALITY_MATCHERS: frozenset[str] = frozenset(
    {"toBe", "toEqual", "toStrictEqual", "equal", "eq", "eql", "deepEqual"}
)

_ASSERT_TAUTOLOGY_FUNCS: frozenset[str] = frozenset(
    {"strictEqual", "equal", "deepEqual", "deepStrictEqual"}
)

_LITERAL_NODE_TYPES: frozenset[str] = frozenset(
    {"true", "false", "null", "undefined", "number", "string"}
)


@lru_cache(maxsize=4)
def _get_parser(kind: Literal["typescript", "tsx", "javascript"]) -> Parser:
    """Return a cached tree-sitter ``Parser`` for TypeScript, TSX, or JavaScript."""
    if kind == "typescript":
        lang = Language(ts_typescript.language_typescript())
    elif kind == "tsx":
        lang = Language(ts_typescript.language_tsx())
    else:
        lang = Language(ts_javascript.language())
    return Parser(lang)


def _node_text(node: Node | None) -> str:
    if node is None or node.text is None:
        return ""
    return node.text.decode("utf-8", errors="replace")


def _unquote_js_string(node: Node) -> str | None:
    """Extract string content from a JS/TS ``string`` or simple ``template_string`` node."""
    if node.type == "string":
        raw = _node_text(node)
        if len(raw) >= 2 and raw[0] in ("'", '"') and raw[-1] == raw[0]:
            return raw[1:-1]
        return raw
    if node.type == "template_string":
        raw = _node_text(node)
        if len(raw) >= 2 and raw[0] == "`" and raw[-1] == "`":
            return raw[1:-1]
        return raw
    return None


def _dotted_expr(node: Node | None) -> str | None:
    """Extract dotted identifier path (e.g. ``vi.mock``, ``console.log``) from AST nodes."""
    if node is None:
        return None
    if node.type in ("identifier", "property_identifier", "this"):
        return _node_text(node)
    if node.type == "member_expression":
        obj = _dotted_expr(node.child_by_field_name("object"))
        prop = _dotted_expr(node.child_by_field_name("property"))
        if obj and prop:
            return f"{obj}.{prop}"
    return None


def _contains_call(node: Node) -> bool:
    stack = [node]
    while stack:
        cur = stack.pop()
        if cur.type in ("call_expression", "new_expression", "await_expression"):
            return True
        stack.extend(cur.children)
    return False


def _iter_nodes(root: Node) -> list[Node]:
    """Iterative pre-order traversal of a tree-sitter subtree."""
    result: list[Node] = []
    stack: list[Node] = [root]
    while stack:
        cur = stack.pop()
        result.append(cur)
        children = cur.children
        for idx in range(len(children) - 1, -1, -1):
            stack.append(children[idx])
    return result


def _strip_comment_delimiters(raw: str) -> str:
    text = raw.strip()
    if text.startswith("//"):
        return text[2:].strip()
    if text.startswith("/*"):
        inner = text[2:]
        if inner.endswith("*/"):
            inner = inner[:-2]
        return inner.strip()
    return text


def _scan_js_suppression_comments(
    comment_nodes: list[Node],
    *,
    file_path: str,
    changed_lines: frozenset[int] | None,
) -> list[Finding]:
    """Detect ``@ts-ignore``, ``@ts-nocheck``, bare ``@ts-expect-error``, and ``eslint-disable``."""
    findings: list[Finding] = []
    for node in comment_nodes:
        start_line = node.start_point.row + 1
        end_line = node.end_point.row + 1
        if not line_range_intersects(start_line, end_line, changed_lines):
            continue

        raw = _node_text(node)
        lines = raw.splitlines()
        for offset, raw_part in enumerate(lines):
            cur_line = start_line + offset
            if changed_lines is not None and cur_line not in changed_lines:
                continue

            cleaned = _strip_comment_delimiters(raw_part).lstrip("*").strip()
            col_base = (node.start_point.column + 1) if offset == 0 else 1

            if _TS_IGNORE_RE.search(cleaned):
                findings.append(
                    Finding(
                        rule_id=SV004_RULE_ID,
                        severity="error",
                        category="type-suppression",
                        message=(
                            "Type suppression '@ts-ignore' introduced; fix the underlying type "
                            "error or use '@ts-expect-error <explanation>'."
                        ),
                        file_path=file_path,
                        start_line=cur_line,
                        start_column=col_base,
                        end_line=cur_line,
                        end_column=col_base + len(raw_part),
                        properties={"category": "type-suppression", "directive": "@ts-ignore"},
                    )
                )

            if _TS_NOCHECK_RE.search(cleaned):
                findings.append(
                    Finding(
                        rule_id=SV004_RULE_ID,
                        severity="error",
                        category="type-suppression",
                        message=(
                            "File-wide type suppression '@ts-nocheck' disables TypeScript checks."
                        ),
                        file_path=file_path,
                        start_line=cur_line,
                        start_column=col_base,
                        end_line=cur_line,
                        end_column=col_base + len(raw_part),
                        properties={"category": "type-suppression", "directive": "@ts-nocheck"},
                    )
                )

            expect_match = _TS_EXPECT_ERROR_RE.search(cleaned)
            if expect_match is not None:
                explanation = expect_match.group(1).strip(" \t:-*/")
                if not any(ch.isalnum() for ch in explanation):
                    findings.append(
                        Finding(
                            rule_id=SV004_RULE_ID,
                            severity="error",
                            category="type-suppression",
                            message=(
                                "Bare '@ts-expect-error' without explanation text; explain why "
                                "the type error is expected."
                            ),
                            file_path=file_path,
                            start_line=cur_line,
                            start_column=col_base,
                            end_line=cur_line,
                            end_column=col_base + len(raw_part),
                            properties={
                                "category": "type-suppression",
                                "directive": "@ts-expect-error",
                            },
                        )
                    )

            eslint_match = _ESLINT_DISABLE_RE.search(cleaned)
            if eslint_match is not None:
                tail = eslint_match.group(1)
                # Strip optional "-- explanation" before checking for explicit rule names.
                rules_part = tail.split("--", 1)[0].strip(" \t,*/")
                if not any(ch.isalnum() for ch in rules_part):
                    findings.append(
                        Finding(
                            rule_id=SV004_RULE_ID,
                            severity="error",
                            category="lint-suppression",
                            message=(
                                "Bare 'eslint-disable' without specific rule names; name the "
                                "exact ESLint rule(s) being suppressed."
                            ),
                            file_path=file_path,
                            start_line=cur_line,
                            start_column=col_base,
                            end_line=cur_line,
                            end_column=col_base + len(raw_part),
                            properties={
                                "category": "lint-suppression",
                                "directive": "eslint-disable",
                            },
                        )
                    )
    return findings


def _get_call_args(call_node: Node) -> list[Node]:
    args_node = call_node.child_by_field_name("arguments")
    if args_node is None:
        return []
    return [child for child in args_node.named_children if child.type != "comment"]


def _is_test_call(call_node: Node) -> tuple[bool, str, Node | None]:
    """Check if ``call_node`` is a test definition (``it(...)``, ``test(...)``, ``it.each``).

    Returns ``(is_test, test_label, callback_node)``.
    """
    fn = call_node.child_by_field_name("function")
    if fn is None:
        return False, "", None

    is_match = False
    # Case 1: it(...) / test(...)
    if fn.type == "identifier" and _node_text(fn) in _TEST_CALLEE_ROOTS:
        is_match = True
    # Case 2: it.only(...) / test.concurrent(...) (excludes it.skip / it.todo)
    elif fn.type == "member_expression":
        dotted = _dotted_expr(fn)
        if dotted:
            parts = dotted.split(".")
            if parts[0] in _TEST_CALLEE_ROOTS:
                modifiers = parts[1:]
                if any(m in _TEST_SKIP_MODIFIERS for m in modifiers):
                    return False, "", None
                if all(m in _TEST_ACTIVE_MODIFIERS for m in modifiers):
                    is_match = True
    # Case 3: it.each([...])("label", () => { ... }) / test.for([...])(...)
    elif fn.type == "call_expression":
        inner_fn = fn.child_by_field_name("function")
        dotted = _dotted_expr(inner_fn)
        if dotted:
            parts = dotted.split(".")
            if parts[0] in _TEST_CALLEE_ROOTS and parts[-1] in ("each", "for"):
                if any(m in _TEST_SKIP_MODIFIERS for m in parts[1:]):
                    return False, "", None
                is_match = True

    if not is_match:
        return False, "", None

    args = _get_call_args(call_node)
    if len(args) < 2:
        return False, "", None

    label = _unquote_js_string(args[0]) or _node_text(args[0])[:40]
    callback: Node | None = None
    for arg in args[1:]:
        if arg.type in ("arrow_function", "function_expression", "function"):
            callback = arg
            break
    if callback is None:
        return False, "", None
    return True, label, callback


def _unwrap_expect_chain(
    call_node: Node,
) -> tuple[Node, list[str], str, list[Node]] | None:
    """If ``call_node`` is ``expect(arg)[.not|.resolves|.rejects].matcher(m_args)``, parse it.

    Returns ``(expect_call, modifiers, matcher_name, matcher_args)``.
    """
    fn = call_node.child_by_field_name("function")
    if fn is None or fn.type != "member_expression":
        return None

    matcher_node = fn.child_by_field_name("property")
    if matcher_node is None:
        return None
    matcher_name = _node_text(matcher_node)

    modifiers: list[str] = []
    cur = fn.child_by_field_name("object")
    while cur is not None and cur.type == "member_expression":
        prop = cur.child_by_field_name("property")
        if prop is not None:
            modifiers.append(_node_text(prop))
        cur = cur.child_by_field_name("object")

    if cur is None or cur.type != "call_expression":
        return None
    expect_fn = cur.child_by_field_name("function")
    if expect_fn is None or _dotted_expr(expect_fn) not in ("expect", "expectTypeOf"):
        return None

    modifiers.reverse()
    return cur, modifiers, matcher_name, _get_call_args(call_node)


def _normalize_expr_text(node: Node) -> str:
    return re.sub(r"\s+", "", _node_text(node))


def _is_tautological_expect(
    expect_call: Node,
    modifiers: list[str],
    matcher_name: str,
    matcher_args: list[Node],
) -> bool:
    """Return True if an ``expect(...).matcher(...)`` call is trivially tautological."""
    expect_args = _get_call_args(expect_call)
    if not expect_args:
        return False
    subject = expect_args[0]
    negated = "not" in modifiers

    # Negated pure literal inequality: `expect(true).not.toBe(false)`, `expect(1).not.toBe(2)`
    if negated:
        if matcher_name in _EQUALITY_MATCHERS and matcher_args:
            expected = matcher_args[0]
            if subject.type in _LITERAL_NODE_TYPES and expected.type in _LITERAL_NODE_TYPES:
                return _normalize_expr_text(subject) != _normalize_expr_text(expected)
        return False

    # Positive equality matchers: `expect(true).toBe(true)`, `expect(1).toEqual(1)`, etc.
    if matcher_name in _EQUALITY_MATCHERS and matcher_args:
        expected = matcher_args[0]
        if not _contains_call(subject) and _normalize_expr_text(subject) == _normalize_expr_text(
            expected
        ):
            return True

    if matcher_name == "toBeTruthy" and subject.type == "true":
        return True
    if matcher_name == "toBeFalsy" and subject.type in ("false", "null", "undefined"):
        return True
    if matcher_name == "toBeNull" and subject.type == "null":
        return True
    if matcher_name == "toBeUndefined" and subject.type == "undefined":
        return True
    return matcher_name == "toBeDefined" and subject.type in (
        "true",
        "false",
        "number",
        "string",
    )


def _classify_js_assertion_call(
    call_node: Node,
    *,
    assertion_helpers: frozenset[str],
) -> Literal["behavioral", "mock", "tautological", "none"]:
    # 1. expect(...).matcher(...)
    chain = _unwrap_expect_chain(call_node)
    if chain is not None:
        expect_call, modifiers, matcher_name, matcher_args = chain
        if matcher_name in _MOCK_ONLY_MATCHERS:
            return "mock"
        if _is_tautological_expect(expect_call, modifiers, matcher_name, matcher_args):
            return "tautological"
        return "behavioral"

    fn = call_node.child_by_field_name("function")
    dotted = _dotted_expr(fn)
    if not dotted:
        return "none"

    parts = dotted.split(".")
    leaf = parts[-1]
    leaf_lower = leaf.lower()
    args = _get_call_args(call_node)

    # 2. node:assert / chai assert(...) and assert.*(...)
    if dotted == "assert" or (len(parts) >= 2 and parts[0] == "assert"):
        if leaf in ("assert", "ok") and args:
            if args[0].type == "true":
                return "tautological"
            return "behavioral"
        if leaf in _ASSERT_TAUTOLOGY_FUNCS and len(args) >= 2:
            if not _contains_call(args[0]) and (
                _normalize_expr_text(args[0]) == _normalize_expr_text(args[1])
            ):
                return "tautological"
            return "behavioral"
        return "behavioral"

    # 3. Bare expect(...) without matcher is handled at its enclosing matcher call,
    #    unless used standalone like `expectTypeOf(...)`.
    if dotted == "expect":
        parent = call_node.parent
        if parent is not None and parent.type == "member_expression":
            return "none"
        return "none"

    if dotted in ("expectTypeOf", "assertType", "fail"):
        return "behavioral"

    # 4. Assertion helper functions (e.g. assertValidResponse, _assertSchema)
    if leaf_lower.startswith(("assert", "_assert")) or leaf in assertion_helpers:
        return "behavioral"

    return "none"


def _collect_js_assertion_helpers(root: Node) -> frozenset[str]:
    """Identify non-test helper functions in the same JS/TS file that contain real assertions."""
    helpers: set[str] = set()
    for node in _iter_nodes(root):
        fn_name: str | None = None
        body: Node | None = None
        if node.type == "function_declaration":
            name_node = node.child_by_field_name("name")
            fn_name = _node_text(name_node) if name_node is not None else None
            body = node.child_by_field_name("body")
        elif node.type == "variable_declarator":
            name_node = node.child_by_field_name("name")
            val_node = node.child_by_field_name("value")
            if name_node is not None and val_node is not None and val_node.type in (
                "arrow_function",
                "function_expression",
            ):
                fn_name = _node_text(name_node)
                body = val_node.child_by_field_name("body")

        if not fn_name or body is None:
            continue
        for sub in _iter_nodes(body):
            if sub.type == "call_expression":
                kind = _classify_js_assertion_call(sub, assertion_helpers=frozenset())
                if kind in ("behavioral", "mock"):
                    helpers.add(fn_name)
                    break
    return frozenset(helpers)


def _extract_js_mock_info(call_node: Node) -> tuple[bool, str | None]:
    """Detect Vitest/Jest mock calls and return ``(is_mock_setup, optional_module_specifier)``."""
    dotted = _dotted_expr(call_node.child_by_field_name("function"))
    if not dotted:
        return False, None

    if dotted in ("vi.mock", "jest.mock", "vi.doMock", "jest.doMock"):
        args = _get_call_args(call_node)
        spec = _unquote_js_string(args[0]) if args else None
        return True, spec

    if dotted in (
        "vi.fn",
        "jest.fn",
        "vi.spyOn",
        "jest.spyOn",
        "vi.stubGlobal",
        "mock.fn",
        "mock.method",
    ):
        return True, None

    return False, None


def _is_empty_statement_block(block: Node | None) -> bool:
    """Return True if a JS/TS ``statement_block`` contains zero non-comment statements."""
    if block is None or block.type != "statement_block":
        return False
    for child in block.named_children:
        if child.type == "comment":
            continue
        if child.type == "empty_statement":
            continue
        return False
    return True


def _is_not_implemented_throw(throw_node: Node) -> bool:
    """Return True for ``throw new Error('not implemented')`` / ``throw Error(...)``."""
    for child in throw_node.named_children:
        if child.type in ("new_expression", "call_expression"):
            ctor = child.child_by_field_name("constructor") or child.child_by_field_name("function")
            ctor_name = _dotted_expr(ctor)
            if ctor_name is None or ctor_name.rsplit(".", 1)[-1] not in (
                "Error",
                "NotImplementedError",
            ):
                continue
            if ctor_name.rsplit(".", 1)[-1] == "NotImplementedError":
                return True
            args = _get_call_args(child)
            if args:
                msg = _unquote_js_string(args[0])
                if msg is not None and _NOT_IMPLEMENTED_RE.search(msg):
                    return True
    return False


def analyze_ts_js_source(
    source: str,
    *,
    file_path: str,
    file_kind: FileKind,
    config: SlopVetConfig | None = None,
    changed_lines: frozenset[int] | None = None,
    modified_targets: ModifiedTargetIndex | None = None,
) -> AnalysisResult:
    """Run diff-scoped TypeScript/TSX/JavaScript/JSX AST + Unicode analysis (SV001-SV006)."""
    started = time.perf_counter()
    cfg = config if config is not None else SlopVetConfig.default()
    targets = modified_targets if modified_targets is not None else ModifiedTargetIndex()
    is_test = cfg.is_test_file(file_path)
    source_lines = source.splitlines()

    parser_kind: Literal["typescript", "tsx", "javascript"]
    if file_kind == "typescript":
        parser_kind = "typescript"
    elif file_kind == "tsx":
        parser_kind = "tsx"
    else:
        parser_kind = "javascript"

    raw_findings: list[Finding] = []

    # SV006: Invisible / bidi Unicode anywhere in raw source code
    unicode_findings, invisible_chars = scan_code_unicode(
        source,
        file_path=file_path,
        changed_lines=changed_lines,
    )
    raw_findings.extend(unicode_findings)

    parser = _get_parser(parser_kind)
    tree = parser.parse(source.encode("utf-8"))
    root = tree.root_node
    all_nodes = _iter_nodes(root)

    comment_nodes = [n for n in all_nodes if n.type == "comment"]
    ignores_by_line = collect_inline_ignores(
        ((n.start_point.row + 1, _node_text(n)) for n in comment_nodes),
        style="js",
    )

    # SV004: Suppression comments (@ts-ignore, @ts-nocheck, bare @ts-expect-error / eslint-disable)
    raw_findings.extend(
        _scan_js_suppression_comments(
            comment_nodes,
            file_path=file_path,
            changed_lines=changed_lines,
        )
    )

    # Track reported SV002 self-mock node IDs so top-level and in-test scans don't duplicate.
    reported_self_mock_ids: set[int] = set()

    # Walk AST for SV003, SV004 (`as any`), SV005, and top-level SV002 (`vi.mock` / `jest.mock`).
    for node in all_nodes:
        start_line = node.start_point.row + 1
        start_col = node.start_point.column + 1
        end_line = node.end_point.row + 1
        end_col = node.end_point.column + 1

        # SV004: `as any` type assertion
        if node.type == "as_expression" and line_range_intersects(
            start_line, end_line, changed_lines
        ):
            named = node.named_children
            if (
                len(named) >= 2
                and named[-1].type == "predefined_type"
                and _node_text(named[-1]) == "any"
            ):
                raw_findings.append(
                    Finding(
                        rule_id=SV004_RULE_ID,
                        severity="error",
                        category="type-suppression",
                        message="Type escape hatch 'as any' bypasses TypeScript type safety.",
                        file_path=file_path,
                        start_line=start_line,
                        start_column=start_col,
                        end_line=end_line,
                        end_column=end_col,
                        properties={"category": "type-suppression", "directive": "as any"},
                    )
                )

        # SV003: Empty `catch (e) {}` or `catch {}`
        elif node.type == "catch_clause" and line_range_intersects(
            start_line, end_line, changed_lines
        ):
            body = node.child_by_field_name("body")
            if _is_empty_statement_block(body):
                raw_findings.append(
                    Finding(
                        rule_id=SV003_RULE_ID,
                        severity="error",
                        category="silent-exception",
                        message=(
                            "Silent empty 'catch {}' block swallows errors without logging, "
                            "rethrow, return, or auditable inline ignore."
                        ),
                        file_path=file_path,
                        start_line=start_line,
                        start_column=start_col,
                        end_line=end_line,
                        end_column=end_col,
                        properties={"category": "silent-exception", "construct": "catch_clause"},
                    )
                )

        # SV003: Promise `.catch(() => {})` / `.catch(function () {})`
        elif node.type == "call_expression":
            fn = node.child_by_field_name("function")
            if (
                fn is not None
                and fn.type == "member_expression"
                and _node_text(fn.child_by_field_name("property")) == "catch"
                and line_range_intersects(start_line, end_line, changed_lines)
            ):
                args = _get_call_args(node)
                if len(args) == 1 and args[0].type in ("arrow_function", "function_expression"):
                    cb_body = args[0].child_by_field_name("body")
                    if _is_empty_statement_block(cb_body):
                        raw_findings.append(
                            Finding(
                                rule_id=SV003_RULE_ID,
                                severity="error",
                                category="silent-exception",
                                message=(
                                    "Silent '.catch(() => {})' swallows rejected promises without "
                                    "handling or auditable inline ignore."
                                ),
                                file_path=file_path,
                                start_line=start_line,
                                start_column=start_col,
                                end_line=end_line,
                                end_column=end_col,
                                properties={
                                    "category": "silent-exception",
                                    "construct": "promise.catch",
                                },
                            )
                        )

            # SV005: Production debug logs (`console.debug(...)`, `console.log("DEBUG"...)`)
            if not is_test and line_range_intersects(start_line, end_line, changed_lines):
                dotted = _dotted_expr(fn)
                if dotted == "console.debug":
                    raw_findings.append(
                        Finding(
                            rule_id=SV005_RULE_ID,
                            severity="error",
                            category="debug-leftover",
                            message="Debug leftover 'console.debug(...)' found in production code.",
                            file_path=file_path,
                            start_line=start_line,
                            start_column=start_col,
                            end_line=end_line,
                            end_column=end_col,
                            properties={"category": "debug-leftover", "symbol": "console.debug"},
                        )
                    )
                elif dotted == "console.log":
                    args = _get_call_args(node)
                    if args:
                        first_str = _unquote_js_string(args[0])
                        if first_str is not None and _DEBUG_LOG_RE.search(first_str):
                            raw_findings.append(
                                Finding(
                                    rule_id=SV005_RULE_ID,
                                    severity="error",
                                    category="debug-leftover",
                                    message=(
                                        "Debug leftover 'console.log(\"DEBUG\"...)' found in "
                                        "production code."
                                    ),
                                    file_path=file_path,
                                    start_line=start_line,
                                    start_column=start_col,
                                    end_line=end_line,
                                    end_column=end_col,
                                    properties={
                                        "category": "debug-leftover",
                                        "symbol": "console.log",
                                    },
                                )
                            )

            # SV002: Top-level or in-file `vi.mock` / `jest.mock` targeting modified module
            if (
                is_test
                and not targets.is_empty
                and line_range_intersects(start_line, end_line, changed_lines)
            ):
                is_mock, spec = _extract_js_mock_info(node)
                if is_mock and spec is not None:
                    matched_mod = targets.match_js_specifier(spec, from_file=file_path)
                    if matched_mod is not None:
                        reported_self_mock_ids.add(node.id)
                        raw_findings.append(
                            Finding(
                                rule_id=SV002_RULE_ID,
                                severity="error",
                                category="self-mocking-test",
                                message=(
                                    f"Test mocks '{spec}', which targets modified production "
                                    f"module '{matched_mod}' in the same diff."
                                ),
                                file_path=file_path,
                                start_line=start_line,
                                start_column=start_col,
                                end_line=end_line,
                                end_column=end_col,
                                properties={
                                    "category": "self-mocking-test",
                                    "mockTarget": spec,
                                    "modifiedModule": matched_mod,
                                },
                            )
                        )

        # SV005: `debugger;` statement in production code
        elif node.type == "debugger_statement":
            if not is_test and line_range_intersects(start_line, end_line, changed_lines):
                raw_findings.append(
                    Finding(
                        rule_id=SV005_RULE_ID,
                        severity="error",
                        category="debug-leftover",
                        message="Debug leftover 'debugger;' statement found in production code.",
                        file_path=file_path,
                        start_line=start_line,
                        start_column=start_col,
                        end_line=end_line,
                        end_column=end_col,
                        properties={"category": "debug-leftover", "symbol": "debugger"},
                    )
                )

        # SV005: `throw new Error("not implemented")` in production code
        elif (
            node.type == "throw_statement"
            and not is_test
            and line_range_intersects(start_line, end_line, changed_lines)
            and _is_not_implemented_throw(node)
        ):
                raw_findings.append(
                    Finding(
                        rule_id=SV005_RULE_ID,
                        severity="error",
                        category="production-stub",
                        message=(
                            "Production stub 'throw new Error(\"not implemented\")' found in "
                            "production code."
                        ),
                        file_path=file_path,
                        start_line=start_line,
                        start_column=start_col,
                        end_line=end_line,
                        end_column=end_col,
                        properties={"category": "production-stub", "symbol": "not implemented"},
                    )
                )

    # SV001 & SV002 (per-test checks) inside test files
    if is_test:
        assertion_helpers = _collect_js_assertion_helpers(root)
        for node in all_nodes:
            if node.type != "call_expression":
                continue
            is_test_fn, label, callback = _is_test_call(node)
            if not is_test_fn or callback is None:
                continue

            start_line = node.start_point.row + 1
            start_col = node.start_point.column + 1
            end_line = node.end_point.row + 1
            end_col = node.end_point.column + 1
            if not line_range_intersects(start_line, end_line, changed_lines):
                continue

            behavioral_asserts = 0
            mock_asserts = 0
            tautological_asserts = 0
            mock_count = 0
            has_self_mock = False

            for sub in _iter_nodes(callback):
                if sub.type != "call_expression":
                    continue
                if sub.id in reported_self_mock_ids:
                    has_self_mock = True

                assert_kind = _classify_js_assertion_call(
                    sub,
                    assertion_helpers=assertion_helpers,
                )
                if assert_kind == "behavioral":
                    behavioral_asserts += 1
                elif assert_kind == "mock":
                    mock_asserts += 1
                elif assert_kind == "tautological":
                    tautological_asserts += 1

                is_mock, _ = _extract_js_mock_info(sub)
                if is_mock:
                    mock_count += 1

            # SV001: Assertionless or tautological test
            if behavioral_asserts == 0 and mock_asserts == 0:
                if tautological_asserts > 0:
                    msg = (
                        f"Tautological test '{label}' contains only trivial assertions "
                        f"({tautological_asserts} tautological, 0 real assertions)."
                    )
                    cat = "tautological-test"
                else:
                    msg = f"Assertionless test '{label}' contains no assertions."
                    cat = "assertionless-test"
                raw_findings.append(
                    Finding(
                        rule_id=SV001_RULE_ID,
                        severity="error",
                        category=cat,
                        message=msg,
                        file_path=file_path,
                        start_line=start_line,
                        start_column=start_col,
                        end_line=end_line,
                        end_column=end_col,
                        properties={
                            "category": cat,
                            "testName": label,
                            "tautologicalAsserts": tautological_asserts,
                        },
                    )
                )

            # SV002: Over-mocked test exceeding ratio with zero real behavioral assertions
            if (
                not has_self_mock
                and behavioral_asserts == 0
                and mock_count >= cfg.min_mocks_for_ratio
                and float(mock_count) >= cfg.mock_ratio_threshold
            ):
                raw_findings.append(
                    Finding(
                        rule_id=SV002_RULE_ID,
                        severity="error",
                        category="over-mocked-test",
                        message=(
                            f"Over-mocked test '{label}' sets up {mock_count} mocks with "
                            f"0 behavioral assertions (threshold: {cfg.mock_ratio_threshold:.1f})."
                        ),
                        file_path=file_path,
                        start_line=start_line,
                        start_column=start_col,
                        end_line=end_line,
                        end_column=end_col,
                        properties={
                            "category": "over-mocked-test",
                            "testName": label,
                            "mockCount": mock_count,
                            "mockAsserts": mock_asserts,
                            "behavioralAsserts": behavioral_asserts,
                            "threshold": cfg.mock_ratio_threshold,
                        },
                    )
                )

    final = finalize_findings(
        raw_findings,
        config=cfg,
        ignores_by_line=ignores_by_line,
        source_lines=source_lines,
        style="js",
    )
    duration_ms = round((time.perf_counter() - started) * 1000.0, 3)
    return AnalysisResult.for_code(
        file_path=file_path,
        lang=parser_kind,
        findings=final,
        invisible_chars=tuple(invisible_chars),
        duration_ms=duration_ms,
    )
