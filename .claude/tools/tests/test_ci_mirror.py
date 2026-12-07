"""Stdlib ``unittest`` tests for ``ci_mirror.py`` and the committed manifest.

The parser's refusals, the stage order ``verify_head.py --full`` reads, and
that ``lint`` leads the committed manifest. Its agreement with the workflows,
the ruleset mirror and the Makefile is ``ci_mirror_check.py``'s, tested in
``test_ci_mirror_check.py``. Run via ``make tools-tests``.
"""

from __future__ import annotations

import json
import unittest
from pathlib import Path

import ci_mirror

ROOT = Path(__file__).resolve().parents[3]


def row(context, local=(), ci=(), workflow="w.yml", reach=None):
    return {
        "context": context,
        "workflow": workflow,
        "ci": list(ci),
        "local": list(local),
        "reach": {t: ["always"] for t in local} if reach is None else reach,
    }


def doc(*rows, hooks=None):
    return json.dumps(
        {"contexts": list(rows), **({} if hooks is None else {"hooks": hooks})}
    )


class ParseTest(unittest.TestCase):
    def test_rows_in_file_order(self):
        rows = ci_mirror.parse(doc(row("A", ["lint"]), row("B", ["test"], ["program"])))
        self.assertEqual([r.context for r in rows], ["A", "B"])
        self.assertEqual(rows[1].ci, ("program",))

    def test_refusals(self):
        for text in (
            "not json",
            "[]",
            json.dumps({"contexts": []}),
            json.dumps({"contexts": ["x"]}),
            doc({"context": "A", "workflow": "w", "ci": []}),
            doc({**row("A"), "local": "lint"}),
            doc(row("A", local=[""])),
            doc(row("A"), row("A")),
        ):
            with self.subTest(text=text), self.assertRaises(ci_mirror.ManifestError):
                ci_mirror.parse(text)

    def test_a_row_with_no_class_or_an_unknown_class_is_refused(self):
        no_reach = row("A", ["lint"])
        del no_reach["reach"]
        for bad, says in (
            (no_reach, "`reach` must be a dict"),
            (row("A", ["lint"], reach={}), "missing: lint"),
            (row("A", ["lint"], reach={"lint": []}), "at least one class"),
            (row("A", ["lint"], reach={"lint": ["web"]}), "unknown class(es) web"),
            (row("A", [], reach={"lint": ["rust"]}), "extra: lint"),
        ):
            with self.subTest(says=says):
                with self.assertRaises(ci_mirror.ManifestError) as caught:
                    ci_mirror.parse(doc(bad))
                self.assertIn(says, str(caught.exception))

    def test_a_target_takes_the_union_of_its_rows_classes(self):
        rows = ci_mirror.parse(
            doc(
                row("Lint", ["lint"], reach={"lint": ["always"]}),
                row("Lint (clippy)", ["lint"], reach={"lint": ["rust"]}),
                row("SDK", ["sdk-test"], reach={"sdk-test": ["rust", "frontend"]}),
            )
        )
        self.assertEqual(ci_mirror.target_classes(rows, "lint"), {"always", "rust"})
        self.assertEqual(
            ci_mirror.target_classes(rows, "sdk-test"), {"rust", "frontend"}
        )
        self.assertEqual(ci_mirror.target_classes(rows, "absent"), frozenset())

    def test_hooks_name_one_gated_class_each(self):
        self.assertEqual(
            ci_mirror.parse_hooks(doc(row("A"), hooks={"clippy": "rust"})),
            {"clippy": "rust"},
        )
        self.assertEqual(ci_mirror.parse_hooks(doc(row("A"))), {})
        for hooks in ({"clippy": "always"}, {"clippy": "web"}, ["clippy"]):
            with self.subTest(hooks=hooks), self.assertRaises(ci_mirror.ManifestError):
                ci_mirror.parse(doc(row("A"), hooks=hooks))

    def test_a_missing_file_is_a_manifest_error(self):
        with self.assertRaises(ci_mirror.ManifestError):
            ci_mirror.load(ROOT / "cfg" / "no-such-manifest.json")

    def test_local_targets_are_distinct_in_first_mention_order(self):
        rows = ci_mirror.parse(
            doc(
                row("Lint", ["lint", "tools-tests"]),
                row("Lint (clippy)", ["lint"]),
                row("Tests", ["test"]),
                row("Semantic PR"),
            )
        )
        self.assertEqual(ci_mirror.local_targets(rows), ["lint", "tools-tests", "test"])
        self.assertEqual(
            ci_mirror.contexts_for(rows, "lint"), {"Lint", "Lint (clippy)"}
        )
        self.assertEqual(ci_mirror.contexts_for(rows, "absent"), frozenset())


class CommittedManifestTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.rows = ci_mirror.load()

    def test_lint_runs_first(self):
        self.assertEqual(ci_mirror.local_targets(self.rows)[0], "lint")

    def test_lint_always_runs_and_its_gated_hooks_are_lint_hooks(self):
        self.assertIn("always", ci_mirror.target_classes(self.rows, "lint"))
        config = (ROOT / "cfg" / "pre-commit-lint.yml").read_text()
        for hook in ci_mirror.load_hooks():
            with self.subTest(hook=hook):
                self.assertIn(f"id: '{hook}'", config)

    # One row per required context, every target a Makefile target and every
    # workflow a queue workflow are `ci_mirror_check.py`'s, pinned by its tests.


if __name__ == "__main__":
    unittest.main()
