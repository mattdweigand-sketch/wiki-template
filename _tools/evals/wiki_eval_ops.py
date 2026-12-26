#!/usr/bin/env python3
"""Behavior tests for wiki_ops.py (sync, log-append, rotate-log, review-due), wiki_lookup.py, and live skills."""

from __future__ import annotations

import contextlib
import io
import json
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

    def test_shelf_indexes_deliverables_index_and_status_snapshot(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td).resolve()
            (root / "_meta").mkdir(parents=True)
            for reg in ("entity-catalog.json", "schema-vocabularies.json"):
                shutil.copy2(REPO_ROOT / "_meta" / reg, root / "_meta" / reg)
            (root / "_meta/raw-buckets.json").write_text('{"buckets": {"notes": "n"}}', encoding="utf-8")
            (root / "raw/notes").mkdir(parents=True)
            (root / "raw/notes/.gitkeep").write_text("", encoding="utf-8")
            (root / "deliverables").mkdir(parents=True)
            (root / "deliverables/brief.md").write_text("# Sample Brief\nBody.\n", encoding="utf-8")
            (root / "wiki/_state").mkdir(parents=True)
            (root / "wiki/_state/raw-artifacts.json").write_text('{"schema_version": 1, "artifacts": []}\n', encoding="utf-8")
            (root / "wiki/_maintenance").mkdir(parents=True)
            (root / "wiki/_maintenance/domain.md").write_text("---\nstatus: configured\n---\n# Domain\n", encoding="utf-8")
            (root / "wiki/_maintenance/contradictions.md").write_text(
                "# Contradictions\n\n## Open\n\n### [Status: open] Example clash\nDetails.\n", encoding="utf-8"
            )
            (root / "wiki/_maintenance/sourcing-queue.md").write_text(
                "# Sourcing Queue\n\n## High Priority\n\n### [High] Short priority gap\nDetails.\n\n"
                "## Medium Priority\n\n### [Priority: medium] Prefixed priority gap\nDetails.\n\n"
                "## Resolved\n\n### [Low] Resolved gap excluded\nDone.\n",
                encoding="utf-8",
            )
            (root / "wiki/overview.md").write_text("# Overview\n\n## Core\n\n- [Alpha](concepts/alpha.md)\n", encoding="utf-8")
            (root / "wiki/concepts").mkdir(parents=True)
            (root / "wiki/concepts/alpha.md").write_text(
                "---\ntitle: Alpha\ntype: concept\ncreated: 2026-05-01\nupdated: 2026-05-02\n"
                "sources: [experience: self]\ntags: [t]\nconfidence: high\nagent_use_cases:\n  - test\n---\n\n"
                "# Alpha\n\nAlpha summary sentence.\n\n## Open questions / gaps\n\n- None.\n",
                encoding="utf-8",
            )
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(wiki_ops.main(["sync", "--repo-root", str(root), "--lint"]), 0)
                self.assertEqual(wiki_ops.main(["sync", "--repo-root", str(root), "--check"]), 0)
            shelf = (root / "wiki/concepts/_index.md").read_text("utf-8")
            self.assertIn("# Concepts", shelf)
            self.assertIn("[Alpha](alpha.md)", shelf)
            deliv = (root / "deliverables/_index.md").read_text("utf-8")
            self.assertIn("Sample Brief", deliv)
            status = (root / "wiki/_maintenance/status.md").read_text("utf-8")
            self.assertIn("**PASS**", status)
            self.assertIn("Example clash", status)
            self.assertIn("| Open sourcing gaps | 2 | High: 1, Medium: 1, Low: 0", status)
            # Drift in shelf index fails sync --check
            (root / "wiki/concepts/_index.md").write_text("# Stale\n", encoding="utf-8")
            with contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(wiki_ops.main(["sync", "--repo-root", str(root), "--check"]), 1)

            # S4: --set-summary with brackets and ellipsis round-trips through sync --check
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(
                    wiki_ops.main(["sync", "--repo-root", str(root), "--set-summary", "concepts/alpha.md", "Covers [A] and [B]..."]),
                    0,
                )
                self.assertEqual(wiki_ops.main(["sync", "--repo-root", str(root), "--check"]), 0)

            # S5: deliverables filenames with spaces/parens/brackets are URL-encoded and label-escaped
            (root / "deliverables/Q1 Deck (v2) [draft].pdf").write_bytes(b"%PDF-1.4\n")
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(wiki_ops.main(["sync", "--repo-root", str(root)]), 0)
            deliv2 = (root / "deliverables/_index.md").read_text("utf-8")
            self.assertIn("[Q1 Deck (v2) (draft).pdf](Q1%20Deck%20%28v2%29%20%5Bdraft%5D.pdf)", deliv2)

            # S2: Tier-1 failure with [[bad-slug]] written to status.md does not poison next sync --lint after fix,
            # and deleting a page previously referenced in status.md Tier-2 recovers cleanly
            alpha = root / "wiki/concepts/alpha.md"
            orig_alpha = alpha.read_text("utf-8")
            alpha.write_text(orig_alpha.replace("Alpha summary sentence.", "See [[bad-slug]]."), encoding="utf-8")
            with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(wiki_ops.main(["sync", "--repo-root", str(root), "--lint"]), 1)
            self.assertIn("`[[bad-slug]]`", (root / "wiki/_maintenance/status.md").read_text("utf-8").replace("use relative Markdown link instead of ", ""))
            alpha.write_text(orig_alpha, encoding="utf-8")
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(wiki_ops.main(["sync", "--repo-root", str(root), "--lint"]), 0)
            self.assertIn("**PASS**", (root / "wiki/_maintenance/status.md").read_text("utf-8"))

            # S2 Trace 2: stale Tier-2 page link in old status.md recovers when that page is deleted
            (root / "wiki/concepts/beta.md").write_text(
                "---\ntitle: Beta\ntype: concept\ncreated: 2026-05-01\nupdated: 2026-05-02\n"
                "sources: [experience: self]\ntags: [t]\nconfidence: high\nagent_use_cases:\n  - test\n---\n\n"
                "# Beta\n\nOrphan beta page.\n\n## Open questions / gaps\n\n- None.\n",
                encoding="utf-8",
            )
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(wiki_ops.main(["sync", "--repo-root", str(root), "--lint"]), 0)
            self.assertIn("../concepts/beta.md", (root / "wiki/_maintenance/status.md").read_text("utf-8"))
            (root / "wiki/concepts/beta.md").unlink()
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(wiki_ops.main(["sync", "--repo-root", str(root), "--lint"]), 0)
            self.assertNotIn("beta.md", (root / "wiki/_maintenance/status.md").read_text("utf-8"))

            # S9: stale dangling [[slug]] inside a pre-existing status.md clears in one sync --lint pass
            (root / "wiki/_maintenance/status.md").write_text(
                "---\ntitle: Wiki Status\ntype: status\n---\n\n# Wiki Status\n\nStale [[ghost-slug]].\n",
                encoding="utf-8",
            )
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(wiki_ops.main(["sync", "--repo-root", str(root), "--lint"]), 0)
            self.assertIn("**PASS**", (root / "wiki/_maintenance/status.md").read_text("utf-8"))

            # S3: symlinked shelf _index.md is rejected by sync
            outside = root / "outside.md"
            outside.write_text("# Outside\n", encoding="utf-8")
            sidx = root / "wiki/concepts/_index.md"
            sidx.unlink()
            sidx.symlink_to(outside)
            with contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(wiki_ops.main(["sync", "--repo-root", str(root)]), 1)

    def test_wiki_eval_runner_exits_nonzero_on_suite_failure(self) -> None:
        import sys
        from unittest import mock

        failing_suites = dict(wiki_eval.SUITES)
        failing_suites["ops"] = [sys.executable, "-c", "import sys; print('intentional failure'); sys.exit(1)"]
        buf = io.StringIO()
        with mock.patch.dict(wiki_eval.SUITES, failing_suites, clear=True), contextlib.redirect_stdout(buf):
            rc = wiki_eval.main(["--profile", "portable", "--suite", "ops"])
        self.assertEqual(rc, 1)
        self.assertIn("Wiki eval failed:", buf.getvalue())
        self.assertIn("ops exited 1", buf.getvalue())

    def test_rotate_log_conserves_all_entries(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td).resolve()
            (root / "wiki/_maintenance").mkdir(parents=True)
            original_headers = [f"## [2026-05-{i:02d}] ingest | Entry {i}" for i in range(1, 25)]
            body = "\n".join(f"{h}\nLine 1\nLine 2\nLine 3\n" for h in original_headers)
            (root / "wiki/_maintenance/log.md").write_text(
                "---\ntitle: Log\ntype: log\ncreated: 2026-05-01\nupdated: 2026-05-01\n---\n\n# Log\n\n" + body,
                encoding="utf-8",
            )
            plan = wiki_ops.build_rotation_plan(root, target_lines=45, rotation_date="2026-06-01")
            self.assertFalse(plan.no_op)
            wiki_ops.apply_rotation_plan(root, plan)
            assert plan.archive_path is not None
            archived = [ln for ln in plan.archive_path.read_text("utf-8").splitlines() if ln.startswith("## [")]
            kept = [ln for ln in (root / "wiki/_maintenance/log.md").read_text("utf-8").splitlines() if ln.startswith("## [")]
            self.assertTrue(archived)
            self.assertTrue(kept)
            self.assertEqual(archived + kept, [*original_headers, "## [2026-06-01] maintenance | Log rotation"])

    def test_sync_refreshes_summary_on_updated_bump_and_prints_stale_owner_links(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td).resolve()
            (root / "_meta").mkdir(parents=True)
            for reg in ("entity-catalog.json", "schema-vocabularies.json"):
                shutil.copy2(REPO_ROOT / "_meta" / reg, root / "_meta" / reg)
            (root / "_meta/raw-buckets.json").write_text('{"buckets": {"notes": "n"}}', encoding="utf-8")
            (root / "raw/notes").mkdir(parents=True)
            (root / "raw/notes/.gitkeep").write_text("", encoding="utf-8")
            (root / "wiki/_state").mkdir(parents=True)
            (root / "wiki/_state/raw-artifacts.json").write_text('{"schema_version": 1, "artifacts": []}\n', encoding="utf-8")
            (root / "wiki/_maintenance").mkdir(parents=True)
            (root / "wiki/_maintenance/domain.md").write_text("---\nstatus: configured\n---\n# Domain\n", encoding="utf-8")
            (root / "wiki/overview.md").write_text(
                "---\ntitle: Overview\ntype: overview\nupdated: 2026-05-01\n---\n\n# Overview\n\n"
                "- [Owner Role](decisions/owner-role.md)\n- [Dependent Plan](analyses/dependent-plan.md)\n",
                encoding="utf-8",
            )
            (root / "wiki/decisions").mkdir(parents=True)
            (root / "wiki/analyses").mkdir(parents=True)
            owner = root / "wiki/decisions/owner-role.md"
            owner.write_text(
                "---\ntitle: Owner Role\ntype: decision\ncreated: 2026-05-01\nupdated: 2026-05-01\n"
                "sources: [experience: self]\ntags: [t]\nconfidence: high\n"
                "authority_kind: owner-page\nauthority_ref: wiki/decisions/owner-role.md\nauthority_freshness: current-state\n"
                "agent_use_cases:\n  - role\n---\n\n# Owner Role\n\nOriginal role summary.\n\n## Open questions / gaps\n\n- None.\n",
                encoding="utf-8",
            )
            dep = root / "wiki/analyses/dependent-plan.md"
            dep.write_text(
                "---\ntitle: Dependent Plan\ntype: analysis\ncreated: 2026-05-01\nupdated: 2026-05-01\n"
                "sources: [experience: self]\ntags: [t]\nconfidence: high\n"
                "summary: Pinned custom summary.\n"
                "agent_use_cases:\n  - plan\n---\n\n# Dependent Plan\n\nPlan referencing [Owner Role](../decisions/owner-role.md).\n\n"
                "## Open questions / gaps\n\n- None.\n",
                encoding="utf-8",
            )
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(wiki_ops.main(["sync", "--repo-root", str(root), "--lint"]), 0)
            self.assertIn("Original role summary.", (root / "wiki/index.md").read_text("utf-8"))
            self.assertIn("Pinned custom summary.", (root / "wiki/index.md").read_text("utf-8"))

            # Updating owner body and bumping updated: refreshes index & shelf summary and flags stale dependents
            owner.write_text(
                owner.read_text("utf-8")
                .replace("updated: 2026-05-01", "updated: 2026-06-01")
                .replace("Original role summary.", "Updated role summary after change."),
                encoding="utf-8",
            )
            dep.write_text(
                dep.read_text("utf-8").replace("Plan referencing", "Edited body referencing"),
                encoding="utf-8",
            )
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                self.assertEqual(wiki_ops.main(["sync", "--repo-root", str(root), "--lint"]), 0)
            idx_text = (root / "wiki/index.md").read_text("utf-8")
            shelf_text = (root / "wiki/decisions/_index.md").read_text("utf-8")
            self.assertIn("Updated role summary after change.", idx_text)
            self.assertNotIn("Original role summary.", idx_text)
            self.assertIn("Updated role summary after change.", shelf_text)
            self.assertIn("Pinned custom summary.", idx_text)
            self.assertIn("Stale owner links (2):", buf.getvalue())
            self.assertIn("analyses/dependent-plan.md", buf.getvalue())
            self.assertIn("overview.md", buf.getvalue())
            self.assertIn("### `stale_owner_links` (2)", (root / "wiki/_maintenance/status.md").read_text("utf-8"))

            # Empty summary cell in wiki/index.md with same updated date falls back to auto-summary
            (root / "wiki/index.md").write_text(
                idx_text.replace("Updated role summary after change.", ""),
                encoding="utf-8",
            )
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(wiki_ops.main(["sync", "--repo-root", str(root)]), 0)
            self.assertIn("Updated role summary after change.", (root / "wiki/index.md").read_text("utf-8"))

    def test_summary_links_byte_rotation_invalid_review_by_deliverables_dirs_and_ci_sync(self) -> None:
        ci = (REPO_ROOT / ".github/workflows/wiki-ci.yml").read_text(encoding="utf-8")
        self.assertIn("_tools/wiki-run python3 _tools/wiki_ops.py sync --check", ci)

        with tempfile.TemporaryDirectory() as td:
            root = Path(td).resolve()
            (root / "_meta").mkdir(parents=True)
            for reg in ("entity-catalog.json", "schema-vocabularies.json"):
                shutil.copy2(REPO_ROOT / "_meta" / reg, root / "_meta" / reg)
            (root / "_meta/raw-buckets.json").write_text('{"buckets": {"notes": "n"}}', encoding="utf-8")
            (root / "raw/notes").mkdir(parents=True)
            (root / "raw/notes/.gitkeep").write_text("", encoding="utf-8")
            (root / "deliverables/project-bundle").mkdir(parents=True)
            (root / "deliverables/project-bundle/README.md").write_text("# Project Bundle\nDetails.\n", encoding="utf-8")
            (root / "deliverables/no-h1-bundle").mkdir(parents=True)
            (root / "deliverables/no-h1-bundle/README.md").write_text("Plain notes without a heading.\n", encoding="utf-8")
            (root / "deliverables/no-h1-bundle/.hidden").mkdir(parents=True)
            (root / "deliverables/no-h1-bundle/.hidden/ignored.txt").write_text("ignored\n", encoding="utf-8")
            (root / "wiki/_state").mkdir(parents=True)
            (root / "wiki/_state/raw-artifacts.json").write_text('{"schema_version": 1, "artifacts": []}\n', encoding="utf-8")
            (root / "wiki/_maintenance").mkdir(parents=True)
            (root / "wiki/_maintenance/domain.md").write_text("---\nstatus: configured\n---\n# Domain\n", encoding="utf-8")
            (root / "wiki/overview.md").write_text("# Overview\n\n- [Alpha](concepts/alpha.md)\n", encoding="utf-8")
            (root / "wiki/concepts").mkdir(parents=True)
            (root / "wiki/concepts/alpha.md").write_text(
                "---\ntitle: Alpha\ntype: concept\ncreated: 2026-05-01\nupdated: 2026-05-01\n"
                "sources: [experience: self]\ntags: [t]\nconfidence: high\nagent_use_cases:\n  - x\n---\n\n"
                "# Alpha\n\nBody.\n\n## Open questions / gaps\n\n- None.\n",
                encoding="utf-8",
            )
            (root / "wiki/concepts/beta.md").write_text(
                '---\ntitle: Beta\ntype: concept\ncreated: 2026-05-01\nupdated: 2026-05-01\n'
                'summary: "Extends [Alpha [v2] guide](concepts/alpha.md)."\n'
                "sources: [experience: self]\ntags: [t]\nconfidence: high\nagent_use_cases:\n  - x\n---\n\n"
                "# Beta\n\nBody.\n\n## Open questions / gaps\n\n- None.\n",
                encoding="utf-8",
            )
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(wiki_ops.main(["sync", "--repo-root", str(root), "--lint"]), 0)
            self.assertIn("Extends Alpha [v2] guide.", (root / "wiki/concepts/_index.md").read_text("utf-8"))
            deliv_idx = (root / "deliverables/_index.md").read_text("utf-8")
            self.assertIn("[project-bundle/](project-bundle/)", deliv_idx)
            self.assertIn("Project Bundle", deliv_idx)
            self.assertIn("[no-h1-bundle/](no-h1-bundle/) | `dir`", deliv_idx)
            self.assertIn("Folder (1 file)", deliv_idx)

            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(
                    wiki_ops.main([
                        "sync", "--repo-root", str(root), "--lint",
                        "--set-summary", "concepts/alpha.md", "See [Beta](concepts/beta.md).",
                    ]),
                    0,
                )
            self.assertIn("See Beta.", (root / "wiki/concepts/_index.md").read_text("utf-8"))
            idx_path = root / "wiki/index.md"
            idx_path.write_text(idx_path.read_text("utf-8").replace("See Beta.", "See [Legacy Beta](concepts/beta.md)."), encoding="utf-8")
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(wiki_ops.main(["sync", "--repo-root", str(root), "--lint"]), 0)
            self.assertIn("See Legacy Beta.", idx_path.read_text("utf-8"))
            self.assertIn("See Legacy Beta.", (root / "wiki/concepts/_index.md").read_text("utf-8"))

            (root / "wiki/sources").mkdir(parents=True)
            (root / "wiki/sources/s-one.md").write_text(
                "---\ntitle: S One\ntype: source\nsource_type: notes\ncreated: 2026-05-01\nupdated: 2026-05-01\n"
                "sources: [raw/notes/missing.md]\ntags: [t]\nconfidence: high\n---\n\n# S One\n\nSummary.\n",
                encoding="utf-8",
            )
            (root / "wiki/_state/raw-artifacts.json").write_text(
                json.dumps({
                    "schema_version": 1,
                    "artifacts": [{
                        "captured_at": "2026-05-01",
                        "source_slug": "s-one",
                        "files": [{"path": "raw/notes/missing.md", "size": 5, "sha256": "a" * 64}],
                    }],
                }),
                encoding="utf-8",
            )
            (root / "raw/notes/.gitkeep").unlink()
            (root / "raw/notes").rmdir()
            err_raw = io.StringIO()
            with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(err_raw):
                rc_raw = wiki_ops.main(["sync", "--repo-root", str(root), "--lint"])
            self.assertEqual(rc_raw, 1)
            self.assertIn("[raw-missing]", err_raw.getvalue())
            self.assertNotIn("[source-ref]", err_raw.getvalue())
            self.assertIn("raw-missing", (root / "wiki/_maintenance/status.md").read_text("utf-8"))

            chunk = "x" * 2000
            dates = [f"2026-05-{d:02d}" for d in range(1, 32)] + [f"2026-06-{d:02d}" for d in range(1, 25)]
            entries = "\n".join(f"## [{dt}] ingest | Entry {i}\n{chunk}\n" for i, dt in enumerate(dates, 1))
            (root / "wiki/_maintenance/log.md").write_text("# Activity Log\n\n" + entries, encoding="utf-8")
            plan = wiki_ops.build_rotation_plan(root, target_lines=350, rotation_date="2026-06-01")
            self.assertFalse(plan.no_op)
            self.assertLessEqual(len(plan.live_text.encode("utf-8")), 100_000)

            (root / "wiki/concepts/alpha.md").write_text(
                (root / "wiki/concepts/alpha.md").read_text("utf-8").replace(
                    "updated: 2026-05-01\n", "updated: 2026-05-01\nreview_by: 2026-02-30\n"
                ),
                encoding="utf-8",
            )
            err = io.StringIO()
            with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(err):
                rc_bad = wiki_ops.main(["review-due", "--repo-root", str(root), "--today", "2026-06-01"])
            self.assertEqual(rc_bad, 1)
            self.assertIn("invalid review_by", err.getvalue())


if __name__ == "__main__":
    raise SystemExit(run_unittest(__name__))
