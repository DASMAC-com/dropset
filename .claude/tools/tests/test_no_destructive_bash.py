#!/usr/bin/env python3
"""Unit tests for the destructive-command guard hook.

**Why this exists as a test module and not only as `--self-test`.** The hook
ships with a built-in self-test, but a hand-invoked flag is not a gate: nothing
ran it, so `make tools-tests` would have stayed green through a regression that
reordered the deny check and the marker read. That is the same
committed-but-unwired shape `make hook-wiring` exists to catch, one level down.

The properties pinned hardest are the two whose failure is silent:

* a comment ends at the **newline**, so a commented first line cannot swallow
  the rest of a multi-line command;
* the **deny** tier is decided before the escape marker is read, so no marker
  can lift it.

Both were live bypasses found by adversarial review of this hook.
"""

from __future__ import annotations

import os
import sys
import unittest

sys.path.insert(
    0,
    os.path.join(
        os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))),
        "hooks",
    ),
)

import no_destructive_bash as guard  # noqa: E402


def _evaluate(command: str) -> int:
    return guard.evaluate({"tool_name": "Bash", "tool_input": {"command": command}})[0]


class SelfTestTests(unittest.TestCase):
    def test_the_hooks_own_self_test_passes(self):
        # Runs the hook's built-in case table under the suite, so the flag is
        # no longer the only thing that exercises it.
        self.assertEqual(guard._self_test(), 0)


class MultiLineCommentTests(unittest.TestCase):
    """A comment ends at the newline — the bypass this hook shipped with."""

    def test_a_commented_first_line_does_not_hide_a_deny_below_it(self):
        self.assertEqual(_evaluate("ls # check\nrm -rf /"), 2)

    def test_a_commented_first_line_does_not_hide_an_ask_below_it(self):
        self.assertEqual(_evaluate("ls # check\nrm -rf build"), 2)

    def test_a_benign_multi_line_command_is_still_allowed(self):
        self.assertEqual(_evaluate("echo one # note\necho two"), 0)

    def test_a_trailing_line_does_not_defeat_the_deny_end_anchor(self):
        # The deny patterns anchor the target at end-of-line; classifying the
        # whole blob as one string would let an appended line defeat them.
        self.assertEqual(_evaluate("rm -rf /\necho done"), 2)

    def test_a_quoted_hash_is_not_a_comment(self):
        self.assertEqual(_evaluate("echo '# not a comment'\nrm -rf /"), 2)

    def test_split_comments_bounds_each_comment_to_its_line(self):
        effective, comments = guard.split_comments("ls # a\nrm -rf / # b")
        self.assertIn("rm -rf /", effective)
        self.assertIn("# a", comments)
        self.assertIn("# b", comments)


class DenyTierTests(unittest.TestCase):
    """No marker lifts these, and the tier is decided before the marker."""

    def test_the_marker_cannot_lift_a_deny(self):
        self.assertEqual(_evaluate("rm -rf / #destructive-ok"), 2)

    def test_the_marker_cannot_lift_a_deny_on_a_multi_line_command(self):
        self.assertEqual(_evaluate("rm -rf / #destructive-ok\necho done"), 2)

    def test_uppercase_R_is_recursive_on_macos(self):
        # BSD/macOS `rm` takes -R. A case-sensitive `r` left these entirely
        # unclassified — no deny, no ask, no message.
        for command in ("rm -Rf /", "rm -Rf ~", "rm -fR $HOME"):
            with self.subTest(command=command):
                self.assertEqual(guard.classify(command)[0], "deny")

    def test_a_trailing_slash_on_home_is_still_catastrophic(self):
        for command in ("rm -rf ~/", "rm -rf $HOME/", "rm -rf ${HOME}"):
            with self.subTest(command=command):
                self.assertEqual(guard.classify(command)[0], "deny")

    def test_a_force_push_to_the_default_branch_denies_in_either_flag_order(self):
        for command in (
            "git push --force origin main",
            "git push origin main --force",
            "git push origin master -f",
        ):
            with self.subTest(command=command):
                self.assertEqual(guard.classify(command)[0], "deny")

    def test_a_refspec_force_push_carries_no_flag_and_still_denies(self):
        self.assertEqual(guard.classify("git push origin +main:main")[0], "deny")

    def test_a_leased_force_push_to_the_default_branch_still_denies(self):
        """The ask-tier lease exemption must not reach the deny tier.

        A lease makes a force-push safe with respect to *other sessions*, which
        is why the ask tier exempts it; it says nothing about whether rewriting
        the DEFAULT branch was intended. The deny tier therefore lists the lease
        spelling in its own right, and this pins that the two tiers disagree on
        purpose — narrowing the ask must not be read as narrowing this.
        """
        for command in (
            "git push --force-with-lease origin main",
            "git push origin main --force-with-lease",
            "git push --force-with-lease=main:abc123 origin master",
        ):
            with self.subTest(command=command):
                self.assertEqual(guard.classify(command)[0], "deny")


class EnvDumpTests(unittest.TestCase):
    """A bare environment dump denies; a named read passes."""

    def test_a_bare_dump_denies_in_each_spelling(self):
        for command in ("env", "printenv", "export -p", "set", "env | grep X"):
            with self.subTest(command=command):
                self.assertEqual(_evaluate(command), 2)

    def test_the_marker_cannot_lift_a_dump(self):
        self.assertEqual(_evaluate("env #destructive-ok"), 2)

    def test_the_message_names_the_one_variable_remedy(self):
        message = guard.evaluate(
            {"tool_name": "Bash", "tool_input": {"command": "env"}}
        )[1]
        self.assertIn("printenv <NAME>", message)
        self.assertIn("whole environment", message)
        self.assertNotIn('test -n "$NAME"', message)

    def test_a_named_read_and_a_command_under_env_pass(self):
        for command in ("printenv DS_MODEL_ADVISOR", "env FOO=1 make lint", "set -x"):
            with self.subTest(command=command):
                self.assertEqual(_evaluate(command), 0)

    def test_a_named_session_secret_read_denies(self):
        for secret in sorted(guard.SESSION_SECRETS):
            for command in (
                f"printenv {secret}",
                f'echo "${secret}"',
                f"printenv {secret} #destructive-ok",
            ):
                with self.subTest(command=command):
                    code, message = guard.evaluate(
                        {"tool_name": "Bash", "tool_input": {"command": command}}
                    )
                    self.assertEqual(code, 2)
                    self.assertIn(f"session secret `{secret}`", message)
                    # Only the secret-read message carries this remedy; the
                    # dump message interpolates the reason too.
                    self.assertIn('test -n "$NAME"', message)

    def test_a_non_secret_name_still_reads(self):
        for command in ("printenv LINEAR_TEAM_ID", 'echo "$LINEAR_API_KEY_HINT"'):
            with self.subTest(command=command):
                self.assertEqual(_evaluate(command), 0)

    def test_a_missing_tokenizer_fails_open(self):
        saved, guard.sh = guard.sh, None
        try:
            self.assertIsNone(guard.env_dump_reason("env"))
        finally:
            guard.sh = saved


class AskTierTests(unittest.TestCase):
    def test_the_marker_lifts_an_ask(self):
        self.assertEqual(_evaluate("rm -rf build #destructive-ok"), 0)

    def test_a_quoted_marker_does_not_lift_an_ask(self):
        self.assertEqual(_evaluate("grep '#destructive-ok' log.txt && rm -rf build"), 2)

    def test_a_recursive_delete_outside_the_catastrophic_set_is_ask(self):
        self.assertEqual(guard.classify("rm -rf /tmp/scratch")[0], "ask")


class FalsePositiveTests(unittest.TestCase):
    """A guard that blocks safe commands is a guard that gets turned off.

    That is a security outcome, not a usability one, which is why these are
    pinned as hard as the bypasses.
    """

    def test_a_leased_force_push_to_a_feature_branch_is_not_blocked(self):
        """The rebase workflow's every push, which used to ask.

        Rebasing is mandatory at `init-pr`'s bootstrap and `review-pr` step 2, and
        again at the handoff whenever main moves mid-run, so this fires on
        essentially every branch that outlives one main commit. `\\b` after
        `--force` matches before the `-` of `-with-lease`, so the lease spelling
        tripped the ask tier until the branch grew a lookahead.
        """
        for command in (
            "git push --force-with-lease origin eng-942",
            "git push --force-with-lease",
            "git push --force-with-lease=eng-942:abc123 origin eng-942",
        ):
            with self.subTest(command=command):
                self.assertIsNone(guard.classify(command)[0])

    def test_a_leaseless_force_push_to_a_feature_branch_still_asks(self):
        """The exemption is a narrowing, not a hole.

        Every lease-less spelling still asks, including `--force-if-includes`
        (which forces nothing alone, so it only appears beside a real force) and
        a bare `--force` written alongside a lease.
        """
        for command in (
            "git push --force origin eng-942",
            "git push -f origin eng-942",
            "git push origin +eng-942:eng-942",
            "git push --force-if-includes origin eng-942",
            "git push --force-with-lease --force origin eng-942",
        ):
            with self.subTest(command=command):
                self.assertEqual(guard.classify(command)[0], "ask")

    def test_git_clean_dry_run_is_not_blocked(self):
        # `-n` is the DRY RUN, and `git clean -ndx` is the recommended preview.
        for command in ("git clean -ndx", "git clean -nx", "git clean --dry-run -x"):
            with self.subTest(command=command):
                self.assertIsNone(guard.classify(command)[0])

    def test_git_clean_that_really_deletes_is_still_blocked(self):
        self.assertEqual(guard.classify("git clean -fdx")[0], "ask")

    def test_destructive_sql_words_in_a_commit_message_are_not_blocked(self):
        # This repo commits with -m constantly, and these words are ordinary
        # English. Un-gated patterns blocked all three.
        for message in (
            'git commit -m "Drop table borders in the report"',
            'git commit -m "Delete from the dictionary the single-file words"',
            'git commit -m "Truncate table headers to two lines"',
        ):
            with self.subTest(message=message):
                self.assertIsNone(guard.classify(message)[0])

    def test_destructive_sql_through_a_real_client_is_still_blocked(self):
        for command in (
            "psql -c 'DROP TABLE ticks'",
            "psql -c 'TRUNCATE TABLE ticks'",
            "psql -c 'DELETE FROM ticks'",
        ):
            with self.subTest(command=command):
                self.assertEqual(guard.classify(command)[0], "ask")

    def test_a_scoped_sql_delete_is_not_blocked(self):
        self.assertIsNone(
            guard.classify("psql -c 'DELETE FROM ticks WHERE ts < now()'")[0]
        )


class ScopeTests(unittest.TestCase):
    def test_a_non_bash_tool_is_none_of_this_hooks_business(self):
        self.assertEqual(
            guard.evaluate(
                {"tool_name": "Write", "tool_input": {"command": "rm -rf /"}}
            )[0],
            0,
        )

    def test_a_malformed_payload_fails_open(self):
        # A guard that wedges the session on bad input is worse than one that
        # misses a command.
        for payload in (
            None,
            [],
            {"tool_name": "Bash"},
            {"tool_name": "Bash", "tool_input": None},
        ):
            with self.subTest(payload=payload):
                self.assertEqual(guard.evaluate(payload)[0], 0)

    def test_an_empty_command_is_allowed(self):
        self.assertEqual(_evaluate("   "), 0)


if __name__ == "__main__":
    unittest.main()
