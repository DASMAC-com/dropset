#!/usr/bin/env python3
"""Unit tests for ``fleet_resume.py`` (stdlib ``unittest``; no pytest).

Nothing here talks to Linear or to iTerm: the two seams (``_post`` and the
``iterm_api`` entry points) are patched, and the assertions are on the plan the
tool would carry out and the verbs it would type.

**What these tests do not cover, deliberately.** The ``--apply`` path's *effect*
— tabs actually appearing — cannot be asserted without opening tabs in the
operator's live window and resuming real work sessions.

This suite used to also compile the emitted AppleScript with ``osacompile`` as a
stand-in for that. The tool no longer emits AppleScript — iTerm is driven
through its Python API via the shared ``iterm_api`` module — so what those cases
checked (that every term resolves against the iTerm dictionary) has no analogue
here and is not replaced by a mock pretending to be one. The API surface this
now depends on is exercised for real by the live dispatch path, not by a fake.
"""

from __future__ import annotations

import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

import fleet_resume as fr
import secrets_handoff
from tests import dev_config_fixture
from tests.test_session_dispatch import FLEET, NO_READING, Readings, reading


def setUpModule():
    # No hand-off unless a case asks for one (`test_secrets_handoff`): a session
    # running this suite holds real keys, and a pipe nobody reads would wait
    # out its bound in every `--apply` case. The run fixture sets no
    # architects' cap: the cases that want one set it.
    patcher = mock.patch.object(secrets_handoff, "switched_off", lambda: True)
    patcher.start()
    unittest.addModuleCleanup(patcher.stop)


#: The Cli cases' dev config: the Linear ids and the fleet's required knobs.
CONFIG = {**dev_config_fixture.LINEAR, **FLEET}


def _issue(identifier="ENG-889", state="In Progress", title="A task", priority=None):
    return {
        "identifier": identifier,
        "title": title,
        "priority": priority,
        "state": {"name": state, "type": "started"},
    }


def _page(nodes, has_next=False, cursor=None):
    return {
        "issues": {
            "pageInfo": {"hasNextPage": has_next, "endCursor": cursor},
            "nodes": nodes,
        }
    }


class TagOf(unittest.TestCase):
    def test_it_strips_the_prefix(self):
        self.assertEqual(fr.tag_of("ENG-889"), "889")
        self.assertEqual(fr.tag_of("eng-12"), "12")
        self.assertEqual(fr.tag_of("  ENG-7  "), "7")

    def test_a_non_eng_identifier_yields_none(self):
        # Skipped rather than turned into a bad `issue` argument.
        self.assertIsNone(fr.tag_of("OPS-4"))
        self.assertIsNone(fr.tag_of("ENG-"))
        self.assertIsNone(fr.tag_of(""))


class LiveTags(unittest.TestCase):
    def test_it_reads_the_tag_out_of_a_session_name(self):
        # The name carries a status glyph, so this is a search not a match.
        # These are the real shapes, copied from a live listing.
        names = ["◐ eng-914", "◑ eng-923"]
        with mock.patch.object(fr.iterm_api, "session_names", return_value=names):
            self.assertEqual(fr.live_tags(), {"914", "923"})

    def test_bare_and_role_prefixed_names_are_read_too(self):
        # The bare number is the name every issue-keyed session carries now;
        # `ceo-` / `exp-` are the pre-rename architect and explore spellings.
        names = ["◐ 1510", "◑ ceo-1572", "exp-1196", "◐ eng-0914"]
        with mock.patch.object(fr.iterm_api, "session_names", return_value=names):
            self.assertEqual(fr.live_tags(), {"1510", "1572", "1196", "914"})

    def test_a_session_with_no_tag_contributes_nothing(self):
        # A plain shell, or a day-keyed session — neither is resumed by this,
        # and `schedule-21`'s number is a day, not issue 21.
        names = [
            "Default",
            "◐ schedule-21",
            "housekeeping-3",
            "bash",
            "Python 3.12",
            "10:30",
            "✳ claude 2.1.5",
            "Fix bug 42",
        ]
        with mock.patch.object(fr.iterm_api, "session_names", return_value=names):
            self.assertEqual(fr.live_tags(), set())

    def test_no_open_windows_is_an_empty_set_not_an_error(self):
        with mock.patch.object(fr.iterm_api, "session_names", return_value=[]):
            self.assertEqual(fr.live_tags(), set())

    def test_an_unreachable_iterm_reports_and_yields_an_empty_set(self):
        # The failure DIRECTION is the assertion. Empty means "nothing looks
        # live", so --apply would open a duplicate tab per issue: visible, and
        # cheap to close. The opposite default — unreachable reads as
        # everything-live — would resume nothing and print a clean summary,
        # which is the failure nobody notices.
        err = io.StringIO()
        with (
            mock.patch.object(
                fr.iterm_api,
                "session_names",
                side_effect=fr.iterm_api.ItermUnavailable("API off"),
            ),
            redirect_stderr(err),
        ):
            self.assertEqual(fr.live_tags(), set())
        self.assertIn("API off", err.getvalue())


class ResumeCommand(unittest.TestCase):
    def test_it_types_the_substrate_aware_resume_verb(self):
        # `issue <n>` reads the session's own substrate marker, which is what
        # lets a mixed Bedrock/subscription fleet come back correctly with no substrate
        # knowledge in this tool.
        self.assertEqual(fr.resume_command("889"), "issue 889")

    def test_open_tabs_pairs_each_tag_with_its_tty(self):
        with mock.patch.object(
            fr.iterm_api, "open_tabs", return_value=["/dev/ttys4", "/dev/ttys5"]
        ) as opened:
            pairs = fr.open_tabs(["889", "852"])
        self.assertEqual(pairs, [("889", "/dev/ttys4"), ("852", "/dev/ttys5")])
        opened.assert_called_once_with(["issue 889", "issue 852"])

    def test_a_tag_with_no_tty_is_omitted_from_the_pairs(self):
        # Omitted rather than carried with a placeholder, so the pair list keeps
        # meaning "these can be marked"; `run` reconstructs the shortfall by
        # difference against what it requested.
        with mock.patch.object(
            fr.iterm_api, "open_tabs", return_value=["/dev/ttys4", None]
        ):
            self.assertEqual(fr.open_tabs(["889", "852"]), [("889", "/dev/ttys4")])


class Plan(unittest.TestCase):
    def _plan(self, issues, live):
        with (
            mock.patch.object(fr, "_post", return_value=_page(issues)),
            mock.patch.object(fr, "live_tags", return_value=live),
        ):
            return fr.plan("key", "proj")

    def test_an_issue_with_no_live_tab_is_resumed(self):
        result = self._plan([_issue("ENG-889")], set())
        self.assertEqual([e["tag"] for e in result["resume"]], ["889"])
        self.assertEqual(result["skipped_already_live"], [])

    def test_an_issue_with_a_live_tab_is_skipped_not_double_resumed(self):
        result = self._plan([_issue("ENG-889")], {"889"})
        self.assertEqual(result["resume"], [])
        self.assertEqual(
            [e["identifier"] for e in result["skipped_already_live"]], ["ENG-889"]
        )

    def test_a_mixed_fleet_splits_correctly(self):
        result = self._plan([_issue("ENG-1"), _issue("ENG-2"), _issue("ENG-3")], {"2"})
        self.assertEqual([e["tag"] for e in result["resume"]], ["1", "3"])
        self.assertEqual(len(result["skipped_already_live"]), 1)
        self.assertEqual(result["in_flight"], 3)

    def test_an_unrecognized_identifier_is_reported_not_resumed(self):
        result = self._plan([_issue("OPS-4")], set())
        self.assertEqual(result["resume"], [])
        self.assertEqual(len(result["unrecognized_identifier"]), 1)

    def test_it_filters_on_the_started_state_type(self):
        # The type, not the state names: In Progress and In Review both mean a
        # session owns the issue, and a workflow rename must not drop one.
        seen = []

        def fake(api_key, query, variables):
            seen.append(variables["filter"])
            return _page([])

        with (
            mock.patch.object(fr, "_post", side_effect=fake),
            mock.patch.object(fr, "live_tags", return_value=set()),
        ):
            fr.plan("key", "proj")
        self.assertEqual(seen[0]["state"], {"type": {"eq": "started"}})
        self.assertEqual(seen[0]["project"], {"id": {"eq": "proj"}})

    def test_a_next_page_with_no_cursor_raises_instead_of_looping(self):
        # Unreachable against a Relay-conforming server, but the failure mode
        # is an infinite loop re-issuing the identical query.
        with (
            mock.patch.object(fr, "_post", return_value=_page([], True, None)),
            mock.patch.object(fr, "live_tags", return_value=set()),
        ):
            with self.assertRaises(fr.FleetResumeError) as caught:
                fr.plan("key", "proj")
        self.assertIn("no cursor", str(caught.exception))

    def test_the_resume_list_is_in_priority_order_none_last(self):
        issues = [
            _issue("ENG-1", priority=0),
            _issue("ENG-2", priority=3),
            _issue("ENG-3", priority=1),
            _issue("ENG-4"),
            _issue("ENG-5", priority=3),
        ]
        result = self._plan(issues, set())
        self.assertEqual(
            [e["tag"] for e in result["resume"]], ["3", "2", "5", "1", "4"]
        )

    def test_it_follows_the_cursor(self):
        pages = [_page([_issue("ENG-1")], True, "c1"), _page([_issue("ENG-2")])]
        calls = []

        def fake(api_key, query, variables):
            calls.append(variables.get("after"))
            return pages[len(calls) - 1]

        with (
            mock.patch.object(fr, "_post", side_effect=fake),
            mock.patch.object(fr, "live_tags", return_value=set()),
        ):
            result = fr.plan("key", "proj")
        self.assertEqual([e["tag"] for e in result["resume"]], ["1", "2"])
        self.assertEqual(calls, [None, "c1"])


class Summary(unittest.TestCase):
    def test_it_states_the_three_counts(self):
        line = fr.summarize(
            {
                "in_flight": 4,
                "resume": [{}, {}, {}],
                "skipped_already_live": [{}],
                "unrecognized_identifier": [],
            }
        )
        self.assertIn("4 in flight", line)
        self.assertIn("3 to resume", line)
        self.assertIn("1 already live", line)

    def test_it_reports_tabs_that_could_not_be_marked(self):
        line = fr.summarize(
            {
                "in_flight": 1,
                "resume": [{}],
                "skipped_already_live": [],
                "unrecognized_identifier": [],
                "opened": 1,
                "unmarked": ["889"],
            }
        )
        self.assertIn("1 opened", line)
        self.assertIn("could not be marked", line)

    def test_the_unmarked_slot_carries_a_COUNT_and_the_tags(self):
        # It used to interpolate the list itself into a slot reading "N could
        # not be marked", printing a raw Python list repr where a count belongs.
        line = fr.summarize(
            {
                "in_flight": 2,
                "resume": [{}, {}],
                "skipped_already_live": [],
                "unrecognized_identifier": [],
                "opened": 2,
                "unmarked": ["889", "1042"],
            }
        )
        self.assertIn("2 could not be marked", line)
        self.assertIn("889, 1042", line)
        self.assertNotIn("['889'", line)

    def test_tabs_opened_without_a_tty_are_reported(self):
        # The silent path that actually bit: no tty came back, so nothing was
        # marked AND `unmarked` was empty, giving a clean-looking summary over
        # a total mark failure.
        line = fr.summarize(
            {
                "in_flight": 2,
                "resume": [{}, {}],
                "skipped_already_live": [],
                "unrecognized_identifier": [],
                "opened": 0,
                "unmarked": [],
                "no_tty": ["889", "1042"],
                "requested": 3,
            }
        )
        self.assertIn("2 of 3 requested produced no tty", line)
        self.assertIn("889, 1042", line)

    def test_the_denominator_is_omitted_when_requested_is_unknown(self):
        # Defaulting it to the numerator would assert that EVERY requested tab
        # failed — an unverified claim of the same species as the "opened"
        # wording this replaced.
        line = fr.summarize(
            {
                "in_flight": 1,
                "resume": [{}],
                "skipped_already_live": [],
                "unrecognized_identifier": [],
                "opened": 0,
                "unmarked": [],
                "no_tty": ["889"],
            }
        )
        self.assertIn("1 produced no tty", line)
        self.assertNotIn("requested", line)

    def test_a_fully_marked_run_stays_quiet(self):
        line = fr.summarize(
            {
                "in_flight": 1,
                "resume": [{}],
                "skipped_already_live": [],
                "unrecognized_identifier": [],
                "opened": 1,
                "unmarked": [],
                "no_tty": [],
            }
        )
        # A positive assertion too, so the test cannot pass on an empty
        # summary — both checks below are negative, and `return ""` would
        # satisfy them on its own.
        self.assertIn("1 opened", line)
        self.assertNotIn("could not be marked", line)
        self.assertNotIn("produced no tty", line)

    def test_unrecognized_identifiers_are_surfaced_when_present(self):
        """The one branch of `summarize` nothing else covers.

        An unrecognized identifier is an issue whose key `tag_of` could not
        parse, which means it is silently absent from both `resume` and
        `skipped_already_live` — the summary line is the only place it is ever
        mentioned. A dropped `if` here would read as a clean fleet.
        """
        line = fr.summarize(
            {
                "in_flight": 3,
                "resume": [{}],
                "skipped_already_live": [{}],
                "unrecognized_identifier": ["OPS-7"],
            }
        )
        self.assertIn("1 unrecognized", line)

    def test_no_unrecognized_clause_when_the_list_is_empty(self):
        """The counterpart: a clean fleet must not carry a `0 unrecognized`."""
        line = fr.summarize(
            {
                "in_flight": 1,
                "resume": [{}],
                "skipped_already_live": [],
                "unrecognized_identifier": [],
            }
        )
        self.assertNotIn("unrecognized", line)


class MarkAttention(unittest.TestCase):
    """The argv `mark_attention` passes is the ONLY consumer of the two flags
    this PR adds to `iterm-attend.sh`, and shell is untested by design here —
    so without these cases nothing anywhere asserts the two sides agree.

    Note this is NOT the declared `--apply`-effect gap: asserting the argv
    opens no tabs and resumes no sessions.
    """

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = self._tmp.name
        # Every case points ATTEND_SCRIPT at a stub, so the test-run switch
        # the fixture sets can be lifted here without reaching a real tab.
        dev_config_fixture.use(
            self, {**dev_config_fixture.LINEAR, fr.iterm_api.DISABLED_KEY: False}
        )

    def test_the_test_run_switch_skips_the_mark(self):
        record = os.path.join(self.root, "ran.txt")
        stub = self._stub("#!/bin/sh\n: > " + record + "\nexit 0\n")
        dev_config_fixture.use(self, dev_config_fixture.LINEAR)
        with mock.patch.object(fr.iterm_api, "ATTEND_SCRIPT", Path(stub)):
            self.assertFalse(fr.mark_attention("/dev/ttys009"))
        self.assertFalse(os.path.exists(record))

    def _stub(self, body: str, mode: int = 0o755) -> str:
        path = os.path.join(self.root, "iterm-attend.sh")
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(body)
        os.chmod(path, mode)
        return path

    def test_it_passes_the_tty_and_the_mark_flag(self):
        record = os.path.join(self.root, "argv.txt")
        stub = self._stub('#!/bin/sh\nprintf "%s\\n" "$@" > ' + record + "\nexit 0\n")
        with mock.patch.object(fr.iterm_api, "ATTEND_SCRIPT", Path(stub)):
            self.assertTrue(fr.mark_attention("/dev/ttys009"))
        with open(record, encoding="utf-8") as fh:
            argv = fh.read().split()
        # Exactly the contract iterm-attend.sh's own arg loop parses.
        self.assertEqual(argv, ["--tty", "/dev/ttys009", "--mark"])

    def test_a_non_zero_exit_reports_false(self):
        stub = self._stub("#!/bin/sh\nexit 3\n")
        with mock.patch.object(fr.iterm_api, "ATTEND_SCRIPT", Path(stub)):
            self.assertFalse(fr.mark_attention("/dev/ttys009"))

    def test_a_missing_script_reports_false(self):
        with mock.patch.object(
            fr.iterm_api, "ATTEND_SCRIPT", Path(self.root) / "gone.sh"
        ):
            self.assertFalse(fr.mark_attention("/dev/ttys009"))

    def test_a_non_executable_script_reports_false_rather_than_raising(self):
        # `.exists()` is not `.access(X_OK)`. Uncaught, this raised a traceback
        # after every tab was already open and resumed.
        stub = self._stub("#!/bin/sh\nexit 0\n", mode=0o644)
        with mock.patch.object(fr.iterm_api, "ATTEND_SCRIPT", Path(stub)):
            self.assertFalse(fr.mark_attention("/dev/ttys009"))


class BranchPrs(unittest.TestCase):
    def test_one_call_aliases_every_digit_tag(self):
        sent = []
        repo = {"b1": {"nodes": [{"number": 3, "state": "OPEN"}]}, "b2": None}

        def gh(args):
            sent.append(args)
            return 0, json.dumps({"data": {"repository": repo}}), ""

        got = fr.branch_prs(["1", "2", "x; rm"], gh)
        self.assertEqual(len(sent), 1)
        query = sent[0][-1]
        self.assertIn('headRefName: "eng-1"', query)
        self.assertNotIn("rm", query)
        self.assertEqual(got, {"1": [{"number": 3, "state": "OPEN"}], "2": []})

    def test_a_failed_call_raises(self):
        with self.assertRaises(fr.FleetResumeError):
            fr.branch_prs(["1"], lambda _a: (1, "", "HTTP 502"))

    def test_merged_only(self):
        self.assertTrue(fr.merged_only([{"state": "MERGED"}]))
        self.assertFalse(fr.merged_only([{"state": "MERGED"}, {"state": "OPEN"}]))
        self.assertFalse(fr.merged_only([]))

    def test_a_failed_read_annotates_nothing_and_says_why(self):
        entries = [{"tag": "1", "state": "In Review"}]
        why = fr.annotate_merged(entries, lambda _a: (1, "", "down"))
        self.assertIn("not annotated", why)
        self.assertNotIn("note", entries[0])


class Cli(unittest.TestCase):
    def setUp(self):
        self._env = mock.patch.dict(os.environ, {"DROPSET_LINEAR_API_KEY": "k"})
        self._env.start()
        self.addCleanup(self._env.stop)
        dev_config_fixture.use(self, CONFIG)
        # A green machine unless a case says otherwise, and a scratch
        # substrate directory for the class records.
        self.probe = Readings(reading())
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.state = Path(scratch.name)
        for name, value in (
            ("probe", self.probe),
            ("state_dir", lambda: self.state),
        ):
            patcher = mock.patch.object(fr.session_dispatch, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        # No case reaches the real GitHub: the roll-call's PR read fails soft.
        self.gh = mock.MagicMock(return_value=(1, "", "test: no gh"))
        patcher = mock.patch.object(fr, "_gh", self.gh)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_a_merged_in_review_session_is_resumed_and_annotated(self):
        merged = {"b889": {"nodes": [{"number": 7, "state": "MERGED"}]}}
        self.gh.return_value = (0, json.dumps({"data": {"repository": merged}}), "")
        issue = _issue("ENG-889")
        issue["state"] = {"name": "In Review", "type": "started"}
        with (
            mock.patch.object(fr, "_post", return_value=_page([issue])),
            mock.patch.object(fr, "live_tags", return_value=set()),
        ):
            code, out, err = self._run()
        self.assertEqual(code, 0)
        entry = json.loads(out)["resume"][0]
        self.assertEqual(entry["note"], fr.MERGED_NOTE)
        self.assertIn(f"889: {fr.MERGED_NOTE}", err)

    def _run(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = fr.run(["fleet_resume.py", *argv])
        return code, out.getvalue(), err.getvalue()

    def test_a_bare_run_opens_nothing(self):
        with (
            mock.patch.object(fr, "_post", return_value=_page([_issue("ENG-889")])),
            mock.patch.object(fr, "live_tags", return_value=set()),
            mock.patch.object(fr.iterm_api, "open_tabs") as opened,
        ):
            code, out, err = self._run()
        self.assertEqual(code, 0)
        opened.assert_not_called()
        self.assertIn("read-only", err)
        self.assertEqual(json.loads(out)["resume"][0]["tag"], "889")

    def test_apply_opens_and_marks(self):
        with (
            mock.patch.object(fr, "_post", return_value=_page([_issue("ENG-889")])),
            mock.patch.object(fr, "live_tags", return_value=set()),
            mock.patch.object(fr.iterm_api, "open_tabs", return_value=["/dev/ttys009"]),
            mock.patch.object(fr, "mark_attention", return_value=True) as marker,
        ):
            code, out, _ = self._run("--apply")
        self.assertEqual(code, 0)
        marker.assert_called_once_with("/dev/ttys009")
        parsed = json.loads(out)
        self.assertEqual(parsed["opened"], 1)
        self.assertEqual(parsed["unmarked"], [])

    def test_apply_with_nothing_to_resume_runs_no_applescript(self):
        with (
            mock.patch.object(fr, "_post", return_value=_page([_issue("ENG-889")])),
            mock.patch.object(fr, "live_tags", return_value={"889"}),
            mock.patch.object(fr.iterm_api, "open_tabs") as opened,
        ):
            code, out, _ = self._run("--apply")
        self.assertEqual(code, 0)
        opened.assert_not_called()
        self.assertEqual(json.loads(out)["opened"], 0)

    def test_a_failed_mark_is_reported_not_fatal(self):
        with (
            mock.patch.object(fr, "_post", return_value=_page([_issue("ENG-889")])),
            mock.patch.object(fr, "live_tags", return_value=set()),
            mock.patch.object(fr.iterm_api, "open_tabs", return_value=["/dev/ttys009"]),
            mock.patch.object(fr, "mark_attention", return_value=False),
        ):
            code, out, err = self._run("--apply")
        # The tab is open and resumed either way; only the tint is missing.
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out)["unmarked"], ["889"])
        self.assertIn("could not be marked", err)

    def test_tabs_that_report_no_tty_are_tracked_against_what_was_requested(self):
        # The measured silent failure: the AppleScript ran and tabs opened, but
        # nothing parsed as a tty. `unmarked` stays empty because it is derived
        # from what DID parse, so without `no_tty` the run reports total
        # success over a total mark failure.
        with (
            mock.patch.object(fr, "_post", return_value=_page([_issue("ENG-889")])),
            mock.patch.object(fr, "live_tags", return_value=set()),
            mock.patch.object(fr.iterm_api, "open_tabs", return_value=[None]),
            mock.patch.object(fr, "mark_attention", return_value=True) as marker,
        ):
            code, out, err = self._run("--apply")
        self.assertEqual(code, 0)
        marker.assert_not_called()
        parsed = json.loads(out)
        self.assertEqual(parsed["opened"], 0)
        self.assertEqual(parsed["unmarked"], [])
        self.assertEqual(parsed["no_tty"], ["889"])
        self.assertEqual(parsed["requested"], 1)
        self.assertIn("1 of 1 requested produced no tty", err)

    def test_a_partial_tty_shortfall_is_reported(self):
        with (
            mock.patch.object(
                fr,
                "_post",
                return_value=_page([_issue("ENG-889"), _issue("ENG-1042")]),
            ),
            mock.patch.object(fr, "live_tags", return_value=set()),
            mock.patch.object(fr.iterm_api, "open_tabs", return_value=["/dev/ttys009"]),
            mock.patch.object(fr, "mark_attention", return_value=True),
        ):
            code, out, err = self._run("--apply")
        self.assertEqual(code, 0)
        parsed = json.loads(out)
        self.assertEqual(parsed["opened"], 1)
        self.assertEqual(parsed["no_tty"], ["1042"])
        self.assertIn("1042", err)

    def test_a_failure_part_way_through_does_not_offer_resumed_tags_for_rerun(self):
        """The double-resume this exists to prevent.

        A driver failure after k tabs were opened left those k sessions running,
        and listing the whole batch under "run these by hand" put a second agent
        on each of those branches — the expensive direction. Only the
        tail that was never opened may appear there.
        """
        with (
            mock.patch.object(
                fr,
                "_post",
                return_value=_page(
                    [_issue("ENG-889"), _issue("ENG-890"), _issue("ENG-891")]
                ),
            ),
            mock.patch.object(fr, "live_tags", return_value=set()),
            mock.patch.object(
                fr.iterm_api,
                "open_tabs",
                side_effect=fr.iterm_api.ItermUnavailable(
                    "driver broke", ttys=["/dev/ttys009"]
                ),
            ),
        ):
            with self.assertRaises(fr.FleetResumeError) as caught:
                fr.run(["fleet_resume.py", "--apply"])
        message = str(caught.exception)
        self.assertIn("already resumed", message)

        # 889 was dispatched, so it must not be in the hand-run list; the other
        # two must be.
        hand_run = message.split("run these by hand:")[1]
        self.assertNotIn("889", hand_run)
        self.assertIn("890", hand_run)
        self.assertIn("891", hand_run)

    def test_a_tag_whose_tab_was_never_typed_into_is_still_listed(self):
        """The silent dropped resume — worse than the double-resume it replaces.

        The driver recorded a position for tag 890's tab but could not reach a
        session in it, so no resume verb was ever typed. Deriving the retry set
        from the partial's LENGTH reported 890 as already resumed, and that issue
        silently never got an agent.
        """
        with (
            mock.patch.object(
                fr,
                "_post",
                return_value=_page(
                    [_issue("ENG-889"), _issue("ENG-890"), _issue("ENG-891")]
                ),
            ),
            mock.patch.object(fr, "live_tags", return_value=set()),
            mock.patch.object(
                fr.iterm_api,
                "open_tabs",
                side_effect=fr.iterm_api.ItermUnavailable(
                    "driver broke", ttys=["/dev/ttys009", None], untyped=[1]
                ),
            ),
        ):
            with self.assertRaises(fr.FleetResumeError) as caught:
                fr.run(["fleet_resume.py", "--apply"])
        message = str(caught.exception)

        # Only 889 actually resumed.
        self.assertIn("1 session(s) were already resumed", message)
        hand_run = message.split("run these by hand:")[1]
        self.assertIn("890", hand_run)
        self.assertIn("891", hand_run)
        self.assertNotIn("889", hand_run)

    def test_a_failure_that_opened_nothing_still_lists_every_tag(self):
        # An iTerm that was never reachable resumed nothing, so the whole batch
        # is still a hand-run. The partial must not swallow the common case.
        with (
            mock.patch.object(
                fr, "_post", return_value=_page([_issue("ENG-889"), _issue("ENG-890")])
            ),
            mock.patch.object(fr, "live_tags", return_value=set()),
            mock.patch.object(
                fr.iterm_api,
                "open_tabs",
                side_effect=fr.iterm_api.ItermUnavailable("API off"),
            ),
        ):
            with self.assertRaises(fr.FleetResumeError) as caught:
                fr.run(["fleet_resume.py", "--apply"])
        message = str(caught.exception)
        self.assertNotIn("already resumed", message)
        hand_run = message.split("run these by hand:")[1]
        self.assertIn("889", hand_run)
        self.assertIn("890", hand_run)

    def _two_in_flight(self, *argv, readings):
        self.probe.readings = list(readings)
        (self.state / "889.class").write_text("free 4242\n")
        with (
            mock.patch.object(
                fr, "_post", return_value=_page([_issue("ENG-889"), _issue("ENG-890")])
            ),
            mock.patch.object(fr, "live_tags", return_value=set()),
            mock.patch.object(
                fr.iterm_api, "open_tabs", side_effect=lambda c: ["/dev/a"] * len(c)
            ) as opened,
            mock.patch.object(fr, "mark_attention", return_value=True),
        ):
            code, out, err = self._run(*argv)
        return code, json.loads(out), err, opened

    def test_the_gate_reads_each_class_back_and_holds_what_does_not_fit(self):
        refused = reading(slots=0, reasons=["wait"], longest=465, waiting=1, building=3)
        code, parsed, err, opened = self._two_in_flight("--apply", readings=(refused,))
        self.assertEqual(code, 0)
        # 889's record says free, so the pool-lock wait cannot refuse it; 890
        # has none, which reads as building.
        opened.assert_called_once_with(["issue 889"])
        self.assertEqual([e["tag"] for e in parsed["resume"]], ["889"])
        self.assertEqual(parsed["resume"][0]["class"], "free")
        wait = "longest build wait 7m45s on the pool lock (limit 2m00s)"
        self.assertEqual(
            [(e["tag"], e["class"], e["reason"]) for e in parsed["held"]],
            [("890", "building", wait)],
        )
        self.assertIn(f"held  issue 890: {wait}", err)
        self.assertIn("1 held by the machine gate", err)
        self.assertIn("clients 4 of 20 (builders 3, free 1, architects 0 of 4", err)

    def test_the_total_holds_a_free_resume_too(self):
        full = reading(slots=0, reasons=["total"], free_reasons=["total"], building=20)
        code, parsed, err, opened = self._two_in_flight("--apply", readings=(full,))
        opened.assert_not_called()
        self.assertEqual([e["tag"] for e in parsed["held"]], ["889", "890"])
        self.assertIn("held  issue 889 (free): 20 clients of the total 20", err)

    def test_the_read_only_plan_shows_the_holds_too(self):
        refused = reading(slots=0, reasons=["wait"], longest=465, waiting=1)
        code, parsed, err, opened = self._two_in_flight(readings=(refused,))
        opened.assert_not_called()
        self.assertEqual([e["tag"] for e in parsed["held"]], ["890"])

    def test_an_applying_resume_reserves_and_the_plan_writes_nothing(self):
        # The plan only reads: it neither locks nor writes the ledger.
        self._two_in_flight(readings=(reading(),))
        ledger = self.state / fr.session_dispatch.LEDGER
        self.assertFalse(ledger.exists())
        # `--apply` reserves both resumes on the live count it read (0).
        self._two_in_flight("--apply", readings=(reading(),))
        self.assertEqual(ledger.read_text().split()[1], "2")

    def test_over_budget_resumes_past_the_machine(self):
        refused = reading(slots=0, reasons=["wait"], longest=465, waiting=1)
        code, parsed, err, opened = self._two_in_flight(
            "--apply", "--over-budget", readings=(refused,)
        )
        opened.assert_called_once_with(["issue 889", "issue 890"])
        self.assertEqual(parsed["held"], [])
        self.assertIn("over budget, admitted anyway: issue 890", err)

    def test_no_reading_resumes_under_the_cap(self):
        code, parsed, err, opened = self._two_in_flight(
            "--apply", readings=(NO_READING,)
        )
        self.assertEqual(parsed["opened"], 2)
        self.assertIn("no machine reading", err)

    def _architects_in_flight(
        self, *argv, cap="2", live=("9",), tier="advisor", knob_key=None
    ):
        """Three architects to resume (priorities 3, 1, 2) and the live ones
        `live` names, each with its `.class` and `.tier` records. With
        `tier=None` they are tasks (no `.tier`, building) and `cap` is the
        task knob's."""
        knob_key = knob_key or fr.session_dispatch.ARCHITECT_KNOB
        for n, tag in enumerate(("101", "102", "103", *live)):
            cls = "free" if tier else "building"
            (self.state / f"{tag}.class").write_text(f"{cls} {5000 + n}\n")
            if tier:
                (self.state / f"{tag}.tier").write_text(f"{tier}\n")
            (self.state / tag).write_text("bedrock\n")  # the substrate marker
        pids = {5003 + n for n in range(len(live))}
        issues = [
            _issue("ENG-101", priority=3),
            _issue("ENG-102", priority=1),
            _issue("ENG-103", priority=2),
        ]
        knob = {knob_key: cap} if cap is not None else {}
        with (
            dev_config_fixture.applied({**CONFIG, **knob}),
            mock.patch.object(fr, "_post", return_value=_page(issues)),
            mock.patch.object(fr, "live_tags", return_value=set(live)),
            mock.patch.object(
                fr.session_dispatch, "live_claude_pids", return_value=pids
            ),
            mock.patch.object(
                fr.iterm_api, "open_tabs", side_effect=lambda c: ["/dev/a"] * len(c)
            ) as opened,
            mock.patch.object(fr, "mark_attention", return_value=True),
        ):
            code, out, err = self._run(*argv)
        return code, json.loads(out), err, opened

    def test_resumed_architects_meet_the_cap_in_priority_order(self):
        code, parsed, err, opened = self._architects_in_flight("--apply", cap="2")
        self.assertEqual(code, 0)
        # One live architect (9) leaves one slot: the urgent resume takes it.
        opened.assert_called_once_with(["issue 102"])
        self.assertEqual(
            [(e["tag"], e["reason"]) for e in parsed["held"]],
            [("103", "architects (2 of 2)"), ("101", "architects (2 of 2)")],
        )
        self.assertIn("held  issue 103 (architect, free): architects (2 of 2)", err)
        self.assertIn("would free a slot: an architect session closing", err)
        self.assertIn("architects 2 of 2, tasks 0 of 16)", err)

    def test_resumed_tasks_meet_the_task_cap_in_priority_order(self):
        code, parsed, err, opened = self._architects_in_flight(
            "--apply", cap="2", tier=None, knob_key=fr.session_dispatch.TASK_KNOB
        )
        self.assertEqual(code, 0)
        # One live task (9) leaves one slot: the urgent resume takes it.
        opened.assert_called_once_with(["issue 102"])
        self.assertEqual(
            [(e["tag"], e["reason"]) for e in parsed["held"]],
            [("103", "tasks (2 of 2)"), ("101", "tasks (2 of 2)")],
        )
        self.assertIn("would free a slot: a task session closing", err)

    def test_unset_reads_the_default_of_four(self):
        code, parsed, _, opened = self._architects_in_flight("--apply", cap=None)
        opened.assert_called_once_with(["issue 102", "issue 103", "issue 101"])
        self.assertEqual(parsed["held"], [])

    def test_over_budget_resumes_every_architect_and_says_so(self):
        code, parsed, err, opened = self._architects_in_flight(
            "--apply", "--over-budget", cap="1"
        )
        opened.assert_called_once_with(["issue 102", "issue 103", "issue 101"])
        self.assertIn(
            "over budget, admitted anyway: issue 102 (architect, free): architects", err
        )

    def test_a_missing_env_var_raises_a_user_facing_error(self):
        with mock.patch.dict(os.environ, {"DROPSET_LINEAR_API_KEY": ""}):
            with self.assertRaises(fr.FleetResumeError) as caught:
                fr.run(["fleet_resume.py"])
        self.assertIn("DROPSET_LINEAR_API_KEY", str(caught.exception))

    def test_main_maps_that_error_to_exit_one_rather_than_a_traceback(self):
        err = io.StringIO()
        with mock.patch.dict(os.environ, {"DROPSET_LINEAR_API_KEY": ""}):
            with mock.patch.object(fr.sys, "argv", ["fleet_resume.py"]):
                with redirect_stderr(err):
                    code = fr.main()
        self.assertEqual(code, 1)
        self.assertIn("DROPSET_LINEAR_API_KEY", err.getvalue())


if __name__ == "__main__":
    unittest.main()
