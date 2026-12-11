#!/usr/bin/env python3
"""Seeded evals for Tier-2 review signals and meta maintenance."""

import sys as _sys
from pathlib import Path as _Path
if str(_Path(__file__).resolve().parents[1]) not in _sys.path:
    _sys.path.insert(0, str(_Path(__file__).resolve().parents[1]))

from eval_lint_fixture import *
from _wiki_parse import canonical_authored_text

# ---- Tier 2: quote mismatches (evidence check, deterministic half) ----
FIXTURE_QUOTE = "The gamma fixture contains this exact sentence for verbatim quoting."


def seed_quote(root):
    edit(root, "wiki/concepts/beta.md",
         "Beta body text for the lint eval fixture.",
         f'Beta body text for the lint eval fixture. '
         f'"{FIXTURE_QUOTE}" (source: [[gamma]])')


run_case(
    "quote-mismatch-fires",
    seed_quote,
    args=(), expect=("quote mismatch", "not found in cited source"),
)
run_case(
    "quote-verbatim-passes",
    lambda r: (
        edit(r, "wiki/sources/gamma.md",
             "Gamma is an orphan source page.",
             f"Gamma is an orphan source page. {FIXTURE_QUOTE}"),
        seed_quote(r),
    ),
    args=(), absent=("not found in cited source",),
)
run_case(
    "unsafe-raw-symlink-cannot-satisfy-quote",
    lambda r: (
        (r / "raw" / "notes").mkdir(parents=True, exist_ok=True),
        append(r, "wiki/index.md", "\n" + FIXTURE_QUOTE + "\n"),
        (r / "raw" / "notes" / "escape.txt").symlink_to(
            r / "wiki" / "index.md"
        ),
        edit(
            r,
            "wiki/sources/gamma.md",
            'sources: ["experience: lint eval fixture"]',
            "sources: [raw/notes/escape.txt]",
        ),
        seed_quote(r),
    ),
    args=(),
    expect_code=1,
    expect=("source-ref", "quote mismatch", "not found in cited source"),
)
run_case(
    "quote-mismatch-suppressed",
    lambda r: (
        seed_quote(r),
        write_adjudications(r, reviewed_quotes=[
            {"page": "concepts/beta.md", "quote": FIXTURE_QUOTE,
             "reason": "fixture", "date": "2026-06-11"}]),
    ),
    args=(), expect=("suppressed",), absent=("not found in cited source",),
)

SPLIT_QUOTE_FRAGMENT_A = "Gamma source carries the first coherent quote fragment"
SPLIT_QUOTE_FRAGMENT_B = "Delta source carries the second coherent quote fragment"
SPLIT_QUOTE = f"{SPLIT_QUOTE_FRAGMENT_A} ... {SPLIT_QUOTE_FRAGMENT_B}"


def seed_split_quote(root, *, coherent=False):
    edit(
        root,
        "wiki/concepts/beta.md",
        "Beta body text for the lint eval fixture.",
        f'Beta body text for the lint eval fixture. "{SPLIT_QUOTE}" '
        "(sources: [[gamma]], [[delta-one]])",
    )
    edit(
        root,
        "wiki/sources/gamma.md",
        "Gamma is an orphan source page.",
        "Gamma is an orphan source page. "
        + SPLIT_QUOTE_FRAGMENT_A
        + (" " + SPLIT_QUOTE_FRAGMENT_B if coherent else ""),
    )
    edit(
        root,
        "wiki/concepts/delta-one.md",
        "Delta one body.",
        "Delta one body. " + SPLIT_QUOTE_FRAGMENT_B,
    )


run_case(
    "quote-fragments-split-across-sources-fires",
    lambda r: seed_split_quote(r),
    args=(), expect=("not found in cited source",),
)
run_case(
    "quote-fragments-one-source-passes",
    lambda r: seed_split_quote(r, coherent=True),
    args=(), absent=("not found in cited source",),
)

# ---- Tier 2: current-state drift ----
def seed_status_drift(root):
    append(root, "wiki/concepts/beta.md", "\n**Status (2026-06-20):** Beta changed.\n")
    edit(
        root,
        "wiki/concepts/alpha.md",
        "\n## Related pages\n",
        "\nAlpha's authored body depends on [[beta]].\n\n## Related pages\n",
    )


run_case(
    "status-drift-body-wikilink-fires",
    seed_status_drift,
    args=(), expect=("current-state drift", "concepts/alpha.md -> concepts/beta.md"),
)
run_case(
    "status-drift-body-markdown-link-fires",
    lambda r: (
        append(r, "wiki/concepts/beta.md", "\n**Status (2026-06-20):** Beta changed.\n"),
        edit(r, "wiki/concepts/alpha.md", "\n## Related pages\n",
             "\nSee [beta](concepts/beta.md) in the authored body.\n\n## Related pages\n"),
    ),
    args=(), expect=("current-state drift", "concepts/alpha.md -> concepts/beta.md"),
)
run_case(
    "status-drift-generic-related-label-skips",
    lambda r: (
        append(r, "wiki/concepts/beta.md", "\n**Status (2026-06-20):** Beta changed.\n"),
        append(r, "wiki/concepts/alpha.md", "\n- Related: [[beta]]\n"),
    ),
    args=(), absent=("concepts/alpha.md -> concepts/beta.md",),
)
run_case(
    "status-drift-untyped-related-link-skips",
    lambda r: (
        append(r, "wiki/concepts/beta.md", "\n**Status (2026-06-20):** Beta changed.\n"),
        append(r, "wiki/concepts/alpha.md", "\n- [[beta]]\n"),
    ),
    args=(), absent=("concepts/alpha.md -> concepts/beta.md",),
)
run_case(
    "status-drift-depends-on-related-link-fires",
    lambda r: (
        append(r, "wiki/concepts/beta.md", "\n**Status (2026-06-20):** Beta changed.\n"),
        append(r, "wiki/concepts/alpha.md", "\n- Depends on: [[beta]]\n"),
    ),
    args=(), expect=("concepts/alpha.md -> concepts/beta.md",),
)
run_case(
    "status-drift-supports-related-link-fires",
    lambda r: (
        append(r, "wiki/concepts/beta.md", "\n**Status (2026-06-20):** Beta changed.\n"),
        append(r, "wiki/concepts/alpha.md", "\n- Supports: [[beta]]\n"),
    ),
    args=(), expect=("concepts/alpha.md -> concepts/beta.md",),
)
run_case(
    "status-drift-owner-authority-ref-fires",
    lambda r: (
        append(r, "wiki/concepts/beta.md", "\n**Status (2026-06-20):** Beta changed.\n"),
        add_authority(r, "wiki/concepts/alpha.md",
                      "authority_kind: owner-page",
                      "authority_ref: wiki/concepts/beta.md"),
    ),
    args=(), expect=("concepts/alpha.md -> concepts/beta.md",),
)
for quote in ('"', "'"):
    run_case(
        f"status-drift-quoted-owner-{quote}-fires",
        lambda r, quote=quote: (
            append(r, "wiki/concepts/beta.md", "\n**Status (2026-06-20):** Beta changed.\n"),
            add_authority(r, "wiki/concepts/alpha.md",
                          f"authority_kind: {quote}owner-page{quote}",
                          f"authority_ref: {quote}wiki/concepts/beta.md{quote}"),
        ),
        args=(), expect=("concepts/alpha.md -> concepts/beta.md",),
    )

run_case(
    "status-drift-skips-fresh",
    lambda r: (
        seed_status_drift(r),
        edit(r, "wiki/concepts/alpha.md", "updated: 2026-06-01", "updated: 2026-06-21"),
    ),
    args=(), absent=("concepts/alpha.md -> concepts/beta.md",),
)
run_case(
    "status-drift-skips-same-day",
    lambda r: (
        seed_status_drift(r),
        edit(r, "wiki/concepts/alpha.md", "updated: 2026-06-01", "updated: 2026-06-20"),
    ),
    args=(), absent=("concepts/alpha.md -> concepts/beta.md",),
)
run_case(
    # A [[link]] to an owner inside a code fence is a syntax example, not a
    # drift edge: no pair may surface from it.
    "status-drift-skips-code-fence-link",
    lambda r: (
        append(r, "wiki/concepts/beta.md", "\n**Status (2026-06-20):** Beta changed.\n"),
        append(r, "wiki/concepts/alpha.md", "\n```\nExample: link [[beta]] like this.\n```\n"),
    ),
    args=(), absent=("concepts/alpha.md -> concepts/beta.md",),
)
run_case(
    "status-drift-skips-rich-code-links",
    lambda r: (
        append(r, "wiki/concepts/beta.md", "\n**Status (2026-06-20):** Beta changed.\n"),
        append(
            r,
            "wiki/concepts/alpha.md",
            "\nDouble ``[[beta]]``.\n~~~\n[[beta]]\n~~~\n"
            "````python\n``` inner literal\n[[beta]]\n````\n",
        ),
    ),
    args=(),
    absent=("concepts/alpha.md -> concepts/beta.md",),
)
run_case(
    "status-drift-suppressed",
    lambda r: (
        seed_status_drift(r),
        write_adjudications(r, reviewed_status_drift=[
            {"pair": ["concepts/alpha.md", "concepts/beta.md"],
             "reason": "fixture", "date": "2026-06-17"}]),
    ),
    args=(), expect=("suppressed",), absent=("concepts/alpha.md -> concepts/beta.md",),
)
run_case(
    # A sources/ page is a fixed artifact representation and is excluded as the
    # stale side of status_drift, even when it references an owner with a newer
    # Status note. gamma (updated 2026-06-01) references beta (Status 2026-06-20)
    # and so would qualify, but must NOT be flagged. Reverting the sources/ skip
    # flags "sources/gamma.md -> concepts/beta.md", so this fails when removed.
    "status-drift-skips-source-stale-side",
    lambda r: (
        append(r, "wiki/concepts/beta.md", "\n**Status (2026-06-20):** Beta changed.\n"),
        edit(r, "wiki/sources/gamma.md", "\n## Related pages\n",
             "\nSource body depends on [[beta]].\n\n## Related pages\n"),
    ),
    args=(), expect_code=0,
    absent=("sources/gamma.md -> concepts/beta.md",),
)

run_case(
    "status-drift-durable-exception-survives-owner-edit",
    lambda r: (
        seed_status_drift(r),
        write_adjudications(r, reviewed_status_drift=[{
            "pair": ["concepts/alpha.md", "concepts/beta.md"],
            "reason": "fixture durable exception", "date": "2026-06-17",
        }]),
        append(r, "wiki/concepts/beta.md", "\n**Status (2026-06-21):** Another owner update.\n"),
    ),
    args=(), expect=("suppressed",), absent=("concepts/alpha.md -> concepts/beta.md",),
)

# ---- Tier 2: compiled-page recompile candidates ----
def seed_recompile_candidate(root):
    edit(root, "wiki/sources/gamma.md", "updated: 2026-06-01", "updated: 2026-06-10")
    append(root, "wiki/concepts/alpha.md", "\n- Derived from: [[gamma]]\n")


def seed_reviewed_recompile(root, *, legacy=False):
    seed_recompile_candidate(root)
    pair = ["concepts/alpha.md", "sources/gamma.md"]
    review = {"pair": pair, "reason": "fixture no-change", "date": "2026-06-26"}
    if not legacy:
        for relative, key in zip(pair, ("compiled_sha256", "source_sha256")):
            review[key] = hashlib.sha256(canonical_authored_text(
                (root / "wiki" / relative).read_text(encoding="utf-8")
            ).encode("utf-8")).hexdigest()
    write_adjudications(root, reviewed_recompile_candidates=[review])


PERSON_RECOMPILE_BODY = (
    "Fixture Person records source-backed relationship context for the lint "
    "eval. Person pages are compiled pages in this wiki because they summarize "
    "roles, transactions, decisions, collaboration history, and evidence-backed "
    "status context that can become stale when a newer source clarifies the "
    "person's role. This dense fixture text keeps the page out of unrelated "
    "thin-page noise while the recompile candidate signal proves that people "
    "pages intentionally remain in scope for compiled-page freshness review."
)


def seed_person_recompile_candidate(root):
    edit(root, "wiki/sources/gamma.md", "updated: 2026-06-01", "updated: 2026-06-10")
    (root / "wiki" / "people").mkdir(exist_ok=True)
    (root / "wiki" / "people" / "fixture-person.md").write_text(
        '---\ntitle: "Fixture Person"\ntype: person\ncreated: 2026-06-01\n'
        'updated: 2026-06-01\nsources: ["experience: lint eval fixture"]\n'
        'tags: [fixture]\nconfidence: medium\nagent_use_cases:\n'
        '  - lint eval fixture\n---\n\n'
        f'{PERSON_RECOMPILE_BODY}\n\n'
        '## Open questions / gaps\n\n- Fixture page; no real questions.\n\n'
        '## Related pages\n\n- Related: [[gamma]]\n'
    )
    append(root, "wiki/index.md",
           "| [fixture-person.md](people/fixture-person.md) | Test person fixture |\n")
    append(root, "wiki/concepts/alpha.md", "\n- Related: [[fixture-person]]\n")


run_case(
    "recompile-candidate-direct-source-link-fires",
    seed_recompile_candidate,
    args=(), expect=("compiled pages with newer source inputs",
                     "concepts/alpha.md (page 2026-06-01): newer sources: sources/gamma.md 2026-06-10"),
)
run_case(
    "recompile-candidate-tier2-only",
    seed_recompile_candidate,
    absent=("compiled pages with newer source inputs", "newer sources: sources/gamma.md"),
)
run_case(
    "recompile-candidate-person-page-fires",
    seed_person_recompile_candidate,
    args=(), expect=("people/fixture-person.md (page 2026-06-01): newer sources: sources/gamma.md 2026-06-10",),
)
run_case(
    "recompile-candidate-generated-backlink-ignored",
    lambda r: (
        edit(r, "wiki/sources/gamma.md", "updated: 2026-06-01", "updated: 2026-06-10"),
        append(r, "wiki/concepts/alpha.md", "\n## Referenced by\n\n**sources/** [[gamma]]\n"),
    ),
    args=(), absent=("newer sources: sources/gamma.md",),
)
run_case(
    "recompile-candidate-same-date-not-flagged",
    lambda r: append(r, "wiki/concepts/alpha.md", "\n- Derived from: [[gamma]]\n"),
    args=(), absent=("newer sources: sources/gamma.md",),
)
run_case(
    "recompile-candidate-status-note-freshness-suppresses",
    lambda r: (
        seed_recompile_candidate(r),
        append(r, "wiki/concepts/alpha.md",
               "\n**Status (2026-06-15):** Alpha reviewed gamma.\n"),
    ),
    args=(), absent=("newer sources: sources/gamma.md",),
)
run_case(
    "recompile-candidate-not-flagged-when-page-fresh",
    lambda r: (
        seed_recompile_candidate(r),
        edit(r, "wiki/concepts/alpha.md", "updated: 2026-06-01", "updated: 2026-06-15"),
    ),
    args=(), absent=("newer sources: sources/gamma.md",),
)
run_case(
    "recompile-candidate-suppressed-by-adjudication",
    seed_reviewed_recompile,
    args=(), expect=("suppressed",), absent=("newer sources: sources/gamma.md",),
)

run_case(
    "legacy-recompile-review-is-inactive-history",
    lambda r: seed_reviewed_recompile(r, legacy=True),
    args=(), expect=("newer sources: sources/gamma.md", "missing or outdated authored digests"),
)
for relative in ("concepts/alpha.md", "sources/gamma.md"):
    run_case(
        f"recompile-review-expires-on-authored-edit-{relative}",
        lambda r: (seed_reviewed_recompile(r), append(r, f"wiki/{relative}", "\nAuthored change without a date change.\n")),
        args=(), expect=("newer sources: sources/gamma.md", "missing or outdated authored digests"),
    )
    run_case(
        f"recompile-review-survives-generated-backlinks-{relative}",
        lambda r: (seed_reviewed_recompile(r), append(r, f"wiki/{relative}", "\n## Referenced by\n\n- [[beta]]\n")),
        args=(), absent=("newer sources: sources/gamma.md", "missing or outdated authored digests"),
    )
for digest_values in ({"compiled_sha256": "a" * 64},
                      {"compiled_sha256": "A" * 64, "source_sha256": "b" * 64}):
    run_case(
        f"recompile-review-malformed-digests-{digest_values}",
        lambda r: write_adjudications(r, reviewed_recompile_candidates=[{
            "pair": ["concepts/alpha.md", "sources/gamma.md"],
            "reason": "fixture", "date": "2026-06-26", **digest_values,
        }]),
        expect_code=1, expect=("adjudication-file", "needs both"),
    )
for pair, fragment in ((["concepts/missing.md", "sources/gamma.md"], "missing compiled page"),
                       (["concepts/alpha.md", "concepts/beta.md"], "source page must be under sources")):
    run_case(
        f"legacy-recompile-review-reference-error-{pair}",
        lambda r: write_adjudications(r, reviewed_recompile_candidates=[{
            "pair": pair, "reason": "fixture", "date": "2026-06-26",
        }]),
        expect_code=1, expect=("adjudication-stale", fragment),
    )

run_case(
    "recompile-candidate-skips-source-stale-side",
    lambda r: (
        (r / "wiki/sources/epsilon.md").write_text(
            '---\ntitle: "Epsilon"\ntype: source\ncreated: 2026-06-01\n'
            'updated: 2026-06-10\nsources: ["experience: lint eval fixture"]\n'
            'tags: [fixture]\nconfidence: medium\nsource_type: notes\n'
            'agent_use_cases:\n  - lint eval fixture\n---\n\n'
            'Epsilon is a newer source page used to prove source pages are not '
            'the stale compiled side of the recompile candidate signal.\n\n'
            '## Open questions / gaps\n\n- Fixture page; no real questions.\n'
        ),
        append(r, "wiki/index.md", "| [epsilon.md](sources/epsilon.md) | Test source epsilon |\n"),
        append(r, "wiki/sources/gamma.md", "\n- Related: [[epsilon]]\n"),
    ),
    args=(), absent=("sources/gamma.md (page 2026-06-01): newer sources: sources/epsilon.md",),
)

# ---- Tier 2: volatile status language in glossary entries ----

GLOSSARY_VOLATILE_LABEL = ("glossary entries restating volatile status "
                           "(rewrite to a dated fact or delegate to the owner page)")


def seed_glossary(root, body):
    (root / "wiki" / "glossary.md").write_text("# Glossary\n\n" + body)


run_case(
    "glossary-volatile-fires",
    lambda r: seed_glossary(r, "### Alpha Term\n**Definition:** The escrow "
                               "question remains open.\n"),
    args=(), expect=("glossary.md 'Alpha Term': \"remains open\" (rewrite to "
                     "a dated fact or delegate to the owner page)",),
)
run_case(
    # Three negatives in one fixture: "spending" must not match \bpending\b,
    # a dated historical fact carries no volatile phrase, and a phrase inside
    # a fenced format example or the pre-heading preamble is not an entry hit.
    "glossary-volatile-boundary-fence-preamble-pass",
    lambda r: seed_glossary(r, "Preamble text: remains open.\n\n"
                               "### Alpha Term\n**Definition:** The spending "
                               "reserve; policy issued 2026-06-30.\n\n"
                               "```\n### Example\nremains open\n```\n"),
    args=(), expect=(GLOSSARY_VOLATILE_LABEL + ": 0",),
)
run_case(
    "glossary-volatile-suppressed-by-adjudication",
    lambda r: (
        seed_glossary(r, "### Alpha Term\n**Definition:** ARR not yet "
                         "recognized as live revenue.\n"),
        write_adjudications(r, reviewed_glossary_volatile=[
            {"term": "Alpha Term", "phrase": "not yet",
             "reason": "fixture definitional usage", "date": "2026-07-04"}]),
    ),
    args=(), expect=(GLOSSARY_VOLATILE_LABEL + ": 0", "suppressed"),
    absent=("glossary.md 'Alpha Term'",),
)
run_case(
    "glossary-volatile-adjudication-missing-term-fires",
    lambda r: (
        seed_glossary(r, "### Alpha Term\n**Definition:** Fixture.\n"),
        write_adjudications(r, reviewed_glossary_volatile=[
            {"term": "Renamed Away", "phrase": "not yet",
             "reason": "fixture", "date": "2026-07-04"}]),
    ),
    expect_code=1, expect=("adjudication-stale", "missing glossary term"),
)
run_case(
    "glossary-volatile-adjudication-bad-phrase-fires",
    lambda r: (
        seed_glossary(r, "### Alpha Term\n**Definition:** Fixture.\n"),
        write_adjudications(r, reviewed_glossary_volatile=[
            {"term": "Alpha Term", "phrase": "banana",
             "reason": "fixture", "date": "2026-07-04"}]),
    ),
    expect_code=1, expect=("not in the volatile-language vocabulary",),
)
run_case(
    "glossary-volatile-dead-adjudication-reported",
    lambda r: (
        seed_glossary(r, "### Alpha Term\n**Definition:** Fixture with no "
                         "volatile language.\n"),
        write_adjudications(r, reviewed_glossary_volatile=[
            {"term": "Alpha Term", "phrase": "not yet",
             "reason": "fixture", "date": "2026-07-04"}]),
    ),
    args=(), expect=("reviewed_glossary_volatile: Alpha Term -> not yet",),
)

# ---- Tier 2: authority metadata adoption and owner registry alignment ----
run_case(
    "authority-missing-registered-owner-fires",
    None,
    args=(), expect=("pages likely needing authority metadata",
                     "concepts/beta.md: registered current-state owner"),
)
run_case(
    "authority-owner-mismatch-fires",
    lambda r: add_authority(r, "wiki/concepts/alpha.md",
                            "authority_kind: owner-page",
                            "authority_ref: wiki/concepts/delta-one.md"),
    args=(), expect=("authority owner-page refs not registered in current-state owners",
                     "concepts/alpha.md: authority_ref wiki/concepts/delta-one.md "
                     "is not registered"),
)
run_case(
    "authority-missing-suppressed-by-adjudication",
    lambda r: write_adjudications(r, reviewed_authority_missing=[
        {"page": "concepts/beta.md", "reason": "fixture no-change",
         "date": "2026-07-04"}]),
    args=(), expect=("suppressed",),
    absent=("concepts/beta.md: registered current-state owner",
            "reviewed_authority_missing: concepts/beta.md"),
)

# ---- Tier 2: candidates and suppression ----
run_case(
    "orphan-and-crossref-surface",
    None, args=(),
    expect=("sources/gamma.md",
            "concepts/alpha.md  +  concepts/beta.md"),
)
run_case(
    "crossref-both-source-pages-skipped",
    lambda r: (add_source_profile(r, "source-one"),
               add_source_profile(r, "source-two")),
    args=(), absent=("sources/source-one.md  +  sources/source-two.md",),
)
run_case(
    "crossref-mixed-source-nonsource-still-fires",
    lambda r: add_source_profile(r, "source-profile"),
    args=(), expect=("concepts/alpha.md  +  sources/source-profile.md",),
)
run_case(
    "crossref-nonsource-control-still-fires",
    None,
    args=(), expect=("concepts/alpha.md  +  concepts/beta.md",),
)
run_case(
    "orphan-suppressed-by-adjudication",
    lambda r: write_adjudications(r, accepted_orphans=[
        {"page": "sources/gamma.md", "reason": "fixture", "date": "2026-06-11"}]),
    # the bare line is the orphan listing; the thin-pages listing has a "(Nw)"
    # suffix. A consumed suppression must NOT show up as a dead adjudication.
    args=(), expect=("suppressed",),
    absent=("      sources/gamma.md\n", "accepted_orphans: sources/gamma.md"),
)
run_case(
    "crossref-pair-suppressed",
    lambda r: write_adjudications(r, skipped_crossref_pairs=[
        {"pair": ["concepts/alpha.md", "concepts/beta.md"], "reason": "fixture", "date": "2026-06-11"}]),
    args=(), absent=("concepts/alpha.md  +  concepts/beta.md",),
)
run_case(
    "hub-page-suppresses-pairs",
    lambda r: write_adjudications(r, hub_pages=[
        {"page": "concepts/alpha.md", "reason": "fixture", "date": "2026-06-11"}]),
    args=(), absent=("concepts/alpha.md  +  concepts/beta.md",),
)
run_case(
    "missing-adjudication-file-degrades-gracefully",
    lambda r: (r / "wiki" / "_state" / "lint-adjudications.json").unlink(),
    args=(), expect=("sources/gamma.md",),
)
run_case(
    "low-overlap-pair-not-reported",
    # diluting alpha's link profile with meta-page links drops Jaccard below 0.5
    lambda r: append(r, "wiki/concepts/alpha.md",
                     "- [[log]]\n- [[glossary]]\n- [[overview]]\n- [[primer]]\n"),
    args=(), absent=("concepts/alpha.md  +  concepts/beta.md",),
)

# ---- Tier 2: record-isolation ----
HOME_RECORD_BODY = (
    "This fixture source represents a concrete post-close home-service record "
    "for the Harbor House operations cluster. It is deliberately long enough to "
    "avoid the thin-page signal so the isolation check can be tested without "
    "incidental noise from short content. The record should be represented in "
    "the records index and consumed by at least one non-source operating page, "
    "because a source summary alone does not update the live home operations "
    "surface. The exact maintenance, follow-up, vendor, or contradiction update "
    "remains a judgment call for the maintainer, while this signal only checks "
    "that the source has not been left isolated."
)


def add_raw_file(root, raw_ref):
    buckets_path = root / "_meta" / "raw-buckets.json"
    buckets = json.loads(buckets_path.read_text())
    parts = Path(raw_ref).parts
    assert len(parts) >= 2 and parts[0] == "raw", f"bad raw ref: {raw_ref}"
    buckets.setdefault("buckets", {})[parts[1]] = f"fixture {parts[1]} records"
    buckets_path.write_text(json.dumps(buckets))
    p = root / raw_ref
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text("fixture home record")


def register_home_records(root, **updates):
    """Update the sandbox's wiki/_state/home-records.json, mirroring how the live
    registry is extended: builders register the records page and consumers they
    create, so Tier-1's existence validation and the Tier-2 signal both see the
    same graph the case constructed."""
    p = root / "wiki" / "_state" / "home-records.json"
    reg = json.loads(p.read_text())
    for key, value in updates.items():
        if key == "consumer_slugs" and isinstance(value, list):
            reg[key] = sorted(set(reg[key]) | set(value))
        else:
            reg[key] = value  # non-list passthrough lets shape cases seed bad data
    p.write_text(json.dumps(reg))


def write_home_record_source(root, *, link_records=True, name="home-service-record",
                             candidate=True, source_ref=None, tags=None):
    if source_ref is None:
        source_ref = (f"raw/real-estate/harbor-house-home-records/{name}.pdf"
                      if candidate else None)
    if source_ref:
        add_raw_file(root, source_ref)
    tags = tags or (
        "[real-estate, home-services, harbor-house]"
        if candidate else "[real-estate, harbor-house]"
    )
    sources = f'["{source_ref}"]' if source_ref else '["experience: tag-only fixture"]'
    related = f"\n## Related pages\n\n- Related: [[harbor-house-records]]\n" if link_records else ""
    p = root / "wiki" / "sources" / f"{name}.md"
    p.write_text(
        f'---\ntitle: "Home Service Record"\ntype: source\ncreated: 2026-06-01\n'
        f'updated: 2026-06-01\nsources: {sources}\ntags: {tags}\n'
        'confidence: medium\nsource_type: other\nagent_use_cases:\n'
        '  - lint eval fixture\n---\n\n'
        f'{HOME_RECORD_BODY}{related}'
    )
    add_index_row(root, f"sources/{name}.md", "fixture home service record")


def write_records_index(root, *, link_source=True, generated_only=False,
                        source_name="home-service-record"):
    register_home_records(root, records_slug="harbor-house-records")
    (root / "wiki" / "properties").mkdir(exist_ok=True)
    authored = f"\n## Related pages\n\n- Related: [[{source_name}]]\n" if link_source and not generated_only else ""
    generated = f"\n## Referenced by\n\n**sources/**  [[{source_name}]]\n" if generated_only else ""
    (root / "wiki" / "properties" / "harbor-house-records.md").write_text(
        '---\ntitle: "Harbor House Records"\ntype: property\ncreated: 2026-06-01\n'
        'updated: 2026-06-01\nsources: ["experience: lint eval fixture"]\n'
        'tags: [fixture, harbor-house]\nconfidence: medium\n'
        'agent_use_cases:\n  - lint eval fixture\n---\n\n'
        'This fixture records index owns filing for concrete Harbor House home '
        'records. It is dense enough to avoid thin-page noise while still '
        'serving only as a routing surface for the isolation check.\n\n'
        '## Open questions / gaps\n\n- Fixture page; no real questions.\n'
        f'{generated}{authored}'
    )
    add_index_row(root, "properties/harbor-house-records.md", "fixture records index")


def write_home_operations_consumer(root, source_name="home-service-record"):
    register_home_records(root, consumer_slugs=["harbor-house-home-operations"])
    (root / "wiki" / "properties").mkdir(exist_ok=True)
    (root / "wiki" / "properties" / "harbor-house-home-operations.md").write_text(
        '---\ntitle: "Harbor House Home Operations"\ntype: property\n'
        'created: 2026-06-01\nupdated: 2026-06-01\n'
        'sources: ["experience: lint eval fixture"]\n'
        'tags: [fixture, harbor-house]\nconfidence: medium\n'
        'agent_use_cases:\n  - lint eval fixture\n---\n\n'
        f'This operations fixture consumes [[{source_name}]] as an authored '
        'non-source page so the source is integrated into the operating graph. '
        'The page is intentionally concise but long enough to remain out of the '
        'thin-page signal and preserve isolation for the home-record test.\n\n'
        '## Open questions / gaps\n\n- Fixture page; no real questions.\n'
    )
    add_index_row(root, "properties/harbor-house-home-operations.md", "fixture operations")


def write_peer_source(root, source_name="home-service-record"):
    (root / "wiki" / "sources" / "peer-source.md").write_text(
        '---\ntitle: "Peer Source"\ntype: source\ncreated: 2026-06-01\n'
        'updated: 2026-06-01\nsources: ["experience: lint eval fixture"]\n'
        'tags: [fixture]\nconfidence: medium\nsource_type: notes\n'
        'agent_use_cases:\n  - lint eval fixture\n---\n\n'
        f'This peer source links [[{source_name}]], but source-to-source links '
        'must not satisfy the home-record consumption invariant.\n'
    )
    add_index_row(root, "sources/peer-source.md", "fixture peer source")


def seed_home_record_isolation(root, **kwargs):
    write_home_record_source(root, **{k: v for k, v in kwargs.items()
                                     if k in {"link_records", "name", "candidate"}})
    write_records_index(root, **{k: v for k, v in kwargs.items()
                                if k in {"link_source", "generated_only", "source_name"}})


run_case(
    "home-record-isolation-records-only-fires",
    lambda r: seed_home_record_isolation(r),
    args=(), sync_provenance=True, expect=("home-record sources not consumed",
                     "sources/home-service-record.md: no authored non-source operations consumer"),
)
run_case(
    "home-record-isolation-source-link-missing-fires",
    lambda r: (
        write_home_record_source(r, link_records=False),
        write_records_index(r),
        write_home_operations_consumer(r),
    ),
    args=(), sync_provenance=True,
    expect=("source page does not link [[harbor-house-records]]",),
)
run_case(
    "home-record-isolation-records-page-missing-fires",
    lambda r: (
        write_home_record_source(r, link_records=False),
        write_home_operations_consumer(r),
        # Registry names the records page but nothing created it: Tier-1 fails
        # loudly on the missing page AND the Tier-2 signal still reports why.
        register_home_records(r, records_slug="harbor-house-records"),
    ),
    args=(), expect_code=1,
    expect=("entry references missing page 'harbor-house-records'",
            "source page does not link [[harbor-house-records]]",
            "not registered from [[harbor-house-records]]"),
)
run_case(
    "home-record-isolation-raw-folder-without-tag-fires",
    lambda r: (
        seed_home_record_isolation(r),
        edit(r, "wiki/sources/home-service-record.md",
             "tags: [real-estate, home-services, harbor-house]",
             "tags: [real-estate]"),
    ),
    args=(), sync_provenance=True,
    expect=("sources/home-service-record.md: no authored non-source operations consumer",),
)
run_case(
    "home-record-isolation-raw-purchases-service-fires",
    lambda r: (
        write_home_record_source(
            r,
            name="utility-order",
            source_ref="raw/purchases/utility-order.pdf",
            tags="[real-estate, utilities, harbor-house]",
        ),
        write_records_index(r, source_name="utility-order"),
    ),
    args=(), sync_provenance=True,
    expect=("sources/utility-order.md: no authored non-source operations consumer",),
)
run_case(
    "home-record-isolation-purchase-transaction-service-fires",
    lambda r: (
        write_home_record_source(
            r,
            name="pest-contract",
            source_ref=("raw/real-estate/harbor-house-purchase-transaction/"
                        "pest-contract.pdf"),
            tags="[real-estate, pest-control, harbor-house]",
        ),
        write_records_index(r, source_name="pest-contract"),
    ),
    args=(), sync_provenance=True,
    expect=("sources/pest-contract.md: no authored non-source operations consumer",),
)
run_case(
    "home-record-isolation-purchase-without-marker-not-in-scope",
    lambda r: (
        write_home_record_source(
            r,
            name="purchase-no-marker",
            source_ref=("raw/real-estate/harbor-house-purchase-transaction/"
                        "purchase-no-marker.pdf"),
            tags="[real-estate, harbor-house]",
        ),
        write_records_index(r, source_name="purchase-no-marker"),
    ),
    args=(), sync_provenance=True, absent=("sources/purchase-no-marker.md:",),
)
run_case(
    "home-record-isolation-valid-consumer-passes",
    lambda r: (
        seed_home_record_isolation(r),
        write_home_operations_consumer(r),
    ),
    args=(), sync_provenance=True, absent=("sources/home-service-record.md:",),
)
run_case(
    "home-record-isolation-generated-backlink-does-not-count",
    lambda r: (
        write_home_record_source(r),
        write_records_index(r, link_source=False, generated_only=True),
        write_home_operations_consumer(r),
    ),
    args=(), sync_provenance=True,
    expect=("not registered from [[harbor-house-records]]",),
)
run_case(
    "home-record-isolation-peer-source-does-not-count",
    lambda r: (
        seed_home_record_isolation(r),
        write_peer_source(r),
    ),
    args=(), sync_provenance=True,
    expect=("sources/home-service-record.md: no authored non-source operations consumer",),
)
run_case(
    "home-record-isolation-tag-only-not-in-scope",
    lambda r: (
        write_home_record_source(r, name="tag-only-harbor-house", candidate=False),
        write_records_index(r, link_source=False, source_name="tag-only-harbor-house"),
        write_home_operations_consumer(r, source_name="tag-only-harbor-house"),
        append(r, "wiki/concepts/alpha.md", "- Related: [[tag-only-harbor-house]]\n"),
    ),
    args=(), absent=("sources/tag-only-harbor-house.md:",),
)
run_case(
    "home-record-isolation-suppressed",
    lambda r: (
        seed_home_record_isolation(r),
        write_adjudications(r, reviewed_home_record_isolation=[
            {"page": "sources/home-service-record.md",
             "reason": "fixture no-update", "date": "2026-06-24"}]),
    ),
    args=(), sync_provenance=True,
    expect=("suppressed",), absent=("sources/home-service-record.md:",),
)
run_case(
    # An adjudicated home record whose source is now fully integrated is no
    # longer a candidate, so its entry must surface as DEAD, not as "used".
    "home-record-adjudication-dead-when-integrated",
    lambda r: (
        seed_home_record_isolation(r),
        write_home_operations_consumer(r),
        write_adjudications(r, reviewed_home_record_isolation=[
            {"page": "sources/home-service-record.md",
             "reason": "fixture no-update", "date": "2026-06-24"}]),
    ),
    args=(), sync_provenance=True,
    expect=("reviewed_home_record_isolation: sources/home-service-record.md",),
    absent=("sources/home-service-record.md:",),
)

# ---- Tier 2: unconsumed source pages (general isolation invariant) ----
UNCONSUMED_LABEL = ("source pages not consumed by any non-source entity page "
                    "(wire an authored link or adjudicate)")
UNCONSUMED_GAMMA = ("sources/gamma.md: no authored link from any non-source "
                    "entity page")

run_case(
    # gamma has no inbound links at all in the base fixture, so it must fire.
    "unconsumed-source-fires",
    None, args=(), expect=(UNCONSUMED_GAMMA,),
)
run_case(
    "unconsumed-source-entity-link-passes",
    lambda r: append(r, "wiki/concepts/alpha.md", "\n- Related: [[gamma]]\n"),
    args=(), expect=(UNCONSUMED_LABEL + ": 0",),
)
run_case(
    # A sibling source's link is filing, not consumption: gamma stops being an
    # orphan but must still fire here. Reverting the non-source scope makes
    # this pass vacuously and re-opens the batch-ingest blind spot (three
    # receipt clusters passed the orphan check this way, 2026-07-08 audit).
    "unconsumed-source-peer-link-still-fires",
    lambda r: write_peer_source(r, source_name="gamma"),
    args=(), expect=(UNCONSUMED_GAMMA,),
    absent=("      sources/gamma.md\n",),
)
run_case(
    # A generated Referenced-by echo on an entity page is not consumption.
    "unconsumed-source-generated-backlink-ignored",
    lambda r: append(r, "wiki/concepts/alpha.md",
                     "\n## Referenced by\n\n**sources/**  [[gamma]]\n"),
    args=(), expect=(UNCONSUMED_GAMMA,),
)
run_case(
    "unconsumed-source-suppressed-by-adjudication",
    lambda r: write_adjudications(r, reviewed_unconsumed_sources=[
        {"page": "sources/gamma.md", "reason": "fixture standalone record",
         "date": "2026-07-08"}]),
    args=(), expect=("suppressed",),
    absent=(UNCONSUMED_GAMMA,
            "reviewed_unconsumed_sources: sources/gamma.md"),
)
run_case(
    # An accepted orphan is a fortiori an accepted standalone: one adjudication
    # suppresses both signals, no duplicate entry required.
    "unconsumed-source-accepted-orphan-suppresses",
    lambda r: write_adjudications(r, accepted_orphans=[
        {"page": "sources/gamma.md", "reason": "fixture", "date": "2026-06-11"}]),
    args=(), absent=(UNCONSUMED_GAMMA,),
)
run_case(
    # An adjudicated source that later gains a real consumer is no longer a
    # candidate, so its entry must surface as DEAD, not as "used".
    "unconsumed-adjudication-dead-when-consumed",
    lambda r: (
        append(r, "wiki/concepts/alpha.md", "\n- Related: [[gamma]]\n"),
        write_adjudications(r, reviewed_unconsumed_sources=[
            {"page": "sources/gamma.md", "reason": "fixture standalone record",
             "date": "2026-07-08"}]),
    ),
    args=(),
    expect=("reviewed_unconsumed_sources: sources/gamma.md",),
    absent=(UNCONSUMED_GAMMA,),
)
run_case(
    "unconsumed-adjudication-stale-fires",
    lambda r: write_adjudications(r, reviewed_unconsumed_sources=[
        {"page": "sources/renamed-unconsumed.md", "reason": "x",
         "date": "2026-07-08"}]),
    expect_code=1, expect=("adjudication-stale", "renamed-unconsumed"),
)

# ---- Tier 2: positive cases for categories that previously had none ----
# Shared body text long enough to push two derived pages over the 0.35 Jaccard
# near-duplicate bar (the token set must overlap heavily).
NEAR_DUP_BODY = (
    "Capital allocation strategy across diversified portfolio assets requires "
    "balancing concentrated thesis positions against broad index exposure while "
    "managing sequence risk, liquidity buffers, taxable rebalancing thresholds, "
    "and withdrawal timing throughout the accumulation and decumulation phases."
)
run_case(
    # code:eval-lint#3: near-duplicate category had no firing case. Two derived
    # (non-source) concept pages sharing the same dense body exceed the Jaccard
    # bar and surface as a near-duplicate pair.
    "near-duplicate-pair-surfaces",
    lambda r: (
        edit(r, "wiki/concepts/delta-one.md", "Delta one body.", NEAR_DUP_BODY),
        edit(r, "wiki/concepts/delta-two.md", "Delta two body.", NEAR_DUP_BODY),
    ),
    args=(), expect=("concepts/delta-one.md", "concepts/delta-two.md", "jaccard"),
)
run_case(
    # code:eval-lint#3: confidence_upgrade category had no firing case. A
    # low-confidence non-source page with >=2 inbound links is flagged as an
    # upgrade candidate. delta-one already has inbound from alpha and delta-three.
    "confidence-upgrade-surfaces",
    lambda r: (
        edit(r, "wiki/concepts/delta-one.md", "confidence: medium", "confidence: low"),
        edit(r, "wiki/concepts/delta-one.md", "Delta one body.",
             "Delta one body. Confidence is low here for the fixture."),
    ),
    args=(), expect=("confidence:low with >=2 inbound", "concepts/delta-one.md (3 inbound)"),
)
run_case(
    # The Open questions / gaps mandate is Tier-1 (SCHEMA requires it on every
    # non-source page): removing the heading fails the gate.
    "missing-open-questions-fails-tier1",
    lambda r: edit(r, "wiki/concepts/alpha.md",
                   "## Open questions / gaps", "## Notes"),
    expect_code=1, expect=("open-questions", "missing Open questions / gaps section"),
)
run_case(
    # Sources are exempt from the Open-questions mandate (gamma has none).
    "sources-exempt-from-open-questions",
    None,
    absent=("sources/gamma.md: missing Open questions",),
)
run_case(
    # signal_thin had no case: every fixture page is under 80 words, so the
    # "(Nw)" listing must name them. Deleting the signal removes the marker.
    "thin-page-surfaces",
    None,
    args=(), expect=("thin pages (<80 words):", "concepts/alpha.md ("),
)
run_case(
    # signal_uncited had no case: a page with empty sources and no authored
    # body links must surface. The clean fixture has zero uncited pages.
    "uncited-surfaces",
    lambda r: (
        (r / "wiki" / "concepts" / "uncited-fixture.md").write_text(
            '---\ntitle: "Uncited"\ntype: concept\ncreated: 2026-06-01\n'
            'updated: 2026-06-01\nsources: []\ntags: [fixture]\n'
            'confidence: medium\nagent_use_cases:\n  - lint eval fixture\n---\n\n'
            'Uncited fixture body with no links and no sources at all.\n\n'
            '## Open questions / gaps\n\n- Fixture page; no real questions.\n'
        ),
        add_index_row(r, "concepts/uncited-fixture.md", "uncited fixture"),
    ),
    args=(), expect=("uncited (no sources, no body links): 1",
                     "concepts/uncited-fixture.md"),
)
run_case(
    # A block-style sources: list is flattened to '' by the key parser, but the
    # page is cited: it must NOT surface as uncited.
    "block-sourced-page-not-uncited",
    lambda r: (
        (r / "wiki" / "concepts" / "block-sourced-fixture.md").write_text(
            '---\ntitle: "Block sourced"\ntype: concept\ncreated: 2026-06-01\n'
            'updated: 2026-06-01\nsources:\n  - "experience: block-style fixture"\n'
            'tags: [fixture]\n'
            'confidence: medium\nagent_use_cases:\n  - lint eval fixture\n---\n\n'
            'Block-sourced fixture body with no links.\n\n'
            '## Open questions / gaps\n\n- Fixture page; no real questions.\n'
        ),
        add_index_row(r, "concepts/block-sourced-fixture.md", "block sourced fixture"),
    ),
    args=(), expect=("uncited (no sources, no body links): 0",),
)
run_case(
    # reviewed_near_duplicates suppression path had no case.
    "near-duplicate-suppressed",
    lambda r: (
        edit(r, "wiki/concepts/delta-one.md", "Delta one body.", NEAR_DUP_BODY),
        edit(r, "wiki/concepts/delta-two.md", "Delta two body.", NEAR_DUP_BODY),
        write_adjudications(r, reviewed_near_duplicates=[
            {"pair": ["concepts/delta-one.md", "concepts/delta-two.md"],
             "reason": "fixture", "date": "2026-06-11"}]),
    ),
    args=(), expect=("suppressed",),
    absent=("concepts/delta-one.md  ~  concepts/delta-two.md",),
)
run_case(
    # reviewed_confidence_low suppression path had no case.
    "confidence-upgrade-suppressed",
    lambda r: (
        edit(r, "wiki/concepts/delta-one.md", "confidence: medium", "confidence: low"),
        edit(r, "wiki/concepts/delta-one.md", "Delta one body.",
             "Delta one body. Confidence is low here for the fixture."),
        write_adjudications(r, reviewed_confidence_low=[
            {"page": "concepts/delta-one.md", "reason": "fixture", "date": "2026-06-11"}]),
    ),
    args=(), expect=("suppressed",), absent=("concepts/delta-one.md (3 inbound)",),
)
run_case(
    # A [[link]] inside a code fence is a syntax example, not a graph edge:
    # gamma must STAY an orphan when the only "link" to it is fenced. Before the
    # shared strip_code_spans rule reached the outbound scan, this fenced link
    # suppressed the orphan signal.
    "code-fence-link-is-not-an-edge",
    lambda r: append(r, "wiki/concepts/alpha.md",
                     "\n```\nSyntax example: [[gamma]] inside a fence.\n```\n"),
    args=(), expect=("      sources/gamma.md\n",),
)
run_case(
    # review_due Tier-2 surface: a page whose review_by has passed is listed.
    "review-due-surfaces",
    lambda r: edit(r, "wiki/concepts/alpha.md", "updated: 2026-06-01",
                   "updated: 2026-06-01\nreview_by: 2020-01-01"),
    args=(), expect=("outcome reviews due (review_by has passed; run the review workflow): 1",
                     "concepts/alpha.md (review_by 2020-01-01"),
)
run_case(
    # adjudication_dead: an entry that suppresses nothing (alpha has inbound
    # links, so it is not an orphan) is reported as inert residue.
    "adjudication-dead-surfaces",
    lambda r: write_adjudications(r, accepted_orphans=[
        {"page": "concepts/alpha.md", "reason": "fixture", "date": "2026-06-11"}]),
    args=(), expect=("adjudication entries suppressing nothing",
                     "accepted_orphans: concepts/alpha.md"),
)
run_case(
    # Dormant-by-design categories (hub_pages, reviewed_status_drift) suppress
    # event-driven candidates that legitimately go quiet between events; they
    # are excluded from the dead-entry report (decided 2026-07-02).
    "adjudication-dead-skips-dormant-categories",
    lambda r: write_adjudications(
        r,
        hub_pages=[{"page": "concepts/alpha.md", "reason": "fixture",
                    "date": "2026-06-11"}],
        reviewed_status_drift=[{"pair": ["concepts/alpha.md", "concepts/beta.md"],
                                "reason": "fixture", "date": "2026-06-11"}],
    ),
    args=(), absent=("hub_pages: concepts/alpha.md",
                     "reviewed_status_drift: concepts/alpha.md"),
)


def write_burst_log(root, ingests, then_synthesis=False, trailing_ingests=0):
    lines = ["# Log\n\n"]
    day = 1
    for _ in range(ingests):
        lines.append(f"## [2026-03-{day:02d}] ingest | fixture source {day}\nBody.\n\n")
        day += 1
    if then_synthesis:
        lines.append(f"## [2026-03-{day:02d}] synthesis | fixture pass\nBody.\n\n")
        day += 1
    for _ in range(trailing_ingests):
        lines.append(f"## [2026-03-{day:02d}] ingest | fixture source {day}\nBody.\n\n")
        day += 1
    (root / "wiki" / "log.md").write_text("".join(lines))


run_case(
    # synthesis_due: an ingest burst with no synthesis pass following fires.
    "synthesis-due-burst-fires",
    lambda r: write_burst_log(r, ingests=8),
    args=(), expect=("ingest burst with no synthesis pass following", "8 ingest entries"),
)
run_case(
    # A synthesis entry resets the count: burst then synthesis then a few
    # ingests stays quiet.
    "synthesis-due-reset-by-synthesis-entry",
    lambda r: write_burst_log(r, ingests=8, then_synthesis=True, trailing_ingests=3),
    args=(), absent=("ingest entries since the last synthesis pass",),
)
run_case(
    # The plain-pipe header form ("## date | type | ...") is a recognized live
    # form and must count toward the burst exactly like the bracketed form.
    "synthesis-due-plain-pipe-headers-fire",
    lambda r: (r / "wiki" / "log.md").write_text(
        "# Log\n\n" + "".join(
            f"## 2026-03-{d:02d} | ingest | fixture source {d}\nBody.\n\n"
            for d in range(1, 9))),
    args=(), expect=("ingest burst with no synthesis pass following",
                     "8 ingest entries"),
)
run_case(
    # One below the burst threshold stays quiet.
    "synthesis-due-below-threshold-quiet",
    lambda r: write_burst_log(r, ingests=7),
    args=(), absent=("ingest entries since the last synthesis pass",),
)

# ---- Tier 2: meta-maintenance signals ----
def write_log(root, lines):
    (root / "wiki" / "log.md").write_text(
        "".join(f"line {i}\n" for i in range(1, lines + 1))
    )


def fixture_entity_count(root, folder):
    return sum(1 for p in get_entity_pages(root / "wiki") if p.parent.name == folder)


CONCEPT_FIXTURE_COUNT = fixture_entity_count(FIXTURE, "concepts")
SOURCE_FIXTURE_COUNT = fixture_entity_count(FIXTURE, "sources")


run_case(
    "log-rotation-due-fires",
    lambda r: write_log(r, 601),
    args=(), expect=("log rotation due: 1",
                     "wiki/log.md has 601 lines; threshold is 600"),
)
run_case(
    "log-rotation-due-byte-threshold-fires",
    lambda r: (r / "wiki" / "log.md").write_text("# Log\n\n## [2026-06-01] ingest | huge\n" + ("x" * 100_050) + "\n"),
    args=(), expect=("log rotation due: 1", "threshold is 100000"),
)
run_case(
    "log-rotation-below-threshold-clean",
    lambda r: write_log(r, 600),
    args=(), expect=("log rotation due: 0",),
    absent=("wiki/log.md has",),
)
run_case(
    "log-absent-clean-fixture-passes",
    None,
    args=(), expect=("log rotation due: 0",),
    absent=("wiki/log.md has",),
)
run_case(
    "sourcing-queue-count-drift-fires",
    lambda r: write_sourcing_queue(
        r, "<!-- lint:entity-count folder=concepts count=99 -->"
    ),
    args=(), expect=("sourcing queue entity count drift: 1",
                     f"folder concepts declares 99 but actual count is {CONCEPT_FIXTURE_COUNT}"),
)
run_case(
    "sourcing-queue-count-drift-clean",
    lambda r: write_sourcing_queue(
        r,
        "<!-- lint:entity-count folder=concepts "
        f"count={fixture_entity_count(r, 'concepts')} -->",
    ),
    args=(), expect=("sourcing queue entity count drift: 0",),
    absent=("folder concepts declares",),
)
run_case(
    "sourcing-queue-count-drift-multiple-markers-only-stale-fires",
    lambda r: write_sourcing_queue(
        r,
        "<!-- lint:entity-count folder=concepts count=99 -->",
        f"<!-- lint:entity-count folder=sources count={SOURCE_FIXTURE_COUNT} -->",
    ),
    args=(), expect=("sourcing queue entity count drift: 1",
                     f"folder concepts declares 99 but actual count is {CONCEPT_FIXTURE_COUNT}"),
    absent=("folder sources declares",),
)
run_case(
    "sourcing-queue-count-bad-folder-fails-tier1",
    lambda r: write_sourcing_queue(
        r, "<!-- lint:entity-count folder=unknown count=0 -->"
    ),
    expect_code=1, expect=("sourcing-queue-count-marker", "unknown folder"),
)
run_case(
    "sourcing-queue-count-missing-folder-fails-tier1",
    lambda r: write_sourcing_queue(
        r, "<!-- lint:entity-count count=0 -->"
    ),
    expect_code=1, expect=("sourcing-queue-count-marker", "missing folder"),
)
run_case(
    "sourcing-queue-count-bad-count-fails-tier1",
    lambda r: write_sourcing_queue(
        r, "<!-- lint:entity-count folder=concepts count=many -->"
    ),
    expect_code=1, expect=("sourcing-queue-count-marker", "not an integer"),
)
run_case(
    "sourcing-queue-count-negative-count-fails-tier1",
    lambda r: write_sourcing_queue(
        r, "<!-- lint:entity-count folder=concepts count=-3 -->"
    ),
    args=(), expect_code=1,
    expect=("sourcing-queue-count-marker", "non-negative",
            "sourcing queue entity count drift: 0"),
    absent=("folder concepts declares",),
)
run_case(
    "sourcing-queue-count-missing-count-fails-tier1",
    lambda r: write_sourcing_queue(
        r, "<!-- lint:entity-count folder=concepts -->"
    ),
    expect_code=1, expect=("sourcing-queue-count-marker", "missing count"),
)
run_case(
    "sourcing-queue-count-duplicate-folder-fails-tier1",
    lambda r: write_sourcing_queue(
        r,
        "<!-- lint:entity-count folder=concepts count=5 -->",
        "<!-- lint:entity-count folder=concepts count=5 -->",
    ),
    expect_code=1, expect=("sourcing-queue-count-marker", "duplicate folder"),
)


raise SystemExit(finish_lint_eval())
