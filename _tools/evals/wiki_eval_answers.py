#!/usr/bin/env python3
"""Exercise the answer workflow without using raw documents or calling a model."""

from __future__ import annotations

import argparse
import json
import tempfile
import unittest
from collections import Counter
from pathlib import Path
from typing import Any

from eval_lib import REPO_ROOT, run_unittest
from _fs import resolve_repo_path
from _wiki_parse import ParsedPage
from wiki_answer import BASES, answer_routes, passages, qualified_line, render_answer
from wiki_documents import _originals
from wiki_facts import check_fact


class AnswerTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.page = "wiki/concepts/costs.md"
        self.owner = "wiki/concepts/pump.md"
        (self.root / self.page).parent.mkdir(parents=True)
        (self.root / self.owner).write_text("Juniper pump work. See [[costs]].\n")
        (self.root / self.page).write_text("Deposit $10.10.\nRemainder $20.20.\n")
        self.claims = [
            {"page": self.page, "field": field, "value": amount, "basis": "owner"}
            for field, amount in (("Deposit", "$10.10"), ("Remainder", "$20.20"))
        ]

    def test_follow_links_and_check_final(self) -> None:
        routes = answer_routes(self.root, "Juniper pump")
        self.assertEqual(routes[self.page], self.owner)
        self.assertIn(f"{self.page}:1 via {self.owner}", passages(self.root, routes, "Deposit")[0])
        result = render_answer(self.root, routes, self.claims, operation="sum")
        self.assertIn("$30.30", result)
        self.assertIn("owner", result.lower())
        for line in (1, 2):
            self.assertIn(f"{self.page}:{line}", result)
        self.assertEqual(result, render_answer(self.root, routes, self.claims, operation="sum", final=result))
        for bad in (result.replace("$30.30", "$3030"), result + " Settled.", ""):
            with self.assertRaises(ValueError):
                render_answer(self.root, routes, self.claims, operation="sum", final=bad)

    def test_no_substitution_or_unearned_verification(self) -> None:
        routes = {self.page: ""}
        for change in ({"value": "$20.20"}, {"basis": "document"}, {"basis": "verified"}, {"source": "pump"},
                       {"historical": "false"}, {"field": "Billed"}, {"page": self.owner}):
            with self.assertRaises(ValueError):
                render_answer(self.root, routes, [self.claims[0] | change])
        with self.assertRaises(ValueError):
            render_answer(self.root, routes, [self.claims[0]] * 2, operation="sum")

    def test_recheck_each_component_and_unit(self) -> None:
        routes = {self.page: ""}
        result = render_answer(self.root, routes, self.claims[::-1], operation="difference")
        self.assertIn("$10.10", result.splitlines()[-1])
        (self.root / self.page).write_text("Deposit $10.10.\nRemainder £20.20.\n")
        with self.assertRaises(ValueError):
            render_answer(self.root, routes, self.claims, operation="sum")
        self.claims[1]["value"] = "£20.20"
        with self.assertRaises(ValueError):
            render_answer(self.root, routes, self.claims, operation="sum")


    def test_no_answer_key_in_retrieval(self) -> None:
        row = {"id": "example", "query": "Juniper pump", "page": self.page, "anchors": ["Deposit"], "basis": "owner"}
        self.assertEqual(run_case(self.root, row)["route"], "linked")
        for override in ({"query": "tulips"}, {"anchors": ["Not recorded"]}, {"page": "../private"}):
            with self.assertRaises(ValueError):
                run_case(self.root, row | override)

    def test_conditions_stay_attached_to_the_amount(self) -> None:
        (self.root / self.page).write_text("| Delivery | $40 | No payment evidence |\nOther fees after May.\n")
        row = {"page": self.page, "query": "Juniper pump", "id": "item", "basis": "document",
               "anchors": ["Delivery"], "fact": {"field": "Delivery", "value": "$40"},
               "context": "No payment evidence"}
        self.assertEqual(run_case(self.root, row)["check"], "context")
        for term in ("Missing qualifier", "after May"):
            with self.assertRaises(ValueError):
                run_case(self.root, row | {"context": term})
        with self.assertRaises(ValueError):
            run_case(self.root, row | {"fact": {"field": "Delivery", "value": "$4"}})

    def test_reject_wrong_literal_and_false_abstention(self) -> None:
        row = {"id": "example", "query": "Juniper pump", "page": self.page, "anchors": ["Deposit"],
               "basis": "owner", "fact": {"field": "Deposit", "value": "$10.10"}}
        self.assertEqual(run_case(self.root, row)["check"], "literal")
        for override in ({"abstain": True}, {"fact": {"field": "Deposit", "value": "$20.20"}}):
            with self.assertRaises(ValueError):
                run_case(self.root, row | override)


def run_case(root: Path, row: dict[str, Any]) -> dict[str, Any]:
    """Test search and literal support separately. Neither test verifies originals."""
    page = row["page"]
    routes = answer_routes(root, row["query"])
    alternate = False
    if page not in routes and row.get("alternate"):
        alternate = True
        routes = answer_routes(root, row["alternate"])
    if page not in routes:
        raise ValueError("target not reached")
    rel = resolve_repo_path(page, repo_root=root, allowed_prefixes=("wiki",))
    path = root / rel
    parsed = ParsedPage(path, path.read_text(encoding="utf-8"))
    if parsed.fm_error:
        raise ValueError("malformed page")
    lines = [(i, raw.casefold()) for i, raw, visible in parsed.evidentiary_line_views()
             if visible.replace("\x00", "").strip() and "~~" not in raw]
    anchors = row["anchors"]
    if not isinstance(anchors, list) or not anchors or row["basis"] not in BASES:
        raise ValueError("expected anchors and a known basis")
    locations = []
    for anchor in anchors:
        if not isinstance(anchor, str) or not anchor.strip():
            raise ValueError("empty anchor")
        matched = next((i for i, line in lines if anchor.casefold() in line), 0)
        if not matched:
            raise ValueError("missing passage anchor")
        locations.append(matched)
    if "sources" in row:
        if not isinstance(row["sources"], list) or not row["sources"]:
            raise ValueError("expected source slugs")
        for source in row["sources"]:
            if not isinstance(source, str) or not _originals(root, "", owner=source):
                raise ValueError("missing source registration")
    result = {"id": row["id"], "route": "linked" if routes[page] else "direct", "alternate": alternate,
              "basis": row["basis"], "lines": locations, "check": "passage"}
    if "context" in row and (not row.get("fact") or row.get("abstain")):
        raise ValueError("context needs a proposed fact without an abstention")
    if row.get("abstain") and not row.get("fact"):
        raise ValueError("abstention needs a proposed fact")
    if "fact" in row:
        fact = row["fact"]
        if (not isinstance(fact, dict) or not {"field", "value"} <= fact.keys()
                or fact.keys() - {"field", "value", "period", "subject", "historical"}
                or not isinstance(fact.get("historical", False), bool)
                or any(not isinstance(v, str) or not v.strip() for k, v in fact.items() if k != "historical")):
            raise ValueError("invalid fact")
        if "context" in row:
            i = qualified_line(parsed, fact, row["context"])
            result["citation"] = f"{page}:{i}"
            result["check"] = "context"
            # Keep the literal result visible even when the answer needs the entire condition.
            try:
                check_fact(root, page, **fact)
            except ValueError as exc:
                result["declined"] = str(exc)
            return result
        try:
            citation = check_fact(root, page, **fact)
        except ValueError:
            if not row.get("abstain"):
                raise
            result["check"] = "abstained"
        else:
            if row.get("abstain"):
                raise ValueError("unexpected acceptance")
            result["check"] = "literal"
            result["citation"] = citation.split(" [", 1)[0]
    return result


def benchmark(root: Path, split: str, verbose: bool, strict: bool = False) -> int:
    cases = json.loads((root / "_meta/answer-benchmark.json").read_text(encoding="utf-8"))
    if not isinstance(cases, list):
        raise ValueError("expected a list of cases")
    ids: set[str] = set()
    queries: set[str] = set()
    totals: Counter[str] = Counter()
    for row in cases:
        key = row["id"]
        question = " ".join(row["query"].casefold().split())
        if not key or key in ids or not question or question in queries:
            raise ValueError(f"empty or duplicate case {key}")
        ids.add(key)
        queries.add(question)
        if not isinstance(row.get("holdout", False), bool) or not isinstance(row.get("abstain", False), bool):
            raise ValueError("flags must be boolean")
        if split != "all" and row.get("holdout", False) != (split == "holdout"):
            continue
        totals["cases"] += 1
        try:
            observed = run_case(root, row)
        except (ValueError, OSError) as exc:
            totals["failed"] += 1
            print(json.dumps({"id": key, "error": str(exc)}))
        else:
            totals[observed["check"]] += 1
            if "declined" in observed:
                totals["literal_declined"] += 1
                if strict:
                    print(json.dumps(observed))
                    totals["failed"] += 1
            if verbose:
                print(json.dumps(observed))
    if not totals and (cases or split != "all"):
        raise ValueError("empty split")
    print(json.dumps({"split": split, **totals}, sort_keys=True))
    return int(totals["failed"] > 0)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live", action="store_true")
    parser.add_argument("--split", choices=("all", "development", "holdout"), default="all")
    parser.add_argument("--details", action="store_true")
    parser.add_argument("--strict", action="store_true", help="also fail on a declined literal in a context case")
    args = parser.parse_args()
    if args.live:
        raise SystemExit(benchmark(REPO_ROOT, args.split, args.details, args.strict))
    raise SystemExit(run_unittest(__name__))
