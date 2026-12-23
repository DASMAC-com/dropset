"""Stdlib ``unittest`` tests for the close ask's summary."""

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
        ledger=[],
        checklist="fully ticked",
        tree="clean and pushed",
        metrics="captured",
    )
    base.update(over)
    return close_summary.render(**base)


class RenderTests(unittest.TestCase):
    def test_merged_with_count(self):
        ledger = [
            {"item": "a", "disposition": "filed", "ref": "ENG-9"},
            {"item": "b", "disposition": "filed", "ref": "ENG-9"},
        ]
        self.assertEqual(
            build(ledger=ledger).splitlines(),
            [
                "ENG-1 landed as PR #7 (merge count 4) and is In Review.",
                "- Checklist: fully ticked",
                "- Leftovers: 2: filed ENG-9; filed ENG-9",
                "- Notifications: none held",
                "- Tree: clean and pushed",
                "- Metrics: captured",
            ],
        )

    def test_count_unavailable(self):
        for verdict in ({}, {"todays_merge_count": None}):
            first = build(verdict=verdict).splitlines()[0]
            self.assertEqual(
                first,
                "ENG-1 landed as PR #7 (merge count unavailable) and is In Review.",
            )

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

    def test_every_bullet_kept_when_empty(self):
        bullets = [x for x in build().splitlines() if x.startswith("- ")]
        self.assertEqual(len(bullets), 5)


class CliTests(unittest.TestCase):
    def test_reads_verdict_and_ledger_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            verdict = Path(tmp, "v.json")
            verdict.write_text(json.dumps({"todays_merge_count": 9}))
            ledger = Path(tmp, "l.json")
            ledger.write_text("[]")
            args = close_summary.parse_args(
                [
                    "--issue", "ENG-2", "--pr", "3",
                    "--verdict-file", str(verdict),
                    "--leftovers-file", str(ledger),
                ]
            )  # fmt: skip
            self.assertEqual(
                close_summary.read_verdict(args.verdict_file), {"todays_merge_count": 9}
            )
            self.assertEqual(close_summary.read_ledger(args.leftovers_file), [])

    def test_missing_verdict_is_empty(self):
        self.assertEqual(close_summary.read_verdict("/nonexistent/v.json"), {})

    def test_outcome_defaults(self):
        self.assertEqual(
            close_summary.parse_args(["--issue", "E", "--pr", "1"]).outcome, "merged"
        )
        self.assertEqual(close_summary.parse_args(["--issue", "E"]).outcome, "none")

    def test_closed_needs_pr(self):
        with self.assertRaises(SystemExit):
            close_summary.parse_args(["--issue", "E", "--outcome", "closed"])


if __name__ == "__main__":
    unittest.main()
