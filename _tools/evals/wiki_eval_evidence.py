#!/usr/bin/env python3
"""Consolidated eval suite for _tools/wiki_evidence.py."""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from eval_lib import SCRIPTS_DIR, init_git_repo, run_unittest
from _durable_files import sha256_bytes
import wiki_evidence as ev


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _seed_evidence_repo(root: Path) -> None:
    raw_a = b"Alice joined in 2024 and led the migration project with 12 engineers.\n"
    raw_b = b"Budget cap was 500k and launch date was 2025-03-15 after security review.\n"
    _write(root / ".gitignore", "raw/*\n!raw/.gitkeep\ntmp/*\n")
    _write(root / "raw/.gitkeep", "")
    _write(root / "raw/notes/src-a.md", raw_a.decode("utf-8"))
    _write(root / "raw/notes/src-b.md", raw_b.decode("utf-8"))
    _write(root / "_meta/raw-buckets.json", '{"description":"b","buckets":{"notes":"n"}}\n')
    manifest = {
        "schema_version": 1,
        "artifacts": [
            {"captured_at": "2026-06-01", "source_slug": "src-a", "files": [{"path": "raw/notes/src-a.md", "sha256": sha256_bytes(raw_a), "size": len(raw_a)}]},
            {"captured_at": "2026-06-01", "source_slug": "src-b", "files": [{"path": "raw/notes/src-b.md", "sha256": sha256_bytes(raw_b), "size": len(raw_b)}]},
        ],
    }
    _write(root / "wiki/_state/raw-artifacts.json", json.dumps(manifest, sort_keys=True, separators=(",", ":")) + "\n")
    _write(root / "wiki/sources/src-a.md", "---\ntitle: Src A\ntype: source\nsource_type: notes\ncreated: 2026-06-01\nupdated: 2026-06-01\nsources: [raw/notes/src-a.md]\ntags: [t]\nconfidence: high\n---\nSummary A.\n")
    _write(root / "wiki/sources/src-b.md", "---\ntitle: Src B\ntype: source\nsource_type: notes\ncreated: 2026-06-01\nupdated: 2026-06-01\nsources: [raw/notes/src-b.md]\ntags: [t]\nconfidence: high\n---\nSummary B.\n")
    _write(
        root / "wiki/concepts/alpha.md",
        "---\ntitle: Alpha\ntype: concept\ncreated: 2026-06-01\nupdated: 2026-06-01\nsources: [src-a, src-b]\ntags: [t]\nconfidence: high\nagent_use_cases: [ok]\n---\n"
        "- Alice joined in 2024 (source: [[src-a]]).\n"
        "- Led migration with 12 engineers (00:12-00:34; source: [[src-a]]).\n"
        "- Budget cap was 500k (2025-03-15, sources: [[src-a]], [[src-b]]).\n"
        "- Launch date followed review (source: [[src-b]]).\n",
    )
    _write(
        root / "wiki/concepts/beta.md",
        "---\ntitle: Beta\ntype: concept\ncreated: 2026-06-01\nupdated: 2026-06-01\nsources: [src-b]\ntags: [t]\nconfidence: high\nagent_use_cases: [ok]\n---\n"
        "- Security review completed before launch (source: [[src-b]]).\n",
    )
    init_git_repo(root, "seed evidence fixture")


def _make_plant(sample: dict[str, object]) -> dict[str, object]:
    claim = sample["claims"][0]  # type: ignore[index]
    return {
        "schema_version": 1,
        "plant_id": "plant-01",
        "source_claim_id": claim["claim_id"],
        "text": "Fabricated claim that Alice had 99 engineers (source: [[src-a]]).",
        "path": claim["path"],
        "line_number": claim["line_number"],
        "cited_slugs": list(claim["cited_slugs"]),
        "invalid_verdict": "VERIFIED",
    }


def _write_clean_verdicts(run_dir: Path, sample: dict[str, object], plant: dict[str, object], *, plant_verdict: str = "MISMATCH", override: dict[str, dict[str, object]] | None = None) -> None:
    by_cid = {c["claim_id"]: c for c in sample["claims"]}  # type: ignore[index]
    vdir = run_dir / "verdicts"
    vdir.mkdir(exist_ok=True)
    for bpath in sorted((run_dir / "batches").glob("batch-*.json")):
        batch = json.loads(bpath.read_text(encoding="utf-8"))
        verdicts = []
        for item in batch["items"]:
            cid = plant["source_claim_id"] if item["kind"] == "plant" else item["source_id"]
            cobj = by_cid[cid]
            ev_path = cobj["source_closure"][0]["files"][0]["path"]
            entry = {
                "item_id": item["item_id"],
                "verdict": plant_verdict if item["kind"] == "plant" else "VERIFIED",
                "decisive_quote": "verbatim quote from source",
                "evidence_paths": [ev_path],
            }
            if override and item["item_id"] in override:
                entry.update(override[item["item_id"]])
            verdicts.append(entry)
        payload = {"schema_version": 1, "run_id": sample["run_id"], "batch_id": batch["batch_id"], "verdicts": verdicts}
        ev.atomic_json(vdir / f"{batch['batch_id']}.json", payload)


class EvidenceEvalTests(unittest.TestCase):
    _tpl_td: tempfile.TemporaryDirectory[str]
    _tpl_root: Path

    @classmethod
    def setUpClass(cls) -> None:
        cls._tpl_td = tempfile.TemporaryDirectory(prefix="wiki-ev-tpl-")
        cls._tpl_root = Path(cls._tpl_td.name) / "repo"
        _seed_evidence_repo(cls._tpl_root)

    @classmethod
    def tearDownClass(cls) -> None:
        cls._tpl_td.cleanup()

    def _clone(self) -> tuple[tempfile.TemporaryDirectory[str], Path]:
        td = tempfile.TemporaryDirectory(prefix="wiki-ev-case-")
        root = (Path(td.name) / "repo").resolve()
        shutil.copytree(self._tpl_root, root)
        return td, root

    def test_citation_extractor_qualifiers_and_malformed(self) -> None:
        self.assertEqual(ev.extract_evidence_source_slugs("Claim (00:12-00:34; source: [[src-a]])."), ["src-a"])
        self.assertEqual(ev.extract_evidence_source_slugs("Claim (2025-03-15, sources: [[src-a]], [[src-b#s|b]])."), ["src-a", "src-b"])
        with self.assertRaises(ev.EvidenceError):
            ev.extract_evidence_source_slugs("Broken (source: not-a-link).")

    def test_full_lifecycle_blind_plant_and_targeted_sample(self) -> None:
        td, root = self._clone()
        try:
            mf = ev.create_evidence_sample(root, "run-pass", 4)
            self.assertEqual(mf.population_count, 5)
            self.assertEqual(mf.selected_count, 4)
            sample = json.loads((mf.run_dir / "sample.json").read_text(encoding="utf-8"))
            plant = _make_plant(sample)
            ev.atomic_json(mf.run_dir / "plant.json", plant)

            plan = ev.publish_evidence_batches(root, mf.run_dir.relative_to(root), 2)
            self.assertEqual(plan.batch_count, 2)
            # Regression: plant and its source claim must be in different batches.
            batches = [json.loads(p.read_text(encoding="utf-8")) for p in sorted((mf.run_dir / "batches").glob("batch-*.json"))]
            plant_batch = next(b["batch_id"] for b in batches if any(i["kind"] == "plant" for i in b["items"]))
            src_batch = next(b["batch_id"] for b in batches if any(i["kind"] == "claim" and i["source_id"] == plant["source_claim_id"] for i in b["items"]))
            self.assertNotEqual(plant_batch, src_batch)
            # Verify prompt does not leak plant metadata.
            prompt_text = (mf.run_dir / "prompts" / f"{plant_batch}.md").read_text(encoding="utf-8")
            self.assertNotIn("plant", prompt_text.lower())

            _write_clean_verdicts(mf.run_dir, sample, plant)
            res = ev.validate_evidence_run(root, mf.run_dir.relative_to(root))
            self.assertEqual((res.status, res.structure, res.snapshot, res.review), ("PASSED", "VALID", "CURRENT", "CLEAR"))
            self.assertEqual(res.metrics.plant_verdict, "MISMATCH")  # type: ignore[union-attr]
            self.assertTrue((mf.run_dir / "validation.json").is_file())

            # Targeted sample scopes strictly to beta.md.
            tmf = ev.create_targeted_evidence_sample(root, "run-targeted", ["wiki/concepts/beta.md"])
            self.assertEqual(tmf.selected_count, 1)
        finally:
            td.cleanup()

    def test_self_citation_loophole_and_stray_verdict_file_rejected(self) -> None:
        td, root = self._clone()
        try:
            mf = ev.create_evidence_sample(root, "run-guards", 4)
            sample = json.loads((mf.run_dir / "sample.json").read_text(encoding="utf-8"))
            plant = _make_plant(sample)
            ev.atomic_json(mf.run_dir / "plant.json", plant)
            ev.publish_evidence_batches(root, mf.run_dir.relative_to(root), 2)
            b1 = json.loads((mf.run_dir / "batches/batch-01.json").read_text(encoding="utf-8"))
            first_claim = next(i for i in b1["items"] if i["kind"] == "claim")

            # Regression 1: citing ONLY the claim page itself (no source closure path) must fail.
            _write_clean_verdicts(mf.run_dir, sample, plant, override={first_claim["item_id"]: {"evidence_paths": [first_claim["path"]]}})
            res = ev.validate_run(root, mf.run_dir)
            self.assertEqual(res.status, "FAILED")
            self.assertTrue(any("at least one source closure file" in e for e in res.errors))

            # Regression 2: stray file in verdicts/ must fail.
            _write_clean_verdicts(mf.run_dir, sample, plant)
            _write(mf.run_dir / "verdicts/extra.json", "{}")
            res2 = ev.validate_run(root, mf.run_dir)
            self.assertEqual(res2.status, "FAILED")
            # Regression (S3): non-object JSON in plant.json raises EvidenceError, not AssertionError.
            bad_mf = ev.create_evidence_sample(root, "run-bad-plant", 2)
            _write(bad_mf.run_dir / "plant.json", "[]\n")
            with self.assertRaises(ev.EvidenceError):
                ev.publish_evidence_batches(root, bad_mf.run_dir.relative_to(root), 2)

            # Regression (S4): mutual cross-citation still forbids citing only the claim page itself.
            _write(root / "wiki/concepts/alpha.md", (root / "wiki/concepts/alpha.md").read_text(encoding="utf-8") + "- Cross-ref (source: [[beta]]).\n")
            _write(root / "wiki/concepts/beta.md", (root / "wiki/concepts/beta.md").read_text(encoding="utf-8") + "- Back-ref (source: [[alpha]]).\n")
            cmf = ev.create_targeted_evidence_sample(root, "run-cross", ["wiki/concepts/alpha.md"])
            csample = json.loads((cmf.run_dir / "sample.json").read_text(encoding="utf-8"))
            cplant = _make_plant(csample)
            ev.atomic_json(cmf.run_dir / "plant.json", cplant)
            ev.publish_evidence_batches(root, cmf.run_dir.relative_to(root), 2)
            cross_cid = next(c["claim_id"] for c in csample["claims"] if "beta" in c["cited_slugs"])
            cross_iid = next(
                i["item_id"]
                for bp in sorted((cmf.run_dir / "batches").glob("batch-*.json"))
                for i in json.loads(bp.read_text(encoding="utf-8"))["items"]
                if i["kind"] == "claim" and i["source_id"] == cross_cid
            )
            _write_clean_verdicts(cmf.run_dir, csample, cplant, override={cross_iid: {"evidence_paths": ["wiki/concepts/alpha.md"]}})
            res_cross = ev.validate_run(root, cmf.run_dir)
            self.assertEqual(res_cross.status, "FAILED")
            self.assertTrue(any("at least one source closure file" in e for e in res_cross.errors))
        finally:
            td.cleanup()

    def test_flagged_claim_missed_plant_and_stale_snapshot(self) -> None:
        td, root = self._clone()
        try:
            mf = ev.create_evidence_sample(root, "run-states", 4)
            sample = json.loads((mf.run_dir / "sample.json").read_text(encoding="utf-8"))
            plant = _make_plant(sample)
            ev.atomic_json(mf.run_dir / "plant.json", plant)
            ev.publish_evidence_batches(root, mf.run_dir.relative_to(root), 2)

            # Missed plant -> FAILED.
            _write_clean_verdicts(mf.run_dir, sample, plant, plant_verdict="VERIFIED")
            res_plant = ev.validate_run(root, mf.run_dir)
            self.assertEqual(res_plant.status, "FAILED")
            self.assertTrue(any("plant" in e for e in res_plant.errors))

            # Flagged claim (with caught plant) -> PASSED + FLAGGED.
            b1 = json.loads((mf.run_dir / "batches/batch-01.json").read_text(encoding="utf-8"))
            claim_item = next(i for i in b1["items"] if i["kind"] == "claim")
            _write_clean_verdicts(mf.run_dir, sample, plant, override={claim_item["item_id"]: {"verdict": "OVEREXTENDED"}})
            res_flag = ev.validate_run(root, mf.run_dir)
            self.assertEqual((res_flag.status, res_flag.review), ("PASSED", "FLAGGED"))
            self.assertEqual(res_flag.flagged_ids, (claim_item["source_id"],))

            # Regression (S1): same-length raw overwrite caught even when passing an in-memory provenance snapshot!
            from wiki_provenance import load_live_provenance_snapshot
            cached_prov = load_live_provenance_snapshot(root)
            raw_p = root / "raw/notes/src-a.md"
            orig_raw = raw_p.read_bytes()
            raw_p.write_bytes(b"X" * len(orig_raw))
            res_raw_stale = ev.validate_run(root, mf.run_dir, provenance=cached_prov)
            self.assertEqual((res_raw_stale.status, res_raw_stale.snapshot), ("STALE SNAPSHOT", "STALE"))
            raw_p.write_bytes(orig_raw)

            # Mutate claim file after sampling -> STALE SNAPSHOT.
            _write_clean_verdicts(mf.run_dir, sample, plant)
            p = root / "wiki/concepts/alpha.md"
            p.write_text(p.read_text(encoding="utf-8") + "\nTrailing edit.\n", encoding="utf-8")
            res_stale = ev.validate_run(root, mf.run_dir)
            self.assertEqual((res_stale.status, res_stale.snapshot), ("STALE SNAPSHOT", "STALE"))
        finally:
            td.cleanup()

    def test_path_safety_and_cli_smoke(self) -> None:
        td, root = self._clone()
        try:
            with self.assertRaises(ev.EvidenceError):
                ev.safe_run_dir(root, "../escape")
            with self.assertRaises(ev.EvidenceError):
                ev.create_evidence_sample(root, "bad/id", 2)

            proc = subprocess.run(
                [sys.executable, str(SCRIPTS_DIR / "wiki_evidence.py"), "sample", "--run-id", "cli-smoke", "--count", "2", "--repo-root", str(root)],
                capture_output=True, text=True, check=False,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertIn("sample.json", proc.stdout)
        finally:
            td.cleanup()


if __name__ == "__main__":
    raise SystemExit(run_unittest())
