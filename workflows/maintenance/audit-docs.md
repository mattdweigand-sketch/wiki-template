# Audit Governance Documents

Use this workflow to review the root operating documents, workflow routers, or all `CONTEXT.md` files for duplication, stale instructions, dead paths, and drift from live behavior. An audit request is read-only unless the user explicitly asks to apply fixes.

## Load / Skip

- **Load:** the named documents; `AGENTS.md`, root `CONTEXT.md`, and the routed workspace `CONTEXT.md`; every repo `CONTEXT.md` when the request asks for router-wide coverage; and only the scripts, workflow files, registries, or live paths needed to verify a concrete claim.
- **Skip:** wiki entity pages, raw sources, and unrelated workflows unless a document claim cannot be verified without them.

## Steps

1. Record snapshot identity before inspecting content. When `.git/` metadata is available, record the Git revision and `git status --short`. When reviewing an archive or extracted tree, record the archive filename and SHA-256 instead. State the identity limitation explicitly: an extracted tree cannot prove its claimed commit or clean-worktree state unless separately verified.
2. Inventory the requested documents and every `CONTEXT.md` in scope with `rg --files`; do not assume the router list is complete.
3. Check each operational claim against its live authority: file tree and tracked paths for structure, workspace routers for task ownership, script constants or docstrings for executable behavior, and routed workflow Load / Skip lists for context boundaries.
4. Classify findings as incorrect, stale, dead, duplicative-but-aligned, ambiguous, or verified-current. Report file-and-line evidence and distinguish current defects from future drift risks.
5. Run `scripts/wiki-run python3 scripts/wiki_prompt_artifacts.py status`. A model or harness change triggers this review even when the date clock is still fresh. The registry is a review reminder inventory. For each collection in scope, inspect its owner, reason, actual use evidence, and removal test. Dates prove neither usefulness nor model quality. Change `last_reviewed` only after reviewing the collection. Preserve `last_useful` unless concrete use supports an update; passing validators alone does not.
6. For an audit-only request, stop after the report. Do not edit files, run write workflows, append to `wiki/log.md`, or create a deliverable.
7. When the user explicitly asks to apply the findings, write a bounded implementation spec, edit only the approved surfaces, and record changed operating rules in `wiki/log.md`. Workflow and documentation updates do not use `capture_gate.py` unless they also cross one of the three approval boundaries in `AGENTS.md`.
8. Verify proportionately: run `scripts/wiki-run python3 scripts/check_document_reachability.py`, `scripts/wiki-run python3 scripts/check_schema_doc_parity.py`, `scripts/wiki-run python3 scripts/render_wiki_wrappers.py --check`, `scripts/wiki-run python3 scripts/wiki_prompt_artifacts.py check`, `scripts/wiki-run python3 scripts/lint.py --tier1`, and `git diff --check`. Run the full eval suite when scripts, wrappers, or enforced contracts changed.
9. Re-check `git status --short` when Git metadata is available and report any unrelated or concurrent changes separately. For an extracted tree, repeat the archive identity and do not claim that a Git worktree remained clean.

## Report

Lead with findings ordered by impact. Separate present defects from future drift risks and cite file-and-line evidence. Do not carry unrelated CI state, prior handoff claims, or conclusions from another snapshot into the report. Use these exact report fields so the audit result remains comparable:

```text
Snapshot identity: <Git revision and status, or archive filename and SHA-256>
Scope: <documents and live authorities inspected>
Findings: <ordered present defects, then future drift risks>
Verification: <commands/checks and outcomes>
Limitations: <identity, environment, and coverage limits>
Files changed: none
```

For an audit-only request, `Files changed` must be `none`.
