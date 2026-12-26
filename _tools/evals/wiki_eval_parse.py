#!/usr/bin/env python3
"""Behavior tests for _wiki_parse.py and _fs.py."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from eval_lib import run_unittest
from _fs import (
    RepoPathError,
    atomic_write_bytes,
    load_folder_types,
    load_schema_vocabularies,
    parse_iso_date,
    parse_review_by,
    resolve_repo_path,
    sha256_file,
    validate_repo_path,
)
from _wiki_parse import (
    LINK_RE,
    FrontmatterError,
    ParsedPage,
    canonical_authored_text,
    dangling_slugs,
    extract_source_tokens,
    markdown_lines,
    resolve_source_repo_references,
    split_frontmatter,
)


class ParseAndFsTests(unittest.TestCase):
    def test_frontmatter_quotes_comments_nested_quotes_and_lists(self) -> None:
        text = (
            "---\r\n"
            'title: "Alex\'s Note #1" # trailing comment\r\n'
            'subtitle: "\\"Quoted\\""\r\n'
            "type: concept\r\n"
            'sources: ["experience: Alex\'s note, 2026", gamma]\r\n'
            "agent_use_cases:\r\n"
            '  - "lookup Alex\'s note" # inline\r\n'
            "  - second use case\r\n"
            "---\r\n"
            "Body with [[gamma]] and `[[ignored]]` and \\[[escaped]].\r\n"
        )
        p = ParsedPage(Path("wiki/concepts/test.md"), text)
        self.assertIsNone(p.fm_error)
        assert p.fm is not None
        self.assertEqual(p.fm["title"], "Alex's Note #1")
        self.assertEqual(p.fm["subtitle"], '"Quoted"')
        self.assertEqual(p.source_items, ["experience: Alex's note, 2026", "gamma"])
        self.assertEqual(p.fm_lists["agent_use_cases"], ["lookup Alex's note", "second use case"])
        self.assertEqual(LINK_RE.findall(p.authored_link_view), ["gamma"])

    def test_frontmatter_rejects_duplicates_unclosed_quote_fence_and_inline_list(self) -> None:
        for bad in (
            "---\ntitle: a\ntitle: b\n---\nbody\n",
            '---\ntitle: "unclosed\n---\nbody\n',
            "---\ntitle: a\nno closing fence",
            "---\nsources: [alpha, beta\n---\nbody\n",
            '---\ntags: ["foo" bar]\n---\nbody\n',
        ):
            with self.assertRaises(FrontmatterError):
                split_frontmatter(bad)

    def test_frontmatter_comment_links_masked_and_source_tokens_unified(self) -> None:
        text = (
            "---\n"
            "title: X # comment with [[phantom-inline]]\n"
            "sources: # [[phantom-empty]]\n"
            "# full comment with [[phantom-line]]\n"
            "agent_use_cases:\n"
            '  - "item" # [[phantom-list]]\n'
            "  - # [[phantom-empty-item]]\n"
            "---\n"
            "Real [[real-link]].\n"
        )
        p = ParsedPage(Path("wiki/concepts/x.md"), text)
        assert p.fm is not None
        self.assertEqual(p.fm["sources"], "")
        self.assertEqual(p.fm_lists["agent_use_cases"], ["item"])
        self.assertEqual(LINK_RE.findall(p.authored_link_view), ["real-link"])

        with tempfile.TemporaryDirectory() as td:
            root = Path(td).resolve()
            (root / "raw/documents/archive (2025)").mkdir(parents=True)
            (root / "raw/documents/doc.md").write_text("hi\n", encoding="utf-8")
            (root / "raw/documents/doc (2).md").write_text("hi2\n", encoding="utf-8")
            (root / "raw/documents/archive (2025)/f.txt").write_text("hi3\n", encoding="utf-8")

            raws, wikis, errs = extract_source_tokens("raw/documents/doc.md (original export)", repo_root=root)
            self.assertEqual((raws, wikis, errs), (["raw/documents/doc.md"], [], []))
            refs, rerrs = resolve_source_repo_references("raw/documents/doc.md (original export)", repo_root=root)
            self.assertEqual((refs, rerrs), ([("raw", "raw/documents/doc.md")], []))

            # Real filename and directory containing parentheses stay intact across both repo_root and available_raw
            refs2, rerrs2 = resolve_source_repo_references("raw/documents/doc (2).md", repo_root=root)
            self.assertEqual((refs2, rerrs2), ([("raw", "raw/documents/doc (2).md")], []))
            avail = {"raw/documents/archive (2025)/f.txt"}
            self.assertEqual(
                extract_source_tokens("raw/documents/archive (2025)", repo_root=root)[0],
                ["raw/documents/archive (2025)"],
            )
            self.assertEqual(
                extract_source_tokens("raw/documents/archive (2025)", available_raw=avail)[0],
                ["raw/documents/archive (2025)"],
            )

    def test_fences_comments_related_and_referenced_by_scoping(self) -> None:
        text = (
            "---\ntitle: T\n---\n"
            "Real [[alpha]] (source: [[alpha]]).\n"
            "```md\n## Referenced by\n[[fake-fence]]\n```\n"
            "<!-- [[fake-comment]] -->\n"
            "## Referenced by\n\n**concepts/**  [[backlink-only]]\n\n"
            "## Related pages\n\n- Supports: [[beta]] (source: [[beta]])\n"
        )
        p = ParsedPage(Path("wiki/concepts/t.md"), text)
        self.assertEqual(LINK_RE.findall(p.authored_link_view), ["alpha", "alpha", "beta", "beta"])
        self.assertEqual(dangling_slugs(text, {"alpha"}), ["beta", "beta"])
        self.assertNotIn("backlink-only", canonical_authored_text(text))
        self.assertIn("Real [[alpha]]", canonical_authored_text(text))
        self.assertNotIn("beta", p.evidentiary_view)
        ev_lines = "\n".join(vis for _, _, vis in p.evidentiary_line_views())
        self.assertIn("alpha", ev_lines)
        self.assertNotIn("beta", ev_lines)
        self.assertNotIn("backlink-only", ev_lines)

    def test_markdown_lines_crlf_and_date_helpers(self) -> None:
        self.assertEqual(markdown_lines("a\r\nb\nc\rd"), ["a\r\n", "b\n", "c\r", "d"])
        self.assertIsNotNone(parse_iso_date("2026-05-01"))
        self.assertIsNone(parse_iso_date("2026-02-30"))
        self.assertEqual(parse_review_by({"review_by": "2026-05-01"})[1], None)
        self.assertEqual(parse_review_by({"review_by": "not-a-date"})[1], "not-a-date")

    def test_fs_atomic_write_containment_and_local_registries(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td).resolve()
            (root / "wiki").mkdir()
            target = root / "wiki/a.md"
            atomic_write_bytes(target, b"hello", mode=0o644)
            self.assertEqual(target.read_bytes(), b"hello")
            self.assertEqual(len(sha256_file(target)), 64)
            self.assertEqual(resolve_repo_path("wiki/a.md", repo_root=root, allowed_prefixes=("wiki",)), "wiki/a.md")
            with self.assertRaises(RepoPathError):
                validate_repo_path("../escape.md")
            with self.assertRaises(RepoPathError):
                resolve_repo_path("wiki/a.md", repo_root=root, allowed_prefixes=("raw",))
            link = root / "wiki/link.md"
            link.symlink_to(target)
            with self.assertRaises(RepoPathError):
                resolve_repo_path("wiki/link.md", repo_root=root, allowed_prefixes=("wiki",))

            meta = root / "_meta"
            meta.mkdir(parents=True)
            (meta / "entity-catalog.json").write_text(json.dumps({"types": [{"folder": "custom", "type": "custom"}]}))
            (meta / "schema-vocabularies.json").write_text(json.dumps({
                "confidence": ["high"], "source_types": ["notes"], "authority_kinds": ["none"],
                "authority_freshness": ["stable-meaning"], "related_labels": [{"label": "Related"}],
            }))
            self.assertEqual(load_folder_types(root), {"custom": "custom"})
            self.assertEqual(load_schema_vocabularies(root).related_labels, frozenset({"Related"}))

    def test_rejects_indented_non_list_yaml_and_parses_escaped_backticks_and_bracket_links(self) -> None:
        from _wiki_parse import MD_LINK_RE, mask_markdown

        for bad_fm in (
            "---\ntitle: T\nsummary: >\n  folded line\n---\nBody.\n",
            "---\ntitle: T\nnested:\n  child: dropped\n---\nBody.\n",
        ):
            p = ParsedPage(Path("wiki/concepts/t.md"), bad_fm)
            self.assertIsNotNone(p.fm_error)
            self.assertIsNone(p.fm)

        escaped = "Use \\` to escape, see [Broken](../sources/missing.md) and [[dangling]] and \\` end.\n"
        masked = mask_markdown(escaped)
        self.assertIn("../sources/missing.md", masked)
        self.assertIn("[[dangling]]", masked)

        links = MD_LINK_RE.findall(
            "[[Status: open] Broken](../sources/missing.md) and [Spaced](<../sources/my file.md>)"
        )
        self.assertEqual(links, ["../sources/missing.md", "<../sources/my file.md>"])


if __name__ == "__main__":
    raise SystemExit(run_unittest(__name__))
