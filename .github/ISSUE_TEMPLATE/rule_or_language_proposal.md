---
name: New language or rule proposal
about: Propose a new tree-sitter language analyzer, prose rule pack, test parser, or rule check
title: "[proposal]: "
labels: ["enhancement"]
---

## Target Area

- [ ] Language AST analyzer (`tree-sitter-*`)
- [ ] Prose rule pack (`src/slopvet/rules/<lang>.yaml`)
- [ ] Test runner parser (`slopvet stamp`)
- [ ] New AST / lint rule
- [ ] Editor / CI / MCP integration

## Motivation

Explain the concrete AI-generated PR defect or false-positive gap this addresses.

## Deterministic Detection Design (Zero LLM)

- Exact AST node patterns, regexes, or output format matched:
- False-positive guards and edge cases:
- Performance expectation (must remain `< 1s` on typical diffs, zero network or LLM calls):

## Positive and Negative Examples

```text
# Should flag (positive example)
```

```text
# Must NOT flag (negative example)
```
