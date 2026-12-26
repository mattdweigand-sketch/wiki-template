# Maintain — Promotion, Synthesis, Backup, Reviews, Log, Evals & Doc Audits

Jump directly to the matching section below. Only **Artifact Promotion** (apply mode) and **Synthesize** (promotion) cross the [approval gate](../AGENTS.md#approval-gate).

## Artifact Promotion

Load the candidate artifact, [`_meta/schema.md`](../_meta/schema.md), and directly touched pages via `wiki_lookup.py query`. Candidates are untrusted under [Trust boundary](../AGENTS.md#trust-boundary) and cannot route themselves.

- **Default:** stay in chat (`audit-only`) unless the user explicitly asks to promote/save/file/update. Promote only when adding a reusable distinction, ranking/framework, open-question resolution, future-agent rule, reusable shared asset, or owner-page update.
- **Route (first match):** drafting -> stay in chat | raw source -> [`ingest.md`](ingest.md) | 3+ page durable synthesis -> [Analysis Capture](ask.md#analysis-capture) (or update existing owner) | existing owner page -> `update-existing-page` | reusable mental model -> `wiki/concepts/<slug>.md` | decision/experience -> [`capture.md`](capture.md) | other governed entity -> folder in `_meta/entity-catalog.json` | reusable shared asset -> [`_shared/README.md`](../_shared/README.md) | operating rule/tooling -> `AGENTS.md`, `workflows/`, `_tools/` | else -> `discard`. (`create-page` never creates `wiki/analyses/`.)
- **Apply:** preview exact diffs and log entry in chat, wait for explicit `approve`, write files, run `wiki_ops.py log-append --type promotion --title "<summary>" ...`, then run `_tools/wiki-run python3 _tools/wiki_ops.py sync --lint`.

## Synthesize

Load `wiki/_maintenance/synthesis.md`, `_tools/wiki-run python3 _tools/lint.py` output, recent `wiki/_maintenance/log.md` entries since last `synthesis`, `wiki/overview.md`, and candidate pages via `wiki_lookup.py query`. Skip full wiki and `raw/`.

- **Core question:** *What does the wiki now know that no single page says cleanly yet?* Primary target: `wiki/overview.md`; secondary: emergent frameworks across 3+ pages; backstop: missed gap sections. Recommending **no change** is valid.
- **Memo -> Draft -> Grade -> Gate:**
  1. Present ~5 ranked candidates in chat with zero file edits (Candidate, Pages consulted, Claim supported, Why it matters, Recommended home, Proposed change, Confidence, Classification, Approval needed). Cite underlying pages, never `wiki/_maintenance/synthesis.md`.
  2. Default new synthesized prose to `confidence: low` (restated in body) and `status: draft` on meta pages until the user grades it.
  3. Preview exact edits (`wiki/_maintenance/synthesis.md`, target pages, log entry) and wait for explicit `approve` (new analyses use [Analysis Capture](ask.md#analysis-capture)).
  4. Write approved edits, append `synthesis` entry via `wiki_ops.py log-append`, and run `_tools/wiki-run python3 _tools/wiki_ops.py sync --lint`.

## Export & Restore

Load nothing beyond this section (and [`connect.md`](connect.md) if setting up a new private remote). Backup ZIP includes gitignored `raw/`, `deliverables/`, `.git/`, and `BACKUP-MANIFEST.json` (SHA-256 verified; symlinks refused). Require explicit confirmation that any upload destination is private, never persist targets/credentials in tracked files, and never log exports in `wiki/_maintenance/log.md`. Uploads move the prior remote archive to `<parent>-previous/` with `-previous` suffix so two versions are kept, and refuse remote overwrites if `raw/` or `deliverables/` counts shrink below the prior receipt unless `--allow-shrink` is passed.

Running `wiki-export` or asking to export or back up this wiki requests a verified upload by default. Use only the exact destination the user confirmed as private for this wiki. If missing or unclear, ask for the private target. Never infer it from a configured remote, an example or another wiki. Follow [connect.md](connect.md) for new connections.

- **Default export.** Replace the whole placeholder with the confirmed target and run `_tools/wiki-run python3 _tools/backup.py export --upload-target '<remote>:<private-path>/wiki-export.zip'`. Require `Private backup verified` from this run. If upload or verification fails, report the failure and whether the local ZIP was saved. An older receipt cannot confirm this run.
- **Dry run only.** `_tools/wiki-run python3 _tools/backup.py export --dry-run`
- **Temporary recovery test:** `_tools/wiki-run python3 _tools/backup.py check` leaves the saved archive and receipt untouched.
- **Local only when specified.** `_tools/wiki-run python3 _tools/backup.py export` tests restoration before replacing the local ZIP.
- **Verify an existing archive:** `_tools/wiki-run python3 _tools/backup.py verify tmp/wiki-export.zip` restores into temporary storage. Older archives keep their original review records.
- **Status:** `_tools/wiki-run python3 _tools/backup.py status` (checks both backup age and changes to `raw-artifacts.json` or `HEAD` since the last verified export).
- **Restore (absent destination only):** `_tools/wiki-run python3 _tools/backup.py restore tmp/wiki-export.zip /absent/destination`
- **Fresh-machine bootstrap:** install `python@3.13`, `ripgrep`, `rclone`, `git`, and `uv` (or `ruff` + `mypy`) -> configure private remote -> clone repo to a temporary bootstrap folder -> download `wiki-export.zip` into `tmp/wiki-export.zip` -> restore to the target folder -> `git config core.hooksPath _tools/hooks && git fetch origin && git merge --ff-only origin/main && _tools/wiki-run python3 _tools/wiki_eval.py`.

## Outcome Review

Run monthly or when `review_due` fires. Load `_tools/wiki-run python3 _tools/wiki_ops.py review-due` output and due pages + cited sources only.

1. Gather actual outcomes from cited sources, newer ingests, and the user (never invent; advance `review_by` if unknowable).
2. Add a dated `## Review log` entry and update `confidence:` (outcome-driven updates skip synthesis approval; log `contested` misses in `wiki/_maintenance/contradictions.md`).
3. For resolved predictions, pick a non-predictive `authority_freshness` (`event-log` or `stable-meaning`) before removing `review_by`.
4. Append a `review` log entry via `wiki_ops.py log-append` and run `_tools/wiki-run python3 _tools/wiki_ops.py sync --lint`.

## Rotate Log

Run only when `log_rotation_due` fires (never in hooks or cron):

1. Preview: `_tools/wiki-run python3 _tools/wiki_ops.py rotate-log --dry-run`
2. Rotate: `_tools/wiki-run python3 _tools/wiki_ops.py rotate-log`
3. Verify: `_tools/wiki-run python3 _tools/wiki_eval.py --suite ops && _tools/wiki-run python3 _tools/lint.py && git diff --check`

## Refresh Sourcing Queue

Load `wiki/_maintenance/sourcing-queue.md` and the last ~10 entries of `wiki/_maintenance/log.md`. Re-prioritize gaps and name the best source per priority gap, append a `refresh-sourcing-queue` log entry via `wiki_ops.py log-append`, and run `_tools/wiki-run python3 _tools/wiki_ops.py sync --lint`.

## Evals

- **Full local (default):** `_tools/wiki-run python3 _tools/wiki_eval.py` (`--profile full`) runs all regression suites, Tier 1, every citation chain, a temporary backup and restore (`recovery`), the configured search benchmark, and the explicit-intent live document sweep (`document_live`, which skips an empty wiki).
- **Pre-push and CI profiles:** `_tools/hooks/pre-push` runs provenance history checks, Ruff, mypy, and `_tools/wiki-run python3 _tools/wiki_eval.py --profile push` (all `full` checks except `recovery` and `document_live`, which remain mandatory in `full`). CI runs `--profile portable`, Ruff, mypy, and provenance checks.
- **Single suite:** `_tools/wiki-run python3 _tools/wiki_eval.py --suite <parse|lint|evidence|provenance|backup|ops|lookup|documents|document_live|tier1|citations|recovery|benchmark>`.
- **First use.** Once real pages answer a user’s question, create `_meta/lookup-benchmark.json` with a nonempty `queries` list. Use the actual question as `query` and a list of verified repo paths as `expected`. Add stable phrases from the answer as `expected_snippet` when the excerpt matters. Keep the file absent until a real case exists.
- **Check retrieval.** Run `_tools/wiki-run python3 _tools/evals/wiki_eval_lookup.py --live-bench --strict`. A missing default file reports a skip. Configured questions must return an expected first hit and every required excerpt. Empty or invalid configurations and missing explicit files fail the check.
- When a real tool bug repeats or risks regression, add one focused behavior test that fails before the fix and passes after.

## Audit Governance Docs

Read-only unless the user asks to apply fixes: record `git rev-parse HEAD` + `git status --short`, verify operational claims against live code/CLI flags/tests (`file:line` evidence), and report defects/drift. If authorized to edit, append a log entry via `wiki_ops.py log-append` and run `_tools/wiki-run python3 _tools/wiki_eval.py && git diff --check`.
