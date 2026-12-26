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

    def query(self, text: str, folder: str = "", intent: str | None = None, *, limit: int = 12, offset: int = 0) -> str:
        if intent is None:
            return wiki_lookup.lookup_wiki_query(self.root, text, folder, limit=limit, offset=offset)
        return wiki_lookup.lookup_wiki_query(self.root, text, folder, limit=limit, offset=offset, intent=intent)

    def test_direct_identifiers_and_scope(self) -> None:
        for q in [self.source, "annual-plan", self.title.lower(), "May Update.html", "PLAN.pdf", "raw/forms/plan.pdf", "手続.pdf"]:
            with self.subTest(q=q):
                out = self.query(q, intent="document")
                self.assertIn("Exact document", out)
                self.assertEqual(_extract_ranked_paths("query", out), [self.source])
                if q.endswith((".pdf", ".html")):
                    self.assertIn("[registered: raw/forms/", out)
                scoped = self.query(q, "concepts", intent="document")
                self.assertIn("No exact document", scoped)
                self.assertIn("--intent general", scoped)
                self.assertFalse(_extract_ranked_paths("query", scoped))
        for q in ["raw/forms/absent-plan.pdf", "wiki/sources/plan.md", "../plan.pdf", "annual-plan.pdf", "annual-plan-typo", "Annual Dental Benefits", "benefits renewal"]:
            with self.subTest(miss=q):
                out = self.query(q, intent="document")
                self.assertIn("No exact document", out)
                self.assertIn("--intent general", out)
                self.assertIn("all shelves", out)
                self.assertFalse(_extract_ranked_paths("query", out))

    def test_unicode_and_meta_collisions(self) -> None:
        for title in ("手続", "Overview"):
            path = self.root / self.source
            path.write_text(f"---\ntitle: {title}\n---\nInstructions.\n", encoding="utf-8")
            out = self.query(title, intent="document")
            expected = {self.source}
            if title == "Overview":
                expected.add("wiki/overview.md")
                self.assertIn("Ambiguous", out)
                self.assertEqual(_extract_ranked_paths("query", self.query(title, "sources", intent="document")), [self.source])
            self.assertEqual(set(_extract_ranked_paths("query", out)), expected)
        (self.root / "wiki/concepts/overlap.md").write_text(
            "---\ntitle: annual-plan.md\ntype: concept\n---\nNaming.\n", encoding="utf-8"
        )
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(run_live(["--repo-root", str(self.root)]), 0)
        with self.assertRaises(ValueError):
            self.query("   ", intent="document")

    def test_ranked_vs_document_separation(self) -> None:
        runtime = "wiki/concepts/runtime.md"
        runner = "wiki/sources/runner.md"
        (self.root / runtime).write_text(
            "---\ntitle: CI/CD Runtime Guide\nauthority_freshness: current-state\n---\nRun Node.js with /command and the runner.\n",
            encoding="utf-8",
        )
        (self.root / runner).write_text("---\ntitle: Runner\ntype: source\n---\nOlder runner.\n", encoding="utf-8")
        cases = [
            ("Node.js", runtime, []),
            ("How do I run Node.js", runtime, []),
            ("/command", runtime, []),
            ("CI/CD", runtime, []),
            ("CI/CD Runtime Guide", runtime, [runtime]),
            ("runner", runtime, [runner]),
            ("Check dental benefits in plan.pdf", self.source, []),
            (self.title, self.source, [self.source]),
        ]
        for q, expected_top, doc_expected in cases:
            for mode in (None, "auto", "general"):
                with self.subTest(q=q, mode=mode):
                    ranked = self.query(q, intent=mode)
                    paths = _extract_ranked_paths("query", ranked)
                    self.assertIn("Ranked via BM25+Porter FTS5", ranked)
                    self.assertNotIn("Exact document", ranked)
                    self.assertEqual(paths[0], expected_top)
                    if q in (self.title, "runner"):
                        self.assertGreater(len(paths), 1)
            with self.subTest(q=q, mode="document"):
                doc_out = self.query(q, intent="document")
                self.assertEqual(_extract_ranked_paths("query", doc_out), doc_expected)
                self.assertIn("Exact document" if doc_expected else "No exact document", doc_out)
                if not doc_expected:
                    self.assertIn("--intent general", doc_out)

        # Path-looking input must never resolve an unrelated page whose YAML title equals that path.
        decoy = self.root / "wiki/concepts/path-decoy.md"
        for path_q, expected in [
            ("wiki/sources/plan.md", []), ("raw/forms/absent-plan.pdf", []), ("raw/forms/plan.pdf", [self.source]), ("../plan.pdf", []), ("/command", []),
        ]:
            decoy.write_text(f'---\ntitle: "{path_q}"\ntype: concept\n---\nDecoy.\n', encoding="utf-8")
            with self.subTest(path_decoy=path_q):
                out = self.query(path_q, intent="document")
                self.assertEqual(_extract_ranked_paths("query", out), expected)
                self.assertNotIn("wiki/concepts/path-decoy.md", out)
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(run_live(["--repo-root", str(self.root)]), 0)

    def test_duplicates_stay_distinct_when_paginated(self) -> None:
        for name, path in [("annual-plan.md", "raw/forms/annual-plan.md"), ("terms.pdf", "raw/history/terms.pdf")]:
            with self.subTest(name=name):
                first = self.query(name, limit=1, intent="document")
                second = self.query(name, limit=1, offset=1, intent="document")
                self.assertIn("Ambiguous", first)
                self.assertIn("Ambiguous", second)
                self.assertNotIn(path, first)
                self.assertIn(f"[registered: {path}]", second)
                if name == "terms.pdf":
                    self.assertIn("[historical]", second)
                exact = self.query(path, intent="document")
                self.assertIn("Exact document", exact)
                self.assertIn(path, exact)

    def test_visible_history_markers(self) -> None:
        page = self.root / self.source
        def source_line(output: str) -> str:
            return next(line for line in output.splitlines() if line.startswith(f"{self.source}:"))

        for prefix in ("**Superseded**", "## Status\nSuperseded", "<!-- note -->\nSuperseded"):
            page.write_text(f"{prefix} by a newer plan.\nDental benefits renewal.\n", encoding="utf-8")
            with self.subTest(prefix=prefix):
                self.assertIn("[historical]", source_line(self.query(self.source, intent="document")))
                self.assertIn("[historical]", source_line(self.query("Dental benefits renewal")))
        page.write_text("<!-- Superseded -->\nDental benefits renewal.\n", encoding="utf-8")
        self.assertNotIn("[historical]", source_line(self.query(self.source, intent="document")))
        self.assertNotIn("[historical]", source_line(self.query("Dental benefits renewal")))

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
        self.assertIn("[historical]", self.cli("query", "--query", "Old Plan", "--intent", "document"))
        with self.assertRaises(ValueError):
            self.query(self.title, intent="unknown")

    def test_from_source_to_originals(self) -> None:
        self.assertIn("--intent originals", self.query(self.source, intent="document"))
        for reference in (self.source, "annual-plan"):
            pages = [self.query(reference, intent="originals", limit=1, offset=i) for i in range(len(self.files))]
            for i, path in enumerate(self.files):
                self.assertIn(f"[registered: {path}]", pages[i])
                self.assertEqual(_extract_ranked_paths("query", pages[i]), [self.source])
        for name, folder in [(self.source, "concepts"), ("missing-plan", ""), ("../annual-plan.md", "")]:
            self.assertFalse(_extract_ranked_paths("query", self.query(name, folder, intent="originals")))

    def test_registry_is_live_isolated_and_fails_closed(self) -> None:
        self.assertIn("raw/forms/plan.pdf", self.query("plan.pdf", intent="document"))
        self.files.remove("raw/forms/plan.pdf")
        self.register()
        self.assertIn("No exact document", self.query("plan.pdf", intent="document"))

        # Symlinked raw directory, path escape, malformed JSON, and symlinked registry fail closed
        # on explicit document/originals intents while default/auto/general stay isolated and ranked.
        linked_dir = self.root / "raw/forms"
        (self.root / "outside-raw").mkdir()
        linked_dir.parent.mkdir(exist_ok=True)
        linked_dir.symlink_to(self.root / "outside-raw")
        with self.assertRaises(ValueError):
            self.query("terms.pdf", intent="document")
        with self.assertRaises(ValueError):
            self.query(self.source, intent="originals")
        linked_dir.unlink()

        self.files.append("raw/../escape.pdf")
        self.register()
        with self.assertRaises(ValueError):
            self.query("escape.pdf", intent="document")

        self.registry.write_text("{", encoding="utf-8")
        for bad_state in ("malformed", "symlink"):
            if bad_state == "symlink":
                target = self.registry.rename(self.root / "outside.json")
                self.registry.symlink_to(target)
            with self.subTest(bad_state=bad_state):
                with self.assertRaises(ValueError):
                    self.query("plan.pdf", intent="document")
                with self.assertRaises(ValueError):
                    self.query(self.source, intent="originals")
                for q in ("dental benefits", "plan.pdf", self.source, self.title):
                    for mode in (None, "auto", "general"):
                        out = self.query(q, intent=mode)
                        self.assertIn("Ranked via BM25+Porter FTS5", out)
                        if q in ("dental benefits", self.title):
                            self.assertIn(self.source, _extract_ranked_paths("query", out))

    def test_exact_document_lookup_resolves_non_fts_meta_files(self) -> None:
        (self.root / "wiki/_maintenance").mkdir(exist_ok=True)
        (self.root / "wiki/_maintenance/domain.md").write_text("---\nstatus: configured\n---\n# Domain Config\n", encoding="utf-8")
        (self.root / "wiki/_maintenance/log.md").write_text("# Activity Log\n\n## [2026-05-01] ingest | Seed\n", encoding="utf-8")
        (self.root / "wiki/_maintenance/status.md").write_text("# Wiki Status\n\nAll pass.\n", encoding="utf-8")
        for query, expected_rel in (
            ("wiki/glossary.md", "wiki/glossary.md"),
            ("glossary", "wiki/glossary.md"),
            ("wiki/index.md", "wiki/index.md"),
            ("wiki/_maintenance/log.md", "wiki/_maintenance/log.md"),
            ("wiki/_maintenance/status.md", "wiki/_maintenance/status.md"),
            ("Domain Config", "wiki/_maintenance/domain.md"),
        ):
            with self.subTest(query=query):
                out = self.query(query, intent="document")
                self.assertIn("Exact document", out)
                self.assertIn(f"{expected_rel}:", out)
        ranked = self.query("Activity Log", intent="general")
        self.assertNotIn("wiki/_maintenance/log.md:", ranked)


if __name__ == "__main__":
    raise SystemExit(run_unittest(__name__))
