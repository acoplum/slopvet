"""Deterministic Proof Receipt engine (``slopvet stamp``, ``slopvet verify``, ``slopvet keygen``).

Binds a real test command execution to the repository's canonical ``git_head`` and
``diff_sha256`` with either SHA-256 baseline integrity or opt-in Ed25519 signing.
"""

from __future__ import annotations

import base64
import contextlib
import hashlib
import hmac
import json
import os
import re
import subprocess
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import (
    Ed25519PrivateKey,
    Ed25519PublicKey,
)

from .ast_engine.runner import analyze_diff
from .config import SlopVetConfig
from .diff_parser import (
    get_canonical_diff_bytes,
    get_git_head,
    get_git_root,
    is_dirty_tree,
    resolve_git_ref,
    run_git_diff,
)
from .test_parsers import TestSummary, parse_test_output

RECEIPT_SCHEMA_VERSION = "1"
TrustLevel = Literal["sha256-hash-only", "ed25519-signed"]

_RECEIPT_COMMENT_RE = re.compile(
    r"<!--\s*slopvet:receipt:v1\s*(.*?)\s*-->",
    re.DOTALL,
)

_REQUIRED_PAYLOAD_KEYS: frozenset[str] = frozenset(
    {
        "schema_version",
        "git_head",
        "git_base",
        "diff_sha256",
        "dirty_tree",
        "command",
        "exit_code",
        "duration_ms",
        "test_summary",
        "slopvet_findings",
        "trust_level",
        "signature",
    }
)


class ReceiptError(RuntimeError):
    """Raised on configuration, key-loading, or subprocess execution failures."""


@dataclass(frozen=True, slots=True)
class SlopVetFindingsSummary:
    """Compact summary of diff-scoped SlopVet AST/prose findings at stamp time."""

    files_checked: int
    error_count: int
    warning_count: int
    by_rule: dict[str, int]

    def to_dict(self) -> dict[str, Any]:
        return {
            "files_checked": self.files_checked,
            "error_count": self.error_count,
            "warning_count": self.warning_count,
            "by_rule": dict(sorted(self.by_rule.items())),
        }


@dataclass(frozen=True, slots=True)
class ProofReceipt:
    """Canonical deterministic proof receipt linking a command run to a git diff."""

    schema_version: str
    git_head: str
    git_base: str | None
    diff_sha256: str
    dirty_tree: bool
    command: tuple[str, ...]
    exit_code: int
    duration_ms: float
    test_summary: TestSummary
    slopvet_findings: SlopVetFindingsSummary
    trust_level: TrustLevel
    signature: str

    def unsigned_dict(self) -> dict[str, Any]:
        """Return the canonical payload dictionary excluding ``signature``."""
        return {
            "schema_version": self.schema_version,
            "git_head": self.git_head,
            "git_base": self.git_base,
            "diff_sha256": self.diff_sha256,
            "dirty_tree": self.dirty_tree,
            "command": list(self.command),
            "exit_code": self.exit_code,
            "duration_ms": self.duration_ms,
            "test_summary": self.test_summary.to_dict(),
            "slopvet_findings": self.slopvet_findings.to_dict(),
            "trust_level": self.trust_level,
        }

    def to_dict(self) -> dict[str, Any]:
        payload = self.unsigned_dict()
        payload["signature"] = self.signature
        return payload


@dataclass(frozen=True, slots=True)
class VerifyResult:
    """Outcome of verifying a SlopVet Proof Receipt against a git repository."""

    valid: bool
    errors: tuple[str, ...]
    trust_level: str | None = None
    git_head: str | None = None
    diff_sha256: str | None = None
    exit_code: int | None = None
    payload: dict[str, Any] | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "valid": self.valid,
            "errors": list(self.errors),
            "trust_level": self.trust_level,
            "git_head": self.git_head,
            "diff_sha256": self.diff_sha256,
            "exit_code": self.exit_code,
        }


def canonical_json_bytes(payload: Mapping[str, Any]) -> bytes:
    """Serialize ``payload`` deterministically as UTF-8 canonical JSON bytes."""
    return json.dumps(
        payload,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    ).encode("utf-8")


def generate_ed25519_keypair(
    *,
    private_key_path: Path,
    public_key_path: Path,
) -> tuple[Path, Path]:
    """Generate a PEM-encoded Ed25519 keypair for opt-in receipt signing."""
    private_key = Ed25519PrivateKey.generate()
    public_key = private_key.public_key()

    priv_pem = private_key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    )
    pub_pem = public_key.public_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PublicFormat.SubjectPublicKeyInfo,
    )

    try:
        private_key_path.parent.mkdir(parents=True, exist_ok=True)
        public_key_path.parent.mkdir(parents=True, exist_ok=True)
        private_key_path.write_bytes(priv_pem)
        with contextlib.suppress(OSError):
            os.chmod(private_key_path, 0o600)
        public_key_path.write_bytes(pub_pem)
    except OSError as exc:
        raise ReceiptError(f"Failed to write Ed25519 keypair: {exc}") from exc

    return private_key_path, public_key_path


def load_ed25519_private_key(path: Path) -> Ed25519PrivateKey:
    """Load an Ed25519 private key from a PEM file."""
    if not path.is_file():
        raise ReceiptError(f"Private key file not found: {path}")
    try:
        raw = path.read_bytes()
        key = serialization.load_pem_private_key(raw, password=None)
    except (OSError, ValueError, TypeError) as exc:
        raise ReceiptError(f"Invalid private key file {path}: {exc}") from exc
    if not isinstance(key, Ed25519PrivateKey):
        raise ReceiptError(f"Expected an Ed25519 private key in {path}, got {type(key).__name__}.")
    return key


def load_ed25519_public_key(path: Path) -> Ed25519PublicKey:
    """Load an Ed25519 public key from a PEM file."""
    if not path.is_file():
        raise ReceiptError(f"Public key file not found: {path}")
    try:
        raw = path.read_bytes()
        key = serialization.load_pem_public_key(raw)
    except (OSError, ValueError, TypeError) as exc:
        raise ReceiptError(f"Invalid public key file {path}: {exc}") from exc
    if not isinstance(key, Ed25519PublicKey):
        raise ReceiptError(f"Expected an Ed25519 public key in {path}, got {type(key).__name__}.")
    return key


def sign_unsigned_payload(
    unsigned_payload: Mapping[str, Any],
    *,
    private_key: Ed25519PrivateKey | None = None,
) -> tuple[TrustLevel, str]:
    """Sign ``unsigned_payload`` with Ed25519 (if key given) or baseline SHA-256 hash."""
    payload_copy = dict(unsigned_payload)
    if private_key is not None:
        trust_level: TrustLevel = "ed25519-signed"
        payload_copy["trust_level"] = trust_level
        canonical = canonical_json_bytes(payload_copy)
        sig_bytes = private_key.sign(canonical)
        signature = "ed25519:" + base64.b64encode(sig_bytes).decode("ascii")
        return trust_level, signature

    trust_level = "sha256-hash-only"
    payload_copy["trust_level"] = trust_level
    canonical = canonical_json_bytes(payload_copy)
    digest = hashlib.sha256(canonical).hexdigest()
    return trust_level, f"sha256:{digest}"


def render_receipt_markdown(receipt: ProofReceipt) -> str:
    """Render a collapsible Markdown block embedding the canonical JSON receipt."""
    icon = "✓" if receipt.exit_code == 0 else "✗"
    short_diff = f"{receipt.diff_sha256[:8]}...{receipt.diff_sha256[-6:]}"

    ts = receipt.test_summary
    if ts.status == "parsed":
        test_brief = f"{ts.passed} passed, {ts.failed} failed"
        test_detail = (
            f"`{ts.passed} passed, {ts.failed} failed, {ts.skipped} skipped` (`{ts.method}`)"
        )
    else:
        test_brief = "tests unparsed"
        test_detail = "`unparsed` (`method=none`; output format unrecognized)"

    cmd_display = " ".join(receipt.command)
    findings = receipt.slopvet_findings

    # Escape any literal "-->" sequence inside JSON strings so HTML comment never breaks.
    embedded_json = canonical_json_bytes(receipt.to_dict()).decode("utf-8").replace(
        "-->", "--\\u003e"
    )

    lines = [
        "<details>",
        (
            f"<summary>{icon} SlopVet Proof Receipt ({receipt.trust_level} · "
            f"diff sha256:{short_diff} · exit {receipt.exit_code} · {test_brief})</summary>"
        ),
        "",
        f"- **Trust level:** `{receipt.trust_level}`",
        f"- **Git HEAD:** `{receipt.git_head}`",
    ]
    if receipt.git_base is not None:
        lines.append(f"- **Git base:** `{receipt.git_base}`")
    lines.extend(
        [
            (
                f"- **Diff SHA-256:** `{receipt.diff_sha256}` "
                f"(dirty tree: `{str(receipt.dirty_tree).lower()}`)"
            ),
            (
                f"- **Command:** `{cmd_display}` · **Exit:** `{receipt.exit_code}` · "
                f"**Duration:** `{receipt.duration_ms:.1f}ms`"
            ),
            f"- **Tests:** {test_detail}",
            (
                f"- **SlopVet diff findings:** `{findings.error_count} error(s), "
                f"{findings.warning_count} warning(s)` across `{findings.files_checked}` file(s)"
            ),
            "",
            "<!-- slopvet:receipt:v1",
            embedded_json,
            "-->",
            "</details>",
        ]
    )
    return "\n".join(lines)


def extract_receipt_payload(text: str) -> dict[str, Any] | None:
    """Extract and parse the JSON payload inside ``<!-- slopvet:receipt:v1 ... -->``."""
    match = _RECEIPT_COMMENT_RE.search(text)
    if match is None:
        return None
    raw_json = match.group(1).strip()
    if not raw_json:
        return None
    try:
        parsed = json.loads(raw_json)
    except json.JSONDecodeError:
        return None
    if not isinstance(parsed, dict):
        return None
    return parsed


def _summarize_slopvet_diff(
    *,
    repo_root: Path,
    base_sha: str | None,
    config: SlopVetConfig,
) -> SlopVetFindingsSummary:
    revspec = base_sha if base_sha is not None else "HEAD"
    file_diffs = run_git_diff(revspec=revspec, staged=False, cwd=repo_root)
    results = analyze_diff(
        file_diffs,
        repo_root=repo_root,
        config=config,
        staged=False,
        target_rev=None,
    )
    error_count = 0
    warning_count = 0
    by_rule: dict[str, int] = {}
    for res in results:
        for f in res.findings:
            if f.severity == "error":
                error_count += 1
            elif f.severity == "warning":
                warning_count += 1
            by_rule[f.rule_id] = by_rule.get(f.rule_id, 0) + 1
    return SlopVetFindingsSummary(
        files_checked=len(results),
        error_count=error_count,
        warning_count=warning_count,
        by_rule=by_rule,
    )


def stamp_proof(
    command: Sequence[str],
    *,
    base_ref: str | None = None,
    private_key_path: Path | None = None,
    junit_path: Path | None = None,
    config: SlopVetConfig | None = None,
    cwd: Path | None = None,
) -> tuple[ProofReceipt, str]:
    """Execute ``command``, compute git/diff proof bindings, sign, and render Markdown."""
    if not command:
        raise ReceiptError("No command provided after '--' to stamp.")

    work_dir = (cwd if cwd is not None else Path.cwd()).resolve()
    repo_root = get_git_root(cwd=work_dir)
    cfg = config if config is not None else SlopVetConfig.default()

    private_key = (
        load_ed25519_private_key(private_key_path) if private_key_path is not None else None
    )

    git_head = get_git_head(cwd=repo_root)
    git_base = resolve_git_ref(base_ref, cwd=repo_root) if base_ref is not None else None

    # Run the real verification command as a subprocess.
    started = time.perf_counter()
    try:
        proc = subprocess.run(
            list(command),
            cwd=str(work_dir),
            capture_output=True,
            text=True,
            shell=False,
            check=False,
        )
    except OSError as exc:
        raise ReceiptError(f"Failed to execute command {list(command)!r}: {exc}") from exc
    duration_ms = round((time.perf_counter() - started) * 1000.0, 3)

    # Compute git diff state AFTER running the command so any side-effect edits are bound honestly.
    git_head_after = get_git_head(cwd=repo_root)
    diff_bytes = get_canonical_diff_bytes(base_sha=git_base, cwd=repo_root)
    diff_sha256 = hashlib.sha256(diff_bytes).hexdigest()
    dirty = is_dirty_tree(cwd=repo_root)

    combined_output = (proc.stdout or "") + "\n" + (proc.stderr or "")
    resolved_junit = (
        junit_path if junit_path is None or junit_path.is_absolute() else (work_dir / junit_path)
    )
    test_summary = parse_test_output(combined_output, junit_path=resolved_junit)
    if proc.returncode != 0 and test_summary.status == "parsed" and (test_summary.failed or 0) == 0:
        # Defense in depth: a non-zero command exit with zero parsed failures cannot
        # establish an honest green test count (e.g. crash, harness failure, or abort).
        test_summary = TestSummary.unparsed()
    findings_summary = _summarize_slopvet_diff(
        repo_root=repo_root,
        base_sha=git_base,
        config=cfg,
    )

    trust_level: TrustLevel = "ed25519-signed" if private_key is not None else "sha256-hash-only"
    unsigned_payload: dict[str, Any] = {
        "schema_version": RECEIPT_SCHEMA_VERSION,
        "git_head": git_head_after if git_head_after != git_head else git_head,
        "git_base": git_base,
        "diff_sha256": diff_sha256,
        "dirty_tree": dirty,
        "command": list(command),
        "exit_code": int(proc.returncode),
        "duration_ms": duration_ms,
        "test_summary": test_summary.to_dict(),
        "slopvet_findings": findings_summary.to_dict(),
        "trust_level": trust_level,
    }
    trust_level, signature = sign_unsigned_payload(unsigned_payload, private_key=private_key)

    receipt = ProofReceipt(
        schema_version=RECEIPT_SCHEMA_VERSION,
        git_head=unsigned_payload["git_head"],
        git_base=git_base,
        diff_sha256=diff_sha256,
        dirty_tree=dirty,
        command=tuple(command),
        exit_code=int(proc.returncode),
        duration_ms=duration_ms,
        test_summary=test_summary,
        slopvet_findings=findings_summary,
        trust_level=trust_level,
        signature=signature,
    )
    return receipt, render_receipt_markdown(receipt)


def verify_receipt(
    text: str,
    *,
    public_key_path: Path | None = None,
    base_ref: str | None = None,
    require_zero_exit: bool = True,
    cwd: Path | None = None,
) -> VerifyResult:
    """Verify a SlopVet Proof Receipt against the current git repository and optional public key."""
    work_dir = (cwd if cwd is not None else Path.cwd()).resolve()
    repo_root = get_git_root(cwd=work_dir)

    public_key = (
        load_ed25519_public_key(public_key_path) if public_key_path is not None else None
    )

    payload = extract_receipt_payload(text)
    if payload is None:
        return VerifyResult(
            valid=False,
            errors=("No valid '<!-- slopvet:receipt:v1 ... -->' JSON payload found.",),
        )

    errors: list[str] = []

    missing_keys = sorted(_REQUIRED_PAYLOAD_KEYS - set(payload.keys()))
    if missing_keys:
        errors.append(f"Receipt missing required field(s): {', '.join(missing_keys)}.")
        return VerifyResult(valid=False, errors=tuple(errors), payload=payload)

    if payload.get("schema_version") != RECEIPT_SCHEMA_VERSION:
        errors.append(
            f"Unsupported schema_version {payload.get('schema_version')!r} "
            f"(expected {RECEIPT_SCHEMA_VERSION!r})."
        )

    trust_level = payload.get("trust_level")
    signature = payload.get("signature")
    recorded_head = payload.get("git_head")
    recorded_base = payload.get("git_base")
    recorded_diff_sha = payload.get("diff_sha256")
    recorded_exit = payload.get("exit_code")

    if not isinstance(recorded_head, str) or not recorded_head:
        errors.append("Invalid 'git_head' field in receipt.")
    if recorded_base is not None and not isinstance(recorded_base, str):
        errors.append("Invalid 'git_base' field in receipt.")
    if not isinstance(recorded_diff_sha, str) or not recorded_diff_sha:
        errors.append("Invalid 'diff_sha256' field in receipt.")
    if isinstance(recorded_exit, bool) or not isinstance(recorded_exit, int):
        errors.append("Invalid 'exit_code' field in receipt.")

    # 1. Verify integrity hash / Ed25519 signature over canonical unsigned payload.
    unsigned_payload = {k: v for k, v in payload.items() if k != "signature"}
    canonical = canonical_json_bytes(unsigned_payload)

    if public_key is not None:
        if trust_level != "ed25519-signed":
            errors.append(
                f"Public key verification requires trust_level='ed25519-signed', "
                f"got {trust_level!r}."
            )
        elif not isinstance(signature, str) or not signature.startswith("ed25519:"):
            errors.append("Receipt signature does not have expected 'ed25519:' prefix.")
        else:
            b64_part = signature[len("ed25519:") :]
            try:
                sig_bytes = base64.b64decode(b64_part, validate=True)
                public_key.verify(sig_bytes, canonical)
            except (ValueError, InvalidSignature):
                errors.append(
                    "Ed25519 signature verification failed (tampered payload or wrong key)."
                )
    else:
        if trust_level == "sha256-hash-only":
            expected_sig = "sha256:" + hashlib.sha256(canonical).hexdigest()
            if not isinstance(signature, str) or not hmac.compare_digest(signature, expected_sig):
                errors.append("Receipt SHA-256 payload integrity hash mismatch (tampered payload).")
        elif trust_level == "ed25519-signed":
            errors.append(
                "Receipt is 'ed25519-signed'; pass --pubkey FILE to verify its signature."
            )
        else:
            errors.append(f"Unknown trust_level {trust_level!r}.")

    # 2. Verify exit code requirement.
    if require_zero_exit and isinstance(recorded_exit, int) and recorded_exit != 0:
        errors.append(f"Recorded command exit_code is {recorded_exit} (expected 0).")

    # 3. Verify git HEAD & canonical diff SHA-256 against the live repository.
    actual_head = get_git_head(cwd=repo_root)
    if isinstance(recorded_head, str) and actual_head != recorded_head:
        errors.append(
            f"git_head mismatch: receipt={recorded_head}, actual={actual_head}."
        )

    effective_base: str | None = recorded_base if isinstance(recorded_base, str) else None
    if base_ref is not None:
        resolved_base = resolve_git_ref(base_ref, cwd=repo_root)
        if effective_base != resolved_base:
            errors.append(
                f"git_base mismatch: receipt={effective_base}, requested --base={resolved_base}."
            )
        effective_base = resolved_base

    actual_diff_bytes = get_canonical_diff_bytes(base_sha=effective_base, cwd=repo_root)
    actual_diff_sha = hashlib.sha256(actual_diff_bytes).hexdigest()
    if isinstance(recorded_diff_sha, str) and not hmac.compare_digest(
        actual_diff_sha, recorded_diff_sha
    ):
        errors.append(
            f"diff_sha256 mismatch (diff changed after stamp): "
            f"receipt={recorded_diff_sha}, actual={actual_diff_sha}."
        )

    return VerifyResult(
        valid=len(errors) == 0,
        errors=tuple(errors),
        trust_level=str(trust_level) if trust_level is not None else None,
        git_head=actual_head,
        diff_sha256=actual_diff_sha,
        exit_code=recorded_exit if isinstance(recorded_exit, int) else None,
        payload=payload,
    )
