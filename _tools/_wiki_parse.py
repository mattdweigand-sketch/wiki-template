#!/usr/bin/env python3
"""Shared Markdown and YAML-subset frontmatter parsing primitives for wiki scripts."""

from __future__ import annotations

import functools
import re
from collections.abc import Collection, Iterator
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath

from _fs import (
    HTTP_URL_RE,
    INTERNAL_WIKI_DIRS,
    LEGACY_MAINTENANCE_META_PAGES,
    META_PAGES,
    SHELF_INDEX_NAME,
    URI_SCHEME_RE,
    RepoPathError,
    find_meta_path,
    is_http_url,
    resolve_repo_path,
    validate_repo_path,
)

LINK_RE = re.compile(
    r"(?<!\\)\[\[(?:[^\[\]|#/\\]+/)*([^\[\]|#\\]+?)(?:#[^\[\]|\\]+)?(?:\\?\|[^\]]+)?\]\]"
)
MD_LINK_RE = re.compile(
    r"(?<!\!)\[(?:\\.|[^\[\]]|\[(?:\\.|[^\[\]])*\])*\]\((<[^<>\r\n]+>|(?:[^()\s]|\([^()\s]*\))+)(?:\s[^)]*)?\)"
)
FACTORY_RULE_PAGES: dict[str, str] = {
    "SCHEMA": "_meta/schema.md",
    "design-notes": "_meta/design-notes.md",
    "schema": "_meta/schema.md",
}
HEADING_RE = re.compile(r"^[ ]{0,3}(#{1,6})[ \t]+(.+?)[ \t]*$")
TRAILING_HASH_RE = re.compile(r"[ \t]+#+[ \t]*$")
FENCE_OPEN_RE = re.compile(r"^[ ]{0,3}(`{3,}(?=[^`\r\n]*$)|~{3,})([^\r\n]*)$")
RAW_REPO_TOKEN_RE = re.compile(r"(?<![-A-Za-z0-9_./:\x00\x5c])raw/[^\s,\]\"')]+")
WIKI_REPO_TOKEN_RE = re.compile(
    r"(?<![-A-Za-z0-9_./:\x00\x5c])wiki/[^\s,\])]+?\.md(?=$|[\s,\])}>\"'|]|[.;:](?=$|\s))"
)
SOURCE_NONSLUG_PREFIX_RE = re.compile(r"^(experience|web|deliverable|source)[:\s]", re.I)
STATUS_RE = re.compile(r"\*\*Status(?: note)?\s*\((\d{4}-\d{2}-\d{2})\)")
VOLATILE_STATUS_RE = re.compile(
    r"\b(still (?:missing|open|pending|owed|outstanding)|remains? open|not yet|tentative(?:ly)?"
    r"|awaiting|in progress|up in the air|yet to be|to be determined|unresolved|pending)\b",
    re.IGNORECASE,
)
LOG_ENTRY_HEADER_RE = re.compile(
    r"^## (?:(?:\[(?P<bracketed>\d{4}-\d{2}-\d{2})\])|(?P<plain>\d{4}-\d{2}-\d{2}))"
    r"(?:$| \| (?:(?P<piped>[A-Za-z][\w-]*).*|.+)| (?P<worded>[A-Za-z][\w-]*).*)$"
)

_LINE_RE = re.compile(r"[^\r\n]*(?:\r\n|\r|\n)|[^\r\n]+")
_FM_KEY_RE = re.compile(r"^([A-Za-z_][A-Za-z0-9_-]*):(.*)$")
_BLOCK_ITEM_RE = re.compile(r"^[ \t]+-\s+(.*)$")
_TOKEN_JUMP_RE = re.compile(r"(?:^|(?<=[\r\n]))[ ]{0,3}(?:`{3,}|~{3,})[^\r\n]*|<!--|`+")
_PARA_BREAK_RE = re.compile(r"(?:\r\n|\r|\n)[ \t]*(?:\r\n|\r|\n)")
_NON_EOL_RE = re.compile(r"[^\r\n]")
_TRAILING_NOTE_RE = re.compile(r"\s+\([^)]*\)\s*$")
_RAW_OR_WIKI_PREFIX_RE = re.compile(r"(?:raw|wiki)[\\/]", re.I)


class FrontmatterError(ValueError):
    """Leading frontmatter is malformed or unclosed."""


@functools.lru_cache(maxsize=16)
def _backtick_close_re(rlen: int) -> re.Pattern[str]:
    return re.compile(rf"(?<!`)`{{{rlen}}}(?!`)")


@functools.lru_cache(maxsize=16)
def _fence_close_re(ch: str, rlen: int) -> re.Pattern[str]:
    return re.compile(rf"^[ ]{{0,3}}{re.escape(ch)}{{{rlen},}}[ \t]*$")


def _strip_eol(line: str) -> str:
    return line[:-2] if line.endswith("\r\n") else (line[:-1] if line.endswith(("\n", "\r")) else line)


def markdown_lines(text: str) -> list[str]:
    """Split text at LF, CRLF, or CR only, preserving line endings."""
    return _LINE_RE.findall(text)


def parse_log_entry_date(line: str) -> str | None:
    m = LOG_ENTRY_HEADER_RE.match(_strip_eol(line))
    return (m.group("bracketed") or m.group("plain")) if m else None


def parse_log_entry_type(line: str) -> str | None:
    m = LOG_ENTRY_HEADER_RE.match(_strip_eol(line))
    tok = (m.group("piped") or m.group("worded")) if m else None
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
    block: list[str] = []
    for line in lines[1:]:
        if _strip_eol(line) == "---":
            end = offset + len(line)
            return "".join(block), text[end:], end
        block.append(line)
        offset += len(line)
    raise FrontmatterError("leading frontmatter is missing an exact closing '---' line")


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
            if (sc := _scan_quoted(val, i)) is None:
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
            raise FrontmatterError(f"frontmatter value for {key} has mismatched quotes")
        if val[sc[1] :].strip():
            raise FrontmatterError(f"frontmatter value for {key} has trailing characters after quote")
        return sc[0]
    if val.count('"') % 2 == 1 and '\\"' not in val:
        raise FrontmatterError(f"frontmatter value for {key} has mismatched quotes")
    return val


def _parse_inline_list(key: str, value: str) -> list[str]:
    val = value.strip()
    if not val.endswith("]"):
        raise FrontmatterError(f"frontmatter inline list for {key} is missing closing ']'")
    inner, i, n = val[1:-1], 0, len(val) - 2
    items: list[str] = []
    cur: list[str] = []
    while i < n:
        ch = inner[i]
        if ch in "\"'" and not "".join(cur).strip():
            sc = _scan_quoted(inner, i)
            if sc is None:
                raise FrontmatterError(f"frontmatter inline list for {key} has mismatched quotes")
            quoted_val, i = sc
            while i < n and inner[i] in " \t":
                i += 1
            if i < n and inner[i] != ",":
                raise FrontmatterError(f"frontmatter inline list for {key} has trailing characters after quote")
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


def _parse_frontmatter(block: str) -> tuple[dict[str, str], dict[str, list[str]]]:
    fm: dict[str, str] = {}
    lists: dict[str, list[str]] = {}
    cur_key: str | None = None
    for raw_line in markdown_lines(block):
        line = _strip_eol(raw_line)
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        if km := _FM_KEY_RE.match(line):
            key = km.group(1)
            if key in fm:
                raise FrontmatterError(f"duplicate frontmatter key: {key}")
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
                raise FrontmatterError(f"unexpected list item before key: {line}")
            if item := _unquote_scalar(cur_key, bm.group(1)):
                lists[cur_key].append(item)
        else:
            raise FrontmatterError(f"unsupported or malformed frontmatter line: {line}")
    return fm, lists


def _mask_frontmatter_comments(fm_region: str) -> str:
    """Replace YAML comment spans inside frontmatter with \\x00 while preserving offsets."""
    out: list[str] = []
    for raw_line in markdown_lines(fm_region):
        line = _strip_eol(raw_line)
        eol = raw_line[len(line) :]
        if line.lstrip().startswith("#"):
            out.append("\x00" * len(line) + eol)
        elif (m := _FM_KEY_RE.match(line)) or (m := _BLOCK_ITEM_RE.match(line)):
            idx = 2 if m.re is _FM_KEY_RE else 1
            vraw = m.group(idx)
            keep = m.start(idx) + (len(vraw) - len(vraw.lstrip())) + len(_strip_comment(vraw))
            out.append((line[:keep] + "\x00" * (len(line) - keep) + eol) if keep < len(line) else raw_line)
        else:
            out.append(raw_line)
    return "".join(out)


def split_frontmatter(text: str) -> tuple[dict[str, str] | None, str]:
    region = _split_frontmatter_region(text)
    return (None, text) if region is None else (_parse_frontmatter(region[0])[0], region[1])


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
    pos, n = 0, len(text)
    if body_offset > 0:
        out.append(_NON_EOL_RE.sub("\x00", text[:body_offset]) if mask_frontmatter else text[:body_offset])
        pos = body_offset
    while pos < n:
        if not (m := _TOKEN_JUMP_RE.search(text, pos)):
            out.append(text[pos:])
            break
        start = m.start()
        if start > pos:
            out.append(text[pos:start])
        if start == 0 or text[start - 1] in "\r\n":
            eol = text.find("\n", start)
            line_end = n if eol < 0 else eol + 1
            if fm := FENCE_OPEN_RE.match(_strip_eol(text[start:line_end])):
                close_re = _fence_close_re(fm.group(1)[0], len(fm.group(1)))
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
        elif text[start] == "`":
            bs = 0
            k = start - 1
            while k >= 0 and text[k] == "\\":
                bs += 1
                k -= 1
            if bs % 2 == 1:
                out.append("`")
                pos = start + 1
                continue
            run_end = start
            while run_end < n and text[run_end] == "`":
                run_end += 1
            pbreak = _PARA_BREAK_RE.search(text, run_end)
            if cm := _backtick_close_re(run_end - start).search(text, run_end, pbreak.start() if pbreak else n):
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


def _splice(text: str, spans: list[tuple[int, int]]) -> str:
    if not spans:
        return text
    parts: list[str] = []
    cursor = 0
    for s, e in spans:
        parts.append(text[cursor:s])
        cursor = e
    parts.append(text[cursor:])
    return "".join(parts)


def section_spans(text: str, *names: str) -> list[tuple[int, int]]:
    return ParsedPage(Path("<mem>"), text).section_spans(*names)


def authored_body_view(text: str) -> str:
    return mask_markdown(text, mask_frontmatter=False).replace("\x00", " ")


def markdown_structure_view(text: str) -> str:
    region = _split_frontmatter_region(text)
    return mask_markdown(text, body_offset=region[2] if region else 0, mask_frontmatter=True).replace("\x00", " ")


def canonical_authored_text(text: str) -> str:
    """Authored page text with generated '## Referenced by' sections removed."""
    canonical = text
    for start, end in reversed(section_spans(canonical, "Referenced by")):
        before, after = canonical[:start], canonical[end:]
        canonical = (
            before.rstrip("\r\n") + "\n\n" + after.lstrip("\r\n")
            if before and after
            else (before.rstrip("\r\n") or after.lstrip("\r\n"))
        )
    return canonical.rstrip("\r\n") + "\n" if canonical else ""


def is_nonrepository_source_reference(value: str) -> bool:
    return bool(SOURCE_NONSLUG_PREFIX_RE.match(value)) or is_http_url(value)


def _valid_token(tok: str, prefix: str) -> bool:
    try:
        validate_repo_path(tok.rstrip("/") if prefix == "raw" else tok, allowed_prefixes=(prefix,))
        return True
    except RepoPathError:
        return False


def extract_source_tokens(
    item: str,
    *,
    available_raw: Collection[str] | None = None,
    repo_root: Path | None = None,
) -> tuple[list[str], list[str], list[str]]:
    """Single source of truth for parsing raw/ and wiki/*.md tokens from one frontmatter sources: item."""
    if is_nonrepository_source_reference(item):
        return [], [], []
    if item.startswith("raw/"):
        cand = item.rstrip(".,:")
        prefix = cand.rstrip("/") + "/"
        exact = (
            available_raw is not None and (cand in available_raw or any(c.startswith(prefix) for c in available_raw))
        ) or (repo_root is not None and _valid_token(cand, "raw") and (repo_root / cand.rstrip("/")).exists())
        if not exact and " (" in cand:
            cand = _TRAILING_NOTE_RE.sub("", cand).rstrip(".,:")
        return ([cand], [], []) if _valid_token(cand, "raw") else ([], [], [f"unsafe repository path expression in {item!r}"])

    scan = HTTP_URL_RE.sub(lambda m: "\x00" * (m.end() - m.start()), item)
    raw_matches = list(RAW_REPO_TOKEN_RE.finditer(scan))
    wiki_matches = list(WIKI_REPO_TOKEN_RE.finditer(scan))
    safe_spans = [m.span() for m in (*raw_matches, *wiki_matches)]
    errors: list[str] = []
    if any(not any(s <= m.start() < e for s, e in safe_spans) for m in _RAW_OR_WIKI_PREFIX_RE.finditer(scan)):
        errors.append(f"unsafe repository path expression in {item!r}")
    elif not raw_matches and not wiki_matches and (
        "/" in scan or "\\" in scan or item.startswith((".", "~")) or (not any(c.isspace() for c in item) and Path(item).suffix)
    ):
        errors.append(f"unsafe provenance path expression: {item!r}")

    raw_tokens: list[str] = []
    wiki_tokens: list[str] = []
    for tok, prefix, dest in (
        *((m.group(0).rstrip(".,:"), "raw", raw_tokens) for m in raw_matches),
        *((m.group(0), "wiki", wiki_tokens) for m in wiki_matches),
    ):
        if _valid_token(tok, prefix):
            dest.append(tok)
        else:
            errors.append(f"unsafe repository path expression in {item!r}")
    return raw_tokens, wiki_tokens, errors


def resolve_source_repo_references(item: str, *, repo_root: Path) -> tuple[list[tuple[str, str]], list[str]]:
    """Extract and resolve raw/ and wiki/*.md provenance paths inside one sources: item."""
    raw_tokens, wiki_tokens, errors = extract_source_tokens(item, repo_root=repo_root)
    refs: list[tuple[str, str]] = []
    for rref in raw_tokens:
        try:
            refs.append(("raw", resolve_repo_path(rref.rstrip("/"), repo_root=repo_root, allowed_prefixes=("raw",), require_file=False)))
        except RepoPathError:
            errors.append(f"'{rref}' does not exist or is unsafe")
    for wref in wiki_tokens:
        try:
            refs.append(("wiki", resolve_repo_path(wref, repo_root=repo_root, allowed_prefixes=("wiki",))))
        except RepoPathError:
            errors.append(f"'{wref}' does not exist or is unsafe")
    return refs, errors


def read_meta(
    wiki_root: Path,
    name: str,
    meta_texts: dict[str, str] | None = None,
    *,
    allow_legacy_root: bool = False,
) -> tuple[str | None, str | None]:
    if meta_texts is not None and name in meta_texts:
        return meta_texts[name], None
    path = find_meta_path(wiki_root, name, allow_legacy_root=allow_legacy_root)
    if not path.exists():
        return None, None
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        return None, f"cannot read UTF-8: {exc}"
    if meta_texts is not None:
        meta_texts[name] = text
    return text, None


def normalize_quote(text: str) -> str:
    for a, b in (("’", "'"), ("‘", "'"), ("“", '"'), ("”", '"'), ("—", " "), ("–", " ")):
        text = text.replace(a, b)
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9' ]+", " ", text.lower())).strip()


def glossary_entry_lines(glossary_text: str | None) -> Iterator[tuple[str, str]]:
    if glossary_text is None:
        return
    term: str | None = None
    for raw in markdown_lines(authored_body_view(glossary_text)):
        line = raw.rstrip("\r\n")
        if line.startswith("### "):
            term = line[4:].strip()
        elif line.startswith(("# ", "## ")):
            term = None
        elif term is not None:
            yield term, line


def extract_md_link_targets(text: str) -> list[str]:
    """Return non-URI Markdown link targets from already-masked prose."""
    out: list[str] = []
    for m in MD_LINK_RE.finditer(text):
        raw = m.group(1).strip().strip("<>")
        if raw and not URI_SCHEME_RE.match(raw):
            out.append(raw)
    return out


def extract_link_slugs(text: str) -> list[str]:
    """Extract referenced wiki/rule page slugs from both relative Markdown links and [[wikilinks]]."""
    out: list[str] = [s for s in LINK_RE.findall(text) if not s.endswith("/")]
    for raw in extract_md_link_targets(text):
        target = raw.split("?", 1)[0].partition("#")[0]
        if not target or not target.lower().endswith(".md"):
            continue
        stem = PurePosixPath(target).stem
        if stem and stem != "_index":
            out.append(stem)
    return out


def has_internal_link(text: str) -> bool:
    return bool(extract_link_slugs(text))


def extract_leading_h1(parsed: ParsedPage) -> str | None:
    """Return the first non-blank line's H1 heading text after frontmatter, or None."""
    for raw in markdown_lines(parsed.body):
        line = _strip_eol(raw)
        if not line.strip():
            continue
        if (m := HEADING_RE.match(line)) and len(m.group(1)) == 1:
            return TRAILING_HASH_RE.sub("", m.group(2)).strip()
        return None
    return None


def dangling_slugs(text: str, valid_slugs: Collection[str]) -> list[str]:
    return [s for s in LINK_RE.findall(ParsedPage(Path("<mem>"), text).authored_link_view) if not s.endswith("/") and s not in valid_slugs]


def get_entity_pages(wiki_root: Path, *, allow_legacy_root: bool = False) -> list[Path]:
    """Return sorted entity pages under wiki_root (1-level non-internal subfolders + non-meta root)."""
    if not wiki_root.exists():
        return []
    meta_stems = META_PAGES | LEGACY_MAINTENANCE_META_PAGES if allow_legacy_root else META_PAGES
    return sorted(
        p for p in wiki_root.rglob("*.md")
        if (len(parts := p.relative_to(wiki_root).parts) == 1 and p.stem not in meta_stems)
        or (len(parts) == 2 and parts[0] not in INTERNAL_WIKI_DIRS and p.name != SHELF_INDEX_NAME)
    )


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
            self.fm_error, self.body = str(exc), self.text

    @property
    def source_items(self) -> list[str]:
        return list(self.fm_lists.get("sources", ()))

    @property
    def masked(self) -> str:
        if self._masked is None:
            self._masked = mask_markdown(
                self.text, body_offset=0 if self.fm_error else self._body_offset, mask_frontmatter=not bool(self.fm_error)
            )
        return self._masked

    @property
    def headings(self) -> list[tuple[int, int, str]]:
        if self._headings is None:
            hs: list[tuple[int, int, str]] = []
            offset = 0
            for line in markdown_lines(self.masked):
                if m := HEADING_RE.match(_strip_eol(line)):
                    hs.append((offset, len(m.group(1)), TRAILING_HASH_RE.sub("", m.group(2)).strip().casefold()))
                offset += len(line)
            self._headings = hs
        return self._headings

    def section_spans(self, *names: str) -> list[tuple[int, int]]:
        wanted = {name.casefold() for name in names}
        hs, total = self.headings, len(self.masked)
        return [
            (start, next((ns for ns, nl, _ in hs[idx + 1 :] if nl <= level), total))
            for idx, (start, level, title) in enumerate(hs)
            if level == 2 and title in wanted
        ]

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
            combined = _mask_frontmatter_comments(self.text[:off]) + self.masked[off:] if off else self.masked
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
        """Return (1-based line_no, raw_line, visible_masked_line) excluding frontmatter/code/Referenced by/Related pages."""
        m = self.masked
        if excluded := self.section_spans("Referenced by", "Related pages"):
            chunks: list[str] = []
            cur = 0
            for s, e in excluded:
                chunks.extend((m[cur:s], _NON_EOL_RE.sub("\x00", m[s:e])))
                cur = e
            chunks.append(m[cur:])
            m = "".join(chunks)
        return [
            (i, raw, vis)
            for i, (raw, vis) in enumerate(zip(markdown_lines(self.text), markdown_lines(m), strict=True), 1)
            if vis.strip("\x00\r\n ")
        ]
