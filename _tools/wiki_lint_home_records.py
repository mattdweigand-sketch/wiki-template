#!/usr/bin/env python3
"""Record-isolation registry and isolation signal for wiki lint."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from _strict_json import reject_duplicate_json_keys
from _wiki_parse import split_quoted_csv
from wiki_lint_contract import KEBAB_RE, WIKI_ROOT
from wiki_lint_frontmatter import fm_scalar

if TYPE_CHECKING:
    from wiki_lint_signals import Tier2Context, Tier2PageFacts, Tier2SignalResult


HOME_RECORDS_PATH = Path("wiki/_state/home-records.json")
URI_SCHEME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9+.-]*:")


@dataclass(frozen=True)
class HomeRecordIsolationPolicy:
    description: str
    records_slug: str
    record_tag: str
    record_raw_prefix: str
    service_raw_prefixes: tuple[str, ...]
    service_marker_tags: tuple[str, ...]
    consumer_slugs: tuple[str, ...]


def _valid_raw_prefix(value: str) -> bool:
    if (
        not value.startswith("raw/")
        or not value.endswith("/")
        or value.endswith("//")
        or "\\" in value
        or URI_SCHEME_RE.match(value)
    ):
        return False
    components = value[:-1].split("/")
    return bool(components) and all(
        component not in {"", ".", ".."} for component in components
    )


def load_home_record_isolation_policy(
    policy_path: Path = HOME_RECORDS_PATH,
) -> tuple[HomeRecordIsolationPolicy | None, str | None]:
    """Load record-isolation integration policy without silent fallback."""
    if not policy_path.exists():
        return None, "missing home-record registry"
    try:
        raw = json.loads(
            policy_path.read_text(encoding="utf-8"),
            object_pairs_hook=reject_duplicate_json_keys,
        )
    except (OSError, ValueError, UnicodeDecodeError) as exc:
        return None, f"unreadable JSON: {exc}"
    if not isinstance(raw, dict):
        return None, "top level must be a JSON object"
    if "enabled" in raw:
        if not isinstance(raw["enabled"], bool):
            return None, "'enabled' must be a boolean"
        if not raw["enabled"]:
            return None, None

    scalar_keys = ("description", "records_slug", "record_tag", "record_raw_prefix")
    for key in scalar_keys:
        if not isinstance(raw.get(key), str) or not fm_scalar(raw[key]):
            return None, f"'{key}' must be a nonempty string"
    list_keys = ("service_raw_prefixes", "service_marker_tags", "consumer_slugs")
    for key in list_keys:
        value = raw.get(key)
        if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
            return None, f"'{key}' must be a list of strings"
        if not value:
            return None, f"'{key}' must be a nonempty list"
        if any(not fm_scalar(item) for item in value):
            return None, f"'{key}' entries must be nonempty strings"
        normalized = [item.strip() for item in value]
        if len(set(normalized)) != len(normalized):
            return None, f"'{key}' entries must be unique"

    records_slug = str(raw["records_slug"])
    record_tag = str(raw["record_tag"])
    consumer_slugs = tuple(str(value) for value in raw["consumer_slugs"])
    service_marker_tags = tuple(str(value) for value in raw["service_marker_tags"])
    service_raw_prefixes = tuple(str(value) for value in raw["service_raw_prefixes"])
    record_raw_prefix = str(raw["record_raw_prefix"])
    if not KEBAB_RE.fullmatch(records_slug):
        return None, "'records_slug' must be kebab-case"
    if not KEBAB_RE.fullmatch(record_tag):
        return None, "'record_tag' must be kebab-case"
    for slug in consumer_slugs:
        if not KEBAB_RE.fullmatch(slug):
            return None, f"consumer slug {slug!r} must be kebab-case"
    for tag in service_marker_tags:
        if not KEBAB_RE.fullmatch(tag):
            return None, f"service marker tag {tag!r} must be kebab-case"
    for key, prefixes in (
        ("record_raw_prefix", (record_raw_prefix,)),
        ("service_raw_prefixes", service_raw_prefixes),
    ):
        for prefix in prefixes:
            if not _valid_raw_prefix(prefix):
                return None, (
                    f"'{key}' must be a canonical repo-relative raw "
                    "directory prefix with exactly one trailing '/'"
                )
    return HomeRecordIsolationPolicy(
        description=str(raw["description"]),
        records_slug=records_slug,
        record_tag=record_tag,
        record_raw_prefix=record_raw_prefix,
        service_raw_prefixes=service_raw_prefixes,
        service_marker_tags=service_marker_tags,
        consumer_slugs=consumer_slugs,
    ), None


def is_home_record_source(
    path: Path,
    data: "Tier2PageFacts",
    policy: HomeRecordIsolationPolicy,
) -> bool:
    """Return whether deterministic provenance marks an enrolled record source."""
    if path.parent.name != "sources":
        return False
    refs = data["source_items"]
    if policy.record_raw_prefix and any(
        ref.startswith(policy.record_raw_prefix) for ref in refs
    ):
        return True
    tags = set(split_quoted_csv(data["fm"].get("tags", "")))
    if policy.record_tag not in tags:
        return False
    if tags & set(policy.service_marker_tags):
        return any(ref.startswith(policy.service_raw_prefixes) for ref in refs)
    return False


def signal_home_record_isolation(ctx: "Tier2Context") -> "Tier2SignalResult":
    """Find enrolled record sources not consumed by the operations graph."""
    policy, error = (
        ctx.home_policy
        if ctx.home_policy is not None
        else load_home_record_isolation_policy()
    )
    if error or policy is None:
        return [], 0
    by_stem = {path.stem: path for path in ctx.pages}
    records = by_stem.get(policy.records_slug)
    consumer_pages = [
        path
        for path in ctx.pages
        if path.parent.name != "sources" and path.stem in set(policy.consumer_slugs)
    ]
    out: list[str] = []
    suppressed = 0
    for path in sorted(ctx.pages):
        if not is_home_record_source(path, ctx.data[path], policy):
            continue
        rel = str(path.relative_to(WIKI_ROOT))
        missing: list[str] = []
        if policy.records_slug not in ctx.outbound[path]:
            missing.append(f"source page does not link [[{policy.records_slug}]]")
        if records is None or path.stem not in ctx.outbound.get(records, set()):
            missing.append(f"not registered from [[{policy.records_slug}]]")
        consumers = [
            consumer.stem
            for consumer in consumer_pages
            if path.stem in ctx.outbound.get(consumer, set())
        ]
        if not consumers:
            missing.append("no authored non-source operations consumer")
        if not missing:
            continue
        if rel in ctx.adj["home_records"]:
            ctx.adj_used["home_records"].add(rel)
            suppressed += 1
            continue
        out.append(f"{rel}: " + "; ".join(missing))
    return out, suppressed


__all__ = [
    "HOME_RECORDS_PATH",
    "HomeRecordIsolationPolicy",
    "is_home_record_source",
    "load_home_record_isolation_policy",
    "signal_home_record_isolation",
]
