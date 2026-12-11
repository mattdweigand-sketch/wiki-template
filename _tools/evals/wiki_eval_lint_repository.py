#!/usr/bin/env python3
"""Seeded evals for lint repository structure and Git boundaries."""

import sys as _sys
from pathlib import Path as _Path
if str(_Path(__file__).resolve().parents[1]) not in _sys.path:
    _sys.path.insert(0, str(_Path(__file__).resolve().parents[1]))

from eval_lint_fixture import *

# ---- Tier 1: index-row uniqueness ----
run_case(
    "index-duplicate-row-fails-tier1",
    lambda r: add_index_row(r, "concepts/alpha.md", "duplicate row"),
    expect_code=1, expect=("index-duplicate", "multiple index.md rows"),
)

# ---- Tier 1: log entry headers (the grammar rotate_log.py cuts at) ----
def write_log_text(root, text):
    (root / "wiki" / "log.md").write_text(text)


run_case(
    "log-entry-header-bad-heading-fails-tier1",
    lambda r: write_log_text(
        r,
        "# Log\n\n## [2026-06-01] ingest | ok\nBody.\n\n## Random Section\nBody.\n",
    ),
    expect_code=1, expect=("log-entry-header", "not a recognized log entry header"),
)
run_case(
    "log-entry-header-valid-forms-pass-tier1",
    lambda r: write_log_text(
        r,
        "# Log\n\n## [2026-06-01] ingest | ok\nBody.\n\n## 2026-06-02 | plain form\nBody.\n",
    ),
)
run_case(
    # rotate_log's cuts are fence-unaware, so ANY fenced '## ' line in log.md
    # is a hazard: a fenced date-shaped header would become a bogus cut point.
    "log-entry-header-fenced-line-fails-tier1",
    lambda r: write_log_text(
        r,
        "# Log\n\n## [2026-06-01] ingest | ok\nBody.\n\n"
        "```\n## [2026-06-02] fenced example\n```\n",
    ),
    expect_code=1, expect=("log-entry-header", "fenced '## ' line"),
)

# ---- Tier 1: structured stale-text sweep proof on new ingest log entries ----
run_case(
    "stale-sweep-impossible-log-date-fails-cleanly",
    lambda r: write_log_text(
        r,
        "# Log\n\n## [2026-06-31] ingest | fixture source\n"
        "Stale-text sweep: status=completed; "
        "commands=[\"rg -n -i -- 'old wording' wiki/\"]; "
        "hit_count=0; pages_fixed=[]; historical_no_change_hits=[]\n",
    ),
    expect_code=1, expect=("stale-sweep-proof", "real calendar date"),
)
run_case(
    "stale-sweep-completed-proof-passes-tier1",
    lambda r: write_log_text(
        r,
        "# Log\n\n## [2026-07-05] ingest | fixture source\n"
        "Stale-text sweep: status=completed; "
        "commands=[\"rg -n -i -- 'old wording' wiki/\"]; "
        "hit_count=0; pages_fixed=[]; historical_no_change_hits=[]\n",
    ),
)
run_case(
    "stale-sweep-not-applicable-proof-passes-tier1",
    lambda r: write_log_text(
        r,
        "# Log\n\n## [2026-07-05] ingest | fixture source\n"
        'Stale-text sweep: status=not_applicable; '
        'reason="source did not resolve an open current-state claim"\n',
    ),
)
run_case(
    "stale-sweep-missing-hit-count-fails-tier1",
    lambda r: write_log_text(
        r,
        "# Log\n\n## [2026-07-05] ingest | fixture source\n"
        "Stale-text sweep: status=completed; "
        "commands=[\"rg -n -i -- 'old wording' wiki/\"]; "
        "pages_fixed=[]; historical_no_change_hits=[]\n",
    ),
    expect_code=1, expect=("stale-sweep-proof", "missing field(s): hit_count"),
)
run_case(
    "stale-sweep-malformed-json-array-fails-tier1",
    lambda r: write_log_text(
        r,
        "# Log\n\n## [2026-07-05] ingest | fixture source\n"
        "Stale-text sweep: status=completed; commands=[rg -n -i old wiki/]; "
        "hit_count=1; pages_fixed=[]; historical_no_change_hits=[]\n",
    ),
    expect_code=1, expect=("stale-sweep-proof",
                           "commands must be a JSON array of strings"),
)
run_case(
    "stale-sweep-non-rg-command-fails-tier1",
    lambda r: write_log_text(
        r,
        "# Log\n\n## [2026-07-05] ingest | fixture source\n"
        "Stale-text sweep: status=completed; "
        "commands=[\"echo stale sweep passed\"]; hit_count=0; "
        "pages_fixed=[]; historical_no_change_hits=[]\n",
    ),
    expect_code=1,
    expect=("stale-sweep-proof", "commands entries must be rg evidence"),
)
run_case(
    "stale-sweep-wrong-root-fails-tier1",
    lambda r: write_log_text(
        r,
        "# Log\n\n## [2026-07-05] ingest | fixture source\n"
        "Stale-text sweep: status=completed; "
        "commands=[\"rg -n -i -- 'old wording' raw\"]; hit_count=0; "
        "pages_fixed=[]; historical_no_change_hits=[]\n",
    ),
    expect_code=1,
    expect=("stale-sweep-proof", "commands entries must search the wiki root"),
)
run_case(
    "stale-sweep-extra-rg-flag-fails-tier1",
    lambda r: write_log_text(
        r,
        "# Log\n\n## [2026-07-05] ingest | fixture source\n"
        "Stale-text sweep: status=completed; "
        "commands=[\"rg -n -i -g '!*' -- 'old wording' wiki\"]; hit_count=0; "
        "pages_fixed=[]; historical_no_change_hits=[]\n",
    ),
    expect_code=1,
    expect=("stale-sweep-proof", "commands entries must use exactly -n -i"),
)
run_case(
    "stale-sweep-old-pre-cutoff-ingest-ignored",
    lambda r: write_log_text(
        r,
        "# Log\n\n## [2026-07-04] ingest | fixture source\nBody.\n",
    ),
)
run_case(
    "stale-sweep-non-ingest-log-entry-ignored",
    lambda r: write_log_text(
        r,
        "# Log\n\n## [2026-07-05] maintenance | fixture pass\nBody.\n",
    ),
)

# ---- Tier 1: home-record registry integrity ----
run_case(
    "home-records-missing-file-fails-tier1",
    lambda r: (r / "wiki" / "_state" / "home-records.json").unlink(),
    expect_code=1, expect=("home-records", "missing home-record registry"),
)
run_case(
    "home-records-bad-shape-fails-tier1",
    lambda r: register_home_records(r, consumer_slugs="not-a-list"),
    expect_code=1, expect=("home-records", "'consumer_slugs' must be a list of strings"),
)
run_case(
    "home-records-missing-page-fails-tier1",
    lambda r: register_home_records(r, consumer_slugs=["ghost-page"]),
    expect_code=1, expect=("home-records", "entry references missing page 'ghost-page'"),
)
run_case(
    "sourcing-queue-count-plural-near-miss-fails-tier1",
    lambda r: write_sourcing_queue(
        r, "<!-- lint:entity-counts folder=concepts count=5 -->"
    ),
    expect_code=1, expect=("sourcing-queue-count-marker", "malformed entity-count marker"),
)
run_case(
    "sourcing-queue-count-spaced-near-miss-fails-tier1",
    lambda r: write_sourcing_queue(
        r, "<!-- lint: entity-count folder=concepts count=5 -->"
    ),
    expect_code=1, expect=("sourcing-queue-count-marker", "malformed entity-count marker"),
)
run_case(
    "sourcing-queue-absent-clean-fixture-passes",
    None,
    args=(), expect=("sourcing queue entity count drift: 0",),
    absent=("sourcing-queue-count-marker", "folder concepts declares"),
)

# ---- Tier 2: owner-registry Status-note coverage (content:staleness#1/#4) ----
run_case(
    # A registered current-state owner with no parseable **Status (date)** note
    # is surfaced (non-blocking). The fixture owner concepts/beta.md ships
    # without one. Removing the owner_status_missing check stops this firing.
    "owner-without-status-note-surfaces",
    None,
    args=(), expect_code=0,
    # The bare, exactly-indented listing line is unique to this check (the thin
    # and orphan listings carry a "(Nw)" suffix or different framing), so it
    # disappears if owner_status_missing stops firing.
    expect=("retire from the registry): 1", "\n      concepts/beta.md\n"),
)
run_case(
    # Negative: once the owner page carries a dated Status note it is no longer
    # flagged, and the suite still exits 0.
    "owner-with-status-note-not-flagged",
    lambda r: append(r, "wiki/concepts/beta.md",
                     "\n**Status (2026-06-20):** Beta is current.\n"),
    args=(), expect_code=0,
    absent=("      concepts/beta.md\n",),
)
run_case(
    # O1 guard: an empty owner registry is structurally valid (Tier-1 passes),
    # but it silently disables the whole current-state drift family. The fixture
    # has entity pages, so emptying the registry must surface the warning. The
    # "drift detection is inert" phrasing is unique to the item line (the label
    # says "disabled"), so it only appears when the check actually fires.
    "empty-owner-registry-surfaces",
    lambda r: write_current_state_owners(r, []),
    args=(), expect_code=0,
    expect=("drift detection is inert",),
)
run_case(
    # Negative: a populated registry (fixture default) does not surface the
    # empty-registry warning, and the suite still exits 0.
    "populated-owner-registry-not-flagged",
    None,
    args=(), expect_code=0,
    absent=("drift detection is inert",),
)

# ---- Tier 2: review_by enrollment for decisions/goals ----
# A dense body (>=80 authored words) plus an inbound link from alpha keep the
# seeded goal out of the thin and orphan listings, so its only appearance in
# lint output is the enrollment signal. That isolation is what lets the negative
# case assert the page vanishes entirely once review_by is set.
GOAL_BODY = (
    "This fixture goal exists to exercise the review_by enrollment signal. It "
    "carries a deliberately dense body so it clears the thin-page threshold and "
    "its only appearance in lint output comes from the enrollment check rather "
    "than the orphan or thin listings. The goal describes a dated target whose "
    "realized outcome should eventually be graded against what actually happened "
    "instead of standing on self-assessed confidence forever, which is exactly "
    "the population the outcome-review loop is meant to enroll and surface for "
    "periodic grading by a human reviewer working the maintenance review task."
)


def seed_goal_without_review_by(root):
    (root / "wiki" / "goals").mkdir(exist_ok=True)
    (root / "wiki" / "goals" / "target.md").write_text(
        '---\ntitle: "Target"\ntype: goal\ncreated: 2026-06-01\nupdated: 2026-06-01\n'
        'sources: ["experience: lint eval fixture"]\ntags: [fixture]\nconfidence: medium\n'
        'agent_use_cases:\n  - lint eval fixture\n---\n\n'
        f'{GOAL_BODY}\n\n'
        '## Open questions / gaps\n\n- Fixture page; no real questions.\n')
    append(root, "wiki/index.md", "| [target.md](goals/target.md) | fixture goal |\n")
    append(root, "wiki/concepts/alpha.md", "- Related: [[target]]\n")


run_case(
    "ordinary-goal-review-enrollment-is-optional",
    seed_goal_without_review_by,
    args=(), expect_code=0,
    absent=("with no review_by", "goals/target.md"),
)


def seed_resolved_prediction(root: Path) -> None:
    seed_goal_without_review_by(root)
    edit(root, "wiki/goals/target.md", "type: goal", "type: decision")
    (root / "wiki/decisions").mkdir(exist_ok=True)
    (root / "wiki/goals/target.md").rename(root / "wiki/decisions/target.md")
    edit(root, "wiki/index.md", "goals/target.md", "decisions/target.md")
    edit(root, "wiki/decisions/target.md", "confidence: medium",
         "confidence: medium\nauthority_kind: none\n"
         "authority_freshness: predictive\nreview_by: 2020-01-01")
    edit(root, "wiki/decisions/target.md",
         "authority_freshness: predictive\nreview_by: 2020-01-01",
         "authority_freshness: event-log")


run_case(
    "resolved-prediction-can-leave-review",
    seed_resolved_prediction,
    args=(), expect_code=0,
    absent=("with no review_by", "decisions/target.md", "requires review_by"),
)
run_case(
    # Optional enrollment with a future date remains quiet.
    "review-by-present-not-flagged",
    lambda r: (
        seed_goal_without_review_by(r),
        edit(r, "wiki/goals/target.md", "confidence: medium",
             "confidence: medium\nauthority_kind: none\nreview_by: 2026-12-31"),
    ),
    args=(), expect_code=0,
    absent=("goals/target.md",),
)

run_case(
    "capture-policy-missing-fails-tier1",
    lambda r: (r / "_meta/capture-policy.json").unlink(),
    expect_code=1, expect=("capture-policy", "cannot read capture policy"),
)
run_case(
    "capture-policy-boolean-threshold-fails-tier1",
    lambda r: edit(r, "_meta/capture-policy.json", '"minimum_analysis_words": 301',
                   '"minimum_analysis_words": true'),
    expect_code=1, expect=("capture-policy", "positive integer"),
)

# ---- Tier 2: owner self-drift (Status note newer than the owner's updated:) ----
run_case(
    # The fixture owner concepts/beta.md (updated 2026-06-01) gets a Status note
    # dated later, so its declared freshness lags its own latest status. Removing
    # signal_owner_self_drift stops the label and detail line, failing this case.
    "owner-self-drift-fires",
    lambda r: append(r, "wiki/concepts/beta.md",
                     "\n**Status (2026-06-25):** Beta status is newer than its updated date.\n"),
    args=(), expect_code=0,
    expect=("newer than their own updated:",
            "concepts/beta.md (status 2026-06-25 newer than updated 2026-06-01)"),
)
run_case(
    # Negative/precision: when updated: is at or after the Status note date the
    # owner is not flagged, so the check is directional, not just "has a note".
    "owner-self-drift-not-flagged-when-updated-fresh",
    lambda r: (
        append(r, "wiki/concepts/beta.md",
               "\n**Status (2026-06-25):** Beta status note.\n"),
        edit(r, "wiki/concepts/beta.md", "updated: 2026-06-01", "updated: 2026-06-30"),
    ),
    args=(), expect_code=0,
    # expect the self-drift label (proves the check actually ran, so this case
    # also fails if the check is silently removed), absent the detail (proves
    # beta was not flagged). "newer than updated" is unique to the detail line:
    # status_drift says "freshness" and the label says "their own updated:".
    expect=("newer than their own updated:",),
    absent=("newer than updated",),
)
run_case(
    # A **Status (date)** that appears only inside a fenced code block (a format
    # example, not a real note) must not count: latest_status_date strips code
    # spans, so the owner is still 'missing a status note' and is NOT
    # self-drift-flagged. Reverting the strip_code_spans call makes the fenced
    # date count, which drops the owner_status_missing hit (bare beta line) and
    # adds a spurious self-drift hit ("newer than updated") -- so this fails both
    # ways if the strip is removed.
    "code-fenced-status-note-ignored",
    lambda r: append(r, "wiki/concepts/beta.md",
                     "\n```\n**Status (2026-06-25):** documentation example, not real.\n```\n"),
    args=(), expect_code=0,
    expect=("\n      concepts/beta.md\n",),
    absent=("newer than updated",),
)

# ---- Tier 1: meta-page dangling links (promoted from Tier-2; gates commit) ----
run_case(
    "meta-dangling-link-fires",
    lambda r: append(r, "wiki/index.md", "\nSee [[no-such-meta-target]] for details.\n"),
    expect_code=1, expect=("meta-dangling-link", "index.md: [[no-such-meta-target]]"),
)
run_case(
    "meta-dangling-ignores-folder-and-code",
    lambda r: append(r, "wiki/index.md", "\nRouting: [[concepts/]]. Example: `[[demo]]`.\n"),
    expect_code=0, absent=("index.md: [[concepts/]]", "index.md: [[demo]]"),
)
run_case(
    # content:links#3: an in-code-span [[link]] on a META page must not fire
    # even when its target is a real-looking but nonexistent slug.
    "meta-dangling-in-code-span-ignored",
    lambda r: append(r, "wiki/index.md",
                     "\nSyntax example: `[[some-undefined-meta-demo]]`.\n"),
    expect_code=0, absent=("some-undefined-meta-demo",),
)
run_case(
    "meta-dangling-rich-code-ignored",
    lambda r: append(
        r,
        "wiki/index.md",
        "\nDouble ``[[double-meta-decoy]]``.\n"
        "~~~\n[[tilde-meta-decoy]]\n~~~\n"
        "````python\n``` inner literal\n[[four-meta-decoy]]\n````\n",
    ),
    expect_code=0,
    absent=("double-meta-decoy", "tilde-meta-decoy", "four-meta-decoy"),
)

def check_raw_tracked_fires():
    """Seed a tracked raw file in the shared Git-backed fixture.

    Missing Git prerequisites fail the eval rather than skipping the guard.
    """
    with tempfile.TemporaryDirectory(prefix="wiki-rawtracked-") as td:
        root = Path(td)
        copy_fixture(root)
        try:
            subprocess.run(["git", "init", "-q"], cwd=root,
                           check=True, capture_output=True)
            (root / "raw").mkdir(exist_ok=True)
            (root / "raw" / "leak.pdf").write_text("secret")
            subprocess.run(["git", "add", "-f", "raw/leak.pdf"], cwd=root,
                           check=True, capture_output=True)
        except (OSError, subprocess.SubprocessError) as e:
            fail_prerequisite(
                "raw-tracked-fires", f"git prerequisite unavailable: {type(e).__name__}"
            )
            return
        proc = subprocess.run([sys.executable, str(LINT), "--tier1"],
                              cwd=root, text=True, capture_output=True)
        ok = (proc.returncode == 1 and "raw-tracked" in proc.stdout
              and "leak.pdf" in proc.stdout)
        results.append(("raw-tracked-fires", ok))
        print(("PASS " if ok else "FAIL ") + "raw-tracked-fires")
        if not ok:
            print(f"  exit {proc.returncode}; stdout: {proc.stdout[:300]}")


def check_raw_tracked_case_variant_fires():
    """The raw no-commit guard must catch case variants such as Raw/ too:
    default git pathspecs are case-sensitive even when core.ignorecase=true."""
    with tempfile.TemporaryDirectory(prefix="wiki-rawtracked-case-") as td:
        root = Path(td)
        copy_fixture(root)
        try:
            subprocess.run(["git", "init", "-q"], cwd=root,
                           check=True, capture_output=True)
            subprocess.run(["git", "config", "core.ignorecase", "true"], cwd=root,
                           check=True, capture_output=True)
            shutil.rmtree(root / "raw")
            (root / "Raw").mkdir()
            (root / "Raw" / "leak.pdf").write_text("secret")
            subprocess.run(["git", "add", "-f", "Raw/leak.pdf"], cwd=root,
                           check=True, capture_output=True)
        except (OSError, subprocess.SubprocessError) as e:
            fail_prerequisite(
                "raw-tracked-case-variant-fires",
                f"git prerequisite unavailable: {type(e).__name__}",
            )
            return
        proc = subprocess.run([sys.executable, str(LINT), "--tier1"],
                              cwd=root, text=True, capture_output=True)
        ok = (proc.returncode == 1 and "raw-tracked" in proc.stdout
              and "Raw/leak.pdf" in proc.stdout)
        results.append(("raw-tracked-case-variant-fires", ok))
        print(("PASS " if ok else "FAIL ") + "raw-tracked-case-variant-fires")
        if not ok:
            print(f"  exit {proc.returncode}; stdout: {proc.stdout[:300]}")


# ---- Phase 5: fail-closed structure and governed Tier-1 data ----
run_case(
    "configured-layout-drift-fails-tier1",
    lambda r: (r / "wiki/teams").rmdir(),
    expect_code=1,
    expect=("entity-configuration", "governed entity folders missing: teams"),
    absent=("Traceback",),
)
run_case(
    "direct-entity-junk-file-fails",
    lambda r: (r / "wiki/concepts/illegal.bin").write_bytes(b"junk"),
    expect_code=1,
    expect=("wiki-structure", "wiki/concepts/illegal.bin", "non-.md"),
    absent=("Traceback",),
)
run_case(
    "empty-direct-entity-directory-fails",
    lambda r: (r / "wiki/concepts/nested").mkdir(),
    expect_code=1,
    expect=("wiki-structure", "wiki/concepts/nested", "directory"),
    absent=("Traceback",),
)
run_case(
    "direct-entity-broken-symlink-fails",
    lambda r: (r / "wiki/concepts/escape.md").symlink_to(r / "missing-target.md"),
    args=(),
    expect_code=1,
    expect=("wiki-structure", "wiki/concepts/escape.md", "special entry"),
    absent=("Traceback",),
)
run_case(
    "direct-entity-directory-symlink-fails",
    lambda r: (r / "wiki/concepts/directory-link.md").symlink_to(
        r / "wiki/concepts", target_is_directory=True
    ),
    args=(),
    expect_code=1,
    expect=("wiki-structure", "wiki/concepts/directory-link.md", "special entry"),
    absent=("Traceback",),
)

for case_name, registry, marker in (
    ("raw-buckets-list-top-level-fails", [], "top level must be a JSON object"),
    ("raw-buckets-empty-object-fails", {}, "nonempty string 'description'"),
    (
        "raw-buckets-empty-buckets-fails",
        {"description": "fixture", "buckets": {}},
        "'buckets' must be a nonempty object",
    ),
    (
        "raw-buckets-bad-key-fails",
        {"description": "fixture", "buckets": {"Bad Bucket": "fixture"}},
        "bucket key 'Bad Bucket' is not kebab-case",
    ),
    (
        "raw-buckets-blank-description-fails",
        {"description": "  ", "buckets": {"notes": "fixture"}},
        "nonempty string 'description'",
    ),
    (
        "raw-buckets-blank-bucket-description-fails",
        {"description": "fixture", "buckets": {"notes": "  "}},
        "bucket 'notes' needs a nonempty string description",
    ),
):
    run_case(
        case_name,
        lambda r, value=registry: write_raw_buckets(r, value),
        expect_code=1,
        expect=("raw-buckets", marker),
        absent=("Traceback",),
    )

run_case(
    "raw-buckets-duplicate-json-key-fails",
    lambda r: (r / "_meta/raw-buckets.json").write_text(
        '{"description":"fixture","buckets":{"notes":"one","notes":"two"}}'
    ),
    expect_code=1,
    expect=("raw-buckets", "duplicate JSON key"),
    absent=("Traceback",),
)


def remove_registered_raw_bucket(root: Path) -> None:
    shutil.rmtree(root / "raw/notes")


run_case(
    "registered-raw-bucket-missing-from-tree-fires",
    remove_registered_raw_bucket,
    expect_code=1,
    expect=("raw-structure", "raw/notes", "registered raw/ bucket is missing"),
)


def replace_registered_raw_bucket_with_symlink(root: Path) -> None:
    shutil.rmtree(root / "raw/notes")
    (root / "raw/notes").symlink_to(root / "wiki", target_is_directory=True)


run_case(
    "registered-raw-bucket-symlink-cannot-satisfy-registry",
    replace_registered_raw_bucket_with_symlink,
    expect_code=1,
    expect=("raw-structure", "raw/notes", "symlink", "registered raw/ bucket is missing"),
)

for page, field in (
    ("wiki/concepts/alpha.md", "title"),
    ("wiki/concepts/alpha.md", "type"),
    ("wiki/concepts/alpha.md", "created"),
    ("wiki/concepts/alpha.md", "updated"),
    ("wiki/concepts/alpha.md", "confidence"),
    ("wiki/sources/gamma.md", "source_type"),
):
    for suffix, replacement in (("blank", ""), ("quote-only", "''")):
        run_case(
            f"required-{field}-{suffix}-fails",
            lambda r, rel=page, key=field, value=replacement: edit(
                r, rel, next(
                    line for line in (r / rel).read_text().splitlines()
                    if line.startswith(f"{key}:")
                ), f"{key}: {value}"
            ),
            expect_code=1,
            expect=("frontmatter", f"{field} must be a nonempty scalar"),
            absent=("Traceback",),
        )

for meta_name in sorted(META_PAGES):
    run_case(
        f"non-utf8-meta-{meta_name.lower()}-fails-cleanly",
        lambda r, name=meta_name: (r / "wiki" / f"{name}.md").write_bytes(b"\xff"),
        expect_code=1,
        expect=("meta-encoding", f"wiki/{meta_name}.md", "not valid UTF-8"),
        absent=("Traceback",),
    )

for case_name, updates, marker in (
    ("home-description-blank-fails", {"description": "  "}, "'description' must be a nonempty string"),
    ("home-records-slug-blank-fails", {"records_slug": "''"}, "'records_slug' must be a nonempty string"),
    ("home-record-tag-blank-fails", {"record_tag": ""}, "'record_tag' must be a nonempty string"),
    ("home-record-prefix-blank-fails", {"record_raw_prefix": ""}, "'record_raw_prefix' must be a nonempty string"),
    ("home-service-prefixes-empty-fails", {"service_raw_prefixes": []}, "'service_raw_prefixes' must be a nonempty list"),
    ("home-service-tags-empty-fails", {"service_marker_tags": []}, "'service_marker_tags' must be a nonempty list"),
    ("home-consumers-empty-fails", {"consumer_slugs": []}, "'consumer_slugs' must be a nonempty list"),
    ("home-consumers-blank-fails", {"consumer_slugs": ["beta", "  "]}, "'consumer_slugs' entries must be nonempty strings"),
    ("home-consumers-duplicate-fails", {"consumer_slugs": ["beta", "beta"]}, "'consumer_slugs' entries must be unique"),
    ("home-records-slug-nonkebab-fails", {"records_slug": "Bad Slug"}, "'records_slug' must be kebab-case"),
    ("home-consumer-slug-nonkebab-fails", {"consumer_slugs": ["Bad Slug"]}, "consumer slug 'Bad Slug' must be kebab-case"),
    ("home-record-tag-nonkebab-fails", {"record_tag": "Bad Tag"}, "'record_tag' must be kebab-case"),
    ("home-service-tag-nonkebab-fails", {"service_marker_tags": ["Bad Tag"]}, "service marker tag 'Bad Tag' must be kebab-case"),
):
    run_case(
        case_name,
        lambda r, values=updates: write_home_registry(r, **values),
        expect_code=1,
        expect=("home-records", marker),
        absent=("Traceback",),
    )

for case_name, value in (
    ("home-prefix-no-trailing-slash-fails", "raw/notes"),
    ("home-prefix-double-trailing-slash-fails", "raw/notes//"),
    ("home-prefix-absolute-fails", "/raw/notes/"),
    ("home-prefix-backslash-fails", "raw\\notes\\"),
    ("home-prefix-dot-component-fails", "raw/./notes/"),
    ("home-prefix-dotdot-component-fails", "raw/../notes/"),
    ("home-prefix-uri-fails", "file:raw/notes/"),
):
    run_case(
        case_name,
        lambda r, prefix=value: write_home_registry(r, record_raw_prefix=prefix),
        expect_code=1,
        expect=("home-records", "'record_raw_prefix' must be a canonical repo-relative raw directory prefix"),
        absent=("Traceback",),
    )

run_case(
    "home-service-prefix-invalid-fails",
    lambda r: write_home_registry(r, service_raw_prefixes=["raw/notes"]),
    expect_code=1,
    expect=("home-records", "'service_raw_prefixes' must be a canonical repo-relative raw directory prefix"),
    absent=("Traceback",),
)

run_case(
    "sourcing-marker-duplicate-attribute-fails",
    lambda r: write_sourcing_queue(
        r, "<!-- lint:entity-count folder=concepts folder=sources count=5 -->"
    ),
    expect_code=1,
    expect=("sourcing-queue-count-marker", "duplicate attribute 'folder'"),
    absent=("Traceback",),
)
run_case(
    "sourcing-marker-unknown-attribute-fails",
    lambda r: write_sourcing_queue(
        r, "<!-- lint:entity-count folder=concepts count=5 extra=yes -->"
    ),
    expect_code=1,
    expect=("sourcing-queue-count-marker", "unknown attribute 'extra'"),
    absent=("Traceback",),
)
run_case(
    "sourcing-marker-unparsed-attribute-text-fails",
    lambda r: write_sourcing_queue(
        r, "<!-- lint:entity-count folder=concepts stray count=5 -->"
    ),
    expect_code=1,
    expect=("sourcing-queue-count-marker", "malformed attribute text"),
    absent=("Traceback",),
)

LONG_QUOTE_PREFIX = (
    "This deliberately long shared quote prefix contains enough normalized words "
    "and characters to extend well beyond the former eighty character identity boundary"
)
LONG_QUOTE_ONE = LONG_QUOTE_PREFIX + " before ending with the first distinct conclusion."
LONG_QUOTE_TWO = LONG_QUOTE_PREFIX + " before ending with the second distinct conclusion."


def seed_long_quote_identity(root):
    edit(
        root,
        "wiki/concepts/beta.md",
        "Beta body text for the lint eval fixture.",
        f'Beta body text for the lint eval fixture. "{LONG_QUOTE_ONE}" '
        f'(source: [[gamma]])\n\n"{LONG_QUOTE_TWO}" (source: [[gamma]])',
    )
    write_adjudications(root, reviewed_quotes=[{
        "page": "concepts/beta.md",
        "quote": LONG_QUOTE_ONE,
        "reason": "fixture full-identity suppression",
        "date": "2026-07-11",
    }])


run_case(
    "long-quotes-sharing-eighty-character-prefix-stay-distinct",
    seed_long_quote_identity,
    args=(),
    expect_code=0,
    expect=(
        "quote mismatches (quoted text not verbatim in cited source): 1",
        "adjudicated, suppressed via wiki/_state/lint-adjudications.json: 1",
    ),
    absent=("adjudication_dead", "Traceback"),
)


def check_git_failure_inside_worktree_fails():
    """A failed Git invariant query cannot look clean once worktree status is known."""
    real_git = shutil.which("git")
    if real_git is None:
        fail_prerequisite(
            "git-failure-inside-worktree-fails", "git prerequisite unavailable"
        )
        return
    with tempfile.TemporaryDirectory(prefix="wiki-git-failure-") as td:
        root = Path(td)
        copy_fixture(root)
        subprocess.run([real_git, "init", "-q"], cwd=root, check=True, capture_output=True)
        fake_bin = root / "tmp" / "fake-bin"
        fake_bin.mkdir(parents=True)
        fake_git = fake_bin / "git"
        fake_git.write_text(
            "#!/bin/sh\n"
            "if [ \"$1\" = \"rev-parse\" ]; then echo true; exit 0; fi\n"
            "if [ \"$1\" = \"ls-files\" ]; then echo forced failure >&2; exit 73; fi\n"
            f'exec "{real_git}" "$@"\n'
        )
        fake_git.chmod(0o755)
        env = os.environ.copy()
        env["PATH"] = str(fake_bin) + os.pathsep + env.get("PATH", "")
        proc = subprocess.run(
            [sys.executable, str(LINT), "--tier1"],
            cwd=root,
            text=True,
            capture_output=True,
            env=env,
        )
        output = proc.stdout + proc.stderr
        ok = (
            proc.returncode == 1
            and "raw-tracked" in output
            and "git ls-files failed inside worktree" in output
            and "Traceback" not in output
        )
        results.append(("git-failure-inside-worktree-fails", ok))
        print(("PASS " if ok else "FAIL ") + "git-failure-inside-worktree-fails")
        if not ok:
            print(f"  exit {proc.returncode}; output: {output[:500]}")


check_raw_tracked_fires()
check_raw_tracked_case_variant_fires()
check_git_failure_inside_worktree_fails()

prerequisite_probe = []
fail_prerequisite("probe", "unavailable", sink=prerequisite_probe, emit=False)
results.append(("git-unavailable-never-counts-as-pass",
                prerequisite_probe == [("probe", False)]))
print(("PASS " if results[-1][1] else "FAIL ")
      + "git-unavailable-never-counts-as-pass")

raise SystemExit(finish_lint_eval())
