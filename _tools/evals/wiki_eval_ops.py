#!/usr/bin/env python3
"""Behavior tests for wiki_ops.py (sync, log-append, rotate-log, review-due), wiki_lookup.py, and live skills."""

from __future__ import annotations

import contextlib
import io
import shutil
import tempfile
import unittest
from datetime import date
from pathlib import Path

from eval_lib import REPO_ROOT, run_unittest
import lint
import wiki_eval
import wiki_lookup
import wiki_ops


class OpsTests(unittest.TestCase):
    def test_log_append_validation(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td).resolve()
            maint = root / "wiki/_maintenance"
            maint.mkdir(parents=True)
            (maint / "log.md").write_text(
                "---\ntitle: Activity Log\ntype: log\ncreated: 2026-05-17\nupdated: 2026-12-01\n---\n\n# Wiki Log\n",
                encoding="utf-8",
            )
            entry = wiki_ops.append_log_entry(
                root,
                entry_type="capture",
                title="Test decision",
                fields=["Page updated: wiki/concepts/beta.md", "Verification: wiki_ops.py sync --lint"],
                entry_date="2026-12-12",
            )
            self.assertIn("## [2026-12-12] capture | Test decision", entry)
            log_text = (maint / "log.md").read_text("utf-8")
            self.assertIn("updated: 2026-12-12", log_text)
            self.assertIn("Page updated: wiki/concepts/beta.md", log_text)
            with self.assertRaises(wiki_ops.OpsError):
                wiki_ops.append_log_entry(root, entry_type="capture", title="Bad", fields=["## injected"], entry_date="2026-12-12")

    def test_sync_and_lookup_index_content_glossary_precision_and_resilience(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td).resolve()
            (root / "_meta").mkdir(parents=True)
            shutil.copy2(REPO_ROOT / "_meta/entity-catalog.json", root / "_meta/entity-catalog.json")
            (root / "wiki/sources").mkdir(parents=True)
            (root / "wiki/decisions").mkdir(parents=True)
            (root / "wiki/concepts").mkdir(parents=True)
            (root / "wiki/sources/z-article.md").write_text(
                "---\ntitle: Theater Waterfall\ntype: source\nsource_type: article\ncreated: 2026-05-01\nupdated: 2026-05-02\n"
                "sources: [web: x]\ntags: [t]\nconfidence: high\n---\nMentions turbine, proof, theater, and waterfall.\n",
                encoding="utf-8",
            )
            (root / "wiki/decisions/owner-choice.md").write_text(
                "---\ntitle: Owner Decision\ntype: decision\ncreated: 2026-05-01\nupdated: 2026-05-01\n"
                "sources: [experience: self]\ntags: [hardware]\nconfidence: high\nagent_use_cases:\n  - turbine maintenance\n---\n"
                "Selected the Mark-4 turbine and replaced the water heater.\n",
                encoding="utf-8",
            )
            (root / "wiki/concepts/turbine-guide.md").write_text(
                "---\ntitle: Mark-4 Turbine Guide\ntype: concept\ncreated: 2026-05-01\nupdated: 2026-05-01\n"
                "sources: [experience: self]\ntags: [roofing]\nconfidence: high\nagent_use_cases:\n  - x\n---\n"
                "Maintenance schedule and service intervals.\n\n## Referenced by\n\n**concepts/**  [[oil-change]]\n",
                encoding="utf-8",
            )
            (root / "wiki/concepts/broken-fm.md").write_text(
                '---\ntitle: "unclosed\n---\nStill searchable prose without crashing.\n',
                encoding="utf-8",
            )
            (root / "wiki/glossary.md").write_text(
                "# Glossary\n\n## Core Terms\n\n### Proof Point\nEvidence that backs a claim.\n\n### Roof Deck\nStructural roof surface.\n",
                encoding="utf-8",
            )
            rendered, _, added, _, _ = wiki_ops.build_index_markdown(root)
            self.assertEqual(
                set(added),
                {"concepts/broken-fm.md", "concepts/turbine-guide.md", "decisions/owner-choice.md", "sources/z-article.md"},
            )
            self.assertLess(rendered.index("concepts/broken-fm.md"), rendered.index("concepts/turbine-guide.md"))
            (root / "wiki/index.md").write_text(rendered, encoding="utf-8")

            out = wiki_lookup.lookup_wiki_query(root, "turbine")
            self.assertIn("wiki/concepts/turbine-guide.md", out)
            self.assertLess(out.index("wiki/decisions/owner-choice.md"), out.index("wiki/sources/z-article.md"))

            out_wh = wiki_lookup.lookup_wiki_query(root, "water heater")
            self.assertIn("wiki/decisions/owner-choice.md", out_wh)
            self.assertNotIn("z-article.md", out_wh)

            out_uc = wiki_lookup.lookup_wiki_query(root, "hardware")
            self.assertIn("wiki/decisions/owner-choice.md", out_uc)

            out_ref = wiki_lookup.lookup_wiki_query(root, "maintenance oil")
            self.assertIn("closest partial matches", out_ref)

            q_roof = wiki_lookup.lookup_wiki_query(root, "roof")
            self.assertIn("turbine-guide.md", q_roof)
            self.assertNotIn("z-article.md", q_roof)

            gl_roof = wiki_lookup.lookup_wiki_glossary(root, "roof")
            self.assertIn("Roof Deck", gl_roof)
            self.assertNotIn("Proof Point", gl_roof)

    def test_rotate_log_and_review_due(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td).resolve()
            (root / "wiki/decisions").mkdir(parents=True)
            (root / "wiki/_maintenance").mkdir(parents=True)
            entries = "\n".join(
                f"## [2026-05-{i:02d}] ingest | Entry {i}\nLine 1\nLine 2\nLine 3\n"
                for i in range(1, 25)
            )
            (root / "wiki/_maintenance/log.md").write_text(
                "---\ntitle: Log\ntype: log\ncreated: 2026-05-01\nupdated: 2026-05-01\n---\n\n# Log\n\n" + entries,
                encoding="utf-8",
            )
            plan = wiki_ops.build_rotation_plan(root, target_lines=45, rotation_date="2026-06-01")
            self.assertFalse(plan.no_op)
            wiki_ops.apply_rotation_plan(root, plan)
            assert plan.archive_path is not None
            self.assertTrue(plan.archive_path.is_file())
            self.assertIn("wiki/_archive/wiki-log/", plan.archive_path.as_posix())
            rotated_text = (root / "wiki/_maintenance/log.md").read_text("utf-8")
            self.assertLessEqual(len(rotated_text.splitlines()), 45)
            self.assertIn("updated: 2026-06-01", rotated_text)

            (root / "wiki/decisions/d1.md").write_text(
                "---\ntitle: D1\ntype: decision\nreview_by: 2026-05-01\n---\nBody.\n",
                encoding="utf-8",
            )
            due, bad = wiki_ops.collect_due_reviews(root / "wiki", date(2026, 6, 1))
            self.assertEqual(len(due), 1)
            self.assertEqual(bad, [])

            # CLI review-due accepts --repo-root consistently with all other tools
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc = wiki_ops.main(["review-due", "--repo-root", str(root), "--today", "2026-06-01"])
            self.assertEqual(rc, 0)
            self.assertIn("decisions/d1.md", buf.getvalue())

            # rotate-log rejects symlinked log.md
            outside = root / "outside.md"
            outside.write_text("# Log\n", encoding="utf-8")
            (root / "wiki/_maintenance/log.md").unlink()
            (root / "wiki/_maintenance/log.md").symlink_to(outside)
            with self.assertRaises(wiki_ops.OpsError):
                wiki_ops.build_rotation_plan(root, target_lines=40, rotation_date="2026-06-01")

    def test_release_checks_and_portable_scope(self) -> None:
        full = wiki_eval.suite_commands_for_profile("full")
        push = wiki_eval.suite_commands_for_profile("push")
        portable = wiki_eval.suite_commands_for_profile("portable")
        self.assertEqual(full.keys() - push.keys(), {"recovery", "document_live"})
        self.assertEqual(push.keys() - portable.keys(), {"tier1", "citations", "benchmark"})
        self.assertEqual(full.keys() - portable.keys(), {"tier1", "citations", "recovery", "benchmark", "document_live"})
        self.assertEqual(full["citations"][1:], ["_tools/wiki_evidence.py", "check"])
        self.assertEqual(full["recovery"][1:], ["_tools/backup.py", "check"])
        self.assertEqual(full["benchmark"][1:3], ["_tools/evals/wiki_eval_lookup.py", "--live-bench"])
        self.assertIn("--strict", full["benchmark"])
        self.assertEqual(wiki_eval.unregistered_suites(), [])
        hook = (REPO_ROOT / "_tools/hooks/pre-push").read_text(encoding="utf-8")
        self.assertIn("if ! _tools/wiki-run python3 _tools/wiki_eval.py --profile push; then", hook)
        ci = (REPO_ROOT / ".github/workflows/wiki-ci.yml").read_text(encoding="utf-8")
        self.assertIn("_tools/wiki-run python3 _tools/wiki_eval.py --profile portable", ci)
        with self.assertRaises(ValueError):
            wiki_eval.suite_commands_for_profile("bogus")
        with contextlib.redirect_stdout(io.StringIO()):
            for name in ("recovery", "document_live"):
                self.assertEqual(wiki_eval.main(["--profile", "push", "--suite", name]), 2)
            for name in ("tier1", "citations", "recovery", "benchmark", "document_live"):
                self.assertEqual(wiki_eval.main(["--profile", "portable", "--suite", name]), 2)

    def test_live_workflow_links_and_skill_wrappers_valid(self) -> None:
        self.assertEqual(lint._check_workflow_links(REPO_ROOT), [])


if __name__ == "__main__":
    raise SystemExit(run_unittest(__name__))
