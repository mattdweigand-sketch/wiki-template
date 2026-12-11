#!/usr/bin/env python3
"""Shared Markdown and frontmatter parsing primitives for wiki scripts."""

from __future__ import annotations

import re
from collections.abc import Collection
from dataclasses import dataclass, field
from pathlib import Path

# A wikilink slug, ignoring backslash-escaped \[[...]], optional folder prefix(es),
# optional #heading anchor, and optional |alias or GFM-table \|alias:
#   [[slug]], [[dir/slug]], [[slug#sec]], [[slug|alias]], [[slug\|alias]], [[dir/]]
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
# CommonMark §4.5: up to 3 spaces (not tabs); backtick fences cannot have ` in info string.
FENCE_OPEN_RE = re.compile(r"^[ ]{0,3}(`{3,}(?=[^`\r\n]*$)|~{3,})([^\r\n]*)$")
_TOKEN_JUMP_RE = re.compile(r"(?:^|(?<=[\r\n]))[ ]{0,3}(?:`{3,}|~{3,})[^\r\n]*|<!--|`+")
_NON_LINE_BREAK_RE = re.compile(r"[^\r\n]")
_PARA_BREAK_RE = re.compile(r"(?:\r\n|\r|\n)[ \t]*(?:\r\n|\r|\n)")


class FrontmatterError(ValueError):
    """A leading frontmatter opener is malformed or has no exact close."""


@dataclass(frozen=True)
class _FrontmatterParts:
    block: str
    body: str
    end: int


LOG_ENTRY_HEADER_RE = re.compile(
    r"^## (?:(?:\[(?P<bracketed>\d{4}-\d{2}-\d{2})\])|"
    r"(?P<plain>\d{4}-\d{2}-\d{2}))"
    r"(?:$| \| (?:(?P<piped>[A-Za-z][\w-]*).*|.+)| (?P<worded>[A-Za-z][\w-]*).*)$"
)


def _line_value(line: str) -> str:
    if line.endswith("\r\n"):
        return line[:-2]
    if line.endswith(("\n", "\r")):
        return line[:-1]
    return line


def parse_log_entry_date(line: str) -> str | None:
    """The entry date if `line` is a recognized log entry header, else None."""
    match = LOG_ENTRY_HEADER_RE.match(_line_value(line))
    if not match:
        return None
    return match.group("bracketed") or match.group("plain")


def parse_log_entry_type(line: str) -> str | None:
    """The lowercased entry-type token from a recognized log entry header, or None."""
    match = LOG_ENTRY_HEADER_RE.match(_line_value(line))
    if not match:
        return None
    token = match.group("piped") or match.group("worded")
    return token.lower() if token else None


_MARKDOWN_LINE_RE = re.compile(r"[^\r\n]*(?:\r\n|\r|\n)|[^\r\n]+")


def markdown_lines(text: str) -> list[str]:
    """Split into lines at LF, CRLF, or CR only, keeping line endings."""
    return _MARKDOWN_LINE_RE.findall(text)


def _line_end(text: str, start: int) -> int:
    n = len(text)
    i = start
    while i < n:
        ch = text[i]
        if ch == "\n":
            return i + 1
        if ch == "\r":
            return i + 2 if i + 1 < n and text[i + 1] == "\n" else i + 1
        i += 1
    return n


def _leading_frontmatter(text: str) -> _FrontmatterParts | None:
    """Return the one exact leading frontmatter region, if present."""
    lines = markdown_lines(text)
    if not lines:
        return None
    first = _line_value(lines[0])
    if first != "---":
        if first.startswith("---"):
            raise FrontmatterError("leading frontmatter opener must be exactly '---'")
        return None

    offset = len(lines[0])
    for line in lines[1:]:
        if _line_value(line) == "---":
            block = text[len(lines[0]) : offset]
            if block.endswith("\r\n"):
                block = block[:-2]
            elif block.endswith(("\n", "\r")):
                block = block[:-1]
            end = offset + len(line)
            return _FrontmatterParts(block=block, body=text[end:], end=end)
        offset += len(line)
    raise FrontmatterError("leading frontmatter is missing an exact closing '---' line")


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
                in_quote = None
        elif ch == '"':
            in_quote = '"'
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
        bracket_depth == 0
        and (value.endswith("'") or (value.endswith('"') and value.count('"') % 2 == 1))
    ):
        raise FrontmatterError(f"frontmatter value for {key} has mismatched quotes")
    return value


def split_frontmatter(text: str) -> tuple[dict[str, str] | None, str]:
    """Return (frontmatter_dict_of_toplevel_keys, body_text)."""
    parts = _leading_frontmatter(text)
    if parts is None:
        return None, text
    fm_block, body = parts.block, parts.body
    fm: dict[str, str] = {}
    for raw_line in markdown_lines(fm_block):
        line = _line_value(raw_line)
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        km = re.match(r"^([A-Za-z_][A-Za-z0-9_-]*):(.*)$", line)
        if km:
            key = km.group(1)
            if key in fm:
                raise FrontmatterError(f"duplicate frontmatter key: {key}")
            fm[key] = _parse_yaml_scalar(key, km.group(2))
        elif not re.match(r"^[ \t]+(?:-|\S)", line):
            raise FrontmatterError(f"malformed frontmatter line: {line}")
    return fm, body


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
    mask_comments: bool,
    mask_inline_code: bool = True,
) -> str:
    """Mask fenced code, optionally inline code spans, and optionally frontmatter/HTML comments.

    Uses C-backed regex jumps between delimiters rather than character-by-character
    Python iteration, and bounds inline code spans to the current paragraph so a
    stray unmatched backtick does not blank subsequent sections.
    """
    if frontmatter not in {"preserve", "mask", "none"}:
        raise ValueError(f"unsupported frontmatter mode: {frontmatter}")
    out: list[str] = []
    start = 0
    if frontmatter != "none":
        parts = _leading_frontmatter(text)
        if parts is not None:
            out.append(_mask_chunk(text[: parts.end]) if frontmatter == "mask" else text[: parts.end])
            start = parts.end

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

        at_line_start = tok_start == 0 or text[tok_start - 1] in "\r\n"
        if at_line_start:
            line_end = _line_end(text, tok_start)
            fm = FENCE_OPEN_RE.match(_line_value(text[tok_start:line_end]))
            if fm:
                run = fm.group(1)
                char, length = run[0], len(run)
                # Scan line-by-line for matching closing fence (supports \n, \r\n, and \r).
                close_re = re.compile(rf"^[ ]{{0,3}}{re.escape(char)}{{{length},}}[ \t]*$")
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
                out.append(
                    _mask_chunk(text[tok_start:end]) if mask_inline_code else text[tok_start:end]
                )
                pos = end
            else:
                out.append(text[tok_start:run_end])
                pos = run_end
            continue

        out.append(text[tok_start])
        pos = tok_start + 1
    return "".join(out)


def _heading(line: str) -> tuple[int, str] | None:
    match = HEADING_RE.match(line)
    if not match:
        return None
    title = re.sub(r"[ \t]+#+[ \t]*$", "", match.group(2)).strip()
    return len(match.group(1)), title.casefold()


def _section_spans_from_masked(
    masked: str, names: set[str]
) -> list[tuple[int, int]]:
    wanted = {name.casefold() for name in names}
    lines = markdown_lines(masked)
    headings: list[tuple[int, int, str]] = []
    offset = 0
    for line in lines:
        parsed = _heading(_line_value(line))
        if parsed is not None:
            headings.append((offset, parsed[0], parsed[1]))
        offset += len(line)

    spans: list[tuple[int, int]] = []
    total_len = len(masked)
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


def _section_spans(
    text: str, names: set[str], *, parse_frontmatter: bool = True
) -> list[tuple[int, int]]:
    """Locate named Markdown sections outside code and comments."""
    masked = _context_mask(
        text,
        frontmatter="mask" if parse_frontmatter else "none",
        mask_comments=True,
    )
    return _section_spans_from_masked(masked, names)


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
    return _section_spans(text, set(names))


def section_body(text: str, name: str) -> str | None:
    """Body of the first named section, or ``None`` when absent."""
    spans = _section_spans(text, {name})
    if not spans:
        return None
    start, end = spans[0]
    first_end = _line_end(text, start)
    if first_end >= end:
        return ""
    return text[first_end:end]


def strip_sections(text: str, *names: str) -> str:
    """Remove named sections while preserving every byte outside their spans."""
    return _splice_out_spans(text, _section_spans(text, set(names), parse_frontmatter=True))


def strip_body_sections(text: str, *names: str) -> str:
    """Remove sections from already-split body text (no frontmatter reparse)."""
    return _splice_out_spans(text, _section_spans(text, set(names), parse_frontmatter=False))


def authored_link_view(text: str) -> str:
    """Authored link graph: generated backlinks and all code are excluded (single mask pass)."""
    masked_comments = _context_mask(text, frontmatter="mask", mask_comments=True)
    ref_spans = _section_spans_from_masked(masked_comments, {"Referenced by"})
    masked_preserve = _context_mask(text, frontmatter="preserve", mask_comments=False)
    return _splice_out_spans(masked_preserve, ref_spans).replace("\x00", " ")


# Backwards-compatible alias for callers expecting status_review_view.
status_review_view = authored_link_view


def strip_code_spans(text: str) -> str:
    """Mask fenced code blocks and inline code spans while preserving comments and frontmatter."""
    return _context_mask(text, frontmatter="preserve", mask_comments=False).replace("\x00", " ")


def authored_body_view(text: str) -> str:
    """Authored body prose with code and HTML comments masked."""
    return _context_mask(text, frontmatter="none", mask_comments=True).replace("\x00", " ")


def authored_prose_view(text: str) -> str:
    """Body text with fenced code blocks and HTML comments masked, preserving inline code spans."""
    return _context_mask(
        text, frontmatter="none", mask_comments=True, mask_inline_code=False
    ).replace("\x00", " ")


def evidentiary_view(text: str) -> str:
    """Authored evidence excluding metadata, link sections, code, and comments (single mask pass)."""
    masked = _context_mask(text, frontmatter="mask", mask_comments=True)
    spans = _section_spans_from_masked(masked, {"Referenced by", "Related pages"})
    parts = _leading_frontmatter(text)
    body_start = parts.end if parts is not None else 0
    spliced = _splice_out_spans(masked, [(max(s, body_start), max(e, body_start)) for s, e in spans])
    return spliced[body_start:].replace("\x00", " ")


def evidentiary_line_views(text: str) -> list[tuple[int, str, str]]:
    """Return original and masked evidence lines with one-based positions (single mask pass)."""
    masked_str = _context_mask(text, frontmatter="mask", mask_comments=True)
    spans = _section_spans_from_masked(masked_str, {"Referenced by"})
    if spans:
        chars = list(masked_str)
        for start, end in spans:
            for index in range(start, end):
                if chars[index] not in "\r\n":
                    chars[index] = "\x00"
        masked_str = "".join(chars)
    visible_lines = markdown_lines(masked_str)
    original_lines = markdown_lines(text)
    return [
        (line_number, original_lines[line_number - 1], visible)
        for line_number, visible in enumerate(visible_lines, start=1)
        if visible.strip("\x00\r\n ")
    ]


def canonical_authored_text(text: str) -> str:
    """Canonical authored content with generated backlink sections removed."""
    canonical = text
    for start, end in reversed(_section_spans(canonical, {"Referenced by"})):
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
    """All entity pages under `wiki_root`: top-level non-meta pages + 1-level subfolders."""
    pages: list[Path] = []
    if not wiki_root.exists():
        return pages
    for p in wiki_root.rglob("*.md"):
        parts = p.relative_to(wiki_root).parts
        if any(part.startswith("_") for part in parts[:-1]):
            continue
        if len(parts) == 1 and p.stem not in META_PAGES:
            pages.append(p)
        elif len(parts) == 2:
            pages.append(p)
    return sorted(pages)


def split_quoted_csv(value: str) -> list[str]:
    """Split an inline YAML scalar or [list] into items without breaking on apostrophes."""
    if not value:
        return []
    value = value.strip()
    if value.startswith("[") and value.endswith("]"):
        value = value[1:-1]
    elif value.startswith("["):
        value = value[1:]
    elif value.endswith("]"):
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

        # Only enter quote mode when the quote starts the current item!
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
    _masked_preserve: str | None = field(init=False, default=None, repr=False)
    _link_view: str | None = field(init=False, default=None, repr=False)
    _evidentiary_view: str | None = field(init=False, default=None, repr=False)
    _related_body: tuple[bool, str | None] = field(init=False, default=(False, None), repr=False)

    def __post_init__(self) -> None:
        try:
            parts = _leading_frontmatter(self.text)
            if parts is None:
                self.fm = None
                self.fm_block = ""
                self.body = self.text
                self._body_offset = 0
            else:
                self.fm_block = parts.block
                self.body = parts.body
                self._body_offset = parts.end
                self.fm, _ = split_frontmatter(self.text)
        except FrontmatterError as exc:
            self.fm = None
            self.fm_error = str(exc)
            self.fm_block = ""
            self.body = self.text
            self._body_offset = 0

    @property
    def masked_comments(self) -> str:
        if self._masked_comments is None:
            self._masked_comments = _context_mask(
                self.text, frontmatter="mask", mask_comments=True
            )
        return self._masked_comments

    @property
    def masked_preserve(self) -> str:
        if self._masked_preserve is None:
            self._masked_preserve = _context_mask(
                self.text, frontmatter="preserve", mask_comments=False
            )
        return self._masked_preserve

    def section_spans(self, *names: str) -> list[tuple[int, int]]:
        return _section_spans_from_masked(self.masked_comments, set(names))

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

    @property
    def authored_link_view(self) -> str:
        if self._link_view is None:
            ref_spans = self.section_spans("Referenced by")
            self._link_view = _splice_out_spans(self.masked_preserve, ref_spans).replace("\x00", " ")
        return self._link_view

    @property
    def evidentiary_view(self) -> str:
        if self._evidentiary_view is None:
            spans = self.section_spans("Referenced by", "Related pages")
            offset = self._body_offset
            spliced = _splice_out_spans(
                self.masked_comments,
                [(max(s, offset), max(e, offset)) for s, e in spans],
            )
            self._evidentiary_view = spliced[offset:].replace("\x00", " ")
        return self._evidentiary_view

    def evidentiary_line_views(self) -> list[tuple[int, str, str]]:
        masked_str = self.masked_comments
        spans = self.section_spans("Referenced by")
        if spans:
            chars = list(masked_str)
            for start, end in spans:
                for index in range(start, end):
                    if chars[index] not in "\r\n":
                        chars[index] = "\x00"
            masked_str = "".join(chars)
        visible_lines = markdown_lines(masked_str)
        original_lines = markdown_lines(self.text)
        return [
            (line_number, original_lines[line_number - 1], visible)
            for line_number, visible in enumerate(visible_lines, start=1)
            if visible.strip("\x00\r\n ")
        ]


__all__ = [
    "FACTORY_RULE_PAGES",
    "FrontmatterError",
    "LINK_RE",
    "META_PAGES",
    "ParsedPage",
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
    "split_frontmatter",
    "split_quoted_csv",
    "status_review_view",
    "strip_body_sections",
    "strip_code_spans",
    "strip_sections",
]
