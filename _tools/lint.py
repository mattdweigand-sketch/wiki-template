#!/usr/bin/env python3
"""Deterministic wiki lint plus overdue-review and synthesis reminders."""

from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
import urllib.parse
from datetime import date
from pathlib import Path, PurePosixPath

from _wiki import (
    FENCE_OPEN_RE,
    HEADING_RE,
    KEBAB_RE,
    MAINTENANCE_DIR,
    MAINTENANCE_META_PAGES,
    MD_LINK_RE,
    META_PAGES,
    ROOT_META_PAGES,
    SOURCE_NONSLUG_PREFIX_RE,
    TRAILING_HASH_RE,
    URI_SCHEME_RE,
    WIKILINK_RE,
    ParsedPage,
    extract_source_paths,
    get_entity_pages,
    is_forbidden_raw_path,
    is_http_url,
    load_folder_types,
    load_raw_buckets,
    load_vocabularies,
    mask_markdown,
    parse_iso_date,
    parse_log_entry_date,
    parse_log_entry_type,
)

LintFailure = tuple[str, str, str]

ROOT_ALLOWED_FILES = frozenset({".git", ".gitignore", "AGENTS.md", "LICENSE", "README.md"})
ROOT_ALLOWED_DIRS = frozenset({
    ".agents", ".git", ".github", "_meta", "_shared", "_templates", "_tools", "deliverables", "raw", "tmp", "wiki", "workflows",
})
BASE_KEYS = frozenset({"title", "type", "created", "updated", "sources", "tags", "confidence"})
OPTIONAL_OP_PATHS = frozenset({"_meta/lookup-benchmark.json"})
DATE_PREFIX_RE = re.compile(r"^\d{4}-\d{2}-\d{2}-")
OPEN_Q_RE = re.compile(r"^##+ Open [Qq]uestions", re.M)
RELATED_LABEL_RE = re.compile(r"^-\s+([A-Za-z][A-Za-z ]*?):\s.*\[.+\]\(")
CONTRADICTION_STATUS_RE = re.compile(r"^###\s+\[Status:\s*([^\]]+?)\s*\]", re.I)
WORKFLOW_REF_RE = re.compile(r"`(workflows/[A-Za-z0-9._/-]+\.md)`")
OP_PATH_RE = re.compile(
    r"(?<![\w./-])(?:\./)?(?:"
    r"(?:workflows|_meta|_shared|_templates|_tools|\.agents)/[\w.-]+(?:/[\w.-]+)*\.(?:md|py|json)"
    r"|wiki/(?:overview|glossary|index)\.md"
    r"|wiki/_maintenance/[\w.-]+\.md"
    r")(?![\w/-])"
)
GFM_STRIP_RE = re.compile(r"[^\w\s-]")
STRAY_TAGS = ("</content>", "</invoke>", "<parameter")
SYNTHESIS_BURST_THRESHOLD = 8


def _gfm_slugs(text: str) -> set[str]:
    parsed = ParsedPage(Path("<mem>"), text)
    masked = mask_markdown(parsed.body, mask_inline_code=False).replace("\x00", " ")
    slugs: set[str] = set()
    counts: dict[str, int] = {}
    for line in masked.splitlines():
        if m := HEADING_RE.match(line):
            raw_h = TRAILING_HASH_RE.sub("", m.group(2)).strip().replace("`", "")
            base = GFM_STRIP_RE.sub("", raw_h.lower()).replace(" ", "-")
            seen = counts.get(base, 0)
            slugs.add(base if seen == 0 else f"{base}-{seen}")
            counts[base] = seen + 1
    return slugs


def _check_links(
    doc: Path,
    masked_body: str,
    repo_root: Path,
    anchor_cache: dict[Path, set[str]],
    resolve_cache: dict[tuple[Path, str], tuple[Path, bool, bool]],
    *,
    code: str,
    label: str,
) -> list[LintFailure]:
    fails: list[LintFailure] = []
    parent = doc.parent
    for m in MD_LINK_RE.finditer(masked_body):
        raw_target = m.group(1).strip().strip("<>")
        if not raw_target or URI_SCHEME_RE.match(raw_target):
            continue
        target, _, frag = raw_target.split("?", 1)[0].partition("#")
        target_path = urllib.parse.unquote(target)
        key = (parent, target_path) if target_path else (doc, "")
        if key not in resolve_cache:
            cand = (parent / target_path).resolve() if target_path else doc.resolve()
            resolve_cache[key] = (cand, cand.is_relative_to(repo_root), cand.exists())
        cand, in_repo, exists = resolve_cache[key]
        if not in_repo:
            fails.append((code, label, f"link escapes repo: {raw_target}"))
        elif not exists:
            fails.append((code, label, f"broken link: {raw_target}"))
        elif frag and cand.is_file() and cand.suffix.lower() == ".md":
            if cand not in anchor_cache:
                anchor_cache[cand] = _gfm_slugs(cand.read_text(encoding="utf-8"))
            if frag.lower() not in anchor_cache[cand]:
                fails.append((code, label, f"broken anchor: {raw_target}"))
    return fails


def _check_git_raw(repo_root: Path) -> list[LintFailure]:
    if not (repo_root / ".git").exists():
        return []
    res = subprocess.run(
        ["git", "ls-files", "-z", "--", ":(icase)raw"], cwd=repo_root, capture_output=True, check=False
    )
    if res.returncode != 0:
        return [("raw-tracked", "raw/", "cannot inspect git index for raw/ paths")]
    return [
        ("raw-tracked", p, "raw/ artifact must never be tracked in Git")
        for entry in res.stdout.split(b"\0")
        if entry and is_forbidden_raw_path(p := entry.decode("utf-8", "replace"))
    ]


def _check_structure(
    repo_root: Path,
    folder_types: dict[str, str],
    raw_buckets: frozenset[str],
    *,
    allow_missing_raw: bool,
) -> list[LintFailure]:
    fails: list[LintFailure] = []
    skip = {".git", "raw", "tmp", "deliverables", "__pycache__"}
    for dirpath, dirnames, filenames in os.walk(repo_root):
        dirnames[:] = sorted(d for d in dirnames if d not in skip)
        if ".DS_Store" in filenames:
            rel = (Path(dirpath) / ".DS_Store").relative_to(repo_root).as_posix()
            fails.append(("os-metadata", rel, "remove .DS_Store"))

    for p in sorted(repo_root.iterdir()):
        if (p.is_dir() and p.name not in ROOT_ALLOWED_DIRS) or (p.is_file() and p.name not in ROOT_ALLOWED_FILES):
            fails.append(("repo-structure", p.name, "unexpected top-level entry"))

    wiki_root = repo_root / "wiki"
    if not wiki_root.is_dir():
        return [*fails, ("wiki-structure", "wiki/", "missing wiki directory")]

    allowed_root_files = {f"{n}.md" for n in ROOT_META_PAGES}
    allowed_maint_files = {f"{n}.md" for n in MAINTENANCE_META_PAGES}
    for p in sorted(wiki_root.iterdir()):
        rel = p.relative_to(repo_root).as_posix()
        if p.is_file() and p.name not in allowed_root_files:
            fails.append(("wiki-structure", rel, "unexpected file in wiki/"))
        elif p.is_dir():
            if p.name == "_maintenance":
                for c in sorted(p.iterdir()):
                    if not c.is_file() or c.name not in allowed_maint_files:
                        fails.append(("wiki-structure", c.relative_to(repo_root).as_posix(), "unexpected wiki/_maintenance/ entry"))
            elif p.name not in folder_types:
                fails.append(("wiki-structure", rel, "unexpected folder in wiki/"))
            else:
                for c in sorted(p.iterdir()):
                    if c.is_dir() or (c.name != ".gitkeep" and c.suffix != ".md"):
                        fails.append(("wiki-structure", c.relative_to(repo_root).as_posix(), "entity folder may only contain direct .md files"))

    domain_path = repo_root / MAINTENANCE_DIR / "domain.md"
    if not domain_path.is_file():
        fails.append(("domain-config", domain_path.relative_to(repo_root).as_posix(), "missing domain.md"))
    else:
        dp = ParsedPage(domain_path, domain_path.read_text(encoding="utf-8"))
        if (dp.fm or {}).get("status", "").strip() != "configured":
            fails.append(("domain-config", domain_path.relative_to(repo_root).as_posix(), "status must be configured"))

    raw_root = repo_root / "raw"
    if raw_root.is_dir() and not allow_missing_raw:
        for p in sorted(raw_root.iterdir()):
            rel = p.relative_to(repo_root).as_posix()
            if p.is_file() and p.name.casefold() in {".gitkeep", "readme.md", ".ds_store"}:
                continue
            if p.is_file():
                fails.append(("raw-structure", rel, "place raw files inside a registered bucket subfolder"))
            elif p.is_dir() and p.name not in raw_buckets:
                fails.append(("raw-structure", rel, "unregistered raw/ bucket (see _meta/raw-buckets.json)"))
    return fails


def _check_entity_page(
    path: Path,
    parsed: ParsedPage,
    source_slugs: set[str],
    folder_types: dict[str, str],
    vocab: dict[str, frozenset[str]],
    raw_buckets: frozenset[str],
    repo_root: Path,
    anchor_cache: dict[Path, set[str]],
    resolve_cache: dict[tuple[Path, str], tuple[Path, bool, bool]],
    *,
    allow_missing_raw: bool,
) -> list[LintFailure]:
    rel = path.relative_to(repo_root / "wiki").as_posix()
    folder, stem = path.parent.name, path.stem
    fails: list[LintFailure] = []
    if not KEBAB_RE.match(stem):
        fails.append(("filename", rel, "not lowercase kebab-case"))
    if DATE_PREFIX_RE.match(stem):
        fails.append(("filename", rel, "has leading date prefix"))
    if parsed.fm is None:
        return [*fails, ("frontmatter", rel, f"missing or malformed frontmatter: {parsed.fm_error or 'none'}")]

    fm = parsed.fm
    required = set(BASE_KEYS) | ({"source_type"} if folder == "sources" else {"agent_use_cases"})
    if missing := sorted(required - set(fm)):
        fails.append(("frontmatter", rel, "missing keys: " + ", ".join(missing)))
    for k in sorted(({"title", "type", "created", "updated", "confidence"} | ({"source_type"} if folder == "sources" else set())) & set(fm)):
        if not fm[k].strip():
            fails.append(("frontmatter", rel, f"{k} must be nonempty"))
    if folder != "sources" and "agent_use_cases" in fm and not parsed.fm_lists.get("agent_use_cases"):
        fails.append(("frontmatter", rel, "agent_use_cases must be a nonempty list"))
    if "type" in fm and fm["type"].strip() != folder_types.get(folder):
        fails.append(("type", rel, f"type '{fm['type']}' does not match folder '{folder}'"))
    conf = fm.get("confidence", "").strip()
    if conf and conf not in vocab["confidence"]:
        fails.append(("confidence", rel, f"invalid confidence '{conf}'"))
    if folder == "sources":
        st = fm.get("source_type", "").strip()
        if st and st not in vocab["source_types"]:
            fails.append(("source-type", rel, f"invalid source_type '{st}'"))
        if "sources" in fm and not parsed.source_items:
            fails.append(("frontmatter", rel, "source page must declare at least one source"))
    elif "source_type" in fm:
        fails.append(("source-type", rel, "source_type is only valid on wiki/sources/ pages"))
    for dk in ("created", "updated", "review_by"):
        if (val := fm.get(dk, "").strip()) and parse_iso_date(val) is None:
            fails.append(("date", rel, f"{dk} '{val}' is not YYYY-MM-DD"))

    title = fm.get("title", "").strip()
    if title:
        h1 = parsed.leading_h1()
        if h1 is None:
            fails.append(("missing-h1", rel, "must begin with '# <Title>' matching frontmatter title"))
        elif h1 != title:
            fails.append(("h1-title-mismatch", rel, f"leading H1 {h1!r} != title {title!r}"))

    for item in parsed.source_items:
        if item in {"synthesis", "wiki/synthesis.md", "wiki/_maintenance/synthesis.md"}:
            fails.append(("synthesis-as-source", rel, "cite original pages instead of synthesis ledger"))
            continue
        if SOURCE_NONSLUG_PREFIX_RE.match(item) or is_http_url(item):
            continue
        raws, wikis = extract_source_paths(item, repo_root=repo_root)
        for rref in raws:
            clean = rref.rstrip("/")
            parts = PurePosixPath(clean).parts
            if ".." in parts or len(parts) < 3 or parts[1] not in raw_buckets:
                fails.append(("source-ref", rel, f"invalid raw path or bucket: {rref!r}"))
            elif not allow_missing_raw and not (repo_root / clean).exists():
                fails.append(("source-ref", rel, f"raw path missing on disk: {rref!r}"))
        for wref in wikis:
            cand = (repo_root / wref).resolve()
            if not cand.is_relative_to(repo_root / "wiki") or not cand.is_file():
                fails.append(("source-ref", rel, f"missing wiki source path: {wref!r}"))
        if not raws and not wikis:
            if KEBAB_RE.match(item):
                if item not in source_slugs:
                    fails.append(("source-ref", rel, f"source slug '{item}' has no wiki/sources/ page"))
            else:
                fails.append(("source-ref", rel, f"unrecognized source reference: {item!r}"))

    masked = parsed.masked_body.replace("\x00", " ")
    if wl := WIKILINK_RE.findall(masked):
        fails.append(("wikilink-syntax", rel, f"use relative Markdown links instead of {wl[0]}"))
    fails.extend(_check_links(path, masked, repo_root, anchor_cache, resolve_cache, code="broken-link", label=rel))

    body_no_rel = parsed.body_without_related()
    if folder != "sources" and not OPEN_Q_RE.search(body_no_rel):
        fails.append(("open-questions", rel, "missing '## Open questions / gaps' section"))
    if conf == "low" and not re.search(r"confidence", body_no_rel, re.I):
        fails.append(("confidence-restate", rel, "low confidence must be restated in page body"))
    for line in parsed.section_body("Related pages").splitlines():
        if (lm := RELATED_LABEL_RE.match(line)) and lm.group(1) not in vocab["related_labels"]:
            fails.append(("related-label", rel, f"invalid Related pages label '{lm.group(1)}:'"))
    for tag in STRAY_TAGS:
        if tag in masked:
            fails.append(("stray-tag", rel, f"stray tool artifact '{tag}'"))
    return fails


def _check_governance_and_meta(
    repo_root: Path,
    entity_rels: set[str],
    anchor_cache: dict[Path, set[str]],
    resolve_cache: dict[tuple[Path, str], tuple[Path, bool, bool]],
) -> list[LintFailure]:
    fails: list[LintFailure] = []
    wiki_root = repo_root / "wiki"

    gov_docs = [
        repo_root / n
        for n in (
            "AGENTS.md",
            "README.md",
            "raw/README.md",
            "_meta/schema.md",
            "_meta/design-notes.md",
            "wiki/overview.md",
            "wiki/_maintenance/domain.md",
        )
        if (repo_root / n).is_file()
    ]
    for sub in ("workflows", "_shared"):
        if (repo_root / sub).is_dir():
            gov_docs.extend(sorted((repo_root / sub).rglob("*.md")))
    skill_docs = sorted((repo_root / ".agents/skills").glob("wiki-*/SKILL.md")) if (repo_root / ".agents/skills").is_dir() else []

    for doc in (*gov_docs, *skill_docs):
        rel = doc.relative_to(repo_root).as_posix()
        text = doc.read_text(encoding="utf-8")
        parsed = ParsedPage(doc, text)
        masked = parsed.masked_body.replace("\x00", " ")
        fails.extend(_check_links(doc, masked, repo_root, anchor_cache, resolve_cache, code="doc-link", label=rel))
        for lineno, line in enumerate(text.splitlines(), 1):
            for ref in OP_PATH_RE.findall(line):
                clean_ref = ref.removeprefix("./")
                if clean_ref in OPTIONAL_OP_PATHS:
                    continue
                if ".." in clean_ref.split("/") or not (repo_root / clean_ref).is_file():
                    fails.append(("stale-path", rel, f"line {lineno}: {ref}"))

    for sdoc in skill_docs:
        rel = sdoc.relative_to(repo_root).as_posix()
        sp = ParsedPage(sdoc, sdoc.read_text(encoding="utf-8"))
        if sp.fm is None or sp.fm.get("name", "").strip() != sdoc.parent.name or not sp.fm.get("description", "").strip():
            fails.append(("skill-wrapper", rel, "skill frontmatter must match folder name with nonempty description"))
        else:
            wrefs = WORKFLOW_REF_RE.findall(sp.body)
            if not wrefs:
                fails.append(("skill-wrapper", rel, "skill wrapper must reference a workflows/*.md file"))
            for r in wrefs:
                if not (repo_root / r).is_file():
                    fails.append(("skill-wrapper", rel, f"missing workflow target: {r}"))

    for name in sorted(META_PAGES - {"log"}):
        mpath = wiki_root / (f"_maintenance/{name}.md" if name in MAINTENANCE_META_PAGES else f"{name}.md")
        if not mpath.is_file():
            continue
        mrel = mpath.relative_to(wiki_root).as_posix()
        mp = ParsedPage(mpath, mpath.read_text(encoding="utf-8"))
        masked = mp.masked_body.replace("\x00", " ")
        fails.extend(_check_links(mpath, masked, repo_root, anchor_cache, resolve_cache, code="meta-link", label=mrel))
        if wl := WIKILINK_RE.findall(masked):
            fails.append(("wikilink-syntax", mrel, f"use relative Markdown links instead of {wl[0]}"))
        for tag in STRAY_TAGS:
            if tag in masked:
                fails.append(("stray-tag", mrel, f"stray tool artifact '{tag}'"))

    contr = wiki_root / "_maintenance/contradictions.md"
    if contr.is_file():
        cp = ParsedPage(contr, contr.read_text("utf-8"))
        sec: str | None = None
        for i, line in enumerate(cp.masked_body.splitlines(), cp.body_start_line):
            if line.startswith("## "):
                h = line[3:].strip().casefold()
                sec = h if h in {"open", "resolved"} else None
            elif sec and (m := CONTRADICTION_STATUS_RE.match(line)):
                st = m.group(1).strip().casefold()
                if (sec == "open" and st != "open") or (sec == "resolved" and st == "open"):
                    fails.append(("contradictions-section", "_maintenance/contradictions.md", f"line {i}: status '{st}' under '## {sec}'"))

    log_path = wiki_root / "_maintenance/log.md"
    if log_path.is_file():
        close_re: re.Pattern[str] | None = None
        for i, line in enumerate(log_path.read_text(encoding="utf-8").splitlines(), 1):
            if close_re is not None:
                if close_re.match(line):
                    close_re = None
                elif line.startswith("## "):
                    fails.append(("log-header", "_maintenance/log.md", f"line {i}: fenced '## ' line"))
            elif fm := FENCE_OPEN_RE.match(line):
                close_re = re.compile(rf"^[ ]{{0,3}}{re.escape(fm.group(1)[0])}{{{len(fm.group(1))},}}[ \t]*$")
            elif line.startswith("## ") and parse_log_entry_date(line) is None:
                fails.append(("log-header", "_maintenance/log.md", f"line {i}: bad log header {line!r}"))

    idx_path = wiki_root / "index.md"
    if not idx_path.is_file():
        fails.append(("index-missing", "wiki/index.md", "missing wiki/index.md"))
    else:
        idx_targets: set[str] = set()
        idx_dups: set[str] = set()
        for t in re.findall(r"\]\(([^)]+?\.md)\)", ParsedPage(idx_path, idx_path.read_text("utf-8")).masked_body):
            if "://" not in t:
                (idx_dups if t in idx_targets else idx_targets).add(t)
        meta_rels = {f"{n}.md" for n in ROOT_META_PAGES} | {f"_maintenance/{n}.md" for n in MAINTENANCE_META_PAGES}
        fails.extend(("index-missing", r, "missing row in wiki/index.md") for r in sorted(entity_rels - idx_targets))
        fails.extend(("index-stale", t, "wiki/index.md points to missing page") for t in sorted(idx_targets - entity_rels - meta_rels))
        fails.extend(("index-duplicate", t, "duplicate row in wiki/index.md") for t in sorted(idx_dups - meta_rels))
    return fails


def run_lint(repo_root: Path, *, allow_missing_raw: bool = False) -> tuple[list[LintFailure], list[str], int]:
    """Return (failures, reminders, entity_page_count)."""
    root = repo_root.resolve()
    wiki_root = root / "wiki"
    folder_types = load_folder_types(root)
    vocab = load_vocabularies(root)
    raw_buckets = load_raw_buckets(root)

    fails: list[LintFailure] = []
    fails.extend(_check_git_raw(root))
    fails.extend(_check_structure(root, folder_types, raw_buckets, allow_missing_raw=allow_missing_raw))

    pages = get_entity_pages(wiki_root)
    parsed_pages: dict[Path, ParsedPage] = {}
    for p in pages:
        try:
            parsed_pages[p] = ParsedPage(p, p.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError) as exc:
            fails.append(("encoding", p.relative_to(wiki_root).as_posix(), str(exc)))

    by_stem: dict[str, list[Path]] = {}
    for p in pages:
        by_stem.setdefault(p.stem, []).append(p)
        if p.stem in META_PAGES:
            fails.append(("duplicate-stem", p.relative_to(wiki_root).as_posix(), f"collides with meta page '{p.stem}'"))
    for stem, group in sorted(by_stem.items()):
        if len(group) > 1:
            others = ", ".join(q.relative_to(wiki_root).as_posix() for q in group)
            for p in group:
                fails.append(("duplicate-stem", p.relative_to(wiki_root).as_posix(), f"duplicate stem '{stem}': {others}"))

    source_slugs = {p.stem for p in pages if p.parent.name == "sources"}
    entity_rels = {p.relative_to(wiki_root).as_posix() for p in pages}
    anchor_cache: dict[Path, set[str]] = {}
    resolve_cache: dict[tuple[Path, str], tuple[Path, bool, bool]] = {}
    for p, parsed in parsed_pages.items():
        fails.extend(
            _check_entity_page(
                p, parsed, source_slugs, folder_types, vocab, raw_buckets, root, anchor_cache, resolve_cache,
                allow_missing_raw=allow_missing_raw,
            )
        )
    fails.extend(_check_governance_and_meta(root, entity_rels, anchor_cache, resolve_cache))

    reminders: list[str] = []
    today = date.today()
    for p, parsed in parsed_pages.items():
        if parsed.fm and (rb := parse_iso_date(parsed.fm.get("review_by", ""))) is not None and rb <= today:
            reminders.append(f"review_due: {p.relative_to(wiki_root).as_posix()} (review_by {rb.isoformat()})")
    log_path = wiki_root / "_maintenance/log.md"
    if log_path.is_file():
        ingests = 0
        for line in log_path.read_text(encoding="utf-8").splitlines():
            et = parse_log_entry_type(line) or ""
            ingests = 0 if et.startswith("synthesis") else (ingests + 1 if et == "ingest" else ingests)
        if ingests >= SYNTHESIS_BURST_THRESHOLD:
            reminders.append(f"synthesis_due: {ingests} ingests since last synthesis (threshold {SYNTHESIS_BURST_THRESHOLD})")
    return list(dict.fromkeys(fails)), reminders, len(pages)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--tier1", action="store_true", help="Deterministic checks only (suppress reminders)")
    ap.add_argument("--allow-missing-raw", action="store_true", help="Skip checking raw/ files on disk (for CI)")
    ap.add_argument("--repo-root", type=Path, default=Path.cwd())
    args = ap.parse_args(argv)

    fails, reminders, count = run_lint(args.repo_root, allow_missing_raw=args.allow_missing_raw)
    print(f"Wiki lint: {count} entity pages")
    if not fails:
        print("  all deterministic checks passed")
    else:
        for code, loc, msg in fails[:50]:
            print(f"  [{code}] {loc}: {msg}")
        if len(fails) > 50:
            print(f"  ... and {len(fails) - 50} more")
    if not args.tier1 and reminders:
        print("\nReminders (non-blocking):")
        for r in reminders:
            print(f"  {r}")
    print(f"\nSummary: {len(fails)} failure(s)" + ("" if args.tier1 else f"; {len(reminders)} reminder(s)"))
    return 1 if fails else 0


if __name__ == "__main__":
    raise SystemExit(main())
