# Wiki Eval

## Load / Skip

- **Load:** `scripts/wiki_eval.py`; `scripts/render_wiki_wrappers.py` when the task concerns wrapper parity; `scripts/entity-catalog.json`, `scripts/wiki_entity_catalog.py`, and `scripts/check_schema_doc_parity.py` when the task concerns entity types or schema docs; `scripts/document-reachability.json` and `scripts/check_document_reachability.py` when the task concerns document routing; any failing suite output if a run fails.
- **Skip:** wiki entity pages, raw sources, unrelated workflow files, and Tier-2/Tier-3 content review.

Run this workflow when the task is to verify the wiki system itself: scripts, gates, ledgers, index and backlink rebuilds, export and restore behavior, wrapper parity, schema-doc parity, entity-catalog behavior, operational-document reachability, and the deterministic Tier-1 gate. The `SUITES` registry in `scripts/wiki_eval.py` is the authoritative list of what runs.

The full local run is the source of truth. Deterministic CI is an extra clean-checkout check, not a dependency. It also validates the prompt-artifact registry. It does not run models.

Before publishing or merging any change, tooling or wiki content, run the full local profile on the exact commit being merged. A rebase, amend, or merge from the base branch replaces the tested commit, so rerun it afterward. Record the tested commit, Python version, eval result, Tier-1 result, and the Linux CI run link (when hosted on GitHub) in the pull request. A missing or stale record means the change is not ready to merge.

`scripts/test_proof.py` makes that record mechanical. An unfiltered full-profile run on a clean tree where `HEAD` did not change during the run, followed by passing live raw provenance, records proof keyed by commit in the clone's git directory, never in the tree. It binds the commit, tree, SHA-256 of `scripts/raw-artifacts.json`, exact Python version, and passing suite set. A filtered, portable, failed, or dirty-tree run records nothing. The `scripts/hooks/pre-push` hook refuses any pushed commit whose proof is missing or stale, verifies no commit in the pushed range tracks `raw/` artifacts, and re-checks live raw bytes against the manifest. `scripts/wiki-run python3 scripts/test_proof.py status` prints the proof to copy into a pull request. Install both hooks once per clone with `git config core.hooksPath scripts/hooks`. Never bypass hooks with `--no-verify`. The `test-proof` suite proves recording, acceptance, and rejection.

The tooling targets Python 3.13. Run wiki commands through `scripts/wiki-run`, as in `scripts/wiki-run python3 scripts/wiki_eval.py`. The launcher checks for an installed Python 3.13 and refuses to run without one, runs the command with that same checked interpreter, and puts the selected Python 3.13 directory (plus macOS Homebrew tool directories when present) first on `PATH` for that command only. It changes no shell profile or global `PATH`. A bare `python3 scripts/...` call may resolve another interpreter and is unsupported. The `launcher` suite proves these behaviors. The eval runner prints its exact runtime version before running suites so cross-runtime results remain attributable. `scripts/wiki-run python3 scripts/wiki_eval.py` runs the full local profile, including complete repository backup and restore and live Tier 1. `.github/workflows/wiki-ci.yml` runs `scripts/wiki-run python3 scripts/wiki_eval.py --profile portable` on Python 3.13. That profile runs the export checks that do not need private raw bytes and excludes live Tier 1. It never claims to prove raw-reference closure or restoration of private local bytes.

`SUITE_PROFILES` classifies every suite. `PORTABLE_COMMAND_OVERRIDES` owns the portable export command. A new suite with no explicit profile fails the eval-runner checks instead of silently entering CI.

This is different from `/wiki-lint`: lint checks wiki content; eval checks the tools that check and protect the wiki.

Lint regressions are split by owner into `lint-pages`, `lint-repository`, `lint-signals`, and `lint-policies`. The first three use `scripts/eval_lint_fixture.py` for the common mini-wiki runner. Parser coverage is split into `parse-primitives`, `repo-paths`, and `parse-callers`. Run one named suite while developing, then run the full profile before finishing.

## Wrapper Surface Contract

`.agents/skills/wiki-*/SKILL.md` are generated thin pointers. `scripts/wiki-wrapper-contract.json` is their sole authority, and canonical procedure stays in `workflows/`. To change a wrapper, edit the manifest, run `scripts/wiki-run python3 scripts/render_wiki_wrappers.py --render`, then `--check`. Never hand-edit a wrapper: any prose drift is a byte mismatch. The `wrapper-parity` suite owns the full list of enforced invariants, including name-set parity with the `README.md` table and the `AGENTS.md` `wrapper-names` block.

## Reliability Suites and Recovery Authority

The suite modules in `scripts/wiki_eval_*.py` own what each suite proves; `SUITES` in `scripts/wiki_eval.py` lists them. Full local `export` includes byte-and-mode-exact corpus restore and raw-closure round-trip verification. Portable `export` stops before local-corpus restore. Upload tests use fake remotes.

Cross-platform coverage requires separately recorded macOS and Linux runs. A portable profile on macOS does not prove Linux behavior. Record the actual Python version and any unrun platform.

## Policy-Constant Placement Contract

A chosen-policy value (a vocabulary, threshold, enum, or registry) that a script enforces and a workflow names may live as a named constant in that script rather than a governed JSON file. Default placement is the code constant while all of these hold: it is small enough to review in a diff, exactly one script owns it, the owning workflow file names it, and eval or Tier-1 coverage exercises it.

Migrate it to a governed `scripts/*.json` file when any one of these fires:

1. Routine maintenance extends the value, so agents edit it as data (the `scripts/home-records.json` precedent).
2. A second script needs the same value.
3. Governed data such as `scripts/lint-adjudications.json` must validate against it.
4. Growth makes review, ownership, or extension materially better as JSON than as a named constant.

A migration keeps the shape of the existing registries: a `description` field naming the purpose and owning workflow, Tier-1 validation of the config shape, existing eval coverage preserved against the new source, and doc pointers updated. When a vocabulary migrates to JSON, docs point at the file rather than re-enumerating it; deliberate duplication for authoring convenience requires a parity marker (see the Schema Doc Parity Contract). Record the migration in `wiki/log.md` with the trigger that fired.

Current capture admission values live in `scripts/capture-policy.json`. The approval ledger's schema header is frozen as exact bytes: `FROZEN_LEGACY_PREFIX` in `scripts/capture_ledger.py` owns its line count, byte length, and SHA-256, and `validate_capture_ledger_text` is the single entry point the CLI and the gate share. Any change to those header bytes, and any legacy `capture_approval` or `synthesis_approval` record appended after the frozen prefix, fails validation. Modern `capture_application` records keep strict schema validation. A future change to admission meaning needs an explicit record compatibility plan, not an unversioned policy edit.

## Schema Doc Parity Contract

`scripts/entity-catalog.json` owns entity folders, types, and catalog guidance. `scripts/schema-vocabularies.json` owns frontmatter vocabularies and related-page labels. `scripts/wiki-run python3 scripts/check_schema_doc_parity.py` enforces the docs that mirror them. A document may explain current vocabulary values, but it must name the JSON file as the authority. Do not add a second Python-owned list or a new parity marker for those values.

## Operational Document Reachability Contract

`scripts/document-reachability.json` declares graph roots, operational directories, exclusions, and intentional standalone documents. `scripts/check_document_reachability.py` follows local Markdown links and fails on missing targets or operational documents that no declared route reaches. Change the manifest only when routing scope changes; do not register obsolete material as standalone merely to silence the check.

## Steps

1. From the repo root, run:

   ```bash
   scripts/wiki-run python3 scripts/wiki_eval.py
   ```

2. For a clean-checkout portability check, also run `scripts/wiki-run python3 scripts/wiki_eval.py --profile portable`.
3. If it fails, inspect only the failing suite and make the narrowest fix.
4. Re-run `scripts/wiki-run python3 scripts/wiki_eval.py` until it passes or a blocker is clear.
5. Run `git diff --check` before finishing when files changed.

## Failure -> Eval Escalation

When a real tool or workflow failure repeats, has high blast radius, or could silently regress, add the smallest eval fixture that would have caught it. Do not add evals for one-off judgment calls or prose taste. The eval must fail before the fix and pass after the fix; otherwise leave it as a known limitation rather than adding hollow coverage.

## Report

Report whether `wiki_eval.py` passed, which suite failed if any, what was fixed, and whether `git diff --check` passed when relevant.
