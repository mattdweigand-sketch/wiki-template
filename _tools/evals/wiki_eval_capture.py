#!/usr/bin/env python3
"""Consolidated eval suite for _tools/capture_gate.py and _tools/capture_ledger.py."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from eval_lib import REPO_ROOT, SCRIPTS_DIR, run_unittest
import capture_gate as cg
import capture_ledger as cl


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _make_capture_repo() -> tuple[tempfile.TemporaryDirectory[str], Path]:
    td = tempfile.TemporaryDirectory(prefix="wiki-cap-case-")
    root = (Path(td.name) / "repo").resolve()
    (root / "_meta").mkdir(parents=True)
    (root / "wiki/_state").mkdir(parents=True)
    for fname in ("capture-policy.json", "entity-catalog.json"):
        shutil.copy2(REPO_ROOT / "_meta" / fname, root / "_meta" / fname)
    shutil.copy2(REPO_ROOT / cl.CAPTURE_LEDGER_PATH, root / cl.CAPTURE_LEDGER_PATH)
    _write(root / "wiki/concepts/existing.md", "---\ntitle: Existing\n---\nOld content.\n")
    _write(root / "wiki/log.md", "# Wiki Log\n\n## [2026-06-01] ingest | Seed\n")
    return td, root


def _long_analysis(words: int = 900) -> str:
    body = " ".join(f"word{i}" for i in range(words))
    return f"---\ntitle: Deep Analysis\ntype: analysis\n---\n{body}\n"


def _qual(*, syn: int = 0, life: bool = False, triggers: list[str] | None = None, rev: bool = False) -> dict[str, object]:
    return {"synthesized_pages": syn, "life_context": life, "triggers": triggers or [], "reviewed_synthesis": rev}


class CaptureGateAndLedgerTests(unittest.TestCase):
    def test_prepare_preview_apply_idempotent_on_demand_dir_and_cli_codes(self) -> None:
        td, root = _make_capture_repo()
        try:
            # wiki/analyses/ starts absent and must be created on demand during apply.
            self.assertFalse((root / "wiki/analyses").exists())
            staged_analysis = "tmp/staged-analysis.md"
            staged_log = "tmp/staged-log.md"
            _write(root / staged_analysis, _long_analysis(900))
            _write(root / staged_log, "# Wiki Log\n\n## [2026-06-02] capture | Added analysis\n")
            prep_input = {
                "schema_version": 1,
                "capture_boundary": "analysis-capture",
                "purpose": "Save deep strategic analysis",
                "qualification": _qual(syn=4, life=True),
                "primary_destination": "wiki/analyses/deep-analysis.md",
                "targets": [
                    {"destination": "wiki/analyses/deep-analysis.md", "staged_path": staged_analysis},
                    {"destination": "wiki/log.md", "staged_path": staged_log},
                ],
            }
            _write(root / "tmp/input.json", json.dumps(prep_input))
            res = cg.create_capture_proposal(root, "tmp/input.json", "tmp/proposal.json")
            self.assertEqual(res["result_code"], "PREPARED")
            self.assertFalse((root / "wiki/analyses").exists())

            # CLI preview returns exit 2 and prints Authorization ID.
            p_prev = subprocess.run(
                [sys.executable, str(SCRIPTS_DIR / "capture_gate.py"), "--proposal", "tmp/proposal.json", "--repo-root", str(root)],
                capture_output=True, text=True, check=False,
            )
            self.assertEqual(p_prev.returncode, 2, p_prev.stdout)
            self.assertIn("Authorization ID:", p_prev.stdout)

            # Regression: --approve-digest "" must be BLOCKED (exit 3), never silently preview!
            p_empty = subprocess.run(
                [sys.executable, str(SCRIPTS_DIR / "capture_gate.py"), "--proposal", "tmp/proposal.json", "--approve-digest", "", "--repo-root", str(root)],
                capture_output=True, text=True, check=False,
            )
            self.assertEqual(p_empty.returncode, 3, p_empty.stdout)

            digest = str(cg.prepare_capture_proposal(root, "tmp/proposal.json")["authorization_digest"])
            # Wrong digest blocked.
            with self.assertRaises(cg.CaptureProposalError):
                cg.apply_capture_proposal(root, "tmp/proposal.json", "0" * 64)

            # Apply succeeds, creates wiki/analyses/ on demand, and writes targets + ledger atomically.
            applied = cg.apply_capture_proposal(root, "tmp/proposal.json", digest)
            self.assertEqual(applied["result_code"], "APPLIED")
            self.assertTrue((root / "wiki/analyses/deep-analysis.md").is_file())
            self.assertEqual(cl.validate_capture_ledger_file(root / cl.CAPTURE_LEDGER_PATH, repo_root=root), [])

            # Exact re-apply returns ALREADY_APPLIED.
            again = cg.apply_capture_proposal(root, "tmp/proposal.json", digest)
            self.assertEqual(again["result_code"], "ALREADY_APPLIED")
        finally:
            td.cleanup()

    def test_qualification_policy_and_boundary_guards(self) -> None:
        td, root = _make_capture_repo()
        try:
            # Too few words for analysis-capture is rejected against capture-policy.json.
            _write(root / "tmp/short.md", _long_analysis(50))
            _write(root / "tmp/short-in.json", json.dumps({
                "schema_version": 1, "capture_boundary": "analysis-capture", "purpose": "Too short",
                "qualification": _qual(syn=4, life=True),
                "primary_destination": "wiki/analyses/short.md",
                "targets": [{"destination": "wiki/analyses/short.md", "staged_path": "tmp/short.md"}],
            }))
            with self.assertRaises(cg.CaptureProposalError):
                cg.create_capture_proposal(root, "tmp/short-in.json", "tmp/short-prop.json")

            # New wiki/analyses/ page under artifact-promotion boundary is rejected.
            _write(root / "tmp/long.md", _long_analysis(900))
            _write(root / "tmp/promo-analysis.json", json.dumps({
                "schema_version": 1, "capture_boundary": "artifact-promotion", "purpose": "Sneak analysis",
                "qualification": _qual(triggers=["reusable_distinction"]),
                "primary_destination": "wiki/analyses/sneak.md",
                "targets": [{"destination": "wiki/analyses/sneak.md", "staged_path": "tmp/long.md"}],
            }))
            with self.assertRaises(cg.CaptureProposalError):
                cg.create_capture_proposal(root, "tmp/promo-analysis.json", "tmp/promo-prop.json")

            # Absent ungoverned wiki folder is rejected.
            _write(root / "tmp/upd.md", "---\ntitle: Existing\n---\nUpdated content.\n")
            _write(root / "tmp/bad-folder.json", json.dumps({
                "schema_version": 1, "capture_boundary": "artifact-promotion", "purpose": "Ungoverned folder",
                "qualification": _qual(triggers=["existing_page_update"]),
                "primary_destination": "wiki/rogue-folder/page.md",
                "targets": [{"destination": "wiki/rogue-folder/page.md", "staged_path": "tmp/upd.md"}],
            }))
            with self.assertRaises(cg.DurableFileError):
                cg.create_capture_proposal(root, "tmp/bad-folder.json", "tmp/bad-folder-prop.json")

            # Dangling symlink at a governed folder and symlinked entity-catalog.json are rejected.
            os.symlink(root / "nonexistent-target", root / "wiki/analyses")
            _write(root / "tmp/sym-analysis.json", json.dumps({
                "schema_version": 1, "capture_boundary": "analysis-capture", "purpose": "Dangling symlink folder",
                "qualification": _qual(syn=4, life=True),
                "primary_destination": "wiki/analyses/sym.md",
                "targets": [{"destination": "wiki/analyses/sym.md", "staged_path": "tmp/long.md"}],
            }))
            with self.assertRaises(cg.DurableFileError):
                cg._check_destination_parent(root, "wiki/analyses/sym.md")
            with self.assertRaises((cg.DurableFileError, cg.RepoPathError)):
                cg.create_capture_proposal(root, "tmp/sym-analysis.json", "tmp/sym-prop.json")
            (root / "wiki/analyses").unlink()

            cat_backup = (root / "_meta/entity-catalog.json").read_bytes()
            ext_cat = Path(td.name) / "ext-catalog.json"
            ext_cat.write_bytes(cat_backup)
            (root / "_meta/entity-catalog.json").unlink()
            os.symlink(ext_cat, root / "_meta/entity-catalog.json")
            with self.assertRaises(cg.CaptureProposalError):
                cg.create_capture_proposal(root, "tmp/sym-analysis.json", "tmp/sym-cat-prop.json")
            (root / "_meta/entity-catalog.json").unlink()
            (root / "_meta/entity-catalog.json").write_bytes(cat_backup)

            # Valid artifact-promotion updating existing page succeeds.
            _write(root / "tmp/promo-ok.json", json.dumps({
                "schema_version": 1, "capture_boundary": "artifact-promotion", "purpose": "Promote note",
                "qualification": _qual(triggers=["existing_page_update"]),
                "primary_destination": "wiki/concepts/existing.md",
                "targets": [{"destination": "wiki/concepts/existing.md", "staged_path": "tmp/upd.md"}],
            }))
            cg.create_capture_proposal(root, "tmp/promo-ok.json", "tmp/promo-ok-prop.json")
            d = str(cg.prepare_capture_proposal(root, "tmp/promo-ok-prop.json")["authorization_digest"])
            self.assertEqual(cg.apply_capture_proposal(root, "tmp/promo-ok-prop.json", d)["result_code"], "APPLIED")
        finally:
            td.cleanup()

    def test_preimage_drift_and_ledger_integrity_regressions(self) -> None:
        td, root = _make_capture_repo()
        try:
            # Preimage drift blocks apply cleanly.
            _write(root / "tmp/upd.md", "---\ntitle: Existing\n---\nNew.\n")
            _write(root / "tmp/in.json", json.dumps({
                "schema_version": 1, "capture_boundary": "artifact-promotion", "purpose": "Update",
                "qualification": _qual(triggers=["existing_page_update"]),
                "primary_destination": "wiki/concepts/existing.md",
                "targets": [{"destination": "wiki/concepts/existing.md", "staged_path": "tmp/upd.md"}],
            }))
            cg.create_capture_proposal(root, "tmp/in.json", "tmp/prop.json")
            d = str(cg.prepare_capture_proposal(root, "tmp/prop.json")["authorization_digest"])
            _write(root / "wiki/concepts/existing.md", "mutated externally\n")
            with self.assertRaises(cg.CaptureProposalError):
                cg.apply_capture_proposal(root, "tmp/prop.json", d)

            # Frozen legacy prefix tamper is detected.
            ledger = root / cl.CAPTURE_LEDGER_PATH
            raw_bytes = ledger.read_bytes()
            ledger.write_bytes(b" " + raw_bytes[1:])
            self.assertTrue(cl.validate_capture_ledger_file(ledger, repo_root=root))

            # Regression: record with bad timestamp or capture-runs.jsonl in editable_scope is rejected.
            bad_rec = {
                "record_type": "capture_application", "schema_version": 2, "application_status": "applied",
                "applied_at": "2026-06-01 12:00:00",
                "authorization_digest": "a" * 64, "capture_boundary": "artifact-promotion",
                "purpose": "Bad ts", "qualification": _qual(triggers=["existing_page_update"]),
                "primary_destination": "wiki/concepts/existing.md",
                "editable_scope": [cl.CAPTURE_LEDGER_PATH, "wiki/concepts/existing.md"],
                "targets": [{
                    "path": "wiki/concepts/existing.md", "preimage_sha256": None, "preimage_mode": None,
                    "postimage_sha256": "b" * 64, "postimage_mode": 0o644,
                }],
            }
            errs = cl.validate_capture_application(bad_rec, repo_root=root)
            self.assertTrue(any("applied_at" in e for e in errs))
            self.assertTrue(any("capture-runs.jsonl" in e for e in errs))
        finally:
            td.cleanup()

    def test_live_ledger_valid(self) -> None:
        errors, count = cl.validate_capture_ledger(REPO_ROOT / cl.CAPTURE_LEDGER_PATH, repo_root=REPO_ROOT)
        self.assertEqual(errors, [])
        self.assertGreaterEqual(count, 0)


if __name__ == "__main__":
    raise SystemExit(run_unittest())
