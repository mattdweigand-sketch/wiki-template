#!/usr/bin/env python3
"""Behavioral evals for atomic file replacement, batch rollback, and stable locks."""

from __future__ import annotations

import os
import socket
import stat
import subprocess
import sys
import tempfile
from pathlib import Path
from unittest.mock import patch
import unittest

from eval_lib import EvalTestCase, active_results

import _durable_files as durable
from _evidence_fidelity import atomic_json
from render_wiki_wrappers import atomic_write

REPO_ROOT = Path(__file__).resolve().parents[2]

results = active_results


class DurableFilesTests(EvalTestCase):
    def test_suite(self) -> None:
        with tempfile.TemporaryDirectory(prefix="wiki-durable-eval-") as td:
            root = Path(td)
            target = root / "target"
            target.write_bytes(b"old")
            digest = durable.atomic_replace_bytes(target, b"new")
            results.record(
                "complete-replacement-passes",
                target.read_bytes() == b"new" and digest == durable.sha256_bytes(b"new"),
                "replacement mismatch",
            )

            changed = root / "concurrent"
            changed.write_bytes(b"planned")
            expected = durable.sha256_bytes(b"planned")
            changed.write_bytes(b"third-party")
            try:
                durable.atomic_replace_bytes(changed, b"output", expected_sha256=expected)
            except durable.DurableFileError as exc:
                ok = "changed" in str(exc) and changed.read_bytes() == b"third-party"
                detail = str(exc)
            else:
                ok = False
                detail = "concurrent edit was overwritten"
            results.record("preimage-recheck-preserves-third-party-bytes", ok, detail)

            absent = root / "absent"
            durable.atomic_replace_bytes(absent, b"created", expected_sha256=None)
            results.record("missing-target-can-be-created", absent.read_bytes() == b"created", "create failed")

            # Existing file rejected when expected_sha256=None (expected absent).
            try:
                durable.atomic_replace_bytes(absent, b"overwrite", expected_sha256=None)
            except durable.DurableFileError:
                absent_guard_ok = absent.read_bytes() == b"created"
            else:
                absent_guard_ok = False
            results.record("expected-absent-rejects-existing-file", absent_guard_ok)

            for kind in ("symlink", "hardlink", "directory", "fifo", "socket"):
                victim = root / f"unsafe-{kind}"
                anchor = root / f"anchor-{kind}"
                anchor.write_bytes(b"anchor")
                sock = None
                if kind == "symlink":
                    victim.symlink_to(anchor)
                elif kind == "hardlink":
                    os.link(anchor, victim)
                elif kind == "directory":
                    victim.mkdir()
                elif kind == "fifo":
                    os.mkfifo(victim)
                else:
                    sock = socket.socket(socket.AF_UNIX)
                    sock.bind(str(victim))
                try:
                    try:
                        durable.atomic_replace_bytes(victim, b"new")
                    except durable.DurableFileError:
                        ok = True
                    else:
                        ok = False
                finally:
                    if sock is not None:
                        sock.close()
                results.record(f"unsafe-{kind}-target-fails", ok, f"accepted {kind}")

            real_parent = root / "real-parent"
            real_parent.mkdir()
            link_parent = root / "link-parent"
            link_parent.symlink_to(real_parent, target_is_directory=True)
            try:
                durable.atomic_replace_bytes(link_parent / "file", b"x")
            except durable.DurableFileError as exc:
                ok = "symlink" in str(exc)
                detail = str(exc)
            else:
                ok = False
                detail = "symlink parent accepted"
            results.record("symlinked-parent-fails", ok, detail)

            # Ancestor symlink below root is also rejected when root is passed.
            nested_real = real_parent / "sub"
            nested_real.mkdir()
            try:
                durable.atomic_replace_bytes(link_parent / "sub" / "file", b"x", root=root)
            except durable.DurableFileError as exc:
                ancestor_ok = "symlink" in str(exc) and not (nested_real / "file").exists()
            else:
                ancestor_ok = False
            results.record("symlinked-ancestor-below-root-fails", ancestor_ok)

            # Multi-file atomic_write_batch commits all or rolls back on failure.
            b1 = root / "batch-one.txt"
            b2 = root / "batch-two.txt"
            b1.write_bytes(b"v1")
            b1.chmod(0o644)
            durable.atomic_write_batch(
                root,
                {"batch-one.txt": b"v2", "batch-two.txt": b"created-two"},
                expected_preimages={"batch-one.txt": b"v1", "batch-two.txt": None},
                output_modes={"batch-one.txt": 0o644, "batch-two.txt": 0o600},
            )
            results.record(
                "atomic-write-batch-commits-all",
                b1.read_bytes() == b"v2"
                and b2.read_bytes() == b"created-two"
                and stat.S_IMODE(b2.stat().st_mode) == 0o600,
            )

            real_os_replace = os.replace
            call_n = [0]

            def fail_second_replace(src, dst, *args, **kwargs):
                call_n[0] += 1
                if call_n[0] == 2:
                    raise OSError("injected second target replace failure")
                return real_os_replace(src, dst, *args, **kwargs)

            b3 = root / "batch-three.txt"
            with patch.object(os, "replace", side_effect=fail_second_replace):
                try:
                    durable.atomic_write_batch(
                        root,
                        {"batch-one.txt": b"v3", "batch-three.txt": b"never"},
                        expected_preimages={"batch-one.txt": b"v2", "batch-three.txt": None},
                    )
                except durable.DurableFileError:
                    rolled_back = b1.read_bytes() == b"v2" and not b3.exists()
                else:
                    rolled_back = False
            results.record("atomic-write-batch-rolls-back-on-mid-batch-failure", rolled_back)

            lock = root / ".stable.lock"
            child_code = (
                "import sys\n"
                "from pathlib import Path\n"
                "from _durable_files import stable_lock\n"
                "print('READY', flush=True)\n"
                "with stable_lock(Path(sys.argv[1])):\n"
                "    print('ACQUIRED', flush=True)\n"
            )
            with durable.stable_lock(lock):
                inode_before = lock.stat().st_ino
                protected = root / "protected"
                protected.write_bytes(b"old")
                durable.atomic_replace_bytes(protected, b"new")
                proc = subprocess.Popen(
                    [sys.executable, "-c", child_code, str(lock)],
                    cwd=REPO_ROOT / "_tools",
                    text=True,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                )
                assert proc.stdout is not None
                ready = proc.stdout.readline().strip()
                try:
                    proc.wait(timeout=0.15)
                except subprocess.TimeoutExpired:
                    blocked = True
                else:
                    blocked = False
            stdout, stderr = proc.communicate(timeout=5)
            results.record(
                "stable-lock-excludes-across-target-replacement",
                ready == "READY" and blocked and "ACQUIRED" in stdout and lock.stat().st_ino == inode_before,
                f"ready={ready!r} blocked={blocked} stdout={stdout!r} stderr={stderr!r}",
            )

        with tempfile.TemporaryDirectory(prefix="wiki-durable-first-lock-") as td:
            lock = Path(td) / ".first.lock"
            child_code = (
                "import os, sys\n"
                "from pathlib import Path\n"
                "from _durable_files import stable_lock\n"
                "print('CREATING', flush=True)\n"
                "input()\n"
                "with stable_lock(Path(sys.argv[1])):\n"
                "    print('LOCKED', flush=True)\n"
            )
            children = [
                subprocess.Popen(
                    [sys.executable, "-c", child_code, str(lock)],
                    cwd=REPO_ROOT / "_tools",
                    text=True,
                    stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                )
                for _ in range(4)
            ]
            ready = [child.stdout.readline().strip() for child in children]
            for child in children:
                child.stdin.write("GO\n")
                child.stdin.flush()
            outputs = [child.communicate(timeout=10) for child in children]
            results.record(
                "concurrent-first-lock-creation-succeeds",
                ready == ["CREATING"] * 4
                and all(
                    child.returncode == 0 and output[0].strip() == "LOCKED"
                    for child, output in zip(children, outputs)
                ),
                repr(outputs),
            )

        with tempfile.TemporaryDirectory(prefix="wiki-durable-fifo-swap-") as td:
            fifo_path = Path(td) / "fifo"
            os.mkfifo(fifo_path)
            try:
                durable.read_regular_bytes(fifo_path)
            except durable.DurableFileError:
                fifo_rejected = True
            else:
                fifo_rejected = False
            results.record("fifo-read-does-not-block-and-fails", fifo_rejected)

        for operation in ("read", "lock"):
            for defect in ("permission", "symlink", "fifo"):
                with tempfile.TemporaryDirectory(prefix="wiki-durable-open-race-") as td:
                    root = Path(td).resolve()
                    path = root / "target"
                    outside = root / "outside"
                    path.write_bytes(b"old")
                    outside.write_bytes(b"outside")
                    real_open = os.open
                    fired = [False]

                    def raced_open(name, flags, *args, **kwargs):
                        if Path(name) == path and not fired[0]:
                            fired[0] = True
                            if defect == "permission":
                                raise PermissionError("injected permission")
                            path.unlink()
                            if defect == "symlink":
                                path.symlink_to(outside)
                            elif defect == "fifo":
                                os.mkfifo(path)
                        return real_open(name, flags, *args, **kwargs)

                    with patch.object(os, "open", raced_open):
                        try:
                            if operation == "lock":
                                with durable.stable_lock(path):
                                    pass
                            else:
                                durable.read_regular_bytes(path, allow_missing=True)
                        except durable.DurableFileError:
                            rejected = True
                        else:
                            rejected = False
                    results.record(
                        f"{operation}-open-{defect}-handled",
                        fired[0] and rejected and outside.read_bytes() == b"outside",
                    )

        for prefix, write, content in (
            ("evidence-json-writer", atomic_json, {"fixture": True}),
            ("wrapper-writer", atomic_write, b"fixture wrapper\n"),
        ):
            with tempfile.TemporaryDirectory(prefix="wiki-writer-durability-") as td:
                target = Path(td) / "out" / "file"
                real_fsync = os.fsync
                synced_directories: list[int] = []

                def recording_fsync(fd, real_fsync=real_fsync, synced=synced_directories):
                    if stat.S_ISDIR(os.fstat(fd).st_mode):
                        synced.append(fd)
                    return real_fsync(fd)

                with patch.object(os, "fsync", recording_fsync):
                    write(target, content)
                results.record(
                    f"{prefix}-fsyncs-parent-directory-after-install",
                    bool(synced_directories)
                    and target.is_file()
                    and stat.S_IMODE(target.stat().st_mode) == 0o600,
                    f"directory fsyncs={len(synced_directories)}",
                )
            with tempfile.TemporaryDirectory(prefix="wiki-writer-durability-") as td:
                outside = Path(td) / "outside"
                outside.write_bytes(b"outside\n")
                link = Path(td) / "link"
                link.symlink_to(outside)
                try:
                    write(link, content)
                except OSError:
                    refused = True
                else:
                    refused = False
                results.record(
                    f"{prefix}-refuses-symlinked-destination",
                    refused and link.is_symlink() and outside.read_bytes() == b"outside\n",
                    f"refused={refused} link={link.is_symlink()}",
                )

        # atomic_write_batch create_parents: creates allowed absent parent, rolls back on failure,
        # and refuses outside-root create_parents.
        with tempfile.TemporaryDirectory(prefix="wiki-batch-create-parents-") as td:
            root = Path(td).resolve()
            (root / "wiki").mkdir()
            (root / "wiki/existing.md").write_bytes(b"orig\n")
            new_parent = root / "wiki/analyses"
            durable.atomic_write_batch(
                root,
                {"wiki/analyses/a.md": b"new\n", "wiki/existing.md": b"updated\n"},
                expected_preimages={"wiki/analyses/a.md": None, "wiki/existing.md": b"orig\n"},
                create_parents=[new_parent],
            )
            results.record(
                "batch-create-parents-installs-absent-dir",
                new_parent.is_dir() and (new_parent / "a.md").read_bytes() == b"new\n",
            )

            outside_parent = root.parent / "outside-dir"
            try:
                durable.atomic_write_batch(
                    root,
                    {"wiki/existing.md": b"nope\n"},
                    create_parents=[outside_parent],
                )
            except durable.DurableFileError:
                outside_rejected = True
            else:
                outside_rejected = False
            results.record(
                "batch-create-parents-rejects-outside-root",
                outside_rejected and not outside_parent.exists(),
            )

        # Unresolved root beneath a symlinked OS prefix (e.g. /var -> /private/var on macOS)
        # must still accept create_parents constructed from that unresolved root.
        with tempfile.TemporaryDirectory(prefix="wiki-batch-symlink-prefix-") as td:
            real_base = Path(td).resolve() / "real"
            (real_base / "wiki").mkdir(parents=True)
            alias_root = Path(td) / "alias"
            alias_root.symlink_to(real_base, target_is_directory=True)
            alias_parent = alias_root / "wiki/concepts"
            durable.atomic_write_batch(
                alias_root,
                {"wiki/concepts/b.md": b"ok\n"},
                expected_preimages={"wiki/concepts/b.md": None},
                create_parents=[alias_parent],
            )
            results.record(
                "batch-create-parents-accepts-unresolved-root-alias",
                (real_base / "wiki/concepts/b.md").read_bytes() == b"ok\n",
            )


if __name__ == "__main__":
    unittest.main(verbosity=2)
