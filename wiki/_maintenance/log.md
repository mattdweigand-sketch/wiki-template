---
title: Activity Log
type: log
created: 2026-05-17
updated: 2026-12-18
---

# Activity Log

Append-only chronological history of work in this configured wiki. Append new entries at the bottom.

## [2026-12-18] maintenance | Ready-to-use template initialized

Clean-slate wiki template ready for customization. Configure [`domain.md`](domain.md) via `wiki-setup` or direct edits, then follow [`AGENTS.md`](../../AGENTS.md) and the routed workflows.

## [2026-12-18] maintenance | ICM navigation cleanup and wiki/_maintenance separation
Human navigation: Rewrote README.md as a concise front door and wiki/overview.md as a clickable starter domain homepage.
Structure & tooling: Grouped operational meta files under wiki/_maintenance/ (domain, primer, contradictions, sourcing-queue, synthesis, log); updated _tools/, workflows/, .agents/skills/, _meta/, and evals; added alphabetical wiki/index.md sorting, log-append/rotate-log frontmatter updated refresh, and clickable link validation for overview.md and primer.md.
Noise removed: Moved inline entry templates to _meta/schema.md#maintenance-entry-shapes, moved Guardrails & Customization to _meta/design-notes.md, and deduplicated primer.md and AGENTS.md.
