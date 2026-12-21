"""Validation tests for ``action.yml``, Skill, SVG, issue templates, and v0.2.0 packaging."""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

import yaml

if sys.version_info >= (3, 11):
    import tomllib
else:  # pragma: no cover - Python 3.10 fallback
    import tomli as tomllib

from slopvet import __version__
from slopvet.receipt import stamp_proof

REPO_ROOT = Path(__file__).resolve().parent.parent


def _extract_action_python_script() -> str:
    action = yaml.safe_load((REPO_ROOT / "action.yml").read_text(encoding="utf-8"))
    run_step = action["runs"]["steps"][1]
    bash_script = str(run_step["run"])
    match = re.search(r"<<'PY'\n(.*?)\nPY\s*$", bash_script, re.DOTALL)
    assert match is not None, "Expected embedded Python runner inside action.yml"
    return match.group(1)


def _git(repo: Path, *args: str) -> str:
    proc = subprocess.run(
        ["git", *args],
        cwd=str(repo),
        capture_output=True,
        text=True,
        shell=False,
        check=True,
    )
    return proc.stdout.strip()


def _parse_github_output(path: Path) -> dict[str, str]:
    parsed: dict[str, str] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        if "=" in line:
            key, val = line.split("=", 1)
            parsed[key] = val
    return parsed


def test_action_yml_schema_and_security_hygiene() -> None:
    action_path = REPO_ROOT / "action.yml"
    assert action_path.is_file()
    action = yaml.safe_load(action_path.read_text(encoding="utf-8"))
    assert isinstance(action, dict)
    assert action["runs"]["using"] == "composite"

    expected_inputs = {
        "paths": ".",
        "diff": "",
        "lang": "en",
        "fail-above": "30",
        "format": "sarif",
        "sarif-file": "slopvet.sarif",
        "verify-receipt": "false",
        "pr-body-file": "",
        "pubkey": "",
        "config": "",
        "install-source": "",
    }
    inputs = action["inputs"]
    for key, default in expected_inputs.items():
        assert key in inputs, f"Missing action input: {key}"
        assert str(inputs[key]["default"]) == default
        assert "${{" not in str(inputs[key]["description"])

    outputs = action["outputs"]
    assert set(outputs.keys()) == {"findings-count", "sarif-file", "receipt-verified"}

    steps = action["runs"]["steps"]
    assert steps[0]["uses"].startswith("astral-sh/setup-uv@")
    run_env = steps[1]["env"]
    assert run_env["ACTION_PATH"] == "${{ github.action_path }}"
    run_script = str(steps[1]["run"])
    # Ensure GitHub Actions inputs are passed via env vars rather than interpolated into bash.
    assert "${{ inputs." not in run_script
    assert '"${INPUT_INSTALL_SOURCE:-$ACTION_PATH}"' in run_script


def test_action_runner_pr_diff_autodetect_sarif_and_receipt(tmp_path: Path) -> None:
    repo = tmp_path / "demo_repo"
    repo.mkdir()
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.name", "SlopVet Tester")
    _git(repo, "config", "user.email", "tester@example.com")
    (repo / "service.py").write_text("def ping() -> str:\n    return 'pong'\n", encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "Base commit")
    base_sha = _git(repo, "rev-parse", "HEAD")

    _git(repo, "checkout", "-b", "feat/pr-demo")
    (repo / "service.py").write_text(
        "def ping() -> str:\n    return 'pong'\n\n"
        "def health() -> bool:\n    return True\n",
        encoding="utf-8",
    )
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "Add health helper")
    head_sha = _git(repo, "rev-parse", "HEAD")

    # Generate a real Proof Receipt bound to main -> HEAD.
    _, receipt_md = stamp_proof(
        [sys.executable, "-c", "print('4 passed in 0.02s')"],
        base_ref="main",
        cwd=repo,
    )

    event_file = tmp_path / "event.json"
    event_file.write_text(
        json.dumps(
            {
                "pull_request": {
                    "base": {"sha": base_sha},
                    "head": {"sha": head_sha},
                    "body": f"## Summary\n\nAdded health helper.\n\n{receipt_md}\n",
                }
            }
        ),
        encoding="utf-8",
    )

    runner_script = _extract_action_python_script()
    slopvet_bin = Path(sys.executable).parent / "slopvet"
    assert slopvet_bin.is_file(), f"Expected slopvet entrypoint at {slopvet_bin}"

    gh_output = tmp_path / "github_output.txt"
    sarif_out = repo / "out" / "slopvet.sarif"
    env: dict[str, str] = {
        **os.environ,
        "SLOPVET_BIN": str(slopvet_bin),
        "GITHUB_EVENT_NAME": "pull_request",
        "GITHUB_EVENT_PATH": str(event_file),
        "GITHUB_BASE_REF": "main",
        "GITHUB_OUTPUT": str(gh_output),
        "RUNNER_TEMP": str(tmp_path),
        "INPUT_PATHS": ".",
        "INPUT_DIFF": "",
        "INPUT_LANG": "en",
        "INPUT_FAIL_ABOVE": "30",
        "INPUT_FORMAT": "sarif",
        "INPUT_SARIF_FILE": str(sarif_out),
        "INPUT_VERIFY_RECEIPT": "true",
        "INPUT_PR_BODY_FILE": "",
        "INPUT_PUBKEY": "",
        "INPUT_CONFIG": "",
    }

    proc = subprocess.run(
        [sys.executable, "-c", runner_script],
        cwd=str(repo),
        env=env,
        capture_output=True,
        text=True,
        shell=False,
        check=False,
    )
    assert proc.returncode == 0, f"stdout={proc.stdout}\nstderr={proc.stderr}"
    assert sarif_out.is_file()
    sarif_data: dict[str, Any] = json.loads(sarif_out.read_text(encoding="utf-8"))
    assert sarif_data["version"] == "2.1.0"
    assert sarif_data["runs"][0]["results"] == []

    outputs = _parse_github_output(gh_output)
    assert outputs["findings-count"] == "0"
    assert outputs["sarif-file"] == str(sarif_out)
    assert outputs["receipt-verified"] == "true"

    # Tamper with event body (remove receipt) and confirm verify-receipt fails cleanly.
    bad_event = tmp_path / "event_no_receipt.json"
    bad_event.write_text(
        json.dumps(
            {
                "pull_request": {
                    "base": {"sha": base_sha},
                    "head": {"sha": head_sha},
                    "body": "All tests pass!",
                }
            }
        ),
        encoding="utf-8",
    )
    gh_output_fail = tmp_path / "github_output_fail.txt"
    bad_env = {
        **env,
        "GITHUB_EVENT_PATH": str(bad_event),
        "GITHUB_OUTPUT": str(gh_output_fail),
    }
    fail_proc = subprocess.run(
        [sys.executable, "-c", runner_script],
        cwd=str(repo),
        env=bad_env,
        capture_output=True,
        text=True,
        shell=False,
        check=False,
    )
    assert fail_proc.returncode == 1
    fail_outputs = _parse_github_output(gh_output_fail)
    assert fail_outputs["receipt-verified"] == "false"


def test_skill_svg_issue_templates_and_packaging_metadata() -> None:
    # 1. SKILL.md frontmatter + required tool instructions
    skill_text = (REPO_ROOT / "skills" / "slopvet" / "SKILL.md").read_text(encoding="utf-8")
    fm_match = re.match(r"^---\n(.*?)\n---\n", skill_text, re.DOTALL)
    assert fm_match is not None
    frontmatter = yaml.safe_load(fm_match.group(1))
    assert frontmatter["name"] == "slopvet"
    assert isinstance(frontmatter["description"], str) and frontmatter["description"].strip()
    for tool_name in ("vet_diff", "vet_prose", "stamp_proof"):
        assert tool_name in skill_text

    # 2. Before->After SVG is valid XML and includes core rules + Proof Receipt
    svg_text = (REPO_ROOT / "docs" / "before-after.svg").read_text(encoding="utf-8")
    root = ET.fromstring(svg_text)
    assert root.tag.endswith("svg")
    for token in (
        "SV001",
        "SV003",
        "SV004",
        "SV006",
        "Proof Receipt",
        "0.14s",
        "slopvet check --diff main...HEAD",
    ):
        assert token in svg_text
    assert "uvx slopvet" not in svg_text

    # 3. Issue templates & Good First Issues doc
    templates_dir = REPO_ROOT / ".github" / "ISSUE_TEMPLATE"
    assert (templates_dir / "bug_report.md").is_file()
    assert (templates_dir / "rule_or_language_proposal.md").is_file()
    gfi_text = (REPO_ROOT / "docs" / "GOOD_FIRST_ISSUES.md").read_text(encoding="utf-8")
    for label in ("lang/go", "lang/rust", "prose/i18n", "runners", "false-positives", "editor"):
        assert label in gfi_text

    # 4. pyproject.toml v0.2.0 packaging readiness
    pyproject = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    project = pyproject["project"]
    assert project["name"] == "slopvet"
    assert project["version"] == "0.2.0"
    assert __version__ == "0.2.0"
    assert project["license"] == "Apache-2.0"
    assert project["readme"] == "README.md"
    assert project["scripts"]["slopvet"] == "slopvet.cli:main"
    assert "rules/*.yaml" in pyproject["tool"]["setuptools"]["package-data"]["slopvet"]
