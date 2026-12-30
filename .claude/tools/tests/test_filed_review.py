#!/usr/bin/env python3
"""Tests for ``filed_review.py``, over an embedded fixture."""

from __future__ import annotations

import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import filed_review

DOC = """# Planning

## Current direction and checkpoints

Ship the reader first.

## Provisional rulings

* For: task. Since: 2026-01-01. Until merged: unfiled. Keep it small.

## In-session notes

Not for a reader.
"""
ISSUES = [
    {"identifier": "ENG-1", "priority": 2, "state": {"name": "Todo"}, "title": "A"}
]
BRIEF_DOC = (
    "**Prepend this standing brief to *every* `Agent` prompt:**\n\n> Read only.\n"
)


def block(rows: list) -> str:
    return f"Summary.\n\n```findings\n{json.dumps(rows)}\n```\n"


def finding(claim: str, severity: str = "warning", **over) -> dict:
    return {
        "file": "a.md",
        "line": 1,
        "severity": severity,
        "claim": claim,
        "evidence": "`do the thing`",
        "replacement": "do the other thing",
        **over,
    }


class Fixture(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.input = self.root / "input"
        self.write("bodies/a.md", "do the thing\n")

    def write(self, name: str, text: str) -> str:
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return str(path)

    def cli(self, *argv: str) -> tuple[int, str]:
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            code = filed_review.main(list(argv))
        return code, out.getvalue()


class ComposeTest(Fixture):
    def setUp(self):
        super().setUp()
        self.write("docs/conventions/sub-agent-brief.md", BRIEF_DOC)
        for name in ("standing", *filed_review.ROLES):
            self.write(f".claude/skills/review-filed/{name}.md", f"PROMPT {name}\n")
        live = mock.patch.object(filed_review, "fetch_live", return_value=(DOC, ISSUES))
        cwd = mock.patch.object(filed_review.Path, "cwd", return_value=self.root)
        # A temp root is where the real guard refuses to write.
        guard = mock.patch.object(
            filed_review, "shared_root_refusal", return_value=None
        )
        for patch in (live, cwd, guard):
            patch.start()
            self.addCleanup(patch.stop)

    def compose(self, *extra: str) -> tuple[int, str]:
        bodies = str(self.root / "bodies")
        return self.cli(
            "compose",
            "--bodies",
            bodies,
            "--out",
            str(self.input),
            "--grep-tool",
            *extra,
        )

    def test_writes_the_inputs_and_three_briefs(self):
        spec = self.write("design.md", "the spec\n")
        edges = self.write("e.txt", "a blocks b\n")
        code, out = self.compose("--spec", spec, "--edges", edges)
        self.assertEqual(code, 0, out)
        direction = (self.input / "direction.md").read_text()
        self.assertIn("Ship the reader first.", direction)
        self.assertIn("Keep it small.", direction)
        self.assertNotIn("Not for a reader.", direction)
        self.assertEqual((self.input / "board.md").read_text(), "ENG-1 p2 [Todo] A\n")
        self.assertTrue((self.input / "texts" / "spec.md").is_file())
        for role in filed_review.ROLES:
            brief = (self.input / "briefs" / f"{role}.md").read_text()
            self.assertIn(f"PROMPT {role}", brief)
            self.assertIn("PROMPT standing", brief)
            self.assertIn("plan session's pass", brief)
            self.assertEqual("findings.json" in brief, role == "cross-check")
            self.assertIn("`replacement`", brief)
            self.assertEqual("`added`" in brief, role == "cross-check")

    def test_refuses_anything_but_a_file_path(self):
        for flag in ("--spec", "--edges"):
            code, out = self.compose(flag, "we agreed this is fine")
            self.assertEqual(code, 1)
            self.assertIn("is not a file", out)
        code, out = self.cli(
            "compose", "--bodies", "my reasoning", "--out", str(self.input)
        )
        self.assertEqual(code, 1)
        self.assertFalse(self.input.exists())

    def test_refuses_a_missing_prompt_and_a_used_directory(self):
        self.write("input/old.md", "stale\n")
        self.assertIn("not empty", self.compose()[1])
        (self.input / "old.md").unlink()
        (self.root / ".claude/skills/review-filed/direction.md").unlink()
        self.assertIn("direction.md", self.compose()[1])


class PassTest(Fixture):
    def setUp(self):
        super().setUp()
        manifest = {
            "bodies_dir": str(self.root / "bodies"),
            "bodies": ["a.md"],
            "texts": ["a.md"],
        }
        self.write("input/manifest.json", json.dumps(manifest))
        self.grounding = self.write(
            "g.md",
            block(
                [
                    finding("the thing already exists"),
                    finding("no evidence here", evidence=""),
                    finding("the size is too small", "blocking", line=2),
                ]
            ),
        )
        self.direction = self.write(
            "d.md",
            block(
                [
                    finding("thing already exists", "nit"),
                    finding("the title is vague", "nit", line=3),
                ]
            ),
        )

    def parse(self) -> tuple[int, str]:
        return self.cli(
            "parse",
            "--input",
            str(self.input),
            "--grounding",
            self.grounding,
            "--direction",
            self.direction,
        )

    def verdicts(self, rulings: list, answers: dict, *later: list):
        argv = ["verdicts", "--input", str(self.input)]
        for n, rows in enumerate((rulings, *later)):
            argv += ["--rulings", self.write(f"r{n}.md", block(rows))]
        argv += ["--answers", self.write("answers.json", json.dumps(answers))]
        return self.cli(*argv)

    def settle(self) -> None:
        self.parse()
        code, out = self.verdicts(
            [
                {"id": "F1", "ruling": "upheld"},
                {"id": "F2", "ruling": "downgraded", "severity": "warning"},
                {"id": "F3", "ruling": "refuted"},
            ],
            {
                "F1": {"answer": "accept", "reason": "right"},
                "F2": {"answer": "contest", "reason": "it fits"},
            },
            [{"id": "F2", "ruling": "maintained"}],
        )
        self.assertEqual(code, 0, out)
        self.assertIn("2 stand(s)", out)

    def render(self, *what: str) -> tuple[int, str]:
        out = str(self.root / "out.md")
        return self.cli(
            "render", "--input", str(self.input), "--out", out, "--full", *what
        )

    def test_parse_merges_and_drops(self):
        code, out = self.parse()
        self.assertEqual(code, 0, out)
        self.assertIn("3 finding(s): 1 blocking, 1 warning, 1 nit", out)
        self.assertIn("1 dropped", out)
        first = json.loads((self.input / "findings.json").read_text())[0]
        self.assertEqual(first["lenses"], ["grounding", "direction"])
        self.assertEqual(first["replacement"], ["do the other thing"])

    def test_parse_fails_a_report_with_no_block(self):
        self.direction = self.write("d.md", "I found nothing.\n")
        code, out = self.parse()
        self.assertEqual(code, 1)
        self.assertIn("no ```findings block", out)
        self.assertFalse((self.input / "findings.json").exists())

    def test_verdicts_fail_an_unfinished_pass(self):
        self.parse()
        upheld = [{"id": f"F{n}", "ruling": "upheld"} for n in (1, 2, 3)]
        accept = {f"F{n}": {"answer": "accept", "reason": "yes"} for n in (1, 2, 3)}
        self.assertIn("no ruling on F3", self.verdicts(upheld[:2], accept)[1])
        out = self.verdicts(upheld, {"F1": accept["F1"]})[1]
        self.assertIn("F2 stands", out)
        self.assertIn("F3 stands", out)
        accept["F3"] = {"answer": "contest", "reason": "no"}
        self.assertIn("has not ruled", self.verdicts(upheld, accept)[1])
        self.assertFalse((self.input / "verdicts.json").exists())

    def test_change_list(self):
        self.settle()
        code, out = self.render("--changes")
        self.assertEqual(code, 0, out)
        self.assertIn("Recommend accept: right", out)
        self.assertIn("Consensus: no. Recommend decline: it fits", out)
        self.assertNotIn("title is vague", out)

    def test_concern_block_holds_only_what_is_not_agreed(self):
        self.settle()
        code, out = self.render("--body", "a.md")
        self.assertEqual(code, 0, out)
        self.assertIn("## Reviewer concerns", out)
        self.assertIn("size is too small", out)
        self.assertNotIn("already exists", out)

    def append(self, *what: str) -> tuple[int, str]:
        return self.cli("render", "--input", str(self.input), "--append", *what)

    def test_the_block_opens_with_the_not_task_text_line(self):
        self.settle()
        lines = self.render("--body", "a.md")[1].splitlines()
        heading = lines.index("## Reviewer concerns")
        self.assertEqual(lines[heading + 2], filed_review.CONCERN_NOTICE)

    def test_append_adds_the_block_to_the_body_once(self):
        self.settle()
        body = self.root / "bodies" / "a.md"
        before = body.read_text()
        self.assertEqual(self.append("--body", "a.md")[0], 0)
        after = body.read_text()
        self.assertTrue(after.startswith(before.rstrip() + "\n\n## Reviewer"))
        self.assertIn("size is too small", after)
        code, out = self.append("--body", "a.md")
        self.assertEqual(code, 1)
        self.assertIn("already carries", out)
        self.assertEqual(body.read_text(), after)
        self.assertIn("not --changes", self.append("--changes")[1])
        self.assertIn("not a reviewed body", self.append("--body", "edges.md")[1])

    def test_append_takes_a_body_that_only_quotes_the_heading(self):
        self.settle()
        body = self.root / "bodies" / "a.md"
        body.write_text("```md\n## Reviewer concerns\n```\n")
        self.assertEqual(self.append("--body", "a.md")[0], 0)
        self.assertIn("size is too small", body.read_text())

    def test_edges_block_renders_on_its_own(self):
        manifest = {
            "bodies_dir": str(self.root / "bodies"),
            "bodies": ["a.md"],
            "texts": ["a.md", "edges.md"],
        }
        self.write("input/manifest.json", json.dumps(manifest))
        self.grounding = self.write(
            "g.md", block([finding("the edge is backwards", file="edges.md")])
        )
        self.direction = self.write("d.md", block([]))
        self.parse()
        answers = {"F1": {"answer": "contest", "reason": "it holds"}}
        upheld = [{"id": "F1", "ruling": "upheld"}]
        kept = [{"id": "F1", "ruling": "maintained"}]
        self.assertEqual(self.verdicts(upheld, answers, kept)[0], 0)
        self.assertIn("edge is backwards", self.render("--body", "edges.md")[1])
        self.assertIn("nothing written", self.render("--body", "a.md")[1])

    def test_record(self):
        record = self.root / "bodies" / filed_review.RECORD_NAME
        self.parse()
        self.cli("record", "--input", str(self.input))
        self.assertFalse(json.loads(record.read_text())["completed"])
        self.settle()
        self.cli("record", "--input", str(self.input))
        payload = json.loads(record.read_text())
        self.assertTrue(payload["completed"])
        self.assertEqual(
            payload["outcomes"], {"agreed": 1, "disputed": 1, "refuted": 1}
        )
        self.parse()
        self.assertFalse(record.exists())

    def test_raised_withdrawn_and_operator_specified(self):
        self.parse()
        rulings = [
            {"id": "F1", "ruling": "raised", "severity": "blocking"},
            {"id": "F2", "ruling": "upheld"},
            {"id": "F3", "ruling": "upheld"},
        ]
        answers = {
            "F1": {"answer": "accept", "reason": "r", "operator_specified": True},
            "F2": {"answer": "contest", "reason": "no"},
            "F3": {"answer": "accept", "reason": "yes"},
        }
        withdrawn = [{"id": "F2", "ruling": "withdrawn"}]
        code, out = self.verdicts(rulings, answers, withdrawn)
        self.assertEqual(code, 0, out)
        self.assertIn("1 withdrawn", out)
        concerns = self.render("--body", "a.md")[1]
        self.assertIn("blocking: the thing already exists", concerns)
        self.assertNotIn("size is too small", concerns)
        later = [{"id": "F3", "ruling": "withdrawn"}]
        self.assertIn("not contested", self.verdicts(rulings, answers, later)[1])
        rulings[0]["severity"] = "nit"
        self.assertIn("raised from", self.verdicts(rulings, answers)[1])

    def test_cross_check_findings_and_a_conceded_contest(self):
        self.parse()
        refuted = [{"id": f"F{n}", "ruling": "refuted"} for n in (2, 3)]
        missed = {"id": "X1", "ruling": "added", **finding("a miss", "blocking")}
        bare = {**missed, "id": "X2", "evidence": ""}
        rulings = [{"id": "F1", "ruling": "upheld"}, *refuted, missed, bare]
        answers = {
            "F1": {"answer": "accept", "reason": "persuaded"},
            "X1": {"answer": "accept", "reason": "yes"},
            "X2": {"answer": "accept", "reason": "it cites nothing"},
        }
        maintained = [{"id": "F1", "ruling": "maintained"}]
        code, out = self.verdicts(rulings, answers, maintained)
        self.assertEqual(code, 0, out)
        self.assertIn("1 added dropped", out)
        self.assertIn("2 stand(s): 2 agreed, 2 refuted", out)
        self.assertIn("a miss", self.render("--changes")[1])
        taken = [*rulings, {**missed, "id": "F9", "line": "one"}]
        self.assertEqual(self.verdicts(taken, answers)[0], 1)
        over = [{**missed, "id": "F1"}, *refuted]
        self.assertIn("reader finding's id", self.verdicts(over, answers)[1])

    def test_no_concerns_writes_nothing(self):
        self.parse()
        rulings = [{"id": f"F{n}", "ruling": "refuted"} for n in (1, 2, 3)]
        self.assertEqual(self.verdicts(rulings, {})[0], 0)
        self.assertIn("nothing written", self.render("--body", "a.md")[1])
        self.assertFalse((self.root / "out.md").exists())

    def test_parse_takes_quote_lists_and_refuses_other_types(self):
        self.direction = self.write("d.md", block([]))
        quoted = finding("c", evidence=["one", "two"])
        self.grounding = self.write("g.md", block([quoted]))
        self.assertEqual(self.parse()[0], 0)
        self.direction = self.write("d.md", block([finding("c", replacement=4)]))
        code, out = self.parse()
        self.assertEqual(code, 1)
        self.assertIn("is not text", out)


if __name__ == "__main__":
    unittest.main()
