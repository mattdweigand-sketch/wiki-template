#!/usr/bin/env python3
"""Regression eval for the _tools/wiki-run runtime launcher.

Proves that the launcher runs Python commands with the same Python 3.13
interpreter it checked, passes arguments and exit status through, refuses an
unsupported Python before the requested command starts, and on macOS puts
native Homebrew tools first for the child command only.
"""

from __future__ import annotations

import os
import platform
import subprocess
import sys
import tempfile
from pathlib import Path
import unittest

from eval_lib import EvalTestCase, active_results

REPO_ROOT = Path(__file__).resolve().parents[2]
LAUNCHER = REPO_ROOT / "_tools" / "wiki-run"

results = active_results

PROBE = (
    "import os, shutil, sys\n"
    "print(os.path.realpath(sys.executable))\n"
    "print(os.path.realpath(os.environ.get('WIKI_RUN_PYTHON', '')))\n"
    "print('%d.%d' % sys.version_info[:2])\n"
    "print(shutil.which('rg') or '')\n"
)


def launch(*args: str, env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [str(LAUNCHER), *args],
        cwd=REPO_ROOT,
        text=True,
        capture_output=True,
        check=False,
        env=env,
        timeout=60,
    )


class LauncherTests(EvalTestCase):
    def test_suite(self) -> None:
        results.record(
            "launcher-is-executable",
            LAUNCHER.is_file() and os.access(LAUNCHER, os.X_OK),
            str(LAUNCHER),
        )

        # The caller's own python3 word must become the checked interpreter.
        for word in ("python3", "python"):
            probe = launch(word, "-c", PROBE)
            lines = probe.stdout.splitlines()
            results.record(
                f"{word}-word-runs-the-checked-interpreter",
                probe.returncode == 0
                and len(lines) == 4
                and lines[0] == lines[1]
                and lines[1] not in {"", os.path.realpath("")}
                and lines[2] == "3.13",
                probe.stdout + probe.stderr,
            )

        passthrough = launch(
            "python3", "-c", "import sys; print(repr(sys.argv[1:])); sys.exit(7)",
            "a b", "", "--x=$HOME", "*",
        )
        results.record(
            "arguments-and-exit-status-pass-through",
            passthrough.returncode == 7
            and passthrough.stdout.strip() == repr(["a b", "", "--x=$HOME", "*"]),
            passthrough.stdout + passthrough.stderr,
        )
        other = launch("sh", "-c", "exit 3")
        results.record("non-python-command-exit-status-passes-through", other.returncode == 3, repr(other))
        empty = launch()
        results.record(
            "no-command-is-a-usage-error",
            empty.returncode == 2 and "usage:" in empty.stderr,
            empty.stdout + empty.stderr,
        )

        # An environment with no Python 3.13 is refused before the command starts.
        with tempfile.TemporaryDirectory(prefix="wiki-run-eval-") as td:
            fake_bin = Path(td) / "bin"
            fake_bin.mkdir()
            marker = Path(td) / "command-ran"
            (fake_bin / "uname").write_text("#!/bin/sh\necho Linux\n", encoding="utf-8")
            (fake_bin / "python3").write_text(
                "#!/bin/sh\n"
                'if [ "$1" = "-c" ]; then exit 1; fi\n'
                f'echo ran > "{marker}"\n'
                "exit 0\n",
                encoding="utf-8",
            )
            for path in fake_bin.iterdir():
                path.chmod(0o755)
            refused = launch("python3", "_tools/lint.py", env={"PATH": str(fake_bin)})
            results.record(
                "unsupported-python-is-refused-before-the-command-starts",
                refused.returncode == 127
                and "no Python 3.13 interpreter found" in refused.stderr
                and not marker.exists(),
                refused.stdout + refused.stderr,
            )

        # The checked python3.13 runs even when a bare python3 on PATH is another program.
        with tempfile.TemporaryDirectory(prefix="wiki-run-eval-") as td:
            fake_bin = Path(td) / "bin"
            fake_bin.mkdir()
            (fake_bin / "uname").write_text("#!/bin/sh\necho Linux\n", encoding="utf-8")
            (fake_bin / "python3").write_text("#!/bin/sh\necho unchecked-python3\n", encoding="utf-8")
            for path in fake_bin.iterdir():
                path.chmod(0o755)
            (fake_bin / "python3.13").symlink_to(os.path.realpath(sys.executable))
            checked = launch(
                "python3", "-c", "import sys; print('%d.%d' % sys.version_info[:2])",
                env={"PATH": str(fake_bin)},
            )
            results.record(
                "checked-interpreter-runs-not-a-bare-python3-lookup",
                checked.returncode == 0 and checked.stdout.strip() == "3.13",
                checked.stdout + checked.stderr,
            )

        # Native tools win over earlier Intel copies on this Mac, for the child only.
        native_rg = Path("/opt/homebrew/bin/rg")
        if platform.system() == "Darwin" and native_rg.is_file():
            caller_path = "/usr/local/bin:/usr/bin:/bin"
            native = launch("python3", "-c", PROBE, env={"PATH": caller_path})
            lines = native.stdout.splitlines()
            results.record(
                "macos-child-gets-native-homebrew-tools-first",
                native.returncode == 0 and len(lines) == 4 and lines[3] == str(native_rg),
                native.stdout + native.stderr,
            )
            caller = launch("sh", "-c", 'printf %s "$PATH"', env={"PATH": caller_path})
            results.record(
                "macos-caller-path-is-kept-after-native-directories",
                caller.returncode == 0 and caller.stdout.endswith(":" + caller_path),
                caller.stdout,
            )
        else:
            print(f"SKIP macos-native-tool-cases (platform={platform.system()})")


if __name__ == "__main__":
    unittest.main(verbosity=2)
