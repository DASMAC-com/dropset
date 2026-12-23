#!/usr/bin/env python3
"""Unit tests for digest_view.py, over a small embedded digest."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

import digest_view as dv

DIGEST = """# Session digest — 2026-12-23

- **Flagged**: 1
  - CI pr-2 entry not all-green x

## CI

**Window**: 2 settled queue entries
- **Entries** (critical path):
  - pr-1 12-23 10:00 9m; waited 1m
  - pr-2 12-23 11:00 30m FLAGGED NOT GREEN x
- **PRs** (open to merge):
  - pr-1 merged after 1h

## Wait

ranked wait line

## Operator asks

3 integrity ask(s) in the window, 5 over the last 7 digest(s).
- Per kind (window): `suppression` 3

Shapes, window:
- `integrity:a` — 1 ask(s), 1 PR(s) (#1): restore 1; days 12-23×1
- `integrity:b` — 3 ask(s), 2 PR(s) (#1, #2): keep 3; days 12-23×3 — **lever**
- `integrity:c` — 1 ask(s), 1 PR(s) (#3): keep 1; days 12-23×1

## Sessions

### ENG-1 · task · bedrock · `aaaa`

- **Cumulative**: $1
- **Session account**: no account

### ENG-2 · task · bedrock · `bbbb`

- **Session account**:

> it cost too much

### ENG-3 · task · bedrock · `cccc` · live

- **Session account**: no account

### ENG-4 · task · bedrock · `dddd`

- **Resident prose**: 40% of all input — a lever
- **Session account**: no account

### ENG-5 · task · bedrock · `eeee`

- **Hardening**: `make x` (turns, 4 call(s))
- **Session account**: no account
"""


class CompactTest(unittest.TestCase):
    def setUp(self):
        self.view = dv.compact(DIGEST)

    def test_header_and_whole_sections_survive(self):
        self.assertIn("- **Flagged**: 1", self.view)
        self.assertIn("ranked wait line", self.view)

    def test_ci_keeps_only_flagged_entries_and_counts_the_rest(self):
        self.assertIn("pr-2 12-23 11:00 30m FLAGGED", self.view)
        self.assertNotIn("pr-1 12-23 10:00", self.view)
        self.assertNotIn("merged after 1h", self.view)
        self.assertIn("2 unflagged per-entry / per-PR line(s) rolled up", self.view)
        self.assertIn("**Window**", self.view)

    def test_ask_shapes_keep_lever_bullets_and_roll_the_rest(self):
        self.assertIn("- Per kind (window)", self.view)
        self.assertIn("`integrity:b`", self.view)
        self.assertNotIn("`integrity:a`", self.view)
        self.assertIn("2 unmarked ask shape(s) rolled up", self.view)

    def test_a_hardening_candidate_keeps_its_block(self):
        self.assertIn("`eeee`", self.view)

    def test_sessions_keep_account_live_and_lever_blocks(self):
        self.assertNotIn("`aaaa`", self.view)
        for tag in ("`bbbb`", "`cccc`", "`dddd`"):
            self.assertIn(tag, self.view)
        self.assertIn("(1 session block(s) with no account", self.view)

    def test_view_is_smaller_than_the_digest(self):
        self.assertLess(len(self.view), len(DIGEST))


class MainTest(unittest.TestCase):
    def test_out_spills_the_view_and_names_the_sizes(self):
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "digest-2026-12-23.md"
            src.write_text(DIGEST)
            out = Path(tmp) / "sub" / "view.md"
            self.assertEqual(dv.main([str(src), "--out", str(out)]), 0)
            self.assertEqual(out.read_text(), dv.compact(DIGEST))

    def test_missing_digest_exits_two(self):
        self.assertEqual(dv.main(["/nonexistent/digest.md"]), 2)


if __name__ == "__main__":
    unittest.main()
