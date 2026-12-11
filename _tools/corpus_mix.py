#!/usr/bin/env python3
"""Report the AI/work vs personal-life balance of the corpus.

The wiki's stated purpose is a personal and work life-context layer, but it can
drift into an AI-industry reading log without anyone noticing. This surfaces the
balance as a number each run so drift is visible. It measures and reports only;
it never caps or fails.

Classification is by frontmatter tags against two transparent keyword sets.
Matching is whole-tag/segment aware (a keyword must equal a tag, be a hyphen
segment of it, or be a prefix/suffix segment), not a raw substring, so a tag
like `email` no longer matches the AI keyword `ai`. A page is "personal" if any
tag matches a personal keyword, "ai-work" if any tag matches an AI/work keyword,
and "other" if neither set matches.

Tie rule (a page matching BOTH sets): in the reading-log folders (sources/,
analyses/) ai-work wins the tie, because folding an AI-industry source into
"personal" just because it also carries a personal keyword would hide the exact
drift this script exists to surface. Everywhere else personal wins the tie (the
life-context layer we want to protect). The count of both-match pages is printed
so the tie mass is visible rather than buried inside one bucket.

"other" is a real category, not a rounding remainder: it holds pages whose tags
match neither set (e.g. relationships, hobbies, uncategorized work). The signal
is directional, not exact.
"""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

from _wiki_parse import FrontmatterError, frontmatter_block, split_quoted_csv

PERSONAL_KEYWORDS = (
    "financ", "money", "wealth", "portfolio", "invest", "real-estate", "relocation",
    "municipality", "county", "home", "house", "mortgage", "loan", "tax-strategy", "taxes",
    "property-tax", "compensation", "comp-plan",
    "quota", "salary", "equity", "offer", "career", "job", "family", "spouse", "kids",
    "health", "fitness", "medical", "purchase", "vehicle", "receipt", "personal",
    "relationship", "people", "hobby", "travel", "property", "household",
)
AI_WORK_KEYWORDS = (
    "agent", "llm", "model", "harness", "mcp", "rag", "token", "prompt",
    "context", "enterprise-ai", "saas", "inference", "compute", "semiconductor",
    "frontier-lab", "foundation-model", "benchmark", "orchestration",
    "verification", "monetization", "gtm", "automation", "workflow",
    "ai-agent", "ai-work", "genai", "artificial-intelligence",
    "work", "sales", "colleague", "employer",
)

# Folders that are reading-log surfaces: an AI-industry source here should not be
# absorbed into "personal" just because it also carries a personal keyword.
READING_LOG_FOLDERS = ("sources", "analyses")


def tags_of(fm: str) -> list[str]:
    m = re.search(r"^tags:\s*\[(.*?)\]", fm, re.M)
    if m:
        return [t.lower() for t in split_quoted_csv(m.group(1))]
    m_inline = re.search(r"^tags:[ \t]+(\S.*)$", fm, re.M)
    if m_inline and not m_inline.group(1).startswith("#"):
        return [t.lower() for t in split_quoted_csv(m_inline.group(1))]
    m = re.search(r"^tags:\s*\n((?:\s*-\s+.*\n?)+)", fm, re.M)
    if not m:
        return []
    out = []
    for line in m.group(1).splitlines():
        item = re.match(r"\s*-\s+(.*)$", line)
        if item:
            out.append(item.group(1).strip().strip('"\'').lower())
    return [t for t in out if t]


def _tag_matches(tag: str, key: str) -> bool:
    """Segment-anchored match, not a raw substring.

    The tag is split into hyphen segments. A single-segment key matches when any
    segment equals the key or BEGINS with the key (segment-prefix). The prefix
    rule keeps intentional stems like `financ` -> `financial`/`financing` and
    `invest` -> `investment` working, while the segment anchor stops a key from
    matching mid-word: `ai` no longer matches the tag `email` (segment `email`
    does not start with `ai`), which the old raw-substring `in` test did.

    A multi-segment key (e.g. `real-estate`, `comp-plan`) is matched against the
    whole tag: the tag must equal it or begin with it followed by a hyphen.
    """
    if "-" in key:
        return tag == key or tag.startswith(key + "-")
    return any(seg == key or seg.startswith(key) for seg in tag.split("-"))


def matches_any(tags, keywords) -> bool:
    return any(_tag_matches(t, k) for t in tags for k in keywords)


def classify(tags, folder: str | None = None):
    personal = matches_any(tags, PERSONAL_KEYWORDS)
    ai_work = matches_any(tags, AI_WORK_KEYWORDS)
    if personal and ai_work and folder in READING_LOG_FOLDERS:
        return "ai-work"  # reading-log folders: ai-work wins the tie
    if personal:
        return "personal"  # elsewhere personal wins ties: the layer we protect
    if ai_work:
        return "ai-work"
    return "other"


def main() -> int:
    ap = argparse.ArgumentParser(description="Report corpus AI/work vs personal balance.")
    ap.add_argument("--root", default="wiki")
    args = ap.parse_args()
    root = Path(args.root)
    counts = {"personal": 0, "ai-work": 0, "other": 0}
    by_folder = {}
    both_match = 0  # pages whose tags match BOTH keyword sets (the tie mass)
    if not root.exists():
        total = 0
        print("Corpus mix (0 entity pages): personal 0 (0%), ai-work 0 (0%), other 0 (0%)")
        print("ai-work : personal ratio = n/a (empty corpus)")
        return 0
    for p in sorted(root.rglob("*.md")):
        if p.is_symlink() or not p.is_file():
            continue
        parts = p.relative_to(root).parts
        if len(parts) != 2 or parts[0].startswith("_"):
            continue
        try:
            fm = frontmatter_block(p.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, FrontmatterError):
            continue
        tags = tags_of(fm)
        if matches_any(tags, PERSONAL_KEYWORDS) and matches_any(tags, AI_WORK_KEYWORDS):
            both_match += 1
        cls = classify(tags, parts[0])
        counts[cls] += 1
        by_folder.setdefault(parts[0], {"personal": 0, "ai-work": 0, "other": 0})[cls] += 1

    total = sum(counts.values())
    pct = lambda n: "0%" if total == 0 else f"{100 * n / total:.0f}%"
    print(f"Corpus mix ({total} entity pages): "
          f"personal {counts['personal']} ({pct(counts['personal'])}), "
          f"ai-work {counts['ai-work']} ({pct(counts['ai-work'])}), "
          f"other {counts['other']} ({pct(counts['other'])})")
    if total == 0:
        print("ai-work : personal ratio = n/a (empty corpus)")
    elif counts["personal"] == 0:
        print("ai-work : personal ratio = n/a (no personal pages)")
    else:
        ratio = counts["ai-work"] / counts["personal"]
        print(f"ai-work : personal ratio = {ratio:.1f} : 1")
    print(f"Both-match pages (matched both keyword sets): {both_match} "
          f"(ties broken ai-work in {'/'.join(READING_LOG_FOLDERS)}, personal elsewhere)")
    print("By folder (personal / ai-work / other):")
    for folder in sorted(by_folder):
        c = by_folder[folder]
        print(f"  {folder:12s} {c['personal']:4d} / {c['ai-work']:4d} / {c['other']:4d}")
    return 0


__all__ = []


if __name__ == "__main__":
    sys.exit(main())
