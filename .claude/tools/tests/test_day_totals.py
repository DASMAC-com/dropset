# cspell:word tzset

"""Tests for ``day_totals.py``, the close-out's one-line day totals.

The CLI tests inject both readers, so no git or network call runs.
"""

from __future__ import annotations

import io
import os
import sys
import time
import unittest
from contextlib import redirect_stderr, redirect_stdout
from datetime import date, datetime, timedelta, timezone
from unittest import mock
from zoneinfo import ZoneInfo

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import day_totals as dt  # noqa: E402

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
    def test_architect_counts_in_review_or_done_once(self) -> None:
        issues = [
            _issue(
                "[Architect/Anthropic] Design a thing", (9, "Done"), (4, "In Review")
            ),
            _issue("[Architect] Bare token", (5, "In Review")),
            _issue("[Architect/Bedrock] Still drafting", (5, "In Progress")),
            _issue("[Architect/Bedrock] Reviewed yesterday", (-3, "In Review")),
        ]
        self.assertEqual(dt.count_issues(issues, START, END)["architect"], 2)

    def test_chore_counts_only_done(self) -> None:
        issues = [
            _issue("[Chore/Anthropic] Claude: Tidy", (6, "Done")),
            _issue("[chore/bedrock] lower-case token", (7, "Done")),
            _issue("[Chore/Anthropic] Handed off", (6, "In Review")),
            _issue("[Chore/Anthropic] Done tomorrow", (30, "Done")),
        ]
        self.assertEqual(dt.count_issues(issues, START, END)["chore"], 2)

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
            dt.count_issues(issues, START, END), {"architect": 0, "chore": 0}
        )


class RenderTest(unittest.TestCase):
    def test_plurals(self) -> None:
        self.assertEqual(
            dt.render(7, 1, 0),
            "Today's progress: 7 PRs merged, 1 spec drafted, 0 chores completed.",
        )

    def test_unknown_counts_show_a_question_mark(self) -> None:
        self.assertEqual(
            dt.render(None, None, None),
            "Today's progress: ? PRs merged, ? specs drafted, ? chores completed.",
        )


class RunTest(unittest.TestCase):
    def _run(self, log_reader, issue_reader) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = dt.run(
                ["--date", DAY.isoformat(), "--no-fetch"],
                log_reader=log_reader,
                issue_reader=issue_reader,
            )
        return code, out.getvalue(), err.getvalue()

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
            "Today's progress: 1 PR merged, 0 specs drafted, 1 chore completed.",
        )
        self.assertEqual(err, "")

    def test_a_failed_read_still_prints_the_line(self) -> None:
        def log_reader(start, *, fetch):
            raise dt.DayTotalsError("fatal: bad revision 'origin/main'")

        def issue_reader(start):
            raise dt.DayTotalsError("LINEAR_API_KEY is unset")

        code, out, err = self._run(log_reader, issue_reader)
        self.assertEqual(code, 1)
        self.assertEqual(
            out.strip(),
            "Today's progress: ? PRs merged, ? specs drafted, ? chores completed.",
        )
        self.assertIn("bad revision", err)
        self.assertIn("LINEAR_API_KEY", err)


if __name__ == "__main__":
    unittest.main()
