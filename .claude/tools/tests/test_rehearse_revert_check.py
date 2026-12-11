#!/usr/bin/env python3
"""Unit tests for rehearse_revert_check.py: present, absent, no migration."""

from __future__ import annotations

import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import rehearse_revert_check as rc  # noqa: E402

UP = "node/migrations/0003_fills.up.sql"
DOWN = "node/migrations/0003_fills.down.sql"
PASS_LINE = ("REHEARSE-REVERT PASS: candidate 0.3.0-rc.1, prod 0.2.0, "
             "versions 3 -> 2, revert 4s")  # fmt: skip


class CheckTests(unittest.TestCase):
    def test_present(self) -> None:
        body = f"## Staging\n\n```\n{PASS_LINE}\n```\n"
        verdict, detail, code = rc.check([UP, DOWN], body)
        self.assertEqual((verdict, code), ("present", 0))
        self.assertIn(UP, detail)

    def test_absent(self) -> None:
        verdict, detail, code = rc.check([UP, DOWN], "## Summary\n\nAdds fills.\n")
        self.assertEqual((verdict, code), ("absent", 1))
        self.assertIn("rehearse-revert staging", detail)

    def test_a_fail_or_skip_line_is_absent(self) -> None:
        for word in ("FAIL at accept", "SKIP"):
            body = f"REHEARSE-REVERT {word}: candidate x\n"
            self.assertEqual(rc.check([UP], body)[0], "absent", word)

    def test_a_mention_mid_sentence_is_absent(self) -> None:
        body = "Run it until it prints REHEARSE-REVERT PASS.\n"
        self.assertEqual(rc.check([UP], body)[0], "absent")

    def test_no_migration(self) -> None:
        added = ["node/src/main.rs", "node/migrations/seeds/0003_fills.seed.sql",
                 "db-schema/migrations/0012_x.sql"]  # fmt: skip
        verdict, _, code = rc.check(added, "")
        self.assertEqual((verdict, code), ("no-migration", 0))


if __name__ == "__main__":
    unittest.main()
