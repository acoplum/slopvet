"""Python AST + token slop analyzer (rules SV001-SV006) using stdlib ``ast`` and ``tokenize``."""

from __future__ import annotations

import ast
import io
import re
import time
import tokenize
from collections.abc import Iterable
from typing import Literal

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
    ModifiedTargetIndex,
    finalize_findings,
    line_range_intersects,
    scan_code_unicode,
)

_PY_TYPE_IGNORE_RE = re.compile(
    r"#\s*type\s*:\s*ignore\b(?:\s*\[([^\]]*)\])?",
    re.IGNORECASE,
)
_PY_NOQA_RE = re.compile(
    r"(?:^|#)\s*(?:(?:ruff|flake8)\s*:\s*)?noqa\b(?:\s*:\s*([A-Za-z0-9_,\s-]+))?",
    re.IGNORECASE,
)

_MOCK_ASSERT_METHODS: frozenset[str] = frozenset(
    {
        "assert_called",
        "assert_called_once",
        "assert_called_with",
        "assert_called_once_with",
        "assert_any_call",
        "assert_has_calls",
        "assert_not_called",
        "assert_awaited",
        "assert_awaited_once",
        "assert_awaited_with",
        "assert_awaited_once_with",
        "assert_any_await",
        "assert_has_awaits",
        "assert_not_awaited",
    }
)

_PYTEST_ASSERT_FUNCS: frozenset[str] = frozenset(
    {"raises", "warns", "deprecated_call", "fail", "skip", "xfail"}
)

_SKIP_DECORATOR_NAMES: frozenset[str] = frozenset(
    {"skip", "skipif", "skipunless", "xfail", "abstractmethod"}
)

_MOCK_CONSTRUCTOR_NAMES: frozenset[str] = frozenset(
    {"MagicMock", "Mock", "AsyncMock", "NonCallableMock", "PropertyMock"}
)

_PDB_MODULES: frozenset[str] = frozenset({"pdb", "ipdb", "pudb", "web_pdb"})
_PDB_METHODS: frozenset[str] = frozenset({"set_trace", "post_mortem", "pm"})


def _dotted_name(node: ast.AST) -> str | None:
    """Extract dotted attribute name like ``a.b.c`` from Name/Attribute AST nodes."""
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        parent = _dotted_name(node.value)
        if parent is not None:
            return f"{parent}.{node.attr}"
    return None


def _contains_call(node: ast.AST) -> bool:
    return any(isinstance(child, ast.Call) for child in ast.walk(node))


def _eval_pure_literal_cmp(op: ast.cmpop, left: ast.AST, right: ast.AST) -> bool | None:
    """Safely evaluate a comparison between two Python literal constants."""
    if not (isinstance(left, ast.Constant) and isinstance(right, ast.Constant)):
        return None
    lv = left.value
    rv = right.value
    try:
        if isinstance(op, ast.Eq):
            return bool(lv == rv)
        if isinstance(op, ast.NotEq):
            return bool(lv != rv)
        if isinstance(op, ast.Is):
            return lv is rv
        if isinstance(op, ast.IsNot):
            return lv is not rv
        if isinstance(op, ast.Lt):
            return bool(lv < rv)  # type: ignore[operator]
        if isinstance(op, ast.LtE):
            return bool(lv <= rv)  # type: ignore[operator]
        if isinstance(op, ast.Gt):
            return bool(lv > rv)  # type: ignore[operator]
        if isinstance(op, ast.GtE):
            return bool(lv >= rv)  # type: ignore[operator]
    except TypeError:
        return None
    return None


def _is_tautological_expr(expr: ast.AST) -> bool:
    """Return True if an ``assert <expr>`` expression is statically always truthy."""
    if isinstance(expr, ast.Constant):
        return bool(expr.value)

    if isinstance(expr, ast.UnaryOp) and isinstance(expr.op, ast.Not):
        if isinstance(expr.operand, ast.Constant):
            return not bool(expr.operand.value)
        return False

    if isinstance(expr, ast.BoolOp):
        if isinstance(expr.op, ast.Or):
            return any(_is_tautological_expr(v) for v in expr.values)
        if isinstance(expr.op, ast.And):
            return all(_is_tautological_expr(v) for v in expr.values)

    if isinstance(expr, ast.Compare) and len(expr.ops) == 1 and len(expr.comparators) == 1:
        op = expr.ops[0]
        left = expr.left
        right = expr.comparators[0]

        # Identical pure operands: `assert x == x`, `assert 1 == 1`, `assert a is a`
        if (
            isinstance(op, (ast.Eq, ast.Is, ast.LtE, ast.GtE))
            and not _contains_call(left)
            and ast.dump(left) == ast.dump(right)
        ):
            return True

        # Pure literal comparisons: `assert 1 != 2`, `assert True is not False`
        lit_result = _eval_pure_literal_cmp(op, left, right)
        if lit_result is True:
            return True

    return False


def _is_tautological_unittest_call(method_name: str, call: ast.Call) -> bool:
    """Return True for tautological ``unittest.TestCase`` assertion calls."""
    if method_name == "assertTrue" and call.args:
        return _is_tautological_expr(call.args[0])
    if method_name == "assertFalse" and call.args:
        arg = call.args[0]
        return isinstance(arg, ast.Constant) and not bool(arg.value)
    if (
        method_name in ("assertEqual", "assertIs", "assertDictEqual", "assertListEqual")
        and len(call.args) >= 2
        and not _contains_call(call.args[0])
        and ast.dump(call.args[0]) == ast.dump(call.args[1])
    ):
        return True
    if method_name in ("assertNotEqual", "assertIsNot") and len(call.args) >= 2:
        left, right = call.args[0], call.args[1]
        if isinstance(left, ast.Constant) and isinstance(right, ast.Constant):
            return bool(left.value != right.value)
    if method_name == "assertIsNone" and call.args:
        return isinstance(call.args[0], ast.Constant) and call.args[0].value is None
    if method_name == "assertIsNotNone" and call.args:
        return isinstance(call.args[0], ast.Constant) and call.args[0].value is not None
    return False


def _extract_comments(source: str) -> list[tuple[int, int, int, str]]:
    """Extract Python comments as ``(line, start_col_1based, end_col_1based, text)``."""
    comments: list[tuple[int, int, int, str]] = []
    try:
        tokens = tokenize.generate_tokens(io.StringIO(source).readline)
        for tok in tokens:
            if tok.type == tokenize.COMMENT:
                start_line, start_col = tok.start
                _, end_col = tok.end
                comments.append((start_line, start_col + 1, end_col + 1, tok.string))
    except (tokenize.TokenError, IndentationError):
        # Fallback if the file is truncated or has syntax issues.
        for idx, line in enumerate(source.splitlines(), start=1):
            hash_idx = line.find("#")
            if hash_idx != -1:
                comments.append((idx, hash_idx + 1, len(line) + 1, line[hash_idx:]))
    return comments


def _scan_python_suppression_comments(
    comments: Iterable[tuple[int, int, int, str]],
    *,
    file_path: str,
    changed_lines: frozenset[int] | None,
) -> list[Finding]:
    """Detect bare ``# type: ignore`` and bare ``# noqa`` in Python comments (SV004)."""
    findings: list[Finding] = []
    for line_no, start_col, end_col, text in comments:
        if changed_lines is not None and line_no not in changed_lines:
            continue

        ti_match = _PY_TYPE_IGNORE_RE.search(text)
        if ti_match is not None:
            codes = ti_match.group(1)
            if codes is None or not codes.strip():
                col = start_col + ti_match.start()
                findings.append(
                    Finding(
                        rule_id=SV004_RULE_ID,
                        severity="error",
                        category="type-suppression",
                        message=(
                            "Bare '# type: ignore' without specific [error-code]; "
                            "specify an explicit error code or fix the type error."
                        ),
                        file_path=file_path,
                        start_line=line_no,
                        start_column=col,
                        end_line=line_no,
                        end_column=min(end_col, col + len(ti_match.group(0))),
                        properties={"category": "type-suppression", "directive": "type: ignore"},
                    )
                )

        noqa_match = _PY_NOQA_RE.search(text)
        if noqa_match is not None:
            codes = noqa_match.group(1)
            if codes is None or not any(ch.isalnum() for ch in codes):
                col = start_col + noqa_match.start()
                findings.append(
                    Finding(
                        rule_id=SV004_RULE_ID,
                        severity="error",
                        category="lint-suppression",
                        message=(
                            "Bare '# noqa' without explicit rule codes; "
                            "specify the exact lint rule(s) being suppressed."
                        ),
                        file_path=file_path,
                        start_line=line_no,
                        start_column=col,
                        end_line=line_no,
                        end_column=min(end_col, col + len(noqa_match.group(0))),
                        properties={"category": "lint-suppression", "directive": "noqa"},
                    )
                )
    return findings


def _collect_imports(tree: ast.Module) -> tuple[dict[str, str], set[str]]:
    """Map imported local aliases to dotted module/symbol paths and find pdb set_trace aliases."""
    aliases: dict[str, str] = {}
    pdb_direct_funcs: set[str] = set()

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                local = alias.asname or alias.name.split(".", 1)[0]
                aliases[local] = alias.name if alias.asname else alias.name.split(".", 1)[0]
                if not alias.asname and "." in alias.name:
                    aliases[alias.name] = alias.name
        elif isinstance(node, ast.ImportFrom):
            mod = node.module or ""
            for alias in node.names:
                if alias.name == "*":
                    continue
                local = alias.asname or alias.name
                full = f"{mod}.{alias.name}" if mod else alias.name
                aliases[local] = full
                if mod in _PDB_MODULES and alias.name in _PDB_METHODS:
                    pdb_direct_funcs.add(local)

    return aliases, pdb_direct_funcs


def _resolve_dotted_with_imports(raw: str, imports: dict[str, str]) -> str:
    if raw in imports:
        return imports[raw]
    parts = raw.split(".", 1)
    if parts[0] in imports:
        base = imports[parts[0]]
        return f"{base}.{parts[1]}" if len(parts) > 1 else base
    return raw


def _has_skip_or_abstract_decorator(
    fn: ast.FunctionDef | ast.AsyncFunctionDef,
    *,
    only_abstract: bool = False,
) -> bool:
    for dec in fn.decorator_list:
        target = dec.func if isinstance(dec, ast.Call) else dec
        dotted = _dotted_name(target)
        if not dotted:
            continue
        leaf = dotted.rsplit(".", 1)[-1].lower()
        if only_abstract:
            if leaf == "abstractmethod":
                return True
        elif leaf in _SKIP_DECORATOR_NAMES:
            return True
    return False


def _is_assertion_call(
    call: ast.Call,
    *,
    assertion_helpers: frozenset[str],
) -> Literal["behavioral", "mock", "tautological", "none"]:
    dotted = _dotted_name(call.func)
    if not dotted:
        return "none"

    parts = dotted.split(".")
    leaf = parts[-1]
    leaf_lower = leaf.lower()

    # Mock call assertions count for SV001, not behavioral assertions for SV002.
    if leaf in _MOCK_ASSERT_METHODS:
        return "mock"

    # unittest.TestCase assertions (self.assert*, self.fail)
    if len(parts) >= 2 and parts[0] in ("self", "cls"):
        if leaf.startswith("assert"):
            if _is_tautological_unittest_call(leaf, call):
                return "tautological"
            return "behavioral"
        if leaf == "fail":
            return "behavioral"

    # pytest.raises / pytest.warns / pytest.fail / pytest.skip / pytest.xfail
    if len(parts) >= 2 and parts[-2] == "pytest" and leaf in _PYTEST_ASSERT_FUNCS:
        return "behavioral"
    if leaf in ("raises", "warns") and len(parts) == 1:
        return "behavioral"

    # Explicit assertion helper naming convention (e.g. _assert_valid_sarif_210, assert_frame_equal)
    if leaf_lower.startswith(("assert", "_assert")) or leaf_lower in (
        "expect",
        "assert_that",
    ):
        return "behavioral"

    # Intra-file helper known to contain assertions
    if leaf in assertion_helpers:
        return "behavioral"

    return "none"


def _collect_intra_file_assertion_helpers(tree: ast.Module) -> frozenset[str]:
    """Identify non-test helper functions in the same module that perform real assertions."""
    helpers: set[str] = set()
    candidates: list[ast.FunctionDef | ast.AsyncFunctionDef] = []

    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            if not node.name.startswith("test_"):
                candidates.append(node)
        elif isinstance(node, ast.ClassDef):
            for item in node.body:
                if (
                    isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef))
                    and not item.name.startswith("test_")
                ):
                    candidates.append(item)

    for fn in candidates:
        has_real_assert = False
        for sub in ast.walk(fn):
            if isinstance(sub, ast.Assert) and not _is_tautological_expr(sub.test):
                has_real_assert = True
                break
            if isinstance(sub, ast.Call):
                kind = _is_assertion_call(sub, assertion_helpers=frozenset())
                if kind in ("behavioral", "mock"):
                    has_real_assert = True
                    break
        if has_real_assert:
            helpers.add(fn.name)

    return frozenset(helpers)


def _extract_mock_call_info(
    call: ast.Call,
    *,
    imports: dict[str, str],
) -> tuple[bool, str | None]:
    """Inspect a call/decorator to see if it creates a mock and extract its dotted target.

    Returns ``(is_mock_setup, optional_target_dotted_path)``.
    """
    dotted = _dotted_name(call.func)
    if not dotted:
        return False, None

    resolved = _resolve_dotted_with_imports(dotted, imports)
    leaf = dotted.rsplit(".", 1)[-1]

    # patch("pkg.mod.func") / unittest.mock.patch(...) / mocker.patch(...)
    if (
        leaf == "patch"
        and (
            resolved in ("patch", "unittest.mock.patch", "mock.patch")
            or dotted.endswith(".patch")
        )
    ):
        target: str | None = None
        if (
            call.args
            and isinstance(call.args[0], ast.Constant)
            and isinstance(call.args[0].value, str)
        ):
            target = call.args[0].value
        else:
            for kw in call.keywords:
                if (
                    kw.arg == "target"
                    and isinstance(kw.value, ast.Constant)
                    and isinstance(kw.value.value, str)
                ):
                    target = kw.value.value
                    break
        return True, target

    # patch.object(obj, "attr") / mocker.patch.object(obj, "attr")
    if dotted.endswith(".patch.object") or resolved in (
        "unittest.mock.patch.object",
        "mock.patch.object",
        "patch.object",
    ):
        target = None
        if len(call.args) >= 2:
            obj_name = _dotted_name(call.args[0])
            attr_node = call.args[1]
            if (
                obj_name
                and isinstance(attr_node, ast.Constant)
                and isinstance(attr_node.value, str)
            ):
                obj_resolved = _resolve_dotted_with_imports(obj_name, imports)
                target = f"{obj_resolved}.{attr_node.value}"
        return True, target

    # monkeypatch.setattr(target_or_obj, ...)
    if dotted.endswith(".setattr") and ("monkeypatch" in dotted.lower()):
        target = None
        if call.args:
            first = call.args[0]
            if isinstance(first, ast.Constant) and isinstance(first.value, str):
                target = first.value
            elif len(call.args) >= 2:
                obj_name = _dotted_name(first)
                attr_node = call.args[1]
                if (
                    obj_name
                    and isinstance(attr_node, ast.Constant)
                    and isinstance(attr_node.value, str)
                ):
                    obj_resolved = _resolve_dotted_with_imports(obj_name, imports)
                    target = f"{obj_resolved}.{attr_node.value}"
        return True, target

    # MagicMock / Mock / AsyncMock / mocker.MagicMock / mocker.stub / mocker.spy
    if leaf in _MOCK_CONSTRUCTOR_NAMES:
        return True, None
    if dotted.startswith("mocker.") and leaf in ("stub", "spy", "mock_open"):
        return True, None

    return False, None


def _analyze_test_function(
    fn: ast.FunctionDef | ast.AsyncFunctionDef,
    *,
    file_path: str,
    changed_lines: frozenset[int] | None,
    config: SlopVetConfig,
    imports: dict[str, str],
    assertion_helpers: frozenset[str],
    modified_targets: ModifiedTargetIndex,
) -> list[Finding]:
    """Analyze a single Python test function for SV001 and SV002."""
    dec_start = min((d.lineno for d in fn.decorator_list), default=fn.lineno)
    end_line = fn.end_lineno or fn.lineno

    if not line_range_intersects(dec_start, end_line, changed_lines):
        return []
    if _has_skip_or_abstract_decorator(fn):
        return []

    findings: list[Finding] = []
    behavioral_asserts = 0
    mock_asserts = 0
    tautological_asserts = 0
    mock_count = 0
    self_mock_flagged = False

    # Check decorators first (@patch / @patch.object)
    for dec in fn.decorator_list:
        if isinstance(dec, ast.Call):
            is_mock, target = _extract_mock_call_info(dec, imports=imports)
            if is_mock:
                mock_count += 1
                if target is not None and not modified_targets.is_empty:
                    matched_file = modified_targets.match_python_target(target)
                    if matched_file is not None:
                        self_mock_flagged = True
                        findings.append(
                            Finding(
                                rule_id=SV002_RULE_ID,
                                severity="error",
                                category="self-mocking-test",
                                message=(
                                    f"Test '{fn.name}' mocks '{target}', which targets "
                                    f"modified production module '{matched_file}' in the same diff."
                                ),
                                file_path=file_path,
                                start_line=dec.lineno,
                                start_column=dec.col_offset + 1,
                                end_line=dec.end_lineno or dec.lineno,
                                end_column=(dec.end_col_offset or dec.col_offset) + 1,
                                properties={
                                    "category": "self-mocking-test",
                                    "testName": fn.name,
                                    "mockTarget": target,
                                    "modifiedModule": matched_file,
                                },
                            )
                        )

    # Walk function body statements & expressions.
    for node in ast.walk(fn):
        if isinstance(node, ast.Assert):
            if _is_tautological_expr(node.test):
                tautological_asserts += 1
            else:
                behavioral_asserts += 1
        elif isinstance(node, ast.Call):
            # Avoid double-counting decorator calls already checked above.
            if node in fn.decorator_list:
                continue
            assert_kind = _is_assertion_call(node, assertion_helpers=assertion_helpers)
            if assert_kind == "behavioral":
                behavioral_asserts += 1
            elif assert_kind == "mock":
                mock_asserts += 1
            elif assert_kind == "tautological":
                tautological_asserts += 1

            is_mock, target = _extract_mock_call_info(node, imports=imports)
            if is_mock:
                mock_count += 1
                if target is not None and not modified_targets.is_empty:
                    matched_file = modified_targets.match_python_target(target)
                    if matched_file is not None:
                        self_mock_flagged = True
                        findings.append(
                            Finding(
                                rule_id=SV002_RULE_ID,
                                severity="error",
                                category="self-mocking-test",
                                message=(
                                    f"Test '{fn.name}' mocks '{target}', which targets "
                                    f"modified production module '{matched_file}' in the same diff."
                                ),
                                file_path=file_path,
                                start_line=node.lineno,
                                start_column=node.col_offset + 1,
                                end_line=node.end_lineno or node.lineno,
                                end_column=(node.end_col_offset or node.col_offset) + 1,
                                properties={
                                    "category": "self-mocking-test",
                                    "testName": fn.name,
                                    "mockTarget": target,
                                    "modifiedModule": matched_file,
                                },
                            )
                        )

    # SV001: Assertionless or tautological test
    if behavioral_asserts == 0 and mock_asserts == 0:
        if tautological_asserts > 0:
            msg = (
                f"Tautological test '{fn.name}' contains only trivial assertions "
                f"({tautological_asserts} tautological, 0 real assertions)."
            )
            cat = "tautological-test"
        else:
            msg = f"Assertionless test '{fn.name}' contains no assertions."
            cat = "assertionless-test"
        findings.append(
            Finding(
                rule_id=SV001_RULE_ID,
                severity="error",
                category=cat,
                message=msg,
                file_path=file_path,
                start_line=fn.lineno,
                start_column=fn.col_offset + 1,
                end_line=end_line,
                end_column=(fn.end_col_offset or fn.col_offset) + 1,
                properties={
                    "category": cat,
                    "testName": fn.name,
                    "tautologicalAsserts": tautological_asserts,
                },
            )
        )

    # SV002: Over-mocked test exceeding ratio with zero real behavioral assertions
    if (
        not self_mock_flagged
        and behavioral_asserts == 0
        and mock_count >= config.min_mocks_for_ratio
        and float(mock_count) >= config.mock_ratio_threshold
    ):
        findings.append(
            Finding(
                rule_id=SV002_RULE_ID,
                severity="error",
                category="over-mocked-test",
                message=(
                    f"Over-mocked test '{fn.name}' sets up {mock_count} mocks with "
                    f"0 behavioral assertions (threshold: {config.mock_ratio_threshold:.1f})."
                ),
                file_path=file_path,
                start_line=fn.lineno,
                start_column=fn.col_offset + 1,
                end_line=end_line,
                end_column=(fn.end_col_offset or fn.col_offset) + 1,
                properties={
                    "category": "over-mocked-test",
                    "testName": fn.name,
                    "mockCount": mock_count,
                    "mockAsserts": mock_asserts,
                    "behavioralAsserts": behavioral_asserts,
                    "threshold": config.mock_ratio_threshold,
                },
            )
        )

    return findings


def _is_silent_except_body(body: list[ast.stmt]) -> bool:
    """Return True if an ``except`` body consists exclusively of ``pass`` or ``...``."""
    if not body:
        return True
    for stmt in body:
        if isinstance(stmt, ast.Pass):
            continue
        if (
            isinstance(stmt, ast.Expr)
            and isinstance(stmt.value, ast.Constant)
            and stmt.value.value is Ellipsis
        ):
            continue
        return False
    return True


def _is_not_implemented_raise(node: ast.Raise) -> bool:
    exc = node.exc
    if exc is None:
        return False
    if isinstance(exc, ast.Name) and exc.id == "NotImplementedError":
        return True
    if isinstance(exc, ast.Call):
        dotted = _dotted_name(exc.func)
        if dotted is not None and dotted.rsplit(".", 1)[-1] == "NotImplementedError":
            return True
    return False


def _is_protocol_class(cls_node: ast.ClassDef) -> bool:
    for base in cls_node.bases:
        dotted = _dotted_name(base)
        if dotted is not None and dotted.rsplit(".", 1)[-1] == "Protocol":
            return True
    return False


class _ProductionRuleVisitor(ast.NodeVisitor):
    """AST visitor for SV003 (silent except) and SV005 (prod stubs & debuggers)."""

    def __init__(
        self,
        *,
        file_path: str,
        is_test_file: bool,
        changed_lines: frozenset[int] | None,
        pdb_direct_funcs: set[str],
    ) -> None:
        self.file_path = file_path
        self.is_test_file = is_test_file
        self.changed_lines = changed_lines
        self.pdb_direct_funcs = pdb_direct_funcs
        self.findings: list[Finding] = []
        self._abstract_depth = 0
        self._protocol_depth = 0

    def visit_ClassDef(self, node: ast.ClassDef) -> None:
        is_proto = _is_protocol_class(node)
        if is_proto:
            self._protocol_depth += 1
        self.generic_visit(node)
        if is_proto:
            self._protocol_depth -= 1

    def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
        is_abs = _has_skip_or_abstract_decorator(node, only_abstract=True)
        if is_abs:
            self._abstract_depth += 1
        self.generic_visit(node)
        if is_abs:
            self._abstract_depth -= 1

    def visit_AsyncFunctionDef(self, node: ast.AsyncFunctionDef) -> None:
        is_abs = _has_skip_or_abstract_decorator(node, only_abstract=True)
        if is_abs:
            self._abstract_depth += 1
        self.generic_visit(node)
        if is_abs:
            self._abstract_depth -= 1

    def visit_ExceptHandler(self, node: ast.ExceptHandler) -> None:
        end_line = node.end_lineno or node.lineno
        if _is_silent_except_body(node.body) and line_range_intersects(
            node.lineno, end_line, self.changed_lines
        ):
            exc_label = _dotted_name(node.type) if node.type is not None else "bare except"
            self.findings.append(
                Finding(
                    rule_id=SV003_RULE_ID,
                    severity="error",
                    category="silent-exception",
                    message=(
                        f"Silent exception swallowing ({exc_label}: pass/...) without logging, "
                        "rethrow, return, or auditable inline ignore."
                    ),
                    file_path=self.file_path,
                    start_line=node.lineno,
                    start_column=node.col_offset + 1,
                    end_line=end_line,
                    end_column=(node.end_col_offset or node.col_offset) + 1,
                    properties={"category": "silent-exception", "exceptionType": exc_label},
                )
            )
        self.generic_visit(node)

    def visit_Raise(self, node: ast.Raise) -> None:
        if (
            not self.is_test_file
            and self._abstract_depth == 0
            and self._protocol_depth == 0
            and _is_not_implemented_raise(node)
        ):
            end_line = node.end_lineno or node.lineno
            if line_range_intersects(node.lineno, end_line, self.changed_lines):
                self.findings.append(
                    Finding(
                        rule_id=SV005_RULE_ID,
                        severity="error",
                        category="production-stub",
                        message=(
                            "Production stub 'raise NotImplementedError' found in non-abstract "
                            "production code."
                        ),
                        file_path=self.file_path,
                        start_line=node.lineno,
                        start_column=node.col_offset + 1,
                        end_line=end_line,
                        end_column=(node.end_col_offset or node.col_offset) + 1,
                        properties={"category": "production-stub", "symbol": "NotImplementedError"},
                    )
                )
        self.generic_visit(node)

    def visit_Call(self, node: ast.Call) -> None:
        if not self.is_test_file:
            dotted = _dotted_name(node.func)
            end_line = node.end_lineno or node.lineno
            if dotted and line_range_intersects(node.lineno, end_line, self.changed_lines):
                parts = dotted.split(".")
                is_debug = (
                    dotted == "breakpoint"
                    or (len(parts) == 2 and parts[0] in _PDB_MODULES and parts[1] in _PDB_METHODS)
                    or (len(parts) == 1 and parts[0] in self.pdb_direct_funcs)
                )

                if is_debug:
                    self.findings.append(
                        Finding(
                            rule_id=SV005_RULE_ID,
                            severity="error",
                            category="debug-leftover",
                            message=(
                                f"Debug leftover '{dotted}()' introduced in production code."
                            ),
                            file_path=self.file_path,
                            start_line=node.lineno,
                            start_column=node.col_offset + 1,
                            end_line=end_line,
                            end_column=(node.end_col_offset or node.col_offset) + 1,
                            properties={"category": "debug-leftover", "symbol": dotted},
                        )
                    )
        self.generic_visit(node)


def analyze_python_source(
    source: str,
    *,
    file_path: str,
    config: SlopVetConfig | None = None,
    changed_lines: frozenset[int] | None = None,
    modified_targets: ModifiedTargetIndex | None = None,
) -> AnalysisResult:
    """Run diff-scoped Python AST + token + Unicode analysis for rules SV001-SV006."""
    started = time.perf_counter()
    cfg = config if config is not None else SlopVetConfig.default()
    targets = modified_targets if modified_targets is not None else ModifiedTargetIndex()
    is_test = cfg.is_test_file(file_path)
    source_lines = source.splitlines()

    comments = _extract_comments(source)
    ignores_by_line = collect_inline_ignores(
        ((ln, txt) for ln, _, _, txt in comments),
        style="python",
    )

    raw_findings: list[Finding] = []

    # SV006: Invisible / bidi Unicode anywhere in raw source code
    unicode_findings, invisible_chars = scan_code_unicode(
        source,
        file_path=file_path,
        changed_lines=changed_lines,
    )
    raw_findings.extend(unicode_findings)

    # SV004: Bare type/lint suppression comments
    raw_findings.extend(
        _scan_python_suppression_comments(
            comments,
            file_path=file_path,
            changed_lines=changed_lines,
        )
    )

    try:
        tree = ast.parse(source, filename=file_path)
    except SyntaxError:
        final = finalize_findings(
            raw_findings,
            config=cfg,
            ignores_by_line=ignores_by_line,
            source_lines=source_lines,
            style="python",
        )
        return AnalysisResult.for_code(
            file_path=file_path,
            lang="python",
            findings=final,
            invisible_chars=tuple(invisible_chars),
            duration_ms=round((time.perf_counter() - started) * 1000.0, 3),
        )

    imports, pdb_direct_funcs = _collect_imports(tree)

    # SV003 & SV005 via AST visitor
    visitor = _ProductionRuleVisitor(
        file_path=file_path,
        is_test_file=is_test,
        changed_lines=changed_lines,
        pdb_direct_funcs=pdb_direct_funcs,
    )
    visitor.visit(tree)
    raw_findings.extend(visitor.findings)

    # SV001 & SV002 on test functions inside test files (or unittest.TestCase subclasses)
    if is_test:
        assertion_helpers = _collect_intra_file_assertion_helpers(tree)
        test_funcs: list[ast.FunctionDef | ast.AsyncFunctionDef] = []
        for node in tree.body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                if node.name.startswith("test_"):
                    test_funcs.append(node)
            elif isinstance(node, ast.ClassDef):
                for item in node.body:
                    if (
                        isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef))
                        and item.name.startswith("test_")
                    ):
                        test_funcs.append(item)

        for fn in test_funcs:
            raw_findings.extend(
                _analyze_test_function(
                    fn,
                    file_path=file_path,
                    changed_lines=changed_lines,
                    config=cfg,
                    imports=imports,
                    assertion_helpers=assertion_helpers,
                    modified_targets=targets,
                )
            )

    final = finalize_findings(
        raw_findings,
        config=cfg,
        ignores_by_line=ignores_by_line,
        source_lines=source_lines,
        style="python",
    )
    duration_ms = round((time.perf_counter() - started) * 1000.0, 3)
    return AnalysisResult.for_code(
        file_path=file_path,
        lang="python",
        findings=final,
        invisible_chars=tuple(invisible_chars),
        duration_ms=duration_ms,
    )
