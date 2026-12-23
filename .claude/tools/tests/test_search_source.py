"""Stdlib ``unittest`` tests for the source-search wrapper.

Built over a small throwaway tree, so the pruning rules — generated families,
never-search dirs, symlinks, oversized blobs — are asserted against real
directory walks rather than mocked out. Run via the repo's ``make tools-tests``.
"""

from __future__ import annotations

import io
import os
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

import search_source as ss


class ExcludeListTests(unittest.TestCase):
    """The exclusions come from review_diff, so there is one owner."""

    def test_generated_dirs_are_pruned_by_basename(self):
        names = ss.excluded_dir_names()
        self.assertIn("generated", names)

    def test_never_search_dirs_are_pruned(self):
        names = ss.excluded_dir_names()
        for name in ("target", "node_modules", ".git"):
            self.assertIn(name, names)

    def test_file_shaped_generated_families_are_skipped(self):
        names = ss.excluded_file_names()
        self.assertIn("Cargo.lock", names)
        self.assertIn("pnpm-lock.yaml", names)
        self.assertNotIn("generated", names)

    def test_the_worktrees_tree_is_pruned(self):
        """Each live worktree is a full checkout of this same repo, so
        searching from the base repo would return every match once per
        worktree."""
        self.assertIn("worktrees", ss.excluded_dir_names())


class ClipTests(unittest.TestCase):
    def test_a_normal_line_is_untouched(self):
        line = 'fn main() { println!("hi"); }'
        self.assertEqual(ss.clip(line), line)

    def test_a_very_long_line_is_truncated_and_says_so(self):
        line = "data:image/png;base64," + ("A" * 5000)
        got = ss.clip(line)
        self.assertLess(len(got), 500)
        self.assertIn("…", got)
        self.assertIn("chars]", got)

    def test_truncation_keeps_the_start_so_the_match_stays_identifiable(self):
        line = "SENTINEL" + ("x" * 5000)
        self.assertTrue(ss.clip(line).startswith("SENTINEL"))


class MergeContextBlockTests(unittest.TestCase):
    def _match(self, path, start, lines):
        return {"path": path, "context_start": start, "context": lines}

    def test_overlapping_windows_in_one_file_become_one_block(self):
        matches = [
            self._match("a.rs", 10, ["l10", "l11", "l12", "l13"]),
            self._match("a.rs", 12, ["l12", "l13", "l14", "l15"]),
        ]
        blocks = ss.merge_context_blocks(matches)
        self.assertEqual(len(blocks), 1)
        path, start, lines = blocks[0]
        self.assertEqual((path, start), ("a.rs", 10))
        self.assertEqual(lines, ["l10", "l11", "l12", "l13", "l14", "l15"])

    def test_adjacent_windows_merge_too(self):
        matches = [
            self._match("a.rs", 1, ["l1", "l2"]),
            self._match("a.rs", 3, ["l3", "l4"]),
        ]
        blocks = ss.merge_context_blocks(matches)
        self.assertEqual(len(blocks), 1)
        self.assertEqual(blocks[0][2], ["l1", "l2", "l3", "l4"])

    def test_a_fully_contained_window_adds_nothing(self):
        matches = [
            self._match("a.rs", 10, ["l10", "l11", "l12", "l13"]),
            self._match("a.rs", 11, ["l11", "l12"]),
        ]
        blocks = ss.merge_context_blocks(matches)
        self.assertEqual(len(blocks), 1)
        self.assertEqual(blocks[0][2], ["l10", "l11", "l12", "l13"])

    def test_distant_windows_stay_separate(self):
        matches = [
            self._match("a.rs", 1, ["l1"]),
            self._match("a.rs", 50, ["l50"]),
        ]
        self.assertEqual(len(ss.merge_context_blocks(matches)), 2)

    def test_windows_in_different_files_never_merge(self):
        matches = [
            self._match("a.rs", 10, ["l10", "l11"]),
            self._match("b.rs", 10, ["l10", "l11"]),
        ]
        blocks = ss.merge_context_blocks(matches)
        self.assertEqual([b[0] for b in blocks], ["a.rs", "b.rs"])


class SearchTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.addCleanup(self._tmp.cleanup)

    def write(self, rel, text):
        path = self.root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return path

    def test_finds_a_match_with_path_and_line(self):
        self.write("programs/src/swap.rs", "fn a() {}\n// WARNING 1e guard\n")
        out = ss.search("WARNING 1", self.root)
        self.assertEqual(out["total"], 1)
        self.assertEqual(out["matches"][0]["path"], "programs/src/swap.rs")
        self.assertEqual(out["matches"][0]["line"], 2)
        self.assertIn("WARNING 1e", out["matches"][0]["text"])

    def test_finds_the_same_label_in_two_files(self):
        """The uniqueness sweep this tool exists for: a numbered guard label
        reused in an unrelated file is exactly what one grep caught."""
        self.write("programs/src/a.rs", "// WARNING 1e first\n")
        self.write("sdk/rs/src/b.rs", "// WARNING 1e second\n")
        out = ss.search("WARNING 1e", self.root)
        self.assertEqual(out["total"], 2)
        self.assertEqual(len(out["files"]), 2)

    def test_prunes_a_generated_tree(self):
        self.write("sdk/ts/src/generated/instructions.ts", "export const swap = 1;\n")
        self.write("sdk/ts/src/index.ts", "export const swap = 2;\n")
        out = ss.search("swap", self.root)
        self.assertEqual([m["path"] for m in out["matches"]], ["sdk/ts/src/index.ts"])

    def test_prunes_target_and_node_modules(self):
        self.write("target/debug/build.rs", "fn needle() {}\n")
        self.write("node_modules/pkg/index.js", "var needle = 1;\n")
        self.write("tui/src/ui.rs", "fn needle() {}\n")
        out = ss.search("needle", self.root)
        self.assertEqual([m["path"] for m in out["matches"]], ["tui/src/ui.rs"])

    def test_skips_the_lock_files(self):
        self.write("Cargo.lock", 'name = "needle"\n')
        self.write("Cargo.toml", 'name = "needle"\n')
        out = ss.search("needle", self.root)
        self.assertEqual([m["path"] for m in out["matches"]], ["Cargo.toml"])

    def test_default_extensions_skip_markdown(self):
        """A symbol sweep shouldn't drag prose in — that noise is what made the
        unscoped hoisted grep expensive."""
        self.write("docs/notes.md", "the needle in prose\n")
        self.write("tui/src/ui.rs", "fn needle() {}\n")
        out = ss.search("needle", self.root)
        self.assertEqual([m["path"] for m in out["matches"]], ["tui/src/ui.rs"])

    def test_all_text_includes_markdown(self):
        self.write("docs/notes.md", "the needle in prose\n")
        out = ss.search("needle", self.root, extensions=None)
        self.assertEqual([m["path"] for m in out["matches"]], ["docs/notes.md"])

    def test_esm_and_cjs_configs_are_source(self):
        """Their absence was a silent under-report: a sweep for a symbol defined
        in a `.mjs` build script came back with a confident zero."""
        self.write("decks/scripts/capture.mjs", "const CAPTURE_SCALE = 3;\n")
        self.write("cfg/legacy.cjs", "module.exports = { CAPTURE_SCALE: 3 };\n")
        out = ss.search("CAPTURE_SCALE", self.root)
        self.assertEqual(
            [m["path"] for m in out["matches"]],
            ["cfg/legacy.cjs", "decks/scripts/capture.mjs"],
        )

    def test_an_empty_defaulted_run_flags_that_prose_was_not_searched(self):
        """The difference between a real negative and an unasked question."""
        self.write("docs/notes.md", "the needle in prose\n")
        out = ss.search("needle", self.root)
        self.assertEqual(out["total"], 0)
        self.assertTrue(out["narrowed_by_default"])

    def test_a_partial_hit_is_still_flagged_as_defaulted(self):
        """A non-empty result that silently skipped every .md is MORE
        misleading than an empty one — it reads as a complete answer. This
        shape produced a wrong 'referenced by nothing' conclusion about a
        tool that three .md files reference."""
        self.write("tui/src/ui.rs", "fn needle() {}\n")
        self.write("docs/notes.md", "the needle in prose\n")
        out = ss.search("needle", self.root)
        self.assertEqual(out["total"], 1)  # only the .rs hit
        self.assertTrue(out["narrowed_by_default"])

    def test_the_partial_warning_reaches_the_summary_line(self):
        self.write("tui/src/ui.rs", "fn needle() {}\n")
        self.write("docs/notes.md", "the needle in prose\n")
        out = ss.search("needle", self.root)
        err = io.StringIO()
        with redirect_stdout(io.StringIO()), redirect_stderr(err):
            ss.print_result(out, files_only=True, context=0)
        self.assertIn("may be partial", err.getvalue())

    def test_an_explicit_extension_set_is_not_flagged_as_defaulted(self):
        """`--ext md` found nothing means nothing is there — don't second-guess
        an answer the caller already scoped."""
        self.write("tui/src/ui.rs", "fn needle() {}\n")
        out = ss.search("needle", self.root, extensions=("md",))
        self.assertEqual(out["total"], 0)
        self.assertFalse(out["narrowed_by_default"])

    def test_a_globbed_run_is_not_flagged_as_defaulted(self):
        """Under a glob the default resolves to *every* extension, so nothing
        was narrowed and there is nothing to warn about."""
        self.write("docs/notes.md", "prose without the symbol\n")
        out = ss.search("needle", self.root, globs=("docs/notes.md",))
        self.assertEqual(out["total"], 0)
        self.assertFalse(out["narrowed_by_default"])

    def test_explicit_extension_filter(self):
        self.write("a.rs", "needle\n")
        self.write("b.ts", "needle\n")
        out = ss.search("needle", self.root, extensions=("rs",))
        self.assertEqual([m["path"] for m in out["matches"]], ["a.rs"])

    def test_dir_scoping(self):
        self.write("programs/a.rs", "needle\n")
        self.write("tui/b.rs", "needle\n")
        out = ss.search("needle", self.root, dirs=["programs"])
        self.assertEqual([m["path"] for m in out["matches"]], ["programs/a.rs"])

    def test_missing_dir_errors(self):
        with self.assertRaises(ss.SearchSourceError):
            ss.search("x", self.root, dirs=["nope"])

    def test_an_absolute_dir_outside_the_root_is_refused(self):
        """`Path("/repo") / "/etc"` is `/etc`, so without containment an absolute
        --dir searches outside the tree and prints its matching lines — behind a
        single blanket allow-rule."""
        with self.assertRaises(ss.SearchSourceError):
            ss.search("x", self.root, dirs=["/etc"])

    def test_a_dot_dot_dir_outside_the_root_is_refused(self):
        with self.assertRaises(ss.SearchSourceError):
            ss.search("x", self.root, dirs=["../.."])

    def test_a_bad_root_errors_rather_than_reporting_zero(self):
        """A wrong --root would otherwise be silent: iter_files swallows the
        iterdir error and the run prints "0 match(es)" — a "searched everything,
        found nothing" in the one tool whose thesis is not doing that."""
        with self.assertRaises(ss.SearchSourceError):
            ss.search("x", self.root / "does-not-exist")

    def test_nested_dirs_do_not_double_count(self):
        self.write("programs/src/a.rs", "needle\n")
        out = ss.search("needle", self.root, dirs=["programs", "programs/src"])
        self.assertEqual(out["total"], 1)
        self.assertEqual(out["files"], ["programs/src/a.rs"])

    def test_repeated_dirs_do_not_double_count(self):
        self.write("programs/a.rs", "needle\n")
        out = ss.search("needle", self.root, dirs=["programs", "programs"])
        self.assertEqual(out["total"], 1)

    def test_an_oversized_skip_is_reported_not_silent(self):
        """The size cap is the tool's other cap, and the same rule applies."""
        big = self.write("big.rs", "")
        big.write_text("needle\n" * 400_000, encoding="utf-8")
        out = ss.search("needle", self.root)
        self.assertEqual(out["total"], 0)
        self.assertEqual(out["skipped_oversized"], ["big.rs"])

    def test_nothing_skipped_reports_an_empty_list(self):
        self.write("a.rs", "needle\n")
        self.assertEqual(ss.search("needle", self.root)["skipped_oversized"], [])

    def test_regex_by_default(self):
        self.write("a.rs", "fn compute_fill() {}\n")
        out = ss.search(r"fn compute_\w+", self.root)
        self.assertEqual(out["total"], 1)

    def test_fixed_treats_the_pattern_literally(self):
        self.write("a.rs", "value[0] = 1;\n")
        out = ss.search("value[0]", self.root, fixed=True)
        self.assertEqual(out["total"], 1)

    def test_a_bad_regex_errors_with_the_fixed_hint(self):
        with self.assertRaises(ss.SearchSourceError) as ctx:
            ss.search("value[0", self.root)
        self.assertIn("--fixed", str(ctx.exception))

    def test_ignore_case(self):
        self.write("a.rs", "// Needle\n")
        self.assertEqual(ss.search("needle", self.root)["total"], 0)
        self.assertEqual(ss.search("needle", self.root, ignore_case=True)["total"], 1)

    def test_context_lines(self):
        self.write("a.rs", "one\ntwo\nneedle\nfour\nfive\n")
        out = ss.search("needle", self.root, context=1)
        self.assertEqual(out["matches"][0]["context"], ["two", "needle", "four"])
        self.assertEqual(out["matches"][0]["context_start"], 2)

    def test_cap_reports_what_it_dropped(self):
        """A silent cap reads as "searched everything" — it must not be silent."""
        self.write("a.rs", "needle\n" * 10)
        out = ss.search("needle", self.root, limit=3)
        self.assertEqual(out["total"], 10)
        self.assertEqual(len(out["matches"]), 3)
        self.assertEqual(out["truncated"], 7)

    def test_no_truncation_when_under_the_cap(self):
        self.write("a.rs", "needle\n")
        out = ss.search("needle", self.root, limit=10)
        self.assertEqual(out["truncated"], 0)

    def test_results_are_path_then_line_sorted(self):
        self.write("b.rs", "needle\n")
        self.write("a.rs", "x\nneedle\nneedle\n")
        out = ss.search("needle", self.root)
        self.assertEqual(
            [(m["path"], m["line"]) for m in out["matches"]],
            [("a.rs", 2), ("a.rs", 3), ("b.rs", 1)],
        )

    def test_symlinks_are_not_followed(self):
        """A link into a pruned tree must not smuggle it back in."""
        self.write("target/debug/x.rs", "needle\n")
        link = self.root / "shortcut"
        os.symlink(self.root / "target", link)
        out = ss.search("needle", self.root)
        self.assertEqual(out["total"], 0)

    def test_oversized_file_is_skipped(self):
        big = self.write("big.rs", "")
        big.write_text("needle\n" * 400_000, encoding="utf-8")
        self.assertGreater(big.stat().st_size, ss.MAX_FILE_BYTES)
        out = ss.search("needle", self.root)
        self.assertEqual(out["total"], 0)

    def test_no_match_is_empty_not_an_error(self):
        self.write("a.rs", "nothing here\n")
        out = ss.search("needle", self.root)
        self.assertEqual(out["total"], 0)
        self.assertEqual(out["files"], [])


class DirIsADirectoryTests(unittest.TestCase):
    """``--dir`` given a file used to answer a confident zero.

    The file cleared `exists()`, became a walk root, and `iter_files` swallowed
    the resulting `iterdir` OSError — so the caller got `0 match(es)` and read it
    as absence. Silent-wrong-answer class, not merely a wasted call.
    """

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.addCleanup(self._tmp.cleanup)

    def write(self, rel, text):
        path = self.root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return path

    def test_a_file_passed_to_dir_is_refused_not_answered_with_zero(self):
        self.write("tui/src/ui.rs", "fn needle() {}\n")
        with self.assertRaises(ss.SearchSourceError) as caught:
            ss.search("needle", self.root, dirs=["tui/src/ui.rs"])
        message = str(caught.exception)
        self.assertIn("takes a directory", message)
        # The error has to name the flag that does what was meant, or the reader
        # is left with a refusal and no next move.
        self.assertIn("--glob", message)

    def test_the_glob_the_error_recommends_actually_works(self):
        self.write("tui/src/ui.rs", "fn needle() {}\n")
        out = ss.search("needle", self.root, globs=("tui/src/ui.rs",))
        self.assertEqual(out["total"], 1)

    def test_a_real_directory_is_unaffected(self):
        self.write("tui/src/ui.rs", "fn needle() {}\n")
        self.assertEqual(ss.search("needle", self.root, dirs=["tui/src"])["total"], 1)

    def test_a_missing_dir_still_reports_the_missing_path(self):
        with self.assertRaises(ss.SearchSourceError) as caught:
            ss.search("needle", self.root, dirs=["nope"])
        self.assertIn("no such directory", str(caught.exception))


class BraceGlobTests(unittest.TestCase):
    """A brace glob used to be escaped literally and match nothing, silently.

    Worse, the comma split shredded ``{a,b}.py`` into ``{a`` and ``b}.py``
    before translation ever saw it.
    """

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.addCleanup(self._tmp.cleanup)
        for rel in ("src/lib.rs", "src/main.rs", "src/other.rs"):
            path = self.root / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("fn needle() {}\n", encoding="utf-8")

    def test_expand_braces_multiplies_groups_in_order(self):
        self.assertEqual(
            ss.expand_braces("{a,b}/{c,d}.py"),
            ["a/c.py", "a/d.py", "b/c.py", "b/d.py"],
        )

    def test_expand_braces_handles_nesting(self):
        self.assertEqual(ss.expand_braces("x.{t{s,sx},rs}"), ["x.ts", "x.tsx", "x.rs"])

    def test_unbalanced_or_single_option_braces_stay_literal(self):
        self.assertEqual(ss.expand_braces("a{b"), ["a{b"])
        self.assertEqual(ss.expand_braces("a{b}c"), ["a{b}c"])

    def test_an_unclosed_brace_falls_back_to_a_plain_split(self):
        self.assertEqual(
            ss.accumulate_flag(["foo{,a.py,b.py"]), ("foo{", "a.py", "b.py")
        )
        # Only the unclosed tail falls back; an earlier group stays whole.
        self.assertEqual(
            ss.accumulate_flag(["src/{lib,main}.rs,x{"]), ("src/{lib,main}.rs", "x{")
        )

    def test_options_are_stripped_and_empty_expansions_dropped(self):
        self.assertEqual(ss.expand_braces("{a, b}.py"), ["a.py", "b.py"])
        self.assertEqual(ss.expand_glob_braces(("{,}",)), ())

    def test_the_comma_split_respects_braces(self):
        self.assertEqual(
            ss.accumulate_flag(["src/{lib,main}.rs,docs/a.md"]),
            ("src/{lib,main}.rs", "docs/a.md"),
        )

    def test_a_brace_glob_selects_each_alternative_from_the_cli(self):
        out, err = io.StringIO(), io.StringIO()
        argv = ["search_source.py", "needle", "--root", str(self.root)]
        argv += ["--glob", "src/{lib,main}.rs", "--files-only"]
        with redirect_stdout(out), redirect_stderr(err):
            code = ss.run(argv)
        self.assertEqual(code, 0)
        self.assertEqual(out.getvalue().split(), ["src/lib.rs", "src/main.rs"])


class GlobFilterTests(unittest.TestCase):
    """``--glob`` picks *files*, where ``--dir`` picks subtrees.

    The measured gap: a section map of three named docs cost 3.0k because
    ``--dir docs --ext md`` returned ~200 headings across 18 files.
    """

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.addCleanup(self._tmp.cleanup)

    def write(self, rel, text):
        path = self.root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return path

    def test_an_exact_path_selects_only_that_file(self):
        self.write("docs/fx-survey.md", "# Wanted\n")
        self.write("docs/interface/sdk.md", "# Unwanted\n")
        out = ss.search("^# ", self.root, globs=("docs/fx-survey.md",))
        self.assertEqual(out["files"], ["docs/fx-survey.md"])

    def test_several_named_paths_select_exactly_those(self):
        self.write("docs/a.md", "# A\n")
        self.write("docs/b.md", "# B\n")
        self.write("docs/c.md", "# C\n")
        out = ss.search("^# ", self.root, globs=("docs/a.md", "docs/b.md"))
        self.assertEqual(out["files"], ["docs/a.md", "docs/b.md"])

    def test_a_single_star_does_not_cross_a_separator(self):
        """`fnmatch` maps `*` to `.*`, which would wrongly match the nested file."""
        self.write("docs/top.md", "# Top\n")
        self.write("docs/deep/nested.md", "# Nested\n")
        out = ss.search("^# ", self.root, globs=("docs/*.md",))
        self.assertEqual(out["files"], ["docs/top.md"])

    def test_a_double_star_spans_depth(self):
        self.write("programs/a/state.rs", "struct S;\n")
        self.write("programs/a/b/state.rs", "struct S;\n")
        self.write("programs/a/swap.rs", "struct S;\n")
        out = ss.search("struct S", self.root, globs=("programs/**/state.rs",))
        self.assertEqual(out["files"], ["programs/a/b/state.rs", "programs/a/state.rs"])

    def test_a_double_star_also_matches_at_zero_depth(self):
        """`a/**/b` should match `a/b`, not only `a/x/b`."""
        self.write("programs/state.rs", "struct S;\n")
        out = ss.search("struct S", self.root, globs=("programs/**/state.rs",))
        self.assertEqual(out["files"], ["programs/state.rs"])

    def test_a_separator_free_pattern_matches_on_basename(self):
        self.write("a/Cargo.toml", "[package]\n")
        self.write("b/deep/Cargo.toml", "[package]\n")
        out = ss.search(r"\[package\]", self.root, globs=("*.toml",))
        self.assertEqual(out["files"], ["a/Cargo.toml", "b/deep/Cargo.toml"])

    def test_a_mid_segment_double_star_does_not_span_separators(self):
        """`docs/fx**.md` is not a globstar — treating it as one would
        contradict the "stops at a separator" promise. Bash, gitignore and
        pathlib all degrade a non-boundary `**` to a single `*`."""
        self.write("docs/fx.md", "# Flat\n")
        self.write("docs/fx/deep/notes.md", "# Nested\n")
        out = ss.search("^# ", self.root, globs=("docs/fx**.md",))
        self.assertEqual(out["files"], ["docs/fx.md"])

    def test_a_trailing_double_star_still_spans(self):
        self.write("docs/a.md", "# A\n")
        self.write("docs/deep/b.md", "# B\n")
        out = ss.search("^# ", self.root, globs=("docs/**",))
        self.assertEqual(out["files"], ["docs/a.md", "docs/deep/b.md"])

    def test_a_leading_double_star_spans(self):
        self.write("state.rs", "struct S;\n")
        self.write("a/b/state.rs", "struct S;\n")
        out = ss.search("struct S", self.root, globs=("**/state.rs",))
        self.assertEqual(out["files"], ["a/b/state.rs", "state.rs"])

    def test_regex_metacharacters_in_a_pattern_are_literal(self):
        """Unescaped, `a+b` is a regex quantifier that would also match `ab.rs`."""
        self.write("a+b.rs", "fn x() {}\n")
        self.write("ab.rs", "fn x() {}\n")
        out = ss.search("fn x", self.root, globs=("a+b.rs",))
        self.assertEqual(out["files"], ["a+b.rs"])

    def test_oversized_skips_are_scoped_to_the_glob(self):
        """A `--glob docs/*.md` run must not report skipping a huge binary it
        never intended to search — the glob filter runs before the size check."""
        self.write("docs/small.md", "# ok\n")
        big = self.root / "huge.bin"
        big.write_text("x" * (ss.MAX_FILE_BYTES + 10), encoding="utf-8")
        out = ss.search("ok", self.root, globs=("docs/*.md",))
        self.assertEqual(out["skipped_oversized"], [])

    def test_an_ext_drop_is_distinguished_from_a_glob_miss(self):
        """Both search zero files, but they need different fixes — one is a
        typo'd path, the other an extension filter."""
        self.write("docs/real.md", "# Real\n")

        missed = ss.search("^# ", self.root, globs=("docs/typo.md",))
        self.assertEqual(missed["glob_hits"], 0)
        self.assertEqual(missed["scanned"], 0)

        filtered = ss.search(
            "^# ", self.root, globs=("docs/real.md",), extensions=("rs",)
        )
        self.assertEqual(filtered["glob_hits"], 1)
        self.assertEqual(filtered["scanned"], 0)

    def test_a_glob_cannot_reach_into_a_pruned_tree(self):
        """The exclude lists still win: a glob is a narrowing, not an override."""
        self.write("target/debug/notes.md", "# Generated\n")
        out = ss.search("^# ", self.root, globs=("target/**/notes.md",))
        self.assertEqual(out["files"], [])

    def test_scanned_reports_zero_when_the_glob_named_nothing(self):
        """ "Glob matched no files" and "its files held no match" both total 0."""
        self.write("docs/real.md", "# Real\n")
        out = ss.search("^# ", self.root, globs=("docs/typo.md",))
        self.assertEqual(out["total"], 0)
        self.assertEqual(out["scanned"], 0)
        self.assertTrue(out["globbed"])

        found = ss.search("absent", self.root, globs=("docs/real.md",))
        self.assertEqual(found["total"], 0)
        self.assertEqual(found["scanned"], 1)

    def test_globs_compose_with_dirs(self):
        self.write("docs/a.md", "# A\n")
        self.write("spec/a.md", "# A\n")
        out = ss.search("^# ", self.root, dirs=["docs"], globs=("*.md",))
        self.assertEqual(out["files"], ["docs/a.md"])


class CliTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.addCleanup(self._tmp.cleanup)
        (self.root / "a.rs").write_text("fn needle() {}\n", encoding="utf-8")

    def _capture(self, argv):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = ss.run(argv)
        return code, out.getvalue(), err.getvalue()

    def test_prints_grep_shaped_lines(self):
        code, out, err = self._capture(
            ["search_source.py", "needle", "--root", str(self.root)]
        )
        self.assertEqual(code, 0)
        self.assertEqual(out.strip(), "a.rs:1:fn needle() {}")
        self.assertIn("1 match(es) in 1 file(s)", err)

    def test_files_only(self):
        _, out, _ = self._capture(
            ["search_source.py", "needle", "--root", str(self.root), "--files-only"]
        )
        self.assertEqual(out.strip(), "a.rs")

    def test_exits_one_when_nothing_matched(self):
        code, out, _ = self._capture(
            ["search_source.py", "absent", "--root", str(self.root)]
        )
        self.assertEqual(code, 1)
        self.assertEqual(out.strip(), "")

    def test_an_empty_default_run_says_prose_was_not_searched(self):
        """One measured run read this bare zero as absence and fell back to a
        bare `grep` — the very thing this tool replaces."""
        (self.root / "notes.md").write_text("the absent one\n", encoding="utf-8")
        code, _, err = self._capture(
            ["search_source.py", "absent", "--root", str(self.root)]
        )
        self.assertEqual(code, 1)
        self.assertIn("searched the source set only", err)
        self.assertIn("--ext md", err)

    def test_an_explicitly_scoped_empty_run_stays_quiet(self):
        code, _, err = self._capture(
            ["search_source.py", "absent", "--root", str(self.root), "--ext", "md"]
        )
        self.assertEqual(code, 1)
        self.assertNotIn("searched the source set only", err)

    def test_a_run_that_matched_does_not_nag_about_extensions(self):
        _, _, err = self._capture(
            ["search_source.py", "needle", "--root", str(self.root)]
        )
        self.assertNotIn("searched the source set only", err)

    def test_glob_searches_every_extension_by_default(self):
        """A named `.md` must not be dropped by the source-extension heuristic —
        that is the silent under-report the tool exists to avoid."""
        (self.root / "notes.md").write_text("# needle\n", encoding="utf-8")
        code, out, _ = self._capture(
            [
                "search_source.py",
                "needle",
                "--root",
                str(self.root),
                "--glob",
                "notes.md",
            ]
        )
        self.assertEqual(code, 0)
        self.assertEqual(out.strip(), "notes.md:1:# needle")

    def test_an_explicit_ext_still_wins_over_the_glob_default(self):
        (self.root / "notes.md").write_text("needle\n", encoding="utf-8")
        code, _, _ = self._capture(
            [
                "search_source.py",
                "needle",
                "--root",
                str(self.root),
                "--glob",
                "*.md",
                "--ext",
                "rs",
            ]
        )
        self.assertEqual(code, 1)

    def test_a_repeated_ext_accumulates_rather_than_the_last_one_winning(self):
        """The filed defect: argparse's default `store` kept only the last
        `--ext`, so the two-flag form searched `tsx` alone and reported a clean
        `0 match(es)` — a false negative indistinguishable from a true one."""
        (self.root / "a.ts").write_text("needle\n", encoding="utf-8")
        (self.root / "b.tsx").write_text("needle\n", encoding="utf-8")

        _, one, _ = self._capture(
            [
                "search_source.py",
                "needle",
                "--root",
                str(self.root),
                "--ext",
                "ts",
                "--files-only",
            ]
        )
        _, both, _ = self._capture(
            [
                "search_source.py",
                "needle",
                "--root",
                str(self.root),
                "--ext",
                "ts",
                "--ext",
                "tsx",
                "--files-only",
            ]
        )
        self.assertEqual(set(one.split()), {"a.ts"})
        # The whole point: two flags is a superset of one, never a replacement.
        self.assertTrue(set(one.split()) <= set(both.split()))
        self.assertEqual(set(both.split()), {"a.ts", "b.tsx"})

    def test_a_repeated_ext_matches_the_comma_separated_spelling(self):
        (self.root / "a.ts").write_text("needle\n", encoding="utf-8")
        (self.root / "b.tsx").write_text("needle\n", encoding="utf-8")
        base = ["search_source.py", "needle", "--root", str(self.root), "--files-only"]
        _, repeated, _ = self._capture(base + ["--ext", "ts", "--ext", "tsx"])
        _, comma, _ = self._capture(base + ["--ext", "ts,tsx"])
        self.assertEqual(set(repeated.split()), set(comma.split()))

    def test_a_repeated_glob_accumulates(self):
        (self.root / "a.ts").write_text("needle\n", encoding="utf-8")
        (self.root / "b.tsx").write_text("needle\n", encoding="utf-8")
        base = ["search_source.py", "needle", "--root", str(self.root), "--files-only"]
        _, one, _ = self._capture(base + ["--glob", "a.ts"])
        _, both, _ = self._capture(base + ["--glob", "a.ts", "--glob", "b.tsx"])
        self.assertEqual(set(one.split()), {"a.ts"})
        self.assertEqual(set(both.split()), {"a.ts", "b.tsx"})

    def test_a_repeated_dir_accumulates(self):
        (self.root / "one").mkdir()
        (self.root / "two").mkdir()
        (self.root / "one" / "a.rs").write_text("needle\n", encoding="utf-8")
        (self.root / "two" / "b.rs").write_text("needle\n", encoding="utf-8")
        base = ["search_source.py", "needle", "--root", str(self.root), "--files-only"]
        _, one, _ = self._capture(base + ["--dir", "one"])
        _, both, _ = self._capture(base + ["--dir", "one", "--dir", "two"])
        self.assertEqual(set(one.split()), {"one/a.rs"})
        self.assertEqual(set(both.split()), {"one/a.rs", "two/b.rs"})

    def test_a_repeated_value_is_not_searched_twice(self):
        """`--ext ts --ext ts,tsx` is a plausible thing to type."""
        (self.root / "a.ts").write_text("needle\n", encoding="utf-8")
        _, _, err = self._capture(
            [
                "search_source.py",
                "needle",
                "--root",
                str(self.root),
                "--ext",
                "ts",
                "--ext",
                "ts,tsx",
            ]
        )
        self.assertIn("1 match(es) in 1 file(s)", err)

    def test_an_empty_ext_is_refused_not_silently_widened(self):
        """Symmetric with `--glob ''`: falling back to the default set on an
        empty `--ext` silently answers a question the caller did not ask."""
        with self.assertRaises(ss.SearchSourceError):
            self._capture(
                ["search_source.py", "needle", "--root", str(self.root), "--ext", ""]
            )

    def test_an_empty_dir_is_refused_not_silently_widened(self):
        with self.assertRaises(ss.SearchSourceError):
            self._capture(
                ["search_source.py", "needle", "--root", str(self.root), "--dir", ""]
            )

    def test_a_glob_matching_nothing_warns_rather_than_reading_as_a_negative(self):
        _, _, err = self._capture(
            [
                "search_source.py",
                "needle",
                "--root",
                str(self.root),
                "--glob",
                "does/not/exist.rs",
            ]
        )
        self.assertIn("--glob matched no files", err)

    def test_an_empty_glob_is_refused(self):
        with self.assertRaises(ss.SearchSourceError):
            self._capture(
                ["search_source.py", "needle", "--root", str(self.root), "--glob", ","]
            )

    def test_an_empty_string_glob_is_refused_not_silently_dropped(self):
        """`--glob ''` is falsy, so a truthiness test would skip the filter
        entirely and sweep the whole tree — the broad result --glob prevents."""
        with self.assertRaises(ss.SearchSourceError):
            self._capture(
                ["search_source.py", "needle", "--root", str(self.root), "--glob", ""]
            )

    def test_an_ext_drop_under_a_glob_says_so_rather_than_blaming_the_path(self):
        (self.root / "notes.md").write_text("needle\n", encoding="utf-8")
        _, _, err = self._capture(
            [
                "search_source.py",
                "needle",
                "--root",
                str(self.root),
                "--glob",
                "*.md",
                "--ext",
                "rs",
            ]
        )
        self.assertIn("--ext excluded all of them", err)
        self.assertNotIn("--glob matched no files", err)

    def test_a_glob_naming_a_pruned_path_says_so_rather_than_blaming_the_path(self):
        """`--glob sdk/idl/dropset.json` named a file that is really there; the
        old message ("matched no files") sent the reader to re-check a path
        sitting in plain sight, when the answer is that it is excluded."""
        (self.root / "Cargo.lock").write_text("needle\n", encoding="utf-8")
        _, _, err = self._capture(
            [
                "search_source.py",
                "needle",
                "--root",
                str(self.root),
                "--glob",
                "Cargo.lock",
                "--all-text",
            ]
        )
        self.assertIn("excluded as a generated family", err)
        self.assertIn("Cargo.lock", err)
        self.assertNotIn("--glob matched no files", err)

    def test_a_pruned_glob_is_reported_even_when_another_glob_matched(self):
        """The partial case, and the more dangerous one. Because globs now
        accumulate, `--glob live --glob pruned` is the encouraged spelling —
        and there the run returns results and reads as complete while a path
        the caller named by hand was never searched at all."""
        (self.root / "Cargo.lock").write_text("needle\n", encoding="utf-8")
        code, out, err = self._capture(
            [
                "search_source.py",
                "needle",
                "--root",
                str(self.root),
                "--glob",
                "a.rs",
                "--glob",
                "Cargo.lock",
                "--all-text",
                "--files-only",
            ]
        )
        # The live glob still returns its match...
        self.assertEqual(code, 0)
        self.assertEqual(set(out.split()), {"a.rs"})
        # ...and the pruned one is named rather than silently dropped.
        self.assertIn("excluded as a generated family", err)
        self.assertIn("Cargo.lock", err)

    def test_a_pruned_glob_survives_the_ext_excluded_everything_branch(self):
        """The last corner the nested form hid it in: another glob matched, but
        --ext filtered out every file it matched, so the run reports the --ext
        mismatch and nothing was searched — while the path the caller named by
        hand goes unmentioned."""
        (self.root / "Cargo.lock").write_text("needle\n", encoding="utf-8")
        (self.root / "notes.md").write_text("needle\n", encoding="utf-8")
        _, _, err = self._capture(
            [
                "search_source.py",
                "needle",
                "--root",
                str(self.root),
                "--glob",
                "Cargo.lock",
                "--glob",
                "notes.md",
                "--ext",
                "rs",
            ]
        )
        self.assertIn("--ext excluded all of them", err)
        self.assertIn("excluded as a generated family", err)
        self.assertIn("Cargo.lock", err)

    def test_no_pruned_warning_when_every_glob_was_searchable(self):
        _, _, err = self._capture(
            [
                "search_source.py",
                "needle",
                "--root",
                str(self.root),
                "--glob",
                "a.rs",
                "--files-only",
            ]
        )
        self.assertNotIn("excluded as a generated family", err)

    def test_a_glob_naming_a_genuinely_absent_path_still_blames_the_path(self):
        _, _, err = self._capture(
            [
                "search_source.py",
                "needle",
                "--root",
                str(self.root),
                "--glob",
                "Cargo.lock",
                "--all-text",
            ]
        )
        self.assertIn("--glob matched no files", err)
        self.assertNotIn("excluded as a generated family", err)

    def test_truncation_is_announced_on_stderr(self):
        (self.root / "many.rs").write_text("needle\n" * 5, encoding="utf-8")
        _, _, err = self._capture(
            ["search_source.py", "needle", "--root", str(self.root), "--max", "2"]
        )
        self.assertIn("NOT shown", err)

    def test_context_renumbers_and_separates(self):
        """The documented headline usage. Exercises print_result's context branch,
        not just the data search() returns."""
        (self.root / "ctx.rs").write_text(
            "one\ntwo\nneedle\nfour\nfive\n", encoding="utf-8"
        )
        _, out, _ = self._capture(
            [
                "search_source.py",
                "needle",
                "--root",
                str(self.root),
                "--context",
                "1",
            ]
        )
        self.assertIn("ctx.rs:2:two", out)
        self.assertIn("ctx.rs:3:needle", out)
        self.assertIn("ctx.rs:4:four", out)
        self.assertIn("--", out)

    def test_oversized_skip_is_announced_on_stderr(self):
        big = self.root / "big.rs"
        big.write_text("needle\n" * 400_000, encoding="utf-8")
        _, _, err = self._capture(
            ["search_source.py", "needle", "--root", str(self.root)]
        )
        self.assertIn("skipped as oversized", err)

    def test_ext_and_all_text_are_alternatives(self):
        with self.assertRaises(ss.SearchSourceError):
            ss.run(
                [
                    "search_source.py",
                    "needle",
                    "--root",
                    str(self.root),
                    "--ext",
                    "rs",
                    "--all-text",
                ]
            )


class AroundTests(unittest.TestCase):
    """``--around LINE`` prints one file's window, its matches marked."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        body = "".join(
            f"line {n}{' needle' if n in (9, 30) else ''}\n" for n in range(1, 41)
        )
        (self.root / "one.rs").write_text(body, encoding="utf-8")
        (self.root / "two.rs").write_text(body, encoding="utf-8")
        self.cwd = os.getcwd()
        os.chdir(self.root)
        self.addCleanup(os.chdir, self.cwd)

    def _run(self, argv):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = ss.run(["search_source.py"] + argv)
        return code, out.getvalue().splitlines(), err.getvalue()

    def test_the_window_is_numbered_and_bounded_by_the_span(self):
        code, lines, err = self._run(
            ["--around", "10", "--span", "2", "--glob", "one.rs"]
        )
        self.assertEqual(code, 0)
        self.assertEqual(
            lines,
            [
                f"one.rs:{n}:line {n}" + (" needle" if n == 9 else "")
                for n in range(8, 13)
            ],
        )
        self.assertIn("around 10 ±2 in one.rs (lines 8-12 of 40)", err)

    def test_the_default_span_is_fifteen_and_clips_at_the_file_s_ends(self):
        _, lines, err = self._run(["--around", "3", "--glob", "one.rs"])
        self.assertEqual(len(lines), 18)
        self.assertIn("(lines 1-18 of 40)", err)

    def test_a_pattern_marks_its_hits_and_counts_only_the_window(self):
        code, lines, err = self._run(
            ["needle", "--around", "10", "--span", "2", "--glob", "one.rs"]
        )
        self.assertEqual(code, 0)
        self.assertIn("one.rs:9:line 9 needle", lines)
        self.assertIn("one.rs-10-line 10", lines)
        self.assertIn("1 match(es) in the window", err)

    def test_no_hit_in_the_window_exits_one(self):
        code, _, err = self._run(
            ["needle", "--around", "20", "--span", "2", "--glob", "one.rs"]
        )
        self.assertEqual(code, 1)
        self.assertIn("0 match(es) in the window", err)

    def test_a_scope_that_is_not_one_file_is_refused(self):
        for scope in (["--glob", "*.rs"], ["--glob", "one.rs,two.rs"], []):
            with self.subTest(scope=scope):
                with self.assertRaisesRegex(ss.SearchSourceError, "exactly one file"):
                    self._run(["--around", "5", *scope])

    def test_a_single_file_dir_is_one_file_too(self):
        code, lines, _ = self._run(["--around", "5", "--span", "0", "--dir", "one.rs"])
        self.assertEqual((code, lines), (0, ["one.rs:5:line 5"]))

    def test_locations_and_a_negative_span_are_refused(self):
        for argv, message in (
            (["x", "--around", "5", "--locations", "--glob", "one.rs"], "alternatives"),
            (["--around", "5", "--span", "-1", "--glob", "one.rs"], "--span from 0"),
        ):
            with self.subTest(argv=argv):
                with self.assertRaisesRegex(ss.SearchSourceError, message):
                    self._run(argv)

    def test_conflicting_and_orphan_flags_are_refused(self):
        for argv, message in (
            (
                ["x", "--around", "5", "--context", "2", "--glob", "one.rs"],
                "alternatives",
            ),
            (
                ["x", "--around", "5", "--files-only", "--glob", "one.rs"],
                "alternatives",
            ),
            (["x", "--span", "4", "--glob", "one.rs"], "--around, which was not given"),
            (["--glob", "one.rs"], "pattern is required"),
            (["--around", "0", "--glob", "one.rs"], "line from 1"),
            (["--around", "41", "--glob", "one.rs"], "past the end"),
        ):
            with self.subTest(argv=argv):
                with self.assertRaisesRegex(ss.SearchSourceError, message):
                    self._run(argv)


class SingleFileContextRefusalTests(unittest.TestCase):
    """Once the scope is one named file, a wide context window is refused.

    Sweeping a named file buys its matched regions at an N-line markup, and on
    clustered matches the windows overlap toward buying the file outright — at a
    higher price than reading it. The existing density advisory is correct but
    arrives *with the result*, after the tokens are spent; this guard reads the
    arguments and fires before the work happens.
    """

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        (self.root / "one.rs").write_text("fn needle() {}\n", encoding="utf-8")
        (self.root / "two.rs").write_text("fn needle() {}\n", encoding="utf-8")
        self.cwd = os.getcwd()
        os.chdir(self.root)
        self.addCleanup(os.chdir, self.cwd)

    def _run(self, argv):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = ss.run(["search_source.py"] + argv)
        return code, out.getvalue() + err.getvalue()

    def test_a_single_file_glob_with_wide_context_is_CLAMPED_not_refused(self):
        # Clamp, not refuse: the cost is a function of match count, not scope,
        # so refusing rejected genuinely cheap calls and turned one call into
        # two. A refusal is also an unanswered question — the caller gets no
        # result at all.
        code, printed = self._run(["needle", "--glob", "one.rs", "--context", "6"])
        self.assertEqual(code, 0)
        self.assertIn("needle", printed)

    def test_the_clamp_says_what_it_did_and_why(self):
        _, printed = self._run(["needle", "--glob", "one.rs", "--context", "9"])
        self.assertIn("clamped", printed)
        self.assertIn("one.rs", printed)
        self.assertIn("--around <line>", printed)

    def test_the_clamp_note_rides_the_summary_line(self):
        # It used to be a trailing stderr write, while this tool's own comment
        # claimed it "says on the summary line what it did" — the code and the
        # comment disagreed. Two things went wrong with the trailing form: a
        # result clipped at the harness's tool-result cap kept the narrowed
        # output and lost the explanation, and a caller who had learned to read
        # the summary line for scope information did not find it there.
        _, printed = self._run(["needle", "--glob", "one.rs", "--context", "9"])
        summary = [
            ln for ln in printed.splitlines() if ln.startswith("search-source |")
        ]
        self.assertTrue(any("clamped" in ln for ln in summary))

    def test_the_clamp_actually_narrows_the_output(self):
        # The load-bearing property, actually asserted: an over-wide `--context`
        # must produce EXACTLY the output the limit produces, not merely exit 0.
        # Asserting only the exit code would pass against an implementation that
        # ignored the clamp entirely, which is the whole thing under test.
        def results(argv):
            # The clamp NOTE is expected to differ — it is the explanation, not
            # the result. Everything else must be byte-identical.
            #
            # It now rides the SUMMARY LINE rather than a trailing write, so it
            # can no longer be dropped line-wise: doing that would discard the
            # match counts along with it and the two runs would differ for a
            # reason the test does not mean to assert. Cut each line at the
            # first note marker instead, which keeps the counts and every
            # result line while dropping only the explanation.
            _, printed = self._run(argv)
            return [ln.split(" | NOTE:")[0] for ln in printed.splitlines()]

        wide = results(["needle", "--glob", "one.rs", "--context", "40"])
        at_limit = results(
            [
                "needle",
                "--glob",
                "one.rs",
                "--context",
                str(ss.SINGLE_FILE_CONTEXT_LIMIT),
            ]
        )
        self.assertEqual(wide, at_limit)
        self.assertNotEqual(
            wide, results(["needle", "--glob", "one.rs", "--context", "0"])
        )

    def test_a_narrow_context_on_one_file_is_allowed(self):
        code, _ = self._run(
            [
                "needle",
                "--glob",
                "one.rs",
                "--context",
                str(ss.SINGLE_FILE_CONTEXT_LIMIT),
            ]
        )
        self.assertEqual(code, 0)

    def test_files_only_is_always_allowed_however_wide_the_context(self):
        # --files-only prints no context at all, so the cost the guard exists to
        # stop cannot arise.
        code, _ = self._run(
            ["needle", "--glob", "one.rs", "--context", "40", "--files-only"]
        )
        self.assertEqual(code, 0)

    def test_a_wildcard_glob_is_not_a_single_file_scope(self):
        code, _ = self._run(["needle", "--glob", "*.rs", "--context", "6"])
        self.assertEqual(code, 0)

    def test_two_globs_are_not_a_single_file_scope(self):
        code, _ = self._run(
            ["needle", "--glob", "one.rs", "--glob", "two.rs", "--context", "6"]
        )
        self.assertEqual(code, 0)

    def test_a_glob_naming_no_existing_file_is_not_refused(self):
        # It resolves to nothing, so there is no file to slice-read instead.
        code, _ = self._run(["needle", "--glob", "absent.rs", "--context", "6"])
        self.assertEqual(code, 1)

    def test_single_file_scope_detects_a_dir_naming_one_file(self):
        self.assertEqual(ss.single_file_scope(None, ("one.rs",)), "one.rs")

    def test_single_file_scope_returns_none_for_a_directory(self):
        (self.root / "sub").mkdir()
        self.assertIsNone(ss.single_file_scope(None, ("sub",)))


class ContextDegradeTests(unittest.TestCase):
    """A `--context` sweep that would print a lot degrades to `--files-only`.

    The enforcement half of the two density advisories. Those are correct and
    well-worded, and they arrive with the payload already paid for — which is
    why four consecutive sessions read the rule, were warned at the moment it
    happened, and took the expensive form anyway. This fires before anything is
    printed. `--force-context` is the way past it.
    """

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        # Eight files, six well-separated matches each. The windows cannot merge
        # at --context 1, so this prints ~136 lines: past the threshold, and
        # spread across enough files that the single-file clamp cannot be what
        # is under test here.
        for n in range(8):
            body = [
                "fn needle() {}" if line % 5 == 0 else f"// filler {line}"
                for line in range(30)
            ]
            (self.root / f"f{n}.rs").write_text(
                "\n".join(body) + "\n", encoding="utf-8"
            )
        self.cwd = os.getcwd()
        os.chdir(self.root)
        self.addCleanup(os.chdir, self.cwd)

    def _run(self, argv):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = ss.run(["search_source.py"] + argv)
        return code, out.getvalue() + err.getvalue()

    def test_a_large_context_sweep_degrades_to_files_only(self):
        # The load-bearing property: the windows are not printed. Asserting only
        # that the note appears would pass against an implementation that warned
        # and emitted them anyway, which is precisely the behavior being fixed.
        _, printed = self._run(["needle", "--context", "1"])
        self.assertIn("DEGRADED", printed)
        self.assertIn("f0.rs", printed)
        self.assertNotIn("// filler", printed)

    def test_force_context_prints_the_windows_anyway(self):
        _, printed = self._run(["needle", "--context", "1", "--force-context"])
        self.assertNotIn("DEGRADED", printed)
        self.assertIn("// filler", printed)

    def test_a_small_context_sweep_is_untouched(self):
        # One file's worth is ~17 lines, well under the threshold. The degrade
        # must not fire on the ordinary case it is not aimed at.
        _, printed = self._run(["needle", "--context", "1", "--glob", "f0.rs"])
        self.assertNotIn("DEGRADED", printed)
        self.assertIn("// filler", printed)

    def test_the_degrade_note_names_the_escape_hatch(self):
        _, printed = self._run(["needle", "--context", "1"])
        self.assertIn("--force-context", printed)

    def test_the_degrade_states_the_line_count_it_avoided(self):
        # The number is the entire argument for degrading, so it is reported
        # rather than left as an assertion the caller has to take on trust.
        _, printed = self._run(["needle", "--context", "1"])
        self.assertRegex(printed, r"would have printed \d+ lines")

    def test_an_unscoped_sweep_that_spreads_degrades_regardless_of_size(self):
        """The line-count degrade only fires once a sweep is already expensive,
        so a first, blind `--context` sweep is caught after it has been paid
        for. Spread is the signal that the caller did not know where to look —
        which makes it a WHERE question, whatever it costs."""
        # One match per file across eight files: few printed lines, wide spread.
        for n in range(8):
            (self.root / f"g{n}.rs").write_text("fn marker() {}\n", encoding="utf-8")
        _, printed = self._run(["marker", "--context", "1"])
        self.assertIn("SPREAD", printed)
        self.assertIn("g0.rs", printed)
        self.assertNotIn("fn marker", printed)

    def test_a_narrow_context_sweep_is_left_alone(self):
        """Spread, not scope: a two-file read is cheap and may genuinely be an
        adjudication, so degrading it would cost a re-run to buy nothing the
        size degrade was not already catching."""
        (self.root / "one.rs").write_text("fn solo() {}\n", encoding="utf-8")
        (self.root / "two.rs").write_text("fn solo() {}\n", encoding="utf-8")
        _, printed = self._run(["solo", "--context", "1"])
        self.assertNotIn("SPREAD", printed)
        self.assertIn("fn solo", printed)

    def test_a_glob_scoped_spread_sweep_degrades_too(self):
        """Scoping used to exempt a spread sweep, and that exemption was where
        the measured misses lived: a crate-narrowed `--context` over four
        files, under the line threshold, consumed for a location question.

        The glob must still match ALL eight files, or the count alone would
        hold the degrade off and the scope clause would go untested.
        """
        for n in range(8):
            (self.root / f"h{n}.rs").write_text("fn tag() {}\n", encoding="utf-8")
        _, printed = self._run(["tag", "--context", "1", "--glob", "h*.rs"])
        self.assertIn("SPREAD", printed)
        self.assertNotIn("fn tag", printed)

    def test_a_dir_scoped_spread_sweep_degrades_too(self):
        (self.root / "sub").mkdir()
        for n in range(8):
            (self.root / "sub" / f"d{n}.rs").write_text(
                "fn dtag() {}\n", encoding="utf-8"
            )
        _, printed = self._run(["dtag", "--context", "1", "--dir", "sub"])
        self.assertIn("SPREAD", printed)
        self.assertNotIn("fn dtag", printed)

    def test_the_spread_threshold_is_exclusive_at_its_boundary(self):
        """`> SPREAD_DEGRADE_FILES` means 3 files stay verbose and 4 degrade —
        the one value a future edit is most likely to move by one."""
        self.assertEqual(ss.SPREAD_DEGRADE_FILES, 3)
        for n in range(3):
            (self.root / f"c{n}.rs").write_text("fn ctag() {}\n", encoding="utf-8")
        for n in range(4):
            (self.root / f"b{n}.rs").write_text("fn etag() {}\n", encoding="utf-8")

        _, at_limit = self._run(["ctag", "--context", "1"])
        self.assertNotIn("SPREAD", at_limit)
        self.assertIn("fn ctag", at_limit)

        _, over = self._run(["etag", "--context", "1"])
        self.assertIn("SPREAD", over)

    def test_force_context_overrides_the_spread_degrade(self):
        """Unlike the single-file clamp, this one IS overridable — a spread
        adjudication read is unusual rather than impossible."""
        for n in range(8):
            (self.root / f"k{n}.rs").write_text("fn ovr() {}\n", encoding="utf-8")
        _, printed = self._run(["ovr", "--context", "1", "--force-context"])
        self.assertNotIn("SPREAD", printed)
        self.assertIn("fn ovr", printed)

    def _dense(self, name, matches):
        # Matches every other line, so --context 1 windows merge into one block:
        # under the line threshold, which keeps the size degrade out of it.
        body = []
        for k in range(matches):
            body += [f"fn {name}_{k}() {{}}", f"// gap {k}"]
        (self.root / f"{name}.rs").write_text("\n".join(body) + "\n", encoding="utf-8")

    def test_a_dense_sweep_drops_context_and_keeps_the_match_lines(self):
        """The density advisory was consumed anyway on calls already clamped to
        one file, so it acts now. It keeps the match lines rather than going
        `--files-only`: the caller scoped to this file already, and what a
        slice-read needs from here is the offsets."""
        self._dense("dense", ss.DENSITY_DEGRADE_MATCHES)
        _, printed = self._run(["fn dense", "--context", "1", "--glob", "dense.rs"])
        self.assertIn("DROPPED", printed)
        self.assertIn("dense.rs:1:fn dense_0", printed)
        self.assertNotIn("// gap", printed)

    def test_a_sparse_single_file_sweep_keeps_its_context(self):
        self._dense("sparse", ss.DENSITY_DEGRADE_MATCHES - 1)
        _, printed = self._run(["fn sparse", "--context", "1", "--glob", "sparse.rs"])
        self.assertNotIn("DROPPED", printed)
        self.assertIn("// gap", printed)

    def test_force_context_overrides_the_density_drop(self):
        self._dense("forced", ss.DENSITY_DEGRADE_MATCHES)
        _, printed = self._run(
            ["fn forced", "--context", "1", "--glob", "forced.rs", "--force-context"]
        )
        self.assertNotIn("DROPPED", printed)
        self.assertIn("// gap", printed)

    def test_a_scope_that_resolves_to_one_file_is_clamped(self):
        """`--dir X --glob lib.rs` names no single path, so the argument check
        cannot see it — yet the measured miss was exactly that: `--context 6`
        over one file, honoured in full, with no notice."""
        (self.root / "crate").mkdir()
        (self.root / "crate" / "lib.rs").write_text(
            "\n".join(["fn needle() {}"] + [f"// tail {k}" for k in range(8)]) + "\n",
            encoding="utf-8",
        )
        _, printed = self._run(
            ["needle", "--context", "6", "--dir", "crate", "--glob", "lib.rs"]
        )
        self.assertIn("clamped", printed)
        self.assertIn("// tail 1", printed)
        self.assertNotIn("// tail 2", printed)

    def test_an_unscoped_sweep_landing_in_one_file_is_not_clamped(self):
        (self.root / "lone.rs").write_text(
            "\n".join(["fn lone() {}"] + [f"// tail {k}" for k in range(8)]) + "\n",
            encoding="utf-8",
        )
        _, printed = self._run(["fn lone", "--context", "6"])
        self.assertNotIn("clamped", printed)
        self.assertIn("// tail 5", printed)

    def test_density_counts_across_up_to_three_files(self):
        # Pins `<= SPREAD_DEGRADE_FILES` on the density side: a `== 1` key would
        # leave this shape — the same overlap, split three ways — verbose.
        for n in range(3):
            self._dense(f"tri{n}", 4)
        _, printed = self._run(["fn tri", "--context", "1"])
        self.assertIn("DROPPED", printed)
        self.assertIn("cluster in 3 files", printed)
        self.assertNotIn("// gap", printed)

    def test_dense_matches_over_four_files_spread_rather_than_drop(self):
        for n in range(4):
            self._dense(f"quad{n}", 3)
        _, printed = self._run(["fn quad", "--context", "1"])
        self.assertIn("SPREAD", printed)
        self.assertNotIn("DROPPED", printed)

    def test_a_resolved_clamp_and_the_density_drop_both_report(self):
        # The measured-miss shape: one file reached by a wildcard, a wide window,
        # many matches. Both notes must survive on the one summary line.
        self._dense("both", ss.DENSITY_DEGRADE_MATCHES)
        _, printed = self._run(["fn both", "--context", "6", "--glob", "bo*.rs"])
        self.assertIn("clamped", printed)
        self.assertIn("DROPPED", printed)
        self.assertIn("both.rs:1:fn both_0", printed)
        self.assertNotIn("// gap", printed)

    def test_files_only_bypasses_the_resolved_clamp(self):
        (self.root / "crate").mkdir()
        (self.root / "crate" / "lib.rs").write_text(
            "fn needle() {}\n", encoding="utf-8"
        )
        _, printed = self._run(
            [
                "needle",
                "--context",
                "6",
                "--dir",
                "crate",
                "--glob",
                "lib.rs",
                "--files-only",
            ]
        )
        self.assertNotIn("clamped", printed)

    def test_a_plain_spread_search_without_context_stays_verbose(self):
        # The spread degrade is about context windows; a bare multi-file search
        # must keep printing its match lines.
        for n in range(8):
            (self.root / f"z{n}.rs").write_text("fn zero() {}\n", encoding="utf-8")
        _, printed = self._run(["fn zero"])
        self.assertNotIn("SPREAD", printed)
        self.assertIn("z0.rs:1:fn zero", printed)

    def test_a_max_bounded_sweep_keeps_its_context(self):
        # Density keys on what prints: `--max 3` already bounds the windows, so
        # the twelve matches the file holds are not what the caller pays for.
        self._dense("capped", 12)
        _, printed = self._run(
            ["fn capped", "--context", "1", "--glob", "capped.rs", "--max", "3"]
        )
        self.assertNotIn("DROPPED", printed)
        self.assertIn("// gap", printed)

    def test_an_explicit_files_only_is_not_relabelled_a_degrade(self):
        # --files-only was already the cheap form; reporting it back as DEGRADED
        # would describe the caller's own choice as the tool overriding them.
        _, printed = self._run(["needle", "--context", "1", "--files-only"])
        self.assertNotIn("DEGRADED", printed)

    def test_the_degrade_note_rides_the_summary_line(self):
        # Not a trailing write. A result clipped at the harness's tool-result cap
        # would otherwise keep the narrowed output and lose the explanation for
        # it, which is exactly backwards.
        _, printed = self._run(["needle", "--context", "1"])
        summary = [
            ln for ln in printed.splitlines() if ln.startswith("search-source |")
        ]
        self.assertTrue(any("DEGRADED" in ln for ln in summary))

    def test_a_degraded_run_still_exits_zero_on_matches(self):
        code, _ = self._run(["needle", "--context", "1"])
        self.assertEqual(code, 0)


class AlternationBranchTests(unittest.TestCase):
    def test_a_bre_alternation_yields_its_first_branch(self):
        self.assertEqual(ss.first_alternation_branch(r"alpha\|beta"), "alpha")

    def test_a_python_alternation_is_not_probed(self):
        # A plain `|` already means alternation here, so a zero from one is an
        # ordinary absence. Probing it would fire on nearly every empty search.
        self.assertIsNone(ss.first_alternation_branch("alpha|beta"))

    def test_a_pattern_without_alternation_is_not_probed(self):
        self.assertIsNone(ss.first_alternation_branch("alpha"))

    def test_a_branch_carrying_a_special_regex_character_is_not_probed(self):
        # Keeps the probe a cheap literal check rather than a second guess.
        self.assertIsNone(ss.first_alternation_branch(r"^al.*pha\|beta"))
        self.assertIsNone(ss.first_alternation_branch(r"(alpha)\|beta"))

    def test_an_empty_first_branch_is_not_probed(self):
        self.assertIsNone(ss.first_alternation_branch(r"\|beta"))

    def test_an_ANCHORED_branch_is_probed(self):
        # The case the exclusion list used to silence, and the one that matters
        # most: a section map is anchored by construction, and is the pattern most
        # likely to be written with BRE separators. `^` and `$` mean the same in
        # both dialects, so probing them asks exactly the intended question.
        # The branch comes back `strip`ped, so `^fn ` probes as `^fn` — a
        # slightly BROADER probe, which is harmless: a `\|` never means
        # alternation in Python, so the mistake is certain however wide the
        # probe, and widening it can only make the hint more likely to appear.
        self.assertEqual(ss.first_alternation_branch(r"^fn \|^impl "), "^fn")
        self.assertEqual(ss.first_alternation_branch(r"alpha$\|beta$"), "alpha$")

    def test_grouping_and_quantifiers_still_disqualify_a_branch(self):
        # These genuinely differ between the dialects — BRE reads a bare `(` as a
        # literal — so the probe would be answering a different question.
        # Each special character is appended rather than infixed, so the fixtures
        # do not manufacture word fragments for the spell checker to flag.
        for pattern in (
            r"(alpha)\|beta",
            r"alpha*\|beta",
            r"alpha+\|beta",
            r"alpha?\|beta",
            r"alpha[ab]\|beta",
            r"alpha{2}\|beta",
        ):
            self.assertIsNone(ss.first_alternation_branch(pattern), pattern)

    def test_the_hint_rewrites_every_separator(self):
        self.assertEqual(ss.alternation_hint(r"a\|b\|c"), "a|b|c")


class CommentMarkerBranchTests(unittest.TestCase):
    def test_a_doc_comment_branch_is_found(self):
        self.assertEqual(ss.comment_marker_branches("^fn |^///|^impl "), ["^///"])

    def test_every_unambiguous_marker_family(self):
        for marker in ("///", "//!", "//", "%", ";"):
            with self.subTest(marker=marker):
                self.assertEqual(
                    ss.comment_marker_branches(f"^fn |^{marker}"), [f"^{marker}"]
                )

    def test_a_rust_attribute_is_a_declaration_not_a_comment(self):
        # `^#[test]` is part of the declaration shape a Rust map wants.
        self.assertEqual(ss.comment_marker_branches(r"^fn |^#\[test\]"), [])
        self.assertEqual(ss.comment_marker_branches("^fn |^#[test]"), [])

    def test_a_hash_is_a_comment_on_source_and_a_heading_on_prose(self):
        # The same branch, opposite verdicts — on a markdown sweep `^#` IS the
        # declaration shape, because a heading is a document's declaration.
        self.assertEqual(ss.comment_marker_branches("^rule:|^# "), ["^# "])
        self.assertEqual(ss.comment_marker_branches("^rule:|^# ", prose=True), [])

    def test_a_single_branch_pattern_is_never_flagged(self):
        # One anchored `^///` is a deliberate search for doc-comment lines.
        # Only an alternation is a section map.
        self.assertEqual(ss.comment_marker_branches("^///"), [])
        self.assertEqual(ss.comment_marker_branches("^# "), [])

    def test_an_unanchored_marker_is_not_judged(self):
        # An unanchored `#` is an ordinary substring search.
        self.assertEqual(ss.comment_marker_branches("fn |# "), [])

    def test_several_offenders_are_all_reported(self):
        self.assertEqual(ss.comment_marker_branches("^fn |^///|^//!"), ["^///", "^//!"])


class ProseScopeTests(unittest.TestCase):
    """Which scopes make `^#` a heading rather than a comment marker.

    `--glob` is the case that was missing: naming a markdown file by path is
    about as unambiguous as a scope gets, and the refusal fired on the one
    pattern that is correct there.
    """

    def test_all_text_is_prose(self):
        self.assertTrue(ss.is_prose_scope(True, None, None))

    def test_a_prose_ext_is_prose(self):
        self.assertTrue(ss.is_prose_scope(False, ["md"], None))
        self.assertTrue(ss.is_prose_scope(False, [".md"], None))

    def test_a_source_ext_is_not_prose(self):
        self.assertFalse(ss.is_prose_scope(False, ["rs"], None))

    def test_a_glob_naming_a_markdown_file_is_prose(self):
        self.assertTrue(ss.is_prose_scope(False, None, ["docs/ci/README.md"]))

    def test_a_globstar_markdown_glob_is_prose(self):
        self.assertTrue(ss.is_prose_scope(False, None, ["docs/**/*.md"]))

    def test_a_rust_glob_is_not_prose(self):
        self.assertFalse(ss.is_prose_scope(False, None, ["programs/**/*.rs"]))

    def test_a_glob_with_no_extension_is_not_prose(self):
        # A directory-shaped glob says nothing about the file kind.
        self.assertFalse(ss.is_prose_scope(False, None, ["docs/**"]))

    def test_a_dotted_directory_segment_does_not_count(self):
        # The suffix is read from the LAST segment, so `docs.md/x` is not prose.
        self.assertFalse(ss.is_prose_scope(False, None, ["docs.md/thing"]))

    def test_a_mixed_scope_resolves_toward_prose(self):
        # `any`, matching how `--ext` already behaved; `--force-comments` covers
        # the genuinely ambiguous case.
        self.assertTrue(ss.is_prose_scope(False, None, ["a.rs", "b.md"]))

    def test_no_scope_at_all_is_not_prose(self):
        self.assertFalse(ss.is_prose_scope(False, None, None))
        self.assertFalse(ss.is_prose_scope(False, (), ()))


class ProseRootTests(unittest.TestCase):
    """A `--dir` wholly under a prose root searches markdown by default; one
    session re-ran four searches because the bare form skipped it."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        for rel in ("docs/conventions/a.md", ".claude/skills/x/SKILL.md"):
            path = self.root / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("needle here\n", encoding="utf-8")
        (self.root / "programs").mkdir()
        (self.root / "programs" / "notes.md").write_text("needle\n", encoding="utf-8")
        (self.root / "programs" / "lib.rs").write_text("// needle\n", encoding="utf-8")

    def test_the_roots_and_their_subtrees_count_and_others_do_not(self):
        self.assertTrue(ss.in_prose_roots(["docs"]))
        self.assertTrue(ss.in_prose_roots(["./docs/conventions/"]))
        self.assertTrue(ss.in_prose_roots([".claude/skills", ".claude/shared"]))
        self.assertFalse(ss.in_prose_roots(["docs-site"]))
        self.assertFalse(ss.in_prose_roots([".claude/tools"]))
        self.assertFalse(ss.in_prose_roots(["docs", "programs"]))
        self.assertFalse(ss.in_prose_roots(None))

    def test_a_prose_root_finds_markdown_without_ext_and_drops_the_note(self):
        out = ss.search("needle", self.root, dirs=["docs", ".claude/skills"])
        self.assertEqual(out["total"], 2)
        self.assertFalse(out["narrowed_by_default"])

    def test_a_mixed_scope_keeps_the_source_set(self):
        out = ss.search("needle", self.root, dirs=["docs", "programs"])
        self.assertEqual(out["files"], ["programs/lib.rs"])
        self.assertTrue(out["narrowed_by_default"])

    def test_an_explicit_ext_still_wins(self):
        out = ss.search("needle", self.root, dirs=["docs"], extensions=("rs",))
        self.assertEqual(out["total"], 0)


class CommentMarkerRefusalTests(unittest.TestCase):
    """A section map with a comment-marker branch is refused BEFORE the search.

    Refused rather than warned, because an advisory can only arrive with the
    payload already paid for and the payload is the harm — such a map comes back
    roughly as large as the region it was meant to help choose. The rule was
    already written in two places and violated by sessions that had read it.
    """

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        (self.root / "a.rs").write_text("/// doc\nfn thing() {}\n", encoding="utf-8")
        self.cwd = os.getcwd()
        os.chdir(self.root)
        self.addCleanup(os.chdir, self.cwd)

    def _run(self, argv):
        """Run the CLI the way `main` does — catching the refusal it raises."""
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            try:
                code = ss.run(["search_source.py"] + argv)
            except ss.SearchSourceError as exc:
                print(f"error: {exc}", file=err)
                code = 1
        return code, out.getvalue() + err.getvalue()

    def test_the_refusal_names_the_branch_and_the_alternative(self):
        code, printed = self._run(["^fn |^///"])
        self.assertEqual(code, 1)
        self.assertIn("^///", printed)
        self.assertIn("DECLARATION shape only", printed)
        self.assertIn("--force-comments", printed)

    def test_nothing_is_searched_when_it_refuses(self):
        # The load-bearing property: no results are printed. A warning that still
        # emitted them would be the behavior being fixed.
        _, printed = self._run(["^fn |^///"])
        self.assertNotIn("a.rs:", printed)

    def test_force_comments_searches_anyway(self):
        code, printed = self._run(["^fn |^///", "--force-comments"])
        self.assertEqual(code, 0)
        self.assertIn("a.rs", printed)

    def test_a_declaration_only_map_is_untouched(self):
        code, printed = self._run(["^fn |^impl "])
        self.assertEqual(code, 0)
        self.assertIn("fn thing", printed)

    def test_fixed_mode_is_not_judged(self):
        # Under --fixed the pattern is a literal, so there is no alternation to
        # judge. Assert it is not a REFUSAL rather than asserting the exit code,
        # which would pass for the unrelated reason that the literal matches
        # nothing.
        _, printed = self._run(["^fn |^///", "--fixed"])
        self.assertNotIn("DECLARATION shape only", printed)

    def test_a_markdown_glob_is_not_refused(self):
        # The wiring, not the predicate: `is_prose_scope` is unit-tested above,
        # but the bug was that `main` never passed `globs` to it, so a heading
        # map scoped by path was refused. Assert the absence of the REFUSAL
        # rather than a match, so the test cannot pass because the file is empty.
        (self.root / "d.md").write_text("# Title\n## Sub\n", encoding="utf-8")
        code, printed = self._run(["^#|^##", "--glob", "d.md"])
        self.assertNotIn("DECLARATION shape only", printed)
        self.assertEqual(code, 0)
        self.assertIn("Title", printed)

    def test_a_rust_glob_is_still_refused(self):
        # The other half: widening the prose signal must not disarm the guard on
        # the scope it was written for.
        code, printed = self._run(["^fn |^///", "--glob", "a.rs"])
        self.assertEqual(code, 1)
        self.assertIn("DECLARATION shape only", printed)


class ZeroResultDialectTests(unittest.TestCase):
    """A zero result from a wrong-dialect pattern says so, with evidence.

    The worst false-negative shape, because it does not look like one: a refusal
    is visibly a refusal, while this is a well-formed answer. Measured — a `\\|`
    sweep returned `0 match(es) in 0 file(s)` for a symbol present in four files,
    and the note that did print blamed the extension set, steering toward a
    second wrong retry. It licenses deletions, which is why it is worth a probe.
    """

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        (self.root / "a.rs").write_text("fn open_window() {}\n", encoding="utf-8")
        self.cwd = os.getcwd()
        os.chdir(self.root)
        self.addCleanup(os.chdir, self.cwd)

    def _run(self, argv):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = ss.run(["search_source.py"] + argv)
        return code, out.getvalue() + err.getvalue()

    def test_a_bre_alternation_zero_is_flagged_with_the_matching_branch(self):
        code, printed = self._run([r"open_window\|open_tabs", "--files-only"])
        self.assertEqual(code, 1)
        self.assertIn("ALTERNATION did not parse", printed)
        self.assertIn("open_window", printed)
        # The corrected pattern is handed over, not merely described.
        self.assertIn("open_window|open_tabs", printed)

    def test_the_warning_precedes_the_misleading_extension_note(self):
        # The measured harm was ordering: the extension note blamed the wrong
        # cause, and a clipped summary keeps its head.
        _, printed = self._run([r"open_window\|open_tabs", "--files-only"])
        self.assertLess(
            printed.index("ALTERNATION did not parse"),
            printed.index("searched the source set only"),
        )

    def test_a_genuine_absence_is_not_flagged(self):
        # The probe must stay quiet when the zero is real, in both dialects.
        for pattern in (r"zzz_absent\|zzz_missing", "zzz_absent|zzz_missing"):
            with self.subTest(pattern=pattern):
                _, printed = self._run([pattern, "--files-only"])
                self.assertNotIn("ALTERNATION did not parse", printed)

    def test_a_matching_sweep_is_not_flagged(self):
        _, printed = self._run(["open_window", "--files-only"])
        self.assertNotIn("ALTERNATION did not parse", printed)

    def test_fixed_string_mode_is_not_probed(self):
        # Under --fixed a backslash-pipe is a legitimate literal to search for,
        # so a zero means what it says.
        _, printed = self._run([r"open_window\|open_tabs", "--fixed", "--files-only"])
        self.assertNotIn("ALTERNATION did not parse", printed)


class PatternShapeTests(unittest.TestCase):
    """Output modes and pattern-precision guards beside width and scope.

    Each one either refuses a section-map shape the docs forbid (an indented
    branch), narrows the output to what the question needs (`--locations`,
    `--skip-frontmatter`), or reports with a count when the pattern itself was
    imprecise (a short token inside longer words, a lowercase sweep that misses
    SCREAMING_CASE).
    """

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.cwd = os.getcwd()
        os.chdir(self.root)
        self.addCleanup(os.chdir, self.cwd)

    def _write(self, name, text):
        (self.root / name).write_text(text, encoding="utf-8")

    def _run(self, argv):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = ss.run(["search_source.py"] + argv)
        return code, out.getvalue() + err.getvalue()

    def test_an_indented_branch_in_a_section_map_is_refused(self):
        self._write("t.py", "class A:\n    def m(self):\n        pass\n")
        with self.assertRaisesRegex(
            ss.SearchSourceError, "indented-line branch.*--force-indented"
        ):
            self._run(["^class |^    def ", "--glob", "t.py"])

    def test_regex_indent_spellings_are_refused_too(self):
        self.assertEqual(
            ss.indented_declaration_branches(r"^fn |^\s+fn |^\tdef "),
            [r"^\s+fn ", r"^\tdef "],
        )

    def test_a_lone_indented_branch_is_a_deliberate_search(self):
        self._write("t.py", "class A:\n    def m(self):\n        pass\n")
        code, printed = self._run(["^    def ", "--glob", "t.py"])
        self.assertEqual(code, 0)
        self.assertIn("t.py:2:", printed)

    def test_force_indented_lifts_the_refusal(self):
        self._write("t.py", "class A:\n    def m(self):\n        pass\n")
        code, printed = self._run(
            ["^class |^    def ", "--glob", "t.py", "--force-indented"]
        )
        self.assertEqual(code, 0)
        self.assertIn("t.py:2:", printed)

    def test_locations_prints_path_and_line_only(self):
        self._write("a.rs", "fn needle() {}\n// gap\nfn needle_two() {}\n")
        _, printed = self._run(["needle", "--locations"])
        self.assertIn("a.rs:1\n", printed)
        self.assertIn("a.rs:3\n", printed)
        self.assertNotIn("fn needle", printed)

    def test_locations_refuses_a_context_width_and_files_only(self):
        self._write("a.rs", "fn needle() {}\n")
        with self.assertRaisesRegex(ss.SearchSourceError, "nothing to widen"):
            ss.run(["search_source.py", "needle", "--locations", "--context", "2"])
        with self.assertRaisesRegex(ss.SearchSourceError, "are alternatives"):
            ss.run(["search_source.py", "needle", "--locations", "--files-only"])

    def test_locations_honours_max(self):
        self._write("a.rs", "fn needle() {}\nfn needle_two() {}\n")
        _, printed = self._run(["needle", "--locations", "--max", "1"])
        self.assertIn("a.rs:1\n", printed)
        self.assertNotIn("a.rs:2\n", printed)

    def test_an_optional_indent_branch_is_not_refused(self):
        # `^\s*$` and `^ *` also match column zero, so they do not reach past
        # the declarations the way a mandatory indent does.
        self.assertEqual(
            ss.indented_declaration_branches(r"^\s*$|^ *#|^[ \t]?x|^def "), []
        )
        self.assertEqual(
            ss.indented_declaration_branches("^def | ^\tdef|^[ ]+x"),
            ["^\tdef", "^[ ]+x"],
        )

    def test_fixed_skips_the_indented_refusal(self):
        self._write("t.py", "class A:\n    def m(self):\n")
        code, _ = self._run(["^class |^    def ", "--glob", "t.py", "--fixed"])
        self.assertEqual(code, 1)  # a literal search that matches nothing

    def test_frontmatter_is_only_skipped_in_markdown(self):
        self._write("c.yml", "---\npromote: 1\n---\n")
        _, printed = self._run(["promote", "--glob", "c.yml", "--skip-frontmatter"])
        self.assertIn("c.yml:2:", printed)
        self.assertNotIn("frontmatter were skipped", printed)

    def test_skipped_frontmatter_is_not_counted_and_does_not_fake_a_dialect_error(
        self,
    ):
        # A BRE alternation whose only hits sit in frontmatter: under the flag
        # the zero is genuine, and the dialect probe must skip frontmatter too
        # rather than "prove" a broken alternation from the skipped line.
        self._write("SKILL.md", "---\ndescription: promote\n---\nbody\n")
        _, printed = self._run(
            [r"promote\|demote", "--glob", "SKILL.md", "--skip-frontmatter"]
        )
        self.assertIn("0 match(es)", printed)
        self.assertNotIn("ALTERNATION did not parse", printed)

    def test_skip_frontmatter_drops_the_description_line_and_counts_it(self):
        self._write(
            "SKILL.md",
            "---\nname: x\ndescription: promote the rule\n---\n\npromote here\n",
        )
        _, printed = self._run(["promote", "--glob", "SKILL.md", "--skip-frontmatter"])
        self.assertIn("SKILL.md:6:promote here", printed)
        self.assertNotIn("SKILL.md:3:", printed)
        self.assertIn("1 match(es) inside YAML frontmatter", printed)

    def test_frontmatter_is_kept_without_the_flag(self):
        self._write("SKILL.md", "---\ndescription: promote\n---\npromote\n")
        _, printed = self._run(["promote", "--glob", "SKILL.md"])
        self.assertIn("SKILL.md:2:", printed)

    def test_an_unclosed_fence_is_not_frontmatter(self):
        self.assertEqual(ss.frontmatter_end(["---", "promote"]), -1)

    def test_a_short_token_inside_longer_words_says_to_anchor_it(self):
        self._write("Makefile", "\tpython3 a.py\n\tpython3 b.py\nPYTH = pyth\n")
        _, printed = self._run(["pyth", "--glob", "Makefile"])
        self.assertIn("2 of 3 match(es) are the token inside a longer word", printed)
        self.assertIn(r"\bpyth\b", printed)

    def test_a_token_mostly_matching_whole_words_is_left_alone(self):
        self._write("a.rs", "let pyth = 1;\nlet pyth = 2;\nlet python = 3;\n")
        _, printed = self._run(["pyth", "--glob", "a.rs"])
        self.assertNotIn("inside a longer word", printed)

    def test_half_the_matches_inside_words_is_enough_to_note(self):
        # Pins `>=` at the boundary: 1 of 2.
        self._write("a.rs", "let pyth = 1;\nlet python = 2;\n")
        _, printed = self._run(["pyth", "--glob", "a.rs"])
        self.assertIn("1 of 2 match(es)", printed)

    def test_the_prefix_probe_is_skipped_under_fixed(self):
        self._write("Makefile", "\tpython3 a.py\n\tpython3 b.py\n")
        _, printed = self._run(["pyth", "--glob", "Makefile", "--fixed"])
        self.assertNotIn("inside a longer word", printed)

    def test_a_multi_token_suggestion_keeps_every_branch(self):
        self._write("Makefile", "\tpython3 a.py\n\tpython3 b.py\n")
        _, printed = self._run(["pyth|rsx", "--glob", "Makefile"])
        self.assertIn(r"\b(?:pyth|rsx)\b", printed)

    def test_a_long_or_regex_pattern_is_not_probed_for_prefixes(self):
        self.assertEqual(ss.short_token_branches("buffer"), ["buffer"])
        self.assertIsNone(ss.short_token_branches("buffers"))
        self.assertIsNone(ss.short_token_branches(r"pyth|\bfoo"))
        self.assertEqual(ss.short_token_branches("pyth|PYTH"), ["pyth", "PYTH"])

    def test_a_lowercase_scoped_sweep_reports_missed_screaming_case(self):
        # The measured trap: the constant's lowercase VALUE matches, so the
        # sweep looks like it reached the identifier when it did not.
        self._write(
            "a.py",
            'SUBSTRATE_DIR = "session-substrate"\n'
            "choices = (SUBSTRATE_BEDROCK, SUBSTRATE_SEAT)\n",
        )
        _, printed = self._run(["substrate", "--glob", "a.py"])
        self.assertIn("--ignore-case matches 1 more line(s)", printed)

    def test_the_case_probe_skips_unscoped_and_mixed_case(self):
        self._write("a.py", "SUBSTRATE = 'substrate'\nSUBSTRATE_SEAT = 1\n")
        for argv in (["substrate"], ["Substrate", "--glob", "a.py"]):
            _, printed = self._run(argv)
            self.assertNotIn("--ignore-case matches", printed, argv)

    def test_escapes_do_not_count_as_uppercase(self):
        self.assertTrue(ss.case_blind_pattern(r"\bsubstrate\S"))
        self.assertFalse(ss.case_blind_pattern("SUBSTRATE"))

    def test_a_character_class_is_a_deliberate_case_choice(self):
        self.assertFalse(ss.case_blind_pattern("[a-z_]+"))
        # An escaped bracket is a literal, so the probe still applies.
        self.assertTrue(ss.case_blind_pattern(r"foo\[0\]"))

    def test_an_optional_brace_indent_is_not_refused(self):
        self.assertEqual(ss.indented_declaration_branches(r"^\s{,4}def|^class "), [])

    def test_under_fixed_a_backslash_is_text_not_an_escape(self):
        self.assertFalse(ss.case_blind_pattern(r"c:\Users", fixed=True))
        self.assertTrue(ss.case_blind_pattern("[x]", fixed=True))


if __name__ == "__main__":
    unittest.main()
