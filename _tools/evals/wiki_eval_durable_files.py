#!/usr/bin/env python3
"""Consolidated eval suite for _tools/_durable_files.py."""

from __future__ import annotations

import os
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from eval_lib import run_unittest
import _durable_files as df


class DurableFilesTests(unittest.TestCase):
    def test_atomic_replace_exclusive_and_guards(self) -> None:
        with tempfile.TemporaryDirectory(prefix="wiki-df-") as tmp:
            root = Path(tmp).resolve()
            f = root / "a.txt"
            df.atomic_replace_bytes(f, b"v1", mode=0o600, root=root)
            self.assertEqual(f.read_bytes(), b"v1")
            self.assertEqual(stat.S_IMODE(f.stat().st_mode), 0o600)

            # Matching expected_sha256 succeeds; wrong sha256 fails cleanly.
            df.atomic_replace_bytes(f, b"v2", expected_sha256=df.sha256_bytes(b"v1"), root=root)
            self.assertEqual(f.read_bytes(), b"v2")
            with self.assertRaises(df.DurableFileError):
                df.atomic_replace_bytes(f, b"v3", expected_sha256="0" * 64, root=root)

            # Exclusive create succeeds once, refuses overwrite.
            ex = root / "once.txt"
            df.exclusive_write_bytes(ex, b"first", mode=0o600, root=root)
            self.assertEqual(ex.read_bytes(), b"first")
            with self.assertRaises(df.DurableFileError):
                df.exclusive_write_bytes(ex, b"second", root=root)

            # Symlink, hardlink, directory, ancestor symlink, and FIFO rejected.
            sym = root / "sym.txt"
            os.symlink(f, sym)
            with self.assertRaises(df.DurableFileError):
                df.atomic_replace_bytes(sym, b"x", root=root)

            hl = root / "hard.txt"
            os.link(f, hl)
            with self.assertRaises(df.DurableFileError):
                df.atomic_replace_bytes(f, b"x", root=root)
            hl.unlink()

            sub = root / "real"
            sub.mkdir()
            symdir = root / "symdir"
            os.symlink(sub, symdir)
            with self.assertRaises(df.DurableFileError):
                df.atomic_replace_bytes(symdir / "x.txt", b"x", root=root)

            fifo = root / "pipe"
            os.mkfifo(fifo)
            with self.assertRaises(df.DurableFileError):
                df.read_regular_bytes(fifo, root=root)

    def test_atomic_write_batch_rollback_output_modes_and_create_parents(self) -> None:
        with tempfile.TemporaryDirectory(prefix="wiki-dfb-") as tmp:
            root = Path(tmp).resolve()
            a = root / "a.txt"
            b = root / "b.txt"
            a.write_bytes(b"orig-a")
            a.chmod(0o640)
            b.write_bytes(b"orig-b")

            # Unknown key and invalid mode values in output_modes fail cleanly on readable files.
            with self.assertRaises(df.DurableFileError):
                df.atomic_write_batch(root, {"a.txt": b"new"}, output_modes={"wrong.txt": 0o644})
            for bad_mode in (-1, True, 0o10000):
                with self.assertRaises(df.DurableFileError):
                    df.atomic_write_batch(root, {"a.txt": b"new"}, output_modes={"a.txt": bad_mode})  # type: ignore[dict-item]

            # Real mid-batch rollback: create parent dir, install first existing file + new file, fail os.replace on third.
            real_replace = os.replace
            calls = {"n": 0}

            def flaky_replace(src: object, dst: object) -> None:
                calls["n"] += 1
                if calls["n"] == 3:
                    raise OSError("simulated mid-batch crash")
                real_replace(src, dst)

            new_dir = root / "newdir"
            with mock.patch("os.replace", side_effect=flaky_replace):
                with self.assertRaises(df.DurableFileError):
                    df.atomic_write_batch(
                        root,
                        {"a.txt": b"new-a", "newdir/c_new.txt": b"created", "z.txt": b"new-z"},
                        output_modes={"a.txt": 0o600, "newdir/c_new.txt": 0o600, "z.txt": 0o600},
                        create_parents=[new_dir],
                    )
            # First file restored to exact preimage bytes and mode; newly created file and dir cleaned up.
            self.assertEqual(a.read_bytes(), b"orig-a")
            self.assertEqual(stat.S_IMODE(a.stat().st_mode), 0o640)
            self.assertFalse(new_dir.exists())
            self.assertFalse((root / "z.txt").exists())

            # On-demand parent creation succeeds via sibling or nested unresolved symlinked root, and rejects outside root.
            with tempfile.TemporaryDirectory(prefix="wiki-dfb-alias-") as alias_tmp:
                root_alias = Path(alias_tmp) / "root-link"
                os.symlink(root, root_alias)
                df.atomic_write_batch(root_alias, {"newdir/ok.txt": b"hello"}, create_parents=[root_alias / "newdir"])
                self.assertEqual((new_dir / "ok.txt").read_bytes(), b"hello")
            nested_alias = root / "self-link"
            os.symlink(root, nested_alias)
            df.atomic_write_batch(nested_alias, {"newdir2/ok.txt": b"hello2"}, create_parents=[nested_alias / "newdir2"])
            self.assertEqual((root / "newdir2/ok.txt").read_bytes(), b"hello2")
            with self.assertRaises(df.DurableFileError):
                df.atomic_write_batch(root, {"a.txt": b"x"}, create_parents=[root.parent / "outside"])

    def test_stable_lock_cross_process_and_strict_json(self) -> None:
        with tempfile.TemporaryDirectory(prefix="wiki-dfl-") as tmp:
            lock = Path(tmp) / ".lock"
            with df.stable_lock(lock):
                probe = subprocess.run(
                    [sys.executable, "-c", f"import fcntl, os; fd=os.open({str(lock)!r}, os.O_CREAT|os.O_RDWR); fcntl.flock(fd, fcntl.LOCK_EX|fcntl.LOCK_NB)"],
                    capture_output=True, text=True, check=False,
                )
                self.assertNotEqual(probe.returncode, 0)

        with self.assertRaises(df.DuplicateJsonKeyError):
            df.load_strict_json_text('{"a": 1, "a": 2}')
        self.assertEqual(df.load_strict_json_text('{"a": 1, "b": 2}'), {"a": 1, "b": 2})


if __name__ == "__main__":
    raise SystemExit(run_unittest())
