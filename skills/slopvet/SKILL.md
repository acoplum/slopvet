---
name: slopvet
description: >-
  Deterministic (<1s, zero-LLM) PR quality gate for coding agents. Run vet_diff,
  vet_prose, and stamp_proof before opening a PR to catch fake tests, silent
  catches, new type/lint suppressions, production stubs, and synthetic prose,
  then attach a verifiable Proof Receipt.
---

# SlopVet Agent Workflow

Use SlopVet before committing or opening a pull request to eliminate repetitive AI-generated code and prose defects mechanically (offline, deterministic, zero LLM calls) and attach verifiable test evidence.

## Available MCP Tools (`slopvet mcp`)

Configure SlopVet as a `stdio` MCP server (`uvx --from git+https://github.com/acoplum/slopvet@v0.2.0 slopvet mcp` or installed `slopvet mcp`) in Claude Code, Codex, Cursor, Antigravity, or Orca. It exposes three tools:

1. **`vet_diff`** — Diff-scoped AST (Python, TS/TSX/JS/JSX, Go), prose, and hidden/bidirectional Unicode check (`SV001`–`SV006`).
   - Parameters: `repo_path` (optional), `diff_ref` (e.g. `"main...HEAD"`), `staged` (`bool`, mutually exclusive with `diff_ref`), `lang` (`"en"` | `"pt"`), `fail_above` (`0`–`100`), `config` (optional `.slopvet.toml` path).
   - CLI equivalent: `slopvet check --diff main...HEAD` or `slopvet check --staged`.

2. **`vet_prose`** — Markdown-safe synthetic prose and hidden/bidi Unicode check on raw text or a file, with optional deterministic sanitization (`clean: true`) that preserves code fences, inline code, frontmatter, URLs, and file paths.
   - Parameters: `text` OR `path` (exactly one required), `lang` (`"en"` | `"pt"`), `fail_above` (`0`–`100`, default `30`), `clean` (`bool`, default `false`).
   - CLI equivalent: `slopvet check PR_BODY.md` / `slopvet clean PR_BODY.md`.

3. **`stamp_proof`** — Executes a real test or lint command directly (`command: list[str]`, always run with `shell=False`) and binds the exit code, duration, parsed test counts, and diff findings to `git_head` + canonical `diff_sha256`.
   - Parameters: `command` (required argv array, e.g. `["pytest", "-q"]`), `repo_path` (optional), `base_ref` (e.g. `"main"`), `key_path` (optional Ed25519 private key PEM), `junit_path` (optional JUnit XML file), `config` (optional).
   - CLI equivalent: `slopvet stamp --base main -- pytest -q`.

## Pre-PR Checklist (Run in Order)

### Step 1: Vet the Diff (`vet_diff`)

Run `vet_diff` against your branch diff (`diff_ref: "main...HEAD"`) or staged changes (`staged: true`):

- Fix every blocking finding (`SV001`–`SV006`):
  - **`SV001`**: Replace assertionless or tautological tests (`assert True`, `expect(1).toBe(1)`) with real behavioral assertions.
  - **`SV002`**: Stop mocking the exact module modified in the diff; test real behavior instead of mock echoes.
  - **`SV003`**: Handle caught exceptions explicitly (log, rethrow, or return a structured error).
  - **`SV004`**: Fix the underlying type/lint issue instead of adding `@ts-ignore`, `as any`, bare `# type: ignore`, bare `# noqa`, bare `eslint-disable`, or bare/unexplained `//nolint`.
  - **`SV005`**: Remove `NotImplementedError` stubs and debug leftovers (`breakpoint()`, `debugger;`, `console.debug`) from production files.
  - **`SV006`**: Remove hidden/bidirectional Unicode control characters immediately.
- Only suppress a genuine edge case using an auditable inline ignore with a concrete reason after `--`:
  - Python: `# slopvet: ignore SV003 -- idempotent cleanup when temp file already removed`
  - JS/TS/Go: `// slopvet: ignore SV003 -- socket already closed during shutdown`
  - Markdown: `<!-- slopvet: ignore SV006 -- literal quote from bug report -->`

### Step 2: Vet PR Description and Docs (`vet_prose`)

Before opening the PR, call `vet_prose` on your draft PR description (`text`) and any modified documentation files (`path`).

- If `synthetic_score > 30` or invisible Unicode characters appear, rewrite filler sentences in direct engineering prose, or pass `clean: true` to strip invisible characters and safe clichés without corrupting code blocks or URLs.
- Never write unverified claims like `"All tests pass!"` without attaching a Proof Receipt.

### Step 3: Stamp Real Test Proof (`stamp_proof`)

After **all** code and documentation edits are final and committed:

1. Call `stamp_proof` with your real test argv list (for example `{"command": ["pytest", "-q"], "base_ref": "main"}` or `{"command": ["npx", "vitest", "run"], "base_ref": "main"}`).
2. Confirm `passed` is `true` (`exit_code == 0`) and `slopvet_findings.error_count == 0`.
3. Paste the returned `receipt_markdown` block verbatim into the PR description (do not alter the `<!-- slopvet:receipt:v1 ... -->` comment).

### Step 4: Keep the Receipt Valid

- Do **not** modify tracked files after calling `stamp_proof`. Even a 1-byte diff change invalidates `diff_sha256` and causes `slopvet verify` in CI to fail with exit code `1`.
- If you make follow-up commits after review, re-run `vet_diff`, re-run `stamp_proof`, and replace the receipt block in the PR description.

## Trust Model Reminder

- `sha256-hash-only` (default): binds the reported test run to `git_head` + `diff_sha256` and catches post-test edits, but cannot prevent forgery by a compromised local client.
- `ed25519-signed` (opt-in via `key_path` / `--key` and verified with `--pubkey`): provides cryptographic tamper resistance when the signing key lives outside the untrusted client (such as CI secrets).
