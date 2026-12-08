"""Tests for ``node_staging.py``: the one door to the `staging` label.

A fake runner stands in for git and gh, answering by argv prefix and
recording every call, so each test asserts both the exit and whether a label
write was attempted.
"""

from __future__ import annotations

import io
import json
import os
import sys
import unittest
from contextlib import redirect_stderr, redirect_stdout

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import node_staging  # noqa: E402


def _pr(number=12, head="eng-1", labels=(), state="OPEN"):
    return json.dumps(
        {
            "number": number,
            "headRefName": head,
            "state": state,
            "labels": [{"name": name} for name in labels],
        }
    )


class FakeRun:
    def __init__(self, branch="eng-1", view=(0, _pr(), ""), edit=(0, "", "")):
        self.branch = branch
        self.view = view
        self.edit = edit
        self.calls = []

    def __call__(self, argv):
        self.calls.append(argv)
        if argv[:2] == ["git", "rev-parse"]:
            return 0, self.branch + "\n", ""
        if argv[:3] == ["gh", "pr", "view"]:
            return self.view
        if argv[:3] == ["gh", "pr", "edit"]:
            return self.edit
        raise AssertionError("unexpected call %r" % argv)

    def edits(self):
        return [c for c in self.calls if c[:3] == ["gh", "pr", "edit"]]


def _main(run, *argv):
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = node_staging.main(list(argv), run=run)
    return code, out.getvalue(), err.getvalue()


class NodeStagingTests(unittest.TestCase):
    def test_request_adds_the_label(self):
        run = FakeRun()
        code, out, _ = _main(run, "request")
        self.assertEqual(code, 0)
        self.assertEqual(
            run.edits(), [["gh", "pr", "edit", "12", "--add-label", "staging"]]
        )
        self.assertIn("requested", out)

    def test_withdraw_removes_the_label(self):
        run = FakeRun(view=(0, _pr(labels=("staging", "bug")), ""))
        code, _, _ = _main(run, "withdraw")
        self.assertEqual(code, 0)
        self.assertEqual(
            run.edits(), [["gh", "pr", "edit", "12", "--remove-label", "staging"]]
        )

    def test_request_with_label_present_is_a_no_op(self):
        run = FakeRun(view=(0, _pr(labels=("staging",)), ""))
        code, out, _ = _main(run, "request")
        self.assertEqual(code, 0)
        self.assertEqual(run.edits(), [])
        self.assertIn("already has", out)

    def test_withdraw_with_label_absent_is_a_no_op(self):
        run = FakeRun(view=(0, _pr(labels=("bug",)), ""))
        code, out, _ = _main(run, "withdraw")
        self.assertEqual(code, 0)
        self.assertEqual(run.edits(), [])
        self.assertIn("already lacks", out)

    def test_no_pr_for_the_current_branch_is_refused(self):
        run = FakeRun(view=(1, "", 'no pull requests found for branch "eng-1"'))
        code, _, err = _main(run, "request")
        self.assertEqual(code, 1)
        self.assertIn("no PR for eng-1", err)
        self.assertEqual(run.edits(), [])

    def test_a_pr_for_another_branch_is_refused(self):
        run = FakeRun(view=(0, _pr(number=99, head="eng-2"), ""))
        code, _, err = _main(run, "request", "--pr", "99")
        self.assertEqual(code, 1)
        self.assertIn("not the current branch eng-1", err)
        self.assertEqual(run.edits(), [])
        self.assertIn(["gh", "pr", "view", "99"], [c[:4] for c in run.calls])

    def test_the_current_branch_pr_number_is_accepted(self):
        run = FakeRun()
        code, _, _ = _main(run, "request", "--pr", "12")
        self.assertEqual(code, 0)
        self.assertEqual(len(run.edits()), 1)

    def test_a_closed_pr_is_refused(self):
        run = FakeRun(view=(0, _pr(state="MERGED"), ""))
        code, _, _ = _main(run, "request")
        self.assertEqual(code, 1)
        self.assertEqual(run.edits(), [])

    def test_detached_head_is_refused(self):
        code, _, err = _main(FakeRun(branch="HEAD"), "withdraw")
        self.assertEqual(code, 1)
        self.assertIn("detached", err)

    def test_a_failed_edit_is_a_failure(self):
        run = FakeRun(edit=(1, "", "HTTP 403"))
        code, _, err = _main(run, "request")
        self.assertEqual(code, 2)
        self.assertIn("HTTP 403", err)

    def test_a_missing_binary_is_a_failure_not_a_refusal(self):
        def run(argv):
            return node_staging._run(["/nonexistent/" + argv[0]] + argv[1:])

        code, _, err = _main(run, "request")
        self.assertEqual(code, 2)
        self.assertIn("did not run", err)

    def test_an_unresolvable_repository_is_a_failure(self):
        run = FakeRun(view=(1, "", "GraphQL: Could not resolve to a Repository"))
        code, _, _ = _main(run, "request")
        self.assertEqual(code, 2)

    def test_the_guard_lets_the_tool_through(self):
        """The tool's own invocation is an allowed neighbor of the guard."""
        hooks = os.path.join(
            os.path.dirname(
                os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
            ),
            "hooks",
        )
        sys.path.insert(0, hooks)
        try:
            import no_pointer_branch_access as guard
        finally:
            sys.path.remove(hooks)
        for command in ("request", "withdraw"):
            payload = {
                "tool_name": "Bash",
                "tool_input": {
                    "command": "python3 .claude/tools/node_staging.py " + command
                },
            }
            self.assertEqual(guard.evaluate(payload)[0], 0)


if __name__ == "__main__":
    unittest.main()
