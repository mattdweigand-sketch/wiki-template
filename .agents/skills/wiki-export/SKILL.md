---
name: wiki-export
description: "Run the wiki export workflow. Use when the user says /wiki-export, wiki-export, export the wiki, back up the wiki, or wants a complete verified private backup."
---

# Wiki Export

Run `wiki-export` through the canonical wiki workflow for this repo. Read `AGENTS.md`, then `wiki/domain.md`, then `workflows/maintenance/CONTEXT.md`, then `workflows/maintenance/export.md`, and follow the routed Load / Skip list exactly.
Command hint: `_tools/wiki-run python3 _tools/export_wiki.py --dry-run`.
This wrapper is generated from `_meta/wiki-wrapper-contract.json`; canonical behavior lives in `workflows/`.
