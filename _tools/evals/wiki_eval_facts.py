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

    def test_column_and_row_scope(self) -> None:
        self.write(
            "| Project | Date | Billed | Paid | Notes |\n"
            "| :--- | --- | ---: | --- | --- |\n"
            "| Blue | 2024-04-07 | $56 | $45 | Invoice 91 |\n"
            "| Red | 2024-04-08 | $45 | $32 | Receipt 52 |\n"
            "| Blue | 2023-04-08 | $59 | $34 | Complete |\n"
        )
        answer = check_fact(self.root, self.page, "paid", "$45", period="2024", subject="Blue")
        self.assertIn(f"{self.page}:3", answer)
        self.assertIn("| Billed | Paid |", answer)
        self.assertIn("| Blue |", answer)
        for subject, field, value, period in (
            ("Blue", "billed", "$45", "2024"), ("Red", "paid", "$45", "2024"),
            ("Blue", "paid", "$45", "2024-04-08"), ("Blue", "paid", "$45", ""),
            ("", "paid", "$45", "2024"), ("Bl", "paid", "$45", "2024"),
            ("Blue", "paid", "$45", "04"), ("Blue", "paid", "$45", "91"),
        ):
            with self.subTest(subject=subject, field=field, period=period), self.assertRaises(ValueError):
                check_fact(self.root, self.page, field, value, period=period, subject=subject)

    def test_table_boundaries_and_status(self) -> None:
        header = "Item | Charged | Paid | Status\n:--- | --- | --- | ---\n"
        self.write(header + r"A \| B | $8 | $6 | Confirmed" + "\n")
        self.assertIn("$6", check_fact(self.root, self.page, "paid", "$6", subject="A | B"))
        for row in (
            "Demo | $8 | $6 | Disputed", "Demo | $8 | $6 | Not paid",
            "Demo | $8 | $6 | Pending", "Demo | $8 | $6", "Demo | $8 | $6 | $4 | Valid",
            "Demo | $8 | $6 | Confirmed\nDemo | $8 | $7 | Confirmed",
            "\nDemo | $8 | $6 | Confirmed",
        ):
            self.write(header + row)
            with self.subTest(row=row), self.assertRaises(ValueError):
                check_fact(self.root, self.page, "paid", "$6", subject="Demo")
        self.write(header + "Demo | $8 | $6 | Superseded\nDemo | $8 | $7 | Confirmed")
        self.assertIn("$7", check_fact(self.root, self.page, "paid", "$7", subject="Demo"))
        with self.assertRaises(ValueError):
            check_fact(self.root, self.page, "paid", "$6", subject="Demo")

    def test_table_quantity_and_date_qualifiers(self) -> None:
        self.write(
            "| Deposit | $47.83 | Paid 2024-05-03 via invoice 883 |\n"
            "| Volume | 30 units, 18,000 liters, 600 liters per day |\n"
            "| Cooling, 2024-02-01 through 2024-02-27 | $63.04 |\n"
            "| Pressure | 44 PSI front and rear |\n"
        )
        for label, value, period in (
            ("Deposit", "$47.83", "2024-05-03"), ("Volume", "18,000 liters", ""),
            ("Volume", "30 units", ""), ("Volume", "600 liters per day", ""),
            ("Cooling", "$63.04", "2024-02-01 through 2024-02-27"), ("Pressure", "44 PSI", ""),
        ):
            with self.subTest(value=value):
                self.assertIn(value, check_fact(self.root, self.page, label, value, period=period))
        for field, bad in (("Volume", "600 liters"), ("Volume", "600"), ("Deposit", "883")):
            with self.subTest(value=bad), self.assertRaises(ValueError):
                check_fact(self.root, self.page, field, bad)

    def test_full_literal_in_prose(self) -> None:
        for text, label, value in (
            ("Platform 11+ required.", "Platform", "11+"),
            ("Protocol 1.8.4+ in transit.", "Protocol", "1.8.4+"),
            ("Bundle 20–60 seats.", "Bundle", "20–60 seats"),
            ("Refresh every five minutes.", "every", "five minutes"),
            ("Allowance up to three months.", "Allowance up to", "three months"),
            ("Rate is $8.45/share.", "Rate", "$8.45/share"),
            ("Rate is $8.45 per share.", "Rate", "$8.45 per share"),
            ("Award of 4,600 shares.", "Award", "4,600 shares"),
            ("Run 6-phase scan.", "Run", "6-phase"),
            ("Initial 3-week trial.", "Initial", "3-week"),
            ("Weight at 6-8 mg weekly.", "Weight", "6-8 mg"),
            ("Item approved $25.50 card sale on 2024-10-06.", "approved", "$25.50"),
            ("Started February 29, 2024.", "Started", "February 29, 2024"),
            ("Fee €2,990.50 due next week.", "Fee", "€2,990.50"),
            ("Margin 21 percent after costs.", "Margin", "21 percent"),
            ("Rebate ($19.95).", "Rebate", "($19.95)"),
            ("Total USD 130,000.", "Total", "USD 130,000"),
        ):
            self.write(text)
            with self.subTest(text=text):
                self.assertIn(value, check_fact(self.root, self.page, label, value))

    def test_subject_and_prose_labels(self) -> None:
        self.write("Aqua billed $40, paid $20. Coral paid $40.\n")
        self.assertIn("$20", check_fact(self.root, self.page, "paid", "$20", subject="Aqua"))
        self.assertIn("$40", check_fact(self.root, self.page, "billed", "$40", subject="Aqua"))
        with self.assertRaises(ValueError):
            check_fact(self.root, self.page, "paid", "$40", subject="Aqua")
        self.write("Aqua reported $8.10 million offered and $7.24 million sold.")
        self.assertIn("$7.24 million", check_fact(self.root, self.page, "sold", "$7.24 million", subject="Aqua"))
        with self.assertRaises(ValueError):
            check_fact(self.root, self.page, "sold", "$8.10 million", subject="Aqua")
        self.write("Up to 6 tasks per session across 12 project types.")
        for field, value in (("Up to", "6 tasks per session"), ("across", "12 project types")):
            self.assertIn(value, check_fact(self.root, self.page, field, value))

    def test_reject_partial_or_unqualified_literals(self) -> None:
        for actual, wrong in (
            ("$7.24 million sold", "$7.24"), ("three months", "three"),
            ("11+", "11"), ("8-phase", "8"), ("8.1.5+", "8.1"), ("12–35 seats", "35 seats"),
            ("$8.45/share", "$8.45"), ("$8.45 per share", "$8.45"),
            ("$8.45 per share", "$8.45 per"), ("6 tasks per session", "6 tasks"),
            ("€10–€18", "€10"), ("2024-02-01 to 2024-02-17", "2024-02-01"),
            ("2023-02-29", "2023-02-29"), ("4 lbs/ft²", "4 lbs"), ("1,21,500", "1"),
            ("-€9.20", "€9.20"), ("€ 50", "50"), ("21 percent", "21"),
            ("30 m · s", "30 m"), ("25 kW h/day", "25 kW"), ("5 kg / m²", "5 kg"),
            ("$12 to $80", "$12"), ("$12 or $80", "$12"), ("$12 and $80", "$12"),
        ):
            self.write(f"Recorded {actual}.")
            with self.subTest(actual=actual, wrong=wrong), self.assertRaises(ValueError):
                check_fact(self.root, self.page, "Recorded", wrong)

    def test_status_and_period_conflict(self) -> None:
        for line in (
            "Never paid $25", "Paid $25 disputed", "No payment of $25. Never paid $25",
            "Payment pending. Not paid $25", "Paid $25 (contested)", "Paid $25 (voided)",
            "Paid $25 in 2024 or 2025", "Paid $25 if approved", "Previously paid $25",
            "Paid $25 in March 2024\nPaid $26 in March 2024",
        ):
            self.write(line)
            with self.subTest(line=line), self.assertRaises(ValueError):
                check_fact(self.root, self.page, "paid", "$25")

    def test_prose_in_table_cells(self) -> None:
        self.write(
            "| Component | Basic | Plus |\n|---|---|---|\n"
            "| Dashboard | A feed of 90 events, refreshed every 6 minutes (source: [[notes]]). | "
            "Up to 4 tasks per minute across 7 event types (posts, updates). |\n"
            "| Service | Disabled | API key (6 read permissions) |\n"
        )
        for field, value, subject in (
            ("feed", "90 events", "Basic"), ("refreshed every", "6 minutes", "Dashboard"),
            ("up to", "4 tasks per minute", "Plus"), ("across", "7 event types", "Dashboard"),
            ("API key", "6 read permissions", "Service"),
        ):
            with self.subTest(field=field):
                self.assertIn(value, check_fact(self.root, self.page, field, value, subject=subject))
        for subject in ("Service", "Basic", "Unrelated"):
            with self.subTest(subject=subject), self.assertRaises(ValueError):
                check_fact(self.root, self.page, "up to", "4 tasks per minute", subject=subject)

    def test_subject_in_named_column_and_time_axis(self) -> None:
        self.write(
            "| Code | Item | Price | Tax |\n|---|---|---|---|\n"
            "| 614 | Desk | $22 | $2.50 |\n| 713 | Chair | $12 | $1.75 |\n\n"
            "| Rate | 2024 | 2025 |\n|---|---|---|\n| Levy | 3% | 4% |\n"
        )
        self.assertIn("$22", check_fact(self.root, self.page, "Price", "$22", subject="Desk"))
        self.assertIn("4%", check_fact(self.root, self.page, "Levy", "4%", period="2025"))
        with self.assertRaises(ValueError):
            check_fact(self.root, self.page, "Levy", "4%", period="2024")
        for subject in ("Chair", "Price", "$2.50"):
            with self.assertRaises(ValueError):
                check_fact(self.root, self.page, "Price", "$22", subject=subject)

    def test_version_and_date_context(self) -> None:
        for text, field, value in (
            ("Platform 11+ (Intel/ARM), Server 15+ (x64).", "Server", "15+"),
            ("Firmware v1.4 or later.", "Firmware", "v1.4 or later"),
            ("Pressure ~40 psi.", "pressure", "~40 psi"),
            ("One hundred twenty-five boxes.", "boxes", "One hundred twenty-five boxes"),
            ("Three system roles.", "system roles", "Three system roles"),
            ("Signed on May 1, 2024 reports €2.4 million offered.", "on", "May 1, 2024"),
            ("The report lists £3.2 million sold in May 2024.", "sold", "£3.2 million"),
        ):
            self.write(text)
            with self.subTest(text=text):
                self.assertIn(value, check_fact(self.root, self.page, field, value))
        for text, field, value in (
            ("Firmware v1.4 or later.", "Firmware", "v1.4"),
            ("Pressure ~40 psi.", "pressure", "40 psi"),
            ("Three system roles.", "system roles", "Three"),
            ("Rate $12 million.", "million", "$12"),
            ("Paid $40 on 2025-02-30.", "paid", "$40"),
            ("Paid $40 in March and April.", "paid", "$40"),
            ("Paid $40 from 2025-11-03 through 2025-10-08.", "paid", "$40"),
            ("Paid $40 on 2025-11-03 through 2025-10-08.", "paid", "$40"),
            ("| Paid | $40 | Paid 2025-02-01 and $60 |", "paid", "$40"),
            ("| Paid | $40 | Paid 2025-02-01 or 2025-02-02 |", "paid", "$40"),
            ("| Paid | $40 | Billed 2025-02-01 |", "paid", "$40"),
            ("| Paid | $40 | Not paid |", "paid", "$40"),
            ("| Note | Not paid $40 |", "paid", "$40"),
            ("| Paid | $40 |\n| Paid | $55, disputed |", "paid", "$40"),
            ("| Paid | $40 |\n| Paid | $55, $50 |", "paid", "$40"),
        ):
            self.write(text)
            with self.subTest(text=text), self.assertRaises(ValueError):
                check_fact(self.root, self.page, field, value)

    def test_scoped_measurements_and_other_numbers(self) -> None:
        for text, field, value in (
            ("| At | 2024-04-08, 2:15 PM |", "At", "2024-04-08"),
            ("| Coverage | $85 deductible per vehicle |", "Coverage", "$85 deductible per vehicle"),
            ("| Total / paid | $12 / $12, status Paid |", "Total / paid", "$12"),
            ("| Term | 6 years, 2-year cliff |", "Term", "6 years"),
            ("| Item | 6 messages (email, text/chat) or daily digest (every 2 hours) |", "messages", "6 messages"),
            ("Requires access (5 roles: 2 for review and 3 for setup).", "access", "5 roles"),
            ("Annual fee $125, sales tax $14, totaling $139 due June 1, 2024.", "totaling", "$139"),
            ("Coverage of $400 leaves $30 for staff.", "leaves", "$30"),
            ("Allow 25 days to enroll for up to five months from departure.", "up to", "five months"),
            ("Inventory 800 items ordered by group (e.g. nuts/bolts).", "inventory", "800 items"),
            ("Settings: 7 hours, 18 events, 40 minutes.", "minutes", "40 minutes"),
            ("Shows $500 remaining but notes no more will sell.", "remaining", "$500"),
        ):
            self.write(text)
            with self.subTest(text=text):
                self.assertIn(value, check_fact(self.root, self.page, field, value))

    def test_qualification_cannot_hide_conflicts(self) -> None:
        for text, field, value in (
            ("Platform 11+ (disputed)", "Platform", "11+"),
            ("Paid $15 / $15", "paid", "$15"),
            ("| Total / paid | $15 / $14 |", "Total / paid", "$15"),
            ("Paid $15 or $15", "paid", "$15"),
            ("Payment $45 deductible per vehicle.", "Payment", "$45"),
            ("Paid $20 * $15 * $2", "paid", "$20"),
            ("Paid $20 (USD)", "paid", "$20"),
            ("Paid $20 but not confirmed", "paid", "$20"),
            ("Paid $20 monthly", "paid", "$20"),
            ("$35 per day paid", "paid", "$35"),
            ("- $35 paid", "paid", "$35"),
            ("Measured 8 (kg)", "Measured", "8"),
            ("Measured 8 (± 2 kg)", "Measured", "8"),
            ("| Paid | €10 | USD |", "paid", "€10"),
            ("| Item | Paid $25 | disputed |", "Paid", "$25"),
            ("| Paid | $25 |\n| Paid | $15 disputed |", "paid", "$25"),
            ("Paid $20. Paid ~$15.", "paid", "$20"),
            ("Paid $20. Paid $15, disputed.", "paid", "$20"),
            ("No longer current. Not paid $20.", "paid", "$20"),
            ("Paid $20, no further payment authorized.", "paid", "$20"),
            ("Paid $20 unless cancelled.", "paid", "$20"),
            ("Paid 25,10", "paid", "25"),
            ("Paid +$-20", "paid", "+$-20"),
            ("| Quantity | 8 items, 10 items |", "Quantity", "8 items"),
            ("Measured 5 kg, 10 kg.", "kg", "5 kg"),
        ):
            self.write(text)
            with self.subTest(text=text), self.assertRaises(ValueError):
                check_fact(self.root, self.page, field, value)

    def test_count_requirements_and_deadline(self) -> None:
        self.write("Assuming 40% close, 8 orders need ~20 first calls by Day 12 (~2 per day: 1 per rep).")
        self.assertIn("~20 first calls", check_fact(self.root, self.page, "orders need", "~20 first calls"))
        for bad in ("20 first calls", "8 orders", "12", "~2"):
            with self.assertRaises(ValueError):
                check_fact(self.root, self.page, "orders need", bad)
        self.write("| Age | Event | Cost |\n| --- | --- | --- |\n| 28 | Graduation | $500 |\n")
        self.assertIn("28", check_fact(self.root, self.page, "Age", "28", subject="Graduation"))
        self.write("- **Fee:** $50\nIssued for 2024-04-01 through 2024-05-01 at the quoted $50 fee.")
        self.assertIn("$50", check_fact(self.root, self.page, "Fee", "$50"))
        self.write("Tax of $9 for accessories and $20 base, totaling $29 due July 31.")
        self.assertIn("$29", check_fact(self.root, self.page, "totaling", "$29"))

    def test_strict_count_and_unit_boundaries(self) -> None:
        for text, field, value in (
            ("1, 100 users", "users", "100 users"),
            ("Rate 4, 580 kg", "kg", "580 kg"),
            ("Billed $3, 30.12 USD", "USD", "30.12 USD"),
            ("Rate (5 kg: 6 kg approved)", "Rate", "5 kg"),
            ("Rate 4 kg or less weight (5 kg)", "Rate", "4 kg"),
            ("Paid $20 million or extra cash ($45)", "Paid", "$20 million"),
            ("Rate 4 kg (lb/kg)", "Rate", "4 kg"),
            ("Rate 4 kg (kg/m²)", "Rate", "4 kg"),
            ("Rate $10 or below", "Rate", "$10"),
            ("~ 10 paid", "Paid", "10"),
            ("Platform 10+ (or lower)", "Platform", "10+"),
            ("Didn’t pay $10", "pay", "$10"),
            ("| Total / paid | $10 / $10, status $20 |", "Total / paid", "$10"),
            ("| Paid | $10 | Paid 2026-05-01 or April |", "Paid", "$10"),
            ("Measurement 0.50 mg  . kg", "Measurement", "0.50 mg"),
            ("Measurement 0.50 mg  + kg", "Measurement", "0.50 mg"),
            ("Measurement 0.50 mg  ≥ kg", "Measurement", "0.50 mg"),
            ("Measurement 0.50 mg  ≈ kg", "Measurement", "0.50 mg"),
            ("Measurement 0.50 mg  (or kg)", "Measurement", "0.50 mg"),
            ("8 orders need ~20 first calls by Day 12 or Day 13", "orders need", "~20 first calls"),
        ):
            self.write(text)
            with self.subTest(text=text), self.assertRaises(ValueError):
                check_fact(self.root, self.page, field, value)

    def test_table_calendar_date_with_time(self) -> None:
        for suffix in (" at 1:48 PM", ", 9:05 am", " at 12:00 AM"):
            self.write(f"| Event date | 2030-06-14{suffix} |")
            with self.subTest(suffix=suffix):
                self.assertIn("2030-06-14", check_fact(self.root, self.page, "Event date", "2030-06-14"))
        for suffix in (" at 13:30 PM", " at 9:65 AM", " at 0:00 PM", " at 1:48 PM or $15", " at 1:48 PM, 2030-07-08"):
            self.write(f"| Event date | 2030-06-14{suffix} |")
            with self.subTest(suffix=suffix), self.assertRaises(ValueError):
                check_fact(self.root, self.page, "Event date", "2030-06-14")

    def test_amount_needs_the_limit_or_rate(self) -> None:
        for text in (
            "Fee up to $10.", "Up to $10 fee.", "Estimated fee $10.", "Fee $10 (estimate).",
            "Fee $10 a month.", "Fee $10 each month.", "Fee $10 an hour.", "| Fee | $10 (estimated) |",
            "| Fee | $10 a month |", "Fee $10, approximately.", "Fee $10 maximum.",
        ):
            self.write(text)
            with self.subTest(text=text), self.assertRaises(ValueError):
                check_fact(self.root, self.page, "Fee", "$10")
        self.write("Allowance up to three months.")
        with self.assertRaises(ValueError):
            check_fact(self.root, self.page, "Allowance", "three months")
        self.write("Fee up to $10.")
        self.assertIn("$10", check_fact(self.root, self.page, "Fee up to", "$10"))
        self.write("Fee $10 a month.")
        self.assertIn("$10 a month", check_fact(self.root, self.page, "Fee", "$10 a month"))

    def test_do_not_pass_another_subject_to_later_events(self) -> None:
        for text in (
            "Aqua reported that Coral billed $40, paid $10.",
            "Aqua and Coral billed $40, paid $10.",
            "Aqua billed $40 to Coral, paid $10.",
        ):
            self.write(text)
            with self.subTest(text=text), self.assertRaises(ValueError):
                check_fact(self.root, self.page, "Paid", "$10", subject="Aqua")
        self.write("Aqua billed $40, paid $10.")
        self.assertIn("$10", check_fact(self.root, self.page, "Paid", "$10", subject="Aqua"))

    def test_date_headers_belong_to_an_event(self) -> None:
        self.write(
            "| Item | Billed | Paid | Payment date | Billing date |\n"
            "|---|---|---|---|---|\n"
            "| Blue | $10 | $15 | 2025-02-03 | 2025-01-30 |\n"
        )
        for field, value, date, wrong in (
            ("Billed", "$10", "2025-01-30", "2025-02-03"),
            ("Paid", "$15", "2025-02-03", "2025-01-30"),
        ):
            with self.subTest(field=field):
                self.assertIn(value, check_fact(self.root, self.page, field, value, subject="Blue", period=date))
                with self.assertRaises(ValueError):
                    check_fact(self.root, self.page, field, value, subject="Blue", period=wrong)
        self.write("| Payment date | Item | Paid | Billed |\n|---|---|---|---|\n| 2025-02-03 | Blue | $15 | $10 |\n")
        self.assertIn("$15", check_fact(self.root, self.page, "Paid", "$15", subject="Blue", period="2025-02-03"))
        with self.assertRaises(ValueError):
            check_fact(self.root, self.page, "Billed", "$10", subject="Blue", period="2025-02-03")
        self.write("| Item | Paid |\n|---|---|\n| Blue 2024-01-01 or 2024-02-02 | $10 |\n")
        for date in ("2024-01-01", "2024-02-02", ""):
            with self.subTest(date=date), self.assertRaises(ValueError):
                check_fact(self.root, self.page, "Paid", "$10", subject="Blue", period=date)

    def test_label_inside_matching_cell_cannot_hide_a_conflict(self) -> None:
        header = "| Item | Paid |\n|---|---|\n"
        for other in ("Paid $15", "Paid: $15", "Receipt says $15", "Paid up to $15"):
            self.write(header + f"| Blue | $10 |\n| Blue | {other} |\n")
            with self.subTest(other=other), self.assertRaises(ValueError):
                check_fact(self.root, self.page, "Paid", "$10", subject="Blue")
        self.write(header + "| Blue | Paid $10 |\n")
        self.assertIn("$10", check_fact(self.root, self.page, "Paid", "$10", subject="Blue"))

    def test_reject_incomplete_and_impossible_periods(self) -> None:
        for line, period in (
            ("Paid $10 on February 31.", "February 31"),
            ("Paid $10 on April 31.", ""),
            ("Paid $10 in May through June.", "May"),
            ("Paid $10 in May to June.", ""),
            ("May through June paid $10.", "June"),
            ("| Paid | $10 | Paid February 30 |", ""),
        ):
            self.write(line)
            with self.subTest(line=line), self.assertRaises(ValueError):
                check_fact(self.root, self.page, "Paid", "$10", period=period)
        self.write("Paid $10 on February 29.")
        self.assertIn("$10", check_fact(self.root, self.page, "Paid", "$10", period="February 29"))

    def test_month_named_rows_are_not_ambiguous_dates(self) -> None:
        header = "| Line item | Amount |\n|---|---|\n"
        self.write(header + "| July dues | $25 |\n")
        self.assertIn("$25", check_fact(self.root, self.page, "July dues", "$25"))
        self.assertIn("$25", check_fact(self.root, self.page, "Amount", "$25", subject="July dues"))
        for title in ("May to June dues", "May through June dues", "2024-03-01 or 2024-04-01 dues"):
            self.write(header + f"| {title} | $25 |\n")
            with self.subTest(title=title), self.assertRaises(ValueError):
                check_fact(self.root, self.page, title, "$25")

    def test_unit_prices_and_qualified_amounts_are_not_fixed_fees(self) -> None:
        for suffix in ("each", "for each unit", "every quarter", "quarterly", "per unit", "yearly", "hourly"):
            self.write(f"Fee $10 {suffix}.")
            with self.subTest(suffix=suffix):
                with self.assertRaises(ValueError):
                    check_fact(self.root, self.page, "Fee", "$10")
                value = f"$10 {suffix}"
                self.assertIn(value, check_fact(self.root, self.page, "Fee", value))
        for label in ("Projected", "Roughly", "Quarterly", "Estimated", "Expected", "Maximum"):
            self.write(f"{label} fee $10.")
            with self.subTest(label=label), self.assertRaises(ValueError):
                check_fact(self.root, self.page, "Fee", "$10")

    def test_only_the_selected_event_can_use_an_event_date(self) -> None:
        stamp = "2025-02-03"
        for headings, row in (
            ("Item | Billed | Paid | Payment date", "Payment processing | $10 | $15 | 2025-02-03"),
            ("Payment date | Item | Billed | Paid", "2025-02-03 | Payment processing | $10 | $15"),
            ("Item | Billed | Paid | Notes", "Payment processing | $10 | $15 | Paid 2025-02-03"),
        ):
            self.write(f"| {headings} |\n|---|---|---|---|\n| {row} |\n")
            for reverse in (False, True):
                paid = ("Payment processing", "Paid") if reverse else ("Paid", "Payment processing")
                billed = ("Payment processing", "Billed") if reverse else ("Billed", "Payment processing")
                with self.subTest(headings=headings, reverse=reverse):
                    self.assertIn("$15", check_fact(self.root, self.page, paid[0], "$15", subject=paid[1], period=stamp))
                    with self.assertRaises(ValueError):
                        check_fact(self.root, self.page, billed[0], "$10", subject=billed[1], period=stamp)
        self.write("| Item | Paid | Billing date |\n|---|---|---|\n| Billing records | $15 | 2025-02-03 |\n")
        with self.assertRaises(ValueError):
            check_fact(self.root, self.page, "Billing records", "$15", subject="Paid", period=stamp)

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
