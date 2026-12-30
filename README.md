# SlopVet

**SlopVet is a deterministic (<1s, zero-LLM) CLI, GitHub Action, and MCP server that catches AI-generated PR slop — fake tests, silent catches, new `@ts-ignore`s, and synthetic prose — and stamps a cryptographic test-proof receipt on every PR.**

![SlopVet Before and After](docs/before-after.svg)

<details>
<summary>Text transcript of the Before -> After example</summary>

Unvetted AI PR body (`PR_BODY.md`):

```markdown
In today's fast-paced digital landscape, this seamless refactor plays a crucial role.
It's not just about speed, it's about unlocking the full potential of your team.
All tests pass!
```

Running `slopvet check --diff main...HEAD --pr-body PR_BODY.md` (`0.14s`, zero LLM calls):

```text
tests/test_billing.py:4:1 [error] SV001 Tautological test 'test_apply_discount' contains only trivial assertions.
src/billing.py:18:5 [error] SV003 Silent exception swallowing (Exception: pass/...) without handling.
src/api.ts:9:3 [error] SV004 Type suppression '@ts-ignore' introduced.
PR_BODY.md:1:1 [warning] SV006 AI slop cliche (en_slop_01): "In today's fast-paced"
Summary: 4 file(s) checked | 3 error(s), 1 warning(s) | exit 1
```

After fixing the flagged hunks and stamping real test output:

```bash
slopvet check --diff main...HEAD --pr-body PR_BODY.md   # 0 error(s), 0 warning(s) | exit 0
slopvet stamp --base main --out receipt.md -- pytest -q
slopvet verify --receipt receipt.md --base main         # VERIFIED (diff sha256:9f3a...c21e)
```

</details>

> **Release `v0.2.0`:** All checks run 100% locally and offline with zero API keys and zero LLM calls. Code analysis is diff-scoped by default so legacy code never breaks CI.

## 30-Second Quickstart

### 1. GitHub Action (5 Lines, Zero Setup)

Primary zero-install CI path — works in any language repository, installs directly from the checked-out action repository (`github.action_path`) via `astral-sh/setup-uv` with zero PyPI dependency, and auto-detects `base...head` on `pull_request` events:

```yaml
- uses: actions/checkout@v4
  with:
    fetch-depth: 0
- uses: acoplum/slopvet@v0
  with:
    fail-above: 30
    format: sarif
    verify-receipt: false
```

When enabling `verify-receipt: true` on `pull_request` workflows, check out the PR head commit so `git HEAD` matches the stamped commit:

```yaml
- uses: actions/checkout@v4
  with:
    ref: ${{ github.event.pull_request.head.sha }}
    fetch-depth: 0
- uses: acoplum/slopvet@v0
  with:
    fail-above: 30
    format: sarif
    verify-receipt: true
    # pubkey: .github/slopvet.pub   # optional: require ed25519-signed receipts
```

Optional SARIF upload (for public repositories or repositories with GitHub Code Scanning / GHAS enabled):

```yaml
- name: Upload SlopVet SARIF to GitHub Code Scanning
  if: always()
  uses: github/codeql-action/upload-sarif@v3
  with:
    sarif_file: slopvet.sarif
```

Action outputs: `findings-count`, `sarif-file`, and `receipt-verified` (`true`, `false`, or `skipped`).

### 2. CLI (`uvx` / Direct Release Wheel / Local Source)

```bash
# Run directly via uvx (zero install required)
uvx --from git+https://github.com/acoplum/slopvet@v0.2.0 slopvet check --diff main...HEAD
uvx --from git+https://github.com/acoplum/slopvet@v0.2.0 slopvet check README.md

# Or install the pre-built GitHub Release wheel (Python 3.10+)
pip install https://github.com/acoplum/slopvet/releases/download/v0.2.0/slopvet-0.2.0-py3-none-any.whl

# Or install from a local checkout
python -m pip install -e .
```

Common commands once `slopvet` is installed (or prefixed with `uvx --from git+https://github.com/acoplum/slopvet@v0.2.0`):

```bash
# Diff-scoped AST + prose + Unicode checks on your branch
slopvet check --diff main...HEAD --pr-body PR_BODY.md

# Check staged changes before committing
slopvet check --staged

# Emit SARIF 2.1.0 for GitHub Code Scanning or editor SARIF viewers
slopvet check --diff main...HEAD --format sarif > slopvet.sarif

# Clean hidden Unicode, lookalike spaces, and safe cliches without corrupting Markdown
slopvet clean README.md -o README.clean.md
cat draft.md | slopvet clean --stdin --lang pt

# Stamp real test output into a diff-bound Proof Receipt and verify it
slopvet stamp --base main --out receipt.md -- pytest -q
slopvet verify --receipt receipt.md --base main
```

### 3. `pre-commit` Hooks

Add `.pre-commit-config.yaml` to run SlopVet automatically before every local commit:

```yaml
repos:
  - repo: https://github.com/acoplum/slopvet
    rev: v0.2.0
    hooks:
      - id: slopvet-diff   # runs `slopvet check --staged` on staged changes
      - id: slopvet-docs   # runs `slopvet check` on staged Markdown files
```

### 4. MCP Server & Agent Skill (Claude Code, Cursor, Codex, Orca)

Start the zero-dependency `stdio` MCP server with `uvx --from git+https://github.com/acoplum/slopvet@v0.2.0 slopvet mcp` (or `slopvet mcp` when installed). It exposes three tools: `vet_diff`, `vet_prose`, and `stamp_proof`.

**Claude Code / Cursor (`.mcp.json` or `~/.cursor/mcp.json`):**

```json
{
  "mcpServers": {
    "slopvet": {
      "command": "uvx",
      "args": [
        "--from",
        "git+https://github.com/acoplum/slopvet@v0.2.0",
        "slopvet",
        "mcp"
      ]
    }
  }
}
```

**Codex (`~/.codex/config.toml`):**

```toml
[mcp_servers.slopvet]
command = "uvx"
args = ["--from", "git+https://github.com/acoplum/slopvet@v0.2.0", "slopvet", "mcp"]
```

Ready-to-use agent instructions live in [`skills/slopvet/SKILL.md`](skills/slopvet/SKILL.md).

## Rules (`SV001`–`SV006`)

All code checks are **diff-scoped by default** with `--diff` or `--staged`: SlopVet parses unified `git diff` hunks and flags only defects introduced or modified in the PR.

| Rule | Scope | Default | What it catches |
|---|---|---|---|
| `SV001` | Python, TS/TSX/JS/JSX, Go (`*_test.go`) tests | `error` | Assertionless tests or tests with only tautological assertions (`assert True`, `assert 1 == 1`, `expect(true).toBe(true)`, `expect(1).toEqual(1)`, `assert.True(t, true)`). |
| `SV002` | Python, TS/TSX/JS/JSX tests | `error` | Tests mocking (`vi.mock`, `jest.mock`, `unittest.mock.patch`, `monkeypatch.setattr`) the production module modified in the same diff, or exceeding the mock ratio with zero behavioral assertions. |
| `SV003` | Python, TS/TSX/JS/JSX, Go (`*.go`) | `error` | Silent error/exception swallowing (`except: pass`, `except Exception: pass`, `except ...: ...`, empty `catch {}`, `.catch(() => {})`, Go `_ = fn()`, `_ = err`, and empty `if err != nil {}`) lacking logging, rethrow, return, or an auditable inline ignore. |
| `SV004` | Python, TS/TSX/JS/JSX, Go (`*.go`) | `error` | New blanket type/lint suppressions: `@ts-ignore`, `@ts-nocheck`, `@ts-expect-error` without explanation, `as any`, bare `# type: ignore` (without `[code]`), bare `# noqa` (without codes), bare `eslint-disable`, and bare or unexplained `//nolint`. |
| `SV005` | Non-test production files | `error` | Production stubs (`raise NotImplementedError` outside `@abstractmethod`/`Protocol`, `throw new Error("not implemented")`) and debug leftovers (`breakpoint()`, `pdb.set_trace()`, `debugger;`, `console.debug`, `console.log("DEBUG"...)`). |
| `SV006` | All code, Markdown, `--pr-body` | `error` (Unicode) / `warning` (prose) | Invisible, zero-width, and bidirectional Trojan Source Unicode characters (blocking `error` everywhere) plus synthetic prose scoring (`rules/en.yaml`, `rules/pt.yaml`) on Markdown, docs, and `--pr-body`. |

## Deterministic Proof Receipts & Trust Model

`slopvet stamp` executes your real test command (`shell=False`), hashes the canonical `git diff`, parses test counts from **JUnit XML (`--junit`)**, **`pytest`**, **`vitest`**, **`jest`**, **`go test -json`**, **`cargo test`**, or **`bun test`**, and emits a collapsible Markdown receipt embedding signed JSON inside `<!-- slopvet:receipt:v1 ... -->`. For `go test -json`, parent tests and `t.Run` subtests are counted per individual test event.

When a runner's output format is unrecognized, SlopVet degrades honestly and records `{"status": "unparsed", "method": "none", "passed": null, "failed": null, "skipped": null}`. It never guesses test counts.

| Trust Level | Setup | What It Proves | What It Does Not Prevent |
|---|---|---|---|
| `sha256-hash-only` (default) | Zero key setup (`slopvet stamp --base main -- pytest -q`) | Consistency between the recorded test run, `git_head`, and `diff_sha256`. Editing even 1 byte after stamping makes `slopvet verify` exit `1`. | Forgery by a user or agent with full local control over the client that recomputes the SHA-256 hash. |
| `ed25519-signed` (opt-in) | Generate keypair via `slopvet keygen`, stamp with `--key`, verify in CI with `--pubkey` | Cryptographic tamper resistance bound to a signing key held outside the untrusted client (for example CI secrets or a trusted runner). | Bugs inside the test suite itself or omitted test coverage. |

```bash
# Opt-in Ed25519 signing flow
slopvet keygen --out-private slopvet.key --out-public slopvet.pub
slopvet stamp --base main --key slopvet.key --junit junit.xml --out receipt.md -- pytest -q --junitxml=junit.xml
slopvet verify --pr-body PR_BODY.md --pubkey slopvet.pub --base main
```

## Configuration (`.slopvet.toml`) & Auditable Inline Ignores

SlopVet auto-discovers `.slopvet.toml` upward to the git repository root (or accepts `--config FILE`):

```toml
lang = "en"
fail_above = 30.0
ignore = ["vendor/**", "**/generated/**"]
test_paths = [
  "tests/**",
  "**/test_*.py",
  "**/*_test.go",
  "**/*.test.ts",
  "**/*.spec.ts",
]

[rules]
SV001 = "error"   # error | warn | off
SV002 = "error"
SV003 = "error"
SV004 = "error"
SV005 = "error"
SV006 = "error"

[sv002]
mock_ratio_threshold = 3.0
min_mocks_for_ratio = 2
```

### Auditable Inline Suppressions

Inline suppressions require a **non-empty reason** after `--`. Bare ignores without `-- <reason>` are rejected.

```python
try:
    os.unlink(tmp_file)
except FileNotFoundError:  # slopvet: ignore SV003 -- file already removed by worker
    pass
```

```typescript
try {
  socket.close();
} catch (err) {
  // slopvet: ignore SV003 -- idempotent close during shutdown
}
```

### Exit Codes

| Code | Meaning |
|---|---|
| `0` | Passed: zero blocking findings, valid receipt, or stamped command exited `0`. |
| `1` | Failed: blocking AST/Unicode finding, prose score `> --fail-above`, failing stamped command, or invalid/tampered receipt. |
| `2` | Invalid arguments, malformed `.slopvet.toml`, unsupported language, git/key error, or missing path. |

## Limitations

- **Not a proof of business correctness:** SlopVet does not prove application semantics or replace human architectural review. It removes mechanically detectable AI-generated defects before review.
- **`sha256-hash-only` vs. `ed25519-signed` receipts:** Default `sha256-hash-only` receipts verify consistency between `git_head` + `diff_sha256` and the recorded run, catching post-test edits down to 1 byte. Because anyone controlling the local client can recompute a SHA-256 digest, tamper-resistant attestation requires `ed25519-signed` mode with a signing key stored outside the untrusted client and verified via `--pubkey`.
- **Statistical and lexical prose signals, not forensic authorship proof:** Synthetic prose detection runs 100% offline with zero LLM calls. Scores report objective lexical, structural, and Unicode signals rather than proving who authored a document.

## Contributing & Good First Issues

Contributions are welcome under **Apache-2.0 + DCO** (`git commit -s`). See [`CONTRIBUTING.md`](CONTRIBUTING.md) and six scoped starter tasks in [`docs/GOOD_FIRST_ISSUES.md`](docs/GOOD_FIRST_ISSUES.md) (Go/Rust analyzers, ES/FR/DE rule packs, additional test runner parsers, pre-2022 README regression fixtures, and editor SARIF recipes).

## Attribution and License

- Licensed under the **Apache License, Version 2.0** (`LICENSE`).
- Prose detection layer originated from acoplum/fatuus Layer 0 (Apache-2.0).
