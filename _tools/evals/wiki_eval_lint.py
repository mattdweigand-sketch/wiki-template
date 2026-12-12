#!/usr/bin/env python3
"""Behavior tests for lint.py (Tier 1) and lint_signals.py (Tier 2)."""

from __future__ import annotations

import json
import os
import shutil
import tempfile
import unittest
from pathlib import Path

import lint
import lint_signals
from eval_lib import REPO_ROOT, run_unittest


def _write(root: Path, rel: str, text: str) -> Path:
    p = root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")
    return p


def _make_mini_wiki(root: Path) -> None:
    _write(root, "AGENTS.md", "# Agents\nSee [ingest](workflows/ingest/CONTEXT.md).\n")
    _write(root, "README.md", "# Readme\n")
    _write(root, "LICENSE", "MIT\n")
    _write(root, "workflows/ingest/CONTEXT.md", "# Ingest\n")
    (root / "_meta").mkdir(parents=True, exist_ok=True)
    shutil.copy2(REPO_ROOT / "_meta/entity-catalog.json", root / "_meta/entity-catalog.json")
    _write(root, "_meta/schema.md", "# Schema\n")
    _write(root, "_meta/references.md", "# References\nSee [ingest](../workflows/ingest/CONTEXT.md).\n")
    _write(root, "_meta/raw-buckets.json", json.dumps({"description": "b", "buckets": {"notes": "n"}}))
    _write(root, "wiki/_state/lint-adjudications.json", json.dumps({"accepted_orphans": []}))
    _write(root, "wiki/domain.md", "---\nstatus: configured\n---\n# Domain\n")
    (root / "raw/notes").mkdir(parents=True, exist_ok=True)
    _write(root, "raw/notes/.gitkeep", "")
    _write(root, "raw/notes/sample.md", "The exact quoted sentence from the raw source file appears verbatim here.\n")
    _write(
        root,
        "wiki/sources/sample-source.md",
        "---\n"
        "title: Sample Source\ntype: source\nsource_type: notes\ncreated: 2026-05-01\nupdated: 2026-06-10\n"
        "sources: [raw/notes/sample.md]\ntags: [test]\nconfidence: high\n---\n\n"
        "A detailed summary of the raw sample source file containing enough prose words to exceed the thin page threshold cleanly "
        "while referencing the concept page [[alpha-concept]] and rule page [[schema]] so neither page is orphaned.\n"
        + ("Extra factual context for testing. " * 15) + "\n",
    )
    _write(
        root,
        "wiki/concepts/alpha-concept.md",
        "---\n"
        "title: Alpha Concept\ntype: concept\ncreated: 2026-05-01\nupdated: 2026-05-15\n"
        "sources: [sample-source]\ntags: [test]\nconfidence: high\nagent_use_cases:\n  - testing\n---\n\n"
        "Alpha states \"The exact quoted sentence from the raw source file appears verbatim here\" (source: [[sample-source]]).\n"
        + ("Additional grounded explanation to stay well above eighty words. " * 12) + "\n\n"
        "## Open questions / gaps\n\n- None.\n\n"
        "## Related pages\n\n- Derived from: [[sample-source]]\n",
    )
    _write(
        root,
        "wiki/index.md",
        "# Index\n\n| File | Summary |\n|---|---|\n"
        "| [alpha-concept.md](concepts/alpha-concept.md) | Alpha |\n"
        "| [sample-source.md](sources/sample-source.md) | Sample |\n",
    )
    _write(root, "wiki/log.md", "# Log\n\n## [2026-05-01] ingest | Sample\nDone.\n")
    _write(root, "wiki/glossary.md", "# Glossary\n\n### Term\nStable definition.\n")


class LintTests(unittest.TestCase):
    def _run_in(self, root: Path) -> tuple[lint.LintFailures, dict[str, list[lint_signals.Tier2Item]]]:
        old = Path.cwd()
        try:
            os.chdir(root)
            t1, parsed, meta = lint.run_tier1_lint(provenance_view="none")
            pages = sorted(parsed)
            t2, _ = lint_signals.run_tier2_lint(pages, lint.load_adjudications(parsed), parsed_pages=parsed, meta_texts=meta)
            return t1, t2
        finally:
            os.chdir(old)

    def test_clean_fixture_passes_tier1_and_detects_recompile(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            _make_mini_wiki(root)
            t1, t2 = self._run_in(root)
            self.assertEqual(t1, [])
            self.assertEqual(len(t2["recompile_candidates"]), 1)
            self.assertEqual(t2["quote_mismatch"], [])

    def test_tier1_catches_dangling_link_bad_citation_broken_link_and_unconfigured_domain(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            _make_mini_wiki(root)
            _write(root, "wiki/domain.md", "---\nstatus: template\n---\n# Domain\n")
            _write(root, "AGENTS.md", "# Agents\nBroken [missing](workflows/missing.md).\n")
            p = root / "wiki/concepts/alpha-concept.md"
            p.write_text(
                p.read_text("utf-8") + "\nBad [[nope]] and (source: [[sample-source]], [[nope]]).\n",
                encoding="utf-8",
            )
            t1, _ = self._run_in(root)
            checks = {c for c, _, _ in t1}
            self.assertIn("entity-configuration", checks)
            self.assertIn("workflow-link", checks)
            self.assertIn("dangling-link", checks)
            self.assertIn("citation-tag", checks)

    def test_tier2_catches_quote_mismatch_volatile_glossary_and_review_due(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            _make_mini_wiki(root)
            _write(root, "wiki/glossary.md", "# Glossary\n\n### LiveThing\nThis item is still pending resolution.\n")
            p = root / "wiki/concepts/alpha-concept.md"
            txt = p.read_text("utf-8").replace("confidence: high", "confidence: high\nreview_by: 2020-01-01")
            txt = txt.replace(
                "## Open questions / gaps",
                '"A completely fabricated long quote that never existed in the raw source" (source: [[sample-source]]).\n\n## Open questions / gaps',
            )
            p.write_text(txt, encoding="utf-8")
            _, t2 = self._run_in(root)
            self.assertEqual(len(t2["quote_mismatch"]), 1)
            self.assertEqual(len(t2["glossary_volatile_status"]), 1)
            self.assertEqual(len(t2["review_due"]), 1)

    def test_adjudication_validation_rejects_stale_page(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            _make_mini_wiki(root)
            _write(
                root,
                "wiki/_state/lint-adjudications.json",
                json.dumps({"accepted_orphans": [{"page": "concepts/ghost.md", "reason": "x", "date": "2026-05-01"}]}),
            )
            t1, _ = self._run_in(root)
            self.assertTrue(any(c == "adjudication-stale" for c, _, _ in t1))


if __name__ == "__main__":
    raise SystemExit(run_unittest(__name__))
