#!/usr/bin/env python3
"""Repository-wide deterministic checks for wiki lint."""

from __future__ import annotations

import json
import os
import re
import shlex
import subprocess
from collections.abc import Collection, Mapping
from datetime import date
from pathlib import Path
from typing import Optional

from _durable_files import DurableFileError, require_single_link_regular
from _repo_paths import RepoPathError, validate_repo_path_syntax
from _strict_json import reject_duplicate_json_keys
from _wiki_parse import (
    FENCE_OPEN_RE,
    META_PAGES,
    ParsedPage,
    authored_body_view,
    get_entity_pages,
    parse_log_entry_date,
    parse_log_entry_type,
)
from wiki_entity_catalog import (
    CatalogError,
    EntityCatalog,
    load_entity_catalog,
    validate_configured_layout,
)
from wiki_lint_contract import (
    ADJUDICATIONS_PATH,
    DATE_RE,
    ENTITY_CATALOG,
    FOLDER_TYPE,
    KEBAB_RE,
    LEGACY_RESTORED_ROOT_DIRS,
    LEGACY_RESTORED_ROOT_FILES,
    LEGACY_RESTORED_WIKI_FILES,
    LEGACY_RESTORED_WIKI_STATE_FILES,
    LintFailures,
    RAW_ALLOWED_FILES,
    ROOT_ALLOWED_DIRS,
    ROOT_ALLOWED_FILES,
    SOURCING_QUEUE_COUNT_ATTR_RE,
    SOURCING_QUEUE_COUNT_MARKER_INTENT_RE,
    SOURCING_QUEUE_COUNT_MARKER_RE,
    STALE_SWEEP_PROOF_REQUIRED_FROM,
    WIKI_ALLOWED_DIRS,
    WIKI_ALLOWED_FILES,
    WIKI_INTERNAL_DIRS,
    WIKI_ROOT,
    WIKI_STATE_ALLOWED_FILES,
)
from wiki_lint_frontmatter import fm_scalar


RawBucketRegistry = tuple[Optional[set[str]], Optional[str]]
SourcingQueueMarker = tuple[str, int, int]
SourcingQueueMarkers = tuple[list[SourcingQueueMarker], LintFailures]
LogEntry = dict[str, object]
AdjudicationDocument = dict[str, object]


def read_raw_buckets_registry(*, restored_tree: bool = False) -> RawBucketRegistry:
    """Load the governed raw-folder taxonomy, even when raw/ is absent.

    A malformed or empty registry must not disable membership checks by making
    the raw tree temporarily empty. Returns ``(bucket_names, error)``.
    """
    path = Path("_meta/raw-buckets.json")
    if restored_tree and not path.exists() and Path("scripts/raw-buckets.json").exists():
        path = Path("scripts/raw-buckets.json")
    if not path.exists():
        return None, "raw bucket taxonomy file is missing"
    try:
        raw = json.loads(
            path.read_text(encoding="utf-8"),
            object_pairs_hook=reject_duplicate_json_keys,
        )
    except (OSError, ValueError, UnicodeDecodeError) as exc:
        return None, f"unreadable JSON: {exc}"
    if not isinstance(raw, dict):
        return None, "top level must be a JSON object"
    description = raw.get("description")
    if not isinstance(description, str) or not fm_scalar(description):
        return None, "must contain a nonempty string 'description'"
    buckets = raw.get("buckets")
    if not isinstance(buckets, dict):
        return None, "must contain a 'buckets' object"
    if not buckets:
        return None, "'buckets' must be a nonempty object"
    for key, value in buckets.items():
        if not isinstance(key, str) or not KEBAB_RE.fullmatch(key):
            return None, f"bucket key {key!r} is not kebab-case"
        if not isinstance(value, str) or not fm_scalar(value):
            return None, f"bucket {key!r} needs a nonempty string description"
    return set(buckets), None


def check_meta_utf8(meta_texts: dict[str, str] | None = None) -> LintFailures:
    """Read every present governed wiki-root Markdown page as UTF-8."""
    fails = []
    for name in sorted(META_PAGES):
        if meta_texts is not None and name in meta_texts:
            continue
        path = WIKI_ROOT / f"{name}.md"
        if not path.exists():
            continue
        try:
            text = path.read_text(encoding="utf-8")
            if meta_texts is not None:
                meta_texts[name] = text
        except UnicodeDecodeError as exc:
            fails.append(("meta-encoding", str(path), f"not valid UTF-8: {exc}"))
        except OSError as exc:
            fails.append(("meta-encoding", str(path), f"could not read: {exc}"))
    return fails


def resolve_active_entity_catalog(
    *,
    restored_tree: bool = False,
) -> tuple[EntityCatalog, LintFailures]:
    """Load the target repo's entity catalog from cwd, falling back to host catalog when absent."""
    repo_root = Path.cwd().resolve()
    candidates = [Path("_meta/entity-catalog.json")]
    if restored_tree:
        candidates.append(Path("scripts/entity-catalog.json"))
    target: Path | None = None
    for candidate in candidates:
        if candidate.exists() or candidate.is_symlink():
            target = candidate
            break
    if target is None:
        if restored_tree:
            return ENTITY_CATALOG, [
                ("entity-configuration", "_meta/entity-catalog.json", "entity catalog file is missing")
            ]
        return ENTITY_CATALOG, []
    try:
        require_single_link_regular(repo_root / target, root=repo_root)
        return load_entity_catalog(repo_root / target), []
    except (DurableFileError, CatalogError) as exc:
        return ENTITY_CATALOG, [
            ("entity-configuration", str(target), f"cannot load entity catalog: {exc}")
        ]


def check_domain_configuration(catalog: EntityCatalog = ENTITY_CATALOG) -> LintFailures:
    """Require wiki/domain.md status=configured and only governed wiki/ entity folders."""
    validation = validate_configured_layout(Path.cwd().resolve(), catalog)
    return [
        ("entity-configuration", "wiki/domain.md", problem)
        for problem in validation.errors
    ]


# --------------------------- Tier 1 ---------------------------


def check_folder_structure(
    *,
    restored_tree: bool = False,
    allowed_wiki_dirs: Collection[str] | None = None,
) -> LintFailures:
    """Repo-level structure rules that should never require judgment."""
    fails = []
    wiki_allowed_dirs = WIKI_ALLOWED_DIRS if allowed_wiki_dirs is None else set(allowed_wiki_dirs)
    allowed_root_dirs = (
        ROOT_ALLOWED_DIRS | LEGACY_RESTORED_ROOT_DIRS
        if restored_tree
        else ROOT_ALLOWED_DIRS
    )
    allowed_root_files = (
        ROOT_ALLOWED_FILES | LEGACY_RESTORED_ROOT_FILES
        if restored_tree
        else ROOT_ALLOWED_FILES
    )
    allowed_wiki_files = (
        WIKI_ALLOWED_FILES | LEGACY_RESTORED_WIKI_FILES
        if restored_tree
        else WIKI_ALLOWED_FILES
    )
    allowed_wiki_state_files = (
        WIKI_STATE_ALLOWED_FILES | LEGACY_RESTORED_WIKI_STATE_FILES
        if restored_tree
        else WIKI_STATE_ALLOWED_FILES
    )

    ds_store_paths: list[Path] = []
    skip_dirs = {".git", "raw", "tmp", "deliverables", ".venv", "__pycache__"}
    for dirpath, dirnames, filenames in os.walk("."):
        dirnames[:] = sorted(d for d in dirnames if d not in skip_dirs)
        if ".DS_Store" in filenames:
            ds_store_paths.append(Path(dirpath) / ".DS_Store")
    for p in sorted(ds_store_paths):
        fails.append(("os-metadata", str(p), "remove Finder metadata file"))

    for p in sorted(Path(".").iterdir()):
        name = p.name
        if p.is_symlink():
            fails.append(("repo-structure", name, "unexpected top-level entry type"))
        elif p.is_dir():
            if name not in allowed_root_dirs:
                fails.append(("repo-structure", name, "unexpected top-level directory"))
        elif p.is_file():
            if name not in allowed_root_files:
                fails.append(("repo-structure", name, "unexpected top-level file"))
        else:
            fails.append(("repo-structure", name, "unexpected top-level entry type"))

    if WIKI_ROOT.exists():
        for p in sorted(WIKI_ROOT.iterdir()):
            name = p.name
            rel = str(p)
            if p.is_symlink():
                fails.append(("wiki-structure", rel, "unexpected wiki/ entry type"))
            elif p.is_dir():
                if name in WIKI_INTERNAL_DIRS:
                    if name == "_state":
                        for entry in sorted(p.iterdir()):
                            entry_rel = str(entry)
                            if entry.is_symlink() or not entry.is_file():
                                fails.append(("wiki-structure", entry_rel, "unexpected wiki/_state/ entry"))
                            elif entry.name not in allowed_wiki_state_files:
                                fails.append(("wiki-structure", entry_rel, "unexpected wiki/_state/ file"))
                    elif name == "_archive":
                        for entry in sorted(p.rglob("*")):
                            if entry.is_symlink():
                                fails.append(("wiki-structure", str(entry), "unexpected wiki/_archive/ symlink"))
                elif name not in wiki_allowed_dirs:
                    fails.append(("wiki-structure", rel, "unexpected wiki/ folder"))
                else:
                    # Entity pages are exactly one level deep. Report a direct
                    # bad entry once; descendants of an already-invalid direct
                    # directory add no useful information.
                    for entry in sorted(p.iterdir()):
                        entry_rel = str(entry)
                        if entry.is_symlink():
                            fails.append(("wiki-structure", entry_rel,
                                          "unexpected direct special entry in entity folder"))
                        elif entry.is_dir():
                            fails.append(("wiki-structure", entry_rel,
                                          "direct directory in entity folder; pages must be direct .md files"))
                        elif entry.is_file() and entry.name == ".gitkeep":
                            # Preserve tolerance for tracked .gitkeep placeholders in
                            # restored backups or user-initialized entity folders.
                            continue
                        elif entry.is_file() and entry.suffix != ".md":
                            fails.append(("wiki-structure", entry_rel,
                                          "direct non-.md file in entity folder"))
                        elif not entry.is_file():
                            fails.append(("wiki-structure", entry_rel,
                                          "unexpected direct special entry in entity folder"))
            elif p.is_file():
                if name not in allowed_wiki_files:
                    fails.append(("wiki-structure", rel, "unexpected wiki/ root file"))
            else:
                fails.append(("wiki-structure", rel, "unexpected wiki/ entry type"))

    raw_buckets_path = Path("_meta/raw-buckets.json")
    if restored_tree and not raw_buckets_path.exists() and Path("scripts/raw-buckets.json").exists():
        raw_buckets_path = Path("scripts/raw-buckets.json")
    raw_allowed_dirs, raw_registry_error = read_raw_buckets_registry(restored_tree=restored_tree)
    if raw_registry_error:
        fails.append(("raw-buckets", str(raw_buckets_path), raw_registry_error))

    raw_root = Path("raw")
    raw_present_dirs: set[str] = set()
    if raw_root.exists():
        for p in sorted(raw_root.iterdir()):
            name = p.name
            rel = str(p)
            if p.is_symlink():
                fails.append(("raw-structure", rel, "unexpected raw/ symlink"))
            elif p.is_dir():
                raw_present_dirs.add(name)
                if not KEBAB_RE.match(name):
                    fails.append(("raw-structure", rel, "raw/ folder is not kebab-case"))
                if raw_allowed_dirs is not None and name not in raw_allowed_dirs:
                    fails.append(("raw-structure", rel, f"raw/ folder missing from {raw_buckets_path}"))
            elif p.is_file():
                if name not in RAW_ALLOWED_FILES:
                    fails.append(("raw-structure", rel, "loose raw/ file; place source artifacts in a typed subfolder"))
            else:
                fails.append(("raw-structure", rel, "unexpected raw/ entry type"))
    if raw_allowed_dirs is not None:
        for name in sorted(raw_allowed_dirs - raw_present_dirs):
            fails.append((
                "raw-structure",
                f"raw/{name}",
                "registered raw/ bucket is missing from the tree",
            ))

    deliverables_root = Path("deliverables")
    if deliverables_root.exists():
        for p in sorted(deliverables_root.iterdir()):
            rel = str(p)
            if p.is_dir():
                if not KEBAB_RE.match(p.name):
                    fails.append(("deliverables-structure", rel, "deliverables/ subfolder is not kebab-case"))
            elif p.name == ".gitkeep":
                # The tracked placeholder (mirroring raw/.gitkeep) that ships
                # the folder with a fresh clone; not a loose deliverable.
                continue
            else:
                fails.append(("deliverables-structure", rel, "loose deliverable; move it into a clearly labeled subfolder"))

    # tmp/ is intentionally disposable scratch space. Lint does not govern
    # its contents; workflows may clean only the scratch paths their own run created.
    return fails


def check_no_tracked_raw() -> LintFailures:
    """raw/ source artifacts must not be committed; raw/.gitkeep and
    raw/README.md are tracked template exceptions. Fail Tier-1 on any other
    tracked raw/ path. No-ops when git is unavailable or this is not a work
    tree, so lint still runs outside a git context (e.g. eval fixtures copied
    to a temp dir)."""
    cwd = Path.cwd().resolve()
    has_git_metadata = any(
        (candidate / ".git").exists() for candidate in (cwd, *cwd.parents)
    )
    try:
        worktree = subprocess.run(
            ["git", "rev-parse", "--is-inside-work-tree"],
            capture_output=True, timeout=10,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        if has_git_metadata:
            return [("raw-tracked", "raw/",
                     f"git worktree check failed; invariant blocked: {exc}")]
        return []
    if worktree.returncode != 0 or worktree.stdout.strip() != b"true":
        if has_git_metadata:
            stderr = worktree.stderr.decode("utf-8", "replace").strip()
            detail = "git worktree check failed inside apparent worktree"
            if stderr:
                detail += f": {stderr}"
            return [("raw-tracked", "raw/", detail)]
        return []

    try:
        out = subprocess.run(
            ["git", "ls-files", "-z", "--", ":(icase)raw"],
            capture_output=True, timeout=10,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return [("raw-tracked", "raw/",
                 f"git ls-files failed inside worktree; invariant blocked: {exc}")]
    if out.returncode != 0:
        stderr = out.stderr.decode("utf-8", "replace").strip()
        detail = f"git ls-files failed inside worktree (exit {out.returncode})"
        if stderr:
            detail += f": {stderr}"
        return [("raw-tracked", "raw/", detail)]
    fails = []
    allowed = {"raw/.gitkeep", "raw/readme.md"}
    for path in out.stdout.decode("utf-8", "replace").split("\0"):
        if path and path.lower() not in allowed and not path.endswith("/.gitkeep"):
            fails.append(("raw-tracked", path,
                          "source artifact tracked in git; raw/ artifacts are "
                          "gitignored by default (only raw/.gitkeep, "
                          "raw/<bucket>/.gitkeep, and raw/README.md are tracked)"))
    return fails


# Stray agent tool-call artifacts that leak into a page when an ingest Write/Edit
# call's own closing/opening tags get pasted into the content. </content> and
# </invoke> are closing tags matched exactly; <parameter ... > is an opening tag
# matched by prefix (it carries attributes). Each is matched only as a standalone
# line (the whole stripped line is the artifact), so a legitimate prose mention
# of a tag inside a sentence does not fire. This has recurred (a prior cleanup is
# logged in wiki/log.md), so it gets a deterministic guard.
STRAY_TAG_EXACT = {"</content>", "</invoke>"}


def check_stray_tool_tags(
    parsed_pages: dict[Path, ParsedPage] | None = None,
    meta_texts: dict[str, str] | None = None,
) -> LintFailures:
    """Fail Tier-1 on stray agent tool-call tag lines committed into wiki/ pages."""
    fails = []
    if not WIKI_ROOT.exists():
        return fails
    pages = set(parsed_pages) if parsed_pages is not None else set(get_entity_pages(WIKI_ROOT))
    pages.update(
        WIKI_ROOT / f"{name}.md"
        for name in META_PAGES
        if (WIKI_ROOT / f"{name}.md").exists()
    )
    for p in sorted(pages):
        if p.is_symlink() or not p.is_file():
            continue
        if parsed_pages is not None and p in parsed_pages:
            text = parsed_pages[p].text
        elif meta_texts is not None and p.parent == WIKI_ROOT and p.stem in meta_texts:
            text = meta_texts[p.stem]
        else:
            try:
                text = p.read_text(encoding="utf-8")
            except (UnicodeDecodeError, OSError):
                continue
        rel = str(p.relative_to(WIKI_ROOT))
        for i, line in enumerate(authored_body_view(text).splitlines(), 1):
            stripped = line.strip()
            if stripped in STRAY_TAG_EXACT or stripped.startswith("<parameter"):
                fails.append(("stray-tag", rel,
                              f"line {i}: stray tool-call artifact '{stripped}'"))
    return fails


def parse_sourcing_queue_count_markers(
    meta_texts: dict[str, str] | None = None,
    *,
    folder_types: Mapping[str, str] | None = None,
) -> SourcingQueueMarkers:
    """Read explicit entity-count markers from wiki/sourcing-queue.md."""
    known_folders = FOLDER_TYPE if folder_types is None else folder_types
    path = WIKI_ROOT / "sourcing-queue.md"
    if meta_texts is not None and "sourcing-queue" in meta_texts:
        text = meta_texts["sourcing-queue"]
    else:
        if not path.exists():
            return [], []
        try:
            text = path.read_text(encoding="utf-8")
        except UnicodeDecodeError as e:
            return [], [("sourcing-queue-count-marker", str(path), f"not valid UTF-8: {e}")]

    markers = []
    fails = []
    seen_folders = set()
    strict_spans = set()
    for match in SOURCING_QUEUE_COUNT_MARKER_RE.finditer(text):
        strict_spans.add(match.span())

    for match in SOURCING_QUEUE_COUNT_MARKER_INTENT_RE.finditer(text):
        if match.span() in strict_spans:
            continue
        line = text.count("\n", 0, match.start()) + 1
        fails.append(("sourcing-queue-count-marker", str(path),
                      f"line {line}: malformed entity-count marker"))

    for match in SOURCING_QUEUE_COUNT_MARKER_RE.finditer(text):
        line = text.count("\n", 0, match.start()) + 1
        attrs_text = match.group("attrs")
        attr_matches = list(SOURCING_QUEUE_COUNT_ATTR_RE.finditer(attrs_text))
        pairs = [(item.group(1), item.group(2)) for item in attr_matches]
        valid = True

        cursor = 0
        for item in attr_matches:
            if attrs_text[cursor:item.start()].strip():
                valid = False
            cursor = item.end()
        if attrs_text[cursor:].strip():
            valid = False
        if not valid:
            fails.append(("sourcing-queue-count-marker", str(path),
                          f"line {line}: malformed attribute text"))

        values = {}
        for key, value in pairs:
            if key not in {"folder", "count"}:
                fails.append(("sourcing-queue-count-marker", str(path),
                              f"line {line}: unknown attribute '{key}'"))
                valid = False
            elif key in values:
                fails.append(("sourcing-queue-count-marker", str(path),
                              f"line {line}: duplicate attribute '{key}'"))
                valid = False
            else:
                values[key] = value

        folder = values.get("folder")
        count_text = values.get("count")

        if not folder:
            fails.append(("sourcing-queue-count-marker", str(path),
                          f"line {line}: missing folder"))
            valid = False
        elif folder not in known_folders:
            fails.append(("sourcing-queue-count-marker", str(path),
                          f"line {line}: unknown folder '{folder}'"))
            valid = False
        elif folder in seen_folders:
            fails.append(("sourcing-queue-count-marker", str(path),
                          f"line {line}: duplicate folder '{folder}'"))
            valid = False

        if count_text is None:
            fails.append(("sourcing-queue-count-marker", str(path),
                          f"line {line}: missing count"))
            valid = False
            count = None
        else:
            try:
                count = int(count_text)
            except ValueError:
                fails.append(("sourcing-queue-count-marker", str(path),
                              f"line {line}: count '{count_text}' is not an integer"))
                valid = False
                count = None
            else:
                if count < 0:
                    fails.append(("sourcing-queue-count-marker", str(path),
                                  f"line {line}: count must be non-negative"))
                    valid = False

        if valid:
            seen_folders.add(folder)
            markers.append((folder, count, line))
    return markers, fails


def check_sourcing_queue_count_markers(
    meta_texts: dict[str, str] | None = None,
    *,
    folder_types: Mapping[str, str] | None = None,
) -> LintFailures:
    """Fail Tier-1 on malformed sourcing-queue entity-count markers."""
    _markers, fails = parse_sourcing_queue_count_markers(
        meta_texts=meta_texts, folder_types=folder_types
    )
    return fails


def check_log_entry_headers(meta_texts: dict[str, str] | None = None) -> LintFailures:
    """Every "## " line in wiki/log.md must be a recognized entry header, and
    no "## " line may sit inside a fenced code block (backticks or tildes)."""
    fails = []
    path = WIKI_ROOT / "log.md"
    if meta_texts is not None and "log" in meta_texts:
        text = meta_texts["log"]
    else:
        if not path.exists():
            return fails
        try:
            text = path.read_text(encoding="utf-8")
        except UnicodeDecodeError as e:
            return [("log-entry-header", str(path), f"not valid UTF-8: {e}")]
    fence_close_re: re.Pattern[str] | None = None
    for i, line in enumerate(text.splitlines(), 1):
        if fence_close_re is not None:
            if fence_close_re.match(line):
                fence_close_re = None
                continue
            if line.startswith("## "):
                fails.append(("log-entry-header", str(path),
                              f"line {i}: fenced '## ' line; rotate_log.py cuts are "
                              f"fence-unaware, so reword the example: {line.strip()!r}"))
            continue
        fm = FENCE_OPEN_RE.match(line)
        if fm:
            run = fm.group(1)
            fence_close_re = re.compile(rf"^[ ]{{0,3}}{re.escape(run[0])}{{{len(run)},}}[ \t]*$")
            continue
        if not line.startswith("## "):
            continue
        if parse_log_entry_date(line) is None:
            fails.append(("log-entry-header", str(path),
                          f"line {i}: '## ' line is not a recognized log entry "
                          f"header (\"## [YYYY-MM-DD] ...\"): {line.strip()!r}"))
    return fails


def log_entries(text: str) -> list[LogEntry]:
    """Return recognized wiki/log.md entries with header metadata and body lines."""
    entries = []
    current = None
    raw_lines = text.splitlines()
    masked_lines = authored_body_view(text).splitlines()
    for line_no, (line, visible) in enumerate(zip(raw_lines, masked_lines), 1):
        entry_date = parse_log_entry_date(visible)
        if entry_date is not None:
            if current is not None:
                entries.append(current)
            current = {
                "line": line_no,
                "header": line,
                "date": entry_date,
                "type": parse_log_entry_type(visible),
                "body": [],
            }
        elif current is not None:
            current["body"].append((line_no, line))
    if current is not None:
        entries.append(current)
    return entries


def split_stale_sweep_fields(payload):
    """Split semicolon fields while allowing semicolons inside JSON strings."""
    out = []
    cur = []
    in_string = False
    escape = False
    depth = 0
    for ch in payload:
        if in_string:
            cur.append(ch)
            if escape:
                escape = False
            elif ch == "\\":
                escape = True
            elif ch == '"':
                in_string = False
            continue
        if ch == '"':
            in_string = True
        elif ch in "[{":
            depth += 1
        elif ch in "]}":
            depth -= 1
            if depth < 0:
                return [], "unbalanced JSON brackets"
        elif ch == ";" and depth == 0:
            out.append("".join(cur).strip())
            cur = []
            continue
        cur.append(ch)
    if in_string:
        return [], "unterminated quoted string"
    if depth != 0:
        return [], "unbalanced JSON brackets"
    out.append("".join(cur).strip())
    return [x for x in out if x], None


def json_string_array(value, field):
    try:
        parsed = json.loads(value)
    except json.JSONDecodeError as e:
        return None, f"{field} must be a JSON array of strings: {e.msg}"
    if not isinstance(parsed, list) or not all(isinstance(x, str) for x in parsed):
        return None, f"{field} must be a JSON array of strings"
    return parsed, None


def validate_stale_sweep_command(command):
    try:
        parts = shlex.split(command)
    except ValueError as e:
        return f"commands entries must be shell-parseable: {e}"
    if not parts or parts[0] != "rg":
        return "commands entries must be rg evidence shaped like: rg -n -i -- '<phrase>' wiki"
    try:
        sep = parts.index("--")
    except ValueError:
        return "commands entries must include -- before the phrase"
    flags = parts[1:sep]
    if flags != ["-n", "-i"]:
        return "commands entries must use exactly -n -i before --"
    tail = parts[sep + 1:]
    if len(tail) != 2:
        return "commands entries must name exactly one phrase and the wiki root after --"
    phrase, root = tail
    if not phrase.strip():
        return "commands entries must include a non-empty phrase"
    if root.rstrip("/") != "wiki":
        return "commands entries must search the wiki root (wiki or wiki/)"
    return None


def validate_stale_sweep_proof(line: str) -> str | None:
    prefix = "Stale-text sweep:"
    if not line.startswith(prefix):
        return "line must start with 'Stale-text sweep:'"
    payload = line[len(prefix):].strip()
    if not payload:
        return "missing status field"
    segments, err = split_stale_sweep_fields(payload)
    if err:
        return err
    fields = {}
    for segment in segments:
        if "=" not in segment:
            return f"field segment missing '=': {segment!r}"
        key, value = segment.split("=", 1)
        key = key.strip()
        value = value.strip()
        if not key:
            return f"field segment has empty key: {segment!r}"
        if key in fields:
            return f"duplicate field '{key}'"
        fields[key] = value

    status = fields.get("status")
    if status not in {"completed", "not_applicable"}:
        return "status must be completed or not_applicable"

    if status == "completed":
        required = {
            "status", "commands", "hit_count", "pages_fixed",
            "historical_no_change_hits",
        }
        extra = set(fields) - required
        missing = required - set(fields)
        if missing:
            return "completed proof missing field(s): " + ", ".join(sorted(missing))
        if extra:
            return "completed proof has unexpected field(s): " + ", ".join(sorted(extra))
        commands, err = json_string_array(fields["commands"], "commands")
        if err:
            return err
        if not commands:
            return "commands must include at least one command string"
        for command in commands:
            err = validate_stale_sweep_command(command)
            if err:
                return err
        for field in ("pages_fixed", "historical_no_change_hits"):
            _parsed, err = json_string_array(fields[field], field)
            if err:
                return err
        if not re.fullmatch(r"\d+", fields["hit_count"]):
            return "hit_count must be a non-negative integer"
        return None

    required = {"status", "reason"}
    extra = set(fields) - required
    missing = required - set(fields)
    if missing:
        return "not_applicable proof missing field(s): " + ", ".join(sorted(missing))
    if extra:
        return "not_applicable proof has unexpected field(s): " + ", ".join(sorted(extra))
    try:
        reason = json.loads(fields["reason"])
    except json.JSONDecodeError as e:
        return f"reason must be a JSON string: {e.msg}"
    if not isinstance(reason, str) or not reason.strip():
        return "reason must be a non-empty JSON string"
    return None


def check_stale_sweep_proof_entries(
    meta_texts: dict[str, str] | None = None,
) -> LintFailures:
    """New ingest log entries must carry parseable stale-text sweep evidence."""
    fails = []
    path = WIKI_ROOT / "log.md"
    if meta_texts is not None and "log" in meta_texts:
        text = meta_texts["log"]
    else:
        if not path.exists():
            return fails
        try:
            text = path.read_text(encoding="utf-8")
        except UnicodeDecodeError as e:
            return [("stale-sweep-proof", str(path), f"not valid UTF-8: {e}")]
    for entry in log_entries(text):
        if entry["type"] != "ingest":
            continue
        try:
            entry_date = date.fromisoformat(entry["date"])
        except ValueError:
            fails.append(("stale-sweep-proof", str(path),
                          f"line {entry['line']}: ingest entry date "
                          f"{entry['date']} is not a real calendar date"))
            continue
        if entry_date < STALE_SWEEP_PROOF_REQUIRED_FROM:
            continue
        proof_lines = [
            (line_no, line) for line_no, line in entry["body"]
            if line.startswith("Stale-text sweep:")
        ]
        if not proof_lines:
            fails.append(("stale-sweep-proof", str(path),
                          f"line {entry['line']}: ingest entry dated {entry['date']} "
                          "is missing structured Stale-text sweep proof"))
            continue
        if len(proof_lines) > 1:
            fails.append(("stale-sweep-proof", str(path),
                          f"line {entry['line']}: ingest entry has multiple "
                          "Stale-text sweep proof lines"))
        for line_no, line in proof_lines:
            err = validate_stale_sweep_proof(line)
            if err:
                fails.append(("stale-sweep-proof", str(path),
                              f"line {line_no}: {err}"))
    return fails


def read_adjudications(*, restored_tree: bool = False) -> tuple[AdjudicationDocument, str | None]:
    """Parse and shape-validate the adjudication file.

    Returns (raw_dict, error). raw is {} when the file is absent or invalid;
    error is a human-readable string only when the file exists but is bad,
    so Tier-1 can fail loudly instead of suppression silently turning off.
    """
    target_path = ADJUDICATIONS_PATH
    if restored_tree and not target_path.exists() and Path("scripts/lint-adjudications.json").exists():
        target_path = Path("scripts/lint-adjudications.json")
    if not target_path.exists():
        return {}, None
    try:
        raw = json.loads(
            target_path.read_text(encoding="utf-8"),
            object_pairs_hook=reject_duplicate_json_keys,
        )
    except (ValueError, UnicodeDecodeError) as e:
        return {}, f"unreadable JSON: {e}"
    if not isinstance(raw, dict):
        return {}, "top level must be a JSON object"
    # A suppression filed under a misspelled or retired category key would
    # silently detach; unknown keys fail loudly instead (_meta/references.md rule).
    # Underscore-prefixed keys are documentation metadata (e.g. _description),
    # never suppression lists.
    known_keys = {
        "accepted_orphans", "hub_pages", "skipped_crossref_pairs",
        "reviewed_confidence_low", "reviewed_near_duplicates",
        "reviewed_quotes", "reviewed_recompile_candidates",
        "reviewed_glossary_volatile", "reviewed_unconsumed_sources",
    }
    retired_restored_page_keys = (
        "reviewed_home_record_isolation",
        "reviewed_authority_missing",
    )
    retired_restored_pair_keys = (
        "reviewed_status_drift",
    )
    if restored_tree:
        known_keys |= set(retired_restored_page_keys) | set(retired_restored_pair_keys)
    unknown = sorted(k for k in set(raw) - known_keys if not k.startswith("_"))
    if unknown:
        return {}, ("unknown top-level category key(s): " + ", ".join(unknown)
                    + "; suppression entries under an unrecognized key would "
                      "silently detach")
    for key in sorted(known_keys):
        if key not in raw:
            continue
        if not isinstance(raw[key], list):
            return {}, f"'{key}' must be a JSON list of entries"
        for entry in raw[key]:
            if not isinstance(entry, dict):
                return {}, f"every '{key}' entry must be a JSON object"
            if not isinstance(entry.get("reason"), str) or not entry["reason"].strip():
                return {}, f"every '{key}' entry needs a non-empty string 'reason' field"
            date_value = entry.get("date")
            if not isinstance(date_value, str) or not DATE_RE.match(date_value):
                return {}, f"every '{key}' entry needs a YYYY-MM-DD 'date' field"
            try:
                date.fromisoformat(date_value)
            except ValueError:
                return {}, (
                    f"every '{key}' entry needs a real calendar 'date' "
                    f"(got {date_value!r})"
                )
    page_keys = (
        "accepted_orphans", "hub_pages", "reviewed_confidence_low",
        "reviewed_unconsumed_sources",
        *(retired_restored_page_keys if restored_tree else ()),
    )
    for key in page_keys:
        for e in raw.get(key, []):
            if not isinstance(e, dict) or not isinstance(e.get("page"), str):
                return {}, f"every '{key}' entry needs a string 'page' field"
    pair_keys = (
        "skipped_crossref_pairs", "reviewed_near_duplicates",
        "reviewed_recompile_candidates",
        *(retired_restored_pair_keys if restored_tree else ()),
    )
    for key in pair_keys:
        for e in raw.get(key, []):
            pair = e.get("pair") if isinstance(e, dict) else None
            if not (isinstance(pair, list) and len(pair) == 2
                    and all(isinstance(x, str) for x in pair)):
                return {}, f"every '{key}' entry needs a two-item string 'pair' field"
    for entry in raw.get("reviewed_recompile_candidates", []):
        for value in entry["pair"]:
            try:
                validate_repo_path_syntax(value, allowed_root_files=(value,))
                if value.startswith("wiki/") or not value.endswith(".md"):
                    raise RepoPathError("expected a wiki-relative .md path")
            except RepoPathError as exc:
                return {}, f"invalid recompile review path {value!r}: {exc}"
        digest_keys = ("compiled_sha256", "source_sha256")
        if any(key in entry for key in digest_keys):
            if not all(isinstance(entry.get(key), str)
                       and re.fullmatch(r"[0-9a-f]{64}", entry[key])
                       for key in digest_keys):
                return {}, "recompile review needs both compiled_sha256 and source_sha256 as lowercase SHA-256 digests"
    for e in raw.get("reviewed_quotes", []):
        if not (isinstance(e, dict) and isinstance(e.get("page"), str)
                and isinstance(e.get("quote"), str)):
            return {}, "every 'reviewed_quotes' entry needs string 'page' and 'quote' fields"
    for e in raw.get("reviewed_glossary_volatile", []):
        if not (isinstance(e, dict) and isinstance(e.get("term"), str)
                and isinstance(e.get("phrase"), str)):
            return {}, ("every 'reviewed_glossary_volatile' entry needs "
                        "string 'term' and 'phrase' fields")
    return raw, None




__all__ = [
    "check_domain_configuration",
    "check_folder_structure",
    "check_log_entry_headers",
    "check_meta_utf8",
    "check_no_tracked_raw",
    "check_sourcing_queue_count_markers",
    "check_stale_sweep_proof_entries",
    "check_stray_tool_tags",
    "log_entries",
    "parse_sourcing_queue_count_markers",
    "read_adjudications",
    "read_raw_buckets_registry",
    "resolve_active_entity_catalog",
    "validate_stale_sweep_proof",
]
