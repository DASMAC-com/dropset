#!/usr/bin/env python3
"""Unit tests for ``convention_refs.py`` (stdlib ``unittest``; no pytest).

The properties that matter are the two the prose version did not settle and
that a heading-only implementation gets wrong: a citation may target a **bold
paragraph** rather than a section, and a citation inside a fenced example is
documenting the form rather than making a claim.
"""

from __future__ import annotations

import io
import json
import shutil
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

import convention_refs as cr


class Normalize(unittest.TestCase):
    def test_it_folds_emphasis_backticks_case_and_trailing_punctuation(self):
        """Citations quote loosely, so comparing raw strings would report drift
        that is only transcription."""
        for raw in (
            "The Levers",
            "**the levers**",
            "`the levers`",
            "the levers.",
            "  the   levers  ",
            "the levers —",
        ):
            with self.subTest(raw=raw):
                self.assertEqual(cr.normalize(raw), "the levers")


class Anchors(unittest.TestCase):
    def test_headings_and_bold_spans_both_count(self):
        """Heading-only matching reports false drift — the live instance was
        `"Relations and state belong in the CREATING call"`, a bold lead-in
        rather than a section."""
        found = cr.anchors(
            "# Top\n\n## Sub section\n\n**Relations and state belong in the "
            "CREATING call** — text follows.\n"
        )
        self.assertIn("top", found)
        self.assertIn("sub section", found)
        self.assertIn("relations and state belong in the creating call", found)

    def test_a_fenced_heading_is_not_an_anchor(self):
        """A doc that quotes a heading in an example is not defining one, and
        counting it would let a real dangling citation resolve against a
        sample."""
        found = cr.anchors("# Real\n\n```md\n# Quoted\n```\n")
        self.assertIn("real", found)
        self.assertNotIn("quoted", found)


class Citations(unittest.TestCase):
    def test_both_arrow_spellings_and_both_path_forms(self):
        text = (
            'See `CLAUDE.md` → "Context economy" and\n'
            '`docs/conventions/context-economy.md` -> "The levers" and\n'
            '`context-economy.md` → "The levers" again.\n'
        )
        got = cr.citations(text)
        self.assertEqual(len(got), 3)
        self.assertIn(("CLAUDE.md", "Context economy"), got)
        self.assertIn(("context-economy.md", "The levers"), got)

    def test_a_fenced_citation_is_ignored(self):
        """A skill showing the citation FORM in a worked example is not making
        a claim that has to resolve."""
        text = '```md\nSee `CLAUDE.md` → "Nonexistent section"\n```\n'
        self.assertEqual(cr.citations(text), [])

    def test_prose_without_a_citation_yields_nothing(self):
        self.assertEqual(cr.citations("just prose about CLAUDE.md\n"), [])


class _Fixture:
    """The embedded tree, with no test methods of its own.

    Deliberately NOT a ``TestCase``. It used to be, and ``Cli`` subclassed it —
    which silently re-ran all eight scan tests a second time under the CLI
    class's name, inflating the count while adding no coverage. A fixture that
    holds no tests cannot do that.
    """

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.repo = Path(self._tmp.name)
        (self.repo / ".claude" / "skills" / "demo").mkdir(parents=True)
        (self.repo / "docs" / "conventions").mkdir(parents=True)
        (self.repo / "docs" / "conventions" / "thing.md").write_text(
            "# Thing\n\n## A real section\n\n**A bold lead-in that is cited**"
            " — and prose.\n",
            encoding="utf-8",
        )
        (self.repo / "CLAUDE.md").write_text(
            "# Project\n\n## Context economy\n\ntext\n", encoding="utf-8"
        )

    def _skill(self, body):
        (self.repo / ".claude" / "skills" / "demo" / "SKILL.md").write_text(
            body, encoding="utf-8"
        )


class ScanFixture(_Fixture, unittest.TestCase):
    """Behavior of `scan` against the embedded tree."""

    def test_a_resolving_citation_is_clean(self):
        self._skill('See `docs/conventions/thing.md` → "A real section".\n')
        result = cr.scan(self.repo)
        self.assertEqual(result["dangling"], [])
        self.assertEqual(result["checked"], 1)

    def test_a_bold_anchor_resolves(self):
        self._skill('See `thing.md` → "A bold lead-in that is cited".\n')
        self.assertEqual(cr.scan(self.repo)["dangling"], [])

    def test_a_moved_anchor_is_reported(self):
        """The defect the tool exists for: the doc was renamed and the citer
        was not."""
        self._skill('See `thing.md` → "A section that moved".\n')
        result = cr.scan(self.repo)
        self.assertEqual(result["count"], 1)
        self.assertEqual(result["dangling"][0]["kind"], "missing-anchor")
        self.assertEqual(result["dangling"][0]["anchor"], "A section that moved")

    def test_a_missing_target_file_is_reported_distinctly(self):
        """A renamed doc and a renamed section need different fixes, so they
        get different kinds."""
        self._skill('See `docs/conventions/gone.md` → "Anything".\n')
        result = cr.scan(self.repo)
        self.assertEqual(result["dangling"][0]["kind"], "missing-file")

    def test_a_bare_doc_name_resolves_against_the_conventions_dir(self):
        self._skill('See `thing.md` → "A real section".\n')
        self.assertEqual(cr.scan(self.repo)["dangling"], [])

    def test_a_bare_name_resolves_beside_the_citer_first(self):
        """A skill cites its own ``history.md`` ledger by bare name, and the
        ledger's bold entry titles are the anchors."""
        (self.repo / ".claude" / "skills" / "demo" / "history.md").write_text(
            "# Ledger\n\n- **A measured incident.** Figures.\n", encoding="utf-8"
        )
        self._skill('See `history.md` → "A measured incident".\n')
        self.assertEqual(cr.scan(self.repo)["dangling"], [])
        self._skill('See `history.md` → "An entry nobody wrote".\n')
        result = cr.scan(self.repo)
        self.assertEqual(result["dangling"][0]["kind"], "missing-anchor")

    def test_an_abbreviated_citation_still_resolves(self):
        """Citations routinely shorten a long heading; demanding the whole
        thing would report drift that is only abbreviation."""
        self._skill('See `thing.md` → "real section".\n')
        self.assertEqual(cr.scan(self.repo)["dangling"], [])

    def test_claude_md_is_both_a_citer_and_a_target(self):
        self._skill('See `CLAUDE.md` → "Context economy".\n')
        self.assertEqual(cr.scan(self.repo)["dangling"], [])

    def test_the_citer_is_named_so_the_fix_is_locatable(self):
        self._skill('See `thing.md` → "nope".\n')
        result = cr.scan(self.repo)
        self.assertEqual(result["dangling"][0]["citer"], ".claude/skills/demo/SKILL.md")

    def test_a_citation_wrapped_across_two_lines_is_checked(self):
        """MD013's 80 columns put the path and arrow on one line and the anchor
        on the next, and per-line matching could not see it. The live tree
        carried 14 such citations in its highest-traffic skills — 61% of the
        real population invisible — so the tool's own count was the evidence
        that looked healthiest.
        """
        self._skill('See `docs/conventions/thing.md` →\n"A real section".\n')
        result = cr.scan(self.repo)
        self.assertEqual(result["checked"], 1)
        self.assertEqual(result["dangling"], [])

    def test_a_wrapped_citation_that_dangles_is_still_reported(self):
        """The point is coverage, not silence: a wrapped citation must be able
        to FAIL, or the fix only moved the blind spot.
        """
        self._skill('See `docs/conventions/thing.md` →\n"A section that moved".\n')
        result = cr.scan(self.repo)
        self.assertEqual(result["checked"], 1)
        self.assertEqual(result["dangling"][0]["kind"], "missing-anchor")

    def test_a_bold_anchor_wrapped_across_lines_resolves(self):
        """The mirror of the same defect, on the other side of the comparison.
        Fixing only the citation half reported two anchors as missing that
        existed perfectly well as multi-line bold spans.
        """
        (self.repo / "docs" / "conventions" / "wrapped.md").write_text(
            "# Wrapped\n\n- **An anchor whose bold span runs past the\n"
            "  eightieth column.** Then prose.\n",
            encoding="utf-8",
        )
        self._skill('See `wrapped.md` → "An anchor whose bold span runs past".\n')
        result = cr.scan(self.repo)
        self.assertEqual(result["dangling"], [])

    def test_a_stray_emphasis_marker_cannot_desync_the_next_paragraph(self):
        """Why matching is per PARAGRAPH and not per document. Bold pairing is
        positional, so one unpaired `**` shifts every pairing after it —
        whole-document DOTALL turned 2 unresolved citations into 5, all false,
        by mispairing spans hundreds of lines away. Per line that damage is
        contained to a line; per paragraph, to a paragraph.
        """
        (self.repo / "docs" / "conventions" / "stray.md").write_text(
            "# Stray\n\nA paragraph with one ** unpaired marker.\n\n"
            "- **A clean anchor after the stray.** Prose.\n",
            encoding="utf-8",
        )
        self._skill('See `stray.md` → "A clean anchor after the stray".\n')
        result = cr.scan(self.repo)
        self.assertEqual(result["dangling"], [])

    def test_an_anchor_that_normalizes_away_is_refused_not_resolved(self):
        """`normalize` strips emphasis, backticks and trailing punctuation, so
        `→ "."` reaches the comparison empty — and `"" in candidate` is always
        true, resolving against every target that has any anchor at all. The
        literal vacuous pass.
        """
        self._skill('See `thing.md` → ".".\n')
        result = cr.scan(self.repo)
        self.assertEqual(result["checked"], 1)
        self.assertEqual(result["dangling"][0]["kind"], "empty-anchor")

    def test_a_citation_inside_a_fence_is_still_ignored(self):
        """Paragraph-scoping must not lose the fence rule: a worked example
        documents the form and is not a claim that has to resolve.
        """
        self._skill(
            'Example:\n\n```\nSee `thing.md` → "Not a real anchor".\n```\n',
        )
        result = cr.scan(self.repo)
        self.assertEqual(result["checked"], 0)


class CodeCiterForms(unittest.TestCase):
    """The forms a tool docstring and a Makefile comment write a citation in."""

    def test_a_double_backtick_path_is_a_citation(self):
        got = cr.citations('See ``CLAUDE.md`` → "Context economy".\n', comments=True)
        self.assertEqual(got, [("CLAUDE.md", "Context economy")])

    def test_a_bare_path_is_a_citation(self):
        got = cr.citations(
            '# docs/conventions/thing.md → "A real section".\n', comments=True
        )
        self.assertEqual(got, [("docs/conventions/thing.md", "A real section")])

    def test_unbalanced_backticks_are_not_a_citation(self):
        """One backtick opening and two closing is no house form, and taking
        it would let a stray code span start a citation."""
        self.assertEqual(cr.citations('`CLAUDE.md`` → "Context economy"\n'), [])

    def test_two_opening_backticks_and_one_closing_are_not_a_citation(self):
        """The mirror case: without the lookbehind the engine retries one
        character in and takes the inner backtick as a one-backtick open."""
        self.assertEqual(cr.citations('``CLAUDE.md` → "Context economy"\n'), [])

    def test_an_attribute_doc_comment_is_folded(self):
        got = cr.citations(
            '#: see ``CLAUDE.md`` → "Context\n#: economy".\n', comments=True
        )
        self.assertEqual(cr.normalize(got[0][1]), "context economy")

    def test_a_comment_citation_wrapped_across_lines_joins(self):
        """Without folding the `#` away, the anchor's second half carries the
        next line's marker and a resolving citation reads as dangling."""
        got = cr.citations(
            '# see docs/conventions/thing.md → "A real\n#   section".\n',
            comments=True,
        )
        self.assertEqual(cr.normalize(got[0][1]), "a real section")

    def test_an_empty_comment_line_breaks_the_paragraph(self):
        got = cr.citations(
            '# see `CLAUDE.md` →\n#\n# "Context economy".\n', comments=True
        )
        self.assertEqual(got, [])


class CodeCiterScan(_Fixture, unittest.TestCase):
    """A tool docstring and a Makefile comment are scanned like a skill."""

    def _tool(self, body):
        (self.repo / ".claude" / "tools").mkdir(parents=True, exist_ok=True)
        (self.repo / ".claude" / "tools" / "demo.py").write_text(body, encoding="utf-8")

    def _makefile(self, body):
        (self.repo / "Makefile").write_text(body, encoding="utf-8")

    def test_a_resolving_docstring_citation_passes(self):
        self._tool(
            '"""Demo.\n\nPer ``docs/conventions/thing.md`` → "A real\nsection".\n"""\n'
        )
        result = cr.scan(self.repo)
        self.assertEqual(result["checked"], 1)
        self.assertEqual(result["dangling"], [])

    def test_a_dangling_docstring_citation_fails(self):
        """The live instance: a doc split moved a section into a sibling file
        and the quiet-runner tool's docstring kept citing the parent."""
        self._tool('"""Demo.\n\nPer ``thing.md`` → "A section that moved".\n"""\n')
        result = cr.scan(self.repo)
        self.assertEqual(result["count"], 1)
        self.assertEqual(result["dangling"][0]["citer"], ".claude/tools/demo.py")
        self.assertEqual(result["dangling"][0]["kind"], "missing-anchor")

    def test_a_resolving_makefile_comment_passes(self):
        self._makefile(
            "# Lanes are keyed per checkout (docs/conventions/thing.md →\n"
            '# "A real section").\nall:\n\t@true\n'
        )
        result = cr.scan(self.repo)
        self.assertEqual(result["checked"], 1)
        self.assertEqual(result["dangling"], [])

    def test_a_dangling_makefile_comment_fails(self):
        self._makefile(
            '# See `docs/conventions/thing.md` -> "A section that\n# moved".\n'
        )
        result = cr.scan(self.repo)
        self.assertEqual(result["count"], 1)
        self.assertEqual(result["dangling"][0]["citer"], "Makefile")
        self.assertEqual(result["dangling"][0]["kind"], "missing-anchor")

    def test_shell_crate_and_runbook_comments_are_scanned(self):
        """A section rename strands these comments as silently as a tool's."""
        bodies = {
            ".claude/shell/init.zsh": '# See docs/conventions/thing.md → "Gone".\n',
            "indexer/Cargo.toml": '# See docs/conventions/thing.md → "Gone".\n',
            "infra/aws/README.md": 'See `docs/conventions/thing.md` → "Gone".\n',
        }
        for rel, body in bodies.items():
            path = self.repo / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(body, encoding="utf-8")
        result = cr.scan(self.repo)
        self.assertEqual(
            sorted(item["citer"] for item in result["dangling"]), sorted(bodies)
        )

    def test_a_stray_binary_in_the_shell_tree_is_not_a_citer(self):
        """Only named shell files are read, so a Finder file cannot crash it."""
        shell = self.repo / ".claude" / "shell"
        shell.mkdir(parents=True, exist_ok=True)
        (shell / ".DS_Store").write_bytes(b"\xff\xfe\x00binary")
        self.assertEqual(cr.scan(self.repo)["dangling"], [])

    def test_an_anchor_borrowed_across_string_literals_is_refused(self):
        """The shape that passed vacuously: a literal ending `→ "` lends the
        next literal's quotes, so the captured anchor is the seam between
        them — a lone `'` once folded — which resolved against any heading
        holding an apostrophe. It must be reported, never counted."""
        (self.repo / "docs" / "conventions" / "thing.md").write_text(
            "# Thing\n\n## The operator's section\n", encoding="utf-8"
        )
        self._tool(
            'MSG = (\n    "see docs/conventions/thing.md → "\n'
            "    '\"The operator\\'s section\"; done.'\n)\n"
        )
        result = cr.scan(self.repo)
        self.assertEqual(result["checked"], 1)
        self.assertEqual(result["dangling"][0]["kind"], "empty-anchor")

    def test_a_word_bearing_seam_is_refused(self):
        """The seam with a join between the literals holds a word, so the
        word check passes it, and substring matching resolves it against a
        heading containing the join text. Its edge quotes give it away."""
        (self.repo / "docs" / "conventions" / "thing.md").write_text(
            "# Thing\n\n## The ' + name + ' join\n", encoding="utf-8"
        )
        self._tool("MSG = 'see docs/conventions/thing.md → \"' + name + '\"'\n")
        result = cr.scan(self.repo)
        self.assertEqual((result["checked"], result["count"]), (1, 1))
        self.assertEqual(result["dangling"][0]["kind"], "seam-anchor")

    def test_a_seam_quoted_on_one_edge_is_refused(self):
        """Mixed delimiters put the borrowed `'` on one edge only: a
        single-quoted opener with a double-quoted closer, or the reverse."""
        (self.repo / "docs" / "conventions" / "thing.md").write_text(
            "# Thing\n\n## The ' + name + ' join\n", encoding="utf-8"
        )
        for source in (
            'MSG = \'see docs/conventions/thing.md → "\' + name + "x\\""\n',
            'MSG = "see docs/conventions/thing.md → " + name + \'"\'\n',
        ):
            with self.subTest(source=source):
                self._tool(source)
                result = cr.scan(self.repo)
                self.assertEqual(result["count"], 1)
                self.assertEqual(result["dangling"][0]["kind"], "seam-anchor")

    def test_a_curly_open_closed_by_the_literals_quote_is_refused(self):
        """A double-quoted literal joining an anchor, its curly open inside
        the literal, ends the anchor at the literal's own `"`: the capture
        `The ` holds a word, has no edge quote, and resolves by substring.
        The mismatched pair gives it away, either way round."""
        (self.repo / "docs" / "conventions" / "thing.md").write_text(
            "# Thing\n\n## The operator's section\n", encoding="utf-8"
        )
        for source in (
            'MSG = "see docs/conventions/thing.md → “The " + name + "”"\n',
            '# see docs/conventions/thing.md → "The operator”\n',
        ):
            with self.subTest(source=source):
                self._tool(source)
                result = cr.scan(self.repo)
                self.assertEqual((result["checked"], result["count"]), (1, 1))
                self.assertEqual(result["dangling"][0]["kind"], "mismatched-quotes")

    def test_a_curly_pair_in_a_code_citer_still_resolves(self):
        (self.repo / "docs" / "conventions" / "thing.md").write_text(
            "# Thing\n\n## The operator's section\n", encoding="utf-8"
        )
        self._tool("# see docs/conventions/thing.md → “The operator”\n")
        self.assertEqual(cr.scan(self.repo)["count"], 0)

    def test_an_interior_join_reports_a_missing_anchor(self):
        """The join that already fails safe: a plain-quoted anchor split
        across joined literals captures the join text, which matches no
        heading."""
        (self.repo / "docs" / "conventions" / "thing.md").write_text(
            "# Thing\n\n## The operator section\n", encoding="utf-8"
        )
        self._tool(
            "MSG = 'see docs/conventions/thing.md → \"The ' + 'operator section\"'\n"
        )
        result = cr.scan(self.repo)
        self.assertEqual(result["count"], 1)
        self.assertEqual(result["dangling"][0]["kind"], "missing-anchor")

    def test_a_mismatched_pair_in_markdown_is_not_refused(self):
        (self.repo / "docs" / "conventions" / "thing.md").write_text(
            "# Thing\n\n## The operator section\n", encoding="utf-8"
        )
        self._skill('See `docs/conventions/thing.md` → “The operator section".\n')
        self.assertEqual(cr.scan(self.repo)["count"], 0)

    def test_an_edge_quoted_anchor_in_markdown_still_resolves(self):
        (self.repo / "docs" / "conventions" / "thing.md").write_text(
            "# Thing\n\n## The 'quoted' term\n", encoding="utf-8"
        )
        self._skill("See `docs/conventions/thing.md` → \"'quoted' term\".\n")
        result = cr.scan(self.repo)
        self.assertEqual((result["checked"], result["count"]), (1, 0))

    def test_an_apostrophe_inside_a_code_citer_anchor_still_resolves(self):
        (self.repo / "docs" / "conventions" / "thing.md").write_text(
            "# Thing\n\n## The operator's section\n", encoding="utf-8"
        )
        self._tool('# see docs/conventions/thing.md → "The operator\'s"\n')
        self.assertEqual(cr.scan(self.repo)["count"], 0)

    def test_a_tool_in_the_tests_tree_is_not_scanned(self):
        """Test sources quote dangling citations on purpose; the glob is
        one level deep so they never reach the scan."""
        (self.repo / ".claude" / "tools" / "tests").mkdir(parents=True)
        (self.repo / ".claude" / "tools" / "tests" / "test_demo.py").write_text(
            "X = 'See `thing.md` → \"nope\"'\n", encoding="utf-8"
        )
        self.assertEqual(cr.scan(self.repo)["checked"], 0)


class Cli(_Fixture, unittest.TestCase):
    def _run(self, argv):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = cr.run(["convention_refs.py", "--repo", str(self.repo)] + argv)
        return code, out.getvalue(), err.getvalue()

    def test_exits_zero_when_everything_resolves(self):
        self._skill('See `thing.md` → "A real section".\n')
        code, out, _ = self._run([])
        self.assertEqual(code, 0)
        self.assertIn("resolve", out)

    def test_a_moved_citer_family_is_refused_not_reported_clean(self):
        """The zero-citation refusal cannot catch this: four globs feed the
        scan, so losing the whole skills tree leaves `docs/conventions/*.md`
        citing, the total non-zero and the exit 0 — the loss invisible behind a
        healthy-looking count. That is the one failure the refusal exists to
        prevent, arriving one level down.
        """
        self._skill('See `thing.md` → "A real section".\n')
        shutil.rmtree(self.repo / ".claude" / "skills")
        with self.assertRaises(cr.ConventionRefsError) as ctx:
            self._run([])
        message = str(ctx.exception)
        self.assertIn("matched no files", message)
        self.assertIn(".claude/skills/*/SKILL.md", message)
        # And specifically NOT the zero-citation message, which is the less
        # actionable diagnosis of the same tree state.
        self.assertNotIn("nothing was checked", message)

    def test_exits_one_when_something_dangles(self):
        self._skill('See `thing.md` → "nope".\n')
        code, out, _ = self._run([])
        self.assertEqual(code, 1)
        self.assertIn("missing-anchor", out)

    def test_json_mode_is_machine_readable(self):
        import json

        self._skill('See `thing.md` → "nope".\n')
        code, out, _ = self._run(["--json"])
        self.assertEqual(code, 1)
        self.assertEqual(json.loads(out)["count"], 1)

    def test_finding_no_citations_is_not_reported_as_clean(self):
        """A wrong --repo, a renamed skills tree or a changed citation form all
        produce zero citations, and returning 0 for that is byte-identical — in
        the one signal a caller branches on — to "everything resolves"."""
        self._skill("no citations here at all\n")
        (self.repo / "CLAUDE.md").write_text("# Project\n", encoding="utf-8")
        (self.repo / "docs" / "conventions" / "thing.md").write_text(
            "# Thing\n", encoding="utf-8"
        )
        with self.assertRaises(cr.ConventionRefsError):
            self._run([])

    def test_main_maps_a_failure_to_exit_two(self):
        import sys

        argv = ["convention_refs.py", "--repo", str(self.repo / "nope")]
        err = io.StringIO()
        with redirect_stderr(err):
            original, sys.argv = sys.argv, argv
            try:
                code = cr.main()
            finally:
                sys.argv = original
        self.assertEqual(code, 2)
        self.assertIn("convention-refs:", err.getvalue())


#: A target with every extent shape: a heading with a nested sub-heading, a
#: sibling heading, bold lead-ins in a list, and a fenced heading to ignore.
EXTENT_DOC = (
    "# Doc\n"
    "\n"
    "## Alpha\n"
    "\n"
    "alpha body\n"
    "\n"
    "### Alpha child\n"
    "\n"
    "child body\n"
    "\n"
    "```md\n"
    "## Fenced, not a heading\n"
    "```\n"
    "\n"
    "## Beta\n"
    "\n"
    "- **First lead.** one\n"
    "  continues `a/**` here\n"
    "- **Second lead.** two\n"
    "\n"
    "Plain with **inner bold** mid-line.\n"
    "\n"
    "**Third lead.** three\n"
)


def _span(text, start, end):
    """Bytes from the line starting ``start`` up to the line starting ``end``."""
    begin = text.index(start)
    stop = text.index(end) if end else len(text)
    return len(text[begin:stop].encode("utf-8"))


class Extent(unittest.TestCase):
    def test_a_heading_spans_to_the_next_same_or_shallower_heading(self):
        """The nested child and the fenced sample stay inside Alpha's block."""
        label, size = cr.extent(EXTENT_DOC, "Alpha")
        self.assertEqual(label, "alpha")
        self.assertEqual(size, _span(EXTENT_DOC, "## Alpha", "## Beta"))

    def test_a_nested_heading_stops_at_its_parent_sibling(self):
        _, size = cr.extent(EXTENT_DOC, "Alpha child")
        self.assertEqual(size, _span(EXTENT_DOC, "### Alpha child", "## Beta"))

    def test_the_last_heading_runs_to_end_of_file(self):
        _, size = cr.extent(EXTENT_DOC, "Beta")
        self.assertEqual(size, _span(EXTENT_DOC, "## Beta", None))

    def test_a_bold_lead_in_spans_to_the_next_lead_in(self):
        """The `**` inside the code span is no bold marker, so it cannot shift
        the pairing and swallow the second item."""
        label, size = cr.extent(EXTENT_DOC, "First lead")
        self.assertEqual(label, "first lead")
        self.assertEqual(size, _span(EXTENT_DOC, "- **First lead", "- **Second"))

    def test_a_mid_line_bold_spans_from_its_paragraph(self):
        """Not a lead-in itself, so it starts at its paragraph and runs to the
        next lead-in."""
        _, size = cr.extent(EXTENT_DOC, "inner bold")
        self.assertEqual(size, _span(EXTENT_DOC, "Plain with", "**Third"))

    def test_no_anchor_is_the_whole_file(self):
        self.assertEqual(cr.extent(EXTENT_DOC, None), ("", len(EXTENT_DOC)))

    def test_a_heading_beats_a_bold_span_and_exact_beats_substring(self):
        text = "**Gamma ray** text\n\n## Gamma\n\nbody\n\n## Gamma rays\n"
        self.assertEqual(cr.extent(text, "Gamma")[0], "gamma")
        self.assertEqual(cr.extent(text, "Gamma ray")[0], "gamma ray")

    def test_an_unmatched_anchor_has_no_extent(self):
        self.assertIsNone(cr.extent(EXTENT_DOC, "nowhere"))

    def test_a_mid_item_bold_in_a_tight_list_starts_at_its_own_item(self):
        """With no blank lines the list is one paragraph; the earlier lead-in
        items must neither start nor close the extent of a later one."""
        text = "- **A** one\n- **B** two\n- three **C** four\n- **D** five\n"
        _, size = cr.extent(text, "C")
        self.assertEqual(size, _span(text, "- three", "- **D**"))

    def test_a_bold_holding_a_starred_code_span_keeps_its_label(self):
        """The mask finds the span; the label must be the original text, or
        a correctly quoted anchor never matches."""
        text = "**The `tests/**` rule** applies.\n"
        self.assertEqual(cr.extent(text, "The tests/** rule")[0], "the tests/ rule")
        self.assertIn("the tests/ rule", cr.anchors(text))
        self.assertFalse(any("\x00" in anchor for anchor in cr.anchors(text)))


class ExtentPlanner(unittest.TestCase):
    def test_blocks_carry_the_extent_extent_reports(self):
        blocks = cr.measured_blocks(EXTENT_DOC)
        for block in blocks:
            self.assertEqual(
                cr.extent(EXTENT_DOC, block["label"])[1], block["bytes"], block
            )

    def test_the_planner_lists_lead_ins_and_hides_mid_line_bolds(self):
        rows = cr.render_extents("x.md", EXTENT_DOC).splitlines()
        labels = [row.split("  ")[-1] for row in rows[:-1]]
        self.assertIn("First lead.", labels)
        self.assertIn("Third lead.", labels)
        self.assertNotIn("inner bold", labels)
        self.assertNotIn("Fenced, not a heading", labels)
        every = cr.render_extents("x.md", EXTENT_DOC, every_bold=True)
        self.assertIn("inner bold", every)


class Pointers(unittest.TestCase):
    def test_all_three_forms_with_lines(self):
        text = (
            "intro\n"
            '`a.md` → "Head" and\n'
            "[`b.md`](b.md) →\n"
            "“Bold lead”\n"
            "\n"
            "See `c.md` and `c.md` again, and d.md.\n"
        )
        got = cr.pointers(text, whole_files=True)
        self.assertEqual(
            got,
            [
                cr.Pointer(2, "a.md", "Head", '""'),
                cr.Pointer(3, "b.md", "Bold lead", "“”"),
                cr.Pointer(6, "c.md", None),
                cr.Pointer(6, "d.md", None),
            ],
        )

    def test_a_links_text_is_not_a_second_pointer(self):
        got = cr.pointers("See [`x.md`](../conventions/x.md).\n", whole_files=True)
        self.assertEqual(got, [cr.Pointer(1, "../conventions/x.md", None)])

    def test_whole_file_mentions_are_off_by_default(self):
        self.assertEqual(cr.pointers("See `c.md`.\n"), [])


class Budget(_Fixture, unittest.TestCase):
    """`budget_scan` over the embedded tree plus one large target."""

    def setUp(self):
        super().setUp()
        big = "x" * (cr.POINTER_BUDGET + 100) + "\n"
        (self.repo / "docs" / "conventions" / "big.md").write_text(
            f"# Big\n\n## Huge\n\n{big}\n## Small\n\nsmall\n", encoding="utf-8"
        )
        self.huge = cr.extent(
            (self.repo / "docs/conventions/big.md").read_text(encoding="utf-8"),
            "Huge",
        )[1]

    def _baseline(self, entries):
        (self.repo / cr.POINTER_BASELINE).parent.mkdir(exist_ok=True)
        cr.dump_baseline(self.repo / cr.POINTER_BASELINE, entries)

    def _kinds(self, result):
        return [fault["kind"] for fault in result["faults"]]

    def test_a_small_section_passes(self):
        self._skill('See `big.md` → "Small".\n')
        result = cr.budget_scan(self.repo)
        self.assertEqual(result["faults"], [])
        self.assertEqual(result["over"], [])

    def test_an_absent_baseline_reads_as_an_empty_one(self):
        self.assertFalse((self.repo / cr.POINTER_BASELINE).exists())
        self._skill('See `big.md` → "Small".\n')
        result = cr.budget_scan(self.repo)
        self.assertEqual((result["faults"], result["stale"]), ([], []))
        self._skill('See `big.md` → "Huge".\n')
        self.assertEqual(self._kinds(cr.budget_scan(self.repo)), ["over-budget"])
        # The last entry's removal deletes the file: no entries, no fault.
        self._baseline({})
        (self.repo / cr.POINTER_BASELINE).unlink()
        self.assertEqual(self._kinds(cr.budget_scan(self.repo)), ["over-budget"])

    def test_an_over_budget_section_fails_naming_citer_line_and_size(self):
        self._skill('line one\nSee `big.md` → "Huge".\n')
        result = cr.budget_scan(self.repo)
        self.assertEqual(self._kinds(result), ["over-budget"])
        fault = result["faults"][0]
        self.assertEqual(fault["citer"], ".claude/skills/demo/SKILL.md:2")
        self.assertIn("docs/conventions/big.md#huge", fault["detail"])
        self.assertIn(f"{self.huge:,} bytes", fault["detail"])

    def test_a_whole_file_pointer_costs_the_file(self):
        self._skill("Detail: `docs/conventions/big.md`.\n")
        result = cr.budget_scan(self.repo)
        self.assertEqual(self._kinds(result), ["over-budget"])
        self.assertEqual(result["over"][0]["key"], "docs/conventions/big.md")

    def test_a_whole_file_pointer_in_a_skill_side_file_fails(self):
        """A side file is read as instructions as surely as its entry file."""
        side = self.repo / ".claude" / "skills" / "demo" / "close.md"
        side.parent.mkdir(parents=True, exist_ok=True)
        side.write_text("Detail: `docs/conventions/big.md`.\n", encoding="utf-8")
        result = cr.budget_scan(self.repo)
        self.assertEqual(self._kinds(result), ["over-budget"])
        self.assertEqual(result["faults"][0]["citer"], ".claude/skills/demo/close.md:1")

    def test_a_nested_side_file_is_a_pointer_citer(self):
        side = self.repo / ".claude" / "skills" / "demo" / "lenses" / "one.md"
        side.parent.mkdir(parents=True, exist_ok=True)
        side.write_text("Detail: `docs/conventions/big.md`.\n", encoding="utf-8")
        result = cr.budget_scan(self.repo)
        self.assertEqual(
            [fault["citer"] for fault in result["faults"]],
            [".claude/skills/demo/lenses/one.md:1"],
        )

    def test_a_drift_only_citer_is_outside_the_budget(self):
        """A shell comment cites for its maintainer, so it costs no budget."""
        shell = self.repo / ".claude" / "shell" / "init.zsh"
        shell.parent.mkdir(parents=True, exist_ok=True)
        shell.write_text("# See docs/conventions/big.md.\n", encoding="utf-8")
        self.assertEqual(cr.budget_scan(self.repo)["faults"], [])

    def test_a_frozen_entry_passes_and_its_growth_fails(self):
        self._skill('See `big.md` → "Huge".\n')
        key = "docs/conventions/big.md#huge"
        self._baseline({key: {"ceiling": self.huge, "issue": "ENG-1"}})
        self.assertEqual(cr.budget_scan(self.repo)["faults"], [])
        self._baseline({key: {"ceiling": self.huge - 1, "issue": "ENG-1"}})
        self.assertEqual(self._kinds(cr.budget_scan(self.repo)), ["over-ceiling"])

    def test_stale_entries_fail_and_write_ratchets_them_down(self):
        self._skill('See `big.md` → "Huge".\n')
        loose = self.huge * 2
        self._baseline(
            {
                "docs/conventions/big.md#huge": {"ceiling": loose, "issue": "ENG-1"},
                "docs/conventions/gone.md": {"ceiling": 9_000, "issue": "ENG-1"},
            }
        )
        result = cr.budget_scan(self.repo)
        self.assertEqual(len(result["stale"]), 2)
        kept = cr.write_baseline(self.repo, result)
        self.assertEqual(
            kept,
            {
                "docs/conventions/big.md#huge": {
                    "ceiling": cr.pointer_headroom(self.huge),
                    "issue": "ENG-1",
                }
            },
        )
        self.assertEqual(cr.budget_scan(self.repo)["stale"], [])

    def test_a_house_form_pointer_to_a_cold_file_fails(self):
        cold = self.repo / ".claude" / "skills" / "demo" / "history.md"
        cold.write_text(
            "<!-- cold-file: incident ledger -->\n# Ledger\n\n## Incident\n",
            encoding="utf-8",
        )
        self._skill('See `history.md` → "Incident".\n')
        self.assertEqual(self._kinds(cr.budget_scan(self.repo)), ["cold-target"])

    def test_a_plain_mention_of_a_cold_file_passes(self):
        cold = self.repo / ".claude" / "skills" / "demo" / "history.md"
        cold.write_text(
            "<!-- cold-file: incident ledger -->\n" + "y" * 20_000 + "\n",
            encoding="utf-8",
        )
        self._skill("The incident is written in `history.md`.\n")
        result = cr.budget_scan(self.repo)
        self.assertEqual(result["faults"], [])
        self.assertEqual(result["over"], [])

    def test_entry_files_report_their_pointer_count(self):
        self._skill('See `big.md` → "Small" and `thing.md`.\n')
        counts = cr.budget_scan(self.repo)["pointer_counts"]
        self.assertEqual(counts[".claude/skills/demo/SKILL.md"], 2)
        self.assertEqual(counts["CLAUDE.md"], 0)

    def test_the_cli_exits_one_on_a_budget_failure_and_lists_it(self):
        self._skill('See `big.md` → "Huge" and `thing.md` → "A real section".\n')
        out = io.StringIO()
        with redirect_stdout(out):
            code = cr.run(["convention_refs.py", "--repo", str(self.repo)])
        self.assertEqual(code, 1)
        self.assertIn("over-budget", out.getvalue())
        self.assertIn("pointers per entry file:", out.getvalue())
        with redirect_stdout(io.StringIO()):
            listed = cr.run(
                ["convention_refs.py", "--repo", str(self.repo), "--over-budget"]
            )
        self.assertEqual(listed, 0)

    def test_the_over_budget_listing_groups_by_target_largest_first(self):
        """The PR body's list comes from this output, so its shape is a
        contract: one target line (extent, count, issue or `-`), then its
        citers, the largest target first."""
        (self.repo / "CLAUDE.md").write_text(
            '# Project\n\n## Context economy\n\nSee `big.md` → "Huge".\n',
            encoding="utf-8",
        )
        self._skill('See `big.md` → "Huge" and `docs/conventions/big.md`.\n')
        key = "docs/conventions/big.md#huge"
        self._baseline({key: {"ceiling": self.huge, "issue": "ENG-7"}})
        lines = cr.render_over(cr.budget_scan(self.repo)).splitlines()
        whole = len((self.repo / "docs/conventions/big.md").read_bytes())
        self.assertEqual(
            lines[0].split(), [f"{whole:,}", "1", "-", "docs/conventions/big.md"]
        )
        self.assertEqual(lines[1].strip(), ".claude/skills/demo/SKILL.md:1")
        self.assertEqual(lines[2].split(), [f"{self.huge:,}", "2", "ENG-7", key])
        self.assertEqual(
            [line.strip() for line in lines[3:5]],
            [".claude/skills/demo/SKILL.md:1", "CLAUDE.md:5"],
        )
        self.assertIn("3 pointer(s)", lines[-1])
        self.assertIn("2 distinct target(s)", lines[-1])

    def test_a_grown_target_is_one_line_naming_the_remedy(self):
        """Fifteen citers of one grown doc are one fault to fix; the message
        names what to do and the wrong fix (raising the ceiling) not to."""
        self._skill('See `big.md` → "Huge".\n')
        (self.repo / "CLAUDE.md").write_text(
            '# Project\n\n## Context economy\n\nSee `big.md` → "Huge".\n',
            encoding="utf-8",
        )
        key = "docs/conventions/big.md#huge"
        self._baseline({key: {"ceiling": self.huge - 1, "issue": "ENG-1"}})
        budget = cr.budget_scan(self.repo)
        self.assertEqual(self._kinds(budget), ["over-ceiling", "over-ceiling"])
        lines = [line for line in cr.render_budget(budget) if "over-ceiling" in line]
        self.assertEqual(len(lines), 1)
        self.assertIn("and 1 more", lines[0])
        self.assertIn("never raise or add a baseline entry", lines[0])

    def test_a_doc_naming_its_own_path_is_not_a_pointer(self):
        big = self.repo / "docs" / "conventions" / "big.md"
        big.write_text(
            big.read_text(encoding="utf-8") + "\nThis is `docs/conventions/big.md`.\n",
            encoding="utf-8",
        )
        self._skill("nothing here\n")
        self.assertEqual(cr.budget_scan(self.repo)["over"], [])

    def test_a_target_outside_the_repo_is_skipped_not_a_traceback(self):
        outside = Path(self._tmp.name).parent / f"{Path(self._tmp.name).name}-out.md"
        outside.write_text("z" * 20_000 + "\n", encoding="utf-8")
        self.addCleanup(outside.unlink)
        cited = f"../{outside.name}"
        self.assertIsNotNone(cr.resolve_target(self.repo, cited))
        self._skill(f"See `{cited}`.\n")
        self.assertEqual(cr.budget_scan(self.repo)["faults"], [])

    def _cli(self, *flags):
        out = io.StringIO()
        with redirect_stdout(out):
            code = cr.run(["convention_refs.py", "--repo", str(self.repo), *flags])
        return code, out.getvalue()

    def _two_targets(self):
        (self.repo / "docs" / "conventions" / "other.md").write_text(
            "# Other\n\n" + "o" * (cr.POINTER_BUDGET + 10) + "\n", encoding="utf-8"
        )
        self._skill(
            'See `big.md` → "Huge", `docs/conventions/big.md` and '
            "`docs/conventions/other.md`.\n"
        )

    def test_target_keeps_only_that_files_pointers(self):
        self._two_targets()
        code, out = self._cli(
            "--over-budget", "--target", "./docs/conventions/other.md"
        )
        self.assertEqual(code, 0)
        self.assertIn("docs/conventions/other.md", out)
        self.assertNotIn("big.md", out)
        self.assertIn("1 pointer(s)", out.splitlines()[-1])
        _, both = self._cli(
            "--over-budget",
            "--target",
            "docs/conventions/other.md",
            "--target",
            "docs/conventions/big.md",
        )
        self.assertIn("3 pointer(s)", both.splitlines()[-1])

    def test_count_prints_the_summary_line_alone(self):
        self._two_targets()
        key = "docs/conventions/big.md#huge"
        self._baseline({key: {"ceiling": self.huge, "issue": "ENG-7"}})
        _, out = self._cli("--over-budget", "--count")
        self.assertEqual(
            out.strip(),
            f"pointer-budget | 3 pointer(s) over {cr.POINTER_BUDGET:,} bytes, "
            "3 distinct target(s), 1 frozen",
        )
        _, js = self._cli(
            "--over-budget", "--count", "--json", "--target", "docs/conventions/big.md"
        )
        self.assertEqual(json.loads(js), {"pointers": 2, "targets": 2})

    def test_target_and_count_without_over_budget_are_refused(self):
        for flags in (("--count",), ("--target", "x.md"), ("--every-bold",)):
            with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                self._cli(*flags)

    def test_extents_on_a_missing_file_is_a_user_facing_error(self):
        with self.assertRaises(cr.ConventionRefsError) as caught:
            self._cli("--extents", "docs/conventions/nope.md")
        self.assertIn("--extents", str(caught.exception))

    def test_extents_plans_a_cut_and_marks_the_over_budget_block(self):
        code, out = self._cli("--extents", "docs/conventions/big.md")
        self.assertEqual(code, 0)
        rows = out.splitlines()
        self.assertEqual([r.split()[-1] for r in rows[:-1]], ["Big", "Huge", "Small"])
        self.assertTrue(rows[1].startswith("!"), rows[1])
        self.assertTrue(rows[2].startswith(" "), rows[2])
        self.assertIn(f"{self.huge:,}", rows[1])
        self.assertIn("3 block(s), 2 over", rows[-1])

    def test_budget_mode_gates_the_budget_and_ignores_drift(self):
        """The lint hook's form: a dangling citation passes it, an
        over-budget pointer fails it."""
        argv = ["convention_refs.py", "--repo", str(self.repo), "--budget"]
        self._skill('See `thing.md` → "nope".\n')
        with redirect_stdout(io.StringIO()):
            self.assertEqual(cr.run(argv), 0)
        self._skill('See `big.md` → "Huge".\n')
        out = io.StringIO()
        with redirect_stdout(out):
            self.assertEqual(cr.run(argv), 1)
        self.assertIn("over-budget", out.getvalue())
        self.assertNotIn("missing-anchor", out.getvalue())


class BoundedTargets(unittest.TestCase):
    def test_bounded_and_unbounded_paths(self):
        repo = Path("/r")
        for rel, want in (
            ("docs/conventions/x.md", True),
            (".claude/shared/x.md", True),
            (".claude/skills/s/history.md", True),
            (".claude/skills/s/lenses/a.md", True),
            (".claude/skills/s/SKILL.md", False),
            ("CLAUDE.md", False),
            ("docs/other/x.md", False),
        ):
            with self.subTest(rel=rel):
                self.assertEqual(cr.is_bounded(repo, repo / rel), want)


if __name__ == "__main__":
    unittest.main()
