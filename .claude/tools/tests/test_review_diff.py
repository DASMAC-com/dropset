#!/usr/bin/env python3
"""Stdlib ``unittest`` tests for ``review_diff.py``.

The pure logic — pattern matching, ``--numstat`` parsing, and the gate/verdict
assembly over a real throwaway git repo — is what these cover. Run via the
repo's ``make tools-tests``.
"""

from __future__ import annotations

import io
import json
import os
import subprocess
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

import review_diff as rd


def _repo_root() -> Path:
    """The repo root, from this test file's own location.

    Resolved from ``__file__`` rather than the cwd so the parity test below reads
    the real workflow whether it is run via ``make tools-tests`` from the root or
    by pointing unittest at this file directly.
    """
    return Path(__file__).resolve().parents[3]


def workflow_code_excludes(text: str) -> list[str]:
    """The negated paths of the ``code`` filter in the Tests workflow.

    A deliberately small hand parser rather than a YAML dependency: these tools
    are stdlib-only, and the shape being read is three lines of literal list
    syntax. It takes the ``code:`` block and collects every ``- '!…'`` entry until
    the block ends, so a *new* negation nobody mirrored is picked up too — the
    test has to fail on an addition, not just on a removal.
    """
    out: list[str] = []
    in_code = False
    for raw in text.splitlines():
        line = raw.strip()
        if line == "code:":
            in_code = True
            continue
        if not in_code:
            continue
        if not line.startswith("- "):
            # The block ends at the next key (`predicate-quantifier:`) or any
            # non-item line; comments inside it are skipped rather than ending it.
            if line.startswith("#") or not line:
                continue
            break
        entry = line[2:].strip().strip("'\"")
        if entry.startswith("!"):
            out.append(entry[1:])
    return out


class CodeFilterParityTests(unittest.TestCase):
    """``CODE_FILTER_EXCLUDES`` must equal the workflow filter it mirrors.

    Silent drift is this mirror's designed failure mode, and its only symptom is
    a wasted 20-to-40-minute local Rust run — so the mirror is asserted against
    the source of truth rather than trusted to be maintained by hand.
    """

    def setUp(self):
        path = _repo_root() / rd.TESTS_WORKFLOW
        # FAIL, never skip. `TESTS_WORKFLOW` is the constant under test here: if
        # the workflow is renamed or moved, the pointer is stale AND the whole
        # parity class would silently skip — which is precisely the drift the
        # mirror exists to catch. (Contrast the optional-template skips
        # elsewhere, where the absent file is not itself the thing asserted.)
        self.assertTrue(
            path.is_file(),
            f"{rd.TESTS_WORKFLOW} not found from {_repo_root()} — the mirror's "
            "pointer is stale, so parity cannot be checked",
        )
        self.excludes = workflow_code_excludes(path.read_text(encoding="utf-8"))

    def test_the_parser_found_the_filter_at_all(self):
        # Guard the guard: a workflow reshuffle that broke the parser would
        # otherwise make this suite vacuously green.
        self.assertGreater(len(self.excludes), 10)
        self.assertIn("frontend/**", self.excludes)

    def test_the_mirror_matches_the_workflow_exactly(self):
        missing = [p for p in self.excludes if p not in rd.CODE_FILTER_EXCLUDES]
        extra = [p for p in rd.CODE_FILTER_EXCLUDES if p not in self.excludes]
        self.assertEqual(
            (missing, extra),
            ([], []),
            "CODE_FILTER_EXCLUDES has drifted from "
            f"{rd.TESTS_WORKFLOW}: missing {missing}, extra {extra}",
        )

    def test_the_frontend_workflow_is_mirrored(self):
        # The specific omission that cost a full local suite run on PR #333.
        self.assertIn(".github/workflows/frontend.yml", rd.CODE_FILTER_EXCLUDES)


class WorkflowExcludeParserTests(unittest.TestCase):
    """The hand parser itself, so the parity test rests on something tested."""

    def test_collects_only_negated_entries_of_the_code_block(self):
        text = "\n".join(
            [
                "        filters: |",
                "          code:",
                "          - '**'",
                "          - '!docs/**'",
                "          - '!**/*.md'",
                "          predicate-quantifier: 'every'",
                "          other:",
                "          - '!not-mine/**'",
            ]
        )
        self.assertEqual(workflow_code_excludes(text), ["docs/**", "**/*.md"])

    def test_a_comment_inside_the_block_does_not_end_it(self):
        text = "\n".join(
            [
                "          code:",
                "          - '**'",
                "          # a note",
                "          - '!cfg/**'",
            ]
        )
        self.assertEqual(workflow_code_excludes(text), ["cfg/**"])

    def test_no_code_block_yields_nothing(self):
        self.assertEqual(workflow_code_excludes("jobs:\n  build:\n"), [])


class MatchesTests(unittest.TestCase):
    """The three pattern shapes the path lists use."""

    def test_subtree_pattern(self):
        self.assertTrue(rd.matches("frontend/app/page.tsx", "frontend/**"))
        self.assertTrue(rd.matches("frontend", "frontend/**"))
        # A sibling sharing a string prefix must not match.
        self.assertFalse(rd.matches("frontend-old/app.tsx", "frontend/**"))
        self.assertFalse(rd.matches("programs/dropset/src/lib.rs", "frontend/**"))

    def test_suffix_pattern_matches_at_any_depth(self):
        self.assertTrue(rd.matches("README.md", "**/*.md"))
        self.assertTrue(rd.matches("docs/conventions/shell-commands.md", "**/*.md"))
        self.assertFalse(rd.matches("docs/notes.txt", "**/*.md"))

    def test_literal_pattern(self):
        self.assertTrue(rd.matches("pnpm-lock.yaml", "pnpm-lock.yaml"))
        self.assertFalse(rd.matches("sub/pnpm-lock.yaml", "pnpm-lock.yaml"))

    def test_matches_any(self):
        self.assertTrue(rd.matches_any("decks/app/x.tsx", rd.CODE_FILTER_EXCLUDES))
        self.assertFalse(
            rd.matches_any("programs/dropset/src/swap.rs", rd.CODE_FILTER_EXCLUDES)
        )

    def test_generation_inputs(self):
        self.assertTrue(
            rd.matches_any("programs/dropset/src/lib.rs", rd.GENERATION_INPUTS)
        )
        self.assertTrue(
            rd.matches_any("sdk/math-core/src/price.rs", rd.GENERATION_INPUTS)
        )
        self.assertFalse(rd.matches_any("tui/src/ui.rs", rd.GENERATION_INPUTS))
        # sdk/rs is a *consumer* of the generators, not an input to them.
        self.assertFalse(rd.matches_any("sdk/rs/src/events.rs", rd.GENERATION_INPUTS))

    def test_program_tests_are_carved_out_of_the_predicate(self):
        self.assertTrue(rd.is_program_test("programs/dropset/tests/withdraw.rs"))
        self.assertFalse(rd.is_program_test("programs/dropset/src/tests/mod.rs"))
        self.assertFalse(rd.is_program_test("programs/tests"))
        self.assertFalse(
            rd.touches_generation_input(["programs/dropset/tests/withdraw.rs"])
        )
        self.assertTrue(rd.touches_generation_input(["programs/dropset/build.rs"]))

    def test_segment_anywhere_pattern(self):
        """``**/tests/**`` also ends in ``/**``, so it must be recognized as a
        segment-anywhere rule before the subtree rule swallows it."""
        self.assertTrue(rd.matches("sdk/rs/tests/parity.rs", "**/tests/**"))
        self.assertTrue(rd.matches("tests/x.rs", "**/tests/**"))
        self.assertFalse(rd.matches("sdk/rs/src/tests.rs", "**/tests/**"))
        # a segment that merely starts with the name must not match
        self.assertFalse(rd.matches("sdk/testsuite/x.rs", "**/tests/**"))


class SliceForTests(unittest.TestCase):
    """Which per-lens slice a changed path lands in."""

    def test_docs(self):
        self.assertEqual(rd.slice_for("docs/interface/sdk.md"), "docs")
        self.assertEqual(rd.slice_for("README.md"), "docs")
        self.assertEqual(rd.slice_for("decks/demo-v1-spec.md"), "docs")

    def test_tests(self):
        self.assertEqual(rd.slice_for("sdk/rs/tests/parity.rs"), "tests")
        self.assertEqual(rd.slice_for(".claude/tools/tests/test_x.py"), "tests")
        self.assertEqual(rd.slice_for("frontend/app/x.test.tsx"), "tests")
        self.assertEqual(rd.slice_for("sdk/conformance/vectors.json"), "tests")

    def test_source_is_the_default(self):
        self.assertEqual(rd.slice_for("programs/dropset/src/swap.rs"), "source")
        self.assertEqual(rd.slice_for("tui/src/ui.rs"), "source")
        self.assertEqual(rd.slice_for("Cargo.toml"), "source")

    def test_markdown_under_a_tests_tree_reads_as_docs(self):
        """Docs is checked first, so a note beside the fixtures isn't handed to
        the completeness lens as if it were a test."""
        self.assertEqual(rd.slice_for("sdk/rs/tests/README.md"), "docs")

    def test_inline_rust_unit_tests_stay_in_source(self):
        """The split is by file, and Rust puts `#[cfg(test)]` in the source file —
        a documented limitation, asserted so it can't drift silently."""
        self.assertEqual(rd.slice_for("programs/dropset/src/swap.rs"), "source")

    def test_deck_code_is_source_and_only_deck_prose_is_docs(self):
        """`decks/**` as a whole tree put real application logic on the unsafe
        side of this module's own rationale: one diff of six `.tsx`/`.ts`/`.css`
        files produced `source: 0` / `docs: 224`, so the correctness, security
        and style lenses were each handed an empty file."""
        self.assertEqual(rd.slice_for("decks/app/DemoDeck.tsx"), "source")
        self.assertEqual(rd.slice_for("decks/app/page.ts"), "source")
        self.assertEqual(rd.slice_for("decks/styles/deck.css"), "source")
        # Deck prose still routes to docs.
        self.assertEqual(rd.slice_for("decks/demo-v1-spec.md"), "docs")


class CrateRollupTests(unittest.TestCase):
    """The tier decision's crate inputs. The multi-crate trigger weighed the
    PRESENCE of a second crate rather than what changed in it, so a seven-line
    doc fix in a second tree escalated a diff to the full fan-out."""

    @staticmethod
    def _files(*pairs):
        return [{"path": p, "changes": c} for p, c in pairs]

    def test_a_docs_only_second_crate_does_not_count_as_code(self):
        rollup = rd.crate_rollup(
            self._files(("sdk/rs/src/lib.rs", 40), ("docs/interface/sdk.md", 7))
        )
        self.assertTrue(rollup["sdk"]["has_source"])
        self.assertFalse(rollup["docs"]["has_source"])

    def test_two_source_crates_both_count(self):
        rollup = rd.crate_rollup(
            self._files(("sdk/rs/src/lib.rs", 4), ("programs/x/src/lib.rs", 9))
        )
        self.assertEqual(sum(1 for b in rollup.values() if b["has_source"]), 2)

    def test_changed_lines_are_attributed_per_slice(self):
        rollup = rd.crate_rollup(
            self._files(
                ("feeds/src/http.rs", 10),
                ("feeds/README.md", 3),
                ("feeds/tests/it.rs", 5),
            )
        )
        self.assertEqual(rollup["feeds"]["source"], 10)
        self.assertEqual(rollup["feeds"]["docs"], 3)
        self.assertEqual(rollup["feeds"]["tests"], 5)
        self.assertTrue(rollup["feeds"]["has_source"])

    def test_a_zero_change_entry_still_registers_the_crate(self):
        """A rename or mode change reports no line delta, and dropping it would
        under-count the tree it touched."""
        rollup = rd.crate_rollup(self._files(("sdk/rs/src/lib.rs", 0)))
        self.assertTrue(rollup["sdk"]["has_source"])

    def test_root_level_files_share_one_bucket(self):
        """A root file is not a tree. Each one used to become its own "crate",
        so a diff touching `Makefile` and `Cargo.toml` read as spanning two —
        the over-escalation this rollup exists to stop, arriving through the
        denominator. Measured on the diff that added the rollup itself.
        """
        rollup = rd.crate_rollup(
            self._files(("CLAUDE.md", 2), ("Makefile", 4), ("Cargo.toml", 1))
        )
        self.assertEqual(list(rollup), [rd.ROOT_TREE])
        self.assertEqual(sum(1 for b in rollup.values() if b["has_source"]), 1)

    def test_a_root_level_docs_file_alone_is_not_code(self):
        rollup = rd.crate_rollup(self._files(("CLAUDE.md", 2)))
        self.assertFalse(rollup[rd.ROOT_TREE]["has_source"])

    def test_a_tests_only_second_crate_counts_as_code(self):
        """Tests are code, and a second crate's test change is exactly the
        cross-tree coupling the multi-crate trigger exists to catch. This was
        `source > 0` alone, which discounted it — scope the docstring's
        docs-only rationale never covered, failing open on the tier decision.
        """
        rollup = rd.crate_rollup(
            self._files(("sdk/rs/src/lib.rs", 40), ("feeds/tests/it.rs", 12))
        )
        self.assertTrue(rollup["feeds"]["has_source"])
        self.assertEqual(rollup["feeds"]["source"], 0)
        self.assertEqual(sum(1 for b in rollup.values() if b["has_source"]), 2)

    def test_docs_remain_the_only_discounted_slice(self):
        """The complement of the two above, so the discount cannot quietly grow
        a third member: docs alone is the one slice that does not make a tree
        count as code.
        """
        for path, expected in (
            ("feeds/src/http.rs", True),
            ("feeds/tests/it.rs", True),
            ("feeds/README.md", False),
        ):
            with self.subTest(path=path):
                rollup = rd.crate_rollup(self._files((path, 5)))
                self.assertEqual(rollup["feeds"]["has_source"], expected)


class DiffHeaderPathTests(unittest.TestCase):
    """Slicing keys on the destination path in each ``diff --git`` header."""

    def test_plain_header(self):
        self.assertEqual(
            rd._diff_header_path("diff --git a/src/x.rs b/src/x.rs\n"), "src/x.rs"
        )

    def test_rename_takes_the_destination(self):
        self.assertEqual(
            rd._diff_header_path("diff --git a/old/x.rs b/new/x.rs\n"), "new/x.rs"
        )

    def test_a_deletion_keeps_a_real_path_on_both_sides(self):
        """git puts /dev/null on the ---/+++ lines, never in this header, so there
        is no /dev/null case to handle."""
        self.assertEqual(
            rd._diff_header_path("diff --git a/gone.rs b/gone.rs\n"), "gone.rs"
        )

    def test_path_with_spaces(self):
        self.assertEqual(
            rd._diff_header_path("diff --git a/my dir/x.md b/my dir/x.md\n"),
            "my dir/x.md",
        )

    def test_non_header_is_none(self):
        self.assertIsNone(rd._diff_header_path("+added line\n"))
        self.assertIsNone(rd._diff_header_path("@@ -1,2 +1,3 @@\n"))


class GrepExcludesTests(unittest.TestCase):
    """The hoisted-grep exclude list, shared with the source-search wrapper."""

    def test_generated_dirs_reduce_to_their_basename(self):
        """grep --exclude-dir matches a basename, not a path — and one
        `generated` covers both the TS and Rust generated trees."""
        out = rd.grep_excludes()
        self.assertIn("generated", out["exclude_dirs"])

    def test_file_shaped_excludes_become_globs(self):
        out = rd.grep_excludes()
        self.assertIn("pnpm-lock.yaml", out["exclude_globs"])
        self.assertIn("Cargo.lock", out["exclude_globs"])
        self.assertIn("dropset.json", out["exclude_globs"])

    def test_never_search_dirs_are_included(self):
        """A grep exclude list that omits target/ is unusable here — it is
        multi-GB and gitignored, so `git diff` never needed to exclude it."""
        out = rd.grep_excludes()
        for name in ("target", "node_modules", ".git"):
            self.assertIn(name, out["exclude_dirs"])

    def test_tool_caches_are_excluded(self):
        """A cache stores content-addressed copies of the source, so a sweep hits
        every match twice without these."""
        out = rd.grep_excludes()
        for name in (".ruff_cache", ".pytest_cache", ".mypy_cache"):
            self.assertIn(name, out["exclude_dirs"])

    def test_grep_args_is_a_flag_string(self):
        out = rd.grep_excludes()
        self.assertIn("--exclude-dir=target", out["grep_args"])
        self.assertIn("--exclude=Cargo.lock", out["grep_args"])

    def test_no_duplicates(self):
        out = rd.grep_excludes()
        self.assertEqual(len(out["exclude_dirs"]), len(set(out["exclude_dirs"])))
        self.assertEqual(len(out["exclude_globs"]), len(set(out["exclude_globs"])))


def z(*records: str) -> str:
    """Join NUL-terminated ``--numstat -z`` fields into one payload.

    Every fixture goes through this rather than embedding ``\\0`` inline. A
    literal ``"…\\0"`` adjacent to a string starting with a digit is a trap: the
    formatter may merge the two, and ``\\0`` + ``1`` reads back as the *octal*
    escape ``\\01``, silently changing the fixture. ``\\x00`` here is
    unambiguous under any joining.
    """
    return "".join(f + "\x00" for f in records)


class ParseNumstatZTests(unittest.TestCase):
    """Fixtures here are **verbatim `git diff --numstat -z` output**, captured
    from a real repo rather than assumed. The earlier version of this suite
    asserted a rename shape git does not emit without `-z`, so it passed while
    the parser mishandled real renames."""

    def test_parses_and_sums_counts(self):
        text = z("3\t4\ttui/src/ui.rs", "10\t0\tdocs/a.md")
        self.assertEqual(
            rd.parse_numstat_z(text),
            [
                {"path": "docs/a.md", "changes": 10},
                {"path": "tui/src/ui.rs", "changes": 7},
            ],
        )

    def test_binary_file_lands_with_zero_changes(self):
        # git reports "-" for both counts on a binary file; it still changed.
        self.assertEqual(
            rd.parse_numstat_z(z("-\t-\tassets/logo.png")),
            [{"path": "assets/logo.png", "changes": 0}],
        )

    def test_rename_takes_the_destination_path(self):
        # Real -z rename layout: an EMPTY path field, then source, then dest.
        text = z("0\t0\t", "infra/aws/x.yaml", "cfg/x.yaml")
        self.assertEqual(
            rd.parse_numstat_z(text), [{"path": "cfg/x.yaml", "changes": 0}]
        )

    def test_rename_destination_is_gate_matchable(self):
        """The regression the old fixture hid: a cross-tree rename must yield a
        real path, not git's pretty `{old => new}` form, or it matches no prefix
        and the artifact gate silently fails OPEN."""
        text = z("0\t0\t", "sdk/math-core/gen.rs", "sdk/interface/gen.rs")
        files = rd.parse_numstat_z(text)
        self.assertEqual([f["path"] for f in files], ["sdk/interface/gen.rs"])
        self.assertTrue(rd.matches_any(files[0]["path"], rd.GENERATION_INPUTS))

    def test_rename_mixed_with_plain_entries(self):
        # The exact interleaving a real repo produced: rename, plain, binary,
        # non-ASCII (unquoted under -z), lockfile.
        text = z(
            "0\t0\t",
            "infra/aws/x.yaml",
            "cfg/x.yaml",
            "1\t0\tkeep.rs",
            "-\t-\tlogo.png",
            "1\t0\tnon-ascii dir/f.md",
            "4\t0\tpnpm-lock.yaml",
        )
        self.assertEqual(
            [f["path"] for f in rd.parse_numstat_z(text)],
            [
                "cfg/x.yaml",
                "keep.rs",
                "logo.png",
                "non-ascii dir/f.md",
                "pnpm-lock.yaml",
            ],
        )

    def test_non_ascii_path_is_not_quoted_under_z(self):
        # Plain --numstat emits this path quoted with octal escapes; -z passes
        # the bytes through verbatim, which is one reason -z is mandatory.
        got = rd.parse_numstat_z(z("1\t0\tcafé/f.md"))
        self.assertEqual(got, [{"path": "café/f.md", "changes": 1}])

    def test_ignores_short_records(self):
        self.assertEqual(rd.parse_numstat_z(""), [])
        self.assertEqual(rd.parse_numstat_z(z("not-a-row")), [])

    def test_truncated_rename_trailer_is_dropped_not_crashed(self):
        # A rename record whose path pair is cut off must not raise.
        self.assertEqual(rd.parse_numstat_z(z("0\t0\t", "only-source.rs")), [])


def git(repo: Path, *args):
    subprocess.run(
        ["git", *args],
        cwd=str(repo),
        check=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )


class GateTests(unittest.TestCase):
    """The verdict, over a real throwaway repo with an ``origin/main`` ref."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.repo = self.root / "repo"
        self.repo.mkdir()
        self.out = self.root / "review-diff.txt"

        git(self.repo, "init", "-q", "-b", "main")
        git(self.repo, "config", "user.email", "t@example.com")
        git(self.repo, "config", "user.name", "T")
        git(self.repo, "config", "commit.gpgsign", "false")
        (self.repo / "seed.txt").write_text("seed\n", encoding="utf-8")
        git(self.repo, "add", "seed.txt")
        git(self.repo, "commit", "-q", "-m", "Seed")
        # A local ref standing in for the remote-tracking branch, so the tests
        # need no network and no second repository.
        git(self.repo, "update-ref", "refs/remotes/origin/main", "HEAD")

        self._cwd = Path.cwd()
        import os

        os.chdir(self.repo)

    def tearDown(self):
        import os

        os.chdir(self._cwd)
        self._tmp.cleanup()

    def commit(self, rel, text, message="Change"):
        target = self.repo / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")
        git(self.repo, "add", rel)
        git(self.repo, "commit", "-q", "-m", message)

    def test_clean_branch_is_ready(self):
        self.commit("programs/dropset/src/swap.rs", "fn swap() {}\n", "Add swap")
        v = rd.gate("main", self.out, fetch=False)
        self.assertTrue(v["ready"])
        self.assertTrue(v["base_fresh"])
        self.assertEqual(v["base_ahead"], [])
        self.assertEqual(v["blockers"], [])
        self.assertEqual(len(v["commits"]), 1)
        self.assertIn("Add swap", v["commits"][0])
        self.assertGreater(v["diff_lines"], 0)
        self.assertFalse(v["diff_empty"])
        self.assertEqual(
            [f["path"] for f in v["files"]], ["programs/dropset/src/swap.rs"]
        )
        self.assertTrue(self.out.exists())
        self.assertIsNone(v["rebase_overlap"])

    def test_a_stale_base_carries_the_rebase_triage(self):
        """The call after a stale verdict used to be `rebase_overlap.py`: its
        compact triage now rides in the verdict, the gate projection too."""
        self.commit("shared.txt", "ours\n", "Ours")
        git(self.repo, "checkout", "-q", "-b", "base", "origin/main")
        self.commit("shared.txt", "theirs\n", "Base moves")
        git(self.repo, "update-ref", "refs/remotes/origin/main", "HEAD")
        git(self.repo, "checkout", "-q", "main")
        v = rd.gate("main", self.out, fetch=False)
        triage = rd.gate_only(v)["rebase_overlap"]
        self.assertEqual(triage["base_commits"], 1)
        self.assertEqual(triage["overlap"], ["shared.txt"])
        self.assertTrue(triage["rerun"]["lint"]["run"])
        self.assertNotIn("base_files", triage)
        self.assertIn("rebase-overlap | base gained 1 commit(s)", triage["summary"])

    def test_rebase_and_recheck_returns_the_rebased_verdict(self):
        stale = {"base": "main", "fetched": True, "rebase_overlap": {"overlap": []},
                 "ready": False, "blockers": ["stale"]}  # fmt: skip
        fresh = {"ready": True, "blockers": []}

        def tool(code, block):
            run = mock.Mock(return_value=(code, {"rebase": block}, "line"))
            return run

        clean = {"outcome": "rebased", "completeness": {"incomplete": []}}
        run = tool(0, clean)
        code, v = rd.rebase_and_recheck(stale, lambda: dict(fresh), run)
        run.assert_called_once_with(["--base", "main", "--rebase"])
        self.assertEqual((code, v["ready"]), (0, True))
        self.assertEqual(v["rebase"], {**clean, "summary": "line"})
        self.assertEqual(v["rebase_overlap"], {"overlap": []})

        lost = {"outcome": "rebased", "completeness": {"incomplete": [{"path": "x"}]}}
        code, v = rd.rebase_and_recheck(stale, lambda: dict(fresh), tool(5, lost))
        self.assertEqual((code, v["ready"]), (5, False))
        self.assertIn("merged x", v["blockers"][0])

        # `--verify` passes through, and its block and exit ride the verdict.
        checked = {"capture": {"ready": True}, "verify_head": "verify-head: RED x"}
        run = mock.Mock(return_value=(6, {"rebase": clean, "verify": checked}, "l"))
        code, v = rd.rebase_and_recheck(stale, lambda: dict(fresh), run, verify=True)
        run.assert_called_once_with(["--base", "main", "--rebase", "--verify"])
        self.assertEqual((code, v["verify"]), (6, checked))
        self.assertIn("verify", rd.gate_only(v))
        # The exit and the verdict agree: a red verify is never ready.
        self.assertFalse(v["ready"])
        self.assertIn("not verified", v["blockers"][-1])

        # `--no-push` passes through; a failed push rides in and blocks.
        unpushed = {"pushed": False, "detail": "push failed (x)"}
        run = mock.Mock(return_value=(7, {"rebase": clean, "push": unpushed}, "l"))
        code, v = rd.rebase_and_recheck(stale, lambda: dict(fresh), run, push=False)
        run.assert_called_once_with(["--base", "main", "--rebase", "--no-push"])
        self.assertEqual((code, v["push"], v["ready"]), (7, unpushed, False))
        self.assertIn("push", rd.gate_only(v))
        self.assertIn("not pushed", v["blockers"][-1])

        held = {"outcome": "held", "conflicts": ["x"]}
        recheck = mock.Mock()
        code, v = rd.rebase_and_recheck(stale, recheck, tool(3, held))
        self.assertEqual(code, 3)
        self.assertEqual(v["blockers"][0], "stale")
        self.assertEqual(v["rebase"]["outcome"], "held")
        recheck.assert_not_called()

        # A disjoint drift reads ready, but a rebase that did not land is
        # never ready: the exit code and the verdict must agree.
        refused = {"outcome": "refused", "detail": "dirty tree"}
        disjoint = {**stale, "ready": True, "blockers": []}
        code, v = rd.rebase_and_recheck(disjoint, recheck, tool(1, refused))
        self.assertEqual((code, v["ready"]), (1, False))
        self.assertIn("did not land (refused)", v["blockers"][0])

        # A failed triage is a stub: nothing is rebased on it.
        onto = mock.Mock()
        errored = {**stale, "rebase_overlap": {"error": "boom"}}
        onto = tool(0, clean)
        code, v = rd.rebase_and_recheck(errored, lambda: dict(fresh), onto)
        onto.assert_not_called()
        # ...and says why, so "re-run with --rebase" is never followed in a loop.
        self.assertEqual((code, v["ready"]), (0, False))
        self.assertIn(
            "rebase_overlap.py --base main --rebase directly", v["blockers"][-1]
        )

        # A landed rebase's re-check skips the fetch; the verdict keeps the
        # fetch this call made.
        code, v = rd.rebase_and_recheck(
            stale, lambda: {**fresh, "fetched": False}, tool(0, clean)
        )
        self.assertTrue(v["fetched"])

        # A tool reply with no rebase block is an error, never a pass.
        with self.assertRaises(rd.ReviewDiffError):
            rd.rebase_and_recheck(stale, recheck, mock.Mock(return_value=(1, {}, "x")))

        # A fresh base, or an unverified one, rebases nothing.
        onto = mock.Mock()
        self.assertEqual(
            rd.rebase_and_recheck({**stale, "fetched": False}, recheck, onto)[0], 0
        )
        self.assertEqual(
            rd.rebase_and_recheck({**stale, "rebase_overlap": None}, recheck, onto)[0],
            0,
        )
        onto.assert_not_called()

    def test_a_failed_triage_still_reports_the_stale_verdict(self):
        self.commit("shared.txt", "ours\n", "Ours")
        git(self.repo, "checkout", "-q", "-b", "base", "origin/main")
        self.commit("shared.txt", "theirs\n", "Base moves")
        git(self.repo, "update-ref", "refs/remotes/origin/main", "HEAD")
        git(self.repo, "checkout", "-q", "main")
        boom = rd.ReviewDiffError("rebase_overlap.py returned no verdict: x")
        with mock.patch.object(rd, "rebase_triage", side_effect=boom):
            v = rd.gate("main", self.out, fetch=False)
        self.assertEqual(v["rebase_overlap"], {"error": str(boom)})
        self.assertTrue(v["stale"])
        self.assertFalse(v["ready"])

    def test_the_cli_surfaces_the_rebase_exit_code(self):
        stale = {"base": "main", "fetched": True, "ready": False,
                 "blockers": ["b"], "stale": True,
                 "rebase_overlap": {"summary": "triage line"}}  # fmt: skip
        landed = {**stale, "rebase": {"summary": "rebase line"}}
        err = io.StringIO()
        with (
            mock.patch.object(rd, "gate", return_value=stale),
            mock.patch.object(rd, "rebase_and_recheck", return_value=(5, landed)),
            mock.patch("sys.stdout", io.StringIO()),
            mock.patch("sys.stderr", err),
        ):
            code = rd.run(["review_diff.py", "--gate-only", "--rebase"])
        self.assertEqual(code, 5)
        # The rebase's line carries the triage's, so the triage's is not
        # printed twice.
        self.assertEqual(err.getvalue().strip().splitlines(), ["rebase line"])

    def test_rebase_refuses_no_fetch_and_spawn_check(self):
        for extra in ("--no-fetch", "--spawn-check", "--only=a/**"):
            with mock.patch("sys.stderr", io.StringIO()), self.assertRaises(SystemExit):
                rd.run(["review_diff.py", "--rebase", extra])

    def test_after_output_prints_the_background_runs_last_line_first(self):
        err = io.StringIO()
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "bg.out"
            path.write_text("noise\nverify-head: GREEN abc\n", encoding="utf-8")
            with (
                mock.patch("sys.stderr", err),
                redirect_stdout(io.StringIO()),
                mock.patch.object(rd, "grep_excludes", return_value=[]),
            ):  # fmt: skip
                # --print-grep-excludes returns right after the parse, so the
                # run needs no repo; the output line still prints first.
                code = rd.run(
                    [
                        "review_diff.py",
                        "--after-output",
                        str(path),
                        "--print-grep-excludes",
                    ]
                )
        self.assertEqual(code, 0)
        self.assertIn("Gate: verify-head: GREEN abc", err.getvalue())

    def test_after_output_line_reads_the_marker_the_empty_and_the_missing(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "bg.out"
            path.write_text("x\nlast\n[exited with code 6]\n", encoding="utf-8")
            self.assertEqual(rd.after_output_line(path), "Gate: last (exit code 6)")
            path.write_text("", encoding="utf-8")
            self.assertEqual(rd.after_output_line(path), "Gate: (no output)")
            with self.assertRaises(rd.ReviewDiffError):
                rd.after_output_line(Path(tmp) / "absent")

    def test_after_output_line_gists_a_json_run_and_a_triage_run(self):
        doc = {
            "rebase": {"outcome": "rebased"},
            "verify": {"verify_head": "verify-head: GREEN sha=abc"},
        }
        text = json.dumps(doc, indent=2) + "\n\n[exited with code 0]\n"
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "bg.out"
            path.write_text(text, encoding="utf-8")
            self.assertEqual(
                rd.after_output_line(path),
                "Gate: rebase rebased; verify-head: GREEN sha=abc (exit code 0)",
            )
            # Text before the object is skipped, not fatal to the parse.
            path.write_text("noise line\n" + text, encoding="utf-8")
            self.assertEqual(
                rd.after_output_line(path),
                "Gate: rebase rebased; verify-head: GREEN sha=abc (exit code 0)",
            )
            # A landed rebase that left the tree not ready says so.
            held = {**doc, "ready": False, "blockers": ["a side's line is missing"]}
            path.write_text(json.dumps(held, indent=2) + "\n", encoding="utf-8")
            self.assertEqual(
                rd.after_output_line(path),
                "Gate: rebase rebased; verify-head: GREEN sha=abc; "
                "NOT READY (a side's line is missing)",
            )
            # An object with no verdict leads with its first line, never `}`.
            path.write_text('{\n  "other": 1\n}\n', encoding="utf-8")
            self.assertEqual(rd.after_output_line(path), "Gate: {")
            path.write_text("{\n  }\n}\n", encoding="utf-8")
            self.assertEqual(rd.after_output_line(path), "Gate: {")
            path.write_text(
                "rebase-overlap | base gained 3 commit(s)\nmid\nverify-head: GREEN\n",
                encoding="utf-8",
            )
            self.assertEqual(
                rd.after_output_line(path),
                "Gate: rebase-overlap | base gained 3 commit(s) … verify-head: GREEN",
            )
            path.write_text("rebase-overlap | base gained 3\n{\n}\n", encoding="utf-8")
            self.assertEqual(
                rd.after_output_line(path), "Gate: rebase-overlap | base gained 3"
            )

    def test_no_push_needs_rebase(self):
        with mock.patch("sys.stderr", io.StringIO()), self.assertRaises(SystemExit):
            rd.run(["review_diff.py", "--gate-only", "--no-push"])

    def test_run_rebase_tool_raises_on_a_reply_with_no_verdict(self):
        for stdout in ("not json", "[1, 2]"):
            reply = subprocess.CompletedProcess([], 2, stdout, "usage: boom\n")
            with mock.patch.object(rd.subprocess, "run", return_value=reply):
                with self.assertRaisesRegex(
                    rd.ReviewDiffError, "no verdict: usage: boom"
                ):
                    rd.run_rebase_tool(["--base", "main"])
        reply = subprocess.CompletedProcess([], 0, '{"overlap": []}', "a\nsummary\n")
        with mock.patch.object(rd.subprocess, "run", return_value=reply) as run:
            self.assertEqual(rd.run_rebase_tool(["x"]), (0, {"overlap": []}, "summary"))
        self.assertEqual(run.call_args.args[0][1:], [str(rd.REBASE_TOOL), "x"])

    def test_the_rebase_tool_is_a_subprocess_not_an_import(self):
        """cargo_scope's import closure is CI's run-every-class list: an
        import of rebase_overlap here would widen it (ci_mirror_check)."""
        import ci_mirror_check

        tools = Path(rd.__file__).resolve().parent
        closure = ci_mirror_check.import_closure(tools, "cargo_scope")
        self.assertNotIn(".claude/tools/rebase_overlap.py", closure)

    def test_the_fingerprint_survives_a_rebase_and_moves_with_the_change(self):
        """What the enqueue's stale-review check compares: a base that moves
        under an unchanged branch keeps it, any edit to the branch moves it,
        and an `--only` slice never narrows it."""
        self.commit("a.txt", "one\ntwo\nthree\n", "Add a")
        self.commit("b.txt", "bee\n", "Add b")
        verdict = rd.gate("main", self.out, fetch=False)
        reviewed = verdict["fingerprint"]
        self.assertRegex(reviewed, r"^[0-9a-f]{64}$")
        self.assertRegex(verdict["head"], r"^[0-9a-f]{40}$")
        self.assertEqual(verdict["head"], rd._git(["rev-parse", "HEAD"]).strip())
        self.assertIn("head", rd.gate_only(verdict))
        self.assertEqual(
            rd.gate("main", self.out, fetch=False, only=["a.txt"])["fingerprint"],
            reviewed,
        )
        # The base gains an unrelated commit and the branch is rebased onto it.
        git(self.repo, "checkout", "-q", "-b", "base", "origin/main")
        self.commit("seed.txt", "seed\nmore\n", "Base moves")
        git(self.repo, "update-ref", "refs/remotes/origin/main", "HEAD")
        git(self.repo, "checkout", "-q", "main")
        git(self.repo, "rebase", "-q", "origin/main")
        self.assertEqual(rd.diff_fingerprint("origin/main"), reviewed)
        # The LAST file in the diff, so a per-file id would miss it.
        self.commit("b.txt", "bee\nsting\n", "Amend b")
        self.assertNotEqual(rd.diff_fingerprint("origin/main"), reviewed)

    def test_a_base_edit_beside_a_hunk_keeps_the_fingerprint(self):
        """No context lines, no hunk-header numbers, no blob ids: a base
        change one line from this branch's hunk leaves the id alone."""
        self.commit("seed.txt", "seed\nkeep\nbase-line\n", "Grow seed")
        git(self.repo, "update-ref", "refs/remotes/origin/main", "HEAD")
        self.commit("seed.txt", "seed\nkeep\nbase-line\nours\n", "Ours")
        reviewed = rd.diff_fingerprint("origin/main")
        git(self.repo, "checkout", "-q", "-b", "base", "origin/main")
        self.commit("seed.txt", "seed\nkeep-edited\nbase-line\n", "Base edits beside")
        git(self.repo, "update-ref", "refs/remotes/origin/main", "HEAD")
        git(self.repo, "checkout", "-q", "main")
        git(self.repo, "rebase", "-q", "origin/main")
        self.assertEqual(rd.diff_fingerprint("origin/main"), reviewed)

    def test_every_post_review_edit_shape_moves_the_fingerprint(self):
        """The stale-review guard's blind spots under a patch id: whitespace,
        a rename, a mode change and a binary edit each move this one."""
        self.commit("a.py", "if x:\n    y()\n    z()\n", "Add a")
        (self.repo / "blob.bin").write_bytes(b"\x00\x01\x02")
        git(self.repo, "add", "blob.bin")
        git(self.repo, "commit", "-q", "-m", "Add blob")
        seen = {rd.diff_fingerprint("origin/main")}

        def moved(label):
            fp = rd.diff_fingerprint("origin/main")
            self.assertNotIn(fp, seen, label)
            seen.add(fp)

        self.commit("a.py", "if x:\n    y()\nz()\n", "Dedent")
        moved("indentation only")
        git(self.repo, "mv", "a.py", "b.py")
        git(self.repo, "commit", "-q", "-m", "Rename")
        moved("pure rename")
        git(self.repo, "update-index", "--chmod=+x", "b.py")
        git(self.repo, "commit", "-q", "-m", "Mode")
        moved("mode change")
        (self.repo / "blob.bin").write_bytes(b"\x00\x01\x03")
        git(self.repo, "add", "blob.bin")
        git(self.repo, "commit", "-q", "-m", "Binary edit")
        moved("binary edit")

    def test_an_identical_line_moved_within_a_base_file_moves_the_fingerprint(self):
        """A guard added before an early return, then moved after it: the
        added line is the same, only its anchor differs."""
        self.commit("f.py", "def f():\n    a()\n    return\n    b()\n", "Base f")
        git(self.repo, "update-ref", "refs/remotes/origin/main", "HEAD")
        self.commit("f.py", "def f():\n    a()\n    guard()\n    return\n    b()\n")
        before = rd.diff_fingerprint("origin/main")
        self.commit("f.py", "def f():\n    a()\n    return\n    guard()\n    b()\n")
        self.assertNotEqual(rd.diff_fingerprint("origin/main"), before)

    def test_an_empty_diff_has_no_fingerprint(self):
        self.assertIsNone(rd.gate("main", self.out, fetch=False)["fingerprint"])

    def test_nothing_changed_is_not_ready(self):
        v = rd.gate("main", self.out, fetch=False)
        self.assertFalse(v["ready"])
        self.assertTrue(v["diff_empty"])
        self.assertEqual(v["diff_lines"], 0)
        self.assertEqual(v["files"], [])
        self.assertTrue(any("no files changed" in b for b in v["blockers"]))

    def test_only_excluded_families_blocks_with_its_own_reason(self):
        """A lockfile-only PR is not "nothing to review, check the base" — it is
        "no source to review, but the regeneration gates still apply". The two
        used to collapse into one misleading blocker."""
        self.commit("pnpm-lock.yaml", "lockfileVersion: 9\n" * 20, "Bump deps")
        v = rd.gate("main", self.out, fetch=False)
        self.assertFalse(v["ready"])
        self.assertTrue(v["diff_empty"])
        self.assertEqual([f["path"] for f in v["files"]], ["pnpm-lock.yaml"])
        joined = " ".join(v["blockers"])
        self.assertIn("excluded generated family", joined)
        self.assertNotIn("no files changed", joined)
        # pnpm-lock.yaml is inside the CI code filter's exclusions.
        self.assertFalse(v["runs_rust_suites"])

    def test_ready_is_exactly_not_blockers(self):
        self.commit("tui/src/ui.rs", "fn ui() {}\n", "TUI")
        v = rd.gate("main", self.out, fetch=False)
        self.assertEqual(v["ready"], not v["blockers"])

    def test_only_narrows_the_inventory_not_just_the_diff(self):
        # The inventory is what a caller reads to size and route the review, so
        # a `--only` run that still lists every changed path defeats the point
        # of scoping — and on a 58-file diff that is the whole result.
        self.commit("tui/src/ui.rs", "fn ui() {}\n", "TUI")
        self.commit("docs/guide.md", "# Guide\n", "Docs")
        v = rd.gate("main", self.out, fetch=False, only=["tui/**"])
        self.assertEqual([f["path"] for f in v["files"]], ["tui/src/ui.rs"])
        self.assertTrue(v["ready"])

    def test_only_matches_a_single_segment_glob(self):
        # `dir/*.py` must not match `dir/sub/x.py`. Delegating to git's own
        # pathspec is what makes this hold without a second matcher to drift.
        self.commit("tui/src/ui.rs", "fn ui() {}\n", "TUI")
        self.commit("tui/src/nested/deep.rs", "fn d() {}\n", "Nested")
        v = rd.gate("main", self.out, fetch=False, only=["tui/src/*.rs"])
        self.assertEqual([f["path"] for f in v["files"]], ["tui/src/ui.rs"])

    def test_an_only_that_matches_nothing_names_the_GLOB_not_the_branch(self):
        # The misleading case: with the inventory narrowed, an unmatched glob
        # makes `files` empty, which would otherwise report "no files changed
        # between the base and HEAD" and send the reader to check the branch.
        self.commit("tui/src/ui.rs", "fn ui() {}\n", "TUI")
        v = rd.gate("main", self.out, fetch=False, only=["frontend/**"])
        self.assertFalse(v["ready"])
        joined = " ".join(v["blockers"])
        self.assertIn("matched none", joined)
        self.assertIn("frontend/**", joined)
        self.assertNotIn("no files changed", joined)

    def test_an_only_matching_solely_generated_families_says_so(self):
        self.commit("pnpm-lock.yaml", "lockfileVersion: 9\n" * 20, "Bump deps")
        v = rd.gate("main", self.out, fetch=False, only=["pnpm-lock.yaml"])
        self.assertFalse(v["ready"])
        joined = " ".join(v["blockers"])
        self.assertIn("excluded generated", joined)
        self.assertNotIn("matched none", joined)

    def test_failed_fetch_blocks_rather_than_claiming_freshness(self):
        """The tool must not report a base it could not verify as fresh. This
        repo has no `origin` remote, so a real fetch attempt fails."""
        self.commit("tui/src/ui.rs", "fn ui() {}\n", "TUI")
        v = rd.gate("main", self.out, fetch=True)
        self.assertFalse(v["fetched"])
        self.assertIsNotNone(v["fetch_error"])
        self.assertFalse(v["ready"])
        self.assertTrue(any("could not fetch" in b for b in v["blockers"]))
        # The local ref still shows no divergence — which is precisely why
        # base_fresh alone must not be the gate.
        self.assertTrue(v["base_fresh"])

    def test_no_fetch_is_the_deliberate_override(self):
        self.commit("tui/src/ui.rs", "fn ui() {}\n", "TUI")
        v = rd.gate("main", self.out, fetch=False)
        self.assertFalse(v["fetched"])
        self.assertIsNone(v["fetch_error"])
        self.assertTrue(v["ready"])

    def test_diff_file_is_owner_only(self):
        self.commit("tui/src/ui.rs", "fn ui() {}\n", "TUI")
        rd.gate("main", self.out, fetch=False)
        self.assertEqual(self.out.stat().st_mode & 0o777, 0o600)

    def test_rejects_a_base_that_looks_like_an_option(self):
        with self.assertRaises(rd.ReviewDiffError):
            rd.gate("--upload-pack=evil", self.out, fetch=False)

    def test_cross_tree_rename_of_a_generation_input_still_trips_the_gate(self):
        """End-to-end guard for the parser fix: git reports this rename as
        `sdk/{math-core => interface}/gen.rs` without -z, which matches no
        GENERATION_INPUTS prefix and would skip the conformance gate."""
        self.commit("sdk/math-core/gen.rs", "fn gen() {}\n" * 30, "Add generator")
        (self.repo / "sdk" / "interface").mkdir(parents=True, exist_ok=True)
        git(self.repo, "mv", "sdk/math-core/gen.rs", "sdk/interface/gen.rs")
        git(self.repo, "commit", "-q", "-m", "Move generator across trees")
        v = rd.gate("main", self.out, fetch=False)
        paths = [f["path"] for f in v["files"]]
        self.assertNotIn("sdk/{math-core => interface}/gen.rs", paths)
        self.assertTrue(v["runs_artifact_gates"])

    def advance_base(self, rel, text, branch_rel="a.rs"):
        """Commit branch work, then advance origin/main *past* it with ``rel``."""
        self.commit(branch_rel, "fn a() {}\n", "Branch work")
        git(self.repo, "checkout", "-q", "-b", "side", "HEAD~1")
        self.commit(rel, text, "Landed on main")
        git(self.repo, "update-ref", "refs/remotes/origin/main", "HEAD")
        git(self.repo, "checkout", "-q", "main")

    def test_a_disjoint_stale_base_is_ready_and_reports_the_drift(self):
        self.advance_base("landed.rs", "fn landed() {}\n")
        v = rd.gate("main", self.out, fetch=False)
        self.assertFalse(v["base_fresh"])
        self.assertEqual(len(v["base_ahead"]), 1)
        self.assertIn("Landed on main", v["base_ahead"][0])
        self.assertTrue(v["ready"], v["blockers"])
        self.assertEqual(
            v["base_drift"],
            {
                "files": 1,
                "overlap": [],
                "lint_config": [],
                "generation_input": False,
                "fixture_readers": [],
                "disjoint": True,
            },
        )

    def test_a_stale_base_puts_no_phantom_hunk_in_the_diff(self):
        # The two-dot diff showed the base's new file as a deletion — the hazard
        # that made every base move a mandatory rebase. From the merge base the
        # diff is the branch's own change only.
        self.advance_base("landed.rs", "fn landed() {}\n")
        v = rd.gate("main", self.out, fetch=False)
        self.assertEqual([f["path"] for f in v["files"]], ["a.rs"])
        self.assertNotIn("landed.rs", self.out.read_text(encoding="utf-8"))

    def test_a_stale_base_sharing_a_file_blocks_and_names_it(self):
        self.advance_base("shared.rs", "fn base() {}\n", branch_rel="shared.rs")
        v = rd.gate("main", self.out, fetch=False)
        self.assertFalse(v["ready"])
        self.assertEqual(v["base_drift"]["overlap"], ["shared.rs"])
        joined = " ".join(v["blockers"])
        self.assertIn("commit(s) HEAD lacks", joined)
        self.assertIn("shared.rs", joined)

    def test_a_stale_base_moving_the_lint_config_blocks(self):
        # The base changed WHICH checks run, so a lint result taken before it
        # cannot stand, whatever the file overlap.
        self.advance_base("cfg/pre-commit-lint.yml", "repos: []\n")
        v = rd.gate("main", self.out, fetch=False)
        self.assertFalse(v["ready"])
        self.assertEqual(v["base_drift"]["lint_config"], ["cfg/pre-commit-lint.yml"])
        self.assertIn("cfg/pre-commit-lint.yml", " ".join(v["blockers"]))

    def test_any_cfg_file_counts_as_lint_config(self):
        # The dictionary, the hook list and the linters' configs all live
        # under cfg/, and each changes lint's answer on untouched files.
        self.advance_base("cfg/ruff.toml", "line-length = 88\n")
        v = rd.gate("main", self.out, fetch=False)
        self.assertFalse(v["ready"])
        self.assertEqual(v["base_drift"]["lint_config"], ["cfg/ruff.toml"])

    def test_the_dictionary_alone_is_exempt(self):
        # Union-merged and only ever loosened by an added word; blocking on it
        # would re-create the rebase churn on most base moves.
        self.advance_base("cfg/dictionary.txt", "word\n")
        v = rd.gate("main", self.out, fetch=False)
        self.assertTrue(v["ready"], v["blockers"])
        self.assertEqual(v["base_drift"]["lint_config"], [])

    def test_a_lint_hook_script_counts_as_lint_config(self):
        hooks = (
            "- hooks:\n  - entry: 'python3 .claude/tools/guard.py'\n    id: 'guard'\n"
        )
        self.commit("cfg/pre-commit-lint.yml", hooks, "Wire a guard")
        git(self.repo, "update-ref", "refs/remotes/origin/main", "HEAD")
        self.advance_base(".claude/tools/guard.py", "print('v2')\n")
        drift = rd.gate("main", self.out, fetch=False)["base_drift"]
        self.assertEqual(drift["lint_config"], [".claude/tools/guard.py"])
        self.assertFalse(drift["disjoint"])

    def test_a_generation_input_on_BOTH_sides_blocks(self):
        self.advance_base(
            "programs/dropset/src/lib.rs",
            "fn lib() {}\n",
            branch_rel="programs/dropset/src/swap.rs",
        )
        v = rd.gate("main", self.out, fetch=False)
        self.assertFalse(v["ready"])
        self.assertTrue(v["base_drift"]["generation_input"])
        self.assertIn("generation input", " ".join(v["blockers"]))

    def test_a_generation_input_on_the_base_side_only_is_disjoint(self):
        # The branch touches no input, so the merged tree's artifacts are the
        # base's own, already regenerated there.
        self.advance_base("programs/dropset/src/lib.rs", "fn lib() {}\n")
        v = rd.gate("main", self.out, fetch=False)
        self.assertTrue(v["ready"], v["blockers"])
        self.assertFalse(v["base_drift"]["generation_input"])

    def test_a_test_only_program_base_delta_is_not_a_generation_input(self):
        # The PR 590 false blocker: the base's only `programs/**` file was an
        # integration test, which the IDL build never reads.
        self.advance_base(
            "programs/dropset/tests/withdraw.rs",
            "fn t() {}\n",
            branch_rel="programs/dropset/src/swap.rs",
        )
        v = rd.gate("main", self.out, fetch=False)
        self.assertFalse(v["base_drift"]["generation_input"])
        self.assertNotIn("generation input", " ".join(v["blockers"]))

    def test_a_branch_rename_of_a_file_the_base_edits_is_an_overlap(self):
        # The numstat inventory keeps only a rename's destination, so the overlap
        # must come from a --no-renames listing or a rename/modify collision
        # reads as disjoint.
        self.commit("old.rs", "fn shared() {}\n" * 20, "Seed the file")
        git(self.repo, "update-ref", "refs/remotes/origin/main", "HEAD")
        git(self.repo, "mv", "old.rs", "new.rs")
        git(self.repo, "commit", "-q", "-m", "Rename on the branch")
        git(self.repo, "checkout", "-q", "-b", "side", "HEAD~1")
        self.commit("old.rs", "fn shared() {}\n" * 19 + "fn edited() {}\n", "Edit")
        git(self.repo, "update-ref", "refs/remotes/origin/main", "HEAD")
        git(self.repo, "checkout", "-q", "main")
        v = rd.gate("main", self.out, fetch=False)
        self.assertEqual(v["base_drift"]["overlap"], ["old.rs"])
        self.assertFalse(v["ready"])

    def test_a_base_adding_a_reader_of_a_branch_file_blocks(self):
        # Disjoint by files, but the base's new test reads what the branch edits:
        # the HEAD-tree fixture scan cannot see a reader HEAD does not have.
        self.commit("tui/Cargo.toml", "[package]\nname = 'tui'\n", "Crate")
        self.commit("frontend/roster.json", "[]\n", "Roster")
        git(self.repo, "update-ref", "refs/remotes/origin/main", "HEAD")
        self.advance_base(
            "tui/tests/roster.rs",
            'const R: &str = include_str!("../../frontend/roster.json");\n',
            branch_rel="frontend/roster.json",
        )
        v = rd.gate("main", self.out, fetch=False)
        self.assertEqual(v["base_drift"]["overlap"], [])
        self.assertEqual(v["base_drift"]["fixture_readers"], ["frontend/roster.json"])
        self.assertFalse(v["ready"])
        self.assertIn("frontend/roster.json", " ".join(v["blockers"]))

    def test_a_runtime_reader_in_a_crate_only_the_base_has_is_resolved_there(self):
        # The composed form resolves against the crate root, and that crate's
        # manifest exists only at the base ref — so the manifest probe must read
        # the base tree, not the working tree, or the reader resolves wrongly.
        self.commit("frontend/roster.json", "[]\n", "Roster")
        git(self.repo, "update-ref", "refs/remotes/origin/main", "HEAD")
        self.commit("frontend/roster.json", "[1]\n", "Branch edit")
        git(self.repo, "checkout", "-q", "-b", "side", "HEAD~1")
        self.commit("ledger/Cargo.toml", "[package]\nname = 'n'\n", "Crate")
        self.commit(
            "ledger/tests/r.rs",
            'concat!(env!("CARGO_MANIFEST_DIR"), "/../frontend/roster.json")\n',
            "Reader",
        )
        git(self.repo, "update-ref", "refs/remotes/origin/main", "HEAD")
        git(self.repo, "checkout", "-q", "main")
        self.assertFalse((self.repo / "ledger").exists())
        v = rd.gate("main", self.out, fetch=False)
        self.assertEqual(v["base_drift"]["fixture_readers"], ["frontend/roster.json"])
        self.assertFalse(v["ready"])

    def test_a_fresh_base_reports_no_drift(self):
        self.commit("a.rs", "fn a() {}\n", "Branch work")
        self.assertIsNone(rd.gate("main", self.out, fetch=False)["base_drift"])

    def test_generated_families_are_excluded_from_the_diff(self):
        self.commit("sdk/rs/src/generated/big.rs", "// generated\n" * 50, "Regenerate")
        v = rd.gate("main", self.out, fetch=False)
        self.assertEqual(v["diff_lines"], 0)
        # --numstat is unfiltered, so the file is still reported as changed.
        self.assertEqual(
            [f["path"] for f in v["files"]], ["sdk/rs/src/generated/big.rs"]
        )

    def test_docs_only_diff_skips_both_gate_families(self):
        self.commit("docs/conventions/x.md", "# x\n", "Doc tweak")
        v = rd.gate("main", self.out, fetch=False)
        self.assertTrue(v["ready"])
        self.assertFalse(v["runs_rust_suites"])
        self.assertFalse(v["runs_artifact_gates"])

    def test_program_diff_runs_both_gate_families(self):
        self.commit("programs/dropset/src/swap.rs", "fn swap() {}\n", "Program")
        v = rd.gate("main", self.out, fetch=False)
        self.assertTrue(v["runs_rust_suites"])
        self.assertTrue(v["runs_artifact_gates"])

    def test_tui_diff_runs_suites_but_not_artifact_gates(self):
        # tui/ is outside the CI code filter, but generates no artifact.
        self.commit("tui/src/ui.rs", "fn ui() {}\n", "TUI")
        v = rd.gate("main", self.out, fetch=False)
        self.assertTrue(v["runs_rust_suites"])
        self.assertFalse(v["runs_artifact_gates"])

    def test_one_foreign_path_is_enough_to_run_the_suites(self):
        self.commit("docs/a.md", "# a\n", "Doc")
        self.commit("tui/src/ui.rs", "fn ui() {}\n", "TUI")
        v = rd.gate("main", self.out, fetch=False)
        self.assertTrue(v["runs_rust_suites"])

    def test_cli_prints_json_and_signals_readiness_by_exit_code(self):
        self.commit("tui/src/ui.rs", "fn ui() {}\n", "TUI")
        buf = io.StringIO()
        with redirect_stdout(buf):
            code = rd.run(
                [
                    "review_diff.py",
                    "--base",
                    "main",
                    "--out",
                    str(self.out),
                    "--no-fetch",
                ]
            )
        parsed = json.loads(buf.getvalue())
        self.assertEqual(code, 0)
        self.assertTrue(parsed["ready"])
        self.assertEqual(parsed["diff_path"], str(self.out))

    def test_cli_exits_non_zero_when_not_ready(self):
        buf = io.StringIO()
        with redirect_stdout(buf):
            code = rd.run(
                [
                    "review_diff.py",
                    "--base",
                    "main",
                    "--out",
                    str(self.out),
                    "--no-fetch",
                ]
            )
        self.assertEqual(code, 1)
        self.assertFalse(json.loads(buf.getvalue())["ready"])

    def test_missing_base_ref_errors(self):
        with self.assertRaises(rd.ReviewDiffError):
            rd.gate("no-such-base", self.out, fetch=False)

    def test_the_captured_diff_records_its_fingerprint(self):
        self.commit("tui/src/ui.rs", "fn ui() {}\n", "TUI")
        v = rd.gate("main", self.out, fetch=False)
        first = self.out.read_text(encoding="utf-8").splitlines()[0]
        self.assertEqual(
            first, f"# review-diff fingerprint={v['fingerprint']} head={v['head']}"
        )
        self.assertEqual(rd.read_diff_fingerprint(self.out), v["fingerprint"])
        # The header is not counted: diff_lines is the diff's own body.
        self.assertEqual(v["diff_lines"], rd.count_lines(self.out) - 1)

    def test_an_empty_diff_stays_an_empty_file(self):
        self.commit("Cargo.lock", "lock\n", "Lock only")
        v = rd.gate("main", self.out, fetch=False)
        self.assertTrue(v["diff_empty"])
        self.assertEqual(self.out.read_text(encoding="utf-8"), "")

    def test_the_verdict_carries_the_tier_lenses_and_gates(self):
        self.commit(".claude/tools/x.py", "def f():\n    return 1\n", "Tool")
        v = rd.gate("main", self.out, fetch=False)
        self.assertIn(v["tier"]["name"], rd.review_tier.TIER_LENSES)
        names = [entry["lens"] for entry in v["lenses"]]
        self.assertEqual(names[-1], "cross-check")
        self.assertEqual(
            set(v["gates"]), {"security", "freshness", "new_tree", "prose_heavy"}
        )
        self.assertEqual(v["generated_share"], 0.0)
        self.assertIsNone(v["subdivide"])
        self.assertEqual(v["integrity"]["count"], 0)

    def test_a_new_top_level_tree_fires_the_freshness_lenses(self):
        self.commit("vault/src/lib.rs", "pub fn f() {}\n", "New tree")
        v = rd.gate("main", self.out, fetch=False)
        self.assertEqual(v["gates"]["new_tree"]["path"], "vault/src/lib.rs")
        names = [entry["lens"] for entry in v["lenses"]]
        self.assertIn("doc-freshness", names)

    def test_generated_share_reads_the_excluded_families(self):
        self.commit("Cargo.lock", "a\nb\nc\n", "Lock")
        self.commit("tui/src/ui.rs", "fn ui() {}\n", "TUI")
        v = rd.gate("main", self.out, fetch=False)
        self.assertEqual(v["generated_share"], 0.75)

    def test_a_new_rust_files_trailing_test_module_counts_as_test(self):
        # Folded lever: a new file is one hunk from line 1, so a start-line
        # rule never saw its `#[cfg(test)]` tail.
        self.commit(
            "tui/src/keys.rs",
            "pub fn k() -> u8 {\n    1\n}\n\n#[cfg(test)]\nmod tests {\n"
            "    #[test]\n    fn k_is_one() {\n        assert_eq!(super::k(), 1);\n"
            "    }\n}\n",
            "Keys",
        )
        v = rd.gate("main", self.out, fetch=False)
        self.assertEqual(v["test_shape"]["hunks"], 1)

    def _cli(self, *extra):
        argv = ["review_diff.py", "--base", "main", "--out", str(self.out)]
        buf = io.StringIO()
        with redirect_stdout(buf):
            code = rd.run([*argv, "--no-fetch", *extra])
        return code, json.loads(buf.getvalue())

    def test_paths_only_prints_just_the_landing_fields(self):
        self.commit("tui/src/ui.rs", "fn ui() {}\n", "TUI")
        code, parsed = self._cli("--paths-only")
        self.assertEqual(code, 0)
        self.assertEqual(set(parsed), set(rd.PATHS_FIELDS))
        self.assertTrue(Path(parsed["diff_path"]).exists())

    def test_a_stale_base_prints_only_the_gate_fields(self):
        # Folded levers: the inventory of an interacting stale base lists the
        # base's own commits, and the next step is always a rebase.
        self.advance_base("a.rs", "fn landed() {}\n")
        code, parsed = self._cli("--overlap")
        self.assertEqual(code, 1)
        self.assertTrue(parsed["stale"])
        for field in ("files", "crates", "tier", "lenses", "overlapping_prs"):
            self.assertNotIn(field, parsed)

    def test_a_disjoint_stale_base_keeps_the_full_verdict(self):
        # The review proceeds on a disjoint drift, so it needs its tier.
        self.advance_base("landed.rs", "fn landed() {}\n")
        code, parsed = self._cli()
        self.assertEqual(code, 0)
        self.assertFalse(parsed["stale"])
        self.assertIn("tier", parsed)

    def _spawn(self, *extra):
        return self._cli("--spawn-check", *extra)

    def _write(self, name, text="x\n"):
        path = self.root / name
        path.write_text(text, encoding="utf-8")
        return str(path)

    def test_the_spawn_check_passes_with_every_input_in_place(self):
        self.commit("tui/src/ui.rs", "fn ui() {}\n", "TUI")
        rd.gate("main", self.out, fetch=False)
        code, parsed = self._spawn(
            "--brief", self._write("brief.md"), "--facts", self._write("facts.md")
        )
        self.assertEqual(code, 0, parsed)
        self.assertEqual(parsed, {"spawn_ok": True, "missing": []})

    def test_the_spawn_check_names_an_empty_brief_and_a_missing_facts_file(self):
        self.commit("tui/src/ui.rs", "fn ui() {}\n", "TUI")
        rd.gate("main", self.out, fetch=False)
        brief = self._write("brief.md", "")
        code, parsed = self._spawn(
            "--brief", brief, "--facts", str(self.root / "absent.md")
        )
        self.assertEqual(code, 1)
        joined = "\n".join(parsed["missing"])
        self.assertIn(f"brief {brief}", joined)
        self.assertIn("facts", joined)

    def test_the_spawn_check_refuses_a_diff_from_another_fingerprint(self):
        self.commit("tui/src/ui.rs", "fn ui() {}\n", "TUI")
        rd.gate("main", self.out, fetch=False)
        self.commit("tui/src/ui.rs", "fn ui() { draw(); }\n", "Amend")
        code, parsed = self._spawn(
            "--brief", self._write("brief.md"), "--facts", self._write("facts.md")
        )
        self.assertEqual(code, 1)
        self.assertIn("captured at fingerprint", "\n".join(parsed["missing"]))

    def _verdict(self, **over):
        v = {"ready": True, "blockers": [], "fingerprint": "f" * 64}
        v.update(over)
        return v

    def test_the_spawn_check_fails_closed_without_a_fingerprint(self):
        # Two `None`s matching would pass any file without a header.
        self.out.write_text("diff --git a/x b/x\n", encoding="utf-8")
        result = rd.spawn_check(
            self._verdict(fingerprint=None),
            self.out,
            [self._write("b.md")],
            self._write("f.md"),
        )
        self.assertFalse(result["spawn_ok"])
        self.assertIn("could not be computed", "\n".join(result["missing"]))

    def test_the_spawn_check_refuses_a_diff_without_a_header(self):
        self.out.write_text("diff --git a/x b/x\n", encoding="utf-8")
        result = rd.spawn_check(
            self._verdict(), self.out, [self._write("b.md")], self._write("f.md")
        )
        self.assertIn("no review-diff header", "\n".join(result["missing"]))

    def test_the_spawn_check_tells_a_subdivision_from_the_whole_diff(self):
        self.out.write_text(
            rd.diff_header("f" * 64, "h", ["tui/**"]) + "x\n", encoding="utf-8"
        )
        args = (self.out, [self._write("b.md")], self._write("f.md"))
        whole = rd.spawn_check(self._verdict(), *args)
        self.assertIn("scoped to tui/**", "\n".join(whole["missing"]))
        self.assertTrue(
            rd.spawn_check(self._verdict(), *args, only=["tui/**"])["spawn_ok"]
        )

    def test_the_spawn_check_names_each_unnamed_input_and_an_unready_verdict(self):
        self.out.write_text(rd.diff_header("f" * 64, "h") + "x\n", encoding="utf-8")
        result = rd.spawn_check(
            self._verdict(ready=False, blockers=["stale"]), self.out, [], None
        )
        joined = "\n".join(result["missing"])
        for needle in ("verdict not ready: stale", "no --brief", "no --facts"):
            self.assertIn(needle, joined)

    def test_a_bare_header_prefix_reads_as_no_header(self):
        self.out.write_text(rd.DIFF_HEADER_PREFIX + "\n", encoding="utf-8")
        self.assertIsNone(rd.read_diff_header(self.out))

    def test_the_spawn_check_never_rewrites_the_diff(self):
        self.commit("tui/src/ui.rs", "fn ui() {}\n", "TUI")
        self.out.write_text("the diff the lenses read\n", encoding="utf-8")
        self._spawn("--brief", self._write("b.md"), "--facts", self._write("f.md"))
        self.assertEqual(
            self.out.read_text(encoding="utf-8"), "the diff the lenses read\n"
        )

    def test_cli_print_grep_excludes_needs_no_out(self):
        """It is a pure query about the exclude lists — no repo state, no git."""
        buf = io.StringIO()
        with redirect_stdout(buf):
            code = rd.run(["review_diff.py", "--print-grep-excludes"])
        self.assertEqual(code, 0)
        parsed = json.loads(buf.getvalue())
        self.assertIn("generated", parsed["exclude_dirs"])
        self.assertIn("--exclude-dir=target", parsed["grep_args"])

    def test_gate_only_keeps_the_verdict_and_drops_the_inventory(self):
        self.commit("tui/src/ui.rs", "fn ui() {}\n", "TUI")
        buf = io.StringIO()
        with redirect_stdout(buf):
            code = rd.run(
                [
                    "review_diff.py",
                    "--base",
                    "main",
                    "--out",
                    str(self.out),
                    "--no-fetch",
                    "--gate-only",
                ]
            )
        self.assertEqual(code, 0)
        parsed = json.loads(buf.getvalue())
        # The fields a mid-review re-check consumes.
        for field in ("base_fresh", "ready", "blockers", "base_ahead", "diff_empty"):
            self.assertIn(field, parsed)
        # The inventory, which is unbounded in the branch's size.
        for field in ("files", "commits", "diff_path", "diff_lines", "slices"):
            self.assertNotIn(field, parsed)

    def _only_run(self, *extra):
        self.commit("tui/src/ui.rs", "fn ui() {}\n", "TUI")
        argv = ["review_diff.py", "--base", "main", "--out", str(self.out)]
        buf = io.StringIO()
        with redirect_stdout(buf):
            code = rd.run([*argv, "--no-fetch", "--only", "tui/**", *extra])
        return code, json.loads(buf.getvalue())

    def test_an_only_run_prints_the_scoped_summary(self):
        code, parsed = self._only_run()
        self.assertEqual(code, 0)
        self.assertEqual(set(parsed), set(rd.ONLY_FIELDS))
        self.assertEqual([f["path"] for f in parsed["files"]], ["tui/src/ui.rs"])

    def test_full_restores_the_whole_verdict_on_an_only_run(self):
        _, parsed = self._only_run("--full")
        for field in ("targets", "crates", "added_shape", "base_fresh"):
            self.assertIn(field, parsed)

    def test_gate_only_still_gates_and_still_sets_the_exit_status(self):
        # The narrowing is a projection of the answer, not a cheaper way of
        # reaching one: an unready verdict must still exit non-zero.
        buf = io.StringIO()
        with redirect_stdout(buf):
            code = rd.run(
                [
                    "review_diff.py",
                    "--base",
                    "main",
                    "--out",
                    str(self.out),
                    "--no-fetch",
                    "--gate-only",
                ]
            )
        self.assertEqual(code, 1)
        parsed = json.loads(buf.getvalue())
        self.assertFalse(parsed["ready"])
        self.assertTrue(parsed["blockers"])

    def test_gate_only_never_touches_the_out_file(self):
        # The shared diff is what the lenses and the cross-check read. A probe
        # that rewrote it against a moved base handed the cross-check a corrupt
        # input, so the probe leaves it byte-for-byte alone.
        self.commit("tui/src/ui.rs", "fn ui() {}\n", "TUI")
        self.out.write_text("the diff the lenses read\n", encoding="utf-8")
        with redirect_stdout(io.StringIO()):
            rd.run(
                [
                    "review_diff.py",
                    "--base",
                    "main",
                    "--out",
                    str(self.out),
                    "--no-fetch",
                    "--gate-only",
                ]
            )
        self.assertEqual(
            self.out.read_text(encoding="utf-8"), "the diff the lenses read\n"
        )

    def test_gate_only_runs_without_an_out_path(self):
        self.commit("tui/src/ui.rs", "fn ui() {}\n", "TUI")
        buf = io.StringIO()
        with redirect_stdout(buf):
            code = rd.run(
                ["review_diff.py", "--base", "main", "--no-fetch", "--gate-only"]
            )
        self.assertEqual(code, 0)
        parsed = json.loads(buf.getvalue())
        self.assertTrue(parsed["ready"])
        # The gating still saw a real diff, not an empty stand-in.
        self.assertFalse(parsed["diff_empty"])

    def test_a_full_run_without_out_writes_to_the_worktree_scratch(self):
        # Not /tmp, which a multi-day park can clear before the resume. The
        # fixture repo is a base checkout, so the run goes from a linked
        # worktree of it.
        self.commit("tui/src/ui.rs", "fn ui() {}\n", "TUI")
        linked = self.root / "linked"
        subprocess.run(
            ["git", "worktree", "add", "-q", "-b", "linked", str(linked)],
            cwd=self.repo,
            check=True,
            capture_output=True,
        )
        os.chdir(linked)
        with redirect_stdout(io.StringIO()):
            code = rd.run(["review_diff.py", "--base", "main", "--no-fetch"])
        self.assertEqual(code, 0)
        written = linked.resolve() / ".claude" / "scratch" / "review-diff.txt"
        self.assertIn("tui/src/ui.rs", written.read_text(encoding="utf-8"))

    def test_a_base_checkout_run_without_out_or_a_key_is_refused(self):
        # Concurrent base-checkout sessions would share one default file.
        self.commit("tui/src/ui.rs", "fn ui() {}\n", "TUI")
        with mock.patch.dict(os.environ, {"CLAUDE_SESSION_ID": ""}):
            with self.assertRaisesRegex(rd.ReviewDiffError, "base checkout"):
                rd.run(["review_diff.py", "--base", "main", "--no-fetch"])

    def test_a_keyed_base_checkout_run_writes_to_its_session_scratch(self):
        self.commit("tui/src/ui.rs", "fn ui() {}\n", "TUI")
        with mock.patch.dict(os.environ, {"CLAUDE_SESSION_ID": "sid-rd"}):
            with redirect_stdout(io.StringIO()):
                rd.run(["review_diff.py", "--base", "main", "--no-fetch"])
        written = Path.cwd() / ".claude" / "scratch" / "sid-rd" / "review-diff.txt"
        self.assertTrue(written.is_file())

    def targets_by_name(self, verdict):
        return {t["target"]: t for t in verdict["targets"]}

    def test_an_asm_relayout_resolves_the_parity_target(self):
        # The relayout whose green `make test` was vacuous: asm_parity skipped
        # without the oracle, and nothing said to run the target that builds it.
        self.commit("programs/dropset/src/asm/entrypoint.s", "mov r0, 0\n", "Asm")
        targets = self.targets_by_name(rd.gate("main", self.out, fetch=False))
        self.assertTrue(targets["make test"]["run"])
        self.assertTrue(targets["make test-parity"]["run"])
        self.assertIn("entrypoint.s", targets["make test-parity"]["reason"])
        self.assertFalse(targets["make test-postgres"]["run"])

    #: A Makefile selecting one crate, and that crate's manifest.
    POSTGRES_MAKEFILE = (
        "POSTGRES_TEST_CRATES := dropset-node\n\n"
        "test-postgres:\n"
        "\tcargo nextest run --run-ignored all -p $(POSTGRES_TEST_CRATES)\n"
    )
    NODE_MANIFEST = '[package]\nname = "dropset-node"\nversion = "0.1.0"\n'
    IGNORED = '#[test]\n#[ignore = "requires a Docker daemon"]\nfn store() {}\n'

    def seed_postgres_selection(self, extra=()):
        """Put the selection, and any ``(path, text)`` in ``extra``, on main."""
        for rel, text in (
            ("Makefile", self.POSTGRES_MAKEFILE),
            ("node/Cargo.toml", self.NODE_MANIFEST),
            *extra,
        ):
            target = self.repo / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(text, encoding="utf-8")
            git(self.repo, "add", rel)
        git(self.repo, "commit", "-q", "-m", "Selection")
        git(self.repo, "update-ref", "refs/remotes/origin/main", "HEAD")

    def assert_postgres_resolved(self, path):
        v = rd.gate("main", self.out, fetch=False)
        self.assertTrue(v["ignored_test_changed"])
        target = self.targets_by_name(v)["make test-postgres"]
        self.assertTrue(target["run"])
        self.assertIn(path, target["reason"])

    def test_an_added_ignored_test_file_resolves_the_postgres_target(self):
        # The miss: a new file of Docker-gated tests in a selected crate.
        self.seed_postgres_selection()
        self.commit("node/src/db/tests/container.rs", self.IGNORED, "Add")
        self.assert_postgres_resolved("node/src/db/tests/container.rs")

    def test_a_first_ignored_test_in_a_modified_file_resolves_it(self):
        self.seed_postgres_selection(
            [("node/src/db/mod.rs", "#[test]\nfn plain() {}\n")]
        )
        self.commit(
            "node/src/db/mod.rs", "#[test]\nfn plain() {}\n" + self.IGNORED, "Gate"
        )
        self.assert_postgres_resolved("node/src/db/mod.rs")

    def test_the_ignored_test_check_reads_from_the_root_in_a_subdirectory(self):
        # Paths are repo-relative, so a cwd-relative read would miss them all.
        self.seed_postgres_selection()
        self.commit("node/src/db/tests/container.rs", self.IGNORED, "Add")
        os.chdir(self.repo / "node")
        self.assertEqual(
            rd.ignored_test_files(["node/src/db/tests/container.rs"]),
            ["node/src/db/tests/container.rs"],
        )

    def test_an_ignored_test_outside_the_selection_resolves_nothing(self):
        self.seed_postgres_selection()
        self.commit("feeds/tests/store.rs", self.IGNORED, "Unselected")
        v = rd.gate("main", self.out, fetch=False)
        self.assertFalse(v["ignored_test_changed"])
        self.assertFalse(self.targets_by_name(v)["make test-postgres"]["run"])

    def test_an_empty_postgres_selection_resolves_nothing(self):
        # An empty selection reaches no ignored test.
        self.commit(
            "feeds/tests/store.rs",
            '#[test]\n#[ignore = "needs docker"]\nfn store() {}\n',
            "Ignored test",
        )
        v = rd.gate("main", self.out, fetch=False)
        self.assertFalse(v["ignored_test_changed"])
        self.assertFalse(self.targets_by_name(v)["make test-postgres"]["run"])

    def test_a_tools_change_skips_rust_and_runs_tools_tests(self):
        self.commit(".claude/tools/x.py", "x = 1\n", "Tool")
        v = rd.gate("main", self.out, fetch=False)
        targets = self.targets_by_name(v)
        self.assertTrue(v["runs_tools_tests"])
        self.assertTrue(targets["make tools-tests"]["run"])
        self.assertFalse(targets["make test"]["run"])
        self.assertIn("code filter", targets["make test"]["reason"])

    def test_an_interacting_stale_base_withholds_the_targets(self):
        # Suites launched before the rebase build a tree that will not merge,
        # so there is no list to launch them from until the rebase is done.
        self.advance_base("a.rs", "fn landed() {}\n")
        v = rd.gate("main", self.out, fetch=False)
        self.assertFalse(v["ready"])
        self.assertIsNone(v["targets"])

    def test_a_disjoint_stale_base_still_resolves_the_targets(self):
        self.advance_base("landed.rs", "fn landed() {}\n")
        self.assertIsNotNone(rd.gate("main", self.out, fetch=False)["targets"])

    def test_an_unverified_base_withholds_the_targets(self):
        self.commit("tui/src/ui.rs", "fn ui() {}\n", "TUI")
        self.assertIsNone(rd.gate("main", self.out, fetch=True)["targets"])


class GateOnlyProjectionTests(unittest.TestCase):
    """`gate_only` as a pure projection, independent of any repo."""

    def test_it_selects_exactly_the_named_fields(self):
        verdict = {k: k for k in rd.GATE_ONLY_FIELDS}
        verdict.update({"files": ["a"], "commits": ["b"], "slices": {}})
        self.assertEqual(set(rd.gate_only(verdict)), set(rd.GATE_ONLY_FIELDS))

    def test_a_missing_optional_field_is_skipped_not_faked(self):
        # `slices` is absent without --split, and `fetch_error` on the happy
        # path; projecting a `None` for either would read as a real value.
        self.assertEqual(rd.gate_only({"ready": True}), {"ready": True})

    def test_the_projection_never_invents_a_value(self):
        self.assertEqual(rd.gate_only({}), {})

    def test_the_resolved_targets_survive_the_projection(self):
        # Step 11 reads its suites from the --gate-only re-check.
        verdict = {
            "targets": [{"target": "make test", "run": True, "reason": "r"}],
            "ignored_test_changed": True,
            "runs_tools_tests": False,
            "files": ["a"],
        }
        self.assertEqual(
            rd.gate_only(verdict),
            {
                k: verdict[k]
                for k in ("targets", "ignored_test_changed", "runs_tools_tests")
            },
        )


class ResolveTargetsTests(unittest.TestCase):
    """`resolve_targets` and `ignored_test_files` as pure functions."""

    def resolve(self, **overrides):
        args = {
            "runs_rust_suites": True,
            "rust_reachable": True,
            "rust_fixture_hits": [],
            "parity_hits": [],
            "ignored_hits": [],
            "tools_hits": [],
        }
        args.update(overrides)
        return {t["target"]: t for t in rd.resolve_targets(**args)}

    def test_make_test_comes_first(self):
        order = [t["target"] for t in rd.resolve_targets(True, True, [], [], [], [])]
        self.assertEqual(order[:2], ["make test", "make test-no-teardown"])

    def test_every_entry_carries_a_reason(self):
        for target in self.resolve(runs_rust_suites=False).values():
            self.assertTrue(target["reason"], target)

    def test_unreachable_rust_skips_both_rust_targets(self):
        targets = self.resolve(rust_reachable=False)
        for name in ("make test", "make test-no-teardown"):
            self.assertFalse(targets[name]["run"])
            self.assertIn("cargo build consumes", targets[name]["reason"])

    def test_a_fixture_hit_overrides_the_path_filter(self):
        targets = self.resolve(
            runs_rust_suites=False,
            rust_reachable=False,
            rust_fixture_hits=["docs/fixture.json"],
        )
        self.assertTrue(targets["make test"]["run"])
        self.assertIn("docs/fixture.json", targets["make test"]["reason"])

    def test_a_reason_names_a_bounded_number_of_paths(self):
        hits = [f".claude/tools/t{i}.py" for i in range(10)]
        reason = self.resolve(tools_hits=hits)["make tools-tests"]["reason"]
        self.assertIn("t2.py and 7 more", reason)
        self.assertNotIn("t3.py", reason)

    def test_the_sdk_suite_always_runs(self):
        targets = self.resolve(runs_rust_suites=False, rust_reachable=False)
        self.assertTrue(targets["pnpm --filter @dropset/sdk test"]["run"])

    def test_ignored_test_files_keys_on_the_file_not_the_line(self):
        ignored = "#[test]\n#[ignore]\nfn a() {}\n"
        files = {
            "feeds/tests/a.rs": ignored,
            "feeds/tests/b.rs": "#[test]\nfn b() {}\n",
            "feeds/c.py": "# #[ignore]\n",
            "feeds/tests/gone.rs": None,
            # Ignored tests no CI job selects: test-postgres would not run them.
            "tui/src/e2e.rs": ignored,
            "market-data/tests/oanda_direction.rs": ignored,
        }
        roots = ("feeds/**", "market-data/**")
        excludes = ("market-data/tests/oanda_direction.rs",)
        with mock.patch.object(rd, "POSTGRES_TEST_EXCLUDES", excludes):
            self.assertEqual(
                rd.ignored_test_files(files, read=files.get, roots=roots),
                ["feeds/tests/a.rs"],
            )

    def test_the_postgres_roots_come_from_the_makefile_and_manifests(self):
        # Derived, never mirrored: the crate dir is found by its package name,
        # a manifest's `[[bin]]` name does not count, and an unknown name in
        # the list selects nothing.
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            files = {
                "Makefile": "POSTGRES_TEST_CRATES := dropset-node ghost # c\n",
                "node/Cargo.toml": '[package]\nname = "dropset-node"\n',
                "tui/Cargo.toml": (
                    '[[bin]]\nname = "dropset-node"\n[package]\nname = "tui"\n'
                ),
            }
            for rel, text in files.items():
                (root / rel).parent.mkdir(parents=True, exist_ok=True)
                (root / rel).write_text(text, encoding="utf-8")
            listing = "\0".join(p for p in files if p.endswith("Cargo.toml"))
            with mock.patch.object(rd, "_git", return_value=listing):
                self.assertEqual(rd.postgres_test_roots(root), ("node/**",))
            (root / "Makefile").write_text("all:\n", encoding="utf-8")
            self.assertEqual(rd.postgres_test_roots(root), ())

    def test_a_crate_at_the_repo_root_selects_every_file(self):
        # `matches_any` reads a bare `**` literally, so it would select nothing.
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "Makefile").write_text(
                "POSTGRES_TEST_CRATES := top\n", encoding="utf-8"
            )
            (root / "Cargo.toml").write_text(
                '[package]\nname = "top"\n', encoding="utf-8"
            )
            with mock.patch.object(rd, "_git", return_value="Cargo.toml"):
                roots = rd.postgres_test_roots(root)
        self.assertEqual(roots, (rd.EVERY_PATH,))
        files = {"src/db.rs": "#[test]\n#[ignore]\nfn a() {}\n"}
        self.assertEqual(
            rd.ignored_test_files(files, read=files.get, roots=roots), ["src/db.rs"]
        )

    def test_every_asm_offset_input_resolves_the_parity_target(self):
        for path in (
            "programs/dropset/src/asm/entrypoint.s",
            "programs/dropset/src/asm_offsets.rs",
            "programs/dropset/src/state/market/layout.rs",
        ):
            with self.subTest(path=path):
                self.assertTrue(rd.matches_any(path, rd.ASM_PARITY_INPUTS))

    def test_a_grafana_change_runs_the_tools_tests(self):
        self.assertTrue(
            rd.matches_any("market-data/grafana/dash.json", rd.TOOLS_TESTS_INPUTS)
        )

    def test_a_docs_only_change_runs_the_tools_tests_as_ci_does(self):
        # CI's remote tools class reaches every doc, markdown file and
        # `.claude/` path; the local list must not skip what CI will run.
        for path in (
            "docs/ci/README.md",
            "docs/conventions/shell-commands.md",
            "README.md",
            "CLAUDE.md",
            ".claude/skills/init-pr/SKILL.md",
            "cfg/dictionary.txt",
            "market-data/grafana/dash.json",
        ):
            with self.subTest(path=path):
                self.assertTrue(rd.reaches_tools_tests(path))

    def test_a_path_no_remote_class_claims_runs_the_tools_tests(self):
        # The reach action's `unclaimed` filter sends these to every class.
        for path in (
            "infra/aws/node.yml",
            "Makefile",
            ".github/workflows/lint.yml",
            "cfg/pre-commit-lint.yml",
        ):
            with self.subTest(path=path):
                self.assertTrue(rd.reaches_tools_tests(path))

    def test_a_rust_or_frontend_only_path_skips_the_tools_tests(self):
        for path in ("sdk/rs/src/lib.rs", "frontend/src/app.tsx", "decks/a.tsx"):
            with self.subTest(path=path):
                self.assertFalse(rd.reaches_tools_tests(path))


class RustTestRangeTests(unittest.TestCase):
    """Finding the inline `#[cfg(test)]` regions a category split cannot see."""

    def test_a_simple_test_module_is_found(self):
        text = "fn a() {}\n\n#[cfg(test)]\nmod tests {\n    fn t() {}\n}\n"
        self.assertEqual(rd.rust_test_ranges(text), [(3, 6)])

    def test_nesting_inside_the_module_does_not_close_it_early(self):
        text = (
            "#[cfg(test)]\nmod tests {\n    fn t() {\n        if x { y(); }\n    }\n}\n"
        )
        self.assertEqual(rd.rust_test_ranges(text), [(1, 6)])

    def test_a_brace_inside_a_string_literal_does_not_close_the_module(self):
        text = '#[cfg(test)]\nmod tests {\n    let s = "}";\n    fn t() {}\n}\n'
        self.assertEqual(rd.rust_test_ranges(text), [(1, 5)])

    def test_a_brace_inside_a_raw_string_does_not_close_the_module(self):
        # Raw strings are common in test fixtures, which is exactly where this
        # parser runs — a false close would send real source into the tests slice.
        text = '#[cfg(test)]\nmod tests {\n    let s = r#"}"#;\n    fn t() {}\n}\n'
        self.assertEqual(rd.rust_test_ranges(text), [(1, 5)])

    def test_a_brace_in_a_line_comment_is_ignored(self):
        text = "#[cfg(test)]\nmod tests {\n    // }\n    fn t() {}\n}\n"
        self.assertEqual(rd.rust_test_ranges(text), [(1, 5)])

    def test_several_regions_are_all_found(self):
        text = "#[cfg(test)]\nmod a {\n}\nfn mid() {}\n#[cfg(test)]\nmod b {\n}\n"
        self.assertEqual(rd.rust_test_ranges(text), [(1, 3), (5, 7)])

    def test_a_file_with_no_tests_yields_nothing(self):
        self.assertEqual(rd.rust_test_ranges("fn a() {}\n"), [])

    def test_a_braceless_cfg_test_item_does_not_swallow_the_next_item(self):
        # `#[cfg(test)] mod test_support;` has no block at all. Walking to "the
        # next {" swallowed whatever braced item followed, routing PRODUCTION
        # code into the tests slice. The repo contains this exact idiom.
        text = (
            "#[cfg(test)]\n"
            "mod test_support;\n"
            "\n"
            "pub fn production() {\n"
            "    real_work();\n"
            "}\n"
        )
        ranges = rd.rust_test_ranges(text)
        self.assertEqual(ranges, [(1, 2)])
        self.assertFalse(rd.review_tier._intersects((4, 4), ranges))

    def test_a_braceless_cfg_test_use_does_not_swallow_the_next_item(self):
        text = "#[cfg(test)]\nuse std::sync::Arc;\n\npub fn production() {\n}\n"
        ranges = rd.rust_test_ranges(text)
        self.assertFalse(rd.review_tier._intersects((4, 4), ranges))

    def test_a_trailing_comment_does_not_defeat_the_braceless_terminator(self):
        # `mod test_support; // helpers only` does not END with `;`, so the
        # terminator missed it and the walk ran on to the next `{` — swallowing
        # production code into the tests slice, the very failure the braceless
        # case above exists to prevent.
        text = (
            "#[cfg(test)]\n"
            "mod test_support; // helpers only\n"
            "\n"
            "pub fn production() {\n"
            "    real_work();\n"
            "}\n"
        )
        ranges = rd.rust_test_ranges(text)
        self.assertEqual(ranges, [(1, 2)])
        self.assertFalse(rd.review_tier._intersects((4, 4), ranges))

    def test_a_lifetime_does_not_close_the_range_early(self):
        # `&'static str` is a lifetime, not a char literal. Treating it as an
        # open literal made the scan skip the trailing `{`, so the range ended
        # an item early and the rest of the module went back to `source`.
        text = (
            "#[cfg(test)]\n"
            "mod tests {\n"
            "    fn helper() -> &'static str {\n"
            '        "x"\n'
            "    }\n"
            "\n"
            "    #[test]\n"
            "    fn later() {}\n"
            "}\n"
            "pub fn production() {}\n"
        )
        ranges = rd.rust_test_ranges(text)
        self.assertEqual(ranges, [(1, 9)])
        self.assertTrue(rd.review_tier._intersects((8, 8), ranges))
        self.assertFalse(rd.review_tier._intersects((10, 10), ranges))

    def test_a_where_clause_lifetime_bound_is_also_not_a_literal(self):
        text = "#[cfg(test)]\nmod tests {\n    fn f<T>() where T: 'static {\n    }\n}\n"
        self.assertEqual(rd.rust_test_ranges(text), [(1, 5)])

    def test_a_real_char_literal_is_still_skipped(self):
        text = "#[cfg(test)]\nmod tests {\n    let c = '}';\n    fn t() {}\n}\n"
        self.assertEqual(rd.rust_test_ranges(text), [(1, 5)])

    def test_an_escaped_char_literal_is_still_skipped(self):
        text = "#[cfg(test)]\nmod tests {\n    let c = '\\'';\n    fn t() {}\n}\n"
        self.assertEqual(rd.rust_test_ranges(text), [(1, 5)])

    def test_an_unbalanced_region_claims_to_end_of_file_rather_than_vanishing(self):
        # Losing a test region to the source slice is the failure being fixed,
        # so an unparsable tail errs toward `tests`.
        text = "#[cfg(test)]\nmod tests {\n    fn t() {}\n"
        self.assertEqual(rd.rust_test_ranges(text), [(1, 3)])


class RenderedHunksTests(unittest.TestCase):
    """A hunk inside a rendered skill region is flagged as shared."""

    SKILL = ".claude/skills/x/SKILL.md"
    # Lines: 1 heading, 2 blank, 3 begin, 4 blank, 5 shared, 6 blank, 7 end,
    # 8 blank, 9 own prose.
    POST = (
        "# x\n\n<!-- render:begin blk -->\n\nShared line.\n\n"
        "<!-- render:end blk -->\n\nOwn prose.\n"
    )

    def _diffs(self, path, header, *body):
        text = (
            f"diff --git a/{path} b/{path}\n--- a/{path}\n+++ b/{path}\n"
            + f"{header}\n"
            + "".join(f"{line}\n" for line in body)
        )
        return rd.review_tier.parse_diff(text)

    def _hunks(self, diffs, path=None):
        texts = {path or self.SKILL: self.POST}
        return rd.rendered_hunks(diffs, read=texts.get)

    def test_an_edit_inside_the_region_names_the_shared_source(self):
        diffs = self._diffs(
            self.SKILL, "@@ -4,3 +4,3 @@", " ", "-Old line.", "+Shared line.", " "
        )
        self.assertEqual(
            self._hunks(diffs),
            [{"path": self.SKILL, "source": ".claude/shared/blk.md", "lines": [4, 6]}],
        )

    def test_an_edit_outside_the_region_or_outside_a_skill_is_not_flagged(self):
        outside = self._diffs(
            self.SKILL, "@@ -8,2 +8,2 @@", " ", "-Old.", "+Own prose."
        )
        self.assertEqual(self._hunks(outside), [])
        other = "docs/notes.md"
        elsewhere = self._diffs(other, "@@ -5,1 +5,1 @@", "-Old.", "+Shared line.")
        self.assertEqual(self._hunks(elsewhere, path=other), [])

    def test_a_pure_deletion_inside_the_region_is_flagged_by_its_anchor(self):
        # Git anchors `+N,0` on the line before the removal: deleting the
        # first inner line anchors on the begin marker itself (line 3).
        for header, flagged in (
            ("@@ -4,1 +3,0 @@", 1),  # just after render:begin
            ("@@ -6,2 +5,0 @@", 1),  # mid-region
            ("@@ -8,1 +7,0 @@", 0),  # just after render:end
        ):
            with self.subTest(header=header):
                diffs = self._diffs(self.SKILL, header, "-Gone.")
                self.assertEqual(len(self._hunks(diffs)), flagged)

    def test_review_shape_carries_the_rendered_regions(self):
        sentinel = [{"path": self.SKILL, "source": "s", "lines": [1, 1]}]
        with tempfile.TemporaryDirectory() as tmp:
            diff = Path(tmp) / "d.txt"
            diff.write_text("", encoding="utf-8")
            with mock.patch.object(rd, "rendered_hunks", lambda diffs: sentinel):
                shape = rd.review_shape(
                    diff, [{"path": self.SKILL, "changes": 1}], 1, False, 0, None
                )
        self.assertIs(shape["rendered_regions"], sentinel)


class OverlappingPrsTests(unittest.TestCase):
    """In-flight overlap: reported, never blocking, and never in context."""

    ROWS = [
        {
            "number": 12,
            "title": "Other work",
            "headRefName": "eng-12",
            "files": [{"path": "src/lib.rs"}, {"path": "README.md"}],
        },
        {
            "number": 13,
            "title": "Unrelated",
            "headRefName": "eng-13",
            "files": [{"path": "docs/other.md"}],
        },
    ]

    def _run(self, paths, rows=None, branch="eng-99", entries=None):
        completed = subprocess.CompletedProcess(
            args=[],
            returncode=0,
            stdout=json.dumps(self.ROWS if rows is None else rows),
        )
        with (
            mock.patch.object(rd.subprocess, "run", return_value=completed),
            mock.patch.object(rd, "_git", return_value=branch),
            mock.patch.object(rd, "_queue_entries", return_value=entries or {}),
        ):
            return rd.overlapping_prs(paths)

    def test_the_queue_entry_decides_queued_over_auto_merge(self):
        rows = [{**self.ROWS[0], "autoMergeRequest": {"enabledAt": "x"}}, self.ROWS[1]]
        # Auto-merge set but no queue entry: still waiting on checks.
        self.assertFalse(
            self._run(["src/lib.rs"], rows, entries={12: False})["prs"][0]["queued"]
        )
        # An entry with no auto-merge request: queued.
        self.assertTrue(
            self._run(["src/lib.rs"], entries={12: True})["prs"][0]["queued"]
        )

    def test_queue_entries_reads_one_aliased_query(self):
        out = json.dumps(
            {
                "data": {
                    "repository": {
                        "p12": {"mergeQueueEntry": {"state": "QUEUED"}},
                        "p13": {"mergeQueueEntry": None},
                    }
                }
            }
        )
        done = subprocess.CompletedProcess(args=[], returncode=0, stdout=out)
        with mock.patch.object(rd.subprocess, "run", return_value=done) as run:
            self.assertEqual(rd._queue_entries([12, 13]), {12: True, 13: False})
        self.assertEqual(run.call_count, 1)

    def test_a_failed_queue_read_answers_nothing(self):
        done = subprocess.CompletedProcess(args=[], returncode=1, stdout="")
        with mock.patch.object(rd.subprocess, "run", return_value=done):
            self.assertEqual(rd._queue_entries([12]), {})
        self.assertEqual(rd._queue_entries([]), {})

    def test_an_intersecting_pr_is_reported_with_its_shared_files(self):
        result = self._run(["src/lib.rs"])
        self.assertTrue(result["checked"])
        self.assertEqual([p["number"] for p in result["prs"]], [12])
        self.assertEqual(result["prs"][0]["shared_files"], ["src/lib.rs"])

    def test_a_queued_pr_is_marked(self):
        rows = [{**self.ROWS[0], "autoMergeRequest": {"enabledAt": "x"}}, self.ROWS[1]]
        self.assertTrue(self._run(["src/lib.rs"], rows)["prs"][0]["queued"])
        self.assertFalse(self._run(["src/lib.rs"])["prs"][0]["queued"])

    def test_a_non_intersecting_pr_is_not_reported(self):
        result = self._run(["src/only_mine.rs"])
        self.assertEqual(result["prs"], [])

    def test_the_pr_for_this_branch_is_excluded(self):
        result = self._run(["src/lib.rs"], branch="eng-12")
        self.assertEqual(result["prs"], [])

    def test_results_are_ranked_by_how_much_they_overlap(self):
        result = self._run(["src/lib.rs", "README.md", "docs/other.md"])
        self.assertEqual([p["number"] for p in result["prs"]], [12, 13])

    def test_a_missing_gh_is_reported_not_raised(self):
        # Overlap is advisory, so an unavailable gh must not fail the gate.
        with mock.patch.object(rd.subprocess, "run", side_effect=OSError("no gh")):
            result = rd.overlapping_prs(["src/lib.rs"])
        self.assertFalse(result["checked"])
        self.assertIn("no gh", result["error"])
        self.assertEqual(result["prs"], [])

    def test_a_gh_failure_is_reported_not_raised(self):
        completed = subprocess.CompletedProcess(
            args=[], returncode=1, stdout="", stderr="not authenticated"
        )
        with mock.patch.object(rd.subprocess, "run", return_value=completed):
            result = rd.overlapping_prs(["src/lib.rs"])
        self.assertFalse(result["checked"])
        self.assertIn("not authenticated", result["error"])


class RustReachableTests(unittest.TestCase):
    """`rust_reachable` answers a different question from `runs_rust_suites`.

    The latter mirrors CI's path filter — will CI run the suites — and is
    fail-open. The former answers whether the diff can move the result, which is
    the only thing mirroring the suites locally buys.
    """

    def test_rust_sources_and_manifests_are_reachable(self):
        for path in (
            "programs/dropset/src/lib.rs",
            "feeds/Cargo.toml",
            "Cargo.lock",
            "rust-toolchain.toml",
            "programs/dropset/build.rs",
            "programs/dropset/src/asm/entry.s",
        ):
            with self.subTest(path=path):
                self.assertTrue(rd.rust_is_reachable([path]))

    def test_the_measured_misfire_is_not_reachable(self):
        # The case this exists for: a 45-file diff with zero Rust whose
        # `runs_rust_suites` read true only because `.dockerignore` is not on the
        # test workflow's exclude list. Both suites ran and could not have failed.
        paths = [".dockerignore", "Makefile", "docs/conventions/context-economy.md"]
        self.assertTrue(rd.touches_ci_code(paths))
        self.assertFalse(rd.rust_is_reachable(paths))

    def test_an_empty_diff_is_not_reachable(self):
        self.assertFalse(rd.rust_is_reachable([]))

    def test_DATA_inputs_a_rust_suite_reads_are_reachable(self):
        # The unsound-skip cases. Each of these moves a Rust suite's result while
        # touching no .rs file, so a source-only list would have licensed skipping
        # the one suite the diff could break.
        for path in (
            "market-data/migrations/0007_roster.sql",
            "sdk/conformance/vectors/price.json",
            ".cargo/config.toml",
            "clippy.toml",
        ):
            with self.subTest(path=path):
                self.assertTrue(rd.rust_is_reachable([path]))

    def test_a_migration_only_diff_is_reachable_even_though_it_is_not_rust(self):
        paths = ["market-data/migrations/0007_roster.sql"]
        self.assertTrue(rd.rust_is_reachable(paths))
        # And the docs-only sibling still is not, so the list did not go blunt.
        self.assertFalse(rd.rust_is_reachable(["docs/dashboards.md"]))

    def test_the_flag_rides_the_gate_only_projection(self):
        # A caller taking `--gate-only` must still be able to make the skip
        # decision, so the field has to survive the projection.
        self.assertIn("rust_reachable", rd.GATE_ONLY_FIELDS)


class ArtifactGateSourceOnlyTests(unittest.TestCase):
    """A docs-only change under a generation-input tree cannot stale the artifact.

    Firing the gate for one buys three multi-minute builds to confirm that
    nothing moved. The flag stays fail-open everywhere else.
    """

    #: A markdown file under `programs/**`, which IS a generation-input tree.
    DOCS_UNDER_INPUT = "programs/dropset/README.md"
    SOURCE_UNDER_INPUT = "programs/dropset/src/lib.rs"

    def test_the_fixture_really_is_a_generation_input_classified_as_docs(self):
        # Both halves have to hold or the test below proves nothing.
        self.assertTrue(rd.touches_generation_input([self.DOCS_UNDER_INPUT]))
        self.assertEqual(rd.slice_for(self.DOCS_UNDER_INPUT), "docs")

    # These four used to re-implement the narrowing INSIDE the test body and then
    # assert on their own local variable, which meant deleting the narrowing from
    # `gate()` — or applying it to the wrong flag — left every one of them
    # passing. They now go through `_gate_flags`, so they exercise the one
    # production line the change actually adds.

    def setUp(self):
        # A real throwaway repo, the same fixture shape `GateTests` uses. Asserting
        # on `gate()`'s own output over real git is what makes these tests capable
        # of failing — which the versions they replace were not.
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.repo = self.root / "repo"
        self.repo.mkdir()
        self.out = self.root / "review-diff.txt"

        git(self.repo, "init", "-q", "-b", "main")
        git(self.repo, "config", "user.email", "t@example.com")
        git(self.repo, "config", "user.name", "T")
        git(self.repo, "config", "commit.gpgsign", "false")
        (self.repo / "seed.txt").write_text("seed\n", encoding="utf-8")
        git(self.repo, "add", "seed.txt")
        git(self.repo, "commit", "-q", "-m", "Seed")
        git(self.repo, "update-ref", "refs/remotes/origin/main", "HEAD")

        self._cwd = Path.cwd()
        os.chdir(self.repo)

    def tearDown(self):
        os.chdir(self._cwd)
        self._tmp.cleanup()

    def _gate_flags(self, paths):
        """`gate()`'s emitted verdict for a branch that changed exactly ``paths``."""
        for rel in paths:
            target = self.repo / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text("x\n", encoding="utf-8")
            git(self.repo, "add", rel)
        git(self.repo, "commit", "-q", "-m", "Change")
        return rd.gate("main", self.out, fetch=False)

    def test_a_docs_only_generation_input_path_does_not_fire_the_gate(self):
        verdict = self._gate_flags([self.DOCS_UNDER_INPUT])
        self.assertFalse(verdict["runs_artifact_gates"])

    def test_a_source_change_under_the_same_tree_still_fires(self):
        # The load-bearing half: narrowing must not make the gate blind.
        verdict = self._gate_flags([self.SOURCE_UNDER_INPUT])
        self.assertTrue(verdict["runs_artifact_gates"])

    def test_a_mixed_diff_still_fires_on_its_source_half(self):
        verdict = self._gate_flags([self.DOCS_UNDER_INPUT, self.SOURCE_UNDER_INPUT])
        self.assertTrue(verdict["runs_artifact_gates"])

    def test_program_integration_tests_do_not_fire_the_gate(self):
        # The IDL build never compiles `programs/*/tests/**`, so a test-only
        # program change cannot stale an artifact.
        verdict = self._gate_flags(["programs/dropset/tests/swap.rs"])
        self.assertFalse(verdict["runs_artifact_gates"])

    def test_a_program_test_beside_a_source_change_still_fires(self):
        verdict = self._gate_flags(
            ["programs/dropset/tests/swap.rs", self.SOURCE_UNDER_INPUT]
        )
        self.assertTrue(verdict["runs_artifact_gates"])


class RustTestFixtureTests(unittest.TestCase):
    """The fixture scan, over a throwaway tree with injected sources.

    `sources` and `root` are injectable precisely so these stay deterministic:
    asserting against the live repo would make the test fail the day a test stops
    reading a fixture, which is a change the guard should welcome, not block.
    """

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def write(self, rel, text):
        target = self.root / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")

    def scan(self, *sources):
        return rd.rust_test_fixtures(sources=list(sources), root=self.root)

    def test_a_relative_target_resolves_against_the_including_file(self):
        self.write(
            "market-data/tests/agree.rs",
            'const X: &str = include_str!("../../infra/localnet/docker-compose.yml");\n',
        )
        found = self.scan("market-data/tests/agree.rs")
        self.assertEqual(
            found,
            {"infra/localnet/docker-compose.yml": ["market-data/tests/agree.rs"]},
        )

    def test_a_multiline_call_is_found(self):
        # Every multi-line form in this repo puts the literal on the next line, so
        # a regex anchored to one line would miss real fixtures.
        self.write(
            "a/tests/t.rs",
            "let s = from_seed(include_str!(\n"
            '    "../../db-schema/migrations/0005_pyth.sql"\n'
            "));\n",
        )
        self.assertEqual(
            self.scan("a/tests/t.rs"),
            {"db-schema/migrations/0005_pyth.sql": ["a/tests/t.rs"]},
        )

    def test_include_bytes_counts_too(self):
        self.write(
            "a/t.rs", 'const B: &[u8] = include_bytes!("../fixtures/blob.bin");\n'
        )
        self.assertEqual(self.scan("a/t.rs"), {"fixtures/blob.bin": ["a/t.rs"]})

    def test_several_reading_files_are_all_recorded_and_sorted(self):
        body = 'include_str!("../shared.yml")\n'
        self.write("z/one.rs", body)
        self.write("z/two.rs", body)
        self.assertEqual(
            self.scan("z/two.rs", "z/one.rs"), {"shared.yml": ["z/one.rs", "z/two.rs"]}
        )

    def test_a_repeated_include_in_one_file_is_recorded_once(self):
        self.write("a/t.rs", 'include_str!("../x.sql")\ninclude_str!("../x.sql")\n')
        self.assertEqual(self.scan("a/t.rs"), {"x.sql": ["a/t.rs"]})

    def test_a_target_escaping_the_worktree_is_dropped(self):
        # It cannot be a diff path, so reporting it could only ever be a false hit.
        self.write("a/t.rs", 'include_str!("../../../outside/secret.txt")\n')
        self.assertEqual(self.scan("a/t.rs"), {})

    def test_a_sibling_starting_WITH_dots_is_not_mistaken_for_an_escape(self):
        # The guard is a path-component test, so a repo-root file whose name merely
        # begins `..` survives. A bare `startswith("..")` would drop it.
        self.write("t.rs", 'include_str!("..data/x.yml")\n')
        self.assertEqual(self.scan("t.rs"), {"..data/x.yml": ["t.rs"]})

    def test_an_absolute_target_is_dropped(self):
        self.write("a/t.rs", 'include_str!("/etc/hosts")\n')
        self.assertEqual(self.scan("a/t.rs"), {})

    def test_a_doc_comment_merely_naming_the_macro_is_not_a_hit(self):
        # `market-data/tests/instruments.rs` does exactly this in its module header.
        self.write(
            "a/t.rs",
            "//! a query loaded through `include_str!`, so nothing else runs it\n",
        )
        self.assertEqual(self.scan("a/t.rs"), {})

    def test_a_doc_comment_carrying_a_COMPLETE_call_is_an_accepted_false_hit(self):
        # The paren-less form above is the shape that exists in the tree. A doc
        # comment carrying a complete call in a code span DOES match, and that is
        # accepted rather than fixed: the cost is one unnecessary suite run, where
        # a regex tightened to exclude comment lines risks missing a real fixture.
        # Pinned so the behavior is a decision, not an accident.
        self.write("a/t.rs", '/// see `include_str!("../x.yml")` for the shape\n')
        self.assertEqual(self.scan("a/t.rs"), {"x.yml": ["a/t.rs"]})

    def test_a_missing_source_is_skipped_not_raised(self):
        self.assertEqual(self.scan("gone/never.rs"), {})

    def test_a_raw_string_or_a_non_manifest_concat_is_NOT_matched(self):
        # Named in the regexes' own comments as known blind spots. Pinned so a
        # future reader learns it from a test rather than from a dequeue.
        self.write("a/t.rs", 'include_str!(r"../raw.yml")\n')
        self.write("a/u.rs", 'include_str!(concat!(env!("DIR"), "/c.yml"))\n')
        self.assertEqual(self.scan("a/t.rs"), {})
        # Asserted as an exact empty dict rather than a missing key, so loosening
        # a regex later fails loudly instead of passing vacuously.
        self.assertEqual(self.scan("a/u.rs"), {})

    def test_a_runtime_manifest_path_resolves_against_the_CRATE_root(self):
        # The 1566 shape: a test deep in `src/` builds the path from the manifest
        # dir, so resolving it against the source file's own directory would
        # land one level too deep and miss the roster.
        self.write("bots/maker-bot/Cargo.toml", "[package]\n")
        self.write(
            "bots/maker-bot/src/config.rs",
            "let path = concat!(\n"
            '    env!("CARGO_MANIFEST_DIR"),\n'
            '    "/../../frontend/lib/data/currencies.json"\n'
            ");\n"
            "let text = std::fs::read_to_string(path).unwrap();\n",
        )
        self.assertEqual(
            self.scan("bots/maker-bot/src/config.rs"),
            {"frontend/lib/data/currencies.json": ["bots/maker-bot/src/config.rs"]},
        )

    def test_a_computed_include_is_caught_by_the_manifest_form(self):
        self.write("a/Cargo.toml", "[package]\n")
        self.write(
            "a/tests/t.rs",
            'include_str!(concat!(env!("CARGO_MANIFEST_DIR"), "/fixtures/c.yml"))\n',
        )
        self.assertEqual(
            self.scan("a/tests/t.rs"), {"a/fixtures/c.yml": ["a/tests/t.rs"]}
        )

    def test_a_bare_literal_read_resolves_against_the_crate_root(self):
        # `cargo test` runs a test binary from its crate root.
        self.write("a/Cargo.toml", "[package]\n")
        self.write(
            "a/src/lib.rs", 'let s = std::fs::read_to_string("fixtures/x.json");\n'
        )
        self.write("a/src/b.rs", 'let b = fs::read("fixtures/y.bin");\n')
        self.assertEqual(
            self.scan("a/src/lib.rs", "a/src/b.rs"),
            {"a/fixtures/x.json": ["a/src/lib.rs"], "a/fixtures/y.bin": ["a/src/b.rs"]},
        )

    def test_an_escaping_manifest_path_is_dropped(self):
        self.write("a/Cargo.toml", "[package]\n")
        self.write("a/t.rs", 'concat!(env!("CARGO_MANIFEST_DIR"), "/../../out.txt")\n')
        self.assertEqual(self.scan("a/t.rs"), {})

    def test_an_absolute_read_literal_is_dropped(self):
        # Only a composed manifest tail has its leading `/` read as a separator;
        # a read literal that starts with one really is absolute.
        self.write("a/Cargo.toml", "[package]\n")
        self.write("a/t.rs", 'let s = std::fs::read_to_string("/etc/hosts");\n')
        self.assertEqual(self.scan("a/t.rs"), {})


class FixtureHitsTests(unittest.TestCase):
    """The projection from a fixture map onto diff paths."""

    def test_a_directory_key_hits_the_files_under_it(self):
        # A runtime read composes the directory and joins the file name on at
        # run time, so the scan's key is the directory.
        fixtures = {"frontend/lib/data": ["tui/src/market.rs"]}
        self.assertEqual(
            rd.fixture_hits(
                ["frontend/lib/data/currencies.json", "frontend/app/page.tsx"],
                fixtures,
            ),
            ["frontend/lib/data/currencies.json"],
        )

    def test_a_shared_name_prefix_is_not_a_directory_hit(self):
        fixtures = {"frontend/lib/data": ["tui/src/market.rs"]}
        self.assertEqual(rd.fixture_hits(["frontend/lib/database.ts"], fixtures), [])

    def test_hits_are_sorted(self):
        fixtures = {"b.yml": ["x.rs"], "a.yml": ["x.rs"]}
        self.assertEqual(
            rd.fixture_hits(["b.yml", "a.yml"], fixtures), ["a.yml", "b.yml"]
        )

    def test_the_hits_field_rides_the_gate_only_projection(self):
        # A caller taking `--gate-only` must still see the reason to run a suite the
        # path list called unreachable.
        self.assertIn("rust_fixture_hits", rd.GATE_ONLY_FIELDS)


class FixtureReachabilityGateTests(unittest.TestCase):
    """A CI-excluded path a Rust test compiles in is reachable after all.

    This is the ENG-1308 dequeue class: every path excluded, all Tests jobs green
    as path-filtered no-ops, and the merge queue running the full suite against a
    file one test pulls in with `include_str!`.
    """

    # The fixture must sit in a tree CI's `code` filter still excludes; the
    # localnet compose file this once used is no longer one.
    READER = "market-data/tests/stack_agreement.rs"
    FIXTURE = "infra/aws/stack.yml"

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.repo = self.root / "repo"
        self.repo.mkdir()
        self.out = self.root / "review-diff.txt"

        git(self.repo, "init", "-q", "-b", "main")
        git(self.repo, "config", "user.email", "t@example.com")
        git(self.repo, "config", "user.name", "T")
        git(self.repo, "config", "commit.gpgsign", "false")

        # The reading test and the fixture land in the BASE, so the branch diff below
        # carries neither `.rs` nor anything else RUST_REACHABLE matches. That is
        # what makes the assertion capable of failing: reachability can only come
        # from the scan.
        self._write(
            self.READER, f'const C: &str = include_str!("../../{self.FIXTURE}");\n'
        )
        self._write(self.FIXTURE, "services: {}\n")
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-q", "-m", "Seed")
        git(self.repo, "update-ref", "refs/remotes/origin/main", "HEAD")

        self._cwd = Path.cwd()
        os.chdir(self.repo)

    def tearDown(self):
        os.chdir(self._cwd)
        self._tmp.cleanup()

    def _write(self, rel, text):
        target = self.repo / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")

    def _commit_change(self, rel, text):
        self._write(rel, text)
        git(self.repo, "add", rel)
        git(self.repo, "commit", "-q", "-m", "Change")
        return rd.gate("main", self.out, fetch=False)

    def test_the_fixture_really_is_invisible_to_both_path_lists(self):
        # Guards the premise. If either of these flips, the test below stops
        # measuring what it claims to.
        self.assertFalse(rd.rust_is_reachable([self.FIXTURE]))
        self.assertFalse(rd.touches_ci_code([self.FIXTURE]))
        # The negative case below rests on this too: if the README were ever
        # RUST_REACHABLE, `test_an_unrelated_excluded_path_stays_unreachable`
        # would be asserting nothing.
        self.assertFalse(rd.rust_is_reachable(["infra/aws/README.md"]))

    def test_touching_the_fixture_is_reachable_and_names_the_hit(self):
        verdict = self._commit_change(self.FIXTURE, "services: {db: {}}\n")
        self.assertTrue(verdict["rust_reachable"])
        self.assertEqual(verdict["rust_fixture_hits"], [self.FIXTURE])

    def test_two_touched_fixtures_are_both_named_and_sorted(self):
        # The gate projects a sorted LIST out of a dict keyed by fixture, so
        # ordering and multiplicity are properties of the projection rather than of
        # the scanner — which the scanner's own sort/dedup tests cannot cover.
        second = "infra/aws/extra.yml"
        self._write(
            self.READER,
            f'const A: &str = include_str!("../../{self.FIXTURE}");\nconst B: &str = include_str!("../../{second}");\n',
        )
        self._write(second, "a: 1\n")
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-q", "-m", "Add a second fixture")
        git(self.repo, "update-ref", "refs/remotes/origin/main", "HEAD")

        self._write(second, "a: 2\n")
        self._write(self.FIXTURE, "services: {db: {}}\n")
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-q", "-m", "Touch both")
        verdict = rd.gate("main", self.out, fetch=False)

        self.assertEqual(verdict["rust_fixture_hits"], sorted([self.FIXTURE, second]))
        self.assertTrue(verdict["rust_reachable"])

    def test_an_unrelated_excluded_path_stays_unreachable(self):
        # The list did not go blunt: only a path some test actually reads flips.
        verdict = self._commit_change("infra/aws/README.md", "notes\n")
        self.assertFalse(verdict["rust_reachable"])
        self.assertEqual(verdict["rust_fixture_hits"], [])

    def test_a_roster_read_at_RUNTIME_is_reachable(self):
        # The 1566 case end to end: a frontend-only diff, read by a test that
        # composes the path from its manifest dir and joins the file name on.
        roster = "frontend/lib/data/currencies.json"
        self._write("tui/Cargo.toml", "[package]\nname = 'tui'\n")
        self._write(
            "tui/src/market.rs",
            'let dir = concat!(env!("CARGO_MANIFEST_DIR"), "/../frontend/lib/data");\n'
            'let text = std::fs::read_to_string(format!("{dir}/currencies.json"));\n',
        )
        self._write(roster, "[]\n")
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-q", "-m", "Add the roster reader")
        git(self.repo, "update-ref", "refs/remotes/origin/main", "HEAD")

        self.assertFalse(rd.rust_is_reachable([roster]))
        verdict = self._commit_change(roster, '[{"decimals": 6}]\n')
        self.assertTrue(verdict["rust_reachable"])
        self.assertEqual(verdict["rust_fixture_hits"], [roster])


class ProseHeavyGateTests(unittest.TestCase):
    """`prose_heavy` as `gate()` actually emits it, not as computed in a test body.

    The unit tests below cover the classifier in isolation, which would leave the
    *wiring* untested — delete the call from `gate()` and every one of them still
    passes. That is the same failure `ArtifactGateSourceOnlyTests` documents, so
    this class asserts on the verdict.
    """

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.repo = self.root / "repo"
        self.repo.mkdir()
        self.out = self.root / "review-diff.txt"

        git(self.repo, "init", "-q", "-b", "main")
        git(self.repo, "config", "user.email", "t@example.com")
        git(self.repo, "config", "user.name", "T")
        git(self.repo, "config", "commit.gpgsign", "false")
        (self.repo / "seed.txt").write_text("seed\n", encoding="utf-8")
        git(self.repo, "add", "seed.txt")
        git(self.repo, "commit", "-q", "-m", "Seed")
        git(self.repo, "update-ref", "refs/remotes/origin/main", "HEAD")

        self._cwd = Path.cwd()
        os.chdir(self.repo)

    def tearDown(self):
        os.chdir(self._cwd)
        self._tmp.cleanup()

    def _write(self, rel, text):
        target = self.repo / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")

    def _gate(self, rel, text):
        self._write(rel, text)
        git(self.repo, "add", rel)
        git(self.repo, "commit", "-q", "-m", "Change")
        return rd.gate("main", self.out, fetch=False)

    def test_a_doc_comment_heavy_rust_file_trips_the_flag(self):
        # 30 doc-comment lines to 10 of code: over the ratio and over the floor,
        # and touching no docs PATH — the ENG-1279 shape the flag exists for.
        body = "".join(f"/// doc line {i}\n" for i in range(30))
        body += "".join(f"fn f{i}() {{}}\n" for i in range(10))
        verdict = self._gate("feeds/src/venues/oanda.rs", body)
        self.assertTrue(verdict["prose_heavy"])
        self.assertEqual(verdict["added_shape"]["added"], 40)
        self.assertEqual(verdict["added_shape"]["comment"], 30)

    def test_a_code_heavy_rust_file_does_not(self):
        body = "".join(f"/// doc line {i}\n" for i in range(5))
        body += "".join(f"fn f{i}() {{}}\n" for i in range(40))
        verdict = self._gate("feeds/src/venues/kraken.rs", body)
        self.assertFalse(verdict["prose_heavy"])

    def test_the_floor_holds_even_at_a_high_ratio(self):
        # All prose, but only three lines of it: the ratio alone would fire.
        verdict = self._gate("a/x.rs", "/// one\n/// two\n/// three\n")
        self.assertEqual(verdict["added_shape"]["ratio"], 1.0)
        self.assertFalse(verdict["prose_heavy"])

    def test_only_narrows_added_shape_but_NOT_the_other_predicates(self):
        # The deliberate asymmetry, which a comment at the call site is otherwise
        # the only thing defending: `added_shape` is computed from the WRITTEN diff
        # (so `--only` narrows it, because it answers "what content is under
        # review"), while the path predicates read the unlimited list (they answer
        # "what will CI do"). A later reader is apt to "fix" this into consistency.
        prose = "".join(f"/// doc line {i}\n" for i in range(30))
        self._write("feeds/src/venues/oanda.rs", prose)
        self._write("docs/note.md", "just prose\n")
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-q", "-m", "Change")

        whole = rd.gate("main", self.out, fetch=False)
        narrowed = rd.gate("main", self.out, fetch=False, only=["docs/**"])

        # The shape follows the narrowing...
        self.assertEqual(whole["added_shape"]["added"], 31)
        self.assertEqual(narrowed["added_shape"]["added"], 1)
        # ...while the branch-wide predicate does not.
        self.assertEqual(whole["rust_reachable"], narrowed["rust_reachable"])
        self.assertTrue(narrowed["rust_reachable"])

    def test_an_empty_diff_reports_a_zero_shape_rather_than_failing(self):
        # The field is present and zeroed, so a caller reading it gets a
        # well-formed shape rather than a KeyError. Note this does NOT pin the
        # skip: `added_line_shape` returns the same zeroed dict on an empty diff,
        # so removing the short-circuit changes nothing observable here.
        verdict = self._gate("pnpm-lock.yaml", "lockfile: 1\n")
        self.assertTrue(verdict["diff_empty"])
        self.assertEqual(
            verdict["added_shape"], {"added": 0, "comment": 0, "ratio": 0.0}
        )
        self.assertFalse(verdict["prose_heavy"])


class AddedLineShapeTests(unittest.TestCase):
    """The added-line prose classification behind `prose_heavy`."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.path = Path(self._tmp.name) / "d.txt"

    def tearDown(self):
        self._tmp.cleanup()

    def shape(self, diff_text):
        self.path.write_text(diff_text, encoding="utf-8")
        return rd.added_line_shape(self.path)

    @staticmethod
    def _diff(path, *lines):
        head = f"diff --git a/{path} b/{path}\n--- a/{path}\n+++ b/{path}\n@@ -1,0 +1,9 @@\n"
        return head + "".join(f"{line}\n" for line in lines)

    def test_rust_doc_comments_count_as_prose(self):
        shape = self.shape(
            self._diff(
                "feeds/src/venues/oanda.rs",
                "+/// The venue's granularity.",
                "+//! Header.",
                "+// Aside.",
            )
        )
        self.assertEqual(shape, {"added": 3, "comment": 3, "ratio": 1.0})

    def test_a_rust_attribute_is_not_prose(self):
        # The reason the marker table is keyed by extension: `#` is a comment in
        # Python and an attribute in Rust, and a union would read every derive as
        # prose on exactly the diffs this flag judges.
        # Assert the WHOLE dict: `comment == 0` alone would also pass if the
        # branch stopped counting the lines in `added` at all, which would shrink
        # the denominator and inflate the ratio.
        shape = self.shape(self._diff("a/x.rs", "+#[derive(Debug)]", "+#[cfg(test)]"))
        self.assertEqual(shape, {"added": 2, "comment": 0, "ratio": 0.0})

    def test_python_hashes_are_prose(self):
        shape = self.shape(self._diff("a/x.py", "+# why this exists", "+value = 1"))
        self.assertEqual((shape["added"], shape["comment"]), (2, 1))

    def test_sql_double_dash_is_prose(self):
        shape = self.shape(
            self._diff("a/q.sql", "+-- the anchored width", "+SELECT 1;")
        )
        self.assertEqual((shape["added"], shape["comment"]), (2, 1))

    def test_blank_added_lines_are_neither(self):
        # Counting them would let whitespace pull a heavily-commented hunk under
        # the threshold.
        shape = self.shape(self._diff("a/x.rs", "+/// doc", "+", "+   "))
        self.assertEqual(shape, {"added": 1, "comment": 1, "ratio": 1.0})

    def test_removed_and_context_lines_are_ignored(self):
        shape = self.shape(
            self._diff("a/x.rs", "-/// gone", " unchanged", "+let x = 1;")
        )
        self.assertEqual(shape, {"added": 1, "comment": 0, "ratio": 0.0})

    def test_the_file_header_is_not_counted_as_an_added_line(self):
        # `+++ b/path` is the only `+`-leading line that is not content.
        shape = self.shape(self._diff("a/x.rs", "+let x = 1;"))
        self.assertEqual(shape["added"], 1)

    def test_markdown_is_prose_by_construction(self):
        shape = self.shape(self._diff("docs/x.md", "+Some prose.", "+- a bullet"))
        self.assertEqual(shape, {"added": 2, "comment": 2, "ratio": 1.0})

    def test_an_unknown_extension_reads_as_code(self):
        # Unknown-means-code under-reports rather than inventing prose. Whole dict
        # again: the claim is two-part — such a line contributes to `added` AND
        # never to `comment` — so asserting only the second half leaves the first
        # untested.
        shape = self.shape(self._diff("a/thing.weird", "+// looks like a comment"))
        self.assertEqual(shape, {"added": 1, "comment": 0, "ratio": 0.0})

    def test_a_file_with_no_extension_reads_as_code(self):
        # `Makefile` / `Dockerfile` take the same no-table-entry branch, so their
        # `#` prose reads as code. Documented in the docstring as an accepted
        # under-report; pinned here so it is a decision rather than a surprise.
        shape = self.shape(self._diff("Makefile", "+# the demo target", "+demo:"))
        self.assertEqual(shape, {"added": 2, "comment": 0, "ratio": 0.0})

    def test_the_extension_is_tracked_across_file_headers(self):
        # The second file's line must be a comment under ITS OWN extension and not
        # under the first's, or a tracker stuck on the first extension still
        # produces the expected counts. `#` is a Python comment and a Rust
        # attribute, which is exactly the conflict the table is keyed for.
        text = self._diff("a/x.rs", "+/// doc") + self._diff("a/y.py", "+# note")
        shape = self.shape(text)
        self.assertEqual((shape["added"], shape["comment"]), (2, 2))

    def test_an_empty_diff_has_a_zero_ratio_not_a_crash(self):
        self.assertEqual(self.shape(""), {"added": 0, "comment": 0, "ratio": 0.0})

    def test_a_python_docstring_body_is_prose_not_just_its_delimiter(self):
        # The case that makes the flag work on its own home surface: everything
        # under `.claude/tools/` is Python and documents itself that way, so
        # counting only the `"""` line reads the prose as code from line two on.
        shape = self.shape(
            self._diff(
                "a/tool.py",
                '+    """Summary line.',
                "+",
                "+    A paragraph of rationale that is prose, not code.",
                "+    A second line of it.",
                '+    """',
                "+    return 1",
            )
        )
        # The blank line is excluded from `added` entirely (blank lines are
        # neither), so this is four prose lines — summary, two body lines, closing
        # delimiter — against the one `return`.
        self.assertEqual(shape, {"added": 5, "comment": 4, "ratio": 0.8})

    def test_a_one_line_python_docstring_does_not_open_a_run(self):
        # An even number of delimiters opens and closes within the line, so the
        # code after it must not be swallowed as prose.
        shape = self.shape(
            self._diff("a/tool.py", '+    """One liner."""', "+    return 1")
        )
        self.assertEqual(shape, {"added": 2, "comment": 1, "ratio": 0.5})

    def test_docstring_state_resets_at_a_hunk_boundary(self):
        # A hunk is discontinuous, so state from the previous one is unreliable.
        # Resetting counts a docstring spanning the gap low; carrying it would
        # count every line after an unclosed one high, which is the worse error.
        head = "diff --git a/t.py b/t.py\n--- a/t.py\n+++ b/t.py\n"
        text = head + '@@ -1,0 +1,2 @@\n+    """Open and never closed here.\n'
        text += "@@ -20,0 +20,1 @@\n+    value = 1\n"
        shape = self.shape(text)
        self.assertEqual(shape, {"added": 2, "comment": 1, "ratio": 0.5})

    def test_docstring_state_does_not_leak_across_files(self):
        text = self._diff("a/one.py", '+    """Unclosed.')
        text += self._diff("a/two.py", "+value = 1")
        shape = self.shape(text)
        self.assertEqual(shape, {"added": 2, "comment": 1, "ratio": 0.5})

    def test_a_rust_deref_is_not_read_as_a_block_comment(self):
        # The continuation marker is `"* "` with the space; a bare `*` would read
        # a deref as prose, erring in the direction the docstring forbids.
        shape = self.shape(self._diff("a/x.rs", "+*self.count += 1;", "+*ptr = 0;"))
        self.assertEqual(shape, {"added": 2, "comment": 0, "ratio": 0.0})

    def test_a_real_block_comment_continuation_is_still_prose(self):
        shape = self.shape(self._diff("a/x.rs", "+/* opening", "+ * continued", "+ */"))
        self.assertEqual(shape, {"added": 3, "comment": 3, "ratio": 1.0})

    def test_the_threshold_is_compared_before_rounding(self):
        # 0.4995 rounds to 0.5 (well, to 0.499/0.5 depending on the counts), so a
        # gate reading the rounded field would fire below its documented bound.
        # 999/2000 = 0.4995 exactly.
        self.assertFalse(
            rd.is_prose_heavy({"added": 2000, "comment": 999, "ratio": 0.5})
        )
        # ...and exactly at the bound it does fire.
        self.assertTrue(
            rd.is_prose_heavy({"added": 2000, "comment": 1000, "ratio": 0.5})
        )

    def test_prose_heavy_needs_the_ratio_AND_the_floor(self):
        # Both halves are load-bearing: the ratio alone fires on a three-line diff,
        # the floor alone fires on a large diff with a normal comment share.
        self.assertFalse(rd.is_prose_heavy({"added": 2, "comment": 2, "ratio": 1.0}))
        self.assertFalse(rd.is_prose_heavy({"added": 400, "comment": 40, "ratio": 0.1}))
        self.assertTrue(rd.is_prose_heavy({"added": 100, "comment": 60, "ratio": 0.6}))

    def test_the_measured_eng_1279_shape_trips_the_flag(self):
        # Roughly 60% of that diff's added lines were new Rust doc-comment prose,
        # and both genuine defects the review found were in it.
        self.assertTrue(
            rd.is_prose_heavy({"added": 412, "comment": 250, "ratio": 0.607})
        )

    def test_the_flag_rides_the_gate_only_projection(self):
        self.assertIn("prose_heavy", rd.GATE_ONLY_FIELDS)
        # ...and the raw counts do not: they justify a fan-out, which reads the
        # full verdict.
        self.assertNotIn("added_shape", rd.GATE_ONLY_FIELDS)


class RebaseHintTest(unittest.TestCase):
    """The stale-base refusal names a command this tool's parser accepts."""

    def test_the_hint_parses_and_names_the_base(self):
        command = rd.rebase_command("main")
        argv = command.split()
        self.assertEqual(argv[:2], ["python3", ".claude/tools/review_diff.py"])
        args = rd.build_parser().parse_args(argv[2:])
        self.assertEqual(
            (args.base, args.gate_only, args.rebase, args.verify),
            ("main", True, True, True),
        )

    def test_the_command_names_the_base(self):
        self.assertIn("--gate-only --rebase --verify", rd.rebase_command("dev"))
        self.assertIn("--base dev", rd.rebase_command("dev"))


if __name__ == "__main__":
    unittest.main()
