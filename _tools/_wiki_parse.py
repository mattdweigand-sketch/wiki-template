#!/usr/bin/env python3
"""Shared Markdown and frontmatter parsing primitives for wiki scripts."""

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

META_PAGES = {
    "index",
    "log",
    "overview",
    "glossary",
    "primer",
    "sourcing-queue",
    "contradictions",
    "synthesis",
    "domain",
}

FACTORY_RULE_PAGES = {
    "design-notes": "_meta/design-notes.md",
    "references": "_meta/references.md",
    "schema": "_meta/schema.md",
}

HEADING_RE = re.compile(r"^[ ]{0,3}(#{1,6})[ \t]+(.+?)[ \t]*$")
FENCE_OPEN_RE = re.compile(r"^[ ]{0,3}(`{3,}(?=[^`\r\n]*$)|~{3,})([^\r\n]*)$")
_TOKEN_JUMP_RE = re.compile(r"(?:^|(?<=[\r\n]))[ ]{0,3}(?:`{3,}|~{3,})[^\r\n]*|<!--|`+")
_NON_LINE_BREAK_RE = re.compile(r"[^\r\n]")
_PARA_BREAK_RE = re.compile(r"(?:\r\n|\r|\n)[ \t]*(?:\r\n|\r|\n)")
_MARKDOWN_LINE_RE = re.compile(r"[^\r\n]*(?:\r\n|\r|\n)|[^\r\n]+")
_TRAILING_HASH_RE = re.compile(r"[ \t]+#+[ \t]*$")
_FM_KEY_RE = re.compile(r"^([A-Za-z_][A-Za-z0-9_-]*):(.*)$")
_FM_CONT_RE = re.compile(r"^[ \t]+(?:-|\S)")
RAW_REPO_TOKEN_RE = re.compile(r"(?<![-A-Za-z0-9_./:\x00\x5c])raw/[^\s,\]\"')]+")
WIKI_REPO_TOKEN_RE = re.compile(
    r"(?<![-A-Za-z0-9_./:\x00\x5c])wiki/[^\s,\])]+?\.md(?=$|[\s,\])}>\"'|]|[.;:](?=$|\s))"
)
_SOURCES_KEY_RE = re.compile(r"^sources:\s*(.*)$")
_BLOCK_LIST_ITEM_RE = re.compile(r"^[ \t]+-\s+(.*)$")

LOG_ENTRY_HEADER_RE = re.compile(
    r"^## (?:(?:\[(?P<bracketed>\d{4}-\d{2}-\d{2})\])|"
    r"(?P<plain>\d{4}-\d{2}-\d{2}))"
    r"(?:$| \| (?:(?P<piped>[A-Za-z][\w-]*).*|.+)| (?P<worded>[A-Za-z][\w-]*).*)$"
)


class FrontmatterError(ValueError):
    """A leading frontmatter opener is malformed or has no exact close."""


@dataclass(frozen=True)
class _FrontmatterParts:
    block: str
    body: str
    end: int


def _line_value(line: str) -> str:
    if line.endswith("\r\n"):
        return line[:-2]
    if line.endswith(("\n", "\r")):
        return line[:-1]
    return line


def parse_log_entry_date(line: str) -> str | None:
    """The entry date if `line` is a recognized log entry header, else None."""
    match = LOG_ENTRY_HEADER_RE.match(_line_value(line))
    return (match.group("bracketed") or match.group("plain")) if match else None


def parse_log_entry_type(line: str) -> str | None:
    """The lowercased entry-type token from a recognized log entry header, or None."""
    match = LOG_ENTRY_HEADER_RE.match(_line_value(line))
    if not match:
        return None
    token = match.group("piped") or match.group("worded")
    return token.lower() if token else None


def markdown_lines(text: str) -> list[str]:
    """Split into lines at LF, CRLF, or CR only, keeping line endings."""
    return _MARKDOWN_LINE_RE.findall(text)


def _line_end(text: str, start: int) -> int:
    n = len(text)
    lf = text.find("\n", start)
    cr = text.find("\r", start)
    if lf < 0 and cr < 0:
        return n
    if cr >= 0 and (lf < 0 or cr < lf):
        return cr + 2 if cr + 1 == lf else cr + 1
    return lf + 1


def _leading_frontmatter(text: str) -> _FrontmatterParts | None:
    """Return the one exact leading frontmatter region without splitting the body."""
    if not text:
        return None
    first_end = _line_end(text, 0)
    first = _line_value(text[:first_end])
    if first != "---":
        if first.startswith("---"):
            raise FrontmatterError("leading frontmatter opener must be exactly '---'")
        return None
    n = len(text)
    offset = first_end
    while offset < n:
        next_end = _line_end(text, offset)
        if _line_value(text[offset:next_end]) == "---":
            block = _line_value(text[first_end:offset])
            return _FrontmatterParts(block=block, body=text[next_end:], end=next_end)
        offset = next_end
    raise FrontmatterError("leading frontmatter is missing an exact closing '---' line")


def strip_yaml_inline_comment(raw_value: str) -> str:
    """Strip a trailing YAML ` # comment` outside quotes while preserving scalar text."""
    value = raw_value.strip()
    if not value:
        return ""
    in_quote: str | None = None
    bracket_depth = 0
    item_start = True
    idx = 0
    n = len(value)
    while idx < n:
        ch = value[idx]
        if in_quote:
            if in_quote == '"' and ch == "\\" and idx + 1 < n:
                idx += 2
                continue
            if in_quote == "'" and ch == "'" and idx + 1 < n and value[idx + 1] == "'":
                idx += 2
                continue
            if ch == in_quote:
                in_quote = None
        elif ch == '"' and (idx == 0 or (bracket_depth > 0 and item_start)):
            in_quote = '"'
            item_start = False
        elif ch == "'" and (idx == 0 or (bracket_depth > 0 and item_start)):
            in_quote = "'"
            item_start = False
        elif ch == "[":
            bracket_depth += 1
            item_start = True
        elif ch == "]" and bracket_depth > 0:
            bracket_depth -= 1
            item_start = False
        elif ch == "," and bracket_depth > 0:
            item_start = True
        elif ch == "#" and idx > 0 and value[idx - 1] in " \t":
            return value[:idx].rstrip()
        elif ch not in " \t":
            item_start = False
        idx += 1
    return value


def _parse_yaml_scalar(key: str, raw_value: str) -> str:
    value = raw_value.strip()
    if not value:
        return ""
    if value[0] in "\"'":
        quote = value[0]
        i = 1
        out_chars: list[str] = []
        closed_at = -1
        while i < len(value):
            ch = value[i]
            if quote == '"' and ch == "\\" and i + 1 < len(value):
                out_chars.append(value[i + 1])
                i += 2
                continue
            if quote == "'" and ch == "'" and i + 1 < len(value) and value[i + 1] == "'":
                out_chars.append("'")
                i += 2
                continue
            if ch == quote:
                closed_at = i
                break
            out_chars.append(ch)
            i += 1
        if closed_at < 0:
            raise FrontmatterError(f"frontmatter value for {key} has mismatched quotes")
        tail = value[closed_at + 1 :].strip()
        if tail and not tail.startswith("#"):
            raise FrontmatterError(f"frontmatter value for {key} has trailing characters after quote")
        return "".join(out_chars)

    # Unquoted scalar (or inline [list]): strip trailing ` # comment` outside quotes.
    in_quote: str | None = None
    bracket_depth = 0
    item_start = False
    unescaped_double = 0
    idx = 0
    while idx < len(value):
        ch = value[idx]
        if in_quote:
            if in_quote == '"' and ch == "\\" and idx + 1 < len(value):
                idx += 2
                continue
            if in_quote == "'" and ch == "'" and idx + 1 < len(value) and value[idx + 1] == "'":
                idx += 2
                continue
            if ch == in_quote:
                if in_quote == '"':
                    unescaped_double += 1
                in_quote = None
        elif ch == '"':
            in_quote = '"'
            unescaped_double += 1
            item_start = False
        elif ch == "'" and bracket_depth > 0 and item_start:
            in_quote = "'"
            item_start = False
        elif ch == "[":
            bracket_depth += 1
            item_start = True
        elif ch == "]" and bracket_depth > 0:
            bracket_depth -= 1
            item_start = False
        elif ch == "," and bracket_depth > 0:
            item_start = True
        elif ch == "#" and idx > 0 and value[idx - 1] in " \t":
            value = value[:idx].rstrip()
            break
        elif ch not in " \t":
            item_start = False
        idx += 1
    if in_quote is not None or (
        bracket_depth == 0 and value.endswith('"') and unescaped_double % 2 == 1
    ):
        raise FrontmatterError(f"frontmatter value for {key} has mismatched quotes")
    return value


def _parse_frontmatter_block(fm_block: str) -> dict[str, str]:
    fm: dict[str, str] = {}
    for raw_line in markdown_lines(fm_block):
        line = _line_value(raw_line)
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        km = _FM_KEY_RE.match(line)
        if km:
            key = km.group(1)
            if key in fm:
                raise FrontmatterError(f"duplicate frontmatter key: {key}")
            fm[key] = _parse_yaml_scalar(key, km.group(2))
        elif not _FM_CONT_RE.match(line):
            raise FrontmatterError(f"malformed frontmatter line: {line}")
    return fm


def split_frontmatter(text: str) -> tuple[dict[str, str] | None, str]:
    """Return (frontmatter_dict_of_toplevel_keys, body_text)."""
    parts = _leading_frontmatter(text)
    if parts is None:
        return None, text
    return _parse_frontmatter_block(parts.block), parts.body


def frontmatter_block(text: str) -> str:
    """Return the raw frontmatter block between leading --- fences, or ''."""
    parts = _leading_frontmatter(text)
    return parts.block if parts is not None else ""


def _mask_chunk(chunk: str) -> str:
    return _NON_LINE_BREAK_RE.sub("\x00", chunk)


def _context_mask(
    text: str,
    *,
    frontmatter: str = "preserve",
    mask_comments: bool = True,
    mask_inline_code: bool = True,
    body_offset: int | None = None,
) -> str:
    """Mask fenced code, optionally inline code, and optionally frontmatter/HTML comments."""
    if frontmatter not in {"preserve", "mask", "none"}:
        raise ValueError(f"unsupported frontmatter mode: {frontmatter}")
    out: list[str] = []
    start = 0
    if frontmatter != "none":
        if body_offset is None:
            parts = _leading_frontmatter(text)
            body_offset = parts.end if parts is not None else 0
        if body_offset > 0:
            out.append(_mask_chunk(text[:body_offset]) if frontmatter == "mask" else text[:body_offset])
            start = body_offset

    n = len(text)
    pos = start
    while pos < n:
        m = _TOKEN_JUMP_RE.search(text, pos)
        if not m:
            out.append(text[pos:])
            break
        tok_start = m.start()
        if tok_start > pos:
            out.append(text[pos:tok_start])

        if tok_start == 0 or text[tok_start - 1] in "\r\n":
            line_end = _line_end(text, tok_start)
            fm = FENCE_OPEN_RE.match(_line_value(text[tok_start:line_end]))
            if fm:
                run = fm.group(1)
                close_re = re.compile(rf"^[ ]{{0,3}}{re.escape(run[0])}{{{len(run)},}}[ \t]*$")
                cursor = line_end
                fence_end = n
                while cursor < n:
                    next_end = _line_end(text, cursor)
                    if close_re.match(_line_value(text[cursor:next_end])):
                        fence_end = next_end
                        break
                    cursor = next_end
                out.append(_mask_chunk(text[tok_start:fence_end]))
                pos = fence_end
                continue

        if text.startswith("<!--", tok_start):
            close = text.find("-->", tok_start + 4)
            end = n if close < 0 else close + 3
            out.append(_mask_chunk(text[tok_start:end]) if mask_comments else text[tok_start:end])
            pos = end
            continue

        if text[tok_start] == "`":
            run_end = tok_start
            while run_end < n and text[run_end] == "`":
                run_end += 1
            rlen = run_end - tok_start
            pbreak = _PARA_BREAK_RE.search(text, run_end)
            search_limit = pbreak.start() if pbreak else n
            cm = re.search(rf"(?<!`)`{{{rlen}}}(?!`)", text[run_end:search_limit])
            if cm:
                end = run_end + cm.end()
                out.append(_mask_chunk(text[tok_start:end]) if mask_inline_code else text[tok_start:end])
                pos = end
            else:
                out.append(text[tok_start:run_end])
                pos = run_end
            continue

        out.append(text[tok_start])
        pos = tok_start + 1
    return "".join(out)


def _extract_headings(masked: str) -> list[tuple[int, int, str]]:
    headings: list[tuple[int, int, str]] = []
    offset = 0
    for line in markdown_lines(masked):
        match = HEADING_RE.match(_line_value(line))
        if match:
            title = _TRAILING_HASH_RE.sub("", match.group(2)).strip().casefold()
            headings.append((offset, len(match.group(1)), title))
        offset += len(line)
    return headings


def _spans_from_headings(
    headings: list[tuple[int, int, str]], total_len: int, names: set[str]
) -> list[tuple[int, int]]:
    wanted = {name.casefold() for name in names}
    spans: list[tuple[int, int]] = []
    for index, (start, level, title) in enumerate(headings):
        if level != 2 or title not in wanted:
            continue
        end = total_len
        for next_start, next_level, _ in headings[index + 1 :]:
            if next_level <= level:
                end = next_start
                break
        spans.append((start, end))
    return spans


def _splice_out_spans(text: str, spans: list[tuple[int, int]]) -> str:
    if not spans:
        return text
    out: list[str] = []
    cursor = 0
    for start, end in spans:
        out.append(text[cursor:start])
        cursor = end
    out.append(text[cursor:])
    return "".join(out)


def section_spans(text: str, *names: str) -> list[tuple[int, int]]:
    """Public, heading-aware spans for callers that must rewrite sections."""
    masked = _context_mask(text, frontmatter="mask", mask_comments=True)
    return _spans_from_headings(_extract_headings(masked), len(masked), set(names))


def section_body(text: str, name: str) -> str | None:
    """Body of the first named section, or ``None`` when absent."""
    spans = section_spans(text, name)
    if not spans:
        return None
    start, end = spans[0]
    first_end = _line_end(text, start)
    return "" if first_end >= end else text[first_end:end]


def strip_sections(text: str, *names: str) -> str:
    """Remove named sections while preserving every byte outside their spans."""
    return _splice_out_spans(text, section_spans(text, *names))


def authored_link_view(text: str) -> str:
    """Authored link graph: frontmatter preserved; code, comments, and generated backlinks excluded."""
    parts = _leading_frontmatter(text)
    offset = parts.end if parts is not None else 0
    masked = _context_mask(text, frontmatter="mask", mask_comments=True, body_offset=offset)
    ref_spans = _spans_from_headings(_extract_headings(masked), len(masked), {"Referenced by"})
    combined = text[:offset] + masked[offset:] if offset else masked
    return _splice_out_spans(combined, ref_spans).replace("\x00", " ")


def authored_body_view(text: str) -> str:
    """Authored body prose with code and HTML comments masked."""
    return _context_mask(text, frontmatter="none", mask_comments=True).replace("\x00", " ")


def authored_prose_view(text: str) -> str:
    """Body text with fenced code blocks and HTML comments masked, preserving inline code spans."""
    return _context_mask(
        text, frontmatter="none", mask_comments=True, mask_inline_code=False
    ).replace("\x00", " ")


def evidentiary_view(text: str) -> str:
    """Authored evidence excluding metadata, link sections, code, and comments."""
    parts = _leading_frontmatter(text)
    offset = parts.end if parts is not None else 0
    masked = _context_mask(text, frontmatter="mask", mask_comments=True, body_offset=offset)
    spans = _spans_from_headings(
        _extract_headings(masked), len(masked), {"Referenced by", "Related pages"}
    )
    spliced = _splice_out_spans(masked, [(max(s, offset), max(e, offset)) for s, e in spans])
    return spliced[offset:].replace("\x00", " ")


def _evidentiary_lines_from_masked(
    text: str, masked_str: str, ref_spans: list[tuple[int, int]]
) -> list[tuple[int, str, str]]:
    if ref_spans:
        chunks: list[str] = []
        cursor = 0
        for start, end in ref_spans:
            chunks.append(masked_str[cursor:start])
            chunks.append(_mask_chunk(masked_str[start:end]))
            cursor = end
        chunks.append(masked_str[cursor:])
        masked_str = "".join(chunks)
    visible_lines = markdown_lines(masked_str)
    original_lines = markdown_lines(text)
    return [
        (idx, original_lines[idx - 1], visible)
        for idx, visible in enumerate(visible_lines, start=1)
        if visible.strip("\x00\r\n ")
    ]


def evidentiary_line_views(text: str) -> list[tuple[int, str, str]]:
    """Return original and masked evidence lines with one-based positions."""
    masked = _context_mask(text, frontmatter="mask", mask_comments=True)
    ref_spans = _spans_from_headings(_extract_headings(masked), len(masked), {"Referenced by"})
    return _evidentiary_lines_from_masked(text, masked, ref_spans)


def canonical_authored_text(text: str) -> str:
    """Canonical authored content with generated backlink sections removed."""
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
    """Wikilink slugs in `text` that resolve to nothing, skipping folder links [[name/]]."""
    return [
        slug
        for slug in LINK_RE.findall(authored_link_view(text))
        if not slug.endswith("/") and slug not in valid_slugs
    ]


def get_entity_pages(wiki_root: Path) -> list[Path]:
    """All entity pages under `wiki_root`: top-level non-meta pages + 1-level entity subfolders."""
    pages: list[Path] = []
    if not wiki_root.exists():
        return pages
    for p in wiki_root.rglob("*.md"):
        parts = p.relative_to(wiki_root).parts
        if any(part.startswith("_") for part in parts[:-1]):
            continue
        if (len(parts) == 1 and p.stem not in META_PAGES) or len(parts) == 2:
            pages.append(p)
    return sorted(pages)


def split_quoted_csv(value: str) -> list[str]:
    """Split an inline YAML scalar or [list] into items without breaking on apostrophes."""
    if not value:
        return []
    value = value.strip()
    if value.startswith("["):
        value = value[1:]
    if value.endswith("]"):
        value = value[:-1]

    raw_items: list[str] = []
    cur: list[str] = []
    quote: str | None = None
    i = 0
    n = len(value)
    while i < n:
        ch = value[i]
        if quote is not None:
            if ch == "\\" and quote == '"' and i + 1 < n:
                cur.append(value[i + 1])
                i += 2
                continue
            if ch == "'" and quote == "'" and i + 1 < n and value[i + 1] == "'":
                cur.append("'")
                i += 2
                continue
            if ch == quote:
                quote = None
                i += 1
                continue
            cur.append(ch)
            i += 1
            continue
        if ch in "\"'" and not "".join(cur).strip():
            quote = ch
            cur.clear()
            i += 1
            continue
        if ch == ",":
            raw_items.append("".join(cur))
            cur.clear()
            i += 1
            continue
        cur.append(ch)
        i += 1
    if cur or raw_items:
        raw_items.append("".join(cur))

    items: list[str] = []
    for it in raw_items:
        cleaned = it.strip()
        if len(cleaned) >= 2 and cleaned[0] == cleaned[-1] and cleaned[0] in "\"'":
            cleaned = cleaned[1:-1].strip()
        if cleaned:
            items.append(cleaned)
    return items


def source_items(fm_block: str) -> list[str]:
    """Split top-level ``sources:`` values (inline or block list), stripping YAML comments."""
    items: list[str] = []
    lines = [_line_value(raw) for raw in markdown_lines(fm_block)]
    for i, line in enumerate(lines):
        m = _SOURCES_KEY_RE.match(line)
        if not m:
            continue
        inline = strip_yaml_inline_comment(m.group(1))
        if inline:
            items.extend(split_quoted_csv(inline))
            continue
        for nxt in lines[i + 1 :]:
            im = _BLOCK_LIST_ITEM_RE.match(nxt)
            if im:
                cleaned = strip_yaml_inline_comment(im.group(1)).strip("\"'").strip()
                if cleaned:
                    items.append(cleaned)
            elif nxt and not nxt[0].isspace():
                break
    return items


def markdown_structure_view(text: str) -> str:
    """Mask code, metadata, and comments without shifting link positions."""
    return _context_mask(text, frontmatter="mask", mask_comments=True).replace("\x00", " ")


@dataclass
class ParsedPage:
    """Single-read, cached parsed views of one Markdown page."""

    path: Path
    text: str
    fm: dict[str, str] | None = field(init=False)
    fm_error: str | None = field(init=False, default=None)
    fm_block: str = field(init=False, default="")
    body: str = field(init=False, default="")
    _body_offset: int = field(init=False, default=0)
    _masked_comments: str | None = field(init=False, default=None, repr=False)
    _headings: list[tuple[int, int, str]] | None = field(init=False, default=None, repr=False)
    _link_view: str | None = field(init=False, default=None, repr=False)
    _evidentiary_view: str | None = field(init=False, default=None, repr=False)
    _related_body: tuple[bool, str | None] = field(init=False, default=(False, None), repr=False)
    _source_items_cache: list[str] | None = field(init=False, default=None, repr=False)

    def __post_init__(self) -> None:
        try:
            parts = _leading_frontmatter(self.text)
            if parts is None:
                self.fm = None
                self.body = self.text
            else:
                self.fm_block = parts.block
                self.body = parts.body
                self._body_offset = parts.end
                self.fm = _parse_frontmatter_block(parts.block)
        except FrontmatterError as exc:
            self.fm = None
            self.fm_error = str(exc)
            self.body = self.text

    @property
    def masked_comments(self) -> str:
        if self._masked_comments is None:
            self._masked_comments = _context_mask(
                self.text,
                frontmatter="none" if self.fm_error else "mask",
                mask_comments=True,
                body_offset=0 if self.fm_error else self._body_offset,
            )
        return self._masked_comments

    @property
    def source_items(self) -> list[str]:
        if self._source_items_cache is None:
            self._source_items_cache = source_items(self.fm_block) if self.fm_block else []
        return self._source_items_cache

    @property
    def headings(self) -> list[tuple[int, int, str]]:
        if self._headings is None:
            self._headings = _extract_headings(self.masked_comments)
        return self._headings

    def section_spans(self, *names: str) -> list[tuple[int, int]]:
        return _spans_from_headings(self.headings, len(self.masked_comments), set(names))

    def section_body(self, name: str) -> str | None:
        if name == "Related pages" and self._related_body[0]:
            return self._related_body[1]
        spans = self.section_spans(name)
        if not spans:
            res = None
        else:
            start, end = spans[0]
            first_end = _line_end(self.text, start)
            res = "" if first_end >= end else self.text[first_end:end]
        if name == "Related pages":
            self._related_body = (True, res)
        return res

    def masked_section_bodies(self, name: str) -> list[str]:
        """Return masked body strings for every matching H2 section."""
        masked = self.masked_comments
        bodies: list[str] = []
        for start, end in self.section_spans(name):
            first_end = _line_end(self.text, start)
            bodies.append("" if first_end >= end else masked[first_end:end].replace("\x00", " "))
        return bodies

    @property
    def authored_link_view(self) -> str:
        if self._link_view is None:
            ref_spans = self.section_spans("Referenced by")
            combined = (
                self.text[: self._body_offset] + self.masked_comments[self._body_offset :]
                if self._body_offset and not self.fm_error
                else self.masked_comments
            )
            self._link_view = _splice_out_spans(combined, ref_spans).replace("\x00", " ")
        return self._link_view

    @property
    def evidentiary_view(self) -> str:
        if self._evidentiary_view is None:
            spans = self.section_spans("Referenced by", "Related pages")
            offset = 0 if self.fm_error else self._body_offset
            spliced = _splice_out_spans(
                self.masked_comments, [(max(s, offset), max(e, offset)) for s, e in spans]
            )
            self._evidentiary_view = spliced[offset:].replace("\x00", " ")
        return self._evidentiary_view

    def evidentiary_line_views(self) -> list[tuple[int, str, str]]:
        return _evidentiary_lines_from_masked(
            self.text, self.masked_comments, self.section_spans("Referenced by")
        )


__all__ = [
    "FACTORY_RULE_PAGES",
    "FrontmatterError",
    "HEADING_RE",
    "LINK_RE",
    "LOG_ENTRY_HEADER_RE",
    "META_PAGES",
    "ParsedPage",
    "RAW_REPO_TOKEN_RE",
    "WIKI_REPO_TOKEN_RE",
    "authored_body_view",
    "authored_link_view",
    "authored_prose_view",
    "canonical_authored_text",
    "dangling_slugs",
    "evidentiary_line_views",
    "evidentiary_view",
    "frontmatter_block",
    "get_entity_pages",
    "markdown_lines",
    "markdown_structure_view",
    "parse_log_entry_date",
    "parse_log_entry_type",
    "section_body",
    "section_spans",
    "source_items",
    "split_frontmatter",
    "split_quoted_csv",
    "strip_sections",
    "strip_yaml_inline_comment",
]
