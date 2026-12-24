"""Stdlib ``unittest`` tests for the close ask's summary."""

import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path

import close_summary


def build(**over) -> str:
    base = dict(
        issue="ENG-1",
        pr=7,
        outcome="merged",
        state="In Review",
        verdict={"todays_merge_count": 4},
        verdict_given=True,
        ledger=[],
        ledger_given=True,
        checklist="fully ticked",
        tree="clean and pushed",
        metrics="captured",
    )
    base.update(over)
    return close_summary.render(**base)


class RenderTests(unittest.TestCase):
    def test_merged_with_count(self):
        ledger = [
            {"item": "a nit", "disposition": "filed", "ref": "ENG-9"},
            {"item": "b nit", "disposition": "dropped", "ref": "not worth it"},
        ]
        self.assertEqual(
            build(ledger=ledger).splitlines(),
            [
                "ENG-1 landed as PR #7 (merge count 4) and is In Review.",
                "- Checklist: fully ticked",
                "- Leftovers: 2: a nit -> filed ENG-9; b nit -> dropped not worth it",
                "- Notifications: none held",
                "- Tree: clean and pushed",
                "- Metrics: captured",
            ],
        )

    def test_count_unavailable(self):
        for verdict in (None, {}, {"todays_merge_count": None}):
            first = build(verdict=verdict).splitlines()[0]
            self.assertEqual(
                first,
                "ENG-1 landed as PR #7 (merge count unavailable) and is In Review.",
            )

    def test_zero_count_is_a_count(self):
        first = build(verdict={"todays_merge_count": 0}).splitlines()[0]
        self.assertIn("(merge count 0)", first)

    def test_closed_unmerged_has_no_count(self):
        first = build(outcome="closed").splitlines()[0]
        self.assertEqual(first, "ENG-1: PR #7 was closed unmerged and is In Review.")
        self.assertNotIn("count", first)

    def test_no_pr_has_no_count(self):
        first = build(pr=None, outcome="none").splitlines()[0]
        self.assertEqual(first, "ENG-1: no PR; is In Review.")
        self.assertNotIn("count", first)

    def test_held_notifications_listed(self):
        verdict = {
            "todays_merge_count": 1,
            "notifications": {"held": [{"reason": "mention"}, {"reason": "review"}]},
        }
        self.assertIn(
            "- Notifications: 2 held for a reply (mention, review)",
            build(verdict=verdict),
        )

    def test_wrong_typed_verdict_does_not_crash(self):
        for notes in ("x", ["y"], {"held": 3}, {"held": ["z"]}):
            verdict = {"todays_merge_count": 2, "notifications": notes}
            self.assertIn("- Notifications: none held", build(verdict=verdict))

    def test_unreadable_inputs_say_unavailable(self):
        out = build(verdict=None, ledger=None)
        self.assertIn("- Leftovers: unavailable", out)
        self.assertIn("- Notifications: unavailable", out)

    def test_flags_left_out_say_none(self):
        out = build(verdict=None, verdict_given=False, ledger=None, ledger_given=False)
        self.assertIn("- Leftovers: none", out)
        self.assertIn("- Notifications: none held", out)

    def test_empty_text_says_none(self):
        out = build(checklist="", tree=" ", metrics="")
        self.assertIn("- Checklist: none", out)
        self.assertIn("- Tree: none", out)
        self.assertIn("- Metrics: none", out)

    def test_closed_without_verdict_says_not_read(self):
        out = build(outcome="closed", verdict=None, verdict_given=False)
        self.assertIn("- Notifications: not read", out)

    def test_five_bullets_in_fixed_order(self):
        bullets = [x for x in build().splitlines() if x.startswith("- ")]
        names = [b.split(":")[0] for b in bullets]
        self.assertEqual(
            names,
            ["- Checklist", "- Leftovers", "- Notifications", "- Tree", "- Metrics"],
        )


class CliTests(unittest.TestCase):
    TEXT = [
        *("--state", "In Review"),
        *("--checklist", "ticked"),
        *("--tree", "clean"),
        *("--metrics", "captured"),
    ]

    def run_main(self, argv: list[str]) -> str:
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(close_summary.main(argv + self.TEXT), 0)
        return out.getvalue()

    def test_main_reads_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            verdict = Path(tmp, "v.json")
            verdict.write_text(json.dumps({"todays_merge_count": 9}))
            ledger = Path(tmp, "l.json")
            ledger.write_text("[]")
            out = self.run_main(
                [
                    "--issue", "ENG-2", "--pr", "3",
                    "--verdict-file", str(verdict),
                    "--leftovers-file", str(ledger),
                ]
            )  # fmt: skip
        self.assertTrue(out.startswith("ENG-2 landed as PR #3 (merge count 9)"))
        self.assertIn("- Leftovers: none", out)

    def test_main_with_missing_files_says_unavailable(self):
        out = self.run_main(
            ["--issue", "ENG-2", "--pr", "3", "--verdict-file", "/nope/v.json"]
            + ["--leftovers-file", "/nope/l.json"]
        )
        self.assertIn("(merge count unavailable)", out)
        self.assertIn("- Leftovers: unavailable", out)
        self.assertIn("- Notifications: unavailable", out)

    def test_main_no_pr(self):
        out = self.run_main(["--issue", "ENG-2"])
        self.assertTrue(out.startswith("ENG-2: no PR; is In Review."))

    def test_outcome_defaults(self):
        base = ["--issue", "E"] + self.TEXT
        self.assertEqual(
            close_summary.parse_args(base + ["--pr", "1"]).outcome, "merged"
        )
        self.assertEqual(close_summary.parse_args(base).outcome, "none")

    def test_conflicting_outcome_and_pr_refused(self):
        base = ["--issue", "E"] + self.TEXT
        for extra in (["--outcome", "closed"], ["--outcome", "none", "--pr", "1"]):
            with contextlib.redirect_stderr(io.StringIO()):
                with self.assertRaises(SystemExit):
                    close_summary.parse_args(base + extra)

    def test_text_flags_required(self):
        with contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaises(SystemExit):
                close_summary.parse_args(["--issue", "E"])


if __name__ == "__main__":
    unittest.main()
