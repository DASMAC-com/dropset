from __future__ import annotations

import unittest

import estimate_field as ef


class ExtractTests(unittest.TestCase):
    def test_sums_every_line_and_strips_them(self):
        body = (
            "x\n\n**Estimate**: \\~40 changed lines\n\ny\n"
            "**Estimate**: ~1,200 changed lines\n"
        )
        stripped, total, raw = ef.extract(body)
        self.assertEqual(total, 1240)
        self.assertEqual(len(raw), 2)
        self.assertNotIn("Estimate", stripped)
        self.assertIn("y", stripped)

    def test_no_line_is_none(self):
        self.assertEqual(ef.extract("just prose\n")[1], None)

    def test_a_fenced_line_stays_and_is_not_summed(self):
        body = "```\n**Estimate**: ~5 changed lines\n```\n"
        stripped, total, _ = ef.extract(body)
        self.assertIsNone(total)
        self.assertIn("**Estimate**", stripped)

    def test_a_malformed_line_stays(self):
        stripped, total, _ = ef.extract("**Estimate**: about 5\n")
        self.assertIsNone(total)
        self.assertIn("about 5", stripped)


class RenderTests(unittest.TestCase):
    def test_renders_the_escaped_form(self):
        self.assertEqual(ef.render(250), "**Estimate**: \\~250 changed lines")

    def test_none_renders_nothing(self):
        self.assertEqual(ef.render(None), "")


if __name__ == "__main__":
    unittest.main()
