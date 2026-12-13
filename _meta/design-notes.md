---
title: Design Notes
type: maintenance
created: 2026-05-17
updated: 2026-12-12
---

# Design Notes

Durable reasons for the live wiki design.

## Factory apart from product (ICM layout)

`AGENTS.md` is the sole Layer-0 entry catalog and task router (retiring the duplicate root `CONTEXT.md`). Factory references and static JSON schemas live in `_meta/` (with cross-referencing, lookup, and approval-gate contracts consolidated into `_meta/schema.md`), copy-ready page stamps live in `_templates/`, pure deterministic tools and evaluation suites live in `_tools/` (`_tools/evals/`), and flat task contracts live in `workflows/`. Mutable corpus ledgers live inside the product under `wiki/_state/`, rotated log slices live under `wiki/_archive/`, and runtime locks/caches/scratch stay in gitignored `tmp/`.

## Ready-to-use clone

A fresh clone is operational immediately with `status: configured` in [`wiki/domain.md`](../wiki/domain.md) so deterministic layout checks work out of the box. The user customizes the placeholder fields in `wiki/domain.md` through `wiki-setup` or ordinary edits instead of running a structural migration.

## Governed entity catalog

`_meta/entity-catalog.json` owns supported entity types, folder mappings, and default authoring semantics. `_tools/_fs.py` loads and validates it.

The template starts with a clean slate: four universal core types (`analyses`, `concepts`, `decisions`, `sources`) and zero pre-created empty entity folders in `wiki/` (aligned with ICM's no-empty-folders rule). Entity folders are created on demand when their first page is added, and domain-specific entity types are proposed and registered in `_meta/entity-catalog.json` (plus `AGENTS.md`) as the wiki grows.

## Raw artifacts stay immutable

Raw source bytes stay local and read-only after placement. Git tracks exact path, size, and SHA-256 identities in `wiki/_state/raw-artifacts.json` (written deterministically by `_tools/wiki_provenance.py register`) and source summaries in `wiki/sources/`, never private source bytes. Interactive lint runs reuse an mtime/size digest cache in `tmp/raw-digest-cache.json`, while `--full-hash` (used by `wiki_eval.py` and pre-push) verifies full file bytes.

## Source pages are the citation surface

Entity pages cite `wiki/sources/` pages where possible. Source pages give agents a dense evidence view before they open raw files.

## Confidence and contradictions are first class

Pages state confidence. Conflicting claims go in `wiki/contradictions.md` before an owner page changes.

## Single-source current-state convention

Statuses, dates, prices, targets, rates, and other volatile values for an evolving thread live on one owner page with a dated `**Status (YYYY-MM-DD):**` note. Other pages, `wiki/index.md` summaries, `wiki/overview.md`, `wiki/primer.md`, and `wiki/glossary.md` link to that owner with stable pointer language instead of restating live values.

## Deterministic writers & live backlinks

Agents curate outbound `## Related pages`; `_tools/wiki_lookup.py backlinks <slug>` serves inbound links live from the SQLite index so entity files do not churn with generated `## Referenced by` blocks (`_tools/wiki_ops.py sync` strips legacy blocks and synchronizes `wiki/index.md` in one pass while preserving curated row order and summaries). `_tools/wiki_ops.py log-append` and `_tools/wiki_provenance.py register` own chronological log and provenance manifest writes deterministically.

## Minimal atomic writes and chat approval gate

`_tools/_fs.py` provides canonical repo-path containment and atomic temp-file `os.replace` writes shared by log rotation, index rebuilds, log/provenance writers, and backup receipts. The three durable approval boundaries (new analyses, artifact promotions, synthesis promotions) show the exact proposed diff/content in chat and wait for explicit `approve`, using Git commit history as the durable audit log.

## SQLite FTS5 search and live evals

`_tools/wiki_lookup.py` (`query`, `index`, `content`, `glossary`, `backlinks`) maintains an auto-invalidated SQLite FTS5 index (`tmp/wiki-search.sqlite`) with BM25 ranking, Porter stemming, and bidirectional alias expansion from `_meta/aliases.json`. `_tools/wiki-run` pins Python 3.13 execution, and `_tools/hooks/pre-push` runs `_tools/wiki_provenance.py pre-push --history-only` and `_tools/wiki_eval.py` (including full-hash Tier-1 lint and lookup evals) directly on push.
