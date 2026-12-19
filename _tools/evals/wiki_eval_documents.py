#!/usr/bin/env python3
"""Observable document routing and ambiguity checks through the public query API."""

from __future__ import annotations

import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path

from eval_lib import run_unittest
from wiki_eval_lookup import _build_fixture, _extract_ranked_paths
import wiki_lookup


class DocumentTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        _build_fixture(self.root)
        self.registry = self.root / "wiki/_state/raw-artifacts.json"
        self.registry.parent.mkdir(exist_ok=True)
        self.source = "wiki/sources/annual-plan.md"
        self.title = "Annual Dental Benefits & Limits"
        (self.root / self.source).write_text(
            f"---\ntitle: {self.title}\ntype: source\n---\nDental benefits renewal.\n", encoding="utf-8"
        )
        (self.root / "wiki/sources/old-plan.md").write_text(
            "---\ntitle: Old Plan\nauthority_freshness: deprecated\n---\nDental benefits renewal.\n", encoding="utf-8"
        )
        self.files = ["raw/forms/annual-plan.md", "raw/forms/plan.pdf", "raw/forms/terms.pdf", "raw/forms/手続.pdf"]
        self.register()

    def register(self) -> None:
        records = [
            {"source_slug": slug, "captured_at": "2026-04-01", "files": [
                {"path": path, "size": 1, "sha256": "1" * 64} for path in paths
            ]} for slug, paths in [("annual-plan", self.files), ("old-plan", ["raw/history/terms.pdf"])]
        ]
        self.registry.write_text(json.dumps({"schema_version": 1, "artifacts": records}), encoding="utf-8")

    def test_direct_identifiers_and_scope(self) -> None:
        for q in [self.source, "annual-plan", self.title.lower(), "PLAN.pdf", "raw/forms/plan.pdf", "手続.pdf"]:
            with self.subTest(q=q):
                out = wiki_lookup.lookup_wiki_query(self.root, q)
                self.assertIn("Exact document", out)
                self.assertEqual(_extract_ranked_paths("query", out), [self.source])
                if q.endswith(".pdf"):
                    self.assertIn("[registered: raw/forms/", out)
                self.assertFalse(_extract_ranked_paths("query", wiki_lookup.lookup_wiki_query(self.root, q, "concepts")))
        for q in ["raw/forms/absent-plan.pdf", "wiki/sources/plan.md", "../plan.pdf", "annual-plan.pdf"]:
            out = wiki_lookup.lookup_wiki_query(self.root, q)
            self.assertIn("No exact document", out)
            self.assertFalse(_extract_ranked_paths("query", out))

    def test_duplicates_stay_distinct_when_paginated(self) -> None:
        for name, path in [("annual-plan.md", "raw/forms/annual-plan.md"), ("terms.pdf", "raw/history/terms.pdf")]:
            with self.subTest(name=name):
                first = wiki_lookup.lookup_wiki_query(self.root, name, limit=1)
                second = wiki_lookup.lookup_wiki_query(self.root, name, limit=1, offset=1)
                self.assertIn("Ambiguous", first)
                self.assertIn("Ambiguous", second)
                self.assertNotIn(path, first)
                self.assertIn(f"[registered: {path}]", second)
                if name == "terms.pdf":
                    self.assertIn("[historical]", second)
                exact = wiki_lookup.lookup_wiki_query(self.root, path)
                self.assertIn("Exact document", exact)
                self.assertIn(path, exact)

    def test_intents_and_cli(self) -> None:
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = wiki_lookup.main(["query", "--query", "Old Plan", "--intent", "document", "--repo-root", str(self.root)])
        self.assertEqual(rc, 0)
        self.assertIn("[historical]", buf.getvalue())
        results = wiki_lookup.lookup_wiki_query(self.root, "benefits renewal", intent="document")
        paths = _extract_ranked_paths("query", results)
        self.assertIn(self.source, paths)
        self.assertTrue(all(x.startswith("wiki/sources/") for x in paths))
        for intent in ["fact", "general"]:
            self.assertNotIn("Exact document", wiki_lookup.lookup_wiki_query(self.root, self.title, intent=intent))

    def test_from_source_to_originals(self) -> None:
        source = wiki_lookup.lookup_wiki_query(self.root, self.source, intent="document")
        self.assertIn("--intent originals", source)
        for reference in (self.source, "annual-plan"):
            pages = [wiki_lookup.lookup_wiki_query(self.root, reference, intent="originals", limit=1, offset=i)
                     for i in range(len(self.files))]
            for i, path in enumerate(self.files):
                self.assertIn(f"[registered: {path}]", pages[i])
                self.assertEqual(_extract_ranked_paths("query", pages[i]), [self.source])
        for name, folder in [(self.source, "concepts"), ("missing-plan", ""), ("../annual-plan.md", "")]:
            self.assertFalse(_extract_ranked_paths("query", wiki_lookup.lookup_wiki_query(
                self.root, name, folder, intent="originals"
            )))

    def test_registry_is_live_and_fails_closed(self) -> None:
        self.assertIn("raw/forms/plan.pdf", wiki_lookup.lookup_wiki_query(self.root, "plan.pdf"))
        self.files.remove("raw/forms/plan.pdf")
        self.register()
        self.assertIn("No exact document", wiki_lookup.lookup_wiki_query(self.root, "plan.pdf"))
        self.files.append("raw/../escape.pdf")
        self.register()
        with self.assertRaises(ValueError):
            wiki_lookup.lookup_wiki_query(self.root, "escape.pdf")
        self.registry.write_text("{", encoding="utf-8")
        with self.assertRaises(ValueError):
            wiki_lookup.lookup_wiki_query(self.root, "plan.pdf")
        target = self.registry.rename(self.root / "outside.json")
        self.registry.symlink_to(target)
        with self.assertRaises(ValueError):
            wiki_lookup.lookup_wiki_query(self.root, "plan.pdf")


if __name__ == "__main__":
    raise SystemExit(run_unittest(__name__))
