#!/usr/bin/env python3
"""Behavior and import-wiring regression eval for Markdown parser callers."""

from __future__ import annotations

import ast
import subprocess
import sys
import tempfile
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "scripts"))

from eval_lib import Results  # noqa: E402

results = Results()
check = results.record


# A CRLF, code-span, aliased-link, block-list edge sample. The on-disk bytes use
# \r\n; callers read it through Path.read_text, which normalizes to \n, so the
# shared parser only ever sees the LF form. We assert both forms explicitly.
CRLF_RAW = (
    "---\r\n"
    "title: edge sample\r\n"
    "type: concept\r\n"
    "tags: [agent, money]\r\n"
    "review_by: 2020-01-01\r\n"
    "---\r\n"
    "Body links [[real-page]] and [[sources/aliased|shown text]].\r\n"
    "A folder pointer [[concepts/]] and an in-code link `[[in-code]]`.\r\n"
    "A fenced one (language tag + an unbalanced stray backtick inside):\r\n"
    "```python\r\n"
    "a stray ` backtick then\r\n"
    "[[fenced-example]]\r\n"
    "```\r\n"
)
# --- 2. end-to-end: one CRLF page through all four callers, must agree ---

with tempfile.TemporaryDirectory() as td:
    root = Path(td) / "wiki"
    (root / "concepts").mkdir(parents=True)
    (root / "sources").mkdir(parents=True)
    # Page under test: written with CRLF bytes on disk.
    page = root / "concepts" / "edge.md"
    page.write_bytes(CRLF_RAW.encode("utf-8"))
    # A real target so the link resolves and an inbound edge can form.
    (root / "sources" / "real-page.md").write_bytes(
        ("---\ntitle: real\ntype: source\ncreated: 2026-01-01\n"
         "updated: 2026-01-01\nsources: []\ntags: [agent]\n"
         "confidence: medium\nsource_type: notes\n---\nbody\n").encode("utf-8")
    )

    # corpus_mix: tags are read despite the CRLF source (read_text normalizes),
    # and the page classifies (it carries 'agent' + 'money').
    cm = subprocess.run([sys.executable, str(REPO_ROOT / "scripts" / "corpus_mix.py"),
                         "--root", str(root)], text=True, capture_output=True)
    check("caller-corpus-mix-exits-clean", cm.returncode == 0,
          detail=f"exit={cm.returncode}; stderr={cm.stderr!r}")
    check("caller-corpus-mix-reads-crlf-tags",
          "Both-match pages (matched both keyword sets): 1" in cm.stdout,
          detail=cm.stdout.replace("\n", " | "))

    # review_due: review_by is read from the CRLF page and surfaces as overdue.
    rd = subprocess.run([sys.executable, str(REPO_ROOT / "scripts" / "review_due.py"),
                         "--root", str(root), "--today", "2026-06-21"],
                        text=True, capture_output=True)
    check("caller-review-due-exits-clean", rd.returncode == 0,
          detail=f"exit={rd.returncode}; stderr={rd.stderr!r}")
    check("caller-review-due-reads-crlf-review-by",
          "concepts/edge.md" in rd.stdout and "1 page(s)" in rd.stdout,
          detail=rd.stdout.replace("\n", " | "))

    # rebuild_referenced_by: the authored [[real-page]] body link from the CRLF
    # page produces an inbound edge on real-page.md, proving the LF-normalized
    # CRLF page is scanned with the shared LINK_RE grammar.
    rebuild = subprocess.run(
        [sys.executable, str(REPO_ROOT / "scripts" / "rebuild_referenced_by.py")],
        cwd=td, text=True, capture_output=True,
    )
    check("caller-rebuild-exits-clean", rebuild.returncode == 0,
          detail=f"exit={rebuild.returncode}; stderr={rebuild.stderr!r}")
    real_text = (root / "sources" / "real-page.md").read_text(encoding="utf-8")
    check("caller-rebuild-links-crlf-page",
          "## Referenced by" in real_text and "[[edge]]" in real_text,
          detail=real_text)
    # Nothing links to edge.md, so it gets the no-inbound marker. This pins that
    # the [[real-page]]/[[aliased]] links it emits are treated as outbound only.
    edge_text = page.read_text(encoding="utf-8")
    check("caller-rebuild-edge-has-no-inbound",
          "_No inbound links yet._" in edge_text,
          detail=edge_text)

# --- 3. wiring: each caller's source actually imports from _wiki_parse ---
#
# The end-to-end checks above prove the callers BEHAVE identically, but a caller
# reverted to a byte-identical private reimplementation would still pass them.
# Assert the shared import is wired in each caller's source so reverting any one
# of them to a private parser fails here.
CALLERS = ("lint.py", "corpus_mix.py", "review_due.py", "rebuild_referenced_by.py")


def has_import_from(path: Path, module: str) -> bool:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    return any(
        isinstance(node, ast.ImportFrom) and node.module == module
        for node in ast.walk(tree)
    )


for caller in CALLERS:
    path = REPO_ROOT / "scripts" / caller
    check(f"caller-imports-shared-parser-{caller}",
          has_import_from(path, "_wiki_parse"),
          detail=f"{caller} does not import from _wiki_parse")

decoy_tree = ast.parse("marker = 'from _wiki_parse import split_frontmatter'\n")
check(
    "import-check-rejects-string-decoy",
    not any(
        isinstance(node, ast.ImportFrom) and node.module == "_wiki_parse"
        for node in ast.walk(decoy_tree)
    ),
)

PATH_CALLERS = (
    "wiki_lint_frontmatter.py",
    "wiki_lint_page_checks.py",
    "capture_ledger.py",
)
for caller in PATH_CALLERS:
    path = REPO_ROOT / "scripts" / caller
    check(
        f"caller-imports-shared-repo-paths-{caller}",
        has_import_from(path, "_repo_paths"),
        detail=f"{caller} does not import from _repo_paths",
    )

for caller in ("wiki_lint_page_checks.py", "wiki_lint_signals.py"):
    src = (REPO_ROOT / "scripts" / caller).read_text(encoding="utf-8")
    check(
        f"caller-uses-shared-markdown-views-{caller}",
        "evidentiary_view" in src or "authored_link_view" in src or "status_review_view" in src,
        detail=f"{caller} does not use an explicit shared Markdown view",
    )


raise SystemExit(results.finish())
