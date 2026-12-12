#!/usr/bin/env python3
"""Consolidated eval suite for _tools/rotate_log.py."""

from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path

from eval_lib import run_unittest
import rotate_log as rl


def _make_log(count: int, *, lines_per_entry: int = 8) -> str:
    parts = ["# Wiki Log\n\nHeader intro.\n\n"]
    for i in range(1, count + 1):
        day = f"2026-06-{i:02d}"
        body = "".join(f"- Detail line {j} for entry {i}\n" for j in range(lines_per_entry - 2))
        parts.append(f"## [{day}] ingest | Entry {i}\n{body}\n")
    return "".join(parts)


class RotateLogTests(unittest.TestCase):
    def test_parse_log_ignores_fenced_decoy_and_crlf(self) -> None:
        text = "# Log\r\n\r\n## [2026-06-01] ingest | Real\r\n```md\r\n## [2026-06-02] ingest | Decoy\r\n```\r\n"
        header, entries = rl.parse_log(text)
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0].date, "2026-06-01")
        self.assertIn("# Log", "".join(header))

    def test_lossless_rotation_dry_run_and_headroom(self) -> None:
        with tempfile.TemporaryDirectory(prefix="wiki-rot-") as tmp:
            root = Path(tmp).resolve()
            (root / "wiki").mkdir()
            orig = _make_log(20, lines_per_entry=10)
            (root / "wiki/log.md").write_text(orig, encoding="utf-8")

            plan = rl.build_plan(root, target_lines=80, rotation_date="2026-06-25")
            self.assertFalse(plan.no_op)
            self.assertEqual(plan.moved_entries + plan.kept_entries, 20)
            self.assertEqual(plan.archive_path, root / "wiki/_archive/wiki-log/2026-06-01-to-2026-06-14.md")
            rl.write_plan(root, plan)
            arch_text = plan.archive_path.read_text(encoding="utf-8")
            live_text = (root / "wiki/log.md").read_text(encoding="utf-8")
            _, arch_entries = rl.parse_log(arch_text)
            _, live_entries = rl.parse_log(live_text)
            self.assertEqual(len(arch_entries) + len(live_entries), 21)  # 20 original + 1 rotation entry
            # Re-running at same target is now a no-op.
            self.assertTrue(rl.build_plan(root, target_lines=80, rotation_date="2026-06-25").no_op)

    def test_select_archive_path_reuse_collision_and_symlink_rejection(self) -> None:
        with tempfile.TemporaryDirectory(prefix="wiki-rot-sel-") as tmp:
            root = Path(tmp).resolve()
            base = Path("wiki/_archive/wiki-log/2026-06-01-to-2026-06-10.md")
            p1, pre1 = rl.select_archive_path(root, base, "candidate-A\n")
            self.assertEqual((p1, pre1), (base, None))

            # Identical content reuses existing archive file.
            (root / base).parent.mkdir(parents=True)
            (root / base).write_text("candidate-A\n", encoding="utf-8")
            p_reuse, pre_reuse = rl.select_archive_path(root, base, "candidate-A\n")
            self.assertEqual((p_reuse, pre_reuse), (base, b"candidate-A\n"))

            # Different content allocates -2 suffix.
            p2, pre2 = rl.select_archive_path(root, base, "candidate-B\n")
            self.assertEqual((p2, pre2), (Path("wiki/_archive/wiki-log/2026-06-01-to-2026-06-10-2.md"), None))

            # Regression: symlinked wiki/_archive ancestor is rejected before mkdir.
            root2 = Path(tmp) / "symrepo"
            (root2 / "wiki").mkdir(parents=True)
            target = Path(tmp) / "outside"
            target.mkdir()
            os.symlink(target, root2 / "wiki/_archive")
            with self.assertRaises(rl.RotationError):
                rl.select_archive_path(root2, base, "x\n")

    def test_concurrent_edit_guard_and_strict_date_cli(self) -> None:
        with tempfile.TemporaryDirectory(prefix="wiki-rot-guard-") as tmp:
            root = Path(tmp).resolve()
            (root / "wiki").mkdir()
            (root / "wiki/log.md").write_text(_make_log(15, lines_per_entry=10), encoding="utf-8")
            plan = rl.build_plan(root, target_lines=80, rotation_date="2026-06-25")
            # External mutation invalidates expected preimage.
            (root / "wiki/log.md").write_text("externally modified\n", encoding="utf-8")
            with self.assertRaises(rl.RotationError):
                rl.write_plan(root, plan)

            # Invalid --date rejected cleanly by CLI.
            self.assertEqual(rl.main(["--date", "2026-02-30", "--dry-run"]), 1)


if __name__ == "__main__":
    raise SystemExit(run_unittest())
