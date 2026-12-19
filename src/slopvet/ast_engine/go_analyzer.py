"""Go AST analyzer (rules SV001, SV003, SV004, SV006) via ``tree-sitter-go``."""

from __future__ import annotations

import re
import time
from collections.abc import Iterable
from functools import lru_cache
from typing import Literal

import tree_sitter_go as ts_go
from tree_sitter import Language, Node, Parser

from ..config import SlopVetConfig, collect_inline_ignores
from ..models import (
    SV001_RULE_ID,
    SV003_RULE_ID,
    SV004_RULE_ID,
    AnalysisResult,
    Finding,
)
from .common import (
    finalize_findings,
    line_range_intersects,
    scan_code_unicode,
)

# Official Go generated-file header specification (https://go.dev/s/generatedcode).
_GENERATED_GO_HEADER_RE = re.compile(r"^// Code generated .* DO NOT EDIT\.$")

# Anchored to the start of a comment so prose mentioning "nolint" is never flagged.
_GO_NOLINT_DIRECTIVE_RE = re.compile(r"^nolint\b(.*)$")
_GO_NOLINT_LINTERS_RE = re.compile(
    r"^:\s*([A-Za-z0-9_-]+(?:\s*,\s*[A-Za-z0-9_-]+)*)(.*)$"
)

_TESTING_FAILURE_METHODS: frozenset[str] = frozenset(
    {"Error", "Errorf", "Fatal", "Fatalf", "Fail", "FailNow"}
)
_TESTING_SKIP_OR_HELPER_METHODS: frozenset[str] = frozenset(
    {"Skip", "Skipf", "SkipNow", "Helper"}
)

_TESTIFY_PACKAGES: frozenset[str] = frozenset({"assert", "require"})
_OTHER_ASSERT_CONSTRUCTORS: frozenset[str] = frozenset(
    {"is.New", "gomega.NewWithT", "NewWithT", "qt.New"}
)

_TESTIFY_EQUALITY_METHODS: frozenset[str] = frozenset(
    {"Equal", "EqualValues", "Exactly", "Same", "JSONEq", "YAMLEq"}
)
_TESTIFY_INEQUALITY_METHODS: frozenset[str] = frozenset({"NotEqual", "NotSame"})

_GO_LITERAL_NODE_TYPES: frozenset[str] = frozenset(
    {
        "true",
        "false",
        "nil",
        "int_literal",
        "float_literal",
        "imaginary_literal",
        "rune_literal",
        "interpreted_string_literal",
        "raw_string_literal",
    }
)

_GO_NON_ERROR_BUILTINS: frozenset[str] = frozenset(
    {
        # Predeclared builtin functions that never return an error
        "append",
        "cap",
        "clear",
        "close",
        "complex",
        "copy",
        "delete",
        "imag",
        "len",
        "make",
        "max",
        "min",
        "new",
        "panic",
        "print",
        "println",
        "real",
        "recover",
        # Predeclared scalar type conversions
        "any",
        "bool",
        "byte",
        "comparable",
        "complex64",
        "complex128",
        "error",
        "float32",
        "float64",
        "int",
        "int8",
        "int16",
        "int32",
        "int64",
        "rune",
        "string",
        "uint",
        "uint8",
        "uint16",
        "uint32",
        "uint64",
        "uintptr",
    }
)


@lru_cache(maxsize=1)
def _get_parser() -> Parser:
    """Return a cached tree-sitter ``Parser`` for Go."""
    return Parser(Language(ts_go.language()))


def _node_text(node: Node | None) -> str:
    if node is None or node.text is None:
        return ""
    return node.text.decode("utf-8", errors="replace")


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


def _normalize_expr_text(node: Node) -> str:
    return re.sub(r"\s+", "", _node_text(node))


def _unwrap_parens(node: Node | None) -> Node | None:
    cur = node
    while cur is not None and cur.type == "parenthesized_expression":
        named = [c for c in cur.named_children if c.type != "comment"]
        if not named:
            return cur
        cur = named[0]
    return cur


def _contains_call(node: Node) -> bool:
    stack = [node]
    while stack:
        cur = stack.pop()
        if cur.type == "call_expression":
            return True
        stack.extend(cur.children)
    return False


def _dotted_expr(node: Node | None) -> str | None:
    """Extract dotted selector path (e.g. ``t.Errorf``, ``assert.Equal``) from Go AST nodes."""
    if node is None:
        return None
    if node.type in ("identifier", "field_identifier", "package_identifier", "type_identifier"):
        return _node_text(node)
    if node.type == "selector_expression":
        operand = _dotted_expr(node.child_by_field_name("operand"))
        field = _dotted_expr(node.child_by_field_name("field"))
        if operand and field:
            return f"{operand}.{field}"
    return None


def _get_call_args(call_node: Node) -> list[Node]:
    args_node = call_node.child_by_field_name("arguments")
    if args_node is None:
        return []
    return [child for child in args_node.named_children if child.type != "comment"]


def _is_generated_go_file(root: Node) -> bool:
    """Return True if the file carries a top-level Go generated-code header comment."""
    for child in root.children:
        if child.type == "comment":
            first_line = _node_text(child).splitlines()[0].strip()
            if _GENERATED_GO_HEADER_RE.match(first_line):
                return True
    return False


def _extract_testing_import_alias(root: Node) -> str:
    """Return the package identifier used for stdlib ``testing`` (default ``'testing'``)."""
    for node in _iter_nodes(root):
        if node.type != "import_spec":
            continue
        path_node = node.child_by_field_name("path")
        raw_path = _node_text(path_node).strip('"`')
        if raw_path != "testing":
            continue
        name_node = node.child_by_field_name("name")
        if name_node is not None:
            alias = _node_text(name_node)
            if alias and alias not in (".", "_"):
                return alias
    return "testing"


def _param_testing_kind(
    param_decl: Node,
    testing_alias: str,
) -> tuple[str | None, tuple[str, ...]]:
    """Inspect a ``parameter_declaration`` and return ``('T'|'TB'|'M'|'B'|'F'|None, names)``."""
    type_node = param_decl.child_by_field_name("type")
    if type_node is None:
        return None, ()

    kind: str | None = None
    if type_node.type == "pointer_type":
        named = [c for c in type_node.named_children if c.type != "comment"]
        if len(named) == 1 and named[0].type == "qualified_type":
            pkg = _node_text(named[0].child_by_field_name("package"))
            type_name = _node_text(named[0].child_by_field_name("name"))
            if pkg == testing_alias and type_name in ("T", "M", "B", "F"):
                kind = type_name
    elif type_node.type == "qualified_type":
        pkg = _node_text(type_node.child_by_field_name("package"))
        type_name = _node_text(type_node.child_by_field_name("name"))
        if pkg == testing_alias and type_name == "TB":
            kind = "TB"

    if kind is None:
        return None, ()

    names: list[str] = []
    for idx, child in enumerate(param_decl.children):
        if param_decl.field_name_for_child(idx) == "name" and child.type == "identifier":
            ident = _node_text(child)
            if ident and ident != "_":
                names.append(ident)
    return kind, tuple(names)


def _is_go_test_function(
    fn_node: Node,
    *,
    testing_alias: str,
) -> tuple[bool, str, tuple[str, ...]]:
    """Return ``(is_test_func, name, t_param_names)`` for Go ``func TestXxx(t *testing.T)``."""
    if fn_node.type != "function_declaration":
        return False, "", ()

    name_node = fn_node.child_by_field_name("name")
    fn_name = _node_text(name_node)
    if not fn_name.startswith("Test") or fn_name == "TestMain":
        return False, "", ()
    # Go's `go test` only runs Test functions whose 5th character (if any) is not lowercase.
    if len(fn_name) > 4 and fn_name[4].islower():
        return False, "", ()

    params_node = fn_node.child_by_field_name("parameters")
    if params_node is None:
        return False, "", ()

    param_decls = [c for c in params_node.named_children if c.type == "parameter_declaration"]
    if len(param_decls) != 1:
        return False, "", ()

    kind, names = _param_testing_kind(param_decls[0], testing_alias)
    if kind != "T" or len(names) > 1:
        return False, "", ()

    return True, fn_name, names


def _collect_t_var_names_in_subtree(
    body: Node,
    initial_names: Iterable[str],
    *,
    testing_alias: str,
) -> frozenset[str]:
    """Collect ``*testing.T`` / ``testing.TB`` variable names in a function and nested subtests."""
    names: set[str] = set(initial_names)
    for node in _iter_nodes(body):
        if node.type == "parameter_declaration":
            kind, param_names = _param_testing_kind(node, testing_alias)
            if kind in ("T", "TB"):
                names.update(param_names)
    return frozenset(names)


def _collect_assert_instance_vars(body: Node) -> tuple[frozenset[str], frozenset[str]]:
    """Identify local assertion instances (``a := assert.New(t)``, ``is := is.New(t)``, etc.).

    Returns ``(testify_instance_vars, other_assert_instance_vars)``.
    """
    testify_vars: set[str] = set()
    other_vars: set[str] = set()

    for node in _iter_nodes(body):
        if node.type not in ("short_var_declaration", "assignment_statement"):
            continue
        left = node.child_by_field_name("left")
        right = node.child_by_field_name("right")
        if left is None or right is None:
            continue
        lhs_nodes = [c for c in left.named_children if c.type != "comment"]
        rhs_nodes = [c for c in right.named_children if c.type != "comment"]
        if len(lhs_nodes) != len(rhs_nodes):
            continue
        for lhs, rhs in zip(lhs_nodes, rhs_nodes, strict=False):
            if lhs.type != "identifier" or rhs.type != "call_expression":
                continue
            var_name = _node_text(lhs)
            if not var_name or var_name == "_":
                continue
            callee = _dotted_expr(rhs.child_by_field_name("function"))
            if callee in ("assert.New", "require.New"):
                testify_vars.add(var_name)
            elif callee in _OTHER_ASSERT_CONSTRUCTORS:
                other_vars.add(var_name)

    return frozenset(testify_vars), frozenset(other_vars)


def _direct_block_statements(block: Node | None) -> list[Node]:
    if block is None or block.type != "block":
        return []
    stmts: list[Node] = []
    for child in block.named_children:
        if child.type == "statement_list":
            stmts.extend(c for c in child.named_children if c.type != "comment")
        elif child.type != "comment":
            stmts.append(child)
    return stmts


def _has_unconditional_skip_or_helper(body: Node | None, t_names: frozenset[str]) -> bool:
    """Return True if the function body directly calls ``t.Helper()`` or ``t.Skip*()``."""
    if not t_names:
        return False
    for stmt in _direct_block_statements(body):
        if stmt.type != "expression_statement":
            continue
        for child in stmt.named_children:
            if child.type != "call_expression":
                continue
            dotted = _dotted_expr(child.child_by_field_name("function"))
            if dotted and "." in dotted:
                recv, method = dotted.split(".", 1)
                if recv in t_names and method in _TESTING_SKIP_OR_HELPER_METHODS:
                    return True
    return False


def _is_always_false_condition(expr: Node | None) -> bool:
    """Return True if a Go ``if`` condition is statically always false (tautological guard)."""
    cur = _unwrap_parens(expr)
    if cur is None:
        return False
    if cur.type == "false":
        return True
    if cur.type == "unary_expression":
        op = _node_text(cur.child_by_field_name("operator"))
        operand = _unwrap_parens(cur.child_by_field_name("operand"))
        return op == "!" and operand is not None and operand.type == "true"
    if cur.type == "binary_expression":
        op = _node_text(cur.child_by_field_name("operator"))
        left = _unwrap_parens(cur.child_by_field_name("left"))
        right = _unwrap_parens(cur.child_by_field_name("right"))
        if left is None or right is None:
            return False
        if op == "!=" and not _contains_call(left) and (
            _normalize_expr_text(left) == _normalize_expr_text(right)
        ):
            return True
        if left.type in _GO_LITERAL_NODE_TYPES and right.type in _GO_LITERAL_NODE_TYPES:
            same_lit = _normalize_expr_text(left) == _normalize_expr_text(right)
            if op == "==" and not same_lit:
                return True
            if op == "!=" and same_lit:
                return True
    return False


def _is_tautological_testify_call(
    method_name: str,
    args: list[Node],
    *,
    has_t_arg: bool,
) -> bool:
    """Return True for trivially tautological ``assert.*`` / ``require.*`` calls."""
    offset = 1 if has_t_arg else 0
    val_args = args[offset:]
    if not val_args:
        return False

    first = _unwrap_parens(val_args[0])
    if first is None:
        return False

    if method_name == "True":
        return first.type == "true"
    if method_name == "False":
        return first.type == "false"
    if method_name in ("Nil", "NoError"):
        return first.type == "nil"
    if method_name == "NotNil":
        return first.type in _GO_LITERAL_NODE_TYPES and first.type != "nil"

    if len(val_args) >= 2:
        second = _unwrap_parens(val_args[1])
        if second is None:
            return False
        if method_name in _TESTIFY_EQUALITY_METHODS:
            if not _contains_call(first) and (
                _normalize_expr_text(first) == _normalize_expr_text(second)
            ):
                return True
        elif (
            method_name in _TESTIFY_INEQUALITY_METHODS
            and first.type in _GO_LITERAL_NODE_TYPES
            and second.type in _GO_LITERAL_NODE_TYPES
        ):
            return _normalize_expr_text(first) != _normalize_expr_text(second)

    return False


def _args_pass_t(args: list[Node], t_names: frozenset[str]) -> bool:
    if not t_names:
        return False
    for arg in args:
        unwrapped = _unwrap_parens(arg)
        if unwrapped is not None and unwrapped.type == "identifier" and (
            _node_text(unwrapped) in t_names
        ):
            return True
    return False


def _classify_go_assertion_call(
    call_node: Node,
    *,
    t_names: frozenset[str],
    testify_instance_vars: frozenset[str],
    other_assert_vars: frozenset[str],
    assertion_helpers: frozenset[str],
    inside_always_false_if: bool = False,
) -> Literal["behavioral", "tautological", "none"]:
    """Classify a Go ``call_expression`` inside a test body as behavioral, tautological, or none."""
    fn_node = call_node.child_by_field_name("function")
    if fn_node is None:
        return "none"

    args = _get_call_args(call_node)

    # Chained constructor call: `assert.New(t).Equal(...)` / `require.New(t).NoError(...)`
    if fn_node.type == "selector_expression":
        operand = fn_node.child_by_field_name("operand")
        field = fn_node.child_by_field_name("field")
        method = _node_text(field)
        if operand is not None and operand.type == "call_expression":
            inner_callee = _dotted_expr(operand.child_by_field_name("function"))
            if inner_callee in ("assert.New", "require.New"):
                if _is_tautological_testify_call(method, args, has_t_arg=False):
                    return "tautological"
                return "behavioral"
            if inner_callee in _OTHER_ASSERT_CONSTRUCTORS:
                return "behavioral"

    dotted = _dotted_expr(fn_node)
    if not dotted:
        return "none"

    parts = dotted.split(".")
    leaf = parts[-1]
    leaf_lower = leaf.lower()

    # 1. Direct `testing.T` / `testing.TB` failure calls (`t.Error`, `t.Fatalf`, etc.)
    if len(parts) == 2 and parts[0] in t_names:
        if leaf in _TESTING_FAILURE_METHODS:
            return "tautological" if inside_always_false_if else "behavioral"
        # `t.Run("sub", helperFunc)` where helperFunc is a known assertion helper
        if (
            leaf == "Run"
            and len(args) >= 2
            and args[1].type == "identifier"
            and _node_text(args[1]) in assertion_helpers
        ):
            return "behavioral"
        return "none"

    # 2. Package-level `assert.*` / `require.*` (testify / gotest.tools)
    if len(parts) == 2 and parts[0] in _TESTIFY_PACKAGES:
        if leaf == "New":
            return "none"
        if _is_tautological_testify_call(leaf, args, has_t_arg=True):
            return "tautological"
        return "behavioral"

    # 3. Local testify instance (`a := assert.New(t); a.Equal(...)`)
    if len(parts) == 2 and parts[0] in testify_instance_vars:
        if _is_tautological_testify_call(leaf, args, has_t_arg=False):
            return "tautological"
        return "behavioral"

    # 4. Local assertion library instances (`is := is.New(t)`, `g := gomega.NewWithT(t)`, `qt`)
    if len(parts) == 2 and parts[0] in other_assert_vars:
        return "behavioral"

    # 5. Intra-file helper known to call `t.Helper()` or real assertions
    if leaf in assertion_helpers:
        return "behavioral"

    # 6. External assertion helpers by naming convention
    if leaf_lower.startswith(("assert", "require")):
        return "behavioral"
    if leaf_lower.startswith(("expect", "check", "verify")) and _args_pass_t(args, t_names):
        return "behavioral"

    return "none"


def _collect_go_assertion_helpers(root: Node, *, testing_alias: str) -> frozenset[str]:
    """Identify non-test helper functions in the file that call ``t.Helper()`` or assertions."""
    candidates: list[tuple[str, Node, frozenset[str]]] = []
    for child in root.children:
        if child.type not in ("function_declaration", "method_declaration"):
            continue
        is_test_fn, _, _ = _is_go_test_function(child, testing_alias=testing_alias)
        if is_test_fn:
            continue
        name_node = child.child_by_field_name("name")
        body = child.child_by_field_name("body")
        fn_name = _node_text(name_node)
        if not fn_name or body is None:
            continue

        t_param_names: set[str] = set()
        params_node = child.child_by_field_name("parameters")
        if params_node is not None:
            for p in params_node.named_children:
                if p.type == "parameter_declaration":
                    kind, p_names = _param_testing_kind(p, testing_alias)
                    if kind in ("T", "TB"):
                        t_param_names.update(p_names)
        t_names = _collect_t_var_names_in_subtree(
            body, t_param_names, testing_alias=testing_alias
        )
        candidates.append((fn_name, body, t_names))

    helpers: set[str] = set()
    # Fixed-point pass so helpers calling other same-file helpers are recognized.
    for _ in range(5):
        added = False
        frozen_helpers = frozenset(helpers)
        for fn_name, body, t_names in candidates:
            if fn_name in helpers:
                continue
            if _has_unconditional_skip_or_helper(body, t_names):
                helpers.add(fn_name)
                added = True
                continue
            testify_vars, other_vars = _collect_assert_instance_vars(body)
            for node in _iter_nodes(body):
                if node.type != "call_expression":
                    continue
                kind = _classify_go_assertion_call(
                    node,
                    t_names=t_names,
                    testify_instance_vars=testify_vars,
                    other_assert_vars=other_vars,
                    assertion_helpers=frozen_helpers,
                )
                if kind == "behavioral":
                    helpers.add(fn_name)
                    added = True
                    break
        if not added:
            break

    return frozenset(helpers)


def _walk_test_body_assertions(
    node: Node,
    *,
    t_names: frozenset[str],
    testify_instance_vars: frozenset[str],
    other_assert_vars: frozenset[str],
    assertion_helpers: frozenset[str],
    inside_always_false_if: bool = False,
) -> tuple[int, int]:
    """Count ``(behavioral_asserts, tautological_asserts)`` in a Go test body."""
    behavioral = 0
    tautological = 0

    if node.type == "if_statement":
        cond = node.child_by_field_name("condition")
        consequence = node.child_by_field_name("consequence")
        alternative = node.child_by_field_name("alternative")
        initializer = node.child_by_field_name("initializer")
        always_false = inside_always_false_if or _is_always_false_condition(cond)

        for part, is_false_branch in (
            (initializer, inside_always_false_if),
            (cond, inside_always_false_if),
            (consequence, always_false),
            (alternative, inside_always_false_if),
        ):
            if part is not None:
                b, t = _walk_test_body_assertions(
                    part,
                    t_names=t_names,
                    testify_instance_vars=testify_instance_vars,
                    other_assert_vars=other_assert_vars,
                    assertion_helpers=assertion_helpers,
                    inside_always_false_if=is_false_branch,
                )
                behavioral += b
                tautological += t
        return behavioral, tautological

    if node.type == "call_expression":
        kind = _classify_go_assertion_call(
            node,
            t_names=t_names,
            testify_instance_vars=testify_instance_vars,
            other_assert_vars=other_assert_vars,
            assertion_helpers=assertion_helpers,
            inside_always_false_if=inside_always_false_if,
        )
        if kind == "behavioral":
            behavioral += 1
        elif kind == "tautological":
            tautological += 1

    for child in node.children:
        b, t = _walk_test_body_assertions(
            child,
            t_names=t_names,
            testify_instance_vars=testify_instance_vars,
            other_assert_vars=other_assert_vars,
            assertion_helpers=assertion_helpers,
            inside_always_false_if=inside_always_false_if,
        )
        behavioral += b
        tautological += t

    return behavioral, tautological


def _is_error_identifier(name: str) -> bool:
    """Return True if a Go identifier follows conventional error variable naming."""
    if name in ("err", "error"):
        return True
    if name.endswith(("Err", "Error", "_err", "_error")):
        return True
    return (
        name.startswith("err")
        and len(name) > 3
        and (name[3].isupper() or name[3].isdigit() or name[3] == "_")
    )


def _condition_checks_error_not_nil(expr: Node | None) -> bool:
    """Return True if a Go ``if`` condition checks ``<err_ident> != nil`` (directly or via &&)."""
    cur = _unwrap_parens(expr)
    if cur is None or cur.type != "binary_expression":
        return False

    op = _node_text(cur.child_by_field_name("operator"))
    left = _unwrap_parens(cur.child_by_field_name("left"))
    right = _unwrap_parens(cur.child_by_field_name("right"))
    if left is None or right is None:
        return False

    if op == "&&":
        return _condition_checks_error_not_nil(left) or _condition_checks_error_not_nil(right)

    if op == "!=":
        if left.type == "identifier" and right.type == "nil":
            return _is_error_identifier(_node_text(left))
        if right.type == "identifier" and left.type == "nil":
            return _is_error_identifier(_node_text(right))

    return False


def _is_empty_go_block(block: Node | None) -> bool:
    """Return True if a Go ``block`` contains zero executable statements (comments/semicolons)."""
    if block is None or block.type != "block":
        return False
    for stmt in _direct_block_statements(block):
        if stmt.type == "empty_statement":
            continue
        return False
    return True


def _is_non_error_builtin_call(call_node: Node) -> bool:
    """Return True if ``call_node`` invokes a Go builtin or scalar type conversion."""
    fn_node = call_node.child_by_field_name("function")
    if fn_node is None:
        return False
    if fn_node.type == "identifier":
        return _node_text(fn_node) in _GO_NON_ERROR_BUILTINS
    return False


def _is_blank_error_discard_assignment(node: Node) -> bool:
    """Return True for blank-identifier error discards (``_ = fn()``, ``_ = err``)."""
    if node.type != "assignment_statement":
        return False
    op = _node_text(node.child_by_field_name("operator"))
    if op != "=":
        return False

    left = node.child_by_field_name("left")
    right = node.child_by_field_name("right")
    if left is None or right is None:
        return False

    lhs_nodes = [c for c in left.named_children if c.type != "comment"]
    rhs_nodes = [c for c in right.named_children if c.type != "comment"]
    if not lhs_nodes or not rhs_nodes:
        return False

    # Pattern 1: All LHS targets are `_` and single RHS is a non-builtin call:
    # `_ = doWork()` or `_, _ = io.Copy(dst, src)`
    if len(rhs_nodes) == 1 and all(
        n.type == "identifier" and _node_text(n) == "_" for n in lhs_nodes
    ):
        rhs = _unwrap_parens(rhs_nodes[0])
        if rhs is not None and rhs.type == "call_expression":
            return not _is_non_error_builtin_call(rhs)

    # Pattern 2: Positional 1-to-1 assignment where `_` discards a call or error variable:
    # `_ = err`, `_ = readErr`, `a, _ = x, err`
    if len(lhs_nodes) == len(rhs_nodes):
        for lhs, rhs in zip(lhs_nodes, rhs_nodes, strict=False):
            if lhs.type != "identifier" or _node_text(lhs) != "_":
                continue
            unwrapped = _unwrap_parens(rhs)
            if unwrapped is None:
                continue
            if unwrapped.type == "call_expression" and not _is_non_error_builtin_call(unwrapped):
                return True
            if unwrapped.type == "identifier" and _is_error_identifier(_node_text(unwrapped)):
                return True

    return False


def _scan_go_nolint_comments(
    comment_nodes: list[Node],
    *,
    file_path: str,
    changed_lines: frozenset[int] | None,
) -> list[Finding]:
    """Detect bare or unexplained ``//nolint`` directives in Go comments (SV004)."""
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
            directive_match = _GO_NOLINT_DIRECTIVE_RE.match(cleaned)
            if directive_match is None:
                continue

            col_base = (node.start_point.column + 1) if offset == 0 else 1
            tail = directive_match.group(1)

            linters_match = _GO_NOLINT_LINTERS_RE.match(tail)
            if linters_match is None:
                findings.append(
                    Finding(
                        rule_id=SV004_RULE_ID,
                        severity="error",
                        category="lint-suppression",
                        message=(
                            "Bare '//nolint' directive without specific linter name(s); "
                            "specify exact linter(s) and an explanation "
                            "(e.g. '//nolint:errcheck // reason')."
                        ),
                        file_path=file_path,
                        start_line=cur_line,
                        start_column=col_base,
                        end_line=cur_line,
                        end_column=col_base + len(raw_part),
                        properties={"category": "lint-suppression", "directive": "nolint"},
                    )
                )
                continue

            raw_linters = linters_match.group(1)
            linters = [item.strip() for item in raw_linters.split(",") if item.strip()]
            if any(name.lower() == "all" for name in linters):
                findings.append(
                    Finding(
                        rule_id=SV004_RULE_ID,
                        severity="error",
                        category="lint-suppression",
                        message=(
                            "Blanket '//nolint:all' disables all linters; specify exact "
                            "linter name(s) and an explanation."
                        ),
                        file_path=file_path,
                        start_line=cur_line,
                        start_column=col_base,
                        end_line=cur_line,
                        end_column=col_base + len(raw_part),
                        properties={"category": "lint-suppression", "directive": "nolint:all"},
                    )
                )
                continue

            rest = linters_match.group(2)
            # Explanation must be separated by whitespace and contain real text (e.g. `// reason`).
            has_whitespace_sep = bool(rest) and rest[0].isspace()
            explanation = rest.strip().rstrip("*/").lstrip("/-* \t,").strip()
            if not has_whitespace_sep or not any(ch.isalnum() for ch in explanation):
                findings.append(
                    Finding(
                        rule_id=SV004_RULE_ID,
                        severity="error",
                        category="lint-suppression",
                        message=(
                            f"Directive '//nolint:{','.join(linters)}' lacks an explanation "
                            f"comment (e.g. '//nolint:{linters[0]} // reason')."
                        ),
                        file_path=file_path,
                        start_line=cur_line,
                        start_column=col_base,
                        end_line=cur_line,
                        end_column=col_base + len(raw_part),
                        properties={
                            "category": "lint-suppression",
                            "directive": f"nolint:{','.join(linters)}",
                        },
                    )
                )
    return findings


def analyze_go_source(
    source: str,
    *,
    file_path: str,
    config: SlopVetConfig | None = None,
    changed_lines: frozenset[int] | None = None,
) -> AnalysisResult:
    """Run diff-scoped Go AST + Unicode analysis (rules SV001, SV003, SV004, SV006)."""
    started = time.perf_counter()
    cfg = config if config is not None else SlopVetConfig.default()
    is_test = cfg.is_test_file(file_path)
    source_lines = source.splitlines()

    raw_findings: list[Finding] = []

    # SV006: Invisible / bidi Unicode anywhere in raw source code (even in generated files)
    unicode_findings, invisible_chars = scan_code_unicode(
        source,
        file_path=file_path,
        changed_lines=changed_lines,
    )
    raw_findings.extend(unicode_findings)

    parser = _get_parser()
    tree = parser.parse(source.encode("utf-8"))
    root = tree.root_node
    all_nodes = _iter_nodes(root)

    comment_nodes = [n for n in all_nodes if n.type == "comment"]
    ignores_by_line = collect_inline_ignores(
        ((n.start_point.row + 1, _node_text(n)) for n in comment_nodes),
        style="js",
    )

    if not _is_generated_go_file(root):
        # SV004: New bare or unexplained //nolint directives
        raw_findings.extend(
            _scan_go_nolint_comments(
                comment_nodes,
                file_path=file_path,
                changed_lines=changed_lines,
            )
        )

        # SV003: Silent error swallowing (empty `if err != nil {}` and blank-identifier discards)
        for node in all_nodes:
            start_line = node.start_point.row + 1
            start_col = node.start_point.column + 1
            end_line = node.end_point.row + 1
            end_col = node.end_point.column + 1

            if node.type == "if_statement" and line_range_intersects(
                start_line, end_line, changed_lines
            ):
                cond = node.child_by_field_name("condition")
                consequence = node.child_by_field_name("consequence")
                if _condition_checks_error_not_nil(cond) and _is_empty_go_block(consequence):
                    raw_findings.append(
                        Finding(
                            rule_id=SV003_RULE_ID,
                            severity="error",
                            category="silent-exception",
                            message=(
                                "Silent empty 'if err != nil {}' block swallows errors without "
                                "logging, return, panic, or auditable inline ignore."
                            ),
                            file_path=file_path,
                            start_line=start_line,
                            start_column=start_col,
                            end_line=end_line,
                            end_column=end_col,
                            properties={
                                "category": "silent-exception",
                                "construct": "empty_if_err",
                            },
                        )
                    )
            elif (
                not is_test
                and node.type == "assignment_statement"
                and line_range_intersects(start_line, end_line, changed_lines)
                and _is_blank_error_discard_assignment(node)
            ):
                raw_findings.append(
                    Finding(
                        rule_id=SV003_RULE_ID,
                        severity="error",
                        category="silent-exception",
                        message=(
                            "Silent error discard via blank identifier '_' without handling "
                            "or auditable inline ignore."
                        ),
                        file_path=file_path,
                        start_line=start_line,
                        start_column=start_col,
                        end_line=end_line,
                        end_column=end_col,
                        properties={
                            "category": "silent-exception",
                            "construct": "blank_assign",
                        },
                    )
                )

        # SV001: Assertionless or tautological Go Test* functions in *_test.go files
        if is_test:
            testing_alias = _extract_testing_import_alias(root)
            assertion_helpers = _collect_go_assertion_helpers(
                root,
                testing_alias=testing_alias,
            )
            for child in root.children:
                is_test_fn, fn_name, param_names = _is_go_test_function(
                    child,
                    testing_alias=testing_alias,
                )
                if not is_test_fn:
                    continue

                start_line = child.start_point.row + 1
                start_col = child.start_point.column + 1
                end_line = child.end_point.row + 1
                end_col = child.end_point.column + 1
                if not line_range_intersects(start_line, end_line, changed_lines):
                    continue

                body = child.child_by_field_name("body")
                if body is None:
                    continue

                t_names = _collect_t_var_names_in_subtree(
                    body,
                    param_names,
                    testing_alias=testing_alias,
                )
                if _has_unconditional_skip_or_helper(body, t_names):
                    continue

                testify_vars, other_vars = _collect_assert_instance_vars(body)
                behavioral_asserts, tautological_asserts = _walk_test_body_assertions(
                    body,
                    t_names=t_names,
                    testify_instance_vars=testify_vars,
                    other_assert_vars=other_vars,
                    assertion_helpers=assertion_helpers,
                )

                if behavioral_asserts == 0:
                    if tautological_asserts > 0:
                        msg = (
                            f"Tautological test '{fn_name}' contains only trivial assertions "
                            f"({tautological_asserts} tautological, 0 real assertions)."
                        )
                        cat = "tautological-test"
                    else:
                        msg = f"Assertionless test '{fn_name}' contains no assertions."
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
                                "testName": fn_name,
                                "tautologicalAsserts": tautological_asserts,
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
        lang="go",
        findings=final,
        invisible_chars=tuple(invisible_chars),
        duration_ms=duration_ms,
    )
