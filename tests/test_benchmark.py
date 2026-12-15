"""Deterministic latency benchmark proving < 50 ms per document."""

from __future__ import annotations

import statistics
import time

from slopvet.detector import ProseDetector
from slopvet.sanitizer import ProseSanitizer

BENCHMARK_DOC = (
    """---
title: Release Engineering Guide
version: 2.4.0
---

# Release Engineering Guide

This repository enforces deterministic checks on pull requests before review.
See [architecture](https://example.com/org/repo/blob/main/docs/arch.md) and edit
src/service/pipeline.py when adding a new stage.

## Quick Example

```python
def run_pipeline(items: list[str]) -> int:
    # Example code block with plenty of tokens and symbols
    total = 0
    for item in items:
        if item.startswith("ok:"):
            total += 1
    return total
```

## Review Notes

In today's fast-paced world, contributors sometimes paste generated summaries that
delve into a vibrant ecosystem without real measurements. It's not just about style,
it's about keeping diffs reviewable. Use `slopvet check` on README.md and docs/notes.md.

- **Checks:** run unit tests and type checks before opening a pull request.
- **Proof:** attach exact command output rather than vague claims.
"""
    * 4
)


def test_detector_latency_under_50ms_per_document() -> None:
    detector = ProseDetector(lang="en")
    # Warm up rule pack cache once.
    detector.analyze(BENCHMARK_DOC, file_path="bench.md")

    samples_ms: list[float] = []
    for _ in range(15):
        t0 = time.perf_counter()
        result = detector.analyze(BENCHMARK_DOC, file_path="bench.md")
        samples_ms.append((time.perf_counter() - t0) * 1000.0)
        assert result.slop_count > 0
        assert result.structural_count > 0

    median_ms = statistics.median(samples_ms)
    max_ms = max(samples_ms)
    assert median_ms < 50.0, f"Median analyze latency {median_ms:.2f}ms >= 50ms"
    assert max_ms < 50.0, f"Max analyze latency {max_ms:.2f}ms >= 50ms"


def test_sanitizer_latency_under_50ms_per_document() -> None:
    sanitizer = ProseSanitizer(lang="en")
    sanitizer.clean(BENCHMARK_DOC)

    samples_ms: list[float] = []
    for _ in range(15):
        t0 = time.perf_counter()
        res = sanitizer.clean(BENCHMARK_DOC)
        samples_ms.append((time.perf_counter() - t0) * 1000.0)
        assert res.slop_replaced > 0

    median_ms = statistics.median(samples_ms)
    assert median_ms < 50.0, f"Median clean latency {median_ms:.2f}ms >= 50ms"
