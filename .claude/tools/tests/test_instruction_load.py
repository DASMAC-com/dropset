"""Tests for the instruction-load meter (`instruction_load.py`) and its two
consumers: `session_metrics.py`'s report and brief, and `session_digest.py`'s
per-verb row, history and flags.

The transcript fixture is embedded and fed through the real aggregator, so
the figure is checked end to end against hand-summed bytes.
"""

from __future__ import annotations

import json
import os
import tempfile
import unittest

import instruction_load as il
import session_digest as sd
import session_metrics as sm

ROOT = "/w/.claude/worktrees/2682"


def _usage(prefix: int) -> dict:
    return {
        "input_tokens": 0,
        "cache_creation_input_tokens": 0,
        "cache_read_input_tokens": prefix,
        "output_tokens": 10,
    }


def assistant(msg_id: str, tool_uses: list[dict]) -> str:
    return json.dumps(
        {
            "type": "assistant",
            "message": {
                "role": "assistant",
                "id": msg_id,
                "model": "claude-opus-5",
                "usage": _usage(1000),
                "content": tool_uses,
            },
        }
    )


def use(tid: str, name: str, **inp) -> dict:
    return {"type": "tool_use", "id": tid, "name": name, "input": inp}


def result(tid: str, text: str) -> str:
    return json.dumps(
        {
            "type": "user",
            "message": {
                "role": "user",
                "content": [
                    {"type": "tool_result", "tool_use_id": tid, "content": text}
                ],
            },
        }
    )


def instructions(content: str) -> str:
    return json.dumps(
        {
            "type": "attachment",
            "attachment": {
                "type": "instructions",
                "files": [{"path": f"{ROOT}/CLAUDE.md", "content": content}],
            },
        }
    )


def numbered(lines: list[str]) -> str:
    return "\n".join(f"{i:>6}\t{ln}" for i, ln in enumerate(lines, 1))


class Classification(unittest.TestCase):
    def test_bounded_files(self):
        for path in (
            f"{ROOT}/docs/conventions/context-economy.md",
            f"{ROOT}/.claude/skills/init-pr/history.md",
            f"{ROOT}/.claude/skills/review-pr/lenses/dry.md",
            f"{ROOT}/.claude/shared/task-scratch.md",
        ):
            self.assertTrue(il.is_bounded(path), path)
        for path in (
            f"{ROOT}/.claude/skills/init-pr/SKILL.md",
            f"{ROOT}/docs/conventions/sub/deep.md",
            f"{ROOT}/docs/other.md",
            f"{ROOT}/.claude/tools/session_metrics.py",
            f"{ROOT}/.claude/shared/sub/x.md",
        ):
            self.assertFalse(il.is_bounded(path), path)
        # A nested SKILL.md is not an injected entry file, so it is bounded.
        self.assertTrue(il.is_bounded(f"{ROOT}/.claude/skills/x/sub/SKILL.md"))

    def test_a_planning_doc_run_is_not_a_mention(self):
        for command in (
            "python3 .claude/tools/planning_doc.py --headings",
            "python3 -I .claude/tools/planning_doc.py --section Notes",
            "python3.12 .claude/tools/planning_doc.py --headings",
            "python3 .claude/tools/run_quiet.py -- python3 "
            ".claude/tools/planning_doc.py --out x.md",
            ".claude/tools/planning_doc.py --headings",
        ):
            self.assertTrue(il.is_planning_doc_run(command), command)
        for command in (
            "git diff -- .claude/tools/planning_doc.py",
            "python3 -m unittest .claude/tools/tests/test_planning_doc.py",
            "make tools-test T=test_planning_doc",
            "python3 .claude/tools/search_source.py 'planning_doc.py'",
        ):
            self.assertFalse(il.is_planning_doc_run(command), command)

    def test_cold_marker_on_disk_within_five_lines(self):
        with tempfile.TemporaryDirectory() as tmp:
            cold = os.path.join(tmp, "cold.md")
            late = os.path.join(tmp, "late.md")
            with open(cold, "w", encoding="utf-8") as f:
                f.write("# Title\n\n<!-- cold-file -->\n")
            with open(late, "w", encoding="utf-8") as f:
                f.write("a\nb\nc\nd\ne\n<!-- cold-file -->\n")
            self.assertTrue(il.is_cold(cold))
            self.assertFalse(il.is_cold(late))

    def test_cold_marker_from_result_when_file_is_gone(self):
        gone = "/nonexistent/docs/conventions/x.md"
        from_top = numbered(["# T", "<!-- cold-file -->"])
        self.assertTrue(il.is_cold(gone, from_top))
        # A slice that did not start at line 1 cannot tell.
        sliced = "    40\t<!-- cold-file -->"
        self.assertFalse(il.is_cold(gone, sliced))
        self.assertFalse(il.is_cold(gone, None))


class WholeReadExemption(unittest.TestCase):
    """The plan agent close-out file's whole read is not a side-count hit."""

    def _whole_reads(self, rel: str) -> list[str]:
        with tempfile.TemporaryDirectory() as root:
            path = f"{root}/{rel}"
            os.makedirs(os.path.dirname(path))
            with open(path, "w", encoding="utf-8") as f:
                f.write("# T\n")
            agg = sm.SessionAggregator()
            for line in (
                instructions("r" * 500),
                assistant("m1", [use("t1", "Read", file_path=path)]),
                result("t1", "x" * 9_000),
            ):
                agg.ingest_main_line(line)
            return agg.finish(sm.SUBSTRATE_BEDROCK)["instruction_load"].whole_reads

    def test_closeout_file_is_exempt(self):
        self.assertEqual(
            self._whole_reads(".claude/skills/plan-session/closeout.md"), []
        )

    def test_a_sibling_file_still_counts(self):
        self.assertEqual(
            self._whole_reads(".claude/skills/plan-session/other.md"),
            [".claude/skills/plan-session/other.md"],
        )


class SessionFigure(unittest.TestCase):
    """One fixture session exercising every term and both side counts."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = self.tmp.name
        self.big = f"{root}/docs/conventions/context-economy.md"
        self.cold = f"{root}/.claude/skills/init-pr/history.md"
        os.makedirs(os.path.dirname(self.big))
        os.makedirs(os.path.dirname(self.cold))
        with open(self.big, "w", encoding="utf-8") as f:
            f.write("# Context economy\n")
        with open(self.cold, "w", encoding="utf-8") as f:
            f.write("<!-- cold-file -->\n# History\n")
        self.resident = "r" * 500
        self.big_text = "x" * 9_000
        self.slice_text = "y" * 9_500
        self.cold_text = numbered(["<!-- cold-file -->", "# History"])
        self.plan_text = "p" * 300
        lines = [
            instructions(self.resident),
            assistant(
                "m1",
                [
                    use("t1", "Read", file_path=self.big),
                    use("t2", "Read", file_path=self.big, offset=10, limit=50),
                    use("t3", "Read", file_path=self.cold),
                    use("t4", "Read", file_path=f"{root}/src/main.rs"),
                    use("t5", "Bash", command="python3 planning_doc.py --headings"),
                    use("t6", "Bash", command="git status"),
                ],
            ),
            # The split repeats a message's content: no double count.
            assistant("m1", [use("t1", "Read", file_path=self.big)]),
            result("t1", self.big_text),
            result("t2", self.slice_text),
            result("t3", self.cold_text),
            result("t4", "z" * 20_000),
            result("t5", self.plan_text),
            result("t6", "q" * 1_000),
            result("t1", self.big_text),
        ]
        agg = sm.SessionAggregator()
        for line in lines:
            agg.ingest_main_line(line)
        self.report = agg.finish(sm.SUBSTRATE_BEDROCK)
        self.load = self.report["instruction_load"]

    def _bytes(self, text: str) -> int:
        return sm.value_len(text)

    def test_figure_sums_its_three_terms(self):
        self.assertEqual(self.load.resident_bytes, self._bytes(self.resident))
        # The slice is a second read of the big file, so it adds nothing: each
        # bounded file counts once, at its first read.
        self.assertEqual(
            self.load.bounded_read_bytes,
            self._bytes(self.big_text) + self._bytes(self.cold_text),
        )
        self.assertEqual(self.load.planning_doc_bytes, self._bytes(self.plan_text))
        self.assertEqual(
            self.load.bytes,
            self.load.resident_bytes
            + self.load.bounded_read_bytes
            + self.load.planning_doc_bytes,
        )

    def test_side_counts_name_their_files(self):
        # The sliced read is over the threshold but is not a whole read.
        self.assertEqual(self.load.whole_reads, ["docs/conventions/context-economy.md"])
        self.assertEqual(self.load.cold_reads, [".claude/skills/init-pr/history.md"])

    def test_json_report_carries_all_three(self):
        data = json.loads(sm.to_json(self.report))["instruction_load"]
        self.assertEqual(data["bytes"], self.load.bytes)
        self.assertEqual(data["whole_reads"], 1)
        self.assertEqual(
            data["whole_read_files"], ["docs/conventions/context-economy.md"]
        )
        self.assertEqual(data["cold_reads"], 1)
        self.assertEqual(data["cold_read_files"], [".claude/skills/init-pr/history.md"])

    def test_brief_prints_the_figure_in_kb_alone(self):
        brief = sm.to_brief(self.report, "abcd1234")
        self.assertIn(f"\n  Instructions    {self.load.bytes / 1000:.1f} KB\n", brief)
        # The side counts are the digest's, not the brief's.
        self.assertNotIn("whole read", brief)
        self.assertIn(
            "1 whole read(s): docs/conventions/context-economy.md", self.load.summary()
        )
        self.assertIn(
            "1 cold read(s): .claude/skills/init-pr/history.md", self.load.summary()
        )

    def test_a_clean_session_prints_no_side_counts(self):
        agg = sm.SessionAggregator()
        agg.ingest_main_line(instructions("r" * 100))
        load = agg.finish(sm.SUBSTRATE_BEDROCK)["instruction_load"]
        self.assertEqual(load.summary(), "100 B")
        self.assertEqual(load.kilobytes(), "0.1 KB")


def attachment(body: dict) -> str:
    return json.dumps({"type": "attachment", "attachment": body})


class ConnectedServers(unittest.TestCase):
    """The connected servers' share, from the two attachment kinds that carry
    it, shaped as a live transcript records them."""

    def setUp(self):
        self.tool_lines = [
            "mcp__github__get_me",
            "mcp__github__list_issues",
            "mcp__linear__get_issue",
        ]
        self.block = "## linear\nWhen passing string values to tools, ..."
        lines = [
            instructions("r" * 100),
            attachment(
                {
                    "type": "deferred_tools_delta",
                    # A harness tool's line is not a server's.
                    "addedNames": ["CronCreate", *self.tool_lines],
                    "addedLines": ["CronCreate", *self.tool_lines],
                    "pendingMcpServers": ["aws-docs"],
                }
            ),
            attachment(
                {
                    "type": "mcp_instructions_delta",
                    "addedNames": ["linear"],
                    "addedBlocks": [self.block],
                }
            ),
        ]
        agg = sm.SessionAggregator()
        for line in lines:
            agg.ingest_main_line(line)
        self.load = agg.finish(sm.SUBSTRATE_BEDROCK)["instruction_load"]

    def test_the_share_is_each_server_tool_line_and_each_block(self):
        expected = sum(len(n) + 1 for n in self.tool_lines) + len(self.block)
        self.assertEqual(self.load.server_bytes, expected)
        # A pending server that never sent a tool or a block is not connected.
        self.assertEqual(self.load.servers, 2)

    def test_the_share_is_inside_the_figure(self):
        self.assertEqual(self.load.bytes, 100 + self.load.server_bytes)

    def test_the_digest_row_names_the_share_and_the_count(self):
        self.assertIn(
            f"servers {il.human_bytes(self.load.server_bytes)}, 2 connected",
            self.load.summary(),
        )
        data = self.load.to_dict()
        self.assertEqual(data["server_bytes"], self.load.server_bytes)
        self.assertEqual(data["servers"], 2)

    def test_a_malformed_delta_adds_nothing(self):
        tracker = il.Tracker()
        tracker.observe_attachment({"type": "deferred_tools_delta", "addedNames": 3})
        tracker.observe_attachment({"type": "mcp_instructions_delta"})
        load = tracker.finish(0)
        self.assertEqual((load.server_bytes, load.servers), (0, 0))

    def test_a_read_of_the_planning_spill_counts_as_the_document(self):
        spill = "/w/.claude/worktrees/9/.claude/scratch/planning.md"
        agg = sm.SessionAggregator()
        for line in (
            assistant(
                "s1",
                [
                    use(
                        "p1",
                        "Bash",
                        command="python3 .claude/tools/planning_doc.py "
                        "--out .claude/scratch/planning.md",
                    )
                ],
            ),
            result("p1", "h" * 40),
            assistant(
                "s2",
                [
                    use("r1", "Read", file_path=spill, offset=1, limit=80),
                    use("r2", "Read", file_path="/w/.claude/scratch/other.md"),
                ],
            ),
            result("r1", "d" * 2_000),
            result("r2", "o" * 3_000),
        ):
            agg.ingest_main_line(line)
        load = agg.finish(sm.SUBSTRATE_BEDROCK)["instruction_load"]
        self.assertEqual(load.planning_doc_bytes, 2_040)
        self.assertEqual(load.bounded_read_bytes, 0)


def load_dict(n: int, whole=(), cold=()) -> dict:
    return il.InstructionLoad(
        resident_bytes=n, whole_reads=list(whole), cold_reads=list(cold)
    ).to_dict()


class DigestRow(unittest.TestCase):
    def history(self, verb: str, medians: list[float]) -> list[dict]:
        return [
            {"date": f"d{i}", il.HISTORY_KEY: {verb: m}} for i, m in enumerate(medians)
        ]

    def test_one_row_per_verb_with_median_and_max(self):
        rows = [
            ("init-pr", "a", load_dict(1_000)),
            ("init-pr", "b", load_dict(3_000)),
            ("init-pr", "c", load_dict(2_000)),
            ("schedule", "d", load_dict(50_000)),
        ]
        lines, flags = il.digest_section(rows, [])
        self.assertIn(
            "| `init-pr` | 3 | 2.0 KB | 3.0 KB | n/a (0 earlier digest(s)) |", lines
        )
        self.assertIn(
            "| `schedule` | 1 | 50.0 KB | 50.0 KB | n/a (0 earlier digest(s)) |", lines
        )
        self.assertEqual(flags, [])
        self.assertEqual(
            il.verb_medians([(v, d) for v, _, d in rows]),
            {"init-pr": 2_000.0, "schedule": 50_000.0},
        )

    def test_over_twenty_percent_flags(self):
        history = self.history("init-pr", [1_000, 1_000, 1_000])
        _, flags = il.digest_section([("init-pr", "a", load_dict(1_201))], history)
        self.assertEqual(len(flags), 1)
        self.assertIn("`init-pr` median 1.2 KB", flags[0])

    def test_no_change_prints_no_flag(self):
        history = self.history("init-pr", [1_000, 1_000, 1_000])
        lines, flags = il.digest_section([("init-pr", "a", load_dict(1_000))], history)
        self.assertEqual(flags, [])
        self.assertNotIn("FLAGGED", "\n".join(lines))
        # Exactly 20% over is not more than 20% over.
        _, flags = il.digest_section([("init-pr", "a", load_dict(1_200))], history)
        self.assertEqual(flags, [])

    def test_trailing_median_uses_only_the_last_seven(self):
        history = self.history("v", [100_000] * 5 + [1_000] * 7)
        lines, flags = il.digest_section([("v", "a", load_dict(1_000))], history)
        self.assertIn("| `v` | 1 | 1.0 KB | 1.0 KB | 1.0 KB |", lines)
        self.assertEqual(flags, [])

    def test_nonzero_side_count_flags_with_files(self):
        rows = [("init-pr", "a", load_dict(10, whole=["docs/conventions/x.md"]))]
        _, flags = il.digest_section(rows, [])
        self.assertEqual(
            flags,
            ["instruction load: `init-pr` (`a`) whole read of `docs/conventions/x.md`"],
        )

    def test_render_and_history_carry_the_meter(self):
        report = sm.SessionAggregator().finish(sm.SUBSTRATE_BEDROCK)
        report["instruction_load"] = il.InstructionLoad(
            resident_bytes=5_000, cold_reads=[".claude/shared/x.md"]
        )
        session = sd.SessionDigest(
            session_id="abcdef1234567890",
            head=sd.Head(verb="init-pr"),
            substrate=sm.SUBSTRATE_BEDROCK,
            live=False,
            report=report,
            estimate=None,
            days={
                "2026-12-04": {
                    "dollars": 0.0,
                    "subagents": 0.0,
                    "rewarm": 0.0,
                    "turns": 1,
                }
            },
        )
        figures = sd.header_figures([session])
        self.assertEqual(figures[il.HISTORY_KEY], {"init-pr": 5_000.0})
        # A 0-turn session is trivial; the block line needs `digest_full`.
        text, flags = sd.render(
            "2026-12-04",
            "2026-12-03T00:00:00",
            [session],
            figures,
            [],
            None,
            digest_full=True,
        )
        self.assertIn("## Instruction load", text)
        self.assertIn("| `init-pr` | 1 | 5.0 KB | 5.0 KB |", text)
        self.assertIn(
            "- **Instruction load**: 5.0 KB (1 cold read(s): .claude/shared/x.md)", text
        )
        self.assertTrue(any("cold read of `.claude/shared/x.md`" in f for f in flags))
        with tempfile.TemporaryDirectory() as tmp:
            from pathlib import Path

            sd.write_history(Path(tmp), "2026-12-04", figures, "s", "u")
            entry = sd.read_history(Path(tmp), "2026-12-05")[-1]
            self.assertEqual(entry[il.HISTORY_KEY], {"init-pr": 5_000.0})


if __name__ == "__main__":
    unittest.main()
