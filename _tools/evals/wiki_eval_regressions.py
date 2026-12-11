#!/usr/bin/env python3
"""Stdlib unittest regression suite for Tier-1 engine bug fixes (B1-B10) and shared helpers."""

from __future__ import annotations

import json
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest import mock

import eval_lib  # noqa: F401  (bootstraps _tools/ onto sys.path)

import _durable_files
import _evidence_fidelity  # noqa: F401
import _strict_json
import _wiki_parse
import capture_ledger
import restore_wiki
import review_due
import test_proof
import wiki_backup_receipt
import wiki_lint_contract
import wiki_lint_page_checks
import wiki_lint_repository_checks
import wiki_lint_tier1
import wiki_lookup
import wiki_provenance


class EngineRegressionTests(unittest.TestCase):
    def test_b1_backup_receipt_main_handles_value_error_without_name_error(self) -> None:
        rc = wiki_backup_receipt.main(["--max-age-days", "-1"])
        self.assertEqual(rc, 2)

    def test_b2_capture_ledger_accepts_custom_live_policy_trigger(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "_meta").mkdir(parents=True)
            (root / "_meta" / "capture-policy.json").write_text(
                json.dumps(
                    {
                        "schema_version": 1,
                        "description": "test",
                        "minimum_analysis_words": 301,
                        "minimum_synthesized_pages": 2,
                        "promotion_triggers": ["custom_trigger"],
                    }
                ),
                encoding="utf-8",
            )
            record = capture_ledger.capture_application_record(
                authorization_digest="a" * 64,
                capture_boundary="artifact-promotion",
                purpose="test",
                qualification={
                    "synthesized_pages": 0,
                    "life_context": False,
                    "triggers": ["custom_trigger"],
                    "reviewed_synthesis": False,
                },
                primary_destination="wiki/concepts/x.md",
                editable_scope=["wiki/concepts/x.md"],
                targets=[
                    {
                        "path": "wiki/concepts/x.md",
                        "preimage_sha256": None,
                        "preimage_mode": None,
                        "postimage_sha256": "b" * 64,
                        "postimage_mode": 0o644,
                    }
                ],
            )
            self.assertEqual(capture_ledger.validate_capture_application(record, repo_root=root), [])

    def test_b3_provenance_source_raw_paths_ignores_http_urls_with_raw_segment(self) -> None:
        fm_text = (
            "---\n"
            "type: source\n"
            "sources:\n"
            '  - "https://github.com/org/repo/raw/main/file.txt"\n'
            "---\nBody\n"
        )
        paths, issues = wiki_provenance._source_raw_paths(
            fm_text.encode("utf-8"), "wiki/sources/test.md", set()
        )
        self.assertEqual(paths, set())
        self.assertEqual(issues, [])

    def test_b4_review_due_parses_inline_commented_review_by(self) -> None:
        fm, _ = _wiki_parse.split_frontmatter("---\nreview_by: 2026-01-01 # check\n---\n")
        parsed_date, invalid = review_due.parse_review_by(fm)
        self.assertEqual(parsed_date, date(2026, 1, 1))
        self.assertIsNone(invalid)

    def test_b7_check_open_questions_ignores_fenced_heading(self) -> None:
        text = (
            "---\ntitle: T\ntype: concept\ncreated: 2026-01-01\nupdated: 2026-01-01\n"
            "sources: []\ntags: [a]\nconfidence: medium\nagent_use_cases:\n  - test\n---\n"
            "```md\n## Open questions\n```\n"
        )
        parsed = _wiki_parse.ParsedPage(Path("wiki/concepts/t.md"), text)
        ctx = wiki_lint_contract.PageContext(
            Path("wiki/concepts/t.md"),
            text,
            valid_slugs={"t"},
            source_slugs=set(),
            parsed=parsed,
        )
        self.assertEqual(len(wiki_lint_page_checks.check_open_questions(ctx)), 1)

    def test_b7_check_stray_tool_tags_ignores_fenced_example(self) -> None:
        text = "# Doc\n\n```xml\n</invoke>\n```\n"
        p = Path("wiki/concepts/example.md")
        parsed = _wiki_parse.ParsedPage(p, text)
        fails = wiki_lint_repository_checks.check_stray_tool_tags(
            parsed_pages={p: parsed}, meta_texts={}
        )
        self.assertEqual(fails, [])

    def test_b7_parse_index_targets_ignores_fenced_links(self) -> None:
        index_text = "# Index\n\n```md\n[Fake](concepts/fake.md)\n```\n| [Real](concepts/real.md) | ok |\n"
        seen, dups, errs = wiki_lint_tier1.parse_index_targets(meta_texts={"index": index_text})
        self.assertEqual(seen, {"concepts/real.md"})
        self.assertEqual(dups, [])
        self.assertEqual(errs, [])

    def test_b9_restore_rmtree_writable_removes_readonly_nested_dir(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            staged = Path(td) / "staged"
            locked = staged / "readonly-dir"
            locked.mkdir(parents=True)
            (locked / "secret.txt").write_text("private", encoding="utf-8")
            locked.chmod(0o500)
            staged.chmod(0o500)
            restore_wiki._rmtree_writable(staged)
            self.assertFalse(staged.exists())

    def test_b10_lookup_index_headings_only_skips_catalog_rows(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "wiki").mkdir()
            (root / "wiki" / "index.md").write_text(
                "# Index\n\n## Concepts\n| [Missing](concepts/missing.md) | desc |\n",
                encoding="utf-8",
            )
            with mock.patch.object(wiki_lookup, "_catalog_rows", side_effect=AssertionError("should not resolve")):
                out = wiki_lookup.lookup_wiki_index(root)
            self.assertIn("## Concepts", out)

    def test_b10_lookup_glossary_uses_matching_excerpt_past_500_chars(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "wiki").mkdir()
            filler = "word " * 140
            (root / "wiki" / "glossary.md").write_text(
                f"# Glossary\n\n## Terms\n\n### LongTerm\n{filler}needleterm end.\n",
                encoding="utf-8",
            )
            out = wiki_lookup.lookup_wiki_glossary(root, query="needleterm")
            self.assertIn("needleterm", out)
            heading_plus_body = wiki_lookup.lookup_wiki_glossary(root, query="longterm needleterm")
            self.assertIn("needleterm", heading_plus_body)
            self.assertNotIn("[some query terms omitted; open source line]", heading_plus_body)
            heading_only = wiki_lookup.lookup_wiki_glossary(root, query="longterm")
            self.assertIn("LongTerm", heading_only)
            self.assertIn("[excerpt truncated]", heading_only)
            self.assertNotIn("[some query terms omitted; open source line]", heading_only)

    def test_retired_adjudication_keys_allowed_only_on_restored_tree(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            adj_path = root / "wiki" / "_state" / "lint-adjudications.json"
            adj_path.parent.mkdir(parents=True)
            valid_payload = {
                "reviewed_status_drift": [
                    {"pair": ["concepts/a.md", "sources/b.md"], "date": "2026-08-22", "reason": "legacy"}
                ],
                "reviewed_home_record_isolation": [
                    {"page": "concepts/a.md", "date": "2026-08-22", "reason": "legacy"}
                ],
                "reviewed_authority_missing": [
                    {"page": "concepts/a.md", "date": "2026-08-22", "reason": "legacy"}
                ],
            }
            adj_path.write_text(json.dumps(valid_payload), encoding="utf-8")
            with mock.patch.object(wiki_lint_repository_checks, "ADJUDICATIONS_PATH", adj_path):
                _, live_err = wiki_lint_repository_checks.read_adjudications(restored_tree=False)
                self.assertIsNotNone(live_err)
                self.assertIn("unknown top-level category key(s)", live_err or "")
                parsed, restored_err = wiki_lint_repository_checks.read_adjudications(restored_tree=True)
                self.assertIsNone(restored_err)
                self.assertIn("reviewed_status_drift", parsed)
            bad_pair = {"reviewed_status_drift": [{"pair": ["only-one.md"], "date": "2026-08-22", "reason": "bad"}]}
            adj_path.write_text(json.dumps(bad_pair), encoding="utf-8")
            with mock.patch.object(wiki_lint_repository_checks, "ADJUDICATIONS_PATH", adj_path):
                _, bad_pair_err = wiki_lint_repository_checks.read_adjudications(restored_tree=True)
                self.assertIsNotNone(bad_pair_err)
                self.assertIn("two-item string 'pair'", bad_pair_err or "")
            bad_page = {"reviewed_home_record_isolation": [{"date": "2026-08-22", "reason": "bad"}]}
            adj_path.write_text(json.dumps(bad_page), encoding="utf-8")
            with mock.patch.object(wiki_lint_repository_checks, "ADJUDICATIONS_PATH", adj_path):
                _, bad_page_err = wiki_lint_repository_checks.read_adjudications(restored_tree=True)
                self.assertIsNotNone(bad_page_err)
                self.assertIn("string 'page'", bad_page_err or "")

    def test_b10_test_proof_main_catches_proof_error(self) -> None:
        rc = test_proof.main(["status", "deadbeefdeadbeefdeadbeefdeadbeefdeadbeef"])
        self.assertEqual(rc, 1)

    def test_shared_strict_json_and_durable_helpers(self) -> None:
        self.assertTrue(_durable_files.is_strict_int(3))
        self.assertFalse(_durable_files.is_strict_int(True))
        self.assertTrue(bool(_durable_files.SHA256_RE.fullmatch("a" * 64)))
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "sample.json"
            p.write_text('{"a": 1, "b": 2}\n', encoding="utf-8")
            self.assertEqual(_strict_json.load_strict_json(p), {"a": 1, "b": 2})
            self.assertEqual(
                _durable_files.sha256_file(p),
                _durable_files.sha256_bytes(p.read_bytes()),
            )
            dup = Path(td) / "dup.json"
            dup.write_text('{"a": 1, "a": 2}\n', encoding="utf-8")
            with self.assertRaises(_strict_json.DuplicateJsonKeyError):
                _strict_json.load_strict_json(dup)

    def test_provenance_pre_commit_cli_runs_live_and_staged(self) -> None:
        with (
            mock.patch.object(wiki_provenance, "validate_live_provenance", return_value=()) as m_live,
            mock.patch.object(wiki_provenance, "validate_staged_provenance", return_value=()) as m_staged,
        ):
            rc = wiki_provenance.main(["pre-commit"])
        self.assertEqual(rc, 0)
        m_live.assert_called_once()
        m_staged.assert_called_once()


if __name__ == "__main__":
    unittest.main(verbosity=2)
