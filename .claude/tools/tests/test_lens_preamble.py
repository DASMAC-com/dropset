#!/usr/bin/env python3
"""Tests for `lens_preamble.py`.

The interesting cases are the failure ones: this tool exists so a skill never
reads the convention doc, which means nothing downstream would notice a
silently truncated or empty brief. So a doc edit that moves the marker or
breaks the blockquote must fail loudly here rather than shipping half the
shell rules into every lens.
"""

from __future__ import annotations

import io
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

import lens_preamble as lp

DOC = (
    "# Briefing sub-agents\n"
    "\n"
    "Some framing prose that must not be emitted.\n"
    "\n"
    f"{lp.BRIEF_MARKER}\n"
    "\n"
    "> - You are a **read-only** agent.\n"
    "> - One bare command per Bash call.\n"
    ">   Continued on an indented line.\n"
    "\n"
    "**Trailing prose that must not be emitted.**\n"
)


class ExtractTests(unittest.TestCase):
    def test_the_blockquote_is_emitted_unquoted(self):
        brief = lp.extract_brief(DOC)
        self.assertNotIn(">", brief)
        self.assertIn("You are a **read-only** agent.", brief)

    def test_nested_indentation_is_preserved(self):
        """The brief uses continuation lines; flattening them would reflow it
        into a different list structure."""
        brief = lp.extract_brief(DOC)
        self.assertIn("\n  Continued on an indented line.", brief)

    def test_framing_prose_is_not_emitted(self):
        brief = lp.extract_brief(DOC)
        self.assertNotIn("framing prose", brief)
        self.assertNotIn("Trailing prose", brief)

    def test_a_missing_marker_is_a_loud_failure(self):
        """Nothing downstream reads the doc, so a silent empty brief would ship
        every lens without the shell rules."""
        with self.assertRaises(lp.LensPreambleError) as ctx:
            lp.extract_brief("# Briefing sub-agents\n\n> - orphaned quote\n")
        self.assertIn("marker", str(ctx.exception))

    def test_a_marker_with_no_blockquote_is_a_loud_failure(self):
        text = f"{lp.BRIEF_MARKER}\n\nplain prose, no quote\n"
        with self.assertRaises(lp.LensPreambleError) as ctx:
            lp.extract_brief(text)
        self.assertIn("no blockquote", str(ctx.exception))

    def test_the_quote_ends_at_the_first_blank_line_inside_it(self):
        """Documents the boundary: the brief is authored as one unbroken block,
        so a doc edit that splits it is visible as a short brief."""
        text = f"{lp.BRIEF_MARKER}\n\n> - first\n\n> - second\n"
        self.assertEqual(lp.extract_brief(text), "- first")


class ComposeTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.addCleanup(self._tmp.cleanup)
        doc = self.root / lp.BRIEF_DOC
        doc.parent.mkdir(parents=True, exist_ok=True)
        doc.write_text(DOC, encoding="utf-8")

    def test_the_brief_lands_in_the_composed_output(self):
        out = lp.compose(self.root, [], ["No test harness exists."])
        self.assertIn("You are a **read-only** agent.", out)
        self.assertIn("Standing brief for this sub-agent", out)
        self.assertNotIn("review", out.splitlines()[0])

    def test_appended_sections_follow_the_brief_in_order(self):
        (self.root / "a.md").write_text("## Alpha\n", encoding="utf-8")
        (self.root / "b.md").write_text("## Beta\n", encoding="utf-8")
        out = lp.compose(self.root, [Path("a.md"), Path("b.md")], ["A fact."])
        self.assertLess(out.index("read-only"), out.index("## Alpha"))
        self.assertLess(out.index("## Alpha"), out.index("## Beta"))

    def test_a_missing_append_target_errors(self):
        with self.assertRaises(lp.LensPreambleError):
            lp.compose(self.root, [Path("nope.md")], ["A fact."])

    def test_the_root_is_the_only_allowed_path_prefix(self):
        out = lp.compose(self.root, [], ["A fact."])
        self.assertIn("## Paths", out)
        self.assertIn(f"`{self.root.resolve()}`", out)
        self.assertNotIn("off-limits", out)

    def test_a_worktree_root_names_the_base_checkout_as_off_limits(self):
        worktree = self.root / "base" / ".claude" / "worktrees" / "123"
        worktree.mkdir(parents=True)
        doc = worktree / lp.BRIEF_DOC
        doc.parent.mkdir(parents=True, exist_ok=True)
        doc.write_text(DOC, encoding="utf-8")
        out = lp.compose(worktree, [], ["A fact."])
        base = (self.root / "base").resolve()
        self.assertIn(f"The base checkout `{base}` is off-limits", out)
        self.assertIn(f"`{worktree.resolve()}`", out)

    def test_a_missing_brief_doc_errors(self):
        empty = Path(self._tmp.name) / "empty"
        empty.mkdir()
        with self.assertRaises(lp.LensPreambleError):
            lp.compose(empty, [], ["A fact."])


class EstablishedFactsTests(unittest.TestCase):
    """The required section.

    Measured, not stylistic: the two cheapest review fan-outs on record both
    credited an ad-hoc block of this shape, and its distinguishing content is the
    **negatives** — which is exactly the half an ad-hoc block tends to drop.
    """

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.addCleanup(self._tmp.cleanup)
        doc = self.root / lp.BRIEF_DOC
        doc.parent.mkdir(parents=True, exist_ok=True)
        doc.write_text(DOC, encoding="utf-8")

    def test_facts_appear_as_bullets_under_the_named_heading(self):
        out = lp.compose(
            self.root, [], ["No test harness exists.", "Zero call sites for foo."]
        )
        self.assertIn(lp.FACTS_HEADING, out)
        self.assertIn("- No test harness exists.", out)
        self.assertIn("- Zero call sites for foo.", out)

    def test_the_framing_tells_a_lens_a_stated_absence_is_binding(self):
        # Without this, a lens reads "there is no X" as an untested claim and goes
        # looking — which is the cost the section exists to remove.
        out = lp.compose(self.root, [], ["No central clock provider."])
        self.assertIn("stated absence", out)
        self.assertIn("do not go looking for it", out)

    def test_omitting_facts_entirely_is_refused(self):
        with self.assertRaises(lp.LensPreambleError) as caught:
            lp.compose(self.root, [])
        self.assertIn("--no-facts", str(caught.exception))

    def test_no_facts_states_the_absence_rather_than_dropping_the_section(self):
        out = lp.compose(self.root, [], [], no_facts=True)
        self.assertIn(lp.FACTS_HEADING, out)
        self.assertIn("Nothing was verified", out)

    def test_facts_precede_the_skills_own_appended_scaffolding(self):
        (self.root / "scope.md").write_text("## Your scope\n", encoding="utf-8")
        out = lp.compose(self.root, [Path("scope.md")], ["A fact."])
        self.assertLess(out.index(lp.FACTS_HEADING), out.index("## Your scope"))

    def test_the_cli_accepts_repeated_fact_flags_and_counts_them(self):
        target = self.root / "out.md"
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = lp.run(
                [
                    "lens_preamble.py",
                    "--grep-tool",
                    "--root",
                    str(self.root),
                    "--out",
                    str(target),
                    "--fact",
                    "First fact.",
                    "--fact",
                    "Second fact.",
                ]
            )
        self.assertEqual(code, 0)
        self.assertIn("2 established fact(s)", err.getvalue())
        self.assertIn("- Second fact.", target.read_text(encoding="utf-8"))

    def test_a_facts_file_is_read_and_its_comments_dropped(self):
        facts = self.root / "facts.md"
        facts.write_text(
            "# gathered before the run\n\n- No test harness.\nZero call sites.\n",
            encoding="utf-8",
        )
        target = self.root / "out.md"
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            code = lp.run(
                [
                    "lens_preamble.py",
                    "--grep-tool",
                    "--root",
                    str(self.root),
                    "--out",
                    str(target),
                    "--facts-file",
                    str(facts),
                ]
            )
        self.assertEqual(code, 0)
        written = target.read_text(encoding="utf-8")
        self.assertIn("- No test harness.", written)
        self.assertIn("- Zero call sites.", written)
        self.assertNotIn("gathered before the run", written)

    def test_no_facts_alongside_facts_is_refused_as_contradictory(self):
        with self.assertRaises(lp.LensPreambleError):
            lp.run(
                [
                    "lens_preamble.py",
                    "--grep-tool",
                    "--root",
                    str(self.root),
                    "--out",
                    str(self.root / "o.md"),
                    "--fact",
                    "A fact.",
                    "--no-facts",
                ]
            )

    def test_the_cli_refuses_a_run_with_no_facts_flag_at_all(self):
        with self.assertRaises(lp.LensPreambleError):
            lp.run(
                [
                    "lens_preamble.py",
                    "--grep-tool",
                    "--root",
                    str(self.root),
                    "--out",
                    str(self.root / "o.md"),
                ]
            )


class CliTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.addCleanup(self._tmp.cleanup)
        doc = self.root / lp.BRIEF_DOC
        doc.parent.mkdir(parents=True, exist_ok=True)
        doc.write_text(DOC, encoding="utf-8")

    def _capture(self, argv):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = lp.run(argv)
        return code, out.getvalue(), err.getvalue()

    def test_it_writes_the_file_and_prints_its_path(self):
        target = self.root / "scratch" / "lens-preamble.md"
        code, out, err = self._capture(
            [
                "lens_preamble.py",
                "--grep-tool",
                "--root",
                str(self.root),
                "--out",
                str(target),
                "--no-facts",
            ]
        )
        self.assertEqual(code, 0)
        self.assertEqual(out.strip(), str(target))
        self.assertTrue(target.is_file())
        self.assertIn("read-only", target.read_text(encoding="utf-8"))
        self.assertIn("0 appended section(s)", err)

    def test_without_out_it_writes_to_the_worktree_scratch(self):
        code, out, _ = self._capture(
            ["lens_preamble.py", "--grep-tool", "--root", str(self.root), "--no-facts"]
        )
        self.assertEqual(code, 0)
        target = self.root / ".claude" / "scratch" / "brief.md"
        self.assertEqual(Path(out.strip()).resolve(), target.resolve())
        self.assertIn("read-only", target.read_text(encoding="utf-8"))

    def test_it_creates_the_output_directory(self):
        target = self.root / "a" / "b" / "c.md"
        code, _, _ = self._capture(
            [
                "lens_preamble.py",
                "--grep-tool",
                "--root",
                str(self.root),
                "--out",
                str(target),
                "--no-facts",
            ]
        )
        self.assertEqual(code, 0)
        self.assertTrue(target.is_file())

    def test_appends_are_counted_on_the_summary_line(self):
        (self.root / "extra.md").write_text("## Extra\n", encoding="utf-8")
        target = self.root / "out.md"
        _, _, err = self._capture(
            [
                "lens_preamble.py",
                "--grep-tool",
                "--root",
                str(self.root),
                "--out",
                str(target),
                "--append",
                "extra.md",
                "--no-facts",
            ]
        )
        self.assertIn("1 appended section(s)", err)


class LensTests(unittest.TestCase):
    """``--lens``: the standing half, then the lens file, its cap filled."""

    LENS_BODY = (
        "# Lens: correctness\n\n"
        "<!-- default-cap: ≤ 4 turns / ≤ 6 tool calls -->\n\n"
        f"**Your cap: {lp.CAP_PLACEHOLDER}, hard stop.**\n"
    )

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.addCleanup(self._tmp.cleanup)
        doc = self.root / lp.BRIEF_DOC
        doc.parent.mkdir(parents=True, exist_ok=True)
        doc.write_text(DOC, encoding="utf-8")
        standing = self.root / lp.LENS_STANDING
        standing.parent.mkdir(parents=True, exist_ok=True)
        standing.write_text("## Standing marker\n", encoding="utf-8")
        lens = self.root / lp.LENS_DIR / "correctness.md"
        lens.parent.mkdir(parents=True, exist_ok=True)
        lens.write_text(self.LENS_BODY, encoding="utf-8")

    def test_the_lens_file_follows_the_standing_half(self):
        out = lp.compose(self.root, [], ["A fact."], lens="correctness")
        self.assertLess(out.index("## Standing marker"), out.index("# Lens:"))
        self.assertIn("`correctness` lens", out)

    def test_the_first_call_rule_sits_directly_above_the_lens_task(self):
        out = lp.compose(self.root, [], ["A fact."], lens="correctness")
        self.assertLess(out.index("## Standing marker"), out.index(lp.FIRST_CALL))
        self.assertTrue(out.index(lp.FIRST_CALL) < out.index("# Lens:"))
        between = out[
            out.index(lp.FIRST_CALL) + len(lp.FIRST_CALL) : out.index("# Lens:")
        ]
        self.assertEqual(between.strip(), "")

    def test_no_lens_means_no_first_call_section(self):
        out = lp.compose(self.root, [], ["A fact."])
        self.assertNotIn(lp.FIRST_CALL, out)

    def test_the_default_cap_fills_the_placeholder_and_is_stripped(self):
        out = lp.compose(self.root, [], ["A fact."], lens="correctness")
        self.assertIn("**Your cap: ≤ 4 turns / ≤ 6 tool calls, hard stop.**", out)
        self.assertNotIn("{{cap}}", out)
        self.assertNotIn("`", out.split("Your cap:")[1].split("hard stop")[0])
        self.assertNotIn("default-cap", out)

    def test_an_explicit_cap_overrides_the_default(self):
        out = lp.compose(
            self.root, [], ["A fact."], lens="correctness", cap="≤ 6 turns / ≤ 9"
        )
        self.assertIn("Your cap: ≤ 6 turns / ≤ 9, hard stop", out)
        self.assertNotIn("≤ 4 turns", out)

    def test_an_unknown_lens_is_refused_naming_the_known_ones(self):
        with self.assertRaises(lp.LensPreambleError) as ctx:
            lp.compose(self.root, [], ["A fact."], lens="vibes")
        self.assertIn("correctness", str(ctx.exception))

    def test_a_cap_without_a_lens_is_refused(self):
        with self.assertRaises(lp.LensPreambleError):
            lp.compose(self.root, [], ["A fact."], cap="≤ 4 turns")

    def test_an_explicit_standing_append_is_not_duplicated(self):
        out = lp.compose(self.root, [lp.LENS_STANDING], ["A fact."], lens="correctness")
        self.assertEqual(out.count("## Standing marker"), 1)

    def test_a_placeholder_with_no_cap_anywhere_is_refused(self):
        lens = self.root / lp.LENS_DIR / "correctness.md"
        lens.write_text(f"# Lens\n\nCap: {lp.CAP_PLACEHOLDER}.\n", encoding="utf-8")
        with self.assertRaises(lp.LensPreambleError) as ctx:
            lp.compose(self.root, [], ["A fact."], lens="correctness")
        self.assertIn("default-cap", str(ctx.exception))

    def test_a_whitespace_only_cap_falls_back_to_the_default(self):
        # A blank cap would otherwise ship "Your cap: , hard stop" — a lens
        # with no hard stop, which is what the cap exists to prevent.
        out = lp.compose(self.root, [], ["A fact."], lens="correctness", cap="  ")
        self.assertIn("Your cap: ≤ 4 turns / ≤ 6 tool calls, hard stop", out)

    def test_a_cap_for_a_file_with_no_placeholder_is_refused(self):
        lens = self.root / lp.LENS_DIR / "correctness.md"
        lens.write_text("# Lens\n\nNo cap here.\n", encoding="utf-8")
        with self.assertRaises(lp.LensPreambleError):
            lp.compose(self.root, [], ["A fact."], lens="correctness", cap="≤ 2")
        # Without a cap the file composes as written.
        out = lp.compose(self.root, [], ["A fact."], lens="correctness")
        self.assertIn("No cap here.", out)

    def test_the_cli_names_the_lens_on_the_summary_line(self):
        target = self.root / "brief.md"
        err = io.StringIO()
        with redirect_stdout(io.StringIO()), redirect_stderr(err):
            code = lp.run(
                [
                    "lens_preamble.py",
                    "--grep-tool",
                    "--root",
                    str(self.root),
                    "--out",
                    str(target),
                    "--lens",
                    "correctness",
                    "--no-facts",
                ]
            )
        self.assertEqual(code, 0)
        self.assertIn("lens correctness", err.getvalue())

    def _multi(self, *extra: str) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = lp.run(
                [
                    "lens_preamble.py",
                    "--grep-tool",
                    "--root",
                    str(self.root),
                    "--no-facts",
                    *extra,
                ]
            )
        return code, out.getvalue(), err.getvalue()

    def test_repeated_lens_writes_one_brief_per_lens_in_one_call(self):
        (self.root / lp.LENS_DIR / "style.md").write_text(
            self.LENS_BODY.replace("Lens", "Style lens"), encoding="utf-8"
        )
        outdir = self.root / "briefs"
        code, out, err = self._multi(
            "--out-dir", str(outdir), "--lens", "correctness", "--lens", "style"
        )
        self.assertEqual(code, 0)
        written = out.split()
        self.assertEqual(
            written,
            [str(outdir / "brief-correctness.md"), str(outdir / "brief-style.md")],
        )
        for lens in ("correctness", "style"):
            text = (outdir / f"brief-{lens}.md").read_text(encoding="utf-8")
            # Each brief is the single-lens composition, byte for byte.
            self.assertEqual(
                text, lp.compose(self.root, [], [], True, lens=lens, no_grep_tool=False)
            )
        self.assertIn("2 brief(s)", err)
        self.assertIn("lens correctness, style", err)

    def test_several_lenses_refuse_a_single_out_file_or_a_shared_cap(self):
        for extra in (
            ("--out", str(self.root / "b.md")),
            ("--cap", "≤ 2"),
        ):
            with self.subTest(extra=extra):
                with self.assertRaises(lp.LensPreambleError):
                    self._multi(*extra, "--lens", "correctness", "--lens", "style")
        self.assertFalse((self.root / "b.md").exists())

    def test_a_repeated_lens_writes_its_brief_once(self):
        code, out, err = self._multi(
            "--out-dir",
            str(self.root),
            "--lens",
            "correctness",
            "--lens",
            "correctness",
        )
        self.assertEqual(code, 0)
        self.assertEqual(out.split(), [str(self.root / "brief-correctness.md")])
        self.assertIn("1 brief(s)", err)

    def test_a_refused_lens_writes_no_brief_at_all(self):
        outdir = self.root / "briefs"
        with self.assertRaises(lp.LensPreambleError):
            self._multi(
                "--out-dir", str(outdir), "--lens", "correctness", "--lens", "vibes"
            )
        self.assertFalse((outdir / "brief-correctness.md").exists())

    def test_out_and_out_dir_together_are_refused(self):
        with self.assertRaises(lp.LensPreambleError):
            self._multi(
                "--out",
                str(self.root / "b.md"),
                "--out-dir",
                str(self.root),
                "--lens",
                "correctness",
            )

    def test_out_dir_without_a_lens_is_refused(self):
        with self.assertRaises(lp.LensPreambleError):
            self._multi("--out-dir", str(self.root))


class RealDocTests(unittest.TestCase):
    """Guards the wiring against the actual committed doc — the failure this
    tool's own tests would otherwise miss, since every other test builds its
    own fixture."""

    def test_the_committed_brief_still_extracts(self):
        root = Path(__file__).resolve().parents[3]
        doc = root / lp.BRIEF_DOC
        if not doc.is_file():  # pragma: no cover - depends on checkout layout
            self.skipTest(f"{doc} not present")
        brief = lp.extract_brief(doc.read_text(encoding="utf-8"))
        self.assertIn("read-only", brief)
        self.assertNotIn("\n>", brief)
        # Long enough that a truncation to one bullet is caught.
        self.assertGreater(len(brief.splitlines()), 20)

    def test_the_committed_standing_template_still_composes(self):
        root = Path(__file__).resolve().parents[3]
        template = Path(".claude/skills/review-pr/lens-standing.md")
        if not (root / template).is_file():  # pragma: no cover
            self.skipTest(f"{template} not present")
        out = lp.compose(root, [template], ["No test harness exists here."])
        self.assertIn("Negative scope", out)
        self.assertIn("read-only", out)
        self.assertIn(lp.FACTS_HEADING, out)

    def test_the_lens_table_and_the_lens_files_match_both_ways(self):
        """A lens the skill names cannot be missing its file, and a file the
        table does not name is an orphan nothing can compose."""
        root = Path(__file__).resolve().parents[3]
        lens_dir = root / lp.LENS_DIR
        if not lens_dir.is_dir():  # pragma: no cover
            self.skipTest(f"{lens_dir} not present")
        on_disk = sorted(p.stem for p in lens_dir.glob("*.md"))
        self.assertEqual(on_disk, sorted(lp.LENSES))

    def test_every_committed_lens_composes_with_its_cap_filled(self):
        root = Path(__file__).resolve().parents[3]
        if not (root / lp.LENS_DIR).is_dir():  # pragma: no cover
            self.skipTest(f"{lp.LENS_DIR} not present")
        for lens in lp.LENSES:
            with self.subTest(lens=lens):
                text = (root / lp.lens_path(lens)).read_text(encoding="utf-8")
                self.assertIn(lp.CAP_PLACEHOLDER, text)
                self.assertRegex(text, lp.DEFAULT_CAP_RE)
                out = lp.compose(root, [], ["A fact."], lens=lens)
                self.assertNotIn(lp.CAP_PLACEHOLDER, out)
                self.assertIn("hard stop", out)
                self.assertIn("Pre-emit gate", out)

    def test_the_committed_brief_composes_without_grep(self):
        """Every swap anchor still matches the doc, and none of its Grep or
        Glob mentions survives into a no-Grep brief."""
        root = Path(__file__).resolve().parents[3]
        doc = root / lp.BRIEF_DOC
        if not doc.is_file():  # pragma: no cover
            self.skipTest(f"{doc} not present")
        brief = lp.no_grep_brief(doc.read_text(encoding="utf-8"))
        self.assertNotRegex(brief, r"\bGrep\b|\bGlob\b")
        self.assertIn("your search tool is", brief)
        self.assertIn("One bare command per Bash call", brief)

    def test_the_committed_brief_leads_with_the_bare_command_rule(self):
        """The shell rule is the brief's first bullet, with a refused and an
        accepted example, in both the Grep and the no-Grep brief: buried
        last, lens agents spent a call of their cap on a blocked compound
        before reading it."""
        root = Path(__file__).resolve().parents[3]
        doc = root / lp.BRIEF_DOC
        if not doc.is_file():  # pragma: no cover
            self.skipTest(f"{doc} not present")
        text = doc.read_text(encoding="utf-8")
        for brief in (lp.extract_brief(text), lp.no_grep_brief(text)):
            with self.subTest(brief=brief[:40]):
                self.assertTrue(brief.startswith("- **One bare command per Bash call"))
                self.assertIn("Refused:", brief)
                self.assertIn("Accepted:", brief)


NO_GREP_DOC = (
    f"{lp.BRIEF_MARKER}\n"
    "\n"
    "> - To inspect files, prefer the **Read / Grep / Glob** tools over cat.\n"
    "> - **Searching file *contents* — prefer the Grep tool.**\n"
    ">   Grep reads any directory.\n"
    "> - **Reading large files — Grep to the relevant section, then Read.\n"
    "> - Use Read / Grep / Glob for files and their contents.\n"
    "> - One bare command per Bash call.\n"
    "\n"
    f"{lp.NO_GREP_MARKER}\n"
    "\n"
    "> - **Searching file *contents* — use search_source.py.**\n"
    ">   Scoped to source directories.\n"
)


class NoGrepToolTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.addCleanup(self._tmp.cleanup)
        self.doc = self.root / lp.BRIEF_DOC
        self.doc.parent.mkdir(parents=True, exist_ok=True)
        self.doc.write_text(NO_GREP_DOC, encoding="utf-8")

    def test_the_search_bullet_is_swapped_whole(self):
        brief = lp.no_grep_brief(NO_GREP_DOC)
        self.assertIn("use search_source.py", brief)
        self.assertIn("\n  Scoped to source directories.", brief)
        self.assertNotIn("Grep reads any directory", brief)
        self.assertIn("- One bare command per Bash call.", brief)

    def test_no_grep_or_glob_mention_survives(self):
        brief = lp.no_grep_brief(NO_GREP_DOC)
        self.assertNotRegex(brief, r"\bGrep\b|\bGlob\b")
        self.assertIn("prefer the **Read** tool and `search_source.py` over", brief)

    def test_a_new_mention_without_a_swap_is_refused(self):
        text = NO_GREP_DOC.replace(
            "> - One bare command per Bash call.\n",
            "> - One bare command per Bash call.\n> - Or ask Grep.\n",
        )
        with self.assertRaises(lp.LensPreambleError) as ctx:
            lp.no_grep_brief(text)
        self.assertIn("NO_GREP_SWAPS", str(ctx.exception))

    def test_a_reworded_anchor_is_refused(self):
        text = NO_GREP_DOC.replace("Grep to the relevant", "Search to the relevant")
        with self.assertRaises(lp.LensPreambleError) as ctx:
            lp.no_grep_brief(text)
        self.assertIn("found 0", str(ctx.exception))

    def test_a_missing_no_grep_bullet_is_refused(self):
        text = NO_GREP_DOC.split(lp.NO_GREP_MARKER)[0]
        with self.assertRaises(lp.LensPreambleError) as ctx:
            lp.no_grep_brief(text)
        self.assertIn("marker", str(ctx.exception))

    def test_compose_leads_with_the_absence_and_swaps_the_first_call(self):
        lens = self.root / lp.LENS_DIR / "style.md"
        lens.parent.mkdir(parents=True, exist_ok=True)
        lens.write_text("## Style\n", encoding="utf-8")
        standing = self.root / lp.LENS_STANDING
        standing.write_text("## Standing\n", encoding="utf-8")
        out = lp.compose(self.root, [], ["A fact."], lens="style", no_grep_tool=True)
        self.assertLess(
            out.index("has no Grep or Glob tool"),
            out.index("## Shell and tool conventions"),
        )
        self.assertIn(lp.FIRST_CALL_NO_GREP, out)
        self.assertNotIn(lp.FIRST_CALL, out)

    def test_the_default_brief_is_unchanged(self):
        out = lp.compose(self.root, [], ["A fact."])
        self.assertNotIn("has no Grep or Glob tool", out)
        self.assertIn("prefer the Grep tool", out)

    def _cli(self, *flags: str) -> tuple[str, str]:
        target = self.root / "brief.md"
        err = io.StringIO()
        argv = ["lens_preamble.py", "--root", str(self.root), "--out", str(target)]
        with redirect_stdout(io.StringIO()), redirect_stderr(err):
            code = lp.run([*argv, "--no-facts", *flags])
        self.assertEqual(code, 0)
        return target.read_text(encoding="utf-8"), err.getvalue()

    def test_the_cli_defaults_to_the_no_grep_brief(self):
        """A forgotten flag must not send an agent to an absent Grep tool."""
        for flags in ((), ("--no-grep-tool",)):
            with self.subTest(flags=flags):
                brief, err = self._cli(*flags)
                self.assertIn("has no Grep or Glob tool", brief)
                self.assertNotRegex(brief, r"\bGrep\b(?! or Glob tool)")
                self.assertIn(", no Grep tool", err)

    def test_grep_tool_opts_into_the_grep_brief(self):
        brief, err = self._cli("--grep-tool")
        self.assertIn("prefer the Grep tool", brief)
        self.assertNotIn("has no Grep or Glob tool", brief)
        self.assertIn(", Grep tool", err)

    def test_both_grep_flags_are_refused(self):
        with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            self._cli("--grep-tool", "--no-grep-tool")


if __name__ == "__main__":
    unittest.main()
