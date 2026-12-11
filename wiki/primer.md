---
title: Primer for Downstream Agents
type: primer
created: 2026-05-17
updated: 2026-12-10
---

# Primer

Routing into the wiki by question type. When an agent gets a question, this page maps the question shape to the right entry points.

## How the Wiki Is Organized

| Layer | What it holds |
|---|---|
| Core files | Domain declaration, index, overview, glossary, log, sourcing queue, contradictions, and synthesis |
| Entity folders | One folder per governed knowledge type in [`_meta/schema.md`](../_meta/schema.md); unused folders may stay empty |
| Factory & tools | Static schemas and references in `_meta/`, deterministic tools in `_tools/`, and workflows in `workflows/` |
| Raw sources | Immutable source artifacts under `raw/`, organized by the registered raw buckets |

## Question Routing

| Question type | Start with |
|---|---|
| "What is `<entity>`?" | `wiki/<entity-type>/<slug>.md` directly, or `_tools/wiki-run python3 _tools/wiki_lookup.py index --query "<topic>"` |
| "How does X compare to Y?" | Both entity pages; then check `wiki/analyses/` for an existing comparison |
| "What's our position on X?" | `wiki/decisions/`, then `_tools/wiki-run python3 _tools/wiki_lookup.py index --query "<topic>"` for a related active goal, project, or initiative |
| "Who is involved?" | `wiki/people/`, then `_tools/wiki-run python3 _tools/wiki_lookup.py index --query "<topic>"` for any active team, customer, persona, or partner |
| "What does `<term>` mean here?" | `_tools/wiki-run python3 _tools/wiki_lookup.py glossary --query "<term>"` (canonical definitions in [`glossary.md`](glossary.md)) |

Add domain-specific routing rows below as the wiki grows.

## Canonical Agent Contracts

Do not restate repository rules here: [`AGENTS.md`](../AGENTS.md) owns permanent boundaries, `raw/` immutability, and write gates, and [`workflows/research/CONTEXT.md`](../workflows/research/CONTEXT.md) owns bounded query lookup and citation rules.
