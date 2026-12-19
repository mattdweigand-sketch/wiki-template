#!/usr/bin/env python3
"""Check exact answer literals, including configured live benchmark values."""

from __future__ import annotations

import json
import re
import tempfile
import unittest
from pathlib import Path

from eval_lib import REPO_ROOT, run_unittest
from wiki_facts import check_fact
from wiki_lookup import lookup_wiki_query


class FactTests(unittest.TestCase):
    page = "wiki/concepts/record.md"

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        (self.root / self.page).parent.mkdir(parents=True)

    def write(self, text: str) -> None:
        (self.root / self.page).write_text(text, encoding="utf-8")

    def test_match_field_period_and_value_together(self) -> None:
        self.write("Billed $425.00, paid **$120.00** on 2026-03-11.\nPaid $110.00 on 2025-03-11.\n")
        result = check_fact(self.root, self.page, "Paid", "$120.00", period="2026-03-11")
        self.assertIn(f"{self.page}:1", result)
        self.assertIn("$120.00", result)
        for value in ("$425.00", "$110.00", "$12", "$120", "120.00", "$120.0", "-$120.00"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                check_fact(self.root, self.page, "paid", value, period="2026")
        for period in ("", "2025", "2026-03-12", "026"):
            with self.subTest(period=period), self.assertRaises(ValueError):
                check_fact(self.root, self.page, "paid", "$120.00", period=period)

    def test_complete_units_signs_dates_and_ranges(self) -> None:
        for actual, wrong in (
            ("2-3 mg", "3 mg"), ("25 mg", "25"), ("25 mg/mL", "25 mg"),
            ("-£8,200", "£8,200"), ("7.5%", "7.5"), ("2026-04-21", "2026"),
            ("$15 million", "$15"), ("5.5 kg", "5.5 g"),
            ("25  mg", "25"), ("5 m²", "5"), ("5 kg/m²", "5"),
            ("900 sq ft", "900 sq"), ("25 basis points", "25 basis"),
        ):
            self.write(f"| Measured | **{actual}** |\n")
            with self.subTest(actual=actual):
                self.assertIn(actual, check_fact(self.root, self.page, "Measured", actual))
                with self.assertRaises(ValueError):
                    check_fact(self.root, self.page, "Measured", wrong)

    def test_period_must_qualify_that_field(self) -> None:
        for first, second in (("March 2026", "April 2026"), ("Q1", "Q2"), ("March", "April")):
            self.write(f"{first}: paid $10, {second}: $20.")
            with self.subTest(period=second), self.assertRaises(ValueError):
                check_fact(self.root, self.page, "paid", "$10", period=second)
            for tail in ("billed $20", "$20"):
                self.write(f"{first} paid $10 and {second} {tail}.")
                with self.subTest(second=second, tail=tail), self.assertRaises(ValueError):
                    check_fact(self.root, self.page, "paid", "$10", period=second)
                self.write(f"Paid $10 in {first} and {tail} in {second}.")
                with self.subTest(second=second, tail=tail), self.assertRaises(ValueError):
                    check_fact(self.root, self.page, "paid", "$10", period=second)
            self.write(f"{first} paid $10.")
            self.assertIn("$10", check_fact(self.root, self.page, "paid", "$10", period=first))
        self.write("A $50 sale on 2026-01-01.")
        self.assertIn("$50", check_fact(self.root, self.page, "sale", "$50", period="2026"))

    def test_reject_partial_expressions_on_either_side(self) -> None:
        for text, field, value, period in (
            ("Paid $10 in 2026, $20 in 2026.", "paid", "$10", "2026"),
            ("Paid $10 on 2026-03-15 or $20.", "paid", "$10", "2026-03-15"),
            ("Measured 100+ users", "measured", "100", ""),
            ("Measured 25 ± 5 mg", "measured", "25", ""),
            ("Measured 100‰", "measured", "100", ""),
            ("Measured 5 kg.m²", "measured", "5 kg", ""),
            ("$8 500 paid", "paid", "500", ""),
        ):
            self.write(text)
            with self.subTest(text=text), self.assertRaises(ValueError):
                check_fact(self.root, self.page, field, value, period=period)
        for join in (" + ", " − ", " × ", " - ", " or ", ", ", " to ", " ± "):
            for text, value in ((f"Paid $10{join}$20", "$10"), (f"$10{join}$20 paid", "$20")):
                self.write(text)
                with self.subTest(text=text), self.assertRaises(ValueError):
                    check_fact(self.root, self.page, "paid", value)

    def test_no_partial_quantities_or_withdrawn_claims(self) -> None:
        for text in (
            "$8 500", "$8—$20", "$8, $20 and $30", "$8 | $20 |", "$8 | USD |",
        ):
            self.write(f"| Paid | {text}")
            with self.subTest(text=text), self.assertRaises(ValueError):
                check_fact(self.root, self.page, "paid", "$8")
        self.write("~~Paid $8~~")
        with self.assertRaises(ValueError):
            check_fact(self.root, self.page, "paid", "$8")
        for prefix in ("**Superseded**", "## Status\nSuperseded", "<!-- note -->\nSuperseded"):
            self.write(f"{prefix} by a newer note.\nPaid $8")
            with self.subTest(prefix=prefix), self.assertRaises(ValueError):
                check_fact(self.root, self.page, "paid", "$8")
            self.assertIn("[historical]", lookup_wiki_query(self.root, self.page))

    def test_unavailable_or_ambiguous_evidence(self) -> None:
        for text in (
            "Unpaid $10", "Paid $10. In 2026.", "2026 paid $10 and paid $15",
            "2026 paid $10\n2026 paid $20", "<!-- 2026 paid $10 -->", "2026 paid\n$10",
            "2026 paid $10 - $20", "---\ntitle: 2026 paid $10\n---\n", "2026 not paid $10",
            "Paid $10 in 2025 and billed $20 in 2026.", "Paid $10 on 2025-08-06, amended on 2026-01-01",
            "2026 paid $10 and $20", "2026 paid $10 / month", "2026 paid $10 or $20",
        ):
            self.write(text)
            with self.subTest(text=text), self.assertRaises(ValueError):
                check_fact(self.root, self.page, "paid", "$10", period="2026")
        self.write("---\nauthority_freshness: deprecated\n---\nPaid $10\n")
        with self.assertRaises(ValueError):
            check_fact(self.root, self.page, "paid", "$10")
        self.assertIn("historical", check_fact(self.root, self.page, "paid", "$10", historical=True))
        for bad in ("raw/record.md", "wiki/../raw/record.md", "wiki/_archive/record.md"):
            with self.assertRaises(ValueError):
                check_fact(self.root, bad, "paid", "$10")
        for header in ("review_by: 2000-01-01", "confidence: contested", "authority_freshness: predictive"):
            self.write(f"---\n{header}\n---\nPaid $10\n")
            with self.assertRaises(ValueError):
                check_fact(self.root, self.page, "paid", "$10")

    def test_live_answers(self) -> None:
        bench = REPO_ROOT / "_meta/lookup-benchmark.json"
        if not bench.exists():
            self.skipTest("No local benchmark")
        count = 0
        for i, row in enumerate(json.loads(bench.read_text(encoding="utf-8"))["queries"]):
            if "expected_fact" not in row:
                continue
            fact = row["expected_fact"]
            value = row["expected_snippet"][fact["snippet"]]
            output = lookup_wiki_query(REPO_ROOT, row["query"], intent="fact", limit=1)
            page = next(line.split(":", 1)[0] for line in output.splitlines() if line.startswith("wiki/"))
            self.assertTrue(page in row["expected"], f"wrong page for fact case {i}")
            period = fact.get("period", "")
            historical = fact.get("historical", False)
            support = check_fact(REPO_ROOT, page, fact["field"], value, period=period, historical=historical)
            self.assertTrue(value in support and page in support)
            wrong = re.sub(r"\d", lambda m: str((int(m[0]) + 1) % 10), value, count=1)
            with self.assertRaises(ValueError):
                check_fact(REPO_ROOT, page, fact["field"], wrong, period=period, historical=historical)
            if period:
                with self.assertRaises(ValueError):
                    check_fact(REPO_ROOT, page, fact["field"], value, period="1000-01-01", historical=historical)
            count += 1
        if count:
            print(f"Live fact checks passed for {count} values and {count} incorrect alternatives")
        else:
            self.skipTest("No live fact cases configured")


if __name__ == "__main__":
    raise SystemExit(run_unittest(__name__))
