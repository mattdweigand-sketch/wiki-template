#!/usr/bin/env python3
"""Behavior tests and optional repo-local live retrieval benchmark for _tools/wiki_lookup.py."""

from __future__ import annotations

import argparse
import contextlib
import io
import json
import os
import shutil
import statistics
import sys
import tempfile
import time
import unittest
from pathlib import Path

from eval_lib import REPO_ROOT, run_unittest
import wiki_lookup
import wiki_ops

BENCHMARK_REL = "_meta/lookup-benchmark.json"


class EmptyBenchmark(ValueError):
    """A configured benchmark must exercise at least one query."""


def load_live_benchmark_queries(
    repo_root: Path = REPO_ROOT, bench_path: Path | None = None
) -> list[tuple[str, str, tuple[str, ...], tuple[str, ...]]]:
    """Load (mode, query, expected, expected_snippet) rows from _meta/lookup-benchmark.json (or bench_path)."""
    path = bench_path if bench_path is not None else (repo_root / BENCHMARK_REL)
    try:
        path.lstat()
    except FileNotFoundError as exc:
        if bench_path is not None:
            raise ValueError(f"benchmark file not found: {path}") from exc
        return []
    if not path.is_file():
        raise ValueError(f"expected a benchmark file at {path}")
    raw = json.loads(path.read_text(encoding="utf-8"))
    rows = raw.get("queries") if isinstance(raw, dict) else None
    if not isinstance(rows, list):
        raise ValueError(f"{path}: expected JSON object with 'queries' list")
    if not rows:
        raise EmptyBenchmark(f"{path}: configured benchmark contains no queries")
    out: list[tuple[str, str, tuple[str, ...], tuple[str, ...]]] = []
    for idx, item in enumerate(rows):
        if not isinstance(item, dict):
            raise ValueError(f"{path}: query #{idx} must be an object")
        mode = item.get("mode", "query")
        query = item.get("query")
        expected = item.get("expected")
        expected_snippet = item.get("expected_snippet")
        if mode not in ("query", "glossary") or not isinstance(query, str) or not query.strip():
            raise ValueError(f"{path}: query #{idx} has invalid mode or query")
        if not isinstance(expected, list) or not expected or not all(isinstance(e, str) and e.strip() for e in expected):
            raise ValueError(f"{path}: query #{idx} must have nonempty string list 'expected'")
        if expected_snippet is not None and (
            not isinstance(expected_snippet, list)
            or not expected_snippet
            or not all(isinstance(s, str) and s.strip() for s in expected_snippet)
        ):
            raise ValueError(f"{path}: query #{idx} optional 'expected_snippet' must be a nonempty string list")
        out.append((mode, query, tuple(expected), tuple(expected_snippet or ())))
    return out


def _extract_ranked_paths(mode: str, output: str) -> list[str]:
    paths: list[str] = []
    for line in output.splitlines():
        s = line.strip()
        if mode == "glossary":
            if s.startswith("wiki/glossary.md:") and "|" in s:
                parts = [p.strip() for p in s.split("|")]
                if len(parts) >= 3:
                    paths.append(parts[2])
        else:
            if s.startswith("wiki/") and ":" in s and not s.startswith("wiki/index.md:"):
                paths.append(s.split(":", 1)[0])
            elif s.startswith("wiki/index.md:") and "](" in s:
                frag = s.split("](", 1)[1].split(")", 1)[0]
                paths.append("wiki/" + frag)
    return paths


def _extract_path_snippets(mode: str, output: str) -> dict[str, str]:
    snippets: dict[str, str] = {}
    current_key: str | None = None
    for line in output.splitlines():
        s = line.strip()
        if mode == "glossary":
            if s.startswith("wiki/glossary.md:") and "|" in s:
                parts = [p.strip() for p in s.split("|")]
                current_key = parts[2] if len(parts) >= 3 else None
                if current_key is not None:
                    snippets.setdefault(current_key, "")
                continue
        else:
            if s.startswith("wiki/") and ":" in s and not s.startswith("wiki/index.md:"):
                current_key = s.split(":", 1)[0]
                snippets.setdefault(current_key, "")
                continue
        if current_key is not None and line.startswith("  "):
            snippets[current_key] = (snippets[current_key] + " " + s).strip()
        else:
            current_key = None
    return snippets


def run_live_benchmark(repo_root: Path = REPO_ROOT, bench_path: Path | None = None) -> dict[str, float]:
    queries = load_live_benchmark_queries(repo_root, bench_path=bench_path)
    if not queries:
        print(f"Live benchmark skipped. No {BENCHMARK_REL} yet. Add the first real question once the wiki can answer it.")
        return {
            "queries": 0.0,
            "top1": 0.0,
            "top3": 0.0,
            "mrr": 0.0,
            "misses": 0.0,
            "snippet_total": 0.0,
            "snippet_pass": 0.0,
            "p50_ms": 0.0,
            "p90_ms": 0.0,
            "max_ms": 0.0,
        }

    top1 = 0
    top3 = 0
    mrr_sum = 0.0
    snippet_total = 0
    snippet_pass = 0
    latencies_ms: list[float] = []
    misses: list[tuple[str, str, list[str]]] = []
    snippet_misses: list[tuple[str, str, list[str], str]] = []

    # Warm once so latency reflects steady-state SQLite query performance
    warm_q = queries[0][1]
    wiki_lookup.lookup_wiki_query(repo_root, warm_q, limit=5)

    for mode, q, expected, expected_snippet in queries:
        t0 = time.perf_counter()
        if mode == "glossary":
            out = wiki_lookup.lookup_wiki_glossary(repo_root, q, limit=5)
        else:
            out = wiki_lookup.lookup_wiki_query(repo_root, q, limit=5)
        latencies_ms.append((time.perf_counter() - t0) * 1000.0)
        ranked = _extract_ranked_paths(mode, out)
        matched_item = next((item for item in ranked if item in expected), None)
        rank = (ranked.index(matched_item) + 1) if matched_item is not None else None
        if rank == 1:
            top1 += 1
        if rank is not None and rank <= 3:
            top3 += 1
        if rank is not None:
            mrr_sum += 1.0 / rank
        else:
            misses.append((mode, q, ranked[:3]))
        if expected_snippet:
            snippet_total += 1
            snippets = _extract_path_snippets(mode, out)
            snip = snippets.get(matched_item, "") if matched_item is not None else ""
            folded = snip.casefold()
            missing = [needle for needle in expected_snippet if needle.casefold() not in folded]
            if not missing:
                snippet_pass += 1
            else:
                snippet_misses.append((mode, q, missing, snip[:140]))

    total = len(queries)
    sorted_lat = sorted(latencies_ms)
    p90_idx = min(len(sorted_lat) - 1, int(0.9 * len(sorted_lat)))
    stats = {
        "queries": float(total),
        "top1": top1 / total,
        "top3": top3 / total,
        "mrr": mrr_sum / total,
        "misses": float(len(misses)),
        "snippet_total": float(snippet_total),
        "snippet_pass": float(snippet_pass),
        "p50_ms": statistics.median(latencies_ms),
        "p90_ms": sorted_lat[p90_idx],
        "max_ms": max(latencies_ms),
    }
    snip_str = f" | Snippets={snippet_pass}/{snippet_total}" if snippet_total else ""
    print(
        f"Live benchmark ({total} queries, engine=fts5-query): "
        f"Top-1={top1}/{total} ({100 * stats['top1']:.1f}%) | "
        f"Top-3={top3}/{total} ({100 * stats['top3']:.1f}%) | "
        f"MRR={stats['mrr']:.3f}{snip_str} | "
        f"p50={stats['p50_ms']:.1f} ms | p90={stats['p90_ms']:.1f} ms | max={stats['max_ms']:.1f} ms"
    )
    if misses:
        print(f"Misses ({len(misses)}):")
        for mode, q, got in misses[:12]:
            print(f"  [{mode}] {q!r} -> got {got}")
    if snippet_misses:
        print(f"Snippet misses ({len(snippet_misses)}):")
        for mode, q, missing, preview in snippet_misses[:12]:
            print(f"  [{mode}] {q!r} missing {missing!r} in {preview!r}")
    return stats


def _build_fixture(root: Path) -> None:
    """Build a domain-neutral mini wiki using only the 4 universal core folders."""
    (root / "_meta").mkdir(parents=True, exist_ok=True)
    shutil.copy2(REPO_ROOT / "_meta/entity-catalog.json", root / "_meta/entity-catalog.json")
    (root / "_meta/aliases.json").write_text(
        json.dumps({
            "groups": [
                ["car", "auto", "vehicle", "sedan"],
                ["house", "home", "dwelling"],
                ["ops", "operations"],
            ]
        }),
        encoding="utf-8",
    )
    for folder in ("analyses", "concepts", "decisions", "sources"):
        (root / "wiki" / folder).mkdir(parents=True, exist_ok=True)

    (root / "wiki/overview.md").write_text(
        "---\ntitle: Overview\ntype: overview\n---\n# Overview\n\n## Current Chapter\n\nFocusing on durable systems.\n",
        encoding="utf-8",
    )
    (root / "wiki/_maintenance").mkdir(parents=True, exist_ok=True)
    (root / "wiki/_maintenance/contradictions.md").write_text(
        "---\ntitle: Contradictions\ntype: contradictions\n---\n# Contradictions\n\n## Open\n\nPolicy clause conflict. See [[overview]].\n",
        encoding="utf-8",
    )
    (root / "wiki/concepts/agent-harness.md").write_text(
        "---\ntitle: The Agent Harness\ntype: concept\ncreated: 2026-05-01\nupdated: 2026-05-01\n"
        "sources: [src-one]\ntags: [harness, runtime]\nconfidence: high\n"
        "agent_use_cases:\n  - evaluating agent harness architecture\n---\n"
        "The system around the model weights.\n\n## Core Loop\n\nRuntime, tools, and memory.\n\n## Related pages\n\n- [[src-one]]\n",
        encoding="utf-8",
    )
    (root / "wiki/decisions/alpha-unrelated-harness.md").write_text(
        "---\ntitle: Alpha Unrelated Choice\ntype: decision\ncreated: 2026-05-01\nupdated: 2026-05-01\n"
        "sources: [experience: self]\ntags: [misc]\nconfidence: high\n"
        "agent_use_cases:\n  - misc decision\n---\n"
        "Mentions agent and harness once in passing while discussing something else.\n\n## Related pages\n\n- [[agent-harness]]\n",
        encoding="utf-8",
    )
    (root / "wiki/concepts/fleet-vehicles.md").write_text(
        "---\ntitle: Fleet Vehicle Maintenance\ntype: concept\ncreated: 2026-05-01\nupdated: 2026-05-01\n"
        "sources: [experience: self]\ntags: [vehicles]\nauthority_freshness: current-state\nconfidence: high\n"
        "agent_use_cases:\n  - fleet vehicle repairs\n---\n"
        "## Fleet Vehicles\n\nBlue sedan windshield replaced at Acme Glass.\nCarrier auto insurance policy active.\n",
        encoding="utf-8",
    )
    (root / "wiki/analyses/old-pricing-draft.md").write_text(
        "---\ntitle: Old Pricing Draft\ntype: analysis\ncreated: 2026-05-01\nupdated: 2026-05-01\n"
        "sources: [experience: self]\ntags: [acme]\nauthority_kind: none\nauthority_freshness: deprecated\nconfidence: high\n"
        "agent_use_cases:\n  - historical draft\n---\n"
        "Acme pricing model and discount draft from ended proposal.\n",
        encoding="utf-8",
    )
    (root / "wiki/analyses/acme-pricing-scenarios.md").write_text(
        "---\ntitle: Acme Pricing Scenarios\ntype: analysis\ncreated: 2026-05-01\nupdated: 2026-05-01\n"
        "sources: [experience: self]\ntags: [acme, pricing]\nauthority_freshness: current-state\nconfidence: high\n"
        "agent_use_cases:\n  - evaluating Acme pricing outcomes\n---\n"
        "## Outcome\n\nStandard annual tier selected.\n",
        encoding="utf-8",
    )
    (root / "wiki/sources/src-one.md").write_text(
        "---\ntitle: Harness Source Note\ntype: source\nsource_type: article\ncreated: 2026-05-01\nupdated: 2026-05-01\n"
        "sources: [web: https://example.com]\ntags: [harness]\nconfidence: high\n---\n"
        "A source summary mentioning agent harness and operations planning.\n",
        encoding="utf-8",
    )
    (root / "wiki/glossary.md").write_text(
        "# Glossary\n\n## Wiki Conventions\n\n### Route Policy\nMentions harness in body text.\n\n"
        "## Core Terms\n\n### Agent Harness\nThe runtime, tools, and memory loop around a model.\n",
        encoding="utf-8",
    )
    rendered, _, _, _, _ = wiki_ops.build_index_markdown(root)
    (root / "wiki/index.md").write_text(rendered, encoding="utf-8")


class LookupTests(unittest.TestCase):
    def test_configured_aliases_expand_bidirectionally(self) -> None:
        config = json.loads((REPO_ROOT / "_meta/aliases.json").read_text(encoding="utf-8"))
        groups = wiki_lookup._load_alias_groups(REPO_ROOT)
        self.assertEqual(len(groups), len(config["groups"]))
        for idx, group in enumerate(groups):
            self.assertEqual(len(group), len(config["groups"][idx]))
            for pos, member in enumerate(group):
                with self.subTest(group=idx, member=pos):
                    tokens = wiki_lookup._tokenize(member)
                    self.assertTrue(tokens)
                    self.assertTrue(wiki_lookup._build_term_groups(tokens, groups) == [group])

    def test_longest_alias_normalization(self) -> None:
        aliases = [["ops", "operations"], ["ops for cloud teams", "harness"]]
        tokens = wiki_lookup._tokenize("Agent OPS-for-cloud teams?")
        self.assertEqual(wiki_lookup._build_term_groups(tokens, aliases), [["agent"], aliases[1]])
        with tempfile.TemporaryDirectory() as td:
            root = Path(td).resolve()
            _build_fixture(root)
            (root / "_meta/aliases.json").write_text(json.dumps({"groups": aliases}), encoding="utf-8")
            expanded = wiki_lookup.lookup_wiki_query(root, "ops for cloud teams")
            self.assertEqual(_extract_ranked_paths("query", expanded), _extract_ranked_paths(
                "query", wiki_lookup.lookup_wiki_query(root, "harness")
            ))
            glossary = wiki_lookup.lookup_wiki_glossary(root, "ops for cloud teams")
            self.assertEqual(_extract_ranked_paths("glossary", glossary)[0], "Agent Harness")

    def test_mixed_partial_matches_and_pagination(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td).resolve()
            _build_fixture(root)
            query = "agent harness runtime"
            paths = _extract_ranked_paths("query", wiki_lookup.lookup_wiki_query(root, query))
            full = "wiki/concepts/agent-harness.md"
            self.assertIn(full, paths)
            self.assertIn("wiki/sources/src-one.md", paths)
            for offset, path in enumerate(paths):
                page = wiki_lookup.lookup_wiki_query(root, query, offset=offset, limit=1)
                self.assertEqual("[partial match]" in page, path != full)
                self.assertNotIn("No page matched", page)
            self.assertIn("[partial match]", wiki_lookup.lookup_wiki_query(root, "fleet uncatalogued"))
            glossary = wiki_lookup.lookup_wiki_glossary(root, "harness uncatalogued")
            self.assertEqual(glossary.count("[partial match]"), 2)
            self.assertIn("Agent Harness", _extract_ranked_paths("glossary", glossary))

    def test_normalization_stemming_aliases_bm25_meta_and_deprecation(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td).resolve()
            _build_fixture(root)

            # Punctuation & possessive stripping + deprecated demotion
            out_pr = wiki_lookup.lookup_wiki_query(root, "Acme's pricing?")
            paths_pr = _extract_ranked_paths("query", out_pr)
            self.assertEqual(paths_pr[0], "wiki/analyses/acme-pricing-scenarios.md")

            # Title/stem field weight beats earlier alphabetical mention
            out_ah = wiki_lookup.lookup_wiki_query(root, "agent harness")
            paths_ah = _extract_ranked_paths("query", out_ah)
            self.assertEqual(paths_ah[0], "wiki/concepts/agent-harness.md")

            # Plural stemming + alias expansion (car -> sedan/auto) + punctuation
            out_ws = wiki_lookup.lookup_wiki_query(root, "car windshields, Carrier?")
            paths_ws = _extract_ranked_paths("query", out_ws)
            self.assertEqual(paths_ws[0], "wiki/concepts/fleet-vehicles.md")
            self.assertIn("Fleet Vehicles", out_ws)
            self.assertRegex(out_ws, r"wiki/concepts/fleet-vehicles\.md:\d+-\d+")

            # Meta pages searchable (overview, contradictions)
            out_ch = wiki_lookup.lookup_wiki_query(root, "what is my current chapter?")
            self.assertEqual(_extract_ranked_paths("query", out_ch)[0], "wiki/overview.md")
            out_ct = wiki_lookup.lookup_wiki_query(root, "open contradictions")
            self.assertEqual(_extract_ranked_paths("query", out_ct)[0], "wiki/_maintenance/contradictions.md")

            # Glossary ranks heading match above body mention and strips punctuation
            out_gl = wiki_lookup.lookup_wiki_glossary(root, "harness?")
            gl_terms = _extract_ranked_paths("glossary", out_gl)
            self.assertEqual(gl_terms[0], "Agent Harness")

            # Query lookup searches tags & agent_use_cases
            out_uc = wiki_lookup.lookup_wiki_query(root, "fleet vehicle repairs")
            self.assertEqual(_extract_ranked_paths("query", out_uc)[0], "wiki/concepts/fleet-vehicles.md")

            # Instant backlinks lookup
            self.assertIn("_maintenance/: [[contradictions]]", wiki_lookup.lookup_wiki_backlinks(root, "overview"))
            out_bl = wiki_lookup.lookup_wiki_backlinks(root, "agent-harness")
            self.assertIn("[[alpha-unrelated-harness]]", out_bl)
            self.assertNotIn("[[src-one]]", out_bl)

    def test_porter_snippets_alias_header_boost_dirty_index_and_alias_no_rebuild(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td).resolve()
            _build_fixture(root)

            # 1. Porter-stemmed section selection ("pricing policies" -> "price policy", "funds" -> "fund")
            (root / "wiki/concepts/pricing-policy.md").write_text(
                "---\ntitle: Pricing Rules\ntype: concept\ncreated: 2026-05-01\nupdated: 2026-05-01\n"
                "sources: [experience: self]\ntags: [pricing]\nconfidence: high\nagent_use_cases:\n  - pricing\n---\n"
                "## Overview\n\nGeneral intro text.\n\n## Details\n\nOur price policy covers annual discounts and fund rebates.\n",
                encoding="utf-8",
            )
            out_pp = wiki_lookup.lookup_wiki_query(root, "pricing policies", limit=3)
            self.assertIn("wiki/concepts/pricing-policy.md", _extract_ranked_paths("query", out_pp))
            self.assertIn("Details", out_pp)
            self.assertIn("price policy", out_pp)

            # 2. Alias-expanded & Porter-stemmed header boost ("car insurance" -> "Auto Insurance")
            (root / "wiki/concepts/auto-insurance.md").write_text(
                "---\ntitle: Auto Insurance\ntype: concept\ncreated: 2026-05-01\nupdated: 2026-05-01\n"
                "sources: [experience: self]\ntags: [coverage]\nconfidence: high\nagent_use_cases:\n  - insurance\n---\n"
                "Active auto policy coverage details.\n",
                encoding="utf-8",
            )
            (root / "wiki/concepts/car-notes.md").write_text(
                "---\ntitle: Garage Notes\ntype: concept\ncreated: 2026-05-01\nupdated: 2026-05-01\n"
                "sources: [experience: self]\ntags: [garage]\nconfidence: high\nagent_use_cases:\n  - garage\n---\n"
                "Car insurance card is kept in the glovebox next to car insurance paperwork.\n",
                encoding="utf-8",
            )
            out_ci = wiki_lookup.lookup_wiki_query(root, "car insurance", limit=3)
            self.assertEqual(_extract_ranked_paths("query", out_ci)[0], "wiki/concepts/auto-insurance.md")

            # 3. Stale wiki/index.md row must never crash query, glossary, or backlinks
            (root / "wiki/index.md").write_text(
                (root / "wiki/index.md").read_text("utf-8")
                + "| [deleted-page.md](concepts/deleted-page.md) | Gone |\n",
                encoding="utf-8",
            )
            self.assertIn("wiki/concepts/auto-insurance.md", wiki_lookup.lookup_wiki_query(root, "car insurance"))
            self.assertIn("Agent Harness", wiki_lookup.lookup_wiki_glossary(root, "harness"))
            self.assertIn("[[alpha-unrelated-harness]]", wiki_lookup.lookup_wiki_backlinks(root, "agent-harness"))

            # 4. Editing _meta/aliases.json takes effect immediately without rebuilding SQLite cache
            db_path = root / "tmp/wiki-search.sqlite"
            before_stat = (db_path.stat().st_ino, db_path.stat().st_mtime_ns)
            (root / "_meta/aliases.json").write_text(
                json.dumps({"groups": [["car", "auto", "vehicle", "sedan", "jalopy"], ["house", "home", "dwelling"]]}),
                encoding="utf-8",
            )
            out_alias = wiki_lookup.lookup_wiki_query(root, "jalopy insurance", limit=3)
            self.assertEqual(_extract_ranked_paths("query", out_alias)[0], "wiki/concepts/auto-insurance.md")
            after_stat = (db_path.stat().st_ino, db_path.stat().st_mtime_ns)
            self.assertEqual(before_stat, after_stat)

            # 5. Source page with full title/stem match must not outrank current-state entity owner on whole-wiki query,
            #    deprecated source must always rank below identical active source, and --folder sources ranks active source #1
            (root / "wiki/concepts/benefits-profile.md").write_text(
                "---\ntitle: Employee Profile\ntype: concept\ncreated: 2026-05-01\nupdated: 2026-05-01\n"
                "sources: [dental-plan]\ntags: [benefits]\nauthority_freshness: current-state\n"
                "confidence: high\nagent_use_cases:\n  - checking active employee benefits\n---\n"
                "## Overview\n\nPrimary employee profile covering leave, payroll, equipment, and insurance policies.\n\n"
                "## Dental Plan\n\nActive dental plan policy is Acme Dental PPO under group #4401.\n",
                encoding="utf-8",
            )
            (root / "wiki/sources/dental-plan.md").write_text(
                "---\ntitle: Dental Plan\ntype: source\nsource_type: statement\n"
                "created: 2026-05-01\nupdated: 2026-05-01\nsources: [experience: self]\n"
                "tags: [benefits]\nconfidence: high\n---\n"
                "Annual dental plan renewal statement.\n",
                encoding="utf-8",
            )
            (root / "wiki/sources/dental-plan-2025.md").write_text(
                "---\ntitle: Dental Plan\ntype: source\nsource_type: statement\n"
                "created: 2025-05-01\nupdated: 2025-05-01\nsources: [experience: self]\n"
                "authority_freshness: deprecated\ntags: [benefits]\nconfidence: high\n---\n"
                "Annual dental plan renewal statement.\n",
                encoding="utf-8",
            )
            out_owner = wiki_lookup.lookup_wiki_query(root, "dental plan", limit=5)
            owner_paths = _extract_ranked_paths("query", out_owner)
            self.assertEqual(owner_paths[0], "wiki/concepts/benefits-profile.md")
            self.assertLess(
                owner_paths.index("wiki/sources/dental-plan.md"),
                owner_paths.index("wiki/sources/dental-plan-2025.md"),
            )
            out_src = wiki_lookup.lookup_wiki_query(root, "dental plan", folder="sources", limit=3)
            src_paths = _extract_ranked_paths("query", out_src)
            self.assertEqual(src_paths[0], "wiki/sources/dental-plan.md")
            self.assertEqual(src_paths[1], "wiki/sources/dental-plan-2025.md")

            # 6. Partial alias hit in another page's title ("home" vs "house") must not beat dedicated equipment owner
            #    when both pages match all query terms
            (root / "wiki/concepts/home-operations.md").write_text(
                "---\ntitle: Home Operations\ntype: concept\ncreated: 2026-05-01\nupdated: 2026-05-01\n"
                "sources: [experience: self]\ntags: [home, ops]\nauthority_freshness: current-state\nconfidence: high\n"
                "agent_use_cases:\n  - home operations routines\n---\n"
                "Check house shutoff valves, seasonal hot water drainage checklists, and heating reminders.\n",
                encoding="utf-8",
            )
            (root / "wiki/concepts/mechanical-systems.md").write_text(
                "---\ntitle: Mechanical Systems\ntype: concept\ncreated: 2026-05-01\nupdated: 2026-05-01\n"
                "sources: [experience: self]\ntags: [mechanical, plumbing]\nauthority_freshness: current-state\n"
                "confidence: high\nagent_use_cases:\n  - house heating and hot water equipment\n---\n"
                "## Hot Water Heater\n\nCondensing tankless gas unit heats domestic hot water for the house.\n",
                encoding="utf-8",
            )
            out_hw = wiki_lookup.lookup_wiki_query(root, "What heats the hot water at my house?", limit=5)
            hw_paths = _extract_ranked_paths("query", out_hw)
            self.assertEqual(hw_paths[0], "wiki/concepts/mechanical-systems.md")
            self.assertIn("Hot Water Heater", out_hw)
            self.assertIn("Condensing tankless gas unit", out_hw)

            # 7. Batched section snippet selection handles a frontmatter-only (0-section) doc alongside multi-section docs
            (root / "wiki/concepts/stub-plumbing.md").write_text(
                "---\ntitle: Stub Plumbing Hot Water House Heating\ntype: concept\ncreated: 2026-05-01\n"
                "updated: 2026-05-01\nsources: [experience: self]\ntags: [plumbing, heating]\nconfidence: high\n"
                "agent_use_cases:\n  - stub\n---\n",
                encoding="utf-8",
            )
            out_mix = wiki_lookup.lookup_wiki_query(root, "What heats the hot water at my house?", limit=5)
            self.assertIn("wiki/concepts/stub-plumbing.md:1-1 | Stub Plumbing Hot Water House Heating | Stub Plumbing Hot Water House Heating", out_mix)
            self.assertIn("Condensing tankless gas unit", out_mix)

    def test_cache_invalidates_on_file_edit_and_handles_percent_path(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = (Path(td) / "repo%20space").resolve()
            root.mkdir()
            _build_fixture(root)
            self.assertNotIn("zirconium", wiki_lookup.lookup_wiki_query(root, "zirconium"))
            p = root / "wiki/concepts/fleet-vehicles.md"
            p.write_text(p.read_text("utf-8") + "\nInstalled zirconium spark plugs.\n", encoding="utf-8")
            os.utime(p, (time.time() + 2, time.time() + 2))
            self.assertIn("wiki/concepts/fleet-vehicles.md", wiki_lookup.lookup_wiki_query(root, "zirconium"))

    def test_strict_skips_only_an_absent_default_benchmark(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td).resolve()
            config = root / BENCHMARK_REL
            config.parent.mkdir()
            args = ["--live-bench", "--strict"]
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                self.assertEqual(main(args, repo_root=root), 0)
            self.assertIn("Live benchmark skipped", buf.getvalue())
            self.assertIn("first real question", buf.getvalue())
            self.assertFalse(config.exists())
            self.assertFalse((root / "tmp").exists())
            with contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(main([*args, "--bench-file", str(config)], repo_root=root), 2)
                config.symlink_to(root / "missing.json")
                self.assertEqual(main(args, repo_root=root), 2)
                config.unlink()
                config.mkdir()
                self.assertEqual(main(args, repo_root=root), 2)
                config.rmdir()
                config.write_text("bad JSON")
                self.assertEqual(main(args, repo_root=root), 2)
                config.write_text('{"queries":[]}')
                self.assertEqual(main(args, repo_root=root), 1)

    def test_live_benchmark_loader_and_absent_file_handling(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td).resolve()
            _build_fixture(root)

            # Absent default benchmark file returns empty list and skips cleanly
            self.assertEqual(load_live_benchmark_queries(root), [])
            with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                stats_empty = run_live_benchmark(root)
            self.assertEqual(stats_empty["queries"], 0.0)

            # Populated benchmark file runs end-to-end
            (root / BENCHMARK_REL).write_text(
                json.dumps({
                    "queries": [
                        {"mode": "query", "query": "Acme's pricing?", "expected": ["wiki/analyses/acme-pricing-scenarios.md"]},
                        {"mode": "glossary", "query": "harness?", "expected": ["Agent Harness"]},
                    ]
                }),
                encoding="utf-8",
            )
            with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                stats = run_live_benchmark(root)
            self.assertEqual(stats["queries"], 2.0)
            self.assertEqual(stats["top1"], 1.0)

            # Malformed benchmark file raises ValueError
            bad = root / "bad.json"
            bad.write_text('{"queries": [{"mode": "bad", "query": "x", "expected": ["a"]}]}', encoding="utf-8")
            with self.assertRaises(ValueError):
                load_live_benchmark_queries(root, bench_path=bad)

            # CLI flag parsing: --bench-file=<missing> returns non-zero; --bench-file without --live-bench errors
            with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(main(["--live-bench", f"--bench-file={root / 'missing.json'}"]), 2)
                with self.assertRaises(SystemExit) as cm:
                    main([f"--bench-file={bad}"])
                self.assertEqual(cm.exception.code, 2)

            # Optional expected_snippet validation & scoring
            snip_bench = root / "snip-bench.json"
            snip_bench.write_text(
                json.dumps({
                    "queries": [
                        {
                            "mode": "query",
                            "query": "Acme's pricing?",
                            "expected": ["wiki/analyses/acme-pricing-scenarios.md"],
                            "expected_snippet": ["Standard annual tier"],
                        },
                        {
                            "mode": "query",
                            "query": "agent harness",
                            "expected": ["wiki/concepts/agent-harness.md"],
                            "expected_snippet": ["nonexistent-phrase-xyz"],
                        },
                    ]
                }),
                encoding="utf-8",
            )
            with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                snip_stats = run_live_benchmark(root, bench_path=snip_bench)
            self.assertEqual(snip_stats["snippet_total"], 2.0)
            self.assertEqual(snip_stats["snippet_pass"], 1.0)
            self.assertEqual(snip_stats["misses"], 0.0)

            # --strict requires --live-bench; fails (1) on snippet miss or page miss, passes (0) when clean
            with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                with self.assertRaises(SystemExit) as cm_strict:
                    main(["--strict"], repo_root=root)
                self.assertEqual(cm_strict.exception.code, 2)
                self.assertEqual(main(["--live-bench", "--strict", f"--bench-file={snip_bench}"], repo_root=root), 1)

            pass_bench = root / "pass-bench.json"
            pass_bench.write_text(
                json.dumps({
                    "queries": [
                        {
                            "mode": "query",
                            "query": "Acme's pricing?",
                            "expected": ["wiki/analyses/acme-pricing-scenarios.md"],
                            "expected_snippet": ["Standard annual tier"],
                        }
                    ]
                }),
                encoding="utf-8",
            )
            with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(main(["--live-bench", "--strict", f"--bench-file={pass_bench}"], repo_root=root), 0)

            # A second-place page must not silently pass a first-hit benchmark.
            second = root / "second.json"
            wrong = "wiki/analyses/old-pricing-draft.md"
            second.write_text(json.dumps({"queries": [{"query": "Acme's pricing?", "expected": [wrong]}]}))
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(run_live_benchmark(root, second)["top3"], 1.0)
                self.assertEqual(main(["--live-bench", "--strict", f"--bench-file={second}"], repo_root=root), 1)

            miss_bench = root / "miss-bench.json"
            miss_bench.write_text(
                json.dumps({
                    "queries": [
                        {"mode": "query", "query": "Acme's pricing?", "expected": ["wiki/concepts/agent-harness.md"]}
                    ]
                }),
                encoding="utf-8",
            )
            with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(main(["--live-bench", "--strict", f"--bench-file={miss_bench}"], repo_root=root), 1)

            empty_bench = root / "empty-bench.json"
            empty_bench.write_text('{"queries": []}', encoding="utf-8")
            with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(main(["--live-bench", "--strict", f"--bench-file={empty_bench}"], repo_root=root), 1)

            bad_snip = root / "bad-snip.json"
            bad_snip.write_text(
                json.dumps({"queries": [{"mode": "query", "query": "x", "expected": ["a"], "expected_snippet": []}]}),
                encoding="utf-8",
            )
            with self.assertRaises(ValueError):
                load_live_benchmark_queries(root, bench_path=bad_snip)

    def test_and_broadening_or_coverage_snippet_lead_and_unbounded_pagination(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td).resolve()
            _build_fixture(root)

            # 1. AND-starvation: overview mentions filler word "choose" with funds+portfolio,
            #    while owner page fund-lineup omits "choose". Broadening should surface fund-lineup.
            (root / "wiki/overview.md").write_text(
                "---\ntitle: Overview\ntype: overview\n---\n# Overview\n\n"
                "We choose funds for the portfolio carefully.\n",
                encoding="utf-8",
            )
            (root / "wiki/decisions/fund-lineup.md").write_text(
                "---\ntitle: Four-Fund Portfolio Lineup\ntype: decision\ncreated: 2026-05-01\nupdated: 2026-05-01\n"
                "sources: [experience: self]\ntags: [portfolio, funds]\nconfidence: high\n"
                "agent_use_cases:\n  - portfolio fund allocation\n---\n"
                "Core portfolio funds: Fund-A, Fund-B, Fund-C, Fund-D.\n",
                encoding="utf-8",
            )
            # 2. OR term-group coverage: 3-of-4 term match beats single rare verb ("shelve")
            (root / "wiki/decisions/archive-autonomy-project.md").write_text(
                "---\ntitle: Archive Autonomy Project\ntype: decision\ncreated: 2026-05-01\nupdated: 2026-05-01\n"
                "sources: [experience: self]\ntags: [wiki, autonomy, project]\nconfidence: high\n"
                "agent_use_cases:\n  - wiki autonomy project closure\n---\n"
                "The wiki autonomy project is closed permanently.\n",
                encoding="utf-8",
            )
            (root / "wiki/decisions/unrelated-shelve.md").write_text(
                "---\ntitle: Unrelated Shelve Decision\ntype: decision\ncreated: 2026-05-01\nupdated: 2026-05-01\n"
                "sources: [experience: self]\ntags: [misc]\nconfidence: high\n"
                "agent_use_cases:\n  - unrelated shelve note\n---\n"
                "We decided to shelve the shelving plan to shelve old shelves. Mentioned a car in passing.\n",
                encoding="utf-8",
            )
            # 3. Snippet lead-anchoring vs table row selection
            (root / "wiki/concepts/water-equipment.md").write_text(
                "---\ntitle: Mechanical Systems\ntype: concept\ncreated: 2026-05-01\nupdated: 2026-05-01\n"
                "sources: [experience: self]\ntags: [plumbing]\nconfidence: high\n"
                "agent_use_cases:\n  - mechanical equipment\n---\n"
                "## Water heater\n\n"
                "**Current unit (installed 2026-12-07):** Installed Acme Tankless X200 condensing tankless unit.\n\n"
                "Replaced unit (2009, history): older gas model removed.\n\n"
                "Date correction recorded 2026-11-12 for inspection note.\n\n"
                "Post-close ambiguity (resolved): hot water heater form mark mentioned hot water heater type.\n\n"
                "## Directory\n\n"
                "| Service | Vendor |\n"
                "|---|---|\n"
                "| Roofing | Alpha Roof |\n"
                "| Plumbing | Beta Pipe |\n"
                "| Pool service | Clear Blue Pool Care |\n",
                encoding="utf-8",
            )
            rendered, _, _, _, _ = wiki_ops.build_index_markdown(root)
            (root / "wiki/index.md").write_text(rendered, encoding="utf-8")

            out_funds = wiki_lookup.lookup_wiki_query(root, "Which funds did I choose for my portfolio?", limit=5)
            self.assertIn("wiki/decisions/fund-lineup.md", _extract_ranked_paths("query", out_funds)[:3])

            out_shelve = wiki_lookup.lookup_wiki_query(root, "Why did I shelve the wiki autonomy project?", limit=5)
            self.assertEqual(_extract_ranked_paths("query", out_shelve)[0], "wiki/decisions/archive-autonomy-project.md")

            out_wh = wiki_lookup.lookup_wiki_query(root, "hot water heater", limit=3)
            self.assertIn("Acme Tankless X200", out_wh)

            out_pool = wiki_lookup.lookup_wiki_query(root, "Clear Blue Pool Care", limit=3)
            self.assertIn("Clear Blue Pool Care", out_pool)

            # 3b. Duplicate alias-group terms ("car sedan ...") must not inflate group count or trigger broadening
            out_dup_alias = wiki_lookup.lookup_wiki_query(root, "car sedan windshield", limit=5)
            self.assertEqual(_extract_ranked_paths("query", out_dup_alias), ["wiki/concepts/fleet-vehicles.md"])

            # 3c. Opening prose summary beats later partial pre-decision checklist, while dedicated subtopic
            #     sections still win on entity+subtopic and full-coverage queries
            (root / "wiki/decisions/acme-vendor-choice.md").write_text(
                "---\ntitle: Select Acme Cloud Vendor\ntype: decision\ncreated: 2025-01-10\nupdated: 2025-09-20\n"
                "sources: [experience: self]\ntags: [infrastructure, acme]\nconfidence: high\n"
                "agent_use_cases:\n  - reviewing Acme vendor decision\n---\n"
                "Acme cloud pilot concluded September 20, 2025 after annual renewal review.\n\n"
                "Selected the proposal March 14 at $120,000 annual spend.\n\n"
                "## What Must Be Learned Before Deciding\n\n"
                "- Scope: whether the platform fits Acme roadmap and team capacity.\n"
                "- Pricing: base tier, overages, and commitment length.\n\n"
                "## Support framework\n\n"
                "Acme proposal includes 24x7 SLA support and dedicated onboarding.\n",
                encoding="utf-8",
            )
            rendered_vendor, _, _, _, _ = wiki_ops.build_index_markdown(root)
            (root / "wiki/index.md").write_text(rendered_vendor, encoding="utf-8")
            out_vendor = wiki_lookup.lookup_wiki_query(
                root, "What did we decide about the Acme platform proposal?", limit=3
            )
            self.assertEqual(_extract_ranked_paths("query", out_vendor)[0], "wiki/decisions/acme-vendor-choice.md")
            self.assertIn("concluded September 20, 2025", out_vendor)
            self.assertIn("Selected the proposal", out_vendor)
            self.assertNotIn("What Must Be Learned Before Deciding", out_vendor)

            out_support = wiki_lookup.lookup_wiki_query(root, "Acme support", limit=3)
            self.assertEqual(_extract_ranked_paths("query", out_support)[0], "wiki/decisions/acme-vendor-choice.md")
            self.assertIn("Support framework", out_support)
            self.assertIn("24x7 SLA support", out_support)

            out_full_cov = wiki_lookup.lookup_wiki_query(root, "Acme proposal support", limit=3)
            self.assertEqual(_extract_ranked_paths("query", out_full_cov)[0], "wiki/decisions/acme-vendor-choice.md")
            self.assertIn("Support framework", out_full_cov)

            # 4. Unbounded pagination beyond 200 matching pages
            for i in range(205):
                (root / f"wiki/sources/bulk-{i:03d}.md").write_text(
                    f"---\ntitle: Bulk {i}\ntype: source\nsource_type: notes\ncreated: 2026-05-01\nupdated: 2026-05-01\n"
                    "sources: [experience: self]\ntags: [bulk]\nconfidence: high\n---\n"
                    f"Shared sentinelword record number {i}.\n",
                    encoding="utf-8",
                )
            rendered2, _, _, _, _ = wiki_ops.build_index_markdown(root)
            (root / "wiki/index.md").write_text(rendered2, encoding="utf-8")
            out_page2 = wiki_lookup.lookup_wiki_query(root, "sentinelword", limit=5, offset=200)
            self.assertIn("Matching pages: 205; offset: 200; returned: 5.", out_page2)

    def test_full_table_row_excerpt_and_use_case_ranking(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td).resolve()
            _build_fixture(root)
            filler = " ".join(f"item{i}" for i in range(80))
            (root / "wiki/concepts/fee-schedule.md").write_text(
                "---\ntitle: Fee Schedule\ntype: concept\ncreated: 2026-05-01\nupdated: 2026-05-01\n"
                "sources: [experience: self]\ntags: [fees]\nconfidence: high\n"
                "agent_use_cases:\n  - checking annual fee schedule amounts\n---\n"
                "## Rates\n\n"
                "| Category | Details |\n"
                "|---|---|\n"
                f"| Baseline | {filler} |\n"
                "| Priority | Renewal fee $425 flat annual total |\n",
                encoding="utf-8",
            )
            out_tbl = wiki_lookup.lookup_wiki_query(root, "Priority Renewal fee", limit=3)
            self.assertIn("$425 flat annual total", out_tbl)

            # Longer query favors the page whose agent_use_cases cover every matched concept.
            (root / "wiki/concepts/backup-runbook.md").write_text(
                "---\ntitle: Operations Guide\ntype: concept\ncreated: 2026-05-01\nupdated: 2026-05-01\n"
                "sources: [experience: self]\ntags: [ops]\nconfidence: high\n"
                "agent_use_cases:\n  - quarterly encrypted archive verification\n---\n"
                "Run quarterly encrypted archive verification before rotating storage.\n",
                encoding="utf-8",
            )
            (root / "wiki/concepts/general-notes.md").write_text(
                "---\ntitle: General Notes\ntype: concept\ncreated: 2026-05-01\nupdated: 2026-05-01\n"
                "sources: [experience: self]\ntags: [quarterly, encrypted, archive, verification]\nconfidence: high\n"
                "agent_use_cases:\n  - misc scratch notes\n---\n"
                "Quarterly reminder: encrypted archive verification, encrypted archive verification, quarterly archive.\n",
                encoding="utf-8",
            )
            out_uc = wiki_lookup.lookup_wiki_query(root, "quarterly encrypted archive verification", limit=3)
            self.assertEqual(_extract_ranked_paths("query", out_uc)[0], "wiki/concepts/backup-runbook.md")

    def test_accent_folding_and_corrupt_fts_index_error(self) -> None:
        import sqlite3

        with tempfile.TemporaryDirectory() as td:
            root = Path(td).resolve()
            _build_fixture(root)
            (root / "wiki/concepts/career-profile.md").write_text(
                "---\ntitle: Career Profile\ntype: concept\ncreated: 2026-05-01\nupdated: 2026-05-01\n"
                "sources: [experience: self]\ntags: [career]\nconfidence: high\n"
                "agent_use_cases:\n  - career summary\n---\n"
                "# Career Profile\n\nMaintains an updated resume and café notes.\n",
                encoding="utf-8",
            )
            rendered, _, _, _, _ = wiki_ops.build_index_markdown(root)
            (root / "wiki/index.md").write_text(rendered, encoding="utf-8")

            plain = _extract_ranked_paths("query", wiki_lookup.lookup_wiki_query(root, "resume", limit=5))
            accented = _extract_ranked_paths("query", wiki_lookup.lookup_wiki_query(root, "résumé", limit=5))
            self.assertEqual(accented, plain)
            self.assertEqual(accented[0], "wiki/concepts/career-profile.md")

            plain_cafe = _extract_ranked_paths("query", wiki_lookup.lookup_wiki_query(root, "cafe", limit=5))
            accented_cafe = _extract_ranked_paths("query", wiki_lookup.lookup_wiki_query(root, "café", limit=5))
            self.assertEqual(accented_cafe, plain_cafe)

            # Corrupt FTS shadow table while meta/files stay fresh; CLI must fail nonzero instead of returning 0 hits
            db_path = root / "tmp/wiki-search.sqlite"
            conn = sqlite3.connect(db_path)
            try:
                conn.execute("DROP TABLE docs_fts_data")
                conn.commit()
            finally:
                conn.close()
            err_buf = io.StringIO()
            with contextlib.redirect_stderr(err_buf), self.assertRaises(SystemExit) as cm:
                wiki_lookup.main(["query", "--query", "resume", "--repo-root", str(root)])
            self.assertEqual(cm.exception.code, 2)
            self.assertIn("tmp/wiki-search.sqlite", err_buf.getvalue())

    def test_backlinks_include_glossary_and_reject_unknown_slug(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td).resolve()
            _build_fixture(root)
            (root / "wiki/glossary.md").write_text(
                (root / "wiki/glossary.md").read_text("utf-8")
                + "\n### Linked Owner\n**Related:** [Agent Harness](concepts/agent-harness.md)\n",
                encoding="utf-8",
            )
            (root / "wiki/concepts/isolated-page.md").write_text(
                "---\ntitle: Isolated Page\ntype: concept\ncreated: 2026-05-01\nupdated: 2026-05-01\n"
                "sources: [experience: self]\ntags: [t]\nconfidence: high\nagent_use_cases:\n  - test\n---\n"
                "# Isolated Page\n\nNo inbound links.\n",
                encoding="utf-8",
            )
            out_bl = wiki_lookup.lookup_wiki_backlinks(root, "agent-harness")
            self.assertIn("wiki/: [[glossary]]", out_bl)
            self.assertEqual(wiki_lookup.lookup_wiki_backlinks(root, "isolated-page"), "Backlinks for [[isolated-page]]: 0.\n")
            self.assertEqual(wiki_lookup.lookup_wiki_backlinks(root, "glossary"), "Backlinks for [[glossary]]: 0.\n")
            # Existing non-FTS META_PAGES (e.g. index, log) remain valid backlink targets
            (root / "wiki/_maintenance/log.md").write_text("# Log\n", encoding="utf-8")
            (root / "wiki/concepts/isolated-page.md").write_text(
                (root / "wiki/concepts/isolated-page.md").read_text("utf-8")
                + "\nSee [Index](../index.md) and [Log](../_maintenance/log.md).\n",
                encoding="utf-8",
            )
            self.assertIn("concepts/: [[isolated-page]]", wiki_lookup.lookup_wiki_backlinks(root, "index"))
            self.assertIn("concepts/: [[isolated-page]]", wiki_lookup.lookup_wiki_backlinks(root, "log"))
            with self.assertRaises(ValueError):
                wiki_lookup.lookup_wiki_backlinks(root, "nonexistent-slug")
            err_buf = io.StringIO()
            with contextlib.redirect_stderr(err_buf), self.assertRaises(SystemExit) as cm:
                wiki_lookup.main(["backlinks", "nonexistent-slug", "--repo-root", str(root)])
            self.assertEqual(cm.exception.code, 2)
            self.assertIn("unknown wiki page slug", err_buf.getvalue())


def main(argv: list[str] | None = None, *, repo_root: Path = REPO_ROOT) -> int:
    ap = argparse.ArgumentParser(description="Behavior tests and optional live benchmark for wiki_lookup.py")
    ap.add_argument("--live-bench", action="store_true", help="Run repo-local live retrieval benchmark")
    ap.add_argument("--bench-file", type=Path, default=None, help="Explicit benchmark JSON path (requires --live-bench)")
    ap.add_argument(
        "--strict",
        action="store_true",
        help="Require an expected first result and all specified excerpts (requires --live-bench)",
    )
    args, rest = ap.parse_known_args(argv)
    if args.bench_file is not None and not args.live_bench:
        ap.error("--bench-file requires --live-bench")
    if args.strict and not args.live_bench:
        ap.error("--strict requires --live-bench")
    if args.live_bench:
        if rest:
            ap.error(f"unrecognized arguments: {' '.join(rest)}")
        try:
            stats = run_live_benchmark(repo_root=repo_root, bench_path=args.bench_file)
        except EmptyBenchmark as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 1
        except (OSError, ValueError) as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 2
        if args.strict and stats["queries"] and (stats["top1"] != 1.0 or stats["snippet_pass"] < stats["snippet_total"]):
            return 1
        return 0
    return run_unittest(__name__)


if __name__ == "__main__":
    raise SystemExit(main())
