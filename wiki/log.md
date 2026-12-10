---
title: Activity Log
type: log
created: 2026-05-17
updated: 2026-12-10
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
