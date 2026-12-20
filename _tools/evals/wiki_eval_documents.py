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
from wiki_eval_document_live import main as run_live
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
        self.files = ["raw/forms/May Update.html", "raw/forms/annual-plan.md", "raw/forms/plan.pdf", "raw/forms/terms.pdf", "raw/forms/手続.pdf"]
        self.register()

    def register(self) -> None:
        records = [
            {"source_slug": slug, "captured_at": "2026-04-01", "files": [
                {"path": path, "size": 1, "sha256": "1" * 64} for path in paths
            ]} for slug, paths in [("annual-plan", self.files), ("old-plan", ["raw/history/terms.pdf"])]
        ]
        self.registry.write_text(json.dumps({"schema_version": 1, "artifacts": records}), encoding="utf-8")

    def test_direct_identifiers_and_scope(self) -> None:
        for q in [self.source, "annual-plan", self.title.lower(), "May Update.html", "PLAN.pdf", "raw/forms/plan.pdf", "手続.pdf"]:
            with self.subTest(q=q):
                out = wiki_lookup.lookup_wiki_query(self.root, q, intent="document")
                self.assertIn("Exact document", out)
                self.assertEqual(_extract_ranked_paths("query", out), [self.source])
                if q.endswith((".pdf", ".html")):
                    self.assertIn("[registered: raw/forms/", out)
                scoped = wiki_lookup.lookup_wiki_query(self.root, q, "concepts", intent="document")
                self.assertIn("No exact document", scoped)
                self.assertIn("--intent general", scoped)
                self.assertFalse(_extract_ranked_paths("query", scoped))
                if q != "手続.pdf":
                    for mode in (None, "auto", "general"):
                        ranked = (
                            wiki_lookup.lookup_wiki_query(self.root, q)
                            if mode is None
                            else wiki_lookup.lookup_wiki_query(self.root, q, intent=mode)
                        )
                        self.assertIn("Ranked via BM25+Porter FTS5", ranked)
                        self.assertNotIn("Exact document", ranked)
                        self.assertNotIn("No exact document", ranked)
        for q in [
            "raw/forms/absent-plan.pdf", "wiki/sources/plan.md", "../plan.pdf", "annual-plan.pdf",
            "annual-plan-typo", "Annual Dental Benefits", "benefits renewal",
        ]:
            with self.subTest(miss=q):
                out = wiki_lookup.lookup_wiki_query(self.root, q, intent="document")
                self.assertIn("No exact document", out)
                self.assertIn("--intent general", out)
                self.assertIn("all shelves", out)
                self.assertFalse(_extract_ranked_paths("query", out))

    def test_unicode_and_meta_collisions(self) -> None:
        for title in ("手続", "Overview"):
            path = self.root / self.source
            path.write_text(f"---\ntitle: {title}\n---\nInstructions.\n", encoding="utf-8")
            out = wiki_lookup.lookup_wiki_query(self.root, title, intent="document")
            expected = {self.source}
            if title == "Overview":
                expected.add("wiki/overview.md")
                self.assertIn("Ambiguous", out)
                scoped = wiki_lookup.lookup_wiki_query(self.root, title, "sources", intent="document")
                self.assertIn("Exact document", scoped)
                self.assertEqual(_extract_ranked_paths("query", scoped), [self.source])
            self.assertEqual(set(_extract_ranked_paths("query", out)), expected)
        (self.root / "wiki/concepts/overlap.md").write_text(
            "---\ntitle: annual-plan.md\ntype: concept\n---\nNaming.\n", encoding="utf-8"
        )
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(run_live(["--repo-root", str(self.root)]), 0)
        with self.assertRaises(ValueError):
            wiki_lookup.lookup_wiki_query(self.root, "   ", intent="document")

    def test_dotted_slash_filename_sentences_and_exact_titles_vs_topics(self) -> None:
        (self.root / "wiki/concepts/runtime.md").write_text(
            "---\ntitle: Runtime Guide\nauthority_freshness: current-state\n---\nRun Node.js v2.1 with the runner.\n",
            encoding="utf-8",
        )
        (self.root / "wiki/concepts/ci-cd-pipeline.md").write_text(
            "---\ntitle: CI/CD Pipeline\nauthority_freshness: current-state\n---\nAutomated CI/CD build checks.\n",
            encoding="utf-8",
        )
        (self.root / "wiki/concepts/benefits-profile.md").write_text(
            "---\ntitle: Employee Benefits\nauthority_freshness: current-state\n---\n"
            "## Dental Plan\n\nActive dental plan covers preventive care and renewal limits.\n",
            encoding="utf-8",
        )
        (self.root / "wiki/sources/dental-plan.md").write_text(
            "---\ntitle: Dental Plan\ntype: source\n---\nDental plan summary document.\n",
            encoding="utf-8",
        )
        (self.root / "wiki/sources/dental-plan-2025.md").write_text(
            "---\ntitle: Dental Plan\ntype: source\nauthority_freshness: deprecated\n---\nOld dental plan document.\n",
            encoding="utf-8",
        )
        (self.root / "wiki/sources/runner.md").write_text(
            "---\ntitle: Runner\ntype: source\n---\nOlder runner.\n", encoding="utf-8"
        )

        # Dotted and slash terms stay ranked across default, legacy auto, and general intents.
        for q, expected_top in [
            ("How do I run Node.js", "wiki/concepts/runtime.md"),
            ("Node.js v2.1", "wiki/concepts/runtime.md"),
            ("runner", "wiki/concepts/runtime.md"),
            ("CI/CD", "wiki/concepts/ci-cd-pipeline.md"),
            ("CI/CD Pipeline", "wiki/concepts/ci-cd-pipeline.md"),
            ("Dental Plan", "wiki/concepts/benefits-profile.md"),
        ]:
            for mode in (None, "auto", "general"):
                with self.subTest(q=q, mode=mode):
                    actual = (
                        wiki_lookup.lookup_wiki_query(self.root, q)
                        if mode is None
                        else wiki_lookup.lookup_wiki_query(self.root, q, intent=mode)
                    )
                    self.assertIn("Ranked via BM25+Porter FTS5", actual)
                    self.assertNotIn("Exact document", actual)
                    self.assertEqual(_extract_ranked_paths("query", actual)[0], expected_top)

        # Exact slash title works in explicit document intent; partial slash and dotted non-documents miss cleanly.
        slash_hit = wiki_lookup.lookup_wiki_query(self.root, "CI/CD Pipeline", intent="document")
        self.assertIn("Exact document", slash_hit)
        self.assertEqual(_extract_ranked_paths("query", slash_hit), ["wiki/concepts/ci-cd-pipeline.md"])
        for miss in ("CI/CD", "Node.js", "v2.1"):
            with self.subTest(doc_miss=miss):
                out = wiki_lookup.lookup_wiki_query(self.root, miss, intent="document")
                self.assertIn("No exact document", out)
                self.assertIn("--intent general", out)
                self.assertFalse(_extract_ranked_paths("query", out))

        # Exact title in explicit document intent returns only exact-title pages (not topic owners).
        exact_dental = wiki_lookup.lookup_wiki_query(self.root, "Dental Plan", intent="document")
        self.assertIn("Ambiguous", exact_dental)
        self.assertEqual(
            _extract_ranked_paths("query", exact_dental),
            ["wiki/sources/dental-plan.md", "wiki/sources/dental-plan-2025.md"],
        )
        self.assertIn("[historical]", exact_dental)

        # Filename sentences stay ranked under default/auto/general and miss cleanly under explicit document intent.
        for sentence in [
            "What does plan.pdf say about dental benefits renewal?",
            "Check annual-plan.md for dental benefits renewal",
            "Summarize May Update.html dental benefits renewal",
        ]:
            for mode in (None, "auto", "general"):
                with self.subTest(sentence=sentence, mode=mode):
                    ranked = (
                        wiki_lookup.lookup_wiki_query(self.root, sentence)
                        if mode is None
                        else wiki_lookup.lookup_wiki_query(self.root, sentence, intent=mode)
                    )
                    self.assertIn("Ranked via BM25+Porter FTS5", ranked)
                    self.assertIn(self.source, _extract_ranked_paths("query", ranked))
            with self.subTest(sentence_doc=sentence):
                doc_out = wiki_lookup.lookup_wiki_query(self.root, sentence, intent="document")
                self.assertIn("No exact document", doc_out)
                self.assertIn("--intent general", doc_out)
                self.assertFalse(_extract_ranked_paths("query", doc_out))

    def test_duplicates_stay_distinct_when_paginated(self) -> None:
        for name, path in [("annual-plan.md", "raw/forms/annual-plan.md"), ("terms.pdf", "raw/history/terms.pdf")]:
            with self.subTest(name=name):
                first = wiki_lookup.lookup_wiki_query(self.root, name, limit=1, intent="document")
                second = wiki_lookup.lookup_wiki_query(self.root, name, limit=1, offset=1, intent="document")
                self.assertIn("Ambiguous", first)
                self.assertIn("Ambiguous", second)
                self.assertNotIn(path, first)
                self.assertIn(f"[registered: {path}]", second)
                if name == "terms.pdf":
                    self.assertIn("[historical]", second)
                exact = wiki_lookup.lookup_wiki_query(self.root, path, intent="document")
                self.assertIn("Exact document", exact)
                self.assertIn(path, exact)

    def test_visible_history_markers(self) -> None:
        page = self.root / self.source
        def source_line(output: str) -> str:
            return next(line for line in output.splitlines() if line.startswith(f"{self.source}:"))

        for prefix in ("**Superseded**", "## Status\nSuperseded", "<!-- note -->\nSuperseded"):
            page.write_text(f"{prefix} by a newer plan.\nDental benefits renewal.\n", encoding="utf-8")
            with self.subTest(prefix=prefix):
                self.assertIn("[historical]", source_line(wiki_lookup.lookup_wiki_query(self.root, self.source, intent="document")))
                self.assertIn("[historical]", source_line(wiki_lookup.lookup_wiki_query(self.root, "Dental benefits renewal")))
        page.write_text("<!-- Superseded -->\nDental benefits renewal.\n", encoding="utf-8")
        self.assertNotIn("[historical]", source_line(wiki_lookup.lookup_wiki_query(self.root, self.source, intent="document")))
        self.assertNotIn("[historical]", source_line(wiki_lookup.lookup_wiki_query(self.root, "Dental benefits renewal")))

    def cli(self, *args: str) -> str:
        with contextlib.redirect_stdout(io.StringIO()) as buf:
            self.assertEqual(wiki_lookup.main([*args, "--repo-root", str(self.root)]), 0)
        return buf.getvalue()

    def test_cli_saves_refreshes_and_reuses_index(self) -> None:
        cache = self.root / "tmp/wiki-search.sqlite"
        for path, text, args, expected in [
            (self.source, "Deductible threshold.", ["query", "--query", "deductible"], self.source),
            ("wiki/glossary.md", "\n### Deductible\nYearly threshold.", ["glossary", "--query", "deductible"], "Yearly threshold"),
            (self.source, "See [[src-one]].", ["backlinks", "src-one"], "annual-plan"),
        ]:
            with self.subTest(args=args):
                previous = cache.read_bytes() if cache.exists() else None
                with (self.root / path).open("a", encoding="utf-8") as page:
                    page.write(text + "\n")
                first = self.cli(*args)
                self.assertIn(expected, first)
                self.assertTrue(cache.is_file())
                self.assertNotEqual(cache.read_bytes(), previous)
                saved = cache.stat()
                self.assertEqual(saved.st_mode & 0o777, 0o600)
                self.assertEqual(self.cli(*args), first)
                self.assertEqual(cache.stat().st_ino, saved.st_ino)
                self.assertEqual(cache.stat().st_mtime_ns, saved.st_mtime_ns)

    def test_cli_rejects_invalid_roots_without_writing_an_index(self) -> None:
        for case in ("missing", "non-wiki", "linked-wiki", "linked-maintenance"):
            with self.subTest(case=case):
                root = self.root / case
                cache = root / "tmp/wiki-search.sqlite"
                if case != "missing":
                    cache.parent.mkdir(parents=True)
                    cache.write_bytes(b"keep")
                if case == "linked-wiki":
                    (root / "wiki").symlink_to(self.root / "wiki")
                if case == "linked-maintenance":
                    (root / "wiki").mkdir()
                    (self.root / "domain.md").write_text("External record.", encoding="utf-8")
                    (root / "wiki/_maintenance").symlink_to(self.root)
                with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as error:
                    wiki_lookup.main(["query", "--query", "external", "--repo-root", str(root)])
                self.assertEqual(error.exception.code, 2)
                if case == "missing":
                    self.assertFalse(root.exists())
                else:
                    self.assertEqual(cache.read_bytes(), b"keep")

    def test_read_only_cli_with_missing_or_stale_cache(self) -> None:
        cache = self.root / "tmp/wiki-search.sqlite"
        for stale in (False, True):
            if stale:
                cache.parent.mkdir(exist_ok=True)
                cache.write_bytes(b"outdated")
            for args, expected in [
                (["query", "--query", "plan.pdf", "--intent", "document"], self.source),
                (["glossary", "--query", "agent harness"], "Agent Harness"),
                (["backlinks", "src-one"], "agent-harness"),
            ]:
                with self.subTest(stale=stale, args=args):
                    command = [*args, "--no-rebuild"] if stale else ["--no-rebuild", *args]
                    self.assertIn(expected, self.cli(*command))
                    self.assertEqual(cache.read_bytes() if cache.exists() else None, b"outdated" if stale else None)

    def test_intents_and_cli(self) -> None:
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = wiki_lookup.main(["query", "--query", "Old Plan", "--intent", "document", "--repo-root", str(self.root)])
        self.assertEqual(rc, 0)
        self.assertIn("[historical]", buf.getvalue())
        miss = wiki_lookup.lookup_wiki_query(self.root, "benefits renewal", intent="document")
        self.assertIn("No exact document", miss)
        self.assertIn("--intent general", miss)
        self.assertFalse(_extract_ranked_paths("query", miss))
        for mode in ("general", "auto"):
            ranked = wiki_lookup.lookup_wiki_query(self.root, self.title, intent=mode)
            self.assertIn("Ranked via BM25+Porter FTS5", ranked)
            self.assertNotIn("Exact document", ranked)
        with self.assertRaises(ValueError):
            wiki_lookup.lookup_wiki_query(self.root, self.title, intent="unknown")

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

    def test_registry_is_live_isolated_and_fails_closed(self) -> None:
        self.assertIn("raw/forms/plan.pdf", wiki_lookup.lookup_wiki_query(self.root, "plan.pdf", intent="document"))
        self.files.remove("raw/forms/plan.pdf")
        self.register()
        self.assertIn("No exact document", wiki_lookup.lookup_wiki_query(self.root, "plan.pdf", intent="document"))

        # Symlinked raw path fails closed under explicit document/originals intents.
        linked_dir = self.root / "raw/forms"
        outside_dir = self.root / "outside-raw"
        outside_dir.mkdir()
        linked_dir.parent.mkdir(exist_ok=True)
        linked_dir.symlink_to(outside_dir)
        with self.assertRaises(ValueError):
            wiki_lookup.lookup_wiki_query(self.root, "terms.pdf", intent="document")
        with self.assertRaises(ValueError):
            wiki_lookup.lookup_wiki_query(self.root, self.source, intent="originals")
        linked_dir.unlink()

        # Path escape fails closed on document/originals, never affects ordinary/auto/general queries.
        self.files.append("raw/../escape.pdf")
        self.register()
        with self.assertRaises(ValueError):
            wiki_lookup.lookup_wiki_query(self.root, "escape.pdf", intent="document")
        for mode in (None, "auto", "general"):
            out = (
                wiki_lookup.lookup_wiki_query(self.root, "dental benefits")
                if mode is None
                else wiki_lookup.lookup_wiki_query(self.root, "dental benefits", intent=mode)
            )
            self.assertIn(self.source, _extract_ranked_paths("query", out))

        # Malformed registry JSON fails closed on document/originals, isolated from ordinary/auto/general queries.
        self.registry.write_text("{", encoding="utf-8")
        with self.assertRaises(ValueError):
            wiki_lookup.lookup_wiki_query(self.root, "plan.pdf", intent="document")
        with self.assertRaises(ValueError):
            wiki_lookup.lookup_wiki_query(self.root, self.source, intent="originals")
        for q in ("dental benefits", "plan.pdf", self.source, "annual-plan", self.title):
            for mode in (None, "auto", "general"):
                with self.subTest(malformed_q=q, mode=mode):
                    out = (
                        wiki_lookup.lookup_wiki_query(self.root, q)
                        if mode is None
                        else wiki_lookup.lookup_wiki_query(self.root, q, intent=mode)
                    )
                    self.assertIn("Ranked via BM25+Porter FTS5", out)

        # Symlinked registry fails closed on document/originals, isolated from ordinary/auto/general queries.
        target = self.registry.rename(self.root / "outside.json")
        self.registry.symlink_to(target)
        with self.assertRaises(ValueError):
            wiki_lookup.lookup_wiki_query(self.root, "plan.pdf", intent="document")
        with self.assertRaises(ValueError):
            wiki_lookup.lookup_wiki_query(self.root, self.source, intent="originals")
        self.assertIn(self.source, _extract_ranked_paths("query", wiki_lookup.lookup_wiki_query(self.root, "dental benefits")))
        self.assertIn(self.source, _extract_ranked_paths("query", wiki_lookup.lookup_wiki_query(self.root, "dental benefits", intent="auto")))
        self.assertIn(self.source, _extract_ranked_paths("query", wiki_lookup.lookup_wiki_query(self.root, "dental benefits", intent="general")))


if __name__ == "__main__":
    raise SystemExit(run_unittest(__name__))
