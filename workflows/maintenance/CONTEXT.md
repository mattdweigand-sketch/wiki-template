# Maintenance Workspace

Initial domain setup, optional repository and backup connection, wiki hygiene, tooling evals, artifact promotion, first-person capture, corpus synthesis, and export. Load this router, then open only the one task file the work calls for. Do not pull every task file into context. `wiki-setup` and `wiki-capture` are shortcuts for tasks in this workspace, not separate workflows.

Wrapper-surface maintenance is tooling eval work. If the task concerns `.agents/skills/` or `scripts/render_wiki_wrappers.py`, open [`eval.md`](eval.md).

The approval gate covers exactly three boundaries (canonical statement: [Approval gate](../../AGENTS.md#approval-gate)); of the tasks below, only artifact promotion and synthesis promotion cross it.

## Route Table

| Task | Open |
|---|---|
| Configure a fresh clone's domain | [`setup.md`](setup.md) |
| Connect GitHub or a private backup destination | [`connect.md`](connect.md) |
| Audit root documents, workflow routing, or `CONTEXT.md` files for drift | [`audit-docs.md`](audit-docs.md) |
| Lint the wiki | [`lint.md`](lint.md) |
| Rotate `wiki/log.md` when `log_rotation_due` fires | [`rotate-log.md`](rotate-log.md) |
| Run the wiki tooling evals, including wrapper parity | [`eval.md`](eval.md) |
| Promote an artifact | [`artifact-promotion.md`](artifact-promotion.md) |
| Capture a decision or an experience | [`capture.md`](capture.md) |
| Refresh the sourcing queue | [`refresh-sourcing-queue.md`](refresh-sourcing-queue.md) |
| Synthesize the corpus | [`synthesize.md`](synthesize.md) |
| Grade dated predictions/decisions against outcomes | [`review.md`](review.md) |
| Export a complete private backup of the corpus | [`export.md`](export.md) |

Each task file opens with its own Load / Skip list — follow it instead of pulling the whole wiki into context.
