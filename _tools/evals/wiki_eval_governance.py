#!/usr/bin/env python3
"""Consolidated eval suite for wrapper parity, schema doc parity, document reachability, and registries."""

from __future__ import annotations

import json
import stat
import tempfile
import unittest
from pathlib import Path

from eval_lib import REPO_ROOT, run_unittest
import check_document_reachability as cdr
import check_schema_doc_parity as csdp
import render_wiki_wrappers as rww
import wiki_registries as wr


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


class GovernanceAndRegistryTests(unittest.TestCase):
    def test_live_repo_governance_checks_pass(self) -> None:
        self.assertEqual(rww.wrapper_parity_problems(REPO_ROOT), [])
        self.assertEqual(csdp.schema_doc_parity_problems(REPO_ROOT), [])
        self.assertEqual(cdr.document_reachability_problems(REPO_ROOT), [])
        cat = wr.load_entity_catalog()
        voc = wr.load_wiki_schema_vocabularies()
        self.assertIn("sources", cat.folder_types)
        self.assertTrue(voc.related_labels)

    def test_configured_layout_on_demand_folders_and_domain_status(self) -> None:
        cat = wr.load_entity_catalog()
        with tempfile.TemporaryDirectory(prefix="wiki-layout-") as tmp:
            root = Path(tmp).resolve()
            _write(root / "wiki/domain.md", "---\nstatus: configured\n---\n# Domain\n")
            (root / "wiki/_state").mkdir(parents=True)
            (root / "wiki/_archive").mkdir(parents=True)
            # Absent governed entity folders are valid (created on demand).
            self.assertEqual(wr.validate_configured_layout(root, cat).errors, ())
            # Ungoverned entity folder is rejected.
            (root / "wiki/rogue").mkdir()
            self.assertTrue(any("rogue" in e for e in wr.validate_configured_layout(root, cat).errors))
            (root / "wiki/rogue").rmdir()
            # Unconfigured domain.md is rejected.
            _write(root / "wiki/domain.md", "---\nstatus: template\n---\n# Domain\n")
            self.assertTrue(any("configured" in e for e in wr.validate_configured_layout(root, cat).errors))

    def test_wrapper_contract_render_mode_0644_and_traversal_rejected(self) -> None:
        with tempfile.TemporaryDirectory(prefix="wiki-wrap-") as tmp:
            root = Path(tmp).resolve()
            _write(root / "workflows/ask.md", "# Ask\n")
            _write(root / "_tools/ok.py", "#!/usr/bin/env python3\n")
            _write(root / "README.md", "| `/wiki-ask` | Ask |\n")
            _write(root / "AGENTS.md", "<!-- wrapper-names:start -->\n`wiki-ask`\n<!-- wrapper-names:end -->\n")
            contract = {
                "schema_version": 3,
                "description": "Wrappers for workflows/.",
                "shortcuts": {"wiki-ask": {
                    "name": "wiki-ask", "workflow_refs": ["workflows/ask.md"],
                    "script_hint": "python3 _tools/ok.py", "codex_description": "Ask: 'quoted'",
                    "authorization": "none",
                }},
            }
            _write(root / "_meta/wiki-wrapper-contract.json", json.dumps(contract))
            rww.render_all(root, check=False)
            self.assertEqual(rww.wrapper_parity_problems(root), [])
            # Regression: tracked wrapper files use 0o644, not 0o600.
            skill = root / ".agents/skills/wiki-ask/SKILL.md"
            self.assertEqual(stat.S_IMODE(skill.stat().st_mode), 0o644)

            # Stale wrapper detected.
            skill.write_text("tampered\n", encoding="utf-8")
            self.assertTrue(rww.wrapper_parity_problems(root))

            # Regression: `..` traversal in script_hint rejected.
            contract["shortcuts"]["wiki-ask"]["script_hint"] = "python3 _tools/../_tools/ok.py"
            _write(root / "_meta/wiki-wrapper-contract.json", json.dumps(contract))
            with self.assertRaises(rww.ContractError):
                rww.load_contract(root)

    def test_schema_doc_parity_drift_and_fenced_marker_immunity(self) -> None:
        with tempfile.TemporaryDirectory(prefix="wiki-parity-") as tmp:
            root = Path(tmp).resolve()
            (root / "_meta").mkdir(parents=True)
            for rel in ("_meta/entity-catalog.json", "AGENTS.md", "_meta/schema.md"):
                (root / rel).write_bytes((REPO_ROOT / rel).read_bytes())
            # Regression: unknown/malformed parity marker inside a fenced code block is ignored!
            with (root / "_meta/schema.md").open("a", encoding="utf-8") as f:
                f.write("\n```markdown\n<!-- parity:unknown key=ignored-in-fence -->\n```\n")
            self.assertEqual(csdp.schema_doc_parity_problems(root), [])

            # Drift in AGENTS.md is caught.
            agents = (root / "AGENTS.md").read_text(encoding="utf-8")
            (root / "AGENTS.md").write_text(agents.replace("decisions", "bogus"), encoding="utf-8")
            self.assertTrue(csdp.schema_doc_parity_problems(root))

    def test_document_reachability_orphans_broken_links_and_paren_targets(self) -> None:
        with tempfile.TemporaryDirectory(prefix="wiki-reach-") as tmp:
            root = Path(tmp).resolve()
            _write(root / "AGENTS.md", "See [doc](workflows/guide(1).md) and [r](README.md).\n")
            _write(root / "README.md", "See [a](AGENTS.md).\n")
            _write(root / "workflows/guide(1).md", "# Guide\n")
            _write(root / "_meta/document-reachability.json", json.dumps({
                "schema_version": 1, "description": "r",
                "roots": ["AGENTS.md", "README.md"], "operational_directories": ["workflows"],
                "excluded_directories": [], "standalone_documents": [],
            }))
            # Regression: balanced parentheses in Markdown link target resolve cleanly!
            self.assertEqual(cdr.document_reachability_problems(root), [])

            # Unreachable operational doc is reported.
            _write(root / "workflows/orphan.md", "# Orphan\n")
            self.assertTrue(any("orphan.md" in p for p in cdr.document_reachability_problems(root)))

            # Escaping repo link is reported.
            _write(root / "README.md", "See [esc](../outside.md).\n")
            self.assertTrue(any("escapes" in p for p in cdr.document_reachability_problems(root)))


if __name__ == "__main__":
    raise SystemExit(run_unittest())
