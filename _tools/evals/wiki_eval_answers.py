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

    def test_ordinary_questions_leave_missing_or_stale_cache_alone(self) -> None:
        cache = self.root / "tmp/wiki-search.sqlite"
        answer_routes(self.root, "Juniper pump")
        self.assertFalse(cache.exists())
        cache.parent.mkdir(exist_ok=True)
        cache.write_bytes(b"outdated")
        routes = answer_routes(self.root, "Juniper pump")
        self.assertTrue(passages(self.root, routes, "Deposit"))
        self.assertEqual(cache.read_bytes(), b"outdated")

    def test_conditional_amounts_cannot_enter_totals(self) -> None:
        for clause in ("Deposit up to $10.10", "Deposit $10.10 a month", "Deposit $10.10 (estimate)",
                       "Deposit $10.10 if shipped", "Estimated Deposit $10.10"):
            (self.root / self.page).write_text(clause + ".\nRemainder $20.20.\n")
            with self.subTest(clause=clause), self.assertRaises(ValueError):
                render_answer(self.root, {self.page: ""}, self.claims, operation="sum")
        (self.root / self.page).write_text("Deposit up to $10.10.\nRemainder $20.20.\n")
        bounded = self.claims[0] | {"field": "Deposit up to"}
        with self.assertRaises(ValueError):
            render_answer(self.root, {self.page: ""}, [bounded, self.claims[1]], operation="sum")

    def test_calculations_require_fixed_amounts_on_each_line(self) -> None:
        for field, line in (
            ("Projected fee", "Projected fee $10.10"), ("Roughly", "Roughly $10.10"),
            ("Fee", "Fee $10.10 each"), ("Fee", "Fee $10.10 for each unit"),
            ("Fee", "Fee $10.10 quarterly"), ("Fee", "Fee $10.10 per unit"),
            ("Fee", "Fee $10.10 subject to approval"), ("Fee", "Fee $10.10 times the count"),
            ("Projected fee", "| Projected fee | $10.10 |"),
            ("Fee", "| Fee | $10.10 | Quarterly |"),
            ("Fee", "| Fee | $10.10 | Charge multiplied by runs |"),
            ("Fee", "| Fee | $10.10 each |"),
        ):
            (self.root / self.page).write_text(line + "\nRemainder $20.20.\n")
            claims = [self.claims[0] | {"field": field}, self.claims[1]]
            for operation in ("sum", "difference"):
                with self.subTest(line=line, operation=operation), self.assertRaises(ValueError):
                    render_answer(self.root, {self.page: ""}, claims, operation=operation)
        (self.root / self.page).write_text("| Item | Amount |\n|---|---|\n| Deposit | **$10.10** |\n| Remainder | $20.20 |\n")
        result = render_answer(self.root, {self.page: ""}, self.claims, operation="sum")
        self.assertIn("$30.30", result)

    def test_fixed_mode_cannot_hide_conflicts_in_table_prose(self) -> None:
        (self.root / self.page).write_text("Deposit $10.10.\n| Memo | Deposit $15 |\nRemainder $20.20.\n")
        for operation in ("", "sum", "difference"):
            with self.subTest(operation=operation), self.assertRaises(ValueError):
                render_answer(self.root, {self.page: ""}, self.claims, operation=operation)

    def test_annual_pay_keeps_its_label_and_installment_schedule(self) -> None:
        (self.root / self.page).write_text("Annual base pay is $42,000 paid twice monthly.\nRemainder $20.20.\n")
        pay = self.claims[0] | {"field": "Annual base pay", "value": "$42,000"}
        routes = {self.page: ""}
        self.assertIn("Annual base pay = $42,000", render_answer(self.root, routes, [pay]))
        with self.assertRaises(ValueError):
            render_answer(self.root, routes, [pay | {"field": "base pay"}])
        with self.assertRaises(ValueError):
            render_answer(self.root, routes, [pay, self.claims[1]], operation="sum")

    def test_arithmetic_uses_only_the_selected_fixed_column(self) -> None:
        path = self.root / self.page
        header = "| Item | Number | Time | Fee each | Tax | Total |\n|---|---|---|---|---|---|\n"
        rows = "| 12 | 8 | 4 | $10.10 | $0.15 | $81.00 |\n| 19 | 1 | 6 | $20.20 | $0.10 | $20.30 |\n"
        path.write_text(header + rows)
        claims = [
            self.claims[0] | {"subject": "12", "field": "Total", "value": "$81.00"},
            self.claims[1] | {"subject": "19", "field": "Total", "value": "$20.30"},
        ]
        self.assertIn("$101.30", render_answer(self.root, {self.page: ""}, claims, operation="sum"))
        for title in ("Projected total", "Total per unit", "Quarterly total"):
            path.write_text(header.replace("Total", title) + rows)
            with self.subTest(title=title), self.assertRaises(ValueError):
                render_answer(self.root, {self.page: ""}, [c | {"field": title} for c in claims], operation="sum")
        path.write_text("| Cost | $81.00 |\n| Discount (10%) | -$8.10 |\n")
        charges = [self.claims[0] | {"field": "Cost", "value": "$81.00"},
                   self.claims[1] | {"field": "Discount (10%)", "value": "-$8.10"}]
        self.assertIn("$72.90", render_answer(self.root, {self.page: ""}, charges, operation="sum"))

    def test_arithmetic_checks_qualifiers_in_any_row_cell(self) -> None:
        path = self.root / self.page
        routes = {self.page: ""}
        for header, row, qualifier in (
            ("Item | Fee | Frequency", "Service | $10.10 | monthly", "monthly"),
            ("Basis | Item | Fee", "per month | Service | $10.10", "per month"),
            ("Item | Type | Fee", "Service | estimate | $10.10", "estimate"),
            ("Item | Cadence | Fee", "Service | qtr | $10.10", "qtr"),
            ("Rate | Item | Fee", "/mo | Service | $10.10", "/mo"),
            ("Item | Fee | Basis", "Service | $10.10 | annual", "annual"),
            ("Item | Fee | Terms", "Service | $10.10 | per-seat", "per-seat"),
        ):
            text = f"| {header} |\n|---|---|---|\n| {row} |\n\nRemainder $20.20.\n"
            for field, subject in (("Fee", "Service"), ("Service", "Fee")):
                claims = [self.claims[0] | {"field": field, "subject": subject}, self.claims[1]]
                with self.subTest(header=header, field=field):
                    for plain in ("fixed", "one-time"):
                        path.write_text(text.replace(qualifier, plain))
                        self.assertIn("$30.30", render_answer(self.root, routes, claims, operation="sum"))
                    path.write_text(text)
                    for operation in ("sum", "difference"):
                        with self.assertRaises(ValueError):
                            render_answer(self.root, routes, claims, operation=operation)
        path.write_text("| Item | Date | Time | Fee each | Total |\n|---|---|---|---|---|\n"
                        "| Service | 2025-02-03 | 09:30 AM | $5.05 | $10.10 |\n\nRemainder $20.20.\n")
        fee = self.claims[0] | {"field": "Total", "subject": "Service", "period": "2025-02-03"}
        self.assertIn("$30.30", render_answer(self.root, routes, [fee, self.claims[1]], operation="sum"))

    def test_fixed_line_totals_are_distinct_from_rates_and_categories(self) -> None:
        path = self.root / self.page
        routes = {self.page: ""}
        for heading, first, second, total in (
            ("Rate", "$5", "$8", "Total"), ("Rate", "5.00", "8", "Line total"),
            ("Type", "Labor", "Services", "Total"), ("Type", "Materials", "Parts", "Line item total"),
        ):
            path.write_text(f"| Item | Hours | {heading} | {total} |\n|---|---|---|---|\n"
                            f"| Repairs | 2 | {first} | $10 |\n| Cleaning | 3 | {second} | $24 |\n")
            for reverse in (False, True):
                axes = ("subject", "field") if reverse else ("field", "subject")
                claims = [self.claims[0] | {axes[0]: total, axes[1]: label, "value": value}
                          for label, value in (("Repairs", "$10"), ("Cleaning", "$24"))]
                for op, result in (("sum", "$34.00"), ("difference", "-$14.00")):
                    with self.subTest(first=first, reverse=reverse, op=op):
                        self.assertTrue(render_answer(self.root, routes, claims, operation=op).endswith("= " + result))
                        if first == "$5":
                            rates = [c | {axes[0]: "Rate", "value": v} for c, v in zip(claims, ("$5", "$8"), strict=True)]
                            with self.assertRaises(ValueError):
                                render_answer(self.root, routes, rates, operation=op)

    def test_total_still_requires_an_unqualified_row(self) -> None:
        path = self.root / self.page
        claims = [self.claims[0] | {"field": "Total", "subject": "Repairs"}, self.claims[1]]
        for heading, cell in (
            ("Rate", "/mo"), ("Rate", "$5 per hour"), ("Rate", "5 to 8"), ("Type", "Annual"),
            ("Type", "qtr"), ("Type", "/mo"), ("Type", "estimate"), ("Type", "monthly"),
            ("Type", "Recurring"), ("Type", "Conditional"), ("Frequency", "qtr"),
            ("Basis", "Services"), ("Cadence", "5"),
        ):
            path.write_text(f"| {heading} | Item | Total |\n|---|---|---|\n"
                            f"| {cell} | Repairs | $10.10 |\n\nRemainder $20.20.\n")
            with self.subTest(heading=heading, cell=cell), self.assertRaises(ValueError):
                render_answer(self.root, {self.page: ""}, claims, operation="sum")

    def test_live_cases_check_visible_words_and_document_links(self) -> None:
        row = {"id": "item", "query": "Juniper pump", "page": self.page, "basis": "document", "anchors": ["Deposit"]}
        (self.root / self.page).write_text("Deposit $10.10. <!-- never shipped -->\n")
        with self.assertRaises(ValueError):
            run_case(self.root, row | {"anchors": ["never shipped"]})
        with self.assertRaises(ValueError):
            run_case(self.root, row | {"fact": {"field": "Deposit", "value": "$10.10"}})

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
    routes = answer_routes(root, row["query"], cache=True)
    alternate = False
    if page not in routes and row.get("alternate"):
        alternate = True
        routes = answer_routes(root, row["alternate"], cache=True)
    if page not in routes:
        raise ValueError("target not reached")
    rel = resolve_repo_path(page, repo_root=root, allowed_prefixes=("wiki",))
    path = root / rel
    parsed = ParsedPage(path, path.read_text(encoding="utf-8"))
    if parsed.fm_error:
        raise ValueError("malformed page")
    lines = [(i, visible.casefold()) for i, raw, visible in parsed.evidentiary_line_views()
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
            claim = dict(fact, page=page, basis=row["basis"])
            if row["basis"] == "document" and row.get("sources"):
                claim["source"] = row["sources"][0]
            rendered = render_answer(root, routes, [claim])
            render_answer(root, routes, [claim], final=rendered)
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
