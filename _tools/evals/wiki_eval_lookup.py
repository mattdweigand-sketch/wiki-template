#!/usr/bin/env python3
"""Check lookup discovery, exact excerpts, bounds, and read-only path isolation.

Synthetic fixtures live outside the wiki. No private corpus is needed in CI.
"""
from __future__ import annotations

import random
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from eval_lib import EvalTestCase, NON_MARKDOWN_LINE_SEPARATORS, active_results

from wiki_lookup import lookup_wiki_content, lookup_wiki_index


LOOKUP_SCRIPT = Path(__file__).resolve().parents[1] / "wiki_lookup.py"


def snapshot(root: Path) -> dict[str, bytes]:
    return {str(p.relative_to(root)): p.read_bytes() for p in root.rglob("*") if p.is_file()}


def source_window(output: str) -> tuple[str, str]:
    rendered = output.split("\n  ", 1)[1].removesuffix("\n")
    source = rendered.split(" [excerpt truncated]", 1)[0]
    if "[excerpt truncated]" in rendered:
        source = source.removeprefix("… ").removesuffix(" …")
    return source, rendered


def main() -> int:
    results = active_results
    with tempfile.TemporaryDirectory(prefix="wiki-lookup-eval-") as directory:
        root = Path(directory)
        wiki = root / "wiki"
        (wiki / "concepts").mkdir(parents=True)
        (wiki / "sources").mkdir()
        (root / "raw").mkdir()
        index = wiki / "index.md"
        page = wiki / "concepts/choice.md"
        catalog = (
            "# Index\n## Concepts\n"
            "| [Choice](concepts/choice.md) | Local processing |\n"
            "## Sources\n| [Guide](sources/guide.md) | Setup |\n"
            "## Core\n| [Log](log.md) | Activity |\n"
        )
        index.write_text(catalog, encoding="utf-8")
        page_text = (
            "---\ntitle: Choice\ntags: [metadata-only]\nagent_use_cases:\n"
            "  - When evaluating vendor claims about reliability\n---\n"
            "# Choice\n## Privacy choices\nUsers can skip the file.\n"
            "Users skip another file.\n## Related pages\nrelated-only\n"
            "### Child\nrelated-child-only\n## Referenced by\nbacklink-only\n"
            "## After links\nrestored-evidence\n"
        )
        page.write_text(page_text, encoding="utf-8")
        (wiki / "sources/guide.md").write_text("# Guide\nSkip this file.\n", encoding="utf-8")
        (wiki / "concepts/unlisted.md").write_text("unlisted-only skip file\n", encoding="utf-8")
        (wiki / "log.md").write_text("root-only skip file\n", encoding="utf-8")
        (root / "raw/private.md").write_text("raw-only skip file\n", encoding="utf-8")
        before = snapshot(root)
        output = lookup_wiki_content(root, "SKIP file", "concepts")
        results.record("body-recovers-catalog-miss", "Matches: 0;" in lookup_wiki_index(root, "skip file")
                       and "Matching pages: 1;" in output
                       and "wiki/concepts/choice.md:9 | Choice | Privacy choices" in output
                       and "Users can skip the file." in output)
        results.record("one-match-per-page", "another file" not in output)
        output = lookup_wiki_content(root, "skip file", limit=1, offset=1)
        results.record("content-pagination", "Matching pages: 2;" in output
                       and "wiki/sources/guide.md:2" in output and "choice.md:" not in output)
        results.record("wrong-folder-miss", "Matching pages: 0;" in lookup_wiki_content(root, "skip file", "decisions"))
        results.record("broadening-recovers", "Matching pages: 2;" in lookup_wiki_content(root, "skip file"))
        for query in ("metadata-only", "related-only", "related-child-only", "backlink-only",
                      "unlisted-only", "root-only", "raw-only", "zzq_nonexistent_7391"):
            results.record("exclude-" + query, "Matching pages: 0;" in lookup_wiki_content(root, query))
        results.record("evidence-after-excluded-section", "choice.md:18" in lookup_wiki_content(root, "restored-evidence"))
        results.record("metadata-is-navigation-only",
                       "vendor claims" in page_text and "Matching pages: 0;" in lookup_wiki_content(root, "vendor claims reliability"))
        results.record("no-filter-index-headings", "## Concepts" in lookup_wiki_index(root) and "choice.md" not in lookup_wiki_index(root))
        output = lookup_wiki_index(root, "", "sources")
        results.record("index-folder-filter", "guide.md" in output and "choice.md" not in output)
        output = lookup_wiki_index(root, "", "concepts", offset=1)
        results.record("index-offset-past-end", "returned: 0" in output and "next page" not in output)
        results.record("root-catalog-navigation", "log.md" in lookup_wiki_index(root, "activity"))
        results.record("lookup-does-not-write", before == snapshot(root))

        for kind, lookup in (("index", lookup_wiki_index), ("content", lookup_wiki_content)):
            for kwargs in ({"folder": "typo"}, {"folder": "concepts/"}, {"folder": "../raw"},
                           {"limit": 13}, {"limit": 0}, {"offset": -1}):
                try:
                    lookup(root, "skip", **kwargs)
                except ValueError:
                    results.record(f"{kind}-rejects-{kwargs}", True)
                else:
                    results.record(f"{kind}-rejects-{kwargs}", False)
        try:
            lookup_wiki_content(root, " \t")
        except ValueError:
            results.record("content-rejects-empty-query", True)
        else:
            results.record("content-rejects-empty-query", False)

        unsafe_paths = ("../outside.md", str(root / "outside.md"), "concepts/../sources/guide.md",
                        "concepts//choice.md", "concepts/./choice.md", "concepts\\choice.md",
                        "concepts/missing.md", "concepts/escape.md", "concepts/cross-folder.md")
        (root / "outside.md").write_text("skip file", encoding="utf-8")
        (wiki / "concepts/escape.md").symlink_to(root / "outside.md")
        (wiki / "concepts/cross-folder.md").symlink_to(wiki / "sources/guide.md")
        for relative in unsafe_paths:
            index.write_text(f"| [Unsafe]({relative}) | skip file |\n", encoding="utf-8")
            for kind, lookup in (("index", lookup_wiki_index), ("content", lookup_wiki_content)):
                try:
                    lookup(root, "skip file")
                except ValueError as exc:
                    results.record(f"{kind}-rejects-path-{relative}", bool(str(exc)))
                else:
                    results.record(f"{kind}-rejects-path-{relative}", False)
        index.write_text(catalog, encoding="utf-8")
        page.write_text("---\ntitle: Unclosed\nskip file\n", encoding="utf-8")
        failed = subprocess.run([sys.executable, "-B", str(LOOKUP_SCRIPT), "content", "--query", "skip file"],
                                cwd=root, capture_output=True, text=True)
        results.record("cli-malformed-page-names-path", failed.returncode == 2
                       and "wiki/concepts/choice.md" in failed.stderr and "closing" in failed.stderr
                       and "Traceback" not in failed.stderr)

        # Every returned source window must be a literal substring of its source.
        cases = [
            ("late", "x" * 700 + " privacy gate " + "z" * 100, "privacy gate", False),
            ("dispersed", "privacy " + "x" * 700 + " gate", "privacy gate", True),
            ("repeated", "privacy " + "x" * 700 + " privacy gate", "privacy gate", False),
            ("unicode", "ß" * 600 + " Straße gate " + "z" * 600, "STRASSE gate", False),
            ("overlapping", "x" * 600 + " ababa " + "z" * 600, "aba bab", False),
            ("duplicates", "x" * 700 + " privacy gate", "privacy privacy gate", False),
            ("whitespace", "  privacy gate  \t", "privacy gate", False),
            ("short", "privacy gate choices", "privacy gate", False),
            ("long-term", "x" * 600 + "q" * 501, "q" * 501, True),
        ]
        for name, line, query, missing in cases:
            page.write_text("# Choice\n## Choices\n" + line + "\n", encoding="utf-8")
            output = lookup_wiki_content(root, query, "concepts")
            source, rendered = source_window(output)
            results.record("exact-window-" + name,
                           "choice.md:3 | choice | Choices" in output
                           and source in line and len(source) <= 500
                           and ("[some query terms omitted; open source line]" in rendered) == missing
                           and (missing or all(word in source.casefold() for word in query.casefold().split()))
                           and (len(line) > 500 or source == line))

        rng = random.Random(7391)
        generated_ok = True
        for _ in range(100):
            line = "ß" * rng.randrange(800) + " Straße " + "x" * rng.randrange(700) + " gate " + "z" * rng.randrange(800)
            page.write_text("# Choice\n" + line + "\n", encoding="utf-8")
            output = lookup_wiki_content(root, "strasse gate", "concepts")
            source, rendered = source_window(output)
            missing = not all(word in source.casefold() for word in ("strasse", "gate"))
            can_fit = line.index("gate") + 4 - line.index("Straße") <= 500
            generated_ok &= (source in line and len(source) <= 500
                             and ("[some query terms omitted; open source line]" in rendered) == missing
                             and (not can_fit or not missing) and "choice.md:2" in output)
        results.record("100-seeded-unicode-source-windows", generated_ok)

        page.write_bytes(b"---\r\ntitle: Choice\r\n---\r\n## Real section\r\n```md\r\n# False heading\r\n```\r\n  privacy gate  \r\n")
        output = lookup_wiki_content(root, "privacy gate", "concepts")
        results.record("crlf-and-fenced-heading", "choice.md:8 | Choice | Real section" in output
                       and source_window(output)[0] == "  privacy gate  ")
        # Only LF, CRLF and CR end a line. Another separator inside a line must
        # not shift the reported line number, relabel the section, or open an
        # excluded generated section.
        for sep in NON_MARKDOWN_LINE_SEPARATORS:
            code = f"U+{ord(sep):04X}"
            page.write_text(
                "# Choice\n## Real section\nalpha" + sep + "## Fake heading\nsepneedle here\n",
                encoding="utf-8",
            )
            output = lookup_wiki_content(root, "sepneedle", "concepts")
            results.record(f"separator-{code}-keeps-line-number-and-section",
                           "choice.md:4 | choice | Real section" in output, output)
            page.write_text(
                "# Choice\n## Real section\nbefore" + sep + "## Referenced by\nsepneedle here\n",
                encoding="utf-8",
            )
            output = lookup_wiki_content(root, "sepneedle", "concepts")
            results.record(f"separator-{code}-does-not-open-excluded-section",
                           "Matching pages: 1;" in output
                           and "choice.md:4 | choice | Real section" in output, output)
        # Catalog line numbers follow the same line model as page line numbers.
        for sep in NON_MARKDOWN_LINE_SEPARATORS:
            code = f"U+{ord(sep):04X}"
            index.write_text(
                "# Index\n## Concepts\n"
                "| [Choice](concepts/choice.md) | Local" + sep + "catalogword |\n"
                "| [Guide](sources/guide.md) | catnum-needle |\n"
                "## Sources\n",
                encoding="utf-8",
            )
            results.record(f"separator-{code}-catalog-row-stays-whole",
                           "wiki/index.md:3:" in lookup_wiki_index(root, "catalogword"),
                           lookup_wiki_index(root, "catalogword"))
            results.record(f"separator-{code}-keeps-catalog-row-number",
                           "wiki/index.md:4:" in lookup_wiki_index(root, "catnum-needle"),
                           lookup_wiki_index(root, "catnum-needle"))
            results.record(f"separator-{code}-keeps-catalog-heading-number",
                           "wiki/index.md:5: ## Sources" in lookup_wiki_index(root),
                           lookup_wiki_index(root))
        index.write_text(catalog, encoding="utf-8")
        page.write_text("# Choice\nprivacy\ngate\n", encoding="utf-8")
        results.record("same-line-only", "Matching pages: 0;" in lookup_wiki_content(root, "privacy gate"))
        page.write_text("# Choice\nEnforced by `_tools/capture_gate.py` in prose.\n```\n`fenced_decoy.py`\n```\n", encoding="utf-8")
        results.record(
            "content-matches-inline-code-but-not-fenced-code",
            "Matching pages: 1;" in lookup_wiki_content(root, "capture_gate.py")
            and "Matching pages: 0;" in lookup_wiki_content(root, "fenced_decoy.py"),
        )

        index.write_text("## Concepts\n" + "".join(
            f"| [Page {n}](concepts/page-{n}.md) | Test entry |\n" for n in range(15)
        ), encoding="utf-8")
        for n in range(15):
            (wiki / f"concepts/page-{n}.md").write_text("# Page\nskip file\n", encoding="utf-8")
        output = lookup_wiki_content(root, "skip file")
        results.record("twelve-page-default", "returned: 12" in output and "page-11.md:" in output and "page-12.md:" not in output)
        results.record("catalog-order", output.index("page-2.md:") < output.index("page-10.md:"))
        output = lookup_wiki_index(root, "test", limit=2, offset=3)
        results.record("index-pagination", "page-3.md" in output and "page-4.md" in output and "page-5.md" not in output)
        index.write_text(catalog + "| [Duplicate](concepts/choice.md) | Test |\n", encoding="utf-8")
        page.write_text("skip file", encoding="utf-8")
        results.record("duplicate-path-deduplication", "Matching pages: 2;" in lookup_wiki_content(root, "skip file"))
        page.write_text("---\ntitle: " + "x" * 20000 + "\n---\nskip file\n", encoding="utf-8")
        output = lookup_wiki_content(root, "skip file")
        results.record("content-output-cap", len(output) <= 12000 and "Output truncated" in output)
        index.write_text("| [Choice](concepts/choice.md) | " + "x" * 20000 + " |\n", encoding="utf-8")
        output = lookup_wiki_index(root, "choice")
        results.record("index-output-cap", len(output) <= 12000 and "Output truncated" in output)

        index.write_text("# Empty index\n", encoding="utf-8")
        results.record("empty-catalog", "Matches: 0;" in lookup_wiki_index(root)
                       and "Matching pages: 0;" in lookup_wiki_content(root, "skip"))
        index.unlink()
        failed = subprocess.run([sys.executable, "-B", str(LOOKUP_SCRIPT), "index"], cwd=root, capture_output=True, text=True)
        results.record("missing-catalog-error", failed.returncode == 2 and "wiki/index.md" in failed.stderr and "Traceback" not in failed.stderr)
        index.symlink_to(root / "outside.md")
        try:
            lookup_wiki_content(root, "skip")
        except ValueError:
            results.record("catalog-symlink-rejected", True)
        else:
            results.record("catalog-symlink-rejected", False)

        # Custom domain entity types registered in repo_root/_meta/entity-catalog.json work with lookup.
        index.unlink()
        (root / "_meta").mkdir()
        (root / "_meta/entity-catalog.json").write_text(
            '{"schema_version": 1, "description": "custom", "types": ['
            '{"folder": "experiments", "type": "experiment", "purpose": "Domain test.", '
            '"review_date": "optional", "authority_freshness": "contextual", '
            '"verification": "when-authority-requires"}]}',
            encoding="utf-8",
        )
        (wiki / "experiments").mkdir()
        (wiki / "experiments/trial.md").write_text("# Trial\ncustom domain needle\n", encoding="utf-8")
        index.write_text("## experiments/\n| [trial.md](experiments/trial.md) | Trial |\n", encoding="utf-8")
        results.record(
            "custom-repo-entity-catalog-supported",
            "wiki/experiments/trial.md:2" in lookup_wiki_content(root, "custom domain needle", "experiments")
            and "trial.md" in lookup_wiki_index(root, "", "experiments"),
        )
    return 0


class LookupTests(EvalTestCase):
    def test_suite(self) -> None:
        main()


if __name__ == "__main__":
    unittest.main(verbosity=2)
