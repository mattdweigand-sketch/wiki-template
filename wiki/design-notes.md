---
title: Design Notes
type: maintenance
created: 2026-05-17
updated: 2026-12-10
---

# Design Notes

Durable reasons for the live wiki design.

## Ready-to-use clone

A fresh clone is operational immediately. The user customizes [`domain.md`](domain.md) through `wiki-setup` or ordinary edits instead of running a structural migration.

## Governed entity catalog

`scripts/entity-catalog.json` owns supported entity types, folder mappings, and default authoring semantics. `scripts/wiki_entity_catalog.py` validates and exposes it, and `scripts/check_schema_doc_parity.py` keeps documentation enumerations aligned.

Every governed entity folder ships with the template. Unused folders stay empty, so changing the domain does not change workflow capabilities or require structural migration.

## Raw artifacts stay immutable

Raw source bytes stay local and read-only after placement. Git tracks exact path, size, and SHA-256 identities in `scripts/raw-artifacts.json` and source summaries in `wiki/sources/`, never private source bytes.

## Source pages are the citation surface

Entity pages cite `wiki/sources/` pages where possible. Source pages give agents a dense evidence view before they open raw files.

## Confidence and contradictions are first class

Pages state confidence. Conflicting claims go in [[contradictions]] before an owner page changes.

## Single-source current-state convention

Statuses, dates, prices, targets, rates, and other volatile values for an evolving thread live on one registered owner page (`scripts/current-state-owners.json`) with a dated `**Status (YYYY-MM-DD):**` note. Other pages, `wiki/index.md` summaries, `wiki/overview.md`, `wiki/primer.md`, and `wiki/glossary.md` link to that owner with stable pointer language instead of restating live values.

## Catalog and backlinks are synchronized deterministically

Agents write `## Related pages`. `scripts/rebuild_referenced_by.py` owns `## Referenced by`, and `scripts/rebuild_index.py` synchronizes `wiki/index.md` while preserving curated row order and summaries.

## Durable writes without a separate transaction directory

`scripts/_durable_files.py` provides `O_NOFOLLOW` single-link regular-file reads, stable advisory locks, synced temp-file replacements, and rollback-capable `atomic_write_batch` installations. `scripts/capture_gate.py` prepares, previews, and atomically installs approved capture targets alongside `scripts/capture-runs.jsonl`.

## Bounded navigation and commit-bound test proof

`scripts/wiki_lookup.py` (`index`, `content`, `glossary`) bounds catalog, entity-body excerpt, and glossary retrieval without an external index or cache. `scripts/wiki-run` pins Python 3.13 execution, and `scripts/test_proof.py` records commit-bound full-profile evaluation proof in `.git/` enforced by `scripts/hooks/pre-push`.
