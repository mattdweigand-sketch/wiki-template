#!/usr/bin/env python3
"""Validate, render, and check parity of the tracked Codex wiki shortcuts."""

from __future__ import annotations

import argparse
import json
import re
import sys
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from _durable_files import atomic_replace_bytes, is_strict_int, load_strict_json
from _repo_paths import registry_relpath

REPO_ROOT = Path(__file__).resolve().parents[1]
CONTRACT_PATH = registry_relpath("wiki-wrapper-contract.json")
CODEX_SKILLS_ROOT = Path(".agents/skills")
WRAPPER_FILE_MODE = 0o644
LAUNCHER_PATH = "_tools/wiki-run"
AUTHORIZATIONS = frozenset({"none", "lint-evidence-check"})
TOP_FIELDS = frozenset({"schema_version", "description", "shortcuts"})
SHORTCUT_FIELDS = frozenset({"name", "workflow_refs", "script_hint", "codex_description", "authorization"})
NAME_RE = re.compile(r"wiki-[a-z0-9]+(?:-[a-z0-9]+)*\Z")
WORKFLOW_RE = re.compile(r"workflows/[A-Za-z0-9_./-]+\.md\Z")
SCRIPT_HINT_RE = re.compile(r"(?:_tools/wiki-run )?python3 _tools/[A-Za-z0-9_./-]+\.py(?: [^\n`]*)?\Z")
SCRIPT_REF_RE = re.compile(r"_tools/[A-Za-z0-9_./-]+\.py")
README_COMMAND_RE = re.compile(r"^\| `/((?:wiki-[a-z0-9-]+))` \|", re.MULTILINE)
AGENTS_LIST_RE = re.compile(r"<!-- wrapper-names:start -->(?P<list>.*?)<!-- wrapper-names:end -->", re.DOTALL)
BACKTICK_NAME_RE = re.compile(r"`(wiki-[a-z0-9-]+)`")


class ContractError(ValueError):
    """The governed wrapper contract or requested render is invalid."""


@dataclass(frozen=True)
class Shortcut:
    name: str
    workflow_refs: tuple[str, ...]
    script_hint: str | None
    codex_description: str
    authorization: str


@dataclass(frozen=True)
class WrapperContract:
    description: str
    shortcuts: tuple[Shortcut, ...]
    contract_relpath: str = "_meta/wiki-wrapper-contract.json"


def _field_shape(obj: dict[str, Any], expected: frozenset[str], label: str) -> list[str]:
    out: list[str] = []
    if missing := expected - set(obj):
        out.append(f"{label}: missing fields: {', '.join(sorted(missing))}")
    if unknown := set(obj) - expected:
        out.append(f"{label}: unknown fields: {', '.join(sorted(unknown))}")
    return out


def _has_surrogate(text: str) -> bool:
    return any(0xD800 <= ord(ch) <= 0xDFFF for ch in text)


def load_contract(repo_root: Path = REPO_ROOT, contract_path: Path | None = None) -> WrapperContract:
    rel_contract = CONTRACT_PATH if contract_path is None else contract_path
    try:
        data = load_strict_json(repo_root / rel_contract)
    except (OSError, UnicodeError, ValueError, RecursionError) as exc:
        raise ContractError(f"cannot parse {rel_contract}: {exc}") from exc
    if not isinstance(data, dict):
        raise ContractError("contract must be a JSON object")
    problems = _field_shape(data, TOP_FIELDS, "contract")
    if not is_strict_int(data.get("schema_version")) or data.get("schema_version") != 3:
        problems.append("contract: schema_version must be integer 3")
    description = data.get("description")
    if not isinstance(description, str) or not description.strip() or "workflows/" not in description:
        problems.append("contract: description must be nonempty and name workflows/")
    records = data.get("shortcuts")
    if not isinstance(records, dict) or not records:
        problems.append("contract: shortcuts must be a nonempty object keyed by shortcut name")
        records = {}

    shortcuts: list[Shortcut] = []
    for key in sorted(records):
        rec = records[key]
        label = f"shortcut {key!r}"
        if not isinstance(rec, dict):
            problems.append(f"{label}: record must be an object")
            continue
        p_start = len(problems)
        problems.extend(_field_shape(rec, SHORTCUT_FIELDS, label))
        name = rec.get("name")
        if name != key or not isinstance(name, str) or not NAME_RE.fullmatch(name):
            problems.append(f"{label}: name must match key and be canonical wiki-* kebab-case")
        refs = rec.get("workflow_refs")
        if not isinstance(refs, list) or not refs or not all(isinstance(v, str) for v in refs) or len(refs) != len(set(refs)):
            problems.append(f"{label}: workflow_refs must be a unique nonempty string list")
            refs = []
        for ref in refs:
            if not WORKFLOW_RE.fullmatch(ref) or ".." in Path(ref).parts:
                problems.append(f"{label}: noncanonical workflow path {ref!r}")
            elif not (repo_root / ref).is_file():
                problems.append(f"{label}: workflow target does not exist: {ref}")
        hint = rec.get("script_hint")
        if hint is not None:
            if not isinstance(hint, str) or not SCRIPT_HINT_RE.fullmatch(hint):
                problems.append(f"{label}: script_hint must be null or one canonical command")
            else:
                script_refs = SCRIPT_REF_RE.findall(hint)
                if len(script_refs) != 1 or ".." in Path(script_refs[0]).parts:
                    problems.append(f"{label}: script_hint must contain one canonical _tools/*.py reference")
                elif not (repo_root / script_refs[0]).is_file():
                    problems.append(f"{label}: script target does not exist: {script_refs[0]}")
                if hint.startswith(LAUNCHER_PATH + " ") and not (repo_root / LAUNCHER_PATH).is_file():
                    problems.append(f"{label}: launcher target does not exist: {LAUNCHER_PATH}")
        desc = rec.get("codex_description")
        if not isinstance(desc, str) or not desc.strip() or "\n" in desc or _has_surrogate(desc):
            problems.append(f"{label}: codex_description must be one nonempty valid-Unicode line")
        auth = rec.get("authorization")
        if auth not in AUTHORIZATIONS:
            problems.append(f"{label}: unknown authorization {auth!r}")
        if len(problems) == p_start:
            shortcuts.append(Shortcut(name, tuple(refs), hint, desc, auth))
    if problems:
        raise ContractError("; ".join(problems))
    return WrapperContract(description, tuple(shortcuts), rel_contract.as_posix())


def _yaml_description(value: str) -> str:
    if _has_surrogate(value):
        raise ContractError("description must contain valid Unicode scalar values")
    return '"' + "".join(c if ord(c) > 0xFFFF else json.dumps(c)[1:-1] for c in value) + '"'


def render_codex(shortcut: Shortcut, *, contract_relpath: str = CONTRACT_PATH.as_posix()) -> bytes:
    title = " ".join(p.title() for p in shortcut.name.split("-"))
    routed = ", then ".join(f"`{r}`" for r in shortcut.workflow_refs)
    pieces = [
        f"---\nname: {shortcut.name}\ndescription: {_yaml_description(shortcut.codex_description)}\n---\n\n",
        f"# {title}\n\n",
        f"Run `{shortcut.name}` through the canonical wiki workflow for this repo. ",
        f"Read `AGENTS.md`, then `wiki/domain.md`, then {routed}, and follow the routed Load / Skip list exactly.\n",
    ]
    if shortcut.script_hint:
        pieces.append(f"Command hint: `{shortcut.script_hint}`.\n")
    if shortcut.authorization == "lint-evidence-check":
        pieces.append("Invoking this wrapper authorizes only the lint workflow's verifier-agent evidence check.\n")
    pieces.append(f"This wrapper is generated from `{contract_relpath}`; canonical behavior lives in `workflows/`.\n")
    return "".join(pieces).encode("utf-8")


def expected_wrappers(contract: WrapperContract) -> dict[Path, bytes]:
    return {
        CODEX_SKILLS_ROOT / s.name / "SKILL.md": render_codex(s, contract_relpath=contract.contract_relpath)
        for s in contract.shortcuts
    }


def render_all(repo_root: Path, *, check: bool) -> list[str]:
    expected = expected_wrappers(load_contract(repo_root))
    problems: list[str] = []
    for rel, content in sorted(expected.items(), key=lambda pair: pair[0].as_posix()):
        path = repo_root / rel
        try:
            current = path.read_bytes()
        except OSError:
            current = None
        if current == content:
            continue
        if check:
            problems.append(f"stale or missing generated wrapper: {rel.as_posix()}")
        else:
            path.parent.mkdir(parents=True, exist_ok=True)
            atomic_replace_bytes(path, content, mode=WRAPPER_FILE_MODE)
    return problems


def _human_name_problems(repo_root: Path, expected_names: set[str]) -> list[str]:
    problems: list[str] = []
    try:
        readme = (repo_root / "README.md").read_text(encoding="utf-8")
        agents = (repo_root / "AGENTS.md").read_text(encoding="utf-8")
    except (OSError, UnicodeError) as exc:
        return [f"cannot read README.md or AGENTS.md: {exc}"]
    readme_counts = Counter(README_COMMAND_RE.findall(readme))
    matches = list(AGENTS_LIST_RE.finditer(agents))
    if len(matches) != 1 or any(
        agents.count(m) != 1 for m in ("<!-- wrapper-names:start -->", "<!-- wrapper-names:end -->")
    ):
        problems.append("AGENTS.md requires exactly one wrapper-names marker block")
    agents_counts = Counter(BACKTICK_NAME_RE.findall(matches[0].group("list"))) if len(matches) == 1 else Counter()
    for fname, counts in (("README.md", readme_counts), ("AGENTS.md", agents_counts)):
        if dups := sorted(v for v, c in counts.items() if c > 1):
            problems.append(f"{fname} duplicate shortcut names: {dups}")
        if set(counts) != expected_names:
            problems.append(f"{fname} shortcut names differ: expected {sorted(expected_names)}, found {sorted(counts)}")
    return problems


def wrapper_parity_problems(repo_root: Path = REPO_ROOT, contract_path: Path = CONTRACT_PATH) -> list[str]:
    try:
        contract = load_contract(repo_root, contract_path)
    except ContractError as exc:
        return [f"wrapper contract invalid: {exc}"]
    expected = expected_wrappers(contract)
    present = {
        p.relative_to(repo_root)
        for root in (repo_root / CODEX_SKILLS_ROOT, repo_root / ".codex" / "skills")
        if root.is_dir()
        for p in root.glob("wiki-*/SKILL.md")
        if p.is_file()
    }
    problems = [f"missing generated wrapper: {p.as_posix()}" for p in sorted(set(expected) - present)]
    problems.extend(f"unexpected wiki-* wrapper: {p.as_posix()}" for p in sorted(present - set(expected)))
    for rel in sorted(set(expected) & present):
        try:
            actual = (repo_root / rel).read_bytes()
        except OSError as exc:
            problems.append(f"cannot read wrapper {rel.as_posix()}: {exc}")
            continue
        if actual != expected[rel]:
            problems.append(f"stale generated wrapper: {rel.as_posix()}")
    problems.extend(_human_name_problems(repo_root, {s.name for s in contract.shortcuts}))
    return problems


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__)
    mode = p.add_mutually_exclusive_group(required=True)
    mode.add_argument("--check", action="store_true", help="Verify wrapper parity without writing.")
    mode.add_argument("--render", action="store_true", help="Render all Codex wiki shortcuts.")
    p.add_argument("--repo-root", type=Path, default=REPO_ROOT, help=argparse.SUPPRESS)
    args = p.parse_args(argv)
    repo_root = args.repo_root.resolve()
    if args.check:
        problems = wrapper_parity_problems(repo_root)
        success = "Skill wrappers are exact deterministic renders and name sets match."
    else:
        try:
            problems = render_all(repo_root, check=False)
        except ContractError as exc:
            print(f"wrapper contract invalid: {exc}", file=sys.stderr)
            return 1
        success = "Rendered all wiki wrappers."
    if problems:
        for prob in problems:
            print(prob, file=sys.stderr)
        return 1
    print(success)
    return 0


if __name__ == "__main__":
    sys.exit(main())
