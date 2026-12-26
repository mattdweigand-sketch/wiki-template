# Capture — Decision or Experience

Use when the user says "capture decision [topic]" or "capture experience [topic]", or shares a decision or lived experience to record. Capture early and liberally; no approval gate unless applied via artifact promotion or analysis capture.

## Load / Skip

- **Load:** [`_meta/schema.md`](../_meta/schema.md) (frontmatter), bounded `wiki_lookup.py query` hits to check for an existing owner page, and affected entity pages.
- **Skip:** full `wiki/index.md` or `wiki/glossary.md`, `raw/`, and unrelated entity folders.

## Steps

1. Search `_tools/wiki-run python3 _tools/wiki_lookup.py query --query "<keywords>"` and the target folder (`wiki/decisions/` for decisions; best-fit folder for experiences). Update an existing owner page when one fits (and update its opening summary paragraph first whenever a decision or live status changes or closes); otherwise create a new page per `_meta/schema.md`.
2. Capture by route:
   - **Decision:** decision made, reasoning, rejected alternatives and why, date, optional `review_by: YYYY-MM-DD` checkpoint, entities affected.
   - **Experience:** what happened, what was learned, what would be done differently, when it occurred, connections.
3. Add reciprocal links from affected pages in `## Related pages`. If the decision or experience changes an existing fact, status, or open/pending claim, check inbound links with `_tools/wiki-run python3 _tools/wiki_lookup.py backlinks <slug>` on each changed or superseded page (plus any `stale_owner_links` flagged by `wiki_ops.py sync --lint`), sweep unlinked mentions with `rg -n -i -F -g '!wiki/_archive/**' -- "<old wording>" wiki/`, and fix stale present-tense claims on live compiled pages while preserving historical source pages and logs.
4. Log, sync, and verify:
   ```bash
   _tools/wiki-run python3 _tools/wiki_ops.py log-append --type decision --title "<summary>" \
     --field "Page created/updated: <path>" --field "Affects/Connects to: ..." \
     --field "Stale-text sweep: <slugs checked, rg terms, pages fixed or none>" \
     --field "Verification: wiki_ops.py sync --lint"
   _tools/wiki-run python3 _tools/wiki_ops.py sync --lint
   ```
   (Use `--type experience` for experiences; pass `--set-summary <folder/page.md> "<summary>"` or frontmatter `summary:` if customizing the index row.)
