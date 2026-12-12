#!/usr/bin/env python3
"""Consolidated evals for _wiki_parse, _repo_paths, and cross-caller CRLF parity."""

from __future__ import annotations

import os
import tempfile
import unittest
from datetime import date
from pathlib import Path

from eval_lib import run_unittest
from _durable_files import DuplicateJsonKeyError, load_strict_json_text
from _repo_paths import EXISTING_FILE, MAY_CREATE_FILE, RepoPathError, resolve_repo_path, validate_repo_path_syntax
from _wiki_parse import (
    FrontmatterError,
    LINK_RE,
    ParsedPage,
    authored_link_view,
    canonical_authored_text,
    evidentiary_line_views,
    evidentiary_view,
    markdown_lines,
    source_items,
    split_frontmatter,
    split_quoted_csv,
)
import rebuild_referenced_by as rrb
from review_due import parse_review_by


class WikiParseTests(unittest.TestCase):
    def test_frontmatter_crlf_quotes_and_errors(self) -> None:
        fm, body = split_frontmatter("---\r\ntitle: \"Hello \\\"world\\\"\"\r\nauthor: Developers'\r\nsources: [a, \"b, c\"] # comment\r\n---\r\nBody\r\n")
        assert fm is not None
        self.assertEqual(fm["title"], 'Hello "world"')
        self.assertEqual(fm["author"], "Developers'")
        self.assertEqual(fm["sources"], '[a, "b, c"]')
        self.assertEqual(body, "Body\r\n")
        for bad in ("--- extra\ntitle: a\n---\n", "---\ntitle: unclosed\n", "---\ntitle: a\ntitle: b\n---\n", "---\ntitle: \"unterminated\n---\n"):
            with self.assertRaises(FrontmatterError):
                split_frontmatter(bad)

    def test_source_items_strips_comments_and_handles_blocks(self) -> None:
        block = "sources: [gamma, 'delta'] # inline note\nother: x\n"
        self.assertEqual(source_items(block), ["gamma", "delta"])
        block2 = "sources:\n  - gamma # first\n  - \"raw/notes/doc.md\"\nnext: val\n"
        self.assertEqual(source_items(block2), ["gamma", "raw/notes/doc.md"])
        self.assertEqual(split_quoted_csv('["a, b", "Matt\'s note", c]'), ["a, b", "Matt's note", "c"])

    def test_fences_comments_sections_and_unicode_separators(self) -> None:
        md = (
            "---\ntitle: Test\n---\n"
            "```md\n## Referenced by\n[[fenced-link]]\n<!-- unclosed\n```\n"
            "~~~txt\n[[tilde-link]]\n~~~\n"
            "<!-- [[comment-link]]\n```\n-->\n"
            "Real [[live-link]] and `[[inline-code]]`.\n"
            "## Related pages\n- Supports: [[rel-link]]\n"
            "## Referenced by\n**concepts/**  [[back-link]]\n"
        )
        parsed = ParsedPage(Path("wiki/concepts/test.md"), md)
        link_slugs = LINK_RE.findall(parsed.authored_link_view)
        self.assertEqual(link_slugs, ["live-link", "rel-link"])
        self.assertEqual(LINK_RE.findall(authored_link_view(md)), ["live-link", "rel-link"])
        ev = parsed.evidentiary_view
        self.assertIn("live-link", ev)
        self.assertNotIn("rel-link", ev)
        self.assertNotIn("back-link", ev)
        self.assertNotIn("comment-link", ev)
        self.assertNotIn("back-link", canonical_authored_text(md))
        self.assertIn("rel-link", canonical_authored_text(md))
        # Unicode separators (\u2028, \x85, \x0b, \x0c) must NOT split Markdown lines!
        for sep in ("\x0b", "\x0c", "\x85", "\u2028", "\u2029"):
            self.assertEqual(len(markdown_lines(f"one{sep}two\n")), 1)
            self.assertEqual(len(evidentiary_line_views(f"---\ntitle: T\n---\nfact{sep}more\n")), 1)

    def test_cross_caller_crlf_agreement(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "wiki/concepts").mkdir(parents=True)
            a = root / "wiki/concepts/a.md"
            b = root / "wiki/concepts/b.md"
            a.write_bytes(b"---\r\ntitle: A\r\nreview_by: 2026-06-01\r\n---\r\nSee [[b]].\r\n")
            b.write_bytes(b"---\r\ntitle: B\r\n---\r\nBody.\r\n")
            fm, _ = split_frontmatter(a.read_text(encoding="utf-8"))
            self.assertEqual(parse_review_by(fm), (date(2026, 6, 1), None))
            snap = rrb.load_page_texts([a, b], repo_root=root)
            changed, counts = rrb.build_plan(snap, wiki_root=root / "wiki")
            self.assertEqual(counts[b], 1)
            self.assertIn("[[a]]", changed[b])

    def test_strict_json_rejects_duplicate_keys(self) -> None:
        with self.assertRaises(DuplicateJsonKeyError):
            load_strict_json_text('{"a": 1, "a": 2}')
        with self.assertRaises(DuplicateJsonKeyError):
            load_strict_json_text('{"outer": {"k": 1, "k": 2}}')


class RepoPathTests(unittest.TestCase):
    def test_syntax_and_containment_boundaries(self) -> None:
        for bad in ("", "/abs/path", "wiki/../AGENTS.md", "wiki/./a.md", "wiki\\a.md", "wiki//a.md", "http://example.com", "wiki/\x00a.md", "wiki/\ud800.md"):
            with self.assertRaises(RepoPathError, msg=f"should reject {bad!r}"):
                validate_repo_path_syntax(bad, allowed_prefixes=("wiki",))
        self.assertEqual(validate_repo_path_syntax("wiki/a.md", allowed_prefixes=("wiki",)), "wiki/a.md")

    def test_symlinks_fifo_and_create_mode(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td).resolve()
            outside = root / "outside.txt"
            outside.write_text("secret")
            repo = root / "repo"
            (repo / "wiki/concepts").mkdir(parents=True)
            (repo / "wiki/concepts/ok.md").write_text("ok")
            (repo / "AGENTS.md").write_text("ok")
            os.symlink(outside, repo / "wiki/concepts/escape.md")
            os.symlink(outside, repo / "README.md")
            fifo = repo / "wiki/concepts/pipe.md"
            os.mkfifo(fifo)

            self.assertEqual(resolve_repo_path("wiki/concepts/ok.md", repo_root=repo, allowed_prefixes=("wiki",)), "wiki/concepts/ok.md")
            self.assertEqual(resolve_repo_path("wiki/concepts/new.md", repo_root=repo, allowed_prefixes=("wiki",), mode=MAY_CREATE_FILE), "wiki/concepts/new.md")
            for bad, kwargs in (
                ("wiki/concepts/escape.md", {"allowed_prefixes": ("wiki",), "mode": EXISTING_FILE}),
                ("README.md", {"allowed_root_files": ("README.md",), "mode": EXISTING_FILE}),
                ("wiki/concepts/pipe.md", {"allowed_prefixes": ("wiki",), "mode": EXISTING_FILE}),
                ("wiki/concepts", {"allowed_prefixes": ("wiki",), "mode": MAY_CREATE_FILE}),
            ):
                with self.assertRaises(RepoPathError, msg=f"should reject {bad}"):
                    resolve_repo_path(bad, repo_root=repo, **kwargs)

            # Symlinked allowed root directory blocked
            os.symlink(outside.parent, repo / "raw")
            with self.assertRaises(RepoPathError):
                resolve_repo_path("raw/outside.txt", repo_root=repo, allowed_prefixes=("raw",))


if __name__ == "__main__":
    raise SystemExit(run_unittest())
