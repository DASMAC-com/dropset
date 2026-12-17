"""Stdlib ``unittest`` tests for the review-summary renderer."""

from __future__ import annotations

import copy
import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

import review_summary as rs

FACTS = {
    "tag": "ENG-1977",
    "checklist": [{"item": "Part 1", "status": "addressed"}],
    "tier": "meta",
    "tier_proposed": "meta",
    "lenses_ran": ["correctness", "completeness"],
    "lenses_skipped": [{"lens": "style", "reason": "meta-work"}],
    "cross_check": "ran",
    "overlap": "none",
    "lint": {"status": "pass", "detail": ""},
    "artifacts": {"status": "clean", "detail": ""},
    "tests": {"make tools-tests": "pass", "make test": "unverified"},
    "title": "pass",
    "freshness": "in sync",
    "skip_list": "skipped (surface gate)",
    "findings": {"found": 2, "fixed": 2, "blocking_open": 0},
    "fix_cycles": 1,
    "warnings": [],
    "ready": True,
    "findings_paragraph": "Two findings, both fixed.",
}
CI = {"conclusion": "pass", "counts": {"pass": 9}, "hint": {"gate": "green"}}
MERGE = {
    "conclusion": "mergeable",
    "mergeable": "MERGEABLE",
    "merge_state_status": "CLEAN",
}


class RenderTests(unittest.TestCase):
    def _render(self, ci=CI, merge=MERGE, **overrides):
        facts = copy.deepcopy(FACTS)
        facts.update(overrides)
        return rs.render(facts, ci, merge)

    def test_a_clean_review_converges_and_says_what_ran(self):
        text, converged = self._render()
        self.assertTrue(converged)
        self.assertIn("**Converged**: yes; unverified: make test", text)
        self.assertIn("tier meta; lenses correctness, completeness", text)
        self.assertIn("1 fix cycle(s)", text)
        self.assertTrue(text.rstrip().endswith("Two findings, both fixed."))

    def test_an_open_blocking_finding_says_so_in_the_fixed_place(self):
        text, converged = self._render(
            findings={"found": 2, "fixed": 1, "blocking_open": 1}
        )
        self.assertFalse(converged)
        self.assertIn("1 blocking open", text)
        self.assertIn("**Converged**: NO", text)

    def test_a_partial_checklist_item_does_not_converge(self):
        """Step 3 rules a partial requirement blocking."""
        _, converged = self._render(checklist=[{"item": "Part 5", "status": "partial"}])
        self.assertFalse(converged)

    def test_a_failed_gate_is_named(self):
        text, converged = self._render(lint={"status": "fail", "detail": "cspell"})
        self.assertFalse(converged)
        self.assertIn("failed: lint", text)

    def test_bad_shapes_are_errors_not_tracebacks(self):
        """A traceback exits 1, which reads as a plain `Converged: NO`."""
        findings_no_blocking = {"found": 1, "fixed": 1}
        for bad in (
            {"findings": findings_no_blocking},
            {"findings": {"found": 1, "fixed": 1, "blocking_open": "0"}},
            {"findings": {"found": 1, "fixed": 1, "blocking_open": True}},
            {"checklist": ["Part 1"]},
            {"lenses_skipped": [{"lens": "style"}]},
            {"lint": "pass"},
            {"tests": {}},
            {"integrity": ["x"]},
        ):
            with self.assertRaises(rs.SummaryError, msg=bad):
                self._render(**bad)
        facts = copy.deepcopy(FACTS)
        del facts["tier"]
        with self.assertRaises(rs.SummaryError):
            rs.render(facts, CI, MERGE)

    def test_a_malformed_ci_verdict_is_not_green(self):
        _, converged = self._render(ci={"conclusion": "pass", "hint": "green"})
        self.assertFalse(converged)

    def test_ci_and_merge_come_from_the_verdicts_not_the_facts(self):
        """Without the verdict files, nothing may claim green."""
        text, converged = self._render(ci=None)
        self.assertFalse(converged)
        self.assertIn("no CI verdict passed; not green", text)
        _, converged = self._render(merge={"conclusion": "conflicting"})
        self.assertFalse(converged)

    def test_an_unverified_ci_gate_does_not_converge(self):
        ci = {"conclusion": "timeout", "hint": {"gate": "unverified"}}
        self.assertFalse(self._render(ci=ci)[1])

    def test_a_red_nonrequired_check_converges_and_is_named(self):
        """The wait reads a red check outside the ruleset as never gating: its
        green hint converges, and the check is named rather than a bare fail."""
        ci = {
            "conclusion": "pass",
            "counts": {"pass": 12, "fail": 1},
            "nonrequired_failing": ["Token icon upstream audit"],
            "nonrequired_pending": ["Explorer image"],
            "hint": {"gate": "green"},
        }
        text, converged = self._render(ci=ci)
        self.assertTrue(converged)
        self.assertIn(
            "red, non-required (never gating): Token icon upstream audit", text
        )
        self.assertIn("pending, non-required (never gating): Explorer image", text)
        self.assertIn(
            "**Converged**: yes; unverified: make test; "
            "non-required red: Token icon upstream audit",
            text,
        )

    def test_a_required_red_still_does_not_converge_beside_a_nonrequired_one(self):
        ci = {
            "conclusion": "fail",
            "nonrequired_failing": ["Token icon upstream audit"],
            "hint": {"gate": "blocking"},
        }
        text, converged = self._render(ci=ci)
        self.assertFalse(converged)
        self.assertIn("**Converged**: NO", text)

    def test_none_with_a_green_gate_reads_as_no_checks(self):
        ci = {"conclusion": "none", "hint": {"gate": "green"}}
        text, converged = self._render(ci=ci)
        self.assertTrue(converged)
        self.assertIn("no checks apply", text)

    def test_a_tier_override_is_named(self):
        text, _ = self._render(tier="full", tier_proposed="meta")
        self.assertIn("tier full (override of meta)", text)

    def test_an_unknown_status_is_an_error_not_a_line(self):
        with self.assertRaises(rs.SummaryError):
            self._render(lint={"status": "ok"})
        with self.assertRaises(rs.SummaryError):
            self._render(tests={"make test": "skipped"})
        with self.assertRaises(rs.SummaryError):
            self._render(tests={"make test": "skipped:  "})

    def test_a_suite_skipped_by_rule_renders_its_reason_and_does_not_block(self):
        """A by-rule skip is not a gap, so it is not named as unverified."""
        text, converged = self._render(
            tests={"make test": "skipped: no Rust reachable", "sdk/ts": "pass"}
        )
        self.assertTrue(converged)
        self.assertIn("make test skipped: no Rust reachable, sdk/ts pass", text)
        self.assertIn("**Converged**: yes\n", text)

    def test_every_suite_may_be_skipped_by_rule(self):
        _, converged = self._render(tests={"make test": "skipped: prose-only diff"})
        self.assertTrue(converged)

    def test_a_missing_checklist_item_blocks_convergence(self):
        _, converged = self._render(checklist=[{"item": "Part 2", "status": "missing"}])
        self.assertFalse(converged)

    def test_the_integrity_checklist_renders_ticks(self):
        text, _ = self._render(
            integrity=[{"item": "7 no unverified pass", "ticked": True}]
        )
        self.assertIn("  - [x] 7 no unverified pass", text)


class CliTests(unittest.TestCase):
    def test_exit_codes(self):
        with tempfile.TemporaryDirectory() as tmp:
            facts, ci, merge = (Path(tmp) / n for n in ("f.json", "c.json", "m.json"))
            facts.write_text(json.dumps(FACTS))
            ci.write_text(json.dumps(CI))
            merge.write_text(json.dumps(MERGE))
            argv = ["--facts", str(facts), "--ci", str(ci), "--mergeable", str(merge)]
            with redirect_stdout(io.StringIO()):
                self.assertEqual(rs.main(argv), 0)
                self.assertEqual(rs.main(["--facts", str(facts)]), 1)
            facts.write_text("[]")
            with redirect_stderr(io.StringIO()):
                self.assertEqual(rs.main(["--facts", str(facts)]), 2)

    def test_gate_output_heads_the_summary_with_its_last_line(self):
        with tempfile.TemporaryDirectory() as tmp:
            facts, ci, merge, log = (
                Path(tmp) / n for n in ("f.json", "c.json", "m.json", "g.output")
            )
            facts.write_text(json.dumps(FACTS))
            ci.write_text(json.dumps(CI))
            merge.write_text(json.dumps(MERGE))
            log.write_text("waiting\ngate | green | fresh: base fresh\n\n")
            argv = ["--facts", str(facts), "--ci", str(ci), "--mergeable", str(merge)]
            out = io.StringIO()
            with redirect_stdout(out):
                self.assertEqual(rs.main([*argv, "--gate-output", str(log)]), 0)
            self.assertTrue(
                out.getvalue().startswith("Gate: gate | green | fresh: base fresh\n")
            )
            err = io.StringIO()
            with redirect_stdout(io.StringIO()), redirect_stderr(err):
                code = rs.main([*argv, "--gate-output", str(Path(tmp) / "none")])
            self.assertEqual(code, 2)
            self.assertIn("cannot read", err.getvalue())

    def test_the_gate_line_beside_the_ci_verdict_heads_the_summary_unasked(self):
        with tempfile.TemporaryDirectory() as tmp:
            facts, ci, merge = (Path(tmp) / n for n in ("f.json", "c.json", "m.json"))
            facts.write_text(json.dumps(FACTS))
            ci.write_text(json.dumps(CI))
            merge.write_text(json.dumps(MERGE))
            argv = ["--facts", str(facts), "--ci", str(ci), "--mergeable", str(merge)]
            out = io.StringIO()
            with redirect_stdout(out):
                rs.main(argv)
            self.assertFalse(out.getvalue().startswith("Gate:"))
            Path(f"{ci}.line").write_text(
                "ci-runs | gate | green\n[exited with code 0]\n"
            )
            out = io.StringIO()
            with redirect_stdout(out):
                rs.main(argv)
            self.assertTrue(
                out.getvalue().startswith(
                    "Gate: ci-runs | gate | green (exit code 0)\n"
                )
            )
            # A re-wait that rewrote the verdict after the line leaves it stale.
            line = Path(f"{ci}.line")
            later = line.stat().st_mtime + 10
            os.utime(ci, (later, later))
            out = io.StringIO()
            with redirect_stdout(out):
                rs.main(argv)
            self.assertFalse(out.getvalue().startswith("Gate:"))

    def test_gate_line_skips_the_exit_marker_and_says_the_code(self):
        with tempfile.TemporaryDirectory() as tmp:
            log = Path(tmp) / "g.output"
            log.write_text("gate | green\n[exited with code 0]\n\n")
            self.assertEqual(rs.gate_line(log), "Gate: gate | green (exit code 0)\n")
            log.write_text("[exited with code 3]\n")
            self.assertEqual(rs.gate_line(log), "Gate: (no output; exit code 3)\n")

    def test_schema_names_every_facts_key(self):
        out = io.StringIO()
        with redirect_stdout(out):
            self.assertEqual(rs.main(["--schema"]), 0)
        printed = out.getvalue()
        self.assertTrue(printed.startswith("{"))
        for key in [*rs.REQUIRED, "tier_proposed", "integrity"]:
            self.assertIn(f'"{key}"', printed, key)

    def test_facts_is_required_without_schema(self):
        with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as exc:
            rs.main([])
        self.assertEqual(exc.exception.code, 2)


#: Three lenses raising one nit in different words and overlapping ranges,
#: plus a distinct claim on the same lines and the same claim in another file.
FINDINGS = [
    {
        "lens": "correctness",
        "file": "tools/x.py",
        "line": 40,
        "severity": "nit",
        "claim": "The exception reason should name the missing key.",
    },
    {
        "lens": "naming",
        "file": "tools/x.py",
        "line": 39,
        "end_line": 41,
        "severity": "warning",
        "claim": "exception reason does not name the missing key",
    },
    {
        "lens": "comments",
        "file": "tools/x.py",
        "line": 41,
        "severity": "nit",
        "claim": "Name the missing key in the exception reason",
    },
    {
        "lens": "correctness",
        "file": "tools/x.py",
        "line": 40,
        "severity": "blocking",
        "claim": "Off-by-one: the loop skips the final record",
    },
    {
        "lens": "comments",
        "file": "tools/y.py",
        "line": 40,
        "severity": "nit",
        "claim": "The exception reason should name the missing key.",
    },
]


class DedupTests(unittest.TestCase):
    def test_three_lens_duplicate_collapses_to_one_row(self):
        groups = rs.dedup(FINDINGS)
        self.assertEqual(len(groups), 3)
        dup = groups[0]
        self.assertEqual(dup["lenses"], ["correctness", "naming", "comments"])
        self.assertEqual((dup["line"], dup["end_line"]), (39, 41))
        self.assertEqual(dup["severity"], "warning")
        self.assertEqual(dup["claim"], FINDINGS[0]["claim"])

    def test_distinct_claim_and_other_file_stay_apart(self):
        groups = rs.dedup(FINDINGS)
        self.assertEqual(groups[1]["lenses"], ["correctness"])
        self.assertEqual(groups[1]["severity"], "blocking")
        self.assertEqual(groups[2]["file"], "tools/y.py")

    def test_blocking_wins_over_alphabetical_order(self):
        # Alphabetically "blocking" sorts lowest, so this pins the rank key.
        mixed = [
            {**FINDINGS[0], "severity": "warning"},
            {**FINDINGS[1], "severity": "blocking"},
        ]
        (group,) = rs.dedup(mixed)
        self.assertEqual(group["severity"], "blocking")

    def test_every_distinct_claim_survives_a_merge(self):
        (group,) = rs.dedup(FINDINGS[:3])
        self.assertEqual(group["other_claims"], [f["claim"] for f in FINDINGS[1:3]])
        text = rs.render_dedup([group], 3)
        self.assertIn(f"  - also: {FINDINGS[2]['claim']}", text)

    def test_exactly_half_overlap_stays_apart(self):
        a = {**FINDINGS[0], "claim": "unused import re"}
        b = {**FINDINGS[0], "claim": "unused import json", "lens": "naming"}
        self.assertEqual(len(rs.dedup([a, b])), 2)

    def test_filler_only_claims_never_merge(self):
        a = {**FINDINGS[0], "claim": "It is."}
        b = {**FINDINGS[0], "claim": "This should be.", "lens": "naming"}
        self.assertEqual(len(rs.dedup([a, b])), 2)

    def test_null_end_line_means_line(self):
        (group,) = rs.dedup([{**FINDINGS[0], "end_line": None}])
        self.assertEqual((group["line"], group["end_line"]), (40, 40))

    def test_disjoint_ranges_stay_apart(self):
        far = {**FINDINGS[0], "line": 90, "lens": "naming"}
        self.assertEqual(len(rs.dedup([FINDINGS[0], far])), 2)

    def test_bad_finding_is_an_error(self):
        for bad in (
            {**FINDINGS[0], "severity": "major"},
            {**FINDINGS[0], "end_line": 1},
            {k: v for k, v in FINDINGS[0].items() if k != "lens"},
        ):
            with self.assertRaises(rs.SummaryError):
                rs.dedup([bad])

    def test_cli_prints_one_row_per_group(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "findings.json"
            path.write_text(json.dumps(FINDINGS))
            out = io.StringIO()
            with redirect_stdout(out):
                self.assertEqual(rs.main(["--dedup", str(path)]), 0)
            text = out.getvalue()
            self.assertIn(
                "- `tools/x.py:39-41` [warning] The exception reason should name "
                "the missing key. — raised by correctness, naming, comments",
                text,
            )
            self.assertIn("5 finding(s) → 3 after dedup", text)
            path.write_text("{}")
            with redirect_stderr(io.StringIO()):
                self.assertEqual(rs.main(["--dedup", str(path)]), 2)


def _report(findings: list) -> str:
    """A lens report as a lens returns it: prose, then the findings block."""
    return (
        "## Findings\n\n1. tools/x.py:40 — something.\n\n"
        f"```findings\n{json.dumps(findings, indent=2)}\n```\n"
    )


class LoadResultsTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def write(self, name: str, text: str) -> str:
        path = self.root / name
        path.write_text(text)
        return str(path)

    def bare(self, lens: str) -> list[dict]:
        """FINDINGS' rows for one lens, with the lens key dropped."""
        return [
            {k: v for k, v in f.items() if k != "lens"}
            for f in FINDINGS
            if f["lens"] == lens
        ]

    def test_reports_dedup_without_a_read_turn(self):
        """Every lens's report, plain or persisted, dedups as the JSON list does."""
        lenses = list(dict.fromkeys(f["lens"] for f in FINDINGS))
        specs = []
        for i, lens in enumerate(lenses):
            report = _report(self.bare(lens))
            if i % 2:  # a harness-persisted payload: the report inside JSON
                report = json.dumps([{"type": "text", "text": report}])
            specs.append(f"{lens}={self.write(f'{lens}.txt', report)}")

        def key(rows):
            return sorted(json.dumps(r, sort_keys=True) for r in rows)

        self.assertEqual(key(rs.load_results(specs)), key(FINDINGS))
        out = io.StringIO()
        with redirect_stdout(out):
            self.assertEqual(rs.main(["--dedup", *specs]), 0)
        self.assertIn("5 finding(s) → 3 after dedup", out.getvalue())

    def test_an_empty_block_is_zero_findings_and_no_block_is_an_error(self):
        empty = self.write("empty.md", "Nothing found.\n\n```findings\n[]\n```\n")
        self.assertEqual(rs.load_results([f"style={empty}"]), [])
        silent = self.write("silent.md", "Nothing found.\n")
        with self.assertRaisesRegex(rs.SummaryError, "no ```findings block"):
            rs.load_results([silent])
        with redirect_stderr(io.StringIO()):
            self.assertEqual(rs.main(["--dedup", silent]), 2)

    def test_a_finding_keeps_its_own_lens_over_the_prefix(self):
        own = [dict(FINDINGS[0])]
        path = self.write("own.md", _report(own))
        self.assertEqual(rs.load_results([f"other={path}"])[0]["lens"], own[0]["lens"])

    def test_inline_blocks_pasted_into_one_file_keep_their_lens(self):
        """The inline route: each lens's named block, verbatim, in one file."""
        lenses = list(dict.fromkeys(f["lens"] for f in FINDINGS))
        text = "\n".join(
            f"```findings {lens}\n{json.dumps(self.bare(lens))}\n```\n"
            for lens in lenses
        )
        loaded = rs.load_results([self.write("inline.md", text)])
        self.assertEqual(
            sorted(json.dumps(r, sort_keys=True) for r in loaded),
            sorted(json.dumps(r, sort_keys=True) for r in FINDINGS),
        )

    def test_the_last_block_per_lens_wins_so_a_draft_never_double_counts(self):
        draft = [{"file": "a.py", "line": 1, "severity": "nit", "claim": "draft"}]
        final = [{"file": "a.py", "line": 2, "severity": "nit", "claim": "final"}]
        text = (
            f"```findings style\n{json.dumps(draft)}\n```\n\nrevised:\n\n"
            f"```findings style\n{json.dumps(final)}\n```\n"
        )
        loaded = rs.load_results([self.write("draft.md", text)])
        self.assertEqual([f["claim"] for f in loaded], ["final"])
        self.assertEqual(loaded[0]["lens"], "style")

    def test_a_list_with_one_file_is_findings_and_a_bad_entry_is_named(self):
        """One `file` marks a findings list; the entry lacking it is the error,
        never a misleading 'no findings block'."""
        mixed = [dict(FINDINGS[0]), {"lens": "x", "line": 3, "claim": "c"}]
        path = self.write("mixed.json", json.dumps(mixed))
        loaded = rs.load_results([path])
        self.assertEqual(len(loaded), 2)
        with self.assertRaisesRegex(rs.SummaryError, "finding 1: 'file'"):
            rs.dedup(loaded)

    def test_a_path_with_an_equals_sign_is_not_split(self):
        path = self.write("a=b.md", "```findings\n[]\n```\n")
        self.assertEqual(rs.load_results([path]), [])

    def test_a_malformed_block_is_an_error(self):
        path = self.write("bad.md", "```findings\n{not json\n```\n")
        with self.assertRaisesRegex(rs.SummaryError, "findings block"):
            rs.load_results([path])
        path = self.write("obj.md", '```findings\n{"file": "x"}\n```\n')
        with self.assertRaisesRegex(rs.SummaryError, "not a JSON list"):
            rs.load_results([path])


class JustificationTests(unittest.TestCase):
    PATH = ".claude/tools/tests/test_gone.py"
    BODY = "Drop the gone tool.\nDelete tests/test_gone.py with it.\n"
    VERDICT = {
        "integrity": {
            "deleted_with_subject": [{"path": PATH, "subject": ".claude/tools/gone.py"}]
        }
    }

    def _render(self, entries, body=BODY, verdict=VERDICT):
        facts = copy.deepcopy(FACTS)
        facts["justifications"] = entries
        return rs.render(facts, CI, MERGE, body, verdict)[0]

    def test_a_verbatim_quote_is_printed_beside_the_paths(self):
        text = self._render(
            [{"path": self.PATH, "quote": "Delete tests/test_gone.py with it."}]
        )
        self.assertIn("quoted-justification", text)
        self.assertIn(self.PATH, text)
        self.assertIn(".claude/tools/gone.py", text)
        self.assertIn('"Delete tests/test_gone.py with it."', text)

    def test_a_quote_differing_by_a_word_is_refused(self):
        with self.assertRaisesRegex(rs.SummaryError, "not in the issue body"):
            self._render(
                [{"path": self.PATH, "quote": "Delete tests/test_gone.py along it."}]
            )

    def test_the_tail_of_a_negated_line_is_refused(self):
        body = "Do NOT delete tests/test_gone.py with it.\n"
        with self.assertRaisesRegex(rs.SummaryError, "not in the issue body"):
            self._render(
                [{"path": self.PATH, "quote": "delete tests/test_gone.py with it."}],
                body=body,
            )

    def test_a_bullet_line_may_be_quoted_without_its_marker(self):
        body = "* Delete tests/test_gone.py with the module.\n"
        text = self._render(
            [
                {
                    "path": self.PATH,
                    "quote": "Delete tests/test_gone.py with the module.",
                }
            ],
            body=body,
        )
        self.assertIn("with the module.", text)

    def test_a_one_word_or_multi_line_quote_is_refused(self):
        for quote in (
            "gone",
            "Drop the gone tool.\nDelete tests/test_gone.py with it.",
        ):
            with self.assertRaisesRegex(rs.SummaryError, "one line"):
                self._render([{"path": self.PATH, "quote": quote}])

    def test_a_path_the_verdict_does_not_pair_is_refused(self):
        with self.assertRaisesRegex(rs.SummaryError, "not a deleted-with-subject"):
            self._render(
                [{"path": "a/tests/test_x.py", "quote": "Drop the gone tool."}]
            )

    def test_a_quote_without_the_body_or_verdict_is_refused(self):
        entry = [{"path": self.PATH, "quote": "Drop the gone tool."}]
        with self.assertRaisesRegex(rs.SummaryError, "need --issue-body"):
            self._render(entry, body=None)

    def test_no_justifications_prints_nothing_extra(self):
        self.assertNotIn("quoted-justification", self._render([]))


if __name__ == "__main__":
    unittest.main()
