---
title: Design Notes
type: maintenance
created: 2026-05-17
updated: 2026-12-18
---

# Design Notes

Durable reasons for the live wiki design.

## Factory apart from product (ICM layout)

`AGENTS.md` is the sole Layer-0 entry catalog and task router (replacing the former separate root router), while `README.md` serves as the human-first front door. Factory references and static JSON schemas live in `_meta/` (with cross-referencing, lookup, approval-gate, and maintenance entry formats consolidated into `_meta/schema.md`), copy-ready page stamps live in `_templates/`, pure deterministic tools and evaluation suites live in `_tools/` (`_tools/evals/`), and flat task contracts live in `workflows/`. Inside `wiki/`, human-facing orientation (`overview.md`, `glossary.md`, `index.md`) and entity shelves stay cleanly separated from operational maintenance pages (`wiki/_maintenance/`), machine ledgers (`wiki/_state/`), and rotated log slices (`wiki/_archive/`), while runtime caches/scratch stay in gitignored `tmp/`.

## Ready-to-use clone

A fresh clone is operational immediately with `status: configured` in [`wiki/_maintenance/domain.md`](../wiki/_maintenance/domain.md) so deterministic layout checks work out of the box. The user customizes the placeholder fields in `wiki/_maintenance/domain.md` through `wiki-setup` or ordinary edits instead of running a structural migration.

## Governed entity catalog

`_meta/entity-catalog.json` owns supported entity types, folder mappings, and default authoring semantics. `_tools/_fs.py` loads and validates it.

The template starts with a clean slate: four universal core types (`analyses`, `concepts`, `decisions`, `sources`) and zero pre-created empty entity folders in `wiki/` (aligned with ICM's no-empty-folders rule). Entity folders are created on demand when their first page is added, and domain-specific entity types are proposed and registered in `_meta/entity-catalog.json` (plus `AGENTS.md`) as the wiki grows.

## Raw artifacts stay immutable

Raw source bytes stay local and read-only after placement. Git tracks exact path, size, and SHA-256 identities in `wiki/_state/raw-artifacts.json` (written deterministically by `_tools/wiki_provenance.py register` as canonical sorted multi-line JSON) and source summaries in `wiki/sources/`, never private source bytes. Every live lint run verifies full raw SHA-256 digests directly without an mtime/size cache.

## Source pages are the citation surface

Entity pages cite `wiki/sources/` pages where possible. Source pages give agents a dense evidence view before they open raw files.

## Confidence and contradictions are first class

Pages state confidence. Conflicting claims go in `wiki/_maintenance/contradictions.md` before an owner page changes.

## Single-source current-state convention

Statuses, dates, prices, targets, rates, and other volatile values for an evolving thread live on one owner page with a dated `**Status (YYYY-MM-DD):**` note. Other pages, `wiki/index.md` summaries, `wiki/overview.md`, `wiki/_maintenance/primer.md`, and `wiki/glossary.md` link to that owner with stable pointer language instead of restating live values.

## Deterministic writers & live backlinks

Agents curate outbound `## Related pages`; `_tools/wiki_lookup.py backlinks <slug>` serves inbound links live from the SQLite index so entity files do not churn with generated `## Referenced by` blocks (`_tools/wiki_ops.py sync` synchronizes `wiki/index.md` alphabetically in one pass). `_tools/wiki_ops.py log-append` (which refreshes `updated:` in `wiki/_maintenance/log.md`) and `_tools/wiki_provenance.py register` own chronological log and provenance manifest writes deterministically.

## Minimal atomic writes and chat approval gate

`_tools/_fs.py` provides canonical repo-path containment and atomic temp-file `os.replace` writes shared by log rotation, index rebuilds, log/provenance writers, and backup receipts. The three durable approval boundaries (new analyses, artifact promotions, synthesis promotions) show the exact proposed diff/content in chat and wait for explicit `approve`, using Git commit history as the durable audit log.

## SQLite FTS5 search and live evals

`_tools/wiki_lookup.py` (`query`, `glossary`, `backlinks`) uses SQLite FTS5 with BM25 ranking, Porter-stemmed section highlighting and aliases from `_meta/aliases.json`. The CLI reuses `tmp/wiki-search.sqlite` and saves a new index when it is missing or stale. With `--no-rebuild`, any rebuild stays in memory. `_tools/wiki-run` enforces Python 3.13+ execution, and `_tools/hooks/pre-push` runs `_tools/wiki_provenance.py pre-push --history-only`, `ruff check _tools`, `mypy` (strict mode), and `_tools/wiki_eval.py` (including full-hash Tier-1 lint and lookup evals) directly on push.

## Guardrails summary

| Mechanism | Purpose |
|---|---|
| Ready clone & CI | Clean-slate `wiki/`, four universal core types, and neutral raw buckets ship with the clone. GitHub Actions runs portable checks on Python 3.13. |
| Route-first workflows | `AGENTS.md` routes directly to flat task contracts in `workflows/` so agents load only task-relevant rules. |
| Three-tier lint | `_tools/lint.py` enforces Tier-1 structure, links, anchors, skill wrappers, and full-hash raw provenance; `_tools/lint_signals.py` surfaces Tier-2 review candidates (`>18 KB` `bloated_entities`, etc.); Tier-3 judgment runs via `/wiki-lint`. |
| SQLite FTS5 lookup | `_tools/wiki_lookup.py` serves `query`, `glossary`, and `backlinks` with BM25 ranking, Porter-stemmed snippets, and bidirectional alias expansion (`_meta/aliases.json`). |
| Raw provenance | `wiki/_state/raw-artifacts.json` binds every local `raw/` file to one source page, size, SHA-256 hash, and capture date; hooks and CI block deletion, mutation, rebinding, or tracked `raw/` bytes. |
| Evidence review | Full `/wiki-lint` and explicit `/wiki-research` run `_tools/wiki_evidence.py` with a hidden calibration plant and independent verifiers. |
| Approval gate | New `wiki/analyses/` pages, artifact promotions, and synthesis promotions require an exact chat preview and explicit `approve`; Git history is the durable audit log. |
| Verified backup & restore | `_tools/backup.py` builds/verifies `tmp/wiki-export.zip` with a per-file SHA-256 manifest, optional `rclone` upload (`--upload-target`), `tmp/backup-receipt.json`, and clean restore into an absent destination. |
| Live evals & CI | `_tools/hooks/pre-push` runs history checks, Ruff, mypy and the full `_tools/wiki_eval.py` profile. Local checks cover Tier 1, citation chains, a temporary backup restore and the configured search benchmark. CI runs portable evals, Ruff, mypy and provenance checks. |

## Customization

Run `/wiki-setup` (or edit [`wiki/_maintenance/domain.md`](../wiki/_maintenance/domain.md) directly) to name the context, describe its scope, and list target questions. Register new domain-specific entity types in [`_meta/entity-catalog.json`](entity-catalog.json) (and mirror in `AGENTS.md`), add synonym groups to [`_meta/aliases.json`](aliases.json), and update [`_meta/raw-buckets.json`](raw-buckets.json) alongside tracked `raw/` bucket placeholders if a different raw taxonomy fits better.

## Credits

- Pattern by [Andrej Karpathy](https://gist.github.com/karpathy/442a6bf555914893e9891c11519de94f)
- Reference implementation by [Balu Kosuri](https://github.com/balukosuri/llm-wiki-karpathy)
