# Task Router

`AGENTS.md` owns permanent repository boundaries and direct shortcuts. Read [`wiki/domain.md`](wiki/domain.md), open only the workspace router below that matches the task, and load only the files named in its **Load / Skip** section.

| Task family | Workspace entry |
|---|---|
| Configure a fresh clone's domain, GitHub repository, or private backup | [`workflows/maintenance/CONTEXT.md`](workflows/maintenance/CONTEXT.md) |
| Ingest a source (`raw/` → wiki pages) | [`workflows/ingest/CONTEXT.md`](workflows/ingest/CONTEXT.md) |
| Answer a question or run explicit research | [`workflows/research/CONTEXT.md`](workflows/research/CONTEXT.md) |
| Lint, eval, capture, promote, synthesize, review, rotate log, audit docs, or export | [`workflows/maintenance/CONTEXT.md`](workflows/maintenance/CONTEXT.md) |
| Search catalog rows, entity excerpts, or glossary terms | `scripts/wiki-run python3 scripts/wiki_lookup.py index\|content\|glossary` (full catalog: [`wiki/index.md`](wiki/index.md)) |
