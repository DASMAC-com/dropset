#!/usr/bin/env python3
"""Unit tests for rehearse_revert_check.py: present, absent, skipped, none."""

from __future__ import annotations

import io
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import dev_config  # noqa: E402
import rehearse_revert_check as rc  # noqa: E402
from tests import dev_config_fixture  # noqa: E402

UP = "node/migrations/0003_fills.up.sql"
DOWN = "node/migrations/0003_fills.down.sql"
PASS_LINE = ("REHEARSE-REVERT PASS: candidate 0.3.0-rc.1, prod 0.2.0, "
             "versions 3 -> 2, revert 4s")  # fmt: skip


def deployed() -> bool:
    return True


def never_deployed() -> bool:
    return False


def unasked() -> bool:
    raise AssertionError("the deployed state was read")


class CheckTests(unittest.TestCase):
    def test_present(self) -> None:
        body = f"## Staging\n\n```\n{PASS_LINE}\n```\n"
        for state in (deployed, never_deployed):
            verdict, detail, code = rc.check([UP, DOWN], body, state)
            self.assertEqual((verdict, code), ("present", 0))
            self.assertIn(UP, detail)
        self.assertEqual(rc.check([UP], body, unasked)[0], "present")

    def test_absent_once_deployed(self) -> None:
        body = "## Summary\n\nAdds fills.\n"
        verdict, detail, code = rc.check([UP, DOWN], body, deployed)
        self.assertEqual((verdict, code), ("absent", 1))
        self.assertIn("rehearse-revert staging", detail)

    def test_skipped_before_the_first_deploy(self) -> None:
        body = "## Summary\n\nAdds fills.\n"
        verdict, detail, code = rc.check([UP, DOWN], body, never_deployed)
        self.assertEqual((verdict, code), ("skipped", 0))
        self.assertIn(UP, detail)
        self.assertIn("node.deployed is false", detail)
        self.assertIn("merges under the skip", detail)

    def test_a_fail_or_skip_line_is_absent(self) -> None:
        for word in ("FAIL at accept", "SKIP"):
            body = f"REHEARSE-REVERT {word}: candidate x\n"
            self.assertEqual(rc.check([UP], body, deployed)[0], "absent", word)

    def test_a_mention_or_placeholder_is_absent(self) -> None:
        for body in ("Run it until it prints REHEARSE-REVERT PASS.\n",
                     "<!-- REHEARSE-REVERT PASS: paste it here -->\n",
                     "`REHEARSE-REVERT PASS` goes here\n"):  # fmt: skip
            self.assertEqual(rc.check([UP], body, deployed)[0], "absent", body)

    def test_a_list_item_is_present(self) -> None:
        for marker in ("- ", "+ ", "1. ", "> "):
            body = f"{marker}{PASS_LINE}\n"
            self.assertEqual(rc.check([UP], body, deployed)[0], "present", marker)

    def test_no_migration_either_way(self) -> None:
        added = ["node/src/main.rs", "node/migrations/seeds/0003_fills.seed.sql",
                 "db-schema/migrations/0012_x.sql"]  # fmt: skip
        for state in (deployed, never_deployed, unasked):
            verdict, _, code = rc.check(added, "", state)
            self.assertEqual((verdict, code), ("no-migration", 0))


class DeployedTests(unittest.TestCase):
    def test_default_is_never_deployed(self) -> None:
        dev_config_fixture.use(self)
        self.assertFalse(rc.read_deployed())

    def test_set_true_binds(self) -> None:
        dev_config_fixture.use(self, {"node.deployed": True})
        self.assertTrue(rc.read_deployed())


class MainTests(unittest.TestCase):
    def run_main(self, deployed_state) -> tuple[int, str]:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        body = os.path.join(tmp.name, "body.md")
        with open(body, "w", encoding="utf-8") as handle:
            handle.write("## Summary\n")
        out = io.StringIO()
        with mock.patch.object(rc, "added_paths", return_value=[UP]), \
                redirect_stdout(out):  # fmt: skip
            code = rc.main(["--body", body], deployed=deployed_state)
        return code, out.getvalue()

    def test_an_unreadable_body_holds(self) -> None:
        out = io.StringIO()
        with redirect_stdout(out):
            code = rc.main(["--body", "/nonexistent/body.md"], deployed=unasked)
        self.assertEqual(code, 2)
        self.assertIn("| hold |", out.getvalue())

    def test_skipped_prints_its_reason(self) -> None:
        code, out = self.run_main(never_deployed)
        self.assertEqual(code, 0)
        self.assertIn("| skipped |", out)

    def test_the_real_reader_switches_the_verdict(self) -> None:
        for values, verdict, want in (({}, "skipped", 0),
                                      ({"node.deployed": True}, "absent", 1)):  # fmt: skip
            dev_config_fixture.use(self, values)
            code, out = self.run_main(rc.read_deployed)
            self.assertEqual(code, want, values)
            self.assertIn(f"| {verdict} |", out)

    def test_an_unreadable_config_holds(self) -> None:
        def broken() -> bool:
            raise dev_config.DevConfigError("malformed TOML at line 3")

        code, out = self.run_main(broken)
        self.assertEqual(code, 2)
        self.assertIn("| hold |", out)
        self.assertIn("malformed TOML", out)


if __name__ == "__main__":
    unittest.main()
