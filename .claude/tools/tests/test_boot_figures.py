"""Tests for the bootstrap contents, the later Planning reads and the
architect rounds (`boot_figures.py`), fed through the real aggregator."""

from __future__ import annotations

import json
import unittest
from unittest import mock

import boot_figures as bf
import session_digest as sd
import session_metrics as sm


def usage() -> dict:
    return {
        "input_tokens": 10,
        "cache_creation_input_tokens": 0,
        "cache_read_input_tokens": 1000,
        "output_tokens": 10,
    }


def assistant(msg_id: str, *tool_uses: dict) -> str:
    return json.dumps(
        {
            "type": "assistant",
            "message": {
                "role": "assistant",
                "id": msg_id,
                "model": "claude-opus-5",
                "usage": usage(),
                "content": list(tool_uses),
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


def attach(kind: str, **body) -> str:
    return json.dumps({"type": "attachment", "attachment": {"type": kind, **body}})


def fold_text(lines: int, opened: int, ticks: int, rounds: int) -> str:
    return (
        f"spec-markers | fold s.md: 2 marker(s) stripped\n"
        f"spec-markers | {opened} open item(s); index and inline agree; "
        f"lines {lines}/400, open {opened}/8, ticks {ticks}/20, rounds {rounds}/8"
    )


def aggregate(lines: list[str]) -> dict:
    agg = sm.SessionAggregator()
    for line in lines:
        agg.ingest_main_line(line)
    return agg.finish(substrate="bedrock")["boot_figures"]


BOOT = [
    attach("instructions", files=[{"path": "/w/CLAUDE.md", "content": "i" * 400}]),
    attach("skill_listing", content="s" * 200, isInitial=True),
    assistant(
        "m1",
        use("t1", "Bash", command="python3 .claude/tools/planning_doc.py --headings"),
        use("t2", "Bash", command="python3 .claude/tools/linear_issue.py read ENG-1"),
        use("t3", "Read", file_path="/w/.claude/scratch/spec.md"),
        use("t4", "Read", file_path="/w/src/main.rs"),
        use("t5", "Bash", command="git status"),
    ),
    result("t1", "p" * 300),
    result("t2", "q" * 100),
    result("t3", "d" * 40),
    result("t4", "f" * 80),
    result("t5", "o" * 20),
    assistant("m2", use("e1", "Edit", file_path="/w/a.py")),
    result("e1", "x" * 5000),
]


class Contents(unittest.TestCase):
    def test_each_read_lands_in_exactly_one_kind(self):
        got = aggregate(BOOT)["contents"]
        # 4 bytes to the token with no calibration sample.
        self.assertEqual(
            got,
            {
                "instructions": 100,
                "skills": 50,
                "planning": 75,
                "issue": 35,
                "files": 20,
                "other": 5,
            },
        )

    def test_the_raw_bytes_per_kind_are_kept(self):
        got = aggregate(BOOT)["bytes"]
        self.assertEqual(got["planning"], 300)
        self.assertEqual(got["issue"], 140)

    def test_only_the_planning_spill_is_the_planning_document(self):
        spill = "/w/.claude/scratch/planning.md"
        self.assertEqual(bf.classify("Read", {"file_path": spill}), "planning")
        for decoy in ("planning-notes.md", "replanning.md", "planning_doc.py"):
            with self.subTest(decoy=decoy):
                path = f"/w/docs/{decoy}"
                self.assertEqual(bf.classify("Read", {"file_path": path}), "files")

    def test_a_call_matching_no_kind_is_other(self):
        self.assertEqual(bf.classify("WebFetch", {"url": "x"}), "other")
        self.assertEqual(bf.classify("Bash", None), "other")
        self.assertEqual(bf.classify("Grep", {}), "other")

    def test_what_follows_the_bootstrap_is_not_counted(self):
        # The edit's own 5,000-byte result is outside every kind.
        got = aggregate(BOOT)["contents"]
        self.assertEqual(sum(got.values()), 285)


class PlanningReads(unittest.TestCase):
    def test_only_reads_after_the_bootstrap_count(self):
        later = [
            assistant("m3", use("p1", "Bash", command="planning_doc.py --section x")),
            assistant("m4", use("p2", "Bash", command="planning_doc.py patch --ops o")),
            assistant("m5", use("p3", "Bash", command="planning_doc.py --out f")),
            # A split record repeats the call: counted once.
            assistant("m5", use("p3", "Bash", command="planning_doc.py --out f")),
        ]
        self.assertEqual(aggregate(BOOT + later)["planning_after"], 2)

    def test_a_session_with_no_marker_has_none_after(self):
        self.assertEqual(aggregate(BOOT[:8])["planning_after"], 0)


class PlanSessionRounds(unittest.TestCase):
    def folds(self, count: int) -> list[str]:
        out = []
        for i in range(count):
            out += [
                assistant(f"a{i}", use(f"w{i}", "Bash", command="make spec")),
                assistant(
                    f"f{i}",
                    use(
                        f"f{i}",
                        "Bash",
                        command="python3 .claude/tools/spec_markers.py fold s.md",
                    ),
                ),
                result(f"f{i}", fold_text(100 + i * 10, 3 - i, 5 + i, i + 1)),
            ]
        return out

    def test_three_folds_are_three_rounds_with_their_turns(self):
        got = aggregate(BOOT + self.folds(3))["architect"]
        rounds = got["rounds"]
        self.assertEqual(len(rounds), 3)
        self.assertEqual([r["turns"] for r in rounds], [2, 2, 2])
        self.assertEqual([r["questions"] for r in rounds], [3, 2, 1])
        self.assertEqual([r["ticks"] for r in rounds], [5, 6, 7])
        self.assertEqual(rounds[-1]["lines"], 120)

    def test_a_fold_without_the_spec_check_is_zero_rounds(self):
        bare = [
            assistant(
                "f0",
                use("f0", "Bash", command="python3 spec_markers.py fold s.md"),
            ),
            result("f0", "error: cannot fold s.md"),
        ]
        self.assertIsNone(aggregate(BOOT + bare)["architect"])

    def test_tasks_filed_are_the_create_calls(self):
        creates = [
            assistant("c1", use("n1", "Bash", command="linear_issue.py create --f a")),
            assistant("c2", use("n2", "Bash", command="linear_issue.py create --f b")),
        ]
        got = aggregate(BOOT + self.folds(1) + creates)["architect"]
        self.assertEqual(got["tasks"], 2)

    def test_the_digest_record_prices_each_round(self):
        report = {"boot_figures": aggregate(BOOT + self.folds(3))}

        def tokens_priced(by_model):
            # One dollar per billed token tier unit, so the sum is checkable.
            return float(
                sum(
                    t.input + t.output + t.cache_creation + t.cache_read
                    for t in by_model.values()
                )
            )

        with mock.patch.object(sd, "price", tokens_priced):
            record = sd.architect_record(report)
        self.assertEqual([r["turns"] for r in record["rounds"]], [2, 2, 2])
        # Each turn bills 10 + 1000 + 10 tokens.
        self.assertEqual([r["cost"] for r in record["rounds"]], [2040.0] * 3)
        self.assertIsNone(sd.architect_record({"boot_figures": aggregate(BOOT)}))


class Anchoring(unittest.TestCase):
    def test_a_mention_of_the_tool_is_no_call(self):
        mention = [
            assistant(
                "g1", use("g1", "Bash", command="git add .claude/tools/planning_doc.py")
            ),
            assistant(
                "g2", use("g2", "Bash", command="search_source.py 'planning_doc.py'")
            ),
            assistant("g3", use("g3", "Bash", command="echo linear_issue.py create")),
            assistant(
                "g4",
                use(
                    "g4",
                    "Bash",
                    command="python3 .claude/tools/run_quiet.py -- python3 .claude/tools/planning_doc.py --headings",
                ),
            ),
        ]
        got = aggregate(BOOT + mention)
        self.assertEqual(got["planning_after"], 1)
        self.assertIsNone(got["architect"])
        self.assertEqual(
            bf.classify("Bash", {"command": "git diff planning_doc.py"}), "other"
        )


class NeverEnded(unittest.TestCase):
    def test_no_marker_leaves_contents_and_later_reads_absent(self):
        figs = aggregate(BOOT[:8])
        report = {"bootstrap": {"ended_by": None}, "boot_figures": figs}
        self.assertIsNone(sd.figures_after_bootstrap(report, "contents"))
        report["bootstrap"]["ended_by"] = "edit"
        self.assertEqual(sd.figures_after_bootstrap(report, "planning_after"), 0)


if __name__ == "__main__":
    unittest.main()
