"""Tests for scratch_writes: a write instruction naming a temp root or the
client's scratchpad fails; a mention of one passes."""

import io
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

from scratch_writes import ESCAPE, findings, run

# Each line once shipped in a skill or convention doc, before the
# `<scratch>` rule replaced it.
PLANTED = [
    "  commit, check out or stash anything there. Scratch files go under\n"
    "  `/private/tmp` — never a scratch worktree.",
    "(`memory_audit.py <memory-dir> --json`, its output\n"
    "written with the Write tool to the session scratchpad) and spawn",
    "python3 .claude/tools/merge_tasks.py fetch --survivor 615 \\\n"
    "  --out /tmp/merge-tasks.json 615 622",
    "  --out /tmp/merge-body.md --ops-out=/tmp/merge-ops.json",
    "tool. Write it to the scratchpad once per run, never by reading this",
    "python3 .claude/tools/lens_preamble.py --out <scratchpad>/brief.md",
    "  `git commit -F /tmp/<f>.txt` — so only a stable path rides",
    "  - **Park the full series in a scratchpad file** and slice it.",
    # A negation elsewhere in the clause, or in the previous bullet, does
    # not govern the write (the review's hand-traced misses).
    "- never edit the base\n- write the ops file to /tmp/ops.json",
    "If the file is not there, save it to /tmp/x.md",
    "Pass no `--store`: the snapshot then lands in /tmp/snap",
    # A file name between the verb and the preposition.
    "Write `merge-ops.json` to `/tmp` first.",
]

# Mentions, and the rule itself, which must pass.
CLEAN = [
    "Per-TTY state and pid files live under `/tmp/iterm-color-<tty>` and",
    "empty when `ITERM_SESSION_ID` was unset). Closing a parked tab runs\n"
    "nothing, so its state file and `.parked` stay in `/tmp` while macOS",
    "Follow the log with `tail -f /tmp/x.log` while it runs.",
    "It reads the same `/tmp/iterm-color-<tty>` state the hooks write,",
    "git-ignored and survives an overnight resume. Never write a working\n"
    "file to a temp root, the client's scratchpad or a fixed shared name.",
    "1. **`scratchpad`** — the directory name immediately above\n"
    "   `scratchpad` in your scratchpad path, a bare UUID.",
    "python3 .claude/tools/lens_preamble.py --out <scratch>/brief.md",
    "  `/tmp/review-diff.txt` once cost an entire 6-agent pass reviewing",
    f"  --out /tmp/quoted.json  <!-- {ESCAPE} -->",
    f"Once, a skill said to write the body\nto `/tmp/b.md`. <!-- {ESCAPE} -->",
]


class FindingsTests(unittest.TestCase):
    def test_every_planted_instruction_fails(self):
        for text in PLANTED:
            with self.subTest(text=text):
                self.assertTrue(findings(text), text)

    def test_a_mention_passes(self):
        for text in CLEAN:
            with self.subTest(text=text):
                self.assertEqual(findings(text), [], text)

    def test_the_line_is_the_one_holding_the_match(self):
        text = "intro\n\nmore\n  --out /tmp/x.json\n"
        self.assertEqual([line for line, _ in findings(text)], [4])


class RunTests(unittest.TestCase):
    def test_it_fails_a_planted_file_and_passes_a_clean_one(self):
        with tempfile.TemporaryDirectory() as tmp:
            bad = Path(tmp) / "bad.md"
            bad.write_text("Write the ops file to `/tmp/ops.json` first.\n")
            good = Path(tmp) / "good.md"
            good.write_text("Write the ops file to `<scratch>/ops.json`.\n")
            out, err = io.StringIO(), io.StringIO()
            with redirect_stdout(out), redirect_stderr(err):
                self.assertEqual(run([str(bad), str(good)]), 1)
            self.assertIn("bad.md:1:", out.getvalue())
            self.assertNotIn("good.md", out.getvalue())
            with redirect_stdout(io.StringIO()):
                self.assertEqual(run([str(good)]), 0)


if __name__ == "__main__":
    unittest.main()
