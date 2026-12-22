---
title: Activity Log
type: log
created: 2026-05-17
updated: 2026-12-22
---

# Activity Log

Append-only chronological history of work in this configured wiki. Append new entries at the bottom.

## [2026-12-18] maintenance | Ready-to-use template initialized

Clean-slate wiki template ready for customization. Configure [`domain.md`](domain.md) via `wiki-setup` or direct edits, then follow [`AGENTS.md`](../../AGENTS.md) and the routed workflows.

## [2026-12-18] maintenance | ICM navigation cleanup and wiki/_maintenance separation
Human navigation: Rewrote README.md as a concise front door and wiki/overview.md as a clickable starter domain homepage.
Structure & tooling: Grouped operational meta files under wiki/_maintenance/ (domain, primer, contradictions, sourcing-queue, synthesis, log); updated _tools/, workflows/, .agents/skills/, _meta/, and evals; added alphabetical wiki/index.md sorting, log-append/rotate-log frontmatter updated refresh, and clickable link validation for overview.md and primer.md.
Noise removed: Moved inline entry templates to _meta/schema.md#maintenance-entry-shapes, moved Guardrails & Customization to _meta/design-notes.md, and deduplicated primer.md and AGENTS.md.

## [2026-12-21] maintenance | Human readability and ICM structure upgrade
Tooling & schema: Ported leading H1 title enforcement, relative Markdown link validation, shelf _index.md generation, local deliverables/_index.md generation, and on-disk wiki/_maintenance/status.md snapshot from wiki-enclave (PRs #24–#25) while preserving template lookup-benchmark exemption and setup conventions.
Navigation: Retired wiki/_maintenance/primer.md (preserving legacy restore compat), added wiki/_maintenance/status.md, and updated AGENTS.md, README.md, _templates/, _meta/, workflows/, and wiki/overview.md.

## [2026-12-22] maintenance | Add tracked _shared/ factory asset home and lint guardrails
Structure & docs: Added _shared/README.md (domain-neutral front door and local ICM contract with on-demand category folders) and updated AGENTS.md, README.md, _meta/design-notes.md, _meta/schema.md, and workflows/maintain.md.
Tooling & evals: Updated _tools/lint.py to allow _shared/, forbid _shared/ symlinks, scan _shared/**/*.md links/anchors/paths with safe UTF-8 handling, and scope generated stale-path exemptions to wiki/; added lint and backup regression tests.
