# cspell:word defang
# cspell:word basenames
"""Stdlib ``unittest`` tests for the model-free startup pass.

Run via the repo's ``make tools-tests``. Every external call goes through an
injected runner and lookup, so nothing here touches git, GitHub or Linear.
"""

import contextlib
import io
import json
import os
import tempfile
import threading
import tomllib
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

import line_width
import planning_doc
import prune_conversations
import substrate_purge
import startup
from tests import dev_config_fixture
from startup import (
    REPORT_END,
    Ctx,
    SpliceError,
    check_base,
    classify,
    defang,
    eligible_branches,
    pr_state_by_branch,
    ran_today,
    render,
    run_pass,
    splice_section,
)

BASE = "/repo/dropset"
PORCELAIN = f"""\
worktree {BASE}
HEAD abc
branch refs/heads/main

worktree {BASE}/.claude/worktrees/eng-10
HEAD def
branch refs/heads/eng-10

worktree {BASE}/.claude/worktrees/eng-11
HEAD 012
branch refs/heads/eng-11
"""


class ClassifyTests(unittest.TestCase):
    def test_status_type_gates_and_merged_alone_is_not_enough(self):
        self.assertEqual(classify("MERGED", "completed"), (True, None))
        self.assertEqual(classify("MERGED", "started"), (False, None))
        self.assertEqual(classify("CLOSED", "canceled"), (True, None))
        self.assertEqual(classify(None, "completed"), (True, None))
        self.assertEqual(classify(None, "unstarted"), (False, None))

    def test_an_open_pr_is_never_eligible(self):
        self.assertEqual(classify("OPEN", "completed"), (False, None))
        self.assertEqual(
            classify("OPEN", "canceled"), (False, "canceled issue with an open PR")
        )

    def test_an_unresolvable_issue_fails_closed(self):
        self.assertEqual(classify("MERGED", None), (False, "issue unresolvable"))

    def test_open_beats_merged_beats_closed_per_branch(self):
        states = pr_state_by_branch(
            [
                {"headRefName": "eng-1", "state": "CLOSED"},
                {"headRefName": "eng-1", "state": "OPEN"},
                {"headRefName": "eng-1", "state": "MERGED"},
                {"headRefName": "eng-2", "state": "CLOSED"},
                {"headRefName": "eng-2", "state": "MERGED"},
            ]
        )
        self.assertEqual(states, {"eng-1": "OPEN", "eng-2": "MERGED"})

    def test_eligible_branches_reports_flags(self):
        eligible, flags = eligible_branches(
            {"eng-1", "eng-2", "eng-3", "scratch"},
            {"eng-1": "MERGED", "eng-2": "OPEN"},
            {1: "completed", 2: "canceled"},
        )
        self.assertEqual(eligible, {"eng-1"})
        self.assertIn("eng-2: canceled issue with an open PR", flags)
        self.assertIn("eng-3: issue unresolvable", flags)
        self.assertIn("scratch: issue unresolvable", flags)

    def test_a_never_renamed_worktree_branch_is_tied_to_its_issue(self):
        # A read-only architect session never runs `init-pr`, so its
        # branch stays `worktree-<n>` — and the one rule must still reach it
        # once the issue is Done, while it is In Review it survives.
        eligible, flags = eligible_branches(
            {
                "worktree-1572",
                "worktree-eng-9",
                "worktree-1600",
                "worktree-ceo-7",
                "worktree-exp-8",
                "worktree-exp-audit",
            },
            {},
            {1572: "completed", 9: "canceled", 1600: "started", 7: "completed"},
        )
        # A pre-rename role-prefixed branch resolves by its number too; an
        # issue with no reading (8) or a worded name is reported, never removed.
        self.assertEqual(
            eligible, {"worktree-1572", "worktree-eng-9", "worktree-ceo-7"}
        )
        self.assertEqual(
            flags,
            [
                "worktree-exp-8: issue unresolvable",
                "worktree-exp-audit: issue unresolvable",
            ],
        )


class ReportTests(unittest.TestCase):
    def test_defang_neutralizes_basenames_emphasis_and_code_spans(self):
        out = defang("settings.local.json has `Bash(git status:*)` and MEMORY.md")
        self.assertNotIn(".json", out)
        self.assertNotIn(".md", out)
        self.assertNotIn("*", out)
        self.assertNotIn("`", out)
        self.assertIn("settings", out)

    def test_render_caps_each_list_and_the_whole(self):
        result = {
            "ran_at": "2026-10-08T00:00:00+00:00",
            "armed": False,
            "steps": [
                {
                    "step": "board",
                    "ok": True,
                    "line": "x",
                    "flags": [f"f{i}" for i in range(20)],
                }
            ],
        }
        text = render(result)
        self.assertIn("dry run (disarmed)", text)
        self.assertIn("and 14 more", text)
        self.assertNotIn("f19", text)
        many = dict(
            result,
            steps=[
                {"step": f"s{i}", "ok": False, "line": "y" * 80} for i in range(200)
            ],
        )
        capped = render(many, cap=2000)
        self.assertLessEqual(len(capped), 2000)
        self.assertTrue(capped.endswith("(report truncated at the cap)"))

    # One step of each kind, a cost table with a run of zero-spend days, and a
    # crashed step — the fixture every grouping test below renders.
    TABLE = {
        "zone": "PST",
        "billed": "ok",
        "billed_through": "2026-11-29 19:00",
        "days": [
            {
                "day": "2026-11-23",
                "label": "Mon",
                "billed": 281.28,
                "metered": 190.59,
                "subscription": 126.63,
            },
            {
                "day": "2026-11-25",
                "label": "Wed",
                "billed": 0.0,
                "metered": 0.0,
                "subscription": 0.0,
            },
            {
                "day": "2026-11-26",
                "label": "Thu",
                "billed": 0.0,
                "metered": 0.0,
                "subscription": 0.0,
            },
            {
                "day": "2026-11-27",
                "label": "Fri",
                "billed": None,
                "metered": 0.0,
                "subscription": 0.0,
            },
            {
                "day": "2026-11-29",
                "label": "yesterday",
                "billed": 163.25,
                "metered": 155.46,
                "subscription": 64.46,
                "by_verb": [{"verb": "task", "dollars": 118.0, "sessions": 15}],
            },
            {
                "day": "2026-11-30",
                "label": "today so far",
                "billed": None,
                "metered": 0.0,
                "subscription": 0.0,
            },
        ],
        "week": {"billed": 444.53, "metered": 346.05, "subscription": 191.09},
    }

    def _grouped(self, **extra):
        ctx = make_ctx(FakeRun())
        ctx.record("skill-size", "1 resident file(s) near", near=["curate 97.8%"])
        ctx.record("notifications", "42 dismissed", kind=startup.CHANGED)
        ctx.record("parked", "Session pending 0 (down 2)", kind=startup.CHANGED)
        ctx.record("prs", "30 terminal PR(s), 4 open")
        ctx.record("cli", "step crashed: RuntimeError: brew wedged", False)
        ctx.record("local-cost", "legend", days=["x"], table=self.TABLE)
        ctx.record("fleet-cost", "0 flagged", drift="drift: no settled day past 15%")
        return {
            "ran_at": "2026-11-30T15:12:00+00:00",
            "armed": True,
            "steps": ctx.steps,
            **extra,
        }

    def test_each_kind_lands_in_its_own_block_in_order(self):
        text = render(self._grouped())
        order = [
            text.index(h)
            for h in ("NEEDS A LOOK (2)", "DONE (2)", "COST (", "CLEAN (1)")
        ]
        self.assertEqual(order, sorted(order))
        look = text.split("NEEDS A LOOK (2)\n")[1].split("\n\n")[0]
        # A finding, then the crashed step with its exception line.
        self.assertIn("skill-size  1 resident file(s) near", look)
        self.assertIn("      curate 97.8%", look)
        self.assertIn(
            "cli         step crashed: RuntimeError: brew wedged (failed)", look
        )
        done = text.split("DONE (2)\n")[1].split("\n\n")[0]
        self.assertIn("notifications  42 dismissed", done)
        # A clean step is one name in the roll call, its line kept for --json.
        self.assertTrue(text.endswith("CLEAN (1): prs"))
        self.assertNotIn("30 terminal", text)

    def test_zero_spend_days_collapse_into_one_range_row(self):
        block = render(self._grouped()).split("\nCOST (")[1].split("\n\n")[0]
        rows = block.splitlines()
        self.assertTrue(
            rows[0].startswith("local days, PST; billed through 11-29 19:00")
        )
        self.assertEqual(
            rows[2].split(), ["Mon", "11-23", "$281.28", "$190.59", "$126.63"]
        )
        self.assertEqual(rows[3].split(), ["11-25", "to", "27", "—", "—", "—"])
        self.assertEqual(rows[4].split()[0], "yesterday")
        # A named day keeps its own row at zero spend, never folded into a range.
        self.assertEqual(
            rows[5].split(), ["today", "so", "far", "n/a", "$0.00", "$0.00"]
        )
        self.assertEqual(rows[-1].split()[:2], ["7", "days"])
        # The note and the drift line follow the table, set off by a blank line.
        tail = render(self._grouped()).split("\nCOST (")[1].split("\n\n")[1]
        self.assertEqual(
            tail.splitlines(),
            [
                f"  {startup.SUBSCRIPTION_NOTE}",
                "  Drift: no settled day past 15%",
            ],
        )

    def test_the_sessions_table_stars_the_subscription_and_totals(self):
        def s(sid, role, model, substrate="bedrock", cost=1.0, kind=None):
            return {
                "session_id": sid,
                "role": role,
                "kind": kind,
                "model": model,
                "substrate": substrate,
                "turns": 10,
                "window_dollars": cost,
            }

        day = [
            s("a", "task", "claude-opus-5-5", kind="claude"),
            s("b", "architect", "claude-fable-5-2"),
            s("c", "architect", "claude-fable-5-2", "anthropic", 2.0),
            s("d", None, None, cost=0.5),
        ]
        week = [*day, s("e", "task", "claude-opus-5-5", kind="product", cost=4.0)]
        sessions = {"date": "11-29", "day": day, "week": week}
        step = {"step": "local-cost", "table": self.TABLE, "sessions": sessions}
        lines = startup.cost_lines([step], False)
        at = next(i for i, line in enumerate(lines) if line.startswith("Sessions"))
        end = lines.index("", at)
        # The Claude share table follows the Sessions table, after a blank line.
        self.assertTrue(lines[end + 1].startswith("Claude share"))
        self.assertEqual(lines[end + 2].split()[:2], ["Role", "Sessions"])
        lines = lines[:end]
        table = [line.split() for line in lines[at + 1 :]]
        self.assertEqual(table[0][:2], ["Role", "Model"])
        rows = {" ".join(r[:3]): r for r in table[1:-1]}
        self.assertIn("Architect fable* 1", rows)
        self.assertIn("Architect fable 1", rows)
        self.assertIn("Claude task opus", rows)
        self.assertIn("Product task opus", rows)
        self.assertEqual(table[-2][:3], ["Total", "4", "40"])
        self.assertEqual(table[-2][-2:], ["5", "$8.50"])
        # Unattributed prints last among the rows, with no model.
        self.assertEqual(table[-3][0], "unattributed")
        self.assertEqual(lines[-1], f"  {startup.digest_tables.STAR_NOTE}")
        doc = startup.cost_lines([step], True)
        self.assertTrue(any(line.startswith("- Total") for line in doc))
        # The share table's title and heads stay plain; each row is one item.
        at = next(i for i, line in enumerate(doc) if line.startswith("Claude share"))
        self.assertEqual(doc[at + 1].split()[:2], ["Role", "Sessions"])
        self.assertTrue(doc[at + 2].startswith("- task"))
        self.assertTrue(any(line.startswith("- All roles") for line in doc))
        # No starred row, no footnote.
        sessions["day"] = sessions["week"] = day[:2]
        plain = startup.cost_lines([step], False)
        self.assertNotIn(startup.digest_tables.STAR_NOTE, "\n".join(plain))

    def test_stored_sessions_reads_yesterday_and_the_complete_days(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            directory = base / startup.session_digest.DIGEST_DIR
            directory.mkdir(parents=True)
            for date, sid in (
                ("2026-11-29", "y"),
                ("2026-11-27", "w"),
                ("2026-11-30", "t"),
            ):
                twin = {"sessions": [{"session_id": sid, "role": "curate", "turns": 5}]}
                (directory / f"digest-{date}.json").write_text(json.dumps(twin))
            found = startup.stored_sessions(base, self.TABLE)
            self.assertEqual(found["date"], "11-29")
            self.assertEqual([s["session_id"] for s in found["day"]], ["y"])
            # Today's digest is not a complete day, so it stays out.
            self.assertEqual(sorted(s["session_id"] for s in found["week"]), ["w", "y"])
            # Fewer digests than days say so in the week's heading.
            self.assertRegex(found["week_label"], r"^7 days \(2 of \d+\)$")
            # A digest whose sessions value is null counts as read, empty.
            (directory / "digest-2026-11-23.json").write_text('{"sessions": null}')
            (directory / "digest-2026-11-24.json").write_text("[1]")
            again = startup.stored_sessions(base, self.TABLE)
            self.assertEqual(sorted(s["session_id"] for s in again["week"]), ["w", "y"])
            self.assertIsNone(startup.stored_sessions(base / "none", self.TABLE))

    def test_a_cycled_daily_role_counts_as_one_session(self):
        # The 29th's curator run has two cycles; the 28th's one reaches into
        # the 29th; the 26th's has records in two days' digests.
        def s(date, cycle, turns, cost):
            return {
                "session_id": startup.resolve_session.daily_session_id(
                    "curate", date, cycle
                ),
                "role": "curate",
                "model": "claude-fable-5-2",
                "substrate": "bedrock",
                "turns": turns,
                "window_dollars": cost,
            }

        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            directory = base / startup.session_digest.DIGEST_DIR
            directory.mkdir(parents=True)
            for day, sessions in (
                ("2026-11-26", [s("20261126", 0, 5, 0.5)]),
                ("2026-11-27", [s("20261126", 1, 1, 1.0)]),
                (
                    "2026-11-29",
                    [s("20261129", 0, 10, 2.0), s("20261129", 1, 20, 3.0)]
                    + [s("20261128", 5, 30, 4.0)],
                ),
            ):
                twin = {"sessions": sessions}
                (directory / f"digest-{day}.json").write_text(json.dumps(twin))
            found = startup.stored_sessions(base, self.TABLE)
        lines = startup.session_lines(found, False)
        total = next(line for line in lines if line.lstrip().startswith("Total"))
        # Two runs on the day (the 29th's and the 28th's), three in the week.
        self.assertEqual(total.split()[1:], ["2", "60", "$9.00", "3", "$10.50"])
        day = [r for r in found["day"] if r["run"] == "curate-20261129"]
        merged = startup.digest_tables._by_session(day)
        self.assertEqual(len(merged), 1)
        self.assertEqual((merged[0]["turns"], merged[0]["window_dollars"]), (30, 5.0))

    def test_each_tier_prints_its_model_and_status(self):
        configured = {
            "advisor": "claude-fable-5-2",
            "executor": "claude-opus-5-5",
            "helper": "claude-sonnet-5-5",
            "background": "claude-haiku-5-5",
        }
        report = {"failures": [], "proposals": [], "not_enabled": []}
        current = startup.tier_rows(configured, report)
        self.assertEqual([r["status"] for r in current], ["current"] * 4)
        step = {"step": "models", "tiers": current}
        printed = startup.model_lines([step], False)
        self.assertEqual("\n".join(printed).count("current"), 4)
        proposal = {"tier": "executor", "to": "claude-opus-5-6"}
        rows = startup.tier_rows(configured, {**report, "proposals": [proposal]})
        for doc in (False, True):
            step = {"step": "models", "tiers": rows}
            text = "\n".join(startup.model_lines([step], doc))
            self.assertIn("newer exists: claude-opus-5-6", text)
            self.assertEqual(text.count("current"), 3)
            for tier, model in configured.items():
                self.assertIn(tier, text)
                self.assertIn(model, text)
        proof = {"uncallable": [{"tier": "advisor"}], "unproven": [{"tier": "helper"}]}
        self.assertEqual(
            [r["status"] for r in startup.tier_rows(configured, proof)],
            [
                "current, not callable",
                "current",
                "current, not proven callable",
                "current",
            ],
        )
        other = startup.tier_rows({"advisor": "opus", "helper": "x"}, None)
        self.assertEqual(
            [r["status"] for r in other],
            ["not checked", "unset", "not checked", "unset"],
        )

    def test_the_models_step_feeds_the_block_in_both_reports(self):
        data = {
            "line": "l",
            "failures": [],
            "uncallable": [],
            "unproven": [],
            "proposals": [],
            "global": [],
            "not_enabled": [],
        }
        ids = mock.patch.object(
            startup.models_check,
            "configured_ids",
            return_value={"advisor": "claude-fable-5-2"},
        )
        for aws, found, status in (
            (None, data, "current"),
            (None, None, "not checked"),
            ("no login", data, "not checked"),
        ):
            ctx = make_ctx(FakeRun())
            ctx.data["auth"] = {"aws": aws}

            def tool(ctx, step, *args, found=found, **kwargs):
                if found is None:
                    ctx.record(step, "failed", False)
                return found

            with ids, mock.patch.object(startup, "_json_tool", tool):
                startup.step_models(ctx)
            self.assertEqual(ctx.steps[-1]["tiers"][0]["status"], status)
        result = {
            "ran_at": "2026-11-30T15:12:00+00:00",
            "armed": True,
            "steps": ctx.steps,
        }
        self.assertIn("\nMODELS\n", render(result))
        self.assertIn("claude-fable-5-2", startup.render_brief(result))
        with mock.patch.object(
            startup.models_check,
            "configured_ids",
            side_effect=startup.dev_config.DevConfigError("bad file"),
        ):
            rows = startup.tier_rows(startup._configured_models(), data)
        self.assertEqual({r["status"] for r in rows}, {"config unreadable"})

    def _digests(self, base, dates):
        directory = base / startup.session_digest.DIGEST_DIR
        directory.mkdir(parents=True)
        for date in dates:
            twin = {"sessions": [{"session_id": date, "role": "task", "turns": 5}]}
            (directory / f"digest-{date}.json").write_text(json.dumps(twin))

    def test_a_gap_after_the_last_dev_day_leaves_no_blank_column(self):
        # TABLE's yesterday is 11-29; sessions only on 11-23 and 11-27.
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            self._digests(base, ("2026-11-23", "2026-11-27"))
            found = startup.stored_sessions(base, self.TABLE)
            self.assertEqual(found["dev_day"], "2026-11-27")
            self.assertEqual(found["date"], "11-27")
            self.assertEqual([s["session_id"] for s in found["day"]], ["2026-11-27"])
            step = {"step": "local-cost", "table": self.TABLE, "sessions": found}
            lines = startup.cost_lines([step], False)
            title = next(line for line in lines if line.startswith("Sessions"))
            self.assertIn("11-27", title)
            share = next((ln for ln in lines if ln.startswith("Claude share")), "")
            self.assertIn("11-27", share)
            rows = [line.split() for line in lines]
            # The day with sessions is its own labelled row, though it spent
            # nothing, and its dated row is not printed a second time.
            self.assertIn(["last", "dev", "session", "11-27"], [r[:4] for r in rows])
            self.assertNotIn(["Fri", "11-27"], [r[:2] for r in rows])

    def test_yesterday_with_sessions_is_the_last_dev_session_row(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            self._digests(base, ("2026-11-27", "2026-11-29"))
            found = startup.stored_sessions(base, self.TABLE)
            self.assertEqual(found["dev_day"], "2026-11-29")
            rows = startup.cost_rows(self.TABLE, found["dev_day"])
            labels = [r[0] for r in rows]
            self.assertIn("last dev session 11-29", labels)
            self.assertNotIn("yesterday", " ".join(labels))
            # The row carries that day's own figures, once.
            row = next(r for r in rows if r[0].startswith("last dev"))
            self.assertEqual(row[1][0], "$163.25")
            self.assertEqual(sum(label.endswith("11-29") for label in labels), 1)

    def test_the_drift_line_names_the_last_dev_day(self):
        days = [
            ("2026-11-27", {"reconcile": {"drift": 0.01}}),
            ("2026-11-29", {"reconcile": {"drift": 0.02}}),
        ]
        line = startup.drift_line({"tolerance": 0.15}, days, [], "2026-11-27")
        self.assertIn("(11-27 at", line)
        # A last dev day the reconcile does not hold falls back to the newest.
        line = startup.drift_line({"tolerance": 0.15}, days, [], "2026-11-20")
        self.assertIn("(11-29 at", line)

    def test_tick_labels_are_the_row_name_without_the_item_number(self):
        items = [
            {"id": 6, "row": "purge"},
            {"id": 8, "row": "disk"},
            {"id": 10, "row": "disk"},
            {"id": 9, "row": "disk"},
        ]
        got = startup.tick_labels(items)
        self.assertEqual([g["id"] for g in got], [6, 8, 10, 9])
        self.assertEqual(
            [g["label"] for g in got],
            ["purge", "disk (1 of 3)", "disk (2 of 3)", "disk (3 of 3)"],
        )
        self.assertFalse(any(ch.isdigit() for ch in got[0]["label"]))

    def test_no_session_in_the_window_says_so_in_one_line(self):
        step = {"step": "local-cost", "table": self.TABLE, "sessions": None}
        lines = startup.cost_lines([step], False)
        self.assertIn("  Sessions: none recorded in the last 7 days", lines)

    def test_no_rendered_line_passes_the_column_cap(self):
        """Long values in every block — a step line, its parts, a list item, a
        by-verb list, a pre-launch note — fit 100 columns in both copies."""
        path = "/Users/someone/repos/dropset/.claude/worktrees/" + "x" * 120
        table = json.loads(json.dumps(self.TABLE))
        table["days"][4]["by_verb"] = [
            {"verb": f"Task/Bedrock-{'v' * 90}", "dollars": 9.0, "sessions": 1},
            {"verb": "task", "dollars": 1.0, "sessions": 1},
        ]
        ctx = make_ctx(FakeRun())
        ctx.record(
            "deps",
            "3 advisories (1 critical, 2 high)",
            parts=[
                "stale ignores: " + ", ".join(f"RUSTSEC-2099-{n:04}" for n in range(12))
            ],
            findings=["x"],
        )
        ctx.record(
            "digest",
            "3 session(s)",
            kind=startup.CHANGED,
            parts=["Bedrock $30.00", path],
        )
        ctx.record(
            "prune",
            "word " * 40,
            kind=startup.CHANGED,
            held=[f"{path}: held: not yet digested"],
        )
        ctx.record("local-cost", "legend", days=["x"], table=table)
        result = {
            "ran_at": "2026-11-30T15:12:00+00:00",
            "armed": True,
            "steps": ctx.steps,
        }
        for doc in (False, True):
            text = render(result, cap=10**6, doc=doc, notes=["note " * 30])
            # Past the cap only as one unbroken word: the path, kept whole.
            wide = [line for line in text.splitlines() if line_width.over(line)]
            self.assertEqual(wide, [], text)
            self.assertEqual(text.count(path), 2)
            # The parts list under its head in this copy's own form.
            lead = "  - " if doc else "      "
            self.assertIn(f"{lead}Bedrock $30.00\n", text)
            self.assertIn("RUSTSEC-2099-0011", text)

    def test_the_cap_cuts_clean_first_and_keeps_needs_a_look(self):
        result = self._grouped()
        full = render(result)
        capped = render(result, cap=len(full) - 1)
        self.assertNotIn("CLEAN (", capped)
        self.assertIn("NEEDS A LOOK (2)", capped)
        self.assertTrue(capped.endswith("(report truncated at the cap)"))

    def test_the_document_copy_takes_the_same_grouping_as_bullets(self):
        text = render(self._grouped(), doc=True)
        self.assertIn(
            "NEEDS A LOOK (2)\n- skill-size: 1 resident file(s) near\n  - curate", text
        )
        # One line per day, since Linear collapses the alignment; no fence.
        self.assertIn(
            "- Mon 11-23: billed $281.28, metered $190.59, subscription $126.63", text
        )
        self.assertIn("- 11-25 to 27: billed —, metered —, subscription —", text)
        self.assertNotIn("```", text)
        self.assertNotIn("  day  ", text)

    def test_notes_sit_above_the_first_block(self):
        text = render(self._grouped(), notes=["disk: 61% used"])
        lines = text.splitlines()
        self.assertTrue(lines[0].startswith("Startup 11-30 "))
        self.assertEqual(lines[2], "disk: 61% used")
        self.assertEqual(lines[4], "NEEDS A LOOK (2)")

    def test_a_record_with_no_kind_reads_by_the_record_rule(self):
        # A step that names no kind: a finding list is attention, else clean.
        self.assertEqual(
            startup.step_kind({"ok": True, "flags": ["x"]}), startup.ATTENTION
        )
        self.assertEqual(startup.step_kind({"ok": True, "held": ["x"]}), startup.CLEAN)
        self.assertEqual(
            startup.step_kind({"ok": False, "kind": "clean"}), startup.ATTENTION
        )

    def test_splice_appends_with_its_end_line_when_absent(self):
        out = splice_section("# Planning\n\nintro\n", "Startup", "new", end="End.")
        self.assertTrue(out.endswith("## Startup\n\nnew\n\nEnd.\n"))
        self.assertIn("intro", out)

    def test_splice_keeps_text_appended_below_the_report(self):
        # A note another session appended after the report, with no level-2
        # heading of its own, used to be swallowed by the next run.
        doc = (
            "# Planning\n\nintro\n\n## Startup\n\nold\n\nEnd.\n\n"
            "a later note\n\n### a deeper heading\n\nmore\n"
        )
        out = splice_section(doc, "Startup", "new", end="End.")
        self.assertNotIn("old", out)
        self.assertIn("## Startup\n\nnew\n\nEnd.\n\na later note", out)
        self.assertIn("### a deeper heading\n\nmore", out)

    def test_splice_is_idempotent_and_tolerates_a_rewritten_heading(self):
        once = splice_section(
            "# Planning\n", "Startup report — latest", "a", end="End."
        )
        # A stored copy may escape or swap the dash; it must still match.
        stored = once.replace("—", "\\-")
        twice = splice_section(stored, "Startup report — latest", "b", end="End.")
        self.assertEqual(twice.count("## Startup report"), 1)
        self.assertIn("b\n\nEnd.", twice)
        self.assertNotIn("\na\n", twice)

    def test_splice_refuses_a_missing_end_line_or_a_repeated_heading(self):
        with self.assertRaises(SpliceError):
            splice_section(
                "## Startup\n\nold\n\n## Next\n", "Startup", "new", end="End."
            )
        with self.assertRaises(SpliceError):
            splice_section(
                "## Startup\n\nEnd.\n\n## Startup\n", "Startup", "x", end="End."
            )

    def test_a_lost_end_line_refuses_rather_than_reaching_past_the_next_section(self):
        doc = "## Startup\n\nold\n\n## Next\n\nkeep\n\nquoting End. in a note\nEnd.\n"
        with self.assertRaises(SpliceError):
            splice_section(doc, "Startup", "new", end="End.")

    def test_an_item_that_reads_like_the_end_line_does_not_end_the_section(self):
        body = "- step: x\n  - End of startup report"
        once = splice_section("# Planning\n", "Startup", body, end=REPORT_END)
        twice = splice_section(once, "Startup", "- step: y", end=REPORT_END)
        self.assertEqual(twice.count(REPORT_END), 1)
        self.assertNotIn("step: x", twice)

    def test_a_level_one_heading_is_not_taken_as_the_report(self):
        doc = "# Startup\n\nthe whole plan\n\n## Next\n\nkeep\n"
        out = splice_section(doc, "Startup", "new", end="End.")
        self.assertIn("the whole plan", out)
        self.assertIn("## Next\n\nkeep", out)

    def test_render_collapses_multi_line_items(self):
        result = {
            "ran_at": "t",
            "armed": False,
            "steps": [
                {"step": "prune", "ok": True, "line": "x", "skipped": ["a\n## Next\nb"]}
            ],
        }
        self.assertNotIn("\n## Next", render(result))

    def test_ran_today_reads_the_local_stamp(self):
        now = datetime(2026, 10, 8, 12, tzinfo=timezone.utc)
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "stamp.json"
            self.assertFalse(ran_today(path, now)["ran_today"])
            path.write_text(json.dumps({"last_run": now.isoformat()}))
            self.assertTrue(ran_today(path, now)["ran_today"])
            old = now - timedelta(days=2)
            path.write_text(json.dumps({"last_run": old.isoformat()}))
            self.assertFalse(ran_today(path, now)["ran_today"])

    def test_the_fold_stamp_reads_back_as_the_schedulers_line(self):
        # Local noon, so `ran` half an hour earlier is the same local day in
        # every zone the suite runs in.
        now = datetime(2026, 10, 8, 12).astimezone()
        with tempfile.TemporaryDirectory() as d:
            base = Path(d)
            (base / ".claude").mkdir()
            path = startup.fold_stamp_path(base)
            self.assertEqual(startup.fold_today(path, now), "no fold today")
            ran = now - timedelta(minutes=30)
            startup.write_fold_stamp(base, ran, 3, 0)
            self.assertEqual(
                startup.fold_today(path, now),
                f"fold ran at {ran.astimezone():%H:%M}, 3 batches",
            )
            startup.write_fold_stamp(base, ran, 2, 1)
            self.assertTrue(
                startup.fold_today(path, now).endswith(", 1 folded into open issues")
            )

    def test_a_stale_or_broken_fold_stamp_reads_as_no_fold(self):
        now = datetime(2026, 10, 8, 12, tzinfo=timezone.utc)
        with tempfile.TemporaryDirectory() as d:
            base = Path(d)
            (base / ".claude").mkdir()
            path = startup.fold_stamp_path(base)
            startup.write_fold_stamp(base, now - timedelta(days=2), 3, 0)
            self.assertEqual(startup.fold_today(path, now), "no fold today")
            path.write_text("not json")
            self.assertEqual(startup.fold_today(path, now), "no fold today")


class FakeRun:
    """Answers each external command; records every call."""

    OPEN = [{"number": 13, "headRefName": "eng-13", "state": "OPEN"}]

    def __init__(
        self,
        notifications=(),
        prune_out=None,
        open_prs=None,
        closed_fails=False,
        refresh_due=False,
        metrics_out=None,
        dismiss_out=None,
    ):
        self.calls = []
        # Settled threads the dismissal tool answers for; it does its own reads.
        self.notifications = list(notifications)
        self.dismiss_out = dismiss_out
        self.open_prs = self.OPEN if open_prs is None else open_prs
        self.closed_fails = closed_fails
        self.refresh_due = refresh_due
        self.metrics_out = metrics_out
        self.modules_out = {"dropped": [], "held": [], "linked": [], "failed": []}
        self.prune_out = prune_out or {
            "removed": [],
            "branches_removed": [],
            "skipped": [],
            "dry_run": True,
        }

    def __call__(self, cmd, timeout, cwd=None):
        self.calls.append(cmd)
        if cmd[:2] == ["git", "worktree"]:
            return 0, PORCELAIN, ""
        if cmd[:2] == ["git", "rev-parse"]:
            return 0, BASE + "\n", ""
        if cmd[:2] == ["git", "for-each-ref"]:
            return 0, "main\neng-10\neng-11\neng-12\n", ""
        if cmd[:2] == ["git", "pull"]:
            return 0, "Already up to date.\n", ""
        if cmd[0] == "brew":
            return 0, "", ""
        if cmd[:3] == ["gh", "pr", "list"]:
            if "closed" in cmd and self.closed_fails:
                return 1, "", "HTTP 502"
            if "closed" in cmd:
                return (
                    0,
                    json.dumps(
                        [
                            {"number": 10, "headRefName": "eng-10", "state": "MERGED"},
                            {"number": 11, "headRefName": "eng-11", "state": "MERGED"},
                            {"number": 12, "headRefName": "eng-12", "state": "CLOSED"},
                        ]
                    ),
                    "",
                )
            return 0, json.dumps(self.open_prs), ""
        tool = Path(cmd[1]).name if len(cmd) > 1 else ""
        if tool == "pr_notifications.py":
            if self.dismiss_out is not None:
                return self.dismiss_out
            n = len(self.notifications)
            applied = "--apply" in cmd
            summary = (
                f"dismissed {n} notification(s)"
                if applied
                else f"would dismiss {n} notification(s)"
            )
            return (
                0,
                json.dumps({"summary": summary, "failed": [], "notice": None}),
                "",
            )
        if tool == "prune_worktrees.py" and "--drop-node-modules" in cmd:
            return 0, json.dumps(self.modules_out), ""
        if tool == "prune_worktrees.py":
            return 0, json.dumps(self.prune_out), ""
        if tool == "allowlist.py" and "refresh-due" in cmd:
            return 0, json.dumps({"due": self.refresh_due, "reason": "r"}), ""
        if tool == "allowlist.py" and "refresh-record" in cmd:
            return 0, "{}", ""
        if tool == "session_metrics.py" and self.metrics_out is not None:
            return 0, json.dumps(self.metrics_out), ""
        if tool == "memory_scan_gate.py":
            return 0, json.dumps({"scan": False, "reason": "unchanged"}), ""
        if tool == "mcp_audit.py":
            return 0, json.dumps({"found": []}), ""
        return 1, "", "unexpected"


PARKED = {
    "Session pending": 2,
    "Curator pending": 1,
}


def planning_fixture(direction=100, fleet=200):
    """A Planning document whose two top-level sections hold ``direction`` and
    ``fleet`` characters, a nested heading inside the second."""

    def body(heading, size, extra=""):
        head = f"# {heading}\n{extra}"
        return head + "x" * (size - len(head) - 1) + "\n"

    return (
        "Preamble line\n"
        + body("Current direction and checkpoints", direction)
        + (body("Fleet state", fleet, "## Nested report\n"))
    )


def make_ctx(run, armed=False, lookup=None, parked=None, dismiss=False, planning=None):
    ctx = Ctx(
        base=Path(BASE),
        armed=armed,
        dismiss=dismiss,
        now=datetime(2026, 10, 8, tzinfo=timezone.utc),
        run=run,
        lookup=lookup
        or (lambda nums: {10: "completed", 11: "started", 12: "canceled"}),
        parked=parked or (lambda: dict(PARKED)),
        planning=planning or planning_fixture,
    )
    from prune_worktrees import parse_worktrees

    ctx.data["trees"] = parse_worktrees(PORCELAIN)
    # No transcripts and no memory store: the real Claude home is never read.
    ctx.projects = Path("/nonexistent-claude-projects")
    # Nor the real cargo home's target root.
    ctx.cargo_env = {"CARGO_HOME": "/nonexistent-cargo-home"}
    # Nor the real user-level settings.
    ctx.user_settings = Path("/nonexistent-user-settings.json")
    # The true-up record goes to a scratch directory, never the fake base.
    ctx.true_up_path = Path(tempfile.mkdtemp(dir=_SCRATCH.name)) / "true-up.jsonl"
    return ctx


_SCRATCH = tempfile.TemporaryDirectory(prefix="test-startup-")


def tearDownModule():
    _SCRATCH.cleanup()


def tool_calls(run, name, modules=False):
    """The calls to a tool; the idle node_modules pass is its own call, left
    out unless ``modules``."""
    return [
        c
        for c in run.calls
        if len(c) > 1
        and Path(c[1]).name == name
        and (modules or "--drop-node-modules" not in c)
    ]


class PassTests(unittest.TestCase):
    def test_check_base_refuses_a_worktree(self):
        def run(cmd, timeout, cwd=None):
            if cmd[:2] == ["git", "rev-parse"]:
                return 0, f"{BASE}/.claude/worktrees/eng-10\n", ""
            return 0, PORCELAIN, ""

        base, _, why = check_base(run, "/x")
        self.assertIsNone(base)
        self.assertIn("not a worktree", why)

    def test_disarmed_pass_dry_runs_the_eligible_set_only(self):
        run = FakeRun(notifications=[("t10", 10), ("t11", 11)])
        ctx = make_ctx(run)
        run_pass(ctx)
        self.assertEqual(ctx.data["eligible"], {"eng-10", "eng-12"})
        prune_call = tool_calls(run, "prune_worktrees.py")[0]
        self.assertIn("--dry-run", prune_call)
        # The eligible set goes as closed names, not merged ones.
        self.assertIn("--closed-file", prune_call)
        self.assertNotIn("--merged-file", prune_call)
        dismiss = tool_calls(run, "pr_notifications.py")[0]
        self.assertEqual(dismiss[2:], ["dismiss", "--all"])
        line = next(s for s in ctx.steps if s["step"] == "notifications")["line"]
        self.assertEqual(line, "would dismiss 2 notification(s)")

    def test_nothing_arms_the_daily_pass_and_it_removes_nothing_unasked(self):
        # The prune and the private-dir wipe both stay dry; the prune's
        # would-remove set makes no item (the auditor's own apply takes it).
        removed = {
            "removed": [
                {"path": f"{BASE}/.claude/worktrees/eng-10", "branch": "eng-10"}
            ],
            "branches_removed": ["eng-12"],
            "skipped": [],
            "dry_run": True,
        }
        run = FakeRun(prune_out=removed)
        ctx = make_ctx(run)
        run_pass(ctx)
        self.assertFalse(ctx.armed)
        self.assertIn("--dry-run", tool_calls(run, "prune_worktrees.py")[0])
        for call in tool_calls(run, "cargo_lanes.py"):
            self.assertNotIn("--private-apply", call)
        step = next(s for s in ctx.steps if s["step"] == "prune")
        self.assertEqual(step["kind"], "attention")
        self.assertEqual(startup.auditor_items([step]), [])

    def test_the_dismissal_is_armed_on_its_own_flag_without_a_board_gate(self):
        # eng-11's issue is still started (In Review, say), but its PR merged:
        # the sweep is not narrowed by the board, and it applies even
        # though the prune stays a dry run.
        run = FakeRun(notifications=[("t10", 10), ("t11", 11)])
        ctx = make_ctx(run, dismiss=True)
        run_pass(ctx)
        self.assertIn("--dry-run", tool_calls(run, "prune_worktrees.py")[0])
        dismiss = tool_calls(run, "pr_notifications.py")[0]
        self.assertEqual(dismiss[2:], ["dismiss", "--all", "--apply"])
        step = next(s for s in ctx.steps if s["step"] == "notifications")
        self.assertEqual(step["line"], "dismissed 2 notification(s)")
        self.assertTrue(step["ok"])

    def test_a_failed_dismissal_is_a_failed_line(self):
        partial = (
            0,
            json.dumps(
                {"summary": "dismissed 1 notification(s), 1 failed", "failed": ["t"]}
            ),
            "",
        )
        notice = (
            0,
            json.dumps(
                {
                    "summary": "dismissed 0 notification(s); PR list failed (x)",
                    "failed": [],
                    "notice": "PR list failed (x)",
                }
            ),
            "",
        )
        ignore_only = (
            0,
            json.dumps(
                {
                    "summary": "dismissed 1 notification(s), unsubscribed 0, "
                    "1 call(s) failed",
                    "failed": [],
                    "unsubscribe_failed": ["t"],
                    "notice": None,
                }
            ),
            "",
        )
        for out, want in (
            (partial, "1 failed"),
            (notice, "PR list failed"),
            (ignore_only, "1 call(s) failed"),
            ((1, "", "gh: not logged in"), "dismissal tool failed: gh: not logged in"),
        ):
            ctx = make_ctx(FakeRun(dismiss_out=out), dismiss=True)
            run_pass(ctx, ("notifications",))
            step = ctx.steps[0]
            self.assertFalse(step["ok"])
            self.assertIn(want, step["line"])

    def test_the_prune_report_names_each_closed_names_ahead_count(self):
        out = {
            "removed": [],
            "branches_removed": ["eng-12"],
            "skipped": [],
            "ahead": {"eng-12": {"ahead": 3, "tip": "0123456789abcdef"}},
            "dry_run": True,
        }
        ctx = make_ctx(FakeRun(prune_out=out))
        run_pass(ctx, ("prs", "board", "prune"))
        step = next(s for s in ctx.steps if s["step"] == "prune")
        self.assertEqual(
            step["ahead"], ["eng-12: 3 ahead of origin/main, tip 0123456789ab"]
        )

    def test_the_prune_subset_runs_only_the_cleanup_steps(self):
        # What `startup.py prune` drives for a by-hand cleanup.
        run = FakeRun(notifications=[("t10", 10)])
        ctx = make_ctx(run)
        run_pass(ctx, startup.PRUNE_STEPS)
        self.assertEqual(
            [s["step"] for s in ctx.steps], ["prs", "board", "prune", "notifications"]
        )
        self.assertEqual(ctx.data["eligible"], {"eng-10", "eng-12"})

    def test_idle_node_modules_ride_one_fix_item_applied_only_when_armed(self):
        paths = [f"{BASE}/.claude/worktrees/eng-11/frontend/node_modules"]
        for armed in (False, True):
            run = FakeRun()
            run.modules_out = {**run.modules_out, "dropped": paths}
            ctx = make_ctx(run, armed=armed)
            run_pass(ctx, startup.PRUNE_STEPS)
            step = next(s for s in ctx.steps if s["step"] == "prune")
            calls = tool_calls(run, "prune_worktrees.py", modules=True)
            drop = [c for c in calls if "--drop-node-modules" in c]
            self.assertEqual(len(drop), 1)
            self.assertEqual("--dry-run" in drop[0], not armed)
            fixes = [i for i in startup.row_items(step) if i["kind"] == startup.FIX]
            # Disarmed: one `fix` whose command applies it; armed: dropped.
            self.assertEqual(len(fixes), 0 if armed else 1)
            if not armed:
                self.assertIn("--drop-node-modules", fixes[0]["command"])
                self.assertNotIn("--dry-run", fixes[0]["command"])

    def test_a_broken_node_modules_pass_needs_a_look_and_names_itself(self):
        for armed in (False, True):
            run = FakeRun()
            run.modules_out = {"unexpected": "shape"}
            ctx = make_ctx(run, armed=armed)
            run_pass(ctx, startup.PRUNE_STEPS)
            step = next(s for s in ctx.steps if s["step"] == "prune")
            self.assertEqual(startup.step_kind(step), startup.ATTENTION)
            texts = [i["text"] for i in startup.row_items(step)]
            self.assertTrue(any("node_modules drop" in t for t in texts), texts)

    def _held_pass(self, close: str | None, written: datetime | None):
        """One prune over eng-10 (a tree) and eng-12 (a stray branch), with
        eng-10's transcript written at ``written`` and the digest history's
        last close at ``close``; returns the closed names the pruner got and
        the prune step."""
        base_run = FakeRun()
        sent: list[list[str]] = []

        def run(cmd, timeout, cwd=None):
            if (
                len(cmd) > 1
                and Path(cmd[1]).name == "prune_worktrees.py"
                and "--drop-node-modules" not in cmd
            ):
                path = cmd[cmd.index("--closed-file") + 1]
                sent.append(Path(path).read_text().split())
            return base_run(cmd, timeout, cwd)

        with tempfile.TemporaryDirectory() as tmp:
            ctx = make_ctx(run)
            ctx.base = Path(tmp) / "base"
            ctx.projects = Path(tmp) / "projects"
            digests = ctx.base / startup.session_digest.DIGEST_DIR
            digests.mkdir(parents=True)
            if close is not None:
                entry = {"date": "2026-10-08", "since": "2026-10-07T00:00:00"}
                (digests / "history.jsonl").write_text(
                    json.dumps({**entry, "until": close}) + "\n"
                )
            tree = f"{BASE}/.claude/worktrees/eng-10"
            project = ctx.projects / prune_conversations.slugify(Path(tree))
            project.mkdir(parents=True)
            if written is not None:
                transcript = project / "s.jsonl"
                transcript.write_text("{}\n")
                os.utime(transcript, (written.timestamp(), written.timestamp()))
            run_pass(ctx, ("prs", "board", "prune"))
        return sent, next(s for s in ctx.steps if s["step"] == "prune")

    def test_a_tree_written_after_the_last_digest_close_is_held(self):
        written = datetime(2026, 10, 8, 9, tzinfo=timezone.utc)
        sent, step = self._held_pass("2026-10-08T08:00:00", written)
        self.assertEqual(sent, [["eng-12"]])
        self.assertEqual(step["held"], ["eng-10: held: not yet digested"])
        self.assertIn("1 held: not yet digested", step["line"])

    def test_a_transcript_written_at_the_close_is_held(self):
        written = datetime(2026, 10, 8, 8, tzinfo=timezone.utc)
        sent, _ = self._held_pass("2026-10-08T08:00:00", written)
        self.assertEqual(sent, [["eng-12"]])

    def test_the_held_names_reach_the_rendered_report(self):
        written = datetime(2026, 10, 8, 9, tzinfo=timezone.utc)
        _, step = self._held_pass("2026-10-08T08:00:00", written)
        text = render({"ran_at": "t", "armed": True, "steps": [step]})
        # A deferral this run made, so named under DONE with its list.
        self.assertIn("DONE (1)\n  prune  ", text)
        self.assertIn("\n      eng-10: held: not yet digested", text)

    def _tree_project(self, tmp: str, suffix: str = "") -> Path:
        tree = f"{BASE}/.claude/worktrees/eng-10"
        project = Path(tmp) / (prune_conversations.slugify(Path(tree)) + suffix)
        project.mkdir(parents=True)
        return project

    def _prune_with_projects(self, tmp: str) -> list[str]:
        ctx = make_ctx(FakeRun())
        ctx.base = Path(tmp) / "base"
        ctx.projects = Path(tmp)
        ctx.data["eligible"] = {"eng-10"}
        ctx.data["local_traces"] = {"eng-10"}
        return startup.undigested(ctx, ["eng-10"])

    def test_a_session_started_in_a_tree_subdirectory_holds_it(self):
        with tempfile.TemporaryDirectory() as tmp:
            (self._tree_project(tmp, "-frontend") / "s.jsonl").write_text("{}\n")
            self.assertEqual(self._prune_with_projects(tmp), ["eng-10"])

    def test_a_sibling_trees_project_does_not_hold_it(self):
        with tempfile.TemporaryDirectory() as tmp:
            (self._tree_project(tmp, "0") / "s.jsonl").write_text("{}\n")
            self.assertEqual(self._prune_with_projects(tmp), [])

    def test_an_unreadable_transcript_holds_the_tree(self):
        # A dangling link: the glob lists it, the stat fails. Fail closed.
        with tempfile.TemporaryDirectory() as tmp:
            project = self._tree_project(tmp)
            (project / "s.jsonl").symlink_to(project / "gone.jsonl")
            self.assertEqual(self._prune_with_projects(tmp), ["eng-10"])

    def test_a_projects_root_that_cannot_be_listed_holds_every_tree(self):
        with tempfile.TemporaryDirectory() as tmp:
            # A file where the root should be: it exists but cannot be listed.
            root = Path(tmp) / "projects"
            root.write_text("")
            ctx = make_ctx(FakeRun())
            ctx.projects = root
            self.assertEqual(startup.undigested(ctx, ["eng-10"]), ["eng-10"])

    def test_a_tree_digested_before_the_close_goes(self):
        written = datetime(2026, 10, 8, 7, tzinfo=timezone.utc)
        sent, step = self._held_pass("2026-10-08T08:00:00", written)
        self.assertEqual(sent, [["eng-10", "eng-12"]])
        self.assertEqual(step["held"], [])

    def test_no_digest_yet_holds_every_tree_with_a_transcript(self):
        written = datetime(2026, 10, 1, tzinfo=timezone.utc)
        sent, step = self._held_pass(None, written)
        self.assertEqual(sent, [["eng-12"]])
        # A tree with no transcript at all has no session to wait on.
        sent, _ = self._held_pass(None, None)
        self.assertEqual(sent, [["eng-10", "eng-12"]])

    def test_a_held_only_set_calls_no_pruner(self):
        def lookup(nums):
            return {10: "completed", 11: "started", 12: "started"}

        written = datetime(2026, 10, 8, 9, tzinfo=timezone.utc)
        base_run = FakeRun()
        with tempfile.TemporaryDirectory() as tmp:
            ctx = make_ctx(base_run, lookup=lookup)
            ctx.projects = Path(tmp)
            tree = f"{BASE}/.claude/worktrees/eng-10"
            project = Path(tmp) / prune_conversations.slugify(Path(tree))
            project.mkdir(parents=True)
            transcript = project / "s.jsonl"
            transcript.write_text("{}\n")
            os.utime(transcript, (written.timestamp(), written.timestamp()))
            run_pass(ctx, ("prs", "board", "prune"))
        self.assertEqual(tool_calls(base_run, "prune_worktrees.py"), [])
        step = next(s for s in ctx.steps if s["step"] == "prune")
        self.assertEqual(
            step["line"], "no worktree or branch to clean; 1 held: not yet digested"
        )

    def test_every_prune_step_names_a_real_step(self):
        # `run_pass(only=...)` skips unknown names silently, so a rename in
        # STEPS would quietly drop a cleanup step from `startup.py prune`.
        self.assertLessEqual(set(startup.PRUNE_STEPS), {n for n, _ in startup.STEPS})

    def test_every_step_has_a_progress_label(self):
        self.assertEqual(set(startup.STEP_LABELS), {n for n, _ in startup.STEPS})

    def test_linear_unreachable_cleans_nothing(self):
        def down(nums):
            raise RuntimeError("connection refused")

        run = FakeRun(notifications=[("t10", 10)])
        ctx = make_ctx(run, armed=True, lookup=down)
        run_pass(ctx)
        self.assertEqual(ctx.data["eligible"], set())
        self.assertEqual(tool_calls(run, "prune_worktrees.py"), [])
        self.assertFalse(any(c[:3] == ["gh", "api", "-X"] for c in run.calls))
        board = next(s for s in ctx.steps if s["step"] == "board")
        self.assertFalse(board["ok"])
        self.assertIn("cleaned nothing", board["line"])

    def test_a_crashing_step_does_not_stop_later_ones(self):
        run = FakeRun()
        # A malformed lookup answer breaks the board step outside its own guard.
        ctx = make_ctx(run, lookup=lambda nums: 42)
        run_pass(ctx)
        board = next(s for s in ctx.steps if s["step"] == "board")
        self.assertIn("step crashed", board["line"])
        names = [s["step"] for s in ctx.steps]
        self.assertIn("purge", names)
        self.assertIn("memory", names)

    def _parked_step(self, previous=None, parked=None):
        ctx = make_ctx(FakeRun(), parked=parked)
        ctx.data["previous_parked"] = previous
        result = run_pass(ctx)
        return next(s for s in ctx.steps if s["step"] == "parked"), result

    def test_parked_counts_carry_their_direction_since_the_previous_stamp(self):
        step, result = self._parked_step(
            previous={"Retired pool": 2, "Session pending": 1, "Curator pending": 1}
        )
        # Two pools: a retired key in the previous stamp is never counted.
        self.assertEqual(
            step["line"],
            "Session pending 2 (up 1); Curator pending 1 (unchanged)",
        )
        self.assertEqual(result["parked"], PARKED)
        # Shown under DONE whatever the direction, unchanged included.
        self.assertEqual(step["kind"], startup.CHANGED)
        same = {"Session pending": 2, "Curator pending": 1}
        step, result = self._parked_step(previous=same)
        done = render(result).split("DONE (")[1].split("\n\n")[0]
        self.assertRegex(done, r"parked +Session pending 2 \(unchanged\)")

    def test_the_first_pass_has_no_previous_count(self):
        step, _ = self._parked_step()
        self.assertIn("Session pending 2 (no previous count)", step["line"])

    def test_orphan_lines_name_each_row_without_a_live_plan_session(self):
        def row(number, parent=None, milestone="Session pending"):
            return {
                "number": number,
                "projectMilestone": {"name": milestone},
                "parent": parent,
            }

        live = {"number": 10, "state": {"name": "In Progress"}}
        done = {"number": 11, "state": {"name": "In Review"}}
        lines = startup.orphan_lines(
            [
                row(5, live),
                row(7, done),
                row(6),
                row(8, live, milestone="Curator pending"),
            ]
        )
        self.assertEqual(
            lines,
            [
                "ENG-6: orphaned in Session pending, no governing issue",
                "ENG-7: orphaned in Session pending, its plan session's issue "
                "ENG-11 is In Review",
            ],
        )

    def test_the_parked_step_carries_the_orphan_lines_and_promotes_nothing(self):
        ctx = make_ctx(FakeRun())
        ctx.orphans = lambda: ["ENG-6: orphaned in Session pending, no governing issue"]
        run_pass(ctx)
        step = next(s for s in ctx.steps if s["step"] == "parked")
        self.assertEqual(
            step["flags"],
            ["ENG-6: orphaned in Session pending, no governing issue"],
        )
        self.assertEqual(step["kind"], startup.CHANGED)

    def test_an_unreadable_orphan_lookup_keeps_the_counts_and_says_so(self):
        def down():
            raise startup.linear_api.LinearApiError("connection refused")

        ctx = make_ctx(FakeRun())
        ctx.orphans = down
        run_pass(ctx)
        step = next(s for s in ctx.steps if s["step"] == "parked")
        self.assertTrue(step["ok"])
        self.assertIn("Session pending 2", step["line"])
        self.assertIn("orphan read failed", step["flags"][0])

    def test_the_retired_lanes_are_not_counted(self):
        step, _ = self._parked_step()
        for retired in ("Trim levers", "Follow-ups", "Claude meta"):
            self.assertNotIn(retired, step["line"])

    def test_an_unreachable_parked_read_is_a_failed_line_not_a_count(self):
        def down():
            raise RuntimeError("connection refused")

        step, result = self._parked_step(parked=down)
        self.assertFalse(step["ok"])
        self.assertIn("Linear unreachable", step["line"])
        self.assertNotIn("parked", result)

    def test_a_missing_parked_lookup_is_a_failed_line(self):
        ctx = make_ctx(FakeRun())
        ctx.parked = None
        run_pass(ctx)
        step = next(s for s in ctx.steps if s["step"] == "parked")
        self.assertFalse(step["ok"])
        self.assertIn("no parked-count lookup", step["line"])

    def _planning_step(self, planning=None):
        ctx = make_ctx(FakeRun(), planning=planning)
        result = run_pass(ctx)
        return next(s for s in ctx.steps if s["step"] == "planning"), result

    def test_planning_sizes_are_the_tool_s_bytes_against_the_tool_s_limits(self):
        doc = planning_fixture(direction=100, fleet=200)
        total, total_limit, sections = startup.planning_sizes(doc)
        self.assertEqual(total, len(doc.encode("utf-8")))
        self.assertEqual(total_limit, planning_doc.total_bound()[0])
        # The nested heading stays inside its parent; the preamble is in the
        # total alone.
        self.assertEqual(
            sections,
            [
                ("Current direction and checkpoints", 100, 8_000),
                ("Fleet state", 200, planning_doc.section_bound()[0]),
            ],
        )

    def test_planning_under_its_limits_prints_under_done(self):
        step, result = self._planning_step()
        self.assertEqual(step["kind"], startup.CHANGED)
        self.assertNotIn("OVER", step["line"])
        self.assertIn(f"(limit {planning_doc.total_bound()[0]:,})", step["line"])
        self.assertEqual(
            step["sections"][0],
            "Current direction and checkpoints: 100 B (limit 8,000)",
        )
        for doc in (False, True):
            done = render(result, doc=doc).split("DONE (")[1].split("\n\n")[0]
            self.assertIn("Fleet state: 200 B", done)

    def test_an_over_limit_section_is_marked_and_needs_a_look(self):
        step, result = self._planning_step(
            planning=lambda: planning_fixture(direction=9_000)
        )
        self.assertEqual(step["kind"], startup.ATTENTION)
        self.assertTrue(step["ok"], "a size is advisory, never a failure")
        self.assertEqual(
            step["sections"][0],
            "Current direction and checkpoints: 9,000 B (limit 8,000) OVER",
        )
        # The total stays under its own limit, so only the section is marked.
        self.assertNotIn("OVER", step["line"])
        for doc in (False, True):
            look = render(result, doc=doc).split("NEEDS A LOOK (")[1]
            self.assertIn("9,000 B (limit 8,000) OVER", look.split("\n\n")[0])

    def test_an_over_limit_total_is_marked(self):
        step, _ = self._planning_step(planning=lambda: planning_fixture(fleet=70_000))
        self.assertEqual(step["kind"], startup.ATTENTION)
        self.assertRegex(step["line"], r"\(limit [\d,]+\) OVER")

    def test_an_unreachable_planning_read_is_a_failed_line(self):
        def down():
            raise RuntimeError("connection refused")

        step, _ = self._planning_step(planning=down)
        self.assertFalse(step["ok"])
        self.assertIn("Linear unreachable", step["line"])

    def _skill_size_step(self, rc, out):
        base_run = FakeRun()

        def run(cmd, timeout, cwd=None):
            if len(cmd) > 1 and Path(cmd[1]).name == "skill_size.py":
                return rc, out, ""
            return base_run(cmd, timeout, cwd)

        ctx = make_ctx(run)
        run_pass(ctx)
        return next(s for s in ctx.steps if s["step"] == "skill-size")

    def test_skill_size_lists_only_the_subjects_past_the_watch_line(self):
        out = (
            "!  96.2%     30,784 /    32,000  skills/schedule/SKILL.md\n"
            "   75.0%     24,000 /    32,000  CLAUDE.md\n"
        )
        step = self._skill_size_step(1, out)
        self.assertTrue(step["ok"])
        self.assertEqual(
            step["near"], ["96.2%     30,784 /    32,000  skills/schedule/SKILL.md"]
        )

    def test_a_skill_size_exit_one_with_no_flagged_row_is_a_failure(self):
        step = self._skill_size_step(1, "")
        self.assertFalse(step["ok"])
        self.assertIn("failed", step["line"])

    @staticmethod
    def local_out(billed="ok", unreadable=0):
        def row(day, label, billed_dollars):
            return {
                "day": day,
                "label": label,
                "billed": billed_dollars,
                "metered": 90.0,
                "sessions": 4,
                "subscription": 10.0,
                "subscription_sessions": 1,
            }

        on = billed == "ok"
        days = [row(f"2026-10-0{n}", "Thu", 80.0 if on else None) for n in range(1, 7)]
        days.append(row("2026-10-07", "yesterday", 80.0 if on else None))
        days.append(row("2026-10-08", "today so far", 5.0 if on else None))
        return json.dumps(
            {
                "zone": "PDT",
                "billed": billed,
                "billed_through": "2026-10-08 09:00" if on else None,
                "days": days,
                "week": {
                    "billed": 560.0 if on else None,
                    "metered": 630.0,
                    "subscription": 70.0,
                },
                "unreadable_transcripts": unreadable,
            }
        )

    def _cost_steps(self, cost_rc, cost_out, local=None):
        base_run = FakeRun()
        local = local or (0, self.local_out(), "")

        def run(cmd, timeout, cwd=None):
            name = Path(cmd[1]).name if len(cmd) > 1 else ""
            if name == "fleet_cost.py" and cmd[2] == "local":
                return local
            if name == "fleet_cost.py":
                return cost_rc, cost_out, "fleet_cost: AWS credentials expired"
            return base_run(cmd, timeout, cwd)

        ctx = make_ctx(run)
        result = run_pass(ctx)
        steps = {s["step"]: s for s in ctx.steps}
        self.report = render(result)
        return steps["fleet-cost"], steps["local-cost"]

    def test_the_cost_step_reports_each_day_on_both_substrates(self):
        def day(flagged, provisional, drift):
            return {
                "substrates": {"subscription": {"dollars": 41.5, "sessions": 3}},
                "provisional": provisional,
                "reconcile": {
                    "metered": 110.0,
                    "expected": 120.0,
                    "billed_matched": 100.0,
                    "drift": drift,
                    "flagged": flagged,
                },
            }

        report = {
            "tolerance": 0.15,
            "days": {
                # A provisional day's flag is never counted, and never shown.
                "2026-10-07": day(True, True, None),
                "2026-10-06": day(True, False, 0.2),
            },
        }
        cost, _ = self._cost_steps(1, json.dumps(report))
        self.assertTrue(cost["ok"])
        self.assertEqual(cost["line"], "1 settled day(s) flagged past 15% drift")
        self.assertEqual(
            cost["days"],
            [
                "10-06: $100.00 billed, drift +20.0% FLAGGED",
                "10-07: $100.00 billed, drift n/a (provisional)",
            ],
        )
        # A flagged settled day is a line to look at; the COST block says the
        # drift once, below the local-day table.
        self.assertEqual(cost["kind"], startup.ATTENTION)
        self.assertEqual(
            cost["drift"], "drift: 1 settled day(s) past 15% (10-06 at +20.0%)"
        )
        block = self.report.split("\nCOST (")[1]
        drift = cost["drift"].replace("drift:", "Drift:", 1)
        self.assertLess(block.index("7 days"), block.index(drift))
        look = self.report.split("NEEDS A LOOK")[1].split("\n\n")[0]
        self.assertIn("fleet-cost", look)
        # Its days are the COST block's, never listed under NEEDS A LOOK.
        self.assertNotIn("10-06: $100.00 billed", look)

    def test_the_drift_line_names_the_newest_day_when_none_is_flagged(self):
        days = [
            ("2026-10-06", {"reconcile": {"drift": 0.02}}),
            ("2026-10-07", {"provisional": True, "reconcile": {"drift": -0.12}}),
        ]
        self.assertEqual(
            startup.drift_line({"tolerance": 0.15}, days, []),
            "drift: no settled day past 15% (10-07 at -12.0%, provisional)",
        )

    def test_the_local_view_prints_every_day_past_the_list_cap(self):
        _, local = self._cost_steps(0, json.dumps({"days": {}}))
        self.assertTrue(local["ok"])
        self.assertEqual(
            local["line"],
            "by local day (PDT), billed through 2026-10-08 09:00; metered and subscription "
            "at Bedrock rates (sessions), the subscription not billed",
        )
        self.assertEqual(
            local["days"][-2],
            "2026-10-08 today so far: billed $5.00 | metered $90.00 (4) | subscription "
            "$10.00 (1)",
        )
        self.assertEqual(
            local["days"][-1],
            "last 7 days: billed $560.00 | metered $630.00 | subscription $70.00",
        )
        # No by-verb row rides under a day any more.
        self.assertFalse([r for r in local["days"] if "by verb" in r])
        # The COST block is an aligned table with no session counts, every day
        # in it past the list cap, then the subscription note.
        block = self.report.split("\nCOST (")[1].split("\n\n")[0].splitlines()
        self.assertNotIn("subscription", block[0])
        self.assertEqual(block[1].split(), ["Day", "Billed", "Metered", "Subscription"])
        self.assertEqual(
            block[2].split(), ["Thu", "10-01", "$80.00", "$90.00", "$10.00"]
        )
        self.assertEqual(block[8].split()[0], "yesterday")
        self.assertEqual(
            block[10].split()[:3], ["7", "days", "$560.00"], "\n".join(block)
        )
        self.assertEqual(len({len(row) for row in block[1:10] if row}), 1)
        self.assertNotIn("(4)", "\n".join(block[:10]))
        self.assertIn(startup.SUBSCRIPTION_NOTE, self.report)
        # The Planning-document form is one bullet a day.
        doc = startup.cost_lines(
            [{"step": "local-cost", "table": json.loads(self.local_out())}], True
        )
        self.assertIn(
            "- 7 days: billed $560.00, metered $630.00, subscription $70.00", doc
        )

    def test_hourly_granularity_off_is_a_state_and_a_failed_billed_read_is_not(self):
        off = (0, self.local_out(billed="hourly granularity off"), "")
        _, local = self._cost_steps(0, json.dumps({"days": {}}), local=off)
        self.assertTrue(local["ok"])
        self.assertIn("(PDT), hourly granularity off;", local["line"])
        self.assertIn("billed hourly granularity off |", local["days"][0])
        failed = (0, self.local_out(billed="billed read failed: aws exited 255"), "")
        _, local = self._cost_steps(0, json.dumps({"days": {}}), local=failed)
        self.assertFalse(local["ok"])
        unread = (0, self.local_out(unreadable=3), "")
        _, local = self._cost_steps(0, json.dumps({"days": {}}), local=unread)
        self.assertFalse(local["ok"])

    def test_the_allowance_readout_is_retired(self):
        run = FakeRun()
        run_pass(make_ctx(run))
        self.assertEqual(tool_calls(run, "subscription_usage.py"), [])
        self.assertFalse(hasattr(startup, "SAMPLES_NAME"))

    def test_a_degraded_cost_read_is_not_reported_healthy(self):
        report = {"tolerance": 0.15, "days": {}, "unreadable_transcripts": 0}
        cost, _ = self._cost_steps(0, json.dumps(report))
        self.assertFalse(cost["ok"])
        self.assertEqual(cost["line"], "reconcile reported no day")
        day = {"substrates": {}, "provisional": False, "reconcile": {}}
        report = {"tolerance": 0.15, "days": {"2026-10-06": day}}
        report["unreadable_transcripts"] = 2
        cost, _ = self._cost_steps(0, json.dumps(report))
        self.assertFalse(cost["ok"])
        self.assertIn("2 unreadable transcript(s) not metered", cost["line"])

    def test_failed_cost_reads_are_failures_that_say_why(self):
        cost, local = self._cost_steps(2, "", local=(2, "", "local broke"))
        self.assertFalse(cost["ok"])
        self.assertIn("AWS credentials expired", cost["line"])
        self.assertFalse(local["ok"])
        self.assertEqual(local["line"], "fleet_cost.py failed: local broke")

    def _guard_steps(self, guard_rc, guard):
        base_run = FakeRun()

        def run(cmd, timeout, cwd=None):
            name = Path(cmd[1]).name if len(cmd) > 1 else ""
            if name == "fleet_cost.py" and cmd[2] == "guard":
                return guard_rc, json.dumps(guard) if guard else "", "guard broke"
            if name == "fleet_cost.py" and cmd[2] == "local":
                return 0, self.local_out(), ""
            if name == "fleet_cost.py":
                return 0, json.dumps({"tolerance": 0.15, "days": {}}), ""
            return base_run(cmd, timeout, cwd)

        ctx = make_ctx(run)
        result = run_pass(ctx)
        self.report = render(result)
        steps = {s["step"]: s for s in ctx.steps}
        return steps["spend-cap"], steps["rate-ceiling"]

    #: `fleet_cost.py guard --json`'s shape, a short ceiling.
    GUARD = {
        "spend_line": "10-07 provisional (UTC): $120.50 Bedrock before credits, "
        "estimate $410.00, cap $300.00",
        "ceiling": {
            "flagged": True,
            "line": "rate ceiling BELOW the dearest configured model on "
            "TokenRateOutput",
            "steps": [
                "enter these four values: CloudFormation console, the "
                "dropset-bedrock-agent stack, Update, use the current template",
                "TokenRateInput 10",
                "TokenRateOutput 50 (now 25)",
                "TokenRateCacheRead 1",
                "TokenRateCacheWrite 12.5",
            ],
        },
    }

    def test_the_spend_line_and_a_short_ceilings_walk_through_are_reported(self):
        spend, ceiling = self._guard_steps(1, self.GUARD)
        self.assertTrue(spend["ok"])
        self.assertEqual(spend["line"], self.GUARD["spend_line"])
        self.assertEqual(ceiling["kind"], startup.ATTENTION)
        look = self.report.split("NEEDS A LOOK")[1].split("\n\n")[0]
        self.assertIn("rate ceiling BELOW", look)
        # The walk-through prints whole: where, then all four values (the
        # report wraps a long item, so compare its words).
        words = " ".join(look.split())
        for step in self.GUARD["ceiling"]["steps"]:
            self.assertIn(step, words)

    def test_offered_rates_reach_the_row_and_by_hand_says_what_is_left(self):
        offers = {"claude-new-2": {"day": "2026-10-06", "rates": {"input": 5.0}}}
        base = {"flagged": True, "line": "l", "models": ["claude-dear-1"]}
        cases = (
            ({"short": [], "none": {}}, False),
            ({"short": ["TokenRateOutput"], "none": {}}, True),
            ({"short": [], "none": {"claude-new-3": "no billed day"}}, True),
        )
        for extra, by_hand in cases:
            guard = {**self.GUARD, "ceiling": {**base, "offers": offers, **extra}}
            _, ceiling = self._guard_steps(1, guard)
            self.assertEqual(
                (ceiling["offers"], ceiling["by_hand"]), (offers, by_hand), extra
            )

    def test_a_ceiling_at_the_dearest_model_is_clean(self):
        guard = {
            **self.GUARD,
            "ceiling": {"flagged": False, "line": "rate ceiling ok", "steps": []},
        }
        _, ceiling = self._guard_steps(0, guard)
        self.assertEqual(ceiling["kind"], startup.CLEAN)
        self.assertEqual(ceiling["findings"], [])

    def test_a_failed_spend_read_fails_only_its_own_line(self):
        guard = {
            **self.GUARD,
            "spend_error": "metrics denied",
            "spend_line": "spend not read: metrics denied",
        }
        spend, ceiling = self._guard_steps(1, guard)
        self.assertFalse(spend["ok"])
        self.assertIn("spend not read", spend["line"])
        self.assertTrue(ceiling["ok"])
        self.assertEqual(ceiling["kind"], startup.ATTENTION)

    def test_a_failed_guard_read_fails_both_lines(self):
        spend, ceiling = self._guard_steps(2, None)
        self.assertFalse(spend["ok"])
        self.assertIn("guard broke", spend["line"])
        self.assertFalse(ceiling["ok"])
        self.assertIn("did not run", ceiling["line"])

    def _lanes_step(self, armed, out):
        base_run = FakeRun()

        def run(cmd, timeout, cwd=None):
            if len(cmd) > 1 and Path(cmd[1]).name == "cargo_lanes.py":
                return 0, json.dumps(out), ""
            return base_run(cmd, timeout, cwd)

        ctx = make_ctx(run, armed=armed)
        run_pass(ctx)
        return next(s for s in ctx.steps if s["step"] == "lanes")

    LANES = {
        "root": "/c/target",
        "lanes": 2,
        "probe": "ok",
        "freed": 100 * 1024**3,
        "entries": [
            {
                "name": "dropset",
                "lane": True,
                "bytes": 100 * 1024**3,
                "present": True,
                "busy": [],
                "action": "removed",
            },
            {
                "name": "dropset-1",
                "lane": True,
                "bytes": 40 * 1024**3,
                "present": True,
                "busy": [7],
                "action": "skipped: cargo build running (pid 7)",
            },
            {
                "name": "a3",
                "lane": False,
                "bytes": 4096,
                "present": True,
                "busy": [],
                "action": "removed",
            },
        ],
    }

    def test_the_lanes_step_wipes_armed_or_not(self):
        calls: list = []
        base_run = FakeRun()

        def run(cmd, timeout, cwd=None):
            if len(cmd) > 1 and Path(cmd[1]).name == "cargo_lanes.py":
                calls.append(cmd[2:])
                return 0, json.dumps({**self.LANES, "dry_run": True}), ""
            return base_run(cmd, timeout, cwd)

        run_pass(make_ctx(run, armed=False))
        run_pass(make_ctx(run, armed=True))
        # A cache clean, not a destructive item. No private
        # target dir exists, so the closed set is read as empty.
        plain = ["--json", "--apply", "--closed-issues", ""]
        self.assertEqual(calls, [plain, plain])

    def _private_calls(self, lookup):
        calls: list = []
        base_run = FakeRun()

        def run(cmd, timeout, cwd=None):
            if len(cmd) > 1 and Path(cmd[1]).name == "cargo_lanes.py":
                calls.append(cmd[2:])
                return 0, json.dumps({**self.LANES, "dry_run": False}), ""
            return base_run(cmd, timeout, cwd)

        with tempfile.TemporaryDirectory() as home:
            target = Path(home) / "target"
            for name in ("dropset", "dropset-1", "dropset-2200", "dropset-2298"):
                (target / name).mkdir(parents=True)
            ctx = make_ctx(run, lookup=lookup)
            ctx.cargo_env = {"CARGO_HOME": home}
            run_pass(ctx)
        return calls, next(s for s in ctx.steps if s["step"] == "lanes")

    def test_an_orphaned_private_dir_goes_only_on_its_ticked_item(self):
        seen: list = []

        def lookup(numbers):
            seen.append(numbers)
            return {2200: "completed", 2298: "started"}

        calls, step = self._private_calls(lookup)
        self.assertIn([2200, 2298], seen)
        self.assertEqual(calls, [["--json", "--apply", "--closed-issues", "2200"]])
        self.assertEqual(step["orphans"], [2200])
        (item,) = startup.auditor_items([step])
        self.assertEqual(item["kind"], "fix")
        self.assertEqual(item["detail"], ["dropset-2200"])
        self.assertEqual(
            item["command"][2:],
            ["--json", "--apply", "--private-apply", "--closed-issues", "2200"],
        )

    def test_an_unreadable_status_holds_every_private_dir(self):
        def lookup(numbers):
            if 2200 in numbers:
                raise RuntimeError("linear down")
            return {10: "completed"}

        calls, step = self._private_calls(lookup)
        # No closed set at all: the tool holds every private dir as unread.
        self.assertEqual(calls, [["--json", "--apply"]])
        self.assertFalse(step["ok"])
        self.assertIn("private target dirs held: Linear unreachable", step["line"])

    def test_the_lanes_line_names_the_held_lane_and_the_freed_bytes(self):
        step = self._lanes_step(True, {**self.LANES, "dry_run": False})
        self.assertTrue(step["ok"])
        self.assertEqual(
            step["line"], "freed 100.0 GiB: 1 lane(s) and 1 non-lane entries; 1 held"
        )
        self.assertEqual(
            step["rows"],
            [
                "dropset 100.0 GiB — removed",
                "dropset-1 40.0 GiB — skipped: cargo build running (pid 7)",
                "1 non-lane entries 0.0 MiB — removed (largest: a3)",
            ],
        )

    def _config_step(self, rc, out):
        base_run = FakeRun()

        def run(cmd, timeout, cwd=None):
            if (
                len(cmd) > 2
                and Path(cmd[1]).name == "dev_config.py"
                and cmd[2] == "compare"
            ):
                self.assertEqual(cmd[3:], ["--json"])
                return rc, json.dumps(out), ""
            return base_run(cmd, timeout, cwd)

        ctx = make_ctx(run)
        run_pass(ctx)
        return next(s for s in ctx.steps if s["step"] == "config")

    def test_a_missing_required_row_is_a_failed_config_line(self):
        line = "config: MISSING cargo_pool.lanes; 1 required missing, 29 set"
        step = self._config_step(
            1, {"line": line, "missing": ["cargo_pool.lanes"], "unknown": []}
        )
        self.assertFalse(step["ok"])
        # The report's name column says `config`; the line does not repeat it.
        self.assertEqual(step["line"], line.removeprefix("config: "))

    def test_an_unreadable_file_is_a_failed_config_line(self):
        line = "config: unreadable: no dev config at /base/.claude/config/dev.toml"
        step = self._config_step(1, {"line": line, "missing": [], "error": "no file"})
        self.assertFalse(step["ok"])

    def test_a_manifest_name_in_the_profile_is_a_failed_config_line(self):
        line = "config: PROFILE SETS DROPSET_FLEET_TOTAL; 0 required missing"
        out = {
            "line": line,
            "missing": [],
            "unknown": [],
            "profile": ["DROPSET_FLEET_TOTAL"],
        }
        step = self._config_step(1, out)
        self.assertFalse(step["ok"])
        self.assertFalse(step.get("config_missing"))

    def test_a_complete_config_is_a_passing_line_ahead_of_the_cost_table(self):
        line = "config: 0 required missing, 30 set, 0 unknown"
        step = self._config_step(0, {"line": line, "missing": [], "unknown": []})
        self.assertTrue(step["ok"])
        names = [n for n, _ in startup.STEPS]
        self.assertLess(names.index("config"), names.index("cost"))

    def _config_items(self, unset, missing=()):
        line = "config: 0 required missing, 30 set"
        out = {"line": line, "missing": list(missing), "unset": unset}
        step = self._config_step(1 if missing else 0, out)
        return [i for i in startup.auditor_items([step]) if i["row"] == "config"]

    def test_a_complete_file_makes_no_unset_item(self):
        self.assertEqual(self._config_items([]), [])

    def test_a_missing_defaulted_key_is_one_fix_writing_its_default(self):
        unset = [{"key": "gate.slots", "default": 4, "desc": "Slots."}]
        (item,) = self._config_items(unset)
        self.assertEqual(item["kind"], startup.FIX)
        self.assertIn("gate.slots", item["text"])
        self.assertEqual(item["command"][-3:], ["set", "gate.slots", "4"])

    def test_a_missing_key_with_no_default_is_an_operator_item_never_written(self):
        unset = [{"key": "aws.profile", "default": None, "desc": "Profile."}]
        (item,) = self._config_items(unset)
        self.assertEqual(item["kind"], startup.OPERATOR)
        self.assertNotIn("command", item)

    def _profiles(self, roles: dict[str, str]) -> dict:
        def run(cmd, timeout, cwd=None):
            if cmd[:3] == ["aws", "configure", "list-profiles"]:
                return 0, "".join(f"{n}\n" for n in roles), ""
            if cmd[:3] == ["aws", "configure", "get"]:
                return 0, roles[cmd[-1]] + "\n", ""
            return 1, "", "unexpected"

        unset = [{"key": "aws.profile"}, {"key": "aws.admin_profile"}]
        return startup.aws_profiles(make_ctx(run), unset)

    def test_a_profile_is_proposed_only_for_the_one_match(self):
        one = {"agent-1": "PowerUserAccess", "root-1": "AdministratorAccess"}
        self.assertEqual(
            self._profiles(one),
            {"aws.profile": "agent-1", "aws.admin_profile": "root-1"},
        )
        two = {**one, "agent-2": "PowerUserAccess"}
        self.assertEqual(self._profiles(two), {"aws.admin_profile": "root-1"})

    def test_a_proposed_profile_is_a_fix_that_never_names_it_in_text(self):
        step = self._config_step(
            0, {"line": "ok", "missing": [], "unset": [{"key": "aws.profile"}]}
        )
        step["profiles"] = {"aws.profile": "agent-123456789012"}
        (item,) = [i for i in startup.auditor_items([step]) if i["row"] == "config"]
        self.assertEqual(item["kind"], startup.FIX)
        self.assertNotIn("123456789012", item["text"])
        self.assertEqual(item["command"][-1], '"agent-123456789012"')

    def test_an_offered_rate_is_a_fix_and_leaves_no_operator_item(self):
        rates = {
            "input": 5.0,
            "output": 25.0,
            "cache_read": 0.5,
            "cache_write_1h": 10.0,
        }
        step = {
            "step": "rate-ceiling",
            "ok": True,
            "kind": startup.ATTENTION,
            "line": "l",
            "offers": {"claude-new-2": {"day": "2026-10-12", "rates": rates}},
            "by_hand": False,
        }
        (item,) = startup.auditor_items([step])
        self.assertEqual(item["kind"], startup.FIX)
        self.assertEqual(item["command"][-2], "models.rates.claude-new-2")
        self.assertEqual(tomllib.loads("v = " + item["command"][-1])["v"], rates)
        step["by_hand"] = True
        kinds = [i["kind"] for i in startup.auditor_items([step])]
        self.assertEqual(kinds, [startup.FIX, startup.OPERATOR])

    def test_a_missing_required_key_and_an_unset_one_are_both_items(self):
        unset = [{"key": "gate.slots", "default": 4, "desc": "Slots."}]
        kinds = [i["kind"] for i in self._config_items(unset, ["a.b"])]
        self.assertEqual(kinds, [startup.OPERATOR, startup.FIX])

    def _stores_step(self, rc, out):
        base_run = FakeRun()

        def run(cmd, timeout, cwd=None):
            if len(cmd) > 1 and Path(cmd[1]).name == "store_check.py":
                self.assertIn("--json", cmd)
                return rc, json.dumps(out), ""
            return base_run(cmd, timeout, cwd)

        ctx = make_ctx(run)
        run_pass(ctx)
        return ctx, next(s for s in ctx.steps if s["step"] == "stores")

    def test_an_unknown_store_entry_is_one_operator_item_each(self):
        row = {"path": ".claude/plan-1.json", "bytes": 2048, "capped": False}
        other = {"path": ".claude/stray.log", "bytes": 5, "capped": False}
        out = {
            "line": "9 entries in 3 store(s); 2 unknown",
            "known": 9,
            "unknown": [{**row, "age_days": 4.0}, {**other, "age_days": 1.0}],
        }
        ctx, step = self._stores_step(1, out)
        self.assertTrue(step["ok"])
        self.assertEqual(step["kind"], startup.ATTENTION)
        items = [i for i in startup.auditor_items(ctx.steps) if i["row"] == "stores"]
        self.assertEqual([i["kind"] for i in items], [startup.OPERATOR] * 2)
        self.assertTrue(
            items[0]["text"].startswith(
                "stores: .claude/plan-1.json (2.0K, 4 days old) is a path a tool wrote"
            )
        )
        self.assertIn("nothing purges it; add a row and a purge rule", items[0]["text"])
        self.assertIn("or fix the tool that wrote it", items[0]["text"])
        self.assertIn(".claude/stray.log (5B, 1 days old)", items[1]["text"])
        self.assertNotIn("command", items[0])

    def test_a_clean_store_walk_makes_no_item(self):
        out = {
            "line": "9 entries; every entry accounted for",
            "known": 9,
            "unknown": [],
        }
        ctx, step = self._stores_step(0, out)
        self.assertEqual(step["kind"], startup.CLEAN)
        self.assertFalse(
            [i for i in startup.auditor_items(ctx.steps) if i["row"] == "stores"]
        )

    def test_an_invalid_manifest_is_a_failed_stores_row(self):
        ctx, step = self._stores_step(2, {})
        self.assertFalse(step["ok"])
        items = [i for i in startup.auditor_items(ctx.steps) if i["row"] == "stores"]
        self.assertEqual([i["kind"] for i in items], [startup.FAILED])

    def test_the_lanes_line_renders_before_the_long_cost_table(self):
        # The report is cut from the end at its cap; a held lane must survive.
        names = [n for n, _ in startup.STEPS]
        self.assertLess(names.index("lanes"), names.index("cost"))
        self.assertNotIn("lanes", startup.PRUNE_STEPS)

    def test_a_failed_lane_probe_is_a_failure(self):
        out = {**self.LANES, "dry_run": True, "probe": "failed: ps exited 1"}
        step = self._lanes_step(False, out)
        self.assertFalse(step["ok"])
        self.assertIn("build probe failed: ps exited 1", step["line"])

    def test_cruft_and_memory_lines_count_findings_not_totals(self):
        base_run = FakeRun()

        def run(cmd, timeout, cwd=None):
            tool = Path(cmd[1]).name if len(cmd) > 1 else ""
            if tool == "allowlist.py" and "cruft" in cmd:
                flagged = [{"rule": "Bash(rm:*)", "category": "dangerous"}]
                return 0, json.dumps({"count": 376, "flagged": flagged}), ""
            if tool == "memory_scan_gate.py" and "check" in cmd:
                return 0, json.dumps({"scan": True, "reason": "changed"}), ""
            if tool == "memory_audit.py":
                return (
                    0,
                    "dangling-path: a — gone\nmemory-audit | 9 memories | 1 finding(s)\n",
                    "",
                )
            return base_run(cmd, timeout, cwd)

        ctx = make_ctx(run)
        run_pass(ctx)
        lines = {s["step"]: s["line"] for s in ctx.steps}
        kinds = {s["step"]: s["kind"] for s in ctx.steps}
        self.assertEqual(lines["allowlist"], "1 cruft entry(ies) of 376 rule(s)")
        self.assertEqual(
            lines["memory"], "audit ran: 1 finding(s); MEMORY.md unreadable"
        )
        # A non-zero finding count is a line to look at.
        self.assertEqual(kinds["allowlist"], startup.ATTENTION)
        self.assertEqual(kinds["memory"], startup.ATTENTION)

    def _user_allowlist_step(self, answer, contents='{"permissions": {}}'):
        """The allowlist-user step, the user-level file holding ``contents``
        (None: absent) and its ``cruft`` run answering ``answer``."""
        base_run = FakeRun()

        def run(cmd, timeout, cwd=None):
            tool = Path(cmd[1]).name if len(cmd) > 1 else ""
            if tool == "allowlist.py" and "cruft" in cmd and "--settings" in cmd:
                return answer
            return base_run(cmd, timeout, cwd)

        with tempfile.TemporaryDirectory() as tmp:
            ctx = make_ctx(run)
            ctx.user_settings = Path(tmp) / "settings.json"
            if contents is not None:
                ctx.user_settings.write_text(contents, encoding="utf-8")
            run_pass(ctx)
        return next(s for s in ctx.steps if s["step"] == "allowlist-user")

    def test_a_user_level_over_broad_rule_is_named_by_its_text(self):
        flagged = [
            {"rule": "Bash(python3 *)", "category": "over-broad"},
            {"rule": "Bash(ls /Users/x:*)", "category": "machine-path"},
        ]
        step = self._user_allowlist_step(
            (0, json.dumps({"count": 9, "flagged": flagged}), "")
        )
        self.assertTrue(step["ok"])
        self.assertEqual(step["over_broad"], ["Bash(python3 *)"])
        self.assertEqual(
            step["line"], "1 over-broad rule(s) of 9 in the user-level settings"
        )
        self.assertEqual(step["kind"], startup.ATTENTION)

    def test_a_user_level_file_with_no_over_broad_rule_is_clean(self):
        step = self._user_allowlist_step(
            (0, json.dumps({"count": 3, "flagged": []}), "")
        )
        self.assertEqual(step["kind"], startup.CLEAN)

    def test_a_missing_user_level_file_is_named_never_clean(self):
        step = self._user_allowlist_step((0, "{}", ""), contents=None)
        self.assertFalse(step["ok"])
        self.assertIn("user-level settings missing", step["line"])
        self.assertEqual(step["kind"], startup.ATTENTION)

    def test_an_unparseable_user_level_file_is_named_never_clean(self):
        # The cruft stub would answer clean; the file's own state must win.
        clean = (0, json.dumps({"count": 0, "flagged": []}), "")
        for contents, reason in (
            ("{not json", "not JSON"),
            ("[]", "not a JSON object"),
            ("null", "not a JSON object"),
            ('{"permissions": []}', "permissions is not an object"),
            (
                '{"permissions": {"allow": "Bash(x)"}}',
                "permissions.allow is not a list",
            ),
        ):
            with self.subTest(contents=contents):
                step = self._user_allowlist_step(clean, contents=contents)
                self.assertFalse(step["ok"])
                self.assertIn(
                    f"user-level settings unparseable ({reason})", step["line"]
                )
                self.assertEqual(step["kind"], startup.ATTENTION)

    def test_a_directory_at_the_user_level_path_is_not_a_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            ctx = make_ctx(FakeRun())
            ctx.user_settings = Path(tmp)
            run_pass(ctx)
        step = next(s for s in ctx.steps if s["step"] == "allowlist-user")
        self.assertFalse(step["ok"])
        self.assertIn("user-level settings not a file", step["line"])

    def test_a_failed_cruft_run_on_a_well_formed_file_is_named(self):
        step = self._user_allowlist_step(
            (1, "", "error: cannot parse settings.json: Permission denied")
        )
        self.assertFalse(step["ok"])
        self.assertIn("user-level settings unparseable: error: cannot", step["line"])

    def test_the_home_directory_is_spelled_with_a_tilde(self):
        inside = Path.home() / ".claude" / "settings.json"
        self.assertEqual(startup.home_path(inside), "~/.claude/settings.json")
        self.assertEqual(startup.home_path(Path("/etc/x.json")), "/etc/x.json")

    def test_the_user_level_cruft_run_names_the_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "settings.json"
            path.write_text("{}", encoding="utf-8")
            run = FakeRun()
            ctx = make_ctx(run)
            ctx.user_settings = path
            run_pass(ctx)
        cmds = [c for c in tool_calls(run, "allowlist.py") if "cruft" in c]
        self.assertIn(["--settings", str(path), "cruft"], [c[2:] for c in cmds])

    def test_over_broad_rules_are_never_folded_into_a_count(self):
        broad = [f"Bash(tool{i} *)" for i in range(startup.LIST_CAP + 3)]
        steps = [
            {
                "step": "allowlist",
                "ok": True,
                "kind": startup.ATTENTION,
                "line": "x",
                "over_broad": broad,
                "cruft": [f"c{i}" for i in range(startup.LIST_CAP + 2)],
            }
        ]
        text = "\n".join(startup.entry_lines(steps, doc=False))
        for rule in broad:
            self.assertIn(rule, text)
        # The other lists keep their cap.
        self.assertIn("and 2 more", text)
        self.assertNotIn("and 3 more", text)

    def test_shared_file_over_broad_rules_get_the_uncapped_key(self):
        base_run = FakeRun()

        def run(cmd, timeout, cwd=None):
            tool = Path(cmd[1]).name if len(cmd) > 1 else ""
            if tool == "allowlist.py" and "cruft" in cmd and "--settings" not in cmd:
                flagged = [
                    {"rule": "Bash(rm:*)", "category": "dangerous"},
                    {"rule": "Bash(uv run *)", "category": "over-broad"},
                ]
                return 0, json.dumps({"count": 40, "flagged": flagged}), ""
            return base_run(cmd, timeout, cwd)

        ctx = make_ctx(run)
        run_pass(ctx)
        step = next(s for s in ctx.steps if s["step"] == "allowlist")
        self.assertEqual(step["over_broad"], ["Bash(uv run *)"])
        self.assertEqual(step["cruft"], ["Bash(rm:*) (dangerous)"])
        self.assertEqual(step["line"], "2 cruft entry(ies) of 40 rule(s)")

    def test_an_audit_that_ran_with_zero_findings_is_clean(self):
        base_run = FakeRun()

        def run(cmd, timeout, cwd=None):
            tool = Path(cmd[1]).name if len(cmd) > 1 else ""
            if tool == "memory_scan_gate.py" and "check" in cmd:
                return 0, json.dumps({"scan": True, "reason": "changed"}), ""
            if tool == "memory_audit.py":
                return 0, "memory-audit | 9 memories | 0 finding(s)\n", ""
            return base_run(cmd, timeout, cwd)

        ctx = make_ctx(run)
        run_pass(ctx, ("memory",))
        # A zero finding count is clean, though the audit did run.
        self.assertEqual(ctx.steps[0]["line"].split(";")[0], "audit ran: 0 finding(s)")
        self.assertEqual(ctx.steps[0]["kind"], startup.CLEAN)

    def test_the_memory_line_says_the_index_line_count_due_or_not(self):
        with tempfile.TemporaryDirectory() as tmp:
            memory = Path(tmp) / prune_conversations.slugify(Path(BASE)) / "memory"
            memory.mkdir(parents=True)
            (memory / "MEMORY.md").write_text("- [a](a.md) — x\n\n- [b](b.md) — y\n")
            ctx = make_ctx(FakeRun())
            ctx.projects = Path(tmp)
            run_pass(ctx, ("memory",))
        self.assertEqual(
            ctx.steps[0]["line"], "audit not due (unchanged); MEMORY.md 2 line(s)"
        )
        self.assertEqual(ctx.steps[0]["kind"], startup.CLEAN)

    def test_pointer_budget_failures_join_the_convention_refs_line(self):
        base_run = FakeRun()

        def run(cmd, timeout, cwd=None):
            if len(cmd) > 1 and Path(cmd[1]).name == "convention_refs.py":
                report = {
                    "checked": 3,
                    "count": 0,
                    "dangling": [],
                    "budget": {
                        "faults": [
                            {
                                "kind": "over-budget",
                                "citer": "CLAUDE.md:4",
                                "detail": "d.md: 9,000 bytes",
                            }
                        ],
                        "stale": ["e.md: no pointer over the budget names it"],
                    },
                }
                return 1, json.dumps(report), ""
            return base_run(cmd, timeout, cwd)

        ctx = make_ctx(run)
        run_pass(ctx)
        step = {s["step"]: s for s in ctx.steps}["convention-refs"]
        self.assertEqual(
            step["line"],
            "0 dangling reference(s) of 3; 2 pointer-budget failure(s)",
        )
        self.assertEqual(
            step["dangling"],
            [
                "CLAUDE.md:4 d.md: 9,000 bytes (over-budget)",
                "e.md: no pointer over the budget names it (stale-entry)",
            ],
        )

    def test_missing_deny_rules_get_their_own_line(self):
        base_run = FakeRun()

        def run(cmd, timeout, cwd=None):
            if len(cmd) > 1 and Path(cmd[1]).name == "hook_wiring.py":
                report = {
                    "unwired": ["no_git_grep.py"],
                    "mismatched": {},
                    "misdirected": {},
                    "deny_missing": ["Bash(op:*)"],
                }
                return 1, json.dumps(report), ""
            return base_run(cmd, timeout, cwd)

        ctx = make_ctx(run)
        run_pass(ctx)
        steps = {s["step"]: s for s in ctx.steps}
        self.assertEqual(steps["hook-wiring"]["inert"], ["no_git_grep.py"])
        self.assertEqual(
            steps["deny-rules"]["line"], "1 missing private-key deny rule(s)"
        )
        self.assertEqual(steps["deny-rules"]["missing"], ["Bash(op:*)"])
        # A report predating the fail-closed field reads as none.
        self.assertEqual(steps["fail-open"]["closed"], [])
        # A report predating the inline-code tuple reads as none missing.
        self.assertEqual(steps["inline-deny"]["missing"], [])

    def test_missing_inline_deny_rules_get_their_own_line(self):
        base_run = FakeRun()

        def run(cmd, timeout, cwd=None):
            if len(cmd) > 1 and Path(cmd[1]).name == "hook_wiring.py":
                report = {
                    "unwired": [],
                    "mismatched": {},
                    "misdirected": {},
                    "deny_missing": [],
                    "inline_deny_missing": ["Bash(node -e:*)"],
                }
                return 1, json.dumps(report), ""
            return base_run(cmd, timeout, cwd)

        ctx = make_ctx(run)
        run_pass(ctx)
        steps = {s["step"]: s for s in ctx.steps}
        self.assertEqual(
            steps["inline-deny"]["line"], "1 missing inline-code deny rule(s)"
        )
        self.assertEqual(steps["inline-deny"]["missing"], ["Bash(node -e:*)"])
        self.assertEqual(steps["inline-deny"]["kind"], startup.ATTENTION)
        self.assertEqual(steps["deny-rules"]["kind"], startup.CLEAN)
        # Recorded beside deny-rules, ahead of the allowlist lines a long
        # over-broad list could push below the report's cap.
        names = [s["step"] for s in ctx.steps]
        self.assertEqual(names.index("inline-deny"), names.index("deny-rules") + 1)
        self.assertLess(names.index("inline-deny"), names.index("allowlist-user"))

    def test_mcp_server_findings_get_their_own_line(self):
        base_run = FakeRun()
        found = ["record sessions/abc: aws-docs"]

        def run(cmd, timeout, cwd=None):
            if len(cmd) > 1 and Path(cmd[1]).name == "mcp_audit.py":
                return 0, json.dumps({"found": found}), ""
            return base_run(cmd, timeout, cwd)

        ctx = make_ctx(run)
        run_pass(ctx)
        step = {s["step"]: s for s in ctx.steps}["mcp-servers"]
        self.assertEqual(
            step["line"], "1 MCP server connection(s) beyond the launch set"
        )
        (item,) = startup.row_items(step)
        self.assertEqual(item["kind"], startup.HAND)
        self.assertEqual(item["detail"], found)

    def test_fail_closed_guards_get_their_own_line(self):
        base_run = FakeRun()

        def run(cmd, timeout, cwd=None):
            if len(cmd) > 1 and Path(cmd[1]).name == "hook_wiring.py":
                report = {
                    "unwired": [],
                    "mismatched": {},
                    "misdirected": {},
                    "fail_closed": {
                        "no_git_grep.py": [".claude/settings.local.json"],
                        "no_compound_bash.py": [".claude/settings.local.json"],
                    },
                    "deny_missing": [],
                }
                return 1, json.dumps(report), ""
            return base_run(cmd, timeout, cwd)

        ctx = make_ctx(run)
        run_pass(ctx)
        steps = {s["step"]: s for s in ctx.steps}
        self.assertEqual(steps["hook-wiring"]["inert"], [])
        self.assertEqual(steps["fail-open"]["line"], "2 fail-closed guard(s)")
        self.assertEqual(
            steps["fail-open"]["closed"], ["no_compound_bash.py", "no_git_grep.py"]
        )
        # The report names them, as it names inert guards.
        text = render({"ran_at": "t", "armed": True, "steps": ctx.steps})
        self.assertIn("no_compound_bash", text)

    def test_only_an_actual_removal_frees_slugs_in_the_purge(self):
        removed = {
            "removed": [
                {"path": f"{BASE}/.claude/worktrees/eng-10", "branch": "eng-10"}
            ],
            "branches_removed": [],
            "skipped": [],
        }
        dry = FakeRun(prune_out=dict(removed, dry_run=True))
        run_pass(make_ctx(dry))
        self.assertNotIn(
            "--completed-slug", tool_calls(dry, "prune_conversations.py")[0]
        )
        armed = FakeRun(prune_out=dict(removed, dry_run=False))
        run_pass(make_ctx(armed, armed=True))
        purge = tool_calls(armed, "prune_conversations.py")[0]
        # Through the real parser: a slug of an absolute path starts with "-",
        # which argparse rejects as a separate value.
        args = prune_conversations.build_parser().parse_args(purge[2:])
        path = Path(f"{BASE}/.claude/worktrees/eng-10")
        self.assertEqual(args.completed_slug, [prune_conversations.slugify(path)])
        self.assertEqual(args.protected_branch, ["eng-13"])
        self.assertFalse(args.apply)

    def test_a_failed_pr_list_makes_nothing_eligible(self):
        run = FakeRun(closed_fails=True, notifications=[("t10", 10)])
        ctx = make_ctx(run, armed=True)
        run_pass(ctx)
        self.assertEqual(ctx.data["eligible"], set())
        self.assertEqual(tool_calls(run, "prune_worktrees.py"), [])
        self.assertFalse(any(c[:3] == ["gh", "api", "-X"] for c in run.calls))

    def test_a_full_open_pr_page_fails_closed(self):
        full = [
            {"number": 1000 + i, "headRefName": f"eng-{1000 + i}", "state": "OPEN"}
            for i in range(startup.OPEN_PR_LIMIT)
        ]
        ctx = make_ctx(FakeRun(open_prs=full), armed=True)
        run_pass(ctx)
        self.assertEqual(ctx.data["eligible"], set())
        prs = next(s for s in ctx.steps if s["step"] == "prs")
        self.assertIn("limit", prs["line"])

    def test_a_completed_issue_with_an_open_pr_is_kept_by_the_whole_pass(self):
        # eng-10's issue is completed and it has a local trace, but it also has an
        # OPEN PR: its worktree may not be touched. (An open PR's threads are
        # the dismissal tool's guard, tested there.)
        open_prs = [{"number": 20, "headRefName": "eng-10", "state": "OPEN"}]
        run = FakeRun(open_prs=open_prs)
        ctx = make_ctx(run, armed=True)
        run_pass(ctx)
        self.assertNotIn("eng-10", ctx.data["eligible"])
        closed_file_calls = tool_calls(run, "prune_worktrees.py")
        self.assertTrue(closed_file_calls)  # eng-12 is still eligible

    def test_unmatched_names_reach_the_report(self):
        out = {
            "removed": [],
            "branches_removed": [],
            "skipped": [],
            "unmatched": ["eng-12"],
            "dry_run": True,
        }
        ctx = make_ctx(FakeRun(prune_out=out))
        text = render(run_pass(ctx))
        self.assertIn("eng-12: matches no worktree or branch", text)

    def _with_digests(self, run, twins):
        """Run a pass whose refresh mining reads ``twins`` as the digests on
        disk, newest first."""
        with tempfile.TemporaryDirectory() as tmp:
            paths = []
            for i, twin in enumerate(twins):
                path = Path(tmp) / f"digest-{i}.json"
                path.write_text(json.dumps(twin))
                paths.append(path)
            saved = startup.recent_digests
            startup.recent_digests = lambda base: paths
            try:
                ctx = make_ctx(run)
                run_pass(ctx)
            finally:
                startup.recent_digests = saved
        return ctx

    def test_a_due_refresh_mines_the_digests_and_stamps_without_adding(self):
        churn = {"signature": "make lint", "count": 4, "cost_kind": "prompt-churn"}
        covered = {
            "signature": "git status",
            "count": 9,
            "cost_kind": "covered (no churn)",
        }
        newest = {
            "sessions": [
                {"session_id": "s1", "hardening_candidates": [churn, covered]},
                {"session_id": "s2", "hardening_candidates": [churn]},
            ]
        }
        # s1 again in an older digest: a multi-day session counts once.
        older = {"sessions": [{"session_id": "s1", "hardening_candidates": [churn]}]}
        run = FakeRun(refresh_due=True)
        ctx = self._with_digests(run, [newest, older])
        step = next(s for s in ctx.steps if s["step"] == "allowlist-refresh")
        self.assertTrue(step["ok"])
        self.assertEqual(step["candidates"], ["make lint (8 calls)"])
        self.assertIn("from 2 session(s); stamped", step["line"])
        # Nothing is re-aggregated per session.
        self.assertFalse(
            any("--session-id" in c for c in tool_calls(run, "session_metrics.py"))
        )
        allow = tool_calls(run, "allowlist.py")
        self.assertIn([*allow[-1][:2], "refresh-record", "--added", "0"], allow)
        self.assertFalse(any("add" in c[2:3] for c in allow))

    def test_a_refresh_that_mined_nothing_is_not_stamped(self):
        run = FakeRun(refresh_due=True)
        ctx = self._with_digests(run, [])
        step = next(s for s in ctx.steps if s["step"] == "allowlist-refresh")
        self.assertFalse(step["ok"])
        self.assertFalse(
            any("refresh-record" in c for c in tool_calls(run, "allowlist.py"))
        )

    DIGEST_OUT = json.dumps(
        {
            "sessions": 3,
            "dollars": 42.5,
            "bedrock": 30.0,
            "subscription": 12.5,
            "flagged": 1,
            "path": f"{BASE}/.claude/session-metrics/digest-2026-10-08.md",
        }
    )

    def _digest_step(
        self, cost=(1, None), rates=(0, '{"services": {}}', ""), digest_rc=0
    ):
        report = {
            "tolerance": 0.15,
            "days": {
                "2026-10-06": {
                    "substrates": {},
                    "provisional": False,
                    "reconcile": {
                        "metered": 10.0,
                        "billed_matched": 11.0,
                        "drift": 0.01,
                        "flagged": False,
                    },
                },
                "2026-10-07": {"substrates": {}, "provisional": True, "reconcile": {}},
            },
        }
        base_run = FakeRun()
        seen: dict = {"rates": []}

        def run(cmd, timeout, cwd=None):
            name = Path(cmd[1]).name if len(cmd) > 1 else ""
            if name == "fleet_cost.py" and cmd[2] == "reconcile":
                return cost[0], cost[1] or json.dumps(report), "AWS expired"
            if name == "fleet_cost.py" and cmd[2] == "rates":
                seen["rates"].append(cmd[3])
                return rates
            if name == "session_metrics.py" and cmd[2] == "digest":
                path = Path(cmd[cmd.index("--calibration") + 1])
                seen["calibration"] = json.loads(path.read_text())
                seen["calibration_path"] = path
                seen["cmd"] = cmd
                return digest_rc, self.DIGEST_OUT, "digest broke"
            return base_run(cmd, timeout, cwd)

        ctx = make_ctx(run)
        ctx.data["previous_run"] = "2026-10-07T09:00:00+00:00"
        run_pass(ctx)
        return ctx, seen

    def test_the_digest_step_runs_after_cost_with_the_settled_days_calibration(self):
        ctx, seen = self._digest_step()
        names = [s["step"] for s in ctx.steps]
        self.assertLess(names.index("fleet-cost"), names.index("digest"))
        self.assertLess(names.index("digest"), names.index("purge"))
        step = next(s for s in ctx.steps if s["step"] == "digest")
        self.assertTrue(step["ok"])
        # A short head, its figures listed under it one per line.
        self.assertEqual(step["line"], "3 session(s)")
        self.assertEqual(
            step["parts"],
            [
                "Bedrock $30.00",
                "subscription $12.50 at Bedrock rates, not billed",
                "1 flagged line(s)",
                ".claude/session-metrics/digest-2026-10-08.md",
            ],
        )
        done = render({"ran_at": "x", "armed": True, "steps": [step]})
        self.assertIn("DONE (1)\n  digest  3 session(s)\n      Bedrock $30.00\n", done)
        # The settled day, never the provisional one.
        self.assertEqual(seen["rates"], ["2026-10-06"])
        cal = seen["calibration"]
        self.assertEqual(cal["day"], "2026-10-06")
        self.assertEqual(cal["reconcile"]["drift"], 0.01)
        self.assertEqual(cal["rates"], {"services": {}})
        cmd = seen["cmd"]
        self.assertEqual(cmd[cmd.index("--since") + 1], "2026-10-07T09:00:00+00:00")
        self.assertEqual(cmd[cmd.index("--base") + 1], BASE)
        # Without it the digest writes no CI section.
        self.assertIn("--ci", cmd)
        self.assertFalse(seen["calibration_path"].exists())

    def test_a_failed_cost_or_rates_read_still_digests_and_says_why(self):
        _, seen = self._digest_step(cost=(2, ""))
        self.assertIn("fleet-cost read failed", seen["calibration"]["error"])
        self.assertEqual(seen["rates"], [])
        _, seen = self._digest_step(rates=(2, "", "throttled"))
        self.assertIn("throttled", seen["calibration"]["rates_error"])

    def test_two_passes_on_one_settled_day_leave_one_row(self):
        ctx = make_ctx(FakeRun())
        calibration = {
            "day": "2026-10-06",
            "reconcile": {"metered": 10.0, "billed_matched": 11.0, "drift": 0.01},
            "rates": {"services": {}},
        }
        startup.record_true_up(ctx, calibration)
        calibration["reconcile"]["drift"] = 0.02
        startup.record_true_up(ctx, calibration)
        rows = startup.true_up.read(ctx.true_up_path)
        self.assertEqual([(r["day"], r["drift"]) for r in rows], [("2026-10-06", 0.02)])
        step = ctx.steps[-1]
        self.assertEqual((step["step"], step["ok"]), ("true-up", True))
        self.assertEqual(step["line"], "2026-10-06 recorded, drift +2.0%")

    def test_the_report_carries_the_lines_to_paste(self):
        ctx = make_ctx(FakeRun())
        rates = {"input": 1.0, "output": 2.0, "cache_read": 0.1, "cache_write_1h": 3}
        calibration = {
            "day": "2026-10-06",
            "reconcile": {"billed_matched": 11.0, "drift": 0.01},
            "rates": {
                "services": {
                    "a": {
                        "model": "claude-x-1",
                        "check": {"priced": None},
                        "rates": rates,
                    },
                    "b": {
                        "model": "claude-y-1",
                        "check": {"priced": 1.0, "matches": False},
                        "rates": rates,
                    },
                    "c": {
                        "model": "claude-z-1",
                        "check": {"priced": 1.0, "matches": True},
                        "rates": rates,
                    },
                }
            },
        }
        startup.record_true_up(ctx, calibration)
        step = ctx.steps[-1]
        self.assertEqual(step["kind"], startup.ATTENTION)
        self.assertEqual(
            step["parts"],
            [
                "claude-x-1 (no configured rate): paste `claude-x-1 1 2 0.1 3`",
                "claude-y-1 (rate missed): paste `claude-y-1 1 2 0.1 3`",
            ],
        )

    def test_a_failed_read_or_a_provisional_day_writes_no_row(self):
        cases = [
            ({"error": "the fleet-cost read failed this pass"}, "fleet-cost read"),
            ({"day": "2026-10-06", "rates_error": "throttled"}, "throttled"),
            (
                {"day": "2026-10-07", "reconcile": {"billed_matched": 1.0}},
                "not a settled day",
            ),
        ]
        for calibration, why in cases:
            ctx = make_ctx(FakeRun())
            startup.record_true_up(ctx, calibration)
            self.assertIsNone(startup.true_up.read(ctx.true_up_path))
            step = ctx.steps[-1]
            self.assertFalse(step["ok"])
            self.assertIn(why, step["line"])

    def test_the_pass_records_its_settled_day_before_the_digest(self):
        ctx, _ = self._digest_step(cost=(0, None))
        names = [s["step"] for s in ctx.steps]
        self.assertLess(names.index("true-up"), names.index("digest"))
        (row,) = startup.true_up.read(ctx.true_up_path)
        self.assertEqual(row["day"], "2026-10-06")

    def test_a_failed_digest_is_a_failed_line(self):
        ctx, _ = self._digest_step(digest_rc=1)
        step = next(s for s in ctx.steps if s["step"] == "digest")
        self.assertFalse(step["ok"])
        self.assertIn("digest broke", step["line"])

    def test_previous_run_reads_the_stamp(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "stamp.json"
            self.assertIsNone(startup.previous_run(path))
            path.write_text(json.dumps({"last_run": "2026-10-07T09:00:00+00:00"}))
            self.assertEqual(startup.previous_run(path), "2026-10-07T09:00:00+00:00")

    def _deps_step(self, rc: int, payload: dict | None):
        calls = []

        def run(cmd, timeout, cwd=None):
            calls.append(cmd)
            return rc, json.dumps(payload) if payload is not None else "", "boom"

        ctx = make_ctx(run)
        startup.step_deps(ctx)
        return calls, next(s for s in ctx.steps if s["step"] == "deps")

    def test_deps_step_prints_the_tool_line_with_its_state_beside_the_stamp(self):
        line = (
            "2 advisories (1 high, 1 moderate), 1 new / 0 resolved since the last run"
        )
        calls, step = self._deps_step(1, {"line": line, "errors": []})
        self.assertTrue(step["ok"])
        self.assertEqual(step["line"], line)
        # A split line: the head on the step line, the parts listed under it.
        head, parts = "2 advisories (1 high, 1 moderate)", ["1 new / 0 resolved"]
        rated = [{"id": "c", "severity": "high"}]
        _calls, step = self._deps_step(
            1,
            {
                "line": line,
                "head": head,
                "parts": parts,
                "errors": [],
                "findings": rated,
            },
        )
        self.assertEqual((step["line"], step["parts"]), (head, parts))
        look = render({"ran_at": "x", "armed": True, "steps": [step]})
        self.assertIn(f"  deps  {head}\n      1 new / 0 resolved\n", look)
        state = calls[0][calls[0].index("--state") + 1]
        self.assertEqual(state, str(Path(BASE) / ".claude" / startup.DEPS_STATE_NAME))
        listed = calls[0][calls[0].index("--advisories-out") + 1]
        self.assertEqual(
            listed, str(Path(BASE) / ".claude" / startup.DEPS_ADVISORIES_NAME)
        )

    def test_deps_is_attention_only_on_a_new_or_a_rated_advisory(self):
        unrated = [
            {"id": "a", "severity": "unrated"},
            {"id": "b", "severity": "warning"},
        ]
        old = {"new": [], "resolved": []}
        cases = [
            ({"findings": unrated, "delta": old}, startup.CLEAN),
            ({"findings": unrated, "delta": {"new": ["a"]}}, startup.ATTENTION),
            ({"findings": [{"id": "c", "severity": "moderate"}]}, startup.ATTENTION),
            ({"findings": [], "delta": None}, startup.CLEAN),
            # The advisory list, which `--json` keeps without `--full`: an
            # ignored rated row is no finding, a live one is.
            (
                {"advisories": [{"severity": "high", "ignored": True}], "delta": old},
                startup.CLEAN,
            ),
            (
                {"advisories": [{"severity": "high", "ignored": False}], "delta": old},
                startup.ATTENTION,
            ),
            # A pin whose comment hides its advisories needs a look too.
            (
                {"findings": [], "delta": old, "mismatched_pins": ["w:4"]},
                startup.ATTENTION,
            ),
            (
                {"findings": [], "delta": old, "unchecked_pins": ["w:8"]},
                startup.ATTENTION,
            ),
            # A stale base image is a newer build waiting to be taken.
            (
                {"findings": [], "delta": old, "stale_images": ["rust:1 -> @x"]},
                startup.ATTENTION,
            ),
        ]
        for payload, kind in cases:
            _calls, step = self._deps_step(1, {"line": "x", "errors": [], **payload})
            self.assertEqual(step["kind"], kind, payload)

    def test_deps_step_marks_a_failed_scanner(self):
        _calls, step = self._deps_step(
            2, {"line": "0 advisories (none); FAILED: pnpm: x", "errors": ["pnpm: x"]}
        )
        self.assertFalse(step["ok"])
        self.assertIn("FAILED", step["line"])

    def test_deps_step_tool_crash_is_a_line(self):
        _calls, step = self._deps_step(3, None)
        self.assertFalse(step["ok"])
        self.assertIn("deps_audit.py failed", step["line"])


class ProgressTests(unittest.TestCase):
    def run_two(self, cli_raises: bool):
        def run(cmd, timeout, cwd=None):
            if cli_raises and cmd[0] == "brew":
                raise RuntimeError("brew wedged")
            return 0, "", ""

        ticks = iter(range(0, 100, 2))
        drawn: list[tuple[str, str]] = []
        ctx = make_ctx(run)
        ctx.live = lambda a, b: drawn.append((a, b))
        ctx.clock = lambda: float(next(ticks))
        with contextlib.redirect_stdout(io.StringIO()) as out:
            with mock.patch.object(startup, "BAR_TICK", 60.0):
                result = run_pass(ctx, ("pull", "cli"))
        return drawn, out.getvalue(), result

    def test_each_step_redraws_both_lines_and_the_pass_clears_them(self):
        drawn, out, result = self.run_two(cli_raises=False)
        # The clock: pass 0; pull drawn from 2 at 4, run 6 to 8; cli drawn
        # from 10 at 12. No line per step: two lines redrawn, then cleared.
        self.assertEqual(
            drawn,
            [
                ("startup: [1/2] pull 2s", "startup: overall 4s"),
                ("startup: [2/2] cli 2s", "startup: overall 12s"),
                ("", ""),
            ],
        )
        # Progress never reaches stdout, which stays the report.
        self.assertEqual(out, "")
        self.assertFalse(any(e["failed"] for e in result["log"]))
        self.assertEqual(startup.render_log(result), "")

    def test_a_crashed_step_is_in_the_step_log_above_the_report(self):
        _, _, result = self.run_two(cli_raises=True)
        log = startup.render_log(result)
        lines = log.splitlines()
        self.assertEqual(lines[0], "Step log (1 failed)")
        self.assertEqual(lines[1], "  [1/2] pull      2.0s  ok")
        self.assertEqual(lines[2], "  [2/2] cli       2.0s  crashed")
        self.assertIn("upgrade the Claude Code CLI (per-call timeout 60s)", lines[3])
        self.assertIn("step crashed: RuntimeError: brew wedged", lines[4])
        report = startup.with_log(result, "REPORT")
        self.assertTrue(report.startswith("Step log") and report.endswith("\n\nREPORT"))

    def test_the_step_log_counts_failed_rows_but_not_gated_or_config_ones(self):
        def fake(rows):
            def step(ctx):
                for r in rows:
                    ctx.steps.append(r)

            return step

        cases = {
            "pull": [row("pull", "git pull failed", ok=False)],
            "cli": [row("board", "no PR set", ok=False, gated=True)],
            "config": [row("config", "1 missing", ok=False, config_missing=True)],
            # A quiet row's failure still prints the log, though it is no item.
            "parked": [row("parked", "Linear unreachable", ok=False)],
        }
        steps = tuple((name, fake(rows)) for name, rows in cases.items())
        ctx = make_ctx(lambda cmd, timeout, cwd=None: (0, "", ""))
        with mock.patch.object(startup, "STEPS", steps):
            result = run_pass(ctx)
        failed = {e["step"]: e["failed"] for e in result["log"]}
        self.assertEqual(
            failed, {"pull": True, "cli": False, "config": False, "parked": True}
        )
        log = startup.render_log(result)
        self.assertIn("Step log (2 failed)", log)
        self.assertIn("      pull  git pull failed (failed)", log)
        self.assertNotIn("no PR set", log)

    def test_a_preflight_skip_is_not_a_failed_step(self):
        ctx = make_ctx(lambda cmd, timeout, cwd=None: (0, "", ""))
        with mock.patch.object(
            startup, "preflight_skips", lambda auth: {"prs": "skipped — gh"}
        ):
            with mock.patch.object(
                startup, "auth_preflight", lambda c, aws: {"gh": "x"}
            ):
                ctx.preflight = True
                result = run_pass(ctx, ("prs",))
        self.assertEqual(
            result["log"][0] | {"first": 0, "last": 0},
            {
                "index": 1,
                "step": "prs",
                "elapsed": None,
                "crashed": False,
                "failed": False,
                "first": 0,
                "last": 0,
            },
        )

    def test_no_sink_is_silent(self):
        ctx = make_ctx(lambda cmd, timeout, cwd=None: (0, "", ""))
        with contextlib.redirect_stderr(io.StringIO()) as err:
            with contextlib.redirect_stdout(io.StringIO()) as out:
                run_pass(ctx, ("pull",))
        self.assertEqual((out.getvalue(), err.getvalue()), ("", ""))

    def test_start_lines_name_last_times_figure_and_completed_steps_carry_one(self):
        def run(cmd, timeout, cwd=None):
            if cmd[0] == "brew":
                raise RuntimeError("brew wedged")
            return 0, "", ""

        ticks = iter(range(0, 100, 2))
        drawn: list[tuple[str, str]] = []
        ctx = make_ctx(run)
        ctx.live = lambda a, b: drawn.append((a, b))
        ctx.clock = lambda: float(next(ticks))
        # `cli` crashed last time, so it has no figure to name.
        ctx.data["previous_durations"] = {"pull": 71.0}
        ctx.data["previous_elapsed"] = 230.0
        # A whole pass, shortened to `pull` and `cli`: only a whole pass
        # compares against the stamped total.
        with mock.patch.object(startup, "STEPS", startup.STEPS[:2]):
            with mock.patch.object(startup, "BAR_TICK", 60.0):
                result = run_pass(ctx)
        self.assertEqual(
            drawn[0],
            (
                "startup: [1/2] pull ▓░░░░░░░ 2s / ~71s",
                "startup: overall ▓░░░░░░░ 4s / ~3m50s",
            ),
        )
        self.assertEqual(drawn[1][0], "startup: [2/2] cli 2s")
        # The crashed step records no duration for the next pass.
        self.assertEqual(result["durations"], {"pull": 2.0})
        self.assertEqual((result["elapsed"], result["last_elapsed"]), (18.0, 230.0))
        self.assertIn(", 18s (last 3m50s)\n", render(result))

    def test_the_bar_fills_against_last_time_and_stays_full_past_it(self):
        self.assertEqual(
            startup.bar_line(6, 14, "notifications", 32, 71),
            "startup: [6/14] notifications ▓▓▓▓░░░░ 32s / ~71s",
        )
        self.assertEqual(
            startup.bar_line(6, 14, "notifications", 90, 71),
            "startup: [6/14] notifications ▓▓▓▓▓▓▓▓ 90s / ~71s",
        )
        self.assertEqual(
            startup.bar_line(6, 14, "notifications", 32, None),
            "startup: [6/14] notifications 32s",
        )
        # Not full a moment early: the last cell waits for last time's figure.
        self.assertEqual(
            startup.bar_line(6, 14, "notifications", 70, 71),
            "startup: [6/14] notifications ▓▓▓▓▓▓▓░ 70s / ~71s",
        )

    def test_a_prune_subset_names_no_whole_pass_total(self):
        ctx = make_ctx(lambda cmd, timeout, cwd=None: (0, "", ""))
        drawn: list[tuple[str, str]] = []
        ctx.live = lambda a, b: drawn.append((a, b))
        ctx.data["previous_elapsed"] = 250.0
        result = run_pass(ctx, ("pull",))
        self.assertNotIn("~", drawn[0][1])
        self.assertNotIn("last_elapsed", result)

    def test_overall_line_fills_against_the_last_total(self):
        self.assertEqual(
            startup.overall_line(70, 230), "startup: overall ▓▓▓░░░░░ 1m10s / ~3m50s"
        )
        self.assertEqual(startup.overall_line(70, None), "startup: overall 1m10s")

    def test_the_tty_writer_redraws_two_lines_and_returns_to_the_first(self):
        with contextlib.redirect_stderr(io.StringIO()) as err:
            with mock.patch.object(
                startup.shutil, "get_terminal_size", lambda: os.terminal_size((21, 5))
            ):
                startup.to_tty_lines("step line long and longer", "overall")
        # Cut one short of the width, so neither line wraps.
        clear = "\r\033[K"
        self.assertEqual(
            err.getvalue(), f"{clear}step line long and l\n{clear}overall\033[1A\r"
        )

    def test_a_slow_step_draws_the_bar_in_place_then_clears_it(self):
        drawn: list[tuple[str, str]] = []
        seen = threading.Event()

        def live(first, second):
            drawn.append((first, second))
            if "40s" in first:
                seen.set()

        def run(cmd, timeout, cwd=None):
            # Hold the step until the side thread has drawn once.
            seen.wait(5)
            return 0, "Already up to date.\n", ""

        ctx = make_ctx(run)
        ctx.live = live
        # The pass start, the step's start and its first draw read 0; every
        # tick after reads 40, so the side thread's redraw moves the bar.
        clock = iter([0.0] * 3 + [40.0] * 500)
        ctx.clock = lambda: next(clock)
        ctx.data["previous_durations"] = {"pull": 71.0}
        with mock.patch.object(startup, "BAR_TICK", 0.01):
            run_pass(ctx, ("pull",))
        self.assertTrue(seen.is_set())
        self.assertEqual(drawn[0][0], "startup: [1/1] pull ░░░░░░░░ 0s / ~71s")
        self.assertIn("startup: [1/1] pull ▓▓▓▓▓░░░ 40s / ~71s", [d[0] for d in drawn])
        self.assertEqual(drawn[-1], ("", ""))

    def test_no_live_writer_draws_no_bar(self):
        ctx = make_ctx(lambda cmd, timeout, cwd=None: (0, "", ""))
        with mock.patch.object(startup.threading, "Thread") as thread:
            run_pass(ctx, ("pull",))
        thread.assert_not_called()


def row(step, line="x", ok=True, **extra):
    return {"step": step, "ok": ok, "line": line, **extra}


# One record per row the pass writes, each in the state that needs something,
# with the kind and command its item must carry. A `None` kind makes no item.
ITEM_FIXTURE = [
    (row("auth", "gh auth status failed: expired", ok=False), "operator", None),
    (row("gh_scopes", "gh token lacks notifications", ok=False), "operator", None),
    (row("pull", "git pull failed", ok=False), "failed", ["step", "pull"]),
    (row("cli", "CLI upgrade failed", ok=False), "failed", ["step", "cli"]),
    # The PR set's retry runs the prune, which reads it and the board first.
    (row("prs", "PR list failed", ok=False), "failed", ["step", "prune"]),
    (
        row("notifications", "tool failed", ok=False),
        "failed",
        ["step", "notifications"],
    ),
    (row("lanes", "probe failed", ok=False), "failed", ["step", "lanes"]),
    (row("spend-cap", "fleet_cost.py failed", ok=False), "failed", ["step", "cost"]),
    (row("local-cost", "fleet_cost.py failed", ok=False), "failed", ["step", "cost"]),
    (row("digest", "0 session(s)", ok=False), "failed", ["step", "digest"]),
    (row("planning document", "not written: down", ok=False), "failed", ["run"]),
    (row("board", flags=["eng-1: canceled, PR open"]), "hand", None),
    (row("prune", skipped=["eng-2: live lock"], unmatched=[]), "hand", None),
    (row("fleet-cost", kind="attention", drift="drift: 12-07 past 15%"), "hand", None),
    (
        row("config", "1 required missing", ok=False, config_missing=True),
        "operator",
        None,
    ),
    (row("deny-rules", kind="attention", missing=["Read(~/.k)"]), "operator", None),
    (row("rate-ceiling", kind="attention", findings=["set X"]), "operator", None),
    (row("true-up", parts=["DROPSET_RATE_X=1"]), "operator", None),
    (
        row("hook-wiring", inert=["a.py", "b.py"]),
        "fix",
        ["startup_fixes.py", "wire", "a.py", "b.py"],
    ),
    (
        row("inline-deny", missing=["Bash(python3 -c:*)"]),
        "fix",
        ["startup_fixes.py", "deny", "Bash(python3 -c:*)"],
    ),
    (
        row("allowlist", cruft_rules=["Bash(ls:*)"]),
        "fix",
        ["allowlist.py", "remove", "Bash(ls:*)"],
    ),
    (
        row("allowlist-user", cruft_rules=["Bash(ls:*)"], settings="/h/s.json"),
        "fix",
        ["allowlist.py", "--settings", "/h/s.json", "remove", "Bash(ls:*)"],
    ),
    # An over-broad rule waits on the order guard, never a one-tick removal.
    (
        row("allowlist-user", over_broad=["Bash(python3:*)"], settings="/h/s.json"),
        None,
        None,
    ),
    (
        row("allowlist-refresh", kind="attention", candidates=["make lint (4 calls)"]),
        "fix",
        ["allowlist.py", "add", "Bash(make lint:*)"],
    ),
    (
        row(
            "purge",
            "900.0 MB to free",
            free_mb=900.0,
            apply_args=["--dropset-repo", "/b"],
            protected=True,
        ),
        "fix",
        ["prune_conversations.py", "--dropset-repo", "/b", "--apply"],
    ),
    # No open-PR set read: the apply would protect no branch, so none is offered.
    (
        row("purge", "900.0 MB to free", free_mb=900.0, apply_args=[], protected=False),
        None,
        None,
    ),
    # A disk fix's command names its id, so it is set at numbering, not here.
    (
        row(
            "disk",
            buckets=[{"kind": "fix", "text": "b", "fixes": [["uv-clean", None]]}],
        ),
        "fix",
        None,
    ),
    (row("disk", buckets=[{"kind": "operator", "text": "TM"}]), "operator", None),
    (row("disk", "probe failed", ok=False), "failed", ["step", "disk"]),
    (row("disk", buckets=[]), None, None),
    # A row whose input failed is that input's item, never its own.
    (row("board", "no PR set", ok=False, gated=True), None, None),
    (row("convention-refs", dangling=["a -> b"]), "hand", None),
    (row("fail-open", closed=["g.py"]), "hand", None),
    (row("mcp-servers", found=["setting .mcp.json: aws-docs"]), "hand", None),
    # Nothing found is no item: the line shows only when something is.
    (row("mcp-servers", found=[]), None, None),
    (row("mcp-servers", "mcp_audit.py failed", ok=False), "failed", ["step", "checks"]),
    (row("skill-size", near=["curate 95%"]), "hand", None),
    (row("planning", kind="attention", sections=["Notes 9000 OVER"]), "hand", None),
    (row("memory", kind="attention", findings=["stale"]), None, None),
    (row("parked", kind="changed"), None, None),
    (row("deps", ok=False), None, None),
    # A step the sign-in skipped is the sign-in's item, never its own.
    (row("prs", "skipped — gh", ok=False, gated=True), None, None),
    # Rows that need nothing make nothing.
    (row("purge", "120.0 MB to free", free_mb=120.0, apply_args=[]), None, None),
    (row("hook-wiring", inert=[]), None, None),
    (row("fleet-cost", kind="clean"), None, None),
    (row("prune", skipped=[], unmatched=[], held=["eng-3: held"]), None, None),
]


class ItemTests(unittest.TestCase):
    def test_operator_items_name_the_one_action(self):
        # Each operator-routed row says why it matters and where the one action
        # lands: the file or key it names.
        cases = [
            (
                row("true-up", "12-14 recorded", parts=["m: paste `X=1`"]),
                ["`models.rates`", ".claude/config/dev.toml"],
            ),
            (
                row("deny-rules", kind="attention", missing=["Read(~/.k)"]),
                ["mainnet keys", "permissions.deny", "~/.claude/settings.json"],
            ),
            (
                row("config", "MISSING a.b", ok=False, config_missing=True),
                ["MISSING key", ".claude/config/dev.toml", "dev.manifest.json"],
            ),
            (
                row("gh_scopes", "gh token lacks notifications", ok=False),
                ["skipped until it is granted"],
            ),
        ]
        for record, words in cases:
            with self.subTest(row=record["step"]):
                (item,) = startup.row_items(record)
                self.assertEqual(item["kind"], "operator")
                for word in words:
                    self.assertIn(word, item["text"])

    def test_linear_sign_in_names_the_key_and_where_to_set_it(self):
        line, ok = startup.auth_line({"gh": None, "linear": "no key", "aws": None})
        self.assertFalse(ok)
        self.assertIn("DROPSET_LINEAR_API_KEY in the shell", line)

    def test_every_row_maps_to_its_kind_and_command(self):
        for record, kind, command in ITEM_FIXTURE:
            with self.subTest(row=record["step"], line=record["line"]):
                items = startup.row_items(record)
                if kind is None:
                    self.assertEqual(items, [])
                    continue
                self.assertEqual([i["kind"] for i in items], [kind])
                if command is None:
                    self.assertNotIn("command", items[0])
                else:
                    tool = command[0] if command[0].endswith(".py") else "startup.py"
                    rest = command[1:] if command[0].endswith(".py") else command
                    self.assertEqual(
                        items[0]["command"],
                        ["python3", f".claude/tools/{tool}", *rest],
                    )

    def test_every_failed_retry_names_a_step_the_cli_accepts(self):
        steps = {name for name, _ in startup.STEPS}
        rows = set(startup.ROW_STEP) | {r["step"] for r, _, _ in ITEM_FIXTURE}
        for name in sorted(rows - {"planning document"}):
            with self.subTest(row=name):
                items = startup.row_items(row(name, ok=False))
                if not items or items[0]["kind"] != "failed":
                    continue
                self.assertIn(items[0]["command"][-1], steps)

    def test_the_purge_row_says_whether_open_branches_were_read(self):
        def run(cmd, timeout, cwd=None):
            return 0, "  TOTAL to free: 900.0 MB\n", ""

        ctx = make_ctx(run)
        startup.step_purge(ctx)
        ctx.data["open_branches"] = ["eng-1"]
        startup.step_purge(ctx)
        first, second = ctx.steps
        self.assertEqual((first["protected"], second["protected"]), (False, True))
        self.assertIn("--protected-branch", second["apply_args"])
        self.assertEqual(startup.row_items(first), [])
        self.assertEqual(startup.row_items(second)[0]["kind"], "fix")

    MANIFEST = (
        "purge-conversations — dry run (nothing deleted)\n\n"
        "  daily counters (older than 14 days): 3 file(s), 0.0 MB\n"
        "    - schedule-cycle-20261001 (0.0 MB)\n"
        "  launch markers (issue resolved, 14 quiet days): 2 file(s), 0.0 MB\n"
        "    - 10: 2 file(s)\n"
        "  TOTAL to free: 0.0 MB\n"
        "  kept: 1\n"
    )

    def _purge(self, lookup):
        calls = []

        def run(cmd, timeout, cwd=None):
            calls.append(cmd)
            return 0, self.MANIFEST, ""

        with tempfile.TemporaryDirectory(dir=_SCRATCH.name) as tmp:
            state = Path(tmp) / substrate_purge.SUBSTRATE_DIR
            state.mkdir(parents=True)
            for name in ("10", "10.token", "11", "12.class", "eng-13"):
                (state / name).write_text("x\n", encoding="utf-8")
            ctx = make_ctx(run, lookup=lookup)
            ctx.base = Path(tmp)
            startup.step_purge(ctx)
        return ctx.steps[0], calls[0]

    def test_the_purge_passes_only_the_resolved_marker_numbers(self):
        asked = []

        def lookup(nums):
            asked.append(nums)
            return {10: "completed", 11: "started", 12: "canceled"}

        step, cmd = self._purge(lookup)
        self.assertEqual(asked, [[10, 11, 12, 13]])
        self.assertIn("--resolved-issues=10,12", cmd)
        self.assertIn("--resolved-issues=10,12", step["apply_args"])
        self.assertEqual(
            step["parts"],
            [
                "daily counters (older than 14 days): 3 file(s), 0.0 MB",
                "launch markers (issue resolved, 14 quiet days): 2 file(s), 0.0 MB",
            ],
        )

    def test_an_unread_status_passes_no_marker_and_says_so(self):
        def lookup(nums):
            raise RuntimeError("timeout")

        step, cmd = self._purge(lookup)
        self.assertFalse(any(a.startswith("--resolved-issues") for a in cmd))
        self.assertIn(
            "launch markers held: Linear unreachable (timeout)", step["parts"]
        )

    def test_a_disk_fix_runs_through_the_item_runner_by_its_id(self):
        fix = {"kind": "fix", "text": "uv: 6 GB", "fixes": [["uv-clean", None]]}
        items = startup.auditor_items(
            [
                row("board", flags=["one"]),
                row("disk", buckets=[{"kind": "operator", "text": "TM"}, fix]),
            ]
        )
        self.assertEqual([i["kind"] for i in items], ["hand", "operator", "fix"])
        self.assertEqual(
            items[2]["command"],
            ["python3", ".claude/tools/startup_fixes.py", "disk", "3"],
        )
        self.assertEqual(items[2]["fixes"], [["uv-clean", None]])
        self.assertEqual(items[2]["text"], "disk: uv: 6 GB")
        self.assertNotIn("command", items[1])

    def test_the_disk_step_records_the_reports_buckets(self):
        report = {
            "headline": "Disk: 80 GB free on / (90% used) — LOW",
            "items": [{"kind": "fix", "text": "b", "fixes": [["uv-clean", None]]}],
        }
        seen = []

        def run(cmd, timeout, cwd=None):
            seen.append(cmd)
            return 0, json.dumps(report), ""

        ctx = make_ctx(run)
        startup.step_disk(ctx)
        (step,) = ctx.steps
        self.assertEqual(step["kind"], "attention")
        self.assertEqual(step["buckets"], report["items"])
        self.assertIn("1 bucket(s) to clear", step["line"])
        self.assertIn("--json", seen[0])
        # A clean disk is a roll-call name; a crashed report is a failed row.
        ctx = make_ctx(
            lambda cmd, timeout, cwd=None: (0, '{"headline": "D", "items": []}', "")
        )
        startup.step_disk(ctx)
        self.assertEqual(ctx.steps[0]["kind"], "clean")
        ctx = make_ctx(lambda cmd, timeout, cwd=None: (1, "", "Traceback"))
        startup.step_disk(ctx)
        self.assertFalse(ctx.steps[0]["ok"])
        # Every probe timed out: no bucket, but never a clean disk.
        timed_out = '{"headline": "D", "items": [], "unavailable": 12}'
        ctx = make_ctx(lambda cmd, timeout, cwd=None: (0, timed_out, ""))
        startup.step_disk(ctx)
        self.assertEqual(ctx.steps[0]["kind"], "attention")
        self.assertIn("12 probe(s) unavailable", ctx.steps[0]["line"])
        self.assertEqual(startup.row_items(ctx.steps[0]), [])

    def test_items_are_numbered_in_record_order(self):
        items = startup.auditor_items(
            [
                row("board", flags=["one", "two"]),
                row("pull", ok=False),
                row("parked"),
            ]
        )
        self.assertEqual([i["id"] for i in items], [1, 2, 3])
        self.assertEqual(
            [(i["row"], i["kind"]) for i in items],
            [("board", "hand"), ("board", "hand"), ("pull", "failed")],
        )
        self.assertEqual(items[0]["text"], "board: one")

    def test_the_item_list_prints_aligned_and_nests_detail_in_the_doc(self):
        items = startup.auditor_items(
            [
                row("hook-wiring", inert=["a.py"]),
                row("rate-ceiling", "3 rates", kind="attention", findings=["set X"]),
            ]
        )
        self.assertEqual(
            startup.item_lines(items, doc=False),
            [
                "1.  fix       hook-wiring: 1 guard(s) cannot fire",
                "2.  operator  rate-ceiling: 3 rates",
            ],
        )
        self.assertEqual(
            startup.item_lines(items, doc=True),
            [
                "1. fix: hook-wiring: 1 guard(s) cannot fire",
                "   - a.py",
                "2. operator: rate-ceiling: 3 rates",
                "   - set X",
            ],
        )
        self.assertEqual(startup.item_lines([], doc=False), ["nothing"])


class RecheckTests(unittest.TestCase):
    def test_a_ticked_row_reruns_its_own_step_and_what_it_reads(self):
        items = [
            {"row": "hook-wiring"},
            {"row": "allowlist"},
            {"row": "board"},
            {"row": "auth"},
        ]
        self.assertEqual(
            startup.recheck_steps(items), ("prs", "board", "prune", "checks")
        )
        self.assertIsNone(startup.item_step("planning document"))
        self.assertEqual(startup.recheck_steps([{"row": "auth"}]), ())

    def test_each_ticked_item_reads_open_cleared_or_unchecked(self):
        ticked = startup.auditor_items(
            [
                row("hook-wiring", inert=["a.py", "b.py"]),
                row("allowlist", cruft_rules=["Bash(x:*)", "Bash(y:*)"]),
                row(
                    "disk", buckets=[{"kind": "fix", "text": "uv: 6 GB", "fixes": [1]}]
                ),
            ]
        )
        ticked.append({"id": 9, "row": "auth", "kind": "operator", "text": "gh"})
        rows = [
            row("hook-wiring", inert=["b.py"]),
            row("allowlist", cruft_rules=["Bash(y:*)"]),
            row("disk", buckets=[{"kind": "fix", "text": "uv: 2 GB", "fixes": [1]}]),
        ]
        verdicts = startup.recheck_verdicts(ticked, rows)
        self.assertEqual(
            [(v["row"], v["status"]) for v in verdicts],
            [
                ("hook-wiring", "open"),
                ("allowlist", "cleared"),
                ("allowlist", "open"),
                ("disk", "open"),
                ("auth", "unchecked"),
            ],
        )
        self.assertEqual(verdicts[0]["now"], "hook-wiring: 1 guard(s) cannot fire")
        lines = startup.recheck_lines(verdicts)
        self.assertEqual(lines[1], "2.  cleared    allowlist: remove Bash(x:*)")
        self.assertEqual(lines[-1], "4 of 5 still open or unchecked")

    def test_a_row_not_recorded_healthy_leaves_its_items_unchecked(self):
        ticked = startup.auditor_items(
            [
                row("hook-wiring", inert=["a.py"]),
                row("board", flags=["one"]),
                row("disk", buckets=[{"kind": "fix", "text": "a", "fixes": [1]}]),
            ]
        )
        rows = [
            # The checks step crashed: only its own row, no hook-wiring row.
            row("checks", ok=False),
            # The sign-in preflight gated the board.
            row("board", gated=True),
            row("disk", ok=False),
        ]
        verdicts = startup.recheck_verdicts(ticked, rows)
        self.assertEqual([v["status"] for v in verdicts], ["unchecked"] * 3)
        self.assertEqual(startup.recheck_verdicts(ticked, [])[0]["status"], "unchecked")

    def test_a_ticked_failed_row_that_fails_again_is_open(self):
        ticked = startup.auditor_items([row("cost", ok=False)])
        self.assertEqual(ticked[0]["kind"], "failed")
        (again,) = startup.recheck_verdicts(ticked, [row("cost", "y", ok=False)])
        self.assertEqual((again["status"], again["now"]), ("open", "cost: y"))
        (fixed,) = startup.recheck_verdicts(ticked, [row("cost")])
        self.assertEqual(fixed["status"], "cleared")

    def test_a_figure_names_the_item_outside_the_count_rows(self):
        ticked = startup.auditor_items(
            [
                row("board", flags=["ENG-1 stale"]),
                row("convention-refs", "2 dangling", dangling=["a.md", "b.md"]),
            ]
        )
        rows = [
            row("board", flags=["ENG-2 stale"]),
            row("convention-refs", "1 dangling", dangling=["b.md"]),
        ]
        verdicts = startup.recheck_verdicts(ticked, rows)
        # Another issue's flag is not this one; a shared detail name is.
        self.assertEqual([v["status"] for v in verdicts], ["cleared", "open"])


class BriefTests(unittest.TestCase):
    def result(self):
        return {
            "ran_at": "2026-12-09T13:02:00+00:00",
            "armed": True,
            "elapsed": 220.0,
            "last_elapsed": 235.0,
            "auth": {"gh": None, "linear": None, "aws": "aws sts failed: expired"},
            "steps": [
                row("auth", "aws down", ok=False),
                row("pull", "main already current", kind="clean"),
                row("parked", "Session pending 3 (up 1)", kind="changed"),
                row("hook-wiring", inert=["a.py"]),
                row(
                    "fleet-cost",
                    kind="clean",
                    drift="drift: no settled day past 15% (12-07 at 4.5%)",
                ),
            ],
        }

    def test_the_terminal_print_has_two_blocks_and_no_items(self):
        text = startup.render_brief(self.result())
        blocks = text.split("\n\n")
        self.assertTrue(blocks[0].startswith("Startup 12-09 "))
        self.assertEqual(blocks[1], "Sign-ins")
        self.assertEqual(
            blocks[2],
            "- AWS: aws sts failed: expired; run: "
            "aws sso login --use-device-code\n"
            "- GitHub: Ok\n- Linear: Ok",
        )
        self.assertEqual(blocks[3], "Cost")
        self.assertIn("Drift: no settled day past 15% (12-07 at 4.5%)", blocks[4])
        self.assertEqual(len(blocks), 5)
        # No item block, DONE or CLEAN block, and no parked line.
        for gone in (
            "For the auditor",
            "hook-wiring",
            "DONE",
            "CLEAN",
            "NEEDS A LOOK",
            "Session pending",
        ):
            self.assertNotIn(gone, text)

    def test_the_document_copy_keeps_the_items(self):
        blocks = startup.render_brief(self.result(), doc=True).split("\n\n")
        self.assertEqual(blocks[5], "**For the auditor**")
        self.assertIn("1. operator: aws down", blocks[6])
        self.assertIn("2. fix: hook-wiring: 1 guard(s) cannot fire", blocks[6])

    def test_bold_on_a_terminal_and_markdown_bold_in_the_doc(self):
        tty = startup.render_brief(self.result(), bold=startup.terminal_bold)
        self.assertIn("\033[1mSign-ins\033[0m", tty)
        self.assertNotIn("**", tty)
        doc = startup.defang(startup.render_brief(self.result(), doc=True))
        for heading in ("**Sign-ins**", "**Cost**", "**For the auditor**"):
            self.assertIn(f"\n{heading}\n", doc)
        # The doc copy is still readable by the auditor's section read.
        spliced = startup.splice_section("# Planning\n", startup.REPORT_HEADING, doc)
        self.assertIn("**For the auditor**", spliced)

    def test_a_successful_credits_read_prints_the_block_in_both_copies(self):
        result = self.result()
        result["steps"].append(
            row(
                "credits",
                "1 live credit(s)",
                credits={
                    "live": 1,
                    "left": 4000.0,
                    "spent": 1000.0,
                    "initial": 5000.0,
                    "closed_left": 4100.0,
                    "expires": "2027-06-30",
                    "estimated": True,
                },
            )
        )
        text = startup.render_brief(result)
        for want in ("CREDITS", "$4,000 of $5,000", "$1,000", "2027-06-30"):
            self.assertIn(want, text)
        doc = startup.defang(startup.render_brief(result, doc=True))
        spliced = startup.splice_section("# Planning\n", startup.REPORT_HEADING, doc)
        for want in ("CREDITS", "- left $4,000 of $5,000", "- expires 2027-06-30"):
            self.assertIn(want, spliced)

    def test_a_missing_gh_scope_rides_the_github_line(self):
        result = self.result()
        result["steps"].append(
            row("gh_scopes", "gh token lacks notifications", ok=False)
        )
        self.assertIn(
            "- GitHub: Ok; gh token lacks notifications",
            startup.render_brief(result),
        )

    def test_sign_ins_never_probed_say_not_checked(self):
        text = startup.render_brief({"ran_at": "t", "armed": False, "steps": []})
        self.assertIn("- AWS: not checked\n- GitHub: not checked", text)
        doc = startup.render_brief(
            {"ran_at": "t", "armed": False, "steps": []}, doc=True
        )
        self.assertTrue(doc.endswith("**For the auditor**\n\n- nothing"))


class PreflightTests(unittest.TestCase):
    def fake(self, gh_rc=0, aws_rc=0, gh_err=""):
        calls = []

        def run(cmd, timeout, cwd=None):
            calls.append(cmd)
            if cmd[:3] == ["gh", "auth", "status"]:
                return gh_rc, "", gh_err
            if cmd[:3] == ["aws", "sts", "get-caller-identity"]:
                return aws_rc, "", "Error when retrieving token from sso: expired"
            return 0, "", ""

        return run, calls

    def test_everything_signed_in_skips_nothing(self):
        run, _ = self.fake()
        with mock.patch.dict(os.environ, {"DROPSET_LINEAR_API_KEY": "k"}):
            ctx = make_ctx(run)
            ctx.preflight = True
            run_pass(ctx, ("pull",))
        self.assertTrue(ctx.steps[0]["ok"])
        self.assertEqual(ctx.steps[0]["step"], "auth")

    def test_a_signed_out_gh_skips_its_steps_and_the_digest_ci_section(self):
        run, calls = self.fake(
            gh_rc=1,
            gh_err="github.com\n  X Failed to log in to github.com: token is invalid",
        )
        with mock.patch.dict(os.environ, {"DROPSET_LINEAR_API_KEY": "k"}):
            ctx = make_ctx(run)
            ctx.preflight = True
            result = run_pass(ctx, ("prs", "board", "notifications", "deps", "digest"))
        auth = ctx.steps[0]
        self.assertFalse(auth["ok"])
        self.assertIn("token is invalid", auth["line"])
        self.assertIn("gh auth login", auth["line"])
        skipped = {s["step"] for s in ctx.steps if s["line"].startswith("skipped")}
        # `board` skips with gh's reason, not its own "no PR set" failure.
        self.assertEqual(set(skipped), {"prs", "board", "notifications", "deps"})
        # No gated step ever reached its tool.
        self.assertFalse([c for c in calls if c[:3] == ["gh", "pr", "list"]])
        digests = [
            c for c in calls if len(c) > 1 and c[1].endswith("session_metrics.py")
        ]
        self.assertTrue(digests)
        self.assertNotIn("--ci", digests[0])
        self.assertNotIn("prs", result["durations"])
        self.assertEqual(result["auth"]["gh"].split(":")[0], "gh auth status failed")

    def test_a_timed_out_gh_reads_as_a_timeout(self):
        run, _ = self.fake(gh_rc=124)
        with mock.patch.dict(os.environ, {"DROPSET_LINEAR_API_KEY": "k"}):
            auth = startup.auth_preflight(make_ctx(run))
        self.assertIn("timed out after 15s", auth["gh"])

    def test_a_missing_linear_key_and_an_expired_aws_session_skip_their_steps(self):
        run, _ = self.fake(aws_rc=255)
        env = {k: v for k, v in os.environ.items() if k != "DROPSET_LINEAR_API_KEY"}
        with mock.patch.dict(os.environ, env, clear=True):
            auth = startup.auth_preflight(make_ctx(run))
        self.assertIn("DROPSET_LINEAR_API_KEY is unset", auth["linear"])
        self.assertIn("expired", auth["aws"])
        # AWS gates no whole step: the reconcile is skipped inside `step_cost`.
        # The prune reads status from Linear, so it skips too, fail closed.
        self.assertEqual(
            set(startup.preflight_skips(auth)),
            {"board", "prune", "parked", "planning"},
        )

    def test_an_expired_aws_session_skips_the_reconcile_but_keeps_the_local_day(self):
        run, calls = self.fake(aws_rc=255)
        with mock.patch.dict(os.environ, {"DROPSET_LINEAR_API_KEY": "k"}):
            ctx = make_ctx(run)
            ctx.preflight = True
            run_pass(ctx, ("cost",))
        lines = {s["step"]: s["line"] for s in ctx.steps}
        self.assertTrue(lines["fleet-cost"].startswith("skipped — aws sts"))
        # The spend line and the ceiling check each say they did not run.
        for step in ("spend-cap", "rate-ceiling"):
            self.assertTrue(lines[step].startswith("did not run — aws sts"), step)
        cost_calls = [c for c in calls if len(c) > 1 and c[1].endswith("fleet_cost.py")]
        self.assertEqual([c[2] for c in cost_calls], ["local"])

    def test_a_pass_with_no_cost_step_never_probes_aws(self):
        run, calls = self.fake()
        with mock.patch.dict(os.environ, {"DROPSET_LINEAR_API_KEY": "k"}):
            ctx = make_ctx(run)
            ctx.preflight = True
            run_pass(ctx, startup.PRUNE_STEPS)
        self.assertFalse([c for c in calls if c[0] == "aws"])
        self.assertNotIn("AWS", ctx.steps[0]["line"])

    def test_gh_is_probed_for_the_active_account_only(self):
        run, calls = self.fake()
        with mock.patch.dict(os.environ, {"DROPSET_LINEAR_API_KEY": "k"}):
            startup.auth_preflight(make_ctx(run), aws=False)
        self.assertIn(["gh", "auth", "status", "--active"], calls)

    def test_the_aws_probe_honors_the_configured_profile(self):
        run, calls = self.fake()
        dev_config_fixture.use(self, {"aws.profile": "ops"})
        with mock.patch.dict(os.environ, {"DROPSET_LINEAR_API_KEY": "k"}):
            startup.auth_preflight(make_ctx(run))
        aws = next(c for c in calls if c[0] == "aws")
        self.assertEqual(aws[-2:], ["--profile", "ops"])

    def test_an_unreadable_dev_config_skips_the_aws_probe_naming_it(self):
        # A string is no valid toggle, so the whole file fails validation.
        run, calls = self.fake()
        dev_config_fixture.use(self, {"node.deployed": "yes"})
        with mock.patch.dict(os.environ, {"DROPSET_LINEAR_API_KEY": "k"}):
            found = startup.auth_preflight(make_ctx(run))
        self.assertFalse([c for c in calls if c[0] == "aws"])
        self.assertIn("node.deployed", found["aws"])


ALL_SCOPES = "  - Token scopes: 'gist', 'notifications', 'read:org', 'repo', 'workflow'"
NO_NOTIFY = "  - Token scopes: 'gist', 'read:org', 'repo', 'workflow'"
FINE_GRAINED = (
    "  ✓ Logged in to github.com account a (keyring)\n  - Token: github_pat_**"
)


class ScopePreflightTests(unittest.TestCase):
    """The gh token's scopes against the one needed set, with a fake runner
    answering `gh auth status` in turn and a fake attended refresh."""

    def pass_with(self, *statuses, refresh=None):
        replies = list(statuses)
        calls = []

        def run(cmd, timeout, cwd=None):
            calls.append(cmd)
            if cmd[:3] == ["gh", "auth", "status"]:
                return 0, replies.pop(0) if len(replies) > 1 else replies[0], ""
            return 0, "", ""

        with mock.patch.dict(os.environ, {"DROPSET_LINEAR_API_KEY": "k"}):
            ctx = make_ctx(run)
            ctx.preflight = True
            ctx.refresh = refresh
            run_pass(ctx, ("pull",))
        return ctx, calls

    def looks(self, ctx):
        return [s["line"] for s in ctx.steps if s["step"] == "gh_scopes"]

    def test_every_needed_scope_present_adds_no_line_and_no_prompt(self):
        refreshed = []
        ctx, _ = self.pass_with(ALL_SCOPES, refresh=refreshed.append)
        self.assertEqual(self.looks(ctx), [])
        self.assertEqual(refreshed, [])
        self.assertEqual(ctx.steps[0]["line"], "gh signed in, Linear key present")

    def test_a_missing_scope_unattended_names_the_command_and_runs_nothing(self):
        ctx, calls = self.pass_with(NO_NOTIFY)
        [line] = self.looks(ctx)
        self.assertIn("gh auth refresh -h github.com -s notifications", line)
        rec = next(s for s in ctx.steps if s["step"] == "gh_scopes")
        self.assertFalse(rec["ok"])
        self.assertFalse([c for c in calls if c[:3] == ["gh", "auth", "refresh"]])

    def test_every_missing_scope_is_in_the_one_command(self):
        ctx, _ = self.pass_with("  - Token scopes: 'repo'")
        [line] = self.looks(ctx)
        self.assertIn("-s read:org,workflow,notifications", line)

    def test_an_attended_missing_scope_runs_the_refresh_and_re_reads(self):
        ran = []

        def refresh(argv):
            ran.append(argv)
            return 0

        ctx, _ = self.pass_with(NO_NOTIFY, ALL_SCOPES, refresh=refresh)
        self.assertEqual(
            ran, [["gh", "auth", "refresh", "-h", "github.com", "-s", "notifications"]]
        )
        self.assertEqual(self.looks(ctx), [])
        self.assertEqual(ctx.data["gh_scopes"], "present")

    def test_a_failed_refresh_is_the_line_and_the_pass_carries_on(self):
        ctx, _ = self.pass_with(NO_NOTIFY, refresh=lambda argv: 130)
        [line] = self.looks(ctx)
        self.assertIn("exited 130", line)
        self.assertIn("gh auth refresh -h github.com -s notifications", line)
        self.assertIn("pull", [s["step"] for s in ctx.steps])

    def test_a_refresh_that_leaves_a_scope_missing_is_the_line(self):
        ctx, _ = self.pass_with(NO_NOTIFY, NO_NOTIFY, refresh=lambda argv: 0)
        [line] = self.looks(ctx)
        self.assertIn("still lacks notifications", line)

    def test_a_failed_re_read_says_so_rather_than_still_lacking(self):
        replies = [(0, NO_NOTIFY, ""), (124, "", "")]

        def run(cmd, timeout, cwd=None):
            if cmd[:3] == ["gh", "auth", "status"]:
                return replies.pop(0)
            return 0, "", ""

        with mock.patch.dict(os.environ, {"DROPSET_LINEAR_API_KEY": "k"}):
            ctx = make_ctx(run)
            ctx.preflight = True
            ctx.refresh = lambda argv: 0
            run_pass(ctx, ("pull",))
        [line] = self.looks(ctx)
        self.assertIn("re-read failed (exit 124)", line)
        self.assertNotIn("still lacks", line)

    def test_a_fine_grained_token_is_unknown_never_missing(self):
        refreshed = []
        ctx, _ = self.pass_with(FINE_GRAINED, refresh=refreshed.append)
        self.assertEqual(self.looks(ctx), [])
        self.assertEqual(refreshed, [])
        self.assertIn("scopes unknown", ctx.steps[0]["line"])
        self.assertTrue(ctx.steps[0]["ok"])

    def test_a_signed_out_gh_checks_no_scopes(self):
        def run(cmd, timeout, cwd=None):
            return (1, "", "not logged in") if cmd[0] == "gh" else (0, "", "")

        with mock.patch.dict(os.environ, {"DROPSET_LINEAR_API_KEY": "k"}):
            ctx = make_ctx(run)
            ctx.preflight = True
            run_pass(ctx, ("pull",))
        self.assertEqual(self.looks(ctx), [])
        self.assertNotIn("gh_scopes", ctx.data)


class InteractiveRefreshTests(unittest.TestCase):
    ARGV = ["gh", "auth", "refresh", "-h", "github.com", "-s", "notifications"]

    def test_prompts_are_enabled_for_the_child(self):
        done = mock.Mock(returncode=0)
        with mock.patch.dict(os.environ, {"GH_PROMPT_DISABLED": "1"}):
            with mock.patch.object(startup.subprocess, "run", return_value=done) as r:
                self.assertEqual(startup.interactive_refresh(self.ARGV), 0)
        self.assertNotIn("GH_PROMPT_DISABLED", r.call_args.kwargs["env"])
        self.assertEqual(r.call_args.kwargs["timeout"], startup.TIMEOUT_REFRESH)

    def test_each_failure_is_an_exit_code_never_a_raise(self):
        cases = [
            (startup.subprocess.TimeoutExpired(self.ARGV, 1), 124),
            (KeyboardInterrupt(), 130),
            (FileNotFoundError("gh"), 127),
        ]
        for exc, code in cases:
            with mock.patch.object(startup.subprocess, "run", side_effect=exc):
                self.assertEqual(startup.interactive_refresh(self.ARGV), code)


class WriteReportTests(unittest.TestCase):
    def test_the_report_is_made_safe_spliced_and_written(self):
        posted = {}
        doc = "# Planning\n\nintro\n"
        saved = (
            planning_doc.fetch,
            startup.linear_api.post,
            startup.linear_api.env_var,
        )
        planning_doc.fetch = lambda key, doc_id: ("Planning", doc)

        def post(key, query, variables, **kw):
            posted.update(variables)
            return {"documentUpdate": {"success": True}}

        startup.linear_api.post = post
        startup.linear_api.env_var = lambda name, **kw: "x"
        try:
            startup.write_report(
                "- allowlist: settings.local.json flagged `Bash(rm:*)`"
            )
        finally:
            planning_doc.fetch, startup.linear_api.post, startup.linear_api.env_var = (
                saved
            )
        content = posted["content"]
        self.assertTrue(content.startswith("# Planning\n\nintro\n"))
        self.assertIn(REPORT_END, content)
        self.assertNotIn(".json", content)
        self.assertNotIn("`", content)
        self.assertNotIn("*", content)


class CliTests(unittest.TestCase):
    def setUp(self):
        self.saved = (startup.check_base, startup.run_pass, startup.write_report)

    def tearDown(self):
        startup.check_base, startup.run_pass, startup.write_report = self.saved

    def test_a_refused_base_exits_two(self):
        startup.check_base = lambda run, cwd: (None, [], "not the base")
        with contextlib.redirect_stderr(io.StringIO()) as err:
            self.assertEqual(startup.run(["startup.py", "run"]), 2)
        self.assertIn("refused", err.getvalue())

    def test_the_daily_pass_always_dismisses_and_prune_only_under_apply(self):
        # The pre-launch's notifications line reads "dismissed": `run` arms the
        # dismissal and never the prune, while `prune` arms both
        # steps on its own --apply alone.
        with tempfile.TemporaryDirectory() as d:
            base = Path(d)
            (base / ".claude").mkdir()
            startup.check_base = lambda run, cwd: (base, [], "")
            startup.write_report = lambda report: None
            seen = []

            def fake_pass(ctx, only=None):
                seen.append((ctx.armed, ctx.dismiss))
                return {"ran_at": "t", "armed": ctx.armed, "steps": []}

            startup.run_pass = fake_pass
            invocations = (["run", "--no-doc"], ["prune"], ["prune", "--apply"])
            with contextlib.redirect_stdout(io.StringIO()):
                for argv in invocations:
                    startup.run(["startup.py", *argv])
        self.assertEqual(seen, [(False, True), (False, False), (True, True)])

    def test_the_retired_env_names_arm_nothing(self):
        # A shell still exporting either retired name changes nothing: `run`
        # builds its context disarmed, and that disarmed context's steps
        # prune dry and never pass `--private-apply`.
        with tempfile.TemporaryDirectory() as d:
            base = Path(d)
            (base / ".claude").mkdir()
            startup.check_base = lambda run, cwd: (base, [], "")
            startup.write_report = lambda report: None
            seen = []

            def fake_pass(ctx, only=None):
                seen.append(ctx.armed)
                return {"ran_at": "t", "armed": ctx.armed, "steps": []}

            startup.run_pass = fake_pass
            env = {"DROPSET_STARTUP_ARMED": "1", "DROPSET_SKIP_STARTUP": "1"}
            with mock.patch.dict(os.environ, env):
                with contextlib.redirect_stdout(io.StringIO()):
                    startup.run(["startup.py", "run", "--no-doc"])
        self.assertEqual(seen, [False])
        run = FakeRun()
        with mock.patch.dict(os.environ, env):
            run_pass(make_ctx(run, armed=False))
        self.assertIn("--dry-run", tool_calls(run, "prune_worktrees.py")[0])
        for call in tool_calls(run, "cargo_lanes.py"):
            self.assertNotIn("--private-apply", call)

    def test_a_written_report_stamps_the_run(self):
        with tempfile.TemporaryDirectory() as d:
            base = Path(d)
            (base / ".claude").mkdir()
            startup.check_base = lambda run, cwd: (base, [], "")
            startup.run_pass = lambda ctx: {"ran_at": "t", "armed": False, "steps": []}
            startup.write_report = lambda report: None
            with contextlib.redirect_stdout(io.StringIO()):
                startup.run(["startup.py", "run"])
            self.assertTrue(startup.stamp_path(base).exists())

    def test_the_stamp_carries_parked_counts_to_the_next_pass(self):
        with tempfile.TemporaryDirectory() as d:
            base = Path(d)
            (base / ".claude").mkdir()
            startup.check_base = lambda run, cwd: (base, [], "")
            startup.write_report = lambda report: None
            startup.write_stamp(base, datetime.now(timezone.utc), False, {"x": 1})
            seen = []

            def fake_pass(ctx):
                seen.append(ctx.data["previous_parked"])
                return {"ran_at": "t", "armed": False, "steps": [], "parked": PARKED}

            startup.run_pass = fake_pass
            with contextlib.redirect_stdout(io.StringIO()):
                startup.run(["startup.py", "run"])
            self.assertEqual(seen, [{"x": 1}])
            self.assertEqual(startup.previous_parked(startup.stamp_path(base)), PARKED)

    def test_a_failed_parked_read_keeps_the_last_good_counts(self):
        with tempfile.TemporaryDirectory() as d:
            base = Path(d)
            (base / ".claude").mkdir()
            startup.check_base = lambda run, cwd: (base, [], "")
            startup.write_report = lambda report: None
            startup.write_stamp(base, datetime.now(timezone.utc), False, {"x": 1})
            startup.run_pass = lambda ctx: {"ran_at": "t", "armed": False, "steps": []}
            with contextlib.redirect_stdout(io.StringIO()):
                startup.run(["startup.py", "run"])
            self.assertEqual(
                startup.previous_parked(startup.stamp_path(base)), {"x": 1}
            )

    def test_the_stamp_carries_durations_to_the_next_pass(self):
        with tempfile.TemporaryDirectory() as d:
            base = Path(d)
            (base / ".claude").mkdir()
            startup.check_base = lambda run, cwd: (base, [], "")
            startup.write_report = lambda report: None
            seen = []

            def fake_pass(ctx):
                seen.append(
                    (
                        ctx.preflight,
                        ctx.data["previous_durations"],
                        ctx.data["previous_elapsed"],
                    )
                )
                return {
                    "ran_at": "t",
                    "armed": False,
                    "steps": [],
                    "durations": {"pull": 3.2},
                    "elapsed": 250.0,
                }

            startup.run_pass = fake_pass
            with contextlib.redirect_stdout(io.StringIO()):
                startup.run(["startup.py", "run"])
                startup.run(["startup.py", "run"])
        self.assertEqual(seen, [(True, {}, None), (True, {"pull": 3.2}, 250.0)])

    def test_a_non_tty_stderr_draws_no_bar(self):
        with tempfile.TemporaryDirectory() as d:
            base = Path(d)
            (base / ".claude").mkdir()
            ctx = make_ctx(lambda cmd, timeout, cwd=None: (0, "", ""))
            with contextlib.redirect_stderr(io.StringIO()):
                startup.wire_terminal(ctx, base)
        self.assertTrue(ctx.preflight)
        # Off a terminal no progress at all: no lines, no refresh chatter.
        self.assertIsNone(ctx.live)
        self.assertIsNone(ctx.progress)

    def test_a_malformed_timing_reads_as_none(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "stamp.json"
            path.write_text(
                json.dumps(
                    {"durations": {"pull": "x", "cli": True, "prs": 4}, "elapsed": "y"}
                )
            )
            self.assertEqual(startup.previous_timing(path), ({"prs": 4.0}, None))
            self.assertEqual(startup.previous_timing(Path(d) / "absent"), ({}, None))

    def test_a_stamp_without_counts_reads_as_no_previous(self):
        with tempfile.TemporaryDirectory() as d:
            base = Path(d)
            (base / ".claude").mkdir()
            self.assertIsNone(startup.previous_parked(startup.stamp_path(base)))
            startup.write_stamp(base, datetime.now(timezone.utc), False)
            self.assertIsNone(startup.previous_parked(startup.stamp_path(base)))

    def test_no_doc_json_prints_the_result_without_stamping(self):
        with tempfile.TemporaryDirectory() as d:
            base = Path(d)
            (base / ".claude").mkdir()
            startup.check_base = lambda run, cwd: (base, [], "")
            startup.run_pass = lambda ctx: {"ran_at": "t", "armed": False, "steps": []}
            startup.write_report = lambda report: self.fail("doc write not skipped")
            with contextlib.redirect_stdout(io.StringIO()) as out:
                self.assertEqual(
                    startup.run(["startup.py", "run", "--no-doc", "--json"]), 0
                )
            self.assertEqual(json.loads(out.getvalue())["ran_at"], "t")
            self.assertFalse(startup.stamp_path(base).exists())

    def test_a_failed_doc_write_is_reported_on_stdout(self):
        with tempfile.TemporaryDirectory() as d:
            base = Path(d)
            (base / ".claude").mkdir()
            startup.check_base = lambda run, cwd: (base, [], "")
            startup.run_pass = lambda ctx: {"ran_at": "t", "armed": False, "steps": []}

            def boom(report):
                raise RuntimeError("Linear down")

            startup.write_report = boom
            with contextlib.redirect_stdout(io.StringIO()) as out:
                startup.run(["startup.py", "run"])
            # A failed write is a `failed` item, its retry the whole pass: in
            # the items file, never in the terminal print.
            self.assertNotIn("For the auditor", out.getvalue())
            self.assertFalse(startup.stamp_path(base).exists())
            written = json.loads(startup.items_path(base).read_text())
            self.assertEqual(
                written["items"][0]["text"],
                "planning document: not written: Linear down",
            )
            self.assertEqual(
                written["items"][0]["command"],
                ["python3", ".claude/tools/startup.py", "run"],
            )

    def test_all_prints_the_full_report(self):
        with tempfile.TemporaryDirectory() as d:
            base = Path(d)
            (base / ".claude").mkdir()
            startup.check_base = lambda run, cwd: (base, [], "")
            startup.run_pass = lambda ctx: {"ran_at": "t", "armed": False, "steps": []}
            with contextlib.redirect_stdout(io.StringIO()) as out:
                startup.run(["startup.py", "run", "--no-doc", "--all"])
            self.assertIn("CLEAN (0): none", out.getvalue())
            self.assertNotIn("For the auditor", out.getvalue())
            # A preview leaves the day's item list alone, as it does the stamp.
            self.assertFalse(startup.items_path(base).exists())

    def test_step_runs_one_step_after_what_it_reads_from(self):
        with tempfile.TemporaryDirectory() as d:
            base = Path(d)
            (base / ".claude").mkdir()
            startup.check_base = lambda run, cwd: (base, [], "")
            seen = []

            def fake_pass(ctx, only=None):
                seen.append(only)
                return {"ran_at": "t", "armed": False, "steps": []}

            startup.run_pass = fake_pass
            startup.write_report = lambda report: self.fail("a step wrote the doc")
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(startup.run(["startup.py", "step", "prune"]), 0)
                startup.run(["startup.py", "step", "cost"])
            self.assertEqual(seen, [("prs", "board", "prune"), ("cost",)])
            self.assertFalse(startup.stamp_path(base).exists())
            self.assertFalse(startup.items_path(base).exists())

    def test_recheck_reruns_unarmed_and_leaves_the_item_list_alone(self):
        with tempfile.TemporaryDirectory() as d:
            base = Path(d)
            (base / ".claude").mkdir()
            startup.check_base = lambda run, cwd: (base, [], "")
            startup.write_report = lambda report: self.fail("a recheck wrote the doc")
            seen = []

            def fake_pass(ctx, only=None):
                seen.append((only, ctx.armed, ctx.dismiss))
                return {"ran_at": "t", "armed": False, "steps": [row("board")]}

            startup.run_pass = fake_pass
            # No item list yet: refused, nothing run.
            with contextlib.redirect_stderr(io.StringIO()) as err:
                self.assertEqual(startup.run(["startup.py", "recheck", "1"]), 2)
            self.assertIn("no item list", err.getvalue())
            listed = {
                "ran_at": "t",
                "items": startup.auditor_items([row("board", flags=["one"])]),
            }
            body = json.dumps(listed)
            startup.items_path(base).write_text(body, encoding="utf-8")
            with contextlib.redirect_stderr(io.StringIO()) as err:
                self.assertEqual(startup.run(["startup.py", "recheck", "7"]), 2)
            self.assertIn("no item [7]", err.getvalue())
            self.assertEqual(seen, [])
            with contextlib.redirect_stdout(io.StringIO()) as out:
                self.assertEqual(
                    startup.run(["startup.py", "recheck", "1", "--json"]), 0
                )
            # Armed by the config, a re-check still neither prunes nor dismisses.
            self.assertEqual(seen, [(("prs", "board", "prune"), False, False)])
            (verdict,) = json.loads(out.getvalue())
            self.assertEqual((verdict["id"], verdict["status"]), (1, "cleared"))
            self.assertEqual(startup.items_path(base).read_text("utf-8"), body)
            self.assertFalse(startup.stamp_path(base).exists())

    def test_tick_labels_subcommand_prints_each_stored_item_label(self):
        with tempfile.TemporaryDirectory() as d:
            base = Path(d)
            (base / ".claude").mkdir()
            startup.check_base = lambda run, cwd: (base, [], "")
            with contextlib.redirect_stderr(io.StringIO()) as err:
                self.assertEqual(startup.run(["startup.py", "tick-labels"]), 2)
            self.assertIn("no item list", err.getvalue())
            items = startup.auditor_items([row("board", flags=["one"])])
            body = json.dumps({"ran_at": "t", "items": items})
            startup.items_path(base).write_text(body, encoding="utf-8")
            with contextlib.redirect_stdout(io.StringIO()) as out:
                self.assertEqual(startup.run(["startup.py", "tick-labels"]), 0)
            got = json.loads(out.getvalue())
            self.assertEqual([g["id"] for g in got], [i["id"] for i in items])
            self.assertEqual(got[0]["label"], items[0]["row"])

    def test_if_stale_skips_a_pass_already_stamped_today(self):
        with tempfile.TemporaryDirectory() as d:
            base = Path(d)
            (base / ".claude").mkdir()
            startup.check_base = lambda run, cwd: (base, [], "")
            startup.run_pass = lambda ctx: self.fail("a stamped day ran again")
            startup.write_stamp(base, datetime.now(timezone.utc), False)
            with contextlib.redirect_stdout(io.StringIO()) as out:
                self.assertEqual(startup.run(["startup.py", "run", "--if-stale"]), 0)
            self.assertIn("already ran today", out.getvalue())

    def test_fold_stamp_writes_and_fold_today_reads_it(self):
        with tempfile.TemporaryDirectory() as d:
            base = Path(d)
            (base / ".claude").mkdir()
            startup.check_base = lambda run, cwd: (base, [], "")
            startup.run_pass = lambda *a, **k: self.fail("the fold stamp ran a pass")
            with contextlib.redirect_stdout(io.StringIO()) as out:
                self.assertEqual(startup.run(["startup.py", "fold-today"]), 0)
                self.assertEqual(
                    startup.run(["startup.py", "fold-stamp", "--batches", "2"]), 0
                )
                self.assertEqual(startup.run(["startup.py", "fold-today"]), 0)
            lines = out.getvalue().splitlines()
            self.assertEqual(lines[0], "no fold today")
            self.assertRegex(lines[1], r"^fold ran at \d\d:\d\d, 2 batches$")
            self.assertEqual(lines[2], lines[1])

    def test_prune_ignores_the_run_only_stamp_gate(self):
        with tempfile.TemporaryDirectory() as d:
            base = Path(d)
            (base / ".claude").mkdir()
            startup.check_base = lambda run, cwd: (base, [], "")
            startup.write_stamp(base, datetime.now(timezone.utc), False)
            seen = []
            startup.run_pass = lambda ctx, only=None: (
                seen.append(only)
                or {
                    "ran_at": "t",
                    "armed": False,
                    "steps": [],
                }
            )
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(startup.run(["startup.py", "prune"]), 0)
            self.assertEqual(seen, [startup.PRUNE_STEPS])

    def test_prune_no_notifications_drops_only_that_step(self):
        with tempfile.TemporaryDirectory() as d:
            base = Path(d)
            (base / ".claude").mkdir()
            startup.check_base = lambda run, cwd: (base, [], "")
            seen = []
            startup.run_pass = lambda ctx, only=None: (
                seen.append(only) or {"ran_at": "t", "armed": False, "steps": []}
            )
            with contextlib.redirect_stdout(io.StringIO()):
                argv = ["startup.py", "prune", "--no-notifications"]
                self.assertEqual(startup.run(argv), 0)
            expected = tuple(s for s in startup.PRUNE_STEPS if s != "notifications")
            self.assertEqual(seen, [expected])
            self.assertIn("prune", expected)

    def test_if_stale_runs_a_pass_whose_stamp_is_from_another_day(self):
        with tempfile.TemporaryDirectory() as d:
            base = Path(d)
            (base / ".claude").mkdir()
            startup.check_base = lambda run, cwd: (base, [], "")
            ran = []
            startup.run_pass = lambda ctx: (
                ran.append(1)
                or {
                    "ran_at": "t",
                    "armed": False,
                    "steps": [],
                }
            )
            startup.write_report = lambda report: None
            old = datetime.now(timezone.utc) - timedelta(days=2)
            startup.write_stamp(base, old, False)
            with contextlib.redirect_stdout(io.StringIO()):
                startup.run(["startup.py", "run", "--if-stale"])
            self.assertEqual(ran, [1])


class LegacyAliasTests(unittest.TestCase):
    """REMOVE-ALIAS(ENG-2989): the pre-rename names stay readable, never written.

    Delete this class with the aliases it covers."""

    def _base(self, tmp: str) -> Path:
        base = Path(tmp)
        (base / ".claude").mkdir()
        return base

    def test_a_stamp_written_under_the_old_name_is_still_read(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = self._base(tmp)
            old = base / ".claude" / startup.LEGACY_STAMP_NAME
            old.write_text(json.dumps({"last_run": "2026-12-01T00:00:00"}), "utf-8")
            self.assertEqual(startup.stamp_path(base), old)
            self.assertEqual(
                startup.previous_run(startup.stamp_path(base)), "2026-12-01T00:00:00"
            )

    def test_the_new_stamp_wins_and_the_write_goes_to_the_new_name(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = self._base(tmp)
            old = base / ".claude" / startup.LEGACY_STAMP_NAME
            old.write_text(json.dumps({"last_run": "old"}), "utf-8")
            startup.write_stamp(base, datetime.now(timezone.utc), False)
            self.assertTrue((base / ".claude" / startup.STAMP_NAME).exists())
            self.assertEqual(
                startup.stamp_path(base), base / ".claude" / startup.STAMP_NAME
            )
            self.assertEqual(json.loads(old.read_text("utf-8")), {"last_run": "old"})

    def test_the_items_file_is_read_under_either_name(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = self._base(tmp)
            old = base / ".claude" / startup.LEGACY_ITEMS_NAME
            old.write_text("{}", "utf-8")
            self.assertEqual(startup.items_path(base), old)

    def test_an_old_report_section_is_replaced_not_duplicated(self):
        doc = (
            "# Planning\n\n"
            f"## {startup.LEGACY_REPORT_HEADING}\n\nold body\n\n"
            f"{startup.LEGACY_REPORT_END}\n\n## Notes\n\nkept\n"
        )
        out = splice_section(
            startup.adopt_legacy_heading(doc), startup.REPORT_HEADING, "new body"
        )
        self.assertIn(f"## {startup.REPORT_HEADING}", out)
        self.assertNotIn(startup.LEGACY_REPORT_HEADING, out)
        self.assertNotIn("old body", out)
        self.assertEqual(out.count(REPORT_END), 1)
        self.assertIn("## Notes\n\nkept", out)

    def test_a_document_with_the_new_heading_is_left_alone(self):
        doc = f"# Planning\n\n## {startup.REPORT_HEADING}\n\nbody\n\n{REPORT_END}\n"
        self.assertEqual(startup.adopt_legacy_heading(doc), doc)

    def test_the_old_tool_path_runs_the_renamed_tool(self):
        import subprocess
        import sys

        tools = Path(startup.__file__).resolve().parent
        direct = subprocess.run(
            [sys.executable, str(tools / "startup.py"), "ran-today", "--help"],
            capture_output=True,
            text=True,
            check=False,
        )
        shim = subprocess.run(
            [sys.executable, str(tools / "upkeep.py"), "ran-today", "--help"],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(
            (shim.returncode, shim.stdout, shim.stderr),
            (direct.returncode, direct.stdout, direct.stderr),
        )


class CostDayLineTests(unittest.TestCase):
    """A settled day is one line, billed and drift; its friction is the
    digest's, handed over in the calibration input."""

    FRICTION = {
        "spanned_sessions": 2,
        "rebased_sessions": 1,
        "stalled_sessions": 0,
        "dollars_after": {"bedrock": 3.5},
    }
    SUMMARY = {
        "substrates": {"subscription": {"dollars": 41.5, "sessions": 3}},
        "reconcile": {"metered": 440.0, "billed_matched": 463.0, "drift": 0.045},
    }

    def test_a_settled_day_is_one_short_line(self) -> None:
        line = startup.cost_day_line(
            "2026-10-28", {**self.SUMMARY, "friction": self.FRICTION}
        )
        self.assertEqual(line, "10-28: $463.00 billed, drift +4.5%")

    def test_the_flag_and_provisional_marks_survive(self) -> None:
        flagged = {**self.SUMMARY, "reconcile": {**self.SUMMARY["reconcile"]}}
        flagged["reconcile"]["flagged"] = True
        self.assertEqual(
            startup.cost_day_line("2026-10-28", flagged),
            "10-28: $463.00 billed, drift +4.5% FLAGGED",
        )
        self.assertTrue(
            startup.cost_day_line(
                "2026-10-29", {**self.SUMMARY, "provisional": True}
            ).endswith(" (provisional)")
        )

    def test_the_friction_rides_the_digest_calibration(self) -> None:
        ctx = make_ctx(FakeRun())
        ctx.data["fleet_cost"] = {
            "days": {"2026-10-28": {**self.SUMMARY, "friction": self.FRICTION}}
        }
        ctx.tool = lambda *a, **k: (0, "{}", "")
        self.assertEqual(startup.digest_calibration(ctx)["friction"], self.FRICTION)


CREDITS_READ = {
    "live": 1,
    "left": 184361.3,
    "spent": 15638.7,
    "initial": 200000.0,
    "closed_left": 190444.2,
    "expires": "2028-12-31",
    "estimated": True,
}


class CreditsBlockTests(unittest.TestCase):
    def report(self, credits_reply, aws_down=None):
        base_run = FakeRun()
        local = (0, PassTests.local_out(), "")

        def run(cmd, timeout, cwd=None):
            name = Path(cmd[1]).name if len(cmd) > 1 else ""
            if name == "fleet_cost.py" and cmd[2] == "local":
                return local
            if name == "fleet_cost.py" and cmd[2] == "credits":
                return credits_reply
            if name == "fleet_cost.py":
                return 0, json.dumps({"days": {}}), ""
            return base_run(cmd, timeout, cwd)

        ctx = make_ctx(run)
        if aws_down:
            ctx.data["auth"] = {"aws": aws_down}
        result = run_pass(ctx, ("cost",))
        steps = {s["step"]: s for s in ctx.steps}
        return steps["credits"], render(result), render(result, doc=True)

    def test_both_copies_put_the_block_between_cost_and_clean(self):
        reply = (0, json.dumps(CREDITS_READ), "")
        step, terminal, doc = self.report(reply)
        self.assertTrue(step["ok"])
        for text in (terminal, doc):
            cost, credits, clean = (
                text.index("COST ("),
                text.index("CREDITS ("),
                text.index("CLEAN ("),
            )
            self.assertLess(cost, credits)
            self.assertLess(credits, clean)
        self.assertIn("  left     $184,361 of $200,000", terminal)
        self.assertIn("- left $184,361 of $200,000", doc)
        # Never in the roll call, never a line to look at.
        self.assertNotIn("credits", terminal.split("CLEAN (")[1])
        self.assertNotIn("credits", terminal.split("COST (")[0])

    def test_a_failed_read_is_the_one_row_and_never_a_finding(self):
        for reply, why in (
            (
                (2, "", "fleet_cost: aws billing get-credits exited 254: denied\n"),
                "denied",
            ),
            ((0, json.dumps({"left_over": 1}), ""), "unexpected credits response"),
            ((0, "not json", ""), "unexpected credits response"),
            (
                (0, json.dumps({"left": 1, "live": 1}), ""),
                "unexpected credits response",
            ),
        ):
            step, terminal, _ = self.report(reply)
            self.assertTrue(step["ok"])
            self.assertIn("could not be read:", terminal)
            self.assertIn(why, terminal)
            self.assertNotIn("credits", terminal.split("COST (")[0])

    def test_no_aws_login_gives_the_gated_row_and_makes_no_read(self):
        step, terminal, _ = self.report((2, "", "boom"), aws_down="aws sts failed")
        self.assertIn("CREDITS\n  could not be read: not logged in to AWS", terminal)
        self.assertNotIn("boom", terminal)

    def test_the_account_id_never_reaches_the_report(self):
        step, terminal, doc = self.report((0, json.dumps(CREDITS_READ), ""))
        self.assertNotIn("123456789012", terminal + doc + json.dumps(step))


class DatabaseBlockTests(unittest.TestCase):
    def report(self, aws_down=None, cost=None, readings=None):
        base_run = FakeRun()
        local = (0, PassTests.local_out(), "")
        replies = {
            "db_cost.py": cost or (0, "database 2026-12-20: $4.00\n", ""),
            "db_readings.py": readings or (0, "database 1.0 GiB (2026-12-20)\n", ""),
        }

        def run(cmd, timeout, cwd=None):
            name = Path(cmd[1]).name if len(cmd) > 1 else ""
            if name == "fleet_cost.py" and cmd[2] == "local":
                return local
            if name == "fleet_cost.py":
                return 0, json.dumps({"days": {}}), ""
            if name in replies:
                return replies[name]
            return base_run(cmd, timeout, cwd)

        ctx = make_ctx(run)
        if aws_down:
            ctx.data["auth"] = {"aws": aws_down}
        result = run_pass(ctx, ("cost",))
        steps = {s["step"]: s for s in ctx.steps}
        return steps["database"], render(result), render(result, doc=True)

    def test_dollars_then_readings_beneath_credits(self):
        step, terminal, doc = self.report()
        self.assertTrue(step["ok"])
        self.assertIn(
            "DATABASE\n  database 2026-12-20: $4.00\n  database 1.0 GiB", terminal
        )
        self.assertIn("DATABASE\n- database 2026-12-20: $4.00\n- database 1.0", doc)
        self.assertLess(terminal.index("DATABASE"), terminal.index("CLEAN ("))
        self.assertNotIn("database", terminal.split("CLEAN (")[1])

    def test_no_aws_login_is_one_line_and_the_report_goes_on(self):
        step, terminal, _ = self.report(aws_down="aws sts failed")
        self.assertTrue(step["ok"])
        self.assertIn("DATABASE\n  not logged in to AWS", terminal)
        self.assertIn("CLEAN (", terminal)

    def test_a_failed_tool_never_fails_the_pass(self):
        step, terminal, _ = self.report(cost=(1, "", "boom\n"))
        self.assertTrue(step["ok"])
        self.assertIn("  boom\n  database 1.0 GiB", terminal)


if __name__ == "__main__":
    unittest.main()
