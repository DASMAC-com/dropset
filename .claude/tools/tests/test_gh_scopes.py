"""Tests for ``gh_scopes.py`` — the one needed-scope set and its parser."""

from __future__ import annotations

import unittest

import gh_scopes

STATUS = """github.com
  ✓ Logged in to github.com account someone (keyring)
  - Active account: true
  - Git operations protocol: https
  - Token: gho_************************************
  - Token scopes: {scopes}
"""


class ParseTests(unittest.TestCase):
    def test_a_classic_token_lists_its_scopes(self):
        text = STATUS.format(scopes="'gist', 'notifications', 'repo'")
        self.assertEqual(
            gh_scopes.token_scopes(text), {"gist", "notifications", "repo"}
        )

    def test_none_is_an_empty_set(self):
        self.assertEqual(gh_scopes.token_scopes(STATUS.format(scopes="none")), set())

    def test_an_older_gh_s_unquoted_list_splits_on_commas(self):
        text = STATUS.format(scopes="gist, read:org, repo")
        self.assertEqual(gh_scopes.token_scopes(text), {"gist", "read:org", "repo"})

    def test_only_the_github_com_block_is_read(self):
        other = "ghe.example\n  - Token scopes: 'repo', 'notifications'\n"
        fine = "github.com\n  ✓ Logged in\n  - Token: github_pat_**\n"
        self.assertIsNone(gh_scopes.token_scopes(other + fine))
        classic = STATUS.format(scopes="'repo'")
        self.assertEqual(gh_scopes.token_scopes(other + classic), {"repo"})

    def test_no_scopes_line_is_unknown(self):
        text = "  ✓ Logged in\n  - Token: github_pat_****\n"
        self.assertIsNone(gh_scopes.token_scopes(text))


class CheckTests(unittest.TestCase):
    def test_every_needed_scope_is_present(self):
        text = STATUS.format(scopes=", ".join(f"'{s}'" for s in gh_scopes.NEEDED))
        self.assertEqual(gh_scopes.check(text), ("present", []))

    def test_missing_scopes_come_in_needed_order(self):
        text = STATUS.format(scopes="'repo'")
        self.assertEqual(
            gh_scopes.check(text),
            ("missing", ["read:org", "workflow", "notifications"]),
        )

    def test_a_broader_scope_satisfies_an_implied_one(self):
        text = STATUS.format(scopes="'repo', 'admin:org', 'workflow', 'notifications'")
        self.assertEqual(gh_scopes.check(text), ("present", []))

    def test_a_fine_grained_token_is_unknown(self):
        self.assertEqual(gh_scopes.check("  - Token: github_pat_**"), ("unknown", []))

    def test_the_refresh_command_names_every_scope(self):
        self.assertEqual(
            gh_scopes.refresh_command(["workflow", "notifications"]),
            "gh auth refresh -h github.com -s workflow,notifications",
        )


if __name__ == "__main__":
    unittest.main()
