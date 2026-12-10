# Review Workspace — Grade Dated Predictions Against Outcomes

Closes the loop the wiki's own thesis demands: a captured judgment is only worth its confidence label once it has been checked against what actually happened. A page opts in by adding `review_by: YYYY-MM-DD` to its frontmatter; this workflow grades it, records the outcome, and resets or clears the date.

## Load / Skip

- **Load:** the output of `scripts/wiki-run python3 scripts/review_due.py`, and only the specific pages it names plus the sources they cite.
- **Skip:** the rest of the wiki and the other workspaces.

## When to Run

On a recurring cadence (monthly is a sensible default) or whenever `scripts/review_due.py` reports pages due. `/wiki-eval` also surfaces the count each run. Reviewing is cheap; letting dated predictions stand un-graded is the failure mode this loop exists to prevent.

## Steps

1. Run `scripts/wiki-run python3 scripts/review_due.py` to list pages whose `review_by` has passed, most overdue first.
2. For each due page, gather what actually happened from the cited sources, newer ingests, and the user. Do not invent an outcome; if the result is not yet knowable, that is itself the finding and the page's `review_by` simply moves forward.
3. Record the outcome on the page in a dated `## Review log` entry: what was predicted or decided, what actually happened, and the resulting confidence change. Keep it to a few lines; the durable signal is the dated outcome, not prose.
4. Adjust `confidence:` to match the realized outcome — a prediction that converted earns `high`; one that missed drops, or flips to `contested` with the reason logged in `wiki/contradictions.md`. This is the one place confidence moves from self-assessment toward evidence. It is an outcome-driven change, distinct from the synthesis-draft confidence flips that use an exact `synthesis-promotion` proposal through the approval gate, so this outcome-driven change does not use the gate.
5. Set the next checkpoint. An active prediction keeps `review_by`; advance it when the outcome is not yet known. Ordinary decisions and goals enroll by judgment. When a prediction has fully resolved and its remaining claims no longer predict an outcome, choose a fitting existing `authority_freshness`, such as `event-log` or `stable-meaning`, and remove the date if no review remains. Keep `authority_kind` and its reference unless evidence requires a separate change. Do not invent a new freshness value.
6. Run `scripts/wiki-run python3 scripts/lint.py --tier1` and treat any failure as must-fix. Append a one-line `review` entry to `wiki/log.md` naming the pages graded and their confidence changes.
7. Run `scripts/wiki-run python3 scripts/lint.py --tier1` once more. This final run proves the logged tree, not the pre-log tree.

This workflow records the judgment the user supplies; it never decides the outcome or the confidence itself. The script surfaces and validates dates; the grading is human.
