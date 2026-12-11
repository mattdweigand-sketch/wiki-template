#!/usr/bin/env python3
"""Behavioral regression suite for _tools/rebuild_index.py and wiki_lookup.py glossary."""

from __future__ import annotations

import sys as _sys
from pathlib import Path as _Path
if str(_Path(__file__).resolve().parents[1]) not in _sys.path:
    _sys.path.insert(0, str(_Path(__file__).resolve().parents[1]))

import shutil
import stat
import subprocess
import sys
import tempfile
from pathlib import Path

from eval_lib import Results
from rebuild_index import build_index_markdown
from wiki_lookup import lookup_wiki_glossary

REPO_ROOT = Path(__file__).resolve().parents[2]
REBUILD_INDEX = REPO_ROOT / "_tools" / "rebuild_index.py"
LOOKUP = REPO_ROOT / "_tools" / "wiki_lookup.py"


def main() -> int:
    results = Results()
    check = results.record

    with tempfile.TemporaryDirectory(prefix="wiki-rebuild-index-eval-") as td:
        root = Path(td)
        (root / "_meta").mkdir()
        shutil.copy2(REPO_ROOT / "_meta" / "entity-catalog.json", root / "_meta" / "entity-catalog.json")
        (root / "tmp").mkdir()
        wiki = root / "wiki"
        (wiki / "concepts").mkdir(parents=True)
        (wiki / "sources").mkdir()

        (wiki / "overview.md").write_text("# Overview\nSummary.\n", encoding="utf-8")
        (wiki / "glossary.md").write_text(
            "---\ntitle: Glossary\n---\n\n# Glossary\n\n"
            "```markdown\n### Fenced Decoy\n**Definition:** Should never match.\n```\n\n"
            "## Core Terms\n\n"
            "### Generator-Verifier Split\n"
            "**Type:** principle\n"
            "**Definition:** Producers never verify their own work.\n\n"
            "### Context Routing\n"
            "**Type:** mental-model\n"
            "**Definition:** Folder structure routes agent attention via `_tools/capture_gate.py`.\n",
            encoding="utf-8",
        )
        (wiki / "concepts" / "alpha.md").write_text(
            "---\ntitle: Alpha\ntype: concept\ncreated: 2026-06-01\nupdated: 2026-06-01\n---\n\n"
            "# Alpha\n\nAlpha's first prose paragraph becomes the default summary.\n\nSecond paragraph.\n",
            encoding="utf-8",
        )
        (wiki / "concepts" / "curated.md").write_text(
            "---\ntitle: Curated\ntype: concept\ncreated: 2026-06-01\nupdated: 2026-06-01\n---\n\n"
            "Body text that differs from the curated index summary.\n",
            encoding="utf-8",
        )
        (wiki / "sources" / "explicit.md").write_text(
            "---\ntitle: Explicit\ntype: source\nsummary: Frontmatter summary with pipe | escaped\n"
            "created: 2026-06-02\nupdated: 2026-06-02\n---\n\nBody ignored when summary: is set.\n",
            encoding="utf-8",
        )
        (wiki / "index.md").write_text(
            "# Wiki Index\n\n---\n\n## Core Files\n\n| File | Summary |\n|---|---|\n"
            "| [overview.md](overview.md) | Overview map |\n\n---\n\n"
            "## concepts/\n\n| File | Summary |\n|---|---|\n"
            "| [curated.md](concepts/curated.md) | Hand-curated summary stays intact |\n"
            "| [deleted.md](concepts/deleted.md) | Stale row to prune |\n",
            encoding="utf-8",
        )

        # 1. --check fails when index is out of sync without modifying bytes or creating a lock file.
        before = (wiki / "index.md").read_text(encoding="utf-8")
        chk_fail = subprocess.run(
            [sys.executable, str(REBUILD_INDEX), "--repo-root", str(root), "--check"],
            capture_output=True, text=True,
        )
        check(
            "check-detects-out-of-sync-without-writing",
            chk_fail.returncode == 1
            and "out of sync" in chk_fail.stderr
            and (wiki / "index.md").read_text(encoding="utf-8") == before
            and not (root / "tmp" / ".wiki-index.lock").exists(),
            chk_fail.stderr,
        )

        # 2. Rebuild preserves 0o644 mode, curated summary, extracts new summary, honors frontmatter summary:, and prunes deleted row.
        (wiki / "index.md").chmod(0o644)
        run_rebuild = subprocess.run(
            [sys.executable, str(REBUILD_INDEX), "--repo-root", str(root)],
            capture_output=True, text=True,
        )
        rebuilt = (wiki / "index.md").read_text(encoding="utf-8")
        check(
            "rebuild-preserves-curated-adds-new-and-prunes-stale",
            run_rebuild.returncode == 0
            and stat.S_IMODE((wiki / "index.md").stat().st_mode) == 0o644
            and "| [curated.md](concepts/curated.md) | Hand-curated summary stays intact |" in rebuilt
            and "| [alpha.md](concepts/alpha.md) | Alpha's first prose paragraph becomes the default summary. |" in rebuilt
            and "| [explicit.md](sources/explicit.md) | Frontmatter summary with pipe \\| escaped |" in rebuilt
            and "deleted.md" not in rebuilt,
            rebuilt,
        )

        # 3. --check now exits 0.
        chk_pass = subprocess.run(
            [sys.executable, str(REBUILD_INDEX), "--repo-root", str(root), "--check"],
            capture_output=True, text=True,
        )
        check("check-passes-after-rebuild", chk_pass.returncode == 0, chk_pass.stderr)

        # 4. --set-summary updates a specific entry summary cleanly.
        set_sum = subprocess.run(
            [
                sys.executable, str(REBUILD_INDEX), "--repo-root", str(root),
                "--set-summary", "concepts/alpha.md", "Updated curated alpha summary",
            ],
            capture_output=True, text=True,
        )
        after_set = (wiki / "index.md").read_text(encoding="utf-8")
        check(
            "set-summary-updates-target-row",
            set_sum.returncode == 0
            and "| [alpha.md](concepts/alpha.md) | Updated curated alpha summary |" in after_set,
            after_set,
        )

        # 5. Glossary lookup finds headed terms and ignores fenced decoys.
        g_hit = lookup_wiki_glossary(root, "producers verify")
        check(
            "glossary-lookup-matches-definition",
            "Glossary matches: 1;" in g_hit
            and "Generator-Verifier Split" in g_hit,
            g_hit,
        )
        g_decoy = lookup_wiki_glossary(root, "Fenced Decoy")
        check(
            "glossary-lookup-ignores-fenced-examples",
            "Glossary matches: 0;" in g_decoy,
            g_decoy,
        )
        g_cli = subprocess.run(
            [sys.executable, str(LOOKUP), "glossary", "--query", "capture_gate"],
            cwd=root, capture_output=True, text=True,
        )
        check(
            "glossary-cli-subcommand-matches-inline-code",
            g_cli.returncode == 0 and "Context Routing" in g_cli.stdout,
            g_cli.stdout + g_cli.stderr,
        )

    return results.finish()


if __name__ == "__main__":
    raise SystemExit(main())
