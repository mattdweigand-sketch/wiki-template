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

from _durable_files import atomic_replace_bytes
from _strict_json import reject_duplicate_json_keys

REPO_ROOT = Path(__file__).resolve().parents[1]
CONTRACT_PATH = Path("_meta/wiki-wrapper-contract.json")
LEGACY_CONTRACT_PATH = Path("scripts/wiki-wrapper-contract.json")
CODEX_SKILLS_ROOT = Path(".agents/skills")
EXPECTED_NAMES = frozenset(
    {
        "wiki-ask",
        "wiki-capture",
        "wiki-eval",
        "wiki-export",
        "wiki-ingest",
        "wiki-lint",
        "wiki-promote",
        "wiki-research",
        "wiki-setup",
        "wiki-synthesize",
    }
)
# Rendered wrappers have always been written private, new or replaced.
WRAPPER_FILE_MODE = 0o600
AUTHORIZATIONS = frozenset({"none", "lint-evidence-check"})
TOP_FIELDS = frozenset({"schema_version", "description", "shortcuts"})
SHORTCUT_FIELDS = frozenset(
    {
        "name",
        "workflow_refs",
        "script_hint",
        "codex_description",
        "authorization",
    }
)
# Read retired schema-1 contracts during trusted backup restoration.
LEGACY_SHORTCUT_FIELDS = SHORTCUT_FIELDS | {"claude_description", "claude_arguments"}
NAME_RE = re.compile(r"wiki-[a-z0-9]+(?:-[a-z0-9]+)*\Z")
WORKFLOW_RE = re.compile(r"workflows/[A-Za-z0-9_./-]+\.md\Z")
# Current hints run through the launcher; older backups carry the bare or scripts/ form.
LAUNCHER_PATH = "_tools/wiki-run"
LEGACY_LAUNCHER_PATH = "scripts/wiki-run"
SCRIPT_HINT_RE = re.compile(
    r"(?:(?:_tools|scripts)/wiki-run )?python3 (?:_tools|scripts)/[A-Za-z0-9_./-]+\.py(?: [^\n`]*)?\Z"
)
SCRIPT_REF_RE = re.compile(r"(?:_tools|scripts)/[A-Za-z0-9_./-]+\.py")
# Human-facing shortcut name lists checked by --check.
README_COMMAND_RE = re.compile(r"^\| `/((?:wiki-[a-z0-9-]+))` \|", re.MULTILINE)
AGENTS_LIST_RE = re.compile(
    r"<!-- wrapper-names:start -->(?P<list>.*?)<!-- wrapper-names:end -->", re.DOTALL
)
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


def _field_shape(obj: dict[str, Any], expected: frozenset[str], label: str) -> list[str]:
    problems: list[str] = []
    missing = expected - set(obj)
    unknown = set(obj) - expected
    if missing:
        problems.append(f"{label}: missing fields: {', '.join(sorted(missing))}")
    if unknown:
        problems.append(f"{label}: unknown fields: {', '.join(sorted(unknown))}")
    return problems


def load_contract(repo_root: Path = REPO_ROOT, contract_path: Path = CONTRACT_PATH) -> WrapperContract:
    path = repo_root / contract_path
    try:
        raw = path.read_text(encoding="utf-8")
        data = json.loads(raw, object_pairs_hook=reject_duplicate_json_keys)
    except (OSError, UnicodeError, ValueError, RecursionError) as exc:
        raise ContractError(f"cannot parse {contract_path}: {exc}") from exc
    if not isinstance(data, dict):
        raise ContractError("contract must be a JSON object")
    problems = _field_shape(data, TOP_FIELDS, "contract")
    schema_version = data.get("schema_version")
    if not isinstance(schema_version, int) or isinstance(schema_version, bool) or schema_version not in {1, 2}:
        problems.append("contract: schema_version must be integer 1 or 2")
    description = data.get("description")
    if not isinstance(description, str) or not description.strip() or "workflows/" not in description:
        problems.append("contract: description must be nonempty and name workflows/")
    records = data.get("shortcuts")
    if not isinstance(records, dict):
        problems.append("contract: shortcuts must be an object keyed by shortcut name")
        records = {}
    if set(records) != EXPECTED_NAMES:
        missing = EXPECTED_NAMES - set(records)
        extra = set(records) - EXPECTED_NAMES
        if missing:
            problems.append(f"contract: missing shortcut keys: {', '.join(sorted(missing))}")
        if extra:
            problems.append(f"contract: unknown shortcut keys: {', '.join(sorted(extra))}")

    shortcuts: list[Shortcut] = []
    for key in sorted(records):
        record = records[key]
        label = f"shortcut {key!r}"
        if not isinstance(record, dict):
            problems.append(f"{label}: record must be an object")
            continue
        fields = LEGACY_SHORTCUT_FIELDS if schema_version == 1 else SHORTCUT_FIELDS
        problems.extend(_field_shape(record, fields, label))
        name = record.get("name")
        if name != key:
            problems.append(f"{label}: name {name!r} must match its key")
        if not isinstance(name, str) or not NAME_RE.fullmatch(name):
            problems.append(f"{label}: name must be canonical wiki-* kebab-case")
        refs = record.get("workflow_refs")
        if not isinstance(refs, list) or not refs or not all(isinstance(v, str) for v in refs):
            problems.append(f"{label}: workflow_refs must be a nonempty string list")
            refs = []
        elif len(refs) != len(set(refs)):
            problems.append(f"{label}: workflow_refs must not contain duplicates")
        for ref in refs:
            if not WORKFLOW_RE.fullmatch(ref) or ref.startswith("/") or ".." in Path(ref).parts:
                problems.append(f"{label}: noncanonical workflow path {ref!r}")
            elif not (repo_root / ref).is_file():
                problems.append(f"{label}: workflow target does not exist: {ref}")
        hint = record.get("script_hint")
        if hint is not None and (not isinstance(hint, str) or not SCRIPT_HINT_RE.fullmatch(hint)):
            problems.append(f"{label}: script_hint must be null or one canonical [_tools/wiki-run ]python3 _tools/*.py command")
        elif isinstance(hint, str):
            refs_in_hint = SCRIPT_REF_RE.findall(hint)
            if len(refs_in_hint) != 1:
                problems.append(f"{label}: script_hint must contain exactly one _tools/*.py reference")
            elif not (repo_root / refs_in_hint[0]).is_file():
                problems.append(f"{label}: script target does not exist: {refs_in_hint[0]}")
            for launcher in (LAUNCHER_PATH, LEGACY_LAUNCHER_PATH):
                if hint.startswith(launcher + " ") and not (repo_root / launcher).is_file():
                    problems.append(f"{label}: launcher target does not exist: {launcher}")
        codex_description = record.get("codex_description")
        if not isinstance(codex_description, str) or not codex_description.strip() or "\n" in codex_description:
            problems.append(f"{label}: codex_description must be one nonempty line")
        descriptions = [("codex_description", codex_description)]
        if schema_version == 1:
            legacy_description = record.get("claude_description")
            if not isinstance(legacy_description, str) or not legacy_description.strip() or "\n" in legacy_description:
                problems.append(f"{label}: claude_description must be one nonempty line")
            if not isinstance(record.get("claude_arguments"), bool):
                problems.append(f"{label}: claude_arguments must be boolean")
            descriptions.append(("claude_description", legacy_description))
        for field, value in descriptions:
            if isinstance(value, str) and any(0xD800 <= ord(character) <= 0xDFFF for character in value):
                problems.append(f"{label}: {field} must contain valid Unicode scalar values")
        authorization = record.get("authorization")
        if authorization not in AUTHORIZATIONS:
            problems.append(f"{label}: unknown authorization {authorization!r}")
        if not problems or not any(p.startswith(label) for p in problems):
            shortcuts.append(
                Shortcut(
                    name=name,
                    workflow_refs=tuple(refs),
                    script_hint=hint,
                    codex_description=codex_description,
                    authorization=authorization,
                )
            )
    if problems:
        raise ContractError("; ".join(problems))
    return WrapperContract(description=description, shortcuts=tuple(shortcuts))


def _title(name: str) -> str:
    return " ".join(part.title() for part in name.split("-"))


def _route_sentence(refs: tuple[str, ...], *, legacy: bool = False) -> str:
    rendered = ", then ".join(f"`{ref}`" for ref in refs)
    if legacy:
        return f"Read `AGENTS.md`, then `CONTEXT.md`, then {rendered}, and follow the routed Load / Skip list exactly."
    return f"Read `AGENTS.md`, then `wiki/domain.md`, then {rendered}, and follow the routed Load / Skip list exactly."


def _authorization_line(value: str) -> str:
    if value == "lint-evidence-check":
        return "Invoking this wrapper authorizes only the lint workflow's verifier-agent evidence check.\n"
    return ""


def _yaml_description(value: str) -> str:
    """Quote YAML scalars without JSON's forbidden UTF-16 surrogate escapes."""
    if any(0xD800 <= ord(character) <= 0xDFFF for character in value):
        raise ContractError("description must contain valid Unicode scalar values")
    return '"' + "".join(
        character if ord(character) > 0xFFFF else json.dumps(character)[1:-1]
        for character in value
    ) + '"'


def render_codex(shortcut: Shortcut, *, contract_rel: str = "_meta/wiki-wrapper-contract.json", legacy: bool = False) -> bytes:
    pieces = [
        "---\n",
        f"name: {shortcut.name}\n",
        f"description: {_yaml_description(shortcut.codex_description)}\n",
        "---\n\n",
        f"# {_title(shortcut.name)}\n\n",
        f"Run `{shortcut.name}` through the canonical wiki workflow for this repo. ",
        _route_sentence(shortcut.workflow_refs, legacy=legacy),
        "\n",
    ]
    if shortcut.script_hint:
        pieces.append(f"Command hint: `{shortcut.script_hint}`.\n")
    pieces.append(_authorization_line(shortcut.authorization))
    pieces.append(f"This wrapper is generated from `{contract_rel}`; canonical behavior lives in `workflows/`.\n")
    return "".join(pieces).encode("utf-8")


def expected_wrappers(
    contract: WrapperContract,
    *,
    contract_rel: str = "_meta/wiki-wrapper-contract.json",
    legacy: bool = False,
) -> dict[Path, bytes]:
    rendered: dict[Path, bytes] = {}
    for shortcut in contract.shortcuts:
        rendered[CODEX_SKILLS_ROOT / shortcut.name / "SKILL.md"] = render_codex(
            shortcut, contract_rel=contract_rel, legacy=legacy
        )
    return rendered


def atomic_write(path: Path, content: bytes) -> None:
    """Install one rendered wrapper through the shared durable writer."""
    path.parent.mkdir(parents=True, exist_ok=True)
    atomic_replace_bytes(path, content, mode=WRAPPER_FILE_MODE)


def render_all(repo_root: Path, *, check: bool) -> list[str]:
    contract_path = CONTRACT_PATH
    legacy = False
    if check and not (repo_root / contract_path).is_file() and (repo_root / LEGACY_CONTRACT_PATH).is_file():
        contract_path = LEGACY_CONTRACT_PATH
        legacy = True
    contract = load_contract(repo_root, contract_path)
    expected = expected_wrappers(contract, contract_rel=contract_path.as_posix(), legacy=legacy)
    problems: list[str] = []
    for relative, content in sorted(expected.items(), key=lambda pair: pair[0].as_posix()):
        path = repo_root / relative
        try:
            current = path.read_bytes()
        except OSError:
            current = None
        if current == content:
            continue
        if check:
            problems.append(f"stale or missing generated wrapper: {relative.as_posix()}")
        else:
            atomic_write(path, content)
    return problems


def _present_wrappers(repo_root: Path) -> set[Path]:
    roots = (repo_root / CODEX_SKILLS_ROOT, repo_root / ".codex" / "skills")
    return {
        path.relative_to(repo_root)
        for root in roots
        for path in root.glob("wiki-*/SKILL.md")
        if root.is_dir() and path.is_file()
    }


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
        agents.count(marker) != 1
        for marker in ("<!-- wrapper-names:start -->", "<!-- wrapper-names:end -->")
    ):
        problems.append("AGENTS.md requires exactly one wrapper-names marker block")
    agents_counts = (
        Counter(BACKTICK_NAME_RE.findall(matches[0].group("list")))
        if len(matches) == 1 else Counter()
    )
    for name, counts in (("README.md", readme_counts), ("AGENTS.md", agents_counts)):
        duplicates = sorted(value for value, count in counts.items() if count > 1)
        if duplicates:
            problems.append(f"{name} duplicate shortcut names: {duplicates}")
    readme_names = set(readme_counts)
    agents_names = set(agents_counts)
    if readme_names != expected_names:
        problems.append(
            f"README.md shortcut names differ: expected {sorted(expected_names)}, found {sorted(readme_names)}"
        )
    if agents_names != expected_names:
        problems.append(
            f"AGENTS.md shortcut names differ: expected {sorted(expected_names)}, found {sorted(agents_names)}"
        )
    return problems


def wrapper_parity_problems(
    repo_root: Path = REPO_ROOT,
    contract_path: Path = CONTRACT_PATH,
) -> list[str]:
    problems: list[str] = []
    try:
        contract = load_contract(repo_root, contract_path)
    except ContractError as exc:
        return [f"wrapper contract invalid: {exc}"]
    expected = expected_wrappers(contract)
    expected_paths = set(expected)
    present = _present_wrappers(repo_root)
    for missing in sorted(expected_paths - present):
        problems.append(f"missing generated wrapper: {missing.as_posix()}")
    for extra in sorted(present - expected_paths):
        problems.append(f"unexpected wiki-* wrapper: {extra.as_posix()}")
    for relative in sorted(expected_paths & present):
        try:
            actual = (repo_root / relative).read_bytes()
        except OSError as exc:
            problems.append(f"cannot read wrapper {relative.as_posix()}: {exc}")
            continue
        if actual != expected[relative]:
            problems.append(f"stale generated wrapper: {relative.as_posix()}")
    problems.extend(
        _human_name_problems(repo_root, {shortcut.name for shortcut in contract.shortcuts})
    )
    return problems


def parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description=__doc__)
    mode = p.add_mutually_exclusive_group(required=True)
    mode.add_argument(
        "--check",
        action="store_true",
        help="Verify wrapper parity without writing: exact renders, no missing, extra, "
        "or legacy wrappers, and matching README/AGENTS shortcut name sets.",
    )
    mode.add_argument("--render", action="store_true", help="Render all Codex wiki shortcuts.")
    p.add_argument(
        "--restored-tree",
        action="store_true",
        help="With --check, verify only exact renders, for trees restored from older backups.",
    )
    p.add_argument("--repo-root", type=Path, default=REPO_ROOT, help=argparse.SUPPRESS)
    return p


def main() -> int:
    ap = parser()
    args = ap.parse_args()
    if args.restored_tree and not args.check:
        ap.error("--restored-tree requires --check")
    repo_root = args.repo_root.resolve()
    if args.check and not args.restored_tree:
        problems = wrapper_parity_problems(repo_root)
        success = "Codex wrappers are exact deterministic renders and name sets match."
    else:
        try:
            problems = render_all(repo_root, check=args.check)
        except ContractError as exc:
            print(f"wrapper contract invalid: {exc}", file=sys.stderr)
            return 1
        success = "Wrapper renders are current." if args.check else "Rendered all wiki wrappers."
    if problems:
        for problem in problems:
            print(problem, file=sys.stderr)
        return 1
    print(success)
    return 0


if __name__ == "__main__":
    sys.exit(main())
