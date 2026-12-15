# Good First Issues

Six scoped, self-contained tasks ready for external contributors. Every change must remain **zero-LLM, offline, deterministic**, licensed under **Apache-2.0**, and signed off with DCO (`git commit -s`).

---

## 1. `lang/go`: Add `tree-sitter-go` analyzer (`SV001`, `SV003`, `SV004`)

- **Labels:** `good first issue`, `lang/go`, `help wanted`
- **Goal:** Extend the AST diff engine to Go (`*_test.go` and `*.go`).
- **Scope:**
  - Add `tree-sitter-go` support in `src/slopvet/ast_engine/go_analyzer.py` and register `.go` in `src/slopvet/ast_engine/common.py` and `src/slopvet/ast_engine/runner.py`.
  - Implement:
    - `SV001`: `Test*` functions without assertions (`t.Error`, `t.Errorf`, `t.Fatal`, `t.Fatalf`, `t.Fail`, `t.FailNow`, `assert.*`, `require.*`).
    - `SV003`: Ignored errors (`_ = ...` on error-returning calls or empty `if err != nil {}`) without an auditable inline ignore (`// slopvet: ignore SV003 -- <reason>`).
    - `SV004`: New blanket `//nolint` directives lacking specific linter names and explanations.
- **Acceptance Criteria:**
  - Diff-scoped unit tests in `tests/test_ast_go.py` covering positive and negative fixtures.
  - `ruff check src tests`, `mypy src`, and `pytest -q` pass with zero errors.

---

## 2. `lang/rust`: Add `tree-sitter-rust` analyzer (`SV001`, `SV003`, `SV004`, `SV005`)

- **Labels:** `good first issue`, `lang/rust`, `help wanted`
- **Goal:** Extend the AST diff engine to Rust (`*.rs`).
- **Scope:**
  - Add `tree-sitter-rust` support in `src/slopvet/ast_engine/rust_analyzer.py` and wire `.rs` into `runner.py`.
  - Implement:
    - `SV001`: `#[test]` functions lacking `assert!`, `assert_eq!`, `assert_ne!`, or `#[should_panic]`, or containing only trivial assertions (`assert!(true)`).
    - `SV003`: Silent `let _ = ...;` discarding results or empty `Err(_) => {}` arms without an auditable inline ignore.
    - `SV004`: New blanket `#[allow(warnings)]` or `#[allow(clippy::all)]` attributes.
    - `SV005`: Production `todo!()` and `unimplemented!()` macros introduced outside `#[cfg(test)]` modules or `tests/`.
- **Acceptance Criteria:**
  - Positive and negative fixtures in `tests/test_ast_rust.py`, including `#[cfg(test)]` scoping.
  - `ruff check src tests`, `mypy src`, and `pytest -q` pass with zero errors.

---

## 3. `prose/i18n`: Add declarative rule packs (`es`, `fr`, `de`)

- **Labels:** `good first issue`, `prose/i18n`, `help wanted`
- **Goal:** Expand declarative prose rules beyond English (`en.yaml`) and Portuguese (`pt.yaml`).
- **Scope:**
  - Add `src/slopvet/rules/es.yaml`, `src/slopvet/rules/fr.yaml`, and/or `src/slopvet/rules/de.yaml` (one PR per language is welcome).
  - Register each language code in `SUPPORTED_LANGS` inside `src/slopvet/rules.py`.
  - Include high-precision clichés, structural patterns, and safe deterministic replacements.
- **Acceptance Criteria:**
  - Positive/negative detection and non-corrupting `clean` tests in `tests/test_rules.py` and `tests/test_sanitizer.py`.
  - Verified packaged inside the built wheel (`slopvet/rules/<lang>.yaml`).

---

## 4. `runners`: Add test-count parsers for `go test -json`, `cargo test`, and `bun test`

- **Labels:** `good first issue`, `runners`, `help wanted`
- **Goal:** Parse real test pass/fail/skip counts during `slopvet stamp` for Go, Rust, and Bun test runners.
- **Scope:**
  - Add parsers in `src/slopvet/test_parsers.py` for `go test -json`, `cargo test`, and `bun test` output formats.
  - Preserve honest degradation: when output does not match a recognized format, return `status="unparsed"`, `method="none"`, and `null` counts instead of guessing.
- **Acceptance Criteria:**
  - Unit tests in `tests/test_receipt.py` (or a dedicated `tests/test_parsers.py`) covering passing, failing, skipped, multi-package, and unrecognized outputs.
  - `ruff check src tests`, `mypy src`, and `pytest -q` pass with zero errors.

---

## 5. `false-positives`: Add pre-2022 open-source README regression suite (`< 5%` FP rate)

- **Labels:** `good first issue`, `false-positives`, `testing`
- **Goal:** Guard `rules/en.yaml` against prose false positives on real human-written documentation.
- **Scope:**
  - Curate 20 license-compatible excerpts from real pre-2022 open-source READMEs (with clear attribution and commit/release references).
  - Add a regression test suite verifying that fewer than 5% (< 1 of 20) exceed the default `--fail-above 30` threshold and that `slopvet clean` does not corrupt code blocks, URLs, or Markdown tables.
- **Acceptance Criteria:**
  - Automated pytest suite executing in `< 500ms` total.
  - Zero license ambiguity on fixtures (MIT/Apache-2.0/BSD excerpts with attribution).

---

## 6. `editor`: Add ready-to-use `--format sarif` examples for VS Code, Cursor, and Orca Tasks

- **Labels:** `good first issue`, `editor`, `documentation`
- **Goal:** Let developers inspect SlopVet inline diagnostics inside their editor via SARIF 2.1.0.
- **Scope:**
  - Add copy-paste task and extension setup examples under `docs/editors/` for VS Code (SARIF Viewer), Cursor, and Orca Tasks running `slopvet check --diff main...HEAD --format sarif`.
  - Link the guide from `README.md`.
- **Acceptance Criteria:**
  - Validated JSON task configs (covered by a lightweight JSON-parse test).
  - Documentation passes `slopvet check` cleanly with zero findings.
