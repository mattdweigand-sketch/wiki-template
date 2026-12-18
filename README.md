# Wiki

A clonable, agent-readable wiki template for organization, project, or personal context, built on the [Karpathy LLM-wiki pattern](https://gist.github.com/karpathy/442a6bf555914893e9891c11519de94f) and structured as an Interpretable Context Methodology (ICM) Knowledge Bundle.

Source documents go into `raw/`. An agent reads them and builds a structured, interlinked wiki in `wiki/`. Downstream agents read that wiki to ground their reasoning.

---

## Why This Exists

Most AI stacks repeatedly retrieve and reassemble context. Prior organization and interpretation rarely carry forward.

This wiki compiles stable, source-backed meaning so future work starts from an organized map instead of cold. Ordinary questions use targeted compiled-page reads under [the ask workflow](workflows/ask.md). Explicit `wiki-research` adds claim-level checks against the selected evidence closure, including raw sources. Compounding means reusing prior organization and interpretation, not eliminating verification.

---

## Getting Started

The deterministic tooling targets Python 3.13+ (enforced via `_tools/wiki-run`), with `ripgrep` (`rg`) for stale-text sweeps, plus `ruff` and `mypy` (or `uv`/`uvx`) when `_tools/hooks/pre-push` is enabled. Backup export, verification, and restore work anywhere Python 3.13+ is available.

1. Clone the repo and enable repository hooks once per clone with `git config core.hooksPath _tools/hooks`.
2. Point a supported agent at the repo. Start at `AGENTS.md`, read `wiki/domain.md`, and follow the routed workflow in `workflows/`. For Claude Code, use v2.1.281 or later with its built-in `agents-md` plugin enabled so `AGENTS.md` loads directly.
3. Say `setup` or invoke `wiki-setup`. The workflow opens [`wiki/domain.md`](wiki/domain.md), asks for the context name, scope, and example questions, then offers optional help connecting GitHub and a private backup.
4. Drop a source under a bucket registered in [`_meta/raw-buckets.json`](_meta/raw-buckets.json) and say "ingest", or ask questions in plain language.

## Agent Clone Prompt

Copy this into your coding agent to download a local wiki from this template:

```text
Download https://github.com/mattdweigand-sketch/wiki-template locally as a new wiki folder.

Ask me where to put it and what to name the folder. Then clone the repo, enter it, run `git config core.hooksPath _tools/hooks`, and read AGENTS.md.

Confirm that `_tools/wiki-run python3 --version` resolves Python 3.13+ and that `rg` is available.

Run setup. Ask me for the context name, scope, and example questions, then update only those placeholders in wiki/domain.md. Offer optional help connecting my own GitHub repository and a private off-device backup. Keep connection details and credentials out of tracked files. Report the changed files and validation results; do not create the commit.
```

Repo-local skills under `.agents/skills/` expose ten workflow shortcuts. Agents without skill discovery reach the same workflows directly from `AGENTS.md`.

| Command | Use it to |
|---|---|
| `/wiki-setup` | Configure `wiki/domain.md`, then optionally connect GitHub and a private backup. |
| `/wiki-ask` | Optional shortcut to the wiki's default answer contract. |
| `/wiki-research` | Run manually invoked claim-level research against selected pages and their evidence closure. |
| `/wiki-ingest` | Turn a raw source into durable wiki pages. |
| `/wiki-capture` | Record first-person context, usually a decision or lived experience. |
| `/wiki-promote` | Route a useful artifact into the wiki, or decide not to save it. |
| `/wiki-lint` | Run deterministic checks, judgment candidates, compiled-page recompile review candidates, and evidence review. |
| `/wiki-eval` | Verify that the wiki tools and guardrails still work. |
| `/wiki-synthesize` | Surface corpus distillation candidates for review and approved promotion. |
| `/wiki-export` | Build, verify, and optionally upload a complete private backup of the wiki, including raw sources. |

Ask questions in plain language. Answers stay in chat unless the user asks to save them. Creating an analysis then follows the analysis-capture criteria and exact approval gate.

Compiled-page recompile review is part of `/wiki-lint`; there is no separate `/wiki-recompile` command. Lint surfaces candidates for review, then a maintainer decides no change, small update, recompile, contradiction, or false positive.

---

## How It Works

The wiki runs one loop: preserve the evidence, turn it into pages, build durable knowledge on those pages, connect them, then check the result.

1. **Preserve the evidence.** Original files, notes, transcripts, and exported source files live in `raw/`. Once added, they are read-only. Raw bytes stay local and Git ignores them; `_tools/wiki_provenance.py register` tracks their exact paths, sizes, hashes, and matching source pages.
2. **Turn sources into wiki pages.** Each important source gets a page in `wiki/sources/`. Other pages cite those source pages instead of relying on loose files, memory, or uncaptured links.
3. **Build durable knowledge.** Wiki pages capture the domain using a governed entity catalog (`_meta/entity-catalog.json`), starting with four universal core types (`analyses`, `concepts`, `decisions`, `sources`) and growing with domain-specific types as the wiki builds. Pages use a shared schema, citations, and a `confidence` value of `high`, `medium`, `low`, or `contested`, so agents know how far to trust each claim. Entity folders are created on demand when their first page is written.
4. **Connect related context.** Pages link to each other with `[[wiki-links]]`. Agents curate meaningful outgoing links; `_tools/wiki_lookup.py backlinks <slug>` serves live inbound links from the SQLite index, and `_tools/wiki_ops.py sync` synchronizes `wiki/index.md` in one pass.
5. **Check and protect the corpus.** A layer of automated checks, pre-push guards, and approval gates guards the result. The next section lists them.

---

## What Keeps It Reliable

The main checks and guardrails that protect the corpus:

| Mechanism | Purpose |
|---|---|
| Ready clone and CI | Clean-slate `wiki/` (zero empty entity folders), four universal core types, and neutral raw buckets ship with the clone. GitHub Actions runs portable checks on Python 3.13. |
| Route-first workflows | Point agents from `AGENTS.md` directly to flat task contracts in `workflows/`, with SQLite FTS5 search via `_tools/wiki_lookup.py` (`query`, `glossary`, `backlinks`) and bidirectional alias expansion (`_meta/aliases.json`). |
| Sourcing queue & contradictions | `wiki/sourcing-queue.md` tracks evidence gaps; `wiki/contradictions.md` records conflicts instead of overwriting contested claims. |
| Three-tier lint | `_tools/lint.py` runs single-pass Tier-1 structural gates (with full-hash raw provenance verification) and Tier-2 ranked review signals (quote mismatches, orphans, unconsumed sources, bloated entities >18 KB, volatile glossary terms, outcome reviews due, and compiled-page recompile candidates). |
| Freshness and stale-text sweep | Authority metadata identifies where live status lives; when an ingest changes an established fact, sweep stale wording with `rg -n -i` across `wiki/` and log it via `_tools/wiki_ops.py log-append`. |
| Evidence review | Full `/wiki-lint` and explicit `/wiki-research` run sampled or exact-page citation checks through `_tools/wiki_evidence.py` with a hidden plant and independent verifiers. |
| Raw provenance | `wiki/_state/raw-artifacts.json` (written via `_tools/wiki_provenance.py register`) binds each local raw file to one source page, size, hash, and capture date across live, staged, CI history, and restored views. |
| Approval gate | New `wiki/analyses/` pages, artifact promotions, and synthesis promotions show the exact proposed diff/content in chat and wait for explicit `approve` before writing; Git commit history is the audit log. |
| Atomic file updates | Log rotation, index rebuilds, deterministic `log-append`/`register` writes, and metadata writes use same-directory temp-file `os.replace` via `_tools/_fs.py`. |
| Verified backup and restore | `_tools/backup.py` (`export`, `verify`, `restore`, `status`) validates Tier-1 lint and raw provenance before building `tmp/wiki-export.zip` with a v4 manifest binding file/directory modes and SHA-256s (excluding gitignored `tmp/` scratch/caches and refusing disallowed files like `.env`), verifies before extraction, lints the staged tree, and installs into an absent destination. |
| Skill wrapper verification | `_tools/lint.py` verifies frontmatter and workflow targets on `.agents/skills/wiki-*/SKILL.md` alongside Markdown links and `#anchor` fragments. |
| Live evals and push guard | `_tools/wiki_eval.py` runs parallelized `unittest` suites under `_tools/evals/` (including full-hash Tier-1 lint and `lookup` tests), enforced on push by `_tools/hooks/pre-push` alongside `ruff`, `mypy`, and provenance history checks (and mirrored by GitHub CI). |

The authoritative eval-suite enumeration is the `SUITES` registry in `_tools/wiki_eval.py`; for per-task operation, use [`workflows/`](workflows/).

---

## Repo Structure

```text
<wiki-root>/
|-- AGENTS.md                  # Layer-0 agent entry catalog and sole root task router
|-- README.md                  # Human onboarding and architecture guide
|
|-- .agents/skills/            # Repo-local shortcut skill wrappers
|-- .github/workflows/         # Optional Python 3.13 portable CI
|
|-- _meta/                     # Factory references, schemas, and static governance contracts
|   |-- schema.md              # Frontmatter, citations, cross-referencing, approval gate contract
|   |-- design-notes.md        # Rationale for structural choices
|   `-- *.json                 # Static factory schemas, raw buckets, vocabularies, aliases
|
|-- _templates/                # Factory copy-ready authoring stamps (entity.md, source.md)
|
|-- _tools/                    # Pure deterministic executables (zero corpus state)
|   |-- wiki-run               # Checked Python 3.13+ launcher
|   |-- *.py                   # Lookup (FTS5), ops, provenance, lint, evidence, backup
|   |-- hooks/                 # Git pre-commit and pre-push hooks
|   `-- evals/                 # Parallel evaluation suites
|
|-- workflows/                 # Flat vendor-neutral workflow contracts
|   |-- ask.md                 # Ordinary questions & analysis capture
|   |-- research.md            # Explicit claim-verified research
|   |-- ingest.md              # Raw source -> wiki pages + transcript rules
|   |-- capture.md             # Decision or lived experience capture
|   |-- lint.md                # Deterministic, judgment, and claim-evidence checks
|   |-- maintain.md            # Promote, synthesize, export, review, rotate, queue, evals, audit
|   |-- setup.md               # Initial domain setup for a fresh clone
|   `-- connect.md             # Optional GitHub & private off-device backup setup
|
|-- raw/                       # Local-only immutable source artifacts
|-- deliverables/              # Gitignored one-off outputs built from wiki content
`-- wiki/                      # Product: maintained knowledge bundle
    |-- domain.md              # Context-owner configuration
    |-- index.md               # Master catalog
    |-- overview.md            # Big-picture synthesis
    |-- primer.md              # Question-shape entry map
    |-- glossary.md            # Canonical terminology
    |-- log.md                 # Chronological activity log (oldest-first append)
    |-- sourcing-queue.md      # Knowledge gaps
    |-- contradictions.md      # Open and resolved contradictions
    |-- synthesis.md           # Synthesis ledger and run history
    |-- _state/                # Tracked corpus ledgers (raw-artifacts, lint-adjudications)
    |-- _archive/              # Tracked rotated wiki logs; never a live workflow route
    `-- <entity folders>/      # Created on demand from _meta/entity-catalog.json (starts with analyses, concepts, decisions, sources)
```

*(Runtime scratch, SQLite search index, and local backup receipts use gitignored `tmp/`, created on demand.)*

---

## Customization

A fresh clone is ready to use with a clean slate. Run `wiki-setup`, or edit [`wiki/domain.md`](wiki/domain.md) directly, to name the context, describe its scope, and list the questions it should answer. Setup can then hand off to optional GitHub and private-backup connection without storing connection details in the wiki. Entity folders are created on demand as pages are added, and new domain-specific entity types can be registered in [`_meta/entity-catalog.json`](_meta/entity-catalog.json) (alongside `AGENTS.md`) as the wiki grows. Add domain synonym/shorthand groups to [`_meta/aliases.json`](_meta/aliases.json) to improve FTS5 recall.

If the raw taxonomy does not fit, update [`_meta/raw-buckets.json`](_meta/raw-buckets.json) and the tracked bucket placeholders together.

---

## Credits

- Pattern by [Andrej Karpathy](https://gist.github.com/karpathy/442a6bf555914893e9891c11519de94f)
- Reference implementation by [Balu Kosuri](https://github.com/balukosuri/llm-wiki-karpathy)
