"""Tests for `.claude/tools/daily_cycle.py` — the daily roles' cycle mechanics.

Run with: ``python3 -m unittest discover -s .claude/tools/tests``
"""

from __future__ import annotations

import io
import json
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

import daily_cycle as pc
import resolve_session as rs
import session_metrics as sm
from tests import dev_config_fixture, hook_modules, rates_fixture

DATE = "20260910"

#: A no moves the default line out by a fifth of it.
SNOOZE_TOKENS = pc.DEFAULT_PREFIX_TOKENS // 5

#: Placeholder model ids with lines set in the rates variable, so no test pins
#: a real model; round rates keep the expected sums exact.
ADVISOR = "test-advisor"
WORKER = "test-worker"
RATES = {
    ADVISOR: sm.Rates(10.0, 50.0, 0.25, 20.0),
    WORKER: sm.Rates(4.0, 20.0, 0.5, 8.0),
}
RATES_TEXT = "\n".join(
    f"{model} {r.input} {r.output} {r.cache_read} {r.cache_write_1h}"
    for model, r in RATES.items()
)


def assistant(inp: int, read: int, write: int, model: str | None = None) -> dict:
    message = {
        "usage": {
            "input_tokens": inp,
            "cache_read_input_tokens": read,
            "cache_creation_input_tokens": write,
            "output_tokens": 999,
        }
    }
    if model is not None:
        message["model"] = model
    return {"type": "assistant", "message": message}


def priced():
    return rates_fixture.rates(RATES_TEXT)


class Fixture:
    def __init__(self, tmp: str):
        self.root = Path(tmp)
        self.repo = self.root / "repo"
        self.home = self.root / "claude"
        self.repo.mkdir()
        self.env = mock.patch.dict(os.environ, {"CLAUDE_CONFIG_DIR": str(self.home)})

    def __enter__(self):
        self.env.start()
        # A suite run from inside a scheduler session inherits the launcher's
        # date; patch.dict restores it on exit.
        os.environ.pop("DROPSET_DAILY_DATE", None)
        os.environ.pop("DROPSET_PLAN_DATE", None)
        os.environ.pop(pc.KIND_ENV, None)
        return self

    def __exit__(self, *exc):
        self.env.stop()

    def transcript(self, records: list[dict], cycle: int = 0) -> Path:
        sid = rs.daily_session_id("schedule", DATE, cycle)
        path = self.home / "projects" / rs.slugify(self.repo) / f"{sid}.jsonl"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("".join(json.dumps(r) + "\n" for r in records))
        return path

    def set_cycle(self, n: int) -> None:
        counter = rs.cycle_counter_path(self.repo, DATE)
        counter.parent.mkdir(parents=True, exist_ok=True)
        counter.write_text(f"{n}\n")

    def register(self, pid: int, name: str, sid: str, started: int = 0) -> None:
        sessions = self.home / "sessions"
        sessions.mkdir(parents=True, exist_ok=True)
        (sessions / f"{pid}.json").write_text(
            json.dumps(
                {"pid": pid, "name": name, "sessionId": sid, "startedAt": started}
            )
        )

    def cycle_cli(self) -> tuple[int, list]:
        """Run `cycle` with every pid live and every signal recorded."""
        sent = []
        with mock.patch.object(pc.os, "kill", lambda pid, sig: sent.append((pid, sig))):
            with redirect_stdout(io.StringIO()):
                rc = pc.run(
                    [
                        "daily_cycle.py",
                        "--repo",
                        str(self.repo),
                        "--date",
                        DATE,
                        "cycle",
                    ]
                )
        return rc, [pid for pid, sig in sent if sig == pc.signal.SIGTERM]


class PricedCheckTests(unittest.TestCase):
    def test_both_dollar_figures_on_a_priced_session(self):
        with tempfile.TemporaryDirectory() as tmp, Fixture(tmp) as fx, priced():
            fx.transcript(
                [
                    assistant(0, 0, 1_000_000, WORKER),
                    assistant(0, 1_000_000, 100_000, WORKER),
                ]
            )
            got = pc.check(fx.repo, DATE)
        self.assertEqual(got["model"], WORKER)
        self.assertEqual(got["prefix_tokens"], 1_100_000)
        # 1.1M read at 0.5, plus the last 100k write at 8.0 for the next turn.
        self.assertAlmostEqual(got["replay_usd"], 0.55)
        self.assertAlmostEqual(got["next_turn_usd"], 0.55 + 0.8)
        # Writes 1.1M at 8.0, reads 1M at 0.5, output 1998 at 20.0.
        self.assertAlmostEqual(got["session_usd"], 8.8 + 0.5 + 0.03996)
        self.assertNotIn("fallback", got)

    def test_due_fires_at_the_role_threshold_with_the_dollar_figure_beside_it(self):
        with tempfile.TemporaryDirectory() as tmp, Fixture(tmp) as fx, priced():
            fx.transcript([assistant(0, pc.DEFAULT_PREFIX_TOKENS - 1, 0, ADVISOR)])
            self.assertFalse(pc.check(fx.repo, DATE)["due"])
            fx.transcript([assistant(0, pc.DEFAULT_PREFIX_TOKENS, 0, ADVISOR)])
            got = pc.check(fx.repo, DATE)
        self.assertTrue(got["due"])
        self.assertEqual(got["token_threshold"], 250_000)
        self.assertAlmostEqual(got["replay_usd"], 0.0625)
        self.assertNotIn("usd_threshold", got)

    def test_due_does_not_depend_on_the_read_rate(self):
        # The pricier worker rate does not trip it under the threshold.
        with tempfile.TemporaryDirectory() as tmp, Fixture(tmp) as fx, priced():
            fx.transcript([assistant(0, 150_000, 0, WORKER)])
            got = pc.check(fx.repo, DATE)
        self.assertFalse(got["due"])

    def test_the_write_term_does_not_count_toward_due(self):
        with tempfile.TemporaryDirectory() as tmp, Fixture(tmp) as fx, priced():
            fx.transcript([assistant(0, 200_000, 10_000, ADVISOR)])
            got = pc.check(fx.repo, DATE)
        self.assertFalse(got["due"])

    def test_each_role_reads_its_own_key_and_a_missing_key_yields_250k(self):
        values = {
            "cycle.prefix.scheduler": 100,
            "cycle.prefix.curator": 7,
            "cycle.turns.curator": 3,
        }
        with mock.patch.object(pc.dev_config, "get", side_effect=values.get):
            self.assertEqual(pc.prefix_threshold("schedule"), 100)
            self.assertEqual(pc.prefix_threshold("curate"), 7)
            self.assertEqual(pc.turn_threshold("curate"), 3)
            self.assertIsNone(pc.turn_threshold("schedule"))
            self.assertEqual(pc.snooze_step(100), 20)
        with mock.patch.object(pc.dev_config, "get", return_value=None):
            self.assertEqual(pc.prefix_threshold("curate"), 250_000)
        err = pc.dev_config.DevConfigError("no config")
        with mock.patch.object(pc.dev_config, "get", side_effect=err):
            self.assertEqual(pc.prefix_threshold("schedule"), 250_000)
        with mock.patch.object(pc.dev_config, "get", return_value=-5):
            self.assertEqual(pc.prefix_threshold("schedule"), 250_000)

    def test_a_failed_last_request_does_not_hide_the_prefix(self):
        # A failed request is recorded as an all-zero `<synthetic>` record.
        with tempfile.TemporaryDirectory() as tmp, Fixture(tmp) as fx, priced():
            fx.transcript(
                [
                    assistant(0, pc.DEFAULT_PREFIX_TOKENS, 0, ADVISOR),
                    {
                        "type": "assistant",
                        "message": {
                            "model": "<synthetic>",
                            "usage": {"input_tokens": 0, "output_tokens": 0},
                        },
                    },
                ]
            )
            got = pc.check(fx.repo, DATE)
        self.assertEqual(got["model"], ADVISOR)
        self.assertEqual(got["prefix_tokens"], pc.DEFAULT_PREFIX_TOKENS)
        self.assertTrue(got["due"])

    def test_an_unpriced_sub_agent_is_left_out_of_the_session_figure(self):
        # The rated models still price; the unrated sub-agent adds nothing.
        with tempfile.TemporaryDirectory() as tmp, Fixture(tmp) as fx, priced():
            path = fx.transcript([assistant(0, 10, 0, WORKER)])
            sid = path.stem
            sub = path.parent / sid / "subagents" / "agent-x.jsonl"
            sub.parent.mkdir(parents=True)
            sub.write_text(json.dumps(assistant(5, 0, 0, "no-such-model")) + "\n")
            got = pc.check(fx.repo, DATE)
            alone = sm.aggregate(path, sid)["session_cost"].total()
        self.assertAlmostEqual(got["session_usd"], round(alone, 6), places=6)
        self.assertIsNotNone(got["next_turn_usd"])

    def test_an_unpriced_session_withholds_the_session_figure(self):
        with tempfile.TemporaryDirectory() as tmp, Fixture(tmp) as fx, priced():
            path = fx.transcript([assistant(0, 10, 0, "no-such-model")])
            self.assertIsNone(pc.session_usd(path, path.stem))


class FallbackCheckTests(unittest.TestCase):
    """A model with no rates line: due on the token threshold, said so."""

    def test_the_fallback_reports_tokens_and_says_so(self):
        with tempfile.TemporaryDirectory() as tmp, Fixture(tmp) as fx:
            fx.transcript([assistant(0, 10, 0, "no-such-model")])
            got = pc.check(fx.repo, DATE)
        self.assertEqual(got["model"], "no-such-model")
        self.assertIsNone(got["replay_usd"])
        self.assertIsNone(got["next_turn_usd"])
        self.assertIsNone(got["session_usd"])
        self.assertIn("no-such-model", got["fallback"])
        self.assertFalse(got["due"])

    def test_prefix_is_the_last_assistant_input_side(self):
        with tempfile.TemporaryDirectory() as tmp, Fixture(tmp) as fx:
            fx.transcript([assistant(1, 10, 100), assistant(2, 200, 3000)])
            got = pc.check(fx.repo, DATE)
        self.assertEqual(got["prefix_tokens"], 3202)
        self.assertEqual(got["model"], sm.UNRECORDED_MODEL)
        self.assertFalse(got["due"])

    def test_no_assistant_record_reads_as_an_undue_fallback(self):
        with tempfile.TemporaryDirectory() as tmp, Fixture(tmp) as fx:
            fx.transcript([{"type": "user", "message": {"content": "hi"}}])
            got = pc.check(fx.repo, DATE)
        self.assertEqual(got["prefix_tokens"], 0)
        self.assertIn("fallback", got)
        self.assertFalse(got["due"])

    def test_due_on_tokens(self):
        with tempfile.TemporaryDirectory() as tmp, Fixture(tmp) as fx:
            fx.transcript([assistant(0, pc.DEFAULT_PREFIX_TOKENS, 0)])
            self.assertTrue(pc.check(fx.repo, DATE)["due"])


class CheckTests(unittest.TestCase):
    def test_a_usage_only_in_the_head_is_found_by_the_fallback(self):
        with tempfile.TemporaryDirectory() as tmp, Fixture(tmp) as fx:
            filler = {"type": "user", "message": {"content": "x" * 4096}}
            fx.transcript([assistant(0, 7, 0)] + [filler] * 400)
            with mock.patch.object(pc, "TAIL_BYTES", 10_000):
                self.assertEqual(pc.check(fx.repo, DATE)["prefix_tokens"], 7)

    def test_the_tail_wins_over_an_older_usage_in_the_head(self):
        with tempfile.TemporaryDirectory() as tmp, Fixture(tmp) as fx:
            filler = {"type": "user", "message": {"content": "x" * 4096}}
            fx.transcript([assistant(0, 7, 0)] + [filler] * 400 + [assistant(0, 9, 0)])
            with mock.patch.object(pc, "TAIL_BYTES", 10_000):
                self.assertEqual(pc.check(fx.repo, DATE)["prefix_tokens"], 9)

    def test_the_cli_prints_one_json_line(self):
        with tempfile.TemporaryDirectory() as tmp, Fixture(tmp) as fx:
            fx.transcript([assistant(0, 3, 0)])
            out = io.StringIO()
            with redirect_stdout(out):
                rc = pc.run(
                    ["daily_cycle.py", "--repo", str(fx.repo), "--date", DATE, "check"]
                )
        self.assertEqual(rc, 0)
        lines = out.getvalue().splitlines()
        self.assertEqual(len(lines), 1)
        self.assertEqual(json.loads(lines[0])["prefix_tokens"], 3)

    def test_the_launch_date_comes_from_the_launcher(self):
        # Past midnight the session must still name the id it was started
        # under, which only the launcher's DROPSET_DAILY_DATE knows (a client
        # launched before the rename carries DROPSET_PLAN_DATE, read the same).
        with tempfile.TemporaryDirectory() as tmp, Fixture(tmp) as fx:
            fx.transcript([assistant(0, 4, 0)])
            out = io.StringIO()
            with mock.patch.dict(os.environ, {"DROPSET_DAILY_DATE": DATE}):
                with redirect_stdout(out):
                    pc.run(["daily_cycle.py", "--repo", str(fx.repo), "check"])
        self.assertEqual(json.loads(out.getvalue())["prefix_tokens"], 4)

    def test_a_client_launched_before_the_rename_keeps_its_session(self):
        # A scheduler or curator started before DROPSET_DAILY_DATE existed
        # carries DROPSET_PLAN_DATE; its session id and cycle count are
        # unchanged after the merge.
        with tempfile.TemporaryDirectory() as tmp, Fixture(tmp) as fx:
            fx.transcript([assistant(0, 4, 0)])
            out = io.StringIO()
            with mock.patch.dict(os.environ, {"DROPSET_PLAN_DATE": DATE}):
                with redirect_stdout(out):
                    pc.run(["daily_cycle.py", "--repo", str(fx.repo), "check"])
        self.assertEqual(json.loads(out.getvalue())["prefix_tokens"], 4)

    def test_main_maps_a_tool_error_to_exit_2(self):
        with tempfile.TemporaryDirectory() as tmp, Fixture(tmp) as fx:
            argv = ["daily_cycle.py", "--repo", str(fx.repo), "--date", DATE, "check"]
            with mock.patch.object(pc.sys, "argv", argv):
                with redirect_stderr(io.StringIO()):
                    self.assertEqual(pc.main(), 2)

    def test_the_cycle_counter_selects_the_transcript(self):
        with tempfile.TemporaryDirectory() as tmp, Fixture(tmp) as fx:
            fx.transcript([assistant(0, 5, 0)], cycle=0)
            fx.transcript([assistant(0, 9, 0)], cycle=1)
            fx.set_cycle(1)
            self.assertEqual(pc.check(fx.repo, DATE)["prefix_tokens"], 9)

    def test_a_missing_transcript_is_an_error_not_zero(self):
        with tempfile.TemporaryDirectory() as tmp, Fixture(tmp) as fx:
            with self.assertRaises(pc.DailyCycleError):
                pc.check(fx.repo, DATE)


class SnoozeTests(unittest.TestCase):
    def test_snooze_moves_the_line_a_fifth_of_the_threshold_past_the_prefix(self):
        with tempfile.TemporaryDirectory() as tmp, Fixture(tmp) as fx, priced():
            fx.transcript([assistant(0, 260_000, 0, ADVISOR)])
            before = pc.check(fx.repo, DATE)
            pc.snooze(fx.repo, DATE)
            got = pc.check(fx.repo, DATE)
        self.assertTrue(before["due"])
        self.assertEqual(got["token_threshold"], 260_000 + SNOOZE_TOKENS)
        self.assertFalse(got["due"])

    def test_the_step_follows_the_role_threshold(self):
        values = {"cycle.prefix.scheduler": 100_000}
        with tempfile.TemporaryDirectory() as tmp, Fixture(tmp) as fx:
            fx.transcript([assistant(0, 100_000, 0)])
            with mock.patch.object(pc.dev_config, "get", side_effect=values.get):
                pc.snooze(fx.repo, DATE)
                got = pc.check(fx.repo, DATE)
        self.assertEqual(got["token_threshold"], 120_000)

    def test_snooze_moves_the_line_on_an_unpriced_model(self):
        with tempfile.TemporaryDirectory() as tmp, Fixture(tmp) as fx:
            fx.transcript([assistant(0, 260_000, 0)])
            pc.snooze(fx.repo, DATE)
            got = pc.check(fx.repo, DATE)
        self.assertEqual(got["token_threshold"], 260_000 + SNOOZE_TOKENS)
        self.assertFalse(got["due"])

    def test_a_retired_message_shape_snooze_reads_as_none(self):
        with tempfile.TemporaryDirectory() as tmp, Fixture(tmp) as fx:
            fx.transcript([assistant(0, 1, 0)])
            sid = rs.daily_session_id("schedule", DATE, 0)
            state = fx.repo / rs.STATE_DIR
            state.mkdir(parents=True)
            (state / pc.snooze_name("schedule")).write_text(
                json.dumps({"sid": sid, "tokens": 9, "messages": 55})
            )
            got = pc.check(fx.repo, DATE)
        self.assertEqual(got["token_threshold"], pc.DEFAULT_PREFIX_TOKENS)

    def test_a_non_object_snooze_file_reads_as_none(self):
        with tempfile.TemporaryDirectory() as tmp, Fixture(tmp) as fx:
            fx.transcript([assistant(0, 1, 0)])
            state = fx.repo / rs.STATE_DIR
            state.mkdir(parents=True)
            (state / pc.snooze_name("schedule")).write_text("[]\n")
            got = pc.check(fx.repo, DATE)
        self.assertEqual(got["token_threshold"], pc.DEFAULT_PREFIX_TOKENS)

    def test_a_snooze_does_not_outlive_its_session(self):
        with tempfile.TemporaryDirectory() as tmp, Fixture(tmp) as fx:
            fx.transcript([assistant(0, 1, 0)], cycle=0)
            pc.snooze(fx.repo, DATE)
            fx.transcript([assistant(0, 1, 0)], cycle=1)
            fx.set_cycle(1)
            self.assertEqual(
                pc.check(fx.repo, DATE)["token_threshold"], pc.DEFAULT_PREFIX_TOKENS
            )


def turn(n: int, prefix: int = 10) -> list[dict]:
    """``n`` billed turns, each split over two records under one message id."""
    records = []
    for i in range(n):
        record = assistant(0, prefix, 0)
        record["message"]["id"] = f"msg-{i}"
        records += [record, record]
    return records


def limits(**values):
    """Patch the dev config's turn and prefix keys for the scheduler."""
    keys = {f"cycle.{k}.scheduler": v for k, v in values.items()}
    return mock.patch.object(pc.dev_config, "get", side_effect=keys.get)


class TurnLimitTests(unittest.TestCase):
    def test_turns_count_each_billed_message_once(self):
        failed = assistant(0, 0, 0)
        failed["message"]["usage"]["output_tokens"] = 0
        with tempfile.TemporaryDirectory() as tmp, Fixture(tmp) as fx:
            path = fx.transcript([{"type": "user"}, *turn(3), failed])
            self.assertEqual(pc.turns_of(path), 3)

    def test_an_unset_turn_limit_is_no_limit_and_counts_nothing(self):
        with tempfile.TemporaryDirectory() as tmp, Fixture(tmp) as fx, limits():
            fx.transcript(turn(500))
            got = pc.check(fx.repo, DATE)
        self.assertFalse(got["due"])
        self.assertIsNone(got["turns"])
        self.assertIsNone(got["turn_threshold"])

    def test_the_turn_limit_fires_first_and_the_line_names_it(self):
        with tempfile.TemporaryDirectory() as tmp, Fixture(tmp) as fx, limits(turns=5):
            fx.transcript(turn(4))
            self.assertFalse(pc.check(fx.repo, DATE)["due"])
            fx.transcript(turn(5))
            self.assertEqual(pc.check(fx.repo, DATE)["reached"], ["turns"])
            line = pc.nudge(fx.repo, DATE)
        self.assertIn("turn limit: 5 turns against 5 turns", line)
        self.assertNotIn("prefix limit", line)

    def test_the_line_names_both_once_the_second_is_reached(self):
        with tempfile.TemporaryDirectory() as tmp, Fixture(tmp) as fx:
            with limits(turns=5, prefix=100):
                fx.transcript(turn(1, prefix=100))
                first = pc.nudge(fx.repo, DATE)
                fx.transcript(turn(5, prefix=100))
                second = pc.nudge(fx.repo, DATE)
                self.assertIsNone(pc.nudge(fx.repo, DATE))
        self.assertIn("prefix limit", first)
        self.assertNotIn("turn limit", first)
        self.assertIn("prefix limit", second)
        self.assertIn("turn limit", second)

    def test_a_no_moves_only_the_reached_line(self):
        with tempfile.TemporaryDirectory() as tmp, Fixture(tmp) as fx:
            with limits(turns=10, prefix=100):
                fx.transcript(turn(10))
                pc.snooze(fx.repo, DATE)
                got = pc.check(fx.repo, DATE)
                self.assertEqual((got["turn_threshold"], got["due"]), (12, False))
                self.assertEqual(got["token_threshold"], 100)
                # A later prefix no keeps the turn line this one moved.
                fx.transcript(turn(11, prefix=100))
                pc.snooze(fx.repo, DATE)
                got = pc.check(fx.repo, DATE)
        self.assertEqual((got["token_threshold"], got["turn_threshold"]), (120, 12))

    def test_a_typed_no_moves_both_lines_and_a_second_keeps_the_step(self):
        with tempfile.TemporaryDirectory() as tmp, Fixture(tmp) as fx:
            with limits(turns=10, prefix=100):
                fx.transcript(turn(1))
                pc.snooze(fx.repo, DATE)
                got = pc.check(fx.repo, DATE)
                self.assertEqual(
                    (got["token_threshold"], got["turn_threshold"]), (120, 12)
                )
                # The step stays a fifth of the configured limit, not the moved one.
                pc.snooze(fx.repo, DATE)
                got = pc.check(fx.repo, DATE)
        self.assertEqual((got["token_threshold"], got["turn_threshold"]), (140, 14))

    def test_the_turn_line_repeats_one_step_past(self):
        with tempfile.TemporaryDirectory() as tmp, Fixture(tmp) as fx, limits(turns=10):
            fx.transcript(turn(10))
            self.assertIsNotNone(pc.nudge(fx.repo, DATE))
            fx.transcript(turn(11))
            self.assertIsNone(pc.nudge(fx.repo, DATE))
            fx.transcript(turn(12))
            self.assertIsNotNone(pc.nudge(fx.repo, DATE))

    def test_an_invalid_or_unreadable_turn_key_is_no_limit(self):
        for value in (0, -1, True, "100"):
            with self.subTest(value=value), limits(turns=value):
                self.assertIsNone(pc.turn_threshold("schedule"))
        err = pc.dev_config.DevConfigError("no config")
        with mock.patch.object(pc.dev_config, "get", side_effect=err):
            self.assertIsNone(pc.turn_threshold("schedule"))


class RetiredKeyTests(unittest.TestCase):
    def test_a_config_holding_only_the_old_prefix_names_is_still_read(self):
        dev_config_fixture.use(
            self,
            {
                "cycle.curator_prefix_tokens": 7,
                "cycle.scheduler_prefix_tokens": 9,
            },
        )
        self.assertEqual(pc.prefix_threshold("curate"), 7)
        self.assertEqual(pc.prefix_threshold("schedule"), 9)


class DueLineTests(unittest.TestCase):
    def test_the_due_line_carries_the_dollar_figure_when_priced(self):
        with tempfile.TemporaryDirectory() as tmp, Fixture(tmp) as fx, priced():
            fx.transcript([assistant(0, 260_000, 0, ADVISOR)])
            line = pc.nudge(fx.repo, DATE, "schedule")
        self.assertIn("260000 tokens, $0.065 replay per turn", line)
        self.assertIn("against 250000 tokens", line)

    def test_a_bool_or_non_integer_key_falls_back_to_the_default(self):
        for value in (True, "100", 1.5):
            with self.subTest(value=value):
                with mock.patch.object(pc.dev_config, "get", return_value=value):
                    self.assertEqual(pc.prefix_threshold("curate"), 250_000)


class LiveAndCycleTests(unittest.TestCase):
    def test_a_dead_pid_is_not_live(self):
        with tempfile.TemporaryDirectory() as tmp, Fixture(tmp) as fx:
            fx.register(os.getpid(), "plan-10", "a")
            fx.register(2**22 + 12345, "plan-10", "b")
            with mock.patch.object(
                pc.os, "kill", side_effect=lambda pid, sig: _probe(pid)
            ):
                live = pc.live_sessions()
        self.assertEqual([s["sessionId"] for s in live], ["a"])

    def test_live_name_exit_codes(self):
        with tempfile.TemporaryDirectory() as tmp, Fixture(tmp) as fx:
            fx.register(os.getpid(), "plan-10", "a")
            self.assertEqual(pc.run(["daily_cycle.py", "live-name", "plan-10"]), 0)
            self.assertEqual(pc.run(["daily_cycle.py", "live-name", "plan-11"]), 1)

    def test_a_pid_owned_by_another_user_is_not_live(self):
        def kill(pid, sig):
            raise PermissionError(pid)

        with tempfile.TemporaryDirectory() as tmp, Fixture(tmp) as fx:
            fx.register(1, "plan-10", "a")
            with mock.patch.object(pc.os, "kill", kill):
                self.assertEqual(pc.live_sessions(), [])

    def test_cycle_writes_the_marker_and_signals_only_its_own_client(self):
        with tempfile.TemporaryDirectory() as tmp, Fixture(tmp) as fx:
            sid = rs.daily_session_id("schedule", DATE, 0)
            # The bystander's file sorts FIRST, so an unfiltered kill hits it.
            fx.register(1111, "eng-1", "other")
            fx.register(4242, "plan-10", sid)
            rc, killed = fx.cycle_cli()
            marker = (
                (fx.repo / rs.STATE_DIR / pc.marker_name("schedule"))
                .read_text()
                .strip()
            )
        self.assertEqual(rc, 0)
        self.assertEqual(marker, sid)
        self.assertEqual(killed, [4242])

    def test_a_stale_entry_for_the_same_session_is_not_signalled(self):
        # A crashed earlier client of this deterministic id left its file,
        # and its pid is now someone else's: the newest entry is ours.
        with tempfile.TemporaryDirectory() as tmp, Fixture(tmp) as fx:
            sid = rs.daily_session_id("schedule", DATE, 0)
            # The newer client sorts FIRST, so neither first- nor last-file
            # order can pass for the start-time rule.
            fx.register(1111, "plan-10", sid, started=200)
            fx.register(4242, "plan-10", sid, started=100)
            fx.register(5353, "plan-10", sid, started=150)
            _, killed = fx.cycle_cli()
        self.assertEqual(killed, [1111])

    def test_a_malformed_start_time_does_not_raise(self):
        with tempfile.TemporaryDirectory() as tmp, Fixture(tmp) as fx:
            sid = rs.daily_session_id("schedule", DATE, 0)
            fx.register(4242, "plan-10", sid, started="soon")
            _, killed = fx.cycle_cli()
        self.assertEqual(killed, [4242])

    def test_cycle_with_no_client_still_leaves_the_marker(self):
        with tempfile.TemporaryDirectory() as tmp, Fixture(tmp) as fx:
            with self.assertRaises(pc.DailyCycleError):
                pc.cycle(fx.repo, DATE)
            self.assertTrue(
                (fx.repo / rs.STATE_DIR / pc.marker_name("schedule")).is_file()
            )


class CuratorKindTests(unittest.TestCase):
    """`curate` cycles on its own counter, marker and snooze file, selected by
    `--kind` or the launcher's `DROPSET_DAILY_KIND`."""

    def test_the_env_kind_cycles_the_curator_alone(self):
        with tempfile.TemporaryDirectory() as tmp, Fixture(tmp) as fx:
            counter = rs.cycle_counter_path(fx.repo, DATE, "curate")
            counter.parent.mkdir(parents=True, exist_ok=True)
            counter.write_text("2\n")
            sid = rs.daily_session_id("curate", DATE, 2)
            fx.register(4242, "curate-10", sid)
            fx.register(1111, "schedule-10", rs.daily_session_id("schedule", DATE, 0))
            os.environ[pc.KIND_ENV] = "curate"
            rc, killed = fx.cycle_cli()
            state = fx.repo / rs.STATE_DIR
            marker = (state / "curate-cycle-pending").read_text().strip()
            self.assertFalse((state / pc.marker_name("schedule")).exists())
        self.assertEqual(rc, 0)
        self.assertEqual(marker, sid)
        self.assertEqual(killed, [4242])

    def test_the_curator_snoozes_apart_from_the_scheduler(self):
        with tempfile.TemporaryDirectory() as tmp, Fixture(tmp) as fx, priced():
            sid = rs.daily_session_id("curate", DATE, 0)
            path = fx.home / "projects" / rs.slugify(fx.repo) / f"{sid}.jsonl"
            path.parent.mkdir(parents=True)
            path.write_text(json.dumps(assistant(0, 10, 0, WORKER)) + "\n")
            saved = pc.snooze(fx.repo, DATE, "curate")
            state = fx.repo / rs.STATE_DIR
            self.assertTrue((state / pc.snooze_name("curate")).is_file())
            self.assertFalse((state / pc.snooze_name("schedule")).exists())
        self.assertEqual(saved["sid"], sid)

    def test_the_curators_check_reads_its_own_snooze_only(self):
        with tempfile.TemporaryDirectory() as tmp, Fixture(tmp) as fx, priced():
            sid = rs.daily_session_id("curate", DATE, 0)
            path = fx.home / "projects" / rs.slugify(fx.repo) / f"{sid}.jsonl"
            path.parent.mkdir(parents=True)
            path.write_text(json.dumps(assistant(0, 10, 0, WORKER)) + "\n")
            state = fx.repo / rs.STATE_DIR
            state.mkdir(parents=True, exist_ok=True)
            # A scheduler snooze naming the curator's sid must not leak across.
            (state / pc.snooze_name("schedule")).write_text(
                json.dumps({"sid": sid, "usd": 99.0, "tokens": 9_999_999}) + "\n"
            )
            self.assertEqual(
                pc.check(fx.repo, DATE, "curate")["token_threshold"],
                pc.DEFAULT_PREFIX_TOKENS,
            )
            saved = pc.snooze(fx.repo, DATE, "curate")
            got = pc.check(fx.repo, DATE, "curate")
        self.assertEqual(got["token_threshold"], saved["tokens"])
        self.assertGreater(got["token_threshold"], pc.DEFAULT_PREFIX_TOKENS)

    def test_the_kind_flag_wins_over_the_env(self):
        with tempfile.TemporaryDirectory() as tmp, Fixture(tmp) as fx:
            os.environ[pc.KIND_ENV] = "schedule"
            sid = rs.daily_session_id("curate", DATE, 0)
            fx.register(4242, "curate-10", sid)
            sent = []
            with mock.patch.object(pc.os, "kill", lambda pid, sig: sent.append(pid)):
                with redirect_stdout(io.StringIO()):
                    rc = pc.run(
                        [
                            "daily_cycle.py",
                            "--repo",
                            str(fx.repo),
                            "--date",
                            DATE,
                            "--kind",
                            "curate",
                            "cycle",
                        ]
                    )
            marker = fx.repo / rs.STATE_DIR / pc.marker_name("curate")
            self.assertEqual(marker.read_text().strip(), sid)
        self.assertEqual(rc, 0)
        self.assertIn(4242, sent)

    def test_an_unknown_env_kind_is_refused(self):
        with tempfile.TemporaryDirectory() as tmp, Fixture(tmp) as fx:
            os.environ[pc.KIND_ENV] = "architect"
            with self.assertRaises(pc.DailyCycleError):
                pc.run(["daily_cycle.py", "--repo", str(fx.repo), "check"])
            # live-name is name-keyed, so the stray kind cannot block the guard.
            self.assertEqual(pc.run(["daily_cycle.py", "live-name", "curate-10"]), 1)


def _probe(pid: int) -> None:
    if pid != os.getpid():
        raise ProcessLookupError(pid)


class NudgeTests(unittest.TestCase):
    def test_not_due_says_nothing(self):
        with tempfile.TemporaryDirectory() as tmp, Fixture(tmp) as fx, priced():
            fx.transcript([assistant(0, pc.DEFAULT_PREFIX_TOKENS - 1, 0, ADVISOR)])
            self.assertIsNone(pc.nudge(fx.repo, DATE))

    def test_once_per_crossing_then_again_one_step_past(self):
        with tempfile.TemporaryDirectory() as tmp, Fixture(tmp) as fx, priced():
            fx.transcript([assistant(0, pc.DEFAULT_PREFIX_TOKENS, 0, ADVISOR)])
            first = pc.nudge(fx.repo, DATE)
            again = pc.nudge(fx.repo, DATE)
            fx.transcript(
                [assistant(0, pc.DEFAULT_PREFIX_TOKENS + SNOOZE_TOKENS, 0, ADVISOR)]
            )
            later = pc.nudge(fx.repo, DATE)
        self.assertIn(pc.HOLD_LINE, first)
        self.assertIn("daily_cycle.py hold", first)
        self.assertIsNone(again)
        self.assertIsNotNone(later)

    def test_the_ask_gate_holds_every_ask_until_the_hold(self):
        with tempfile.TemporaryDirectory() as tmp, Fixture(tmp) as fx, priced():
            fx.transcript([assistant(0, pc.DEFAULT_PREFIX_TOKENS, 0, ADVISOR)])
            # The nudge spent the crossing; the gate still withholds the ask.
            self.assertIsNotNone(pc.nudge(fx.repo, DATE))
            self.assertIn("cycle due", pc.ask_gate(fx.repo, DATE))
            self.assertIsNotNone(pc.ask_gate(fx.repo, DATE))
            pc.hold(fx.repo, DATE, "schedule", [])  # no sender live
            self.assertIsNone(pc.ask_gate(fx.repo, DATE))

    def test_the_ask_gate_is_open_when_not_due(self):
        with tempfile.TemporaryDirectory() as tmp, Fixture(tmp) as fx, priced():
            fx.transcript([assistant(0, pc.DEFAULT_PREFIX_TOKENS - 1, 0, ADVISOR)])
            self.assertIsNone(pc.ask_gate(fx.repo, DATE))

    def test_another_sessions_hold_does_not_open_the_gate(self):
        with tempfile.TemporaryDirectory() as tmp, Fixture(tmp) as fx, priced():
            pc.hold(fx.repo, DATE, "schedule", ["curate-2"])
            fx.set_cycle(1)
            fx.transcript([assistant(0, pc.DEFAULT_PREFIX_TOKENS, 0, ADVISOR)], cycle=1)
            self.assertIsNotNone(pc.ask_gate(fx.repo, DATE))
            self.assertTrue(pc.pending_release(fx.repo, DATE, "schedule"))

    def test_a_compaction_re_arms_the_same_crossing(self):
        # Same sid and threshold; the prefix drops under it, then grows back.
        with tempfile.TemporaryDirectory() as tmp, Fixture(tmp) as fx, priced():
            fx.transcript([assistant(0, pc.DEFAULT_PREFIX_TOKENS, 0, ADVISOR)])
            self.assertIsNotNone(pc.nudge(fx.repo, DATE))
            fx.transcript([assistant(0, 60_000, 0, ADVISOR)])
            self.assertIsNone(pc.nudge(fx.repo, DATE))
            fx.transcript([assistant(0, pc.DEFAULT_PREFIX_TOKENS, 0, ADVISOR)])
            self.assertIsNotNone(pc.nudge(fx.repo, DATE))

    def test_a_snooze_quiets_it_until_the_new_threshold(self):
        with tempfile.TemporaryDirectory() as tmp, Fixture(tmp) as fx, priced():
            fx.transcript([assistant(0, pc.DEFAULT_PREFIX_TOKENS, 0, ADVISOR)])
            pc.nudge(fx.repo, DATE)
            pc.snooze(fx.repo, DATE)
            self.assertIsNone(pc.nudge(fx.repo, DATE))

    def test_the_hook_path_skips_the_session_price(self):
        with tempfile.TemporaryDirectory() as tmp, Fixture(tmp) as fx, priced():
            fx.transcript([assistant(0, pc.DEFAULT_PREFIX_TOKENS, 0, ADVISOR)])
            with mock.patch.object(pc, "session_usd") as priced_session:
                pc.nudge(fx.repo, DATE)
        priced_session.assert_not_called()

    def test_an_unpriced_model_nudges_on_tokens(self):
        with tempfile.TemporaryDirectory() as tmp, Fixture(tmp) as fx:
            fx.transcript([assistant(0, pc.DEFAULT_PREFIX_TOKENS, 0, "no-such-model")])
            self.assertIn("tokens", pc.nudge(fx.repo, DATE))


class HoldTests(unittest.TestCase):
    def test_hold_merges_and_release_clears(self):
        with tempfile.TemporaryDirectory() as tmp, Fixture(tmp) as fx:
            pc.hold(fx.repo, DATE, "curate", ["schedule-3", "audit-3"])
            got = pc.hold(fx.repo, DATE, "curate", ["task-2626", "schedule-3"])
            self.assertEqual(got, ["audit-3", "task-2626", "schedule-3"])
            self.assertEqual(pc.release(fx.repo, DATE, "schedule"), [])
            self.assertEqual(pc.release(fx.repo, DATE, "curate"), got)
            self.assertEqual(pc.release(fx.repo, DATE, "curate"), [])

    def test_a_name_repeated_in_one_call_is_held_once(self):
        with tempfile.TemporaryDirectory() as tmp, Fixture(tmp) as fx:
            got = pc.hold(fx.repo, DATE, "schedule", ["curate-2", "curate-2"])
        self.assertEqual(got, ["curate-2"])

    def test_a_corrupt_names_field_reads_as_empty(self):
        with tempfile.TemporaryDirectory() as tmp, Fixture(tmp) as fx:
            path = fx.repo / rs.STATE_DIR / pc.held_name("schedule")
            path.parent.mkdir(parents=True)
            path.write_text(json.dumps({"date": DATE, "names": "curate-2"}))
            self.assertEqual(pc.release(fx.repo, DATE, "schedule"), [])

    def test_the_cli_refuses_free_text_as_a_name(self):
        with tempfile.TemporaryDirectory() as tmp, Fixture(tmp) as fx:
            base = ["daily_cycle.py", "--repo", str(fx.repo), "--date", DATE]
            with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                pc.run([*base, "hold", "curate-2 and audit-2"])

    def test_another_days_list_reads_as_empty(self):
        with tempfile.TemporaryDirectory() as tmp, Fixture(tmp) as fx:
            pc.hold(fx.repo, "20260909", "schedule", ["curate-2"])
            self.assertEqual(pc.release(fx.repo, DATE, "schedule"), [])

    def test_cli_round_trip(self):
        with tempfile.TemporaryDirectory() as tmp, Fixture(tmp) as fx:
            base = ["daily_cycle.py", "--repo", str(fx.repo), "--date", DATE]
            out = io.StringIO()
            with redirect_stdout(out):
                pc.run([*base, "hold", "curate-2"])
                pc.run([*base, "release"])
                pc.run([*base, "release"])
        self.assertEqual(
            out.getvalue().splitlines(),
            ["holding: curate-2", "release: curate-2", "release: none held"],
        )


class HookTests(unittest.TestCase):
    def setUp(self):
        self.hook = hook_modules.load("cycle_due")

    def test_due_line_routes_as_additional_context(self):
        with tempfile.TemporaryDirectory() as tmp:
            got = self.hook.evaluate(
                {"hook_event_name": "PostToolUse"},
                {pc.KIND_ENV: "curate"},
                lambda repo, date, kind: f"due for {kind}",
                repo=Path(tmp),
            )
        output = json.loads(self.hook.render(got))["hookSpecificOutput"]
        self.assertEqual(
            output,
            {"hookEventName": "PostToolUse", "additionalContext": "due for curate"},
        )

    def _log(self, repo):
        path = repo / self.hook.LOG_PATH
        return path.read_text().splitlines() if path.exists() else []

    def test_the_call_log_is_off_by_default(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            payload = {"hook_event_name": "PostToolUse"}
            self.hook.record(
                payload, {pc.KIND_ENV: "curate"}, ("PostToolUse", "x"), repo
            )
            self.assertFalse((repo / ".claude").exists())

    def test_a_sub_agent_call_logs_skipped_and_fires_nothing(self):
        env = {pc.KIND_ENV: "curate", self.hook.LOG_ENV: "1"}
        payload = {"hook_event_name": "PostToolUse", "agent_id": "a1"}
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            got = self.hook.evaluate(payload, env, lambda r, d, k: "due", repo=repo)
            self.assertIsNone(got)
            self.hook.record(payload, env, got, repo)
            (row,) = self._log(repo)
        self.assertIn("event=PostToolUse agent_id=True nudge=skipped", row)

    def test_a_fired_line_is_logged_even_with_agent_id_and_odd_events(self):
        env = {pc.KIND_ENV: "curate", self.hook.LOG_ENV: "1"}
        payload = {"hook_event_name": "Post\nTool", "agent_id": "a1"}
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            self.hook.record(payload, env, ("PostToolUse", "x"), repo)
            (row,) = self._log(repo)
        self.assertIn("event=other agent_id=True nudge=fired", row)

    def test_the_call_log_skips_a_non_cycling_kind(self):
        env = {pc.KIND_ENV: "audit", self.hook.LOG_ENV: "1"}
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            self.hook.record({"hook_event_name": "PostToolUse"}, env, None, repo)
            self.assertFalse((repo / ".claude").exists())

    def test_a_parent_call_over_the_threshold_logs_fired(self):
        env = {pc.KIND_ENV: "curate", self.hook.LOG_ENV: "1"}
        payload = {"hook_event_name": "PostToolUse"}
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            got = self.hook.evaluate(payload, env, lambda r, d, k: "due", repo=repo)
            self.hook.record(payload, env, got, repo)
            (row,) = self._log(repo)
        self.assertIn("event=PostToolUse agent_id=False nudge=fired", row)

    def _start(self, repo, source, kind="schedule"):
        return self.hook.evaluate(
            {"hook_event_name": "SessionStart", "source": source},
            {pc.KIND_ENV: kind},
            repo=repo,
        )

    def test_an_auto_compaction_names_the_defect(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            self.hook.evaluate(
                {"hook_event_name": "PreCompact", "trigger": "auto"},
                {pc.KIND_ENV: "schedule"},
                repo=repo,
            )
            got = self._start(repo, "compact")
        self.assertIn("defect", got[1])

    def test_a_manual_compaction_is_the_operators_lever(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            self.hook.evaluate(
                {"hook_event_name": "PreCompact", "trigger": "manual"},
                {pc.KIND_ENV: "curate"},
                repo=repo,
            )
            self.assertIsNone(self._start(repo, "compact", "curate"))
            # The trigger is taken once: an unrecorded compaction is flagged.
            self.assertIn("defect", self._start(repo, "compact", "curate")[1])

    def test_the_replacements_start_names_the_release(self):
        with (
            tempfile.TemporaryDirectory() as tmp,
            Fixture(tmp) as fx,
            mock.patch.dict(os.environ, {"DROPSET_DAILY_DATE": DATE}),
        ):
            self.assertIsNone(self._start(fx.repo, "startup"))
            pc.hold(fx.repo, DATE, "schedule", ["curate-2"])
            # A resume of the holding session itself: finish, never release.
            self.assertIn("did not finish cycling", self._start(fx.repo, "resume")[1])
            fx.set_cycle(1)
            got = self._start(fx.repo, "startup")
        self.assertIn("daily_cycle.py release", got[1])
        self.assertIn(pc.READY_LINE, got[1])
        # The line tells a peer with nothing held to stop at one line, and
        # the replacement to say what it already has.
        self.assertIn('reply "nothing held"', got[1])
        self.assertIn("I have:", got[1])

    def test_a_due_ask_is_withheld(self):
        payload = {"hook_event_name": "PreToolUse", "tool_name": "AskUserQuestion"}
        with tempfile.TemporaryDirectory() as tmp:
            got = self.hook.evaluate(
                payload,
                {pc.KIND_ENV: "curate"},
                repo=Path(tmp),
                gate=lambda r, d, k: "cycle due",
            )
        output = json.loads(self.hook.render(got))["hookSpecificOutput"]
        self.assertEqual(output["permissionDecision"], "deny")
        self.assertEqual(output["permissionDecisionReason"], "cycle due")

    def test_a_sub_agent_call_never_spends_the_crossing(self):
        def spent(repo, date, kind):
            raise AssertionError("nudge ran for a sub-agent call")

        got = self.hook.evaluate(
            {"hook_event_name": "PostToolUse", "agent_id": "a1"},
            {pc.KIND_ENV: "schedule"},
            spent,
        )
        self.assertIsNone(got)

    def test_a_failing_check_fails_open(self):
        def broken(repo, date, kind):
            raise pc.DailyCycleError("no transcript")

        out = io.StringIO()
        payload = io.StringIO(json.dumps({"hook_event_name": "PostToolUse"}))
        with (
            mock.patch.dict(os.environ, {pc.KIND_ENV: "schedule"}),
            mock.patch.object(pc, "nudge", broken),
            mock.patch.object(sys, "stdin", payload),
            redirect_stdout(out),
        ):
            self.assertEqual(self.hook.main([]), 0)
        self.assertEqual(out.getvalue(), "")

    def test_self_test_passes(self):
        with redirect_stdout(io.StringIO()):
            self.assertEqual(self.hook.main(["--self-test"]), 0)


if __name__ == "__main__":
    unittest.main()
