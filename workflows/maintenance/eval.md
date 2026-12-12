# Wiki Eval

## Load / Skip

- **Load:** `_tools/wiki_eval.py`; `_tools/render_wiki_wrappers.py` for wrapper parity; `_tools/check_schema_doc_parity.py` for schema docs; `_tools/check_document_reachability.py` for routing; failing suite output when debugging.
- **Skip:** wiki entity pages, raw sources, unrelated workflows, and Tier-2/Tier-3 content review.

Verifies the wiki engine itself (scripts, gates, ledgers, backlinks, export, wrappers, schema parity, reachability, and Tier-1 lint). Always run through `_tools/wiki-run` (enforces Python 3.13).

## Profiles & Proof

- **Full local (source of truth):** `_tools/wiki-run python3 _tools/wiki_eval.py` (includes live Tier-1, live export dry-run, and synthetic export/restore verification). On a clean tree with passing provenance, records commit-bound push proof via `_tools/test_proof.py` in `.git/` (checked by `_tools/hooks/pre-push`; install hooks with `git config core.hooksPath _tools/hooks`).
- **Portable (CI):** `_tools/wiki-run python3 _tools/wiki_eval.py --profile portable` (excludes live Tier-1 and live private-corpus export dry-run).
- **Single suite:** `_tools/wiki-run python3 _tools/wiki_eval.py --suite <name>` while developing; rerun full profile on the exact commit before pushing or merging.
- **Wrapper regeneration:** edit `_meta/wiki-wrapper-contract.json`, run `_tools/wiki-run python3 _tools/render_wiki_wrappers.py --render` then `--check`. Never hand-edit `.agents/skills/wiki-*/SKILL.md`.

## Steps

1. Run `_tools/wiki-run python3 _tools/wiki_eval.py`.
2. If any suite fails, inspect only that suite and apply the narrowest fix.
3. Re-run `_tools/wiki-run python3 _tools/wiki_eval.py` until green.
4. Run `git diff --check` when files changed.

## Failure -> Eval Escalation

When a real tool failure repeats, has high blast radius, or could silently regress, add the smallest focused test that fails before the fix and passes after. Skip tests for one-off judgment calls or prose taste.

## Report

Report whether `wiki_eval.py` passed, any failing suite and fix, `_tools/wiki-run python3 _tools/test_proof.py status` when publishing, and `git diff --check`.
