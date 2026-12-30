# cspell:word tzset

"""Tests for ``day_totals.py``, the close-out's one-line day totals.

The CLI tests inject both readers, so no git or network call runs.
"""

from __future__ import annotations

import io
import os
import time
import unittest
from contextlib import redirect_stderr, redirect_stdout
from datetime import date, datetime, timedelta, timezone
from unittest import mock
from zoneinfo import ZoneInfo


import day_totals as dt

TZ = timezone(timedelta(hours=-5))
DAY = date(2026, 12, 3)
START = datetime(2026, 12, 3, tzinfo=TZ)
END = START + timedelta(days=1)


def _stamp(hours: float) -> str:
    """Epoch seconds ``hours`` after local midnight, as git prints ``%ct``."""
    return str(int((START + timedelta(hours=hours)).timestamp()))


def _iso(hours: float) -> str:
    """A Linear ``DateTime`` ``hours`` after local midnight, in UTC."""
    when = (START + timedelta(hours=hours)).astimezone(timezone.utc)
    return when.isoformat().replace("+00:00", "Z")


def _issue(title: str, *moves: tuple[float, str]) -> dict:
    return {
        "title": title,
        "history": {
            "nodes": [{"createdAt": _iso(h), "toState": {"name": s}} for h, s in moves]
        },
    }


class DayWindowTest(unittest.TestCase):
    def test_window_is_local_midnight_to_midnight(self) -> None:
        now = datetime(2026, 12, 3, 23, 30, tzinfo=TZ)
        self.assertEqual(dt.day_window(None, now, TZ), (START, END))

    def test_explicit_date_overrides_today(self) -> None:
        now = datetime(2026, 12, 5, 9, 0, tzinfo=TZ)
        self.assertEqual(dt.day_window(DAY, now, TZ), (START, END))

    @unittest.skipUnless(hasattr(time, "tzset"), "needs time.tzset (POSIX)")
    def test_system_zone_midnights_take_their_own_offset_across_dst(self) -> None:
        # The production path: no `tz`, the system zone. A window built from
        # the current offset would span 24 hours on the fall-back day.
        saved = os.environ.get("TZ")
        os.environ["TZ"] = "America/New_York"
        time.tzset()
        try:
            start, end = dt.day_window(date(2026, 11, 1))
        finally:
            if saved is None:
                os.environ.pop("TZ", None)
            else:
                os.environ["TZ"] = saved
            time.tzset()
        self.assertEqual(start.utcoffset(), timedelta(hours=-4))
        self.assertEqual(end.utcoffset(), timedelta(hours=-5))
        self.assertEqual(end.timestamp() - start.timestamp(), 25 * 3600)

    def test_a_zone_argument_is_used_per_midnight(self) -> None:
        zone = ZoneInfo("America/New_York")
        start, end = dt.day_window(date(2026, 3, 8), tz=zone)
        self.assertEqual(end.timestamp() - start.timestamp(), 23 * 3600)


class FetchIssuesTest(unittest.TestCase):
    def _page(self, titles: list[str], cursor: str | None, more: bool) -> dict:
        return {
            "issues": {
                "pageInfo": {"hasNextPage": more, "endCursor": cursor},
                "nodes": [{"title": t, "history": {"nodes": []}} for t in titles],
            }
        }

    def test_follows_the_cursor_to_the_last_page(self) -> None:
        pages = [self._page(["a", "b"], "c1", True), self._page(["c"], None, False)]
        with mock.patch.object(dt.linear_api, "post", side_effect=pages) as post:
            nodes = dt.fetch_issues("key", "project", START)
        self.assertEqual([n["title"] for n in nodes], ["a", "b", "c"])
        self.assertEqual(post.call_count, 2)
        self.assertEqual(post.call_args_list[1].args[2]["after"], "c1")

    def test_another_page_with_no_cursor_refuses(self) -> None:
        with mock.patch.object(
            dt.linear_api, "post", return_value=self._page(["a"], None, True)
        ):
            with self.assertRaises(dt.DayTotalsError):
                dt.fetch_issues("key", "project", START)


class CountMergesTest(unittest.TestCase):
    def test_counts_only_squash_subjects_inside_the_window(self) -> None:
        log = "\n".join(
            [
                f"{_stamp(10)}\tfeat(ENG-1): Add a thing (#881)",
                f"{_stamp(2)}\tfix(ENG-2): Fix a thing (#880)",
                f"{_stamp(3)}\tchore: Direct push with no PR number",
                f"{_stamp(-1)}\tfeat(ENG-3): Yesterday (#879)",
                f"{_stamp(25)}\tfeat(ENG-4): Tomorrow (#882)",
                "garbage line",
            ]
        )
        self.assertEqual(dt.count_merges(log, START, END), 2)

    def test_empty_log_is_zero(self) -> None:
        self.assertEqual(dt.count_merges("", START, END), 0)


class CountIssuesTest(unittest.TestCase):
    def test_plan_counts_in_review_or_done_once(self) -> None:
        issues = [
            _issue("[Plan/Anthropic] Design a thing", (9, "Done"), (4, "In Review")),
            _issue("[Plan] Bare token", (5, "In Review")),
            _issue("[Plan/Bedrock] Still drafting", (5, "In Progress")),
            _issue("[Plan/Bedrock] Reviewed yesterday", (-3, "In Review")),
        ]
        self.assertEqual(dt.count_issues(issues, START, END)["plan"], (2, 0))

    def test_chore_counts_only_done(self) -> None:
        issues = [
            _issue("[Chore/Anthropic] Claude: Tidy", (6, "Done")),
            _issue("[chore/bedrock] lower-case token", (7, "Done")),
            _issue("[Chore/Anthropic] Handed off", (6, "In Review")),
            _issue("[Chore/Anthropic] Done tomorrow", (30, "Done")),
        ]
        self.assertEqual(dt.count_issues(issues, START, END)["chore"], (2, 1))

    def test_the_claude_share_counts_only_counted_issues(self) -> None:
        issues = [
            _issue("[Plan/Bedrock] Claude: Design", (5, "In Review")),
            _issue("[Plan/Bedrock] [Operator] Claude: Marked", (5, "Done")),
            _issue("[Plan/Bedrock] Claude: Still drafting", (5, "In Progress")),
            _issue("[Plan/Bedrock] Not Claude: in the subject", (5, "Done")),
        ]
        self.assertEqual(dt.count_issues(issues, START, END)["plan"], (3, 2))

    def test_plain_and_task_titles_are_ignored(self) -> None:
        issues = [
            _issue("Plain task", (6, "Done")),
            _issue("[Task/Anthropic] A task", (6, "Done")),
            _issue("Claude: [Chore/Anthropic] token not leading", (6, "Done")),
            {"title": None, "history": None},
            _issue("[Chore/Anthropic] Bad stamp", (6, "Done"))
            | {
                "history": {
                    "nodes": [{"createdAt": "not a time", "toState": {"name": "Done"}}]
                }
            },
        ]
        self.assertEqual(
            dt.count_issues(issues, START, END),
            {"plan": (0, 0), "chore": (0, 0)},
        )


class MergedIssuesTest(unittest.TestCase):
    LOG = "\n".join(
        [
            f"{_stamp(1)}\tfeat(ENG-11): Claude work (#901)",
            f"{_stamp(2)}\tfix(eng-12): Product work (#902)",
            f"{_stamp(3)}\tchore: No scope (#903)",
            f"{_stamp(4)}\tfeat(ENG-13)!: Breaking, Claude (#904)",
            f"{_stamp(5)}\tfeat(ENG-14): Unknown to the read (#905)",
            f"{_stamp(-2)}\tfeat(ENG-15): Yesterday (#899)",
        ]
    )
    TITLES = {
        11: "[Task/Bedrock] Claude: Give the tool a read",
        12: "[Task/Bedrock] Add a market",
        13: "[Task/Anthropic] Claude: Break a thing",
    }

    def test_scopes_give_issue_numbers_or_none(self) -> None:
        self.assertEqual(dt.merged_issues(self.LOG, START, END), [11, 12, None, 13, 14])

    def test_share_counts_claude_titles_only(self) -> None:
        numbers = dt.merged_issues(self.LOG, START, END)
        self.assertEqual(dt.claude_merges(numbers, self.TITLES), 2)

    def test_titles_read_is_one_team_scoped_call(self) -> None:
        calls = []

        def post(api_key, query, variables, error):
            calls.append(variables)
            return {"issues": {"nodes": [{"number": 11, "title": "Claude: x"}]}}

        with mock.patch.object(dt.linear_api, "post", post):
            got = dt.fetch_titles("key", "team", [12, 11, 12])
        self.assertEqual(got, {11: "Claude: x"})
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0]["filter"]["number"], {"in": [11, 12]})
        self.assertEqual(calls[0]["filter"]["team"], {"id": {"eq": "team"}})

    def test_no_numbers_makes_no_call(self) -> None:
        with mock.patch.object(dt.linear_api, "post", side_effect=AssertionError):
            self.assertEqual(dt.fetch_titles("key", "team", []), {})


class RenderTest(unittest.TestCase):
    def test_plurals(self) -> None:
        self.assertEqual(
            dt.render((7, 2), (1, 1), (0, 0)),
            "Today's progress: 7 PRs merged (2 Claude), 1 spec drafted (1 Claude),"
            " 0 chores completed (0 Claude).",
        )

    def test_an_unread_share_is_not_available(self) -> None:
        self.assertEqual(
            dt.render((7, None), (1, 0), (0, 0)),
            "Today's progress: 7 PRs merged (Claude n/a), 1 spec drafted"
            " (0 Claude), 0 chores completed (0 Claude).",
        )

    def test_unknown_counts_show_a_question_mark(self) -> None:
        self.assertEqual(
            dt.render(None, None, None),
            "Today's progress: ? PRs merged, ? specs drafted, ? chores completed.",
        )


class RunTest(unittest.TestCase):
    def _run(
        self,
        log_reader,
        issue_reader,
        title_reader=lambda numbers: {n: "[Task/Bedrock] Plain" for n in numbers},
    ) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = dt.run(
                ["--date", DAY.isoformat(), "--no-fetch"],
                log_reader=log_reader,
                issue_reader=issue_reader,
                title_reader=title_reader,
            )
        return code, out.getvalue(), err.getvalue()

    def test_a_failed_title_read_prints_not_available(self) -> None:
        def log_reader(start, *, fetch):
            return f"{int(start.timestamp()) + 60}\tfeat(ENG-1): Ship (#1)\n"

        def title_reader(numbers):
            self.assertEqual(numbers, [1])
            raise dt.DayTotalsError("Linear unreachable")

        code, out, err = self._run(log_reader, lambda start: [], title_reader)
        self.assertEqual(code, 0)
        self.assertIn("1 PR merged (Claude n/a)", out)
        self.assertIn("Claude share unknown", err)

    def test_an_unread_scoped_issue_is_named_and_counted_not_claude(self) -> None:
        def log_reader(start, *, fetch):
            stamp = int(start.timestamp()) + 60
            return f"{stamp}\tfeat(ENG-1): Ship (#1)\n{stamp}\tfeat(ENG-9): Gone (#2)\n"

        code, out, err = self._run(
            log_reader, lambda start: [], lambda numbers: {1: "Claude: Ship"}
        )
        self.assertEqual(code, 0)
        self.assertIn("2 PRs merged (1 Claude)", out)
        self.assertIn("1 scoped merge issue(s) not read, counted as not Claude: 9", err)

    def test_no_scoped_merge_reads_no_titles(self) -> None:
        def log_reader(start, *, fetch):
            return f"{int(start.timestamp()) + 60}\tchore: Direct (#1)\n"

        def title_reader(numbers):
            raise AssertionError("no scoped merge, so no read")

        code, out, _ = self._run(log_reader, lambda start: [], title_reader)
        self.assertEqual(code, 0)
        self.assertIn("1 PR merged (0 Claude)", out)

    def test_the_merged_share_comes_from_the_title_read(self) -> None:
        def log_reader(start, *, fetch):
            return f"{int(start.timestamp()) + 60}\tfeat(ENG-1): Ship (#1)\n"

        code, out, _ = self._run(
            log_reader, lambda start: [], lambda numbers: {1: "Claude: Ship"}
        )
        self.assertEqual(code, 0)
        self.assertIn("1 PR merged (1 Claude)", out)

    def test_all_counts_taken(self) -> None:
        def log_reader(start, *, fetch):
            self.assertFalse(fetch)
            return f"{int(start.timestamp()) + 60}\tfeat(ENG-1): Ship (#1)\n"

        def issue_reader(start):
            return [
                {
                    "title": "[Chore/Anthropic] Tidy",
                    "history": {
                        "nodes": [
                            {
                                "createdAt": (start + timedelta(hours=1)).isoformat(),
                                "toState": {"name": "Done"},
                            }
                        ]
                    },
                }
            ]

        code, out, err = self._run(log_reader, issue_reader)
        self.assertEqual(code, 0)
        self.assertEqual(
            out.strip(),
            "Today's progress: 1 PR merged (0 Claude), 0 specs drafted (0 Claude),"
            " 1 chore completed (0 Claude).",
        )
        self.assertEqual(err, "")

    def test_a_failed_read_still_prints_the_line(self) -> None:
        def log_reader(start, *, fetch):
            raise dt.DayTotalsError("fatal: bad revision 'origin/main'")

        def issue_reader(start):
            raise dt.DayTotalsError("DROPSET_LINEAR_API_KEY is unset")

        code, out, err = self._run(log_reader, issue_reader)
        self.assertEqual(code, 1)
        self.assertEqual(
            out.strip(),
            "Today's progress: ? PRs merged, ? specs drafted, ? chores completed.",
        )
        self.assertIn("bad revision", err)
        self.assertIn("DROPSET_LINEAR_API_KEY", err)


# REMOVE-ALIAS(ENG-2989)
class RetiredTokenTests(unittest.TestCase):
    def test_an_old_token_spec_still_counts_and_is_queried(self):
        issue = _issue("[Architect/Bedrock] Design", (5, "In Review"))
        self.assertEqual(dt.count_issues([issue], START, END)["plan"], (1, 0))
        self.assertEqual(dt.issue_title.verb_words("plan"), ("Plan", "Architect"))


if __name__ == "__main__":
    unittest.main()
