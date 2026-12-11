#!/usr/bin/env python3
"""Behavioral regression suite for the governed entity catalog and domain layout."""

from __future__ import annotations

import sys as _sys
from pathlib import Path as _Path
if str(_Path(__file__).resolve().parents[1]) not in _sys.path:
    _sys.path.insert(0, str(_Path(__file__).resolve().parents[1]))

import json
import tempfile
from pathlib import Path

from eval_lib import Results
from wiki_entity_catalog import (
    CatalogError,
    load_entity_catalog,
    validate_configured_layout,
)


EXPECTED_FOLDER_TYPES = {
    "analyses": "analysis",
    "competitors": "competitor",
    "concepts": "concept",
    "customers": "customer",
    "decisions": "decision",
    "features": "feature",
    "goals": "goal",
    "health": "health",
    "initiatives": "initiative",
    "investments": "investment",
    "learnings": "learning",
    "metrics": "metric",
    "partners": "partner",
    "people": "person",
    "personas": "persona",
    "policies": "policy",
    "processes": "process",
    "products": "product",
    "projects": "project",
    "properties": "property",
    "skills": "skill",
    "sources": "source",
    "systems": "system",
    "teams": "team",
}


def write_catalog(path: Path, value: object) -> None:
    path.write_text(json.dumps(value), encoding="utf-8")


def rejected(path: Path, marker: str) -> bool:
    try:
        load_entity_catalog(path)
    except CatalogError as exc:
        return marker in str(exc)
    return False


def main() -> int:
    results = Results()
    catalog = load_entity_catalog()
    results.record(
        "exact-governed-folder-type-contract",
        catalog.folder_types == EXPECTED_FOLDER_TYPES
        and catalog.type_folders == {v: k for k, v in EXPECTED_FOLDER_TYPES.items()}
        and len(catalog.entries) == 24,
        repr(catalog.folder_types),
    )
    live_layout = validate_configured_layout(Path(__file__).resolve().parents[2], catalog)
    results.record(
        "shipped-repository-has-complete-configured-layout",
        live_layout.valid,
        repr(live_layout),
    )

    source = Path(__file__).resolve().parents[2] / "_meta/entity-catalog.json"
    baseline = json.loads(source.read_text(encoding="utf-8"))
    with tempfile.TemporaryDirectory(prefix="wiki-entity-catalog-") as td:
        root = Path(td)

        duplicate_folder = json.loads(json.dumps(baseline))
        duplicate_folder["types"][1]["folder"] = duplicate_folder["types"][0]["folder"]
        path = root / "duplicate-folder.json"
        write_catalog(path, duplicate_folder)
        results.record(
            "duplicate-folder-rejected", rejected(path, "duplicate folder")
        )

        duplicate_type = json.loads(json.dumps(baseline))
        duplicate_type["types"][1]["type"] = duplicate_type["types"][0]["type"]
        path = root / "duplicate-type.json"
        write_catalog(path, duplicate_type)
        results.record("duplicate-type-rejected", rejected(path, "duplicate type"))

        unknown_field = json.loads(json.dumps(baseline))
        unknown_field["types"][0]["preset"] = "team"
        path = root / "unknown-field.json"
        write_catalog(path, unknown_field)
        results.record(
            "unknown-field-rejected", rejected(path, "fields differ")
        )

        invalid_enum = json.loads(json.dumps(baseline))
        invalid_enum["types"][0]["review_date"] = "sometimes"
        path = root / "invalid-enum.json"
        write_catalog(path, invalid_enum)
        results.record("invalid-enum-rejected", rejected(path, "must be one of"))

        untrimmed = json.loads(json.dumps(baseline))
        untrimmed["types"][0]["purpose"] = " Trailing or leading whitespace "
        path = root / "untrimmed.json"
        write_catalog(path, untrimmed)
        results.record("untrimmed-string-rejected", rejected(path, "trimmed string"))

        duplicate_key = source.read_text(encoding="utf-8").replace(
            '"schema_version": 1,', '"schema_version": 1,\n  "schema_version": 1,', 1
        )
        path = root / "duplicate-key.json"
        path.write_text(duplicate_key, encoding="utf-8")
        results.record(
            "duplicate-json-key-rejected", rejected(path, "duplicate JSON key")
        )

        layout_root = root / "layout"
        for folder in EXPECTED_FOLDER_TYPES:
            (layout_root / "wiki" / folder).mkdir(parents=True)
        domain_path = layout_root / "wiki/domain.md"
        domain_path.write_text(
            "---\ntitle: Domain\ntype: domain\ncreated: 2026-08-20\nupdated: 2026-08-20\n"
            "status: configured\norg: Example\ndomain: Example knowledge\n"
            "example_queries:\n  - One?\n  - Two?\n  - Three?\n"
            "---\n\n# Domain\n",
            encoding="utf-8",
        )
        complete = validate_configured_layout(layout_root, catalog)
        results.record("complete-layout-accepted", complete.valid, repr(complete))

        (layout_root / "wiki" / "teams").rmdir()
        missing = validate_configured_layout(layout_root, catalog)
        results.record(
            "missing-folder-rejected",
            missing.missing_folders == ("teams",) and not missing.valid,
            repr(missing),
        )

        (layout_root / "wiki" / "teams").mkdir()
        (layout_root / "wiki" / "custom").mkdir()
        extra = validate_configured_layout(layout_root, catalog)
        results.record(
            "extra-folder-rejected",
            extra.extra_folders == ("custom",) and not extra.valid,
            repr(extra),
        )
        (layout_root / "wiki" / "custom").rmdir()

        domain_path.write_text(
            domain_path.read_text(encoding="utf-8").replace(
                "status: configured", "status: unconfigured"
            ),
            encoding="utf-8",
        )
        unconfigured = validate_configured_layout(layout_root, catalog)
        results.record(
            "unconfigured-domain-status-rejected",
            any("status must be configured" in err for err in unconfigured.errors),
            repr(unconfigured),
        )

    results.record(
        "setup-presets-absent",
        not hasattr(catalog, "presets")
        and not hasattr(catalog, "resolve_preset")
        and all(not hasattr(entry, "presets") for entry in catalog.entries),
    )
    return results.finish()


if __name__ == "__main__":
    raise SystemExit(main())
