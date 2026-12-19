---
name: wiki-setup
description: Ask the initial domain questions, then offer optional GitHub and private-backup connection help.
---

# Domain Setup

Use this workflow for a fresh clone whose `wiki/_maintenance/domain.md` still contains placeholder values. The bare request `setup` routes here only in that state.

This workflow configures the wiki's subject. Domain edits do not configure Git, remotes, dependencies, raw buckets, entity folders, integrations, or infrastructure. After domain setup, it may offer an optional handoff to [`connect.md`](connect.md). That handoff has its own authority checks and is never required to use the wiki.

## Load / Skip

- **Load:** `wiki/_maintenance/domain.md`. Load `connect.md` only after the user accepts a connection handoff.
- **Skip:** entity pages, raw sources, indexes, logs, and unrelated workflows.

## Steps

1. Read `wiki/_maintenance/domain.md`. If none of its placeholder values remain, show the current domain values and ask what the user wants to change. Do not overwrite a configured domain from the bare request `setup`.
2. Ask only for values that are still missing. Ask one question at a time unless the user already supplied several answers:
   - What should this wiki be called? This can be an organization, project, or personal context name.
   - What should the wiki cover? Ask for a one-sentence scope.
   - What three to five questions should the wiki help answer?
3. Resolve unclear or overlapping answers before editing. This is not an approval-gate boundary.
4. Replace only the placeholder values for `org`, `domain`, and `example_queries`. Preserve every other field and the explanatory body. Keep the YAML valid and retain three to five example questions.
5. Run `_tools/wiki-run python3 _tools/lint.py --tier1` and `git diff --check`.
6. Report the values written, the changed file, and the validation results. Do not commit unless the user asks.
7. Ask whether the user wants help connecting this clone to their own GitHub repository. If yes, load `connect.md` and follow only its GitHub section.
8. Ask whether the user wants to configure a private off-device backup. If yes, load `connect.md` and follow only its backup section.
9. A declined or deferred connection must not block successful domain setup. Do not store repository URLs, backup targets, tokens, or credentials in `wiki/_maintenance/domain.md` or another tracked file.
