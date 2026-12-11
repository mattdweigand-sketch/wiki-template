#!/usr/bin/env python3
"""Behavioral regression suite for operational-document reachability."""

from __future__ import annotations

import sys as _sys
from pathlib import Path as _Path
if str(_Path(__file__).resolve().parents[1]) not in _sys.path:
    _sys.path.insert(0, str(_Path(__file__).resolve().parents[1]))

import json
import sys
import tempfile
from pathlib import Path

from check_document_reachability import document_reachability_problems
from eval_lib import Results


AUDIT_REPORT_FIELDS = (
    "Snapshot identity:",
    "Scope:",
    "Findings:",
    "Verification:",
    "Limitations:",
    "Files changed:",
)

def audit_workflow_contract_problems(text: str) -> list[str]:
    problems = [
        f"missing audit report field {field}"
        for field in AUDIT_REPORT_FIELDS
        if field not in text
    ]
    return problems


def write_fixture(root: Path, *, linked: bool) -> None:
    (root / "workflows" / "maintenance").mkdir(parents=True)
    (root / "CONTEXT.md").write_text(
        "# Root\n\n[Maintenance](workflows/maintenance/CONTEXT.md)\n"
        if linked else "# Root\n",
        encoding="utf-8",
    )
    (root / "workflows" / "maintenance" / "CONTEXT.md").write_text(
        "# Maintenance\n\n[Audit](audit.md)\n",
        encoding="utf-8",
    )
    (root / "workflows" / "maintenance" / "audit.md").write_text(
        "# Audit\n",
        encoding="utf-8",
    )
    (root / "_meta").mkdir()
    (root / "_meta" / "document-reachability.json").write_text(
        json.dumps(
            {
                "schema_version": 1,
                "description": "Fixture operational document graph.",
                "roots": ["CONTEXT.md"],
                "operational_directories": ["workflows"],
                "excluded_directories": ["_tools/evals/fixtures"],
                "standalone_documents": [],
            }
        ),
        encoding="utf-8",
    )


def main() -> int:
    results = Results()
    with tempfile.TemporaryDirectory(prefix="wiki-doc-reachability-clean-") as td:
        root = Path(td)
        write_fixture(root, linked=True)
        results.record(
            "reachable-operational-tree-passes",
            document_reachability_problems(root) == [],
            repr(document_reachability_problems(root)),
        )

    with tempfile.TemporaryDirectory(prefix="wiki-doc-reachability-orphan-") as td:
        root = Path(td)
        write_fixture(root, linked=True)
        orphan = root / "workflows" / "maintenance" / "legacy.md"
        orphan.write_text("# Legacy\n", encoding="utf-8")
        problems = document_reachability_problems(root)
        results.record(
            "seeded-operational-orphan-fails",
            problems == ["unreachable operational document: workflows/maintenance/legacy.md"],
            repr(problems),
        )

    with tempfile.TemporaryDirectory(prefix="wiki-doc-reachability-route-") as td:
        root = Path(td)
        write_fixture(root, linked=False)
        problems = document_reachability_problems(root)
        results.record(
            "removed-router-link-fails",
            problems == [
                "unreachable operational document: workflows/maintenance/CONTEXT.md",
                "unreachable operational document: workflows/maintenance/audit.md",
            ],
            repr(problems),
        )

    with tempfile.TemporaryDirectory(prefix="wiki-doc-reachability-manifest-") as td:
        root = Path(td)
        write_fixture(root, linked=True)
        manifest_path = root / "_meta" / "document-reachability.json"
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        manifest["roots"] = ["CONTEXT.md", "CONTEXT.md"]
        manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
        problems = document_reachability_problems(root)
        results.record(
            "duplicate-manifest-root-fails",
            problems == ["roots must not contain duplicates"],
            repr(problems),
        )

    for name, hidden in (
        ("frontmatter", '---\nexample: "[Audit](workflows/maintenance/audit.md)"\n---\n'),
        ("comment", '<!-- [Audit](workflows/maintenance/audit.md) -->\n'),
        ("inline-code", '`[Audit](workflows/maintenance/audit.md)`\n'),
        ("backtick-fence", '```md\n[Audit](workflows/maintenance/audit.md)\n```\n'),
        ("tilde-fence", '~~~md\n[Audit](workflows/maintenance/audit.md)\n~~~\n'),
    ):
        with tempfile.TemporaryDirectory(prefix="wiki-hidden-route-") as td:
            root = Path(td)
            write_fixture(root, linked=False)
            (root / "CONTEXT.md").write_text(hidden, encoding="utf-8")
            problems = document_reachability_problems(root)
            results.record(f"hidden-{name}-does-not-route", len(problems) == 2, repr(problems))
            (root / "CONTEXT.md").write_text(hidden + "[Real](workflows/maintenance/CONTEXT.md#ignored-anchor)\n", encoding="utf-8")
            results.record(f"real-route-after-{name}-works", not document_reachability_problems(root))

    for text, expected in (
        ("`[Missing](missing.md)`\n[Real](workflows/maintenance/CONTEXT.md)\n", None),
        ("[Missing](missing.md)\n[Real](workflows/maintenance/CONTEXT.md)\n", "missing local Markdown target"),
        ("[`Maintenance`](workflows/maintenance/CONTEXT.md)\n", None),
        ("---\ntitle: broken\n[Real](workflows/maintenance/CONTEXT.md)\n", "cannot read routed document"),
        ("[Escape](../outside.md)\n", "escapes repository"),
    ):
        with tempfile.TemporaryDirectory(prefix="wiki-live-link-") as td:
            root = Path(td)
            write_fixture(root, linked=False)
            (root / "CONTEXT.md").write_text(text, encoding="utf-8")
            problems = document_reachability_problems(root)
            results.record(f"link-context-{text!r}", not problems if expected is None else any(expected in item for item in problems), repr(problems))

    repo_root = Path(__file__).resolve().parents[2]
    results.record(
        "live-operational-document-graph-passes",
        document_reachability_problems(repo_root) == [],
        repr(document_reachability_problems(repo_root)),
    )
    audit_text = (repo_root / "workflows/maintenance/audit-docs.md").read_text(
        encoding="utf-8"
    )
    results.record(
        "live-audit-report-contract-passes",
        audit_workflow_contract_problems(audit_text) == [],
        repr(audit_workflow_contract_problems(audit_text)),
    )
    weakened = audit_text.replace("Limitations:", "Constraints:", 1)
    results.record(
        "removed-audit-report-field-fails",
        audit_workflow_contract_problems(weakened)
        == ["missing audit report field Limitations:"],
        repr(audit_workflow_contract_problems(weakened)),
    )
    return results.finish()


if __name__ == "__main__":
    sys.exit(main())
