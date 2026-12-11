#!/usr/bin/env python3
"""Current-state owner policy and Tier-2 signal family."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import TYPE_CHECKING

from _durable_files import DurableFileError, require_safe_parent
from _repo_paths import MAY_CREATE_FILE, RepoPathError, resolve_repo_path, validate_repo_path_syntax
from _strict_json import reject_duplicate_json_keys
from _wiki_parse import (
    FrontmatterError,
    LINK_RE,
    ParsedPage,
    authored_body_view,
    evidentiary_view,
    section_body,
    status_review_view,
)
from wiki_lint_contract import STATUS_DRIFT_RELATED_LABELS, STATUS_RE, WIKI_ROOT
from wiki_lint_frontmatter import fm_scalar, nonblocking_frontmatter

if TYPE_CHECKING:
    from wiki_lint_signals import Tier2Context, Tier2SignalResult


CURRENT_STATE_OWNERS_PATH = Path("wiki/_state/current-state-owners.json")
MARKDOWN_MD_LINK_RE = re.compile(r"\]\(([^)]+?\.md(?:[?#][^)]*)?)\)")


@dataclass(frozen=True)
class CurrentStateOwnerRegistry:
    owners: frozenset[str]
    error: str | None = None


def load_current_state_owner_registry(
    registry_path: Path = CURRENT_STATE_OWNERS_PATH,
) -> CurrentStateOwnerRegistry:
    """Load the owner registry, retaining errors so callers fail loudly."""
    cwd = Path.cwd().resolve()
    full_registry = registry_path if registry_path.is_absolute() else cwd / registry_path
    try:
        if full_registry == cwd or cwd in full_registry.parents:
            require_safe_parent(full_registry, root=cwd)
        if full_registry.is_symlink():
            raise DurableFileError(f"symlinked owner registry is unsafe: {registry_path}")
    except DurableFileError as exc:
        return CurrentStateOwnerRegistry(frozenset(), str(exc))
    if not registry_path.exists():
        return CurrentStateOwnerRegistry(frozenset(), "missing current-state owner registry")
    try:
        raw = json.loads(
            registry_path.read_text(encoding="utf-8"),
            object_pairs_hook=reject_duplicate_json_keys,
        )
    except (OSError, ValueError, UnicodeDecodeError) as exc:
        return CurrentStateOwnerRegistry(frozenset(), f"unreadable JSON: {exc}")
    if not isinstance(raw, list) or not all(isinstance(value, str) for value in raw):
        return CurrentStateOwnerRegistry(
            frozenset(), "top level must be a JSON list of wiki-relative paths"
        )
    for owner in raw:
        try:
            # Validate the wiki-relative input before prefixing or Path normalization.
            validate_repo_path_syntax(owner, allowed_root_files=(owner,))
            if owner.startswith("wiki/") or not owner.endswith(".md"):
                raise RepoPathError("owner must be a wiki-relative .md path without wiki/ prefix")
            resolve_repo_path(
                f"wiki/{owner}", repo_root=Path.cwd(), allowed_prefixes=("wiki",),
                mode=MAY_CREATE_FILE,
            )
        except RepoPathError as exc:
            return CurrentStateOwnerRegistry(frozenset(), f"invalid owner path {owner!r}: {exc}")
    return CurrentStateOwnerRegistry(frozenset(raw))


def _status_dates_from_view(view: str) -> date | None:
    values: list[date] = []
    for value in STATUS_RE.findall(view):
        try:
            values.append(date.fromisoformat(value))
        except ValueError:
            continue
    return max(values) if values else None


def latest_status_date(text: str) -> date | None:
    """Return the newest authored Status-note date, excluding code examples."""
    try:
        view = status_review_view(text)
    except FrontmatterError:
        return None
    return _status_dates_from_view(view)


def latest_status_date_parsed(parsed: ParsedPage) -> date | None:
    if parsed.fm_error:
        try:
            return _status_dates_from_view(status_review_view(parsed.text))
        except FrontmatterError:
            return None
    return _status_dates_from_view(parsed.authored_link_view)


def frontmatter_updated_date(frontmatter: dict[str, str] | None) -> date | None:
    if not frontmatter or not frontmatter.get("updated"):
        return None
    try:
        return date.fromisoformat(frontmatter["updated"])
    except ValueError:
        return None


def normalize_markdown_target(href: str) -> str | None:
    href = href.strip()
    if "://" in href or href.startswith("mailto:"):
        return None
    href = href.split("#", 1)[0].split("?", 1)[0]
    if href.startswith("./"):
        href = href[2:]
    if href.startswith("wiki/"):
        href = href[len("wiki/"):]
    return str(Path(href))


def resolve_markdown_target(
    href: str,
    relpaths: dict[str, Path],
    stem_to_relpaths: dict[str, list[str]],
) -> str | None:
    normalized = normalize_markdown_target(href)
    if not normalized:
        return None
    if normalized in relpaths:
        return normalized
    matches = stem_to_relpaths.get(Path(normalized).stem, [])
    return matches[0] if len(matches) == 1 else None


def _resolved_status_references_views(
    body: str,
    related_raw: str | None,
    frontmatter: dict[str, str] | None,
    rel_to_path: dict[str, Path],
    stem_to_relpaths: dict[str, list[str]],
) -> set[str]:
    refs: set[str] = set()
    for slug in LINK_RE.findall(body):
        matches = stem_to_relpaths.get(slug, [])
        if len(matches) == 1:
            refs.add(matches[0])
    for href in MARKDOWN_MD_LINK_RE.findall(body):
        target = resolve_markdown_target(href, rel_to_path, stem_to_relpaths)
        if target:
            refs.add(target)

    if related_raw is not None:
        related = authored_body_view(related_raw)
        for line in related.splitlines():
            match = re.match(r"^-\s+([A-Za-z][A-Za-z ]*?):\s+(.*)$", line)
            if not match or match.group(1) not in STATUS_DRIFT_RELATED_LABELS:
                continue
            relation = match.group(2)
            for slug in LINK_RE.findall(relation):
                matches = stem_to_relpaths.get(slug, [])
                if len(matches) == 1:
                    refs.add(matches[0])
            for href in MARKDOWN_MD_LINK_RE.findall(relation):
                target = resolve_markdown_target(href, rel_to_path, stem_to_relpaths)
                if target:
                    refs.add(target)

    if frontmatter and fm_scalar(frontmatter.get("authority_kind")) == "owner-page":
        authority_ref = fm_scalar(frontmatter.get("authority_ref"))
        if isinstance(authority_ref, str):
            target = resolve_markdown_target(
                authority_ref, rel_to_path, stem_to_relpaths
            )
            if target:
                refs.add(target)
    return refs


def resolved_status_references(
    text: str,
    frontmatter: dict[str, str] | None,
    rel_to_path: dict[str, Path],
    stem_to_relpaths: dict[str, list[str]],
) -> set[str]:
    """Resolve authored owner dependencies strong enough for drift review."""
    try:
        body = evidentiary_view(text)
    except FrontmatterError:
        body = ""
    try:
        related = section_body(text, "Related pages")
    except FrontmatterError:
        related = None
    return _resolved_status_references_views(
        body, related, frontmatter, rel_to_path, stem_to_relpaths
    )


def status_drift(
    adjudicated_drift: set[object],
    used: set[object] | None = None,
    *,
    registry: CurrentStateOwnerRegistry | None = None,
    parsed_pages: dict[Path, ParsedPage] | None = None,
    meta_texts: dict[str, str] | None = None,
) -> tuple[list[str], int]:
    """Find pages older than newer Status notes on referenced owner pages."""
    registry = registry if registry is not None else load_current_state_owner_registry()
    if registry.error:
        return [], 0
    pages = sorted(
        path
        for path in WIKI_ROOT.rglob("*.md")
        if not path.is_symlink()
        and path.is_file()
        and not any(part.startswith("_") for part in path.relative_to(WIKI_ROOT).parts[:-1])
    )
    rel_to_path = {str(path.relative_to(WIKI_ROOT)): path for path in pages}
    stem_to_relpaths: dict[str, list[str]] = {}
    for rel in rel_to_path:
        stem_to_relpaths.setdefault(Path(rel).stem, []).append(rel)

    status_dates: dict[str, date | None] = {}
    freshness: dict[str, date] = {}
    references: dict[str, set[str]] = {}
    for rel, path in rel_to_path.items():
        parsed: ParsedPage | None = None
        if parsed_pages is not None and path in parsed_pages:
            parsed = parsed_pages[path]
        elif meta_texts is not None and path.parent == WIKI_ROOT and path.stem in meta_texts:
            parsed = ParsedPage(path, meta_texts[path.stem])
        else:
            try:
                text = path.read_text(encoding="utf-8")
            except UnicodeDecodeError:
                continue
            parsed = ParsedPage(path, text)

        frontmatter = parsed.fm
        status_date = latest_status_date_parsed(parsed)
        status_dates[rel] = status_date
        dates = [
            value
            for value in (frontmatter_updated_date(frontmatter), status_date)
            if value is not None
        ]
        if dates:
            freshness[rel] = max(dates)
        if parsed.fm_error:
            references[rel] = resolved_status_references(
                parsed.text, frontmatter, rel_to_path, stem_to_relpaths
            )
        else:
            references[rel] = _resolved_status_references_views(
                parsed.evidentiary_view,
                parsed.section_body("Related pages"),
                frontmatter,
                rel_to_path,
                stem_to_relpaths,
            )

    owner_status_dates = {
        rel: status_dates[rel]
        for rel in registry.owners
        if rel in status_dates and status_dates[rel] is not None
    }
    out: list[str] = []
    suppressed = 0
    for stale_rel in sorted(rel_to_path):
        if Path(stale_rel).parent.name == "sources":
            continue
        stale_freshness = freshness.get(stale_rel)
        if stale_freshness is None:
            continue
        for owner_rel in sorted(references.get(stale_rel, set()) & set(owner_status_dates)):
            if stale_rel == owner_rel:
                continue
            owner_status = owner_status_dates[owner_rel]
            assert owner_status is not None
            if stale_freshness >= owner_status:
                continue
            pair = (stale_rel, owner_rel)
            if pair in adjudicated_drift:
                if used is not None:
                    used.add(pair)
                suppressed += 1
                continue
            out.append(
                f"{stale_rel} -> {owner_rel} "
                f"(status {owner_status.isoformat()} newer than "
                f"{Path(stale_rel).name} freshness {stale_freshness.isoformat()})"
            )
    return sorted(out), suppressed


def owner_status_missing(
    *,
    registry: CurrentStateOwnerRegistry | None = None,
    parsed_pages: dict[Path, ParsedPage] | None = None,
    meta_texts: dict[str, str] | None = None,
) -> list[str]:
    """Return registered owners with no parseable authored Status note."""
    registry = registry if registry is not None else load_current_state_owner_registry()
    if registry.error:
        return []
    out: list[str] = []
    for owner in sorted(registry.owners):
        path = WIKI_ROOT / owner
        if path.is_symlink() or not path.is_file():
            continue
        if parsed_pages is not None and path in parsed_pages:
            status_date = latest_status_date_parsed(parsed_pages[path])
        elif meta_texts is not None and path.parent == WIKI_ROOT and path.stem in meta_texts:
            status_date = latest_status_date(meta_texts[path.stem])
        else:
            try:
                text = path.read_text(encoding="utf-8")
            except UnicodeDecodeError:
                continue
            status_date = latest_status_date(text)
        if status_date is None:
            out.append(owner)
    return out


def owner_self_drift(
    *,
    registry: CurrentStateOwnerRegistry | None = None,
    parsed_pages: dict[Path, ParsedPage] | None = None,
    meta_texts: dict[str, str] | None = None,
) -> list[str]:
    """Return owners whose latest Status note post-dates `updated:`."""
    registry = registry if registry is not None else load_current_state_owner_registry()
    if registry.error:
        return []
    out: list[str] = []
    for owner in sorted(registry.owners):
        path = WIKI_ROOT / owner
        if path.is_symlink() or not path.is_file():
            continue
        if parsed_pages is not None and path in parsed_pages:
            parsed = parsed_pages[path]
            status_date = latest_status_date_parsed(parsed)
            frontmatter = parsed.fm
        elif meta_texts is not None and path.parent == WIKI_ROOT and path.stem in meta_texts:
            text = meta_texts[path.stem]
            status_date = latest_status_date(text)
            frontmatter, _ = nonblocking_frontmatter(text)
        else:
            try:
                text = path.read_text(encoding="utf-8")
            except UnicodeDecodeError:
                continue
            status_date = latest_status_date(text)
            frontmatter, _ = nonblocking_frontmatter(text)
        if status_date is None:
            continue
        updated = frontmatter_updated_date(frontmatter)
        if updated is not None and status_date > updated:
            out.append(
                f"{owner} (status {status_date.isoformat()} "
                f"newer than updated {updated.isoformat()})"
            )
    return out


def signal_status_drift(ctx: "Tier2Context") -> "Tier2SignalResult":
    return status_drift(
        ctx.adj["drift"],
        ctx.adj_used["drift"],
        registry=ctx.owner_registry,
        parsed_pages=ctx.parsed_pages,
        meta_texts=ctx.meta_texts,
    )


def signal_authority_missing(ctx: "Tier2Context") -> "Tier2SignalResult":
    """Find high-precision pages lacking authority metadata."""
    registry = (
        ctx.owner_registry
        if ctx.owner_registry is not None
        else load_current_state_owner_registry()
    )
    if registry.error:
        return [], 0
    candidates: list[tuple[int, str, str]] = []
    suppressed = 0
    for path in sorted(ctx.pages):
        rel = str(path.relative_to(WIKI_ROOT))
        if path.parent.name == "sources":
            continue
        frontmatter = ctx.data[path]["fm"]
        if "authority_kind" in frontmatter:
            continue
        priority: int | None = None
        reason: str | None = None
        if rel in registry.owners:
            priority = 0
            reason = "registered current-state owner"
        elif ctx.data[path].get("status_date") is not None:
            priority = 1
            reason = "has dated Status note"
        elif frontmatter.get("review_by"):
            priority = 2
            reason = "has review_by"
        if reason is None or priority is None:
            continue
        if rel in ctx.adj["authority_missing"]:
            ctx.adj_used["authority_missing"].add(rel)
            suppressed += 1
            continue
        candidates.append((priority, rel, reason))
    return [f"{rel}: {reason}" for _priority, rel, reason in sorted(candidates)], suppressed


def signal_authority_owner_mismatch(ctx: "Tier2Context") -> "Tier2SignalResult":
    """Find owner-page refs absent from the current-state owner registry."""
    registry = (
        ctx.owner_registry
        if ctx.owner_registry is not None
        else load_current_state_owner_registry()
    )
    if registry.error:
        return [], 0
    out: list[str] = []
    for path in sorted(ctx.pages):
        frontmatter = ctx.data[path]["fm"]
        if fm_scalar(frontmatter.get("authority_kind")) != "owner-page":
            continue
        ref = fm_scalar(frontmatter.get("authority_ref"))
        if not (ref.startswith("wiki/") and ref.endswith(".md")):
            continue
        owner_rel = ref[len("wiki/"):]
        page_rel = str(path.relative_to(WIKI_ROOT))
        if owner_rel == page_rel:
            continue
        if owner_rel not in registry.owners:
            out.append(
                f"{page_rel}: authority_ref {ref} is not registered in "
                f"{CURRENT_STATE_OWNERS_PATH}"
            )
    return out, 0


def signal_owner_status_missing(ctx: "Tier2Context") -> "Tier2SignalResult":
    return (
        owner_status_missing(
            registry=ctx.owner_registry,
            parsed_pages=ctx.parsed_pages,
            meta_texts=ctx.meta_texts,
        ),
        0,
    )


def signal_owner_self_drift(ctx: "Tier2Context") -> "Tier2SignalResult":
    return (
        owner_self_drift(
            registry=ctx.owner_registry,
            parsed_pages=ctx.parsed_pages,
            meta_texts=ctx.meta_texts,
        ),
        0,
    )


def signal_owner_registry_empty(ctx: "Tier2Context") -> "Tier2SignalResult":
    registry = (
        ctx.owner_registry
        if ctx.owner_registry is not None
        else load_current_state_owner_registry()
    )
    if registry.error or registry.owners or not ctx.pages:
        return [], 0
    return ([
        "wiki/_state/current-state-owners.json is empty; current-state drift "
        "detection is inert for the whole corpus (populate it or confirm intentional)"
    ], 0)


__all__ = [
    "CURRENT_STATE_OWNERS_PATH",
    "CurrentStateOwnerRegistry",
    "frontmatter_updated_date",
    "latest_status_date",
    "latest_status_date_parsed",
    "load_current_state_owner_registry",
    "owner_self_drift",
    "owner_status_missing",
    "resolved_status_references",
    "signal_authority_missing",
    "signal_authority_owner_mismatch",
    "signal_owner_registry_empty",
    "signal_owner_self_drift",
    "signal_owner_status_missing",
    "signal_status_drift",
    "status_drift",
]
