#!/usr/bin/env python3
"""Shared Markdown, frontmatter, path, and catalog helpers for the wiki."""

from __future__ import annotations

import json
import os
import re
import tempfile
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path, PurePosixPath
from typing import Any

META_DIR = Path("_meta")
MAINTENANCE_DIR = Path("wiki/_maintenance")
ROOT_META_PAGES = frozenset({"overview", "glossary", "index"})
MAINTENANCE_META_PAGES = frozenset({"domain", "contradictions", "sourcing-queue", "synthesis", "log"})
META_PAGES = ROOT_META_PAGES | MAINTENANCE_META_PAGES
INTERNAL_WIKI_DIRS = frozenset({"_maintenance"})

KEBAB_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
URI_SCHEME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9+.-]*:")
HTTP_URL_RE = re.compile(r"https?://[^\s\])}>\"']+", re.IGNORECASE)
HEADING_RE = re.compile(r"^[ ]{0,3}(#{1,6})[ \t]+(.+?)[ \t]*$")
TRAILING_HASH_RE = re.compile(r"[ \t]+#+[ \t]*$")
FENCE_OPEN_RE = re.compile(r"^[ ]{0,3}(`{3,}(?=[^`\r\n]*$)|~{3,})([^\r\n]*)$")
MD_LINK_RE = re.compile(
    r"(?<!\!)\[(?:\\.|[^\[\]]|\[(?:\\.|[^\[\]])*\])*\]\((<[^<>\r\n]+>|(?:[^()\s]|\([^()\s]*\))+)(?:\s[^)]*)?\)"
)
WIKILINK_RE = re.compile(r"(?<!\\)\[\[[^\[\]\r\n]+\]\]")
SOURCE_NONSLUG_PREFIX_RE = re.compile(r"^(experience|web|deliverable|source)[:\s]", re.I)
LOG_HEADER_RE = re.compile(
    r"^## (?:(?:\[(?P<bracketed>\d{4}-\d{2}-\d{2})\])|(?P<plain>\d{4}-\d{2}-\d{2}))"
    r"(?:$| \| (?:(?P<piped>[A-Za-z][\w-]*).*|.+)| (?P<worded>[A-Za-z][\w-]*).*)$"
)

_FM_KEY_RE = re.compile(r"^([A-Za-z_][A-Za-z0-9_-]*):(.*)$")
_BLOCK_ITEM_RE = re.compile(r"^[ \t]+-\s+(.*)$")
_NON_EOL_RE = re.compile(r"[^\r\n]")
_TOKEN_JUMP_RE = re.compile(r"(?:^|(?<=[\r\n]))[ ]{0,3}(?:`{3,}|~{3,})[^\r\n]*|<!--|`+")
_PARA_BREAK_RE = re.compile(r"(?:\r\n|\r|\n)[ \t]*(?:\r\n|\r|\n)")
_TRAILING_NOTE_RE = re.compile(r"\s+\([^)]*\)\s*$")
_RAW_TOKEN_RE = re.compile(r"(?<![-A-Za-z0-9_./:\x00\x5c])raw/[^\s,\]\"')]+")
_WIKI_TOKEN_RE = re.compile(r"(?<![-A-Za-z0-9_./:\x00\x5c])wiki/[^\s,\])]+?\.md(?=$|[\s,\])}>\"'|]|[.;:](?=$|\s))")


class FrontmatterError(ValueError):
    """Leading YAML frontmatter is malformed or unclosed."""


def parse_iso_date(raw: str) -> date | None:
    val = raw.strip()
    if not DATE_RE.fullmatch(val):
        return None
    try:
        return date.fromisoformat(val)
    except ValueError:
        return None


def is_http_url(value: str) -> bool:
    return HTTP_URL_RE.fullmatch(value) is not None


def is_forbidden_raw_path(path: str) -> bool:
    """Return True for private raw/ artifact paths that must never enter Git."""
    low = path.replace("\\", "/").casefold()
    return low.startswith("raw/") and low not in {"raw/.gitkeep", "raw/readme.md"} and not low.endswith("/.gitkeep")


def load_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def atomic_write_text(path: Path, text: str, *, mode: int = 0o644) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    tmp_path = Path(tmp_name)
    try:
        os.fchmod(fd, mode)
        with os.fdopen(fd, "wb") as f:
            fd = -1
            f.write(text.encode("utf-8"))
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp_path, path)
    except BaseException:
        if fd >= 0:
            os.close(fd)
        tmp_path.unlink(missing_ok=True)
        raise


def load_folder_types(repo_root: Path) -> dict[str, str]:
    data = load_json(repo_root / META_DIR / "entity-catalog.json")
    return {str(it["folder"]): str(it["type"]) for it in data["types"]}


def load_vocabularies(repo_root: Path) -> dict[str, frozenset[str]]:
    data = load_json(repo_root / META_DIR / "schema-vocabularies.json")
    return {
        "confidence": frozenset(str(v) for v in data["confidence"]),
        "source_types": frozenset(str(v) for v in data["source_types"]),
        "related_labels": frozenset(str(it["label"]) for it in data["related_labels"]),
    }


def load_raw_buckets(repo_root: Path) -> frozenset[str]:
    data = load_json(repo_root / META_DIR / "raw-buckets.json")
    return frozenset(str(k) for k in data["buckets"])


def get_entity_pages(wiki_root: Path) -> list[Path]:
    if not wiki_root.is_dir():
        return []
    pages: list[Path] = []
    for child in sorted(wiki_root.iterdir()):
        if child.is_dir() and child.name not in INTERNAL_WIKI_DIRS and not child.name.startswith("."):
            pages.extend(sorted(p for p in child.glob("*.md") if p.is_file()))
    return pages


def parse_log_entry_type(line: str) -> str | None:
    m = LOG_HEADER_RE.match(line.rstrip("\r\n"))
    tok = (m.group("piped") or m.group("worded")) if m else None
    return tok.lower() if tok else None


def parse_log_entry_date(line: str) -> str | None:
    m = LOG_HEADER_RE.match(line.rstrip("\r\n"))
    return (m.group("bracketed") or m.group("plain")) if m else None


def _scan_quoted(text: str, start: int) -> tuple[str, int] | None:
    q, i, n = text[start], start + 1, len(text)
    out: list[str] = []
    while i < n:
        ch = text[i]
        if (q == '"' and ch == "\\" or q == "'" and ch == "'" and i + 1 < n and text[i + 1] == "'") and i + 1 < n:
            out.append("'" if q == "'" else text[i + 1])
            i += 2
            continue
        if ch == q:
            return "".join(out), i + 1
        out.append(ch)
        i += 1
    return None


def _strip_comment(raw: str) -> str:
    val = raw.strip()
    if val.startswith("#"):
        return ""
    depth, item_start, i, n = 0, True, 0, len(val)
    while i < n:
        ch = val[i]
        if ch in "\"'" and (i == 0 or (depth > 0 and item_start)):
            sc = _scan_quoted(val, i)
            if sc is None:
                return val
            i, item_start = sc[1], False
            continue
        if ch == "[":
            depth, item_start = depth + 1, True
        elif ch == "]" and depth > 0:
            depth, item_start = depth - 1, False
        elif ch == "," and depth > 0:
            item_start = True
        elif ch == "#" and i > 0 and val[i - 1] in " \t":
            return val[:i].rstrip()
        elif ch not in " \t":
            item_start = False
        i += 1
    return val


def _unquote_scalar(key: str, raw: str) -> str:
    val = _strip_comment(raw)
    if not val:
        return ""
    if val[0] in "\"'":
        sc = _scan_quoted(val, 0)
        if sc is None:
            raise FrontmatterError(f"{key}: mismatched quotes")
        if val[sc[1] :].strip():
            raise FrontmatterError(f"{key}: trailing characters after quote")
        return sc[0]
    return val


def _parse_inline_list(key: str, value: str) -> list[str]:
    val = value.strip()
    if not val.endswith("]"):
        raise FrontmatterError(f"{key}: inline list missing closing ']'")
    inner, i, n = val[1:-1], 0, len(val) - 2
    items: list[str] = []
    cur: list[str] = []
    while i < n:
        ch = inner[i]
        if ch in "\"'" and not "".join(cur).strip():
            sc = _scan_quoted(inner, i)
            if sc is None:
                raise FrontmatterError(f"{key}: inline list mismatched quotes")
            quoted_val, i = sc
            while i < n and inner[i] in " \t":
                i += 1
            if i < n and inner[i] != ",":
                raise FrontmatterError(f"{key}: trailing characters in inline list")
            if s := quoted_val.strip():
                items.append(s)
            cur.clear()
            i += int(i < n and inner[i] == ",")
            continue
        if ch == ",":
            if s := "".join(cur).strip():
                items.append(s)
            cur.clear()
        else:
            cur.append(ch)
        i += 1
    if s := "".join(cur).strip():
        items.append(s)
    return items


def split_frontmatter(text: str) -> tuple[dict[str, str] | None, dict[str, list[str]], str, int]:
    """Return (fm_scalars, fm_lists, body, body_start_line_1based)."""
    lines = text.splitlines(keepends=True)
    if not lines or lines[0].rstrip("\r\n") != "---":
        if lines and lines[0].rstrip("\r\n").startswith("---"):
            raise FrontmatterError("frontmatter opener must be exactly '---'")
        return None, {}, text, 1
    end_idx: int | None = None
    for idx in range(1, len(lines)):
        if lines[idx].rstrip("\r\n") == "---":
            end_idx = idx
            break
    if end_idx is None:
        raise FrontmatterError("unclosed leading frontmatter")
    fm: dict[str, str] = {}
    lists: dict[str, list[str]] = {}
    cur_key: str | None = None
    for raw_line in lines[1:end_idx]:
        line = raw_line.rstrip("\r\n")
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        if km := _FM_KEY_RE.match(line):
            key = km.group(1)
            if key in fm:
                raise FrontmatterError(f"duplicate key: {key}")
            raw_stripped = _strip_comment(km.group(2))
            if raw_stripped.startswith("["):
                lists[key] = _parse_inline_list(key, raw_stripped)
                fm[key] = raw_stripped
            else:
                val = _unquote_scalar(key, km.group(2))
                fm[key] = val
                lists[key] = [val] if val else []
            cur_key = key
        elif bm := _BLOCK_ITEM_RE.match(line):
            if cur_key is None:
                raise FrontmatterError(f"list item before key: {line}")
            if item := _unquote_scalar(cur_key, bm.group(1)):
                lists[cur_key].append(item)
        else:
            raise FrontmatterError(f"malformed frontmatter line: {line}")
    return fm, lists, "".join(lines[end_idx + 1 :]), end_idx + 2


def mask_markdown(text: str, *, mask_inline_code: bool = True) -> str:
    """Replace fenced code, HTML comments, and optionally inline code with NUL while keeping line structure."""
    out: list[str] = []
    pos, n = 0, len(text)
    while pos < n:
        m = _TOKEN_JUMP_RE.search(text, pos)
        if not m:
            out.append(text[pos:])
            break
        start = m.start()
        if start > pos:
            out.append(text[pos:start])
        if start == 0 or text[start - 1] in "\r\n":
            eol = text.find("\n", start)
            line_end = n if eol < 0 else eol + 1
            if fm := FENCE_OPEN_RE.match(text[start:line_end].rstrip("\r\n")):
                close_re = re.compile(rf"^[ ]{{0,3}}{re.escape(fm.group(1)[0])}{{{len(fm.group(1))},}}[ \t]*$")
                cur, fence_end = line_end, n
                while cur < n:
                    neol = text.find("\n", cur)
                    nxt = n if neol < 0 else neol + 1
                    if close_re.match(text[cur:nxt].rstrip("\r\n")):
                        fence_end = nxt
                        break
                    cur = nxt
                out.append(_NON_EOL_RE.sub("\x00", text[start:fence_end]))
                pos = fence_end
                continue
        if text.startswith("<!--", start):
            close = text.find("-->", start + 4)
            end = n if close < 0 else close + 3
            out.append(_NON_EOL_RE.sub("\x00", text[start:end]))
            pos = end
        elif text[start] == "`":
            run_end = start
            while run_end < n and text[run_end] == "`":
                run_end += 1
            pbreak = _PARA_BREAK_RE.search(text, run_end)
            close_re = re.compile(rf"(?<!`)`{{{run_end - start}}}(?!`)")
            if cm := close_re.search(text, run_end, pbreak.start() if pbreak else n):
                end = cm.end()
                out.append(_NON_EOL_RE.sub("\x00", text[start:end]) if mask_inline_code else text[start:end])
                pos = end
            else:
                out.append(text[start:run_end])
                pos = run_end
        else:
            out.append(text[start])
            pos = start + 1
    return "".join(out)


def extract_md_targets(masked_text: str) -> list[str]:
    targets: list[str] = []
    for m in MD_LINK_RE.finditer(masked_text):
        raw = m.group(1).strip().strip("<>")
        if raw and not URI_SCHEME_RE.match(raw):
            targets.append(raw)
    return targets


def extract_link_slugs(masked_text: str) -> list[str]:
    slugs: list[str] = []
    for raw in extract_md_targets(masked_text):
        target = raw.split("?", 1)[0].partition("#")[0]
        if target.lower().endswith(".md"):
            stem = PurePosixPath(target).stem
            if stem:
                slugs.append(stem)
    return slugs


def extract_source_paths(item: str, *, repo_root: Path | None = None) -> tuple[list[str], list[str]]:
    """Return (raw_paths, wiki_paths) referenced in one frontmatter sources: entry."""
    if SOURCE_NONSLUG_PREFIX_RE.match(item) or is_http_url(item):
        return [], []
    if item.startswith("raw/"):
        cand = item.rstrip(".,:")
        if repo_root is not None and not (repo_root / cand.rstrip("/")).exists() and " (" in cand:
            cand = _TRAILING_NOTE_RE.sub("", cand).rstrip(".,:")
        return [cand], []
    scan = HTTP_URL_RE.sub(" ", item)
    raws = [m.group(0).rstrip(".,:") for m in _RAW_TOKEN_RE.finditer(scan)]
    wikis = [m.group(0) for m in _WIKI_TOKEN_RE.finditer(scan)]
    return raws, wikis


@dataclass
class ParsedPage:
    path: Path
    text: str
    fm: dict[str, str] | None = field(init=False, default=None)
    fm_lists: dict[str, list[str]] = field(init=False, default_factory=dict)
    fm_error: str | None = field(init=False, default=None)
    body: str = field(init=False, default="")
    body_start_line: int = field(init=False, default=1)
    _masked_body: str | None = field(init=False, default=None, repr=False)

    def __post_init__(self) -> None:
        try:
            self.fm, self.fm_lists, self.body, self.body_start_line = split_frontmatter(self.text)
        except FrontmatterError as exc:
            self.fm_error = str(exc)
            self.body = self.text

    @property
    def masked_body(self) -> str:
        if self._masked_body is None:
            self._masked_body = mask_markdown(self.body)
        return self._masked_body

    @property
    def source_items(self) -> list[str]:
        return list(self.fm_lists.get("sources", ()))

    def leading_h1(self) -> str | None:
        for line in self.body.splitlines():
            if not line.strip():
                continue
            if (m := HEADING_RE.match(line)) and len(m.group(1)) == 1:
                return TRAILING_HASH_RE.sub("", m.group(2)).strip()
            return None
        return None

    def section_body(self, name: str) -> str:
        wanted = name.casefold()
        lines = self.masked_body.splitlines(keepends=True)
        in_sec = False
        collected: list[str] = []
        for line in lines:
            if m := HEADING_RE.match(line.rstrip("\r\n")):
                level = len(m.group(1))
                heading = TRAILING_HASH_RE.sub("", m.group(2)).strip().casefold()
                if level == 2 and heading == wanted:
                    in_sec = True
                    continue
                if in_sec and level <= 2:
                    in_sec = False
            elif in_sec:
                collected.append(line.replace("\x00", " "))
        return "".join(collected)

    def body_without_related(self, *, mask_inline_code: bool = True) -> str:
        masked = self.masked_body if mask_inline_code else mask_markdown(self.body, mask_inline_code=False)
        lines = masked.splitlines(keepends=True)
        in_related = False
        kept: list[str] = []
        for line in lines:
            if m := HEADING_RE.match(line.rstrip("\r\n")):
                level = len(m.group(1))
                heading = TRAILING_HASH_RE.sub("", m.group(2)).strip().casefold()
                if level == 2 and heading == "related pages":
                    in_related = True
                    continue
                if in_related and level <= 2:
                    in_related = False
            if not in_related:
                kept.append(line.replace("\x00", " "))
        return "".join(kept)
