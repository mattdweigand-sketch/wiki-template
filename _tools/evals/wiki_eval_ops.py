#!/usr/bin/env python3
"""Behavior tests for rebuild_referenced_by, rebuild_index, wiki_lookup, rotate_log, review_due, wrappers."""

from __future__ import annotations

import shutil
import tempfile
import unittest
from datetime import date
from pathlib import Path

from eval_lib import REPO_ROOT, run_unittest
import rebuild_index
import rebuild_referenced_by
import render_wiki_wrappers
import review_due
import rotate_log
import wiki_lookup


class OpsTests(unittest.TestCase):
    def test_rebuild_referenced_by_no_phantom_edges(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp_wiki = Path(td) / "wiki"
            shutil.copytree(REPO_ROOT / "_tools/evals/fixtures/wiki-rebuild/wiki", tmp_wiki)
            changed, counts = rebuild_referenced_by.rebuild_all(tmp_wiki)
            for page, text in changed.items():
                page.write_text(text, encoding="utf-8")
            changed2, _ = rebuild_referenced_by.rebuild_all(tmp_wiki)
            self.assertEqual(changed2, {})
            self.assertGreaterEqual(len(counts), 4)

    def test_rebuild_index_and_ranked_lookup(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td).resolve()
            (root / "_meta").mkdir(parents=True)
            shutil.copy2(REPO_ROOT / "_meta/entity-catalog.json", root / "_meta/entity-catalog.json")
            (root / "wiki/sources").mkdir(parents=True)
            (root / "wiki/decisions").mkdir(parents=True)
            (root / "wiki/concepts").mkdir(parents=True)
            (root / "wiki/sources/z-article.md").write_text(
                "---\ntitle: Vehicle Article\ntype: source\nsource_type: article\ncreated: 2026-05-01\nupdated: 2026-05-02\n"
                "sources: [web: x]\ntags: [t]\nconfidence: high\n---\nMentions highlander briefly.\n",
                encoding="utf-8",
            )
            (root / "wiki/decisions/owner-choice.md").write_text(
                "---\ntitle: Owner Decision\ntype: decision\ncreated: 2026-05-01\nupdated: 2026-05-01\n"
                "sources: [experience: self]\ntags: [t]\nconfidence: high\nagent_use_cases:\n  - x\n---\n"
                "Selected the 2018 highlander vehicle.\n",
                encoding="utf-8",
            )
            (root / "wiki/concepts/highlander-guide.md").write_text(
                "---\ntitle: 2018 Toyota Highlander Guide\ntype: concept\ncreated: 2026-05-01\nupdated: 2026-05-01\n"
                "sources: [experience: self]\ntags: [t]\nconfidence: high\nagent_use_cases:\n  - x\n---\n"
                "Maintenance schedule and service intervals.\n\n## Referenced by\n\n**concepts/**  [[oil-change]]\n",
                encoding="utf-8",
            )
            rendered, _, added, _, _ = rebuild_index.build_index_markdown(root)
            self.assertEqual(
                set(added),
                {"concepts/highlander-guide.md", "decisions/owner-choice.md", "sources/z-article.md"},
            )
            (root / "wiki/index.md").write_text(rendered, encoding="utf-8")

            out = wiki_lookup.lookup_wiki_content(root, "highlander")
            self.assertIn("wiki/concepts/highlander-guide.md", out)
            self.assertLess(out.index("wiki/decisions/owner-choice.md"), out.index("wiki/sources/z-article.md"))
            out2 = wiki_lookup.lookup_wiki_content(root, "maintenance oil")
            self.assertIn("closest partial matches", out2)

    def test_rotate_log_and_review_due(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td).resolve()
            (root / "wiki/decisions").mkdir(parents=True)
            entries = "\n".join(
                f"## [2026-05-{i:02d}] ingest | Entry {i}\nLine 1\nLine 2\nLine 3\n"
                for i in range(1, 25)
            )
            (root / "wiki/log.md").write_text("# Log\n\n" + entries, encoding="utf-8")
            plan = rotate_log.build_plan(root, target_lines=40, rotation_date="2026-06-01")
            self.assertFalse(plan.no_op)
            rotate_log.apply_plan(root, plan)
            assert plan.archive_path is not None
            self.assertTrue(plan.archive_path.is_file())
            self.assertIn("wiki/_archive/wiki-log/", plan.archive_path.as_posix())
            self.assertLessEqual(len((root / "wiki/log.md").read_text("utf-8").splitlines()), 40)

            (root / "wiki/decisions/d1.md").write_text(
                "---\ntitle: D1\ntype: decision\nreview_by: 2026-05-01\n---\nBody.\n",
                encoding="utf-8",
            )
            due, bad = review_due.collect_due_reviews(root / "wiki", date(2026, 6, 1))
            self.assertEqual(len(due), 1)
            self.assertEqual(bad, [])

    def test_live_wrappers_current(self) -> None:
        self.assertEqual(render_wiki_wrappers.sync_wrappers(REPO_ROOT, check=True), [])


if __name__ == "__main__":
    raise SystemExit(run_unittest(__name__))
