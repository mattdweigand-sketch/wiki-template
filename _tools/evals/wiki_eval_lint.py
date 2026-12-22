#!/usr/bin/env python3
"""Behavior tests for lint.py (Tier 1) and lint_signals.py (Tier 2)."""

from __future__ import annotations

import json
import shutil
import tempfile
import unittest
from pathlib import Path

from eval_lib import REPO_ROOT, git_run, init_git_repo, run_unittest
from _fs import sha256_bytes
from _wiki_parse import ParsedPage, get_entity_pages
import lint
import lint_signals
import wiki_provenance


def _write(root: Path, rel: str, text: str) -> Path:
    p = root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")
    return p


def _make_mini_wiki(root: Path) -> None:
    _write(root, "AGENTS.md", "# Agents\n\n## Trust boundary\n\nSee [ingest](workflows/ingest.md#step-1--read).\n")
    _write(root, "README.md", "# Readme\n")
    _write(root, "LICENSE", "MIT\n")
    _write(root, "workflows/ingest.md", "# Ingest\n\n## Step 1 — Read\n")
    _write(
        root,
        ".agents/skills/wiki-ingest/SKILL.md",
        '---\nname: wiki-ingest\ndescription: "Ingest"\n---\nFollow `AGENTS.md` and `workflows/ingest.md`.\n',
    )
    (root / "_meta").mkdir(parents=True, exist_ok=True)
    for reg in ("entity-catalog.json", "schema-vocabularies.json"):
        shutil.copy2(REPO_ROOT / "_meta" / reg, root / "_meta" / reg)
    _write(root, "_meta/schema.md", "# Schema\nSee [ingest](../workflows/ingest.md#step-1--read).\n")
    _write(root, "_templates/entity.md", "---\ntitle: Template\n---\n# Template\n")
    _write(root, "_meta/raw-buckets.json", json.dumps({"description": "b", "buckets": {"notes": "n"}}))
    _write(root, "wiki/_state/lint-adjudications.json", json.dumps({"accepted_orphans": []}))
    _write(root, "wiki/_maintenance/domain.md", "---\nstatus: configured\n---\n# Domain\n")
    raw_bytes = b"The exact quoted sentence from the raw source file appears verbatim here.\n"
    (root / "raw/notes").mkdir(parents=True, exist_ok=True)
    _write(root, "raw/notes/.gitkeep", "")
    (root / "raw/notes/sample.md").write_bytes(raw_bytes)
    _write(
        root,
        "wiki/_state/raw-artifacts.json",
        json.dumps({
            "schema_version": 1,
            "artifacts": [{
                "captured_at": "2026-05-01",
                "source_slug": "sample-source",
                "files": [{"path": "raw/notes/sample.md", "size": len(raw_bytes), "sha256": sha256_bytes(raw_bytes)}],
            }],
        }),
    )
    _write(
        root,
        "wiki/sources/sample-source.md",
        "---\n"
        "title: Sample Source\ntype: source\nsource_type: notes\ncreated: 2026-05-01\nupdated: 2026-06-10\n"
        "sources: [raw/notes/sample.md]\ntags: [test]\nconfidence: high\n---\n\n"
        "# Sample Source\n\n"
        "A detailed summary of the raw sample source file containing enough prose words to exceed the thin page threshold cleanly "
        "while referencing the concept page [Alpha Concept](../concepts/alpha-concept.md) and rule page [Wiki Schema](../../_meta/schema.md) so neither page is orphaned.\n"
        + ("Extra factual context for testing. " * 15) + "\n",
    )
    _write(
        root,
        "wiki/concepts/alpha-concept.md",
        "---\n"
        "title: Alpha Concept\ntype: concept\ncreated: 2026-05-01\nupdated: 2026-05-15\n"
        "sources: [sample-source]\ntags: [test]\nconfidence: high\nagent_use_cases:\n  - testing\n---\n\n"
        "# Alpha Concept\n\n"
        'Alpha states "The exact quoted sentence from the raw source file appears verbatim here" (source: [Sample Source](../sources/sample-source.md)).\n'
        + ("Additional grounded explanation to stay well above eighty words. " * 12) + "\n\n"
        "## Open questions / gaps\n\n- None.\n\n"
        "## Related pages\n\n- Derived from: [Sample Source](../sources/sample-source.md)\n",
    )
    _write(
        root,
        "wiki/index.md",
        "# Index\n\n| File | Summary |\n|---|---|\n"
        "| [alpha-concept.md](concepts/alpha-concept.md) | Alpha |\n"
        "| [sample-source.md](sources/sample-source.md) | Sample |\n",
    )
    _write(root, "wiki/_maintenance/log.md", "# Log\n\n## [2026-05-01] ingest | Sample\nDone.\n")
    _write(root, "wiki/overview.md", "# Overview\n\n- [Alpha](concepts/alpha-concept.md)\n")
    _write(root, "wiki/glossary.md", "# Glossary\n\n### Term\nStable definition.\n")


class LintTests(unittest.TestCase):
    def _run_in(
        self, root: Path, *, provenance_view: str = "none", preloaded: bool = False
    ) -> tuple[lint.LintFailures, dict[str, list[str]]]:
        before_cwd = Path.cwd()
        pre = {p: ParsedPage(p, p.read_text("utf-8")) for p in get_entity_pages(root / "wiki")} if preloaded else None
        t1, parsed, meta = lint.run_tier1_lint(repo_root=root, provenance_view=provenance_view, parsed_pages=pre)
        t2, _ = lint_signals.run_tier2_lint(
            sorted(parsed),
            lint.load_adjudications(parsed, repo_root=root),
            repo_root=root,
            parsed_pages=parsed,
            meta_texts=meta,
        )
        self.assertEqual(Path.cwd(), before_cwd)
        return t1, t2

    def test_optional_benchmark_path_in_fresh_clone(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td).resolve()
            _make_mini_wiki(root)
            for name in ("ask", "maintain"):
                _write(root, f"workflows/{name}.md", "Optional `_meta/lookup-benchmark.json`.\n")
            self.assertEqual(lint._check_workflow_links(root), [])
            _write(root, "workflows/ask.md", "Read `_meta/lookup-benchmarks.json`.\n")
            self.assertIn(("stale-path", "workflows/ask.md", "line 1: _meta/lookup-benchmarks.json"), lint._check_workflow_links(root))

    def test_stale_operational_paths(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td).resolve()
            _make_mini_wiki(root)
            _write(root, "README.md", "Use `wiki/log.md` and CONTEXT.md.\n")
            _write(root, "workflows/ask.md", "Read workflows/research/CONTEXT.md and `_tools/old.py`.\n")
            _write(root, "wiki/_maintenance/domain.md", "---\nstatus: configured\n---\n# Domain\nRead `wiki/_maintenance/log.md`.\n")
            _write(root, "wiki/_archive/history.md", "Formerly `wiki/log.md`.\n")
            _write(root, "wiki/_maintenance/log.md", "Formerly `wiki/log.md`.\n")
            _write(root, "wiki/_maintenance/synthesis.md", "Formerly `wiki/primer.md`.\n")
            fails = lint.run_tier1_lint(repo_root=root)[0]
            self.assertEqual(
                sorted((doc, msg) for code, doc, msg in fails if code == "stale-path"),
                [
                    ("README.md", "line 1: CONTEXT.md"),
                    ("README.md", "line 1: wiki/log.md"),
                    ("workflows/ask.md", "line 1: _tools/old.py"),
                    ("workflows/ask.md", "line 1: workflows/research/CONTEXT.md"),
                ],
            )
            restored = lint.run_tier1_lint(repo_root=root, provenance_view="restored")[0]
            self.assertFalse(any(code == "stale-path" for code, _, _ in restored))

    def test_meta_citation_syntax_checks_visible_prose_only(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td).resolve()
            _make_mini_wiki(root)
            _write(root, "wiki/_maintenance/contradictions.md",
                   "# Contradictions\n## Open\nClaim (source: [[sample-source]], qualifier).\n"
                   + "Code \x60(source: hidden)\x60.\n<!-- (source: ignored) -->\n")
            _write(root, "wiki/_maintenance/log.md", "# Log\n\n## [2026-05-01] ingest | Sample\nOld (source: verbal).\n")
            index = root / "wiki/index.md"
            index.write_text(index.read_text().replace("Alpha |", "Alpha (source: truncated |"))
            failures = lint.run_tier1_lint(repo_root=root)[0]
            self.assertEqual([f for f in failures if f[0] == "citation-tag"], [
                ("citation-tag", "_maintenance/contradictions.md", "line 3: malformed explicit source citation")
            ])
            restored = lint.run_tier1_lint(repo_root=root, provenance_view="restored")[0]
            self.assertFalse(any(f[0] == "citation-tag" for f in restored))

    def test_clean_fixture_and_preloaded_live_provenance(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td).resolve()
            _make_mini_wiki(root)
            t1, t2 = self._run_in(root, provenance_view="live", preloaded=True)
            self.assertEqual(t1, [])
            self.assertEqual(len(t2["recompile_candidates"]), 1)
            self.assertEqual(t2["quote_mismatch"], [])
            for retired in ("thin", "near_duplicate", "missing_related", "confidence_upgrade"):
                self.assertNotIn(retired, t2)

    def test_provenance_and_lint_agree_on_parenthetical_raw_note(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td).resolve()
            _make_mini_wiki(root)
            note_bytes = b"Annotated source bytes.\n"
            (root / "raw/notes/annotated.md").write_bytes(note_bytes)
            _write(
                root,
                "wiki/sources/annotated-source.md",
                "---\n"
                "title: Annotated Source\ntype: source\nsource_type: notes\ncreated: 2026-05-02\nupdated: 2026-05-02\n"
                'sources: ["raw/notes/annotated.md (original export)"]\ntags: [test]\nconfidence: high\n---\n\n'
                "# Annotated Source\n\n"
                "Summary referencing [Alpha Concept](../concepts/alpha-concept.md).\n",
            )
            wiki_provenance.register_source_artifact(root, "wiki/sources/annotated-source.md")
            _write(
                root,
                "wiki/index.md",
                (root / "wiki/index.md").read_text("utf-8")
                + "| [annotated-source.md](sources/annotated-source.md) | Annotated |\n",
            )
            t1, _ = self._run_in(root, provenance_view="live")
            self.assertEqual(t1, [])

    def test_unresolved_root_paths_and_restored_git_tracked_raw_check(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            raw_root = Path(td)  # intentionally unresolved (e.g. /var -> /private/var on macOS)
            _make_mini_wiki(raw_root)
            t1_unres, t2_unres = self._run_in(raw_root, provenance_view="live", preloaded=True)
            self.assertEqual(t1_unres, [])
            self.assertEqual(len(t2_unres["recompile_candidates"]), 1)

            # Restored-tree lint must still catch raw/ files tracked in .git/index
            init_git_repo(raw_root)
            git_run(raw_root, "add", "-f", "raw/notes/sample.md")
            t1_restored, _, _ = lint.run_tier1_lint([], repo_root=raw_root, provenance_view="restored")
            self.assertTrue(any(c == "raw-tracked" for c, _, _ in t1_restored))

    def test_tier1_catches_dangling_citation_anchor_wrapper_domain_root_and_authority(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            _make_mini_wiki(root)
            _write(root, "wiki/_maintenance/domain.md", "---\nstatus: template\n---\n# Domain\n")
            _write(root, "wiki/log.md", "# Misplaced log at wiki root\n")
            _write(root, "wiki/overview.md", "# Overview\n\n- [Broken](concepts/does-not-exist.md)\n")
            _write(root, "CLAUDE.md", "forbidden root file\n")
            (root / "_templates/bad-link.md").symlink_to(root / "_templates/entity.md")
            _write(root, "AGENTS.md", "# Agents\nBroken [a](workflows/ingest.md#missing-anchor) and [b](workflows/missing.md).\n")
            _write(root, ".agents/skills/wiki-ingest/SKILL.md", "---\nname: unclosed\nno closing fence\n")
            p = root / "wiki/concepts/alpha-concept.md"
            txt = p.read_text("utf-8").replace(
                "confidence: high",
                "confidence: high\nauthority_kind: raw-source\nauthority_freshness: predictive",
            )
            txt = txt.replace(
                "## Open questions / gaps",
                "Bad [[nope]] and (source: [[sample-source]], [[nope]]).\n\n## Open questions / gaps",
            )
            p.write_text(txt, encoding="utf-8")
            t1, _ = self._run_in(root)
            checks = {c for c, _, _ in t1}
            for expected in (
                "entity-configuration", "repo-structure", "wiki-structure", "workflow-link", "skill-wrapper",
                "dangling-link", "citation-tag", "authority-ref-required", "predictive-review-enrollment",
            ):
                self.assertIn(expected, checks)
            self.assertTrue(any(p == "wiki/overview.md" for c, p, _ in t1 if c == "workflow-link"))
            self.assertTrue(any(p == "_templates/bad-link.md" and "symlink" in d for c, p, d in t1 if c == "repo-structure"))

    def test_restored_layout_rejects_duplicate_maintenance_pages(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td).resolve()
            _make_mini_wiki(root)
            _write(root, "wiki/domain.md", (root / "wiki/_maintenance/domain.md").read_text("utf-8"))
            fails, _, _ = lint.run_tier1_lint(repo_root=root, provenance_view="restored")
            self.assertIn(("wiki-structure", "wiki/domain.md", "duplicate maintenance file at wiki/ root and wiki/_maintenance/"), fails)

    def test_source_repo_references_rejects_traversal(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td).resolve()
            _make_mini_wiki(root)
            refs, errs = lint.source_repo_references("raw/notes/sample.md", repo_root=root)
            self.assertEqual(errs, [])
            self.assertEqual(refs, [("raw", "raw/notes/sample.md")])
            _, bad_errs = lint.source_repo_references("../escape.md", repo_root=root)
            self.assertTrue(bad_errs)

    def test_tier2_catches_quote_mismatch_volatile_glossary_and_review_due(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            _make_mini_wiki(root)
            _write(root, "wiki/glossary.md", "# Glossary\n\n### LiveThing\nThis item is still pending resolution.\n")
            p = root / "wiki/concepts/alpha-concept.md"
            txt = p.read_text("utf-8").replace("confidence: high", "confidence: high\nreview_by: 2020-01-01")
            txt = txt.replace(
                "## Open questions / gaps",
                '"A completely fabricated long quote that never existed in the raw source" (source: [Sample Source](../sources/sample-source.md)).\n\n## Open questions / gaps',
            )
            p.write_text(txt, encoding="utf-8")
            _, t2 = self._run_in(root)
            self.assertEqual(len(t2["quote_mismatch"]), 1)
            self.assertEqual(len(t2["glossary_volatile_status"]), 1)
            self.assertEqual(len(t2["review_due"]), 1)

            # Bloated non-source entity page (>18 KB authored body) triggers bloated_entities signal
            p.write_text(
                p.read_text("utf-8").replace(
                    "## Open questions / gaps",
                    ("Repeated verbose summary sentence for bloat test. " * 450) + "\n\n## Open questions / gaps",
                ),
                encoding="utf-8",
            )
            _, t2_big = self._run_in(root)
            self.assertEqual(len(t2_big["bloated_entities"]), 1)

    def test_adjudication_validation_rejects_stale_page_and_retired_keys(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td).resolve()
            _make_mini_wiki(root)
            _write(
                root,
                "wiki/_state/lint-adjudications.json",
                json.dumps({"accepted_orphans": [{"page": "concepts/ghost.md", "reason": "x", "date": "2026-05-01"}]}),
            )
            t1, _ = self._run_in(root)
            self.assertTrue(any(c == "adjudication-stale" for c, _, _ in t1))

            for retired_key in ("hub_pages", "skipped_crossref_pairs", "reviewed_near_duplicates", "reviewed_confidence_low"):
                _write(root, "wiki/_state/lint-adjudications.json", json.dumps({retired_key: []}))
                t1_ret, _ = self._run_in(root)
                self.assertTrue(any(c == "adjudication-file" for c, _, _ in t1_ret))

    def test_tier1_catches_contradictions_section_mismatch_and_ignores_fenced_example(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            _make_mini_wiki(root)
            _write(
                root,
                "wiki/_maintenance/contradictions.md",
                "---\ntitle: Contradictions\ntype: contradictions\n---\n# Contradictions\n\n"
                "```\n### [Status: open | resolved] Example format\n```\n\n"
                "## Open\n\n"
                "### [Status: open] Legit open item\nClaim A vs B.\n\n"
                "### [Status: resolved] Misplaced resolved item\nDone.\n\n"
                "### [Status: closed] Misplaced closed item\nClosed.\n\n"
                "## Resolved\n\n"
                "### [Status: resolved] Properly placed resolved item\nDone.\n\n"
                "### [Status: open] Misplaced open item\nStill open.\n",
            )
            t1, _ = self._run_in(root)
            sec_fails = [d for c, p, d in t1 if c == "contradictions-section" and p == "_maintenance/contradictions.md"]
            self.assertEqual(len(sec_fails), 3)
            self.assertTrue(any("resolved" in d and "## Open" in d for d in sec_fails))
            self.assertTrue(any("closed" in d and "## Open" in d for d in sec_fails))
            self.assertTrue(any("open" in d and "## Resolved" in d for d in sec_fails))

            # Properly placed sections with fenced example pass cleanly
            _write(
                root,
                "wiki/_maintenance/contradictions.md",
                "---\ntitle: Contradictions\ntype: contradictions\n---\n# Contradictions\n\n"
                "```\n### [Status: open | resolved] Example format\n```\n\n"
                "## Open\n\n"
                "### [Status: open] Legit open item\nClaim A vs B.\n\n"
                "## Resolved\n\n"
                "### [Status: resolved] Properly placed resolved item\nDone.\n\n"
                "### [Status: closed] Properly placed closed item\nClosed.\n",
            )
            t1_clean, _ = self._run_in(root)
            self.assertFalse(any(c == "contradictions-section" for c, _, _ in t1_clean))

    def test_h1_relative_links_and_legacy_restore_compat(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td).resolve()
            _make_mini_wiki(root)
            # Live tree rejects missing H1, mismatched H1, raw [[wikilinks]], broken relative links, and legacy primer.md
            p = root / "wiki/concepts/alpha-concept.md"
            p.write_text(
                p.read_text("utf-8")
                .replace("# Alpha Concept\n\n", "# Wrong Heading\n\n")
                .replace("[Sample Source](../sources/sample-source.md)", "[[sample-source]]", 1)
                .replace("## Open questions / gaps", "Broken [Ghost](../concepts/ghost.md).\n\n## Open questions / gaps"),
                encoding="utf-8",
            )
            _write(root, "wiki/_maintenance/primer.md", "# Legacy Primer\n")
            t1_live, _ = self._run_in(root, provenance_view="live")
            codes = {c for c, _, _ in t1_live}
            self.assertIn("h1-title-mismatch", codes)
            self.assertIn("wikilink-syntax", codes)
            self.assertIn("dangling-link", codes)
            self.assertIn("wiki-structure", codes)

            # Restored legacy archive still accepts headless pages, [[wikilinks]], and legacy primer.md (both maintenance & root)
            p.write_text(
                p.read_text("utf-8")
                .replace("# Wrong Heading\n\n", "")
                .replace("Broken [Ghost](../concepts/ghost.md).\n\n", ""),
                encoding="utf-8",
            )
            t1_restored, _, _ = lint.run_tier1_lint(repo_root=root, provenance_view="restored")
            self.assertEqual(t1_restored, [])

            # Legacy v3 root wiki/primer.md must also restore cleanly without being misclassified as an entity page
            (root / "wiki/_maintenance/primer.md").unlink()
            _write(root, "wiki/primer.md", "---\ntitle: Legacy Primer\ntype: primer\n---\n# Legacy Primer\n")
            t1_v3, _, _ = lint.run_tier1_lint(repo_root=root, provenance_view="restored")
            self.assertEqual(t1_v3, [])

            # 4-space indented heading must not satisfy leading H1 on live pages
            (root / "wiki/primer.md").unlink()
            p.write_text(
                p.read_text("utf-8")
                .replace("[[sample-source]]", "[Sample Source](../sources/sample-source.md)")
                .replace("---\n\n", "---\n\n    # Alpha Concept\n\n", 1),
                encoding="utf-8",
            )
            t1_indent, _, _ = lint.run_tier1_lint(repo_root=root, provenance_view="live")
            self.assertIn("missing-h1", {c for c, _, _ in t1_indent})

    def test_shared_root_allowed_forbids_symlinks_and_checks_links_and_paths(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            base = Path(td).resolve()
            root = base / "repo"
            root.mkdir()
            _make_mini_wiki(root)
            _write(
                root,
                "AGENTS.md",
                "# Agents\n\n## Trust boundary\n\n"
                "See [ingest](workflows/ingest.md#step-1--read) and [Shared Assets](_shared/README.md).\n",
            )
            _write(
                root,
                "_shared/README.md",
                "# Shared Assets\n\n## Catalog\n\n"
                "See [Visual Guide](visuals/guide.md) and [Palette](visuals/palette.txt).\n",
            )
            _write(
                root,
                "_shared/visuals/guide.md",
                "# Visual Guide\n\nSee [Shared Assets](../README.md#catalog) and [Palette](palette.txt).\n",
            )
            _write(root, "_shared/visuals/palette.txt", "primary=#112233\n")
            alpha = root / "wiki/concepts/alpha-concept.md"
            alpha.write_text(
                alpha.read_text("utf-8").replace(
                    "confidence: high",
                    "confidence: high\nauthority_kind: local-resource\nauthority_ref: _shared/visuals/guide.md",
                ),
                encoding="utf-8",
            )
            t1, _ = self._run_in(root, provenance_view="live")
            self.assertEqual(t1, [])

            # Unknown top-level folder and Finder metadata inside _shared/ still fail
            _write(root, "misc/stray.md", "# Stray\n")
            _write(root, "_shared/.DS_Store", "junk")
            t1_meta, _ = self._run_in(root, provenance_view="live")
            self.assertIn(("repo-structure", "misc", "unexpected top-level entry"), t1_meta)
            self.assertIn(("os-metadata", "_shared/.DS_Store", "remove Finder metadata file"), t1_meta)
            shutil.rmtree(root / "misc")
            (root / "_shared/.DS_Store").unlink()

            # Broken relative link, escaping link, broken anchor, and stale operational paths
            _write(
                root,
                "AGENTS.md",
                "# Agents\n\n## Trust boundary\n\n"
                "See [ingest](workflows/ingest.md#step-1--read) and `_shared/resources/missing.md`.\n",
            )
            _write(
                root,
                "_shared/README.md",
                "# Shared Assets\n\n## Catalog\n\n"
                "See [Missing](voice/missing.md), [Escape](../../outside.md), and `_shared/voice/missing.md`.\n",
            )
            _write(
                root,
                "_shared/visuals/guide.md",
                "# Visual Guide\n\nSee [Missing Anchor](../README.md#missing-section).\n",
            )
            t1_links, _, _ = lint.run_tier1_lint(repo_root=root, provenance_view="live")
            self.assertIn(("workflow-link", "_shared/README.md", "broken link: voice/missing.md"), t1_links)
            self.assertIn(("workflow-link", "_shared/README.md", "link escapes repo: ../../outside.md"), t1_links)
            self.assertIn(
                ("workflow-link", "_shared/visuals/guide.md", "broken anchor: ../README.md#missing-section"),
                t1_links,
            )
            self.assertEqual(
                sorted((doc, msg) for code, doc, msg in t1_links if code == "stale-path"),
                [
                    ("AGENTS.md", "line 5: _shared/resources/missing.md"),
                    ("_shared/README.md", "line 5: _shared/voice/missing.md"),
                ],
            )
            t1_restored, _, _ = lint.run_tier1_lint(repo_root=root, provenance_view="restored")
            self.assertFalse(any(code == "stale-path" for code, _, _ in t1_restored))

            # Reset clean docs before symlink checks
            _write(
                root,
                "AGENTS.md",
                "# Agents\n\n## Trust boundary\n\n"
                "See [ingest](workflows/ingest.md#step-1--read), `_shared/file-link.md`, and `_shared/ext-dir/broken.md`.\n",
            )
            _write(root, "_shared/README.md", "# Shared Assets\n\n## Catalog\n\nClean.\n")
            _write(root, "_shared/visuals/guide.md", "# Visual Guide\n\nClean.\n")

            # Symlinks inside _shared/ (file, dangling, external dir) fail without traversing external targets
            outside = base / "outside"
            outside.mkdir()
            _write(outside, ".DS_Store", "outside junk")
            _write(outside, "broken.md", "# Outside\n\nSee [Nope](missing.md) and `_shared/voice/missing.md`.\n")
            (root / "_shared/file-link.md").symlink_to(root / "_shared/README.md")
            (root / "_shared/dangling-link.md").symlink_to(root / "_shared/no-such-file.md")
            (root / "_shared/ext-dir").symlink_to(outside)
            t1_sym, _, _ = lint.run_tier1_lint(repo_root=root, provenance_view="live")
            sym_paths = {path for code, path, msg in t1_sym if code == "repo-structure" and "symlink" in msg}
            self.assertEqual(
                sym_paths,
                {"_shared/file-link.md", "_shared/dangling-link.md", "_shared/ext-dir"},
            )
            self.assertIn(("stale-path", "AGENTS.md", "line 5: _shared/file-link.md"), t1_sym)
            self.assertIn(("stale-path", "AGENTS.md", "line 5: _shared/ext-dir/broken.md"), t1_sym)
            self.assertFalse(any("ext-dir/" in path for _, path, _ in t1_sym))

            # Symlinked top-level _shared fails as unexpected top-level entry without traversing external target
            _write(
                root,
                "AGENTS.md",
                "# Agents\n\n## Trust boundary\n\n"
                "See [ingest](workflows/ingest.md#step-1--read) and `_shared/broken.md`.\n",
            )
            shutil.rmtree(root / "_shared")
            (root / "_shared").symlink_to(outside)
            alpha.write_text(
                alpha.read_text("utf-8").replace(
                    "\nauthority_kind: local-resource\nauthority_ref: _shared/visuals/guide.md", ""
                ),
                encoding="utf-8",
            )
            t1_top_sym, _, _ = lint.run_tier1_lint(repo_root=root, provenance_view="live")
            self.assertIn(("repo-structure", "_shared", "unexpected top-level entry"), t1_top_sym)
            self.assertIn(("stale-path", "AGENTS.md", "line 5: _shared/broken.md"), t1_top_sym)
            self.assertFalse(any(path.startswith("_shared/") for _, path, _ in t1_top_sym))

    def test_shared_anchor_to_invalid_utf8_target_reports_failure_without_crash(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td).resolve()
            _make_mini_wiki(root)
            _write(root, "_shared/README.md", "# Shared Assets\n\nSee [Copy](voice/guide.md#copy).\n")
            guide = root / "_shared/voice/guide.md"
            guide.parent.mkdir(parents=True, exist_ok=True)
            guide.write_bytes(b"## Copy\n\xff")
            fails, _, _ = lint.run_tier1_lint(repo_root=root)
            self.assertTrue(
                any(
                    code == "workflow-link" and doc == "_shared/README.md" and "_shared/voice/guide.md" in msg
                    for code, doc, msg in fails
                ),
                f"Expected workflow-link failure mentioning _shared/voice/guide.md, got: {fails}",
            )
            self.assertTrue(
                any(code == "encoding" and doc == "_shared/voice/guide.md" for code, doc, _ in fails),
                f"Expected encoding failure for _shared/voice/guide.md, got: {fails}",
            )

    def test_stale_path_exemptions_apply_only_to_generated_wiki_files_and_restore(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td).resolve()
            _make_mini_wiki(root)
            stale_ref = "Missing `_shared/voice/missing.md`.\n"
            _write(root, "_shared/resources/status.md", f"# Status\n\n{stale_ref}")
            _write(root, "_shared/visuals/_index.md", f"# Visuals\n\n{stale_ref}")
            _write(root, "_shared/voice/guide.md", f"# Voice\n\n{stale_ref}")
            _write(root, "wiki/_maintenance/status.md", f"# Wiki Status\n\n{stale_ref}")
            _write(root, "wiki/concepts/_index.md", f"# Concepts\n\n{stale_ref}")
            fails, _, _ = lint.run_tier1_lint(repo_root=root)
            self.assertEqual(
                sorted((doc, msg) for code, doc, msg in fails if code == "stale-path"),
                [
                    ("_shared/resources/status.md", "line 3: _shared/voice/missing.md"),
                    ("_shared/visuals/_index.md", "line 3: _shared/voice/missing.md"),
                    ("_shared/voice/guide.md", "line 3: _shared/voice/missing.md"),
                ],
            )
            restored, _, _ = lint.run_tier1_lint(repo_root=root, provenance_view="restored")
            self.assertFalse(any(code == "stale-path" for code, _, _ in restored))


if __name__ == "__main__":
    raise SystemExit(run_unittest(__name__))
