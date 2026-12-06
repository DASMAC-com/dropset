"""Tests for line_width.py — the morning reports' column cap."""

from __future__ import annotations

import unittest

from line_width import WIDTH, fit, fit_all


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

    def test_an_unbreakable_word_is_broken_at_the_cap(self):
        out = fit("  " + "p" * 250)
        self.assertTrue(all(len(o) <= WIDTH for o in out))
        self.assertEqual("".join(o.strip() for o in out), "p" * 250)

    def test_fit_all_keeps_order_and_blank_lines(self):
        self.assertEqual(fit_all(["a", "", "b"]), ["a", "", "b"])


if __name__ == "__main__":
    unittest.main()
