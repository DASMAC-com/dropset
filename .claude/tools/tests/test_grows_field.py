"""Stdlib ``unittest`` tests for the ``**Grows**:`` field's one shape.

Run via ``make tools-tests`` (discovery puts ``.claude/tools`` on the path).
"""

from __future__ import annotations

import io
import os
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout

import grows_field as gf

BODY = """\
# Part 1 — X

Prose.

```md
**Grows**: <dir>/<file> +~<bytes>
```

**Grows**: .claude/skills/schedule/SKILL.md +~200, ./CLAUDE.md +~1,200
- **Grows**: `docs/conventions/linear-filing.md` +~50, ./CLAUDE.md +~30
"""


class ParseTests(unittest.TestCase):
    def test_entries_sum_per_path_and_commas_are_thousands(self):
        self.assertEqual(
            gf.parse_value(" a/b.md +~1,200, c/d.md +~5, a/b.md +~10"),
            {"a/b.md": 1210, "c/d.md": 5},
        )

    def test_a_bare_name_ext_is_refused_for_the_write_mangle_rule(self):
        with self.assertRaisesRegex(gf.GrowsError, r"\./CLAUDE\.md"):
            gf.parse_value(" CLAUDE.md +~100")

    def test_a_malformed_value_is_refused(self):
        for value in (
            " a/b.md",
            " a/b.md +100",
            " a/b.md +~1.2k",
            " ",
            " a/b +~1 c/d +~2",
        ):
            with self.subTest(value=value), self.assertRaises(gf.GrowsError):
                gf.parse_value(value)


class ExtractTests(unittest.TestCase):
    def test_every_line_outside_a_fence_is_lifted_and_summed(self):
        body, totals, raw = gf.extract(BODY)
        self.assertEqual(
            totals,
            {
                ".claude/skills/schedule/SKILL.md": 200,
                "./CLAUDE.md": 1230,
                "docs/conventions/linear-filing.md": 50,
            },
        )
        self.assertEqual(len(raw), 2)
        self.assertIn("**Grows**: <dir>/<file> +~<bytes>", body)  # fenced, kept
        self.assertNotIn("+~1,200", body)
        self.assertTrue(body.endswith("```"))

    def test_a_body_with_no_line_is_unchanged_and_renders_nothing(self):
        body, totals, raw = gf.extract("# T\n\ntext\n")
        self.assertEqual((body, totals, raw), ("# T\n\ntext", {}, []))
        self.assertEqual(gf.render(totals), "")

    def test_render_round_trips_through_parse(self):
        totals = gf.check(BODY)
        line = gf.render(totals)
        self.assertEqual(
            line,
            "**Grows**: .claude/skills/schedule/SKILL.md +~200, ./CLAUDE.md +~1230, "
            "docs/conventions/linear-filing.md +~50",
        )
        self.assertEqual(gf.check(line), totals)


class CliTests(unittest.TestCase):
    def _run(self, text):
        fd, path = tempfile.mkstemp(suffix=".md")
        self.addCleanup(os.remove, path)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = gf.run(["check", "--file", path])
        return code, out.getvalue(), err.getvalue()

    def test_check_prints_the_summed_line(self):
        code, out, _ = self._run(BODY)
        self.assertEqual(code, 0)
        self.assertIn("./CLAUDE.md +~1230", out)

    def test_check_refuses_a_malformed_line(self):
        code, _, err = self._run("**Grows**: SKILL.md +~5\n")
        self.assertEqual(code, 1)
        self.assertIn("no directory", err)


if __name__ == "__main__":
    unittest.main()
