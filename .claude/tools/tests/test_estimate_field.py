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


def part(n: int, tests: int, key: str) -> str:
    return (
        f"**Fingerprint**: dom:{key}\n"
        f"**Part estimate**: ~{n} changed lines, ~{tests} in tests\n"
    )


class CheckPartsTests(unittest.TestCase):
    def test_one_part_needs_no_part_line(self):
        self.assertIsNone(ef.check_parts("**Fingerprint**: a:b\n"))

    def test_a_summed_multi_part_body_passes(self):
        body = (
            part(200, 80, "a")
            + part(100, 30, "b")
            + "**Estimate**: ~300 changed lines\n"
        )
        self.assertIsNone(ef.check_parts(body))

    def test_a_part_without_its_line_is_refused(self):
        body = (
            part(200, 80, "a")
            + "**Fingerprint**: dom:b\n**Estimate**: ~200 changed lines\n"
        )
        self.assertIn("2 parts but 1", ef.check_parts(body))

    def test_a_wrong_sum_names_the_right_line(self):
        body = (
            part(200, 80, "a")
            + part(100, 30, "b")
            + "**Estimate**: ~250 changed lines\n"
        )
        self.assertIn("~300 changed lines", ef.check_parts(body))

    def test_a_missing_estimate_line_is_refused(self):
        self.assertIn(
            "sum to 300", ef.check_parts(part(200, 80, "a") + part(100, 30, "b"))
        )

    def test_a_fenced_fingerprint_is_not_a_part(self):
        body = "```\n**Fingerprint**: a:x\n**Fingerprint**: a:y\n```\n"
        self.assertIsNone(ef.check_parts(body))

    def test_a_malformed_size_is_not_a_part_line(self):
        body = part(10, 5, "a") + "**Fingerprint**: dom:b\n"
        body += "**Part estimate**: ~, changed lines, ~1 in tests\n"
        self.assertIn("2 parts but 1", ef.check_parts(body))

    def test_tests_cannot_exceed_the_part(self):
        body = (
            part(50, 80, "a")
            + part(100, 30, "b")
            + "**Estimate**: ~150 changed lines\n"
        )
        self.assertIn("tests share", ef.check_parts(body))


class RenderTests(unittest.TestCase):
    def test_renders_the_escaped_form(self):
        self.assertEqual(ef.render(250), "**Estimate**: \\~250 changed lines")

    def test_none_renders_nothing(self):
        self.assertEqual(ef.render(None), "")


if __name__ == "__main__":
    unittest.main()
