---
title: Activity Log
type: log
created: 2026-05-17
updated: 2026-12-11
---

# Activity Log

Append-only chronological history of work in this configured wiki. Append new entries at the bottom.

## [2026-08-24] maintenance | Ready-to-use template initialized

All governed entity folders and neutral raw buckets are present. Customize [`domain.md`](domain.md) through `wiki-setup` or ordinary edits and begin using the routed workflows.

## [2026-08-25] maintenance | Hardened approval, backup, and optional clone connection setup

Exact approval binds file modes with bytes, backup receipts and restores use durable filesystem checks, and domain setup offers separate nonblocking handoffs for connecting a GitHub repository and an explicitly approved private rclone backup destination.

## [2026-12-10] maintenance | Modernize template engine, workflows, and Python 3.13 guardrails

Ported the modernized wiki engine and workflow refinements into the template: `scripts/wiki-run` Python 3.13 launcher; commit-bound `scripts/test_proof.py` and `scripts/hooks/pre-push`; parallelized `scripts/wiki_eval.py`; single-pass `ParsedPage` lint and Markdown line-ending hardening; `scripts/rebuild_index.py` deterministic catalog synchronization; `scripts/wiki_lookup.py` bounded `index`, `content`, and `glossary` retrieval; `scripts/stale_text_sweep.py` structured sweep proof; `scripts/check_schema_doc_parity.py` catalog parity markers; `scripts/corpus_mix.py`; unified `scripts/wiki_evidence.py`, `scripts/capture_gate.py`, `scripts/capture_ledger.py`, and `scripts/_durable_files.py` atomic batches (retiring `.wiki-transactions/`, duplicate staging/finalization wrappers, and legacy `.claude/` command files); and streaming `O_NOFOLLOW` v3 backup/restore with optional `--upload-target` support.

Verification: `scripts/wiki-run python3 scripts/wiki_eval.py`, `scripts/wiki-run python3 scripts/wiki_eval.py --profile portable`, `scripts/wiki-run python3 scripts/lint.py`, and `git diff --check`.

## [2026-12-10] maintenance | Restructure root folder composition to ICM Knowledge Bundle layout

Retired the duplicate root `CONTEXT.md` router (`AGENTS.md` is now the sole Layer-0 entry catalog), separated factory references and static JSON schemas/policies into `_meta/` (`schema.md`, `references.md`, `design-notes.md`, `entity-catalog.json`, `schema-vocabularies.json`, `capture-policy.json`, `raw-buckets.json`, `document-reachability.json`, `prompt-artifacts.json`, `wiki-wrapper-contract.json`), moved pure deterministic executables and evaluation suites into `_tools/` (`_tools/evals/`, `_tools/hooks/`), relocated tracked corpus state ledgers into `wiki/_state/` (`raw-artifacts.json`, `capture-runs.jsonl`, `lint-adjudications.json`, `current-state-owners.json`, `home-records.json`) and rotated log history into `wiki/_archive/`, moved runtime lockfiles and local backup receipts under gitignored `tmp/`, and deduplicated agent instructions in `wiki/primer.md` and `_meta/references.md` while preserving historical Git provenance and legacy v3 backup restoration compatibility.

Verification: `_tools/wiki-run python3 _tools/wiki_eval.py`, `_tools/wiki-run python3 _tools/wiki_eval.py --profile portable`, `_tools/wiki-run python3 _tools/lint.py`, and `git diff --check`.

## [2026-12-11] maintenance | Port wiki engine optimizations, workflow compression, and stdlib unittest evals

Ported personal wiki infrastructure optimizations (PRs #20–#25 carry-overs and modernizations) into `wiki-template` while preserving the `_meta/` / `_tools/` / `wiki/_state/` / `wiki/_archive/` ICM layout, `wiki/domain.md`, `wiki-setup`/`connect.md`, `--upload-target`, and `--restored-tree` legacy backup compatibility: dual-registry and dual-manifest rejection in `_tools/wiki_provenance.py` and `_tools/export_wiki.py`; duplicate-basename stray eval detection and direct `eval_lib` import ordering in `_tools/wiki_eval.py` and `_tools/evals/`; all 10 verified Tier-1 engine bug fixes (B1–B10) and dead-code removal; pruned orphaned `corpus_mix`, meta-governance `prompt-artifacts`, and `home-records` / `current-state-owners` lint policies; single-pass frontmatter parsing in `_tools/_wiki_parse.py` and single-pass `lint-adjudications.json` loading in `_tools/lint.py`; single-hop `schema_version: 3` skill wrappers (dropping hardcoded `EXPECTED_NAMES` while keeping `--restored-tree` legacy support); centralized `## Approval Gate Contract` in `_meta/references.md`, compressed `workflows/`, and tightened `.github/workflows/wiki-ci.yml`; consolidated `_durable_files.py` / `_strict_json.py` helpers, single-invocation `wiki_provenance.py pre-commit`, in-process evidence verification, `tier1`-first parallelized `export`, and `PYTHONDONTWRITEBYTECODE=1` in parallel eval workers; added `_tools/evals/wiki_eval_regressions.py` and migrated all 29 eval suites to stdlib `unittest.TestCase` (removing `eval_lib.Results`).

Verification: `_tools/wiki-run python3 _tools/wiki_eval.py --profile portable`, `_tools/wiki-run python3 _tools/wiki_eval.py --profile full`, `_tools/wiki-run python3 _tools/lint.py`, `_tools/wiki-run python3 _tools/wiki_provenance.py pre-commit`, and `git diff --check`.
