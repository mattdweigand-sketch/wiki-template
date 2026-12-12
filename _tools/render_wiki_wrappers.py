#!/usr/bin/env python3
"""Render and verify .agents/skills/wiki-*/SKILL.md wrappers from _meta/wiki-wrapper-contract.json."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from _fs import atomic_write_bytes, load_json, meta_relpath

REPO_ROOT = Path(__file__).resolve().parents[1]
CONTRACT_REL = meta_relpath("wiki-wrapper-contract.json")
SKILLS_ROOT = Path(".agents/skills")


def _render_skill(name: str, spec: dict[str, Any], contract_rel: str) -> bytes:
    title = " ".join(p.title() for p in name.split("-"))
    routed = ", then ".join(f"`{r}`" for r in spec["workflow_refs"])
    desc = json.dumps(str(spec["codex_description"]), ensure_ascii=False)
    lines = [
        f"---\nname: {name}\ndescription: {desc}\n---\n\n",
        f"# {title}\n\n",
        f"Run `{name}` through the canonical wiki workflow for this repo. ",
        f"Read `AGENTS.md`, then `wiki/domain.md`, then {routed}, and follow the routed Load / Skip list exactly.\n",
    ]
    if hint := spec.get("script_hint"):
        lines.append(f"Command hint: `{hint}`.\n")
    if spec.get("authorization") == "lint-evidence-check":
        lines.append("Invoking this wrapper authorizes only the lint workflow's verifier-agent evidence check.\n")
    lines.append(f"This wrapper is generated from `{contract_rel}`; canonical behavior lives in `workflows/`.\n")
    return "".join(lines).encode("utf-8")


def sync_wrappers(repo_root: Path = REPO_ROOT, *, check: bool = True) -> list[str]:
    data = load_json(repo_root / CONTRACT_REL)
    shortcuts: dict[str, dict[str, Any]] = data["shortcuts"]
    expected: dict[Path, bytes] = {}
    problems: list[str] = []
    for name in sorted(shortcuts):
        spec = shortcuts[name]
        for ref in spec["workflow_refs"]:
            if not (repo_root / ref).is_file():
                problems.append(f"shortcut {name}: missing workflow {ref}")
        expected[SKILLS_ROOT / name / "SKILL.md"] = _render_skill(name, spec, CONTRACT_REL.as_posix())

    present = (
        {p.relative_to(repo_root) for p in (repo_root / SKILLS_ROOT).glob("wiki-*/SKILL.md") if p.is_file()}
        if (repo_root / SKILLS_ROOT).is_dir()
        else set()
    )
    for rel in sorted(present - set(expected)):
        problems.append(f"unexpected wrapper: {rel.as_posix()}")

    for rel, content in sorted(expected.items()):
        path = repo_root / rel
        current = path.read_bytes() if path.is_file() else None
        if current == content:
            continue
        if check:
            problems.append(f"stale or missing wrapper: {rel.as_posix()}")
        else:
            atomic_write_bytes(path, content, mode=0o644)
    return problems


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    mode = ap.add_mutually_exclusive_group(required=True)
    mode.add_argument("--check", action="store_true", help="Verify wrapper parity without writing.")
    mode.add_argument("--render", action="store_true", help="Render all wiki skill wrappers.")
    ap.add_argument("--repo-root", type=Path, default=REPO_ROOT, help=argparse.SUPPRESS)
    args = ap.parse_args(argv)
    problems = sync_wrappers(args.repo_root.resolve(), check=args.check)
    if problems:
        for p in problems:
            print(p, file=sys.stderr)
        return 1
    print("Wrappers are current." if args.check else "Rendered all wiki wrappers.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
