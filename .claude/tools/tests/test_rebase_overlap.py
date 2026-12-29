"""Stdlib ``unittest`` tests for the rebase-overlap reporter.

The load-bearing assertions are the two that drive a gate skip: that the
predicates are computed over the **base delta** rather than the branch's own
files, and that ``branch_files`` is measured from the merge base (so a rebase
doesn't fold the base's movement into the branch's set and report overlap
everywhere). Run via the repo's ``make tools-tests``.
"""

from __future__ import annotations

import io
import json
import os
import subprocess
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

import rebase_overlap as ro
import review_diff as rd
from review_diff import ReviewDiffError
from tests import git_fixture


class AnalyzeTests(unittest.TestCase):
    """``analyze`` is pure path arithmetic over three git reads, so the reads are
    stubbed and the arithmetic asserted."""

    def _analyze(self, base_files, branch_files, commits=("abc123 some commit",)):
        with (
            mock.patch.object(ro, "merge_base", return_value="mb"),
            mock.patch.object(ro, "commit_subjects", return_value=list(commits)),
            mock.patch.object(
                ro,
                "changed_files",
                side_effect=lambda rng: (
                    sorted(base_files)
                    if rng.startswith("old..")
                    else sorted(branch_files)
                ),
            ),
        ):
            return ro.analyze("old", "new", "HEAD")

    def test_a_ts_only_base_delta_skips_both_gates(self):
        """The measured case: main moved, the delta was TS-only, and both re-runs
        of the full suite were redundant."""
        result = self._analyze(
            base_files=["frontend/app/page.tsx", "frontend/lib/x.ts"],
            branch_files=["programs/dropset/src/swap.rs"],
        )
        self.assertFalse(result["runs_artifact_gates"])
        self.assertFalse(result["runs_rust_suites"])
        self.assertEqual(result["overlap"], [])

    def test_a_program_change_in_the_base_arms_the_artifact_gate(self):
        result = self._analyze(
            base_files=["programs/dropset/src/lib.rs"],
            branch_files=["frontend/app/page.tsx"],
        )
        self.assertTrue(result["runs_artifact_gates"])
        self.assertTrue(result["runs_rust_suites"])

    def test_a_program_test_only_base_delta_leaves_the_artifact_gate_off(self):
        # The IDL build never reads programs/*/tests/**; the Rust suites still
        # run, since the test itself changed.
        result = self._analyze(
            base_files=["programs/dropset/tests/withdraw.rs"],
            branch_files=["frontend/app/page.tsx"],
        )
        self.assertFalse(result["runs_artifact_gates"])
        self.assertTrue(result["runs_rust_suites"])

    def test_the_predicates_read_the_base_delta_not_the_branch(self):
        """A branch full of program changes must not arm a gate when the *base*
        moved only under the CI code filter — that inversion is the whole bug."""
        result = self._analyze(
            base_files=["README.md"],
            branch_files=["programs/dropset/src/swap.rs", "sdk/idl/dropset.json"],
        )
        self.assertFalse(result["runs_artifact_gates"])

    def test_overlap_is_the_intersection(self):
        result = self._analyze(
            base_files=["a.rs", "shared.rs"],
            branch_files=["shared.rs", "b.rs"],
        )
        self.assertEqual(result["overlap"], ["shared.rs"])

    def test_branch_files_are_measured_from_the_merge_base(self):
        """Not from ``previous_base`` — after a rebase that range would include
        the base's own commits and report overlap on every file it moved."""
        seen = []

        with (
            mock.patch.object(ro, "merge_base", return_value="MB") as mb,
            mock.patch.object(ro, "commit_subjects", return_value=[]),
            mock.patch.object(
                ro, "changed_files", side_effect=lambda rng: seen.append(rng) or []
            ),
        ):
            ro.analyze("old", "new", "eng-814")

        mb.assert_called_once_with("eng-814", "new")
        self.assertIn("old..new", seen)
        self.assertIn("MB..eng-814", seen)

    def test_rename_detection_is_disabled_on_the_diff(self):
        """With renames detected, git prints only the destination path — so a
        base that renamed a file the branch still edits reports NO overlap, on
        the one delta shape most likely to have dropped the branch's edits."""
        seen = []
        # `changed_files` lives in review_diff, shared with its drift check.
        with mock.patch.object(rd, "_git", side_effect=lambda a: seen.append(a) or ""):
            ro.changed_files("a..b")
        self.assertIn("--no-renames", seen[0])

    def test_commit_count_comes_from_the_log(self):
        result = self._analyze(
            base_files=["a.md"],
            branch_files=[],
            commits=("a1 one", "b2 two", "c3 three"),
        )
        self.assertEqual(result["base_commits"], 3)


class SummaryTests(unittest.TestCase):
    """The summary is the line a reader acts on, so the skip must be said out
    loud rather than inferred from two empty lists."""

    def _summary(self, **over):
        result = {
            "base_commits": 15,
            "base_files": ["frontend/a.ts"],
            "overlap": [],
            "runs_artifact_gates": False,
            "runs_rust_suites": False,
        }
        result.update(over)
        return ro.summarize(result)

    def test_a_skippable_delta_says_so_explicitly(self):
        text = self._summary()
        self.assertIn("assert the gates once", text)
        self.assertIn("no overlap", text)

    def test_an_armed_gate_is_named(self):
        text = self._summary(runs_artifact_gates=True)
        self.assertIn("artifact gates", text)
        self.assertNotIn("assert the gates once", text)

    def test_overlap_is_counted(self):
        text = self._summary(overlap=["shared.rs", "other.rs"])
        self.assertIn("2 overlap", text)


class CliTests(unittest.TestCase):
    def setUp(self):
        # The CLI validates `--from` against real git before analyzing. These
        # cases use placeholder revisions, so the check is stubbed out; it has
        # its own real-git coverage in AncestorGuardTests below.
        patch = mock.patch.object(ro, "check_from_is_ancestor")
        self.addCleanup(patch.stop)
        patch.start()

    def test_emits_json_on_stdout_and_a_summary_on_stderr(self):
        payload = {
            "previous_base": "old",
            "new_base": "new",
            "base_commits": 1,
            "base_commit_subjects": [],
            "base_files": [],
            "branch_files": [],
            "overlap": [],
            "runs_artifact_gates": False,
            "runs_rust_suites": False,
        }
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.object(ro, "analyze", return_value=payload):
            with redirect_stdout(out), redirect_stderr(err):
                code = ro.run(["rebase_overlap.py", "--from", "old"])
        self.assertEqual(code, 0)
        self.assertEqual(out.getvalue().strip().splitlines()[0], "{")
        self.assertIn("rebase-overlap |", err.getvalue())

    def test_the_cli_defaults_reach_analyze(self):
        """`--from` semantics are this tool's whole hazard, so pin that the two
        values the caller does NOT pass are the ones it expects."""
        with mock.patch.object(ro, "analyze") as analyze:
            analyze.return_value = {"conclusion": "x"}
            with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
                with mock.patch.object(ro, "summarize", return_value="s"):
                    ro.run(["rebase_overlap.py", "--from", "old", "--full"])
        analyze.assert_called_once_with("old", "origin/main", "HEAD")

    def test_a_source_is_required(self):
        """The pre-fetch base tip cannot be recovered afterwards, so guessing it
        would silently compare the wrong range: one of --base / --from."""
        with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            ro.run(["rebase_overlap.py"])

    def test_base_and_from_are_exclusive(self):
        with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            ro.run(["rebase_overlap.py", "--base", "main", "--from", "old"])

    def test_the_default_output_drops_the_lists(self):
        payload = {
            "base_commits": 1,
            "base_commit_subjects": ["a1 one"],
            "base_files": ["x.ts", "y.ts"],
            "branch_files": ["z.rs"],
            "overlap": [],
            "runs_artifact_gates": False,
            "runs_rust_suites": False,
            "rerun": {},
        }
        out = io.StringIO()
        with mock.patch.object(ro, "analyze", return_value=payload):
            with redirect_stdout(out), redirect_stderr(io.StringIO()):
                ro.run(["rebase_overlap.py", "--from", "old"])
        printed = json.loads(out.getvalue())
        self.assertNotIn("base_files", printed)
        self.assertNotIn("base_commit_subjects", printed)
        self.assertEqual(printed["base_file_count"], 2)
        self.assertEqual(printed["branch_file_count"], 1)
        self.assertIn("overlap", printed)
        # Steps 9 and 11 read these off the default output.
        self.assertIn("runs_artifact_gates", printed)
        self.assertIn("runs_rust_suites", printed)
        self.assertIn("rerun", printed)

        full = io.StringIO()
        with mock.patch.object(ro, "analyze", return_value=payload):
            with redirect_stdout(full), redirect_stderr(io.StringIO()):
                ro.run(["rebase_overlap.py", "--from", "old", "--full"])
        self.assertEqual(json.loads(full.getvalue())["base_files"], ["x.ts", "y.ts"])

    def test_to_is_refused_with_base(self):
        with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            ro.run(["rebase_overlap.py", "--base", "main", "--to", "origin/x"])


class PrStateTests(unittest.TestCase):
    """``--pr``'s read: the argv, and the two ways it refuses."""

    def _run(self, code, out, err=""):
        reply = subprocess.CompletedProcess([], code, out, err)
        return mock.patch.object(ro.subprocess, "run", return_value=reply)

    def test_the_fields_and_the_argv(self):
        body = json.dumps({"number": 7, "isDraft": False, "extra": 1})
        with self._run(0, body) as run:
            got = ro.pr_state("")
            self.assertEqual(run.call_args.args[0][:3], ["gh", "pr", "view"])
            self.assertEqual(run.call_args.args[0][3], "--json")
            ro.pr_state("7")
            self.assertEqual(run.call_args.args[0][3], "7")
        self.assertEqual(got["number"], 7)
        self.assertNotIn("extra", got)
        self.assertIsNone(got["baseRefName"])

    def test_no_pr_and_no_json_are_refusals_naming_init_pr(self):
        with self._run(1, "", "no pull requests found"):
            with self.assertRaisesRegex(
                ReviewDiffError, "no pull requests found.*init-pr"
            ):
                ro.pr_state("")
        with self._run(1, "", ""):
            with self.assertRaisesRegex(ReviewDiffError, r"exit 1"):
                ro.pr_state("")
        with self._run(0, "not json"):
            with self.assertRaisesRegex(ReviewDiffError, "no JSON"):
                ro.pr_state("")


class CompletenessTests(unittest.TestCase):
    """The clean-rebase audit over a fixture of four blobs per path."""

    def _show(self, blobs):
        return lambda rev, path: blobs[path][rev]

    def test_a_line_either_side_added_must_survive_in_head(self):
        blobs = {
            "kept.yml": {"b": "a\n", "o": "a\nmine\n", "t": "a\ntheirs\n",
                         "HEAD": "a\nmine\ntheirs\n"},
            "lost.yml": {"b": "a\n", "o": "a\nmine\n", "t": "a\ntheirs\n",
                         "HEAD": "a\ntheirs\n"},
        }  # fmt: skip
        got = ro.completeness(
            ["kept.yml", "lost.yml", ro.WASM_BINARY], "b", "o", "t", self._show(blobs)
        )
        self.assertEqual(got["checked"], 2)
        self.assertEqual(got["skipped"], [ro.WASM_BINARY])
        self.assertEqual(got["incomplete"], [{"path": "lost.yml", "missing": ["mine"]}])

    def test_only_a_line_no_side_added_is_reported_unused(self):
        blobs = {
            "f": {"b": "a\n", "o": "a\nsame\n", "t": "a\nsame\nkept\n",
                  "HEAD": "a\nkept\n"},
        }  # fmt: skip
        got = ro.completeness(
            ["f"], "b", "o", "t", self._show(blobs),
            acknowledged=("same", "kept", "typo"),
        )  # fmt: skip
        self.assertEqual(got["acknowledged"], [{"path": "f", "lines": ["same"]}])
        self.assertEqual(got["unused_acknowledgements"], ["typo"])

    def test_an_upstream_rename_is_followed_to_the_new_path(self):
        blobs = {
            "old.md": {"b": "a\n", "o": "a\nmine\n", "t": "", "HEAD": ""},
            "new.md": {"b": "", "o": "", "t": "a\ntheirs\n",
                       "HEAD": "a\nmine\ntheirs\n"},
        }  # fmt: skip

        def show(rev, path):
            return blobs[path][rev]

        got = ro.completeness(
            ["old.md"], "b", "o", "t", show, theirs_renames={"old.md": "new.md"}
        )
        self.assertEqual(got["incomplete"], [])

    def test_a_branch_delete_whose_content_landed_elsewhere_is_complete(self):
        blobs = {"gone.md": {"b": "a\n", "o": "", "t": "a\ntheirs\n", "HEAD": ""}}
        show = self._show(blobs)
        moved = ro.completeness(
            ["gone.md"], "b", "o", "t", show, landing=lambda: "x\ntheirs\n"
        )
        self.assertEqual(moved["incomplete"], [])
        lost = ro.completeness(["gone.md"], "b", "o", "t", show, landing=lambda: "x\n")
        self.assertEqual(
            lost["incomplete"], [{"path": "gone.md", "missing": ["theirs"]}]
        )

    def test_a_blob_that_is_not_text_is_skipped(self):
        def show(rev, path):
            raise UnicodeDecodeError("utf-8", b"\xff", 0, 1, "bad")

        got = ro.completeness(["x.bin"], "b", "o", "t", show)
        self.assertEqual((got["checked"], got["skipped"]), (0, ["x.bin"]))


class RerunVerdictTests(unittest.TestCase):
    """Each verdict replaces a rule the review applied by eye to the file list,
    so each rule's trigger and its non-trigger are pinned."""

    def _rerun(self, base_files, overlap=(), ci=None, gen=None):
        result = {
            "base_files": list(base_files),
            "overlap": list(overlap),
            "runs_artifact_gates": (
                rd.touches_generation_input(base_files) if gen is None else gen
            ),
            "runs_rust_suites": rd.touches_ci_code(base_files) if ci is None else ci,
        }
        return ro.rerun_verdicts(result)

    def test_a_wasm_binary_overlap_names_the_regeneration(self):
        v = self._rerun([ro.WASM_BINARY], overlap=[ro.WASM_BINARY], gen=False)
        self.assertTrue(v["artifact_gates"]["run"])
        self.assertIn("make wasm", v["artifact_gates"]["reason"])
        self.assertNotIn("generation input", v["artifact_gates"]["reason"])

    def test_a_wasm_overlap_keeps_the_generation_input_reason(self):
        v = self._rerun([ro.WASM_BINARY], overlap=[ro.WASM_BINARY], gen=True)
        self.assertIn("make wasm", v["artifact_gates"]["reason"])
        self.assertIn("generation input", v["artifact_gates"]["reason"])

    def test_an_empty_overlap_asserts_lint(self):
        self.assertFalse(self._rerun(["frontend/a.ts"])["lint"]["run"])

    def test_an_overlap_re_runs_lint(self):
        v = self._rerun(["shared.rs"], overlap=["shared.rs"])["lint"]
        self.assertTrue(v["run"])
        self.assertIn("1 file(s) overlap", v["reason"])

    def test_a_lint_config_change_re_runs_lint_whatever_the_overlap(self):
        for path in ("cfg/pre-commit-lint.yml", ".pre-commit-config.yaml"):
            v = self._rerun([path])["lint"]
            self.assertTrue(v["run"], path)
            self.assertIn(path, v["reason"])

    def test_a_program_change_rebuilds_the_program(self):
        self.assertTrue(self._rerun(["programs/dropset/src/lib.rs"])["program"]["run"])
        self.assertFalse(self._rerun(["sdk/rs/src/lib.rs"])["program"]["run"])

    def test_a_frontend_manifest_change_reinstalls(self):
        for path in ("pnpm-lock.yaml", "frontend/package.json"):
            self.assertTrue(self._rerun([path])["frontend_install"]["run"], path)
        for path in ("frontend/app/package.ts", "frontend/sub/package.json"):
            self.assertFalse(self._rerun([path])["frontend_install"]["run"], path)

    def test_artifact_gates_restate_the_predicate(self):
        self.assertTrue(self._rerun([], gen=True)["artifact_gates"]["run"])
        self.assertFalse(self._rerun([], gen=False)["artifact_gates"]["run"])

    def test_enqueue_unverified_needs_only_an_empty_overlap(self):
        ok = self._rerun(["a.rs"], ci=True)["may_enqueue_unverified"]
        self.assertTrue(ok["run"])
        # The condition the tool cannot see is named, never silently assumed.
        self.assertIn("unchanged since its last green", ok["reason"])
        self.assertFalse(
            self._rerun(["a.rs"], overlap=["a.rs"], ci=True)["may_enqueue_unverified"][
                "run"
            ]
        )
        # A delta outside CI's code filter is the safest case, not a reason to
        # verify locally: the queue runs the whole suite whatever the paths.
        self.assertTrue(
            self._rerun(["README.md"], ci=False)["may_enqueue_unverified"]["run"]
        )

    def test_a_prose_only_overlap_may_enqueue_on_a_complete_audit(self):
        docs = ["docs/a.md", ".claude/skills/schedule/SKILL.md"]
        ok = self._rerun(docs, overlap=docs, ci=False)["may_enqueue_unverified"]
        self.assertTrue(ok["run"])
        # The audit the tool cannot see is named as the condition.
        self.assertIn("merge_completeness audit is COMPLETE", ok["reason"])
        self.assertIn("unchanged since its last green", ok["reason"])
        mixed = ["docs/a.md", "a.rs"]
        no = self._rerun(mixed, overlap=mixed, ci=True)["may_enqueue_unverified"]
        self.assertFalse(no["run"])

    def test_a_capped_overlap_names_the_skill_size_hook(self):
        for path in (
            "CLAUDE.md",
            ".claude/skills/schedule/SKILL.md",
            # Bounded files: a side file, a convention doc, shared prose.
            ".claude/skills/schedule/history.md",
            ".claude/skills/review-pr/lenses/completeness.md",
            "docs/conventions/aws-infra.md",
            ".claude/shared/task-scratch.md",
        ):
            v = self._rerun([path], overlap=[path])["skill_size"]
            self.assertTrue(v["run"], path)
            self.assertIn("-- skill-size", v["reason"])
            self.assertIn(path, v["reason"])

    def test_an_uncapped_or_base_only_file_skips_the_skill_size_check(self):
        for path in (
            "docs/CLAUDE.md",
            "docs/product.md",
            "docs/conventions/sub/x.md",
            ".claude/skills/schedule/tool.py",
        ):
            self.assertFalse(self._rerun([path], overlap=[path])["skill_size"]["run"])
        # The base growing a capped file this branch never touched is the base's
        # own lint result, not a merge this branch can push over the cap.
        self.assertFalse(self._rerun(["CLAUDE.md"])["skill_size"]["run"])

    def test_a_dictionary_change_re_runs_lint(self):
        # A word dropped upstream fails cspell on a file the delta never touched.
        self.assertTrue(self._rerun(["cfg/dictionary.txt"])["lint"]["run"])

    def test_analyze_attaches_the_block(self):
        with (
            mock.patch.object(ro, "merge_base", return_value="mb"),
            mock.patch.object(ro, "commit_subjects", return_value=[]),
            mock.patch.object(ro, "changed_files", return_value=["pnpm-lock.yaml"]),
        ):
            result = ro.analyze("old", "new")
        self.assertTrue(result["rerun"]["frontend_install"]["run"])

    def test_the_summary_names_each_re_run(self):
        text = ro.summarize(
            {
                "base_commits": 1,
                "base_files": ["pnpm-lock.yaml"],
                "overlap": [],
                "runs_artifact_gates": False,
                "runs_rust_suites": False,
                "rerun": self._rerun(["pnpm-lock.yaml"]),
            }
        )
        self.assertIn("re-run: frontend_install", text)

    def test_the_enqueue_permission_is_not_listed_as_a_re_run(self):
        text = ro.summarize(
            {
                "base_commits": 1,
                "base_files": ["a.rs"],
                "overlap": [],
                "runs_artifact_gates": False,
                "runs_rust_suites": True,
                "rerun": self._rerun(["a.rs"], ci=True),
            }
        )
        self.assertNotIn("re-run:", text)
        self.assertIn("may enqueue unverified", text)


class AncestorGuardTests(unittest.TestCase):
    """The guard against a non-ancestor ``--from``.

    Built on a throwaway repo with a real branch, because the property under
    test is a genuine ancestry relation — stubbing `merge_base` would only
    assert that the comparison compares.
    """

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = os.path.realpath(self._tmp.name)
        self._cwd = os.getcwd()
        os.chdir(self.root)
        self.addCleanup(os.chdir, self._cwd)
        git_fixture.init_repo(self.root)
        self.fork_point = self._commit("base.md", "base\n")
        # main advances past the fork point.
        self._git("checkout", "-q", "-b", "feature")
        self.branch_tip = self._commit("only-on-branch.md", "branch\n")
        self._git("checkout", "-q", "main")
        self.main_tip = self._commit("landed.md", "theirs\n")

    def _git(self, *args: str) -> None:
        subprocess.run(["git", *args], cwd=self.root, check=True, capture_output=True)

    def _commit(self, rel: str, body: str) -> str:
        with open(os.path.join(self.root, rel), "w", encoding="utf-8") as fh:
            fh.write(body)
        self._git("add", rel)
        self._git("commit", "-q", "-m", f"add {rel}")
        return subprocess.run(
            ["git", "rev-parse", "HEAD"],
            cwd=self.root,
            check=True,
            capture_output=True,
            text=True,
        ).stdout.strip()

    def test_the_merge_base_is_accepted(self):
        # The documented correct usage: `git merge-base HEAD <base>`.
        self.assertIsNone(ro.check_from_is_ancestor(self.fork_point, "main"))

    def test_a_ref_equal_to_the_target_is_accepted(self):
        # A base that has not moved at all: merge-base(a, a) == a, so the
        # identity comparison must treat a commit as its own ancestor.
        self.assertIsNone(ro.check_from_is_ancestor("main", "main"))

    def test_the_branch_tip_is_refused(self):
        """The slip this guard exists for: passing the branch tip yields a
        symmetric tree diff, so the branch's own files land in `base_files`."""
        with self.assertRaises(ReviewDiffError) as caught:
            ro.check_from_is_ancestor(self.branch_tip, "main")
        message = str(caught.exception)
        self.assertIn("not an ancestor", message)
        # The error must name the merge-base the caller should have passed —
        # a refusal that doesn't say what to do instead just gets retried.
        self.assertIn(self.fork_point, message)

    def test_a_bad_revision_surfaces_as_an_error_not_as_a_false_no(self):
        # `merge-base --is-ancestor` answers through its exit status, which
        # `_git` discards; the identity comparison keeps a bad revision an
        # error rather than folding it into "not an ancestor".
        with self.assertRaises(ReviewDiffError) as caught:
            ro.check_from_is_ancestor("no-such-rev", "main")
        self.assertNotIn("not an ancestor", str(caught.exception))

    def test_is_ancestor_agrees_with_git_in_both_directions(self):
        self.assertTrue(ro.is_ancestor(self.fork_point, self.main_tip))
        self.assertFalse(ro.is_ancestor(self.main_tip, self.fork_point))


class FetchModeTests(unittest.TestCase):
    """``--base``: capture the merge-base, fetch, triage — on a real clone,
    since the property is the ordering against a remote that moved."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        tmp = os.path.realpath(self._tmp.name)
        self.upstream = os.path.join(tmp, "upstream")
        self.clone = os.path.join(tmp, "clone")
        os.mkdir(self.upstream)
        git_fixture.init_repo(self.upstream)
        self.fork_point = self._commit(self.upstream, "base.md")
        subprocess.run(
            ["git", "clone", "-q", self.upstream, self.clone],
            check=True,
            capture_output=True,
        )
        git_fixture.configure(self.clone)
        self._git(self.clone, "checkout", "-q", "-b", "feature")
        self._commit(self.clone, "mine.md")
        # main moves upstream after the clone last fetched.
        self.upstream_tip = self._commit(self.upstream, "pnpm-lock.yaml")
        self._cwd = os.getcwd()
        os.chdir(self.clone)
        self.addCleanup(os.chdir, self._cwd)
        # `--rebase` runs git itself, without `_git`'s `-c` identity: a CI
        # runner has no global one, and a replayed commit needs a committer.
        identity = {
            f"GIT_{role}_{field}": value
            for role in ("AUTHOR", "COMMITTER")
            for field, value in (("NAME", "Test"), ("EMAIL", "t@example.com"))
        }
        patcher = mock.patch.dict(os.environ, identity)
        patcher.start()
        self.addCleanup(patcher.stop)

    def _git(self, cwd: str, *args: str) -> str:
        return subprocess.run(
            [
                "git",
                "-c",
                "user.email=t@example.com",
                "-c",
                "user.name=Test",
                # A `rebase` replays commits and so re-signs them under the
                # host's global `commit.gpgsign`; a locked signer would fail it.
                "-c",
                "commit.gpgsign=false",
                *args,
            ],
            cwd=cwd,
            check=True,
            capture_output=True,
            text=True,
        ).stdout.strip()

    def _commit(self, cwd: str, rel: str) -> str:
        with open(os.path.join(cwd, rel), "w", encoding="utf-8") as fh:
            fh.write(rel + "\n")
        self._git(cwd, "add", rel)
        self._git(cwd, "commit", "-q", "-m", f"add {rel}")
        return self._git(cwd, "rev-parse", "HEAD")

    def test_capture_reads_the_merge_base_then_fetches(self):
        previous, new = ro.capture_and_fetch("main")
        self.assertEqual(previous, self.fork_point)
        self.assertEqual(new, "origin/main")
        self.assertEqual(self._git(self.clone, "rev-parse", new), self.upstream_tip)

    def test_the_cli_triages_before_the_rebase(self):
        out = io.StringIO()
        with redirect_stdout(out), redirect_stderr(io.StringIO()):
            code = ro.run(["rebase_overlap.py", "--base", "main"])
        self.assertEqual(code, 0)
        printed = json.loads(out.getvalue())
        self.assertEqual(printed["base_commits"], 1)
        self.assertEqual(printed["overlap"], [])
        self.assertEqual(printed["branch_file_count"], 1)
        self.assertTrue(printed["rerun"]["frontend_install"]["run"])
        self.assertNotIn("warning", printed)

    def test_a_run_after_the_rebase_warns_and_names_the_from(self):
        """The wrong order: fetch, rebase, THEN triage. The delta reads 0
        commits for a base that moved, so the report must say so."""
        self._git(self.clone, "fetch", "-q", "origin", "main")
        self._git(self.clone, "rebase", "-q", "origin/main")
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            ro.run(["rebase_overlap.py", "--base", "main"])
        printed = json.loads(out.getvalue())
        self.assertEqual(printed["base_commits"], 0)
        self.assertIn("NOT an all-clear", printed["warning"])
        self.assertIn(f"--from {self.fork_point} --to origin/main", printed["warning"])
        self.assertIn("WARNING", err.getvalue())

    def _rebase(self, probe=(1, "signing-probe | LOCKED | unlock"), extra=()):
        out, err = io.StringIO(), io.StringIO()
        with (
            mock.patch.object(ro, "signing_probe", return_value=probe) as called,
            redirect_stdout(out),
            redirect_stderr(err),
        ):
            code = ro.run(["rebase_overlap.py", "--base", "main", "--rebase", *extra])
        return code, json.loads(out.getvalue())["rebase"], err.getvalue(), called

    def test_the_opening_rebase_switched_off_skips_a_clean_branch(self):
        with mock.patch.object(ro, "opening_rebase_on", return_value=False):
            code, block, err, probe = self._rebase(extra=("--opening",))
        self.assertEqual((code, block["outcome"]), (0, "switched-off"))
        self.assertIn("SKIPPED, review.opening_rebase is off", err)
        probe.assert_not_called()
        self.assertNotEqual(
            self._git(self.clone, "merge-base", "HEAD", "origin/main"),
            self.upstream_tip,
        )

    def test_the_opening_rebase_switched_off_still_rebases_a_conflict(self):
        self._conflicting_commit()
        with mock.patch.object(ro, "opening_rebase_on", return_value=False):
            code, block, _, _ = self._rebase(extra=("--opening",))
        self.addCleanup(self._git, self.clone, "rebase", "--abort")
        self.assertEqual((code, block["outcome"]), (ro.EXIT_STOPPED, "stopped"))

    def test_the_toggle_binds_only_the_opening_rebase(self):
        with mock.patch.object(ro, "opening_rebase_on", return_value=False):
            _, block, _, _ = self._rebase()
        self.assertEqual(block["outcome"], "rebased")

    def test_the_opening_rebase_on_by_default_rebases(self):
        with mock.patch.object(ro, "opening_rebase_on", return_value=True):
            _, block, _, _ = self._rebase(extra=("--opening",))
        self.assertEqual(block["outcome"], "rebased")

    def test_opening_needs_rebase(self):
        with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            ro.run(["rebase_overlap.py", "--base", "main", "--opening"])

    def test_rebase_replays_a_disjoint_branch_unsigned_on_a_locked_signer(self):
        code, block, err, _ = self._rebase()
        self.assertEqual(code, 0)
        self.assertEqual(block["outcome"], "rebased")
        self.assertFalse(block["signed"])
        self.assertIn("UNSIGNED", err)
        self.assertEqual(len(err.strip().splitlines()), 1)
        self.assertEqual(
            self._git(self.clone, "merge-base", "HEAD", "origin/main"),
            self.upstream_tip,
        )

    def test_a_predicted_conflict_rebases_into_the_stop_and_names_the_audit(self):
        self._conflicting_commit()
        head = self._git(self.clone, "rev-parse", "HEAD")
        code, block, err, _ = self._rebase()
        self.addCleanup(self._git, self.clone, "rebase", "--abort")
        self.assertEqual((code, block["outcome"]), (ro.EXIT_STOPPED, "stopped"))
        self.assertEqual(block["predicted"], ["pnpm-lock.yaml"])
        self.assertEqual(block["conflicts"], ["pnpm-lock.yaml"])
        self.assertTrue(ro.rebase_in_progress())
        # Pinned to the tip it replayed onto, never the movable origin/main.
        self.assertEqual(
            block["next"],
            "python3 .claude/tools/rebase_overlap.py --from "
            f"{self.fork_point} --to {self.upstream_tip} --audit {head} "
            "--verify-base main",
        )
        self.assertIn("git rebase --continue, then python3", err)

    def test_a_predicted_wasm_conflict_holds_with_nothing_moved(self):
        head = self._git(self.clone, "rev-parse", "HEAD")
        real = ro.analyze

        def overlapping(*args):
            return {**real(*args), "overlap": [ro.WASM_BINARY]}

        with (
            mock.patch.object(ro, "analyze", side_effect=overlapping),
            mock.patch.object(ro, "predicted_conflicts", return_value=[ro.WASM_BINARY]),
        ):
            code, block, err, _ = self._rebase()
        self.assertEqual((code, block["outcome"]), (ro.EXIT_HELD, "held"))
        # The locked probe already ran, so the hold names the unsigned form.
        self.assertIn("then git rebase --no-gpg-sign origin/main", block["next"])
        self.assertIn("HELD", err)
        self.assertEqual(self._git(self.clone, "rev-parse", "HEAD"), head)
        self.assertFalse(ro.rebase_in_progress())

    def test_audit_checks_a_resolved_rebase_against_the_named_head(self):
        self._conflicting_commit()
        _, block, _, _ = self._rebase()
        # Resolve keeping both sides' lines, then finish the rebase.
        with open("pnpm-lock.yaml", "w", encoding="utf-8") as fh:
            fh.write("pnpm-lock.yaml\nthis branch's lock\n")
        self._git(self.clone, "add", "pnpm-lock.yaml")
        self._git(self.clone, "-c", "core.editor=true", "rebase", "--continue")
        argv = block["next"].split()[1:]  # drop `python3`
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = ro.run(argv)
        audited = json.loads(out.getvalue())["rebase"]
        self.assertEqual((code, audited["outcome"]), (0, "audited"))
        self.assertEqual(audited["completeness"]["checked"], 1)
        self.assertIn("audit: resolved rebase; 1 overlap file(s) merged complete",
                      err.getvalue())  # fmt: skip

    def test_audit_takes_a_resolution_that_drops_a_side_as_incomplete(self):
        self._conflicting_commit()
        _, block, _, _ = self._rebase()
        with open("pnpm-lock.yaml", "w", encoding="utf-8") as fh:
            fh.write("pnpm-lock.yaml\n")  # main's side only: ours is lost
        self._git(self.clone, "add", "pnpm-lock.yaml")
        self._git(self.clone, "-c", "core.editor=true", "rebase", "--continue")
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            code = ro.run(block["next"].split()[1:])
        self.assertEqual(code, ro.EXIT_INCOMPLETE)
        err = io.StringIO()
        with redirect_stdout(io.StringIO()), redirect_stderr(err):
            code = ro.run(
                block["next"].split()[1:]
                + ["--acknowledge", "this branch's lock", "--acknowledge", "no such"]
            )
        self.assertEqual(code, 0)
        self.assertIn(
            'acknowledged drop in pnpm-lock.yaml: "this branch\'s lock"', err.getvalue()
        )
        self.assertIn("matched no added line: 'no such'", err.getvalue())

    def test_audit_refuses_while_the_rebase_is_still_stopped(self):
        self._conflicting_commit()
        _, block, _, _ = self._rebase()
        self.addCleanup(self._git, self.clone, "rebase", "--abort")
        out = io.StringIO()
        with redirect_stdout(out), redirect_stderr(io.StringIO()):
            code = ro.run(block["next"].split()[1:])
        self.assertEqual(code, 1)
        self.assertEqual(json.loads(out.getvalue())["rebase"]["outcome"], "in-progress")

    def test_audit_and_verify_flag_misuse_is_a_usage_error(self):
        for argv in (
            ["--base", "main", "--audit", "abc"],
            ["--from", "x", "--verify"],
            ["--from", "x", "--acknowledge", "y"],
        ):
            with (
                self.subTest(argv=argv),
                redirect_stderr(io.StringIO()),
                self.assertRaises(SystemExit),
            ):
                ro.run(["rebase_overlap.py", *argv])

    def _verify_rebase(self, captured, verdict=(0, "verify-head: GREEN abc")):
        out, err = io.StringIO(), io.StringIO()
        with (
            # Locked, so the replay never meets the host's signer.
            mock.patch.object(ro, "signing_probe", return_value=(1, "LOCKED")),
            mock.patch.object(ro, "capture", return_value=captured) as cap,
            mock.patch.object(ro, "run_verify", return_value=verdict) as ver,
            redirect_stdout(out),
            redirect_stderr(err),
        ):
            code = ro.run(["rebase_overlap.py", "--base", "main", "--rebase",
                           "--verify"])  # fmt: skip
        return code, json.loads(out.getvalue()), err.getvalue(), cap, ver

    READY = {"fingerprint": "f" * 64, "head": "a" * 40, "ready": True, "blockers": []}

    def test_verify_captures_and_verifies_after_a_landed_rebase(self):
        code, printed, err, cap, ver = self._verify_rebase(self.READY)
        self.assertEqual(code, 0)
        # This call just fetched, so the capture does not fetch again.
        cap.assert_called_once_with("main", False)
        ver.assert_called_once_with(None, "main")
        self.assertEqual(printed["verify"]["capture"]["fingerprint"], "f" * 64)
        self.assertIn(f"capture: fingerprint {'f' * 64} at {'a' * 12}", err)
        self.assertIn("verify-head: GREEN abc", err)

    def test_verify_red_or_a_blocked_capture_exits_unverified(self):
        code, *_ = self._verify_rebase(self.READY, (1, "verify-head: RED lint"))
        self.assertEqual(code, ro.EXIT_UNVERIFIED)
        blocked = dict(self.READY, ready=False, blockers=["empty diff"])
        code, _, err, _, ver = self._verify_rebase(blocked)
        self.assertEqual(code, ro.EXIT_UNVERIFIED)
        self.assertIn("capture: NOT ready, empty diff", err)
        # A capture short of ready buys no verify run.
        ver.assert_not_called()

    def _verify_with_gate(self, recorded, may_skip=True, ready=True):
        """``ro.verify`` against a gate file recording ``recorded`` (``None``:
        no file); returns the result, the verify mock and the gate-rewrite
        mock."""
        captured = self.READY
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "gate.json"
            if recorded is not None:
                gate = {
                    "fingerprint": recorded,
                    "head": "old",
                    "ready": ready,
                    "base_fresh": False,
                }
                path.write_text(json.dumps(gate), "utf-8")
            with (
                mock.patch.object(ro, "capture", return_value=captured),
                mock.patch.object(
                    ro, "run_verify", return_value=(0, "verify-head: GREEN x")
                ) as ver,
                mock.patch.object(
                    ro, "rewrite_gate", return_value="verify-head: gate ready=true"
                ) as rewrite,
            ):
                result = ro.verify("main", gate_out=str(path), may_skip=may_skip)
        self.rewrite_path = path
        return result, ver, rewrite

    def test_verify_skips_the_run_on_a_matching_fingerprint(self):
        (code, block), ver, rewrite = self._verify_with_gate("f" * 64)
        self.assertEqual(code, 0)
        ver.assert_not_called()
        self.assertIn("verify-head: skipped", block["verify_head"])
        self.assertIn("f" * 12, block["verify_head"])
        # The gate file is re-captured on this head and base, never patched,
        # so step 4's head check and step 11's targets describe this head.
        rewrite.assert_called_once_with("main", self.rewrite_path)
        self.assertIn("verify-head: gate ready=true", block["verify_head"])

    def test_verify_runs_when_the_skip_does_not_hold(self):
        for name, recorded, may_skip, ready in (
            ("changed diff", "e" * 64, True, True),
            ("no gate file", None, True, True),
            ("verdict forbids it", "f" * 64, False, True),
            ("recorded gate not ready", "f" * 64, True, False),
        ):
            with self.subTest(name):
                (code, block), ver, rewrite = self._verify_with_gate(
                    recorded, may_skip, ready
                )
                rewrite.assert_not_called()
                self.assertEqual(code, 0)
                ver.assert_called_once()
                self.assertEqual(block["verify_head"], "verify-head: GREEN x")

    def test_a_gate_file_without_a_fingerprint_never_skips(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "gate.json"
            for text in (
                "not json",
                "[]",
                '{"fingerprint": null, "ready": true}',
                '{"fingerprint": "f", "ready": false}',
                '{"fingerprint": "f"}',
            ):
                path.write_text(text, "utf-8")
                self.assertIsNone(ro.recorded_fingerprint(path))
            self.assertIsNone(ro.recorded_fingerprint(Path(tmp) / "absent.json"))
            self.assertIsNone(ro.recorded_fingerprint(None))

    def test_a_skipped_verify_says_so_in_the_summary(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "gate.json"
            gate = {"fingerprint": "f" * 64, "ready": True}
            path.write_text(json.dumps(gate), "utf-8")
            out, err = io.StringIO(), io.StringIO()
            real = ro.rerun_verdicts

            def allowed(result):
                verdicts = real(result)
                verdicts["may_enqueue_unverified"] = ro._verdict(True, "test")
                return verdicts

            with (
                mock.patch.object(ro, "rerun_verdicts", side_effect=allowed),
                mock.patch.object(ro, "signing_probe", return_value=(1, "LOCKED")),
                mock.patch.object(ro, "capture", return_value=self.READY),
                mock.patch.object(ro, "run_verify") as ver,
                mock.patch.object(ro, "rewrite_gate", return_value="gate"),
                redirect_stdout(out),
                redirect_stderr(err),
            ):
                code = ro.run(["rebase_overlap.py", "--base", "main", "--rebase",
                               "--verify", "--gate-out", str(path)])  # fmt: skip
        self.assertEqual(code, 0)
        ver.assert_not_called()
        self.assertIn("verify-head: skipped", err.getvalue())

    def _resolved_stop(self, keep_ours: bool):
        """A predicted conflict rebased into the stop, resolved, continued;
        returns the stop's `next` argv."""
        self._conflicting_commit()
        _, block, _, _ = self._rebase()
        body = "pnpm-lock.yaml\n" + ("this branch's lock\n" if keep_ours else "")
        with open("pnpm-lock.yaml", "w", encoding="utf-8") as fh:
            fh.write(body)
        self._git(self.clone, "add", "pnpm-lock.yaml")
        self._git(self.clone, "-c", "core.editor=true", "rebase", "--continue")
        return block["next"].split()[1:]

    def _audit_verify(self, argv):
        out, err = io.StringIO(), io.StringIO()
        with (
            mock.patch.object(ro, "capture", return_value=self.READY) as cap,
            mock.patch.object(ro, "run_verify",
                              return_value=(0, "verify-head: GREEN x")) as ver,
            redirect_stdout(out),
            redirect_stderr(err),
        ):  # fmt: skip
            code = ro.run([*argv, "--verify"])
        return code, cap, ver

    def test_audit_verify_fetches_its_capture_on_the_named_base(self):
        code, cap, ver = self._audit_verify(self._resolved_stop(keep_ours=True))
        self.assertEqual(code, 0)
        # The audit's rebase landed turns earlier, so its capture fetches.
        cap.assert_called_once_with("main", True)
        ver.assert_called_once_with(None, "main")

    def test_gate_out_reaches_the_verify_run(self):
        code, _, ver = self._audit_verify(
            [*self._resolved_stop(keep_ours=True), "--gate-out", "g.json"]
        )
        self.assertEqual(code, 0)
        ver.assert_called_once_with("g.json", "main")

    def test_run_verify_keeps_the_verdict_over_the_gate_digest(self):
        stdout = "verify-head: GREEN abc\nverify-head: gate ready=true | g.json\n"
        reply = subprocess.CompletedProcess([], 0, stdout, "")
        with mock.patch.object(ro.subprocess, "run", return_value=reply) as run:
            code, verdict = ro.run_verify("g.json", "main")
        self.assertEqual((code, verdict), (0, "verify-head: GREEN abc"))
        cmd = run.call_args.args[0]
        self.assertEqual(cmd[-4:], ["--gate-out", "g.json", "--base", "main"])

    def test_gate_out_without_verify_is_refused(self):
        with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            ro.run(["rebase_overlap.py", "--base", "main", "--gate-out", "g.json"])

    def test_an_incomplete_audit_never_verifies(self):
        code, cap, ver = self._audit_verify(self._resolved_stop(keep_ours=False))
        self.assertEqual(code, ro.EXIT_INCOMPLETE)
        cap.assert_not_called()
        ver.assert_not_called()

    def test_branch_commit_files_keeps_a_file_a_later_commit_nets_back(self):
        self._conflicting_commit()
        self._git(self.clone, "revert", "--no-edit", "HEAD")
        files = ro.branch_commit_files(f"{self.fork_point}..HEAD")
        self.assertIn("pnpm-lock.yaml", files)
        # The two-dot tree diff the audit used to read drops it.
        self.assertNotIn("pnpm-lock.yaml", rd.changed_files(f"{self.fork_point}..HEAD"))

    def test_verify_never_runs_on_a_rebase_that_stopped(self):
        self._conflicting_commit()
        code, printed, _, cap, ver = self._verify_rebase(self.READY)
        self.addCleanup(self._git, self.clone, "rebase", "--abort")
        self.assertEqual(code, ro.EXIT_STOPPED)
        self.assertNotIn("verify", printed)
        cap.assert_not_called()
        ver.assert_not_called()

    def test_review_diff_restates_the_unverified_exit(self):
        # review_diff never imports this module, so it restates the code.
        self.assertEqual(rd.REBASE_UNVERIFIED, ro.EXIT_UNVERIFIED)
        self.assertEqual(rd.REBASE_UNPUSHED, ro.EXIT_UNPUSHED)

    def _run(self, *flags: str):
        out, err = io.StringIO(), io.StringIO()
        with (
            mock.patch.object(ro, "signing_probe", return_value=(1, "LOCKED")),
            redirect_stdout(out),
            redirect_stderr(err),
        ):
            code = ro.run(["rebase_overlap.py", "--base", "main", "--rebase", *flags])
        return code, json.loads(out.getvalue()), err.getvalue()

    def test_a_landed_rebase_pushes_the_rebased_head(self):
        code, printed, err = self._run()
        self.assertEqual(code, 0)
        self.assertTrue(printed["push"]["pushed"])
        head = self._git(self.clone, "rev-parse", "HEAD")
        self.assertEqual(self._git(self.upstream, "rev-parse", "feature"), head)
        self.assertIn("push: pushed origin/feature", err)

    def test_a_rebase_pushed_before_is_pushed_again_with_the_lease(self):
        self._git(self.clone, "push", "-q", "-u", "origin", "feature")
        code, printed, err = self._run()
        self.assertEqual(code, 0)
        self.assertIn("with lease over", printed["push"]["detail"])
        head = self._git(self.clone, "rev-parse", "HEAD")
        self.assertEqual(self._git(self.upstream, "rev-parse", "feature"), head)

    def test_no_push_leaves_the_landed_rebase_unpushed(self):
        with mock.patch.object(ro, "push_rebased") as pushed:
            code, printed, err = self._run("--no-push")
        self.assertEqual(code, 0)
        pushed.assert_not_called()
        self.assertEqual(printed["push"], {"pushed": False, "skipped": "--no-push"})
        self.assertIn("push: not run, --no-push", err)

    def test_a_red_verify_never_pushes(self):
        with mock.patch.object(ro, "push_rebased") as pushed:
            code, printed, err, _, _ = self._verify_rebase(
                self.READY, (1, "verify-head: RED lint")
            )
        self.assertEqual(code, ro.EXIT_UNVERIFIED)
        pushed.assert_not_called()
        self.assertFalse(printed["push"]["pushed"])
        self.assertIn("push: not run, the rebased head is not verified", err)

    def test_a_green_verify_pushes(self):
        with mock.patch.object(
            ro, "push_rebased", return_value={"pushed": True, "detail": "pushed x"}
        ) as pushed:
            code, printed, err, _, _ = self._verify_rebase(self.READY)
        self.assertEqual(code, 0)
        pushed.assert_called_once_with()
        self.assertIn("verify-head: GREEN abc | push: pushed x", err)

    def test_a_failed_push_exits_unpushed(self):
        import commit_push

        def refuse(branch):
            raise commit_push.Stop(1, f"push failed ({branch} rejected)")

        with mock.patch.object(commit_push, "push", side_effect=refuse):
            code, printed, err = self._run()
        self.assertEqual(code, ro.EXIT_UNPUSHED)
        self.assertFalse(printed["push"]["pushed"])
        self.assertIn("feature rejected", printed["push"]["detail"])
        self.assertIn("UNPUSHED; re-run `git push`", err)

    def test_an_up_to_date_branch_pushes_nothing(self):
        self._git(self.clone, "fetch", "-q", "origin", "main")
        self._git(self.clone, "rebase", "-q", "origin/main")
        with mock.patch.object(ro, "push_rebased") as pushed:
            code, printed, _ = self._run()
        self.assertEqual(code, 0)
        pushed.assert_not_called()
        self.assertNotIn("push", printed)

    def _audit(self, keep_ours: bool):
        argv = self._resolved_stop(keep_ours)
        out, err = io.StringIO(), io.StringIO()
        with (
            mock.patch.object(
                ro, "push_rebased", return_value={"pushed": True, "detail": "p"}
            ) as pushed,
            redirect_stdout(out),
            redirect_stderr(err),
        ):
            code = ro.run(argv)
        return code, json.loads(out.getvalue()), pushed

    def test_a_clean_audit_pushes_the_resolved_rebase(self):
        code, printed, pushed = self._audit(keep_ours=True)
        self.assertEqual(code, 0)
        pushed.assert_called_once_with()
        self.assertTrue(printed["push"]["pushed"])

    def test_an_incomplete_audit_keeps_the_rebase_unpushed(self):
        code, printed, pushed = self._audit(keep_ours=False)
        self.assertEqual(code, ro.EXIT_INCOMPLETE)
        pushed.assert_not_called()
        self.assertEqual(printed["push"]["skipped"], "an overlap merge is incomplete")

    def test_a_diverged_push_says_reconcile_never_force(self):
        line = ro.push_summary(
            {"pushed": False, "detail": "push failed (x)", "diverged": True}
        )
        self.assertIn("UNPUSHED; the remote holds work this branch lacks", line)
        self.assertIn("never force", line)

    def test_an_unexpected_push_error_is_reported_never_raised(self):
        import commit_push

        with mock.patch.object(commit_push, "push", side_effect=OSError("gone")):
            block = ro.push_rebased()
        self.assertEqual(block, {"pushed": False, "detail": "OSError: gone"})

    def test_no_push_without_a_rebase_is_a_usage_error(self):
        with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            ro.run(["rebase_overlap.py", "--base", "main", "--no-push"])

    def test_capture_reads_the_rebased_tree_without_a_fetch(self):
        self._git(self.clone, "fetch", "-q", "origin", "main")
        self._git(self.clone, "rebase", "-q", "origin/main")
        captured = ro.capture("main")
        self.assertEqual(set(captured), {"fingerprint", "head", "ready", "blockers"})
        self.assertEqual(captured["head"], self._git(self.clone, "rev-parse", "HEAD"))
        self.assertTrue(captured["fingerprint"])

    def test_a_rebase_git_refuses_is_a_failure_not_a_stop(self):
        with open("mine.md", "w", encoding="utf-8") as fh:
            fh.write("uncommitted\n")  # a dirty tree: git refuses to start
        code, block, err, _ = self._rebase()
        self.assertEqual((code, block["outcome"]), (1, "refused"))
        self.assertIn("REFUSED", err)
        self.assertFalse(ro.rebase_in_progress())

    def _conflicting_commit(self):
        with open("pnpm-lock.yaml", "w", encoding="utf-8") as fh:
            fh.write("this branch's lock\n")
        self._git(self.clone, "add", "pnpm-lock.yaml")
        self._git(self.clone, "commit", "-q", "-m", "lock")

    def test_a_conflict_the_prediction_misses_stops_mid_rebase(self):
        self._conflicting_commit()
        with mock.patch.object(ro, "predicted_conflicts", return_value=[]):
            code, block, err, _ = self._rebase()
        self.addCleanup(self._git, self.clone, "rebase", "--abort")
        self.assertEqual((code, block["outcome"]), (ro.EXIT_STOPPED, "stopped"))
        self.assertIn("STOPPED", err)
        self.assertTrue(ro.rebase_in_progress())

    def test_a_rebase_already_stopped_here_is_refused_before_anything(self):
        self._conflicting_commit()
        self._git(self.clone, "fetch", "-q", "origin", "main")
        with self.assertRaises(subprocess.CalledProcessError):
            self._git(self.clone, "rebase", "origin/main")
        self.addCleanup(self._git, self.clone, "rebase", "--abort")
        # The delta still reads 1 commit and a predicted conflict: no HELD.
        with mock.patch.object(
            ro, "capture_and_fetch", return_value=(self.fork_point, "origin/main")
        ):
            code, block, err, probe = self._rebase()
        self.assertEqual((code, block["outcome"]), (1, "in-progress"))
        self.assertIn("already stopped", err)
        probe.assert_not_called()

    def test_rebase_refuses_a_branch_other_than_head(self):
        with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            ro.run(["rebase_overlap.py", "--base", "main", "--rebase", "--branch", "x"])

    def test_an_overlap_that_merges_cleanly_still_rebases(self):
        with open("pnpm-lock.yaml", "w", encoding="utf-8") as fh:
            fh.write("pnpm-lock.yaml\n")  # the same bytes main added
        self._git(self.clone, "add", "pnpm-lock.yaml")
        self._git(self.clone, "commit", "-q", "-m", "lock")
        code, block, err, _ = self._rebase()
        self.assertEqual(code, 0)
        self.assertEqual(block["outcome"], "rebased")
        # The overlap file's merge was audited in the same call.
        self.assertEqual(
            block["completeness"],
            {
                "checked": 1,
                "skipped": [],
                "incomplete": [],
                "reworded": [],
                "acknowledged": [],
                "unused_acknowledgements": [],
            },
        )
        self.assertIn("1 overlap file(s) merged complete", err)

    def test_a_lost_line_after_a_clean_rebase_exits_incomplete(self):
        with open("pnpm-lock.yaml", "w", encoding="utf-8") as fh:
            fh.write("pnpm-lock.yaml\n")  # merges clean, as above
        self._git(self.clone, "add", "pnpm-lock.yaml")
        self._git(self.clone, "commit", "-q", "-m", "lock")
        lost = {"checked": 1, "skipped": [], "incomplete": [
            {"path": "pnpm-lock.yaml", "missing": ["x"]}
        ]}  # fmt: skip
        with mock.patch.object(ro, "completeness", return_value=lost) as audit:
            code, block, err, _ = self._rebase()
        # base, ours (the pre-rebase head), theirs (the new base tip).
        paths, base, _ours, theirs = audit.call_args.args
        self.assertEqual((paths, base, theirs), (["pnpm-lock.yaml"], self.fork_point,
                                                 "origin/main"))  # fmt: skip
        self.assertEqual((code, block["outcome"]), (ro.EXIT_INCOMPLETE, "rebased"))
        self.assertIn("INCOMPLETE merge", err)
        self.assertIn("pnpm-lock.yaml", err)
        self.assertIn(f"--audit {_ours}", block["next"])
        self.assertIn("--acknowledge '<line>'", err)

    def test_pr_prints_the_state_and_a_foreign_base_refuses_first(self):
        state = {
            "number": 7, "title": "t", "state": "OPEN", "isDraft": True,
            "baseRefName": "main", "headRefName": "feature", "mergeable": "MERGEABLE",
        }  # fmt: skip
        out, err = io.StringIO(), io.StringIO()
        with (
            mock.patch.object(ro, "pr_state", return_value=state) as read,
            redirect_stdout(out),
            redirect_stderr(err),
        ):
            code = ro.run(["rebase_overlap.py", "--base", "main", "--pr"])
        read.assert_called_once_with("")
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out.getvalue())["pr"], state)
        self.assertIn("pr: #7 OPEN draft, feature -> main, MERGEABLE", err.getvalue())

        before = self._git(self.clone, "rev-parse", "origin/main")
        stacked = dict(state, baseRefName="eng-1")
        with (
            mock.patch.object(ro, "pr_state", return_value=stacked),
            self.assertRaisesRegex(ReviewDiffError, "targets eng-1, not main"),
        ):
            ro.run(["rebase_overlap.py", "--base", "main", "--pr", "7", "--rebase"])
        # Refused before the fetch: the tracking ref did not move.
        self.assertEqual(self._git(self.clone, "rev-parse", "origin/main"), before)

    def test_an_up_to_date_branch_runs_nothing(self):
        self._git(self.clone, "fetch", "-q", "origin", "main")
        self._git(self.clone, "rebase", "-q", "origin/main")
        code, block, _, probe = self._rebase()
        self.assertEqual((code, block["outcome"]), (0, "up-to-date"))
        probe.assert_not_called()

    def test_the_toggle_reader_reads_off_only_from_an_explicit_false(self):
        for value, want in ((False, False), (True, True), (None, True)):
            with mock.patch.object(ro.dev_config, "get", return_value=value):
                self.assertIs(ro.opening_rebase_on(), want)
        error = ro.dev_config.DevConfigError("unreadable")
        with mock.patch.object(ro.dev_config, "get", side_effect=error):
            self.assertTrue(ro.opening_rebase_on())

    def test_a_stopped_rebase_beats_the_switched_off_skip(self):
        with (
            mock.patch.object(ro, "opening_rebase_on", return_value=False),
            mock.patch.object(ro, "rebase_in_progress", return_value=True),
        ):
            code, block, _, _ = self._rebase(extra=("--opening",))
        self.assertEqual((code, block["outcome"]), (1, "in-progress"))

    def test_a_probe_that_cannot_run_stops_before_the_rebase(self):
        code, block, _, _ = self._rebase(probe=(2, "signing-probe | cannot run: x"))
        self.assertEqual((code, block["outcome"]), (1, "probe-failed"))

    def test_rebase_needs_base(self):
        with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            ro.run(["rebase_overlap.py", "--from", "x", "--rebase"])


if __name__ == "__main__":
    unittest.main()
