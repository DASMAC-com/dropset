"""Stdlib ``unittest`` tests for ``ci_runs.py``.

The load-bearing properties: ``trigger`` makes one empty signed commit
without the skip trailer and pushes it as a plain fast-forward, refusing
before any commit on a locked signer, a remote ahead of this checkout or a
staged index; ``cancel-stale`` reads the head after the runs and never
cancels a run on that head or on the SHA just pushed. Every
``git`` / ``gh`` call goes through a scripted fake runner. Run via
``make tools-tests``.
"""

from __future__ import annotations

import io
import json
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

import ci_runs
from tests import dev_config_fixture

REPO = "o/r"
OLD, MID, HEAD, NEW = "a" * 40, "c" * 40, "b" * 40, "d" * 40


def pr_reply(sha, ref="eng-1"):
    return 0, json.dumps({"head": {"ref": ref, "sha": sha}}), ""


def runs_reply(*runs):
    return 0, json.dumps({"workflow_runs": list(runs)}), ""


def run(rid, sha, status="in_progress"):
    return {"id": rid, "head_sha": sha, "status": status}


class FakeRunner:
    """Answers each call from the first rule whose key is in the argv,
    consuming the rule's replies in order (the last one repeats)."""

    def __init__(self, rules):
        self.rules = [(key, list(replies)) for key, replies in rules]
        self.calls: list[list[str]] = []

    def __call__(self, argv):
        self.calls.append(argv)
        line = " ".join(argv)
        for key, replies in self.rules:
            if key in line:
                return replies.pop(0) if len(replies) > 1 else replies[0]
        raise AssertionError(f"unscripted call: {argv}")

    def cancelled(self):
        return [c[4].split("/")[-2] for c in self.calls if c[-1].endswith("/cancel")]

    def index(self, key):
        return next(i for i, c in enumerate(self.calls) if key in " ".join(c))


class CancelStaleTest(unittest.TestCase):
    def test_cancels_every_active_run_off_the_head(self):
        fake = FakeRunner(
            [
                ("/cancel", [(0, "", "")]),
                ("pulls/7", [pr_reply(HEAD)]),
                (
                    "actions/runs",
                    [
                        runs_reply(
                            run(1, OLD, "queued"),
                            run(2, MID),
                            run(3, HEAD),
                            run(4, OLD, "completed"),
                        )
                    ],
                ),
            ]
        )
        line = ci_runs.cancel_stale(fake, REPO, 7)
        self.assertEqual(fake.cancelled(), ["1", "2"])
        self.assertIn("cancelled 2 of 3 active", line)
        self.assertIn(f"head {HEAD[:12]} kept", line)

    def test_the_head_is_read_after_the_runs(self):
        # The head moved to NEW between the list and the head read: NEW's
        # run was not listed, so nothing on the current head can be touched,
        # and HEAD's listed run is now the stale one.
        fake = FakeRunner(
            [
                ("/cancel", [(0, "", "")]),
                ("pulls/7", [pr_reply(HEAD), pr_reply(NEW)]),
                ("actions/runs", [runs_reply(run(3, HEAD))]),
            ]
        )
        ci_runs.cancel_stale(fake, REPO, 7)
        pulls = [i for i, c in enumerate(fake.calls) if "pulls/7" in c[2]]
        self.assertLess(fake.index("actions/runs"), pulls[-1])
        self.assertEqual(fake.cancelled(), ["3"])

    def test_a_run_on_the_current_head_is_never_cancelled(self):
        fake = FakeRunner(
            [
                ("pulls/7", [pr_reply(HEAD)]),
                ("actions/runs", [runs_reply(run(3, HEAD), run(5, HEAD, "queued"))]),
            ]
        )
        line = ci_runs.cancel_stale(fake, REPO, 7)
        self.assertEqual(fake.cancelled(), [])
        self.assertIn("cancelled 0 of 2", line)

    def test_the_runs_read_is_scoped_to_the_branch_and_event(self):
        fake = FakeRunner(
            [("pulls/7", [pr_reply(HEAD)]), ("actions/runs", [runs_reply()])]
        )
        ci_runs.cancel_stale(fake, REPO, 7)
        listing = fake.calls[fake.index("actions/runs")]
        self.assertIn("branch=eng-1", listing)
        self.assertIn("event=pull_request", listing)

    def test_a_run_finished_before_its_cancel_is_not_a_failure(self):
        fake = FakeRunner(
            [
                ("/cancel", [(1, "", "gh: Cannot cancel (HTTP 409)")]),
                ("pulls/7", [pr_reply(HEAD)]),
                ("actions/runs", [runs_reply(run(1, OLD))]),
            ]
        )
        self.assertIn("cancelled 1 of 1", ci_runs.cancel_stale(fake, REPO, 7))

    def test_a_failed_cancel_refuses(self):
        fake = FakeRunner(
            [
                ("/cancel", [(1, "", "HTTP 403")]),
                ("pulls/7", [pr_reply(HEAD)]),
                ("actions/runs", [runs_reply(run(1, OLD))]),
            ]
        )
        with self.assertRaisesRegex(ci_runs.Refused, "cancel failed for run"):
            ci_runs.cancel_stale(fake, REPO, 7)

    def test_bad_replies_refuse(self):
        for rules in (
            [("pulls/7", [(1, "", "HTTP 404")])],
            [("pulls/7", [(0, "not json", "")])],
            [("pulls/7", [(0, "{}", "")])],
            [("pulls/7", [pr_reply(HEAD)]), ("actions/runs", [(0, "{}", "")])],
        ):
            with self.assertRaises(ci_runs.Refused):
                ci_runs.cancel_stale(FakeRunner(rules), REPO, 7)


def trigger_rules(
    remote=OLD,
    pr_ref="eng-1",
    commit=(0, "", ""),
    ancestor=0,
    staged=0,
    push=(0, "", ""),
    cancel=(0, "", ""),
):
    return [
        ("symbolic-ref", [(0, "eng-1\n", "")]),
        ("ls-remote", [(0, f"{remote}\trefs/heads/eng-1\n" if remote else "", "")]),
        ("merge-base --is-ancestor", [(ancestor, "", "")]),
        ("diff --cached --quiet", [(staged, "", "")]),
        ("git commit", [commit]),
        ("rev-parse HEAD", [(0, HEAD + "\n", "")]),
        ("git push", [push]),
        ("git reset", [(0, "", "")]),
        ("/cancel", [cancel]),
        ("pulls/7", [pr_reply(HEAD, pr_ref)]),
        ("actions/runs", [runs_reply(run(1, OLD), run(2, HEAD))]),
    ]


def no_commit_or_push(fake):
    return not any(c[:2] in (["git", "commit"], ["git", "push"]) for c in fake.calls)


SIGNED = (0, "signing-probe | signed | 0123 (dangling, no ref moved)")
LOCKED = (1, "signing-probe | LOCKED | unlock the op-ssh-sign backend | x")

LOCAL_GREEN = "verify-head: GREEN sha=bbbbbbbbbbbb mode=full lint=local:green[l] ci=x"
LOCAL_RED = "verify-head: RED sha=bbbbbbbbbbbb mode=full lint=local:red[l:1: e] ci=x"
REMOTE_RED = "verify-head: RED sha=bbbbbbbbbbbb mode=full test=ci:red[Tests] ci=x"
NO_CHECKS = "verify-head: NO-CHECKS sha=bbbbbbbbbbbb mode=full ci=consulted"
TIMED_OUT = "verify-head: TIMEOUT sha=bbbbbbbbbbbb mode=full ci=consulted"


class CancelHeadTest(unittest.TestCase):
    def test_cancels_only_the_heads_unfinished_runs_across_workflows(self):
        fake = FakeRunner(
            [
                ("/cancel", [(0, "", "")]),
                ("pulls/7", [pr_reply(HEAD)]),
                (
                    "actions/runs",
                    [
                        runs_reply(
                            run(1, OLD),
                            run(2, HEAD),
                            run(3, HEAD),
                            run(4, HEAD, status="completed"),
                        )
                    ],
                ),  # fmt: skip
            ]
        )
        line = ci_runs.cancel_head(fake, REPO, 7, HEAD)
        self.assertEqual(fake.cancelled(), ["2", "3"])
        self.assertEqual(line, f"cancelled 2 head run(s) on {HEAD[:12]}")

    def test_a_failed_list_is_reported_never_raised(self):
        fake = FakeRunner(
            [("pulls/7", [pr_reply(HEAD)]), ("actions/runs", [(1, "", "HTTP 500")])]
        )
        line = ci_runs.cancel_head(fake, REPO, 7, HEAD)
        self.assertIn("head cancel failed", line)
        self.assertEqual(fake.cancelled(), [])

    def test_a_finished_run_409_is_no_failure(self):
        fake = FakeRunner(
            [
                ("/cancel", [(1, "", "HTTP 409")]),
                ("pulls/7", [pr_reply(HEAD)]),
                ("actions/runs", [runs_reply(run(2, HEAD))]),
            ]
        )
        self.assertNotIn("failed", ci_runs.cancel_head(fake, REPO, 7, HEAD))


class KnobTest(unittest.TestCase):
    def test_start_together_defaults_on_and_refuses_anything_but_a_toggle(self):
        self.assertTrue(ci_runs.start_together())
        dev_config_fixture.use(self, {ci_runs.START_KEY: False})
        self.assertFalse(ci_runs.start_together())
        for bad in ("true", 2, ""):
            dev_config_fixture.use(self, {ci_runs.START_KEY: bad})
            with self.assertRaisesRegex(ci_runs.Refused, ci_runs.START_KEY):
                ci_runs.start_together()

    def test_max_queued_remote_runs_defaults_to_12_and_takes_0(self):
        self.assertEqual(ci_runs.max_queued_remote_runs(), 12)
        dev_config_fixture.use(self, {ci_runs.QUEUED_KEY: 0})
        self.assertEqual(ci_runs.max_queued_remote_runs(), 0)
        for bad in (1.5, -1, "3"):
            dev_config_fixture.use(self, {ci_runs.QUEUED_KEY: bad})
            with self.assertRaisesRegex(ci_runs.Refused, ci_runs.QUEUED_KEY):
                ci_runs.max_queued_remote_runs()

    def test_an_unreadable_config_is_refused_by_name(self):
        dev_config_fixture.use(self).write_text("[gate\n", encoding="utf-8")
        with self.assertRaisesRegex(ci_runs.Refused, "unreadable"):
            ci_runs.start_together()


class TriggerTest(unittest.TestCase):
    def test_commits_signed_without_the_trailer_pushes_and_cancels(self):
        fake = FakeRunner(trigger_rules())
        line = ci_runs.trigger(fake, REPO, 7, probe=lambda: SIGNED)
        commit = fake.calls[fake.index("git commit")]
        self.assertEqual(
            commit,
            [
                "git",
                "commit",
                "--allow-empty",
                "-S",
                "-q",
                "-m",
                ci_runs.TRIGGER_SUBJECT,
            ],
        )
        self.assertNotIn("skip-checks", " ".join(commit))
        # A plain fast-forward: never a force of any kind.
        push = fake.calls[fake.index("git push")]
        self.assertEqual(push, ["git", "push", "-q", "origin", "eng-1"])
        ancestry = fake.calls[fake.index("merge-base")]
        self.assertEqual(ancestry[-2:], [OLD, "HEAD"])
        self.assertLess(fake.index("merge-base"), fake.index("git commit"))
        self.assertLess(fake.index("git push"), fake.index("actions/runs"))
        self.assertEqual(fake.cancelled(), ["1"])
        self.assertTrue(line.startswith(f"triggered {HEAD[:12]} on origin/eng-1"))

    def test_a_locked_signer_refuses_before_any_commit(self):
        fake = FakeRunner(trigger_rules())
        with self.assertRaisesRegex(ci_runs.Refused, "LOCKED"):
            ci_runs.trigger(fake, REPO, 7, probe=lambda: LOCKED)
        joined = [" ".join(c) for c in fake.calls]
        self.assertFalse(any("git commit" in c or "git push" in c for c in joined))

    def test_another_branch_refuses(self):
        fake = FakeRunner(trigger_rules(pr_ref="eng-2"))
        with self.assertRaisesRegex(ci_runs.Refused, "heads `eng-2`"):
            ci_runs.trigger(fake, REPO, 7, probe=lambda: SIGNED)

    def test_an_unpushed_branch_refuses(self):
        fake = FakeRunner(trigger_rules(remote=""))
        with self.assertRaisesRegex(ci_runs.Refused, "does not exist"):
            ci_runs.trigger(fake, REPO, 7, probe=lambda: SIGNED)

    def test_a_failed_commit_refuses_before_the_push(self):
        fake = FakeRunner(trigger_rules(commit=(1, "", "fatal: boom")))
        with self.assertRaisesRegex(ci_runs.Refused, "boom"):
            ci_runs.trigger(fake, REPO, 7, probe=lambda: SIGNED)
        self.assertFalse(any(c[:2] == ["git", "push"] for c in fake.calls))

    def test_a_remote_ahead_of_this_checkout_refuses_before_any_commit(self):
        fake = FakeRunner(trigger_rules(ancestor=1))
        with self.assertRaisesRegex(ci_runs.Refused, "lacks; pull or rebase"):
            ci_runs.trigger(fake, REPO, 7, probe=lambda: SIGNED)
        self.assertTrue(no_commit_or_push(fake))

    def test_a_staged_index_refuses_before_any_commit(self):
        fake = FakeRunner(trigger_rules(staged=1))
        with self.assertRaisesRegex(ci_runs.Refused, "staged changes"):
            ci_runs.trigger(fake, REPO, 7, probe=lambda: SIGNED)
        self.assertTrue(no_commit_or_push(fake))

    def test_a_failed_push_drops_the_trigger_commit(self):
        fake = FakeRunner(trigger_rules(push=(1, "", "rejected (non-fast-forward)")))
        with self.assertRaisesRegex(ci_runs.Refused, "non-fast-forward"):
            ci_runs.trigger(fake, REPO, 7, probe=lambda: SIGNED)
        reset = fake.calls[fake.index("git reset")]
        self.assertEqual(reset, ["git", "reset", "-q", "--soft", "HEAD~1"])
        self.assertLess(fake.index("git push"), fake.index("git reset"))
        self.assertFalse(any("actions/runs" in " ".join(c) for c in fake.calls))

    def test_a_failed_cancel_after_the_push_still_reports_the_trigger(self):
        fake = FakeRunner(trigger_rules(cancel=(1, "", "HTTP 403")))
        line = ci_runs.trigger(fake, REPO, 7, probe=lambda: SIGNED)
        self.assertTrue(line.startswith(f"triggered {HEAD[:12]}"), line)
        self.assertIn("cancel-stale failed", line)
        self.assertFalse(any(c[:2] == ["git", "reset"] for c in fake.calls))


class HeadLagTest(unittest.TestCase):
    def test_waits_for_the_pushed_head_then_cancels_the_old(self):
        sleeps = []
        fake = FakeRunner(
            [
                ("/cancel", [(0, "", "")]),
                # ref read, then two lagging head reads, then the pushed head
                (
                    "pulls/7",
                    [pr_reply(OLD), pr_reply(OLD), pr_reply(OLD), pr_reply(NEW)],
                ),
                ("actions/runs", [runs_reply(run(1, OLD), run(2, NEW))]),
            ]
        )
        line = ci_runs.cancel_stale(fake, REPO, 7, expect=NEW, sleep=sleeps.append)
        self.assertEqual(len(sleeps), 2)
        self.assertEqual(fake.cancelled(), ["1"])
        self.assertIn(f"head {NEW[:12]} kept", line)

    def test_a_head_that_never_catches_up_keeps_both(self):
        sleeps = []
        fake = FakeRunner(
            [
                ("pulls/7", [pr_reply(OLD)]),
                ("actions/runs", [runs_reply(run(1, OLD), run(2, NEW))]),
            ]
        )
        line = ci_runs.cancel_stale(fake, REPO, 7, expect=NEW, sleep=sleeps.append)
        self.assertIn(f"and pushed {NEW[:12]}", line)
        self.assertEqual(len(sleeps), ci_runs.HEAD_WAIT_TRIES)
        # A lagging read never cancels the run on the commit just pushed.
        self.assertEqual(fake.cancelled(), [])


class MainTest(unittest.TestCase):
    def call(self, argv, fake, probe=lambda: SIGNED):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = ci_runs.main(argv, runner=fake, probe=probe)
        return code, out.getvalue(), err.getvalue()

    def test_exit_codes_and_one_verdict_line(self):
        code, out, _ = self.call(["trigger", "--pr", "7"], FakeRunner(trigger_rules()))
        self.assertEqual(code, 0)
        self.assertEqual(len(out.splitlines()), 1)
        self.assertTrue(out.startswith("ci-runs | triggered"))
        code, _, err = self.call(
            ["trigger", "--pr", "7"], FakeRunner(trigger_rules()), probe=lambda: LOCKED
        )
        self.assertEqual(code, 1)
        self.assertTrue(err.startswith("ci-runs | refused | signing-probe | LOCKED"))
        code, out, _ = self.call(
            ["cancel-stale", "--pr", "7", "--repo", REPO],
            FakeRunner(
                [("pulls/7", [pr_reply(HEAD)]), ("actions/runs", [runs_reply()])]
            ),
        )
        self.assertEqual(code, 0)
        self.assertIn("cancelled 0 of 0", out)

    def test_usage_is_exit_2(self):
        with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as caught:
            ci_runs.main(["trigger"], runner=FakeRunner([]))
        self.assertEqual(caught.exception.code, 2)

    def test_a_body_that_fails_its_scan_refuses_the_gate_and_leaves_its_line(self):
        calls: list[list[str]] = []

        def runner(argv):
            calls.append(argv)
            if argv[1:2] and argv[1].endswith("no_ai_attribution.py"):
                return 1, "", "Blocked: attribution"
            return 0, "", ""

        with tempfile.TemporaryDirectory() as tmp:
            verdict = Path(tmp) / "ci.json"
            line = Path(f"{verdict}.line")
            line.write_text("stale\n")  # an earlier run's line is cleared
            code, _, err = self.call(
                ["gate", "--pr", "7", "--base", "main", "--body-file", "b.md",
                 "--snapshot", str(Path(tmp) / "s.diff"),
                 "--verdict-out", str(verdict)],
                runner,
            )  # fmt: skip
            self.assertEqual(code, 2)
            self.assertIn("body scan exit 1", err)
            self.assertEqual(line.read_text().splitlines()[-1], "[exited with code 2]")
            self.assertNotIn("stale", line.read_text())
        # Only the scan ran: nothing was written, signed or triggered.
        self.assertFalse(any(c[0] == "gh" for c in calls))
        self.assertFalse(any("rehearse" in " ".join(c) for c in calls))


class GateTest(unittest.TestCase):
    """``gate``: re-sign, then trigger, then wait, folded into one line."""

    def gate(
        self, resign, probe=lambda: SIGNED, verdict=None, fake=None, ready=False,
        local=(0, LOCAL_GREEN), config=None, entry_check=None, recheck=None,
        mark=None,
    ):  # fmt: skip
        import resign_branch

        if config is not None:
            dev_config_fixture.use(self, config)
        self.waited = []
        self.events = []  # "resign", "trigger", ("local", remote_started), "wait"

        def wait(repo, pr, base, snapshot, out):
            self.events.append("wait")
            self.waited.append((repo, pr, base, snapshot, out))
            if isinstance(verdict, Exception):
                raise verdict
            return verdict

        def resigner(base, push):
            self.events.append("resign")
            if isinstance(resign, Exception):
                raise resign
            return resign

        def racer(repo, pr, remote_started):
            if any(c[:2] == ["git", "push"] for c in self.fake.calls):
                self.events.append("trigger")
            self.events.append(("local", remote_started))
            return local

        self.fake = fake or FakeRunner(trigger_rules())
        self.resign_prefix = resign_branch.PREFIX
        self.records = []
        ticks = iter(range(0, 10_000, 30))  # each clock read is 30 s on
        return ci_runs.gate(
            self.fake, REPO, 7, "main", "s.diff", self.out, probe, resigner, wait,
            ready=ready, local=racer,
            record=lambda facts, since: self.records.append(facts),
            clock=lambda: next(ticks), entry_check=entry_check, recheck=recheck,
            mark=mark,
        )  # fmt: skip

    GREEN_VERDICT = {"conclusion": "pass", "hint": {"gate": "green", "do": "print"}}

    def test_a_green_line_carries_the_counts_and_the_recheck(self):
        verdict = {**self.GREEN_VERDICT, "counts": {"pass": 12, "fail": 0}}
        code, line = self.gate(
            (0, "resign-branch | x"), verdict=verdict,
            recheck=lambda: "fresh: base fresh, fingerprint unchanged",
        )  # fmt: skip
        self.assertEqual(code, 0, line)
        self.assertIn("-> green: print | pass 12, fail 0 | verdict: ", line)
        self.assertTrue(line.endswith(" | fresh: base fresh, fingerprint unchanged"))

    def test_a_raising_recheck_keeps_the_green_exit_and_the_record(self):
        def boom():
            raise AttributeError("'str' object has no attribute 'get'")

        code, line = self.gate(
            (0, "resign-branch | x"), verdict=self.GREEN_VERDICT, recheck=boom
        )
        self.assertEqual(code, 0, line)
        self.assertTrue(line.endswith("| fresh: unread, 'str' object has no "
                                      "attribute 'get'"), line)  # fmt: skip
        self.assertEqual(len(self.records), 1)

    def test_a_conflicting_line_names_the_base_gain(self):
        verdict = {"conclusion": "conflicting", "base_gained_total": 4,
                   "hint": {"gate": "blocking", "do": "rebase"}}  # fmt: skip
        _, line = self.gate((0, "resign-branch | x"), verdict=verdict)
        self.assertIn("| base gained 4 commit(s) |", line)

    def test_a_red_line_names_the_failures_and_runs_no_recheck(self):
        steps = [
            {"check": f"c{i}", "step": "test", "next_command": f"cmd {i}"}
            for i in range(4)
        ]
        verdict = {
            "conclusion": "fail",
            "hint": {"gate": "blocking", "do": "fix"},
            "failing": [{"name": "tools"}, {"name": "lint"}],
            "failed_steps": steps,
            "unregistered_required": ["sdk"],
        }
        recheck = mock.Mock(return_value="fresh: x")
        code, line = self.gate(
            (0, "resign-branch | x"), verdict=verdict, recheck=recheck
        )
        self.assertEqual(code, 1, line)
        recheck.assert_not_called()
        self.assertIn("| failing: tools, lint | c0 / test: cmd 0 |", line)
        self.assertIn("c2 / test: cmd 2 | 1 more failed step(s) in the file", line)
        self.assertNotIn("cmd 3", line)
        self.assertIn("| never registered: sdk", line)

    def freshness(self, reply, reviewed="ff"):
        with mock.patch.object(ci_runs, "tool_json", return_value=reply) as read:
            seg = ci_runs.freshness("main", reviewed)
        read.assert_called_once_with(
            ci_runs.REVIEW_TOOL, ["--base", "main", "--gate-only"], "the re-check"
        )
        return seg

    def test_freshness_reports_a_fresh_base_and_the_fingerprint(self):
        fresh = {"base_fresh": True, "fingerprint": "ff", "ready": True}
        self.assertEqual(
            self.freshness(fresh), "fresh: base fresh, fingerprint unchanged"
        )
        moved = dict(fresh, fingerprint="ee")
        self.assertIn("fingerprint CHANGED to ee", self.freshness(moved))
        self.assertIn("fresh, fingerprint ff", self.freshness(fresh, reviewed=None))

    def test_freshness_reports_a_stale_base_and_its_reruns(self):
        stale = {
            "base_fresh": False,
            "base_ahead": ["a x", "b y"],
            "rebase_overlap": {
                "rerun": {
                    "lint": {"run": True},
                    "skill_size": {"run": False},
                    "may_enqueue_unverified": {"run": True},
                }
            },
            "fingerprint": "ff",
            "ready": False,
            "blockers": ["base is stale"],
        }
        self.assertEqual(
            self.freshness(stale),
            "fresh: base STALE, 2 commit(s) behind, may enqueue unverified: yes, "
            "re-run: lint, fingerprint unchanged, NOT ready: base is stale",
        )

    def test_a_busy_base_enqueues_only_on_an_unchanged_green(self):
        def reply(may=True, skill_size=False, fingerprint="ff", extra=()):
            return {
                "base_fresh": False,
                "base_ahead": ["a x"],
                "rebase_overlap": {
                    "rerun": {
                        "skill_size": {"run": skill_size},
                        "may_enqueue_unverified": {"run": may},
                    }
                },
                "fingerprint": fingerprint,
                "ready": False,
                "blockers": [
                    "origin/main has 1 commit(s) HEAD lacks and they interact "
                    "with this branch (base changed the lint config)",
                    *extra,
                ],
            }

        busy = self.freshness(reply())
        self.assertIn("busy base: enqueue", busy)
        self.assertNotIn("NOT ready", busy)
        for held in (
            reply(may=False),
            reply(skill_size=True),
            reply(fingerprint="ee"),
        ):
            seg = self.freshness(held)
            self.assertNotIn("busy base", seg)
            self.assertIn("NOT ready: origin/main", seg)
        # No green to stand on (`commit_push.py --fresh`): never a busy base.
        self.assertNotIn("busy base", self.freshness(reply(), reviewed=None))
        # Any other blocker still holds the enqueue.
        other = self.freshness(reply(extra=["fetch failed"]))
        self.assertNotIn("busy base", other)
        self.assertIn("NOT ready: fetch failed", other)

    def test_a_terminal_session_reads_an_interacting_stale_base_as_enqueue(self):
        stale = {
            "base_fresh": False,
            "base_ahead": ["a x", "b y", "c z"],
            "fingerprint": "ff",
            "ready": False,
            "blockers": [
                "origin/main has 3 commit(s) HEAD lacks and they interact with "
                "this branch (both changed cfg/dictionary.txt)"
            ],
        }
        with mock.patch.object(ci_runs, "tool_json", return_value=stale):
            terminal = ci_runs.freshness("main", "ff", terminal=True)
            live = ci_runs.freshness("main", "ff")
        self.assertIn("terminal: enqueue, the merge queue", terminal)
        self.assertNotIn("NOT ready", terminal)
        self.assertNotIn("terminal:", live)
        self.assertIn("NOT ready: origin/main has 3 commit(s)", live)

    def test_a_terminal_session_still_shows_a_blocker_that_is_not_the_base(self):
        stale = {
            "base_fresh": False,
            "base_ahead": ["a x"],
            "fingerprint": "ff",
            "ready": False,
            "blockers": [
                "origin/main has 1 commit(s) HEAD lacks and they interact with "
                "this branch (both changed x)",
                "no files changed between origin/main and HEAD — nothing to review",
            ],
        }
        with mock.patch.object(ci_runs, "tool_json", return_value=stale):
            seg = ci_runs.freshness("main", "ff", terminal=True)
        self.assertIn("NOT ready: no files changed", seg)
        self.assertNotIn("terminal: enqueue", seg)

    def test_the_filtered_blocker_text_is_the_one_review_diff_emits(self):
        self.assertIn(
            ci_runs.INTERACTING_BASE_BLOCKER,
            ci_runs.REVIEW_TOOL.read_text(encoding="utf-8"),
        )

    def test_freshness_says_when_it_cannot_read(self):
        with mock.patch.object(
            ci_runs, "tool_json", side_effect=ci_runs.Refused("the re-check boom")
        ):
            self.assertEqual(
                ci_runs.freshness("main", "ff"), "fresh: unread, the re-check boom"
            )

    def test_a_entry_check_segment_leads_the_line(self):
        code, line = self.gate(
            (0, "resign-branch | x"), verdict=self.GREEN_VERDICT,
            entry_check=lambda: "reviewed fingerprint ff at aa | mergeable",
        )  # fmt: skip
        self.assertEqual(code, 0, line)
        self.assertTrue(line.startswith("gate | reviewed fingerprint ff at aa | "
                                        "mergeable | x | "), line)  # fmt: skip

    def test_a_refused_entry_check_moves_and_records_nothing(self):
        def refused():
            raise ci_runs.Refused("capture not ready: stale")

        code, line = self.gate((0, "resign-branch | x"), entry_check=refused)
        self.assertEqual(code, 2)
        self.assertEqual(line, "gate | capture not ready: stale, nothing moved")
        self.assertEqual((self.events, self.fake.calls, self.records), ([], [], []))

    def test_the_default_order_is_resign_trigger_then_the_race(self):
        code, line = self.gate((0, "resign-branch | x"), verdict=self.GREEN_VERDICT)
        self.assertEqual(code, 0, line)
        self.assertEqual(self.events, ["resign", "trigger", ("local", True), "wait"])
        self.assertIn(f"raced | {LOCAL_GREEN}", line)
        # The trigger commit itself is unchanged by the new order.
        commit = self.fake.calls[self.fake.index("git commit")]
        self.assertEqual(commit[-1], ci_runs.TRIGGER_SUBJECT)

    def test_flag_0_reproduces_the_local_first_order(self):
        code, line = self.gate(
            (0, "resign-branch | x"), verdict=self.GREEN_VERDICT,
            config={ci_runs.START_KEY: False},
        )  # fmt: skip
        self.assertEqual(code, 0, line)
        self.assertEqual(self.events, [("local", False), "resign", "wait"])
        self.assertLess(self.fake.index("git push"), len(self.fake.calls))

    def test_the_flag_is_read_at_each_gate(self):
        path = dev_config_fixture.use(self, {ci_runs.START_KEY: False})
        self.gate((0, "resign-branch | x"), verdict=self.GREEN_VERDICT)
        self.assertEqual(self.events[0], ("local", False))
        # Changed between gates, no relaunch.
        path.write_text("[gate]\nstart_together = true\n", encoding="utf-8")
        self.gate((0, "resign-branch | x"), verdict=self.GREEN_VERDICT)
        self.assertEqual(self.events[0], "resign")

    def test_a_refused_knob_moves_nothing(self):
        for config in ({ci_runs.START_KEY: "yes"}, {ci_runs.QUEUED_KEY: -1}):
            code, line = self.gate((0, "resign-branch | x"), config=config)
            self.assertEqual(code, 2)
            self.assertRegex(line, "is refused|unreadable")
            self.assertEqual(self.events, [])
            self.assertEqual(self.fake.calls, [])

    def test_a_local_first_red_signs_and_triggers_nothing(self):
        code, line = self.gate(
            (0, "resign-branch | x"), local=(1, LOCAL_RED),
            config={ci_runs.START_KEY: False},
        )  # fmt: skip
        self.assertEqual(code, 4)
        self.assertEqual(self.events, [("local", False)])
        self.assertIn("nothing triggered", line)

    def test_a_local_red_in_the_race_cancels_the_head_runs(self):
        code, line = self.gate((0, "resign-branch | x"), local=(1, LOCAL_RED))
        self.assertEqual(code, 4)
        self.assertNotIn("wait", self.events)
        # The trigger's stale cancel took run 1 (OLD); the head cancel run 2.
        self.assertEqual(self.fake.cancelled(), ["1", "2"])
        self.assertIn(f"cancelled 1 head run(s) on {HEAD[:12]}", line)

    def test_a_remote_red_cancels_the_failed_jobs_own_run_too(self):
        code, line = self.gate((0, "resign-branch | x"), local=(1, REMOTE_RED))
        self.assertEqual(code, 4)
        # Run 2 is the head's, the failed job's run among them: cancelled.
        self.assertIn("2", self.fake.cancelled())
        self.assertIn("test=ci:red[Tests]", line)

    def test_a_failed_head_cancel_is_reported_never_a_refusal(self):
        fake = FakeRunner(trigger_rules(cancel=(1, "", "HTTP 403")))
        code, line = self.gate((0, "resign-branch | x"), local=(1, LOCAL_RED),
                               fake=fake)  # fmt: skip
        self.assertEqual(code, 4)
        self.assertIn("head cancel failed for run(s) 2, they finish", line)

    def test_a_head_that_registered_no_check_is_refused(self):
        code, line = self.gate((0, "resign-branch | x"), local=(1, NO_CHECKS))
        self.assertEqual(code, 2)
        self.assertIn("registered no check, refused", line)
        self.assertEqual(self.waited, [])
        # A run queued with no check run yet is cancelled on the head too.
        self.assertEqual(self.fake.cancelled(), ["1", "2"])

    def test_a_failed_head_read_after_the_trigger_is_a_refusal(self):
        rules = trigger_rules()
        rules[5] = ("rev-parse HEAD", [(0, HEAD + "\n", ""), (1, "", "fatal: x")])
        code, line = self.gate((0, "resign-branch | x"), fake=FakeRunner(rules))
        self.assertEqual(code, 2)
        self.assertIn("cannot read HEAD", line)
        self.assertNotIn(("local", True), self.events)

    def test_a_green_for_another_sha_is_refused_in_either_order(self):
        other = LOCAL_GREEN.replace("b" * 12, "c" * 12)
        for config in ({}, {ci_runs.START_KEY: False}):
            code, line = self.gate(
                (0, "resign-branch | x"), local=(0, other), config=config
            )
            self.assertEqual(code, 4, line)
            self.assertIn(f"GREEN is for {'c' * 12}, not head {'b' * 12}", line)
            self.assertEqual(self.waited, [])
            self.assertEqual(self.records[-1]["outcome"], ci_runs.OTHER)

    def test_a_green_with_an_unreadable_head_is_refused(self):
        rules = trigger_rules()
        rules[5] = ("rev-parse HEAD", [(1, "", "fatal: x")])
        code, line = self.gate(
            (0, "resign-branch | x"),
            fake=FakeRunner(rules),
            config={ci_runs.START_KEY: False},
        )
        self.assertEqual(code, 4, line)
        self.assertIn("cannot read HEAD after the verdict", line)
        self.assertEqual(self.waited, [])

    def test_a_head_that_moved_during_the_race_is_refused(self):
        # The verdict names the new head while the run was started on the old
        # one, or it names the old head and HEAD has moved on.
        moved = "c" * 40
        for sha in (moved, HEAD):
            rules = trigger_rules()
            reads = [(0, f"{head}\n", "") for head in (HEAD, HEAD, moved)]
            rules[5] = ("rev-parse HEAD", reads)
            verdict = LOCAL_GREEN.replace("b" * 12, sha[:12])
            code, line = self.gate(
                (0, "resign-branch | x"), local=(0, verdict), fake=FakeRunner(rules)
            )
            self.assertEqual(code, 4, line)
            self.assertIn("refused", line)
            self.assertEqual(self.waited, [])

    def test_a_timed_out_race_cancels_nothing_and_waits_on_nothing(self):
        code, line = self.gate((0, "resign-branch | x"), local=(1, TIMED_OUT))
        self.assertEqual(code, 4)
        self.assertIn("nothing cancelled", line)
        self.assertEqual(self.fake.cancelled(), ["1"])  # the stale cancel only

    def test_a_locked_signer_runs_the_local_gate_and_holds_the_trigger(self):
        code, line = self.gate((1, "resign-branch | 2 unsigned, nothing moved"))
        self.assertEqual(code, 3)
        self.assertEqual(self.events, ["resign", ("local", False)])
        self.assertIn(f"signer locked, local first | {LOCAL_GREEN}", line)
        self.assertTrue(no_commit_or_push(self.fake))

    def test_a_locked_signer_with_a_local_red_reports_the_red(self):
        code, line = self.gate((1, "resign-branch | 2 unsigned"), local=(1, LOCAL_RED))
        self.assertEqual(code, 4)
        self.assertIn("held", line)
        self.assertTrue(no_commit_or_push(self.fake))

    def test_a_locked_trigger_probe_runs_the_local_gate_once(self):
        code, _ = self.gate(
            (0, "resign-branch | nothing to sign"), probe=lambda: LOCKED,
            config={ci_runs.START_KEY: False},
        )  # fmt: skip
        self.assertEqual(code, 3)
        self.assertEqual(self.events, [("local", False), "resign"])

    def test_ready_flips_the_draft_after_the_trigger_and_before_the_wait(self):
        verdict = {"conclusion": "pass", "hint": {"gate": "green", "do": "print"}}
        fake = FakeRunner([("pr ready", [(0, "", "")]), *trigger_rules()])
        code, line = self.gate((0, "resign-branch | x"), verdict=verdict, fake=fake,
                               ready=True)  # fmt: skip
        self.assertEqual(code, 0)
        self.assertIn(["gh", "pr", "ready", "7", "--repo", REPO], fake.calls)
        self.assertLess(fake.index("git push"), fake.index("pr ready"))
        self.assertIn("marked ready", line)
        self.assertEqual(len(self.waited), 1)

    def _mark(self, state="In Progress", fail=False):
        self.writes = []

        def writer(issue, to):
            if fail:
                raise RuntimeError("linear down")
            self.writes.append((issue, to))

        return ci_runs.IssueMark("ENG-7", reader=lambda _i: state, writer=writer)

    def test_the_ready_flip_writes_in_review_and_names_the_terminal_state(self):
        verdict = {"conclusion": "pass", "hint": {"gate": "green", "do": "print"}}
        fake = FakeRunner([("pr ready", [(0, "", "")]), *trigger_rules()])
        code, line = self.gate((0, "resign-branch | x"), verdict=verdict, fake=fake,
                               ready=True, mark=self._mark())  # fmt: skip
        self.assertEqual(code, 0)
        self.assertEqual(self.writes, [("ENG-7", "In Review")])
        self.assertIn("marked ready | terminal: In Review", line)

    def test_linear_down_at_the_green_is_a_note_and_leaves_the_exit(self):
        verdict = {"conclusion": "pass", "hint": {"gate": "green", "do": "print"}}
        fake = FakeRunner([("pr ready", [(0, "", "")]), *trigger_rules()])
        code, line = self.gate((0, "resign-branch | x"), verdict=verdict, fake=fake,
                               ready=True, mark=self._mark(fail=True))  # fmt: skip
        self.assertEqual(code, 0)
        self.assertIn("terminal: In Review not written (linear down)", line)

    def test_a_local_red_writes_no_mark_and_leaves_the_draft(self):
        fake = FakeRunner([("pr ready", [(0, "", "")]), *trigger_rules()])
        code, _ = self.gate((0, "resign-branch | x"), fake=fake, ready=True,
                            local=(1, LOCAL_RED), mark=self._mark())  # fmt: skip
        self.assertEqual(code, 4)
        self.assertEqual(self.writes, [])
        self.assertFalse(any("ready" in c for c in fake.calls))

    def test_entry_leaves_terminal_when_the_issue_reads_in_review(self):
        verdict = {"conclusion": "pass", "hint": {"gate": "green", "do": "print"}}
        fake = FakeRunner([("pr ready", [(0, "", "")]), *trigger_rules()])
        code, line = self.gate((0, "resign-branch | x"), verdict=verdict, fake=fake,
                               ready=True, mark=self._mark(state="In Review"))  # fmt: skip
        self.assertEqual(code, 0)
        # In Progress at entry, then back to In Review at the local green.
        self.assertEqual(
            self.writes, [("ENG-7", "In Progress"), ("ENG-7", "In Review")]
        )
        self.assertIn("left terminal: In Progress", line)

    def test_a_gate_without_ready_never_leaves_terminal(self):
        # Nothing would write In Review back, so entry leaves it alone.
        verdict = {"conclusion": "pass", "hint": {"gate": "green", "do": "print"}}
        self.gate((0, "resign-branch | x"), verdict=verdict,
                  mark=self._mark(state="In Review"))  # fmt: skip
        self.assertEqual(self.writes, [])

    def test_branch_mark_names_the_issue_from_the_branch(self):
        fake = FakeRunner([("rev-parse --abbrev-ref", [(0, "eng-3087\n", "")])])
        self.assertEqual(ci_runs.branch_mark(fake).issue, "ENG-3087")
        other = FakeRunner([("rev-parse --abbrev-ref", [(0, "main\n", "")])])
        self.assertIsNone(ci_runs.branch_mark(other))

    def test_entry_writes_nothing_for_an_in_progress_issue(self):
        verdict = {"conclusion": "pass", "hint": {"gate": "green", "do": "print"}}
        self.gate((0, "resign-branch | x"), verdict=verdict, mark=self._mark())
        self.assertEqual(self.writes, [])

    def test_a_failed_ready_flip_waits_on_nothing(self):
        fake = FakeRunner([("pr ready", [(1, "", "no access")]), *trigger_rules()])
        code, line = self.gate((0, "resign-branch | x"), fake=fake, ready=True)
        self.assertEqual(code, 2)
        self.assertIn("ready flip failed", line)
        self.assertEqual(self.waited, [])

    def test_a_red_race_leaves_the_draft_alone(self):
        fake = FakeRunner([("pr ready", [(0, "", "")]), *trigger_rules()])
        code, _ = self.gate((0, "resign-branch | x"), fake=fake, ready=True,
                            local=(1, LOCAL_RED))  # fmt: skip
        self.assertEqual(code, 4)
        self.assertFalse(any("ready" in c for c in fake.calls))

    def test_a_trigger_refusal_leaves_the_draft_alone(self):
        fake = FakeRunner([("pr ready", [(0, "", "")]), *trigger_rules(staged=1)])
        code, _ = self.gate((0, "resign-branch | x"), fake=fake, ready=True)
        self.assertEqual(code, 2)
        self.assertFalse(any("ready" in c for c in fake.calls))

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.out = Path(tmp.name) / "ci.json"

    def test_a_verdict_path_that_cannot_be_cleared_moves_nothing(self):
        self.out.mkdir()  # unlink() on a directory raises
        code, line = self.gate((0, "resign-branch | x"))
        self.assertEqual(code, 2)
        self.assertIn("nothing moved", line)
        self.assertEqual(self.fake.calls, [])
        self.assertEqual(self.waited, [])

    def test_a_stale_verdict_file_is_cleared_before_the_wait(self):
        self.out.write_text('{"conclusion": "pass"}\n')
        code, line = self.gate(
            (0, "resign-branch | x"), verdict=ci_runs.Refused("no verdict (boom)")
        )
        self.assertEqual(code, 1)
        self.assertFalse(self.out.exists())
        self.assertIn("no verdict written", line)

    def test_a_green_verdict_exits_0_on_one_line(self):
        verdict = {"conclusion": "pass", "hint": {"gate": "green", "do": "print"}}
        code, line = self.gate(
            (0, "resign-branch | nothing to sign | origin/eng-1 already matches"),
            verdict=verdict,
        )
        self.assertEqual(code, 0)
        self.assertEqual(len(line.splitlines()), 1)
        self.assertTrue(line.startswith("gate | nothing to sign |"), line)
        self.assertNotIn(self.resign_prefix, line)
        self.assertIn(f"triggered {HEAD[:12]}", line)
        self.assertIn(f"checks pass -> green: print | verdict: {self.out}", line)
        self.assertEqual(self.waited, [(REPO, 7, "main", "s.diff", self.out)])

    def test_a_failing_verdict_exits_1_and_names_the_file(self):
        verdict = {"conclusion": "fail", "hint": {"gate": "blocking", "do": "fix"}}
        code, line = self.gate((0, "resign-branch | x"), verdict=verdict)
        self.assertEqual(code, 1)
        self.assertIn(f"checks fail -> blocking: fix | verdict: {self.out}", line)

    #: A gate's checks in ``gh pr checks --json``'s shape: every required
    #: check green, the token icon audit (not required) red.
    REQUIRED = ("Lint", "Lint (tools-tests)", "Tests", "SDK", "Semantic PR")
    NONREQUIRED_RED = [
        *({"name": n, "bucket": "pass"} for n in REQUIRED),
        {"name": "Token icon upstream audit", "bucket": "fail"},
    ]

    def wait_verdict(self, checks, required):
        """The verdict the wait builds from ``checks`` under ``required``."""
        import wait_for_checks as wfc

        verdict = {"watch_rounds": 1, **wfc.summarize(checks, required)}
        verdict["hint"] = wfc.action_hint(verdict)
        return verdict

    def test_a_non_required_red_neither_cancels_nor_fails_and_is_named(self):
        verdict = self.wait_verdict(self.NONREQUIRED_RED, set(self.REQUIRED))
        code, line = self.gate((0, "resign-branch | x"), verdict=verdict)
        self.assertEqual(code, 0, line)
        # Only the trigger's stale cancel ran (run 1, OLD): no head cancel.
        self.assertEqual(self.fake.cancelled(), ["1"])
        self.assertIn("checks pass -> green", line)
        self.assertIn("red, non-required: Token icon upstream audit", line)

    def test_a_non_required_pending_is_named_on_a_green_line(self):
        checks = [
            *({"name": n, "bucket": "pass"} for n in self.REQUIRED),
            {"name": "Explorer image", "bucket": "pending"},
        ]
        verdict = self.wait_verdict(checks, set(self.REQUIRED))
        code, line = self.gate((0, "resign-branch | x"), verdict=verdict)
        self.assertEqual(code, 0, line)
        self.assertIn("checks pass -> green", line)
        self.assertIn("pending, non-required: Explorer image", line)

    def test_a_required_red_still_cancels_and_exits_4(self):
        code, line = self.gate((0, "resign-branch | x"), local=(1, REMOTE_RED))
        self.assertEqual(code, 4)
        self.assertNotIn("wait", self.events)
        self.assertEqual(self.fake.cancelled(), ["1", "2"])

    def test_a_required_red_beside_a_non_required_one_still_fails(self):
        checks = [*self.NONREQUIRED_RED, {"name": "Tests (Postgres)", "bucket": "fail"}]
        verdict = self.wait_verdict(checks, {*self.REQUIRED, "Tests (Postgres)"})
        code, line = self.gate((0, "resign-branch | x"), verdict=verdict)
        self.assertEqual(code, 1, line)
        self.assertIn("checks fail -> blocking", line)
        self.assertIn("red, non-required: Token icon upstream audit", line)

    def test_a_failed_required_read_counts_the_non_required_red(self):
        verdict = self.wait_verdict(self.NONREQUIRED_RED, None)
        code, line = self.gate((0, "resign-branch | x"), verdict=verdict)
        self.assertEqual(code, 1, line)
        self.assertIn("checks fail -> blocking", line)

    def test_a_locked_resign_holds_before_any_trigger(self):
        code, line = self.gate((1, "resign-branch | 2 unsigned, nothing moved"))
        self.assertEqual(code, 3)
        self.assertIn("held, signer locked", line)
        self.assertTrue(no_commit_or_push(self.fake))
        self.assertEqual(self.waited, [])

    def test_a_locked_trigger_probe_holds_with_no_wait(self):
        code, line = self.gate(
            (0, "resign-branch | nothing to sign"), probe=lambda: LOCKED
        )
        self.assertEqual(code, 3)
        self.assertIn("held, signer locked", line)
        self.assertTrue(no_commit_or_push(self.fake))
        self.assertEqual(self.waited, [])
        # The default flag: the local gate runs once, local first, never raced.
        self.assertEqual(self.events, ["resign", ("local", False)])

    def test_a_resign_refusal_is_a_blocker(self):
        import resign_branch

        code, line = self.gate(resign_branch.Refused("a merge commit"))
        self.assertEqual(code, 2)
        self.assertIn("re-sign refused | a merge commit", line)
        self.assertEqual(self.waited, [])

    def test_a_trigger_refusal_that_is_not_the_signer_is_a_blocker(self):
        code, line = self.gate(
            (0, "resign-branch | x"), fake=FakeRunner(trigger_rules(staged=1))
        )
        self.assertEqual(code, 2)
        self.assertIn("trigger refused", line)
        self.assertEqual(self.waited, [])

    def test_a_wait_with_no_verdict_is_not_green(self):
        code, line = self.gate(
            (0, "resign-branch | x"), verdict=ci_runs.Refused("no verdict (boom)")
        )
        self.assertEqual(code, 1)
        self.assertIn("no verdict (boom)", line)


OLD_STAMP, NEW_STAMP = "2020-01-01T00:00:00Z", "2999-01-01T00:00:00Z"


def queued_reply(old, new=0):
    """``old`` runs queued long enough to count, ``new`` just created."""
    runs = [{"id": i, "created_at": OLD_STAMP} for i in range(old)]
    runs += [{"id": 100 + i, "created_at": NEW_STAMP} for i in range(new)]
    return 0, json.dumps({"workflow_runs": runs}), ""


def step(name, start, end, conclusion="success"):
    return {"name": name, "started_at": start, "completed_at": end,
            "conclusion": conclusion}  # fmt: skip


def at(clock):
    return f"2026-12-08T00:{clock}Z"


#: Two jobs that ran (90 s and 30 s waits) and one skipped; the first's
#: toolchain install took three minutes, so the run was cold.
GATE_JOBS = [
    {"created_at": at("00:00"), "started_at": at("01:30"),
     "completed_at": at("11:30"), "conclusion": "success",
     "runner_name": "GitHub Actions 1",
     "steps": [step("Run ./.github/actions/install-toolchain",
                    at("01:40"), at("04:40"))]},
    {"created_at": at("00:00"), "started_at": at("00:30"),
     "completed_at": at("05:30"), "conclusion": "success",
     "runner_name": "GitHub Actions 2",
     "steps": [step("Run Swatinem/rust-cache@d15", at("00:40"), at("01:00")),
               step("Post Run Swatinem/rust-cache@d15", at("05:00"),
                    at("05:01"))]},
    {"created_at": at("00:00"), "started_at": at("00:00"),
     "completed_at": at("00:00"), "conclusion": "skipped", "steps": []},
]  # fmt: skip


def facts_rules(jobs=None, queued=None):
    jobs = GATE_JOBS if jobs is None else jobs
    rules = [] if queued is None else [("status=queued", [queued])]
    return rules + [
        ("head_sha=", [runs_reply({"id": 9})]),
        ("/jobs", [(0, json.dumps({"jobs": jobs}), "")]),
    ]


class GateFallbackTest(unittest.TestCase):
    """The queued-run fallback and the gate record, on ``GateTest``'s
    harness (borrowed, so its own cases do not run twice)."""

    GREEN = GateTest.GREEN_VERDICT
    gate = GateTest.gate
    setUp = GateTest.setUp

    def fallback_gate(self, queued, config, **kw):
        fake = FakeRunner([*facts_rules(queued=queued), *trigger_rules()])
        return self.gate((0, "resign-branch | x"), verdict=self.GREEN, fake=fake,
                         config=config, **kw)  # fmt: skip

    def test_at_the_threshold_the_gate_runs_local_first(self):
        code, line = self.fallback_gate(queued_reply(3), {ci_runs.QUEUED_KEY: 3})
        self.assertEqual(code, 0, line)
        self.assertEqual(self.events, [("local", False), "resign", "wait"])
        self.assertIn("3 queued >= 3, local first", line)
        rec = self.records[-1]
        self.assertEqual((rec["order"], rec["fallback"], rec["queued"]),
                         ("local-first", True, 3))  # fmt: skip
        self.assertEqual(rec["flag"], 1)
        # Read once, as the gate started, and never again mid-gate.
        reads = [c for c in self.fake.calls if "status=queued" in " ".join(c)]
        self.assertEqual(len(reads), 1)
        self.assertEqual(self.fake.calls.index(reads[0]), 0)

    def test_a_triggered_gate_that_cannot_read_head_is_recorded(self):
        rules = trigger_rules()
        rules[5] = ("rev-parse HEAD", [(0, HEAD + "\n", ""), (1, "", "fatal: x")])
        code, _ = self.gate((0, "resign-branch | x"), fake=FakeRunner(rules))
        self.assertEqual(code, 2)
        self.assertEqual(self.records[-1]["outcome"], ci_runs.OTHER)

    def test_below_the_threshold_the_gate_starts_together(self):
        self.fallback_gate(queued_reply(2, new=5), {ci_runs.QUEUED_KEY: 3})
        self.assertEqual(self.events[0], "resign")
        rec = self.records[-1]
        # The five runs created just now are a neighbor's, not counted.
        self.assertEqual((rec["order"], rec["fallback"], rec["queued"]),
                         ("together", False, 2))  # fmt: skip

    def test_the_threshold_is_read_per_gate(self):
        self.fallback_gate(queued_reply(3), {ci_runs.QUEUED_KEY: 3})
        self.assertTrue(self.records[-1]["fallback"])
        # Changed between gates, no relaunch.
        self.fallback_gate(queued_reply(3), {ci_runs.QUEUED_KEY: 4})
        self.assertFalse(self.records[-1]["fallback"])

    def test_no_queue_read_under_flag_0_or_threshold_0(self):
        for config in ({ci_runs.START_KEY: False}, {ci_runs.QUEUED_KEY: 0}):
            self.fallback_gate(queued_reply(50), config)
            self.assertFalse(any("status=queued" in " ".join(c)
                                 for c in self.fake.calls))  # fmt: skip
            self.assertIsNone(self.records[-1]["queued"])
            self.assertFalse(self.records[-1]["fallback"])

    def test_a_failed_read_counts_as_zero_and_starts_together(self):
        self.fallback_gate((1, "", "HTTP 502"), {ci_runs.QUEUED_KEY: 1})
        self.assertEqual(self.events[0], "resign")
        self.assertIsNone(self.records[-1]["queued"])
        self.assertFalse(self.records[-1]["fallback"])

    def test_a_green_gate_records_its_facts(self):
        self.fallback_gate(queued_reply(0), {})
        rec = self.records[-1]
        self.assertEqual(rec["outcome"], ci_runs.GREEN)
        self.assertEqual((rec["pr"], rec["threshold"]), (7, 12))
        self.assertEqual(rec["local_s"], 30)  # one clock tick
        self.assertGreater(rec["wall_s"], rec["local_s"])
        self.assertEqual(rec["runner_wait_s"], 60)  # median of 90 and 30
        self.assertEqual(rec["remote_s"], 690)
        self.assertEqual(rec["runner_min"], 15.0)
        self.assertTrue(rec["cold"])
        self.assertNotIn("cancelled_runner_min", rec)

    def test_a_raced_local_red_records_the_cancelled_runner_minutes(self):
        self.fallback_gate(queued_reply(0), {}, local=(1, LOCAL_RED))
        rec = self.records[-1]
        self.assertEqual(rec["outcome"], ci_runs.RED_LOCAL)
        self.assertEqual(rec["cancelled_runner_min"], 15.0)

    def test_a_raced_remote_red_is_not_a_cancel_on_a_local_red(self):
        self.fallback_gate(queued_reply(0), {}, local=(1, REMOTE_RED))
        rec = self.records[-1]
        self.assertEqual(rec["outcome"], ci_runs.RED_REMOTE)
        self.assertNotIn("cancelled_runner_min", rec)

    def test_a_fallback_gate_red_locally_triggers_and_records(self):
        self.fallback_gate(queued_reply(5), {ci_runs.QUEUED_KEY: 2},
                           local=(1, LOCAL_RED))  # fmt: skip
        rec = self.records[-1]
        self.assertEqual((rec["outcome"], rec["fallback"]),
                         (ci_runs.RED_LOCAL, True))  # fmt: skip
        self.assertNotIn("runner_wait_s", rec)  # nothing triggered
        self.assertTrue(no_commit_or_push(self.fake))

    def test_a_refusal_before_anything_ran_records_nothing(self):
        import resign_branch

        self.gate(resign_branch.Refused("a merge commit"))
        self.assertEqual(self.records, [])

    def test_a_failing_remote_verdict_records_a_remote_red(self):
        fake = FakeRunner([*facts_rules(), *trigger_rules()])
        verdict = {"conclusion": "fail", "hint": {"gate": "blocking", "do": "fix"}}
        self.gate((0, "resign-branch | x"), verdict=verdict, fake=fake)
        self.assertEqual(self.records[-1]["outcome"], ci_runs.RED_REMOTE)


class QueuedRunsTest(unittest.TestCase):
    def test_only_runs_queued_long_enough_count(self):
        fake = FakeRunner([("status=queued", [queued_reply(4, new=3)])])
        self.assertEqual(ci_runs.queued_runs(fake, REPO), 4)
        call = fake.calls[0]
        self.assertIn(f"repos/{REPO}/actions/runs", call)
        self.assertIn("status=queued", call)

    def test_the_age_is_measured_from_now(self):
        from datetime import datetime, timezone

        fake = FakeRunner([("status=queued", [queued_reply(1)])])
        then = datetime(2020, 1, 1, 0, 0, 29, tzinfo=timezone.utc)
        self.assertEqual(ci_runs.queued_runs(fake, REPO, now=then), 0)
        later = datetime(2020, 1, 1, 0, 0, 30, tzinfo=timezone.utc)
        self.assertEqual(ci_runs.queued_runs(fake, REPO, now=later), 1)

    def test_a_failed_or_shapeless_read_is_none(self):
        for reply in ((1, "", "x"), (0, "{}", ""), (0, "nope", "")):
            fake = FakeRunner([("status=queued", [reply])])
            self.assertIsNone(ci_runs.queued_runs(fake, REPO))


class RemoteFactsTest(unittest.TestCase):
    def facts(self, jobs):
        return ci_runs.remote_facts(FakeRunner(facts_rules(jobs)), REPO, HEAD)

    def test_a_warm_run_is_not_cold(self):
        warm = [
            dict(
                GATE_JOBS[0],
                steps=[
                    step(
                        "Run ./.github/actions/install-toolchain",
                        at("01:40"),
                        at("02:00"),
                    )
                ],
            ),
            GATE_JOBS[1],
        ]
        self.assertFalse(self.facts(warm)["cold"])  # fmt: skip

    def test_a_cache_restore_that_restored_nothing_is_cold(self):
        empty = dict(
            GATE_JOBS[1],
            steps=[step("Run Swatinem/rust-cache@d15", at("00:40"), at("00:42"))],
        )
        self.assertTrue(self.facts([empty])["cold"])  # fmt: skip

    def test_a_running_job_is_pending_and_counted_to_now(self):
        from datetime import datetime, timezone

        running = dict(GATE_JOBS[1], completed_at=None, conclusion=None)
        now = datetime(2026, 12, 8, 1, tzinfo=timezone.utc)
        fake = FakeRunner(facts_rules([GATE_JOBS[0], running]))
        facts = ci_runs.remote_facts(fake, REPO, HEAD, now=now)
        # A job the wait did not block on can still run: the duration is
        # over the completed jobs, and the pending one is counted.
        self.assertEqual((facts["remote_s"], facts["pending_jobs"]), (690, 1))
        # 10 min for the finished job, 59.5 for the one counted to now.
        self.assertEqual(facts["runner_min"], 69.5)

    def test_a_queued_job_with_no_runner_is_in_no_wait(self):
        # GitHub stamps a queued job's started_at at about its creation,
        # with no runner_name yet: a 0 s wait and runner-minutes it never
        # spent, unless it is left out.
        queued = dict(GATE_JOBS[1], started_at=at("00:00"), completed_at=None,
                      conclusion=None, runner_name=None)  # fmt: skip
        facts = self.facts([GATE_JOBS[0], queued])
        self.assertEqual(facts["runner_wait_s"], 90)
        self.assertEqual(facts["runner_min"], 10.0)
        self.assertEqual(facts["pending_jobs"], 1)

    def test_a_failed_read_is_empty(self):
        fake = FakeRunner([("head_sha=", [(1, "", "HTTP 500")])])
        self.assertEqual(ci_runs.remote_facts(fake, REPO, HEAD), {})


class RecordGateTest(unittest.TestCase):
    def test_the_gates_own_race_lends_its_sides(self):
        import ci_verdicts

        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        state = Path(tmp.name)
        from datetime import datetime, timezone

        old = datetime(2026, 12, 7, tzinfo=timezone.utc)
        new = datetime(2026, 12, 8, 1, tzinfo=timezone.utc)
        stale = {"tool": "race", "local": "red", "sides": {"lint": "local"}}
        own = {"tool": "race", "local": None, "sides": {"lint": "ci"},
               "slot_abandoned": True, "slot_wait_s": 90, "mean_cores": 3.5,
               "peak_cores": 8.0}  # fmt: skip
        ci_verdicts.append(stale, "t1", state, old)
        ci_verdicts.append(own, "t1", state, new)
        with mock.patch.object(ci_verdicts, "head_tree", return_value="t1"):
            ci_runs.record_gate({"outcome": "green"}, "2026-12-08T00:00:00", state)
        rec = ci_verdicts.read(state / ci_verdicts.LOG, "9999")[-1]
        self.assertEqual(rec["tool"], ci_verdicts.GATE)
        self.assertEqual(rec["sides"], {"lint": "ci"})
        self.assertTrue(rec["slot_abandoned"])
        self.assertEqual(
            (rec["slot_wait_s"], rec["mean_cores"], rec["peak_cores"]), (90, 3.5, 8.0)
        )
        # A race from before the gate started lends nothing.
        with mock.patch.object(ci_verdicts, "head_tree", return_value="t1"):
            ci_runs.record_gate({"outcome": "red"}, "2026-12-09T00:00:00", state)
        self.assertNotIn("sides", ci_verdicts.read(state / ci_verdicts.LOG, "9999")[-1])


class WaitChecksTest(unittest.TestCase):
    """``wait_checks`` runs the real wait as a subprocess; a stub stands in."""

    def stub(self, body):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        tool = Path(tmp.name) / "wait.py"
        tool.write_text("import json, sys\n" + body)
        patch = mock.patch.object(ci_runs, "WAIT_TOOL", tool)
        patch.start()
        self.addCleanup(patch.stop)
        return Path(tmp.name)

    def test_the_argv_reaches_the_wait_and_its_json_is_returned(self):
        root = self.stub('print(json.dumps({"argv": sys.argv[1:]}))\n')
        got = ci_runs.wait_checks(REPO, 7, "main", root / "s.diff", root / "v.json")
        self.assertEqual(
            got["argv"],
            ["--pr", "7", "--repo", REPO, "--snapshot", str(root / "s.diff"),
             "--base", "main", "--verdict-out", str(root / "v.json")],
        )  # fmt: skip

    def test_an_error_with_no_json_is_refused_naming_it(self):
        root = self.stub('sys.stderr.write("error: boom\\n")\nsys.exit(2)\n')
        with self.assertRaises(ci_runs.Refused) as caught:
            ci_runs.wait_checks(REPO, 7, "main", root / "s", root / "v")
        self.assertIn(
            "the wait returned no verdict (error: boom)", str(caught.exception)
        )


class BodyChecksTest(unittest.TestCase):
    """``body_checks``: scan, rehearsal, then the PR edit, each refusing first."""

    def drive(
        self,
        scan=(0, "clean\n", ""),
        rehearse=(0, "rehearse-revert-check | no-migration | x\n", ""),
    ):
        calls: list[list[str]] = []

        def runner(argv):
            calls.append(argv)
            if argv[1:2] and argv[1].endswith("no_ai_attribution.py"):
                return scan
            if argv[1:2] and argv[1].endswith("rehearse_revert_check.py"):
                return rehearse
            return 0, "", ""

        return runner, calls

    def test_a_clean_body_is_scanned_rehearsed_then_written(self):
        runner, calls = self.drive()
        line = ci_runs.body_checks(runner, REPO, 7, Path("b.md"))
        self.assertEqual(line, "body scanned, rehearsal no-migration, written")
        self.assertEqual(
            [c[0] if c[0] == "gh" else Path(c[1]).name for c in calls],
            ["no_ai_attribution.py", "rehearse_revert_check.py", "gh"],
        )
        self.assertEqual(
            calls[-1],
            ["gh", "pr", "edit", "7", "--repo", REPO, "--body-file", "b.md"],
        )

    def test_attribution_refuses_before_the_rehearsal_and_the_edit(self):
        runner, calls = self.drive(scan=(1, "", "Blocked: attribution"))
        with self.assertRaisesRegex(ci_runs.Refused, "body scan exit 1"):
            ci_runs.body_checks(runner, REPO, 7, Path("b.md"))
        self.assertEqual(len(calls), 1)

    def test_an_absent_rehearsal_refuses_before_the_edit(self):
        runner, calls = self.drive(
            rehearse=(1, "rehearse-revert-check | absent | n\n", "")
        )
        with self.assertRaisesRegex(ci_runs.Refused, "revert rehearsal exit 1"):
            ci_runs.body_checks(runner, REPO, 7, Path("b.md"))
        self.assertEqual(len(calls), 2)

    def test_a_failed_edit_refuses(self):
        def runner(argv):
            return (1, "", "boom") if argv[0] == "gh" else (0, "x | ok | y\n", "")

        with self.assertRaisesRegex(ci_runs.Refused, "failed: boom"):
            ci_runs.body_checks(runner, REPO, 7, Path("b.md"))


class EntryChecksTest(unittest.TestCase):
    """``entry_checks``: the capture, then the mergeable read, each a stub."""

    READY = {"fingerprint": "f" * 64, "head": "a" * 40, "ready": True, "blockers": []}
    GREEN = {"conclusion": "mergeable", "hint": {"gate": "green", "do": "proceed"}}

    def stubs(self, captured, mergeable):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        for name, attr, reply in (
            ("review.py", "REVIEW_TOOL", captured),
            ("wait.py", "WAIT_TOOL", mergeable),
        ):
            tool = root / name
            # Each stub logs its argv beside it, then prints its reply.
            tool.write_text(
                "import json, sys\n"
                f"open({str(root / (name + '.argv'))!r}, 'w').write("
                "json.dumps(sys.argv[1:]))\n"
                f"print(json.dumps({reply!r}))\n"
            )
            patch = mock.patch.object(ci_runs, attr, tool)
            patch.start()
            self.addCleanup(patch.stop)
        return root

    def argv(self, root, name):
        path = root / f"{name}.argv"
        return json.loads(path.read_text()) if path.exists() else None

    def test_a_green_pair_names_the_full_fingerprint_and_the_head(self):
        root = self.stubs(self.READY, self.GREEN)
        line = ci_runs.entry_checks(REPO, 7, "main", root / "m.json")
        self.assertEqual(
            line, f"reviewed fingerprint {'f' * 64} at {'a' * 12} | mergeable"
        )
        self.assertEqual(
            self.argv(root, "review.py"), ["--base", "main", "--gate-only"]
        )
        self.assertEqual(
            self.argv(root, "wait.py"),
            ["--mergeable", "7", "--repo", REPO, "--verdict-out", str(root / "m.json")],
        )

    def test_with_no_mergeable_out_only_the_capture_runs(self):
        root = self.stubs(self.READY, self.GREEN)
        seen: dict = {}
        line = ci_runs.entry_checks(REPO, 7, "main", None, seen)
        self.assertNotIn("mergeable", line)
        # The post-wait re-check compares against this fingerprint.
        self.assertEqual(seen, {"fingerprint": "f" * 64})
        self.assertIsNone(self.argv(root, "wait.py"))

    def test_a_blocked_capture_refuses_before_the_mergeable_read(self):
        blocked = dict(
            self.READY, ready=False, blockers=["origin/main has 2 commit(s)"]
        )
        root = self.stubs(blocked, self.GREEN)
        with self.assertRaisesRegex(ci_runs.Refused, "capture not ready: origin/main"):
            ci_runs.entry_checks(REPO, 7, "main", root / "m.json")
        self.assertIsNone(self.argv(root, "wait.py"))

    def test_an_unpushed_head_refuses_naming_the_push_before_the_hint(self):
        """A dirty read of a stale PR head names the push, not the conflict."""
        stale = {"conclusion": "conflicting", "head": "b" * 40,
                 "hint": {"gate": "blocking", "do": "rebase"}}  # fmt: skip
        root = self.stubs(self.READY, stale)
        with self.assertRaisesRegex(
            ci_runs.Refused,
            f"local HEAD {'a' * 12} is not the PR head {'b' * 12}: push it, "
            r"or pull the PR head when it is ahead \(step 12\)",
        ):
            ci_runs.entry_checks(REPO, 7, "main", root / "m.json")

    def test_a_pushed_head_passes_the_head_check(self):
        root = self.stubs(self.READY, dict(self.GREEN, head="a" * 40))
        line = ci_runs.entry_checks(REPO, 7, "main", root / "m.json")
        self.assertTrue(line.endswith("| mergeable"))

    def test_a_conflicting_pr_refuses_with_the_hint(self):
        conflicting = {"conclusion": "conflicting",
                       "hint": {"gate": "blocking", "do": "rebase"}}  # fmt: skip
        root = self.stubs(self.READY, conflicting)
        with self.assertRaisesRegex(
            ci_runs.Refused, "mergeable conflicting -> blocking: rebase"
        ):
            ci_runs.entry_checks(REPO, 7, "main", root / "m.json")


#: A run's jobs payload, trimmed to the fields `job` reads: one green job,
#: one whose third step failed after printing, one whose step printed nothing.
JOBS = {
    "jobs": [
        {
            "id": 11, "name": "lint", "conclusion": "success",
            "started_at": "2026-12-04T10:00:00Z",
            "completed_at": "2026-12-04T10:00:40Z",
            "steps": [{"number": 1, "name": "Set up job", "conclusion": "success",
                       "started_at": "2026-12-04T10:00:00Z",
                       "completed_at": "2026-12-04T10:00:40Z"}],
        },
        {
            "id": 12, "name": "tools-tests", "conclusion": "failure",
            "started_at": "2026-12-04T10:00:00Z",
            "completed_at": "2026-12-04T10:02:15Z",
            "steps": [
                {"number": 1, "name": "Set up job", "conclusion": "success",
                 "started_at": "2026-12-04T10:00:00Z",
                 "completed_at": "2026-12-04T10:00:03Z"},
                {"number": 2, "name": "Checkout", "conclusion": "success",
                 "started_at": "2026-12-04T10:00:03Z",
                 "completed_at": "2026-12-04T10:00:05Z"},
                {"number": 3, "name": "Run make tools-tests", "conclusion": "failure",
                 "started_at": "2026-12-04T10:00:06Z",
                 "completed_at": "2026-12-04T10:02:15Z"},
                {"number": 4, "name": "Post checkout", "conclusion": "skipped",
                 "started_at": None, "completed_at": None},
            ],
        },
        {
            "id": 13, "name": "render-check", "conclusion": "failure",
            "started_at": "2026-12-04T10:00:00Z",
            "completed_at": "2026-12-04T10:00:09Z",
            "steps": [{"number": 1, "name": "Run make render-check",
                       "conclusion": "failure",
                       "started_at": "2026-12-04T10:00:08Z",
                       "completed_at": "2026-12-04T10:00:09Z"}],
        },
    ]
}  # fmt: skip

#: Job 12's log: setup and checkout lines, then the failing step's own.
LOG_12 = "\N{BYTE ORDER MARK}" + "\n".join(
    [
        "2026-12-04T10:00:01.1234567Z Current runner version: '2.330.0'",
        "2026-12-04T10:00:04.0000000Z Syncing repository: o/r",
        "2026-12-04T10:00:06.5000000Z ##[group]Run make tools-tests",
        "2026-12-04T10:02:14.0000000Z FAIL: test_a (tests.test_x.T.test_a)",
        "2026-12-04T10:02:15.9000000Z ##[error]Process completed with exit code 2.",
    ]
)

#: Job 13's log carries nothing stamped inside its failing step's window.
LOG_13 = "2026-12-04T10:00:01.0000000Z Current runner version: '2.330.0'"


class JobTest(unittest.TestCase):
    def runner(self, extra=()):
        return FakeRunner(
            [
                *extra,
                ("runs/77/jobs", [(0, json.dumps(JOBS), "")]),
                ("jobs/12/logs", [(0, LOG_12, "")]),
                ("jobs/13/logs", [(0, LOG_13, "")]),
            ]
        )

    def test_failed_jobs_get_step_timings_and_the_failing_steps_tail(self):
        out = ci_runs.job_summary(self.runner(), REPO, "77", None, None, tail=2)
        lines = out.splitlines()
        self.assertEqual(
            lines[0], "ci-runs | job | run 77 | 3 job(s), 2 failed | showing 2"
        )
        self.assertNotIn("== lint", out)
        self.assertIn("== tools-tests | failure | 2m15s", out)
        step = next(line for line in lines if "Run make tools-tests " in line)
        self.assertIn("2m09s", step)
        self.assertTrue(step.endswith("failure"))
        self.assertIn("-- step 3 'Run make tools-tests', last 2 of 3 line(s)", out)
        self.assertIn("   FAIL: test_a (tests.test_x.T.test_a)", out)
        self.assertIn("##[error]Process completed with exit code 2.", out)
        self.assertNotIn("Syncing repository", out)
        self.assertIn("-- step 1 'Run make render-check' printed nothing", out)

    def test_a_named_job_is_shown_even_when_green(self):
        out = ci_runs.job_summary(self.runner(), REPO, "77", None, "LINT")
        self.assertIn("== lint | success | 40s", out)
        self.assertNotIn("tools-tests", out)
        with self.assertRaises(ci_runs.Refused) as caught:
            ci_runs.job_summary(self.runner(), REPO, "77", None, "nope")
        self.assertIn("lint, tools-tests, render-check", str(caught.exception))

    def test_no_run_id_reads_every_workflow_on_the_prs_newest_queue_commit(self):
        # One queue entry starts a run per workflow within seconds; the newest
        # single run (Semantic PR, here) is not the one whose job failed.
        branch = "gh-readonly-queue/main/pr-5-bbb"
        queue = runs_reply(
            {"id": 70, "name": "Lint", "head_branch": "gh-readonly-queue/main/pr-5-aaa",
             "head_sha": OLD, "created_at": "2026-12-04T09:00:00Z"},
            {"id": 77, "name": "Lint", "head_branch": branch, "head_sha": HEAD,
             "created_at": "2026-12-04T10:00:01Z"},
            {"id": 79, "name": "Semantic PR", "head_branch": branch,
             "head_sha": HEAD, "created_at": "2026-12-04T10:00:03Z"},
            {"id": 78, "name": "Lint", "head_branch": "gh-readonly-queue/main/pr-55-c",
             "head_sha": NEW, "created_at": "2026-12-04T11:00:00Z"},
        )  # fmt: skip
        green = {"jobs": [{"id": 31, "name": "Semantic PR", "conclusion": "success",
                           "started_at": "2026-12-04T10:00:03Z",
                           "completed_at": "2026-12-04T10:00:05Z"}]}  # fmt: skip
        runner = self.runner(
            [
                ("actions/runs -f event=merge_group", [queue]),
                ("runs/79/jobs", [(0, json.dumps(green), "")]),
            ]
        )
        out = ci_runs.job_summary(runner, REPO, None, 5, None)
        self.assertTrue(
            out.startswith(f"ci-runs | job | run 77, 79 | {branch} @ {HEAD[:12]} |"),
            out,
        )
        self.assertIn("4 job(s), 2 failed", out)
        self.assertIn("== Lint / tools-tests | failure", out)
        self.assertNotIn("runs/70/jobs", " ".join(map(" ".join, runner.calls)))
        with self.assertRaises(ci_runs.Refused):
            ci_runs.job_summary(self.runner(), REPO, None, None, None)

    def test_a_pr_with_no_queue_run_of_its_own_is_told_to_pass_the_group_run(self):
        runner = self.runner(
            [("actions/runs -f event=merge_group", [runs_reply(
                {"id": 78, "head_branch": "gh-readonly-queue/main/pr-55-c",
                 "head_sha": NEW, "created_at": "2026-12-04T11:00:00Z"})])]
        )  # fmt: skip
        with self.assertRaises(ci_runs.Refused) as caught:
            ci_runs.job_summary(runner, REPO, None, 5, None)
        self.assertIn("pass the group run's id", str(caught.exception))
        bare = self.runner([("actions/runs -f event=merge_group", [(0, "{}", "")])])
        with self.assertRaises(ci_runs.Refused) as caught:
            ci_runs.job_summary(bare, REPO, None, 5, None)
        self.assertIn("no `workflow_runs`", str(caught.exception))

    def test_another_event_filters_by_the_prs_head_branch(self):
        runner = self.runner(
            [
                ("pulls/5", [pr_reply(HEAD, ref="eng-5")]),
                ("event=pull_request", [runs_reply(
                    {"id": 77, "name": "Lint", "head_branch": "eng-5",
                     "head_sha": HEAD, "created_at": "2026-12-04T10:00:00Z"})]),
            ]
        )  # fmt: skip
        out = ci_runs.job_summary(runner, REPO, None, 5, None, event="pull_request")
        self.assertIn("run 77 | eng-5 @", out)
        listing = next(c for c in runner.calls if "event=pull_request" in " ".join(c))
        self.assertIn("branch=eng-5", listing)

    def test_a_green_run_is_one_line_a_job(self):
        green = {"jobs": [JOBS["jobs"][0]]}
        runner = FakeRunner([("runs/77/jobs", [(0, json.dumps(green), "")])])
        out = ci_runs.job_summary(runner, REPO, "77", None, None)
        self.assertEqual(
            out.splitlines(),
            ["ci-runs | job | run 77 | 1 job(s), 0 failed | showing 0",
             "   lint | success | 40s"],
        )  # fmt: skip

    def test_the_cli_prints_the_summary_and_refuses_on_stderr(self):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            self.assertEqual(ci_runs.main(["job", "77"], runner=self.runner()), 0)
            self.assertEqual(ci_runs.main(["job"], runner=self.runner()), 1)
        self.assertIn("run 77", out.getvalue())
        self.assertIn("job | refused | pass a run id", err.getvalue())

    def test_an_empty_log_is_a_failed_read_never_an_empty_step(self):
        runner = FakeRunner(
            [
                ("runs/77/jobs", [(0, json.dumps(JOBS), "")]),
                ("/logs", [(0, "", "")]),
            ]
        )
        out = ci_runs.job_summary(runner, REPO, "77", None, None)
        self.assertIn("log read failed: empty stdout", out)
        self.assertNotIn("printed nothing", out)

    def test_neighbors_sharing_a_second_are_cut_at_the_step_openers(self):
        step = {"started_at": "2026-12-04T10:00:06Z",
                "completed_at": "2026-12-04T10:00:08Z"}  # fmt: skip
        log = "\n".join(
            [
                "2026-12-04T10:00:06.1000000Z previous step's last line",
                "2026-12-04T10:00:06.2000000Z ##[group]Run make tools-tests",
                "2026-12-04T10:00:08.4000000Z make: *** Error 2",
                "2026-12-04T10:00:08.5000000Z Post job cleanup.",
                "2026-12-04T10:00:08.6000000Z git config --unset …",
            ]
        )
        self.assertEqual(
            ci_runs.step_log(log, step),
            ["##[group]Run make tools-tests", "make: *** Error 2"],
        )

    STEP = {"name": "Run make tools-tests", "started_at": "2026-12-04T10:00:06Z",
            "completed_at": "2026-12-04T10:00:09Z"}  # fmt: skip

    @staticmethod
    def _log(*lines):
        return "\n".join(
            f"2026-12-04T10:00:{stamp}0000Z {text}" for stamp, text in lines
        )

    def test_a_composite_actions_inner_openers_never_cut_the_window(self):
        # A workflow-named step: its opener carries the command, not the name,
        # so only the opener's stamp tells the start from an inner step.
        for name in ("Run make tools-tests", "Unit tests"):
            with self.subTest(name=name):
                log = self._log(
                    ("06.200", "##[group]Run make tools-tests"),
                    ("07.000", "##[group]Run inner step one"),
                    ("09.100", "##[group]Run inner step two"),
                    ("09.500", "FAIL: test_c"),
                    ("09.900", "##[error]Process completed with exit code 1."),
                )
                lines = ci_runs.step_log(log, {**self.STEP, "name": name})
                self.assertEqual(lines[0], "##[group]Run make tools-tests")
                self.assertEqual(len(lines), 5)

    def test_a_rounded_start_still_finds_the_steps_own_opener(self):
        # The API rounded 10:00:05.6 up to :06, so the opener sits a second early.
        log = self._log(
            ("05.100", "previous step's tail"),
            ("05.600", "##[group]Run make tools-tests"),
            ("08.000", "make: *** Error 2"),
        )
        self.assertEqual(
            ci_runs.step_log(log, self.STEP),
            ["##[group]Run make tools-tests", "make: *** Error 2"],
        )

    def test_a_sub_second_neighbors_opener_cannot_displace_the_steps_own(self):
        step = {"name": "Run make lint", "started_at": "2026-12-04T10:00:06Z",
                "completed_at": "2026-12-04T10:00:06Z"}  # fmt: skip
        log = self._log(
            ("06.100", "##[group]Run make lint"),
            ("06.300", "lint failed"),
            ("06.600", "##[group]Run make next-step"),
            ("06.700", "next step output"),
        )
        lines = ci_runs.step_log(log, step)
        self.assertEqual(lines[:2], ["##[group]Run make lint", "lint failed"])

    def test_a_step_with_no_opener_keeps_its_own_lines(self):
        step = {"name": "Set up job", "started_at": "2026-12-04T10:00:00Z",
                "completed_at": "2026-12-04T10:00:02Z"}  # fmt: skip
        log = self._log(
            ("00.100", "Current runner version: '2.330.0'"),
            ("01.000", "##[error]Unable to resolve action `x/y@v1`"),
            ("02.400", "Cleaning up orphan processes"),
        )
        self.assertEqual(
            ci_runs.step_log(log, step),
            ["Current runner version: '2.330.0'",
             "##[error]Unable to resolve action `x/y@v1`"],
        )  # fmt: skip

    def test_the_tail_is_clamped_to_one_line(self):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = ci_runs.main(["job", "77", "--tail", "0"], runner=self.runner())
        self.assertEqual(code, 0)
        self.assertIn("last 1 of 3 line(s)", out.getvalue())

    def test_failure_lines_above_the_tail_are_lifted(self):
        jobs = {"jobs": [JOBS["jobs"][1]]}
        log = "\n".join(
            [
                "2026-12-04T10:00:06.5000000Z ##[group]Run make tools-tests",
                "2026-12-04T10:00:30.0000000Z FAIL: test_b (tests.test_y.T.test_b)",
                *(f"2026-12-04T10:01:{i:02d}.0000000Z ok {i}" for i in range(10)),
                "2026-12-04T10:02:15.0000000Z ##[error]Process completed",
            ]
        )
        runner = FakeRunner(
            [("runs/77/jobs", [(0, json.dumps(jobs), "")]), ("/logs", [(0, log, "")])]
        )
        out = ci_runs.job_summary(runner, REPO, "77", None, None, tail=3)
        self.assertIn("1 of 1 failure line(s) above the tail", out)
        self.assertIn("   FAIL: test_b", out)
        self.assertIn("last 3 of 13 line(s)", out)

    def test_terminal_escapes_are_stripped_from_the_tail(self):
        step = {"started_at": "2026-12-04T10:00:00Z",
                "completed_at": "2026-12-04T10:00:01Z"}  # fmt: skip
        log = "2026-12-04T10:00:00.5000000Z \x1b[31mFAIL\x1b[0m: test_a"
        self.assertEqual(ci_runs.step_log(log, step), ["FAIL: test_a"])

    def test_timestamps_parse_with_seven_digits_and_an_offset(self):
        a = ci_runs._when("2026-12-04T10:00:01.1234567Z")
        b = ci_runs._when("2026-12-04T02:00:01.123-08:00")
        self.assertIsNotNone(a)
        self.assertEqual(int(a.timestamp()), int(b.timestamp()))
        self.assertIsNone(ci_runs._when("not a time"))


if __name__ == "__main__":
    unittest.main()
