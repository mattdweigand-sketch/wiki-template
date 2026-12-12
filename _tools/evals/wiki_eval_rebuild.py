#!/usr/bin/env python3
"""Consolidated eval suite for rebuild_referenced_by.py, rebuild_index.py, and wiki_lookup.py."""

from __future__ import annotations

import os
import shutil
import tempfile
import unittest
from pathlib import Path

from eval_lib import REPO_ROOT, run_unittest
import rebuild_index as ri
import rebuild_referenced_by as rrb
import wiki_lookup as wl


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _make_wiki_repo() -> tuple[tempfile.TemporaryDirectory[str], Path]:
    td = tempfile.TemporaryDirectory(prefix="wiki-reb-case-")
    root = (Path(td.name) / "repo").resolve()
    (root / "_meta").mkdir(parents=True)
    shutil.copy2(REPO_ROOT / "_meta/entity-catalog.json", root / "_meta/entity-catalog.json")
    _write(root / "wiki/overview.md", "# Overview\n")
    _write(
        root / "wiki/glossary.md",
        "# Glossary\n\n### Alpha Term\nFirst sentence.\n" + ("filler " * 120) + "Unique needle appears deep in body.\n",
    )
    _write(
        root / "wiki/concepts/alpha.md",
        "---\ntitle: Alpha\ntype: concept\nsummary: \"Frontmatter | summary\"\n---\n"
        "Alpha cites [[beta]] and mentions:\n```\n[[fenced-ghost]]\n```\n"
        "<!-- [[comment-ghost]] hidden comment -->\n\n"
        "## Related pages\n- [[beta]]\n",
    )
    _write(
        root / "wiki/concepts/beta.md",
        "---\ntitle: Beta\ntype: concept\n---\n"
        "> [!NOTE]\n> Alert text ignored by auto-summary.\n\n"
        "Beta real summary line with pipe | char.\n\n"
        "## Referenced by\n- [[phantom]]\n\n"
        "## Related pages\n- [[alpha]]\n",
    )
    _write(
        root / "wiki/index.md",
        "# Wiki Index\n\n## Core Files\n\n| File | Summary |\n|---|---|\n| [overview.md](overview.md) | Core |\n\n"
        "## concepts/\n\n| Page | Summary |\n|---|---|\n| [alpha.md](concepts/alpha.md) | Curated alpha |\n",
    )
    return td, root


class RebuildAndLookupTests(unittest.TestCase):
    def test_rebuild_referenced_by_plan_apply_idempotent_and_guards(self) -> None:
        td, root = _make_wiki_repo()
        try:
            wiki = root / "wiki"
            pages = sorted(wiki.glob("*/*.md"))
            snap = rrb.load_page_texts(pages, repo_root=root)
            plan, _ = rrb.build_plan(snap, wiki)
            # Beta drops [[phantom]] and gains [[alpha]]; alpha gets [[beta]].
            self.assertIn(wiki / "concepts/beta.md", plan)
            self.assertIn("[[alpha]]", plan[wiki / "concepts/beta.md"])
            self.assertNotIn("[[phantom]]", plan[wiki / "concepts/beta.md"])
            # Fenced/comment links are not counted.
            self.assertNotIn("fenced-ghost", plan[wiki / "concepts/beta.md"])

            rrb.apply_plan(plan, snap, repo_root=root)
            # Second pass is idempotent (0 changes).
            snap2 = rrb.load_page_texts(pages, repo_root=root)
            self.assertEqual(rrb.build_plan(snap2, wiki)[0], {})

            # Concurrent external edit is caught via expected_sha256.
            _write(wiki / "concepts/alpha.md", (wiki / "concepts/alpha.md").read_text(encoding="utf-8") + "\n")
            with self.assertRaises(rrb.RebuildError):
                rrb.apply_plan({wiki / "concepts/alpha.md": "stale"}, snap2, repo_root=root)

            # FIFO special file in wiki/ is rejected without blocking.
            fifo = wiki / "concepts/pipe.md"
            os.mkfifo(fifo)
            with self.assertRaises(rrb.RebuildError):
                rrb.load_page_texts([fifo], repo_root=root)
        finally:
            td.cleanup()

    def test_rebuild_index_frontmatter_pipe_escape_alert_skip_and_conflict(self) -> None:
        td, root = _make_wiki_repo()
        try:
            rendered = ri.build_index_markdown(root)[0]
            # Frontmatter summary wins over curated index row and escapes pipe properly.
            self.assertIn("| [alpha.md](concepts/alpha.md) | Frontmatter \\| summary |", rendered)
            # Auto-summary skips GitHub alert block and escapes pipe.
            self.assertIn("| [beta.md](concepts/beta.md) | Beta real summary line with pipe \\| char. |", rendered)
            # Backslash-pipe escaping regression: literal `\|` or `\\|` stays safe.
            self.assertEqual(ri._sanitize_summary(r"a \| b \\| c"), r"a \| b \\\| c")

            # Regression: --set-summary conflicting with frontmatter summary raises IndexRebuildError.
            with self.assertRaises(ri.IndexRebuildError):
                ri.build_index_markdown(root, summary_overrides={"concepts/alpha.md": "Override"})
            # Non-frontmatter page accepts --set-summary cleanly.
            rendered2 = ri.build_index_markdown(root, summary_overrides={"concepts/beta.md": "Custom beta"})[0]
            self.assertIn("| [beta.md](concepts/beta.md) | Custom beta |", rendered2)
        finally:
            td.cleanup()

    def test_wiki_lookup_index_content_glossary_and_regressions(self) -> None:
        td, root = _make_wiki_repo()
        try:
            (root / "wiki/index.md").write_text(ri.build_index_markdown(root)[0], encoding="utf-8")
            # Index search & folder filter.
            out_idx = wl.lookup_wiki_index(root, query="beta", folder="concepts")
            self.assertIn("concepts/beta.md", out_idx)
            self.assertNotIn("concepts/alpha.md", out_idx)

            # Content search masks HTML comments (does NOT match comment-ghost).
            out_content = wl.lookup_wiki_content(root, query="comment-ghost")
            self.assertIn("returned: 0", out_content)
            out_hit = wl.lookup_wiki_content(root, query="real summary")
            self.assertIn("wiki/concepts/beta.md", out_hit)

            # Regression: glossary query matching heading + deep body term must include the body excerpt!
            out_gloss = wl.lookup_wiki_glossary(root, query="alpha needle")
            self.assertIn("Alpha Term", out_gloss)
            self.assertIn("Unique needle", out_gloss)

            # Bounds & unknown folder validation.
            with self.assertRaises(ValueError):
                wl.lookup_wiki_index(root, limit=0)
            with self.assertRaises(ValueError):
                wl.lookup_wiki_index(root, folder="nonexistent")
        finally:
            td.cleanup()


if __name__ == "__main__":
    raise SystemExit(run_unittest())
