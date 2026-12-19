---
title: Primer for Downstream Agents
type: primer
created: 2026-05-17
updated: 2026-12-18
---

# Agent Primer

Question-shape routing for downstream agents. For subject-grouped navigation, start with [`overview.md`](../overview.md).

## Question Routing

| Question type | Start with |
|---|---|
| "What is `<entity>`?" | `wiki/<entity-type>/<slug>.md` directly, or `_tools/wiki-run python3 _tools/wiki_lookup.py query --query "<topic>"` |
| "How does X compare to Y?" | Both entity pages; then check `wiki/analyses/` for an existing comparison |
| "What's our position on X?" | `wiki/decisions/`, then `_tools/wiki-run python3 _tools/wiki_lookup.py query --query "<topic>"` for related concepts, analyses, or domain pages |
| "What sources support X?" | `wiki/sources/`, then `_tools/wiki-run python3 _tools/wiki_lookup.py backlinks <slug>` or `query --query "<topic>" --folder sources` |
| "What does `<term>` mean here?" | `_tools/wiki-run python3 _tools/wiki_lookup.py glossary --query "<term>"` (canonical definitions in [`glossary.md`](../glossary.md)) |

## Canonical Contracts

- Permanent boundaries, folder map, and write gates: [`AGENTS.md`](../../AGENTS.md)
- Domain scope and example queries: [`domain.md`](domain.md)
- Bounded query lookup and citation rules: [`workflows/ask.md`](../../workflows/ask.md)
