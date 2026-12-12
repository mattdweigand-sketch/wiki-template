#!/usr/bin/env python3
"""Consolidated Tier-1 page/repo and Tier-2 signal lint eval suite."""

from __future__ import annotations

import json
import os
import unittest
from datetime import date, timedelta
from pathlib import Path

from eval_lib import git_run, run_unittest
from eval_lint_fixture import run_lint_case, sync_raw_manifest, write_text
from _durable_files import sha256_bytes
from _wiki_parse import canonical_authored_text
from wiki_lint_checks import (
    check_authority_metadata,
    check_confidence_restate,
    check_dates,
    check_related_labels,
    check_required_keys,
    check_source_refs,
    check_synthesis_not_cited,
    validate_stale_sweep_proof,
)
from wiki_lint_core import PageContext, source_repo_references


def _ctx(rel: str, text: str, *, valid: set[str] | None = None, sources: set[str] | None = None, root: Path | None = None) -> PageContext:
    p = Path("wiki") / rel
    return PageContext(p, text, valid or {"alpha", "beta", "gamma"}, sources or {"gamma"}, repo_root=root)


class LintTier1PageTests(unittest.TestCase):
    def test_baseline_fixture_clean(self) -> None:
        t1, t2 = run_lint_case(tier2=True)
        self.assertEqual(t1, [])
        self.assertEqual(t2["adjudication_dead"], [])
        self.assertEqual(t2["quote_mismatch"], [])

    def test_filename_and_folder_rules(self) -> None:
        def mutate(r: Path) -> None:
            p = r / "wiki/concepts/2026-06-01-BadName.md"
            p.write_text((r / "wiki/concepts/alpha.md").read_text())
            write_text(r / "wiki/index.md", (r / "wiki/index.md").read_text() + "| [2026-06-01-BadName.md](concepts/2026-06-01-BadName.md) | x |\n")
        t1, _ = run_lint_case(mutate)
        tags = {f[0] for f in t1}
        self.assertIn("filename", tags)

    def test_required_keys_and_agent_use_cases_bypass_regression(self) -> None:
        # Regression: agent_use_cases: [] # comment and "" must fail Tier-1!
        for bad_val in ("[] # none", '""', "\n  - ''", "\n  - \"\""):
            md = f"---\ntitle: X\ntype: concept\ncreated: 2026-06-01\nupdated: 2026-06-01\nsources: [gamma]\ntags: [t]\nconfidence: high\nagent_use_cases: {bad_val}\n---\n## Open questions\nNone\n"
            fails = check_required_keys(_ctx("concepts/x.md", md))
            self.assertTrue(any("agent_use_cases" in m for _, _, m in fails), f"missed bypass for {bad_val!r}")
        # Blank scalar rejected
        md_blank = "---\ntitle: ''\ntype: concept\ncreated: 2026-06-01\nupdated: 2026-06-01\nsources: [gamma]\ntags: [t]\nconfidence: high\nagent_use_cases: [ok]\n---\n"
        self.assertTrue(any("title" in m for _, _, m in check_required_keys(_ctx("concepts/x.md", md_blank))))

    def test_dates_and_quoted_whitespace(self) -> None:
        md = '---\ntitle: X\ntype: concept\ncreated: " 2026-06-01 "\nupdated: 2026-02-30\nsources: [gamma]\ntags: [t]\nconfidence: high\nagent_use_cases: [ok]\n---\n'
        fails = check_dates(_ctx("concepts/x.md", md))
        self.assertEqual(len(fails), 1)
        self.assertIn("updated", fails[0][2])

    def test_authority_metadata_rules(self) -> None:
        # Anchor missing
        md1 = "---\ntitle: X\ntype: concept\ncreated: 2026-06-01\nupdated: 2026-06-01\nsources: [gamma]\ntags: [t]\nconfidence: high\nagent_use_cases: [ok]\nauthority_ref: https://example.com\n---\n"
        self.assertTrue(any(k == "authority-kind-anchor" for k, _, _ in check_authority_metadata(_ctx("concepts/x.md", md1))))
        # Predictive without review_by
        md2 = "---\ntitle: X\ntype: concept\ncreated: 2026-06-01\nupdated: 2026-06-01\nsources: [gamma]\ntags: [t]\nconfidence: high\nagent_use_cases: [ok]\nauthority_kind: none\nauthority_freshness: predictive\n---\n"
        self.assertTrue(any(k == "predictive-review-enrollment" for k, _, _ in check_authority_metadata(_ctx("concepts/x.md", md2))))
        # Source page with non-immutable freshness
        md3 = "---\ntitle: X\ntype: source\nsource_type: article\ncreated: 2026-06-01\nupdated: 2026-06-01\nsources: [https://example.com]\ntags: [t]\nconfidence: high\nauthority_kind: external-url\nauthority_ref: https://example.com\nauthority_freshness: current-state\n---\n"
        self.assertTrue(any(k == "source-page-authority" for k, _, _ in check_authority_metadata(_ctx("sources/x.md", md3))))
        # Bad external URL
        md4 = "---\ntitle: X\ntype: concept\ncreated: 2026-06-01\nupdated: 2026-06-01\nsources: [gamma]\ntags: [t]\nconfidence: high\nagent_use_cases: [ok]\nauthority_kind: external-url\nauthority_ref: ftp://bad\n---\n"
        self.assertTrue(any(k == "authority-ref-shape" for k, _, _ in check_authority_metadata(_ctx("concepts/x.md", md4))))

    def test_source_refs_and_yaml_comment_regression(self) -> None:
        # Regression: trailing YAML comment on sources: must not poison slug!
        md = "---\ntitle: X\ntype: concept\ncreated: 2026-06-01\nupdated: 2026-06-01\nsources: [gamma] # primary\ntags: [t]\nconfidence: high\nagent_use_cases: [ok]\n---\n"
        self.assertEqual(check_source_refs(_ctx("concepts/x.md", md)), [])
        # Unsafe traversal rejected
        refs, errs = source_repo_references("raw/../secrets.txt")
        self.assertEqual(refs, [])
        self.assertTrue(errs)

    def test_synthesis_not_cited_aliases_regression(self) -> None:
        for body_cite in ("(source: [[synthesis]])", "(source: [[synthesis|ledger]])", "(source: [[synthesis#q]])"):
            md = f"---\ntitle: X\ntype: concept\ncreated: 2026-06-01\nupdated: 2026-06-01\nsources: [gamma]\ntags: [t]\nconfidence: high\nagent_use_cases: [ok]\n---\nFact {body_cite}\n"
            self.assertTrue(check_synthesis_not_cited(_ctx("concepts/x.md", md)), f"missed {body_cite}")
        md_fm = "---\ntitle: X\ntype: concept\ncreated: 2026-06-01\nupdated: 2026-06-01\nsources: [wiki/synthesis.md]\ntags: [t]\nconfidence: high\nagent_use_cases: [ok]\n---\n"
        self.assertTrue(check_synthesis_not_cited(_ctx("concepts/x.md", md_fm)))

    def test_related_labels_all_sections_regression(self) -> None:
        # Regression: second ## Related pages section must also be checked!
        md = "---\ntitle: X\ntype: concept\ncreated: 2026-06-01\nupdated: 2026-06-01\nsources: [gamma]\ntags: [t]\nconfidence: high\nagent_use_cases: [ok]\n---\n## Related pages\n- Supports: [[alpha]]\n## Related pages\n- Bogus: [[beta]]\n"
        fails = check_related_labels(_ctx("concepts/x.md", md))
        self.assertTrue(any("Bogus:" in m for _, _, m in fails))

    def test_confidence_restate_heading_regression(self) -> None:
        # Regression: prose mentioning "## Disagreement" inline must NOT satisfy contested heading check!
        md = "---\ntitle: X\ntype: concept\ncreated: 2026-06-01\nupdated: 2026-06-01\nsources: [gamma]\ntags: [t]\nconfidence: contested\nagent_use_cases: [ok]\n---\nLow confidence; inline mention of ## Disagreement.\n"
        fails = check_confidence_restate(_ctx("concepts/x.md", md))
        self.assertTrue(any("Disagreement" in m for _, _, m in fails))
        # Real heading passes regardless of case
        md_ok = "---\ntitle: X\ntype: concept\ncreated: 2026-06-01\nupdated: 2026-06-01\nsources: [gamma]\ntags: [t]\nconfidence: contested\nagent_use_cases: [ok]\n---\nContested confidence.\n## disagreement\nDetails.\n"
        self.assertEqual(check_confidence_restate(_ctx("concepts/x.md", md_ok)), [])

    def test_dangling_links_and_html_comment_masking(self) -> None:
        def mutate(r: Path) -> None:
            p = r / "wiki/concepts/alpha.md"
            p.write_text(p.read_text() + "\n<!-- [[commented-out-future]] -->\n[[real-missing]]\n")
        t1, _ = run_lint_case(mutate)
        dangling = [m for k, _, m in t1 if k == "dangling-link"]
        self.assertEqual(dangling, ["[[real-missing]] resolves to nothing"])


class LintTier1RepositoryTests(unittest.TestCase):
    def test_folder_structure_domain_config_and_symlink_guards(self) -> None:
        def mutate(r: Path) -> None:
            (r / "unexpected-dir").mkdir()
            (r / "deliverables/loose.txt").write_text("x")
            os.symlink("alpha.md", r / "wiki/evil-link.md")
            write_text(r / "wiki/domain.md", "---\nstatus: unconfigured\n---\n# Domain\n")
        t1, _ = run_lint_case(mutate)
        tags = {k for k, _, _ in t1}
        self.assertTrue({"repo-structure", "deliverables-structure", "wiki-structure", "entity-configuration"} <= tags)

    def test_raw_tracked_and_case_variant(self) -> None:
        def mutate(r: Path) -> None:
            write_text(r / "Raw/notes/secret.txt", "private")
            git_run(r, "add", "-f", "Raw/notes/secret.txt")
        t1, _ = run_lint_case(mutate, with_git=True)
        self.assertTrue(any(k == "raw-tracked" for k, _, _ in t1))

    def test_stray_tool_tags_and_meta_utf8(self) -> None:
        def mutate(r: Path) -> None:
            p = r / "wiki/concepts/alpha.md"
            p.write_text(p.read_text() + "\n</invoke>\n")
            (r / "wiki/glossary.md").write_bytes(b"\xff\xfe")
        t1, _ = run_lint_case(mutate)
        tags = {k for k, _, _ in t1}
        self.assertIn("stray-tag", tags)
        self.assertIn("meta-encoding", tags)

    def test_stale_sweep_proof_validation_and_fenced_decoy(self) -> None:
        # Both legacy (-n -i) and new literal (-n -i -F) forms are valid.
        self.assertIsNone(validate_stale_sweep_proof('Stale-text sweep: status=completed; commands=["rg -n -i -- \'foo\' wiki/"]; hit_count=0; pages_fixed=[]; historical_no_change_hits=[]'))
        self.assertIsNone(validate_stale_sweep_proof('Stale-text sweep: status=completed; commands=["rg -n -i -F -- \'foo(bar)\' wiki"]; hit_count=1; pages_fixed=["wiki/concepts/alpha.md"]; historical_no_change_hits=[]'))
        self.assertIsNone(validate_stale_sweep_proof('Stale-text sweep: status=not_applicable; reason="new source"'))
        self.assertIsNotNone(validate_stale_sweep_proof('Stale-text sweep: status=completed; commands=["grep foo wiki"]; hit_count=0; pages_fixed=[]; historical_no_change_hits=[]'))
        # Regression: fenced Stale-text sweep line in log.md must NOT satisfy Tier-1!
        def mutate(r: Path) -> None:
            write_text(
                r / "wiki/log.md",
                "# Log\n\n## [2026-07-10] ingest | Test\n```text\nStale-text sweep: status=not_applicable; reason=\"fenced\"\n```\n",
            )
        t1, _ = run_lint_case(mutate)
        self.assertTrue(any(k == "stale-sweep-proof" for k, _, _ in t1))

    def test_sourcing_queue_markers_and_adjudications_schema(self) -> None:
        def mutate(r: Path) -> None:
            write_text(r / "wiki/sourcing-queue.md", "<!-- lint:entity-count folder=concepts count=-1 -->\n<!-- lint:entity-counts folder=concepts count=5 -->\n")
            write_text(r / "wiki/_state/lint-adjudications.json", '{"unknown_key": []}\n')
            write_text(r / "_meta/raw-buckets.json", '{"description": "x", "buckets": {"Bad_Key": "y"}}\n')
        t1, _ = run_lint_case(mutate)
        tags = {k for k, _, _ in t1}
        self.assertTrue({"sourcing-queue-count-marker", "adjudication-file", "raw-buckets"} <= tags)

    def test_live_provenance_integration(self) -> None:
        def mutate(r: Path) -> None:
            write_text(r / "_meta/raw-buckets.json", '{"description":"buckets","buckets":{"notes":"notes"}}\n')
            (r / "raw/notes").mkdir(parents=True, exist_ok=True)
            write_text(r / "raw/notes/doc.md", "source content\n")
            write_text(
                r / "wiki/sources/gamma.md",
                "---\ntitle: Gamma\ntype: source\nsource_type: notes\ncreated: 2026-06-01\nupdated: 2026-06-01\nsources: [raw/notes/doc.md]\ntags: [t]\nconfidence: high\n---\nSummary.\n",
            )
            sync_raw_manifest(r, "gamma", "raw/notes/doc.md", commit=True)
        t1, _ = run_lint_case(mutate, with_git=True, provenance_view="live")
        self.assertEqual(t1, [])


class LintTier2SignalTests(unittest.TestCase):
    def test_orphans_unconsumed_and_adjudication_deadness(self) -> None:
        def mutate(r: Path) -> None:
            write_text(r / "wiki/concepts/lone.md", "---\ntitle: Lone\ntype: concept\ncreated: 2026-06-01\nupdated: 2026-06-01\nsources: [gamma]\ntags: [t]\nconfidence: low\nagent_use_cases: [ok]\n---\nLow confidence body.\n## Open questions\nNone.\n")
            write_text(r / "wiki/index.md", (r / "wiki/index.md").read_text() + "| [lone.md](concepts/lone.md) | lone |\n")
            write_text(r / "wiki/_state/lint-adjudications.json", json.dumps({
                "accepted_orphans": [{"page": "concepts/alpha.md", "reason": "dead entry", "date": "2026-06-01"}],
                "hub_pages": [{"page": "concepts/beta.md", "reason": "hub exempt from deadness", "date": "2026-06-01"}],
            }))
        t1, t2 = run_lint_case(mutate, tier2=True)
        self.assertEqual(t1, [])
        self.assertIn("concepts/lone.md", t2["orphans"])
        # alpha.md is not an orphan so its adjudication is dead; hub_pages beta.md is NOT dead.
        self.assertTrue(any("concepts/alpha.md" in s for s in t2["adjudication_dead"]))
        self.assertFalse(any("concepts/beta.md" in s for s in t2["adjudication_dead"]))

    def test_quote_mismatch_and_raw_directory_regression(self) -> None:
        # Regression: directory-backed raw sources must be walked for verbatim quotes!
        quote = "architecture must remain radically simple and fast over time"
        def mutate(r: Path) -> None:
            write_text(r / "_meta/raw-buckets.json", '{"description":"b","buckets":{"notes":"n"}}\n')
            write_text(r / "raw/notes/bundle/part1.md", f"Intro text: {quote} in practice.\n")
            write_text(r / "wiki/sources/gamma.md", "---\ntitle: Gamma\ntype: source\nsource_type: notes\ncreated: 2026-06-01\nupdated: 2026-06-01\nsources: [raw/notes/bundle/]\ntags: [t]\nconfidence: high\n---\nSummary only.\n")
            p = r / "wiki/concepts/alpha.md"
            p.write_text(p.read_text().replace(
                "## Open questions",
                f'"{quote}" (source: [[gamma]])\n"completely fabricated quote never written anywhere in source" (source: [[gamma]])\n\n## Open questions',
            ))
        t1, t2 = run_lint_case(mutate, tier2=True)
        self.assertEqual(t1, [])
        self.assertEqual(len(t2["quote_mismatch"]), 1)
        self.assertIn("fabricated", t2["quote_mismatch"][0])

    def test_recompile_candidate_and_digest_suppression(self) -> None:
        def mutate(r: Path) -> None:
            a = r / "wiki/concepts/alpha.md"
            a.write_text(a.read_text().replace("Alpha body text", "Alpha cites [[gamma]]. Body text"))
            g = r / "wiki/sources/gamma.md"
            g.write_text(g.read_text().replace("updated: 2026-06-01", "updated: 2026-08-01"))
        _, t2_open = run_lint_case(mutate, tier2=True)
        self.assertTrue(any("concepts/alpha.md" in x for x in t2_open["recompile_candidates"]))

        def mutate_adj(r: Path) -> None:
            mutate(r)
            c_sha = sha256_bytes(canonical_authored_text((r / "wiki/concepts/alpha.md").read_text()).encode("utf-8"))
            s_sha = sha256_bytes(canonical_authored_text((r / "wiki/sources/gamma.md").read_text()).encode("utf-8"))
            write_text(r / "wiki/_state/lint-adjudications.json", json.dumps({
                "reviewed_recompile_candidates": [{
                    "pair": ["concepts/alpha.md", "sources/gamma.md"],
                    "compiled_sha256": c_sha, "source_sha256": s_sha,
                    "reason": "no change needed", "date": "2026-08-02",
                }],
            }))
        t1, t2_sup = run_lint_case(mutate_adj, tier2=True)
        self.assertEqual(t1, [])
        self.assertFalse(any("concepts/alpha.md" in x for x in t2_sup["recompile_candidates"]))

    def test_meta_signals_drift_volatile_review_synthesis(self) -> None:
        past = (date.today() - timedelta(days=2)).isoformat()
        def mutate(r: Path) -> None:
            write_text(r / "wiki/sourcing-queue.md", "<!-- lint:entity-count folder=concepts count=99 -->\n")
            write_text(r / "wiki/glossary.md", "# Glossary\n\n### Live Thing\nThis is still pending confirmation.\n")
            a = r / "wiki/concepts/alpha.md"
            a.write_text(a.read_text().replace("confidence: medium\n", f"confidence: medium\nreview_by: {past}\n"))
            burst = "\n".join(f"## [2026-06-0{i}] ingest | Src {i}\n" for i in range(1, 10))
            write_text(r / "wiki/log.md", "# Log\n\n" + burst)
        t1, t2 = run_lint_case(mutate, tier2=True)
        self.assertEqual(t1, [])
        self.assertTrue(t2["sourcing_queue_count_drift"])
        self.assertTrue(t2["glossary_volatile_status"])
        self.assertTrue(t2["review_due"])
        self.assertTrue(t2["synthesis_due"])


if __name__ == "__main__":
    raise SystemExit(run_unittest())
