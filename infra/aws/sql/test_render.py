"""Tests for infra/aws/sql/render.py (`make tools-tests-infra`, whose
`unittest discover -s infra/aws/sql` puts this directory on the path)."""

import contextlib
import io
import pathlib
import tempfile
import unittest

import render

PAD = " " * 10
TEMPLATE = f"""Resources:
  Role:
    Properties:
      CodeDigest: '{"0" * 32}'
  Function:
    Properties:
      Code:
        ZipFile: |
{PAD}STATEMENTS = (
{PAD}{render.BEGIN}
{PAD}{render.END}
{PAD})
      Handler: 'index.handler'
"""

SQL = """-- Bounds a deploy waits on.
SET LOCAL lock_timeout = '10s';

-- noqa: disable=PRS
DO $$
BEGIN
  PERFORM 1;
END
$$;
-- noqa: enable=PRS
"""


class SplitSqlTest(unittest.TestCase):
    def test_comments_statements_and_lint_directives(self):
        items = render.split_sql(SQL, "x.sql")
        self.assertEqual(
            items,
            [
                ("comment", "Bounds a deploy waits on."),
                ("sql", "SET LOCAL lock_timeout = '10s'"),
                ("sql", "DO $$\nBEGIN\nPERFORM 1;\nEND\n$$"),
            ],
        )

    def test_a_semicolon_inside_a_dollar_body_does_not_split(self):
        items = render.split_sql("SELECT $$\na;\n$$;\nSELECT 2;\n", "x.sql")
        self.assertEqual(
            [value for _, value in items], ["SELECT $$\na;\n$$", "SELECT 2"]
        )

    def test_an_unterminated_statement_is_an_error(self):
        with self.assertRaisesRegex(render.RenderError, "no closing ';'"):
            render.split_sql("SELECT 1\n", "x.sql")

    def test_a_noqa_line_inside_a_dollar_body_is_kept(self):
        items = render.split_sql("DO $$\n-- noqa: x\n$$;\n", "x.sql")
        self.assertEqual(items, [("sql", "DO $$\n-- noqa: x\n$$")])

    def test_shapes_the_cut_cannot_handle_are_refused(self):
        cases = {
            "GRANT a TO b; -- why\nGRANT c TO d;\n": "comment inside",
            "GRANT a\n-- why;\nTO b;\n": "comment inside",
            "GRANT a TO b /* x */;\n": "comment inside",
            "SELECT 1; SELECT 2;\n": "before the line's end",
            "SELECT 'a\nb';\n": "spans lines",
            "DO $$\nBEGIN\nEND\n$$; -- why\nSELECT 1;\n": "comment inside",
            "DO $$\nBEGIN\nEND\n$$; SELECT 1;\n": "before the line's end",
            "DO $$ BEGIN END $$; SELECT 1;\n": "before the line's end",
        }
        for sql, message in cases.items():
            with (
                self.subTest(sql=sql),
                self.assertRaisesRegex(render.RenderError, message),
            ):
                render.split_sql(sql, "x.sql")

    def test_a_file_with_no_statement_is_an_error(self):
        with self.assertRaisesRegex(render.RenderError, "no statement"):
            render.split_sql("-- only a comment\n", "x.sql")


class LiteralTest(unittest.TestCase):
    def test_a_short_statement_is_one_line(self):
        self.assertEqual(render.literal("SELECT 1", 10, "x"), ["'SELECT 1',"])
        self.assertEqual(render.literal("SET x = 'y'", 10, "x"), ["\"SET x = 'y'\","])

    def test_a_long_or_multi_line_statement_is_triple_quoted(self):
        long = "SELECT " + "a" * 62
        self.assertEqual(render.literal(long, 10, "x"), ['"""', long, '""",'])
        self.assertEqual(render.literal("A\nB", 10, "x"), ['"""', "A", "B", '""",'])

    def test_a_line_past_the_template_cap_is_an_error(self):
        with self.assertRaisesRegex(render.RenderError, "70 columns"):
            render.literal("A\n" + "b" * 71, 10, "x")

    def test_a_backslash_or_triple_quote_is_an_error(self):
        for sql in ("SELECT '\\n'", 'SELECT """'):
            with (
                self.subTest(sql=sql),
                self.assertRaisesRegex(render.RenderError, "backslash"),
            ):
                render.literal(sql, 10, "x")

    def test_both_quotes_fall_through_to_a_block(self):
        sql = "SELECT 'a' AS \"b\""
        self.assertEqual(render.literal(sql, 10, "x"), ['"""', sql, '""",'])

    def test_comments_reflow_under_the_cap(self):
        lines = render.comment(["word " * 30], 10)
        self.assertGreater(len(lines), 1)
        self.assertTrue(all(len(line) <= 70 for line in lines))
        self.assertTrue(all(line.startswith("# ") for line in lines))


class RenderTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = pathlib.Path(self.tmp.name)
        (self.root / "sql").mkdir()
        (self.root / "sql" / "10-a.sql").write_text(SQL)
        (self.root / "t.yml").write_text(TEMPLATE)
        self.stacks = (render.Stack("t.yml", "sql"),)

    def tearDown(self):
        self.tmp.cleanup()

    def run_main(self, command: str) -> tuple[int, str]:
        err = io.StringIO()
        with contextlib.redirect_stderr(err), contextlib.redirect_stdout(io.StringIO()):
            code = render.main([command], self.root, self.stacks)
        return code, err.getvalue()

    def test_render_fills_the_region_and_check_then_passes(self):
        self.assertEqual(self.run_main("check")[0], 1)
        self.assertEqual(self.run_main("render")[0], 0)
        text = (self.root / "t.yml").read_text()
        self.assertIn(f"{PAD}# 10-a.sql\n", text)
        self.assertIn(f"{PAD}\"SET LOCAL lock_timeout = '10s'\",\n", text)
        self.assertNotIn("noqa", text)
        self.assertNotIn("0" * 32, text)
        self.assertEqual(self.run_main("check"), (0, ""))

    def test_an_edited_sql_file_fails_check_and_moves_the_digest(self):
        self.run_main("render")
        before = (self.root / "t.yml").read_text()
        (self.root / "sql" / "20-b.sql").write_text("SELECT 2;\n")
        code, err = self.run_main("check")
        self.assertEqual(code, 1)
        self.assertIn("stale", err)
        self.run_main("render")
        after = (self.root / "t.yml").read_text()
        digest = [line for line in after.splitlines() if "CodeDigest" in line]
        self.assertNotIn(digest[0], before)

    def test_a_misnamed_file_is_an_error(self):
        (self.root / "sql" / "a.sql").write_text("SELECT 1;\n")
        code, err = self.run_main("check")
        self.assertEqual(code, 2)
        self.assertIn("NN-<name>.sql", err)

    def test_a_missing_or_swapped_marker_is_an_error(self):
        swapped = (
            TEMPLATE.replace(render.BEGIN, "@")
            .replace(render.END, render.BEGIN)
            .replace("@", render.END)
        )
        for text in (
            TEMPLATE.replace(render.END, "x"),
            TEMPLATE.replace(render.END, render.BEGIN),
            swapped,
        ):
            with self.subTest(text=text):
                (self.root / "t.yml").write_text(text)
                code, err = self.run_main("render")
                self.assertEqual(code, 2)
                self.assertIn("one BEGIN then one END", err)

    def test_a_comment_reading_as_a_marker_is_an_error(self):
        (self.root / "sql" / "20-b.sql").write_text("-- END GENERATED\nSELECT 2;\n")
        code, err = self.run_main("render")
        self.assertEqual(code, 2)
        self.assertIn("reads as a marker", err)

    def test_hash_is_printed_and_written_in_place_of_its_mark(self):
        (self.root / "sql" / "20-b.sql").write_text("SELECT\n'__SQL_HASH__'\nAS h;\n")
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(render.main(["hash"], self.root, self.stacks), 0)
        digest = out.getvalue().strip()
        self.assertEqual(digest, render.sql_hash(self.stacks[0], self.root))
        self.assertRegex(digest, r"^[0-9a-f]{64}$")
        self.assertEqual(self.run_main("render"), (0, ""))
        text = (self.root / "t.yml").read_text()
        self.assertIn(f"{PAD}'{digest}'\n", text)
        self.assertNotIn(render.HASH_MARK, text)
        # Any edit to a file moves the hash.
        (self.root / "sql" / "10-a.sql").write_text(SQL + "\n")
        self.assertNotEqual(render.sql_hash(self.stacks[0], self.root), digest)

    def test_render_on_a_current_template_writes_nothing(self):
        self.run_main("render")
        path = self.root / "t.yml"
        before = path.stat().st_mtime_ns
        self.assertEqual(self.run_main("render"), (0, ""))
        self.assertEqual(path.stat().st_mtime_ns, before)


class CommittedTemplateTest(unittest.TestCase):
    def test_every_stack_is_rendered(self):
        for stack in render.STACKS:
            text = (render.ROOT / stack.template).read_text()
            self.assertEqual(render.rendered(text, stack), text, stack.template)


if __name__ == "__main__":
    unittest.main()
