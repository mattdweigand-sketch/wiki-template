#!/usr/bin/env python3
"""Shared Markdown and YAML-subset frontmatter parsing primitives for wiki scripts."""

from __future__ import annotations

import re
from collections.abc import Collection
from dataclasses import dataclass, field
from pathlib import Path

# Wikilink slug ignoring backslash-escaped \[[...]], optional folder prefix(es),
# optional #heading anchor, and optional |alias or GFM-table \|alias.
LINK_RE = re.compile(
    r"(?<!\\)\[\["
    r"(?:[^\[\]|#/\\]+/)*"
    r"([^\[\]|#\\]+?)"
    r"(?:#[^\[\]|\\]+)?"
    r"(?:\\?\|[^\]]+)?"
    r"\]\]"
)

META_PAGES = frozenset({
    "index", "log", "overview", "glossary", "primer",
    "sourcing-queue", "contradictions", "synthesis", "domain",
})

FACTORY_RULE_PAGES: dict[str, str] = {
    "design-notes": "_meta/design-notes.md",
    "references": "_meta/references.md",
    "schema": "_meta/schema.md",
}

HEADING_RE = re.compile(r"^[ ]{0,3}(#{1,6})[ \t]+(.+?)[ \t]*$")
FENCE_OPEN_RE = re.compile(r"^[ ]{0,3}(`{3,}(?=[^`\r\n]*$)|~{3,})([^\r\n]*)$")
RAW_REPO_TOKEN_RE = re.compile(r"(?<![-A-Za-z0-9_./:\x00\x5c])raw/[^\s,\]\"')]+")
WIKI_REPO_TOKEN_RE = re.compile(
    r"(?<![-A-Za-z0-9_./:\x00\x5c])wiki/[^\s,\])]+?\.md(?=$|[\s,\])}>\"'|]|[.;:](?=$|\s))"
)
LOG_ENTRY_HEADER_RE = re.compile(
    r"^## (?:(?:\[(?P<bracketed>\d{4}-\d{2}-\d{2})\])|"
    r"(?P<plain>\d{4}-\d{2}-\d{2}))"
    r"(?:$| \| (?:(?P<piped>[A-Za-z][\w-]*).*|.+)| (?P<worded>[A-Za-z][\w-]*).*)$"
)

_LINE_RE = re.compile(r"[^\r\n]*(?:\r\n|\r|\n)|[^\r\n]+")
_TRAILING_HASH_RE = re.compile(r"[ \t]+#+[ \t]*$")
_FM_KEY_RE = re.compile(r"^([A-Za-z_][A-Za-z0-9_-]*):(.*)$")
_BLOCK_ITEM_RE = re.compile(r"^[ \t]+-\s+(.*)$")
_TOKEN_JUMP_RE = re.compile(r"(?:^|(?<=[\r\n]))[ ]{0,3}(?:`{3,}|~{3,})[^\r\n]*|<!--|`+")
_PARA_BREAK_RE = re.compile(r"(?:\r\n|\r|\n)[ \t]*(?:\r\n|\r|\n)")
_NON_EOL_RE = re.compile(r"[^\r\n]")


class FrontmatterError(ValueError):
    """Leading frontmatter is malformed or unclosed."""


def _strip_eol(line: str) -> str:
    if line.endswith("\r\n"):
        return line[:-2]
    if line.endswith(("\n", "\r")):
        return line[:-1]
    return line


def markdown_lines(text: str) -> list[str]:
    """Split text at LF, CRLF, or CR only, preserving line endings."""
    return _LINE_RE.findall(text)


def parse_log_entry_date(line: str) -> str | None:
    m = LOG_ENTRY_HEADER_RE.match(_strip_eol(line))
    return (m.group("bracketed") or m.group("plain")) if m else None


def parse_log_entry_type(line: str) -> str | None:
    m = LOG_ENTRY_HEADER_RE.match(_strip_eol(line))
    if not m:
        return None
    tok = m.group("piped") or m.group("worded")
    return tok.lower() if tok else None


def _split_frontmatter_region(text: str) -> tuple[str, str, int] | None:
    lines = markdown_lines(text)
    if not lines:
        return None
    first = _strip_eol(lines[0])
    if first != "---":
        if first.startswith("---"):
            raise FrontmatterError("leading frontmatter opener must be exactly '---'")
        return None
    offset = len(lines[0])
    block_lines: list[str] = []
    for line in lines[1:]:
        if _strip_eol(line) == "---":
            end = offset + len(line)
            return "".join(block_lines), text[end:], end
        block_lines.append(line)
        offset += len(line)
    raise FrontmatterError("leading frontmatter is missing an exact closing '---' line")


def _strip_comment(raw: str) -> str:
    val = raw.strip()
    in_q: str | None = None
    depth = 0
    item_start = True
    i, n = 0, len(val)
    while i < n:
        ch = val[i]
        if in_q:
            if in_q == '"' and ch == "\\" and i + 1 < n:
                i += 2
                continue
            if in_q == "'" and ch == "'" and i + 1 < n and val[i + 1] == "'":
                i += 2
                continue
            if ch == in_q:
                in_q = None
        elif ch in "\"'" and (i == 0 or (depth > 0 and item_start)):
            in_q = ch
            item_start = False
        elif ch == "[":
            depth += 1
            item_start = True
        elif ch == "]" and depth > 0:
            depth -= 1
            item_start = False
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
        q = val[0]
        i, out, closed = 1, [], -1
        while i < len(val):
            ch = val[i]
            if q == '"' and ch == "\\" and i + 1 < len(val):
                out.append(val[i + 1])
                i += 2
                continue
            if q == "'" and ch == "'" and i + 1 < len(val) and val[i + 1] == "'":
                out.append("'")
                i += 2
                continue
            if ch == q:
                closed = i
                break
            out.append(ch)
            i += 1
        if closed < 0:
            raise FrontmatterError(f"frontmatter value for {key} has mismatched quotes")
        if val[closed + 1 :].strip():
            raise FrontmatterError(f"frontmatter value for {key} has trailing characters after quote")
        return "".join(out)
    if val.count('"') % 2 == 1 and '\\"' not in val:
        raise FrontmatterError(f"frontmatter value for {key} has mismatched quotes")
    return val


def split_inline_list(value: str) -> list[str]:
    """Split a YAML inline [a, "b, c"] list or single scalar into trimmed items."""
    val = value.strip()
    if not val or val == "[]":
        return []
    if val.startswith("[") and val.endswith("]"):
        val = val[1:-1]
    items: list[str] = []
    cur: list[str] = []
    q: str | None = None
    i, n = 0, len(val)
    while i < n:
        ch = val[i]
        if q:
            if q == '"' and ch == "\\" and i + 1 < n:
                cur.append(val[i + 1])
                i += 2
                continue
            if q == "'" and ch == "'" and i + 1 < n and val[i + 1] == "'":
                cur.append("'")
                i += 2
                continue
            if ch == q:
                q = None
                i += 1
                continue
            cur.append(ch)
        elif ch in "\"'" and not "".join(cur).strip():
            q = ch
            cur.clear()
        elif ch == ",":
            if s := "".join(cur).strip():
                items.append(s)
            cur.clear()
        else:
            cur.append(ch)
        i += 1
    if s := "".join(cur).strip():
        items.append(s)
    return items


def _parse_frontmatter(block: str) -> tuple[dict[str, str], dict[str, list[str]]]:
    fm: dict[str, str] = {}
    lists: dict[str, list[str]] = {}
    cur_key: str | None = None
    for raw_line in markdown_lines(block):
        line = _strip_eol(raw_line)
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        km = _FM_KEY_RE.match(line)
        if km:
            key = km.group(1)
            if key in fm:
                raise FrontmatterError(f"duplicate frontmatter key: {key}")
            val = _unquote_scalar(key, km.group(2))
            fm[key] = val
            if val:
                lists[key] = split_inline_list(val) if val.startswith("[") else [val]
            else:
                lists[key] = []
            cur_key = key
        elif bm := _BLOCK_ITEM_RE.match(line):
            if cur_key is None:
                raise FrontmatterError(f"unexpected list item before key: {line}")
            item = _unquote_scalar(cur_key, bm.group(1))
            if item:
                lists[cur_key].append(item)
        elif line[0] in " \t":
            continue
        else:
            raise FrontmatterError(f"malformed frontmatter line: {line}")
    return fm, lists


def split_frontmatter(text: str) -> tuple[dict[str, str] | None, str]:
    region = _split_frontmatter_region(text)
    if region is None:
        return None, text
    fm, _ = _parse_frontmatter(region[0])
    return fm, region[1]


def mask_markdown(
    text: str,
    *,
    body_offset: int = 0,
    mask_frontmatter: bool = True,
    mask_comments: bool = True,
    mask_inline_code: bool = True,
) -> str:
    """Replace fenced code, HTML comments, and optionally inline code/frontmatter with \\x00."""
    out: list[str] = []
    pos = 0
    if body_offset > 0:
        out.append(_NON_EOL_RE.sub("\x00", text[:body_offset]) if mask_frontmatter else text[:body_offset])
        pos = body_offset
    n = len(text)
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
            fm = FENCE_OPEN_RE.match(_strip_eol(text[start:line_end]))
            if fm:
                run = fm.group(1)
                close_re = re.compile(rf"^[ ]{{0,3}}{re.escape(run[0])}{{{len(run)},}}[ \t]*$")
                cur, fence_end = line_end, n
                while cur < n:
                    neol = text.find("\n", cur)
                    nxt_end = n if neol < 0 else neol + 1
                    if close_re.match(_strip_eol(text[cur:nxt_end])):
                        fence_end = nxt_end
                        break
                    cur = nxt_end
                out.append(_NON_EOL_RE.sub("\x00", text[start:fence_end]))
                pos = fence_end
                continue
        if text.startswith("<!--", start):
            close = text.find("-->", start + 4)
            end = n if close < 0 else close + 3
            out.append(_NON_EOL_RE.sub("\x00", text[start:end]) if mask_comments else text[start:end])
            pos = end
            continue
        if text[start] == "`":
            run_end = start
            while run_end < n and text[run_end] == "`":
                run_end += 1
            rlen = run_end - start
            pbreak = _PARA_BREAK_RE.search(text, run_end)
            limit = pbreak.start() if pbreak else n
            cm = re.search(rf"(?<!`)`{{{rlen}}}(?!`)", text[run_end:limit])
            if cm:
                end = run_end + cm.end()
                out.append(_NON_EOL_RE.sub("\x00", text[start:end]) if mask_inline_code else text[start:end])
                pos = end
            else:
                out.append(text[start:run_end])
                pos = run_end
            continue
        out.append(text[start])
        pos = start + 1
    return "".join(out)


def _extract_headings(masked: str) -> list[tuple[int, int, str]]:
    headings: list[tuple[int, int, str]] = []
    offset = 0
    for line in markdown_lines(masked):
        if m := HEADING_RE.match(_strip_eol(line)):
            title = _TRAILING_HASH_RE.sub("", m.group(2)).strip().casefold()
            headings.append((offset, len(m.group(1)), title))
        offset += len(line)
    return headings


def _spans_from_headings(
    headings: list[tuple[int, int, str]], total_len: int, names: set[str]
) -> list[tuple[int, int]]:
    wanted = {name.casefold() for name in names}
    spans: list[tuple[int, int]] = []
    for idx, (start, level, title) in enumerate(headings):
        if level != 2 or title not in wanted:
            continue
        end = next((ns for ns, nl, _ in headings[idx + 1 :] if nl <= level), total_len)
        spans.append((start, end))
    return spans


def _splice(text: str, spans: list[tuple[int, int]]) -> str:
    if not spans:
        return text
    parts, cursor = [], 0
    for s, e in spans:
        parts.append(text[cursor:s])
        cursor = e
    parts.append(text[cursor:])
    return "".join(parts)


def section_spans(text: str, *names: str) -> list[tuple[int, int]]:
    try:
        region = _split_frontmatter_region(text)
        offset = region[2] if region is not None else 0
    except FrontmatterError:
        offset = 0
    masked = mask_markdown(text, body_offset=offset, mask_frontmatter=True)
    return _spans_from_headings(_extract_headings(masked), len(masked), set(names))


def authored_body_view(text: str) -> str:
    return mask_markdown(text, mask_frontmatter=False).replace("\x00", " ")


def authored_prose_view(text: str) -> str:
    return mask_markdown(text, mask_frontmatter=False, mask_inline_code=False).replace("\x00", " ")


def markdown_structure_view(text: str) -> str:
    region = _split_frontmatter_region(text)
    offset = region[2] if region is not None else 0
    return mask_markdown(text, body_offset=offset, mask_frontmatter=True).replace("\x00", " ")


def canonical_authored_text(text: str) -> str:
    """Authored page text with generated '## Referenced by' sections removed."""
    canonical = text
    for start, end in reversed(section_spans(canonical, "Referenced by")):
        before, after = canonical[:start], canonical[end:]
        if before and after:
            canonical = before.rstrip("\r\n") + "\n\n" + after.lstrip("\r\n")
        elif before:
            canonical = before.rstrip("\r\n")
        else:
            canonical = after.lstrip("\r\n")
    return canonical.rstrip("\r\n") + "\n" if canonical else ""


def dangling_slugs(text: str, valid_slugs: Collection[str]) -> list[str]:
    page = ParsedPage(Path("<mem>"), text)
    return [s for s in LINK_RE.findall(page.authored_link_view) if not s.endswith("/") and s not in valid_slugs]


def get_entity_pages(wiki_root: Path) -> list[Path]:
    """Return sorted entity pages under wiki_root (1-level non-underscore subfolders + non-meta root)."""
    if not wiki_root.exists():
        return []
    pages: list[Path] = []
    for p in wiki_root.rglob("*.md"):
        parts = p.relative_to(wiki_root).parts
        if any(part.startswith("_") for part in parts[:-1]):
            continue
        if (len(parts) == 1 and p.stem not in META_PAGES) or len(parts) == 2:
            pages.append(p)
    return sorted(pages)


@dataclass
class ParsedPage:
    """Single-read parsed views of one Markdown page."""

    path: Path
    text: str
    fm: dict[str, str] | None = field(init=False, default=None)
    fm_lists: dict[str, list[str]] = field(init=False, default_factory=dict)
    fm_error: str | None = field(init=False, default=None)
    body: str = field(init=False, default="")
    _body_offset: int = field(init=False, default=0)
    _masked: str | None = field(init=False, default=None, repr=False)
    _headings: list[tuple[int, int, str]] | None = field(init=False, default=None, repr=False)
    _link_view: str | None = field(init=False, default=None, repr=False)
    _ev_view: str | None = field(init=False, default=None, repr=False)

    def __post_init__(self) -> None:
        try:
            region = _split_frontmatter_region(self.text)
            if region is None:
                self.body = self.text
            else:
                block, self.body, self._body_offset = region
                self.fm, self.fm_lists = _parse_frontmatter(block)
        except FrontmatterError as exc:
            self.fm_error = str(exc)
            self.body = self.text

    @property
    def source_items(self) -> list[str]:
        return list(self.fm_lists.get("sources", ()))

    @property
    def masked(self) -> str:
        if self._masked is None:
            self._masked = mask_markdown(
                self.text,
                body_offset=0 if self.fm_error else self._body_offset,
                mask_frontmatter=not bool(self.fm_error),
            )
        return self._masked

    @property
    def headings(self) -> list[tuple[int, int, str]]:
        if self._headings is None:
            self._headings = _extract_headings(self.masked)
        return self._headings

    def section_spans(self, *names: str) -> list[tuple[int, int]]:
        return _spans_from_headings(self.headings, len(self.masked), set(names))

    def masked_section_bodies(self, name: str) -> list[str]:
        bodies: list[str] = []
        for start, end in self.section_spans(name):
            eol = self.text.find("\n", start)
            first_end = end if eol < 0 else eol + 1
            bodies.append("" if first_end >= end else self.masked[first_end:end].replace("\x00", " "))
        return bodies

    @property
    def authored_link_view(self) -> str:
        if self._link_view is None:
            off = 0 if self.fm_error else self._body_offset
            combined = self.text[:off] + self.masked[off:] if off else self.masked
            self._link_view = _splice(combined, self.section_spans("Referenced by")).replace("\x00", " ")
        return self._link_view

    @property
    def evidentiary_view(self) -> str:
        if self._ev_view is None:
            off = 0 if self.fm_error else self._body_offset
            spans = [(max(s, off), max(e, off)) for s, e in self.section_spans("Referenced by", "Related pages")]
            self._ev_view = _splice(self.masked, spans)[off:].replace("\x00", " ")
        return self._ev_view

    def evidentiary_line_views(self) -> list[tuple[int, str, str]]:
        """Return (1-based line_no, raw_line, visible_masked_line) excluding frontmatter/code/Referenced by."""
        m = self.masked
        ref_spans = self.section_spans("Referenced by")
        if ref_spans:
            chunks, cur = [], 0
            for s, e in ref_spans:
                chunks.append(m[cur:s])
                chunks.append(_NON_EOL_RE.sub("\x00", m[s:e]))
                cur = e
            chunks.append(m[cur:])
            m = "".join(chunks)
        return [
            (i, raw, vis)
            for i, (raw, vis) in enumerate(zip(markdown_lines(self.text), markdown_lines(m), strict=True), 1)
            if vis.strip("\x00\r\n ")
        ]
