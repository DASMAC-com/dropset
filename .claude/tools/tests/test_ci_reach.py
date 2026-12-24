"""Stdlib ``unittest`` tests for ``ci_reach.py``: path claims, branch reach,
and that every tracked file resolves. Run via ``make tools-tests``."""

from __future__ import annotations

import subprocess
import unittest
from pathlib import Path
from unittest import mock

import ci_mirror
import ci_reach

ROOT = Path(__file__).resolve().parents[3]


class ClaimsTest(unittest.TestCase):
    def test_each_class_claims_its_paths(self):
        for path, want in (
            # CI's remote tools class claims every doc and markdown file.
            ("docs/ci/README.md", {"tools", "always"}),
            ("README.md", {"tools", "always"}),
            ("cfg/dictionary.txt", {"tools", "always"}),
            # No remote class claims a template, so CI's unclaimed filter
            # runs the tools tests for it.
            ("infra/aws/node.yml", {"tools", "always"}),
            # The remote tools class claims the database render script.
            ("infra/aws/sql/render.py", {"tools", "always"}),
            (".claude/settings.json", {"tools", "always"}),
            (".claude/tools/startup.py", {"tools", "always"}),
            (".claude/skills/init-pr/SKILL.md", {"tools", "always"}),
            (".claude/shell/init.zsh", {"tools", "always"}),
            ("frontend/src/app.tsx", {"frontend", "always"}),
            ("sdk/ts/src/index.ts", {"frontend", "always"}),
            ("decks/pages/a.tsx", {"frontend", "always"}),
            ("sdk/rs/src/lib.rs", {"rust", "program", "always"}),
            ("db-schema/migrations/0001_x.sql", {"rust", "program", "always"}),
            ("Makefile", set(ci_reach.ALL)),
            ("docs/conventions/shell-commands.md", {"tools", "always"}),
            ("CLAUDE.md", {"tools", "always"}),
            # Read by a lint hook or a tool alone, which CI's tools class
            # claims too.
            ("cfg/pointer-budget-baseline.json", {"tools", "always"}),
            ("cfg/yamllint.yml", {"tools", "always"}),
            ("frontend/package.json", {"frontend", "tools", "always"}),
            # Off the test workflow's code filter, so the program suite skips.
            (".gitignore", {"tools", "always"}),
            (".claude/make/agent.mk", {"tools", "always"}),
            ("node/node.mk", ci_reach.ALL),
            (".github/actions/reach/action.yml", {"program", "tools", "always"}),
            # No remote class claims it, so CI runs the tools tests too.
            (".dockerignore", {"program", "tools", "always"}),
            ("Anchor.toml", {"program", "rust", "tools", "always"}),
        ):
            with self.subTest(path=path):
                self.assertEqual(ci_reach.claims(path), want)

    def test_an_unclaimed_path_claims_nothing(self):
        for path in ("cfg/pre-commit-lint.yml", ".github/workflows/lint.yml"):
            with self.subTest(path=path):
                self.assertEqual(ci_reach.claims(path), frozenset())

    def test_the_gates_own_inputs_claim_every_class(self):
        for path in ci_reach.EVERY_CLASS_PATHS:
            with self.subTest(path=path):
                self.assertEqual(ci_reach.claims(path), ci_reach.ALL)


class ReachedTest(unittest.TestCase):
    def test_docs_only_reaches_the_tools_tests_as_ci_does(self):
        self.assertEqual(ci_reach.reached(["docs/ci/README.md"]), {"tools", "always"})

    def test_the_gate_and_the_review_share_one_tools_reach(self):
        self.assertIs(ci_reach.TOOLS_PATHS, ci_reach.review_diff.TOOLS_TESTS_REACH)

    def test_a_frontend_only_change_reaches_no_tools_tests(self):
        self.assertEqual(
            ci_reach.reached(["frontend/src/app.tsx"]), {"frontend", "always"}
        )

    def test_an_unclaimed_path_or_no_file_list_reaches_everything(self):
        for files in (None, [], ["docs/a.md", "cfg/pre-commit-lint.yml"]):
            with self.subTest(files=files):
                self.assertEqual(ci_reach.reached(files), ci_reach.ALL)

    def test_a_fixture_some_rust_file_reads_reaches_rust(self):
        with mock.patch.object(
            ci_reach.cargo_scope, "test_seeds", return_value=["reader"]
        ) as seeds:
            got = ci_reach.reached(["docs/fixture.md"], root="/r")
        seeds.assert_called_once_with(["docs/fixture.md"], "/r")
        self.assertEqual(got, {"always", "tools", "rust"})

    def test_a_failed_tree_read_reaches_rust(self):
        with mock.patch.object(
            ci_reach.cargo_scope, "test_seeds", side_effect=OSError("gone")
        ):
            self.assertIn("rust", ci_reach.reached(["docs/a.md"], root="/r"))

    def test_unreached_targets_and_hooks(self):
        rows = ci_mirror.load()
        docs = ci_reach.reached(["docs/a.md"])
        self.assertNotIn("lint", ci_reach.unreached_targets(rows, docs))
        self.assertNotIn("tools-tests", ci_reach.unreached_targets(rows, docs))
        self.assertIn("test", ci_reach.unreached_targets(rows, docs))
        self.assertEqual(
            ci_reach.skipped_hooks({"clippy": "rust", "tsc": "frontend"}, docs),
            ["clippy", "tsc"],
        )


#: The trees whose tracked files no class claims (each reaches every class),
#: as their first two path segments: lint and CI configuration and the client
#: generator. A new entry is a decision: claim the tree, or add it here.
UNCLAIMED = {
    ".github/workflows",
    "cfg/pre-commit-lint.yml",
    "sdk/codama",
}


class EveryTrackedFileTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tracked = subprocess.run(
            ["git", "ls-files"], cwd=ROOT, capture_output=True, text=True, check=True
        ).stdout.splitlines()

    def test_every_tracked_file_resolves_to_a_class_or_to_all(self):
        self.assertTrue(self.tracked)
        unclaimed = set()
        for path in self.tracked:
            claimed = ci_reach.claims(path)
            if claimed:
                self.assertIn("always", claimed, path)
                self.assertEqual(ci_reach.reached([path]), claimed, path)
            else:
                self.assertEqual(ci_reach.reached([path]), ci_reach.ALL, path)
                unclaimed.add("/".join(path.split("/")[:2]))
        self.assertEqual(sorted(unclaimed), sorted(UNCLAIMED))

    def test_the_gate_and_the_review_agree_on_the_tools_tests_for_every_file(self):
        # A claimed path reaches `tools` exactly when the review's target
        # list runs `make tools-tests` for it; an unclaimed one reaches all.
        for path in self.tracked:
            claimed = ci_reach.claims(path)
            if claimed:
                self.assertEqual(
                    "tools" in claimed,
                    ci_reach.review_diff.reaches_tools_tests(path),
                    path,
                )

    def test_a_docs_only_branch_reaches_no_rust_on_the_real_tree(self):
        # The production path: the fixture scan reads the real tree.
        got = ci_reach.reached(["docs/ci/README.md", "README.md"], str(ROOT))
        self.assertEqual(got, {"tools", "always"})


if __name__ == "__main__":
    unittest.main()
