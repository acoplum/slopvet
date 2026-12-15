# Contributing to SlopVet

Thank you for your interest in contributing to SlopVet.

## License and Contribution Terms

SlopVet is licensed under the **Apache License, Version 2.0** (`LICENSE`).
Under Section 5 of Apache-2.0, contributions submitted to this repository are
provided under the same Apache-2.0 license terms.

## Developer Certificate of Origin (DCO)

Every commit must include a `Signed-off-by` line certifying that you have the
right to submit the work under the project's license, as defined in the
Developer Certificate of Origin 1.1 (<https://developercertificate.org/>).

Use Git's `-s` / `--signoff` flag when committing:

```bash
git commit -s -m "feat(rules): add German prose patterns"
```

This appends:

```text
Signed-off-by: Your Name <your.email@example.com>
```

Pull requests with unsigned commits will not be merged. No separate Contributor
License Agreement (CLA) is required.

## Language and Style

- All code, documentation, commit messages, issues, and pull requests are in
  **English**.
- Declarative prose rule packs for additional languages live in
  `src/slopvet/rules/<lang>.yaml` with paired unit tests.
- Keep the critical path **zero-LLM, offline, and deterministic**.

## Local Verification

Before opening a pull request, run the full local test and check suite:

```bash
python -m pip install -e ".[dev]"
ruff check src tests
mypy src
pytest -q
```

## Pull Request Checklist

1. Commits are signed off with `git commit -s`.
2. New rules or detectors include both positive and negative test fixtures
   (including real Markdown non-corruption cases where applicable).
3. All CI checks (`ruff`, `mypy`, `pytest`) pass on Python 3.10 and 3.12.
