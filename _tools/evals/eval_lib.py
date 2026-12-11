#!/usr/bin/env python3
"""Shared boilerplate for the wiki_eval_*.py regression suites.

Provides stdlib ``unittest.TestCase`` subTest-backed check recording and shared
fixture helpers so every eval suite uses uniform assertions without custom
result counters.
"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

_TOOLS_DIR = str(Path(__file__).resolve().parents[1])
if _TOOLS_DIR not in sys.path:
    sys.path.insert(0, _TOOLS_DIR)


# Characters str.splitlines treats as line breaks but Markdown does not. Parser,
# rebuild, and lookup suites share this list so all eight stay covered together.
NON_MARKDOWN_LINE_SEPARATORS = (
    "\x0b", "\x0c", "\x1c", "\x1d", "\x1e", "\x85", "\u2028", "\u2029",
)


_ACTIVE_CASE: EvalTestCase | None = None


class EvalTestCase(unittest.TestCase):
    """Stdlib unittest.TestCase base with subTest-backed check recording."""

    def setUp(self) -> None:
        global _ACTIVE_CASE
        self._prev_case = _ACTIVE_CASE
        _ACTIVE_CASE = self

    def tearDown(self) -> None:
        global _ACTIVE_CASE
        _ACTIVE_CASE = self._prev_case

    def record(self, name: str, ok: bool, detail: str = "") -> None:
        with self.subTest(check=name):
            self.assertTrue(ok, detail)


class _ActiveResultsProxy:
    """Routes module-level helper calls (`results.record(...)`) into the active EvalTestCase."""

    def record(self, name: str, ok: bool, detail: str = "") -> None:
        if _ACTIVE_CASE is None:
            raise RuntimeError("results.record() called outside an EvalTestCase")
        _ACTIVE_CASE.record(name, ok, detail)


active_results = _ActiveResultsProxy()


def frontmatter(
    *,
    title: str = "t",
    type: str = "concept",
    created: str = "2026-01-01",
    updated: str = "2026-01-01",
    sources: str = "[]",
    tags: str = "x",
    confidence: str = "medium",
    extra: str = "",
) -> str:
    """Render a minimal, lint-shaped YAML frontmatter block (with fences).

    ``tags`` is the inline comma-separated body of the ``tags: [...]`` list.
    ``extra`` is appended verbatim before the closing fence, for suite-specific
    keys such as ``review_by:`` or ``agent_use_cases:`` lines.
    """
    return (
        "---\n"
        f"title: {title}\n"
        f"type: {type}\n"
        f"created: {created}\n"
        f"updated: {updated}\n"
        f"sources: {sources}\n"
        f"tags: [{tags}]\n"
        f"confidence: {confidence}\n"
        f"{extra}"
        "---\n"
    )


def page(*, body: str = "body\n", **frontmatter_kwargs: str) -> str:
    """A full fixture page: frontmatter (see ``frontmatter``) plus a body."""
    return frontmatter(**frontmatter_kwargs) + body
