# cspell:word waitpid
"""Stdlib ``unittest`` tests for the HEAD verification race.

The race runs against fake stages, a scripted CI read, a scripted HEAD and a
fake clock, so every settlement order — local first, CI first, CI skipped,
either side failing, HEAD moved, CI unreachable, timeout — and the verdict
line's shape are asserted without a process, a network call or a wait. Run
via ``make tools-tests``.
"""

from __future__ import annotations

import contextlib
import io
import os
import re
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

import ci_mirror
import ci_reach
from unittest import mock

import verify_head as vh
import wait_for_checks as wfc
from tests import dev_config_fixture

# A finished race appends a verdict record to the base checkout's log; no
# test may write there.
_NO_RECORDS = mock.patch.object(vh.ci_verdicts, "append")


def setUpModule():
    _NO_RECORDS.start()


def tearDownModule():
    _NO_RECORDS.stop()


SHA = "0123456789abcdef0123456789abcdef01234567"
PEND = ("pending", "")
GREEN_LINT = ("green", "Lint")
GREEN_TEST = ("green", "Tests,Tests (no teardown)")


class Clock:
    """Advances one second per sleep, the race's tick."""

    def __init__(self):
        self.now = 0.0

    def __call__(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += seconds


class FakeStage:
    """Exits with ``code`` once ``ticks`` polls have passed; never exits on None."""

    def __init__(self, name: str, ticks: int | None, code: int, log: Path):
        self.name, self.ticks, self.code, self.log = name, ticks, code, log
        self.polls = 0
        self.killed = False

    def poll(self):
        self.polls += 1
        if self.ticks is not None and self.polls > self.ticks:
            return self.code
        return None

    def kill(self):
        self.killed = True


class Harness:
    def __init__(
        self,
        stages,
        ci_script=(),
        heads=None,
        local_only="",
        timeout=600,
        dirty=lambda: False,
        interval=30,
        bound=0,
    ):
        self.dirty = dirty
        self.interval = interval
        self.bound = bound
        self.tmp = Path(tempfile.mkdtemp())
        self.specs = stages  # name -> (ticks, code, log text)
        self.started: dict[str, FakeStage] = {}
        self.ci_script = list(ci_script)  # one entry per CI read
        self.heads = heads or (lambda now: SHA)
        self.clock = Clock()
        self.local_only = local_only
        self.timeout = timeout
        self.ci_reads = 0

    def start(self, name):
        ticks, code, text = self.specs[name]
        log = self.tmp / f"{name}.log"
        log.write_text(text)
        self.started[name] = FakeStage(name, ticks, code, log)
        return self.started[name]

    def ci(self):
        self.ci_reads += 1
        entry = self.ci_script.pop(0) if self.ci_script else None
        if isinstance(entry, Exception):
            raise entry
        return entry

    def run(self) -> vh.Race:
        return vh.race(
            SHA,
            self.local_only,
            start=self.start,
            ci=self.ci,
            head=lambda: self.heads(self.clock.now),
            dirty=self.dirty,
            clock=self.clock,
            sleep=self.clock.sleep,
            interval=self.interval,
            timeout=self.timeout,
            bound=self.bound,
        )


def ci(lint=PEND, test=PEND):
    return {"lint": lint, "test": test}


class SettlementOrderTest(unittest.TestCase):
    def test_local_first_both_green(self):
        h = Harness({"lint": (3, 0, "ok\n"), "test": (3, 0, "ok\n")}, [ci()] * 5)
        r = h.run()
        self.assertEqual(r.outcome, "GREEN")
        self.assertEqual(
            {n: s.side for n, s in r.settled.items()},
            {"lint": "local", "test": "local"},
        )
        self.assertEqual(r.killed, [])
        self.assertEqual(list(h.started), ["lint", "test"])

    def test_ci_lint_first_kills_local_lint(self):
        h = Harness(
            {"lint": (None, 0, ""), "test": (2, 0, "")}, [ci(), ci(lint=GREEN_LINT)]
        )
        r = h.run()
        self.assertEqual(r.outcome, "GREEN")
        self.assertEqual(r.settled["lint"].side, "ci")
        self.assertEqual(r.settled["test"].side, "local")
        self.assertTrue(h.started["lint"].killed)
        self.assertEqual(r.killed, ["lint"])

    def test_ci_tests_first_kills_local_test(self):
        h = Harness(
            {"lint": (2, 0, ""), "test": (None, 0, "")}, [ci(), ci(test=GREEN_TEST)]
        )
        r = h.run()
        self.assertEqual(r.outcome, "GREEN")
        self.assertEqual(r.settled["test"].side, "ci")
        self.assertEqual(r.killed, ["test"])

    def test_ci_filtered_tests_pass_before_local_test_starts(self):
        # The code filter reports the Tests jobs as passing within seconds, so
        # CI settles the test check while lint is still local; the local test
        # stage is then never started.
        h = Harness(
            {"lint": (2, 0, ""), "test": (None, 0, "")},
            [
                ci(
                    test=vh.bucket_state(
                        [{"name": n, "bucket": "pass"} for n in vh.TEST_JOBS],
                        vh.CI_TEST,
                        vh.TEST_JOBS,
                    )
                )
            ],
        )
        r = h.run()
        self.assertEqual(r.outcome, "GREEN")
        self.assertNotIn("test", h.started)
        self.assertEqual(r.killed, [])

    def test_ci_skipped_tests_leave_the_local_test_to_settle(self):
        # `skipping` means Detect changes failed: nothing was verified.
        skipped = [{"name": n, "bucket": "skipping"} for n in vh.TEST_JOBS]
        state = vh.bucket_state(skipped, vh.CI_TEST, vh.TEST_JOBS)
        self.assertEqual(state, PEND)
        h = Harness({"lint": (1, 0, ""), "test": (2, 0, "")}, [ci(test=state)] * 5)
        r = h.run()
        self.assertEqual(r.settled["test"].side, "local")

    def test_tree_dirtied_mid_race_stops_believing_ci(self):
        h = Harness(
            # Lint exits on the third tick's poll; the green read would be the
            # fourth, after the rewrite left the tree dirty.
            {"lint": (1, 0, ""), "test": (None, 0, "")},
            [ci(), ci(), ci(), ci(test=GREEN_TEST)],
            dirty=lambda: True,
            interval=1,
            timeout=20,
        )
        r = h.run()
        self.assertEqual(r.ci_note, vh.DIRTY)
        self.assertEqual(r.outcome, "TIMEOUT")
        self.assertNotIn("test", r.settled)

    def test_ci_failure_kills_local_and_names_job(self):
        h = Harness(
            {"lint": (None, 0, ""), "test": (None, 0, "")},
            [ci(), ci(test=("red", "Tests (Postgres)"))],
        )
        r = h.run()
        self.assertEqual(r.outcome, "RED")
        self.assertEqual(r.settled["test"].detail, "Tests (Postgres)")
        self.assertTrue(h.started["lint"].killed)
        self.assertNotIn("lint", r.settled)

    def test_local_failure_names_log_line_and_leaves_ci(self):
        text = "check yaml........Passed\ncspell..........Failed\n- hook id: x\n"
        h = Harness({"lint": (2, 1, text), "test": (2, 0, "")}, [ci()] * 3)
        r = h.run()
        self.assertEqual(r.outcome, "RED")
        self.assertEqual(r.settled["lint"].side, "local")
        self.assertTrue(r.settled["lint"].detail.endswith(":2: cspell..........Failed"))
        self.assertNotIn("test", h.started)
        self.assertEqual(r.killed, [])

    def test_local_test_failure(self):
        text = "running 3 tests\ntest result: FAILED. 2 passed; 1 failed\n"
        h = Harness({"lint": (1, 0, ""), "test": (2, 101, text)}, [ci()] * 3)
        r = h.run()
        self.assertEqual(r.outcome, "RED")
        self.assertTrue(r.settled["test"].detail.endswith(":2: " + text.split("\n")[1]))

    def test_head_moved_kills_local(self):
        h = Harness(
            {"lint": (None, 0, ""), "test": (None, 0, "")},
            [ci()] * 9,
            heads=lambda now: SHA if now < 5 else "f" * 40,
        )
        r = h.run()
        self.assertEqual(r.outcome, "HEAD-MOVED")
        self.assertEqual(r.killed, ["lint"])
        self.assertIn(f"moved=head:{'f' * 12}", vh.render(r, 1.0))

    # Both stages pass, the second at tick 8: the would-be GREEN tick.
    PASSING = {"lint": (3, 0, ""), "test": (3, 0, "")}

    def test_one_failed_head_read_does_not_end_the_race(self):
        h = Harness(self.PASSING, [ci()] * 9, heads=lambda now: "" if now == 2 else SHA)
        r = h.run()
        self.assertEqual(r.outcome, "GREEN")
        self.assertEqual(r.killed, [])

    def test_failed_head_reads_count_only_in_a_row(self):
        h = Harness(self.PASSING, [ci()] * 9, heads=lambda now: "" if now % 2 else SHA)
        self.assertEqual(h.run().outcome, "GREEN")

    def test_no_green_on_a_tick_whose_head_read_failed(self):
        h = Harness(self.PASSING, [ci()] * 9, heads=lambda now: "" if now == 8 else SHA)
        r = h.run()
        self.assertEqual(r.outcome, "GREEN")
        self.assertEqual(h.clock.now, 9)

    def test_repeated_failed_head_reads_end_naming_git_never_green(self):
        h = Harness(self.PASSING, [ci()] * 9, heads=lambda now: "" if now >= 8 else SHA)
        r = h.run()
        self.assertEqual(r.outcome, vh.GIT_UNREADABLE)
        self.assertEqual(h.clock.now, 8 + vh.MAX_HEAD_ERRORS - 1)
        self.assertEqual(r.moved, "")

    def test_a_different_sha_after_a_failed_read_is_a_move(self):
        h = Harness(
            {"lint": (None, 0, ""), "test": (None, 0, "")},
            [ci()] * 9,
            heads=lambda now: SHA if now < 2 else "" if now == 2 else "f" * 40,
        )
        r = h.run()
        self.assertEqual(r.outcome, "HEAD-MOVED")
        self.assertEqual(h.clock.now, 3)

    def test_ci_unreachable_falls_back_to_local(self):
        err = wfc.WaitForChecksError("network down")
        h = Harness({"lint": (100, 0, ""), "test": (10, 0, "")}, [err] * 9)
        r = h.run()
        self.assertEqual(r.outcome, "GREEN")
        self.assertEqual(r.ci_note, vh.UNREACHABLE)
        self.assertEqual(h.ci_reads, vh.MAX_CI_ERRORS)

    def test_one_failed_read_does_not_stop_polling(self):
        err = wfc.WaitForChecksError("blip")
        h = Harness(
            {"lint": (None, 0, ""), "test": (None, 0, "")},
            [err, err, ci(GREEN_LINT, GREEN_TEST)],
        )
        r = h.run()
        self.assertEqual(r.outcome, "GREEN")
        self.assertEqual(r.ci_note, "consulted")

    def test_timeout_kills_local(self):
        h = Harness({"lint": (None, 0, ""), "test": (None, 0, "")}, [], timeout=90)
        r = h.run()
        self.assertEqual(r.outcome, "TIMEOUT")
        self.assertEqual(r.killed, ["lint"])

    def test_unpushed_or_dirty_never_reads_ci(self):
        for reason in (vh.NOT_PUSHED, vh.DIRTY):
            h = Harness({"lint": (1, 0, ""), "test": (1, 0, "")}, local_only=reason)
            r = h.run()
            self.assertEqual(r.outcome, "GREEN")
            self.assertEqual(h.ci_reads, 0)
            self.assertEqual(r.ci_note, reason)

    def test_ci_on_another_head_is_pending(self):
        h = Harness({"lint": (40, 0, ""), "test": (1, 0, "")}, [None] * 5)
        r = h.run()
        self.assertEqual({s.side for s in r.settled.values()}, {"local"})


class BucketStateTest(unittest.TestCase):
    def test_states(self):
        checks = [
            {"name": "Lint", "bucket": "pass"},
            {"name": "Lint (clippy)", "bucket": "pass"},
            {"name": "Lint (rustdoc)", "bucket": "pass"},
            {"name": "Lint (tools-tests)", "bucket": "pass"},
            {"name": "Tests", "bucket": "pass"},
            {"name": "Tests (Postgres)", "bucket": "pending"},
            {"name": "Detect changes", "bucket": "pass"},
        ]
        lint = (vh.CI_LINT, vh.LINT_JOBS)
        test = (vh.CI_TEST, vh.TEST_JOBS)
        self.assertEqual(
            vh.bucket_state(checks, *lint),
            ("green", "Lint,Lint (clippy),Lint (rustdoc),Lint (tools-tests)"),
        )
        # The tools-tests job not yet registered leaves lint unsettled.
        without_tools = [c for c in checks if c["name"] != "Lint (tools-tests)"]
        self.assertEqual(vh.bucket_state(without_tools, *lint), PEND)
        self.assertEqual(vh.bucket_state(checks, *test), PEND)
        checks[5]["bucket"] = "fail"
        self.assertEqual(vh.bucket_state(checks, *test), ("red", "Tests (Postgres)"))
        self.assertEqual(vh.bucket_state([], *lint), PEND)

    def test_a_cancel_is_pending_never_red_or_green(self):
        """PR 1027: a stale-SHA re-run evicted the head's Lint jobs. A cancel
        the race reads is never the gate's own, so it leaves the stage to the
        local side rather than ending the race RED."""
        lint = (vh.CI_LINT, vh.LINT_JOBS)
        checks = [
            {"name": name, "bucket": "cancel"}
            for name in ("Lint", "Lint (clippy)", "Lint (rustdoc)")
        ] + [{"name": "Lint (tools-tests)", "bucket": "pass"}]
        self.assertEqual(vh.bucket_state(checks, *lint), PEND)
        checks[0]["bucket"] = "fail"
        self.assertEqual(vh.bucket_state(checks, *lint), ("red", "Lint"))

    def test_registered_subset_passing_is_pending(self):
        checks = [{"name": "Tests", "bucket": "pass"}]
        self.assertEqual(vh.bucket_state(checks, vh.CI_TEST, vh.TEST_JOBS), PEND)
        checks = [{"name": n, "bucket": "pass"} for n in sorted(vh.TEST_JOBS)]
        self.assertEqual(vh.bucket_state(checks, vh.CI_TEST, vh.TEST_JOBS)[0], "green")
        # A green `Lint` without its cargo-backed siblings is not lint.
        checks = [{"name": "Lint", "bucket": "pass"}]
        self.assertEqual(vh.bucket_state(checks, vh.CI_LINT, vh.LINT_JOBS), PEND)

    def test_expected_jobs_match_the_workflows(self):
        # A renamed job would leave a check pending forever (CI never settles
        # it), so pin the sets to the workflows' own job names, a matrix
        # job's name expanded over its `hook` legs.
        root = Path(__file__).resolve().parents[3] / ".github" / "workflows"
        named = re.compile(r"^    name: '([^']+)'$", re.MULTILINE)
        tests = {n for n in named.findall((root / "test.yml").read_text())}
        text = (root / "lint.yml").read_text()
        legs = re.search(r"^        hook:\n((?:        - '[^']+'\n)+)", text, re.M)
        self.assertIsNotNone(legs)
        hooks = re.findall(r"- '([^']+)'", legs.group(1))
        lint = set()
        for name in named.findall(text):
            if "${{ matrix.hook }}" in name:
                lint |= {name.replace("${{ matrix.hook }}", h) for h in hooks}
            else:
                lint.add(name)
        self.assertEqual({n for n in tests if vh.CI_TEST.search(n)}, set(vh.TEST_JOBS))
        self.assertEqual(set(vh.LINT_JOBS), lint)


class LocalOnlyReasonTest(unittest.TestCase):
    def check(self, upstream, status, trailers=""):
        answers = {"rev-parse": upstream, "status": status, "log": trailers}
        real = vh._git
        vh._git = lambda args: answers[args[0]]
        try:
            return vh.local_only_reason(SHA)
        finally:
            vh._git = real

    def test_reasons(self):
        self.assertEqual(self.check("", ""), vh.NOT_PUSHED)
        self.assertEqual(self.check("f" * 40, ""), vh.NOT_PUSHED)
        self.assertEqual(self.check(SHA, " M docs/ci/README.md"), vh.DIRTY)
        self.assertEqual(self.check(SHA, ""), "")

    def test_a_skip_trailer_wins_over_every_other_reason(self):
        for upstream, status in ((SHA, ""), ("", " M x")):
            self.assertEqual(
                self.check(upstream, status, "true"), vh.SKIPPED_BY_TRAILER
            )
        self.assertEqual(vh.SKIPPED_BY_TRAILER, "not-consulted(skipped-by-trailer)")
        # Any other value is not GitHub's skip.
        self.assertEqual(self.check(SHA, "", "false"), "")


class SkipTrailerTest(unittest.TestCase):
    """The trailer read against real commits in a throwaway repo."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        cwd = os.getcwd()
        os.chdir(self.tmp.name)
        self.addCleanup(os.chdir, cwd)
        for args in (
            ["init", "-q"],
            ["config", "user.email", "t@example.com"],
            ["config", "user.name", "T"],
            ["config", "commit.gpgsign", "false"],
        ):
            vh.subprocess.run(["git", *args], check=True)

    def commit(self, message: str) -> str:
        vh.subprocess.run(
            ["git", "commit", "-q", "--allow-empty", "-m", message], check=True
        )
        return vh.read_head()

    def test_trailer_forms(self):
        cases = {
            "fix: A\n\nskip-checks: true": True,
            "fix: A\n\nWhy.\n\nSkip-Checks: TRUE": True,
            "fix: A\n\nskip-checks:true": True,
            "fix: A\n\nskip-checks: false": False,
            "ci: Run the remote checks": False,
            # In the body, not a trailer: GitHub reads trailers only.
            "fix: A\n\nskip-checks: true\n\nmore prose": False,
        }
        for message, skipped in cases.items():
            with self.subTest(message=message):
                self.assertEqual(vh.skipped_by_trailer(self.commit(message)), skipped)

    def test_a_trailer_headed_race_never_reads_ci(self):
        h = Harness(
            {"lint": (1, 0, ""), "test": (1, 0, "")},
            local_only=vh.SKIPPED_BY_TRAILER,
        )
        r = h.run()
        self.assertEqual((r.outcome, h.ci_reads), ("GREEN", 0))
        self.assertTrue(
            vh.render(r, 1).endswith("ci=not-consulted(skipped-by-trailer)")
        )


def _reach(**classes):
    return tuple((t.replace("_", "-"), frozenset(cs)) for t, cs in classes.items())


MANIFEST = [
    ci_mirror.Row(
        "Lint",
        "lint.yml",
        ("tools-tests",),
        ("lint", "tools-tests"),
        _reach(lint=["always"], tools_tests=["tools"]),
    ),
    ci_mirror.Row("Lint (clippy)", "lint.yml", (), ("lint",), _reach(lint=["rust"])),
    ci_mirror.Row(
        "Tests", "test.yml", ("program",), ("test",), _reach(test=["program"])
    ),
    ci_mirror.Row(
        "Tests (Postgres)",
        "test.yml",
        ("test-postgres",),
        ("test-postgres",),
        _reach(test_postgres=["program"]),
    ),
    ci_mirror.Row("Semantic PR", "semantic-pr.yml", (), ()),
]
HOOKS = {"clippy": "rust", "tsc": "frontend"}

#: A gate memory that remembers nothing and records nothing, so a ``main``
#: test never fingerprints the real tree or writes its scratch record.
INERT = vh.GateMemory(MANIFEST, (), "")


class GateMemoryTest(unittest.TestCase):
    """``--full``'s remembered passes, around ``gate_memory.py``."""

    STAGES = (("lint", ["make", "lint"]), ("test", ["make", "test"]))

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.record = Path(tmp.name) / "gate-memory.json"
        self.keys = {"lint": "k-lint", "test": "k-test"}
        for name, value in (
            ("record_path", lambda: self.record),
            ("tree_keys", lambda *_a: ("epoch", dict(self.keys))),
        ):
            patcher = mock.patch.object(vh.gate_memory, name, side_effect=value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def open(self, force=False):
        return vh.GateMemory.open(MANIFEST, self.STAGES, "/repo", force)

    def race(self, **settled):
        r = vh.Race(sha=SHA, outcome="GREEN")
        for name, (side, green) in settled.items():
            r.settled[name] = vh.Settled(side, green, "")
        return r

    def finish(self, gate, race):
        """What ``_verify`` does after the race: settle, then record."""
        with redirect_stdout(io.StringIO()) as out:
            gate.settle(race)
            gate.record(race)
        return out.getvalue()

    def test_a_local_pass_is_remembered_and_named_on_the_next_run(self):
        self.finish(self.open(), self.race(lint=("local", True), test=("local", True)))
        gate = self.open()
        self.assertEqual(gate.hits, {"lint": SHA, "test": SHA})
        self.assertEqual(
            gate.lines[0],
            "verify-head: remembered lint (inputs unchanged since it passed "
            "on 0123456789ab)",
        )
        self.assertEqual(gate.verdict, ["lint@0123456789ab", "test@0123456789ab"])

    def test_changed_inputs_run_again(self):
        self.finish(self.open(), self.race(lint=("local", True), test=("local", True)))
        self.keys["test"] = "k-test-2"
        self.assertEqual(self.open().hits, {"lint": SHA})

    def test_a_ci_green_is_never_remembered(self):
        self.finish(self.open(), self.race(lint=("ci", True), test=("local", True)))
        self.assertEqual(self.open().hits, {"test": SHA})

    def test_the_force_flag_remembers_nothing_but_still_records(self):
        self.finish(self.open(), self.race(lint=("local", True)))
        gate = self.open(force=True)
        self.assertEqual((gate.hits, gate.lines), ({}, []))
        self.finish(gate, self.race(test=("local", True)))
        self.assertEqual(self.open().hits, {"lint": SHA, "test": SHA})

    def test_a_remembered_target_whose_inputs_moved_mid_race_is_not_green(self):
        self.finish(self.open(), self.race(lint=("local", True), test=("local", True)))
        gate = self.open()
        self.keys["test"] = "edited-during-the-race"
        result = self.race(lint=("local", True))
        out = self.finish(gate, result)
        self.assertEqual(result.outcome, "HEAD-MOVED")
        self.assertIn("remembered test's inputs moved during the race", out)
        self.assertEqual(result.moved, "inputs:test")
        self.assertNotIn("test", self.open().hits)

    def test_an_epoch_change_says_so_and_writes_the_empty_record(self):
        self.finish(self.open(), self.race(lint=("local", True)))
        with mock.patch.object(
            vh.gate_memory, "tree_keys", return_value=("epoch-2", dict(self.keys))
        ):
            gate = self.open()
            self.finish(gate, self.race(lint=("ci", True)))
        self.assertEqual(
            gate.lines,
            [
                "verify-head: forgot remembered passes (the manifest, the gate's "
                "tools, the toolchain pin or a lock file changed)"
            ],
        )
        self.assertIn('"epoch": "epoch-2"', self.record.read_text())

    def test_an_unreadable_tree_leaves_the_memory_inert(self):
        with mock.patch.object(
            vh.gate_memory, "tree_keys", side_effect=OSError("boom")
        ):
            gate = self.open()
        self.assertEqual(gate.hits, {})
        self.assertEqual(gate.lines, ["verify-head: no remembered passes (boom)"])
        self.finish(gate, self.race(lint=("local", True)))
        self.assertFalse(self.record.exists())

    def test_a_race_with_every_target_remembered_is_green_at_once(self):
        r = vh.race(
            SHA,
            "not-consulted(test)",
            start=lambda name: self.fail(f"started {name}"),
            ci=lambda: self.fail("read CI"),
            head=lambda: SHA,
            dirty=lambda: False,
            clock=lambda: 0.0,
            sleep=lambda _s: self.fail("slept"),
            interval=20,
            timeout=60,
            order=[],
            mode="full",
        )
        self.assertEqual(r.outcome, "GREEN")

    def test_main_races_only_what_is_not_remembered(self):
        raced = {}

        def race(sha, *_a, order, mode, **_k):
            raced["order"] = order
            return vh.Race(sha=sha, outcome="GREEN", ci_note="consulted", mode=mode)

        gate = vh.GateMemory(
            MANIFEST, (), "", hits={"lint": SHA}, lines=["verify-head: remembered lint"]
        )
        opened = mock.MagicMock(return_value=gate)
        out = io.StringIO()
        with mock.patch.object(ci_mirror, "load", return_value=MANIFEST), \
            mock.patch.object(ci_mirror, "load_hooks", return_value=HOOKS), \
            mock.patch.object(ci_reach.cargo_scope, "test_seeds", return_value=[]), \
            mock.patch.object(vh, "diff_files", return_value=["Makefile"]), \
            mock.patch.object(vh, "race", side_effect=race), \
            mock.patch.object(vh, "read_head", return_value=SHA), \
            mock.patch.object(vh, "local_only_reason", return_value=""), \
            mock.patch.object(vh, "sample_fleet"), \
            mock.patch.object(vh, "_git", return_value="dirty"), \
            mock.patch.object(vh.gate_slots, "hold", return_value=contextlib.nullcontext()), \
            mock.patch.object(vh.GateMemory, "open", opened), \
            mock.patch.object(signal, "signal"), \
            redirect_stdout(out):  # fmt: skip
            self.assertEqual(vh.main(["--full"]), 0)
        self.assertEqual(raced["order"], ["tools-tests", "test", "test-postgres"])
        lines = out.getvalue().splitlines()
        self.assertEqual(lines[0], "verify-head: remembered lint")
        self.assertIn(" remembered=lint@0123456789ab ", lines[1])

    def test_force_skips_no_target_out_of_reach(self):
        raced = {}

        def race(sha, *_a, order, mode, **_k):
            raced["order"] = order
            return vh.Race(sha=sha, outcome="GREEN", ci_note="consulted", mode=mode)

        opened = mock.MagicMock(return_value=INERT)
        with mock.patch.object(ci_mirror, "load", return_value=MANIFEST), \
            mock.patch.object(ci_mirror, "load_hooks", return_value=HOOKS), \
            mock.patch.object(vh, "diff_files", return_value=["a.md"]), \
            mock.patch.object(vh, "race", side_effect=race), \
            mock.patch.object(vh, "read_head", return_value=SHA), \
            mock.patch.object(vh, "local_only_reason", return_value=""), \
            mock.patch.object(vh, "sample_fleet"), \
            mock.patch.object(vh, "_git", return_value="dirty"), \
            mock.patch.object(vh.gate_slots, "hold", return_value=contextlib.nullcontext()), \
            mock.patch.object(vh.GateMemory, "open", opened), \
            mock.patch.object(signal, "signal"), \
            redirect_stdout(io.StringIO()):  # fmt: skip
            self.assertEqual(vh.main(["--full", "--force"]), 0)
        self.assertEqual(
            raced["order"], ["lint", "tools-tests", "test", "test-postgres"]
        )
        self.assertIs(opened.call_args.args[-1], True)

    def test_force_needs_full(self):
        with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            vh.main(["--force"])


class FullModeTest(unittest.TestCase):
    def test_stages_are_the_manifest_targets_lint_first(self):
        stages, buckets = vh.full_plan(MANIFEST)
        self.assertEqual(
            stages,
            (
                ("lint", ["make", "lint"]),
                ("tools-tests", ["make", "tools-tests"]),
                ("test", ["make", "test"]),
                ("test-postgres", ["make", "test-postgres"]),
            ),
        )
        self.assertEqual(list(buckets), [n for n, _ in stages])
        self.assertEqual(buckets["lint"][1], {"Lint", "Lint (clippy)"})
        self.assertEqual(vh.stage_cmd("test", SHA, stages), ["make", "test"])

    def test_a_stage_settles_on_ci_only_when_every_mirrored_context_is_green(self):
        _, buckets = vh.full_plan(MANIFEST)
        pattern, expected = buckets["lint"]
        lint_only = [{"name": "Lint", "bucket": "pass"}]
        self.assertEqual(vh.bucket_state(lint_only, pattern, expected), PEND)
        both = lint_only + [{"name": "Lint (clippy)", "bucket": "pass"}]
        self.assertEqual(vh.bucket_state(both, pattern, expected)[0], "green")
        # Exact names: `Tests` never matches `Tests (Postgres)`.
        pattern, expected = buckets["test"]
        other = [
            {"name": "Tests", "bucket": "pass"},
            {"name": "Tests (Postgres)", "bucket": "fail"},
        ]
        self.assertEqual(vh.bucket_state(other, pattern, expected), ("green", "Tests"))

    def test_the_race_runs_every_stage_and_the_verdict_says_full(self):
        stages, _ = vh.full_plan(MANIFEST)
        order = [n for n, _ in stages]
        h = Harness({n: (1, 0, "") for n in order}, local_only=vh.SKIPPED_BY_TRAILER)
        r = vh.race(
            SHA,
            h.local_only,
            start=h.start,
            ci=h.ci,
            head=lambda: SHA,
            dirty=h.dirty,
            clock=h.clock,
            sleep=h.clock.sleep,
            interval=30,
            timeout=600,
            order=order,
            mode="full",
        )
        self.assertEqual(r.outcome, "GREEN")
        self.assertEqual(list(h.started), order)
        line = vh.render(r, 3)
        self.assertTrue(
            line.startswith("verify-head: GREEN sha=0123456789ab mode=full lint=")
        )
        self.assertIn("test-postgres=local:green[", line)

    def plan(self, files):
        """The committed manifest's plan for ``files``: stages run, verdict."""
        rows, hooks = ci_mirror.load(), ci_mirror.load_hooks()
        plan = vh.reach_plan(rows, hooks, files)
        stages, _ = vh.full_plan(rows, frozenset(plan.targets), tuple(plan.hooks))
        return dict(stages), plan

    def test_a_docs_only_branch_adds_the_tools_tests_as_ci_does(self):
        stages, _ = self.plan(["docs/ci/README.md", "README.md"])
        self.assertEqual(list(stages), ["lint", "tools-tests", "node-version-check"])

    def test_a_frontend_only_branch_skips_the_rust_and_tools_stages(self):
        stages, plan = self.plan(["frontend/src/app.tsx"])
        self.assertNotIn("tools-tests", stages)
        self.assertNotIn("test", stages)

    def test_a_template_only_branch_runs_lint_and_the_tools_tests(self):
        stages, plan = self.plan(["infra/aws/node.yml"])
        self.assertEqual(
            stages,
            {
                "lint": [
                    "env",
                    "SKIP=biome,clippy,rustdoc,tsc,tsc-sdk",
                    "make",
                    "lint",
                ],
                "tools-tests": ["make", "tools-tests"],
                "node-version-check": ["make", "node-version-check"],
            },
        )
        self.assertEqual(
            plan.verdict[-5:],
            ["lint:biome", "lint:clippy", "lint:rustdoc", "lint:tsc", "lint:tsc-sdk"],
        )
        self.assertEqual(len(plan.lines), len(plan.verdict))
        self.assertNotIn("tools-tests", plan.verdict)

    def test_a_python_tool_branch_adds_the_tools_tests(self):
        stages, plan = self.plan([".claude/tools/startup.py", "docs/ci/README.md"])
        self.assertEqual(list(stages), ["lint", "tools-tests", "node-version-check"])
        self.assertIn("clippy", plan.hooks)

    def test_a_rust_crate_branch_adds_clippy_rustdoc_and_the_reached_tests(self):
        stages, plan = self.plan(["sdk/rs/src/lib.rs"])
        self.assertEqual(
            list(stages),
            ["lint", "test", "test-no-teardown", "test-parity", "test-postgres",
             "sdk-test", "node-version-check"],
        )  # fmt: skip
        self.assertEqual(plan.hooks, ["biome", "tsc", "tsc-sdk"])
        self.assertNotIn("clippy", stages["lint"][1])

    def test_an_unclaimed_path_runs_everything(self):
        for files in (["cfg/pre-commit-lint.yml"], ["docs/x.md", "cfg/new.yml"], []):
            with self.subTest(files=files):
                stages, plan = self.plan(files)
                self.assertEqual(plan.verdict, [])
                self.assertEqual(
                    list(stages), ci_mirror.local_targets(ci_mirror.load())
                )
                self.assertEqual(stages["lint"], ["make", "lint"])
        # git could not say: nothing is skipped either.
        self.assertEqual(self.plan(None)[1].verdict, [])

    def test_the_verdict_carries_the_skips(self):
        plan = vh.reach_plan(MANIFEST, HOOKS, [".claude/tools/x.py"])
        self.assertEqual(
            plan.verdict, ["test", "test-postgres", "lint:clippy", "lint:tsc"]
        )
        r = vh.Race(sha=SHA, outcome="GREEN", ci_note="consulted", mode="full")
        r.order, r.skipped = ["lint"], plan.verdict
        self.assertIn(
            " skipped=test,test-postgres,lint:clippy,lint:tsc wall=", vh.render(r, 1)
        )

    def test_diff_files_unions_branch_uncommitted_and_untracked(self):
        repo = Path(tempfile.mkdtemp())
        here = os.getcwd()
        self.addCleanup(os.chdir, here)
        os.chdir(repo)

        def git(*args):
            subprocess.run(
                ["git", "-c", "commit.gpgsign=false", *args],
                check=True,
                capture_output=True,
            )

        git("init", "-q", "-b", "main")
        git("config", "user.email", "t@example.invalid")
        git("config", "user.name", "t")
        (repo / "a.md").write_text("a")
        (repo / "old.rs").write_text("o")
        git("add", ".")
        git("commit", "-q", "-m", "base")
        git("checkout", "-q", "-b", "feature")
        git("mv", "old.rs", "new.rs")
        git("commit", "-q", "-m", "rename")
        (repo / "a.md").write_text("changed")
        (repo / "c.txt").write_text("untracked")
        self.assertEqual(vh.diff_files("main"), ["a.md", "c.txt", "new.rs", "old.rs"])
        # No merge base to diff from: unknown, so nothing is skipped.
        self.assertIsNone(vh.diff_files("no-such-ref"))

    def test_a_refused_slot_count_is_a_usage_error_before_any_stage(self):
        err = io.StringIO()
        dev_config_fixture.use(self, {"gate.slots": 0})
        with mock.patch.object(ci_mirror, "load", return_value=MANIFEST), \
            mock.patch.object(ci_mirror, "load_hooks", return_value=HOOKS), \
            mock.patch.object(ci_reach.cargo_scope, "test_seeds", return_value=[]), \
            mock.patch.object(vh, "diff_files", return_value=[]), \
            mock.patch.object(vh, "read_head", return_value=SHA), \
            mock.patch.object(vh, "race", side_effect=AssertionError("raced")), \
            mock.patch.object(vh.GateMemory, "open", return_value=INERT), \
            redirect_stdout(io.StringIO()), redirect_stderr(err):  # fmt: skip
            self.assertEqual(vh.main(["--full"]), 2)
        self.assertIn("gate.slots=0 is refused", err.getvalue())

    def test_main_full_prints_the_skips_and_races_only_the_rest(self):
        handlers = {
            s: signal.getsignal(s)
            for s in (signal.SIGTERM, signal.SIGHUP, signal.SIGINT)
        }
        for sig, handler in handlers.items():
            self.addCleanup(signal.signal, sig, handler)
        raced = {}
        hold = mock.MagicMock(return_value=contextlib.nullcontext())

        def race(sha, *_a, order, mode, **_k):
            raced["order"] = order
            return vh.Race(
                sha=sha, outcome="GREEN", ci_note="consulted", order=[], mode=mode
            )

        out = io.StringIO()
        with mock.patch.object(ci_mirror, "load", return_value=MANIFEST), \
            mock.patch.object(ci_mirror, "load_hooks", return_value=HOOKS), \
            mock.patch.object(ci_reach.cargo_scope, "test_seeds", return_value=[]), \
            mock.patch.object(
                vh, "diff_files", return_value=[".claude/tools/x.py"]
            ), \
            mock.patch.object(vh, "race", side_effect=race), \
            mock.patch.object(vh, "read_head", return_value=SHA), \
            mock.patch.object(vh, "local_only_reason", return_value=""), \
            mock.patch.object(vh, "sample_fleet"), \
            mock.patch.object(vh, "_git", return_value="dirty"), \
            mock.patch.object(vh.gate_slots, "hold", hold), \
            mock.patch.object(vh.GateMemory, "open", return_value=INERT), \
            redirect_stdout(out):  # fmt: skip
            self.assertEqual(vh.main(["--full"]), 0)
        self.assertIsNone(hold.call_args.kwargs["abandon"])
        hold.assert_called_once()
        self.assertEqual(raced["order"], ["lint", "tools-tests"])
        lines = out.getvalue().splitlines()
        self.assertEqual(
            lines[:4],
            [
                "verify-head: skipped test (reach program; branch reaches tools,always)",
                "verify-head: skipped test-postgres (reach program; "
                "branch reaches tools,always)",
                "verify-head: skipped lint hook clippy (reach rust; "
                "branch reaches tools,always)",
                "verify-head: skipped lint hook tsc (reach frontend; "
                "branch reaches tools,always)",
            ],
        )
        self.assertIn(" skipped=test,test-postgres,lint:clippy,lint:tsc ", lines[4])

    def remote_started(self, hold, race, states=None):
        """``main --full --remote-started`` with the slot and CI stubbed."""
        out = io.StringIO()
        green = {"lint": ("green", "Lint"), "tools-tests": ("green", "T")}
        with mock.patch.object(ci_mirror, "load", return_value=MANIFEST), \
            mock.patch.object(ci_mirror, "load_hooks", return_value=HOOKS), \
            mock.patch.object(ci_reach.cargo_scope, "test_seeds", return_value=[]), \
            mock.patch.object(
                vh, "diff_files", return_value=[".claude/tools/x.py"]
            ), \
            mock.patch.object(vh, "race", side_effect=race), \
            mock.patch.object(vh, "read_head", return_value=SHA), \
            mock.patch.object(vh, "read_ci", return_value=states or green), \
            mock.patch.object(vh, "local_only_reason", return_value=""), \
            mock.patch.object(vh, "sample_fleet"), \
            mock.patch.object(vh, "_git", return_value="dirty"), \
            mock.patch.object(vh.gate_slots, "hold", hold), \
            mock.patch.object(vh.GateMemory, "open", return_value=INERT), \
            mock.patch.object(signal, "signal"), \
            redirect_stdout(out):  # fmt: skip
            code = vh.main(["--full", "--remote-started"])
        return code, out.getvalue().splitlines()[-1]

    def test_remote_started_races_with_the_no_checks_bound(self):
        raced = {}

        def race(sha, *_a, order, mode, bound, **_k):
            raced["bound"] = bound
            return vh.Race(sha=sha, outcome="GREEN", ci_note="consulted", order=[])

        hold = mock.MagicMock(return_value=contextlib.nullcontext())
        code, _ = self.remote_started(hold, race)
        self.assertEqual(code, 0)
        self.assertEqual(raced["bound"], vh.NO_CHECKS_READS)
        self.assertIsInstance(hold.call_args.kwargs["abandon"], vh.RemoteWatch)

    def test_a_remote_settled_during_the_slot_wait_runs_nothing_locally(self):
        def hold(abandon, report):
            # The wait misses, asks the watch, and the remote is all green.
            self.assertTrue(abandon())
            raise vh.gate_slots.SlotAbandoned()

        code, line = self.remote_started(
            mock.MagicMock(side_effect=hold), AssertionError("raced")
        )
        self.assertEqual(code, 0)
        self.assertTrue(line.startswith("verify-head: GREEN"), line)
        self.assertIn("lint=ci:green[Lint]", line)
        self.assertIn("killed=-", line)

    def test_a_remote_red_during_the_slot_wait_is_red_with_nothing_run(self):
        def hold(abandon, report):
            self.assertTrue(abandon())
            raise vh.gate_slots.SlotAbandoned()

        code, line = self.remote_started(
            mock.MagicMock(side_effect=hold),
            AssertionError("raced"),
            {"lint": ("red", "Lint"), "tools-tests": ("pending", "")},
        )
        self.assertEqual(code, 1)
        self.assertIn("lint=ci:red[Lint]", line)
        self.assertIn("tools-tests=-:unsettled", line)

    def test_the_race_record_carries_its_sides_and_the_slot_wait(self):
        result = vh.remote_ended(SHA, ["lint", "test"], {
            "lint": ("green", "Lint"), "test": ("pending", "")})  # fmt: skip
        with mock.patch.object(vh, "_git", return_value=""), \
            mock.patch.object(vh.ci_verdicts, "head_tree", return_value="t"), \
            mock.patch.object(vh.ci_verdicts, "append") as append:  # fmt: skip
            vh.record_race(result, SHA, slot_abandoned=True)
        record, tree = append.call_args.args
        self.assertEqual(tree, "t")
        self.assertEqual(record["sides"], {"lint": "ci"})
        self.assertTrue(record["slot_abandoned"])
        self.assertIsNone(record["local"])
        # A dirty tree raced content no commit holds: nothing is written.
        with mock.patch.object(vh, "_git", return_value=" M x"), \
            mock.patch.object(vh.ci_verdicts, "append") as append:  # fmt: skip
            vh.record_race(result, SHA)
        append.assert_not_called()

    def test_the_committed_manifest_loads_into_a_plan(self):
        stages, buckets = vh.full_plan(ci_mirror.load())
        self.assertEqual(stages[0], ("lint", ["make", "lint"]))
        self.assertIn("test", buckets)
        self.assertTrue(all(expected for _, expected in buckets.values()))

    def test_a_non_required_red_never_reaches_a_raced_check(self):
        """The race reads only the manifest's (required) contexts, so the
        gate's head cancel cannot fire on a check the ruleset leaves out."""
        _, buckets = vh.full_plan(ci_mirror.load())
        checks = [{"name": "A check the ruleset leaves out", "bucket": "fail"}]
        for name, (pattern, expected) in buckets.items():
            self.assertNotEqual(
                vh.bucket_state(checks, pattern, expected)[0], "red", name
            )

    def test_a_bad_manifest_is_a_usage_error_before_any_stage(self):
        def broken(*_):
            raise ci_mirror.ManifestError("not JSON")

        real_load, real_stage = ci_mirror.load, vh.Stage
        ci_mirror.load = broken
        vh.Stage = lambda *a: self.fail("a stage started")
        self.addCleanup(setattr, ci_mirror, "load", real_load)
        self.addCleanup(setattr, vh, "Stage", real_stage)
        err = io.StringIO()
        with redirect_stderr(err):
            self.assertEqual(vh.main(["--full"]), 2)
        self.assertIn("bad CI-mirror manifest: not JSON", err.getvalue())

    def test_the_abridged_line_carries_no_mode(self):
        r = vh.Race(sha=SHA, outcome="GREEN", ci_note="consulted")
        self.assertNotIn("mode=", vh.render(r, 1))


class ReadCiTest(unittest.TestCase):
    def setUp(self):
        self.calls = []
        self._gh, self._read = wfc._gh, wfc.read_checks
        self.addCleanup(setattr, wfc, "_gh", self._gh)
        self.addCleanup(setattr, wfc, "read_checks", self._read)

    def stub(self, code, out, checks=()):
        wfc._gh = lambda args: self.calls.append(args) or (code, out, "boom")
        wfc.read_checks = lambda pr, repo: list(checks)

    def test_other_head_is_none(self):
        self.stub(0, '{"number": 7, "headRefOid": "other"}')
        self.assertIsNone(vh.read_ci(SHA, "7", "o/r"))
        self.assertEqual(self.calls[0][:3], ["pr", "view", "7"])

    def test_this_head_reads_checks(self):
        self.stub(
            0,
            '{"number": 7, "headRefOid": "%s"}' % SHA,
            [{"name": "Lint", "bucket": "fail"}],
        )
        self.assertEqual(vh.read_ci(SHA, "7", "o/r")["lint"], ("red", "Lint"))

    def test_failures_raise_the_watcher_error(self):
        for code, out in ((1, ""), (0, "[]")):
            self.stub(code, out)
            with self.assertRaises(wfc.WaitForChecksError):
                vh.read_ci(SHA, "7", "o/r")

    def test_a_head_with_no_check_yet_is_empty(self):
        self.stub(0, '{"number": 7, "headRefOid": "%s"}' % SHA, [])
        self.assertEqual(vh.read_ci(SHA, "7", "o/r"), {})


class NoChecksWindowTest(unittest.TestCase):
    """The first seconds after the trigger push: no check yet is not started."""

    STAGES = {"lint": (None, 0, ""), "test": (None, 0, "")}

    def test_no_checks_is_never_green_or_red(self):
        h = Harness(self.STAGES, [{}, None, {}], interval=1, timeout=10)
        r = h.run()
        self.assertEqual(r.outcome, "TIMEOUT")  # unbounded: waits the timeout
        self.assertEqual(r.settled, {})

    def test_the_bound_refuses_a_head_that_never_registers(self):
        h = Harness(self.STAGES, [{}, None, {}, {}], interval=1, bound=3)
        r = h.run()
        self.assertEqual(r.outcome, vh.NO_CHECKS)
        self.assertEqual(h.ci_reads, 3)
        self.assertEqual(r.killed, ["lint"])
        self.assertEqual(r.settled, {})

    def test_checks_that_register_inside_the_bound_race_as_usual(self):
        h = Harness(
            {"lint": (None, 0, ""), "test": (2, 0, "")},
            [{}, {}, ci(lint=GREEN_LINT), None, None, None, None],
            interval=1,
            bound=3,
        )
        r = h.run()
        # Once a check is seen, later empty reads count toward no bound.
        self.assertEqual(r.outcome, "GREEN")
        self.assertEqual(r.settled["lint"].side, "ci")

    def test_the_bound_is_the_ci_waits_own(self):
        self.assertEqual(vh.NO_CHECKS_READS, wfc.MAX_NONE_ROUNDS)


class RemoteWatchTest(unittest.TestCase):
    """The slot wait's give-up: CI settled every raced check, or one red."""

    def watch(self, *reads):
        clock = Clock()
        script = list(reads)

        def read():
            entry = script.pop(0)
            if isinstance(entry, Exception):
                raise entry
            return entry

        return vh.RemoteWatch(read, 20, clock=clock), clock

    def test_reads_ci_at_most_every_interval(self):
        w, clock = self.watch(ci(), ci(lint=GREEN_LINT, test=GREEN_TEST))
        self.assertFalse(w())
        clock.sleep(2)
        self.assertFalse(w())  # inside the interval: no read
        clock.sleep(20)
        self.assertTrue(w())

    def test_pending_no_checks_and_failed_reads_do_not_settle(self):
        w, clock = self.watch(
            ci(lint=GREEN_LINT), {}, None, wfc.WaitForChecksError("x")
        )
        for _ in range(4):
            self.assertFalse(w())
            clock.sleep(20)

    def test_one_red_settles(self):
        w, _ = self.watch(ci(test=("red", "Tests")))
        self.assertTrue(w())
        self.assertEqual(w.states["test"], ("red", "Tests"))

    def test_remote_ended_runs_nothing_and_names_ci(self):
        green = vh.remote_ended(SHA, ["lint", "test"], ci(GREEN_LINT, GREEN_TEST))
        self.assertEqual(green.outcome, "GREEN")
        self.assertEqual({s.side for s in green.settled.values()}, {"ci"})
        self.assertEqual(green.killed, [])
        red = vh.remote_ended(SHA, ["lint", "test"], ci(test=("red", "Tests")))
        self.assertEqual(red.outcome, "RED")
        self.assertNotIn("lint", red.settled)
        self.assertIn("test=ci:red[Tests]", vh.render(red, 3))


class VerdictLineTest(unittest.TestCase):
    def test_shape(self):
        r = vh.Race(sha=SHA, outcome="GREEN", ci_note="consulted", killed=["lint"])
        r.settled["lint"] = vh.Settled("ci", True, "Lint")
        r.settled["test"] = vh.Settled("local", True, "/tmp/t.log")
        self.assertEqual(
            vh.render(r, 211.6),
            "verify-head: GREEN sha=0123456789ab lint=ci:green[Lint] "
            "test=local:green[/tmp/t.log] wall=212s killed=lint ci=consulted",
        )

    def test_unsettled_and_unpushed(self):
        r = vh.Race(sha=SHA, outcome="RED", ci_note=vh.NOT_PUSHED)
        r.settled["lint"] = vh.Settled("local", False, "/l.log:3: x.Failed")
        line = vh.render(r, 5)
        self.assertIn("lint=local:red[/l.log:3: x.Failed] test=-:unsettled", line)
        self.assertTrue(line.endswith("killed=- ci=" + vh.NOT_PUSHED))


#: A scoped `make test-abridged` log ending in the pool's E0463 doctest race:
#: the unit and integration binaries green, one doctest unable to find a crate.
RACE_LOG = """\
cargo_scope: cargo test -p dropset-feeds --features dropset-feeds/http
   Compiling dropset-feeds v0.1.0
     Running lib target src/lib.rs (target/debug/deps/dropset_feeds-1a2b)

running 12 tests
test result: ok. 12 passed; 0 failed; 0 ignored

   Doc-tests dropset_feeds

running 3 tests
test src/source.rs - source::Source (line 14) ... FAILED
test src/sink.rs - sink::Sink (line 9) ... ok

failures:

---- src/source.rs - source::Source (line 14) stdout ----
error[E0463]: can't find crate for `dropset_feeds`
 --> src/source.rs:15:1

error: aborting due to 1 previous error

Couldn't compile the test.

failures:
    src/source.rs - source::Source (line 14)

test result: FAILED. 2 passed; 1 failed; 0 ignored
error: doctest failed, to rerun pass `-p dropset-feeds --doc`
"""

#: The crate-compile form, from the 2382 session's log tail: rustdoc failed
#: compiling the crate itself, so no doctest ran and no failure block exists.
CRATE_COMPILE_LOG = """\
cargo_scope: cargo test -p dropset-archive
     Running lib target src/lib.rs (target/debug/deps/dropset_archive-9f8e)

running 40 tests
test result: ok. 40 passed; 0 failed; 0 ignored

   Doc-tests dropset_archive
error[E0463]: can't find crate for `dropset_sdk`
  --> archive/src/decode.rs:14:5
   |
14 | use dropset_sdk::generated::accounts;
   |     ^^^^^^^^^^^ can't find crate

error: aborting due to 1 previous error

For more information about this error, try `rustc --explain E0463`.
error: doctest failed, to rerun pass `-p dropset-archive --doc`
"""

LANE_ENV = {
    "CARGO_BUILD_BUILD_DIR": "/pool/lane-0",
    "RUSTC_WORKSPACE_WRAPPER": "/repo/.claude/worktrees/2382/wrap",
}

#: A trimmed ``cargo metadata``: the archive crate's lib sets ``doctest = false``,
#: the feeds lib does not, a bin's flag is not a lib's, a proc-macro is a
#: lib, and a non-member's flag is never read.
DOC_OFF_METADATA = {
    "workspace_members": ["archive-id", "feeds-id", "bot-id", "macros-id"],
    "packages": [
        {
            "id": "macros-id",
            "name": "dropset-macros",
            "targets": [{"kind": ["proc-macro"], "doctest": False}],
        },
        {
            "id": "archive-id",
            "name": "dropset-archive",
            "targets": [
                {"kind": ["lib"], "doctest": False},
                {"kind": ["bin"], "doctest": False},
            ],
        },
        {
            "id": "feeds-id",
            "name": "dropset-feeds",
            "targets": [{"kind": ["lib"], "doctest": True}],
        },
        {
            "id": "bot-id",
            "name": "dropset-maker-bot",
            "targets": [
                {"kind": ["lib"], "doctest": True},
                {"kind": ["bin"], "doctest": False},
            ],
        },
        {
            "id": "dep-id",
            "name": "some-dep",
            "targets": [{"kind": ["lib"], "doctest": False}],
        },
    ],
}


class DoctestRaceTest(unittest.TestCase):
    def log(self, text: str) -> Path:
        path = Path(tempfile.mkdtemp()) / "test.log"
        path.write_text(text)
        return path

    def test_the_race_shape_is_recognized(self):
        self.assertTrue(vh.is_doctest_race(self.log(RACE_LOG)))

    def test_the_crate_compile_shape_is_recognized(self):
        self.assertTrue(vh.is_doctest_race(self.log(CRATE_COMPILE_LOG)))

    def test_another_error_code_in_the_crate_compile_shape_is_not_the_race(self):
        text = CRATE_COMPILE_LOG.replace(
            "error: aborting",
            "error[E0425]: cannot find value `x` in this scope\n\nerror: aborting",
        )
        self.assertFalse(vh.is_doctest_race(self.log(text)))

    def test_the_crate_compile_shape_after_a_red_binary_is_not_the_race(self):
        text = CRATE_COMPILE_LOG.replace(
            "test result: ok. 40 passed; 0 failed",
            "test result: FAILED. 39 passed; 1 failed",
        )
        self.assertFalse(vh.is_doctest_race(self.log(text)))

    def test_a_doctest_section_with_no_error_is_not_the_race(self):
        text = CRATE_COMPILE_LOG.split("error[E0463]")[0] + "test result: ok.\n"
        self.assertFalse(vh.is_doctest_race(self.log(text)))

    def test_the_attribution_names_lane_key_and_crate(self):
        self.assertEqual(
            vh.race_attribution(self.log(CRATE_COMPILE_LOG), LANE_ENV),
            "lane:/pool/lane-0,key:/repo/.claude/worktrees/2382/wrap,crate:dropset_sdk",
        )

    def test_the_build_dir_beats_a_set_target_dir(self):
        env = {"CARGO_BUILD_BUILD_DIR": "/pool/lane-0", "CARGO_TARGET_DIR": "/t"}
        self.assertTrue(
            vh.race_attribution(self.log(CRATE_COMPILE_LOG), env).startswith(
                "lane:/pool/lane-0,"
            )
        )

    def test_a_pre_split_session_s_lane_is_its_target_dir(self):
        env = {"CARGO_TARGET_DIR": "/pool/lane-1"}
        self.assertTrue(
            vh.race_attribution(self.log(CRATE_COMPILE_LOG), env).startswith(
                "lane:/pool/lane-1,key:-,"
            )
        )

    def test_the_attribution_marks_an_unset_variable(self):
        self.assertEqual(
            vh.race_attribution(self.log(RACE_LOG), {}),
            "lane:-,key:-,crate:dropset_feeds",
        )

    def test_the_attribution_rides_the_recovery_path_only(self):
        runs = {
            "recovered": {
                "lint": (1, 0, ""),
                "test": (2, 101, CRATE_COMPILE_LOG),
                vh.DOC_RETRY: (2, 0, "test result: ok.\n"),
            },
            "green": {"lint": (1, 0, ""), "test": (2, 0, "test result: ok.\n")},
            "red": {
                "lint": (1, 0, ""),
                "test": (2, 101, "test result: FAILED. 1 failed\n"),
            },
        }
        lines = {}
        with mock.patch.dict(os.environ, LANE_ENV):
            for name, stages in runs.items():
                lines[name] = vh.render(Harness(stages, [ci()] * 10).run(), 1)
        self.assertIn(
            "recovered=doctest-e0463 race=lane:/pool/lane-0,"
            "key:/repo/.claude/worktrees/2382/wrap,crate:dropset_sdk ci=",
            lines["recovered"],
        )
        for name in ("green", "red"):
            for needle in ("race=", "lane:", "key:", "crate:"):
                self.assertNotIn(needle, lines[name], name)

    def test_a_real_doctest_failure_beside_it_is_not_the_race(self):
        text = RACE_LOG.replace(
            "failures:\n    src/source.rs",
            "---- src/sink.rs - sink::Sink (line 9) stdout ----\n"
            "assertion `left == right` failed\n\nfailures:\n    src/source.rs",
        )
        self.assertFalse(vh.is_doctest_race(self.log(text)))

    def test_a_failing_unit_binary_is_not_the_race(self):
        text = RACE_LOG.replace("12 passed; 0 failed", "11 passed; 1 failed").replace(
            "test result: ok.", "test result: FAILED."
        )
        self.assertFalse(vh.is_doctest_race(self.log(text)))

    def test_no_doctest_section_is_not_the_race(self):
        text = "error[E0463]: can't find crate for `std`\nerror: could not compile\n"
        self.assertFalse(vh.is_doctest_race(self.log(text)))

    def test_an_e0463_before_the_doctests_is_not_the_race(self):
        # A build-time E0463 above the doctest section is a real break, even
        # when the doctests that follow fail the same way.
        text = RACE_LOG.replace(
            "   Doc-tests", "error[E0463]: can't find crate for `serde`\n   Doc-tests"
        )
        self.assertFalse(vh.is_doctest_race(self.log(text)))

    def test_the_retry_stage_reads_the_failed_test_log(self):
        tmp = Path(tempfile.mkdtemp())
        real = wfc.log_dir
        self.addCleanup(setattr, wfc, "log_dir", real)
        wfc.log_dir = lambda: tmp
        vh.log_path_for(SHA, "test").write_text(RACE_LOG)
        # Keep the live metadata read out of a unit test.
        patch = mock.patch.object(vh, "workspace_metadata", return_value={})
        patch.start()
        self.addCleanup(patch.stop)
        self.assertEqual(
            vh.stage_cmd(vh.DOC_RETRY, SHA)[-3:],
            ["--features", "dropset-feeds/http", "--doc"],
        )
        self.assertEqual(vh.stage_cmd("test", SHA), ["make", "test-abridged"])

    def test_a_retry_killed_by_ci_claims_no_recovery(self):
        h = Harness(
            {
                "lint": (1, 0, ""),
                "test": (2, 101, RACE_LOG),
                vh.DOC_RETRY: (None, 0, ""),
            },
            [ci()] * 3 + [ci(test=GREEN_TEST)] * 5,
            interval=2,
        )
        r = h.run()
        self.assertEqual(r.outcome, "GREEN")
        self.assertEqual(r.settled["test"].side, "ci")
        self.assertIn(vh.DOC_RETRY, h.started)
        self.assertEqual(r.recovered, "")
        self.assertNotIn("recovered=", vh.render(r, 1))
        # Attribution rides the retry's start, so a killed retry still names
        # the lane and key it raced under.
        self.assertIn("race=lane:", vh.render(r, 1))

    def test_the_retry_keeps_the_failed_run_scope(self):
        self.assertEqual(
            vh.doctest_retry_cmd(self.log(RACE_LOG), metadata={}),
            [
                "cargo",
                "test",
                "-p",
                "dropset-feeds",
                "--features",
                "dropset-feeds/http",
                "--doc",
            ],
        )

    def test_the_print_flag_prints_the_retry_and_races_nothing(self):
        out = io.StringIO()
        with (
            mock.patch.object(vh, "workspace_metadata", return_value={}),
            # A falsy SHA, so a fall-through returns 2 before any stage spawns.
            mock.patch.object(vh, "read_head", return_value="") as head,
            redirect_stdout(out),
        ):
            code = vh.main(["--print-doctest-retry", str(self.log(RACE_LOG))])
        self.assertEqual(code, 0)
        self.assertEqual(
            out.getvalue(),
            "cargo test -p dropset-feeds --features dropset-feeds/http --doc\n",
        )
        head.assert_not_called()

    def test_the_retry_falls_back_to_the_workspace(self):
        self.assertEqual(
            vh.doctest_retry_cmd(self.log("no echo here\n"), metadata={}),
            ["cargo", "test", "--doc"],
        )

    def test_only_a_member_lib_with_doctests_off_is_skipped(self):
        self.assertEqual(
            vh.doc_off_packages(DOC_OFF_METADATA),
            {"dropset-archive", "dropset-macros"},
        )
        self.assertEqual(vh.doc_off_packages(None), set())

    def test_the_workspace_retry_excludes_a_doc_off_crate(self):
        self.assertEqual(
            vh.doctest_retry_cmd(self.log("no echo here\n"), DOC_OFF_METADATA),
            [
                "cargo",
                "test",
                "--workspace",
                "--exclude",
                "dropset-archive",
                "--exclude",
                "dropset-macros",
                "--doc",
            ],
        )

    def test_unreadable_metadata_skips_nothing(self):
        for run in (
            mock.Mock(side_effect=FileNotFoundError),
            mock.Mock(side_effect=subprocess.TimeoutExpired("cargo", 60)),
            mock.Mock(return_value=mock.Mock(returncode=0, stdout="not json")),
            mock.Mock(return_value=mock.Mock(returncode=0, stdout="[]")),
            mock.Mock(return_value=mock.Mock(returncode=101, stdout="")),
        ):
            with mock.patch.object(vh.subprocess, "run", run):
                self.assertIsNone(vh.workspace_metadata())

    def test_the_scoped_retry_drops_a_doc_off_crate_and_its_features(self):
        log = self.log(
            "cargo_scope: cargo test -p dropset-feeds -p dropset-archive"
            " --features dropset-feeds/http,dropset-archive/live\n"
        )
        self.assertEqual(
            vh.doctest_retry_cmd(log, DOC_OFF_METADATA),
            [
                "cargo",
                "test",
                "-p",
                "dropset-feeds",
                "--features",
                "dropset-feeds/http",
                "--doc",
            ],
        )

    def test_a_scope_of_only_doc_off_crates_reruns_nothing(self):
        log = self.log("cargo_scope: cargo test -p dropset-archive\n")
        self.assertEqual(vh.doctest_retry_cmd(log, DOC_OFF_METADATA), ["true"])

    def test_the_race_is_retried_once_and_the_retry_settles(self):
        h = Harness(
            {
                "lint": (1, 0, ""),
                "test": (2, 101, RACE_LOG),
                vh.DOC_RETRY: (2, 0, "test result: ok.\n"),
            },
            [ci()] * 10,
        )
        r = h.run()
        self.assertEqual(r.outcome, "GREEN")
        self.assertEqual(r.recovered, vh.DOCTEST_RACE)
        self.assertEqual(list(h.started), ["lint", "test", vh.DOC_RETRY])
        self.assertRegex(vh.render(r, 1), r"recovered=doctest-e0463 race=\S+ ci=")

    def test_a_second_race_is_reported_red(self):
        h = Harness(
            {
                "lint": (1, 0, ""),
                "test": (2, 101, RACE_LOG),
                vh.DOC_RETRY: (2, 101, RACE_LOG),
            },
            [ci()] * 10,
        )
        r = h.run()
        self.assertEqual(r.outcome, "RED")
        self.assertEqual(r.recovered, vh.DOCTEST_RACE)
        self.assertFalse(r.settled["test"].green)


TOOLCHAIN_LOG = "error: toolchain '1.95.0-sbpf-solana-v1.57' is not installed\n"


class ToolchainRetryTest(unittest.TestCase):
    def run_with(self, attempts):
        """Race a two-stage gate whose ``test`` runs ``attempts`` in turn."""
        h = Harness({"lint": (1, 0, ""), "test": (1, 0, "")}, [ci()] * 20)
        queue = list(attempts)

        def start(name):
            if name == "test":
                h.specs["test"] = queue.pop(0)
            return Harness.start(h, name)

        h.start = start
        return h.run(), queue

    def test_a_missing_toolchain_is_retried_once_and_stated(self):
        r, left = self.run_with([(1, 1, TOOLCHAIN_LOG), (1, 0, "test result: ok.\n")])
        self.assertEqual((r.outcome, left), ("GREEN", []))
        self.assertIn("recovered=sbpf-toolchain-missing", vh.render(r, 1))

    def test_a_second_miss_is_red(self):
        r, _ = self.run_with([(1, 1, TOOLCHAIN_LOG), (1, 1, TOOLCHAIN_LOG)])
        self.assertEqual(r.outcome, "RED")
        self.assertEqual(r.recovered, "")

    def test_any_other_failure_is_never_retried(self):
        r, left = self.run_with(
            [(1, 101, "test result: FAILED. 1 failed\n"), (1, 0, "")]
        )
        self.assertEqual(r.outcome, "RED")
        self.assertEqual(len(left), 1)


class FailureLineTest(unittest.TestCase):
    def test_falls_back_to_last_line(self):
        log = Path(tempfile.mkdtemp()) / "x.log"
        log.write_text("compiling\nmake: *** [x] Error 2\n\n")
        self.assertEqual(vh.failure_line(log), f"{log}:2: make: *** [x] Error 2")

    def test_rust_error(self):
        log = Path(tempfile.mkdtemp()) / "x.log"
        log.write_text("warning: x\nerror[E0425]: cannot find value\n")
        self.assertTrue(
            vh.failure_line(log).endswith(":2: error[E0425]: cannot find value")
        )


@unittest.skipUnless(hasattr(os, "killpg"), "needs process groups")
class StageKillTest(unittest.TestCase):
    def test_kill_takes_the_whole_group(self):
        log = Path(tempfile.mkdtemp()) / "s.log"
        # The leader spawns a grandchild sleeper and prints its pid.
        code = (
            "import subprocess,sys,time;"
            "p=subprocess.Popen([sys.executable,'-c','import time;time.sleep(60)']);"
            "print(p.pid,flush=True);time.sleep(60)"
        )
        stage = vh.Stage("lint", [sys.executable, "-c", code], log)
        deadline = time.monotonic() + 10
        while not log.read_text().strip() and time.monotonic() < deadline:
            time.sleep(0.05)
        grandchild = int(log.read_text().split()[0])
        stage.kill()
        self.assertIsNotNone(stage.poll())
        for _ in range(100):
            try:
                os.kill(grandchild, 0)
            except ProcessLookupError:
                break
            try:  # reap if it is ours to reap; otherwise init does
                os.waitpid(grandchild, os.WNOHANG)
            except ChildProcessError:
                pass
            time.sleep(0.05)
        else:
            os.kill(grandchild, signal.SIGKILL)
            self.fail("grandchild survived the group kill")

    def exited_stage(self) -> vh.Stage:
        """A stage whose only member, the leader, is a zombie not yet reaped."""
        log = Path(tempfile.mkdtemp()) / "s.log"
        stage = vh.Stage("lint", [sys.executable, "-c", "pass"], log)
        flags = os.WEXITED | os.WNOHANG | os.WNOWAIT
        deadline = time.monotonic() + 10
        while os.waitid(os.P_PID, stage.proc.pid, flags) is None:
            self.assertLess(time.monotonic(), deadline, "leader never exited")
            time.sleep(0.02)
        return stage

    @unittest.skipUnless(hasattr(os, "waitid"), "needs waitid")
    def test_kill_on_a_zombie_leader(self):
        # The issue's case, unmocked: macOS answers EPERM for this group.
        stage = self.exited_stage()
        stage.kill()
        stage.force()
        self.assertEqual(stage.poll(), 0)

    @unittest.skipUnless(hasattr(os, "waitid"), "needs waitid")
    def test_grace_leaves_the_leader_a_zombie(self):
        # Reaping inside the grace would free the pgid before the SIGKILL.
        stage = self.exited_stage()
        stage._await_exit(5)
        self.assertIsNone(stage.proc.returncode)
        self.assertIsNotNone(
            os.waitid(os.P_PID, stage.proc.pid, os.WEXITED | os.WNOHANG | os.WNOWAIT)
        )
        stage.force()

    @unittest.skipUnless(hasattr(os, "waitid"), "needs waitid")
    def test_eperm_on_a_gone_group_is_tolerated(self):
        # macOS answers EPERM, not ESRCH, for a zombie-only or recycled group.
        stage = self.exited_stage()
        calls = []

        def eperm(pgid, sig):
            calls.append(sig)
            raise PermissionError(1, "Operation not permitted")

        real, os.killpg = os.killpg, eperm
        try:
            stage.kill()
            stage.force()
        finally:
            os.killpg = real
        self.assertEqual(calls, [signal.SIGTERM, signal.SIGKILL])

    def test_race_ci_first_with_eperm_prints_a_verdict(self):
        # CI settles lint while the real local lint runs; the kill hits EPERM.
        tmp = Path(tempfile.mkdtemp())
        reads = iter([ci(), ci(lint=GREEN_LINT), ci(test=GREEN_TEST)])
        real_killpg = os.killpg

        stages = []

        def start(name):
            stages.append(
                vh.Stage(
                    name,
                    [sys.executable, "-c", "import time;time.sleep(30)"],
                    tmp / f"{name}.log",
                )
            )
            return stages[-1]

        def killpg(pgid, sig):
            real_killpg(pgid, sig)
            if sig == signal.SIGKILL:
                raise PermissionError(1, "Operation not permitted")

        clock = Clock()
        os.killpg = killpg
        try:
            r = vh.race(
                SHA,
                "",
                start=start,
                ci=lambda: next(reads, None),
                head=lambda: SHA,
                dirty=lambda: False,
                clock=clock,
                sleep=clock.sleep,
                interval=1,
                timeout=60,
            )
        finally:
            os.killpg = real_killpg
        self.assertEqual(r.outcome, "GREEN")
        self.assertEqual(r.killed, ["lint", "test"])
        self.assertTrue(all(s.poll() is not None for s in stages))
        self.assertIn("verify-head: GREEN", vh.render(r, 1))


class MainSignalTest(unittest.TestCase):
    """The handler path: an interrupt mid-race cleans up every started group."""

    def setUp(self):
        names = ("race", "read_head", "local_only_reason", "Stage", "STAGES")
        self.saved = {n: getattr(vh, n) for n in names}
        self.handlers = {
            s: signal.getsignal(s)
            for s in (signal.SIGTERM, signal.SIGHUP, signal.SIGINT)
        }
        vh.read_head = lambda: SHA
        vh.local_only_reason = lambda sha: vh.NOT_PUSHED

    def stages(self, code: str) -> None:
        vh.STAGES = (("lint", [sys.executable, "-c", code]),)

    def tearDown(self):
        for name, value in self.saved.items():
            setattr(vh, name, value)
        for sig, handler in self.handlers.items():
            signal.signal(sig, handler)

    def test_interrupt_after_a_stage_exited_raises_only_the_exit(self):
        started = []

        def race(sha, local_only, *, start, **_):
            started.append(start("lint"))
            started[-1].proc.wait(timeout=10)
            os.kill(os.getpid(), signal.SIGTERM)
            time.sleep(5)
            raise AssertionError("SIGTERM was not delivered")

        def eperm(pgid, sig):
            raise PermissionError(1, "Operation not permitted")

        self.stages("pass")
        vh.race = race
        real_killpg, os.killpg = os.killpg, eperm
        try:
            with self.assertRaises(SystemExit) as caught:
                vh.main([])
        finally:
            os.killpg = real_killpg
        self.assertEqual(caught.exception.code, 128 + signal.SIGTERM)
        self.assertEqual(started[0].poll(), 0)

    def test_signal_during_spawn_is_held_until_recorded(self):
        recorded = []

        class SignalledStage(self.saved["Stage"]):
            def __init__(self, *a):
                super().__init__(*a)
                os.kill(os.getpid(), signal.SIGTERM)  # inside the window
                recorded.append(self)

        def race(sha, local_only, *, start, **_):
            start("lint")
            raise AssertionError("the held signal was not raised")

        self.stages("import time;time.sleep(30)")
        vh.Stage = SignalledStage
        vh.race = race
        with self.assertRaises(SystemExit) as caught:
            vh.main([])
        self.assertEqual(caught.exception.code, 128 + signal.SIGTERM)
        self.assertIsNotNone(recorded[0].poll())  # recorded, then killed


class GateOutTest(unittest.TestCase):
    """``--gate-out``: the freshness re-check folded into a green verify."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.out = Path(tmp.name) / "gate.json"

    def run_with(self, stdout: str, stderr: str = ""):
        argv: list = []

        def run(cmd, **_kw):
            argv.append(cmd)
            return subprocess.CompletedProcess(cmd, 0, stdout, stderr)

        return vh.gate_check("main", self.out, run=run), argv

    def test_a_ready_capture_digests_to_one_line_and_is_written(self):
        verdict = {
            "ready": True, "base_fresh": True, "fingerprint": "f" * 64,
            "head": "a" * 40,
            "targets": [{"target": "make tools-tests", "run": True},
                        {"target": "make test", "run": False}],
        }  # fmt: skip
        line, argv = self.run_with(vh.json.dumps(verdict))
        self.assertEqual(
            line,
            f"verify-head: gate ready=true fresh=true head={'a' * 12} "
            f"fingerprint={'f' * 12} "
            f"run=make tools-tests | {self.out}",
        )
        self.assertEqual(vh.json.loads(self.out.read_text()), verdict)
        # Never --verify, which would run this tool again.
        self.assertEqual(argv[0][2:], ["--base", "main", "--gate-only"])

    def test_a_stale_base_names_the_blocker_and_withholds_the_suites(self):
        verdict = {"ready": False, "base_fresh": False, "targets": None,
                   "blockers": ["origin/main has 2 commit(s)"]}  # fmt: skip
        line, _ = self.run_with(vh.json.dumps(verdict))
        self.assertIn("ready=false fresh=false", line)
        self.assertIn("run=withheld(rebase due)", line)
        self.assertIn("blocker=origin/main has 2 commit(s)", line)

    def test_no_json_is_unread_never_ready_and_leaves_no_file(self):
        self.out.write_text("{}")  # an earlier run's capture must not survive
        line, _ = self.run_with("", "error: fetch failed")
        self.assertEqual(line, "verify-head: gate unread - error: fetch failed")
        self.assertFalse(self.out.exists())

    def test_an_unwritable_path_is_never_ready(self):
        """A capture with nowhere to go reads unwritten, not ready=true."""
        self.out = self.out.parent / "missing-dir" / "gate.json"
        line, _ = self.run_with(vh.json.dumps({"ready": True}))
        self.assertTrue(line.startswith("verify-head: gate unwritten - "), line)
        self.assertNotIn("ready=", line)

    def test_main_runs_the_check_only_after_a_green(self):
        for code, calls in ((0, 1), (1, 0)):
            with (
                mock.patch.object(vh, "read_head", return_value="a" * 40),
                mock.patch.object(vh, "_verify", return_value=code),
                mock.patch.object(vh, "gate_check", return_value="gate") as gate,
                redirect_stdout(io.StringIO()),
            ):
                self.assertEqual(vh.main(["--gate-out", str(self.out)]), code)
            self.assertEqual(gate.call_count, calls)

    def test_gate_out_is_refused_with_full(self):
        with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            vh.main(["--full", "--gate-out", str(self.out)])


if __name__ == "__main__":
    unittest.main()
