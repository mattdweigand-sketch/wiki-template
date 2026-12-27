#!/usr/bin/env python3
"""Focused behavior tests and live search benchmark for the wiki."""

from __future__ import annotations

import argparse
import json
import os
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

TOOLS_DIR = Path(__file__).resolve().parent
REPO_ROOT = TOOLS_DIR.parent
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

import backup
import lint
import wiki_lookup
import wiki_ops
import wiki_sample


def _write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def _make_fixture(root: Path) -> None:
    _write(root / "AGENTS.md", "# Router\n\nSee [Ask](workflows/ask.md) and `_tools/lint.py`.\n")
    _write(root / "README.md", "# Wiki\n\nSee [Overview](wiki/overview.md).\n")
    _write(root / ".gitignore", "raw/*\n!raw/.gitkeep\n/tmp/\n")
    _write(root / "workflows/ask.md", "# Ask\n\nRun `_tools/wiki_lookup.py`.\n")
    _write(root / "_tools/lint.py", "# stub\n")
    _write(root / "_tools/wiki_lookup.py", "# stub\n")
    _write(root / "_meta/entity-catalog.json", json.dumps({
        "types": [
            {"folder": "concepts", "type": "concept"},
            {"folder": "decisions", "type": "decision"},
            {"folder": "sources", "type": "source"},
        ]
    }))
    _write(root / "_meta/schema-vocabularies.json", json.dumps({
        "confidence": ["high", "medium", "low"],
        "source_types": ["article", "receipt", "notes"],
        "related_labels": [{"label": "Supports"}, {"label": "Related"}],
    }))
    _write(root / "_meta/raw-buckets.json", json.dumps({"buckets": {"documents": "Documents"}}))
    _write(root / "_meta/aliases.json", json.dumps({"groups": [["vehicle", "sedan"], ["office", "headquarters"]]}))
    _write(root / "raw/documents/src-one.txt", "Original invoice for fleet sedan windshield repair.\n")
    _write(root / "wiki/_maintenance/domain.md", "---\ntitle: Domain\ntype: domain\nstatus: configured\n---\n\n# Domain\n")
    _write(root / "wiki/_maintenance/contradictions.md", "---\ntitle: Contradictions\ntype: contradictions\n---\n\n# Contradictions\n\n## Open\n\n## Resolved\n")
    _write(root / "wiki/_maintenance/sourcing-queue.md", "---\ntitle: Queue\ntype: sourcing-queue\n---\n\n# Queue\n")
    _write(root / "wiki/_maintenance/synthesis.md", "---\ntitle: Synthesis\ntype: synthesis\n---\n\n# Synthesis\n")
    _write(root / "wiki/_maintenance/log.md", "---\ntitle: Log\ntype: log\nupdated: 2026-12-01\n---\n\n# Log\n\n## [2026-12-01] ingest | Initial\n")
    _write(root / "wiki/overview.md", "---\ntitle: Overview\ntype: overview\n---\n\n# Overview\n\nSee [Fleet Care](concepts/fleet-care.md).\n")
    _write(root / "wiki/glossary.md", "---\ntitle: Glossary\ntype: glossary\n---\n\n# Glossary\n\n## Core\n\n### Owner Page\n**Definition:** Single home for current state.\n")
    _write(root / "wiki/sources/glass-invoice.md", (
        "---\ntitle: Glass Invoice\ntype: source\nsource_type: receipt\ncreated: 2026-12-01\nupdated: 2026-12-01\n"
        "sources: [raw/documents/src-one.txt]\ntags: [fleet]\nconfidence: high\n---\n\n"
        "# Glass Invoice\n\nInvoice for fleet sedan windshield repair.\n\n## Related pages\n\n- Related: [Fleet Care](../concepts/fleet-care.md)\n"
    ))
    _write(root / "wiki/concepts/fleet-care.md", (
        "---\ntitle: Fleet Care\ntype: concept\ncreated: 2026-12-01\nupdated: 2026-12-02\n"
        "sources: [glass-invoice]\ntags: [fleet]\nconfidence: high\nreview_by: 2026-01-01\n"
        "agent_use_cases:\n  - Checking vehicle repair status\n---\n\n"
        "# Fleet Care\n\nFleet sedan windshield was fixed (source: [Glass Invoice](../sources/glass-invoice.md)).\n\n"
        "## Open questions / gaps\n\n- None.\n\n## Related pages\n\n- Supports: [Glass Invoice](../sources/glass-invoice.md)\n"
    ))
    _write(root / "wiki/decisions/old-plan.md", (
        "---\ntitle: Old Fleet Plan\ntype: decision\ncreated: 2025-01-01\nupdated: 2025-01-01\n"
        "sources: [\"experience: old plan\"]\ntags: [fleet]\nconfidence: high\nauthority_freshness: deprecated\n"
        "agent_use_cases:\n  - Historical vehicle decision\n---\n\n"
        "# Old Fleet Plan\n\nSuperseded fleet plan for sedan maintenance.\n\n## Open questions / gaps\n\n- None.\n\n## Related pages\n\n- Related: [Fleet Care](../concepts/fleet-care.md)\n"
    ))
    rendered, _ = wiki_ops.build_index_markdown(root)
    _write(root / "wiki/index.md", rendered)


class WikiBehaviorTests(unittest.TestCase):
    def test_pre_commit_blocks_raw_artifacts(self) -> None:
        hook = REPO_ROOT / "_tools/hooks/pre-commit"
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            subprocess.run(["git", "init", "-q"], cwd=root, check=True)
            _write(root / "raw/.gitkeep", "")
            _write(root / "raw/README.md", "# Raw\n")
            _write(root / "raw/documents/.gitkeep", "")
            subprocess.run(["git", "add", "-f", "raw/.gitkeep", "raw/README.md", "raw/documents/.gitkeep"], cwd=root, check=True)
            res = subprocess.run(["sh", str(hook)], cwd=root, capture_output=True, text=True)
            self.assertEqual(res.returncode, 0, res.stderr)

            _write(root / "raw/documents/private report.pdf", "private")
            subprocess.run(["git", "add", "-f", "raw/documents/private report.pdf"], cwd=root, check=True)
            res = subprocess.run(["sh", str(hook)], cwd=root, capture_output=True, text=True)
            self.assertNotEqual(res.returncode, 0)

            subprocess.run(["git", "rm", "--cached", "-q", "raw/documents/private report.pdf"], cwd=root, check=True)
            res = subprocess.run(["sh", str(hook)], cwd=root, capture_output=True, text=True)
            self.assertEqual(res.returncode, 0, res.stderr)

            # Fail closed when git index cannot be read
            bad_idx = _write(root / "corrupt-index", "bad")
            env = {**os.environ, "GIT_INDEX_FILE": str(bad_idx)}
            res = subprocess.run(["sh", str(hook)], cwd=root, env=env, capture_output=True, text=True)
            self.assertNotEqual(res.returncode, 0)

    def test_lint_passes_valid_and_catches_real_faults(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            _make_fixture(root)
            fails, reminders, count = lint.run_lint(root)
            self.assertEqual(fails, [])
            self.assertEqual(count, 3)
            self.assertTrue(any("review_due" in r for r in reminders))

            # Missing raw file fails locally, passes with allow_missing_raw
            (root / "raw/documents/src-one.txt").unlink()
            fails, _, _ = lint.run_lint(root, allow_missing_raw=False)
            self.assertTrue(any(c == "source-ref" for c, _, _ in fails))
            fails_ci, _, _ = lint.run_lint(root, allow_missing_raw=True)
            self.assertEqual(fails_ci, [])
            _write(root / "raw/documents/src-one.txt", "restored\n")

            # Broken link + anchor + wikilink + H1 mismatch + stale operational path
            fleet = root / "wiki/concepts/fleet-care.md"
            orig = fleet.read_text(encoding="utf-8")
            fleet.write_text(orig.replace("# Fleet Care", "# Wrong Heading") + "\nSee [Missing](nope.md) and [[glass-invoice]].\n", encoding="utf-8")
            _write(root / "AGENTS.md", "# Router\n\nRun `_tools/does_not_exist.py`.\n")
            fails, _, _ = lint.run_lint(root)
            codes = {c for c, _, _ in fails}
            self.assertTrue({"h1-title-mismatch", "broken-link", "wikilink-syntax", "stale-path"} <= codes)

            # Same-page #anchor links in sibling pages resolve to each page, not the first sibling
            fleet.write_text(orig.replace("## Open questions / gaps", "## Alpha Only\n\nSee [Alpha](#alpha-only).\n\n## Open questions / gaps"), encoding="utf-8")
            _write(root / "wiki/concepts/z-sibling.md", (
                "---\ntitle: Z Sibling\ntype: concept\ncreated: 2026-12-01\nupdated: 2026-12-02\n"
                "sources: [glass-invoice]\ntags: [fleet]\nconfidence: high\nagent_use_cases:\n  - Testing anchors\n---\n\n"
                "# Z Sibling\n\nSee [Beta](#beta-only) and [Wrong](#alpha-only).\n\n## Beta Only\n\nText.\n\n"
                "## Open questions / gaps\n\n- None.\n\n## Related pages\n\n- Related: [Fleet Care](fleet-care.md)\n"
            ))
            _write(root / "AGENTS.md", "# Router\n\nSee [Ask](workflows/ask.md).\n")
            fails, _, _ = lint.run_lint(root)
            anchor_fails = [(loc, msg) for c, loc, msg in fails if c == "broken-link"]
            self.assertEqual(anchor_fails, [("concepts/z-sibling.md", "broken anchor: #alpha-only")])
            (root / "wiki/concepts/z-sibling.md").unlink()

            # Contradictions section mismatch reports file-relative line number & missing index.md fails
            fleet.write_text(orig, encoding="utf-8")
            _write(root / "wiki/_maintenance/contradictions.md", "---\ntitle: C\n---\n\n# C\n\n## Open\n\n### [Status: resolved] Bad\n")
            (root / "wiki/index.md").unlink()
            fails, _, _ = lint.run_lint(root)
            self.assertTrue(any(c == "contradictions-section" and "line 9:" in m for c, _, m in fails))
            self.assertTrue(any(c == "index-missing" and loc == "wiki/index.md" for c, loc, _ in fails))

    def test_lookup_search_glossary_backlinks_and_no_rebuild(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            _make_fixture(root)
            out = wiki_lookup.lookup_query(root, "vehicle windshield", allow_rebuild=False)
            self.assertFalse((root / "tmp/wiki-search.sqlite").exists())
            hit_lines = [ln for ln in out.splitlines() if ln.startswith("wiki/")]
            self.assertTrue(hit_lines and hit_lines[0].startswith("wiki/concepts/fleet-care.md:"))

            # Exact source title outranks a current-state entity with covered stem
            _write(root / "wiki/concepts/glass.md", (
                "---\ntitle: Glass\ntype: concept\ncreated: 2026-12-01\nupdated: 2026-12-02\n"
                "sources: [glass-invoice]\ntags: [glass, invoice]\nconfidence: high\nauthority_freshness: current-state\n"
                "agent_use_cases:\n  - Glass invoice tracking\n---\n\n"
                "# Glass\n\nGlass Invoice notes for the glass invoice filing.\n\n## Open questions / gaps\n\n- None.\n\n## Related pages\n"
            ))
            exact_src = wiki_lookup.lookup_query(root, "Glass Invoice", allow_rebuild=False)
            exact_hits = [ln.split(":", 1)[0] for ln in exact_src.splitlines() if ln.startswith("wiki/")]
            self.assertEqual(exact_hits[0], "wiki/sources/glass-invoice.md")

            gl = wiki_lookup.lookup_glossary(root, "Owner Page", allow_rebuild=False)
            self.assertIn("Owner Page", gl)
            # Exact glossary term, token-bounded high-DF match, and possessive normalization
            _write(root / "wiki/glossary.md", (
                "---\ntitle: Glossary\ntype: glossary\n---\n\n# Glossary\n\n## Core\n\n"
                "### Inner Harness / Outer Harness\n**Definition:** Harness wrapper around another harness.\n\n"
                "### Harness\n**Definition:** The runtime around a model.\n\n"
                "### Training Pipeline\n**Definition:** Model AI training stages for AI systems.\n\n"
                "### Core AI\n**Definition:** Primary AI capabilities.\n\n"
                "### Team's AI Rule\n**Definition:** AI rule for the team.\n\n"
                "### Team AI Rule Extended\n**Definition:** Extended notes on Team AI Rule.\n\n"
                "### AI Ops\n**Definition:** Operations for AI tools.\n"
            ))
            gl_exact = wiki_lookup.lookup_glossary(root, "harness?", allow_rebuild=False)
            gl_hits = [ln.split(" | ", 2)[2].strip() for ln in gl_exact.splitlines() if ln.startswith("wiki/glossary.md:")]
            self.assertEqual(gl_hits[0], "Harness")
            gl_ai = wiki_lookup.lookup_glossary(root, "ai", allow_rebuild=False)
            ai_hits = [ln.split(" | ", 2)[2].strip() for ln in gl_ai.splitlines() if ln.startswith("wiki/glossary.md:")]
            self.assertLess(ai_hits.index("Core AI"), ai_hits.index("Training Pipeline"))
            gl_poss = wiki_lookup.lookup_glossary(root, "Team AI Rule", allow_rebuild=False)
            poss_hits = [ln.split(" | ", 2)[2].strip() for ln in gl_poss.splitlines() if ln.startswith("wiki/glossary.md:")]
            self.assertEqual(poss_hits[0], "Team's AI Rule")
            with self.assertRaises(ValueError):
                wiki_lookup.lookup_glossary(root, "Owner Page", limit=0, allow_rebuild=False)
            with self.assertRaises(ValueError):
                wiki_lookup.lookup_glossary(root, "Owner Page", offset=-1, allow_rebuild=False)

            bl = wiki_lookup.lookup_backlinks(root, "glass-invoice", allow_rebuild=False)
            self.assertIn("fleet-care", bl)

            # Live benchmark skips cleanly when _meta/lookup-benchmark.json is absent, and passes when valid
            self.assertEqual(run_live_benchmark(root), 0)
            _write(root / "_meta/lookup-benchmark.json", json.dumps({
                "queries": [
                    {"mode": "query", "query": "vehicle windshield", "expected": ["wiki/concepts/fleet-care.md"], "expected_snippet": ["windshield"]},
                    {"mode": "glossary", "query": "harness", "expected": ["Harness"]},
                ]
            }))
            self.assertEqual(run_live_benchmark(root), 0)

    def test_ops_sync_log_append_and_review_due(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            _make_fixture(root)
            self.assertEqual(wiki_ops.main(["sync", "--check", "--repo-root", str(root)]), 0)

            _write(root / "wiki/concepts/new-idea.md", (
                "---\ntitle: New Idea\ntype: concept\ncreated: 2026-12-20\nupdated: 2026-12-20\n"
                "sources: [\"experience: test\"]\ntags: [test]\nconfidence: high\nagent_use_cases:\n  - Testing\n---\n\n"
                "# New Idea\n\nUses `_meta/schema.md` for validation.\n\n## Open questions / gaps\n\n- None.\n\n## Related pages\n"
            ))
            self.assertEqual(wiki_ops.main(["sync", "--check", "--repo-root", str(root)]), 1)
            self.assertEqual(wiki_ops.main(["sync", "--lint", "--repo-root", str(root)]), 0)
            idx_text = (root / "wiki/index.md").read_text(encoding="utf-8")
            self.assertIn("concepts/new-idea.md", idx_text)
            self.assertIn("`_meta/schema.md`", idx_text)

            wiki_ops.append_log_entry(root, entry_type="capture", title="Test note", fields=["Detail: ok"], entry_date="2026-12-25")
            log_text = (root / "wiki/_maintenance/log.md").read_text(encoding="utf-8")
            self.assertIn("## [2026-12-25] capture | Test note", log_text)
            self.assertIn("updated: 2026-12-25", log_text)
            with self.assertRaises(ValueError):
                wiki_ops.append_log_entry(root, entry_type="capture", title="Bad", fields=["## injected"])

            due = wiki_ops.collect_due_reviews(root, lint.parse_iso_date("2026-12-25"))  # type: ignore[arg-type]
            self.assertEqual([rel for _, rel, _ in due], ["concepts/fleet-care.md"])

    def test_wiki_sample_extracts_citations_and_raw_paths(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            _make_fixture(root)
            sampled, total = wiki_sample.sample_claims(root, count=10, seed=1)
            self.assertEqual(total, 1)
            self.assertEqual(sampled[0]["path"], "wiki/concepts/fleet-care.md")
            self.assertEqual(sampled[0]["sources"], {"wiki/sources/glass-invoice.md": ["raw/documents/src-one.txt"]})
            with self.assertRaises(ValueError):
                wiki_sample.sample_claims(root, paths=["wiki/concepts/missing.md"])
            with self.assertRaises(ValueError):
                wiki_sample.sample_claims(root, paths=["wiki/sources/glass-invoice.md"])

    def test_corrupt_counts_block_sync_before_remote_access(self) -> None:
        with tempfile.TemporaryDirectory() as td, mock.patch.object(backup, "_run_rclone") as remote:
            root = Path(td)
            _write(root / "raw/source.txt", "source")
            _write(root / "deliverables/out.txt", "output")
            for folder in ("raw", "deliverables"):
                for invalid in (None, True, -1, "1", 1.0):
                    record = {"raw_count": 1, "deliverables_count": 1}
                    key = f"{folder}_count"
                    if invalid is None:
                        del record[key]
                    else:
                        record[key] = invalid
                    original = json.dumps(record)
                    receipt = _write(root / backup.RECEIPT_REL, original)
                    for allow in (False, True):
                        with self.subTest(folder=folder, invalid=invalid, allow_shrink=allow):
                            remote.reset_mock()
                            with self.assertRaises(backup.BackupError):
                                backup.sync_backup(root, target="testremote:wiki-backups", allow_shrink=allow)
                            remote.assert_not_called()
                            self.assertEqual(receipt.read_text(encoding="utf-8"), original)

    def test_backup_guards_config_and_rclone_commands(self) -> None:
        folder_id = "test-drive-folder-id-123"
        target = "remote-drive:wiki-backups"
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(mock.patch.dict(os.environ))
        os.environ.pop(backup.ENV_TARGET, None)
        os.environ.pop(backup.ENV_DRIVE_FOLDER_ID, None)
        mock_bin = str(root / "mock-rclone")
        transfers: list[list[str]] = []

        def fake_rclone(binary: str, action: str, *args: str) -> str:
            self.assertEqual(binary, mock_bin)
            if action == "listremotes":
                return "remote-drive: drive\ns3-private: s3"
            if action == "lsjson":
                return json.dumps([{"Name": "wiki-backups", "IsDir": True, "ID": folder_id}])
            transfers.append([action, *args])
            return ""

        def check_transfers(action: str, *, dry_run: bool, destination: str = target) -> None:
            expected = []
            for folder in ("raw", "deliverables"):
                local, remote = str(root / folder), f"{destination}/{folder}"
                expected.append([action, local, remote] if action == "sync" else [action, remote, local])
            self.assertCountEqual([cmd[:3] for cmd in transfers], expected)
            for cmd in transfers:
                self.assertEqual("--dry-run" in cmd, dry_run)
                if action == "sync":
                    self.assertIn("--backup-dir", cmd)
                if str(root / "raw") in cmd[1:3]:
                    self.assertIn("/README.md", cmd)
            transfers.clear()

        with mock.patch.object(backup, "_run_rclone", fake_rclone):
            # Unconfigured target fails closed
            with self.assertRaises(backup.BackupError):
                backup.sync_backup(root, rclone_bin=mock_bin)
            self.assertEqual(transfers, [])

            # Configure via local gitignored tmp/backup-config.json
            _write(root / backup.CONFIG_REL, json.dumps({"target": target, "drive_folder_id": folder_id}))

            # Dry-run restore does not create missing folders
            backup.restore_backup(root, dry_run=True, rclone_bin=mock_bin)
            check_transfers("copy", dry_run=True)
            self.assertFalse((root / "raw").exists())
            self.assertFalse((root / "deliverables").exists())

            # Empty raw/ or deliverables/ must refuse sync unless --allow-empty
            with self.assertRaises(backup.BackupError):
                backup.sync_backup(root, rclone_bin=mock_bin)
            self.assertEqual(transfers, [])

            _write(root / "raw/documents/a.txt", "one")
            _write(root / "raw/documents/b.txt", "two")
            with self.assertRaises(backup.BackupError):
                backup.sync_backup(root, rclone_bin=mock_bin)
            self.assertEqual(transfers, [])
            dest, counts = backup.sync_backup(root, dry_run=True, allow_empty=True, rclone_bin=mock_bin)
            check_transfers("sync", dry_run=True)
            self.assertEqual((dest, counts), (target, {"raw": 2, "deliverables": 0}))

            _write(root / "deliverables/out.pdf", "pdf")

            # Legacy v1 ZIP receipt must report outdated; malformed JSON/bool count returns invalid
            _write(root / backup.RECEIPT_REL, json.dumps({
                "schema_version": 1, "verified_at": "2026-12-25T23:30:53Z", "raw_count": 2, "deliverables_count": 1
            }))
            self.assertEqual(backup.backup_status(root)[0], "outdated")
            _write(root / backup.RECEIPT_REL, "[]")
            self.assertEqual(backup.backup_status(root)[0], "invalid")
            _write(root / backup.RECEIPT_REL, json.dumps({
                "schema_version": 2, "synced_at": "2026-12-25T23:30:53Z", "destination": target, "raw_count": True, "deliverables_count": 1
            }))
            self.assertEqual(backup.backup_status(root)[0], "invalid")
            (root / backup.RECEIPT_REL).unlink()

            # Dry run succeeds without writing receipt
            dest, counts = backup.sync_backup(root, dry_run=True, rclone_bin=mock_bin)
            check_transfers("sync", dry_run=True)
            self.assertEqual((dest, counts), (target, {"raw": 2, "deliverables": 1}))
            self.assertFalse((root / backup.RECEIPT_REL).exists())

            # Real sync writes receipt and passes --backup-dir
            backup.sync_backup(root, rclone_bin=mock_bin)
            check_transfers("sync", dry_run=False)
            self.assertTrue((root / backup.RECEIPT_REL).is_file())
            self.assertEqual(backup.backup_status(root)[0], "fresh")

            # Shrink guard blocks sync when files drop, unless --allow-shrink
            (root / "raw/documents/b.txt").unlink()
            self.assertEqual(backup.backup_status(root)[0], "outdated")
            with self.assertRaises(backup.BackupError):
                backup.sync_backup(root, rclone_bin=mock_bin)
            self.assertEqual(transfers, [])
            backup.sync_backup(root, allow_shrink=True, rclone_bin=mock_bin)
            check_transfers("sync", dry_run=False)

            # Non-drive remote works via env var when no drive_folder_id is pinned
            with mock.patch.dict(os.environ, {backup.ENV_TARGET: "s3-private:team-wiki"}):
                self.assertEqual(backup.backup_status(root)[0], "outdated")
                dest2, _ = backup.sync_backup(root, dry_run=True, rclone_bin=mock_bin)
                check_transfers("sync", dry_run=True, destination="s3-private:team-wiki")
                self.assertEqual(dest2, "s3-private:team-wiki")

            # Env drive_folder_id does not leak onto a different CLI --target, and explicit "" clears pin
            with mock.patch.dict(os.environ, {backup.ENV_TARGET: target, backup.ENV_DRIVE_FOLDER_ID: folder_id}):
                self.assertEqual(
                    backup.resolve_backup_config(root, target="s3-private:other-wiki"),
                    ("s3-private:other-wiki", None),
                )
                self.assertEqual(
                    backup.resolve_backup_config(root, target=target, drive_folder_id=""),
                    (target, None),
                )
                dest3, _ = backup.sync_backup(root, target="s3-private:other-wiki", dry_run=True, rclone_bin=mock_bin)
                check_transfers("sync", dry_run=True, destination="s3-private:other-wiki")
                self.assertEqual(dest3, "s3-private:other-wiki")

            # Unknown keys in local backup config fail closed so mistyped pins never silently skip verification
            bad_cfg = _write(root / "tmp/bad-config.json", json.dumps({"target": target, "folder_id": folder_id}))
            with self.assertRaises(backup.BackupError):
                backup.resolve_backup_config(root, config_path=bad_cfg)

            # Malformed ignored config target does not break explicit CLI override
            bad_tgt_cfg = _write(root / "tmp/bad-target-config.json", json.dumps({"target": "not-a-target", "drive_folder_id": folder_id}))
            self.assertEqual(
                backup.resolve_backup_config(root, target="s3-private:other-wiki", config_path=bad_tgt_cfg),
                ("s3-private:other-wiki", None),
            )

        # Wrong Drive folder ID refuses sync
        bad_bin = root / "bad-rclone"
        _write(bad_bin, (
            "#!/bin/sh\n"
            'if [ "$1" = "listremotes" ]; then echo "remote-drive: drive"; exit 0; fi\n'
            'if [ "$1" = "lsjson" ]; then echo \'[{"Name":"wiki-backups","IsDir":true,"ID":"wrong-id"}]\'; exit 0; fi\n'
            "exit 0\n"
        ))
        bad_bin.chmod(bad_bin.stat().st_mode | stat.S_IXUSR)
        with self.assertRaisesRegex(backup.BackupError, "wrong-id"):
            backup.sync_backup(root, rclone_bin=str(bad_bin))


def run_live_benchmark(repo_root: Path) -> int:
    bench_path = repo_root / "_meta/lookup-benchmark.json"
    if not bench_path.is_file():
        print("Live benchmark skipped: _meta/lookup-benchmark.json not created yet.")
        return 0
    raw = json.loads(bench_path.read_text(encoding="utf-8"))
    bench = raw.get("queries") if isinstance(raw, dict) else None
    if not isinstance(bench, list) or not bench:
        print("Live benchmark failed: _meta/lookup-benchmark.json must have a nonempty 'queries' list.", file=sys.stderr)
        return 1
    top1 = top3 = snip_ok = snip_tot = 0
    mrr_sum = 0.0
    misses: list[str] = []
    aliases = wiki_lookup._load_aliases(repo_root)
    conn = wiki_lookup._open_db(repo_root, allow_rebuild=True)
    try:
        for item in bench:
            mode, query, expected = item["mode"], item["query"], item["expected"]
            exp_snips = item.get("expected_snippet", [])
            if mode == "glossary":
                out = wiki_lookup.lookup_glossary(repo_root, query, limit=5, conn=conn, aliases=aliases)
                hits = [ln.split(" | ", 2)[2].strip() for ln in out.splitlines() if ln.startswith("wiki/glossary.md:")]
            else:
                out = wiki_lookup.lookup_query(repo_root, query, limit=5, conn=conn, aliases=aliases)
                hits = [ln.split(":", 1)[0] for ln in out.splitlines() if ln.startswith("wiki/")]
            rank = next((i for i, h in enumerate(hits, 1) if h in expected), None)
            if rank == 1:
                top1 += 1
            else:
                misses.append(f"  [top1 {mode}] {query!r} -> rank={rank} got {hits[:3]} (expected {expected})")
            if rank is not None and rank <= 3:
                top3 += 1
            if rank is not None:
                mrr_sum += 1.0 / rank
            if exp_snips:
                snip_tot += 1
                lines = out.splitlines()
                first_snip = ""
                for i, ln in enumerate(lines):
                    if mode == "glossary":
                        hit_id = ln.split(" | ", 2)[2].strip() if ln.startswith("wiki/glossary.md:") and " | " in ln else ""
                    else:
                        hit_id = ln.split(":", 1)[0] if ln.startswith("wiki/") else ""
                    if hit_id in expected:
                        first_snip = lines[i + 1] if i + 1 < len(lines) else ""
                        break
                missing = [s for s in exp_snips if s.lower() not in first_snip.lower()]
                if not missing:
                    snip_ok += 1
                else:
                    misses.append(f"  [snippet] {query!r} -> missing {missing} in {first_snip[:120]!r}")
    finally:
        conn.close()
    total = len(bench)
    print(
        f"Live benchmark ({total} queries): Top-1={top1}/{total} ({100*top1/total:.1f}%) | "
        f"Top-3={top3}/{total} ({100*top3/total:.1f}%) | MRR={mrr_sum/total:.3f} | Snippets={snip_ok}/{snip_tot}"
    )
    for m in misses:
        print(m)
    return 1 if misses else 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--live-bench", action="store_true", help="Run Top-1 and snippet benchmark against _meta/lookup-benchmark.json")
    ap.add_argument("--repo-root", type=Path, default=REPO_ROOT)
    args, _rest = ap.parse_known_args(argv)
    if args.live_bench:
        return run_live_benchmark(args.repo_root.resolve())
    suite = unittest.defaultTestLoader.loadTestsFromTestCase(WikiBehaviorTests)
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    return 0 if result.wasSuccessful() else 1


if __name__ == "__main__":
    raise SystemExit(main())
