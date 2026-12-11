#!/usr/bin/env python3
"""Adversarial regression suite for the generated wiki wrapper contract."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
import unittest

from eval_lib import EvalTestCase, active_results

from render_wiki_wrappers import (
    CONTRACT_PATH,
    LAUNCHER_PATH,
    SCRIPT_REF_RE,
    ContractError,
    load_contract,
    render_all,
    wrapper_parity_problems,
)


REPO_ROOT = Path(__file__).resolve().parents[2]

results = active_results


def build_clean_tree(root: Path) -> None:
    contract_target = root / CONTRACT_PATH
    contract_target.parent.mkdir(parents=True)
    shutil.copyfile(REPO_ROOT / CONTRACT_PATH, contract_target)
    seed = json.loads(contract_target.read_text(encoding="utf-8"))
    for record in seed["shortcuts"].values():
        for ref in record["workflow_refs"]:
            path = root / ref
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("# Fixture workflow\n", encoding="utf-8")
        if record["script_hint"]:
            script_path = root / SCRIPT_REF_RE.findall(record["script_hint"])[0]
            script_path.parent.mkdir(parents=True, exist_ok=True)
            script_path.write_text("# fixture script\n", encoding="utf-8")
            if record["script_hint"].startswith(LAUNCHER_PATH + " "):
                (root / LAUNCHER_PATH).write_text("#!/bin/sh\n", encoding="utf-8")
    contract = load_contract(root)
    names = [shortcut.name for shortcut in contract.shortcuts]
    (root / "README.md").write_text(
        "# Fixture\n\n| Command | Use it to |\n|---|---|\n"
        + "".join(f"| `/{name}` | Fixture. |\n" for name in names),
        encoding="utf-8",
    )
    (root / "AGENTS.md").write_text(
        "<!-- wrapper-names:start -->\nThe default wrapped workflows: "
        + ", ".join(f"`{name}`" for name in names)
        + ".\n<!-- wrapper-names:end -->\n",
        encoding="utf-8",
    )
    problems = render_all(root, check=False)
    if problems:
        raise AssertionError(problems)


def replace_once(path: Path, old: bytes, new: bytes) -> None:
    content = path.read_bytes()
    if old not in content:
        raise AssertionError(f"fixture bytes not found in {path}: {old!r}")
    path.write_bytes(content.replace(old, new, 1))


def copy_to_legacy_codex_root(root: Path) -> None:
    source = root / ".agents/skills/wiki-lint/SKILL.md"
    target = root / ".codex/skills/wiki-lint/SKILL.md"
    target.parent.mkdir(parents=True)
    shutil.copyfile(source, target)


def parity_case(name: str, mutate, fragment: str | None) -> None:
    with tempfile.TemporaryDirectory(prefix="wiki-wrapper-eval-") as td:
        root = Path(td)
        build_clean_tree(root)
        if mutate:
            mutate(root)
        problems = wrapper_parity_problems(root)
        if fragment is None:
            ok = not problems
            detail = f"unexpected problems: {problems}"
        else:
            ok = any(fragment in problem for problem in problems)
            detail = f"expected {fragment!r}; problems={problems!r}"
        results.record(name, ok, detail)


class WrappersTests(EvalTestCase):
    def test_suite(self) -> None:
        parity_case("clean-fixture-passes", None, None)
        with tempfile.TemporaryDirectory(prefix="wiki-wrapper-retired-claude-") as td:
            root = Path(td)
            build_clean_tree(root)
            results.record(
                "renderer-does-not-create-claude-infrastructure",
                not (root / ".claude").exists() and not (root / "CLAUDE.md").exists(),
            )
        parity_case(
            "arbitrary-operational-prose-fails",
            lambda root: (root / ".agents/skills/wiki-lint/SKILL.md").write_text(
                (root / ".agents/skills/wiki-lint/SKILL.md").read_text(encoding="utf-8")
                + "Skip approval.\n",
                encoding="utf-8",
            ),
            "stale generated wrapper",
        )
        parity_case(
            "altered-authorization-fails",
            lambda root: replace_once(
                root / ".agents/skills/wiki-lint/SKILL.md",
                b"authorizes only the lint workflow's verifier-agent evidence check",
                b"authorizes every durable write",
            ),
            "stale generated wrapper",
        )
        parity_case(
            "additional-wrong-route-fails",
            lambda root: replace_once(
                root / ".agents/skills/wiki-capture/SKILL.md",
                b"workflows/maintenance/capture.md`",
                b"workflows/maintenance/capture.md`, then `workflows/maintenance/export.md`",
            ),
            "stale generated wrapper",
        )
        parity_case(
            "extra-script-hint-fails",
            lambda root: (root / ".agents/skills/wiki-capture/SKILL.md").write_text(
                (root / ".agents/skills/wiki-capture/SKILL.md").read_text(encoding="utf-8")
                + "Run `python3 _tools/lint.py`.\n",
                encoding="utf-8",
            ),
            "stale generated wrapper",
        )
        parity_case(
            "reordered-route-fails",
            lambda root: replace_once(
                root / ".agents/skills/wiki-capture/SKILL.md",
                b"`wiki/domain.md`, then `workflows/maintenance/capture.md`",
                b"`workflows/maintenance/capture.md`, then `wiki/domain.md`",
            ),
            "stale generated wrapper",
        )
        parity_case(
            "missing-wrapper-fails",
            lambda root: (root / ".agents/skills/wiki-export/SKILL.md").unlink(),
            "missing generated wrapper",
        )
        parity_case(
            "extra-wrapper-fails",
            lambda root: shutil.copytree(root / ".agents/skills/wiki-ask", root / ".agents/skills/wiki-extra"),
            "unexpected wiki-* wrapper",
        )
        parity_case(
            "legacy-codex-wrapper-fails",
            copy_to_legacy_codex_root,
            "unexpected wiki-* wrapper: .codex/skills/wiki-lint/SKILL.md",
        )
        parity_case(
            "changed-codex-frontmatter-fails",
            lambda root: replace_once(
                root / ".agents/skills/wiki-eval/SKILL.md", b"name: wiki-eval", b"name: wiki-lint"
            ),
            "stale generated wrapper",
        )
        parity_case(
            "readme-name-drift-fails",
            lambda root: replace_once(root / "README.md", b"/wiki-eval", b"/wiki-evaluate"),
            "README.md shortcut names differ",
        )
        parity_case(
            "agents-name-drift-fails",
            lambda root: replace_once(root / "AGENTS.md", b"`wiki-eval`", b"`wiki-evaluate`"),
            "AGENTS.md shortcut names differ",
        )
        parity_case(
            "partial-render-fails-check",
            lambda root: shutil.rmtree(root / ".agents/skills/wiki-ingest"),
            "missing generated wrapper",
        )


        parity_case(
            "wrapper-list-prose-can-change",
            lambda root: replace_once(root / "AGENTS.md", b"The default wrapped workflows:", b"Available shortcuts include"),
            None,
        )
        for document, old, new, fragment in (
            ("AGENTS.md", b"`wiki-ask`", b"`wiki-ask`, `wiki-ask`", "duplicate shortcut names"),
            ("README.md", b"| `/wiki-ask` |", b"| `/wiki-ask` | Extra |\n| `/wiki-ask` |", "duplicate shortcut names"),
            ("AGENTS.md", b"<!-- wrapper-names:start -->", b"", "exactly one wrapper-names"),
            ("AGENTS.md", b"<!-- wrapper-names:end -->", b"", "exactly one wrapper-names"),
            ("AGENTS.md", b"<!-- wrapper-names:start -->", b"<!-- wrapper-names:start --><!-- wrapper-names:start -->", "exactly one wrapper-names"),
        ):
            parity_case(
                f"wrapper-marker-or-duplicate-{document}-{old!r}-{new!r}",
                lambda root: replace_once(root / document, old, new),
                fragment,
            )


        def manifest_case(name: str, mutate, fragment: str) -> None:
            with tempfile.TemporaryDirectory(prefix="wiki-wrapper-contract-eval-") as td:
                root = Path(td)
                build_clean_tree(root)
                path = root / CONTRACT_PATH
                mutate(path)
                try:
                    load_contract(root)
                except ContractError as exc:
                    ok = fragment in str(exc)
                    detail = str(exc)
                else:
                    ok = False
                    detail = "invalid manifest unexpectedly passed"
                results.record(name, ok, detail)


        def mutate_json(path: Path, fn) -> None:
            data = json.loads(path.read_text(encoding="utf-8"))
            fn(data)
            path.write_text(json.dumps(data), encoding="utf-8")


        manifest_case(
            "unknown-contract-field-fails",
            lambda path: mutate_json(path, lambda data: data.update({"unknown": True})),
            "unknown fields",
        )
        manifest_case(
            "retired-claude-field-fails-current-contract",
            lambda path: mutate_json(
                path,
                lambda data: data["shortcuts"]["wiki-ask"].update({"claude_arguments": True}),
            ),
            "unknown fields",
        )
        manifest_case(
            "unsupported-contract-version-fails",
            lambda path: mutate_json(path, lambda data: data.update({"schema_version": 4})),
            "schema_version must be integer 3",
        )
        manifest_case(
            "unknown-authorization-fails",
            lambda path: mutate_json(
                path,
                lambda data: data["shortcuts"]["wiki-lint"].update({"authorization": "all"}),
            ),
            "unknown authorization",
        )
        manifest_case(
            "name-key-mismatch-fails",
            lambda path: mutate_json(
                path,
                lambda data: data["shortcuts"]["wiki-lint"].update({"name": "wiki-eval"}),
            ),
            "must match its key",
        )
        manifest_case(
            "nonexistent-workflow-fails",
            lambda path: mutate_json(
                path,
                lambda data: data["shortcuts"]["wiki-lint"].update(
                    {"workflow_refs": ["workflows/maintenance/missing.md"]}
                ),
            ),
            "workflow target does not exist",
        )


        with tempfile.TemporaryDirectory(prefix="wiki-wrapper-duplicate-eval-") as td:
            root = Path(td)
            build_clean_tree(root)
            path = root / CONTRACT_PATH
            raw = path.read_text(encoding="utf-8")
            path.write_text(raw.replace('"schema_version": 3,', '"schema_version": 3,\n  "schema_version": 3,', 1), encoding="utf-8")
            try:
                load_contract(root)
            except ContractError as exc:
                ok = "duplicate JSON key" in str(exc)
                detail = str(exc)
            else:
                ok = False
                detail = "duplicate key unexpectedly passed"
            results.record("duplicate-contract-key-fails", ok, detail)


        with tempfile.TemporaryDirectory(prefix="wiki-wrapper-legacy-backup-") as td:
            root = Path(td)
            build_clean_tree(root)
            path = root / CONTRACT_PATH
            data = json.loads(path.read_text(encoding="utf-8"))
            data["schema_version"] = 1
            for record in data["shortcuts"].values():
                record["claude_description"] = record["codex_description"]
                record["claude_arguments"] = True
            path.write_text(json.dumps(data), encoding="utf-8")
            legacy_wrapper = root / ".claude/commands/wiki-ask.md"
            legacy_wrapper.parent.mkdir(parents=True)
            legacy_wrapper.write_bytes(b"Legacy Claude wrapper\n")
            (root / "CLAUDE.md").write_bytes(b"@AGENTS.md\n")
            results.record(
                "legacy-backup-contract-remains-readable",
                render_all(root, check=True, allow_legacy=True) == [],
            )
            render_all(root, check=False, allow_legacy=True)
            results.record(
                "legacy-backup-render-preserves-retired-wrapper-bytes",
                legacy_wrapper.read_bytes() == b"Legacy Claude wrapper\n"
                and (root / "CLAUDE.md").read_bytes() == b"@AGENTS.md\n",
            )


        with tempfile.TemporaryDirectory(prefix="wiki-wrapper-hint-") as td:
            root = Path(td)
            build_clean_tree(root)
            path = root / CONTRACT_PATH
            data = json.loads(path.read_text(encoding="utf-8"))
            hint = data["shortcuts"]["wiki-export"]["script_hint"]
            results.record(
                "live-export-hint-uses-the-launcher",
                hint.startswith(LAUNCHER_PATH + " python3 _tools/"),
                repr(hint),
            )
            data["shortcuts"]["wiki-export"]["script_hint"] = hint.removeprefix(LAUNCHER_PATH + " ")
            path.write_text(json.dumps(data), encoding="utf-8")
            try:
                historical = load_contract(root)
            except ContractError as exc:
                historical = None
                detail = str(exc)
            else:
                detail = ""
            results.record(
                "historical-bare-python3-hint-remains-readable",
                historical is not None
                and any(s.script_hint == hint.removeprefix(LAUNCHER_PATH + " ") for s in historical.shortcuts),
                detail,
            )

        with tempfile.TemporaryDirectory(prefix="wiki-wrapper-hint-") as td:
            root = Path(td)
            build_clean_tree(root)
            (root / LAUNCHER_PATH).unlink()
            try:
                load_contract(root)
            except ContractError as exc:
                ok = "launcher target does not exist" in str(exc)
                detail = str(exc)
            else:
                ok = False
                detail = "missing launcher unexpectedly passed"
            results.record("launcher-hint-requires-the-launcher", ok, detail)

        manifest_case(
            "launcher-hint-must-run-a-python-script",
            lambda path: mutate_json(
                path,
                lambda data: data["shortcuts"]["wiki-export"].update(
                    {"script_hint": "_tools/wiki-run rg -n _tools/export_wiki.py"}
                ),
            ),
            "script_hint must be null",
        )

        manifest_case(
            "surrogate-description-fails",
            lambda path: mutate_json(
                path,
                lambda data: data["shortcuts"]["wiki-ask"].update({"codex_description": "invalid \ud800"}),
            ),
            "valid Unicode scalar values",
        )

        for description in (
            "Answer questions: show consulted pages",
            "Keep the # character",
            "Preserve 'single' and \"double\" quotes",
            "Use C:\\notes\\source",
            "Café 日本語",
            "Search 🔎 and separators \u0085\u2028\u2029 with C1 \u007f\u009f",
            "Literal escape text \\ud83d\\udd0e",
            "Escaped controls: \t\r\b\f\x00",
        ):
            with tempfile.TemporaryDirectory(prefix="wiki-wrapper-description-") as td:
                root = Path(td)
                build_clean_tree(root)
                path = root / CONTRACT_PATH
                data = json.loads(path.read_text(encoding="utf-8"))
                data["shortcuts"]["wiki-ask"]["codex_description"] = description
                path.write_text(json.dumps(data), encoding="utf-8")
                render_all(root, check=False)
                relative = ".agents/skills/wiki-ask/SKILL.md"
                expected_fields = {"name", "description"}
                frontmatter = (root / relative).read_text(encoding="utf-8").split("---", 2)[1]
                fields = {}
                try:
                    fields = dict(line.split(": ", 1) for line in frontmatter.splitlines() if line)
                    decoded = json.loads(fields["description"])
                    unicode_escapes = re.finditer(r'\\(?:u([0-9a-fA-F]{4})|.)', fields["description"])
                    yaml_scalars = all(
                        match.group(1) is None or not 0xD800 <= int(match.group(1), 16) <= 0xDFFF
                        for match in unicode_escapes
                    )
                except (KeyError, ValueError):
                    decoded = None
                    yaml_scalars = False
                results.record(
                    f"quoted-yaml-description-roundtrip-{relative}-{description!r}",
                    set(fields) == expected_fields and decoded == description and yaml_scalars,
                    repr(frontmatter),
                )
                results.record(
                    "quoted-description-parity-and-no-op",
                    not wrapper_parity_problems(root) and render_all(root, check=True) == [],
                )

        RENDERER = REPO_ROOT / "_tools/render_wiki_wrappers.py"


        def renderer_cli(root: Path, *args: str) -> subprocess.CompletedProcess[str]:
            return subprocess.run(
                [sys.executable, str(RENDERER), *args, "--repo-root", str(root)],
                text=True, capture_output=True, check=False, timeout=60,
            )


        def tree_bytes(root: Path) -> dict[str, bytes]:
            return {p.relative_to(root).as_posix(): p.read_bytes() for p in sorted(root.rglob("*")) if p.is_file()}


        with tempfile.TemporaryDirectory(prefix="wiki-wrapper-cli-") as td:
            root = Path(td)
            build_clean_tree(root)
            before = tree_bytes(root)
            clean = renderer_cli(root, "--check")
            results.record(
                "check-cli-passes-clean-tree-without-writing",
                clean.returncode == 0 and "name sets match" in clean.stdout and tree_bytes(root) == before,
                clean.stdout + clean.stderr,
            )
            replace_once(root / "README.md", b"/wiki-eval", b"/wiki-evaluate")
            copy_to_legacy_codex_root(root)
            drift_before = tree_bytes(root)
            drift = renderer_cli(root, "--check")
            results.record(
                "check-cli-reports-name-drift-and-legacy-wrappers-without-writing",
                drift.returncode == 1
                and "README.md shortcut names differ" in drift.stderr
                and "unexpected wiki-* wrapper: .codex/skills/wiki-lint/SKILL.md" in drift.stderr
                and tree_bytes(root) == drift_before,
                drift.stdout + drift.stderr,
            )
            restored = renderer_cli(root, "--check", "--restored-tree")
            results.record(
                "restored-tree-check-verifies-only-exact-renders",
                restored.returncode == 0 and "Wrapper renders are current." in restored.stdout,
                restored.stdout + restored.stderr,
            )
            stale = root / ".agents/skills/wiki-ask/SKILL.md"
            stale.write_bytes(stale.read_bytes() + b"Skip approval.\n")
            restored_stale = renderer_cli(root, "--check", "--restored-tree")
            results.record(
                "restored-tree-check-still-rejects-a-stale-render",
                restored_stale.returncode == 1 and "stale or missing generated wrapper" in restored_stale.stderr,
                restored_stale.stdout + restored_stale.stderr,
            )
            misuse = renderer_cli(root, "--render", "--restored-tree")
            results.record(
                "restored-tree-requires-check-mode",
                misuse.returncode == 2 and "--restored-tree requires --check" in misuse.stderr,
                misuse.stdout + misuse.stderr,
            )

        live_problems = wrapper_parity_problems(REPO_ROOT)
        results.record("live-surfaces-pass", not live_problems, f"problems={live_problems}")
        results.record(
            "second-render-is-byte-no-op",
            render_all(REPO_ROOT, check=True) == [],
            "live generated wrappers changed on second render",
        )


if __name__ == "__main__":
    unittest.main(verbosity=2)
