---
title: Design Notes
type: maintenance
created: 2026-05-17
updated: 2026-12-25
---

# Design Notes

Durable reasons for the live wiki design, adapted from the [Karpathy LLM-wiki pattern](https://gist.github.com/karpathy/442a6bf555914893e9891c11519de94f).

## Factory apart from product (ICM layout)

`AGENTS.md` is the sole Layer-0 entry catalog and task router, while `README.md` serves as the human-first front door. Factory references and static JSON schemas live in `_meta/`, tracked reusable assets live in `_shared/` (governed by [`_shared/README.md`](../_shared/README.md) with on-demand category subfolders), copy-ready page stamps live in `_templates/`, pure Python 3.13+ standard-library tools live in `_tools/`, and flat task contracts live in `workflows/`. Inside `wiki/`, human-facing orientation (`overview.md`, `glossary.md`, `index.md`) and on-demand entity shelves stay cleanly separated from operational maintenance pages (`wiki/_maintenance/`). Local immutable inputs stay in `raw/`, finished one-off outputs stay in `deliverables/`, and local caches, optional backup config, and backup receipts stay in gitignored `tmp/`.

## Ready-to-use clone

A fresh clone is operational immediately with `status: configured` in [`wiki/_maintenance/domain.md`](../wiki/_maintenance/domain.md) so deterministic layout checks run out of the box. Customize the placeholder fields in `wiki/_maintenance/domain.md` through `wiki-setup` or direct edits instead of running a structural migration.

## Governed entity catalog

`_meta/entity-catalog.json` owns supported entity types and folder mappings, loaded by `_tools/_wiki.py`.

The template starts with a clean slate: four universal core types (`analyses`, `concepts`, `decisions`, `sources`) and zero pre-created empty entity folders in `wiki/`. Entity folders are created on demand when their first page is added, and domain-specific entity types are added to `_meta/entity-catalog.json` (and mirrored in `AGENTS.md`) as the wiki grows.

## Lean standard-library toolset

`_tools/` consists of 7 Python 3.13+ standard-library files with zero third-party dependencies:

- **Shared helpers (`_tools/_wiki.py`).** Frontmatter parsing, Markdown masking, atomic file writes, catalog/vocabulary loaders, and raw-path guards.
- **Deterministic lint (`_tools/lint.py`).** Enforces Git `raw/` exclusion, repo/wiki structure, frontmatter, leading H1 title match, relative Markdown links and anchors, operational doc paths, contradictions section placement, and `wiki/index.md` coverage, plus non-blocking `review_by` and `synthesis_due` reminders.
- **SQLite FTS5 lookup (`_tools/wiki_lookup.py`).** Serves ranked `query`, `glossary`, and `backlinks` from a lazy local SQLite FTS5 cache (`tmp/wiki-search.sqlite`) with bidirectional aliases from `_meta/aliases.json` and `--no-rebuild` read-only safety.
- **Maintenance ops (`_tools/wiki_ops.py`).** Regenerates `wiki/index.md` (`sync`), appends chronological entries to `wiki/_maintenance/log.md` (`log-append`), and lists overdue `review_by` pages (`review-due`). Git history preserves full log history without separate archive folders or duplicate per-shelf indexes.
- **Claim sampling (`_tools/wiki_sample.py`).** Random-samples cited lines and resolves their cited `wiki/sources/` pages and `raw/` paths for manual `/wiki-lint` and `/wiki-research` verifier runs.
- **Incremental private backup (`_tools/backup.py`).** Syncs gitignored `raw/` and `deliverables/` via `rclone sync` to a user-configured private target (`--target`, `WIKI_BACKUP_TARGET`, or gitignored `tmp/backup-config.json`), with optional Google Drive folder ID pinning (`--drive-folder-id` / `WIKI_BACKUP_DRIVE_FOLDER_ID`), `--backup-dir` version retention, empty-folder guard, and shrink guard. Git and a private Git remote already back up `wiki/`, `_shared/`, `_meta/`, `workflows/`, and `_tools/`.
- **Behavior tests (`_tools/test_wiki.py`).** Focused `unittest` checks covering the `raw/` pre-commit block, lint faults, FTS5 search/glossary/backlinks, index sync/log-append/review-due, claim sampling, and backup guards, plus optional `--live-bench` against `_meta/lookup-benchmark.json` once real pages exist.

## Guardrails

| Mechanism | Purpose |
|---|---|
| Ready clone & CI | Clean-slate `wiki/`, four universal core types, and neutral `raw/` buckets ship with the clone. `.github/workflows/wiki-ci.yml` runs `_tools/test_wiki.py`, `_tools/lint.py --tier1 --allow-missing-raw`, and `_tools/wiki_ops.py sync --check` on Python 3.13. |
| Route-first workflows | `AGENTS.md` routes directly to flat task contracts in `workflows/` so agents load only task-relevant rules. |
| Raw privacy block | `_tools/hooks/pre-commit` and `_tools/lint.py` block private `raw/` files from entering Git while verifying cited `raw/` paths exist locally. |
| Deterministic lint | `_tools/lint.py` validates structure, frontmatter, H1 titles, relative links, anchors, operational doc paths, skill wrappers, contradictions layout, and `wiki/index.md` coverage. |
| SQLite FTS5 lookup | `_tools/wiki_lookup.py` serves `query`, `glossary`, and `backlinks` from a lazy local FTS5 cache with `--no-rebuild` read-only safety. |
| Sampled claim review | `_tools/wiki_sample.py` supplies cited claims for independent verifier passes during `/wiki-lint` and explicit `/wiki-research`. |
| Approval gate | New `wiki/analyses/` pages, artifact promotions, and synthesis promotions require an exact chat preview and explicit `approve`; Git history is the durable audit log. |
| Incremental private backup | `_tools/backup.py` syncs gitignored `raw/` and `deliverables/` via `rclone` to the configured private target with empty-folder, shrink, and optional Drive folder ID guards. |
| Fast local hook | `_tools/hooks/pre-push` runs `_tools/test_wiki.py`, `_tools/lint.py --tier1`, and `_tools/wiki_ops.py sync --check`. |

## Customization

Run `/wiki-setup` (or edit [`wiki/_maintenance/domain.md`](../wiki/_maintenance/domain.md) directly) to name the context, describe its scope, and list target questions. Register new domain-specific entity types in [`_meta/entity-catalog.json`](entity-catalog.json) (and mirror in `AGENTS.md`), add synonym groups to [`_meta/aliases.json`](aliases.json), create `_shared/` category folders on demand under [`_shared/README.md`](../_shared/README.md) when adding reusable assets, and update [`_meta/raw-buckets.json`](raw-buckets.json) alongside tracked `raw/` bucket placeholders if a different raw taxonomy fits better.

## Credits

- Pattern by [Andrej Karpathy](https://gist.github.com/karpathy/442a6bf555914893e9891c11519de94f)
- Reference implementation by [Balu Kosuri](https://github.com/balukosuri/llm-wiki-karpathy)
