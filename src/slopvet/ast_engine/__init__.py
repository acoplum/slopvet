"""Diff-scoped AST slop engine (Python ``ast`` + TS/JS/Go ``tree-sitter``)."""

from .common import (
    FileKind,
    ModifiedModuleInfo,
    ModifiedTargetIndex,
    classify_file,
    scan_code_unicode,
)
from .go_analyzer import analyze_go_source
from .python_analyzer import analyze_python_source
from .runner import analyze_diff, analyze_file_content, analyze_paths, analyze_pr_body
from .ts_js_analyzer import analyze_ts_js_source

__all__ = [
    "FileKind",
    "ModifiedModuleInfo",
    "ModifiedTargetIndex",
    "analyze_diff",
    "analyze_file_content",
    "analyze_go_source",
    "analyze_paths",
    "analyze_pr_body",
    "analyze_python_source",
    "analyze_ts_js_source",
    "classify_file",
    "scan_code_unicode",
]
