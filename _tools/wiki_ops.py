#!/usr/bin/env python3
"""Unified wiki maintenance operations: sync, log-append, rotate-log, review-due."""

from __future__ import annotations

import argparse
import re
import sys
import urllib.parse
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime
from pathlib import Path

from _fs import (
    LOG_ROTATION_WARN_BYTES,
    LOG_ROTATION_WARN_LINES,
    META_PAGES,
    SHELF_INDEX_NAME,
    RegistryError,
    RepoPathError,
    atomic_write_bytes,
    load_folder_purposes,
    load_folder_types,
    meta_repo_relpath,
    meta_wiki_relpath,
    parse_iso_date,
    parse_review_by,
    resolve_repo_path,
)
from _wiki_parse import (
    HEADING_RE,
    MD_LINK_RE,
    TRAILING_HASH_RE,
    ParsedPage,
    authored_body_view,
    get_entity_pages,
    markdown_lines,
    parse_log_entry_date,
)

DEFAULT_CORE_SUMMARIES: tuple[tuple[str, str, str], ...] = (
    ("overview.md", "Overview", "Subject-grouped homepage — start here to browse by topic"),
    ("glossary.md", "Glossary", "Canonical definitions of key terms and mental models"),
    ("_maintenance/status.md", "Wiki Status", "On-disk health snapshot: lint verdict, contradictions, and review queue"),
    ("_maintenance/domain.md", "Domain Config", "Context name, scope, and example questions"),
    ("_maintenance/contradictions.md", "Contradictions", "Open and resolved contradictions between sources"),
    ("_maintenance/sourcing-queue.md", "Sourcing Queue", "Prioritized knowledge gaps and how to fill them"),
    ("_maintenance/synthesis.md", "Synthesis Ledger", "Current-state digest and run history of deltas"),
    ("_maintenance/log.md", "Activity Log", "Append-only record of every wiki action"),
)
ENTITY_ROW_RE = re.compile(
    r"^\|\s*\[[^\]]+\]\(([^)]+\.md)\)\s*\|(?:\s*[^|]*\|\s*([^|]*?)\s*\|)?\s*(.*?)\s*\|$"
)
SECTION_HEADING_RE = re.compile(r"^##\s+([a-z0-9-]+)/\s*$")
_UNESCAPED_PIPE_RE = re.compile(r"(?<!\\)((?:\\\\)*)\|")
_MD_LINK_TEXT_RE = re.compile(
    r"(?<!\!)\[((?:\\.|[^\[\]]|\[(?:\\.|[^\[\]])*\])*)\]\((?:<[^<>\r\n]+>|(?:[^()\s]|\([^()\s]*\))+)(?:\s[^)]*)?\)"
)
_WIKILINK_TEXT_RE = re.compile(r"\[\[(?:[^\[\]|]+?\|)?([^\[\]|]+)\]\]")
_LOG_TYPE_RE = re.compile(r"^[A-Za-z][\w-]*$")
_FM_UPDATED_RE = re.compile(r"(?m)^(updated:[ \t]*)\d{4}-\d{2}-\d{2}([ \t]*)$")
_CONTRADICTION_OPEN_RE = re.compile(r"^###\s+\[Status:\s*open\]\s*(.+)$", re.I)
_SOURCING_OPEN_RE = re.compile(r"^###\s+\[(?:Priority:\s*)?(high|medium|low)\]\s*(.+)$", re.I)

SOURCE_TYPE_GROUPS: tuple[tuple[str, frozenset[str]], ...] = (
    ("Product & Documentation", frozenset({"help-doc", "product-spec", "release-note", "book", "course"})),
    ("Strategy & Sales Collateral", frozenset({"strategy-doc", "deck", "exec-memo", "board-doc", "sales-battlecard", "synthesis"})),
    ("Market & Competitor Intelligence", frozenset({"competitor-collateral", "analyst-report", "research"})),
    ("Conversations & Field Notes", frozenset({"slack-thread", "conversation", "notes", "journal", "call-transcript"})),
    ("Articles, Media & Press", frozenset({"article", "press", "video", "podcast"})),
    ("Records & Other", frozenset({"crm-export", "receipt", "other"})),
)
SHELF_GROUPING_THRESHOLD = 10

DEFAULT_TARGET_LINES = 350
MIN_HEADROOM = 25
AUTO_SUMMARY_MAX_CHARS = 180
LOG_PATH = Path(meta_repo_relpath("log"))
STATUS_PATH = Path(meta_repo_relpath("status"))
ARCHIVE_DIR = Path("wiki/_archive/wiki-log")


class OpsError(ValueError):
    """A controlled wiki maintenance operation failure."""


def _load_parsed_pages(wiki_root: Path, parsed_map: dict[Path, ParsedPage] | None = None) -> dict[Path, ParsedPage]:
    out = dict(parsed_map) if parsed_map is not None else {}
    for p in get_entity_pages(wiki_root):
        if p in out or p.is_symlink() or not p.is_file():
            continue
        try:
            out[p] = ParsedPage(p, p.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError) as exc:
            raise OpsError(f"cannot read {p}: {exc}") from exc
    return out


def _refresh_frontmatter_updated(text: str, iso_date: str) -> str:
    if not text.startswith("---\n"):
        return text
    end = text.find("\n---\n", 4)
    if end < 0:
        return text
    header, rest = text[:end], text[end:]
    refreshed = _FM_UPDATED_RE.sub(rf"\g<1>{iso_date}\g<2>", header, count=1)
    return refreshed + rest


def append_log_entry(
    repo_root: Path,
    *,
    entry_type: str,
    title: str,
    fields: Sequence[str] = (),
    entry_date: str | None = None,
) -> str:
    """Validate and atomically append one canonical entry to wiki/_maintenance/log.md."""
    clean_type = entry_type.strip().lower()
    if not _LOG_TYPE_RE.fullmatch(clean_type):
        raise OpsError(f"invalid log entry type: {entry_type!r}")
    clean_title = " ".join(title.splitlines()).strip()
    if not clean_title:
        raise OpsError("log entry title must be nonempty")
    iso_date = (entry_date or date.today().isoformat()).strip()
    if parse_iso_date(iso_date) is None:
        raise OpsError(f"invalid log date (expected YYYY-MM-DD): {iso_date!r}")
    header = f"## [{iso_date}] {clean_type} | {clean_title}"
    if parse_log_entry_date(header) != iso_date:
        raise OpsError(f"generated log header failed validation: {header!r}")

    body_lines: list[str] = []
    for raw_field in fields:
        for line in raw_field.splitlines():
            s = line.rstrip()
            if s.lstrip().startswith("## "):
                raise OpsError(f"log body line cannot start with '## ': {s!r}")
            if s:
                body_lines.append(s)

    root = repo_root.resolve()
    canon_log = resolve_repo_path(LOG_PATH.as_posix(), repo_root=root, allowed_prefixes=("wiki/_maintenance",), must_exist=False)
    log_file = root / canon_log
    existing = log_file.read_text(encoding="utf-8") if log_file.is_file() else "# Wiki Log\n"
    existing = _refresh_frontmatter_updated(existing, iso_date)
    sep = "\n\n" if existing.strip() else ""
    entry_text = "\n".join([header, *body_lines]) + "\n"
    updated = existing.rstrip("\r\n") + sep + entry_text
    atomic_write_bytes(log_file, updated.encode("utf-8"), mode=0o644)
    return entry_text


def _sanitize_summary(raw: str) -> str:
    return _UNESCAPED_PIPE_RE.sub(r"\1\\|", " ".join(raw.replace("\r", " ").replace("\n", " ").split()))


def _sanitize_label(raw: str) -> str:
    cleaned = _sanitize_summary(raw).replace("[", "(").replace("]", ")")
    return cleaned or "Untitled"


def _plain_prose(text: str) -> str:
    text = _MD_LINK_TEXT_RE.sub(r"\1", text)
    text = _WIKILINK_TEXT_RE.sub(r"\1", text)
    return " ".join(text.split())


def _code_span(text: str) -> str:
    """Wrap arbitrary diagnostic text in a Markdown inline code span immune to link lint."""
    clean = " ".join(text.replace("\r", " ").replace("\n", " ").split())
    runs = [len(m.group(0)) for m in re.finditer(r"`+", clean)]
    fence = "`" * (max(runs, default=0) + 1)
    if clean.startswith("`") or clean.endswith("`"):
        return f"{fence} {clean} {fence}"
    return f"{fence}{clean}{fence}"


def _neutralize_links(text: str) -> str:
    """Strip Markdown and wikilink markup from free-text diagnostic text."""
    return _sanitize_summary(_plain_prose(text).replace("[[", "(").replace("]]", ")"))


def _extract_auto_summary(parsed: ParsedPage) -> str:
    para: list[str] = []
    in_alert = False
    for raw_line in markdown_lines(parsed.body if parsed.fm_error else parsed.evidentiary_view):
        line = raw_line.strip()
        if not line or line.startswith(("> [!", "#", "|", "---")):
            in_alert = line.startswith("> [!")
            if para:
                break
            continue
        if in_alert and line.startswith(">"):
            continue
        in_alert = False
        if line.startswith(("- ", "* ")):
            if para:
                break
            line = line[2:].strip()
        para.append(line)
    if para:
        joined = _plain_prose(" ".join(para))
        if len(joined) > AUTO_SUMMARY_MAX_CHARS:
            # Prefer a clean sentence boundary when the first sentence fits comfortably.
            sent = re.match(r"^(.{40,}?[.!?])(?:\s|$)", joined)
            if sent and len(sent.group(1)) <= AUTO_SUMMARY_MAX_CHARS:
                joined = sent.group(1)
            else:
                cut = AUTO_SUMMARY_MAX_CHARS - 3
                joined = (joined[:cut].rsplit(" ", 1)[0] or joined[:cut]) + "..."
        return _sanitize_summary(joined)
    return _sanitize_summary(parsed.fm["title"].strip()) if parsed.fm and parsed.fm.get("title", "").strip() else parsed.path.stem


def _page_title(parsed: ParsedPage) -> str:
    fm_title = (parsed.fm or {}).get("title", "").strip()
    return _sanitize_label(fm_title) if fm_title else _sanitize_label(parsed.path.stem.replace("-", " ").title())


def _page_meta_cells(parsed: ParsedPage) -> tuple[str, str]:
    fm = parsed.fm or {}
    conf = _sanitize_summary(fm.get("confidence", "").strip()) or "—"
    updated = _sanitize_summary(fm.get("updated", "").strip()) or "—"
    return conf, updated


def _default_preamble(wiki_root: Path) -> str:
    lines = [
        "# Wiki Index",
        "",
        "Directory of all pages, generated by `_tools/wiki_ops.py sync`. For subject-grouped navigation, start with [overview.md](overview.md).",
        "",
        "---",
        "",
        "## Core Files",
        "",
        "| Page | Summary |",
        "|---|---|",
    ]
    known = {f for f, _, _ in DEFAULT_CORE_SUMMARIES}
    lines.extend(f"| [{label}]({f}) | {desc} |" for f, label, desc in DEFAULT_CORE_SUMMARIES if (wiki_root / f).is_file())
    lines.extend(
        f"| [{rel}]({rel}) | Governance page |"
        for m in sorted(META_PAGES - {"index"})
        if (rel := meta_wiki_relpath(m)) not in known and (wiki_root / rel).is_file()
    )
    return "\n".join(lines)


def _parse_existing_index(
    text: str, folder_types: dict[str, str]
) -> tuple[str | None, list[str], dict[str, list[str]], dict[str, str], dict[str, str]]:
    lines = [line.rstrip("\r\n") for line in markdown_lines(text)]
    first_idx: int | None = None
    section_order: list[str] = []
    for idx, line in enumerate(lines):
        if (m := SECTION_HEADING_RE.match(line)) and m.group(1) in folder_types:
            if first_idx is None:
                first_idx = idx
            if m.group(1) not in section_order:
                section_order.append(m.group(1))
    preamble: str | None = None
    if first_idx is not None:
        cut = first_idx
        while cut > 0 and lines[cut - 1].strip() in {"", "---"}:
            was_rule = lines[cut - 1].strip() == "---"
            cut -= 1
            if was_rule:
                while cut > 0 and lines[cut - 1].strip() == "":
                    cut -= 1
                break
        if cut > 0:
            preamble = "\n".join(lines[:cut])
    order: dict[str, list[str]] = {f: [] for f in folder_types}
    summaries: dict[str, str] = {}
    updated_dates: dict[str, str] = {}
    for line in lines[first_idx or 0 :]:
        if m := ENTITY_ROW_RE.match(line):
            rel = m.group(1).strip()
            parts = rel.split("/")
            if len(parts) == 2 and parts[0] in folder_types and rel not in summaries:
                summaries[rel] = m.group(3).strip()
                if m.group(2) is not None:
                    updated_dates[rel] = m.group(2).strip()
                order[parts[0]].append(rel)
    return preamble, section_order, order, summaries, updated_dates


def build_index_markdown(
    repo_root: Path,
    *,
    summary_overrides: Mapping[str, str] | None = None,
    parsed_map: Mapping[Path, ParsedPage] | None = None,
) -> tuple[str, str, list[str], list[str], list[str]]:
    root = repo_root.resolve()
    wiki_root = root / "wiki"
    try:
        folder_types = load_folder_types(root)
        resolve_repo_path("wiki/index.md", repo_root=root, allowed_prefixes=("wiki",), must_exist=False)
    except (RegistryError, RepoPathError) as exc:
        raise OpsError(str(exc)) from exc
    idx_path = wiki_root / "index.md"
    existing_text = idx_path.read_text(encoding="utf-8") if idx_path.is_file() else ""
    _, existing_sections, _, existing_summaries, existing_updated = _parse_existing_index(existing_text, folder_types)
    ordered_folders = [*existing_sections, *(f for f in folder_types if f not in existing_sections)]
    overrides: dict[str, str] = {}
    for raw_rel, raw_summary in (summary_overrides or {}).items():
        clean = raw_rel.removeprefix("wiki/")
        parts = clean.split("/")
        if len(parts) != 2 or parts[0] not in folder_types or not clean.endswith(".md") or not (wiki_root / clean).is_file() or not raw_summary.strip():
            raise OpsError(f"invalid --set-summary target or empty summary: {raw_rel!r}")
        overrides[clean] = _neutralize_links(raw_summary)

    live: dict[str, dict[str, ParsedPage]] = {f: {} for f in folder_types}
    all_live: set[str] = set()
    for folder in ordered_folders:
        fdir = wiki_root / folder
        if not fdir.is_dir() or fdir.is_symlink():
            continue
        for entry in sorted(fdir.iterdir()):
            if not entry.is_symlink() and entry.is_file() and entry.suffix == ".md" and entry.name != SHELF_INDEX_NAME:
                rel = f"{folder}/{entry.name}"
                live[folder][rel] = (parsed_map.get(entry) if parsed_map else None) or ParsedPage(entry, entry.read_text("utf-8"))
                all_live.add(rel)

    added = sorted(all_live - set(existing_summaries))
    pruned = sorted(set(existing_summaries) - all_live)
    updated: list[str] = []
    blocks: list[str] = [_default_preamble(wiki_root)]
    for folder in ordered_folders:
        pmap = live[folder]
        if not pmap:
            continue
        rows = [
            "",
            "---",
            "",
            f"## {folder}/",
            "",
            f"Browse shelf directory: [`{folder}/{SHELF_INDEX_NAME}`]({folder}/{SHELF_INDEX_NAME}).",
            "",
            "| Page | Confidence | Updated | Summary |",
            "|---|---|---|---|",
        ]
        for rel in sorted(pmap):
            parsed = pmap[rel]
            conf, upd = _page_meta_cells(parsed)
            fm_sum = (parsed.fm or {}).get("summary", "").strip()
            if rel in overrides:
                if fm_sum:
                    raise OpsError(f"--set-summary conflicts with frontmatter summary on wiki/{rel}")
                summary = overrides[rel]
            elif fm_sum:
                summary = _neutralize_links(fm_sum)
            elif existing_summaries.get(rel) and existing_updated.get(rel) == upd:
                summary = _neutralize_links(existing_summaries[rel])
            else:
                summary = _extract_auto_summary(parsed)
            if rel in existing_summaries and summary != existing_summaries[rel]:
                updated.append(rel)
            rows.append(f"| [{_page_title(parsed)}]({rel}) | {conf} | {upd} | {summary} |")
        blocks.append("\n".join(rows))
    return "\n".join(blocks).rstrip("\n") + "\n", existing_text, added, pruned, sorted(updated)


def _overview_section_map(wiki_root: Path) -> tuple[list[str], dict[str, str]]:
    """Map wiki-relative entity paths to their section heading in wiki/overview.md."""
    overview = wiki_root / "overview.md"
    if not overview.is_file() or overview.is_symlink():
        return [], {}
    order: list[str] = []
    mapping: dict[str, str] = {}
    section: str | None = None
    skip_sections = {"browse the library", "open questions & maintenance"}
    for raw in markdown_lines(authored_body_view(overview.read_text(encoding="utf-8"))):
        line = raw.strip()
        if (m := HEADING_RE.match(line)) and len(m.group(1)) == 2:
            heading = TRAILING_HASH_RE.sub("", m.group(2)).strip()
            if heading.casefold() in skip_sections:
                section = None
            else:
                section = heading
                if heading not in order:
                    order.append(heading)
        elif section is not None:
            for lm in MD_LINK_RE.finditer(line):
                target = lm.group(1).strip().split("?", 1)[0].partition("#")[0]
                if "/" in target and target.endswith(".md") and not target.startswith(("_", "..")):
                    mapping.setdefault(target, section)
    return order, mapping


def _source_group_name(parsed: ParsedPage) -> str:
    st = (parsed.fm or {}).get("source_type", "").strip().lower()
    for label, members in SOURCE_TYPE_GROUPS:
        if st in members:
            return label
    return "Records & Other"


def build_shelf_index_markdown(
    repo_root: Path,
    folder: str,
    pmap: Mapping[str, ParsedPage],
    *,
    purpose: str = "",
    summaries: Mapping[str, str] | None = None,
) -> str:
    """Build a human-friendly per-shelf _index.md for one non-empty entity folder."""
    wiki_root = repo_root.resolve() / "wiki"
    title = folder.replace("-", " ").title()
    nav_links = [
        f"[{label}](../{target})"
        for target, label in (("overview.md", "Overview"), ("index.md", "All pages"), ("glossary.md", "Glossary"))
        if (wiki_root / target).is_file()
    ]
    lines = [f"# {title}", ""]
    if purpose:
        lines.append(purpose)
        lines.append("")
    meta_line = f"{len(pmap)} page(s) in `wiki/{folder}/`."
    if nav_links:
        meta_line += " Navigation: " + " · ".join(nav_links) + "."
    lines.extend([meta_line, ""])

    def _row(rel: str, parsed: ParsedPage) -> str:
        fm_sum = (parsed.fm or {}).get("summary", "").strip()
        summary = (
            _neutralize_links(fm_sum)
            if fm_sum
            else (summaries.get(rel) if summaries and rel in summaries else _extract_auto_summary(parsed))
        )
        conf, upd = _page_meta_cells(parsed)
        fname = rel.split("/", 1)[1]
        return f"| [{_page_title(parsed)}]({fname}) | {conf} | {upd} | {summary} |"

    items = sorted(pmap.items(), key=lambda kv: (_page_title(kv[1]).casefold(), kv[0]))
    groups: list[tuple[str, list[tuple[str, ParsedPage]]]] = []
    if len(items) > SHELF_GROUPING_THRESHOLD:
        if folder == "sources":
            buckets: dict[str, list[tuple[str, ParsedPage]]] = {}
            for rel, parsed in items:
                buckets.setdefault(_source_group_name(parsed), []).append((rel, parsed))
            for label, _ in SOURCE_TYPE_GROUPS:
                if label in buckets:
                    groups.append((label, buckets[label]))
        else:
            sec_order, sec_map = _overview_section_map(wiki_root)
            buckets = {}
            for rel, parsed in items:
                buckets.setdefault(sec_map.get(rel, "Other"), []).append((rel, parsed))
            if any(k != "Other" for k in buckets):
                for sec in sec_order:
                    if sec in buckets:
                        groups.append((sec, buckets[sec]))
                if "Other" in buckets and "Other" not in sec_order:
                    groups.append(("Other", buckets["Other"]))

    if groups:
        for heading, members in groups:
            lines.extend([f"## {heading}", "", "| Page | Confidence | Updated | Summary |", "|---|---|---|---|"])
            lines.extend(_row(rel, parsed) for rel, parsed in members)
            lines.append("")
    else:
        lines.extend(["| Page | Confidence | Updated | Summary |", "|---|---|---|---|"])
        lines.extend(_row(rel, parsed) for rel, parsed in items)
        lines.append("")
    return "\n".join(lines).rstrip("\n") + "\n"


def _human_size(nbytes: int) -> str:
    if nbytes < 1024:
        return f"{nbytes} B"
    if nbytes < 1024 * 1024:
        return f"{nbytes / 1024:.1f} KB"
    return f"{nbytes / (1024 * 1024):.1f} MB"


def _markdown_h1(path: Path) -> str | None:
    if path.suffix.lower() != ".md":
        return None
    try:
        for raw in markdown_lines(path.read_text(encoding="utf-8"))[:20]:
            line = raw.strip()
            if (m := HEADING_RE.match(line)) and len(m.group(1)) == 1:
                return _sanitize_summary(TRAILING_HASH_RE.sub("", m.group(2)).strip())
    except (OSError, UnicodeDecodeError):
        pass
    return None


def _deliverable_description(path: Path) -> str:
    if (h1 := _markdown_h1(path)) is not None:
        return h1
    ext = path.suffix.lstrip(".").upper() or "FILE"
    return f"{ext} deliverable"


def _deliverable_dir_stats(path: Path) -> tuple[int, int, float]:
    count, total_bytes, latest = 0, 0, path.stat().st_mtime
    for child in path.rglob("*"):
        if child.is_symlink() or not child.is_file() or any(part.startswith(".") for part in child.relative_to(path).parts):
            continue
        st = child.stat()
        count += 1
        total_bytes += st.st_size
        if st.st_mtime > latest:
            latest = st.st_mtime
    return count, total_bytes, latest


def _deliverable_dir_description(path: Path, count: int) -> str:
    for candidate in ("README.md", "spec.md"):
        readme = path / candidate
        if readme.is_file() and not readme.is_symlink() and (h1 := _markdown_h1(readme)) is not None:
            return h1
    return f"Folder ({count} file{'s' if count != 1 else ''})"


def build_deliverables_index_markdown(repo_root: Path) -> str | None:
    """Build local deliverables/_index.md when deliverables/ contains non-hidden artifacts."""
    ddir = repo_root.resolve() / "deliverables"
    if not ddir.is_dir() or ddir.is_symlink():
        return None
    entries = sorted(
        p for p in ddir.iterdir()
        if not p.is_symlink()
        and (p.is_file() or p.is_dir())
        and not p.name.startswith(".")
        and p.name != SHELF_INDEX_NAME
    )
    if not entries:
        return None
    lines = [
        "# Deliverables",
        "",
        "Local one-off outputs included in off-device backups (gitignored; never delete). Generated by `_tools/wiki_ops.py sync`.",
        "",
        "| File | Type | Size | Modified | Description |",
        "|---|---|---|---|---|",
    ]
    for p in entries:
        if p.is_dir():
            count, total_bytes, latest = _deliverable_dir_stats(p)
            mtime = datetime.fromtimestamp(latest, tz=UTC).strftime("%Y-%m-%d")
            label = _sanitize_label(p.name) + "/"
            href = urllib.parse.quote(p.name) + "/"
            lines.append(
                f"| [{label}]({href}) | `dir` | {_human_size(total_bytes)} | {mtime} | {_deliverable_dir_description(p, count)} |"
            )
            continue
        st = p.stat()
        mtime = datetime.fromtimestamp(st.st_mtime, tz=UTC).strftime("%Y-%m-%d")
        ext = p.suffix.lstrip(".").lower() or "file"
        label = _sanitize_label(p.name)
        href = urllib.parse.quote(p.name)
        lines.append(
            f"| [{label}]({href}) | `{ext}` | {_human_size(st.st_size)} | {mtime} | {_deliverable_description(p)} |"
        )
    return "\n".join(lines) + "\n"


def build_status_markdown(
    repo_root: Path,
    t1: Sequence[tuple[str, str, str]],
    t2: Mapping[str, Sequence[str]],
    parsed_map: Mapping[Path, ParsedPage],
    meta_texts: Mapping[str, str],
) -> str:
    """Build deterministic wiki/_maintenance/status.md summarizing on-disk wiki health."""
    wiki_root = repo_root.resolve() / "wiki"
    counts: dict[str, int] = {}
    for p in parsed_map:
        folder = p.parent.name if p.parent != wiki_root else "root"
        counts[folder] = counts.get(folder, 0) + 1

    open_contradictions: list[str] = []
    if ctext := meta_texts.get("contradictions"):
        in_open = False
        for raw in markdown_lines(authored_body_view(ctext)):
            line = raw.strip()
            if line.startswith("## "):
                in_open = line[3:].strip().casefold() == "open"
            elif in_open and (m := _CONTRADICTION_OPEN_RE.match(line)):
                open_contradictions.append(m.group(1).strip())

    open_gaps: dict[str, list[str]] = {"high": [], "medium": [], "low": []}
    if sqtext := meta_texts.get("sourcing-queue"):
        in_closed = False
        for raw in markdown_lines(authored_body_view(sqtext)):
            line = raw.strip()
            if line.startswith("## "):
                in_closed = line[3:].strip().casefold() in {"closed", "resolved"}
            elif not in_closed and (m := _SOURCING_OPEN_RE.match(line)):
                open_gaps[m.group(1).lower()].append(m.group(2).strip())

    t2_total = sum(len(items) for items in t2.values())
    verdict = "PASS" if not t1 else f"FAIL ({len(t1)})"
    shelf_summary = ", ".join(f"{k}: {counts[k]}" for k in sorted(counts)) or "none"
    gap_total = sum(len(v) for v in open_gaps.values())

    contr_note = "See [Contradictions](contradictions.md)" if (wiki_root / "_maintenance/contradictions.md").is_file() else "No contradictions ledger"
    gap_suffix = " — see [Sourcing Queue](sourcing-queue.md)" if (wiki_root / "_maintenance/sourcing-queue.md").is_file() else ""

    lines = [
        "---",
        "title: Wiki Status",
        "type: status",
        "---",
        "",
        "# Wiki Status",
        "",
        "On-disk health snapshot generated by `_tools/wiki_ops.py sync --lint`. Do not hand-edit.",
        "",
        "## Health Summary",
        "",
        "| Check | Status | Details |",
        "|---|---|---|",
        f"| Entity pages | {len(parsed_map)} | {shelf_summary} |",
        f"| Tier-1 lint | **{verdict}** | Deterministic structure, links, headings, and provenance |",
        f"| Tier-2 review queue | {t2_total} | Ranked review signals below |",
        f"| Open contradictions | {len(open_contradictions)} | {contr_note} |",
        f"| Open sourcing gaps | {gap_total} | High: {len(open_gaps['high'])}, Medium: {len(open_gaps['medium'])}, Low: {len(open_gaps['low'])}{gap_suffix} |",
        "",
    ]

    if t1:
        lines.extend(["## Tier-1 Failures", ""])
        for chk, page, detail in t1[:25]:
            lines.append(f"- `[{chk}]` `{page}`: {_code_span(detail)}")
        lines.append("")

    if t2_total:
        lines.extend(["## Tier-2 Review Candidates", ""])
        for key, items in t2.items():
            if not items:
                continue
            lines.append(f"### `{key}` ({len(items)})")
            lines.append("")
            for item in items:
                first_tok = item.split(" ", 1)[0].rstrip(":")
                if first_tok.endswith(".md") and (wiki_root / first_tok).is_file():
                    rest = _neutralize_links(item[len(first_tok) :])
                    sep = "" if not rest or rest.startswith(":") else " "
                    lines.append(f"- [{first_tok}](../{first_tok}){sep}{rest}")
                else:
                    lines.append(f"- {_neutralize_links(item)}")
            lines.append("")

    if open_contradictions:
        lines.extend(["## Open Contradictions", ""])
        lines.extend(f"- {_neutralize_links(c)}" for c in open_contradictions)
        lines.append("")

    nav = [
        f"[{label}]({target})"
        for target, label in (
            ("../overview.md", "Overview"),
            ("../index.md", "All pages"),
            ("contradictions.md", "Contradictions"),
            ("sourcing-queue.md", "Sourcing Queue"),
            ("synthesis.md", "Synthesis Ledger"),
            ("log.md", "Activity Log"),
        )
        if (wiki_root / "_maintenance" / target).resolve().is_file()
    ]
    if nav:
        lines.extend(["## Navigation", "", " · ".join(nav), ""])
    return "\n".join(lines).rstrip("\n") + "\n"


@dataclass(frozen=True)
class RotationPlan:
    no_op: bool
    before_lines: int
    after_lines: int
    target_lines: int
    archive_path: Path | None = None
    archive_text: str = ""
    live_text: str = ""


def _pick_archive_path(root: Path, base_rel: Path, candidate_text: str) -> Path:
    idx = 1
    while True:
        rel = base_rel if idx == 1 else base_rel.with_name(f"{base_rel.stem}-{idx}.md")
        try:
            canon = resolve_repo_path(rel.as_posix(), repo_root=root, allowed_prefixes=("wiki/_archive",), must_exist=False)
        except RepoPathError as exc:
            raise OpsError(str(exc)) from exc
        full = root / canon
        if not full.exists() or (full.is_file() and full.read_text(encoding="utf-8") == candidate_text):
            return Path(canon)
        idx += 1


def _rotation_entry_lines(
    rot_date: str, oldest: str, newest: str, arch_rel: Path, before: int, after: int, moved: int, kept: int, needs_blank: bool
) -> list[str]:
    return [
        *(["\n"] if needs_blank else []),
        "---\n", "\n",
        f"## [{rot_date}] maintenance | Log rotation\n",
        f"Archived range: {oldest} through {newest} to {arch_rel.as_posix()}.\n",
        f"Line delta: {LOG_PATH.as_posix()} {before} lines -> {after} lines.\n",
        f"Entries archived: {moved}. Entries retained: {kept}.\n",
        "Verification: wiki_ops.py rotate-log completed; rerun lint after rotation.\n",
    ]


def build_rotation_plan(root: Path, target_lines: int, rotation_date: str) -> RotationPlan:
    resolved_root = root.resolve()
    max_useful = LOG_ROTATION_WARN_LINES - MIN_HEADROOM
    if not 1 <= target_lines < max_useful or parse_iso_date(rotation_date) is None:
        raise OpsError(f"invalid --target-lines (1..{max_useful - 1}) or --date (YYYY-MM-DD)")
    try:
        canon_log = resolve_repo_path(LOG_PATH.as_posix(), repo_root=resolved_root, allowed_prefixes=("wiki/_maintenance",))
    except RepoPathError as exc:
        raise OpsError(str(exc)) from exc
    if any((resolved_root / d).is_symlink() for d in ("wiki/_archive", ARCHIVE_DIR.as_posix())):
        raise OpsError("symlink not permitted in log archive ancestry")
    raw_lines = markdown_lines(log_text := (resolved_root / canon_log).read_text(encoding="utf-8"))
    log_bytes = len(log_text.encode("utf-8"))
    over_bytes = log_bytes > LOG_ROTATION_WARN_BYTES
    target_bytes = int(LOG_ROTATION_WARN_BYTES * 0.70)
    if len(raw_lines) <= target_lines and not over_bytes:
        return RotationPlan(True, len(raw_lines), len(raw_lines), target_lines)

    masked_lines = markdown_lines(authored_body_view(log_text))
    starts = [i for i, ml in enumerate(masked_lines) if parse_log_entry_date(ml) is not None]
    if len(starts) < 2:
        raise OpsError("fewer than two recognized log entries; cannot rotate while retaining newest")
    entries: list[tuple[str, list[str]]] = []
    for pos, start in enumerate(starts):
        el = list(raw_lines[start : starts[pos + 1] if pos + 1 < len(starts) else len(raw_lines)])
        if el and not el[-1].endswith(("\n", "\r")):
            el[-1] += "\n"
        ed = parse_log_entry_date(masked_lines[start])
        assert ed is not None
        entries.append((ed, el))

    new_hdr_base = list(raw_lines[: starts[0]])
    if new_hdr_base and new_hdr_base[-1].strip():
        if not new_hdr_base[-1].endswith(("\n", "\r")):
            new_hdr_base[-1] += "\n"
        new_hdr_base.append("\n")
    needs_blank = not (entries[-1][1] and entries[-1][1][-1].strip() == "")
    rot_sample = _rotation_entry_lines(rotation_date, "0000-00-00", "0000-00-00", ARCHIVE_DIR / "0000-00-00-to-0000-00-00.md", 9999, 9999, 999, 999, needs_blank)
    rot_len = len(rot_sample)
    hdr_bytes = len("".join(new_hdr_base).encode("utf-8")) + 120 + len("".join(rot_sample).encode("utf-8"))
    kept_total = sum(len(el) for _, el in entries)
    kept_bytes = sum(len("".join(el).encode("utf-8")) for _, el in entries)
    cut: int | None = None
    for idx in range(1, len(entries)):
        kept_total -= len(entries[idx - 1][1])
        kept_bytes -= len("".join(entries[idx - 1][1]).encode("utf-8"))
        lines_ok = len(new_hdr_base) + 2 + kept_total + rot_len <= target_lines
        bytes_ok = (not over_bytes) or (hdr_bytes + kept_bytes <= target_bytes)
        if lines_ok and bytes_ok:
            cut = idx
            break
    if cut is None:
        if over_bytes and len(new_hdr_base) + 2 + len(entries[-1][1]) + rot_len <= target_lines:
            cut = len(entries) - 1
        else:
            raise OpsError("cannot rotate under target while retaining newest entry; raise --target-lines")

    moved, kept = entries[:cut], entries[cut:]
    oldest, newest = moved[0][0], moved[-1][0]
    arch_lines = [
        "# Rotated Wiki Log\n", "\n", f"Source: {LOG_PATH.as_posix()}\n",
        f"Range: {oldest} to {newest}\n", f"Rotated: {rotation_date}\n", f"Entries: {len(moved)}\n", "\n",
        f"Entries below are preserved from {LOG_PATH.as_posix()} in original order.\n", "\n", "---\n", "\n",
        *(line for _, el in moved for line in el),
    ]
    if len(arch_lines) >= 2 and arch_lines[-2].strip() == "---" and arch_lines[-1].strip() == "":
        arch_lines.pop()
    arch_text = "".join(arch_lines)
    arch_rel = _pick_archive_path(resolved_root, ARCHIVE_DIR / f"{oldest}-to-{newest}.md", arch_text)
    new_hdr = [*new_hdr_base, f"Archived entries: {oldest} to {newest} -> {arch_rel.as_posix()}.\n", "\n"]
    kept_flat = [line for _, el in kept for line in el]
    after = len(new_hdr) + len(kept_flat) + rot_len
    rot_lines = _rotation_entry_lines(rotation_date, oldest, newest, arch_rel, len(raw_lines), after, len(moved), len(kept), needs_blank)
    live_text = _refresh_frontmatter_updated("".join(new_hdr + kept_flat + rot_lines), rotation_date)
    return RotationPlan(False, len(raw_lines), after, target_lines, resolved_root / arch_rel, arch_text, live_text)


def apply_rotation_plan(root: Path, plan: RotationPlan) -> None:
    if plan.no_op:
        return
    resolved_root = root.resolve()
    assert plan.archive_path is not None
    try:
        canon_log = resolve_repo_path(LOG_PATH.as_posix(), repo_root=resolved_root, allowed_prefixes=("wiki/_maintenance",))
        canon_arch = resolve_repo_path(
            plan.archive_path.relative_to(resolved_root).as_posix(),
            repo_root=resolved_root,
            allowed_prefixes=("wiki/_archive",),
            must_exist=False,
        )
    except (RepoPathError, ValueError) as exc:
        raise OpsError(str(exc)) from exc
    arch_file = resolved_root / canon_arch
    if not arch_file.exists():
        atomic_write_bytes(arch_file, plan.archive_text.encode("utf-8"), mode=0o644)
    atomic_write_bytes(resolved_root / canon_log, plan.live_text.encode("utf-8"), mode=0o644)


def collect_due_reviews(wiki_root: Path, today: date) -> tuple[list[tuple[int, str, str]], list[tuple[str, str]]]:
    due: list[tuple[int, str, str]] = []
    bad: list[tuple[str, str]] = []
    for p in get_entity_pages(wiki_root):
        try:
            parsed = ParsedPage(p, p.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError):
            continue
        if parsed.fm_error:
            continue
        rb, invalid = parse_review_by(parsed.fm)
        rel = p.relative_to(wiki_root).as_posix()
        if invalid is not None:
            bad.append((rel, invalid))
        elif rb is not None and rb <= today:
            due.append(((today - rb).days, rel, rb.isoformat()))
    due.sort(reverse=True)
    return due, bad


def _iso_date_arg(value: str) -> date:
    if (parsed := parse_iso_date(value)) is None:
        raise argparse.ArgumentTypeError(f"{value!r} is not a valid YYYY-MM-DD date")
    return parsed


def _run_index(
    root: Path, *, check: bool, overrides: dict[str, str], parsed_map: Mapping[Path, ParsedPage] | None = None
) -> int:
    rendered, existing, added, pruned, updated = build_index_markdown(root, summary_overrides=overrides, parsed_map=parsed_map)
    wiki_root = root / "wiki"
    folder_types = load_folder_types(root)
    purposes = load_folder_purposes(root)
    _, _, _, idx_summaries, _ = _parse_existing_index(rendered, folder_types)

    shelf_updates: list[tuple[Path, str, bool]] = []
    stale_shelves: list[Path] = []
    for folder in folder_types:
        fdir = wiki_root / folder
        if not fdir.is_dir() or fdir.is_symlink():
            continue
        try:
            canon_sidx = resolve_repo_path(
                f"wiki/{folder}/{SHELF_INDEX_NAME}", repo_root=root, allowed_prefixes=("wiki",), must_exist=False
            )
        except RepoPathError as exc:
            raise OpsError(str(exc)) from exc
        sidx = root / canon_sidx
        pmap: dict[str, ParsedPage] = {}
        for entry in sorted(fdir.iterdir()):
            if not entry.is_symlink() and entry.is_file() and entry.suffix == ".md" and entry.name != SHELF_INDEX_NAME:
                rel = f"{folder}/{entry.name}"
                pmap[rel] = (parsed_map.get(entry) if parsed_map else None) or ParsedPage(entry, entry.read_text("utf-8"))
        if pmap:
            s_rendered = build_shelf_index_markdown(root, folder, pmap, purpose=purposes.get(folder, ""), summaries=idx_summaries)
            s_existing = sidx.read_text(encoding="utf-8") if sidx.is_file() else ""
            shelf_updates.append((sidx, s_rendered, s_rendered != s_existing))
        elif sidx.is_file():
            stale_shelves.append(sidx)

    if check:
        drift: list[str] = []
        if rendered != existing:
            details = [f"{k}={len(v)} ({', '.join(v[:5])})" for k, v in (("missing", added), ("stale", pruned), ("summary_drift", updated)) if v] or ["formatting drift"]
            drift.append("wiki/index.md: " + "; ".join(details))
        drift.extend(f"{p.relative_to(root).as_posix()}: out of sync" for p, _, changed in shelf_updates if changed)
        drift.extend(f"{p.relative_to(root).as_posix()}: stale empty shelf index" for p in stale_shelves)
        if not drift:
            print("wiki/index.md and shelf indexes: synchronized")
            return 0
        print("index sync drift — " + "; ".join(drift), file=sys.stderr)
        return 1

    changed = rendered != existing
    if changed:
        atomic_write_bytes(wiki_root / "index.md", rendered.encode("utf-8"), mode=0o644)
    shelves_written = 0
    for sidx, s_rendered, s_changed in shelf_updates:
        if s_changed:
            atomic_write_bytes(sidx, s_rendered.encode("utf-8"), mode=0o644)
            shelves_written += 1
    for sidx in stale_shelves:
        sidx.unlink(missing_ok=True)
        shelves_written += 1
    if (deliv_md := build_deliverables_index_markdown(root)) is not None:
        try:
            canon_didx = resolve_repo_path(
                f"deliverables/{SHELF_INDEX_NAME}", repo_root=root, allowed_prefixes=("deliverables",), must_exist=False
            )
        except RepoPathError as exc:
            raise OpsError(str(exc)) from exc
        didx = root / canon_didx
        if not didx.is_file() or didx.read_text(encoding="utf-8") != deliv_md:
            atomic_write_bytes(didx, deliv_md.encode("utf-8"), mode=0o644)
    print(
        f"wiki/index.md: {'updated' if changed else 'unchanged'} "
        f"(added={len(added)}, pruned={len(pruned)}, updated={len(updated)}, shelf_indexes_updated={shelves_written})"
    )
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    sub = ap.add_subparsers(dest="command", required=True)
    sc = sub.add_parser("sync")
    sc.add_argument("--repo-root", type=Path, default=Path.cwd())
    sc.add_argument("--check", action="store_true")
    sc.add_argument("--set-summary", nargs=2, action="append", default=[], metavar=("RELPATH", "SUMMARY"))
    sc.add_argument("--lint", action="store_true")
    la = sub.add_parser("log-append")
    la.add_argument("--type", required=True, dest="entry_type")
    la.add_argument("--title", required=True)
    la.add_argument("--field", action="append", default=[], help="Body line(s) for the log entry")
    la.add_argument("--date", default=None)
    la.add_argument("--repo-root", type=Path, default=Path.cwd())
    rl = sub.add_parser("rotate-log")
    rl.add_argument("--dry-run", action="store_true")
    rl.add_argument("--target-lines", type=int, default=DEFAULT_TARGET_LINES)
    rl.add_argument("--date", default=date.today().isoformat())
    rl.add_argument("--repo-root", type=Path, default=Path.cwd(), help=argparse.SUPPRESS)
    rd = sub.add_parser("review-due")
    rd.add_argument("--repo-root", type=Path, default=Path.cwd())
    rd.add_argument("--today", type=_iso_date_arg, default=None)

    args = ap.parse_args(argv)
    try:
        root = args.repo_root.resolve()
        if args.command == "review-due":
            today = args.today or date.today()
            due, bad = collect_due_reviews(root / "wiki", today)
            print(f"Outcome review due as of {today.isoformat()}: {len(due)} page(s)")
            for ov, rel, val in due:
                print(f"  {rel}  (review_by {val}, {ov} day(s) overdue)")
            for rel, val in bad:
                print(f"  invalid review_by {rel}: '{val}'", file=sys.stderr)
            return 1 if bad else 0
        if args.command == "log-append":
            entry = append_log_entry(
                root, entry_type=args.entry_type, title=args.title, fields=args.field, entry_date=args.date
            )
            print(f"Appended to {LOG_PATH}: {entry.splitlines()[0]}")
            return 0
        if args.command == "rotate-log":
            plan = build_rotation_plan(root, args.target_lines, args.date)
            if not args.dry_run:
                apply_rotation_plan(root, plan)
            if plan.no_op:
                print(f"No rotation needed: {LOG_PATH} has {plan.before_lines} lines (target {plan.target_lines}).")
            else:
                assert plan.archive_path is not None
                print(f"{'Would rotate' if args.dry_run else 'Rotated'} {LOG_PATH}: {plan.before_lines} -> {plan.after_lines} lines (archive {plan.archive_path.relative_to(root)})")
            return 0
        wiki_root = root / "wiki"
        if not wiki_root.exists():
            raise OpsError(f"'wiki/' not found in {root}")
        if args.check and args.set_summary:
            ap.error("--check and --set-summary cannot be combined")
        overrides = dict(args.set_summary)
        parsed_map = _load_parsed_pages(wiki_root)
        rc = _run_index(root, check=args.check, overrides=overrides, parsed_map=parsed_map)
        if rc != 0 or not args.lint:
            return rc

        import lint
        import lint_signals

        meta_texts: dict[str, str] = {}
        raw_adj: dict[str, object] = {}
        t1, lint_parsed, meta_texts = lint.run_tier1_lint(
            sorted(parsed_map),
            repo_root=root,
            provenance_view="live",
            parsed_pages=parsed_map,
            meta_texts=meta_texts,
            adjudications_out=raw_adj,
        )
        t2_report: dict[str, list[str]] = {}
        maint_dir = wiki_root / "_maintenance"
        if not args.check and not wiki_root.is_symlink() and maint_dir.is_dir() and not maint_dir.is_symlink():
            try:
                canon_status = resolve_repo_path(
                    STATUS_PATH.as_posix(), repo_root=root, allowed_prefixes=("wiki/_maintenance",), must_exist=False
                )
            except RepoPathError as exc:
                raise OpsError(str(exc)) from exc
            status_path = root / canon_status
            created_status = not status_path.is_file()
            if created_status:
                atomic_write_bytes(status_path, b"---\ntitle: Wiki Status\ntype: status\n---\n\n# Wiki Status\n", mode=0o644)
                _run_index(root, check=False, overrides=overrides, parsed_map=parsed_map)
                meta_texts.clear()
                raw_adj.clear()
                t1, lint_parsed, meta_texts = lint.run_tier1_lint(
                    sorted(parsed_map),
                    repo_root=root,
                    provenance_view="live",
                    parsed_pages=parsed_map,
                    meta_texts=meta_texts,
                    adjudications_out=raw_adj,
                )
            # Exclude stale diagnostics originating from the previous status.md before regenerating it.
            status_labels = {"wiki/_maintenance/status.md", "_maintenance/status.md"}
            t1_for_status = [f for f in t1 if f[1].split(":", 1)[0] not in status_labels]
            t2, _ = lint_signals.run_tier2_lint(
                sorted(lint_parsed),
                lint.load_adjudications(lint_parsed, repo_root=root, raw_adjudications=raw_adj),
                repo_root=root,
                parsed_pages=lint_parsed,
                meta_texts=meta_texts,
            )
            t2_report = t2
            status_md = build_status_markdown(root, t1_for_status, t2, lint_parsed, meta_texts)
            if not status_path.is_file() or status_path.read_text(encoding="utf-8") != status_md:
                atomic_write_bytes(status_path, status_md.encode("utf-8"), mode=0o644)
                prov_fails = [f for f in t1 if f[0] in {"raw-provenance", "raw-missing"}]
                has_raw_missing = any(f[0] == "raw-missing" for f in t1)
                t1_post, _, _ = lint.run_tier1_lint(
                    sorted(parsed_map),
                    repo_root=root,
                    provenance_view="none",
                    allow_missing_raw=has_raw_missing,
                    parsed_pages=parsed_map,
                )
                t1 = list(dict.fromkeys([*prov_fails, *t1_post]))
        if t1:
            for chk, page_rel, detail in t1[:25]:
                print(f"  [{chk}] {page_rel}: {detail}", file=sys.stderr)
            print(f"Tier-1 lint failed: {len(t1)} failure(s)", file=sys.stderr)
            return 1
        print(f"Tier-1 lint passed ({len(parsed_map)} entity pages).")
        if stale_links := t2_report.get("stale_owner_links"):
            print(f"Stale owner links ({len(stale_links)}): review live pages linking to newer current-state/deprecated owners:")
            for item in stale_links[:10]:
                print(f"  - {item}")
            if len(stale_links) > 10:
                print(f"  ... and {len(stale_links) - 10} more in {STATUS_PATH}")
        return 0
    except (OpsError, OSError, UnicodeDecodeError) as exc:
        print(f"wiki_ops.py: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
