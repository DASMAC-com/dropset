"""Stdlib ``unittest`` tests for ``digest_tables.py``: the role-and-model day
tables and the rollup over stored digests. Run via ``make tools-tests``."""

from __future__ import annotations

import json
import tempfile
import unittest
from unittest import mock
from pathlib import Path

import digest_tables as dt


def pr(sid, lines, estimate=None, cost=10.0, rebases=1, forced=0, kind="claude"):
    episodes = [
        {"kind": "rebase", "phase": "review", "moved": True, "turns": 4, "cost": 0.5}
        for _ in range(forced)
    ]
    episodes.append(
        {"kind": "rebase", "phase": "opening", "moved": True, "turns": 9, "cost": 9.0}
    )
    return {
        "session_id": sid,
        "role": "task",
        "kind": kind,
        "model": "claude-sonnet-5-5",
        "turns": 100,
        "input": 1,
        "output": 2,
        "cache_creation": 3,
        "cache_read": 4,
        "changed_lines": lines,
        "estimate_lines": estimate,
        "cumulative_dollars": cost,
        "window_dollars": cost,
        "rebases": rebases,
        "rebase_episodes": episodes,
    }


def twin(date, sessions, target=1000, knobs=None):
    return {
        "date": date,
        "knobs": knobs if knobs is not None else {dt.TARGET_KEY: target},
        "sessions": sessions,
    }


TOO_FEW = dt.TOO_FEW
sm_key = dt.sm.target_key


class DayTables(unittest.TestCase):
    def sessions(self, n):
        out = [pr(f"s{i}", 100, forced=1) for i in range(n)]
        out.append({**pr("x", 0), "role": "curate", "kind": None, "rebases": None})
        return out

    def test_sessions_and_forced_tables(self):
        text = "\n".join(dt.day_lines("12-10", self.sessions(6)))
        self.assertIn("Sessions, 12-10", text)
        self.assertIn("Claude task", text)
        self.assertIn("Curator", text)
        self.assertIn("Forced rebases, 12-10", text)
        # 6 forced at 4 turns and $0.50, over $60 of session cost.
        forced = [ln for ln in text.splitlines() if "Claude task" in ln][-1]
        self.assertIn("4.0", forced)
        self.assertIn("$0.500", forced)
        self.assertTrue(forced.endswith("5%"))

    def test_too_few_prints_count_only(self):
        text = "\n".join(dt.day_lines("12-10", self.sessions(3)))
        self.assertIn("too few", text)

    def test_unknown_rebase_count_is_left_out(self):
        sessions = self.sessions(6) + [pr("u", 50, rebases=None)]
        text = "\n".join(dt.day_lines("12-10", sessions))
        self.assertIn("1 task session(s) (rebase count unknown)", text)

    def test_too_few_row_keeps_token_cells_blank(self):
        lines = dt.day_lines("d", self.sessions(3), tokens=True)
        few = [ln for ln in lines if TOO_FEW in ln][0]
        self.assertEqual(few.split()[-2:], ["too", "few"])

    def test_the_week_option_prints_one_table_with_total_and_stars(self):
        day = [
            pr("a", 10),
            {**pr("b", 10), "substrate": "anthropic", "role": "plan"},
            {**pr("c", 10), "role": None, "kind": None},
        ]
        week = day + [pr("d", 10)]
        lines = dt.day_lines("12-10", day, week=week)
        text = "\n".join(lines)
        self.assertNotIn("Forced rebases", text)
        self.assertEqual(lines[0].split(), ["Sessions", "12-10", "7", "days"])
        self.assertIn("unattributed", text)
        self.assertEqual(sum("*" in ln for ln in lines), 2, text)
        self.assertEqual(lines[-1], f"  {dt.STAR_NOTE}")
        total = next(ln for ln in lines if ln.lstrip().startswith("Total")).split()
        self.assertEqual([total[1], total[-2]], ["3", "4"])

    def test_an_unattributed_subscription_session_is_its_own_starred_row(self):
        bare = {**pr("u", 10), "role": None, "kind": None, "substrate": "anthropic"}
        plain = {**pr("v", 10), "role": None, "kind": None}
        lines = dt.day_lines("12-10", [bare, plain], week=[bare, plain])
        rows = [ln.split()[0] for ln in lines[2:]]
        self.assertEqual(rows[:2], ["unattributed", "unattributed*"])
        self.assertEqual(lines[-1], f"  {dt.STAR_NOTE}")

    def test_the_week_label_and_the_widest_row_fit_the_block(self):
        big = {
            **pr("b", 10),
            "role": None,
            "kind": None,
            "substrate": "anthropic",
            "window_dollars": 12345.67,
        }
        lines = dt.day_lines("12-10", [big], week=[big], week_label="7 days (3 of 7)")
        self.assertTrue(lines[0].endswith("7 days (3 of 7)"))
        self.assertLessEqual(max(len(ln) for ln in lines), 100, "\n".join(lines))

    def test_unrecorded_turns_print_a_dash_not_zero(self):
        old = {**pr("o", 10), "turns": None}
        lines = dt.day_lines("12-10", [old, pr("n", 10)], week=[old, pr("n", 10)])
        rows = [ln.split() for ln in lines[2:]]
        # One row mixes a recorded and an unrecorded session: the count of the
        # recorded ones; a row with none recorded is a dash.
        self.assertNotIn("0", rows[0])
        alone = dt.day_lines("12-10", [old], week=[old])
        self.assertIn("-", alone[2].split())

    def test_the_week_table_prints_no_footnote_or_unattributed_unprompted(self):
        lines = dt.day_lines("12-10", [pr("a", 10)], week=[pr("a", 10)])
        text = "\n".join(lines)
        self.assertNotIn("*", text)
        self.assertNotIn("unattributed", text)

    def test_the_claude_share_table_counts_roles_with_an_issue(self):
        def s(sid, role, kind, cost):
            return {**pr(sid, 10, kind=kind), "role": role, "window_dollars": cost}

        day = [
            s("a", "task", "claude", 30.0),
            s("b", "task", "product", 70.0),
            s("c", "plan", "claude", 10.0),
            s("d", "chore", None, 5.0),
            s("e", "curate", None, 99.0),
        ]
        lines = dt.claude_share("12-10", day, day + [s("f", "chore", "claude", 5.0)])
        self.assertEqual(lines[0].split(), ["Claude", "share", "12-10", "7", "days"])
        rows = {ln.split()[0]: ln.split() for ln in lines[2:5]}
        self.assertEqual(rows["task"][1:5], ["2", "50%", "$100.00", "30%"])
        self.assertEqual(rows["chore"][1:5], ["1", "0%", "$5.00", "0%"])
        total = next(ln for ln in lines if ln.lstrip().startswith("All roles"))
        self.assertEqual(total.split()[2:6], ["4", "50%", "$115.00", "35%"])
        self.assertEqual(total.split()[6:10], ["5", "60%", "$120.00", "38%"])
        self.assertEqual(rows["chore"][5:9], ["2", "50%", "$10.00", "50%"])
        self.assertIn(
            "Not recorded, counted as not Claude: 1 in 12-10, 1 in", lines[-1]
        )
        self.assertLessEqual(max(len(ln) for ln in lines), 100, "\n".join(lines))

    def test_the_claude_share_table_is_absent_without_an_issue_session(self):
        curate = {**pr("x", 10), "role": "curate", "kind": None}
        self.assertEqual(dt.claude_share("12-10", [curate], [curate]), [])
        full = dt.claude_share("12-10", [pr("a", 10)], [pr("a", 10)])
        self.assertNotIn("Not recorded", "\n".join(full))

    def test_tokens_behind_flag(self):
        sessions = self.sessions(6)
        self.assertNotIn("Cache wr", "\n".join(dt.day_lines("d", sessions)))
        self.assertIn("Cache wr", "\n".join(dt.day_lines("d", sessions, tokens=True)))


class Rollup(unittest.TestCase):
    def twins(self):
        a = [pr(f"a{i}", 100, estimate=80, forced=1) for i in range(5)]
        a += [pr("big1", 1200, estimate=900)]
        b = [pr(f"b{i}", 200, estimate=150) for i in range(5)]
        b += [pr("plain", 120, rebases=None)]
        return [twin("2026-12-09", a), twin("2026-12-10", b)]

    def test_bands_and_too_few(self):
        rec = dt.rollup_record(self.twins())
        bands = {b["key"]: b for b in rec["kinds"]["claude"]["bands"]}
        self.assertEqual(bands["under_150"]["prs"], 6)
        self.assertFalse(bands["under_150"]["too_few"])
        self.assertEqual(bands["150_299"]["prs"], 5)
        self.assertEqual(bands["1000_plus"]["prs"], 1)
        self.assertTrue(bands["1000_plus"]["too_few"])
        text = "\n".join(dt.rollup_lines(rec))
        self.assertIn("1,000+", text)
        self.assertIn("too few", text)
        self.assertIn("1 PR(s) (rebase count unknown)", text)

    def test_estimate_against_actual(self):
        rec = dt.rollup_record(self.twins())
        k = rec["kinds"]["claude"]
        roles = {r["role"]: r for r in k["estimate"]["roles"]}
        row = roles["Claude task"]
        self.assertEqual(row["prs"], 11)
        self.assertEqual(row["estimated"], 150)
        self.assertEqual(row["actual"], 200)
        self.assertAlmostEqual(row["drift"], 200 / 150 - 1)
        self.assertEqual(k["left_out"]["no_estimate"], 1)
        # big1 planned at 900, under 1,000, ended at 1,200.
        self.assertEqual(k["estimate"]["over_target_planned_under"], 1)
        self.assertIn("+33%", "\n".join(dt.rollup_lines(rec)))

    def test_each_kind_has_its_own_count_bands_and_too_few_rule(self):
        claude = [pr(f"c{i}", 100) for i in range(5)]
        product = [pr(f"p{i}", 100, kind="product") for i in range(2)]
        rec = dt.rollup_record([twin("2026-12-10", claude + product)])
        by_kind = {
            kind: {b["key"]: b for b in rec["kinds"][kind]["bands"]}
            for kind in dt.KINDS
        }
        self.assertFalse(by_kind["claude"]["under_150"]["too_few"])
        self.assertTrue(by_kind["product"]["under_150"]["too_few"])
        self.assertEqual(by_kind["product"]["under_150"]["prs"], 2)
        text = "\n".join(dt.rollup_lines(rec))
        self.assertIn("PRs by changed lines, Claude tasks, 1 day", text)
        self.assertIn("PRs by changed lines, product tasks, 1 day", text)
        self.assertIn("Estimate against actual, product tasks", text)

    def test_over_target_counts_against_the_kinds_own_value(self):
        # Planned 600 and ended 900: over a 700 target, under an 1,000 one.
        knobs = {
            sm_key("claude"): 700,
            sm_key("product"): 1000,
        }
        sessions = [
            pr("c", 900, estimate=600, kind="claude"),
            pr("p", 900, estimate=600, kind="product"),
        ]
        rec = dt.rollup_record([twin("2026-12-10", sessions, knobs=knobs)])
        over = {
            k: rec["kinds"][k]["estimate"]["over_target_planned_under"]
            for k in dt.KINDS
        }
        self.assertEqual(over, {"claude": 1, "product": 0})
        self.assertEqual(rec["kinds"]["claude"]["target"], 700)
        text = "\n".join(dt.rollup_lines(rec))
        self.assertIn("planned under 700", text)
        self.assertIn("planned under 1,000", text)

    def test_a_pr_with_no_kind_is_left_out_and_said(self):
        sessions = [pr("a", 100, kind=None), pr("b", 100)]
        rec = dt.rollup_record([twin("2026-12-10", sessions)])
        self.assertEqual(rec["left_out"]["kind_unknown"], 1)
        self.assertEqual(sum(k["prs"] for k in rec["kinds"].values()), 1)
        self.assertIn("1 PR(s) (kind unknown)", "\n".join(dt.rollup_lines(rec)))

    def test_a_session_spanning_days_counts_once(self):
        s = pr("same", 100)
        rec = dt.rollup_record([twin("2026-12-09", [s]), twin("2026-12-10", [s])])
        self.assertEqual(rec["prs"], 1)

    def test_report_keys_summed(self):
        s = {**pr("k", 100), "rebases_unknown_count": 2, "enqueues_unread": 3}
        rec = dt.rollup_record([twin("2026-12-10", [s]), twin("2026-12-11", [s])])
        # The same session in two digests counts once.
        self.assertEqual(rec["rebases_unknown_count"], 2)
        text = "\n".join(dt.rollup_lines(rec))
        self.assertIn("at most", text)

    def test_target_from_the_newest_knobs(self):
        # A digest stored before the split holds only the retired single key,
        # which both kinds read.
        rec = dt.rollup_record([twin("2026-12-10", [pr("a", 100)], target=500)])
        self.assertEqual(rec["kinds"]["claude"]["target"], 500)
        self.assertEqual(rec["kinds"]["product"]["target"], 500)


class ReadDigests(unittest.TestCase):
    def write(self, directory, date, sessions):
        (Path(directory) / f"digest-{date}.json").write_text(
            json.dumps(twin(date, sessions)), encoding="utf-8"
        )

    def test_skips_old_digests_and_starts_at_first_with_episodes(self):
        old = {"session_id": "o", "role": "task"}  # no `turns`: before task A
        no_episodes = {**pr("n", 100), "rebase_episodes": []}
        with tempfile.TemporaryDirectory() as tmp:
            self.write(tmp, "2026-12-05", [old])
            self.write(tmp, "2026-12-06", [no_episodes])
            self.write(tmp, "2026-12-07", [pr("a", 100)])
            self.write(tmp, "2026-12-08", [no_episodes])
            self.write(tmp, "2026-12-11", [pr("late", 100)])
            found = dt.read_digests(Path(tmp), "2026-12-10", 14)
        self.assertEqual([t["date"] for t in found], ["2026-12-07", "2026-12-08"])

    def test_malformed_digests_are_skipped(self):
        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, "digest-2026-12-06.json").write_text("[]", encoding="utf-8")
            self.write(tmp, "2026-12-07", [{"role": "task", "turns": 1}])
            Path(tmp, "digest-2026-12-08.json").write_text(
                json.dumps({"sessions": None}), encoding="utf-8"
            )
            self.assertEqual(dt.read_digests(Path(tmp), "2026-12-10", 14), [])

    def test_too_few_band_still_stores_tokens(self):
        rec = dt.rollup_record([twin("2026-12-10", [pr("a", 100)])])
        band = rec["kinds"]["claude"]["bands"][0]
        self.assertTrue(band["too_few"])
        self.assertEqual(band["tokens"], [1, 2, 3, 4])
        self.assertNotIn("per_line", band)

    def test_empty_rollup_says_so(self):
        rec = dt.rollup_record([])
        self.assertEqual(
            dt.rollup_lines(rec), ["No stored digest holds rebase episodes yet."]
        )


# REMOVE-ALIAS(ENG-2989)
class StoredRoleWords(unittest.TestCase):
    def test_a_record_stored_before_the_rename_reads_as_plan(self):
        sessions = [{"role": "architect", "architect": {"tasks": 2}}, {"role": "task"}]
        dt.current_role_words(sessions)
        self.assertEqual(
            sessions, [{"role": "plan", "plan": {"tasks": 2}}, {"role": "task"}]
        )


# REMOVE-ALIAS(ENG-2989)
class StoredRoleWordRead(unittest.TestCase):
    def test_the_rollup_reader_rewrites_an_old_record(self):
        with tempfile.TemporaryDirectory() as tmp:
            record = {"session_id": "a", "role": "architect"}
            stored = Path(tmp) / "digest-2026-12-01.json"
            stored.write_text(json.dumps({"sessions": [record]}))
            with (
                mock.patch.object(dt, "_usable", return_value=True),
                mock.patch.object(dt, "has_episodes", return_value=True),
            ):
                [twin] = dt.read_digests(Path(tmp), "2026-12-02", 7)
        self.assertEqual(twin["sessions"][0]["role"], "plan")


if __name__ == "__main__":
    unittest.main()
