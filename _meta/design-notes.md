---
title: Design Notes
type: maintenance
created: 2026-05-17
updated: 2026-12-10
---

# Design Notes

Durable reasons for the live wiki design.

## Factory apart from product (ICM layout)

`AGENTS.md` is the sole Layer-0 entry catalog and task router (retiring the duplicate root `CONTEXT.md`). Factory references and static JSON schemas live in `_meta/`, copy-ready page stamps live in `_templates/`, pure deterministic tools and evaluation suites live in `_tools/` (`_tools/evals/`), and task contracts live in `workflows/`. Mutable corpus ledgers live inside the product under `wiki/_state/`, rotated log slices live under `wiki/_archive/`, and runtime locks/scratch stay in gitignored `tmp/`.

## Ready-to-use clone

A fresh clone is operational immediately with `status: configured` in [`wiki/domain.md`](../wiki/domain.md) so deterministic layout checks work out of the box. The user customizes the placeholder fields in `wiki/domain.md` through `wiki-setup` or ordinary edits instead of running a structural migration.

## Governed entity catalog

`_meta/entity-catalog.json` owns supported entity types, folder mappings, and default authoring semantics. `_tools/_fs.py` loads and validates it.

The template starts with a clean slate: four universal core types (`analyses`, `concepts`, `decisions`, `sources`) and zero pre-created empty entity folders in `wiki/` (aligned with ICM's no-empty-folders rule). Entity folders are created on demand when their first page is added, and domain-specific entity types are proposed and registered in `_meta/entity-catalog.json` (plus schema parity docs) as the wiki grows.

## Raw artifacts stay immutable

Raw source bytes stay local and read-only after placement. Git tracks exact path, size, and SHA-256 identities in `wiki/_state/raw-artifacts.json` and source summaries in `wiki/sources/`, never private source bytes.

## Source pages are the citation surface

Entity pages cite `wiki/sources/` pages where possible. Source pages give agents a dense evidence view before they open raw files.

## Confidence and contradictions are first class

Pages state confidence. Conflicting claims go in `wiki/contradictions.md` before an owner page changes.

## Single-source current-state convention

Statuses, dates, prices, targets, rates, and other volatile values for an evolving thread live on one owner page with a dated `**Status (YYYY-MM-DD):**` note. Other pages, `wiki/index.md` summaries, `wiki/overview.md`, `wiki/primer.md`, and `wiki/glossary.md` link to that owner with stable pointer language instead of restating live values.

## Catalog and backlinks are synchronized deterministically

Agents write `## Related pages`. `_tools/wiki_ops.py sync` owns `## Referenced by` and synchronizes `wiki/index.md` in one pass while preserving curated row order and summaries.

## Minimal atomic writes and chat approval gate

`_tools/_fs.py` provides canonical repo-path containment and atomic temp-file `os.replace` writes shared by log rotation, index rebuilds, backlink rebuilds, and backup receipts. The three durable approval boundaries (new analyses, artifact promotions, synthesis promotions) show the exact proposed diff/content in chat and wait for explicit `approve`, using Git commit history as the durable audit log.

## Bounded navigation and live evals

`_tools/wiki_lookup.py` (`index`, `content`, `glossary`) provides relevance-ranked, bounded catalog, entity-body excerpt, and glossary retrieval without an external index or cache. `_tools/wiki-run` pins Python 3.13 execution, and `_tools/hooks/pre-push` runs `_tools/wiki_provenance.py pre-push --history-only` and `_tools/wiki_eval.py` directly on push.
