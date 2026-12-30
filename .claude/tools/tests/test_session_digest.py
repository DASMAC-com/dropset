"""Stdlib ``unittest`` tests for ``session_digest.py``, the ``digest``
subcommand of ``session_metrics.py``.

Run via the repo's ``make tools-tests``. Every fixture is a temporary projects
tree and base checkout; nothing reads the real Claude home.
"""

from __future__ import annotations

import contextlib
import io
import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import bootstrap_marker
import flow_shapes
import operator_asks
import session_digest as sd
import session_metrics as sm
from tests import rates_fixture


def setUpModule():
    rates_fixture.install()


def tearDownModule():
    rates_fixture.uninstall()


MODEL = "claude-opus-5-5"
NOW = "2026-10-24T12:00:00Z"
SINCE = "2026-10-23T12:00:00Z"
# Inside the window and over an hour before `NOW`, so not live by age.
WINDOW_MTIME = 1_792_821_600  # 2026-10-24T06:00Z


def record(kind: str, stamp: str, cwd: str, **extra) -> dict:
    return {"type": kind, "timestamp": stamp, "cwd": cwd, **extra}


def assistant(msg_id: str, stamp: str, cwd: str, usage: dict, text: str = "") -> dict:
    content = [{"type": "text", "text": text}] if text else []
    return record(
        "assistant",
        stamp,
        cwd,
        message={"id": msg_id, "model": MODEL, "usage": usage, "content": content},
    )


def prompt(stamp: str, cwd: str, text: str) -> dict:
    return record("user", stamp, cwd, message={"role": "user", "content": text})


WRITE = {"cache_creation_input_tokens": 1_000_000, "output_tokens": 0}
READ = {"cache_read_input_tokens": 1_000_000, "output_tokens": 0}


class DigestFixture(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.base = root / "repo" / "dropset"
        (self.base / ".claude").mkdir(parents=True)
        self.projects = root / "projects"
        self.worktree = f"{self.base}/.claude/worktrees/2170"
        self.substrate_dir = self.base / sm.SUBSTRATE_DIR

    def write(self, cwd: str, session: str, records: list[dict], mtime=None) -> Path:
        slug = sm.slugify(Path(cwd))
        path = self.projects / slug / f"{session}.jsonl"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("".join(json.dumps(r) + "\n" for r in records))
        if mtime is not None:
            os.utime(path, (mtime, mtime))
        return path

    def mark(self, session: str, substrate: str) -> None:
        sessions = self.substrate_dir / "sessions"
        sessions.mkdir(parents=True, exist_ok=True)
        (sessions / session).write_text(substrate + "\n")

    def run_digest(self, *extra: str) -> dict:
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rc = sm.main(
                [
                    "digest",
                    "--base",
                    str(self.base),
                    "--projects",
                    str(self.projects),
                    "--now",
                    NOW,
                    "--since",
                    SINCE,
                    *extra,
                ]
            )
        self.assertEqual(rc, 0)
        return json.loads(out.getvalue())

    def digest_text(self) -> str:
        return (self.base / sd.DIGEST_DIR / "digest-2026-10-24.md").read_text()

    def twin(self) -> dict:
        return json.loads(
            (self.base / sd.DIGEST_DIR / "digest-2026-10-24.json").read_text()
        )


class DiscoveryTests(DigestFixture):
    def test_only_the_base_and_its_worktrees_are_enumerated(self):
        recent = 1_761_300_000
        mine = self.write(str(self.base), "a", [], mtime=recent)
        tree = self.write(self.worktree, "b", [], mtime=recent)
        # A sibling repo whose slug merely starts with the base's.
        self.write(f"{self.base}-beta", "c", [], mtime=recent)
        old = self.write(self.worktree, "d", [], mtime=recent - 10_000)
        found = sd.discover(self.projects, self.base, recent - 1)
        self.assertEqual(sorted(found), sorted([mine, tree]))
        self.assertNotIn(old, found)

    def test_an_adopted_transcript_is_digested_once_under_its_worktree(self):
        # `resolve_session.adopt_session` hard-links a base-filed transcript
        # under the worktree's slug; both names must not each become a row.
        recent = 1_761_300_000
        base_copy = self.write(str(self.base), "s", [], mtime=recent)
        linked = self.projects / sm.slugify(Path(self.worktree)) / "s.jsonl"
        linked.parent.mkdir(parents=True, exist_ok=True)
        os.link(base_copy, linked)
        found = sd.discover(self.projects, self.base, recent - 1)
        self.assertEqual(found, [linked])


class LastCloseTests(unittest.TestCase):
    def test_the_newest_parseable_until_is_the_close(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            self.assertIsNone(sd.last_close(directory))
            lines = [
                {"date": "2026-10-23", "until": "2026-10-23T11:55:00"},
                {"date": "2026-10-24", "until": "2026-10-24T11:55:00"},
                {"date": "2026-10-22", "until": "garbage"},
                {"date": "2026-10-21"},
            ]
            (directory / sd.HISTORY_NAME).write_text(
                "".join(json.dumps(e) + "\n" for e in lines) + "not json\n"
            )
            self.assertEqual(
                sd.last_close(directory).isoformat(), "2026-10-24T11:55:00+00:00"
            )


class SessionAccountTests(unittest.TestCase):
    def test_the_block_runs_to_the_next_heading_verbatim(self):
        text = "done\n\n## Session account\n\n- cost $3\n- 40 turns\n\n## Next\nx"
        self.assertEqual(
            sd.account_block(text),
            ["## Session account", "", "- cost $3", "- 40 turns"],
        )

    def test_a_bold_label_counts_and_absence_is_none(self):
        self.assertEqual(
            sd.account_block("**Session account**: $2"), ["**Session account**: $2"]
        )
        self.assertIsNone(sd.account_block("no account here"))


class EndToEndTests(DigestFixture):
    def build(self):
        cwd = self.worktree
        # A Bedrock task session spanning two UTC days, the first before the
        # window: only its second day is this digest's slice.
        self.write(
            cwd,
            "11111111-aaaa",
            [
                prompt(
                    "2026-10-23T10:00:00.000Z",
                    cwd,
                    "<command-name>/init-pr</command-name>",
                ),
                assistant("m1", "2026-10-23T10:01:00.000Z", cwd, WRITE),
                assistant("m2", "2026-10-24T09:00:00.000Z", cwd, WRITE),
                assistant(
                    "m3",
                    "2026-10-24T09:05:00.000Z",
                    cwd,
                    READ,
                    text="## Session account\n\nShipped the digest.",
                ),
            ],
            mtime=WINDOW_MTIME,
        )
        self.mark("11111111-aaaa", "bedrock")
        # A subscription chore in the base checkout, attributed by its prompt.
        base = str(self.base)
        self.write(
            base,
            "22222222-bbbb",
            [
                prompt("2026-10-24T08:00:00.000Z", base, "/chore 2001"),
                assistant("m9", "2026-10-24T08:01:00.000Z", base, READ),
            ],
            mtime=WINDOW_MTIME,
        )
        # The sidecar sits beside the substrate record `mark` wrote.
        estimate = self.base / sd.ESTIMATE_DIR / f"11111111-aaaa{sd.ESTIMATE_SUFFIX}"
        estimate.write_text('{"session_id": "11111111-aaaa", "cost_usd": 20.0}')

    def test_an_unrated_model_is_named_beside_the_cumulative(self):
        agg = sm.SessionAggregator()
        agg.ingest_main_line(
            json.dumps(
                {
                    "type": "assistant",
                    "message": {
                        "id": "m1",
                        "model": MODEL,
                        "usage": {"output_tokens": 1_000_000},
                    },
                }
            )
        )
        agg.ingest_subagent_line(
            "lens",
            json.dumps(
                {
                    "type": "assistant",
                    "message": {
                        "id": "m2",
                        "model": "claude-x",
                        "usage": {"output_tokens": 1000},
                    },
                }
            ),
        )
        report = agg.finish(sm.SUBSTRATE_BEDROCK)
        digest = sd.SessionDigest(
            session_id="33333333-cccc",
            head=sd.Head(),
            substrate=sm.SUBSTRATE_BEDROCK,
            live=False,
            report=report,
            estimate=None,
        )
        dollars = sm.money(rates_fixture.table()[MODEL].output)
        self.assertIn(
            f"- **Cumulative**: {dollars}, excluding claude-x, no rate, 1 turn(s)",
            "\n".join(sd.session_block(digest)),
        )
        # No rated model: every figure in the block is withheld by name.
        with rates_fixture.rates(""):
            report = agg.finish(sm.SUBSTRATE_BEDROCK)
            digest = sd.SessionDigest(
                session_id="33333333-cccc",
                head=sd.Head(),
                substrate=sm.SUBSTRATE_BEDROCK,
                live=False,
                report=report,
                estimate=None,
                days={"2026-12-06": {"dollars": 0.0, "rewarm": 0.0, "turns": 1}},
            )
            block = "\n".join(sd.session_block(digest))
        self.assertIn(
            f"- 2026-12-06: withheld, no rate for {MODEL}, claude-x, 1 turn(s)", block
        )
        self.assertIn(
            f"- **Cumulative**: withheld, no rate for {MODEL}, claude-x, 1 turn(s)",
            block,
        )
        self.assertNotIn("$0", block)

    def test_a_trivial_session_is_one_row_of_the_closing_table(self):
        self.build()
        self.run_digest()
        text = self.digest_text()
        # ENG-2001: no account, 1 turn — a row, not a block.
        self.assertNotIn("### ENG-2001", text)
        self.assertNotIn("**Session account**: no account", text)
        trivial = text.split("## Trivial sessions")[1]
        self.assertIn("| Issue | Verb | Cost | Turns |", trivial)
        cost = f"{sm.money(rates_fixture.table()[MODEL].cache_read)} ({sm.NOT_BILLED})"
        self.assertIn(f"| ENG-2001 (22222222) | chore | {cost} | 1 |", trivial)
        # The session with an account keeps its block, before the table.
        self.assertLess(text.index("### ENG-2170"), text.index("## Trivial sessions"))
        self.assertNotIn("ENG-2170", trivial)

    def test_the_digest_slices_prices_and_attributes_each_session(self):
        self.build()
        summary = self.run_digest("--digest-full")
        self.assertEqual(summary["sessions"], 2)
        rates = rates_fixture.table()[MODEL]
        window_bedrock = rates.cache_write_1h + rates.cache_read
        self.assertAlmostEqual(
            summary["dollars"], round(window_bedrock + rates.cache_read, 2)
        )
        text = self.digest_text()
        # Calibration leads the header, before any figure.
        self.assertLess(text.index("**Rate calibration**"), text.index("**Window**"))
        self.assertIn("### ENG-2170 · task · bedrock · `11111111`", text)
        self.assertIn("### ENG-2001 · chore · subscription · `22222222`", text)
        self.assertIn(
            f"- 2026-10-24: {sm.money(window_bedrock)}, 2 turn(s); cache re-warm "
            f"{sm.money(rates.cache_write_1h)}",
            text,
        )
        self.assertNotIn("- 2026-10-23:", text)
        self.assertIn(f"{sm.money(rates.cache_read)} ({sm.NOT_BILLED})", text)
        cumulative = 2 * rates.cache_write_1h + rates.cache_read
        self.assertIn(f"**Cumulative**: {sm.money(cumulative)}, 3 turn(s)", text)
        self.assertIn(f"**Exit estimate**: $20 vs {sm.money(cumulative)} here", text)
        self.assertIn("> ## Session account", text)
        self.assertIn("> Shipped the digest.", text)
        self.assertIn("**Session account**: no account", text)
        twin = self.twin()
        self.assertEqual(
            {s["issue"] for s in twin["sessions"]}, {"ENG-2170", "ENG-2001"}
        )
        self.assertAlmostEqual(twin["figures"]["rewarm"], rates.cache_write_1h)

    def test_a_ballooned_figure_is_flagged_against_its_median(self):
        self.build()
        history = self.base / sd.DIGEST_DIR
        history.mkdir(parents=True, exist_ok=True)
        lines = [
            {"date": f"2026-10-{d}", "bedrock": 1.0, "seat": 10.0, "models": {}}
            for d in (18, 19, 20)
        ]
        (history / sd.HISTORY_NAME).write_text(
            "".join(json.dumps(e) + "\n" for e in lines)
        )
        summary = self.run_digest()
        text = self.digest_text()
        self.assertIn("(3-digest median $1.00) FLAGGED", text)
        self.assertNotIn("median $10) FLAGGED", text)
        # Rows written before the rename carry the retired `seat` key, and
        # still feed the Subscription median.
        self.assertRegex(text, r"- Subscription \S+ \(3-digest median \$10\)")
        self.assertIn("subscription", summary)
        self.assertGreaterEqual(summary["flagged"], 1)
        # This run joined the history, once, even when rerun the same day.
        self.run_digest()
        dates = [
            json.loads(ln)["date"]
            for ln in (history / sd.HISTORY_NAME).read_text().splitlines()
        ]
        self.assertEqual(dates.count("2026-10-24"), 1)

    def test_a_session_with_nothing_in_the_window_is_skipped(self):
        cwd = self.worktree
        self.write(
            cwd,
            "33333333-cccc",
            [assistant("m1", "2026-10-22T10:00:00.000Z", cwd, READ)],
            mtime=WINDOW_MTIME,
        )
        self.assertEqual(self.run_digest()["sessions"], 0)

    def test_a_transcript_written_in_the_last_hour_is_live(self):
        self.build()
        recent = 1_792_843_200 - 600  # ten minutes before NOW
        for path in self.projects.rglob("11111111-aaaa.jsonl"):
            os.utime(path, (recent, recent))
        self.run_digest()
        self.assertIn("`11111111` · live", self.digest_text())
        self.assertNotIn("`22222222` · live", self.digest_text())

    def test_sub_agents_render_one_line_per_model(self):
        self.build()
        cwd = self.worktree
        sub = self.projects / sm.slugify(Path(cwd)) / "11111111-aaaa" / "subagents"
        sub.mkdir(parents=True)
        lane = assistant("s1", "2026-10-24T09:01:00.000Z", cwd, READ)
        for name in ("a", "b"):
            (sub / f"{name}.jsonl").write_text(
                json.dumps({**lane, "message": {**lane["message"], "id": f"s-{name}"}})
                + "\n"
            )
        summary = self.run_digest()
        rates = rates_fixture.table()[MODEL]
        text = self.digest_text()
        self.assertIn(
            f"  - sub-agents `{MODEL}` ×2 {sm.money(2 * rates.cache_read)}", text
        )
        self.assertIn(f"  - main `{MODEL}`", text)
        twin = self.twin()
        expected = 2 * rates.cache_read / twin["figures"]["total"]
        self.assertAlmostEqual(twin["figures"]["subagent_share"], expected)
        self.assertEqual(summary["sessions"], 2)

    def test_an_unpriced_model_leaves_the_priced_dollars_in_the_totals(self):
        cwd = self.worktree
        unpriced = assistant("u1", "2026-10-24T09:00:00.000Z", cwd, READ)
        unpriced["message"]["model"] = "claude-unknown-9"
        self.write(
            cwd,
            "44444444-dddd",
            [assistant("p1", "2026-10-24T08:00:00.000Z", cwd, READ), unpriced],
            mtime=WINDOW_MTIME,
        )
        self.mark("44444444-dddd", "bedrock")
        summary = self.run_digest()
        read = rates_fixture.table()[MODEL].cache_read
        self.assertAlmostEqual(summary["dollars"], round(read, 2))
        twin = self.twin()
        self.assertAlmostEqual(twin["figures"]["bedrock"], read)
        self.assertAlmostEqual(twin["figures"]["models"][MODEL], read)
        self.assertIn("**Unpriced**: `claude-unknown-9`", self.digest_text())

    def test_each_window_opens_where_the_last_one_closed(self):
        cwd = self.worktree
        records = [
            assistant("w1", "2026-10-24T10:00:00.000Z", cwd, READ),
            assistant("w2", "2026-10-25T10:00:00.000Z", cwd, READ),
        ]
        # Written after the first close, so the next pass rediscovers it.
        self.write(cwd, "55555555-eeee", records, mtime=1_792_886_400)
        self.mark("55555555-eeee", "bedrock")
        read = rates_fixture.table()[MODEL].cache_read
        # The first digest closes a margin before NOW (10-24 11:55): it holds
        # w1 only, even though w2 is already on disk.
        self.assertAlmostEqual(self.run_digest()["dollars"], round(read, 2))
        # The next pass hands a stale --since, as after a failed stamp; the
        # window still opens at the last close, so w1 is not counted again.
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            sm.main(
                [
                    "digest",
                    "--base",
                    str(self.base),
                    "--projects",
                    str(self.projects),
                    "--now",
                    "2026-10-25T12:00:00Z",
                    "--since",
                    "2026-10-22T00:00:00Z",
                ]
            )
        self.assertAlmostEqual(json.loads(out.getvalue())["dollars"], round(read, 2))
        history = [
            json.loads(ln)
            for ln in (self.base / sd.DIGEST_DIR / sd.HISTORY_NAME)
            .read_text()
            .splitlines()
        ]
        self.assertEqual(
            [(e["since"], e["until"]) for e in history],
            [
                ("2026-10-23T12:00:00", "2026-10-24T11:55:00"),
                ("2026-10-24T11:55:00", "2026-10-25T11:55:00"),
            ],
        )

    def test_a_malformed_history_bound_is_skipped_not_the_history(self):
        directory = self.base / sd.DIGEST_DIR
        directory.mkdir(parents=True)
        entries = [
            {"date": "2026-10-22", "until": "2026-10-23T11:55:00"},
            {"date": "2026-10-23", "until": 1234},
        ]
        (directory / sd.HISTORY_NAME).write_text(
            "".join(json.dumps(e) + "\n" for e in entries)
        )
        given = sd._instant("2026-10-20T00:00:00Z")
        start = sd.window_start(directory, "2026-10-24", given)
        self.assertEqual(start, sd._instant("2026-10-23T11:55:00Z"))

    def test_a_same_day_rerun_reopens_that_days_window(self):
        directory = self.base / sd.DIGEST_DIR
        directory.mkdir(parents=True)
        entries = [
            {
                "date": "2026-10-23",
                "since": "2026-10-22T09:00:00",
                "until": "2026-10-23T09:00:00",
            },
            {
                "date": "2026-10-24",
                "since": "2026-10-23T09:00:00",
                "until": "2026-10-24T09:00:00",
            },
        ]
        (directory / sd.HISTORY_NAME).write_text(
            "".join(json.dumps(e) + "\n" for e in entries)
        )
        start = sd.window_start(directory, "2026-10-24", sd._instant(NOW))
        self.assertEqual(start, sd._instant("2026-10-23T09:00:00Z"))

    def test_a_locked_worktree_is_live(self):
        self.build()
        lock = self.base / ".git" / "worktrees" / "2170"
        lock.mkdir(parents=True)
        (lock / "locked").write_text("")
        self.run_digest()
        self.assertIn("`11111111` · live", self.digest_text())


def queue_run(rid: int, pr: int, created: str, conclusion: str) -> dict:
    return {
        "id": rid,
        "head_branch": f"{sd.ci_metrics.QUEUE_PREFIX}{pr}-abc",
        "created_at": created,
        "conclusion": conclusion,
        "status": "completed",
        "run_attempt": 1,
    }


# One failed queue entry in the window, no baseline.
CI_PAYLOAD = {
    "since": "2026-10-23T12:00:00Z",
    "until": "2026-10-24T11:55:00Z",
    "runs": [queue_run(1, 700, "2026-10-24T01:00:00Z", "failure")],
    "jobs": {
        "1": [
            {
                "name": "Lint",
                "started_at": "2026-10-24T01:00:10Z",
                "completed_at": "2026-10-24T01:08:10Z",
                "conclusion": "failure",
            }
        ]
    },
    "prs": {},
}


class WaitSectionTests(DigestFixture):
    def test_the_wait_section_sits_between_ci_and_sessions(self):
        state = self.base / sd.sm.SUBSTRATE_DIR
        (state / "sessions").mkdir(parents=True, exist_ok=True)
        (state / sd.machine_load.SAMPLE_LOG).write_text(
            "2026-10-24T03:10:00Z builders=4 builds=1 waiting=test:2"
            " longest_s=300 in_use_gib=33.0\n"
        )
        (state / "sessions" / "11111111.load").write_text(
            json.dumps(
                {
                    "at": "2026-10-24T03:09:00Z",
                    "class": "building",
                    "longest_wait_s": 240,
                    "building": 4,
                    "free": 2,
                    "in_use": 30 * 1024**3,
                    "verdict": {"slots": 0, "reasons": ["memory"]},
                }
            )
            + "\n"
        )
        self.run_digest()
        text = self.digest_text()
        self.assertLess(text.index("## CI"), text.index("## Wait"))
        self.assertLess(text.index("## Wait"), text.index("## Flows"))
        self.assertLess(text.index("## Flows"), text.index("## Sessions"))
        wait = text.split("## Wait")[1].split("## Flows")[0]
        self.assertIn("Queue profile by hour (depth / longest wait): 03h 2/300s", wait)
        self.assertIn("memory refusals 1; peak in_use 33.0 GiB", wait)
        self.assertIn("**For the auditor**", wait)
        self.assertEqual(self.twin()["wait"]["launches"], 1)


class DenialsSectionTests(DigestFixture):
    def test_a_denied_review_diff_is_counted_flagged_and_twinned(self):
        stamp = "2026-10-24T01:02:00Z"
        rec = assistant("d-m1", stamp, self.worktree, READ)
        rec["message"]["content"] = [
            {
                "type": "tool_use",
                "id": "d-t1",
                "name": "Bash",
                "input": {
                    "command": "python3 .claude/tools/review_diff.py --base main"
                },
            }
        ]
        result = {
            "type": "tool_result",
            "tool_use_id": "d-t1",
            "is_error": True,
            "content": "Blocked by auto mode: reason",
        }
        user = {"role": "user", "content": [result]}
        records = [
            prompt("2026-10-24T01:01:00Z", self.worktree, "go"),
            rec,
            record("user", stamp, self.worktree, message=user),
        ]
        self.write(self.worktree, "d1", records, mtime=WINDOW_MTIME)
        self.run_digest()
        text = self.digest_text()
        self.assertLess(text.index("## Flows"), text.index("## Permission denials"))
        self.assertLess(
            text.index("## Permission denials"), text.index("## Instruction load")
        )
        section = text.split("## Permission denials")[1].split("## Instruction")[0]
        self.assertIn("1 denial(s) over 1 session(s) — `review_diff.py` 1", section)
        self.assertIn("_Per-session rows: `--denials-full`._", section)
        twin = self.twin()
        self.assertTrue(any("attended probe owed" in f for f in twin["flags"]))
        self.assertEqual(twin["sessions"][0]["denials"], {"review_diff.py": 1})
        self.run_digest("--denials-full")
        self.assertIn("| `review_diff.py` |", self.digest_text())


class FlowsSectionTests(DigestFixture):
    def _session(self, session: str, branch: str, extra_shapes: int = 0) -> None:
        """One fetch-then-push run, then ``extra_shapes`` distinct fetch-then-
        MCP runs, each opened by an operator prompt."""
        runs = [["git fetch origin main", f"git push -u origin {branch}"]]
        runs += [
            ["git fetch origin main", f"mcp__linear__step{chr(97 + k)}"]
            for k in range(extra_shapes)
        ]
        records: list[dict] = []
        n = 0
        for run in runs:
            n += 1
            records.append(prompt(f"2026-10-24T01:{n:02d}:00Z", self.worktree, "go"))
            for call in run:
                n += 1
                stamp = f"2026-10-24T01:{n:02d}:00Z"
                rec = assistant(f"{session}-m{n}", stamp, self.worktree, READ)
                tid = f"{session}-t{n}"
                name, args = (
                    (call, {})
                    if call.startswith("mcp__")
                    else ("Bash", {"command": call})
                )
                rec["message"]["content"] = [
                    {"type": "tool_use", "id": tid, "name": name, "input": args}
                ]
                result = {"type": "tool_result", "tool_use_id": tid, "content": "ok"}
                user = {"role": "user", "content": [result]}
                records += [rec, record("user", stamp, self.worktree, message=user)]
        self.write(self.worktree, session, records, mtime=WINDOW_MTIME)

    def test_a_shape_two_sessions_share_is_ranked_under_flows(self):
        # Different branches: the shape groups by signature, not argument.
        self._session("s1", "eng-1")
        self._session("s2", "eng-2")
        self.run_digest()
        flows = self.digest_text().split("## Flows")[1].split("## Sessions")[0]
        self.assertIn("`git fetch origin` → `git push origin`", flows)
        self.assertIn("`flow:git-fetch-origin-to-git-push-origin-2-", flows)
        self.assertIn("in 2 session(s)", flows)

    def test_flows_full_lifts_the_top_n(self):
        extra = flow_shapes.TOP_N
        self._session("s1", "eng-1", extra)
        self._session("s2", "eng-2", extra)
        self.run_digest()
        capped = self.digest_text().split("## Flows")[1].split("## Sessions")[0]
        self.assertIn("_+1 more flow shape(s) omitted", capped)
        self.run_digest("--flows-full")
        full = self.digest_text().split("## Flows")[1].split("## Sessions")[0]
        self.assertNotIn("more flow shape(s) omitted", full)
        self.assertEqual(full.count("- `flow:"), extra + 1)


class CiSectionTests(DigestFixture):
    def test_without_ci_the_section_says_not_requested(self):
        self.run_digest()
        self.assertIn("## CI\n\nCI section not requested", self.digest_text())
        self.assertIsNone(self.twin()["ci"])

    def test_a_failed_entry_is_a_flagged_header_line_and_in_the_twin(self):
        with mock.patch.object(
            sd.ci_metrics, "fetch_day", return_value=CI_PAYLOAD
        ) as fetch:
            summary = self.run_digest("--ci")
        since, until, cache, budget = fetch.call_args.args
        self.assertEqual(since.isoformat(), "2026-10-23T12:00:00+00:00")
        self.assertEqual(until.isoformat(), "2026-10-24T11:55:00+00:00")
        self.assertEqual(cache, self.base / sd.DIGEST_DIR / sd.CI_CACHE_NAME)
        self.assertEqual(budget, sd.CI_BUDGET_SECONDS)
        self.assertEqual(summary["flagged"], 1)
        text = self.digest_text()
        self.assertIn("  - CI pr-700 entry not all-green ['Lint=failure']", text)
        self.assertIn("NOT GREEN", text.split("## CI")[1])
        self.assertEqual(self.twin()["ci"]["entries"][0]["pr"], "700")

    def test_unreadable_github_still_writes_the_digest(self):
        err = subprocess.CalledProcessError(
            1, ["gh"], stderr="HTTP 403: API rate limit exceeded\nmore"
        )
        with mock.patch.object(sd.ci_metrics, "fetch_day", side_effect=err):
            summary = self.run_digest("--ci")
        # Flagged, so a CI read that stays broken never reads as healthy.
        self.assertEqual(summary["flagged"], 1)
        line = "CI data unavailable: gh exited 1: HTTP 403: API rate limit exceeded"
        self.assertIn(f"  - {line}", self.digest_text())
        self.assertIn("error", self.twin()["ci"])

    def test_any_other_failure_still_writes_the_digest(self):
        cases = [
            (subprocess.TimeoutExpired(["gh"], 60), "a gh read timed out after 60s"),
            (FileNotFoundError("gh"), "FileNotFoundError: gh"),
            (TimeoutError("job reads passed"), "TimeoutError: job reads passed"),
            # `repository: null` in a GraphQL reply.
            (AttributeError("'NoneType' object"), "AttributeError: 'NoneType'"),
        ]
        for exc, expected in cases:
            with self.subTest(exc=type(exc).__name__):
                with mock.patch.object(sd.ci_metrics, "fetch_day", side_effect=exc):
                    self.run_digest("--ci")
                self.assertIn(f"CI data unavailable: {expected}", self.digest_text())


class CalibrationTests(unittest.TestCase):
    def calibration(self, matches, priced, billed):
        return {
            "day": "2026-10-22",
            "tolerance": 0.15,
            "reconcile": {
                "metered": 90.0,
                "expected": 98.0,
                "billed_matched": 100.0,
                "drift": -0.02,
                "flagged": False,
            },
            "rates": {
                "services": {
                    "Claude Opus 5.5 (Amazon Bedrock Edition)": {
                        "check": {
                            "model": MODEL,
                            "priced": priced,
                            "billed": billed,
                            "matches": matches,
                        }
                    }
                }
            },
        }

    def test_each_configured_rate_gets_a_line(self):
        flags: list[str] = []
        lines = sd.calibration_lines(self.calibration(True, 100.0, 100.0), flags)
        self.assertIn("drift -2.0% (tolerance 15%)", lines[0])
        row = next(ln for ln in lines if MODEL in ln)
        self.assertIn(f"- `{MODEL}`: priced", row)
        self.assertNotIn("FLAGGED", row)
        idle_row = next(ln for ln in lines if "claude-haiku-5-5" in ln)
        self.assertIn("`claude-haiku-5-5`: not billed on 2026-10-22", idle_row)
        self.assertEqual(flags, [])

    def test_a_billed_haiku_4_5_day_no_longer_flags(self):
        """The 12-02 digest flagged Haiku 4.5 billed with no rate; with a
        line, the billed service gets a check and a line of its own."""
        haiku = "Claude Haiku 4.5 (Amazon Bedrock Edition)"
        calibration = self.calibration(True, 100.0, 100.0)
        calibration["rates"]["services"][haiku] = {
            "check": {
                "model": sd.fleet_cost.model_for_service(haiku),
                "priced": 1.0,
                "billed": 1.0,
                "matches": True,
            }
        }
        flags: list[str] = []
        lines = sd.calibration_lines(calibration, flags)
        self.assertEqual(flags, [])
        self.assertFalse(any("no configured rate" in ln for ln in lines))
        row = next(ln for ln in lines if "claude-haiku-4-5-20251001" in ln)
        self.assertIn("`: priced $1.00 vs $1.00 billed", row)

    def test_a_row_past_tolerance_is_flagged(self):
        flags: list[str] = []
        lines = sd.calibration_lines(self.calibration(False, 110.0, 100.0), flags)
        row = next(ln for ln in lines if MODEL in ln)
        self.assertIn("drift +10.0% FLAGGED", row)
        self.assertEqual(len(flags), 1)

    def test_the_days_friction_follows_the_calibration_line(self):
        calibration = self.calibration(True, 100.0, 100.0)
        calibration["friction"] = {
            "spanned_sessions": 2,
            "rebased_sessions": 1,
            "stalled_sessions": 0,
            "dollars_after": {"bedrock": 3.5},
        }
        lines = sd.calibration_lines(calibration, [])
        self.assertEqual(
            lines[1],
            "- friction: 2 session(s) spanned a day, 1 rebased or re-enqueued, "
            "0 stalled; $3.50 Bedrock after",
        )
        self.assertFalse(
            any(
                "friction" in ln
                for ln in sd.calibration_lines(self.calibration(True, 100.0, 100.0), [])
            )
        )

    def test_no_reading_says_why(self):
        lines = sd.calibration_lines({"error": "the fleet-cost read failed"}, [])
        self.assertEqual(
            lines, ["**Rate calibration**: no reading — the fleet-cost read failed."]
        )

    def test_a_mismatch_billed_at_zero_is_still_flagged(self):
        flags: list[str] = []
        lines = sd.calibration_lines(self.calibration(False, 5.0, 0.0), flags)
        row = next(ln for ln in lines if MODEL in ln)
        self.assertIn("drift n/a FLAGGED", row)
        self.assertEqual(len(flags), 1)

    def test_a_billed_service_with_no_rate_row_is_flagged(self):
        calibration = self.calibration(True, 100.0, 100.0)
        calibration["rates"]["services"]["Claude Opus 9.1 (Amazon Bedrock Edition)"] = {
            "check": {"model": None, "priced": None, "billed": None, "matches": None}
        }
        flags: list[str] = []
        lines = sd.calibration_lines(calibration, flags)
        self.assertIn(
            "- Claude Opus 9.1: billed on 2026-10-22 with no configured rate — FLAGGED",
            lines,
        )
        self.assertEqual(len(flags), 1)

    def test_a_missing_reconcile_figure_is_no_reading_not_zero(self):
        calibration = self.calibration(True, 100.0, 100.0)
        calibration["reconcile"] = {}
        lines = sd.calibration_lines(calibration, [])
        self.assertEqual(
            lines,
            [
                "**Rate calibration**: no reading — 2026-10-22 carried no reconcile figure."
            ],
        )


class HeadScanTests(DigestFixture):
    def head(self, records):
        return sd.scan_head(self.write(self.worktree, "h", records))

    def test_local_commands_neither_name_the_verb_nor_spend_the_budget(self):
        cwd, t = self.worktree, "2026-10-24T08:00:00.000Z"
        head = self.head(
            [
                prompt(
                    t, cwd, "<local-command-caveat>Caveat: …</local-command-caveat>"
                ),
                prompt(t, cwd, "<command-name>/model</command-name>"),
                prompt(
                    t, cwd, "<local-command-stdout>Set model</local-command-stdout>"
                ),
                prompt(t, cwd, "<command-name>/clear</command-name>"),
                prompt(t, cwd, "<command-name>/chore</command-name><command-args>2001"),
            ]
        )
        self.assertEqual(head.verb, "chore")
        self.assertEqual(head.issue, "ENG-2001")

    def test_the_scheduler_groups_under_schedule_before_and_after_its_rename(self):
        t = "2026-10-24T08:00:00.000Z"
        for command in ("/schedule", "/plan"):
            with self.subTest(command=command):
                head = self.head(
                    [
                        prompt(
                            t, self.worktree, f"<command-name>{command}</command-name>"
                        )
                    ]
                )
                self.assertEqual(head.verb, "schedule")

    def test_plan_reads_as_the_scheduler_only_before_the_cutoff_day(self):
        before = "2026-12-25T23:59:59.000Z"
        after = "2026-12-26T00:00:00.000Z"
        for stamp, want in ((before, "schedule"), (after, None)):
            with self.subTest(stamp=stamp):
                head = self.head(
                    [prompt(stamp, self.worktree, "<command-name>/plan</command-name>")]
                )
                self.assertEqual(head.verb, want)

    def test_a_prompt_opening_with_a_path_names_no_verb(self):
        t = "2026-10-24T08:00:00.000Z"
        head = self.head([prompt(t, self.worktree, "/Users/x/repo is broken")])
        self.assertIsNone(head.verb)


def bash(msg_id: str, stamp: str, cwd: str, command: str) -> dict:
    rec = assistant(msg_id, stamp, cwd, READ)
    rec["message"]["content"] = [
        {"type": "tool_use", "name": "Bash", "input": {"command": command}}
    ]
    return rec


class PrivateTargetTests(DigestFixture):
    def test_only_an_issue_numbered_target_dir_is_private(self):
        of = sd.private_target_of
        self.assertEqual(
            of("CARGO_TARGET_DIR=/u/.cargo/target/dropset-2200 cargo test"),
            "dropset-2200",
        )
        self.assertEqual(
            of('cargo build --target-dir "$HOME/.cargo/target/dropset-623/"'),
            "dropset-623",
        )
        # The post-split remedy, a private build dir, is one too.
        self.assertEqual(
            of("CARGO_BUILD_BUILD_DIR=/u/.cargo/target/dropset-2200 make test"),
            "dropset-2200",
        )
        self.assertIsNone(
            of("CARGO_BUILD_BUILD_DIR=/u/.cargo/target/dropset-1 cargo t")
        )
        # A lane, the worktree's own target and an unset variable are not.
        self.assertIsNone(of("CARGO_TARGET_DIR=/u/.cargo/target/dropset-1 cargo t"))
        self.assertIsNone(of("CARGO_TARGET_DIR=target cargo test"))
        self.assertIsNone(of("env -u CARGO_TARGET_DIR anchor build"))
        # A mention that builds nothing, or a quoted search pattern, is not one.
        path = "/u/.cargo/target/dropset-2200"
        self.assertIsNone(of(f"du -sk {path} CARGO_TARGET_DIR={path}"))
        self.assertIsNone(
            of(f"python3 search_source.py 'CARGO_TARGET_DIR={path}' make")
        )
        self.assertEqual(
            of(f"export CARGO_TARGET_DIR={path}; make test"), "dropset-2200"
        )

    def test_the_session_block_and_the_flags_name_it(self):
        cwd = self.worktree
        self.write(
            cwd,
            "33333333-cccc",
            [
                prompt(
                    "2026-10-24T08:00:00.000Z",
                    cwd,
                    "<command-name>/init-pr</command-name>",
                ),
                bash(
                    "m1",
                    "2026-10-24T08:01:00.000Z",
                    cwd,
                    "CARGO_TARGET_DIR=/u/.cargo/target/dropset-2170 cargo test",
                ),
            ],
            mtime=WINDOW_MTIME,
        )
        self.run_digest()
        text = self.digest_text()
        self.assertIn("- **Private target dir**: `dropset-2170`", text)
        self.assertIn(
            "ENG-2170 (`33333333`) built into a private target dir `dropset-2170`",
            text,
        )
        self.assertEqual(self.twin()["sessions"][0]["private_target"], "dropset-2170")


class ChangedLinesWiringTests(DigestFixture):
    def test_the_digest_takes_each_session_changed_lines_from_its_cwd(self):
        cwd = self.worktree
        self.write(
            cwd,
            "66666666-ffff",
            [
                prompt(
                    "2026-10-24T08:00:00.000Z",
                    cwd,
                    "<command-name>/init-pr</command-name>",
                ),
                bash("m1", "2026-10-24T08:01:00.000Z", cwd, "git status"),
            ],
            mtime=WINDOW_MTIME,
        )
        with mock.patch.object(
            sd.sm, "recorded_changed_lines", return_value=212
        ) as changed:
            self.run_digest()
        changed.assert_any_call(cwd, "66666666-ffff")
        # A one-turn session is a trivial row, so the twin carries the figure.
        self.assertEqual(self.twin()["sessions"][0]["changed_lines"], 212)
        self.assertEqual(self.twin()["sessions"][0]["rebases"], 0)


class TrivialTests(unittest.TestCase):
    def _digest(self, head=None, live=False, **report):
        base = sm.SessionAggregator().finish(sm.SUBSTRATE_BEDROCK)
        return sd.SessionDigest(
            session_id="44444444-dddd",
            head=head or sd.Head(),
            substrate=sm.SUBSTRATE_BEDROCK,
            live=live,
            report={**base, **report},
            estimate=None,
        )

    def test_only_a_finished_short_session_with_nothing_for_the_fold(self):
        self.assertTrue(sd.is_trivial(self._digest()))
        kept = {
            "live": self._digest(live=True),
            "account": self._digest(head=sd.Head(account=["Shipped it."])),
            "private target": self._digest(head=sd.Head(private_target="d-1")),
            "hardening": self._digest(hardening_candidates=[object()]),
            "resident lever": self._digest(
                resident_prose=mock.Mock(is_lever=mock.Mock(return_value=True))
            ),
        }
        for why, digest in kept.items():
            with self.subTest(why=why):
                self.assertFalse(sd.is_trivial(digest))

    def test_a_partly_rated_row_names_its_exclusion(self):
        digest = self._digest(unpriced_models=["claude-x"])
        with mock.patch.object(
            sd.SessionDigest, "cumulative", new_callable=mock.PropertyMock
        ) as cumulative:
            cumulative.return_value = 1.0
            row = sd.trivial_section([digest])[-2]
        self.assertIn(f"$1.00, {sm.excluding(['claude-x'])}", row)


class BuildFiguresTests(unittest.TestCase):
    """The brief's final prefix, output, rebases and changed lines, carried
    into the per-session row and the twin."""

    def _digest(self, cwd: str, changed: int | None) -> sd.SessionDigest:
        base = sm.SessionAggregator().finish(sm.SUBSTRATE_BEDROCK)
        base["totals"].prefix_last = 412_000
        base["totals"].output = 58_000
        base["cwd"] = cwd
        base["rebases"] = [mock.Mock(kind="rebase"), mock.Mock(kind="enqueue")]
        return sd.SessionDigest(
            session_id="55555555-eeee",
            head=sd.Head(),
            substrate=sm.SUBSTRATE_BEDROCK,
            live=False,
            report=base,
            estimate=None,
            changed=changed,
        )

    def test_a_build_session_row_carries_all_four(self):
        digest = self._digest("/r/.claude/worktrees/2943", 1348)
        block = sd.session_block(digest)
        self.assertIn("- **Final prefix**: 412K · **Output**: 58K", block)
        self.assertIn("- **Build**: 1 rebase · 1,348 changed lines", block)
        row = sd.to_twin("d", "s", [digest], {}, [])["sessions"][0]
        self.assertEqual(
            (row["final_prefix"], row["output"], row["rebases"], row["changed_lines"]),
            (412_000, 58_000, 1, 1348),
        )

    def test_asks_reach_the_figures_and_the_rendered_section(self):
        digest = self._digest("/r/.claude/worktrees/2943", 10)
        digest.days = {
            "2026-12-14": {"dollars": 1.0, "subagents": 0.0, "rewarm": 0.0, "turns": 1}
        }
        digest.asks = [
            operator_asks.Ask(
                stamp="2026-12-14T10:00:00",
                use_id="a1",
                issue="ENG-1",
                pr="7",
                kind="suppression",
                shapes=(("suppression:noqa-e402", 1),),
                answer="keep-justified",
            )
        ]
        digest.unmatched_asks = [("2026-12-14T11:00:00", ("placeholder",))]
        figures = sd.header_figures([digest])
        self.assertEqual(figures["asks"][0]["use_id"], "a1")
        past = {"asks": [dict(figures["asks"][0], use_id="a0", pr="6")]}
        text, flags = sd.render(
            "2026-12-15", "2026-12-14T00:00:00", [digest], figures, [past], None
        )
        self.assertIn("## Operator asks", text)
        self.assertIn("`ask:suppression:noqa-e402` — 2 ask(s), 2 PR(s)", text)
        self.assertTrue(any("no matched ask" in f for f in flags))

    def test_the_twin_carries_each_sessions_episodes_with_the_live_count(self):
        episode = sm.RebaseEpisode(
            kind="rebase",
            phase="review",
            conflicted=False,
            moved=True,
            at="2026-10-26T10:30:00",
            index=3,
        )
        a = self._digest("/r/.claude/worktrees/1", 10)
        a.report["rebase_episodes"] = [episode]
        a.report["day_span"] = sm.DaySpan(
            first="2026-10-26T10:00:00", last="2026-10-26T11:00:00"
        )
        b = self._digest("/r/.claude/worktrees/2", 10)
        b.report["day_span"] = sm.DaySpan(
            first="2026-10-26T10:20:00", last="2026-10-26T12:00:00"
        )
        c = self._digest("/r/.claude/worktrees/3", 10)
        c.report["day_span"] = sm.DaySpan(
            first="2026-10-26T11:30:00", last="2026-10-26T12:00:00"
        )
        rows = sd.to_twin("d", "s", [a, b, c], {}, [])["sessions"]
        [record] = rows[0]["rebase_episodes"]
        self.assertEqual((record["phase"], record["live"]), ("review", 2))
        self.assertEqual(rows[1]["rebase_episodes"], [])

    def test_a_session_with_no_branch_has_no_build_row(self):
        block = sd.session_block(self._digest("/r", None))
        self.assertFalse(any(ln.startswith("- **Build**") for ln in block), block)
        self.assertIn("- **Final prefix**: 412K · **Output**: 58K", block)


def turn(
    n: int, cwd: str, tool: str | None = None, tool_input=None, model: str = MODEL
) -> dict:
    """One billed assistant turn, calling ``tool`` when given. Its prefix is
    ``n`` thousand tokens, so a test reads which turn a figure came from."""
    usage = {"cache_read_input_tokens": n * 1000, "output_tokens": 10}
    rec = assistant(f"m{n}", f"2026-10-24T08:{n:02d}:00.000Z", cwd, usage)
    rec["message"]["model"] = model
    if tool:
        rec["message"]["content"] = [
            {"type": "tool_use", "id": f"t{n}", "name": tool, "input": tool_input or {}}
        ]
    return rec


class RecordKindTests(unittest.TestCase):
    def test_an_issue_role_keeps_its_launch_kind_and_a_daily_role_has_none(self):
        launch = {"kind": "claude"}
        for role in ("task", "plan", "chore"):
            self.assertEqual(sd.record_kind(role, launch), "claude")
        for role in ("curate", "schedule", "audit", None):
            self.assertIsNone(sd.record_kind(role, launch))


class UnseenOpeningRebaseRecordTests(unittest.TestCase):
    def record(self, **report) -> dict:
        digest = mock.Mock(
            head=mock.Mock(verb="task"),
            launch={},
            report={"totals": sm.Totals(), **report},
        )
        return sd.session_record(digest)

    def test_the_flag_is_carried_and_defaults_false(self):
        self.assertTrue(
            self.record(opening_rebase_unknown=True)["opening_rebase_unknown"]
        )
        self.assertIs(self.record()["opening_rebase_unknown"], False)
        self.assertIn("opening_rebase_unknown", sd.SESSION_RECORD_FIELDS)

    def test_the_raw_planning_bytes_are_carried_once_the_bootstrap_ended(self):
        figures = {"bytes": {"planning": 9000}}
        boot = {"totals": sm.Totals(), "prefix_after": 0}
        ended = {"bootstrap": {**boot, "ended_by": "edit"}, "boot_figures": figures}
        self.assertEqual(self.record(**ended)["bootstrap_bytes"], {"planning": 9000})
        open_ = {"bootstrap": {**boot, "ended_by": None}, "boot_figures": figures}
        self.assertIsNone(self.record(**open_)["bootstrap_bytes"])


class SessionRecordTests(DigestFixture):
    def session(self, session: str, command: str, cwd=None, turns=()) -> dict:
        cwd = cwd or str(self.base)
        self.write(
            cwd,
            session,
            [
                prompt(
                    "2026-10-24T07:59:00.000Z",
                    cwd,
                    f"<command-name>/{command}</command-name>",
                ),
                *turns,
            ],
            mtime=WINDOW_MTIME,
        )
        self.run_digest()
        [row] = [r for r in self.twin()["sessions"] if r["session_id"] == session]
        return row

    def launch(self, number: str, **files: str) -> None:
        self.substrate_dir.mkdir(parents=True, exist_ok=True)
        for suffix, text in files.items():
            (self.substrate_dir / f"{number}.{suffix}").write_text(text)

    def test_each_role_yields_its_role_model_and_tier(self):
        self.launch(
            "2170", **{"task-tier": "helper\nsubagent-tier=helper\n", "claude": "yes\n"}
        )
        cases = (
            ("init-pr", "task", self.worktree, "helper"),
            ("chore", "chore", None, None),
            ("schedule", "schedule", None, None),
            ("plan-session", "plan", None, None),
            ("architect", "plan", None, None),  # REMOVE-ALIAS(ENG-2989)
            ("curate", "curate", None, None),
            ("audit", "audit", None, None),
        )
        for i, (command, role, cwd, tier) in enumerate(cases):
            with self.subTest(role=role):
                row = self.session(f"s{i}-aaaa", command, cwd, [turn(1, cwd or "/x")])
                self.assertEqual((row["role"], row["model"]), (role, MODEL))
                self.assertEqual(row["tier"], tier)
                self.assertEqual(row["turns"], 1)
                self.assertEqual(row["cache_read"], 1000)

    def test_a_task_is_a_claude_or_product_task_by_the_launch_flag(self):
        for flag, kind in (("yes\n", "claude"), ("no\n", "product"), (None, None)):
            with self.subTest(flag=flag):
                (self.substrate_dir / "2170.claude").unlink(missing_ok=True)
                if flag:
                    self.launch("2170", claude=flag)
                row = self.session(
                    "s-kind", "init-pr", self.worktree, [turn(1, self.worktree)]
                )
                self.assertEqual((row["role"], row["kind"]), ("task", kind))

    def test_a_chore_that_names_no_issue_has_no_kind(self):
        # The record's kind for an issue role is `record_kind`'s; with no issue
        # in the launch there is no flag to read.
        self.launch("2001", claude="yes\n")
        row = self.session("s-chore", "chore", turns=[turn(1, str(self.base))])
        self.assertIsNone(row["kind"])

    def test_a_session_that_changed_model_splits_on_its_heaviest_and_keeps_both(self):
        cwd = self.worktree
        row = self.session(
            "s-split",
            "init-pr",
            cwd,
            [
                turn(1, cwd, model="claude-sonnet-5-5"),
                turn(2, cwd),
                turn(3, cwd),
            ],
        )
        self.assertEqual(row["model"], MODEL)
        self.assertEqual(set(row["models"]), {MODEL, "claude-sonnet-5-5"})
        self.assertEqual(row["models"][MODEL]["cache_read"], 5000)

    def test_the_estimate_is_the_launch_records_never_linear(self):
        self.launch("2170", estimate="450\n")
        with mock.patch.object(sd.sm, "recorded_changed_lines", return_value=500):
            row = self.session(
                "s-est", "init-pr", self.worktree, [turn(1, self.worktree)]
            )
        self.assertEqual((row["estimate_lines"], row["changed_lines"]), (450, 500))
        (self.substrate_dir / "2170.estimate").unlink()
        row = self.session("s-est", "init-pr", self.worktree, [turn(1, self.worktree)])
        self.assertIsNone(row["estimate_lines"])

    def bootstrap(self, *calls) -> dict:
        """A session whose turn ``i`` makes ``calls[i]`` (a ``(tool, input)``
        pair, or ``None``), followed by one more plain turn."""
        cwd = self.worktree
        turns = [
            turn(i + 1, cwd, *(call or (None, None))) for i, call in enumerate(calls)
        ]
        turns.append(turn(len(calls) + 1, cwd))
        return self.session("s-boot", "init-pr", cwd, turns)["bootstrap"]

    def test_the_bootstrap_ends_at_a_file_edit(self):
        boot = self.bootstrap(None, None, ("Edit", {}))
        self.assertEqual(
            (boot["ended_by"], boot["turns"], boot["all"]), ("edit", 3, False)
        )
        # The prefix after is the first request past the edit's own turn.
        self.assertEqual(boot["prefix_after"], 4000)

    def test_the_bootstrap_ends_at_a_board_write(self):
        for call in (
            ("mcp__linear__save_comment", {}),
            (
                "Bash",
                {"command": "python3 .claude/tools/linear_issue.py append --id X"},
            ),
            (
                "Bash",
                {"command": "python3 .claude/tools/board_batch.py state --id X"},
            ),
        ):
            with self.subTest(call=call):
                boot = self.bootstrap(None, call)
                self.assertEqual((boot["ended_by"], boot["turns"]), ("board", 2))
                self.assertEqual(boot["prefix_after"], 3000)

    def test_reading_or_naming_a_board_tool_is_no_board_write(self):
        for command in (
            "cat .claude/tools/board_batch.py",
            "ruff check .claude/tools/board_batch.py",
            "python3 .claude/tools/board_batch.py --help",
            "python3 .claude/tools/board_batch.py list --state Todo",
            "python3 .claude/tools/board_batch.py read ENG-1",
        ):
            with self.subTest(command=command):
                self.assertIsNone(bootstrap_marker.marker("Bash", {"command": command}))

    def test_the_bootstrap_ends_at_a_question_to_the_operator(self):
        boot = self.bootstrap(("AskUserQuestion", {}))
        self.assertEqual((boot["ended_by"], boot["turns"]), ("question", 1))
        self.assertEqual(boot["prefix_after"], 2000)

    def test_the_earliest_marker_ends_it_and_the_bootstrap_tools_own_board_move_does_not(
        self,
    ):
        own = (
            "Bash",
            {"command": "python3 .claude/tools/init_pr_bootstrap.py --tag 1"},
        )
        read = ("Bash", {"command": "python3 .claude/tools/linear_issue.py read X"})
        boot = self.bootstrap(own, read, ("AskUserQuestion", {}), ("Edit", {}))
        self.assertEqual((boot["ended_by"], boot["turns"]), ("question", 3))

    def test_a_session_with_none_of_the_three_is_all_bootstrap_and_flagged(self):
        boot = self.bootstrap(None, None)
        self.assertEqual(
            (boot["ended_by"], boot["all"], boot["turns"]), (None, True, 3)
        )
        self.assertIsNone(boot["prefix_after"])

    def test_the_bootstrap_cost_is_its_turns_priced(self):
        boot = self.bootstrap(None, ("Edit", {}))
        priced = sm.Cost.price_by_model(
            {MODEL: sm.Tokens(output=20, cache_read=3000)}
        ).total()
        self.assertAlmostEqual(boot["cost"], priced)

    def test_the_twin_records_each_knob_once_and_a_missing_key_as_none(self):
        def read(key):
            if key == "fleet.total":
                return 7
            raise KeyError(key)

        keys = ("fleet.total", "spec.max_ticks")
        knobs = sd.knob_values(read, keys)
        self.assertEqual(set(knobs), set(keys))
        self.assertEqual((knobs["fleet.total"], knobs["spec.max_ticks"]), (7, None))
        self.assertEqual(sd.to_twin("d", "s", [], {}, [], knobs=knobs)["knobs"], knobs)

    def test_knob_values_defaults_to_the_manifests_keys(self):
        with mock.patch.object(sd, "knob_keys", return_value=("a.knob",)):
            self.assertEqual(sd.knob_values(lambda key: 3), {"a.knob": 3})

    def test_the_knob_record_is_every_knob_and_toggle_row_of_the_manifest(self):
        manifest = self.base / "manifest.json"
        rows = [
            {"key": "a.knob", "kind": "knob"},
            {"key": "a.toggle", "kind": "toggle"},
            {"key": "a.id", "kind": "linear-id"},
        ]
        manifest.write_text(json.dumps({"rows": rows}))
        self.assertEqual(sd.knob_keys(manifest), ("a.knob", "a.toggle"))
        self.assertEqual(sd.knob_keys(self.base / "absent.json"), ())

    def test_an_old_digest_without_the_fields_still_loads(self):
        old = {"date": "d", "sessions": [{"session_id": "s", "verb": "task"}]}
        path = self.base / "old.json"
        path.write_text(json.dumps(old))
        twin = sd.load_twin(path)
        self.assertEqual(twin["knobs"], {})
        row = twin["sessions"][0]
        for key in sd.SESSION_RECORD_FIELDS:
            self.assertIsNone(row[key])
        self.assertEqual(row["verb"], "task")


# REMOVE-ALIAS(ENG-2989)
class StoredRoleWordLoadTests(unittest.TestCase):
    def test_both_digest_loaders_rewrite_an_old_record(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "digest-2026-12-01.json"
            record = {"session_id": "a", "role": "architect", "verb": "architect"}
            path.write_text(json.dumps({"sessions": [record]}))
            loaded = sd.load_twin(path)["sessions"][0]
            self.assertEqual((loaded["role"], loaded["verb"]), ("plan", "plan"))


if __name__ == "__main__":
    unittest.main()
