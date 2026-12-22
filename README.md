# Wiki

A clonable, human-readable and agent-readable knowledge base built on the [Karpathy LLM-wiki pattern](https://gist.github.com/karpathy/442a6bf555914893e9891c11519de94f) and structured as an Interpretable Context Methodology (ICM) Knowledge Bundle.

## Start Here

- **[Domain Homepage (`wiki/overview.md`)](wiki/overview.md)** — browse compiled knowledge by subject (customize as your wiki grows).
- **[All Pages](wiki/index.md)** · **[Glossary](wiki/glossary.md)** (per-shelf `_index.md` directories appear automatically as shelves are populated)
- **[Shared Assets](_shared/README.md)** · **[Wiki Status](wiki/_maintenance/status.md)** · **[Domain Config](wiki/_maintenance/domain.md)** · **[Contradictions](wiki/_maintenance/contradictions.md)** · **[Missing Evidence](wiki/_maintenance/sourcing-queue.md)** · **[Activity Log](wiki/_maintenance/log.md)**

## Everyday Folders

| Folder | Purpose |
|---|---|
| `wiki/` | Compiled knowledge (`overview.md`, `glossary.md`, `index.md`, on-demand entity shelves with `_index.md`, plus `_maintenance/`) |
| [`_shared/`](_shared/README.md) | Tracked reusable assets (visuals, voice, design, resources — created on demand) |
| `raw/` | Immutable local source originals (gitignored; buckets in [`_meta/raw-buckets.json`](_meta/raw-buckets.json)) |
| `deliverables/` | Finished one-off outputs included in off-device backups |

Everything else (`AGENTS.md`, `workflows/`, `_meta/`, `_templates/`, `_tools/`) is supporting infrastructure.

## Getting Started

1. Clone the repo and enable local hooks once per clone: `git config core.hooksPath _tools/hooks` (requires Python 3.13+, `rg`, plus `ruff` and `mypy` or `uv`/`uvx` for pushes).
2. Point any file-reading agent at [`AGENTS.md`](AGENTS.md) and say `setup` (or invoke `/wiki-setup`) to fill in [`wiki/_maintenance/domain.md`](wiki/_maintenance/domain.md) and optionally connect GitHub and a private backup.
3. Drop a source under a bucket in [`_meta/raw-buckets.json`](_meta/raw-buckets.json) and say `ingest`, or ask questions directly (`/wiki-ask`).
4. Once a real page answers a user question, [set up the search benchmark](workflows/maintain.md#evals) with that question and the page you verified. Keep the empty template free of sample queries.

### Agent Clone Prompt

Copy this into your coding agent to spin up a new wiki from this template:

```text
Download https://github.com/mattdweigand-sketch/wiki-template locally as a new wiki folder.

Ask me where to put it and what to name the folder. Then clone the repo, enter it, run `git config core.hooksPath _tools/hooks`, and read AGENTS.md.

Confirm that `_tools/wiki-run python3 --version` resolves Python 3.13+ and that `rg` is available.

Run setup. Ask me for the context name, scope, and example questions, then update only those placeholders in wiki/_maintenance/domain.md. Offer optional help connecting my own GitHub repository and a private off-device backup. Keep connection details and credentials out of tracked files. Report the changed files and validation results; do not create the commit.
```

## Workflow Shortcuts

Repo-local skills under `.agents/skills/` route directly to [`workflows/`](workflows/):

- `/wiki-setup` — configure `wiki/_maintenance/domain.md` and optional GitHub / backup remotes
- `/wiki-ask` / `/wiki-research` — fast compiled-page Q&A or explicit claim-verified research
- `/wiki-ingest` / `/wiki-capture` / `/wiki-promote` — ingest `raw/` sources, record decisions/experiences, or route artifacts
- `/wiki-lint` / `/wiki-synthesize` / `/wiki-eval` / `/wiki-export` — verify integrity, distill corpus themes, run evals, or export encrypted-destination backups

System architecture, guardrails, customization notes, CI, and credits live in [`_meta/design-notes.md`](_meta/design-notes.md).
