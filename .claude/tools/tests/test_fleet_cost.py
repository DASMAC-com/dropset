"""Tests for ``fleet_cost.py``: the deduplicated transcript walk, substrate
classification, issue attribution, and the two bill comparisons.

The fixture is a throwaway Claude home and base repo: a Bedrock worktree
session whose one message is streamed as three lines repeating the same usage
(the 2.2-2.6x inflation the dedup exists to prevent), a resumed transcript that
carries that message forward again, a sub-agent, a Claude subscription base-repo session, and
an unmarked worktree session.
"""

from __future__ import annotations

import contextlib
import datetime
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import fleet_cost as fc
import session_metrics as sm
from tests import rates_fixture


def setUpModule():
    rates_fixture.install()


def tearDownModule():
    rates_fixture.uninstall()


DAY = "2026-10-13"
USAGE = {
    "input_tokens": 1_000_000,
    "output_tokens": 1_000_000,
    "cache_creation_input_tokens": 0,
    "cache_read_input_tokens": 0,
}
# One million input plus one million output at the Opus 5.5 rate.
ONE_MESSAGE = (
    rates_fixture.table()["claude-opus-5-5"].input
    + rates_fixture.table()["claude-opus-5-5"].output
)
# A Claude-shaped id with no fixture line, so it bills under a named service but
# refuses to price.
UNPRICED_MODEL = "claude-opus-9-1"


def record(
    msg_id: str, cwd: str, day: str = DAY, model: str = "claude-opus-5-5"
) -> str:
    return json.dumps(
        {
            "cwd": cwd,
            "timestamp": f"{day}T12:00:00.000Z",
            "message": {"id": msg_id, "model": model, "usage": USAGE},
        }
    )


class AwsProfileTest(unittest.TestCase):
    """The AWS reads take ``aws.profile`` from the dev config."""

    def calls(self, body: str) -> list[list[str]]:
        seen: list[list[str]] = []

        def run(cmd, **_):
            seen.append(cmd)
            return mock.Mock(returncode=0, stdout="{}", stderr="")

        with (
            rates_fixture.rates(body=body),
            mock.patch.object(fc.subprocess, "run", run),
        ):
            fc.aws(["ce", "get-cost-and-usage"])
        return seen

    def test_the_configured_profile_is_passed(self):
        (cmd,) = self.calls('[aws]\nprofile = "from-config"\n')
        self.assertEqual(cmd[-2:], ["--profile", "from-config"])

    def test_no_profile_lets_the_cli_resolve_its_own(self):
        (cmd,) = self.calls('[linear]\nteam_id = "t"\n')
        self.assertNotIn("--profile", cmd)

    def test_an_unreadable_dev_config_refuses_before_any_call(self):
        with self.assertRaisesRegex(fc.AwsError, "malformed"):
            self.calls("[aws\n")


class WalkTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.home = root / "home"
        self.projects = self.home / "projects"
        base = root / "repo"
        markers = base / sm.SUBSTRATE_DIR
        markers.mkdir(parents=True)
        (markers / "1651").write_text("bedrock\n")
        (markers / "eng-1073").write_text("bedrock\n")
        (markers / "1700").write_text("anthropic\n")
        (markers / "1701").write_text("garbage\n")
        worker = f"{base}/.claude/worktrees/1651"
        legacy = f"{base}/.claude/worktrees/eng-1073"
        unmarked = f"{base}/.claude/worktrees/1999"

        bedrock = self.projects / "bedrock"
        (bedrock / "s1" / "subagents").mkdir(parents=True)
        # One message streamed as three content-block lines, then one on a
        # model with no rate (a fictional one, so a new rate row cannot price
        # it).
        self.write(
            bedrock / "s1.jsonl",
            [record("msg_a", worker)] * 3
            + [record("msg_unpriced", worker, model=UNPRICED_MODEL)],
        )
        self.write(
            bedrock / "s1" / "subagents" / "agent.jsonl", [record("msg_sub", worker)]
        )
        # A resumed session repeating msg_a, plus one new message and one
        # outside the window.
        self.write(
            bedrock / "s2.jsonl",
            [
                record("msg_a", legacy),
                record("msg_b", legacy),
                record("msg_old", legacy, day="2026-10-12"),
                "not json",
            ],
        )
        self.write(
            self.projects / "subscription" / "s3.jsonl", [record("msg_c", str(base))]
        )
        self.write(self.projects / "loose" / "s4.jsonl", [record("msg_d", unmarked)])
        subscription_worktree = f"{base}/.claude/worktrees/1700"
        garbled = f"{base}/.claude/worktrees/1701"
        self.write(
            self.projects / "subscription" / "s5.jsonl",
            [record("msg_e", subscription_worktree)],
        )
        self.write(self.projects / "loose" / "s6.jsonl", [record("msg_f", garbled)])
        self.meter = fc.walk(self.projects, [DAY])

    def tearDown(self) -> None:
        self.tmp.cleanup()

    @staticmethod
    def write(path: Path, lines: list[str]) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("\n".join(lines) + "\n")

    def test_streamed_and_resumed_lines_count_once(self) -> None:
        summary = fc.day_summary(self.meter, DAY)
        # msg_a once, msg_sub, msg_b: three messages, not five.
        self.assertAlmostEqual(
            summary["substrates"]["bedrock"]["dollars"], 3 * ONE_MESSAGE
        )
        self.assertEqual(summary["substrates"]["bedrock"]["sessions"], 2)
        self.assertEqual(self.meter.parse_errors, 1)

    def test_substrates_are_split_and_unmarked_is_not_priced_in(self) -> None:
        summary = fc.day_summary(self.meter, DAY)
        # The base-repo session and the `anthropic`-marked worktree.
        self.assertEqual(summary["substrates"]["subscription"]["sessions"], 2)
        # The unmarked worktree and the one whose marker is unrecognized.
        self.assertEqual(summary["substrates"]["unattributed"]["sessions"], 2)
        services = summary["bedrock_by_service"]
        self.assertEqual(list(services), ["Claude Opus 5.5 (Amazon Bedrock Edition)"])
        self.assertAlmostEqual(sum(services.values()), 3 * ONE_MESSAGE)

    def test_an_unpriced_model_is_named_and_kept_out_of_the_services(self) -> None:
        summary = fc.day_summary(self.meter, DAY)
        self.assertEqual(summary["unpriced"], [UNPRICED_MODEL])
        self.assertIn(UNPRICED_MODEL, summary["bedrock_tokens"])
        rec = fc.reconcile_day(
            summary,
            {
                "Claude Opus 5.5 (Amazon Bedrock Edition)": 3 * ONE_MESSAGE / 0.918,
                "Claude Opus 9.1 (Amazon Bedrock Edition)": 4.0,
            },
            0.15,
        )
        self.assertAlmostEqual(rec["billed_unpriced"], 4.0)
        self.assertEqual(rec["billed_background"], 0.0)
        self.assertFalse(rec["flagged"])

    def test_a_transcript_unreadable_mid_walk_is_counted_not_fatal(self) -> None:
        # As if a purge removed every file between the glob and the open.
        with mock.patch.object(fc.sm, "_read_lines", side_effect=OSError("gone")):
            meter = fc.walk(self.projects, [DAY])
        self.assertEqual(meter.unreadable, 6)
        self.assertEqual(meter.by_day, {})

    def test_main_meters_a_past_day_and_refuses_today(self) -> None:
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.object(fc.sm, "claude_home", return_value=self.home):
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                self.assertEqual(fc.main(["meter", "--day", DAY]), 0)
                self.assertEqual(fc.main(["meter", "--day", "2999-01-01"]), 2)
        self.assertIn(f"{DAY} (UTC)", out.getvalue())
        self.assertIn("costliest issues: ENG-1651", out.getvalue())
        self.assertIn("not a complete UTC day", err.getvalue())

    def test_the_meter_json_keys_the_subscription_issues(self) -> None:
        out = io.StringIO()
        with mock.patch.object(fc.sm, "claude_home", return_value=self.home):
            with contextlib.redirect_stdout(out):
                self.assertEqual(fc.main(["meter", "--day", DAY, "--json"]), 0)
        report = json.loads(out.getvalue())
        self.assertIn(["ENG-1700", ONE_MESSAGE], report["subscription_issue_costs"])
        self.assertIn("subscription_issues", report)
        self.assertNotIn("seat_issue_costs", report)

    def test_a_retired_seat_marker_classifies_as_the_subscription(self) -> None:
        base = Path(self.tmp.name) / "repo"
        (base / sm.SUBSTRATE_DIR / "1702").write_text("seat\n")
        cwd = f"{base}/.claude/worktrees/1702"
        self.assertEqual(fc.classify(cwd), fc.SUBSCRIPTION)

    def test_subscription_spend_is_priced_and_labelled_not_billed(self) -> None:
        summary = fc.day_summary(self.meter, DAY)
        subscription = next(
            ln for ln in fc.render_meter(summary, DAY) if "subscription" in ln
        )
        self.assertIn("at Bedrock rates, not billed", subscription)
        self.assertIn("$", subscription)
        costs = dict(fc.issue_costs(self.meter, [DAY], fc.SUBSCRIPTION))
        self.assertAlmostEqual(costs["ENG-1700"], ONE_MESSAGE)
        # ...and never into the Bedrock total the bill is compared against.
        self.assertNotIn("ENG-1700", dict(fc.issue_costs(self.meter, [DAY])))

    def test_issue_attribution_reads_both_tag_spellings(self) -> None:
        costs = dict(fc.issue_costs(self.meter, [DAY]))
        self.assertAlmostEqual(costs["ENG-1651"], 2 * ONE_MESSAGE)
        self.assertAlmostEqual(costs["ENG-1073"], ONE_MESSAGE)

    def test_every_substrate_carries_its_issue(self) -> None:
        # The subscription worktree (1700) and the unmarked one (1999) are keyed to
        # their issues the same way the Bedrock ones are, and listed, not priced.
        self.assertEqual(
            fc.issue_session_counts(self.meter, [DAY], fc.SUBSCRIPTION),
            [("(no issue)", 1), ("ENG-1700", 1)],
        )
        self.assertEqual(
            fc.issue_session_counts(self.meter, [DAY], fc.UNATTRIBUTED),
            [("ENG-1701", 1), ("ENG-1999", 1)],
        )

    def test_a_base_checkout_chore_is_keyed_by_its_bootstrap_prompt(self) -> None:
        base = str(Path(self.tmp.name) / "repo")
        prompt = json.dumps(
            {
                "type": "user",
                "cwd": base,
                "timestamp": f"{DAY}T11:59:00.000Z",
                "message": {
                    "role": "user",
                    "content": "<command-message>chore</command-message>\n"
                    "<command-name>/chore</command-name>\n"
                    "<command-args>2031</command-args>",
                },
            }
        )
        # A caveat record ahead of the command must not hide it.
        caveat = json.dumps(
            {
                "type": "user",
                "isMeta": True,
                "cwd": base,
                "message": {"role": "user", "content": "<local-command-caveat>"},
            }
        )
        self.write(
            self.projects / "subscription" / "s7.jsonl",
            [caveat, prompt, record("msg_g", base)],
        )
        meter = fc.walk(self.projects, [DAY])
        self.assertIn(
            ("ENG-2031", 1), fc.issue_session_counts(meter, [DAY], fc.SUBSCRIPTION)
        )

    def _chore(self, name: str, issue: int, msg: str) -> None:
        base = str(Path(self.tmp.name) / "repo")
        prompt = json.dumps(
            {
                "type": "user",
                "cwd": base,
                "timestamp": f"{DAY}T11:59:00.000Z",
                "message": {"role": "user", "content": f"/chore {issue}"},
            }
        )
        self.write(
            self.projects / "subscription" / f"{name}.jsonl",
            [prompt, record(msg, base)],
        )

    def test_a_bedrock_chore_lands_on_the_bedrock_side(self) -> None:
        """Its session record decides; with none, its helper-tier tag marker
        does — never the base checkout's subscription default."""
        markers = Path(self.tmp.name) / "repo" / sm.SUBSTRATE_DIR
        (markers / "sessions").mkdir()
        (markers / "sessions" / "c1").write_text("bedrock\n")
        self._chore("c1", 2040, "msg_c1")
        (markers / "2041").write_text("bedrock\n")
        (markers / "2041.tier").write_text("helper\n")
        self._chore("c2", 2041, "msg_c2")
        # A task's marker (no tier) on a base-checkout prompt is not a chore's.
        (markers / "2042").write_text("bedrock\n")
        self._chore("c3", 2042, "msg_c3")
        meter = fc.walk(self.projects, [DAY])
        bedrock = dict(fc.issue_costs(meter, [DAY]))
        self.assertAlmostEqual(bedrock["ENG-2040"], ONE_MESSAGE)
        self.assertAlmostEqual(bedrock["ENG-2041"], ONE_MESSAGE)
        self.assertNotIn("ENG-2042", bedrock)
        subscription = dict(fc.issue_session_counts(meter, [DAY], fc.SUBSCRIPTION))
        self.assertNotIn("ENG-2040", subscription)
        self.assertNotIn("ENG-2041", subscription)
        self.assertEqual(subscription["ENG-2042"], 1)

    def test_a_session_record_closes_both_blind_spots(self) -> None:
        # A Bedrock `schedule` (base repo, no tag) and a worktree session whose
        # tag marker a later anthropic launch rewrote: each session's own
        # record classifies it.
        base = Path(self.tmp.name) / "repo"
        sessions = base / sm.SUBSTRATE_DIR / "sessions"
        sessions.mkdir()
        (sessions / "s8").write_text("bedrock\n")
        (sessions / "s9").write_text("bedrock\n")
        self.write(
            self.projects / "schedule" / "s8.jsonl", [record("msg_h", str(base))]
        )
        relaunched = f"{base}/.claude/worktrees/1700"
        self.write(self.projects / "loose" / "s9.jsonl", [record("msg_i", relaunched)])
        summary = fc.day_summary(fc.walk(self.projects, [DAY]), DAY)
        self.assertEqual(summary["substrates"]["bedrock"]["sessions"], 4)
        # s3 and s5, unchanged: no record, so the old reading stands.
        self.assertEqual(summary["substrates"]["subscription"]["sessions"], 2)

    def test_a_bedrock_plan_session_is_priced_under_its_verb(self) -> None:
        base = Path(self.tmp.name) / "repo"
        sessions = base / sm.SUBSTRATE_DIR / "sessions"
        sessions.mkdir()
        (sessions / "s10").write_text("bedrock\n")
        prompt = json.dumps(
            {
                "type": "user",
                "cwd": str(base),
                "message": {
                    "role": "user",
                    "content": "<command-message>schedule</command-message>\n"
                    "<command-name>/schedule</command-name>",
                },
            }
        )
        self.write(
            self.projects / "schedule" / "s10.jsonl",
            [prompt, record("msg_j", str(base))],
        )
        meter = fc.walk(self.projects, [DAY])
        self.assertAlmostEqual(
            dict(fc.issue_costs(meter, [DAY]))["schedule"], ONE_MESSAGE
        )
        # And the rendered per-issue line carries it.
        out = io.StringIO()
        with mock.patch.object(fc.sm, "claude_home", return_value=self.home):
            with contextlib.redirect_stdout(out):
                self.assertEqual(fc.main(["meter", "--day", DAY]), 0)
        self.assertRegex(out.getvalue(), r"costliest issues: .*\bschedule \$")
        # The subscription base-repo session with no command stays `(no issue)`.
        self.assertIn(
            ("(no issue)", 1), fc.issue_session_counts(meter, [DAY], fc.SUBSCRIPTION)
        )

    def test_verb_of_prompt(self) -> None:
        self.assertEqual(fc.verb_of_prompt("/schedule"), "schedule")
        self.assertEqual(fc.verb_of_prompt("/schedule anthropic"), "schedule")
        # The scheduler's verb before its rename groups under the new name.
        self.assertEqual(fc.verb_of_prompt("/plan"), "schedule")
        self.assertEqual(fc.verb_of_prompt("/curate"), "curate")
        self.assertEqual(
            fc.verb_of_prompt("<command-name>/curate</command-name>"), "curate"
        )
        self.assertIsNone(fc.verb_of_prompt("/curated list"))
        self.assertEqual(fc.verb_of_prompt("/audit"), "audit")
        # The auditor's old verb groups under the one it became.
        self.assertEqual(fc.verb_of_prompt("/launch"), "audit")
        # REMOVE-ALIAS(ENG-2989): the verb before the analyst became the auditor.
        self.assertEqual(fc.verb_of_prompt("/analyze"), "audit")
        self.assertIsNone(fc.verb_of_prompt("/launcher"))
        self.assertEqual(
            fc.verb_of_prompt("<command-name>/housekeeping</command-name>"),
            "housekeeping",
        )
        self.assertIsNone(fc.verb_of_prompt("/planning notes"))
        self.assertIsNone(fc.verb_of_prompt("run /schedule later"))
        # An issue-keyed launch is the issue regex's, not this one's.
        self.assertIsNone(fc.verb_of_prompt("/chore 2031"))

    def test_plan_reads_as_the_scheduler_only_before_the_cutoff_day(self) -> None:
        before, after = "2026-12-25T23:59:59.000Z", "2026-12-26T00:00:00.000Z"
        self.assertEqual(fc.verb_of_prompt("/plan", before), "schedule")
        self.assertEqual(fc.session_verb_of_prompt("/plan", before), "schedule")
        self.assertEqual(fc.verb_of_prompt("/plan", after), "plan")
        self.assertEqual(fc.session_verb_of_prompt("/plan", after), "plan")
        # An undated transcript reads as old; a bare date is read by its day.
        self.assertTrue(fc.plan_is_scheduler(None))
        self.assertTrue(fc.plan_is_scheduler("2026-12-25"))
        self.assertFalse(fc.plan_is_scheduler("2026-12-26"))
        # The other renames carry no cut-off.
        self.assertEqual(fc.verb_of_prompt("/launch", after), "audit")

    def test_issue_of_reads_every_pre_rename_spelling(self) -> None:
        for tag in ("1651", "eng-1651", "ceo-1651", "exp-1651"):
            cwd = f"/repo/.claude/worktrees/{tag}"
            self.assertEqual(fc.issue_of(cwd), "ENG-1651", tag)
        self.assertEqual(fc.issue_of_prompt("/plan-session ENG-1572"), "ENG-1572")
        self.assertIsNone(fc.issue_of_prompt("look at the plan"))

    def test_stale_transcript_is_skipped_unread(self) -> None:
        stale = self.projects / "bedrock" / "s2.jsonl"
        os.utime(stale, (0, 0))
        summary = fc.day_summary(fc.walk(self.projects, [DAY]), DAY)
        self.assertAlmostEqual(
            summary["substrates"]["bedrock"]["dollars"], 2 * ONE_MESSAGE
        )


class FrictionRollupTest(unittest.TestCase):
    """A session that rebased and ran past midnight puts a friction line on
    its day; a clean day prints none."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.home = root / "home"
        base = root / "repo"
        (base / sm.SUBSTRATE_DIR).mkdir(parents=True)
        (base / sm.SUBSTRATE_DIR / "1651").write_text("bedrock\n")
        cwd = f"{base}/.claude/worktrees/1651"

        def line(stamp: str, **fields) -> str:
            return json.dumps({"cwd": cwd, "timestamp": stamp, **fields})

        def turn(msg_id: str, stamp: str, content: list | None = None) -> str:
            message = {"id": msg_id, "model": "claude-opus-5-5", "usage": USAGE}
            return line(stamp, message={**message, "content": content or []})

        rebase = {
            "type": "tool_use",
            "id": "t1",
            "name": "Bash",
            "input": {"command": "git rebase origin/main"},
        }
        result = {"type": "tool_result", "tool_use_id": "t1", "content": "rebased"}
        WalkTest.write(
            self.home / "projects" / "bedrock" / "s1.jsonl",
            [
                turn("m1", "2026-10-12T23:00:00.000Z", [rebase]),
                line("2026-10-12T23:00:05.000Z", message={"content": [result]}),
                turn("m2", "2026-10-12T23:01:00.000Z"),
                turn("m3", "2026-10-13T01:00:00.000Z"),
            ],
        )
        WalkTest.write(
            self.home / "projects" / "bedrock" / "s2.jsonl",
            [turn("m4", "2026-10-14T12:00:00.000Z")],
        )

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_summary_counts_the_sessions_and_prices_after_the_rebase(self) -> None:
        meter = fc.walk(self.home / "projects", ["2026-10-12", "2026-10-14"])
        friction = fc.day_summary(meter, "2026-10-12")["friction"]
        self.assertEqual(friction["spanned_sessions"], 1)
        self.assertEqual(friction["rebased_sessions"], 1)
        # m2 alone: m1 carried the rebase, m3 landed on another day.
        self.assertAlmostEqual(friction["dollars_after"]["bedrock"], ONE_MESSAGE)
        self.assertNotIn("friction", fc.day_summary(meter, "2026-10-14"))

    def test_reconcile_prints_the_rollup_only_on_the_friction_day(self) -> None:
        out = io.StringIO()
        billed = {"2026-10-12": {}, "2026-10-14": {}}
        with (
            mock.patch.object(fc.sm, "claude_home", return_value=self.home),
            mock.patch.object(fc, "fetch_billed", return_value=billed),
            mock.patch.object(fc, "fetch_usage", return_value={}),
            contextlib.redirect_stdout(out),
        ):
            fc.main(["reconcile", "--day", "2026-10-12", "--day", "2026-10-14"])
        text = out.getvalue()
        self.assertEqual(text.count("  split "), 2)
        friction = [ln for ln in text.splitlines() if "friction" in ln]
        self.assertEqual(len(friction), 1)
        self.assertIn(
            "1 session(s) spanned a day, 1 rebased or re-enqueued, 0 stalled",
            friction[0],
        )
        self.assertLess(text.index("friction"), text.index("2026-10-14 (UTC)"))

    def test_a_resumed_child_repeating_the_rebase_is_not_counted_twice(self) -> None:
        parent = self.home / "projects" / "bedrock" / "s1.jsonl"
        child = self.home / "projects" / "bedrock" / "s3.jsonl"
        child.write_text(parent.read_text())
        meter = fc.walk(self.home / "projects", ["2026-10-12"])
        friction = fc.day_summary(meter, "2026-10-12")["friction"]
        self.assertEqual(friction["rebased_sessions"], 1)
        self.assertAlmostEqual(friction["dollars_after"]["bedrock"], ONE_MESSAGE)

    def test_a_child_sorting_before_its_parent_inherits_nothing(self) -> None:
        bedrock = self.home / "projects" / "bedrock"
        parent = bedrock / "s1.jsonl"
        cwd = f"{Path(self.tmp.name)}/repo/.claude/worktrees/1651"
        own = json.dumps(
            {
                "cwd": cwd,
                "timestamp": "2026-10-14T09:00:00.000Z",
                "message": {"id": "m9", "model": "claude-opus-5-5", "usage": USAGE},
            }
        )
        # Named to sort first, but written after the parent it resumed.
        child = bedrock / "s0.jsonl"
        child.write_text(parent.read_text() + own + "\n")
        now = datetime.datetime.now().timestamp()
        os.utime(parent, (now - 100, now - 100))
        os.utime(child, (now, now))
        summary = fc.day_summary(
            fc.walk(self.home / "projects", ["2026-10-14"]), "2026-10-14"
        )
        self.assertNotIn("friction", summary)

    def test_a_stall_alone_puts_the_line_on_its_day(self) -> None:
        cwd = f"{Path(self.tmp.name)}/repo/.claude/worktrees/1651"
        stalled = [
            json.dumps(
                {
                    "cwd": cwd,
                    "timestamp": f"2026-10-14T{hour}:00:00.000Z",
                    "message": {
                        "id": msg_id,
                        "model": "claude-opus-5-5",
                        "usage": USAGE,
                    },
                }
            )
            for msg_id, hour in (("m5", "13"), ("m6", "18"))
        ]
        WalkTest.write(self.home / "projects" / "bedrock" / "s4.jsonl", stalled)
        meter = fc.walk(self.home / "projects", ["2026-10-14"])
        friction = fc.day_summary(meter, "2026-10-14")["friction"]
        self.assertEqual(friction["stalled_sessions"], 1)
        self.assertEqual(friction["spanned_sessions"], 0)
        self.assertAlmostEqual(friction["dollars_after"]["bedrock"], ONE_MESSAGE)


class UnitTest(unittest.TestCase):
    def test_service_for_model(self) -> None:
        cases = {
            "claude-opus-5-5": "Claude Opus 5.5 (Amazon Bedrock Edition)",
            "claude-opus-5": "Claude Opus 5 (Amazon Bedrock Edition)",
            "claude-fable-5-1": "Claude Fable 5.1 (Amazon Bedrock Edition)",
            "claude-fable-5-2": "Claude Fable 5.2 (Amazon Bedrock Edition)",
            "claude-sonnet-5-5": "Claude Sonnet 5.5 (Amazon Bedrock Edition)",
            "claude-haiku-4-5-20251001": "Claude Haiku 4.5 (Amazon Bedrock Edition)",
            "us.anthropic.claude-haiku-4-5-20251001-v1:0": (
                "Claude Haiku 4.5 (Amazon Bedrock Edition)"
            ),
            "global.anthropic.claude-opus-5-5-v1:0": (
                "Claude Opus 5.5 (Amazon Bedrock Edition)"
            ),
        }
        for model, service in cases.items():
            self.assertEqual(fc.service_for_model(model), service, model)
        self.assertIsNone(fc.service_for_model("<synthetic>"))
        # A billed Fable 5.2 line reconciles against its own row, never 5.1's.
        self.assertEqual(
            fc.model_for_service("Claude Fable 5.2 (Amazon Bedrock Edition)"),
            "claude-fable-5-2",
        )
        # A billed Haiku 4.5 line has a row to reconcile against.
        self.assertEqual(
            fc.model_for_service("Claude Haiku 4.5 (Amazon Bedrock Edition)"),
            "claude-haiku-4-5-20251001",
        )

    def test_parse_billed_keeps_only_edition_services(self) -> None:
        response = {
            "ResultsByTime": [
                {
                    "TimePeriod": {"Start": DAY},
                    "Groups": [
                        {
                            "Keys": ["Claude Opus 5.5 (Amazon Bedrock Edition)"],
                            "Metrics": {"UnblendedCost": {"Amount": "190.83"}},
                        },
                        {
                            "Keys": ["Amazon Bedrock"],
                            "Metrics": {"UnblendedCost": {"Amount": "0"}},
                        },
                    ],
                }
            ]
        }
        self.assertEqual(
            fc.parse_billed(response),
            {DAY: {"Claude Opus 5.5 (Amazon Bedrock Edition)": 190.83}},
        )

    # The 2026-10-13 Opus 5.5 bill by usage type, quantity in millions of
    # tokens as Cost Explorer reports it, each cost rounded to the cent (so the
    # lines sum to $190.84 against the day's billed $190.83).
    OPUS_SERVICE = "Claude Opus 5.5 (Amazon Bedrock Edition)"
    OPUS_USAGE = {
        "USW2-MP:USW2_cache_read_tokens_standard-Units": (387.9575, 85.35),
        "USW2-MP:USW2_cache_write_tokens_1h_standard-Units": (8.0587, 70.92),
        "USW2-MP:USW2_input_tokens_standard-Units": (1.2747, 5.61),
        "USW2-MP:USW2_output_tokens_standard-Units": (1.3163, 28.96),
    }

    def usage_response(
        self, usage: dict[str, tuple[float, float]], service: str = OPUS_SERVICE
    ) -> dict:
        groups = [
            {
                "Keys": [service, usage_type],
                "Metrics": {
                    "UsageQuantity": {"Amount": str(q)},
                    "UnblendedCost": {"Amount": str(d)},
                },
            }
            for usage_type, (q, d) in usage.items()
        ]
        groups.append(
            {
                "Keys": ["Amazon Bedrock", "USW2-ModelUnits"],
                "Metrics": {
                    "UsageQuantity": {"Amount": "1"},
                    "UnblendedCost": {"Amount": "0"},
                },
            }
        )
        return {"ResultsByTime": [{"TimePeriod": {"Start": DAY}, "Groups": groups}]}

    def test_tier_of_maps_only_the_standard_tiers(self) -> None:
        cases = {
            "USW2-MP:USW2_input_tokens_standard-Units": "input",
            "USW2-MP:USW2_output_tokens_standard-Units": "output",
            "USW2-MP:USW2_cache_read_tokens_standard-Units": "cache_read",
            "USW2-MP:USW2_cache_write_tokens_1h_standard-Units": "cache_write_1h",
            "USW2-MP:USW2_InputTokenCount-Units": "input",
            "USW2-MP:USW2_OutputTokenCount-Units": "output",
            "USW2-MP:USW2_cache_write_tokens_5m_standard-Units": None,
            "USW2-MP:USW2_input_tokens_long_context-Units": None,
            "USW2-MP:USW2_input_tokens_priority-Units": None,
            # A qualifier BEFORE the tier must not fold into the standard rate.
            "USW2-MP:USW2_batch_input_tokens_standard-Units": None,
            "USW2-MP:USW2_LongContext_InputTokenCount-Units": None,
        }
        for usage_type, tier in cases.items():
            self.assertEqual(fc.tier_of(usage_type), tier, usage_type)

    def test_rates_reproduce_the_configured_opus_line(self) -> None:
        usage = fc.parse_usage(self.usage_response(self.OPUS_USAGE))
        self.assertEqual(list(usage), [self.OPUS_SERVICE])
        derived = fc.derive_rates(usage[self.OPUS_SERVICE])
        row = rates_fixture.table()["claude-opus-5-5"]
        for tier, rate in derived["rates"].items():
            self.assertAlmostEqual(rate, getattr(row, tier), places=2, msg=tier)
        check = fc.check_rates(fc.model_for_service(self.OPUS_SERVICE), derived)
        self.assertEqual(check["model"], "claude-opus-5-5")
        self.assertTrue(check["matches"])
        self.assertAlmostEqual(check["billed"], 190.84, places=2)
        _, out = self.run_rates(self.usage_response(self.OPUS_USAGE))
        self.assertIn("your configured rate for claude-opus-5-5:", out)
        self.assertIn("reproduces the bill", out)

    def test_an_unrecognized_tier_is_listed_not_averaged_in(self) -> None:
        usage = {
            **self.OPUS_USAGE,
            "USW2-MP:USW2_input_tokens_long_context-Units": (1.0, 8.80),
        }
        derived = fc.derive_rates(usage)
        self.assertAlmostEqual(derived["rates"]["input"], 4.40, places=2)
        unknown = [t for t in derived["usage_types"] if t["tier"] is None]
        self.assertEqual(len(unknown), 1)
        self.assertAlmostEqual(unknown[0]["rate"], 8.80)
        self.assertIsNone(fc.check_rates("claude-opus-5-5", derived)["matches"])
        status, out = self.run_rates(self.usage_response(usage))
        self.assertEqual(status, 1)
        self.assertIn("UNRECOGNIZED", out)
        self.assertIn("not judged, an unrecognized type billed", out)

    def run_rates(self, response: dict, *flags: str) -> tuple[int, str]:
        out = io.StringIO()
        with (
            mock.patch.object(fc, "aws", return_value=response),
            contextlib.redirect_stdout(out),
            contextlib.redirect_stderr(io.StringIO()),
        ):
            status = fc.main(["rates", "2026-10-13", *flags])
        return status, out.getvalue()

    def test_a_service_with_no_row_and_an_empty_day_report_and_pass(self) -> None:
        legacy = {"USW2-MP:USW2_InputTokenCount-Units": (0.0004, 0.0013)}
        service = "Claude Sonnet 4.5 (Amazon Bedrock Edition)"
        status, out = self.run_rates(self.usage_response(legacy, service))
        self.assertEqual(status, 0)
        self.assertIn(
            f"no model with a {sm.RATES_KEY} entry bills under this service", out
        )
        status, out = self.run_rates({"ResultsByTime": []})
        self.assertEqual(status, 0)
        self.assertIn("no Bedrock-edition usage billed", out)

    def test_rates_json_carries_the_derived_rates_and_check(self) -> None:
        status, out = self.run_rates(self.usage_response(self.OPUS_USAGE), "--json")
        self.assertEqual(status, 0)
        entry = json.loads(out)["services"][self.OPUS_SERVICE]
        self.assertAlmostEqual(entry["rates"]["output"], 22.00, places=2)
        self.assertEqual(len(entry["usage_types"]), 4)
        self.assertTrue(entry["check"]["matches"])

    def test_a_malformed_or_paginated_usage_response_exits_two(self) -> None:
        malformed = self.usage_response(self.OPUS_USAGE)
        del malformed["ResultsByTime"][0]["Groups"][0]["Metrics"]["UsageQuantity"]
        paginated = {**self.usage_response(self.OPUS_USAGE), "NextPageToken": "x"}
        for response in (malformed, paginated):
            self.assertEqual(self.run_rates(response)[0], 2)

    def test_rates_exits_one_when_a_row_misses_its_bill(self) -> None:
        drifted = {**self.OPUS_USAGE}
        drifted["USW2-MP:USW2_input_tokens_standard-Units"] = (1.2747, 6.61)
        cases = ((self.OPUS_USAGE, 0), (drifted, 1))
        for usage, status in cases:
            response = self.usage_response(usage)
            out = io.StringIO()
            with (
                mock.patch.object(fc, "aws", return_value=response),
                contextlib.redirect_stdout(out),
            ):
                self.assertEqual(fc.main(["rates", "2026-10-13"]), status)
            self.assertIn("Claude Opus 5.5", out.getvalue())
        with mock.patch.object(fc, "aws", side_effect=fc.AwsError("denied")):
            with contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(fc.main(["rates", "2026-10-13"]), 2)

    def test_estimate_normalizes_the_local_offset(self) -> None:
        # The 10-13 UTC bucket, as the CLI renders it on a Pacific machine.
        response = {
            "MetricDataResults": [
                {
                    "Id": "m1",
                    "Timestamps": ["2026-10-12T17:00:00-07:00"],
                    "Values": [2e6],
                }
            ]
        }
        params = {"TokenRateOutput": 22.0}
        estimate = fc.estimate_from(response, params, ["2026-10-12", DAY])
        self.assertEqual(estimate, {"2026-10-12": 0.0, DAY: 44.0})

    def test_reconcile_flags_after_the_classifier_overhead(self) -> None:
        service = "Claude Opus 5.5 (Amazon Bedrock Edition)"
        summary = {"bedrock_by_service": {service: 91.8}, "unpriced": []}
        on_baseline = fc.reconcile_day(summary, {service: 100.0, "Other": 1.0}, 0.15)
        self.assertFalse(on_baseline["flagged"])
        self.assertAlmostEqual(on_baseline["drift"], 0.0)
        self.assertAlmostEqual(on_baseline["billed_background"], 1.0)
        leaking = fc.reconcile_day(summary, {service: 130.0}, 0.15)
        self.assertTrue(leaking["flagged"])
        no_bill = fc.reconcile_day(summary, {}, 0.15)
        self.assertTrue(no_bill["flagged"])

    # The settled 10-13 day metered as the transcripts would: both cache tiers
    # at the billed quantities, the fresh tiers short by the classifier's 8.2
    # percent of the bill ($15.65 of $34.57 billed fresh).
    SETTLED_TOKENS = {
        "input": 600_000,
        "output": 740_000,
        "cache_creation": 8_058_700,
        "cache_read": 387_957_500,
    }

    def split_day(self, tolerance: float = 0.15, **tokens: int):
        tokens = {**self.SETTLED_TOKENS, **tokens}
        model = "claude-opus-5-5"
        dollars = sm.Cost.price(sm.Tokens(**tokens), model).total()
        summary = {
            "bedrock_by_service": {self.OPUS_SERVICE: dollars},
            "bedrock_tokens": {model: tokens},
            "unpriced": [],
        }
        rec = fc.reconcile_day(summary, {self.OPUS_SERVICE: 190.84}, tolerance)
        usage = fc.parse_usage(self.usage_response(self.OPUS_USAGE))
        return rec, fc.classifier_split(summary, usage)

    def test_the_split_sums_to_the_drift_and_measures_the_overhead(self) -> None:
        rec, split = self.split_day()
        self.assertFalse(rec["flagged"])
        self.assertAlmostEqual(split["classifier"] + split["rest"], rec["drift"])
        self.assertAlmostEqual(split["rest"], 0.0, places=3)
        self.assertAlmostEqual(split["overhead"], fc.CLASSIFIER_OVERHEAD, places=3)
        self.assertNotIn("moved", fc.render_split(split, fc.drift_tripped(rec)))

    def test_a_flag_names_the_half_that_moved(self) -> None:
        # Half the cache reads missed: a metering gap, not the classifier.
        rec, split = self.split_day(cache_read=193_978_750)
        self.assertTrue(fc.drift_tripped(rec))
        self.assertAlmostEqual(split["classifier"] + split["rest"], rec["drift"])
        self.assertEqual(split["moved"], "rest")
        self.assertIn("(rest moved)", fc.render_split(split, fc.drift_tripped(rec)))
        # The fresh tiers missed: the classifier share grew to the whole.
        rec, split = self.split_day(tolerance=0.05, input=0, output=0)
        self.assertTrue(fc.drift_tripped(rec))
        self.assertEqual(split["moved"], "classifier")
        self.assertAlmostEqual(split["overhead"], 34.57 / 190.84)
        line = fc.render_split(split, fc.drift_tripped(rec))
        self.assertIn("(classifier moved)", line)

    def test_a_flag_the_drift_did_not_trip_names_no_half(self) -> None:
        # A clean drift beside a large background line: flagged, but not for
        # anything the split explains.
        rec, split = self.split_day()
        rec = {**rec, "flagged": True}
        self.assertFalse(fc.drift_tripped(rec))
        self.assertNotIn("moved", fc.render_split(split, fc.drift_tripped(rec)))

    def test_a_metered_service_with_no_usage_lands_in_the_rest(self) -> None:
        # Haiku metered but not yet billed by usage type: still summed, as
        # `reconcile_day` sums it, and only into the rest half.
        rec, split = self.split_day()
        haiku = {"input": 1_000_000, "output": 0, "cache_creation": 0, "cache_read": 0}
        summary = {
            "bedrock_by_service": {
                self.OPUS_SERVICE: sm.Cost.price(
                    sm.Tokens(**self.SETTLED_TOKENS), "claude-opus-5-5"
                ).total(),
                "Claude Haiku 5.5 (Amazon Bedrock Edition)": 0.11,
            },
            "bedrock_tokens": {
                "claude-opus-5-5": self.SETTLED_TOKENS,
                "claude-haiku-5-5": haiku,
                # Unpriced: never reaches the services, so never priced here.
                "claude-opus-9": haiku,
            },
            "unpriced": ["claude-opus-9"],
        }
        rec = fc.reconcile_day(summary, {self.OPUS_SERVICE: 190.84}, 0.15)
        usage = fc.parse_usage(self.usage_response(self.OPUS_USAGE))
        late = fc.classifier_split(summary, usage)
        self.assertAlmostEqual(late["classifier"] + late["rest"], rec["drift"])
        self.assertAlmostEqual(late["classifier"], split["classifier"])
        self.assertGreater(late["rest"], split["rest"])

    def test_a_day_with_no_usage_billed_splits_to_nothing(self) -> None:
        summary = {
            "bedrock_by_service": {self.OPUS_SERVICE: 10.0},
            "bedrock_tokens": {"claude-opus-5-5": self.SETTLED_TOKENS},
            "unpriced": [],
        }
        split = fc.classifier_split(summary, {})
        self.assertEqual(set(split.values()), {None})
        line = fc.render_split(split, True)
        self.assertIn("classifier n/a, rest n/a; overhead n/a measured", line)
        self.assertNotIn("moved", line)

    def test_reconcile_flags_a_large_background_share(self) -> None:
        # Every session misclassified: the session model's own service lands as
        # background, which must not read as a clean day.
        summary = {"bedrock_by_service": {}, "unpriced": []}
        rec = fc.reconcile_day(
            summary, {"Claude Opus 5.5 (Amazon Bedrock Edition)": 190.0}, 0.15
        )
        self.assertAlmostEqual(rec["billed_background"], 190.0)
        self.assertTrue(rec["flagged"])

    def test_reconcile_does_not_judge_a_quiet_day(self) -> None:
        # Cents of harness calls and no sessions: all background, but too small
        # to mean anything.
        summary = {"bedrock_by_service": {}, "unpriced": []}
        rec = fc.reconcile_day(
            summary, {"Claude Haiku 5.5 (Amazon Bedrock Edition)": 0.5}, 0.15
        )
        self.assertFalse(rec["flagged"])

    def test_spend_cap_verdicts(self) -> None:
        cases = [
            ((192.44, 190.88), "ok", False),
            ((100.0, 130.0), "cap LEAKING", True),
            # Every token is priced at the ceiling, so an estimate far above
            # the bill is by design and never flags.
            ((130.0, 100.0), "ok, estimate priced at the ceiling", False),
            # No ceiling explains a zero bill: a broken billed read looks so.
            ((50.0, 0.0), "NO BILL against the estimate", True),
            # Below the judging floor, a day is reported but never flagged.
            ((2.0, 0.0), "ok", False),
            ((0.5, 3.0), "ok", False),
        ]
        for (estimate, gross), verdict, flagged in cases:
            cap = fc.spend_cap_day(estimate, gross, 0.15)
            self.assertEqual(cap["verdict"], verdict, (estimate, gross))
            self.assertEqual(cap["flagged"], flagged, (estimate, gross))

    def test_resolve_days_defaults_canonicalizes_and_refuses_today(self) -> None:
        today = datetime.date(2026, 10, 15)
        self.assertEqual(fc.resolve_days(None, today), ["2026-10-13", "2026-10-14"])
        self.assertEqual(
            fc.resolve_days(["2026-10-13", "2026-10-12", "2026-10-13"], today),
            ["2026-10-12", "2026-10-13"],
        )
        with self.assertRaises(ValueError):
            fc.resolve_days(["2026-10-15"], today)


#: A fixture rate table: placeholder ids and prices, none of them real.
_GUARD_RATES = """
claude-dear-1 10 50 1 12.5
claude-cheap-1 1 5 0.1 2
"""
_DEPLOYED = {
    "TokenRateInput": 10.0,
    "TokenRateOutput": 50.0,
    "TokenRateCacheRead": 1.0,
    "TokenRateCacheWrite": 12.5,
}
_STACK = {
    "Stacks": [
        {
            "Parameters": [
                {"ParameterKey": k, "ParameterValue": str(v)}
                for k, v in {**_DEPLOYED, "SpendCapUsd": 300}.items()
            ]
            + [{"ParameterKey": "AllowedSourceCidr", "ParameterValue": "x"}]
        }
    ]
}


class GuardTest(unittest.TestCase):
    """The startup pass's spend line and rate-ceiling check."""

    _MODELS = {
        "models.advisor": "claude-dear-1[1m]",
        "models.executor": "us.anthropic.claude-cheap-1-v1:0",
    }

    def test_configured_models_read_each_set_tier(self) -> None:
        models = {
            "models.advisor": "a",
            "models.executor": "b",
            "models.helper": " ",
        }
        self.assertEqual(
            fc.configured_models(models.get), {"advisor": "a", "executor": "b"}
        )

    def test_configured_models_default_to_the_dev_config(self) -> None:
        with mock.patch.object(fc.dev_config, "get", self._MODELS.get):
            got = fc.configured_models()
        self.assertEqual(
            got,
            {
                "advisor": "claude-dear-1[1m]",
                "executor": self._MODELS["models.executor"],
            },
        )

    def test_no_configured_model_fails_loudly_never_passes(self) -> None:
        """A dev config naming no model is a flagged line and exit 1, not the
        silent pass the retired environment read gave."""
        self.assertEqual(fc.configured_models({}.get), {})
        rc, report = self._guard({})
        self.assertEqual(rc, 1)
        self.assertTrue(report["ceiling"]["flagged"])
        self.assertIn("rate ceiling not checked", report["ceiling"]["line"])

    def test_an_unreadable_dev_config_exits_two(self) -> None:
        def broken(key: str):
            raise fc.dev_config.DevConfigError("dev.toml unreadable")

        err = io.StringIO()
        with (
            rates_fixture.rates(_GUARD_RATES),
            mock.patch.object(fc.dev_config, "get", broken),
            mock.patch.object(fc, "aws", return_value=_STACK),
            mock.patch.object(fc, "fetch_estimate", return_value={"2026-10-14": 1.0}),
            mock.patch.object(
                fc, "fetch_billed", return_value={"2026-10-14": {"Claude": 1.0}}
            ),
            contextlib.redirect_stderr(err),
        ):
            rc = fc.main(["guard", "--day", "2026-10-14", "--json"])
        self.assertEqual(rc, 2)
        self.assertIn("dev.toml unreadable", err.getvalue())

    def test_a_ceiling_at_the_dearest_model_passes(self) -> None:
        with rates_fixture.rates(_GUARD_RATES):
            check = fc.ceiling_check(
                dict(_DEPLOYED), fc.configured_models(self._MODELS.get)
            )
        self.assertFalse(check["flagged"])
        self.assertEqual(check["models"], ["claude-cheap-1", "claude-dear-1"])
        line, steps = fc.render_ceiling(check)
        self.assertIn("rate ceiling ok for 2 priced model(s)", line)
        self.assertEqual(steps, [])

    def test_a_short_counter_prints_the_four_values_and_where(self) -> None:
        deployed = {**_DEPLOYED, "TokenRateOutput": 25.0}
        with rates_fixture.rates(_GUARD_RATES):
            check = fc.ceiling_check(deployed, fc.configured_models(self._MODELS.get))
        self.assertTrue(check["flagged"])
        self.assertEqual(check["short"], ["TokenRateOutput"])
        line, steps = fc.render_ceiling(check)
        self.assertIn("BELOW the dearest configured model on TokenRateOutput", line)
        self.assertIn(
            "CloudFormation console, the dropset-bedrock-agent stack", steps[0]
        )
        self.assertIn("Update, use the current template", steps[0])
        self.assertEqual(
            steps[1:],
            [
                "TokenRateInput 10",
                "TokenRateOutput 50 (now 25)",
                "TokenRateCacheRead 1",
                "TokenRateCacheWrite 12.5",
            ],
        )

    def test_a_model_with_no_rates_line_is_named_unpriced(self) -> None:
        models = {**self._MODELS, "models.helper": "claude-new-2[1m]"}
        with rates_fixture.rates(_GUARD_RATES):
            check = fc.ceiling_check(dict(_DEPLOYED), fc.configured_models(models.get))
        self.assertTrue(check["flagged"])
        self.assertEqual(check["unpriced"], ["claude-new-2 (helper)"])
        line, _ = fc.render_ceiling(check)
        self.assertIn("unpriced: claude-new-2 (helper)", line)

    def test_no_priced_model_is_not_checked_and_flagged(self) -> None:
        with rates_fixture.rates(_GUARD_RATES):
            none = fc.ceiling_check(dict(_DEPLOYED), {})
            only = fc.ceiling_check(dict(_DEPLOYED), {"helper": "claude-new-2"})
        for check in (none, only):
            self.assertTrue(check["flagged"])
            self.assertEqual(check["short"], [])
            self.assertEqual(check["enter"], _DEPLOYED)
            line, steps = fc.render_ceiling(check)
            self.assertIn("rate ceiling not checked", line)
            # What it is, and the one action with its config key named.
            self.assertIn("spend cap's token rates", line)
            self.assertIn("`models.rates` in the dev config", line)
            self.assertEqual(steps, [])
        self.assertIn("unpriced: claude-new-2 (helper)", fc.render_ceiling(only)[0])

    def _billed_rates(self, types: dict) -> dict:
        service = fc.service_for_model("claude-new-2")

        def billed(days):
            return {d: {service: 9.0} if d <= "2026-10-12" else {} for d in days}

        usage = {service: {f"R-MP:R_{t}-Units": (2.0, d) for t, d in types.items()}}
        with (
            mock.patch.object(fc, "fetch_billed", billed),
            mock.patch.object(fc, "fetch_usage", return_value=usage),
        ):
            return fc.billed_rates(["claude-new-2", "claude-idle-1"], "2026-10-14")

    def test_billed_rates_come_from_the_newest_billed_day(self) -> None:
        found = self._billed_rates(
            {
                "input_tokens_standard": 10.0,
                "output_tokens_standard": 50.0,
                "cache_read_tokens_standard": 1.0,
                "cache_write_tokens_1h_standard": 20.0,
            }
        )
        self.assertEqual(
            found["offers"]["claude-new-2"],
            {
                "day": "2026-10-12",
                "rates": {
                    "input": 5.0,
                    "output": 25.0,
                    "cache_read": 0.5,
                    "cache_write_1h": 10.0,
                },
            },
        )
        self.assertIn("no billed day", found["none"]["claude-idle-1"])

    def test_a_day_missing_a_tier_offers_nothing(self) -> None:
        found = self._billed_rates({"input_tokens_standard": 10.0})
        self.assertEqual(found["offers"], {})
        self.assertIn("billed no output", found["none"]["claude-new-2"])

    def test_a_failed_spend_read_still_reports_the_ceiling(self) -> None:
        deployed = {**_DEPLOYED, "TokenRateOutput": 25.0}
        rc, report = self._guard(
            self._MODELS, deployed, estimate=fc.AwsError("metrics denied")
        )
        self.assertEqual(rc, 1)
        self.assertEqual(report["spend_error"], "metrics denied")
        self.assertIn("spend not read", report["spend_line"])
        self.assertEqual(report["ceiling"]["short"], ["TokenRateOutput"])

    def test_guard_defaults_to_yesterday_marked_provisional(self) -> None:
        real = datetime.datetime

        class Frozen(real):
            @classmethod
            def now(cls, tz=None):
                return real(2026, 10, 15, 12, tzinfo=tz)

        with mock.patch.object(fc.datetime, "datetime", Frozen):
            rc, report = self._guard(self._MODELS, argv=["guard", "--json"])
        self.assertEqual(rc, 0)
        self.assertEqual(report["day"], "2026-10-14")
        self.assertTrue(report["spend_line"].startswith("10-14 provisional (UTC)"))

    def _guard(self, env: dict, deployed: dict | None = None, argv=None, estimate=None):
        stack = _STACK
        if deployed is not None:
            stack = {
                "Stacks": [
                    {
                        "Parameters": [
                            {"ParameterKey": k, "ParameterValue": str(v)}
                            for k, v in {**deployed, "SpendCapUsd": 300}.items()
                        ]
                    }
                ]
            }

        def fake_aws(args):
            return stack if args[0] == "cloudformation" else {}

        # The operator's own dev config must not reach the case: only the
        # case's `models.*` keys resolve.
        out = io.StringIO()
        with rates_fixture.rates(_GUARD_RATES):
            # The fixture serves `models.rates` through the same reader.
            fixture_get = fc.dev_config.get

            def get(key: str):
                return env[key] if key in env else fixture_get(key)

            with (
                mock.patch.object(fc.dev_config, "get", get),
                mock.patch.object(fc, "aws", side_effect=fake_aws),
                mock.patch.object(
                    fc,
                    "fetch_estimate",
                    **(
                        {"side_effect": estimate}
                        if estimate
                        else {"return_value": {"2026-10-14": 410.0}}
                    ),
                ),
                mock.patch.object(
                    fc,
                    "fetch_billed",
                    return_value={
                        "2026-10-14": {"Claude (Amazon Bedrock Edition)": 120.5}
                    },
                ),
                contextlib.redirect_stdout(out),
            ):
                rc = fc.main(argv or ["guard", "--day", "2026-10-14", "--json"])
        return rc, json.loads(out.getvalue())

    def test_guard_reports_the_spend_line_beside_the_estimate_and_cap(self) -> None:
        rc, report = self._guard(self._MODELS)
        self.assertEqual(rc, 0)
        self.assertEqual(
            report["spend_line"],
            "10-14 (UTC): $120.50 Bedrock before credits, estimate $410.00, cap $300.00",
        )
        self.assertFalse(report["ceiling"]["flagged"])

    def test_guard_exits_one_on_a_short_ceiling(self) -> None:
        rc, report = self._guard(
            self._MODELS, deployed={**_DEPLOYED, "TokenRateCacheWrite": 3.75}
        )
        self.assertEqual(rc, 1)
        self.assertEqual(report["ceiling"]["short"], ["TokenRateCacheWrite"])
        self.assertIn("TokenRateCacheWrite 12.5 (now 3.75)", report["ceiling"]["steps"])

    def test_guard_offers_unrated_models_from_the_settled_day(self) -> None:
        found = {"offers": {}, "none": {"claude-new-2": "no billed day"}}
        out = io.StringIO()
        with (
            rates_fixture.rates(_GUARD_RATES),
            mock.patch.object(
                fc,
                "configured_models",
                return_value={"executor": "claude-dear-1", "helper": "claude-new-2"},
            ),
            mock.patch.object(fc, "aws", return_value=_STACK),
            mock.patch.object(fc, "fetch_estimate", return_value={"2026-10-14": 1.0}),
            mock.patch.object(fc, "fetch_billed", return_value={"2026-10-14": {}}),
            mock.patch.object(fc, "billed_rates", return_value=found) as offered,
            contextlib.redirect_stdout(out),
        ):
            fc.guard_main("2026-10-14", True, True)
        # D-1 is still settling, and the priced model is not asked about.
        offered.assert_called_once_with(["claude-new-2"], "2026-10-13")
        line = json.loads(out.getvalue())["ceiling"]["line"]
        self.assertIn("no rates to offer for claude-new-2: no billed day", line)

    def test_a_failed_bill_read_is_every_models_reason(self) -> None:
        with mock.patch.object(fc, "fetch_billed", side_effect=fc.AwsError("expired")):
            found = fc.billed_rates(["claude-new-2"], "2026-10-14")
        self.assertEqual(found["offers"], {})
        self.assertIn("expired", found["none"]["claude-new-2"])

    def test_guard_exits_two_on_an_aws_error(self) -> None:
        err = io.StringIO()
        with (
            mock.patch.object(fc, "aws", side_effect=fc.AwsError("expired")),
            contextlib.redirect_stderr(err),
        ):
            rc = fc.main(["guard", "--day", "2026-10-14"])
        self.assertEqual(rc, 2)
        self.assertIn("expired", err.getvalue())


try:
    from zoneinfo import ZoneInfo

    PACIFIC = ZoneInfo("America/Los_Angeles")
except Exception:  # noqa: BLE001 — no tz database, so the DST cases skip
    PACIFIC = None

UTC = datetime.timezone.utc
EDITION = "Claude Opus 5.5 (Amazon Bedrock Edition)"


def hour(text: str) -> datetime.datetime:
    return datetime.datetime.fromisoformat(text).replace(tzinfo=UTC)


def hourly_page(hours: list[tuple[str, float]], token: str | None = None) -> dict:
    page: dict = {
        "ResultsByTime": [
            {
                "TimePeriod": {"Start": f"{start}Z"},
                "Groups": [
                    {
                        "Keys": [EDITION],
                        "Metrics": {"UnblendedCost": {"Amount": str(d)}},
                    },
                    {
                        "Keys": ["Amazon S3"],
                        "Metrics": {"UnblendedCost": {"Amount": "9"}},
                    },
                ],
            }
            for start, d in hours
        ]
    }
    if token:
        page["NextPageToken"] = token
    return page


def prompt(text: str, cwd: str) -> str:
    """The user record a launch's bootstrap prompt is written as."""
    return json.dumps({"type": "user", "cwd": cwd, "message": {"content": text}})


class ByVerbTest(unittest.TestCase):
    """`local --by verb`: each session under the verb its bootstrap named."""

    def test_each_launch_prompt_names_its_verb(self) -> None:
        cases = {
            "/init-pr": "task",
            "<command-name>/init-pr</command-name>": "task",
            "/chore 2031": "chore",
            "<command-name>/architect</command-name><command-args>ENG-2358": "plan",
            "<command-name>/plan-session</command-name>": "plan",
            "/explore 1196": "explore",
            "Bootstrap this explore task from Linear issue ENG-1196. Read": "explore",
            "/schedule anthropic": "schedule",
            "/plan anthropic": "schedule",
            "/curate": "curate",
            "/launch": "audit",
            "/audit": "audit",
            "/analyze": "audit",  # REMOVE-ALIAS(ENG-2989)
        }
        for text, verb in cases.items():
            self.assertEqual(fc.session_verb_of_prompt(text), verb, text)
        self.assertIsNone(fc.session_verb_of_prompt("/init-project"))
        self.assertIsNone(fc.session_verb_of_prompt("please /schedule later"))

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.home = root / "home"
        projects = self.home / "projects"
        base = root / "repo"
        (base / sm.SUBSTRATE_DIR).mkdir(parents=True)
        (base / sm.SUBSTRATE_DIR / "1651").write_text("bedrock\n")
        worker = f"{base}/.claude/worktrees/1651"
        for name, lines in {
            "w/task.jsonl": [prompt("/init-pr", worker), record("m1", worker)],
            "w/task/subagents/a.jsonl": [record("m2", worker)],
            "b/schedule.jsonl": [
                prompt("/schedule", str(base)),
                record("m3", str(base)),
            ],
            # A session resumed past its bootstrap names no verb.
            "b/loose.jsonl": [prompt("carry on", str(base)), record("m4", str(base))],
        }.items():
            self._write(name, lines)
        self.projects = projects
        self.base = base

    def _write(self, name: str, lines: list[str]) -> None:
        path = self.home / "projects" / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("\n".join(lines) + "\n")

    def _token(self, number: str, token: str) -> None:
        (self.base / sm.SUBSTRATE_DIR / f"{number}.token").write_text(token + "\n")

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_the_breakdown_sums_both_substrates_costliest_first(self) -> None:
        meter = fc.walk(self.projects, [DAY])
        rows = fc.verb_breakdown(meter, DAY)
        # The task's sub-agent bills under its parent's verb.
        self.assertEqual(
            rows,
            [
                {
                    "verb": "task",
                    "group": "build",
                    "dollars": 2 * ONE_MESSAGE,
                    "sessions": 1,
                    "unpriced": [],
                    "rated": True,
                },
                {
                    "verb": "schedule",
                    "group": "board",
                    "dollars": ONE_MESSAGE,
                    "sessions": 1,
                    "unpriced": [],
                    "rated": True,
                },
                {
                    "verb": "unattributed",
                    "group": "other",
                    "dollars": ONE_MESSAGE,
                    "sessions": 1,
                    "unpriced": [],
                    "rated": True,
                },
            ],
        )
        # Each group has one member, so the row is one line naming it.
        self.assertEqual(
            fc.render_verbs(rows),
            [
                "by verb: build (task) {} (1) · board (schedule)"
                " {} (1) · other (unattributed) {} (1)".format(
                    fc.money(2 * ONE_MESSAGE),
                    fc.money(ONE_MESSAGE),
                    fc.money(ONE_MESSAGE),
                )
            ],
        )

    def test_the_recorded_token_wins_over_the_prompt(self) -> None:
        self._token("1651", "Task/Bedrock")
        # A base-checkout chore finds its token through the prompt's issue.
        self._token("2041", "Chore/Anthropic")
        self._write(
            "b/chore.jsonl",
            [prompt("/chore 2041", str(self.base)), record("m5", str(self.base))],
        )
        rows = fc.verb_breakdown(fc.walk(self.projects, [DAY]), DAY)
        keyed = {r["verb"]: r["group"] for r in rows}
        self.assertEqual(keyed["Task/Bedrock"], "build")
        self.assertEqual(keyed["Chore/Anthropic"], "chore")
        self.assertNotIn("task", keyed)
        self.assertNotIn("chore", keyed)
        # A daily role carries no token and keeps the prompt key.
        self.assertEqual(keyed["schedule"], "board")

    def test_a_token_from_a_later_role_does_not_re_key_the_session(self) -> None:
        # The number was relaunched as a chore after its task's worktree went:
        # the task's own prompt still says what it was.
        self._token("1651", "Chore/Bedrock")
        rows = fc.verb_breakdown(fc.walk(self.projects, [DAY]), DAY)
        self.assertEqual(rows[0]["verb"], "task")
        self.assertEqual(fc.session_key("Task/Anthropic", "task"), "Task/Anthropic")
        self.assertEqual(fc.session_key("Plan/Bedrock", "explore"), "Plan/Bedrock")
        self.assertEqual(fc.session_key("Chore/Bedrock", None), "Chore/Bedrock")
        self.assertIsNone(fc.session_key(None, None))

    def test_a_session_with_no_token_falls_back_to_the_prompt(self) -> None:
        # A token for another issue does not reach this worktree's session.
        self._token("1652", "Plan/Anthropic")
        rows = fc.verb_breakdown(fc.walk(self.projects, [DAY]), DAY)
        self.assertEqual(rows[0]["verb"], "task")
        self.assertEqual(rows[0]["group"], "build")

    def test_an_unknown_token_prints_under_its_own_name_in_other(self) -> None:
        self._token("1651", "Review/Bedrock")
        rows = fc.verb_breakdown(fc.walk(self.projects, [DAY]), DAY)
        unknown = next(r for r in rows if r["verb"] == "Review/Bedrock")
        self.assertEqual(unknown["group"], "other")
        self.assertEqual(fc.group_of("Task/Elsewhere"), "other")
        self.assertEqual(fc.group_of("Curate/Bedrock"), "other")
        lines = fc.render_verbs(rows)
        # `other` holds the unknown token and `unattributed`: two members.
        self.assertEqual(len(lines), 2)
        self.assertTrue(lines[1].startswith("  other: "), lines[1])
        self.assertIn("Review/Bedrock", lines[1])
        self.assertIn("unattributed", lines[1])

    def test_only_a_group_of_two_or_more_prints_its_members(self) -> None:
        self._token("1651", "Task/Bedrock")
        # A second task, from before the record: marker, no token.
        (self.base / sm.SUBSTRATE_DIR / "1700").write_text("bedrock\n")
        worker = f"{self.base}/.claude/worktrees/1700"
        self._write("w2/old.jsonl", [prompt("/init-pr", worker), record("m6", worker)])
        lines = fc.render_verbs(fc.verb_breakdown(fc.walk(self.projects, [DAY]), DAY))
        self.assertTrue(
            lines[0].startswith(f"by verb: build {fc.money(3 * ONE_MESSAGE)} (2) · "),
            lines[0],
        )
        # board and other have one member each, so only build gets a line.
        self.assertIn("board (schedule)", lines[0])
        self.assertIn("other (unattributed)", lines[0])
        self.assertEqual(
            lines[1:],
            [
                f"  build: Task/Bedrock {fc.money(2 * ONE_MESSAGE)} (1) · "
                f"task {fc.money(ONE_MESSAGE)} (1)"
            ],
        )

    def test_the_seven_day_row_counts_a_session_once(self) -> None:
        worker = f"{self.base}/.claude/worktrees/1651"
        self._write(
            "w/task.jsonl",
            [
                prompt("/init-pr", worker),
                record("m1", worker),
                record("m7", worker, day="2026-10-12"),
            ],
        )
        meter = fc.walk(self.projects, ["2026-10-12", DAY])
        task = next(
            r
            for r in fc.verb_breakdown(meter, ["2026-10-12", DAY])
            if r["verb"] == "task"
        )
        self.assertEqual(task["sessions"], 1)
        self.assertEqual(task["dollars"], 3 * ONE_MESSAGE)

    def test_the_reports_week_row_leaves_today_out(self) -> None:
        # A curate session today: in today's row, never in the week's.
        self._write(
            "b/curate.jsonl",
            [
                prompt("/curate", str(self.base)),
                record("m8", str(self.base), day="2026-10-14"),
            ],
        )
        windows = fc.local_windows(hour("2026-10-14T17:00:00"), UTC)
        meter = fc.walk(self.projects, [day for day, _, _ in windows])
        report = fc.local_report(meter, windows, None, None, "off", UTC, True)
        week = {r["verb"] for r in report["week"]["by_verb"]}
        self.assertEqual(week, {"task", "schedule", "unattributed"})
        today = {r["verb"] for r in report["days"][-1]["by_verb"]}
        self.assertEqual(today, {"curate"})

    def test_an_unpriced_model_is_named_not_summed(self) -> None:
        meter = fc.walk(self.projects, [DAY])
        tokens = sm.Tokens()
        tokens.add(USAGE)
        meter.by_verb[(DAY, "schedule", UNPRICED_MODEL)] = tokens
        meter.by_verb[(DAY, "schedule", "<synthetic>")] = sm.Tokens()
        schedule = next(
            r for r in fc.verb_breakdown(meter, DAY) if r["verb"] == "schedule"
        )
        self.assertEqual(schedule["dollars"], ONE_MESSAGE)
        self.assertEqual(schedule["unpriced"], [UNPRICED_MODEL])
        self.assertIn(
            f"board (schedule) {fc.money(ONE_MESSAGE)} (1), "
            f"excluding {UNPRICED_MODEL}, no rate",
            fc.render_verbs([schedule])[0],
        )

    def test_a_meter_cell_with_no_rated_model_is_withheld_not_zero(self) -> None:
        # With the variable unset every model is unrated: the cell must not
        # read as a $0 price.
        meter = fc.walk(self.projects, [DAY])
        tokens = sm.Tokens()
        tokens.add(USAGE)
        meter.by_verb[(DAY, "schedule", UNPRICED_MODEL)] = tokens
        with rates_fixture.rates(""):
            rows = fc.verb_breakdown(meter, DAY)
        schedule = next(r for r in rows if r["verb"] == "schedule")
        cell = fc.render_verbs([schedule])[0]
        self.assertIn("withheld, no rate for", cell)
        self.assertIn(UNPRICED_MODEL, cell)
        self.assertNotIn("$0", cell)

    def test_local_prints_the_row_under_each_day_only_when_asked(self) -> None:
        def run(by_verb: bool) -> str:
            out = io.StringIO()
            with (
                mock.patch.object(fc.sm, "claude_home", return_value=self.home),
                mock.patch.object(fc, "aws", side_effect=fc.AwsError("off")),
                contextlib.redirect_stdout(out),
            ):
                fc.local_main(False, UTC, hour("2026-10-14T17:00:00"), by_verb)
            return out.getvalue()

        lines = run(True).splitlines()
        at = next(
            i for i, ln in enumerate(lines) if ln.startswith(f"  {DAY} yesterday")
        )
        self.assertTrue(
            lines[at + 1].startswith("    by verb: build (task) "), lines[at + 1]
        )
        # The seven-day row rides under the week line.
        week = next(i for i, ln in enumerate(lines) if ln.startswith("  last "))
        self.assertTrue(lines[week + 1].startswith("    by verb: "), lines[week + 1])
        self.assertNotIn("by verb", run(False))


@unittest.skipIf(PACIFIC is None, "no tz database")
class BackfillClaudeTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.dir = self.root / sm.SUBSTRATE_DIR
        self.dir.mkdir(parents=True)
        for n in ("10", "11", "12", "13"):
            (self.dir / f"{n}.token").write_text("Task/Bedrock\n")
        (self.dir / "13.claude").write_text("no\n")
        (self.dir / "sessions").mkdir()

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def _run(self, reader, dry_run=False) -> tuple[int, str]:
        out = io.StringIO()
        with (
            contextlib.redirect_stdout(out),
            contextlib.redirect_stderr(io.StringIO()),
        ):
            code = fc.backfill_main(dry_run, reader=reader, root=self.root)
        return code, out.getvalue()

    def test_writes_each_unflagged_number_from_one_read(self) -> None:
        reads = []

        def reader(numbers):
            reads.append(numbers)
            return {10: "[Task/Bedrock] Claude: Meta", 11: "[Task/Bedrock] Product"}

        code, out = self._run(reader)
        self.assertEqual(code, 0)
        self.assertEqual(reads, [[10, 11, 12]])
        self.assertEqual((self.dir / "10.claude").read_text(), "yes\n")
        self.assertEqual((self.dir / "11.claude").read_text(), "no\n")
        # Not returned: left unflagged. Already flagged: never rewritten.
        self.assertFalse((self.dir / "12.claude").exists())
        self.assertEqual((self.dir / "13.claude").read_text(), "no\n")
        self.assertIn("wrote 1 Claude and 1 other", out)
        self.assertIn("no title read for 1: 12", out)

    def test_dry_run_writes_nothing(self) -> None:
        code, out = self._run(lambda n: {10: "Claude: x"}, dry_run=True)
        self.assertEqual(code, 0)
        self.assertFalse((self.dir / "10.claude").exists())
        self.assertIn("would write 1 Claude", out)

    def test_a_failed_read_writes_nothing(self) -> None:
        def reader(numbers):
            raise fc.linear_api.LinearApiError("unreachable")

        code, _ = self._run(reader)
        self.assertEqual(code, 2)
        self.assertEqual(
            sorted(p.name for p in self.dir.glob("*.claude")), ["13.claude"]
        )


class LocalDayTest(unittest.TestCase):
    def test_windows_keep_each_days_own_offset_across_dst(self) -> None:
        # 2026-11-01 is the fall-back day: 25 hours long in Pacific time.
        windows = fc.local_windows(hour("2026-11-02T17:00:00"), PACIFIC)
        self.assertEqual(len(windows), fc.LOCAL_DAYS + 1)
        self.assertEqual(windows[0][0], "2026-10-26")
        self.assertEqual(windows[0][1], hour("2026-10-26T07:00:00"))
        fall_back = dict((d, (s, e)) for d, s, e in windows)["2026-11-01"]
        # Same-tzinfo subtraction is wall-clock, so compare the instants in UTC.
        start, end = (t.astimezone(UTC) for t in fall_back)
        self.assertEqual(end - start, datetime.timedelta(hours=25))
        self.assertEqual(windows[-1][0], "2026-11-02")
        self.assertEqual(windows[-1][2], hour("2026-11-02T17:00:00"))

    def test_a_timestamp_buckets_under_its_local_date(self) -> None:
        day_of = fc.local_day_of(PACIFIC)
        self.assertEqual(day_of("2026-10-28T03:30:00.000Z"), "2026-10-27")
        self.assertEqual(day_of("2026-10-28T07:00:00.000Z"), "2026-10-28")
        self.assertEqual(day_of("garbage"), "")

    def test_the_walk_meters_by_local_day(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            projects = Path(tmp) / "projects"
            (projects / "subscription").mkdir(parents=True)
            line = json.loads(record("msg_late", tmp))
            line["timestamp"] = "2026-10-28T03:00:00.000Z"
            (projects / "subscription" / "s.jsonl").write_text(json.dumps(line) + "\n")
            meter = fc.walk(
                projects,
                ["2026-10-27", "2026-10-28"],
                day_of=fc.local_day_of(PACIFIC),
                floor=hour("2026-10-27T07:00:00").timestamp(),
            )
        self.assertIn("subscription", fc.day_summary(meter, "2026-10-27")["substrates"])
        self.assertEqual(fc.day_summary(meter, "2026-10-28")["substrates"], {})
        windows = fc.local_windows(hour("2026-10-28T17:00:00"), PACIFIC)
        report = fc.local_report(meter, windows, None, None, "off", PACIFIC)
        row = next(r for r in report["days"] if r["day"] == "2026-10-27")
        self.assertGreater(row["subscription"], 0.0)
        self.assertEqual(row["subscription_sessions"], 1)
        self.assertIn("subscription", report["week"])

    def test_hours_bucket_by_local_start_and_name_the_last_billed(self) -> None:
        hours = fc.parse_hourly(
            hourly_page(
                [
                    ("2026-10-28T06:00:00", 1.5),
                    ("2026-10-28T07:00:00", 2.0),
                    ("2026-10-28T08:00:00", 0.0),
                ]
            )
        )
        days, through = fc.bucket_hours(hours, PACIFIC)
        # The S3 group is not a Bedrock-edition service, so it never counts.
        self.assertEqual(days, {"2026-10-27": 1.5, "2026-10-28": 2.0})
        self.assertEqual(through, hour("2026-10-28T08:00:00"))

    def test_the_hourly_read_pages_on_the_hour_grid(self) -> None:
        pages = [
            hourly_page([("2026-10-28T07:00:00", 1.0)], token="next"),
            hourly_page([("2026-10-28T08:00:00", 2.0)]),
        ]
        with mock.patch.object(fc, "aws", side_effect=pages) as aws:
            hours = fc.fetch_hourly(
                hour("2026-10-28T07:20:00"), hour("2026-10-28T09:20:00")
            )
        self.assertEqual([d for _, d in hours], [1.0, 2.0])
        first, second = (c.args[0] for c in aws.call_args_list)
        # Both ends floored: the running 09:00 hour is never asked for.
        self.assertIn("Start=2026-10-28T07:00:00Z,End=2026-10-28T09:00:00Z", first)
        self.assertEqual(second[-2:], ["--next-page-token", "next"])

    def run_local(self, error: fc.AwsError) -> str:
        out = io.StringIO()
        with tempfile.TemporaryDirectory() as tmp:
            with (
                mock.patch.object(fc.sm, "claude_home", return_value=Path(tmp)),
                mock.patch.object(fc, "aws", side_effect=error),
                contextlib.redirect_stdout(out),
            ):
                rc = fc.local_main(False, PACIFIC, hour("2026-10-29T17:00:00"))
        self.assertEqual(rc, 0)
        return out.getvalue()

    def test_the_billed_column_says_when_hourly_granularity_is_off(self) -> None:
        text = self.run_local(
            fc.AwsError(
                "aws ce get-cost-and-usage exited 254: An error occurred "
                "(AccessDeniedException) when calling the GetCostAndUsage "
                "operation: Hourly data granularity is an opt-in only feature."
            )
        )
        self.assertIn("(PDT), hourly granularity off;", text)
        self.assertIn(
            "2026-10-28 yesterday: billed hourly granularity off | metered $0.00 (0)",
            text,
        )
        self.assertIn("2026-10-29 today so far:", text)
        self.assertIn("2026-10-22 Thu:", text)

    def test_any_other_billed_failure_is_named_and_the_meter_still_prints(self) -> None:
        text = self.run_local(fc.AwsError("aws ce get-cost-and-usage exited 255: x"))
        self.assertIn("billed read failed: aws ce", text)
        self.assertIn("last 7 days:", text)

    def test_the_heading_names_the_hour_billed_through(self) -> None:
        report = {"zone": "PDT", "billed": "ok", "billed_through": "2026-10-29 09:00"}
        self.assertIn(
            "(PDT), billed through 2026-10-29 09:00;", fc.local_heading(report)
        )


ACCOUNT = "123456789012"
NOW = datetime.datetime(2026, 12, 16, 12, 0, tzinfo=datetime.timezone.utc)


def usd(amount: str) -> dict:
    return {"currencyAmount": amount, "currencyCode": "USD"}


def credit(initial, remaining, estimated=None, status="ENABLED", **dates) -> dict:
    out = {
        "creditStatus": status,
        "initialAmount": usd(initial),
        "remainingAmount": usd(remaining),
        "startDate": "2025-11-01T00:00:00+00:00",
        **dates,
    }
    if estimated is not None:
        out["estimatedAmount"] = usd(estimated)
    return out


LIVE = credit("200000.00", "190444.20", "184361.30", endDate="2028-12-31T00:00:00Z")
EXPIRED = credit("5000.00", "5000.00", "5000.00", endDate="2026-06-30T00:00:00Z")


class CreditsTest(unittest.TestCase):
    def parse(self, *credits):
        return fc.parse_credits({"credits": list(credits)}, NOW)

    def test_an_expired_enabled_credit_with_a_balance_is_left_out(self):
        got = self.parse(EXPIRED, LIVE)
        self.assertEqual(got["live"], 1)
        self.assertAlmostEqual(got["left"], 184361.30)
        self.assertAlmostEqual(got["spent"], 200000 - 184361.30)
        self.assertAlmostEqual(got["closed_left"], 190444.20)
        self.assertEqual(got["expires"], "2028-12-31")
        self.assertTrue(got["estimated"])

    def test_an_exhausted_and_a_disabled_credit_are_left_out(self):
        exhausted = credit("10.00", "0.00", "0.00", exhaustDate="2026-01-01T00:00:00Z")
        disabled = credit("10.00", "10.00", "10.00", status="DISABLED")
        self.assertEqual(self.parse(exhausted, disabled), {"live": 0})
        self.assertEqual(self.parse(), {"live": 0})

    def test_a_credit_with_no_estimate_falls_back_to_its_remaining_amount(self):
        got = self.parse(credit("100.00", "60.00", endDate="2027-01-01T00:00:00Z"))
        self.assertEqual(got["left"], 60.0)
        self.assertFalse(got["estimated"])
        # Mixed: left and spent still add up to the initial amount.
        mixed = self.parse(
            credit("100.00", "60.00", endDate="2027-01-01T00:00:00Z"),
            credit("100.00", "90.00", "50.00", endDate="2027-01-01T00:00:00Z"),
        )
        self.assertFalse(mixed["estimated"])
        self.assertEqual(mixed["spent"], 200.0 - mixed["closed_left"])

    def test_an_absurd_epoch_is_a_shape_error(self):
        err, _ = self.fetch({"credits": [credit("1.00", "1.00", endDate=10**15)]})
        self.assertIsInstance(err, fc.AwsError)

    def test_two_live_credits_sum_and_the_earliest_expiry_leads(self):
        other = credit("1000.00", "900.00", "800.00", endDate=1798675200)
        got = self.parse(LIVE, other)
        self.assertEqual(got["live"], 2)
        self.assertEqual(got["initial"], 201000.0)
        self.assertAlmostEqual(got["left"], 184361.30 + 800)
        self.assertEqual(got["expires"], "2026-12-31")

    def test_a_non_usd_credit_names_its_currency(self):
        eur = credit("1.00", "1.00", "1.00")
        eur["initialAmount"]["currencyCode"] = "EUR"
        with self.assertRaisesRegex(fc.AwsError, "EUR"):
            self.parse(eur)

    def render(self, read, doc=False):
        return "\n".join(fc.render_credits(read, doc))

    def test_the_block_matches_the_designed_copy(self):
        read = self.parse(LIVE)
        self.assertEqual(
            self.render(read),
            "CREDITS (estimated by AWS, open month included)\n"
            "  left     $184,361 of $200,000\n"
            "  spent     $15,639\n"
            "  expires  2028-12-31\n"
            "  at the last closed bill: $190,444 left",
        )
        self.assertEqual(
            self.render(read, doc=True),
            "CREDITS (estimated by AWS, open month included)\n"
            "- left $184,361 of $200,000\n"
            "- spent $15,639\n"
            "- expires 2028-12-31\n"
            "- at the last closed bill: $190,444 left",
        )

    def test_several_grants_and_a_missing_estimate_change_the_block(self):
        many = self.render(self.parse(LIVE, LIVE))
        self.assertIn("expires  2028-12-31 (first of 2 grants)", many)
        bare = self.render(self.parse(credit("100.00", "60.00", endDate=1798675200)))
        self.assertTrue(bare.startswith("CREDITS (at the last closed bill)"))
        self.assertNotIn("at the last closed bill:", bare)

    def test_a_failed_read_and_no_live_credit_are_one_row(self):
        self.assertEqual(
            self.render({"error": "access denied"}),
            "CREDITS\n  could not be read: access denied",
        )
        self.assertEqual(self.render({"live": 0}), "CREDITS\n  no live credit")

    def fetch(self, credits_response):
        calls = []

        def fake(args):
            calls.append(args)
            if args[0] == "sts":
                return {"Account": ACCOUNT}
            if isinstance(credits_response, Exception):
                raise credits_response
            return credits_response

        with mock.patch.object(fc, "aws", fake):
            try:
                return fc.fetch_credits(NOW), calls
            except fc.AwsError as exc:
                return exc, calls

    def test_the_read_asks_for_a_start_date_inside_the_year(self):
        got, calls = self.fetch({"credits": [LIVE]})
        self.assertEqual(
            calls[1][:5],
            ["billing", "get-credits", "--account-id", ACCOUNT, "--start-date"],
        )
        self.assertEqual(calls[1][5], "2025-12-21")
        self.assertEqual(got["live"], 1)

    def test_the_account_id_is_in_no_output_or_error(self):
        got, _ = self.fetch({"credits": [LIVE]})
        self.assertNotIn(ACCOUNT, json.dumps(got))
        self.assertNotIn(ACCOUNT, self.render(got))
        denied = fc.AwsError(
            f"aws billing get-credits exited 254: no access to {ACCOUNT}"
        )
        err, _ = self.fetch(denied)
        self.assertNotIn(ACCOUNT, str(err))

    def test_a_malformed_response_is_a_shape_error(self):
        err, _ = self.fetch({"nope": []})
        self.assertIsInstance(err, fc.AwsError)
        self.assertIn("unexpected credits response", str(err))


# REMOVE-ALIAS(ENG-2989)
class RetiredRoleWordTests(unittest.TestCase):
    def test_an_old_marker_and_prompt_read_as_plan(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp) / sm.SUBSTRATE_DIR
            state.mkdir(parents=True)
            (state / "7.token").write_text("Architect/Bedrock\n")
            self.assertEqual(fc.recorded_token(tmp, "ENG-7"), "Plan/Bedrock")
        self.assertEqual(fc.issue_of_prompt("/architect ENG-7"), "ENG-7")


if __name__ == "__main__":
    unittest.main()
