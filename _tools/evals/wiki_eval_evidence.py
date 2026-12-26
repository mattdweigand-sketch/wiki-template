#!/usr/bin/env python3
"""Behavior tests for _tools/wiki_evidence.py."""

from __future__ import annotations

import contextlib
import io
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

    def test_check_all_chains_reports_each_fault_and_affected_claim(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td).resolve()
            _seed_repo(root)
            (root / "wiki/concepts/c2.md").write_text("Via another claim (source: [[c1]]).\n")
            (root / "wiki/_maintenance/contradictions.md").write_text(
                "# Contradictions\nBad (source: [[src-one]], extra).\nAlso (sources: [[absent]], [[missing]]).\n"
            )
            (root / "wiki/_maintenance/primer.md").write_text("Independent (source: [[src-one]], [[c1]]).\n")
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                self.assertEqual(we.main(["check", "--repo-root", str(root)]), 1)
            out = buf.getvalue()
            for label in ("contradictions.md:2", "contradictions.md:3", "absent", "missing", "primer.md:1", "c2.md:1"):
                self.assertIn(label, out)
            self.assertIn("claims=3", out)
            self.assertIn("affected=2", out)
            self.assertFalse((root / "tmp").exists())

    def test_historical_log_is_not_live_evidence(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td).resolve()
            _seed_repo(root)
            (root / "wiki/_maintenance/log.md").write_text("History (source: [[retired]]) and (source: verbal).\n")
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(we.check_evidence(root), 0)

    def test_source_references_must_reach_evidence(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td).resolve()
            _seed_repo(root)
            page = "wiki/concepts/c1.md"
            (root / page).write_text("Claim (source: [[first]]).\n")
            base = (root / "wiki/sources/src-one.md").read_text()
            first = root / "wiki/sources/first.md"
            second = root / "wiki/sources/second.md"
            for ref in ("first", "second", "unclassified text"):
                first.write_text(base.replace("raw/notes/src.md", ref))
                second.write_text(base.replace("raw/notes/src.md", "first"))
                buf = io.StringIO()
                with contextlib.redirect_stdout(buf):
                    self.assertEqual(we.check_evidence(root), 1)
                self.assertIn("affected=1", buf.getvalue())
                with self.assertRaises(we.EvidenceError):
                    we.create_evidence_sample(root, "invalid", page_paths=[page])
            first.write_text(base.replace("raw/notes/src.md", "second"))
            second.write_text(base.replace("raw/notes/src.md", "first, src-one"))
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(we.check_evidence(root), 0)
            self.assertEqual(we.create_evidence_sample(root, "valid", page_paths=[page]).selected_count, 1)
            second.write_text(base.replace("raw/notes/src.md", 'first, "web: https://example.com"'))
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(we.check_evidence(root), 0)
            self.assertEqual(we.create_evidence_sample(root, "external", page_paths=[page]).selected_count, 1)

    def test_web_source_snapshot_and_unregistered_raw(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td).resolve()
            _seed_repo(root)
            source = root / "wiki/sources/web-src.md"
            base = (root / "wiki/sources/src-one.md").read_text()
            source.write_text(base.replace("raw/notes/src.md", '"web: https://example.com"'))
            page = "wiki/concepts/c1.md"
            (root / page).write_text("Fact (source: [[web-src]]).\n")
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(we.check_evidence(root), 0)
            run = we.create_evidence_sample(root, "web", page_paths=[page])
            sample = json.loads((run.run_dir / "sample.json").read_text())
            closure = sample["claims"][0]["source_closure"][0]
            self.assertEqual(closure["source_sha256"], sha256_bytes(source.read_bytes()))
            self.assertEqual(closure["files"], [])
            self.assertEqual(we._check_snapshot(root, sample), [])
            source.write_text(base.replace("raw/notes/src.md", "src-one"))
            self.assertTrue(we._check_snapshot(root, sample))
            nested = we.create_evidence_sample(root, "nested", page_paths=[page])
            linked = json.loads((nested.run_dir / "sample.json").read_text())
            paths = {m["path"] for m in linked["claims"][0]["source_closure"][0]["files"]}
            self.assertEqual(paths, {"wiki/sources/src-one.md", "raw/notes/src.md"})
            source.write_text(base)
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(we.check_evidence(root), 1)
            with self.assertRaises(ValueError):
                we.create_evidence_sample(root, "unregistered", page_paths=[page])

    def test_registered_source_also_depends_on_other_sources(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td).resolve()
            _seed_repo(root)
            page = root / "wiki/sources/src-one.md"
            base = page.read_text()
            page.write_text(base.replace("src.md]", "src.md, extra]"))
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                self.assertEqual(we.check_evidence(root), 1)
            self.assertIn("affected=2", buf.getvalue())
            extra = root / "wiki/sources/extra.md"
            extra.write_text(base.replace("raw/notes/src.md", "https://example.com"))
            run = we.create_evidence_sample(root, "both", page_paths=["wiki/concepts/c1.md"])
            sample = json.loads((run.run_dir / "sample.json").read_text())
            self.assertFalse(we._check_snapshot(root, sample))
            extra.write_text(extra.read_text() + "Revision.\n")
            self.assertTrue(we._check_snapshot(root, sample))

    def test_damaged_file_does_not_report_zero_affected(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td).resolve()
            _seed_repo(root)
            (root / "raw/notes/src.md").write_text("Damaged.\n")
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                self.assertEqual(we.check_evidence(root), 1)
            self.assertIn("affected=2", buf.getvalue())

    def test_recheck_only_selected_current_citation_lines(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td).resolve()
            _seed_repo(root)
            page = "wiki/concepts/c1.md"
            line = next(i for i, s in enumerate((root / page).read_text().splitlines(), 1) if s.startswith("Alpha"))
            target = f"{page}:{line}"
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(we.main(["sample", "--repo-root", td, "--run-id", "fresh", "--line", target]), 0)
            sample = json.loads((root / "tmp/evidence-check/fresh/sample.json").read_text())
            self.assertEqual([c["line_number"] for c in sample["claims"]], [line])
            self.assertEqual(we._check_snapshot(root, sample), [])
            for bad in ([target, target], [target, f"{page}:1"], [f"{page}:999"], ["../outside.md:1"]):
                with self.assertRaises(we.EvidenceError):
                    we.create_evidence_sample(root, "bad", claim_lines=bad)
                self.assertFalse((root / "tmp/evidence-check/bad").exists())

    def test_review_freshness_is_read_only_and_advisory(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td).resolve()
            _seed_repo(root)
            run = self._setup_run(root)
            self.assertEqual(we.validate_evidence_run(root, run).status, "PASSED")
            record = root / run / "validation.json"
            original = record.read_bytes(), record.stat().st_mtime_ns

            def check() -> str:
                buf = io.StringIO()
                with contextlib.redirect_stdout(buf):
                    self.assertEqual(we.main(["check", "--repo-root", str(root)]), 0)
                self.assertEqual((record.read_bytes(), record.stat().st_mtime_ns), original)
                return buf.getvalue()

            self.assertIn("CURRENT", check())
            prompt = root / run / "prompts/batch-01.md"
            before = prompt.read_bytes()
            prompt.unlink()
            self.assertIn("INVALID", check())
            prompt.write_text("Invalid prompt.\n")
            self.assertIn("INVALID", check())
            batch = json.loads((root / run / "batches/batch-01.json").read_text())
            prompt.write_text(we.render_prompt(batch, legacy=True))
            self.assertIn("STALE", check())
            legacy = dict(json.loads(record.read_text()), snapshot="CURRENT", structure="VALID", diagnostics=None)
            record.write_text(json.dumps(legacy))
            original = record.read_bytes(), record.stat().st_mtime_ns
            self.assertIn("STALE", check())
            verdict = root / run / "verdicts/batch-01.json"
            prior = verdict.read_bytes()
            verdict.write_text("{}")
            self.assertIn("INVALID", check())
            verdict.write_bytes(prior)
            prompt.write_bytes(before)
            (root / "wiki/concepts/c1.md").write_text("Updated (source: [[src-one]]).\n")
            self.assertIn("STALE", check())
            (root / run / "sample.json").write_text("{invalid")
            self.assertIn("INVALID", check())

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

            page = root / "wiki/concepts/c1.md"
            before = page.read_text()
            page.write_text(before + "Updated.\n")
            self.assertEqual(dict(we._review_statuses(root))[run_rel.name], "INVALID")
            page.write_text(before)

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

    def test_table_row_citations_and_decisive_quote_verification(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td).resolve()
            _seed_repo(root)
            # Replace raw with timestamp-interrupted transcript text and update manifest + commit
            raw_bytes = b"Alpha [00:42] fact is 42.\nBeta fact is 99.\n"
            (root / "raw/notes/src.md").write_bytes(raw_bytes)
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
            c1 = root / "wiki/concepts/c1.md"
            c1.write_text(
                c1.read_text("utf-8").replace(
                    "## Related pages",
                    "| Field | Value | Source |\n|---|---|---|\n| Answer | 42 | [Src](../sources/src-one.md) |\n\n## Related pages",
                ),
                encoding="utf-8",
            )
            init_git_repo(root)

            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                self.assertEqual(we.check_evidence(root), 0)
            self.assertIn("claims=3", buf.getvalue())

            mf = we.create_evidence_sample(root, "20260501-130000", requested_count=25)
            sample = json.loads((mf.run_dir / "sample.json").read_text("utf-8"))
            self.assertEqual(len(sample["claims"]), 3)
            c0 = sample["claims"][0]
            run_rel = mf.run_dir.relative_to(root)
            we.publish_evidence_batches(
                root, run_rel, 2, plant_claim_id=c0["claim_id"], plant_text="Overstated claim (source: [[src-one]])."
            )
            vdir = mf.run_dir / "verdicts"
            vdir.mkdir()
            for bp in sorted((mf.run_dir / "batches").glob("batch-*.json")):
                b = json.loads(bp.read_text("utf-8"))
                verdicts = [
                    {
                        "item_id": it["item_id"],
                        "verdict": "OVEREXTENDED" if it["kind"] == "plant" else "VERIFIED",
                        "decisive_quote": "Alpha fact is 42.",
                        "evidence_paths": ["raw/notes/src.md"],
                    }
                    for it in b["items"]
                ]
                (vdir / bp.name).write_text(
                    json.dumps({"schema_version": 1, "run_id": b["run_id"], "batch_id": b["batch_id"], "verdicts": verdicts}),
                    encoding="utf-8",
                )
            # Timestamp-interrupted quote matches raw transcript cleanly
            res_ok = we.validate_evidence_run(root, run_rel)
            self.assertEqual(res_ok.status, "PASSED")
            self.assertEqual(res_ok.review, "CLEAR")

            # Fabricated decisive_quote must fail validation and never pass as CLEAR
            vp = vdir / "batch-01.json"
            vobj = json.loads(vp.read_text("utf-8"))
            vobj["verdicts"][0]["decisive_quote"] = "Completely invented quote never written in raw file"
            vp.write_text(json.dumps(vobj), encoding="utf-8")
            res_bad = we.validate_evidence_run(root, run_rel)
            self.assertEqual(res_bad.status, "FAILED")
            self.assertEqual(res_bad.review, "INCOMPLETE")
            self.assertTrue(any("decisive_quote not found" in e for e in res_bad.errors))

            # Quoting the claim page itself alongside a source path must also fail (S2 regression)
            vobj["verdicts"][0]["decisive_quote"] = "Beta follows convention"
            vobj["verdicts"][0]["evidence_paths"] = ["wiki/concepts/c1.md", "raw/notes/src.md"]
            vp.write_text(json.dumps(vobj), encoding="utf-8")
            res_self_quote = we.validate_evidence_run(root, run_rel)
            self.assertEqual(res_self_quote.status, "FAILED")
            self.assertEqual(res_self_quote.review, "INCOMPLETE")
            self.assertTrue(any("decisive_quote not found" in e for e in res_self_quote.errors))

    def test_binary_quote_tracking_and_unreadable_text_failure(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td).resolve()
            _seed_repo(root)
            pdf_bytes = b"%PDF-1.4\n1 0 obj\n<<>>\nendobj\n"
            corrupt_bytes = b"\xff\xfe\x00not utf8"
            (root / "raw/notes/scan.pdf").write_bytes(pdf_bytes)
            (root / "raw/notes/corrupt.txt").write_bytes(corrupt_bytes)
            raw_bytes = (root / "raw/notes/src.md").read_bytes()
            (root / "wiki/_state/raw-artifacts.json").write_text(
                json.dumps({
                    "schema_version": 1,
                    "artifacts": [{
                        "captured_at": "2026-05-01",
                        "source_slug": "src-one",
                        "files": [
                            {"path": "raw/notes/corrupt.txt", "size": len(corrupt_bytes), "sha256": sha256_bytes(corrupt_bytes)},
                            {"path": "raw/notes/scan.pdf", "size": len(pdf_bytes), "sha256": sha256_bytes(pdf_bytes)},
                            {"path": "raw/notes/src.md", "size": len(raw_bytes), "sha256": sha256_bytes(raw_bytes)},
                        ],
                    }],
                }),
                encoding="utf-8",
            )
            src_md = root / "wiki/sources/src-one.md"
            src_md.write_text(
                src_md.read_text("utf-8").replace(
                    "sources: [raw/notes/src.md]",
                    "sources: [raw/notes/corrupt.txt, raw/notes/scan.pdf, raw/notes/src.md]",
                ),
                encoding="utf-8",
            )
            init_git_repo(root)

            mf = we.create_evidence_sample(root, "20260501-140000", requested_count=25)
            sample = json.loads((mf.run_dir / "sample.json").read_text("utf-8"))
            c0 = sample["claims"][0]
            run_rel = mf.run_dir.relative_to(root)
            we.publish_evidence_batches(
                root, run_rel, 2, plant_claim_id=c0["claim_id"], plant_text="Overstated claim (source: [[src-one]])."
            )
            vdir = mf.run_dir / "verdicts"
            vdir.mkdir()
            for bp in sorted((mf.run_dir / "batches").glob("batch-*.json")):
                b = json.loads(bp.read_text("utf-8"))
                verdicts = [
                    {
                        "item_id": it["item_id"],
                        "verdict": "OVEREXTENDED" if it["kind"] == "plant" else "VERIFIED",
                        "decisive_quote": "Alpha fact is 42.",
                        "evidence_paths": ["raw/notes/src.md", "raw/notes/scan.pdf"],
                    }
                    for it in b["items"]
                ]
                (vdir / bp.name).write_text(
                    json.dumps({"schema_version": 1, "run_id": b["run_id"], "batch_id": b["batch_id"], "verdicts": verdicts}),
                    encoding="utf-8",
                )

            # Non-matching quote paired with a PDF must be counted and warned as unverified_quotes, not silently treated as verified
            vp = vdir / "batch-01.json"
            vobj = json.loads(vp.read_text("utf-8"))
            vobj["verdicts"][0]["decisive_quote"] = "Quote only present in binary PDF scan"
            vp.write_text(json.dumps(vobj), encoding="utf-8")
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc = we.main(["verify", "--run-dir", str(run_rel), "--repo-root", str(root)])
            self.assertEqual(rc, 0)
            self.assertIn("unverified_quotes=1", buf.getvalue())
            self.assertIn("could not be text-verified", buf.getvalue())
            saved = json.loads((mf.run_dir / "validation.json").read_text("utf-8"))
            self.assertEqual(saved["metrics"]["unverified_quotes"], 1)

            # Pre-change saved validation.json lacking metrics.unverified_quotes must still report CURRENT (CLEAR)
            del saved["metrics"]["unverified_quotes"]
            (mf.run_dir / "validation.json").write_text(json.dumps(saved, indent=2, sort_keys=True) + "\n", encoding="utf-8")
            self.assertEqual(list(we._review_statuses(root)), [("20260501-140000", "CURRENT (CLEAR)")])
            # Explicit mismatched unverified_quotes must still be rejected as INVALID
            saved["metrics"]["unverified_quotes"] = 0
            (mf.run_dir / "validation.json").write_text(json.dumps(saved, indent=2, sort_keys=True) + "\n", encoding="utf-8")
            self.assertEqual(list(we._review_statuses(root)), [("20260501-140000", "INVALID")])

            # Restore valid saved validation.json, then edit or remove raw evidence: prior review must become STALE, not INVALID
            saved["metrics"]["unverified_quotes"] = 1
            (mf.run_dir / "validation.json").write_text(json.dumps(saved, indent=2, sort_keys=True) + "\n", encoding="utf-8")
            self.assertEqual(list(we._review_statuses(root)), [("20260501-140000", "CURRENT (CLEAR)")])
            orig_raw = (root / "raw/notes/src.md").read_bytes()
            (root / "raw/notes/src.md").write_bytes(b"Reworded raw evidence without old quote.\n")
            self.assertEqual(list(we._review_statuses(root)), [("20260501-140000", "STALE")])
            (root / "raw/notes/src.md").unlink()
            self.assertEqual(list(we._review_statuses(root)), [("20260501-140000", "STALE")])
            (root / "raw/notes/src.md").write_bytes(orig_raw)
            self.assertEqual(list(we._review_statuses(root)), [("20260501-140000", "CURRENT (CLEAR)")])

            # Tampered unverified_quotes must stay INVALID when only the claim page drifts (evidence files untouched)
            orig_c1 = (root / "wiki/concepts/c1.md").read_bytes()
            (root / "wiki/concepts/c1.md").write_bytes(orig_c1 + b"\nExtra unrelated line.\n")
            for bad_uq in (0, 3):
                saved["metrics"]["unverified_quotes"] = bad_uq
                (mf.run_dir / "validation.json").write_text(json.dumps(saved, indent=2, sort_keys=True) + "\n", encoding="utf-8")
                self.assertEqual(list(we._review_statuses(root)), [("20260501-140000", "INVALID")])
            saved["metrics"]["unverified_quotes"] = 1
            (mf.run_dir / "validation.json").write_text(json.dumps(saved, indent=2, sort_keys=True) + "\n", encoding="utf-8")
            self.assertEqual(list(we._review_statuses(root)), [("20260501-140000", "STALE")])
            (root / "wiki/concepts/c1.md").write_bytes(orig_c1)

            # Corrupt non-UTF-8 text file cited alongside a PDF must fail verification instead of returning True
            vobj["verdicts"][0]["evidence_paths"] = ["raw/notes/corrupt.txt", "raw/notes/scan.pdf"]
            vp.write_text(json.dumps(vobj), encoding="utf-8")
            res_corrupt = we.validate_evidence_run(root, run_rel)
            self.assertEqual(res_corrupt.status, "FAILED")
            self.assertTrue(any("unreadable or non-UTF-8 text" in e for e in res_corrupt.errors))

    def test_decisive_quote_word_boundaries_signs_and_entity_citation_loops(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td).resolve()
            _seed_repo(root)
            raw_bytes = b"The actual fee is $10 on page one.\nNet change was -$25 on page two.\nGrowth was 10%-20%.\n"
            (root / "raw/notes/src.md").write_bytes(raw_bytes)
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
            init_git_repo(root)

            mf = we.create_evidence_sample(root, "20260501-150000", requested_count=25)
            sample = json.loads((mf.run_dir / "sample.json").read_text("utf-8"))
            c0 = sample["claims"][0]
            run_rel = mf.run_dir.relative_to(root)
            we.publish_evidence_batches(
                root, run_rel, 2, plant_claim_id=c0["claim_id"], plant_text="Overstated fee claim (source: [[src-one]])."
            )
            vdir = mf.run_dir / "verdicts"
            vdir.mkdir()
            for bp in sorted((mf.run_dir / "batches").glob("batch-*.json")):
                b = json.loads(bp.read_text("utf-8"))
                verdicts = [
                    {
                        "item_id": it["item_id"],
                        "verdict": "OVEREXTENDED" if it["kind"] == "plant" else "VERIFIED",
                        "decisive_quote": "actual fee ... $10",
                        "evidence_paths": ["raw/notes/src.md"],
                    }
                    for it in b["items"]
                ]
                (vdir / bp.name).write_text(
                    json.dumps({"schema_version": 1, "run_id": b["run_id"], "batch_id": b["batch_id"], "verdicts": verdicts}),
                    encoding="utf-8",
                )
            self.assertEqual(we.validate_evidence_run(root, run_rel).status, "PASSED")
            vp = vdir / "batch-01.json"
            vobj = json.loads(vp.read_text("utf-8"))
            vobj["verdicts"][0]["decisive_quote"] = "Net change was -$25"
            vp.write_text(json.dumps(vobj), encoding="utf-8")
            self.assertEqual(we.validate_evidence_run(root, run_rel).status, "PASSED")
            vobj["verdicts"][0]["decisive_quote"] = "20%"
            vp.write_text(json.dumps(vobj), encoding="utf-8")
            self.assertEqual(we.validate_evidence_run(root, run_rel).status, "PASSED")

            for bad_quote in (
                "$999 ... on page one",
                "0 on page one",
                "-$10 on page one",
                "+$25 on page two",
                "-20%",
                "never ... on page one",
                "[never] ... on page one",
            ):
                with self.subTest(bad_quote=bad_quote):
                    vobj["verdicts"][0]["decisive_quote"] = bad_quote
                    vp.write_text(json.dumps(vobj), encoding="utf-8")
                    res = we.validate_evidence_run(root, run_rel)
                    self.assertEqual(res.status, "FAILED")
                    self.assertTrue(any("decisive_quote not found" in e for e in res.errors))

            (root / "wiki/concepts/loop-a.md").write_text(
                "---\ntitle: Loop A\ntype: concept\ncreated: 2026-05-01\nupdated: 2026-05-01\n"
                "sources: []\ntags: [t]\nconfidence: high\nagent_use_cases: [x]\n---\n\n"
                "# Loop A\n\nClaim A (source: [Loop B](loop-b.md)).\n",
                encoding="utf-8",
            )
            (root / "wiki/concepts/loop-b.md").write_text(
                "---\ntitle: Loop B\ntype: concept\ncreated: 2026-05-01\nupdated: 2026-05-01\n"
                "sources: []\ntags: [t]\nconfidence: high\nagent_use_cases: [x]\n---\n\n"
                "# Loop B\n\nClaim B (source: [Loop A](loop-a.md)).\n",
                encoding="utf-8",
            )
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc_loop = we.check_evidence(root)
            self.assertEqual(rc_loop, 1)
            self.assertIn("no independent evidence for cited page", buf.getvalue())

            with self.assertRaisesRegex(we.EvidenceError, "no independent evidence for cited page"):
                we.create_evidence_sample(root, "20260501-160000", page_paths=["wiki/concepts/loop-a.md"])

            (root / "wiki/concepts/loop-a.md").write_text(
                "---\ntitle: Loop A\ntype: concept\ncreated: 2026-05-01\nupdated: 2026-05-01\n"
                "sources: [loop-b]\ntags: [t]\nconfidence: high\nagent_use_cases: [x]\n---\n\n# Loop A\n\nBody.\n",
                encoding="utf-8",
            )
            (root / "wiki/concepts/loop-b.md").write_text(
                "---\ntitle: Loop B\ntype: concept\ncreated: 2026-05-01\nupdated: 2026-05-01\n"
                "sources: [loop-a]\ntags: [t]\nconfidence: high\nagent_use_cases: [x]\n---\n\n# Loop B\n\nBody.\n",
                encoding="utf-8",
            )
            (root / "wiki/overview.md").write_text(
                "# Overview\n\nSummary (source: [Loop A](concepts/loop-a.md)).\n", encoding="utf-8"
            )
            buf_meta = io.StringIO()
            with contextlib.redirect_stdout(buf_meta):
                rc_meta_loop = we.check_evidence(root)
            self.assertEqual(rc_meta_loop, 1)
            self.assertIn("no independent evidence for cited page", buf_meta.getvalue())


if __name__ == "__main__":
    raise SystemExit(run_unittest(__name__))
