# Wiki

A clonable, agent-readable wiki template for organization, project, or personal context, built on the [Karpathy LLM-wiki pattern](https://gist.github.com/karpathy/442a6bf555914893e9891c11519de94f) and structured as an Interpretable Context Methodology (ICM) Knowledge Bundle.

Source documents go into `raw/`. An agent reads them and builds a structured, interlinked wiki in `wiki/`. Downstream agents read that wiki to ground their reasoning.

---

## Why This Exists

Most AI stacks repeatedly retrieve and reassemble context. Prior organization and interpretation rarely carry forward.

This wiki compiles stable, source-backed meaning so future work starts from an organized map instead of cold. Ordinary questions use targeted compiled-page reads under [the research contract](workflows/research/CONTEXT.md). Explicit `wiki-research` adds claim-level checks against the selected evidence closure, including raw sources. Compounding means reusing prior organization and interpretation, not eliminating verification.

---

## Getting Started

The deterministic tooling targets Python 3.13 (enforced via `_tools/wiki-run`) and `ripgrep` (`rg`). Backup verification works anywhere those requirements are met. Atomic restore requires macOS or Linux because it uses the operating system's no-replace directory rename.

1. Clone the repo and enable repository hooks once per clone with `git config core.hooksPath _tools/hooks`.
2. Point a supported agent at the repo. Start at `AGENTS.md`, read `wiki/domain.md`, and follow the routed workflow in `workflows/`. For Claude Code, use v2.1.281 or later with its built-in `agents-md` plugin enabled so `AGENTS.md` loads directly.
3. Say `setup` or invoke `wiki-setup`. The workflow opens [`wiki/domain.md`](wiki/domain.md), asks for the context name, scope, and example questions, then offers optional help connecting GitHub and a private backup.
4. Drop a source under a bucket registered in [`_meta/raw-buckets.json`](_meta/raw-buckets.json) and say "ingest", or ask questions in plain language.

## Agent Clone Prompt

Copy this into your coding agent to download a local wiki from this template:

```text
Download https://github.com/mattdweigand-sketch/wiki-template locally as a new wiki folder.

Ask me where to put it and what to name the folder. Then clone the repo, enter it, run `git config core.hooksPath _tools/hooks`, and read AGENTS.md.

Confirm that `_tools/wiki-run python3 --version` resolves Python 3.13 and that `rg` is available.

Run setup. Ask me for the context name, scope, and example questions, then update only those placeholders in wiki/domain.md. Offer optional help connecting my own GitHub repository and a private off-device backup. Keep connection details and credentials out of tracked files. Report the changed files and validation results; do not create the commit.
```

Repo-local skills under `.agents/skills/` expose ten workflow shortcuts. Agents without skill discovery reach the same workflows directly from `AGENTS.md`.

| Command | Use it to |
|---|---|
| `/wiki-setup` | Configure `wiki/domain.md`, then optionally connect GitHub and a private backup. |
| `/wiki-ask` | Optional shortcut to the research workspace's default answer contract. |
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

1. **Preserve the evidence.** Original files, notes, transcripts, and exported source files live in `raw/`. Once added, they are read-only. Raw bytes stay local and Git ignores them; Git tracks their exact paths, sizes, hashes, and matching source pages.
2. **Turn sources into wiki pages.** Each important source gets a page in `wiki/sources/`. Other pages cite those source pages instead of relying on loose files, memory, or uncaptured links.
3. **Build durable knowledge.** Wiki pages capture the domain using a governed entity catalog (`_meta/entity-catalog.json`), starting with four universal core types (`analyses`, `concepts`, `decisions`, `sources`) and growing with domain-specific types as the wiki builds. Pages use a shared schema, citations, and a `confidence` value of `high`, `medium`, `low`, or `contested`, so agents know how far to trust each claim. Entity folders are created on demand when their first page is written.
4. **Connect related context.** Pages link to each other with `[[wiki-links]]`. Agents choose meaningful outgoing links; `_tools/rebuild_referenced_by.py` rebuilds incoming `## Referenced by` lists and `_tools/rebuild_index.py` synchronizes `wiki/index.md`.
5. **Check and protect the corpus.** A layer of automated checks, commit proofs, and approval gates guards the result. The next section lists them.

---

## What Keeps It Reliable

The main checks and guardrails that protect the corpus:

| Mechanism | Purpose |
|---|---|
| Ready clone and CI | Clean-slate `wiki/` (zero empty entity folders), four universal core types, and neutral raw buckets ship with the clone. GitHub Actions runs portable checks on Python 3.13. |
| Route-first workflows | Point agents from `AGENTS.md` through `wiki/domain.md` directly to the right workflow, with bounded lookup via `_tools/wiki_lookup.py` (`index`, `content`, `glossary`). |
| Sourcing queue & contradictions | `wiki/sourcing-queue.md` tracks evidence gaps; `wiki/contradictions.md` records conflicts instead of overwriting contested claims. |
| Three-tier lint | `_tools/lint.py` runs single-pass Tier-1 structural gates and Tier-2 ranked review signals (missing cross-links, unconsumed sources, volatile glossary terms, outcome reviews due, and compiled-page recompile candidates). |
| Freshness and stale-text proof | Authority metadata identifies where live status lives, and ingests that change established facts record structured `_tools/stale_text_sweep.py` proof. |
| Evidence review | Full `/wiki-lint` and explicit `/wiki-research` run sampled or exact-page citation checks through `_tools/wiki_evidence.py` with a hidden plant and independent verifiers. |
| Raw provenance | `wiki/_state/raw-artifacts.json` binds each local raw file to one source page, size, hash, and capture date across live, staged, CI history, and restored views. |
| Approval gate and ledger | `_tools/capture_gate.py` previews exact staged postimages before filing analyses, applying artifact promotions, or promoting synthesis, and installs targets plus `wiki/_state/capture-runs.jsonl` in one lock-guarded atomic batch. |
| Atomic file updates | Log rotation, index rebuilds, backlink rebuilds, and approved applications use `O_NOFOLLOW` temp-file replacements and rollback-capable batches in `_tools/_durable_files.py`. |
| Verified backup and restore | `tmp/wiki-export.zip` binds every file, hash, and file/directory mode in a v3 manifest. `_tools/restore_wiki.py` verifies before extraction, checks the staged tree, and installs only into an absent destination. |
| Generated wrapper parity | `_meta/wiki-wrapper-contract.json` renders `.agents/skills/wiki-*/SKILL.md` deterministically and enforces shortcut parity across `AGENTS.md` and `README.md`. |
| Live evals and push proof | `_tools/wiki_eval.py` runs parallelized `unittest` suites under `_tools/evals/` and records commit-bound proof via `_tools/test_proof.py`, enforced before push by `_tools/hooks/pre-push`. |

The authoritative eval-suite enumeration is the `SUITES` registry in `_tools/wiki_eval.py`; for per-task operation, use [`workflows/`](workflows/).

---

## Repo Structure

```text
<wiki-root>/
|-- AGENTS.md                  # Layer-0 agent entry catalog and sole root task router
|-- README.md                  # Human onboarding and architecture guide
|
|-- .agents/skills/            # Repo-local generated shortcut skill wrappers
|-- .github/workflows/         # Optional Python 3.13 portable CI
|
|-- _meta/                     # Factory references, schemas, and static governance contracts
|   |-- schema.md              # Entity types and page templates
|   |-- references.md          # Cross-referencing rules, loading model, boundaries
|   |-- design-notes.md        # Rationale for structural choices
|   `-- *.json                 # Static factory schemas, policies, and manifests
|
|-- _tools/                    # Pure deterministic executables (zero corpus state)
|   |-- wiki-run               # Checked Python 3.13 launcher
|   |-- *.py                   # Gates, lint, export/restore, index/link helpers
|   |-- hooks/                 # Git pre-commit and pre-push hooks
|   `-- evals/                 # Parallel evaluation suites and fixtures
|
|-- workflows/                 # Vendor-neutral workflow contracts
|   |-- ingest/                # raw source -> wiki pages
|   |-- research/              # question -> answer
|   `-- maintenance/           # setup, connect, lint, eval, capture, promote, synthesize, review, rotate, export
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
    |-- _state/                # Tracked corpus ledgers (raw-artifacts, capture-runs, adjudications, owners)
    |-- _archive/              # Tracked rotated wiki logs; never a live workflow route
    `-- <entity folders>/      # Created on demand from _meta/entity-catalog.json (starts with analyses, concepts, decisions, sources)
```

*(Runtime scratch, staging files, locks, and local backup receipts use gitignored `tmp/`, created on demand.)*

---

## Customization

A fresh clone is ready to use with a clean slate. Run `wiki-setup`, or edit [`wiki/domain.md`](wiki/domain.md) directly, to name the context, describe its scope, and list the questions it should answer. Setup can then hand off to optional GitHub and private-backup connection without storing connection details in the wiki. Entity folders are created on demand as pages are added, and new domain-specific entity types can be registered in [`_meta/entity-catalog.json`](_meta/entity-catalog.json) (alongside `_meta/schema.md` and `AGENTS.md`) as the wiki grows.

If the raw taxonomy does not fit, update [`_meta/raw-buckets.json`](_meta/raw-buckets.json) and the tracked bucket placeholders together.

---

## Credits

- Pattern by [Andrej Karpathy](https://gist.github.com/karpathy/442a6bf555914893e9891c11519de94f)
- Reference implementation by [Balu Kosuri](https://github.com/balukosuri/llm-wiki-karpathy)
