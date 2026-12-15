"""Unit tests for Python AST + token slop rules (SV001-SV006) and diff-scoping."""

from __future__ import annotations

from slopvet.ast_engine.common import ModifiedTargetIndex
from slopvet.ast_engine.python_analyzer import analyze_python_source
from slopvet.config import SlopVetConfig
from slopvet.models import (
    SV001_RULE_ID,
    SV002_RULE_ID,
    SV003_RULE_ID,
    SV004_RULE_ID,
    SV005_RULE_ID,
    SV006_RULE_ID,
)


def _rule_ids(source: str, *, file_path: str, **kwargs: object) -> list[str]:
    res = analyze_python_source(source, file_path=file_path, **kwargs)  # type: ignore[arg-type]
    return [f.rule_id for f in res.findings]


# ---- SV001: Assertionless or Tautological Test ----


def test_sv001_flags_assertionless_and_tautological_python_tests() -> None:
    code = """
import unittest

def test_no_assert():
    result = 2 + 2
    _ = result

def test_tautological_true():
    assert True

def test_tautological_eq():
    val = 42
    assert 1 == 1
    assert val == val

class MyTests(unittest.TestCase):
    def test_unittest_tautology(self):
        self.assertTrue(True)
        self.assertEqual(1, 1)
"""
    res = analyze_python_source(code, file_path="tests/test_bad.py")
    sv001 = [f for f in res.findings if f.rule_id == SV001_RULE_ID]
    assert len(sv001) == 4
    names = {f.properties["testName"] for f in sv001}
    assert names == {
        "test_no_assert",
        "test_tautological_true",
        "test_tautological_eq",
        "test_unittest_tautology",
    }


def test_sv001_allows_real_assertions_helpers_and_skipped_tests() -> None:
    code = """
import pytest
import unittest

def _verify_payload(data: dict[str, int]) -> None:
    assert data["count"] > 0

def helper_builder() -> dict[str, int]:
    return {"count": 3}

def test_real_assert():
    assert helper_builder()["count"] == 3

def test_pytest_raises():
    with pytest.raises(ValueError):
        int("abc")

def test_delegates_to_helper():
    _verify_payload(helper_builder())

@pytest.mark.skip(reason="pending upstream fix")
def test_skipped_placeholder():
    pass

class RealUnitTest(unittest.TestCase):
    def test_assert_raises(self):
        with self.assertRaises(ZeroDivisionError):
            _ = 1 / 0
"""
    res = analyze_python_source(code, file_path="tests/test_good.py")
    assert res.findings == ()


# ---- SV002: Self-Mocking / Over-Mocked Test ----


def test_sv002_flags_self_mocking_modified_module_and_allows_external_io_mock() -> None:
    prod_code = """
import requests

def calculate_invoice(amount: int) -> int:
    return amount * 2

class Invoice:
    def charge(self) -> bool:
        requests.post("https://api.example.com/charge")
        return True
"""
    cfg = SlopVetConfig.default()
    targets = ModifiedTargetIndex.from_modified_files(
        [("src/billing/calculator.py", prod_code)],
        config=cfg,
    )

    test_code = """
from unittest.mock import patch
from billing import calculator

@patch("billing.calculator.calculate_invoice", return_value=20)
def test_self_mock_decorator(mock_calc):
    assert calculator.calculate_invoice(10) == 20

def test_self_mock_monkeypatch(monkeypatch):
    monkeypatch.setattr(calculator, "calculate_invoice", lambda x: 99)
    assert calculator.calculate_invoice(1) == 99

@patch("billing.calculator.requests.post")
def test_legit_external_io_mock(mock_post):
    inv = calculator.Invoice()
    assert inv.charge() is True
    mock_post.assert_called_once()
"""
    res = analyze_python_source(
        test_code,
        file_path="tests/test_calculator.py",
        config=cfg,
        modified_targets=targets,
    )
    sv002 = [f for f in res.findings if f.rule_id == SV002_RULE_ID]
    assert len(sv002) == 2
    flagged_tests = {f.properties["testName"] for f in sv002}
    assert flagged_tests == {"test_self_mock_decorator", "test_self_mock_monkeypatch"}


def test_sv002_flags_over_mocked_test_without_behavioral_assertions() -> None:
    code = """
from unittest.mock import MagicMock

def test_over_mocked():
    db = MagicMock()
    cache = MagicMock()
    queue = MagicMock()
    db.save("x")
    db.save.assert_called_once()

def test_mocked_with_real_assertion():
    db = MagicMock()
    cache = MagicMock()
    queue = MagicMock()
    db.fetch.return_value = 42
    result = db.fetch() + 1
    assert result == 43
"""
    res = analyze_python_source(code, file_path="tests/test_mocks.py")
    sv002 = [f for f in res.findings if f.rule_id == SV002_RULE_ID]
    assert len(sv002) == 1
    assert sv002[0].properties["testName"] == "test_over_mocked"


# ---- SV003: Silent Exception Swallowing ----


def test_sv003_flags_silent_except_and_respects_auditable_ignore() -> None:
    code = """
import logging

def bad_swallow():
    try:
        risky()
    except Exception:
        pass

def bad_ellipsis():
    try:
        risky()
    except ValueError:
        ...

def bad_bare_ignore():
    try:
        risky()
    except Exception:  # slopvet: ignore SV003
        pass

def good_auditable_ignore():
    try:
        risky()
    except OSError:  # slopvet: ignore SV003 -- temp file already cleaned up
        pass

def good_logged_and_returned():
    try:
        return int("x")
    except ValueError:
        logging.warning("parse failed")
        return None
"""
    res = analyze_python_source(code, file_path="src/worker.py")
    sv003 = [f for f in res.findings if f.rule_id == SV003_RULE_ID]
    assert len(sv003) == 3
    assert [f.start_line for f in sv003] == [7, 13, 19]


# ---- SV004: New Type / Lint Suppression ----


def test_sv004_flags_bare_type_ignore_and_noqa_but_allows_scoped_and_strings() -> None:
    code = '''
x = 1  # type: ignore
y = 2  # noqa
z = 3  # ruff: noqa
ok_typed = 4  # type: ignore[assignment]
ok_noqa = 5  # noqa: F401, E501
doc_str = "Do not use # type: ignore or # noqa in code."
'''
    res = analyze_python_source(code, file_path="src/types.py")
    sv004 = [f for f in res.findings if f.rule_id == SV004_RULE_ID]
    assert len(sv004) == 3
    assert [f.start_line for f in sv004] == [2, 3, 4]


# ---- SV005: Production Stubs & Debug Leftovers ----


def test_sv005_flags_prod_stubs_and_debuggers_but_allows_abstract_and_tests() -> None:
    prod = """
from abc import ABC, abstractmethod
import pdb
from pdb import set_trace

class BaseParser(ABC):
    @abstractmethod
    def parse(self, raw: str) -> int:
        raise NotImplementedError

def handle_payment(amount: int) -> int:
    breakpoint()
    pdb.set_trace()
    set_trace()
    raise NotImplementedError("wire up stripe later")
"""
    res_prod = analyze_python_source(prod, file_path="src/payments.py")
    sv005 = [f for f in res_prod.findings if f.rule_id == SV005_RULE_ID]
    assert len(sv005) == 4
    assert [f.start_line for f in sv005] == [12, 13, 14, 15]

    # Same patterns inside a test file are excluded from SV005.
    res_test = analyze_python_source(prod, file_path="tests/test_payments.py")
    assert all(f.rule_id != SV005_RULE_ID for f in res_test.findings)


# ---- SV006: Invisible / Bidi Unicode in Python code ----


def test_sv006_flags_trojan_source_unicode_in_python_as_error() -> None:
    code = 'access = "user\u202e"  # hidden RLO\n'
    res = analyze_python_source(code, file_path="src/auth.py")
    assert len(res.findings) == 1
    assert res.findings[0].rule_id == SV006_RULE_ID
    assert res.findings[0].severity == "error"
    assert res.has_blocking_findings


# ---- Diff-scoping proof ----


def test_python_diff_scoping_ignores_untouched_legacy_violations() -> None:
    legacy_plus_new = """
def legacy_bad():
    try:
        a = 1  # type: ignore
        breakpoint()
        bad = "x\u202e"
    except Exception:
        pass
    raise NotImplementedError

def clean_new_feature(x: int) -> int:
    if x < 0:
        raise ValueError("negative")
    return x * 2
"""
    # Only lines 11-14 were added in this diff!
    res = analyze_python_source(
        legacy_plus_new,
        file_path="src/legacy.py",
        changed_lines=frozenset({11, 12, 13, 14}),
    )
    assert res.findings == ()
    assert not res.has_blocking_findings
