#!/usr/bin/env python3
"""Regression checks for the governed wiki schema vocabulary record."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from eval_lib import EvalTestCase, active_results

import wiki_lint_contract
from wiki_schema_vocabularies import (
    SCHEMA_VOCABULARIES_PATH,
    SchemaVocabularyError,
    load_wiki_schema_vocabularies,
)

results = active_results


def payload() -> dict[str, object]:
    return json.loads(SCHEMA_VOCABULARIES_PATH.read_text(encoding="utf-8"))


def reject_case(name: str, value: dict[str, object] | str, expected: str) -> None:
    with tempfile.TemporaryDirectory(prefix="wiki-schema-vocab-") as directory:
        path = Path(directory) / "schema-vocabularies.json"
        path.write_text(value if isinstance(value, str) else json.dumps(value), encoding="utf-8")
        try:
            load_wiki_schema_vocabularies(path)
        except SchemaVocabularyError as exc:
            results.record(name, expected in str(exc), str(exc))
        else:
            results.record(name, False, "malformed registry was accepted")


class SchemaVocabulariesTests(EvalTestCase):
    def test_suite(self) -> None:
        live = load_wiki_schema_vocabularies()
        results.record(
            "live-schema-vocabularies-load",
            "book" in live.source_types
            and "receipt" in live.source_types
            and "help-doc" in live.source_types,
            repr(live),
        )
        results.record(
            "lint-consumers-use-shared-registry",
            wiki_lint_contract.VALID_CONFIDENCE == set(live.confidence)
            and wiki_lint_contract.VALID_SOURCE_TYPE == set(live.source_types)
            and wiki_lint_contract.VALID_AUTHORITY_KIND == set(live.authority_kinds)
            and wiki_lint_contract.VALID_AUTHORITY_FRESHNESS == set(live.authority_freshness)
            and wiki_lint_contract.RELATED_LABELS == set(live.related_label_names),
            "one or more lint constants drifted from the shared registry",
        )

        for field in ("confidence", "source_types", "authority_kinds", "authority_freshness"):
            duplicate = payload()
            values = list(duplicate[field])
            duplicate[field] = values + [values[0]]
            reject_case(f"duplicate-{field}-value-fails", duplicate, "must not contain duplicates")

        unknown = payload()
        unknown["extra"] = []
        reject_case("unknown-top-level-field-fails", unknown, "fields differ")
        reject_case(
            "duplicate-json-key-fails",
            '{"schema_version":1,"schema_version":1}',
            "duplicate schema vocabulary key",
        )

        bad_label = payload()
        bad_label["related_labels"] = [{"label": "Supports"}]
        reject_case("bad-related-label-fields-fail", bad_label, "fields are invalid")

        duplicate_label = payload()
        labels = list(duplicate_label["related_labels"])
        duplicate_label["related_labels"] = labels + [labels[0]]
        reject_case("duplicate-related-label-fails", duplicate_label, "must be unique")


if __name__ == "__main__":
    unittest.main(verbosity=2)
