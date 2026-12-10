#!/usr/bin/env python3
"""Regression eval for corpus_mix.py, plus the live corpus balance.

Guards the classifier (personal vs ai-work, segment-anchored matching, with the
folder-aware tie rule) so a broken keyword set or tie rule cannot silently pass,
then prints the live mix. Exits non-zero only on regression failure; the live
balance is informational.
"""

from __future__ import annotations

import subprocess
import sys
import tempfile
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "scripts"))
SCRIPT = REPO_ROOT / "scripts" / "corpus_mix.py"

from eval_lib import Results, page as _page  # noqa: E402  (after sys.path insert)


def page(tags: str) -> str:
    return _page(tags=tags, extra="agent_use_cases:\n  - x\n")


results = Results()
with tempfile.TemporaryDirectory() as td:
    root = Path(td) / "wiki"
    (root / "concepts").mkdir(parents=True)
    (root / "sources").mkdir(parents=True)
    (root / "concepts" / "p.md").write_text(page("financial-planning"))   # personal (stem)
    (root / "concepts" / "a.md").write_text(page("agent-harness"))        # ai-work
    (root / "concepts" / "n.md").write_text(page("gardening"))            # other (no keyword)
    (root / "concepts" / "tie.md").write_text(page("agent, health"))      # both, non-reading-log -> personal
    # Substring-collision lock (code:eval-rest#3 / content:corpus#2): the tag
    # 'email' contains 'ai' as a raw substring. Under the old `k in text` test it
    # classified as ai-work; segment-anchored matching must put it in 'other'.
    (root / "concepts" / "collide.md").write_text(page("email"))          # must NOT be ai-work
    # Segment-anchoring isolation (WP-4 review #1): 'reagent' contains the AI key
    # 'agent' as a raw substring but not as a hyphen segment, so it must land in
    # 'other'. This pins the segment matcher independently of the dropped 'ai'
    # key: reverting _tag_matches to raw substring (with 'agent' still a key)
    # reclassifies it as ai-work and fails the 'other 3' check below.
    (root / "concepts" / "seg.md").write_text(page("reagent"))            # must be 'other', not ai-work
    # Reading-log tie: a source matching BOTH sets must go ai-work, not personal,
    # so AI-industry reading is not hidden inside the personal bucket.
    (root / "sources" / "tie-src.md").write_text(page("agent, money"))    # both, sources/ -> ai-work
    proc = subprocess.run([sys.executable, str(SCRIPT), "--root", str(root)],
                          text=True, capture_output=True)
    out = proc.stdout
    checks = [
        # p + concepts-tie -> personal 2; collide('email') is 'other', proving the
        # substring false-positive is gone (would be ai-work under raw substring).
        ("classifies-personal", "personal 2 (" in out),
        # a + sources-tie -> ai-work 2 (sources tie breaks ai-work).
        ("classifies-ai-work", "ai-work 2 (" in out),
        # gardening + email + reagent -> other 3 (email and reagent land here,
        # not ai-work, pinning both the dropped 'ai' key and segment-anchoring).
        ("classifies-other-incl-collision", "other 3 (" in out),
        # both-match mass surfaced: concepts tie + sources tie = 2.
        ("reports-both-match", "Both-match pages (matched both keyword sets): 2" in out),
        ("exit-clean", proc.returncode == 0),
    ]
    for name, ok in checks:
        results.record(name, ok, "stdout: " + out.replace("\n", " | "))

with tempfile.TemporaryDirectory() as td:
    empty_root = Path(td) / "wiki"
    empty_root.mkdir()
    empty = subprocess.run(
        [sys.executable, str(SCRIPT), "--root", str(empty_root)],
        text=True,
        capture_output=True,
    )
    results.record(
        "empty-corpus-reports-real-zero",
        empty.returncode == 0
        and "Corpus mix (0 entity pages): personal 0 (0%), ai-work 0 (0%), other 0 (0%)"
        in empty.stdout
        and "ai-work : personal ratio = n/a (empty corpus)" in empty.stdout,
        f"exit {empty.returncode}; stdout: {empty.stdout.replace(chr(10), ' | ')}",
    )

print()
print("-- live corpus mix --")
live = subprocess.run([sys.executable, str(SCRIPT)], check=False)
results.record("corpus-live-exit-clean", live.returncode == 0,
               f"live child exit {live.returncode}")

sys.exit(results.finish())
