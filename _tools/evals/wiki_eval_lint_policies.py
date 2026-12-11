#!/usr/bin/env python3
"""Focused regression suite for current-state and record-isolation lint policy."""

from __future__ import annotations

import sys as _sys
from pathlib import Path as _Path
if str(_Path(__file__).resolve().parents[1]) not in _sys.path:
    _sys.path.insert(0, str(_Path(__file__).resolve().parents[1]))

import json
import os
import tempfile
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator
from unittest.mock import patch

from eval_lib import Results, page
from wiki_lint_adjudications import load_adjudications
from wiki_lint_current_state import (
    load_current_state_owner_registry,
    owner_status_missing,
    owner_self_drift,
    signal_authority_missing,
    signal_authority_owner_mismatch,
    signal_owner_registry_empty,
    signal_owner_self_drift,
    signal_owner_status_missing,
    signal_status_drift,
)
from wiki_lint_home_records import (
    load_home_record_isolation_policy,
    signal_home_record_isolation,
)
from wiki_lint_signals import Tier2Context


@contextmanager
def fixture_root() -> Iterator[Path]:
    prior = Path.cwd()
    with tempfile.TemporaryDirectory(prefix="wiki-lint-policy-") as td:
        root = Path(td)
        (root / "wiki" / "goals").mkdir(parents=True)
        (root / "wiki" / "sources").mkdir()
        (root / "wiki" / "properties").mkdir()
        (root / "wiki/_state").mkdir(parents=True)
        os.chdir(root)
        try:
            yield root
        finally:
            os.chdir(prior)


def write_page(path: Path, *, updated: str, body: str, extra: str = "") -> None:
    path.write_text(
        page(
            title=path.stem,
            type=path.parent.name.rstrip("s") if path.parent.name != "properties" else "property",
            updated=updated,
            extra=extra,
            body=body,
        ),
        encoding="utf-8",
    )


def write_owner_registry(root: Path, owners: list[str] | object) -> None:
    target = root / "wiki" / "_state" / "current-state-owners.json"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(
        json.dumps(owners), encoding="utf-8"
    )


def write_home_policy(root: Path) -> None:
    policy = {
        "description": "Focused record-isolation lint fixture.",
        "records_slug": "records-index",
        "record_tag": "home",
        "record_raw_prefix": "raw/real-estate/home-records/",
        "service_raw_prefixes": ["raw/purchases/"],
        "service_marker_tags": ["invoice"],
        "consumer_slugs": ["operations"],
    }
    (root / "wiki" / "_state" / "home-records.json").write_text(
        json.dumps(policy), encoding="utf-8"
    )


def context(root: Path) -> Tier2Context:
    pages = sorted(
        path.relative_to(root)
        for path in (root / "wiki").rglob("*.md")
        if path.is_file()
    )
    valid_slugs = {path.stem for path in pages}
    return Tier2Context(pages, valid_slugs, load_adjudications())


def owner_checks_with_reads() -> tuple[object, object, object, list[Path]]:
    """Run the owner-registry checks while recording every Path.read_text call."""
    original_read = Path.read_text
    reads: list[Path] = []

    def record_read(path, *args, **kwargs):
        reads.append(path)
        return original_read(path, *args, **kwargs)

    with patch.object(Path, "read_text", record_read):
        registry = load_current_state_owner_registry()
        missing = owner_status_missing()
        drift = owner_self_drift()
    return registry, missing, drift, reads


def main() -> int:
    results = Results()

    for owner in ("", "../AGENTS.md", "/outside.md", "goals/../owner.md",
                  "goals//owner.md", "./goals/owner.md", "goals/owner.txt",
                  "wiki/goals/owner.md", "goals\\owner.md", "https://example.com/owner.md"):
        with fixture_root() as root:
            write_owner_registry(root, [owner])
            registry, missing, drift, reads = owner_checks_with_reads()
            results.record(f"owner-path-rejected-before-content-read-{owner!r}",
                           bool(registry.error) and not missing and not drift
                           and all(path.name == "current-state-owners.json" for path in reads),
                           f"registry={registry!r} reads={reads}")
    with fixture_root() as root:
        write_owner_registry(root, ["goals/missing.md"])
        registry = load_current_state_owner_registry()
        results.record("missing-owner-path-retains-reference-diagnostic",
                       registry.error is None and "goals/missing.md" in registry.owners, repr(registry))
    for escape in ("parent", "file", "wiki-root"):
        with fixture_root() as root:
            outside = root / "outside"
            outside.mkdir()
            (outside / "owner.md").write_text("Do not read this.\n", encoding="utf-8")
            if escape == "parent":
                (root / "wiki/escape").symlink_to(outside, target_is_directory=True)
                owner = "escape/owner.md"
            elif escape == "file":
                (root / "wiki/goals/owner.md").symlink_to(outside / "owner.md")
                owner = "goals/owner.md"
            else:
                (root / "wiki").rename(root / "saved-wiki")
                (root / "wiki").symlink_to(outside, target_is_directory=True)
                owner = "owner.md"
            write_owner_registry(root, [owner])
            registry, missing, drift, reads = owner_checks_with_reads()
            results.record(f"owner-symlink-escape-blocked-{escape}",
                           bool(registry.error) and not missing and not drift
                           and all(path.name == "current-state-owners.json" for path in reads),
                           f"registry={registry!r} reads={reads}")

    with fixture_root() as root:
        write_owner_registry(root, {"not": "a list"})
        registry = load_current_state_owner_registry()
        results.record(
            "owner-registry-error-remains-explicit",
            registry.error == "top level must be a JSON list of wiki-relative paths",
            repr(registry),
        )
        (root / "wiki" / "_state" / "home-records.json").write_text("{}", encoding="utf-8")
        policy, error = load_home_record_isolation_policy()
        results.record(
            "home-policy-error-remains-explicit",
            policy is None and error == "'description' must be a nonempty string",
            f"policy={policy!r}; error={error!r}",
        )

    with fixture_root() as root:
        owner = root / "wiki" / "goals" / "owner.md"
        dependent = root / "wiki" / "goals" / "dependent.md"
        write_page(
            owner,
            updated="2026-01-01",
            body="**Status (2026-02-01):** current\n\n## Open questions / gaps\n\n- None.\n",
        )
        write_page(
            dependent,
            updated="2026-01-15",
            body="Depends on [[owner]].\n\n## Open questions / gaps\n\n- None.\n",
        )
        write_owner_registry(root, ["goals/owner.md"])
        write_home_policy(root)
        ctx = context(root)
        drift, _ = signal_status_drift(ctx)
        results.record(
            "status-drift-signal-independent",
            drift == [
                "goals/dependent.md -> goals/owner.md (status 2026-02-01 newer than dependent.md freshness 2026-01-15)"
            ],
            repr(drift),
        )
        for kind_quote in ("", '"', "'"):
            for ref_quote in ("", '"', "'"):
                write_page(
                    dependent, updated="2026-01-15",
                    extra=f"authority_kind: {kind_quote}owner-page{kind_quote}\nauthority_ref: {ref_quote}wiki/goals/owner.md{ref_quote}\n",
                    body="No body link.\n\n## Open questions / gaps\n\n- None.\n",
                )
                quoted_drift, _ = signal_status_drift(context(root))
                results.record(f"quoted-owner-metadata-drives-drift-{kind_quote!r}-{ref_quote!r}", quoted_drift == drift, repr(quoted_drift))
        missing, _ = signal_authority_missing(ctx)
        results.record(
            "authority-missing-owner-priority-independent",
            missing and missing[0] == "goals/owner.md: registered current-state owner",
            repr(missing),
        )
        self_drift, _ = signal_owner_self_drift(ctx)
        results.record(
            "owner-self-drift-signal-independent",
            self_drift == [
                "goals/owner.md (status 2026-02-01 newer than updated 2026-01-01)"
            ],
            repr(self_drift),
        )

        write_page(
            owner,
            updated="2026-02-01",
            body="No status note.\n\n## Open questions / gaps\n\n- None.\n",
        )
        ctx = context(root)
        no_status, _ = signal_owner_status_missing(ctx)
        results.record(
            "owner-status-missing-signal-independent",
            no_status == ["goals/owner.md"],
            repr(no_status),
        )

        mismatch = root / "wiki" / "goals" / "mismatch.md"
        write_page(
            mismatch,
            updated="2026-02-01",
            extra="authority_kind: owner-page\nauthority_ref: wiki/goals/dependent.md\n",
            body="Owner pointer.\n\n## Open questions / gaps\n\n- None.\n",
        )
        ctx = context(root)
        mismatches, _ = signal_authority_owner_mismatch(ctx)
        results.record(
            "authority-owner-mismatch-signal-independent",
            mismatches == [
                "goals/mismatch.md: authority_ref wiki/goals/dependent.md is not registered in wiki/_state/current-state-owners.json"
            ],
            repr(mismatches),
        )

        write_owner_registry(root, [])
        ctx = context(root)
        empty, _ = signal_owner_registry_empty(ctx)
        results.record(
            "empty-owner-registry-warning-independent",
            len(empty) == 1 and "drift detection is inert" in empty[0],
            repr(empty),
        )

    with fixture_root() as root:
        write_owner_registry(root, [])
        write_home_policy(root)
        record = root / "wiki" / "sources" / "record.md"
        record.write_text(
            page(
                title="record",
                type="source",
                sources="raw/real-estate/home-records/record.pdf",
                extra="source_type: notes\n",
                body="Record.\n\n## Related pages\n\n- None.\n",
            ),
            encoding="utf-8",
        )
        ctx = context(root)
        isolated, suppressed = signal_home_record_isolation(ctx)
        results.record(
            "home-record-report-boundary-exact",
            isolated == [
                "sources/record.md: source page does not link [[records-index]]; "
                "not registered from [[records-index]]; no authored non-source operations consumer"
            ]
            and suppressed == 0,
            repr(isolated),
        )

    return results.finish()


if __name__ == "__main__":
    raise SystemExit(main())
