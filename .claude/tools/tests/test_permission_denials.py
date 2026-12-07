"""Tests for ``permission_denials.py`` — permission-mode denials counted
from error tool results only. The digest wiring is covered in
``test_session_digest.py`` (``DenialsSectionTests``)."""

from __future__ import annotations

import json
import pathlib
import tempfile
import unittest

import permission_denials as pd

# One real denial (an error result carrying the current wording) and one
# quotation (a successful Read whose text quotes the phrase).
FIXTURE = [
    {
        "type": "assistant",
        "timestamp": "2026-12-06T10:00:00Z",
        "message": {
            "content": [
                {
                    "type": "tool_use",
                    "id": "t1",
                    "name": "Bash",
                    "input": {"command": "git push --force-with-lease origin eng-1"},
                }
            ]
        },
    },
    {
        "type": "user",
        "timestamp": "2026-12-06T10:00:05Z",
        "message": {
            "content": [{"type": "tool_result", "tool_use_id": "t1", "content": "ok"}]
        },
    },
    {
        "type": "assistant",
        "timestamp": "2026-12-06T10:01:00Z",
        "message": {
            "content": [
                {
                    "type": "tool_use",
                    "id": "t2",
                    "name": "Bash",
                    "input": {
                        "command": "python3 .claude/tools/review_diff.py --base "
                        "main --out .claude/scratch/review-diff.txt"
                    },
                }
            ]
        },
    },
    {
        "type": "user",
        "timestamp": "2026-12-06T10:01:02Z",
        "message": {
            "content": [
                {
                    "type": "tool_result",
                    "tool_use_id": "t2",
                    "is_error": True,
                    "content": [
                        {
                            "type": "text",
                            "text": "Permission for this action has been "
                            "denied by the Claude Code auto mode classifier. "
                            "Reason: rebuilds state after a force push",
                        }
                    ],
                }
            ]
        },
    },
    {
        "type": "assistant",
        "timestamp": "2026-12-06T10:02:00Z",
        "message": {
            "content": [
                {
                    "type": "tool_use",
                    "id": "t3",
                    "name": "Read",
                    "input": {"file_path": "/x/spec.md"},
                }
            ]
        },
    },
    {
        "type": "user",
        "timestamp": "2026-12-06T10:02:01Z",
        "message": {
            "content": [
                {
                    "type": "tool_result",
                    "tool_use_id": "t3",
                    "content": "A denial reads 'Blocked by auto mode' in the log.",
                }
            ]
        },
    },
]


class ScanTest(unittest.TestCase):
    def test_counts_the_error_result_and_ignores_the_quotation(self) -> None:
        denials = pd.scan_records(FIXTURE)
        self.assertEqual(len(denials), 1)
        d = denials[0]
        self.assertEqual(d.tool, "review_diff.py")
        self.assertEqual(d.stamp, "2026-12-06T10:01:02")
        self.assertTrue(d.reason.startswith("Reason: rebuilds state"))
        self.assertEqual(d.preceded_by, "git push --force-with-lease origin eng-1")

    def test_window_excludes_records_outside_it(self) -> None:
        self.assertEqual(pd.scan_records(FIXTURE, since="2026-12-06T11:00:00"), [])
        self.assertEqual(pd.scan_records(FIXTURE, until="2026-12-06T10:01:00"), [])

    def test_scan_reads_a_transcript_file(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = pathlib.Path(tmp) / "s.jsonl"
            path.write_text(
                "\n".join(json.dumps(r) for r in FIXTURE) + "\nnot json\n",
                encoding="utf-8",
            )
            self.assertEqual([d.tool for d in pd.scan(path)], ["review_diff.py"])

    def test_phrase_list_pins_the_current_wording(self) -> None:
        self.assertIn("Blocked by auto mode", pd.DENIAL_PHRASES)
        self.assertIn(
            "denied by the Claude Code auto mode classifier", pd.DENIAL_PHRASES
        )

    def test_an_error_quoting_the_phrase_deep_in_its_output_is_not_one(self) -> None:
        output = "FAIL: test_x\n" + "x" * pd.PHRASE_WINDOW + " Blocked by auto mode"
        records = [
            FIXTURE[2],
            {
                "type": "user",
                "timestamp": "2026-12-06T10:01:02Z",
                "message": {
                    "content": [
                        {
                            "type": "tool_result",
                            "tool_use_id": "t2",
                            "is_error": True,
                            "content": output,
                        }
                    ]
                },
            },
        ]
        self.assertEqual(pd.scan_records(records), [])


class NamingTest(unittest.TestCase):
    def test_inline_code_is_keyed_by_its_interpreter(self) -> None:
        self.assertEqual(pd.bash_name("bash -c 'git show abc/`x`'"), "bash")
        self.assertEqual(pd.bash_name("python3 -c 'print(1)'"), "python3")
        self.assertEqual(pd.bash_name("python3 -m unittest -v"), "unittest")

    def test_launchers_and_versioned_interpreters(self) -> None:
        self.assertEqual(
            pd.bash_name("env python3 .claude/tools/review_diff.py"), "review_diff.py"
        )
        self.assertEqual(
            pd.bash_name("python3.12 x/wait_for_checks.py"), "wait_for_checks.py"
        )

    def test_tool_key_is_redacted_and_capped(self) -> None:
        key = pd.tool_key("Bash", {"command": "deadbeef1234 " + "y" * 99})
        self.assertTrue(key.startswith("<hash>"))
        self.assertLessEqual(len(key), pd.MAX_KEY)

    def test_bash_name(self) -> None:
        self.assertEqual(
            pd.bash_name("python3 .claude/tools/wait_for_checks.py --enqueue 9"),
            "wait_for_checks.py",
        )
        self.assertEqual(pd.bash_name("FOO=1 git status"), "git")
        self.assertEqual(pd.bash_name("python3 -u x/y.py"), "y.py")
        self.assertEqual(pd.bash_name(""), "Bash")

    def test_tool_key_for_non_bash(self) -> None:
        self.assertEqual(pd.tool_key("CronCreate", {}), "CronCreate")

    def test_redact_hashes_and_truncates(self) -> None:
        self.assertEqual(pd.redact("git show 1a2b3c4d5e6f:x"), "git show <hash>:x")
        self.assertEqual(len(pd.redact("a" * 200)), pd.MAX_TEXT)


def _denial(tool: str, day: str = "2026-12-06") -> pd.Denial:
    return pd.Denial(f"{day}T09:00:00", tool, "why", "git push")


class SectionTest(unittest.TestCase):
    def test_no_denial(self) -> None:
        lines, flags = pd.digest_section({"a": []})
        self.assertEqual(lines, ["No permission denial."])
        self.assertEqual(flags, [])

    def test_ranked_line_and_owed_probe(self) -> None:
        lines, flags = pd.digest_section(
            {
                "a": [_denial("git"), _denial("review_diff.py")],
                "b": [_denial("review_diff.py")],
            }
        )
        self.assertEqual(
            lines[0],
            "- 2026-12-06: 3 denial(s) over 2 session(s) — `review_diff.py` 2, "
            "`git` 1; attended probe owed (review_diff.py): hand it to the "
            "curator",
        )
        self.assertEqual(len(flags), 1)
        self.assertIn("--denials-full", lines[-1])

    def test_a_resumed_copy_of_a_denial_counts_once(self) -> None:
        d = pd.Denial("2026-12-06T09:00:00", "git", "why", "x", use_id="t9")
        lines, _ = pd.digest_section({"a": [d], "b": [d]})
        self.assertTrue(lines[0].startswith("- 2026-12-06: 1 denial(s) over 1"))

    def test_no_probe_for_unrelated_tools(self) -> None:
        lines, flags = pd.digest_section({"a": [_denial("CronCreate")]})
        self.assertNotIn("probe", lines[0])
        self.assertEqual(flags, [])

    def test_one_line_per_day(self) -> None:
        lines, _ = pd.digest_section(
            {"a": [_denial("git", "2026-12-05"), _denial("git", "2026-12-06")]}
        )
        self.assertTrue(lines[0].startswith("- 2026-12-05"))
        self.assertTrue(lines[1].startswith("- 2026-12-06"))

    def test_full_adds_session_rows(self) -> None:
        lines, _ = pd.digest_section(
            {"abc": [_denial("wait_for_checks.py")]},
            label=lambda s: f"ENG-1 ({s})",
            full=True,
        )
        self.assertIn(
            "| ENG-1 (abc) | 2026-12-06T09:00:00 | `wait_for_checks.py` | why | "
            "`git push` |",
            lines,
        )


if __name__ == "__main__":
    unittest.main()
