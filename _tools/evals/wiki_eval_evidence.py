#!/usr/bin/env python3
"""Behavior tests for _tools/wiki_evidence.py."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from eval_lib import init_git_repo, run_unittest
from _fs import sha256_bytes
import wiki_evidence as we
from wiki_provenance import load_live_provenance_snapshot


def _seed_repo(root: Path) -> None:
    (root / "raw/notes").mkdir(parents=True)
    raw_bytes = b"Alpha fact is 42.\nBeta fact is 99.\n"
    (root / "raw/notes/src.md").write_bytes(raw_bytes)
    (root / "_meta").mkdir(parents=True)
    (root / "_meta/schema.md").write_text("# Schema\n", encoding="utf-8")
    (root / "_meta/raw-buckets.json").write_text(
        json.dumps({"description": "b", "buckets": {"notes": "n"}}), encoding="utf-8"
    )
    (root / "wiki/_state").mkdir(parents=True)
    (root / "wiki/_state/raw-artifacts.json").write_text(
        json.dumps({
            "schema_version": 1,
            "artifacts": [{
                "captured_at": "2026-05-01",
                "source_slug": "src-one",
                "files": [{"path": "raw/notes/src.md", "size": len(raw_bytes), "sha256": sha256_bytes(raw_bytes)}],
            }],
        }),
        encoding="utf-8",
    )
    (root / "wiki/_maintenance").mkdir(parents=True)
    (root / "wiki/_maintenance/contradictions.md").write_text("# Contradictions\n\n## Open\n", encoding="utf-8")
    (root / "wiki/sources").mkdir(parents=True)
    (root / "wiki/concepts").mkdir(parents=True)
    (root / "wiki/sources/src-one.md").write_text(
        "---\ntitle: Src\ntype: source\nsource_type: notes\ncreated: 2026-05-01\nupdated: 2026-05-01\n"
        "sources: [raw/notes/src.md]\ntags: [t]\nconfidence: high\n---\nSummary.\n",
        encoding="utf-8",
    )
    (root / "wiki/concepts/c1.md").write_text(
        "---\ntitle: C1\ntype: concept\ncreated: 2026-05-01\nupdated: 2026-05-01\n"
        "sources: [src-one]\ntags: [t]\nconfidence: high\nagent_use_cases:\n  - test\n---\n"
        "Alpha is 42 (source: [[src-one]]).\n"
        "Beta follows convention (sources: [[src-one]], [[schema]], [[SCHEMA]], [[contradictions]]).\n\n"
        "## Related pages\n\n"
        "- Related: [[src-one]] (source: [[src-one]])\n",
        encoding="utf-8",
    )
    (root / ".gitignore").write_text("raw/*\n!raw/.gitkeep\ntmp/\n", encoding="utf-8")
    init_git_repo(root)


class EvidenceTests(unittest.TestCase):
    def _setup_run(
        self, root: Path, *, plant_verdict: str = "OVEREXTENDED", self_only: bool = False, use_cli_plant: bool = False
    ) -> Path:
        mf = we.create_evidence_sample(root, "20260501-120000", requested_count=25)
        sample = json.loads((mf.run_dir / "sample.json").read_text("utf-8"))
        self.assertEqual(len(sample["claims"]), 2)
        c0 = sample["claims"][0]
        run_rel = mf.run_dir.relative_to(root)
        if use_cli_plant:
            self.assertEqual(
                we.publish_evidence_batches(
                    root,
                    run_rel,
                    2,
                    plant_claim_id=c0["claim_id"],
                    plant_text="Fabricated overstated claim (source: [[src-one]]).",
                ),
                2,
            )
        else:
            (mf.run_dir / "plant.json").write_text(
                json.dumps({
                    "schema_version": 1,
                    "plant_id": "plant-01",
                    "source_claim_id": c0["claim_id"],
                    "path": c0["path"],
                    "line_number": c0["line_number"],
                    "cited_slugs": c0["cited_slugs"],
                    "text": "Fabricated overstated claim (source: [[src-one]]).\n",
                    "invalid_verdict": "VERIFIED",
                }),
                encoding="utf-8",
            )
            self.assertEqual(we.publish_evidence_batches(root, run_rel, 2), 2)
        vdir = mf.run_dir / "verdicts"
        vdir.mkdir()
        for bp in sorted((mf.run_dir / "batches").glob("batch-*.json")):
            b = json.loads(bp.read_text("utf-8"))
            verdicts = [
                {
                    "item_id": it["item_id"],
                    "verdict": plant_verdict if it["kind"] == "plant" else "VERIFIED",
                    "decisive_quote": "Alpha fact is 42.",
                    "evidence_paths": [it["path"]] if self_only else ["raw/notes/src.md"],
                }
                for it in b["items"]
            ]
            (vdir / bp.name).write_text(
                json.dumps({"schema_version": 1, "run_id": b["run_id"], "batch_id": b["batch_id"], "verdicts": verdicts}),
                encoding="utf-8",
            )
        return run_rel

    def test_valid_roundtrip_factory_rule_page_and_targeted_sample(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td).resolve()
            _seed_repo(root)
            run_rel = self._setup_run(root, use_cli_plant=True)
            # Verifier prompts normalize trailing newlines uniformly so plants cannot be distinguished by \n
            for pp in sorted((root / run_rel / "prompts").glob("batch-*.md")):
                text_body = pp.read_text("utf-8")
                assigned_blob = text_body.split("Assigned items:\n", 1)[1].split("\n\nRequired output shape:", 1)[0]
                for item in json.loads(assigned_blob):
                    self.assertFalse(item["text"].endswith(("\n", "\r")))
            res = we.validate_evidence_run(root, run_rel)
            self.assertEqual(res.status, "PASSED")
            assert res.metrics is not None
            self.assertEqual(res.metrics.sampled, 2)
            self.assertEqual(res.metrics.plant_verdict, "OVEREXTENDED")

            mf2 = we.create_evidence_sample(root, "20260501-120002", page_paths=["wiki/concepts/c1.md"])
            self.assertEqual(mf2.selected_count, 2)

            # Identical claim text without trailing newline or with whitespace-only diff must be rejected as plant
            sample2 = json.loads((mf2.run_dir / "sample.json").read_text("utf-8"))
            c0 = sample2["claims"][0]
            with self.assertRaises(we.EvidenceError):
                we.publish_evidence_batches(
                    root,
                    mf2.run_dir.relative_to(root),
                    2,
                    plant_claim_id=c0["claim_id"],
                    plant_text=c0["line_text"].rstrip("\r\n"),
                )
            with self.assertRaises(we.EvidenceError):
                we.publish_evidence_batches(
                    root,
                    mf2.run_dir.relative_to(root),
                    2,
                    plant_claim_id=c0["claim_id"],
                    plant_text="  " + c0["line_text"].replace(" ", "  "),
                )

            # Non-source page declaring annotated raw path resolves owner closure cleanly
            (root / "wiki/concepts/c2.md").write_text(
                "---\ntitle: C2\ntype: concept\ncreated: 2026-05-01\nupdated: 2026-05-01\n"
                'sources: ["raw/notes/src.md (original export)"]\ntags: [t]\nconfidence: high\nagent_use_cases:\n  - test\n---\n'
                "Note.\n",
                encoding="utf-8",
            )
            (root / "wiki/concepts/c3.md").write_text(
                "---\ntitle: C3\ntype: concept\ncreated: 2026-05-01\nupdated: 2026-05-01\n"
                "sources: [src-one]\ntags: [t]\nconfidence: high\nagent_use_cases:\n  - test\n---\n"
                "Follows C2 (source: [[c2]]).\n",
                encoding="utf-8",
            )
            mf3 = we.create_evidence_sample(root, "20260501-120003", page_paths=["wiki/concepts/c3.md"])
            sample3 = json.loads((mf3.run_dir / "sample.json").read_text("utf-8"))
            closure_paths = {m["path"] for m in sample3["claims"][0]["source_closure"][0]["files"]}
            self.assertIn("raw/notes/src.md", closure_paths)

    def test_missed_plant_bad_plant_schema_and_self_only_evidence_fail(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td).resolve()
            _seed_repo(root)
            run_rel = self._setup_run(root, plant_verdict="VERIFIED")
            res = we.validate_evidence_run(root, run_rel)
            self.assertEqual(res.status, "FAILED")
            self.assertTrue(any("plant" in e for e in res.errors))

            pp = root / run_rel / "plant.json"
            pobj = json.loads(pp.read_text("utf-8"))
            pobj["invalid_verdict"] = "MISMATCH"
            pp.write_text(json.dumps(pobj), encoding="utf-8")
            res_p = we.validate_evidence_run(root, run_rel)
            self.assertTrue(any("plant.json" in e for e in res_p.errors))

        with tempfile.TemporaryDirectory() as td:
            root = Path(td).resolve()
            _seed_repo(root)
            run_rel = self._setup_run(root, self_only=True)
            res = we.validate_evidence_run(root, run_rel)
            self.assertEqual(res.status, "FAILED")
            self.assertTrue(any("source closure file" in e for e in res.errors))

    def test_stale_file_tampered_prompt_empty_quote_malformed_json_and_missing_path(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td).resolve()
            _seed_repo(root)
            with self.assertRaises(we.EvidenceError):
                we.create_evidence_sample(root, "20260501-120001", page_paths=["wiki/concepts/c1.md", "wiki/concepts/typo.md"])

            run_rel = self._setup_run(root)
            (root / run_rel / "prompts/batch-01.md").write_text("tampered\n", encoding="utf-8")
            vp = root / run_rel / "verdicts/batch-01.json"
            vobj = json.loads(vp.read_text("utf-8"))
            vobj["run_id"] = "WRONG"
            vobj["verdicts"][0]["decisive_quote"] = ""
            vp.write_text(json.dumps(vobj), encoding="utf-8")
            res = we.validate_evidence_run(root, run_rel)
            self.assertEqual(res.status, "FAILED")
            self.assertTrue(any("prompt" in e for e in res.errors))
            self.assertTrue(any("decisive_quote" in e for e in res.errors))
            self.assertTrue(any("run_id" in e for e in res.errors))

            vp.write_text("{not json", encoding="utf-8")
            res_bad = we.validate_evidence_run(root, run_rel)
            self.assertEqual(res_bad.status, "FAILED")
            self.assertTrue((root / run_rel / "validation.json").is_file())

            (root / "wiki/concepts/c1.md").write_text("mutated\n", encoding="utf-8")
            stale_res = we.validate_evidence_run(root, run_rel)
            self.assertEqual(stale_res.status, "STALE SNAPSHOT")
            self.assertEqual(stale_res.review, "INCOMPLETE")

    def test_rejects_symlink_run_dir_and_path_traversal_in_snapshot(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            base = Path(td).resolve()
            root = base / "repo"
            root.mkdir()
            _seed_repo(root)
            outside = base / "outside"
            outside.mkdir()
            (outside / "secret.txt").write_bytes(b"secret\n")
            (root / "tmp/evidence-check").mkdir(parents=True)
            (root / "tmp/evidence-check/linked-run").symlink_to(outside)
            with self.assertRaises(we.EvidenceError):
                we.validate_evidence_run(root, Path("tmp/evidence-check/linked-run"))

            prov = load_live_provenance_snapshot(root)
            fake_sample = {
                "raw_manifest_sha256": prov.manifest_sha256,
                "claims": [{
                    "path": "../outside/secret.txt",
                    "file_sha256": sha256_bytes(b"secret\n"),
                    "line_number": 1,
                    "line_text": "secret\n",
                    "source_closure": [],
                }],
            }
            self.assertTrue(any("STALE SNAPSHOT" in s for s in we._check_snapshot(root, fake_sample)))


if __name__ == "__main__":
    raise SystemExit(run_unittest(__name__))
