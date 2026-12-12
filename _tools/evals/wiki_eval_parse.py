#!/usr/bin/env python3
"""Behavior tests for _wiki_parse.py and _fs.py."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from eval_lib import run_unittest
from _fs import RepoPathError, atomic_write_bytes, resolve_repo_path, sha256_file, validate_repo_path
from _wiki_parse import (
    LINK_RE,
    FrontmatterError,
    ParsedPage,
    canonical_authored_text,
    dangling_slugs,
    get_entity_pages,
    markdown_lines,
    split_frontmatter,
)


class ParseAndFsTests(unittest.TestCase):
    def test_frontmatter_quotes_comments_and_lists(self) -> None:
        text = (
            "---\r\n"
            "title: \"Matt's Note #1\" # trailing comment\r\n"
            "type: concept\r\n"
            "sources: [\"experience: Matt's note, 2026\", gamma]\r\n"
            "agent_use_cases:\r\n"
            "  - \"lookup Matt's note\" # inline\r\n"
            "  - second use case\r\n"
            "---\r\n"
            "Body with [[gamma]] and `[[ignored]]` and \\[[escaped]].\r\n"
        )
        p = ParsedPage(Path("wiki/concepts/test.md"), text)
        self.assertIsNone(p.fm_error)
        assert p.fm is not None
        self.assertEqual(p.fm["title"], "Matt's Note #1")
        self.assertEqual(p.source_items, ["experience: Matt's note, 2026", "gamma"])
        self.assertEqual(p.fm_lists["agent_use_cases"], ["lookup Matt's note", "second use case"])
        self.assertEqual(LINK_RE.findall(p.authored_link_view), ["gamma"])

    def test_frontmatter_rejects_duplicates_and_unclosed(self) -> None:
        with self.assertRaises(FrontmatterError):
            split_frontmatter("---\ntitle: a\ntitle: b\n---\nbody\n")
        with self.assertRaises(FrontmatterError):
            split_frontmatter("---\ntitle: \"unclosed\n---\nbody\n")
        with self.assertRaises(FrontmatterError):
            split_frontmatter("---\ntitle: a\nno closing fence")

    def test_fences_comments_and_referenced_by_excluded_from_links(self) -> None:
        text = (
            "---\ntitle: T\n---\n"
            "Real [[alpha]].\n"
            "```md\n## Referenced by\n[[fake-fence]]\n```\n"
            "<!-- [[fake-comment]] -->\n"
            "## Referenced by\n\n**concepts/**  [[backlink-only]]\n\n"
            "## Related pages\n\n- Supports: [[beta]]\n"
        )
        p = ParsedPage(Path("wiki/concepts/t.md"), text)
        self.assertEqual(LINK_RE.findall(p.authored_link_view), ["alpha", "beta"])
        self.assertEqual(dangling_slugs(text, {"alpha"}), ["beta"])
        self.assertNotIn("backlink-only", canonical_authored_text(text))
        self.assertIn("Real [[alpha]].", canonical_authored_text(text))

    def test_markdown_lines_and_entity_page_discovery(self) -> None:
        self.assertEqual(markdown_lines("a\r\nb\nc\rd"), ["a\r\n", "b\n", "c\r", "d"])
        with tempfile.TemporaryDirectory() as td:
            wiki = Path(td) / "wiki"
            (wiki / "concepts").mkdir(parents=True)
            (wiki / "_archive/wiki-log").mkdir(parents=True)
            (wiki / "domain.md").write_text("# Domain\n", encoding="utf-8")
            (wiki / "_archive/wiki-log/old.md").write_text("# Old\n", encoding="utf-8")
            (wiki / "concepts/a.md").write_text("# A\n", encoding="utf-8")
            self.assertEqual(get_entity_pages(wiki), [wiki / "concepts/a.md"])

    def test_fs_atomic_write_and_repo_path_containment(self) -> None:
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


if __name__ == "__main__":
    raise SystemExit(run_unittest(__name__))
