"""Tests for line_width.py — the morning reports' column cap."""

from __future__ import annotations

import unittest

from line_width import WIDTH, fit, fit_all, over


class FitTest(unittest.TestCase):
    def test_a_short_line_is_untouched(self):
        self.assertEqual(fit("  short  aligned   cells"), ["  short  aligned   cells"])

    def test_a_long_line_keeps_its_indent_and_continues_two_deeper(self):
        line = "    - " + "word " * 40
        out = fit(line.rstrip())
        self.assertGreater(len(out), 1)
        self.assertTrue(out[0].startswith("    - word"))
        self.assertTrue(all(o.startswith("      word") for o in out[1:]))
        self.assertTrue(all(len(o) <= WIDTH for o in out))
        self.assertEqual(" ".join(o.strip() for o in out), line.strip())

    def test_a_word_too_long_for_the_room_is_never_cut(self):
        path = "/Users/x/Library/Caches/" + "p" * 120
        out = fit(f"  see {path} first")
        # The path keeps one line whole: the cap's one exception.
        self.assertEqual(out, ["  see", f"    {path}", "    first"])
        self.assertEqual(" ".join(o.strip() for o in out), f"see {path} first")
        self.assertFalse(any(over(o) for o in out))
        self.assertTrue(over("  two words " + "w" * 100))

    def test_a_command_continues_with_a_backslash_and_keeps_its_path(self):
        path = "~/Library/Caches/" + "b" * 95 + "/org.sparkle-project.Sparkle"
        out = fit(f"    rm -rf {path}", command=True)
        self.assertEqual(out, ["    rm -rf \\", f"      {path}"])
        # Pasted, the lines are the one command.
        joined = " ".join(o.removesuffix(" \\").strip() for o in out)
        self.assertEqual(joined, f"rm -rf {path}")
        words = "    " + " ".join(["word"] * 40)
        wrapped = fit(words, command=True)
        self.assertTrue(all(len(o) <= WIDTH for o in wrapped))
        self.assertTrue(all(o.endswith(" \\") for o in wrapped[:-1]))
        self.assertFalse(wrapped[-1].endswith("\\"))

    def test_fit_all_keeps_order_and_blank_lines(self):
        self.assertEqual(fit_all(["a", "", "b"]), ["a", "", "b"])


if __name__ == "__main__":
    unittest.main()
