# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Added

- **Go, Cargo, and Bun test-count parsers (`slopvet stamp`):** Added deterministic parsers in `src/slopvet/test_parsers.py` for `go test -json`, `cargo test`, and `bun test` (`#4`), with 3-state parser rejection (`absent` / `parsed` / `rejected`), strict 1-to-1 header/summary pairing, multi-runner ambiguity detection, and honest degradation to `status="unparsed"` / `method="none"` on aborts, build/harness errors, truncated streams, mixed outputs, and common stdout collisions.

## [0.2.0] - 2026-12-20

### Added

- **Diff-scoped Go (`*.go`) AST analyzer (`tree-sitter-go`):** Added `src/slopvet/ast_engine/go_analyzer.py` (`#7`, closes `#1`) with `.go` file classification, routing, and regression tests (`tests/test_ast_go.py`):
  - **`SV001` (Go tests):** Detects assertionless and tautological `Test*` functions taking `*testing.T` in `*_test.go` files while allowing `TestMain`, benchmarks, examples, fuzzers, table-driven `t.Run` tests, `testify` `assert`/`require`, and `t.Helper()` helpers.
  - **`SV003` (Silent Go error swallowing):** Detects empty `if err != nil {}` blocks and production blank-identifier error discards (`_ = fn()`, `_, _ = fn()`, `_ = err`) while respecting auditable inline ignores (`// slopvet: ignore SV003 -- <reason>`) and avoiding false positives on `defer`, type assertions, map/channel `ok` reads, and interface assertions.
  - **`SV004` (Go lint suppressions):** Detects newly introduced bare or unexplained `//nolint` directives while allowing scoped directives with an explanation (for example `//nolint:errcheck // reason`).
  - **`SV006` & generated Go files:** Keeps Trojan Source and invisible Unicode scanning enabled across all `.go` files (including `// Code generated ... DO NOT EDIT.` files) while skipping `SV001`, `SV003`, and `SV004` on generated Go files.
- **Default Go configuration globs & SARIF metadata:** Added `**/*_test.go` to default `test_paths`, `vendor/**` to default `ignore` globs, and updated `SV001`, `SV003`, and `SV004` SARIF rule descriptions and documentation for Go.

## [0.1.0]

### Added

- **Markdown-safe prose engine:** Offline, zero-LLM prose scanner and sanitizer evolved from `acoplum/fatuus` Layer 0 that masks fenced code blocks, inline code, links, URLs, HTML tags, tables, and YAML frontmatter so `slopvet check` and `slopvet clean` never corrupt Markdown syntax.
- **Trojan Source and invisible Unicode detection:** Blocking `error`-severity detection of zero-width, invisible, and bidirectional control characters (`SV006`) across source code, Markdown files, and PR descriptions (`--pr-body`), plus deterministic cleanup via `slopvet clean`.
- **Declarative EN and PT rule packs:** Bundled YAML rule definitions (`src/slopvet/rules/en.yaml`, `src/slopvet/rules/pt.yaml`) scoring synthetic prose cliches, formatting artifacts, and typography patterns with configurable `--lang` and `--fail-above` thresholds.
- **Configuration (`.slopvet.toml`) and auditable inline ignores:** Upward `.slopvet.toml` auto-discovery up to the git root (or `--config FILE`) supporting per-rule severity overrides (`error`, `warn`, `off`), `ignore` globs, `test_paths`, and `sv002` mock-ratio thresholds, alongside inline suppressions (`# slopvet: ignore SV00X -- <reason>` / `// slopvet: ignore SV00X -- <reason>`) that reject bare ignores lacking a written reason.
- **Diff-scoped AST checks (`SV001`–`SV006`):** Unified `git diff` hunk parser (`--diff`, `--staged`) paired with Python stdlib `ast` and TypeScript/TSX/JavaScript/JSX `tree-sitter` analyzers covering assertionless/tautological tests (`SV001`), mocking modified production modules or excessive mocks without assertions (`SV002`), silent exception swallowing (`SV003`), blanket type/lint suppressions (`SV004`), production stubs and debug leftovers (`SV005`), and Unicode/prose checks (`SV006`).
- **Multiple output formats:** Structured `SARIF 2.1.0` (for GitHub Code Scanning and editor viewers), `text`, `json`, and `markdown` outputs with deterministic exit codes (`0` pass, `1` blocking finding/invalid receipt, `2` usage/config/git error).
- **Deterministic Proof Receipts (`slopvet stamp`, `slopvet verify`, `slopvet keygen`):** Executes test commands with `shell=False`, binds results to `git_head` and canonical `diff_sha256`, parses JUnit XML (`--junit`), `pytest`, `vitest`, and `jest` summaries with honest degradation (`status: "unparsed"`, `method: "none"`, `null` counts when unrecognized), and supports both default `sha256-hash-only` and opt-in `ed25519-signed` attestation (`--key` / `--pubkey`).
- **Composite GitHub Action (`action.yml`) & GitHub-native distribution:** 5-line drop-in workflow action (`uses: acoplum/slopvet@v0`) powered by `astral-sh/setup-uv` that installs directly from the checked-out action repository (`github.action_path`) with zero PyPI dependency, automatic `pull_request` `base...head` diff detection, SARIF generation, optional Proof Receipt verification, and outputs (`findings-count`, `sarif-file`, `receipt-verified`), alongside pre-built GitHub Release wheel/sdist artifacts and `SHA256SUMS.txt`.
- **`pre-commit` hooks (`.pre-commit-hooks.yaml`):** Ready-to-use `slopvet-diff` (`slopvet check --staged`) and `slopvet-docs` (`slopvet check` on staged Markdown files) hooks.
- **Pure-stdlib `stdio` MCP server (`slopvet mcp`):** Zero-extra-dependency Model Context Protocol server over `stdio` exposing `vet_diff`, `vet_prose`, and `stamp_proof` tools for Claude Code, Cursor, Codex, and Orca.
- **Agent skill and project docs:** Bundled coding-agent instructions at [skills/slopvet/SKILL.md](skills/slopvet/SKILL.md), before/after SVG visual (`docs/before-after.svg`), starter tasks at [docs/GOOD_FIRST_ISSUES.md](docs/GOOD_FIRST_ISSUES.md), and Apache-2.0 + DCO governance (`LICENSE`, `NOTICE`, `CONTRIBUTING.md`, `SECURITY.md`).

[Unreleased]: https://github.com/acoplum/slopvet/compare/v0.2.0...HEAD
[0.2.0]: https://github.com/acoplum/slopvet/compare/v0.1.0...v0.2.0
[0.1.0]: https://github.com/acoplum/slopvet/releases/tag/v0.1.0
