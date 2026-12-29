#!/usr/bin/env python3
# cspell:word checkip
"""Behavior tests for the session verbs' SUBSTRATE machinery (stdlib unittest).

Three ratified properties are asserted here, each of which fails silently in
production if it regresses — which is the whole reason they are tested rather
than reviewed:

  * Each verb launches its tier's model, delivered as a command-scoped
    `ANTHROPIC_MODEL`, and a config that does not resolve launches nothing.
    The fallbacks keep the `[1m]` suffix: Bedrock defaults an unsuffixed id to
    the 200k window and reports nothing, so losing it looks exactly like a
    session that filled up.
  * An absent marker reads as `anthropic`. Every session predating markers is
    a subscription session, and the conservative error is spending the subscription
    window rather than spending credits on something unintended.
  * A subscription verb CLEARS inherited Bedrock exports. The helpers export into the
    calling shell (they must — a child process could not set what `claude`
    inherits), so a tab that ran `task` stays a Bedrock tab afterwards, and the
    subscription pin is expressed as the ABSENCE of `CLAUDE_CODE_USE_BEDROCK`.

Landing as Python driving real `zsh`, for the same reason `test_dropset_pull.py`
does: `make tools-tests` already discovers `test_*.py` under `.claude/scripts`
and the repo has no shell test runner. The shell-side branches ARE the
substance, so porting the logic to Python and testing that instead would test
the easy half.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from zsh_test_env import hermetic_env, typed_config

INIT = Path(__file__).resolve().parents[1] / "shell" / "init.zsh"

# No case may reach a real iTerm tab, whatever it forgets to stub: inherited by
# every zsh this spawns (`iterm_api.DISABLED_ENV`).
os.environ["DROPSET_ITERM_DISABLED"] = "1"

# The helpers are zsh and deliberately so (`<->` all-digit tests, `>|` clobber),
# and the Linux CI runner ships no zsh: without this guard every case fails with
# FileNotFoundError, which says nothing about the code under test.
_NEEDS_ZSH = "the session helpers are zsh; no zsh on this machine"


@unittest.skipUnless(shutil.which("zsh"), _NEEDS_ZSH)
class SubstrateHarness(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.repo = Path(self._tmp.name) / "repo"
        (self.repo / ".claude").mkdir(parents=True)
        self.claude_home = Path(self._tmp.name) / "claude-home"

    def _zsh(self, body, *, env=None):
        """Source the real init against a scratch `_DROPSET_REPO`, then run `body`."""
        script = (
            f'source "{INIT}" 2>/dev/null; '
            f'_DROPSET_REPO="{self.repo}"; '
            f'_DROPSET_SUBSTRATE_DIR="{self.repo}/.claude/session-substrate"; '
            # The MCP server set is test_shell_launcher's `McpServerSetTest`.
            "_dropset_mcp_args() { reply=(); }; "
            f"{body}"
        )
        # `_dropset_session` globs the projects tree for a session id, so a case must
        # never see the operator's real transcripts. The fleet knobs every
        # launch requires (`_dropset_fleet_knobs`) go under the case's own `env`.
        merged = {**_FLEET, **(env or {})}
        child_env = hermetic_env(
            self.claude_home,
            env={k: v for k, v in merged.items() if "." not in k},
            config=typed_config({k: v for k, v in merged.items() if "." in k}),
        )
        return subprocess.run(
            ["zsh", "-c", script],
            capture_output=True,
            text=True,
            check=False,
            env=child_env,
        )


#: A dev config with every tier set. Placeholder ids, never real ones: the
#: repo pins no model, and a test that did would need editing every release.
#: A dotted key is a dev config key, written to the case's fixture file; any
#: other name is the case's environment.
_CONFIG = {
    "models.advisor": "judge-model[1m]",
    "models.executor": "work-model[1m]",
    "models.helper": "help-model[1m]",
    "models.background": "bg-profile-id",
}

#: The fleet knobs every launch requires (the cargo pair while the pool is
#: on); set by the harness, so a case passing "" for one exercises the refusal.
_FLEET = {
    "fleet.total": "16",
    "fleet.cpu_load_max": "16",
    "cargo_pool.lanes": "2",
    "CARGO_BUILD_JOBS": "8",
}


class TierResolution(SubstrateHarness):
    """`_dropset_tier` — the role → model + substrate table, and its refusals."""

    def _tier(self, tier, override="", env=None):
        result = self._zsh(
            f"_dropset_tier {tier} '{override}'", env={**_CONFIG, **(env or {})}
        )
        return result, result.stdout.splitlines()

    def test_the_default_substrates(self):
        # No tier has a configured substrate: with none handed in (only the
        # `models` listing does that) each reads Bedrock.
        result, lines = self._tier("advisor")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(lines, ["judge-model[1m]", "bedrock"])
        result, lines = self._tier("executor")
        self.assertEqual(lines, ["work-model[1m]", "bedrock"])
        result, lines = self._tier("helper")
        self.assertEqual(lines, ["help-model[1m]", "bedrock"])

    def test_an_unset_model_refuses_and_names_the_variable(self):
        # No committed fallback: an unset tier must not launch on some id the
        # repo carried, which is the generation-stale slip the tiers retire.
        for tier, var in (
            ("advisor", "models.advisor"),
            ("executor", "models.executor"),
            ("helper", "models.helper"),
        ):
            with self.subTest(tier=tier):
                result, lines = self._tier(tier, env={var: ""})
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(lines, [])
                self.assertIn(f"{var} is unset", result.stderr)

    def test_the_configured_model_wins_verbatim(self):
        # The runtime config is the one place a new model lands, so a
        # configured string must reach the launch untouched.
        result, lines = self._tier("advisor", env={"models.advisor": "next-model[1m]"})
        self.assertEqual(lines, ["next-model[1m]", "bedrock"])

    def test_the_handed_in_substrate_is_the_one_used(self):
        # An `[Architect/Anthropic]` token or a daily verb's word: no config.
        result, lines = self._tier("advisor", "anthropic")
        self.assertEqual(lines, ["judge-model[1m]", "anthropic"])

    def test_an_unknown_substrate_refuses_to_launch(self):
        # The pre-session half of fail-fast: refuse offline, before a session
        # starts and fails on its first turn.
        result, lines = self._tier("advisor", "local")
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(lines, [])
        self.assertIn("must be anthropic or bedrock", result.stderr)

    def test_a_model_with_whitespace_refuses_to_launch(self):
        result, lines = self._tier("executor", env={"models.executor": "claude opus"})
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(lines, [])
        # The reason, so an undefined function or a syntax error cannot pass.
        self.assertIn("is not a model id", result.stderr)

    def test_an_unknown_tier_refuses(self):
        result, lines = self._tier("frontier")
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(lines, [])
        self.assertIn("unknown model tier", result.stderr)

    def test_config_escapes_are_echoed_literally(self):
        # The refusal echoes operator config, so `print -r`: no escape expands.
        result, _ = self._tier("advisor", "x\\tbad")
        self.assertIn("x\\tbad", result.stderr)

    def test_an_unsuffixed_model_on_bedrock_warns_but_is_honored(self):
        # Warn, never refuse: the override is the operator's to make.
        result, lines = self._tier(
            "executor", env={"models.executor": "us.anthropic.some-model"}
        )
        self.assertEqual(lines, ["us.anthropic.some-model", "bedrock"])
        self.assertIn("no context-window", result.stderr)

    def test_a_suffixed_model_is_silent(self):
        # The positive assertion keeps the `assertNotIn` from passing
        # vacuously when the function emits nothing at all.
        result, lines = self._tier(
            "executor", env={"models.executor": "work-model[200k]"}
        )
        self.assertEqual(lines, ["work-model[200k]", "bedrock"])
        self.assertNotIn("no context-window", result.stderr)


class VerbLaunch(SubstrateHarness):
    """End-to-end through each verb, with `claude` stubbed to report its env.

    The model is delivered as a command-scoped `ANTHROPIC_MODEL`, so the stub
    sees it and the shell afterwards must not — that is the no-leak property.
    """

    _STUBS = (
        'claude() { print -r -- "MODEL=${ANTHROPIC_MODEL-unset}'
        " USE=${CLAUDE_CODE_USE_BEDROCK-unset}"
        # Through `printenv`, a child process, so only an EXPORT is seen.
        " SUB=$(printenv CLAUDE_CODE_SUBAGENT_MODEL || print unset)"
        " SONNET=$(printenv ANTHROPIC_DEFAULT_SONNET_MODEL || print unset)"
        " WINDOW=$(printenv CLAUDE_CODE_AUTO_COMPACT_WINDOW || print unset)"
        ' ARGS=$*"; }; '
        "_dropset_base() { :; }; _dropset_secrets() { :; }; _dropset_aws_login() { :; }; "
        "_dropset_pull() { :; }; "
        # A warm day: these cases test the scheduler's own launch, not the
        # fresh-day pre-launch (`test_daily_cycle_loop.PreLaunch`).
        "_dropset_plan_fresh_day() { return 1; }; "
        # The model probe's transport: argv and stdin logged apart, so a case
        # can tell where the token went; the reply is the env's to choose.
        'curl() { print -r -- "ARGV=$* STDIN=$(cat)" >> "$_DROPSET_REPO/curl.log"; '
        'printf \'%s\\n%s\' "${PROBE_BODY:-ok}" "${PROBE_CODE:-200}"; }; '
    )
    _AFTER = '; print -r -- "RC=$?"; print -r -- "AFTER=${ANTHROPIC_MODEL-unset}"'
    _TOKEN = {"AWS_BEARER_TOKEN_BEDROCK": "placeholder-key"}

    def _launch(self, verb, env=None):
        result = self._zsh(
            self._STUBS + verb + self._AFTER, env={**_CONFIG, **(env or {})}
        )
        return result, result.stdout

    def test_plan_launches_the_advisor_tier_on_bedrock(self):
        result, out = self._launch("schedule", env=self._TOKEN)
        self.assertIn("MODEL=judge-model[1m] USE=1", out, result.stderr)
        # No `--model` flag: the environment is the one delivery mechanism.
        self.assertNotIn("--model", out)
        self.assertIn("AFTER=unset", out)
        result, out = self._launch("schedule bedrock", env=self._TOKEN)
        self.assertIn("MODEL=judge-model[1m] USE=1", out, result.stderr)

    def test_a_board_role_reads_its_tier_and_substrate_keys(self):
        # A changed key moves one role and leaves the others where they were.
        result, out = self._launch(
            "schedule",
            env={
                **self._TOKEN,
                "tier.schedule": "helper",
                "substrate.schedule": "anthropic",
            },
        )
        self.assertIn("MODEL=help-model[1m] USE=unset", out, result.stderr)
        result, out = self._launch(
            "curate", env={**self._TOKEN, "tier.schedule": "helper"}
        )
        self.assertIn("MODEL=judge-model[1m] USE=1", out, result.stderr)

    def test_a_typed_word_wins_over_the_substrate_key(self):
        env = {**self._TOKEN, "substrate.curate": "anthropic"}
        result, out = self._launch("curate", env=env)
        self.assertIn("USE=unset", out, result.stderr)
        result, out = self._launch("curate bedrock", env=env)
        self.assertIn("MODEL=judge-model[1m] USE=1", out, result.stderr)

    def test_the_sign_in_gate_reads_a_reopens_recorded_substrate(self):
        # The key says anthropic, but the day's session ran on Bedrock: the
        # gate must see `bedrock`, or it skips the token read the launch needs.
        env = {**self._TOKEN, "substrate.schedule": "anthropic"}
        self._launch("schedule bedrock", env=env)
        result, out = self._launch(
            self._plan_transcript()
            + '_dropset_op_gate() { print -r -- "GATE=$2"; }; schedule',
            env=env,
        )
        self.assertIn("GATE=bedrock", out, result.stderr)

    def test_a_bare_audit_launches_on_its_substrate_key(self):
        for value, use in (("anthropic", "unset"), ("bedrock", "1")):
            with self.subTest(value=value):
                result, out = self._launch(
                    "audit", env={**self._TOKEN, "substrate.audit": value}
                )
                self.assertIn(f"USE={use} ", out, result.stderr)
                # Today's session now exists on that substrate; forget it.
                shutil.rmtree(self.repo / ".claude/session-substrate")

    def test_a_bare_audit_launches_on_its_tier_key(self):
        result, out = self._launch("audit", env={**self._TOKEN, "tier.audit": "helper"})
        self.assertIn("MODEL=help-model[1m] ", out, result.stderr)

    def test_a_typed_audit_word_wins_over_the_substrate_key(self):
        result, out = self._launch(
            "audit bedrock", env={**self._TOKEN, "substrate.audit": "anthropic"}
        )
        self.assertIn("MODEL=work-model[1m] USE=1", out, result.stderr)

    def test_a_bare_audit_reopen_keeps_a_bedrock_record(self):
        # The key says anthropic, but the day's session ran on Bedrock: the
        # gate and the launch both follow the record.
        env = {**self._TOKEN, "substrate.audit": "anthropic"}
        self._launch("audit bedrock", env=env)
        result, out = self._launch(
            self._transcript_for("audit")
            + '_dropset_op_gate() { print -r -- "GATE=$2"; }; audit',
            env=env,
        )
        self.assertIn("GATE=bedrock", out, result.stderr)
        self.assertIn("MODEL=work-model[1m] USE=1", out, result.stderr)
        self.assertIn("--resume", out)

    def test_an_unset_or_unknown_board_key_refuses_naming_it(self):
        for verb, key in (
            ("schedule", "tier.schedule"),
            ("curate", "substrate.curate"),
            ("audit", "tier.audit"),
            ("audit", "substrate.audit"),
        ):
            for value in ("", "nonsense"):
                with self.subTest(key=key, value=value):
                    result, out = self._launch(verb, env={**self._TOKEN, key: value})
                    self.assertNotIn("MODEL=", out)
                    self.assertIn(key, result.stderr)

    def test_every_launch_sets_the_auto_compact_window_for_the_client_only(self):
        # Unset key: the manifest default. A set key: its value. Either way the
        # client's process sees it and the shell, afterwards, does not.
        _, out = self._launch("schedule", env=self._TOKEN)
        self.assertIn("WINDOW=1000000 ", out)
        _, out = self._launch(
            "schedule", env={**self._TOKEN, "session.autocompact_window": "400000"}
        )
        self.assertIn("WINDOW=400000 ", out)
        _, out = self._launch(
            'schedule; print -r -- "SHELL=$(printenv CLAUDE_CODE_AUTO_COMPACT_WINDOW'
            ' || print unset)"',
            env=self._TOKEN,
        )
        self.assertIn("SHELL=unset", out)

    def test_the_bare_picker_hands_the_client_the_auto_compact_window(self):
        # `issue resume` skips `_dropset_claude`, so it sets the window itself.
        result, out = self._launch("issue resume")
        self.assertIn("WINDOW=1000000 ", out, result.stderr)
        result, out = self._launch(
            "issue resume", env={"session.autocompact_window": "400000"}
        )
        self.assertIn("WINDOW=400000 ", out, result.stderr)
        _, out = self._launch(
            'issue resume; print -r -- "SHELL=$(printenv'
            ' CLAUDE_CODE_AUTO_COMPACT_WINDOW || print unset)"'
        )
        self.assertIn("SHELL=unset", out)

    def test_plan_anthropic_is_the_subscription_override(self):
        result, out = self._launch("schedule anthropic", env=self._TOKEN)
        self.assertIn("MODEL=judge-model[1m] USE=unset", out, result.stderr)

    def test_plan_rejects_any_other_word(self):
        result, out = self._launch("schedule local")
        self.assertIn("RC=1", out)
        self.assertNotIn("MODEL=", out)

    def test_dev_on_a_started_day_reopens_the_scheduler(self):
        # A warm day (the stub above): every form `schedule` takes or refuses,
        # `dev` takes or refuses the same way, to the same scheduler launch.
        for words in ("", " bedrock", " anthropic", " local", " anthropic extra"):
            with self.subTest(words=words):
                _, want = self._launch("schedule" + words, env=self._TOKEN)
                _, got = self._launch("dev" + words, env=self._TOKEN)
                self.assertEqual(got, want)

    def _plan_transcript(self):
        """Write a transcript for today's first `schedule` id, so the launch reopens."""
        return self._transcript_for("schedule")

    def _transcript_for(self, kind):
        return (
            f"sid=$(_dropset_daily_sid {kind} 0 $(date +%Y%m%d)); "
            'mkdir -p "$CLAUDE_CONFIG_DIR/projects/some-slug"; '
            ': >| "$CLAUDE_CONFIG_DIR/projects/some-slug/$sid.jsonl"; '
        )

    def test_a_plan_reopen_lands_on_the_development_sessions_substrate(self):
        # The day's `schedule anthropic` recorded the subscription; a bare reopen must
        # not drift onto the Bedrock default mid-day.
        self._launch("schedule anthropic")
        result, out = self._launch(
            self._plan_transcript() + "schedule", env=self._TOKEN
        )
        self.assertIn("MODEL=judge-model[1m] USE=unset", out, result.stderr)
        self.assertIn("--resume", out)

    def test_a_plan_reopen_warns_and_keeps_a_mismatched_word(self):
        self._launch("schedule", env=self._TOKEN)
        result, out = self._launch(
            self._plan_transcript() + "schedule anthropic", env=self._TOKEN
        )
        self.assertIn("MODEL=judge-model[1m] USE=1", out, result.stderr)
        self.assertIn("recorded on bedrock", result.stderr)

    def test_an_unrecorded_plan_reopen_reads_as_anthropic(self):
        # A session opened before the record existed was a subscription session.
        result, out = self._launch(
            self._plan_transcript() + "schedule", env=self._TOKEN
        )
        self.assertIn("MODEL=judge-model[1m] USE=unset", out, result.stderr)
        self.assertIn("no substrate record", result.stderr)

    # The file count rides along, so two records holding one word cannot pass.
    # A launch's `<id>.class` sidecar (the machine-load class record) sits
    # beside the substrate record and is not one.
    _SESSIONS = (
        "files=($_DROPSET_SUBSTRATE_DIR/sessions/*(N)); files=(${files:#*.class}); "
        'print -r -- "SESSIONS=${#files} $(cat $files)"'
    )

    def test_every_launch_path_records_its_session_once(self):
        # `_dropset_session` (schedule, architect, chore) and `_dropset_task_start`.
        for verb, word in (
            ("schedule", "bedrock"),
            ("schedule anthropic", "anthropic"),
            ("_dropset_architect_start 12 anthropic", "anthropic"),
            ("_dropset_chore_start 12 bedrock", "bedrock"),
            ("_dropset_task_start 7 bedrock", "bedrock"),
            ("_dropset_task_start 7 anthropic", "anthropic"),
        ):
            with self.subTest(verb=verb):
                result, out = self._launch(
                    f"rm -rf $_DROPSET_SUBSTRATE_DIR; {verb}; {self._SESSIONS}",
                    env=self._TOKEN,
                )
                self.assertIn(f"SESSIONS=1 {word}\n", out, result.stderr)

    def test_a_task_session_id_is_passed_and_recorded(self):
        result, out = self._launch(
            "_dropset_task_start 7 bedrock; ls $_DROPSET_SUBSTRATE_DIR/sessions",
            env=self._TOKEN,
        )
        sid = out.splitlines()[-3]
        self.assertRegex(sid, r"^[0-9a-f-]{36}$")
        self.assertIn(f"--session-id {sid} ", out, result.stderr)

    def test_a_task_with_no_id_source_launches_nothing(self):
        result, out = self._launch(
            "_dropset_new_sid() { :; }; _dropset_task_start 7 bedrock; "
            'print -r -- "TASK_RC=$? USE=${CLAUDE_CODE_USE_BEDROCK-unset}"; '
            # A refusal must not flip an earlier session's tag marker.
            "[[ -e $_DROPSET_SUBSTRATE_DIR/7 ]] && print -r -- MARKED",
            env=self._TOKEN,
        )
        self.assertNotIn("MODEL=", out)
        self.assertNotIn("MARKED", out)
        self.assertIn("TASK_RC=1", out)
        self.assertIn("USE=unset", out)
        self.assertIn("could not generate a session id", result.stderr)

    def test_a_resume_never_rewrites_the_session_record(self):
        # A value no launch writes: a rewrite of any kind would replace it.
        result, out = self._launch(
            self._plan_transcript()
            + 'mkdir -p "$_DROPSET_SUBSTRATE_DIR/sessions"; '
            + 'print -r -- odd >| "$_DROPSET_SUBSTRATE_DIR/sessions/$sid"; '
            + f"schedule; {self._SESSIONS}",
            env=self._TOKEN,
        )
        self.assertIn("--resume", out, result.stderr)
        self.assertIn("SESSIONS=1 odd\n", out)

    def test_a_create_that_never_started_does_not_pin_its_substrate(self):
        # A Bedrock `schedule` that died before writing a transcript, then a
        # `schedule anthropic`: the session that ran is the subscription one, so the
        # record must say so, or every reopen moves it onto Bedrock.
        self._launch("schedule", env=self._TOKEN)
        result, out = self._launch(f"schedule anthropic; {self._SESSIONS}")
        self.assertIn("MODEL=judge-model[1m] USE=unset", out, result.stderr)
        self.assertIn("SESSIONS=1 anthropic\n", out)

    def test_a_reopen_reads_the_current_cycles_record(self):
        # After a cycle the day's live session is cycle 1, not cycle 0.
        result, out = self._launch(
            "day=$(date +%Y%m%d); mkdir -p $_DROPSET_SUBSTRATE_DIR/sessions; "
            "print -r -- 1 >| $_DROPSET_SUBSTRATE_DIR/schedule-cycle-$day; "
            "sid=$(_dropset_daily_sid schedule 1 $day); "
            "print -r -- anthropic >| $_DROPSET_SUBSTRATE_DIR/sessions/$sid; "
            'mkdir -p "$CLAUDE_CONFIG_DIR/projects/some-slug"; '
            ': >| "$CLAUDE_CONFIG_DIR/projects/some-slug/$sid.jsonl"; '
            'schedule; print -r -- "SID=$sid"',
            env=self._TOKEN,
        )
        self.assertIn("MODEL=judge-model[1m] USE=unset", out, result.stderr)
        sid = out.split("SID=")[1].splitlines()[0]
        self.assertIn(f"--resume {sid} ", out)

    def test_the_daily_cycle_reads_padded_and_garbage_counters(self):
        result = self._zsh(
            "f=$_DROPSET_REPO/c; _dropset_daily_cycle $f; print -r -- 01 >| $f; "
            "_dropset_daily_cycle $f; print -r -- x >| $f; _dropset_daily_cycle $f"
        )
        self.assertEqual(result.stdout.split(), ["0", "1", "0"], result.stderr)

    def test_a_plan_after_a_task_in_the_same_tab_is_not_on_bedrock(self):
        # The inherited Bedrock pin must lose to the verb's own tier.
        result, out = self._launch(
            "_dropset_task_start 7 bedrock; schedule anthropic", env=self._TOKEN
        )
        lines = [ln for ln in out.splitlines() if ln.startswith("MODEL=")]
        self.assertEqual(len(lines), 2, out)
        self.assertTrue(lines[0].startswith("MODEL=work-model[1m] USE=1"))
        self.assertTrue(lines[1].startswith("MODEL=judge-model[1m] USE=unset"))

    def test_task_launches_the_executor_tier_on_bedrock(self):
        result, out = self._launch("_dropset_task_start 7 bedrock", env=self._TOKEN)
        self.assertIn("MODEL=work-model[1m] USE=1", out, result.stderr)
        # The bare number names the worktree and the session alike.
        self.assertIn("-w 7 -n 7", out)

    def test_an_anthropic_task_records_its_substrate(self):
        # The marker the launch writes is read raw: `_dropset_substrate_read` would
        # map a stale `seat` to anthropic too, so it cannot tell them apart.
        marker = 'print -r -- "MARK=$(<$_DROPSET_SUBSTRATE_DIR/7)"'
        result, out = self._launch(f"_dropset_task_start 7 anthropic; {marker}")
        self.assertIn("MODEL=work-model[1m] USE=unset", out, result.stderr)
        self.assertIn("MARK=anthropic", out)

    def test_a_bad_substrate_launches_nothing(self):
        # With a token, so a missing-token refusal cannot satisfy it instead.
        result, out = self._launch("_dropset_task_start 7 seat", env=self._TOKEN)
        self.assertIn("RC=1", out)
        self.assertNotIn("MODEL=", out)

    def test_the_resume_internal_takes_an_advisor_tree_by_the_generic_path(self):
        # `fleet` types `issue <n>`; an advisor tree on Bedrock resumes
        # by tag, on the advisor model, with the sub-agent tiers pinned as on
        # every Bedrock launch.
        result, out = self._launch(
            'mkdir -p "$_DROPSET_REPO/.claude/worktrees/13"; '
            "_dropset_substrate_write 13 bedrock advisor; "
            "python3() { :; }; _dropset_task_resume 13",
            env=self._TOKEN,
        )
        self.assertIn(
            "MODEL=judge-model[1m] USE=1 SUB=work-model[1m] SONNET=help-model[1m]"
            " WINDOW=1000000 ARGS=--resume 13 ",
            out,
            result.stderr,
        )

    def test_chore_launches_the_helper_tier_on_bedrock_with_no_worktree(self):
        result, out = self._launch(
            "_dropset_chore_start eng-7 bedrock", env=self._TOKEN
        )
        self.assertIn("MODEL=help-model[1m] USE=1", out, result.stderr)
        # The skill is the whole prompt, and nothing creates a worktree.
        self.assertIn("-n 7 --permission-mode auto /chore 7", out)
        self.assertNotIn("-w", out)
        self.assertNotIn("/init-pr", out)

    #: Writes the kick-off `session_dispatch.py --kickoff` leaves for issue 7.
    _KICKOFF = (
        'mkdir -p "$_DROPSET_SUBSTRATE_DIR"; '
        "print -r -- 'rebase first' >| \"$_DROPSET_SUBSTRATE_DIR/7.kickoff.md\"; "
    )

    def _kickoff_left(self):
        return (self.repo / ".claude/session-substrate/7.kickoff.md").exists()

    def test_a_kickoff_rides_the_boot_prompt_once(self):
        for verb, prompt in (
            ("_dropset_task_start 7 bedrock", "/init-pr"),
            ("_dropset_chore_start 7 bedrock", "/chore 7"),
        ):
            with self.subTest(verb=verb):
                result, out = self._launch(self._KICKOFF + verb, env=self._TOKEN)
                self.assertIn(
                    f"{prompt}\n\nKick-off from the dispatcher:\n\nrebase first",
                    out,
                    result.stderr,
                )
                self.assertFalse(self._kickoff_left())
                # Consumed: the next launch boots on the bare prompt.
                result, out = self._launch(verb, env=self._TOKEN)
                self.assertNotIn("Kick-off", out, result.stderr)

    def test_a_reopen_takes_the_kickoff_as_its_next_message(self):
        # `issue <n>` is idempotent and a chore relaunch common, so a
        # kick-off to an existing session must not be dropped or left behind.
        reopen = (
            "sid=$(_dropset_topic_sid chore 7); "
            'mkdir -p "$CLAUDE_CONFIG_DIR/projects/some-slug"; '
            ': >| "$CLAUDE_CONFIG_DIR/projects/some-slug/$sid.jsonl"; '
        )
        result, out = self._launch(
            self._KICKOFF + reopen + "_dropset_chore_start 7 bedrock", env=self._TOKEN
        )
        self.assertIn("ARGS=--resume", out, result.stderr)
        self.assertIn(
            "--permission-mode auto Kick-off from the dispatcher:\n\nrebase first",
            out,
        )
        self.assertNotIn("/chore 7", out)
        self.assertFalse(self._kickoff_left())
        # And a reopen with no kick-off passes no prompt at all.
        result, out = self._launch(
            reopen + "_dropset_chore_start 7 bedrock", env=self._TOKEN
        )
        self.assertNotIn("Kick-off", out, result.stderr)

    #: A first-party-shaped placeholder, so the probe maps it to a profile
    #: rather than skipping it as an alias.
    _PROBED = {"models.helper": "claude-help-model[1m]"}

    def _curl_log(self):
        log = self.repo / "curl.log"
        return log.read_text() if log.exists() else ""

    def test_a_bedrock_chore_probes_the_model_before_launching(self):
        result, out = self._launch(
            "_dropset_chore_start 7 bedrock", env={**self._TOKEN, **self._PROBED}
        )
        self.assertIn("MODEL=claude-help-model[1m] USE=1", out, result.stderr)
        log = self._curl_log()
        # The Bedrock profile, window suffix dropped, asked for one token.
        self.assertIn("/model/us.anthropic.claude-help-model/converse", log)
        self.assertIn('"maxTokens":1', log)
        # The key rides stdin, never argv, where `ps` would show it.
        argv, stdin = log.split(" STDIN=", 1)
        self.assertNotIn("placeholder-key", argv)
        self.assertIn("Authorization: Bearer placeholder-key", stdin)

    def test_a_model_that_does_not_answer_launches_nothing(self):
        # The 1843 failure: a tab that 403s on every turn.
        denied = "Model access is denied due to aws-marketplace:Subscribe"
        result, out = self._launch(
            "_dropset_chore_start 7 bedrock || print -r -- REFUSED; "
            'print -r -- "USE_AFTER=${CLAUDE_CODE_USE_BEDROCK-unset}"',
            env={
                **self._TOKEN,
                **self._PROBED,
                "PROBE_CODE": "403",
                "PROBE_BODY": denied,
            },
        )
        self.assertIn("REFUSED", out)
        self.assertNotIn("MODEL=", out)
        self.assertIn("USE_AFTER=unset", out)
        self.assertIn("HTTP 403", result.stderr)
        self.assertIn(denied, result.stderr)
        # Refused before the marker, so a resume cannot inherit the attempt.
        for name in ("7", "7.tier"):
            self.assertFalse((self.repo / ".claude/session-substrate" / name).exists())

    def test_an_anthropic_chore_and_an_alias_are_not_probed(self):
        result, out = self._launch("_dropset_chore_start 7 anthropic", env=self._PROBED)
        self.assertIn("MODEL=claude-help-model[1m] USE=unset", out, result.stderr)
        result, out = self._launch("_dropset_chore_start 8 bedrock", env=self._TOKEN)
        self.assertIn("MODEL=help-model[1m] USE=1", out, result.stderr)
        self.assertIn("is an alias, so it cannot be probed", result.stderr)
        self.assertEqual(self._curl_log(), "")

    def test_a_task_resume_hands_a_chore_back_to_its_own_start(self):
        # `fleet` types `issue <n>`; a chore has no worktree to resolve,
        # so it must reopen by the chore's own id, not the picker.
        self._launch("_dropset_chore_start 7 anthropic")
        result, out = self._launch("_dropset_task_resume 7")
        self.assertIn("/chore 7", out, result.stderr)
        self.assertNotIn("--resume 7", out)
        # On the substrate it recorded, not the helper tier's Bedrock default.
        self.assertIn("MODEL=help-model[1m] USE=unset", out)

    #: A live transcript for issue 7's chore, so `issue 7` reopens it.
    _CHORE_LIVE = (
        "sid=$(_dropset_topic_sid chore 7); "
        'mkdir -p "$CLAUDE_CONFIG_DIR/projects/some-slug"; '
        ': >| "$CLAUDE_CONFIG_DIR/projects/some-slug/$sid.jsonl"; '
    )

    def test_chore_anthropic_survives_every_resume_path(self):
        # `issue <n>` (what `fleet go` types) reopens on the recorded
        # substrate, never the helper tier's Bedrock default.
        self._launch("_dropset_chore_start 7 anthropic")
        for verb in (self._CHORE_LIVE + "issue 7", "_dropset_task_resume 7"):
            with self.subTest(verb=verb):
                result, out = self._launch(verb, env=self._TOKEN)
                self.assertIn("MODEL=help-model[1m] USE=unset", out, result.stderr)

    def test_a_refused_plan_bedrock_login_leaves_no_bedrock_env(self):
        result, out = self._launch(
            "_dropset_aws_login() { return 1; }; schedule bedrock; "
            'print -r -- "USE=${CLAUDE_CODE_USE_BEDROCK-unset}"',
            env=self._TOKEN,
        )
        self.assertNotIn("MODEL=", out)
        self.assertIn("USE=unset", out)

    def test_architect_launches_on_the_substrate_it_is_handed(self):
        result, out = self._launch("_dropset_architect_start 12 anthropic")
        self.assertIn("MODEL=judge-model[1m] USE=unset", out, result.stderr)
        # Session, worktree and governing issue all come from the one number.
        self.assertIn("-n 12 --permission-mode auto -w 12 /architect ENG-12", out)
        result, out = self._launch(
            "_dropset_architect_start 12 bedrock", env=self._TOKEN
        )
        self.assertIn("MODEL=judge-model[1m] USE=1", out, result.stderr)

    def test_architect_bedrock_survives_every_resume_path(self):
        # The third defect: the launch wrote no marker, so a resume came back
        # on the anthropic advisor tier.
        live = (
            "sid=$(_dropset_topic_sid architect 12); "
            'mkdir -p "$CLAUDE_CONFIG_DIR/projects/some-slug"; '
            ': >| "$CLAUDE_CONFIG_DIR/projects/some-slug/$sid.jsonl"; '
        )
        self._launch("_dropset_architect_start 12 bedrock", env=self._TOKEN)
        for verb in (live + "issue 12", "_dropset_task_resume 12"):
            with self.subTest(verb=verb):
                result, out = self._launch(verb, env=self._TOKEN)
                self.assertIn("MODEL=judge-model[1m] USE=1", out, result.stderr)

    def test_a_task_launch_takes_the_tier_back(self):
        self._launch("_dropset_architect_start 12 anthropic")
        result, out = self._launch(
            "_dropset_task_start 12 bedrock; _dropset_task_resume 12", env=self._TOKEN
        )
        self.assertEqual(out.count("MODEL=work-model[1m] USE=1"), 2, out)

    def _transcript(self, slug_of):
        """Write a transcript for the architect on 12's id under `slug_of`'s slug."""
        return (
            "sid=$(_dropset_topic_sid architect 12); "
            f'slug="${{{slug_of}//[\\/.]/-}}"; '
            'mkdir -p "$CLAUDE_CONFIG_DIR/projects/$slug"; '
            ': >| "$CLAUDE_CONFIG_DIR/projects/$slug/$sid.jsonl"; '
            'print -r -- "SID=$sid"; '
        )

    def test_a_reopen_under_the_base_slug_resumes_with_no_prompt(self):
        result, out = self._launch(
            f'cd "$_DROPSET_REPO"; {self._transcript("PWD")}_dropset_architect_start 12 anthropic'
        )
        sid = next(ln[4:] for ln in out.splitlines() if ln.startswith("SID="))
        self.assertIn(f"ARGS=--resume {sid} --permission-mode auto", out)
        self.assertNotIn("/architect", out)
        self.assertNotIn("--session-id", out)

    def test_a_reopen_under_the_worktree_slug_resumes_from_the_worktree(self):
        # The first defect: the probe built only the base-slug path, missed a
        # `-w` session filed under its worktree's slug, and re-ran the
        # bootstrap on top of the existing history.
        wt = self.repo / ".claude" / "worktrees" / "ceo-12"
        wt.mkdir(parents=True)
        result, out = self._launch(
            'claude() { print -r -- "CWD=$PWD ARGS=$*"; }; cd "$_DROPSET_REPO"; '
            'wt="$PWD/.claude/worktrees/ceo-12"; '
            f"{self._transcript('wt')}_dropset_architect_start 12 anthropic"
        )
        sid = next(ln[4:] for ln in out.splitlines() if ln.startswith("SID="))
        self.assertIn(f"/worktrees/ceo-12 ARGS=--resume {sid}", out, result.stderr)
        self.assertNotIn("/architect", out)

    _CWD_STUB = 'claude() { print -r -- "CWD=$PWD ARGS=$*"; }; cd "$_DROPSET_REPO"; '

    def test_a_copy_under_both_slugs_still_resumes_from_the_worktree(self):
        # Glob order is not a contract (here the worktree copy sorts first, as
        # `-` precedes `/`), so this pins the order-independent match: a
        # quoted `(M)` filter over the joined array failed exactly this case.
        (self.repo / ".claude" / "worktrees" / "ceo-12").mkdir(parents=True)
        result, out = self._launch(
            self._CWD_STUB + 'wt="$PWD/.claude/worktrees/ceo-12"; '
            f"{self._transcript('PWD')}{self._transcript('wt')}_dropset_architect_start 12 anthropic"
        )
        self.assertIn("/worktrees/ceo-12 ARGS=--resume", out, result.stderr)

    def _real_resolver(self):
        """Put the real `resolve_session.py` where the scratch repo calls it."""
        tools = self.repo / ".claude" / "tools"
        tools.mkdir(parents=True, exist_ok=True)
        (tools / "resolve_session.py").symlink_to(
            INIT.parent.parent / "tools" / "resolve_session.py"
        )

    def test_a_base_slug_copy_beside_a_live_worktree_resumes_in_the_worktree(self):
        # ENG-2468: a base-filed session reopened in base, where its relative
        # paths and the worktree edit-path guard point at the wrong tree. The
        # copy is hard-linked under the worktree's slug, then resumed there.
        self._real_resolver()
        wt = self.repo / ".claude" / "worktrees" / "ceo-12"
        wt.mkdir(parents=True)
        result, out = self._launch(
            self._CWD_STUB
            + f"{self._transcript('PWD')}_dropset_architect_start 12 anthropic"
        )
        sid = next(ln[4:] for ln in out.splitlines() if ln.startswith("SID="))
        self.assertIn(f"/worktrees/ceo-12 ARGS=--resume {sid}", out, result.stderr)
        base = self.claude_home / "projects" / re.sub(r"[/.]", "-", str(self.repo))
        linked = self.claude_home / "projects" / re.sub(r"[/.]", "-", str(wt))
        self.assertTrue(
            os.path.samefile(base / f"{sid}.jsonl", linked / f"{sid}.jsonl")
        )

    def test_a_base_slug_copy_that_cannot_be_linked_launches_nothing(self):
        (self.repo / ".claude" / "worktrees" / "ceo-12").mkdir(parents=True)
        refuse = (
            "python3() { print -u2 'refusing: claude --resume x'; "
            "print refused; return 1; }; "
        )
        result, out = self._launch(
            self._CWD_STUB
            + refuse
            + f"{self._transcript('PWD')}_dropset_architect_start 12 anthropic"
        )
        self.assertNotIn("ARGS=", out, result.stderr)
        self.assertIn("RC=1", out)
        self.assertIn("refusing: claude --resume x", result.stderr)

    def test_a_pruned_worktree_still_resumes_in_the_base_with_its_warning(self):
        # No worktree directory: nothing to adopt into, so the old fallback.
        result, out = self._launch(
            self._CWD_STUB
            + f"{self._transcript('PWD')}_dropset_architect_start 12 anthropic"
        )
        line = next(ln for ln in out.splitlines() if ln.startswith("CWD="))
        self.assertNotIn("/worktrees/", line, result.stderr)
        self.assertIn("ARGS=--resume", line)
        self.assertIn("is gone", result.stderr)

    def test_task_resume_launches_nothing_on_a_refused_adoption(self):
        # The stub echoes its argv to stderr: that pins both the `--adopt`
        # the call must pass and that its stderr (the refusal's instruction)
        # still reaches the operator rather than `/dev/null`.
        result, out = self._launch(
            'python3() { print -u2 -r -- "RESOLVER $*"; print refuse; '
            "print sid-9; print -r -- $_DROPSET_REPO; }; "
            "_dropset_task_resume 9"
        )
        self.assertNotIn("ARGS=", out, result.stderr)
        self.assertIn("RC=1", out)
        line = next(
            ln for ln in result.stderr.splitlines() if "resolve_session.py" in ln
        )
        self.assertIn("--tag 9", line)
        self.assertIn("--adopt", line)

    def test_task_resume_runs_a_resume_verdict_from_the_worktree(self):
        wt = self.repo / ".claude" / "worktrees" / "9"
        wt.mkdir(parents=True)
        result, out = self._launch(
            'claude() { print -r -- "CWD=$PWD ARGS=$*"; }; '
            f"python3() {{ print resume; print sid-9; print -r -- {wt}; }}; "
            "_dropset_task_resume 9"
        )
        self.assertIn(f"CWD={wt} ARGS=--resume sid-9", out, result.stderr)

    def test_a_pre_rename_worktree_is_reused_not_shadowed(self):
        # A bare `<n>` created beside a live `eng-<n>` / `ceo-<n>` would win
        # every later resume and orphan the old thread.
        for name in ("eng-7", "ceo-12"):
            (self.repo / ".claude" / "worktrees" / name).mkdir(parents=True)
        result, out = self._launch("_dropset_task_start 7 bedrock", env=self._TOKEN)
        self.assertIn("-w eng-7 -n 7", out, result.stderr)
        result, out = self._launch("_dropset_architect_start 12 anthropic")
        self.assertIn("-n 12 --permission-mode auto -w ceo-12", out, result.stderr)

    def test_resume_re_pins_a_task_session_on_its_recorded_substrate(self):
        result, out = self._launch(
            "_dropset_substrate_write 8 bedrock; _dropset_task_resume 8",
            env=self._TOKEN,
        )
        self.assertIn("MODEL=work-model[1m] USE=1", out, result.stderr)

    def test_resume_reads_a_pre_rename_marker(self):
        # A Bedrock session launched before the rename recorded under `eng-8`;
        # losing it would silently resume that session on the subscription.
        result, out = self._launch(
            "_dropset_substrate_write eng-8 bedrock; _dropset_task_resume eng-8",
            env=self._TOKEN,
        )
        self.assertIn("MODEL=work-model[1m] USE=1", out, result.stderr)

    def test_resume_of_an_unmarked_tag_re_pins_the_advisor_tier(self):
        # An advisor tree that wrote no marker: advisor on anthropic,
        # rather than the saved default the old resume path fell back to.
        result, out = self._launch("_dropset_task_resume 9")
        self.assertIn("MODEL=judge-model[1m] USE=unset", out, result.stderr)

    _CLAUDE = "_dropset_launch_claude=yes; "
    _HELPER = {"tier.task.claude": "helper"}

    def test_a_claude_bedrock_task_takes_its_tier_from_the_knob(self):
        for knob, model in (({}, "work-model"), (self._HELPER, "help-model")):
            with self.subTest(knob=knob):
                result, out = self._launch(
                    self._CLAUDE + "_dropset_task_start 7 bedrock",
                    env={**self._TOKEN, **knob},
                )
                self.assertIn(f"MODEL={model}[1m] USE=1", out, result.stderr)
                # Review agents inherit the session's own tier.
                self.assertIn(f"SUB={model}[1m]", out)

    def test_a_bad_task_tier_refuses_the_launch(self):
        result, out = self._launch(
            self._CLAUDE + "_dropset_task_start 7 bedrock",
            env={**self._TOKEN, "tier.task.claude": "advisor"},
        )
        self.assertIn("RC=1", out)
        self.assertNotIn("MODEL=", out)
        self.assertIn("must be executor or helper", result.stderr)

    def test_a_chore_and_a_plan_launch_take_their_tier_from_their_keys(self):
        for verb, key, value, model in (
            ("_dropset_chore_start 7 bedrock", "tier.chore", "", "help-model"),
            ("_dropset_chore_start 7 bedrock", "tier.chore", "executor", "work-model"),
            ("_dropset_architect_start 7 bedrock", "tier.plan", "", "judge-model"),
            ("_dropset_architect_start 7 bedrock", "tier.plan", "helper", "help-model"),
        ):
            with self.subTest(verb=verb, value=value):
                env = {**self._TOKEN, **({key: value} if value else {})}
                result, out = self._launch(verb, env=env)
                self.assertIn(f"MODEL={model}[1m]", out, result.stderr)

    def test_a_bad_role_tier_refuses_the_launch(self):
        result, out = self._launch(
            "_dropset_chore_start 7 bedrock",
            env={**self._TOKEN, "tier.chore": "background"},
        )
        self.assertIn("RC=1", out)
        self.assertNotIn("MODEL=", out)
        self.assertIn("tier.chore ('background') must be", result.stderr)

    def test_a_product_task_takes_its_tier_from_its_own_knob(self):
        result, out = self._launch(
            "_dropset_launch_claude=no; _dropset_task_start 7 bedrock",
            env={**self._TOKEN, "tier.task.product": "helper"},
        )
        self.assertIn("MODEL=help-model[1m] USE=1", out, result.stderr)

    def test_the_tokens_tier_part_wins_on_either_substrate(self):
        # Over the product and the Claude default alike, and on the
        # subscription too, where the Claude default's helper never holds.
        for claude in ("yes", "no"):
            for substrate, use in (("bedrock", "1"), ("anthropic", "unset")):
                with self.subTest(claude=claude, substrate=substrate):
                    result, out = self._launch(
                        f"_dropset_launch_claude={claude}; "
                        f"_dropset_launch_tier=helper; "
                        f"_dropset_task_start 7 {substrate}",
                        env=self._TOKEN,
                    )
                    self.assertIn(f"USE={use}", out, result.stderr)
                    self.assertIn("MODEL=help-model[1m]", out, result.stderr)
        result, out = self._launch(
            "_dropset_launch_tier=executor; _dropset_task_start 7 bedrock",
            env={**self._TOKEN, "tier.task.product": "helper"},
        )
        self.assertIn("MODEL=work-model[1m]", out, result.stderr)

    def test_the_knob_reaches_no_other_task(self):
        # A non-Claude title, and a `[Task/Anthropic]` one (its review agents
        # run the session's own tier there), stay on the executor.
        for verb, use in (
            ("_dropset_launch_claude=no; _dropset_task_start 7 bedrock", "1"),
            (self._CLAUDE + "_dropset_task_start 7 anthropic", "unset"),
        ):
            with self.subTest(verb=verb):
                result, out = self._launch(verb, env={**self._TOKEN, **self._HELPER})
                self.assertIn(f"MODEL=work-model[1m] USE={use}", out, result.stderr)

    def test_a_helper_task_reopens_as_a_task_on_its_tier_after_a_flip(self):
        self._launch(
            self._CLAUDE + "_dropset_task_start 7 bedrock",
            env={**self._TOKEN, **self._HELPER},
        )
        substrate = self.repo / ".claude" / "session-substrate"
        self.assertEqual(
            (substrate / "7.task-tier").read_text(),
            "helper\nsubagent-tier=helper\n",
        )
        # Never `.tier`: `helper` there reopens a chore.
        self.assertFalse((substrate / "7.tier").exists())
        result = self._zsh("_dropset_resume_tier 7")
        self.assertEqual(result.stdout, "executor\n", result.stderr)
        # The knob flipped back: the reopen keeps the tier it launched on.
        result, out = self._launch(
            "_dropset_task_resume 7",
            env={**self._TOKEN, "tier.task.claude": "executor"},
        )
        self.assertIn("MODEL=help-model[1m] USE=1", out, result.stderr)
        self.assertNotIn("chore", out + result.stderr)

    def test_a_helper_task_reopens_with_helper_sub_agents(self):
        self._launch(
            self._CLAUDE + "_dropset_task_start 7 bedrock",
            env={**self._TOKEN, **self._HELPER},
        )
        result, out = self._launch("_dropset_task_resume 7", env=self._TOKEN)
        self.assertIn("MODEL=help-model[1m]", out, result.stderr)
        self.assertIn("SUB=help-model[1m]", out)

    def test_every_resume_form_keeps_the_permission_mode(self):
        # Omitting it on a resume silently drops to the saved default on every
        # reopen, and `fleet` types `issue <n>` for every worker session.
        # `python3` is stubbed to stand in for `resolve_session.py`, the only
        # `python3` call on this path, so each of its modes is reached.
        resolved = "python3() { print -r -- %s; print -r -- sid-9; print; }; "
        cases = (
            ("issue resume", "ARGS=--resume --permission-mode auto"),
            (
                resolved % "continue" + "_dropset_task_resume 9",
                "ARGS=--continue --permission-mode auto",
            ),
            (
                resolved % "resume" + "_dropset_task_resume 9",
                "ARGS=--resume sid-9 --permission-mode auto",
            ),
            (
                resolved % "none" + "_dropset_task_resume 9",
                "ARGS=--resume 9 --permission-mode auto",
            ),
        )
        for verb, expected in cases:
            with self.subTest(verb=verb):
                result, out = self._launch(verb)
                self.assertIn(expected, out, result.stderr)


class ExitEstimate(SubstrateHarness):
    """The exit epilogue: once `claude` returns, every launcher prints the
    session's estimate and writes its sidecar, without changing the status.

    `python3` is stubbed: `resolve_session.py` answers the launch with
    `RESOLVED_MODE` and `RESOLVED_SID`, and `--last-session` with `LAST_SID`
    (logging its argv); `session_metrics.py` logs its argv and exits with
    `METRICS_RC`.
    """

    _STUBS = VerbLaunch._STUBS
    _AFTER = VerbLaunch._AFTER
    _TOKEN = VerbLaunch._TOKEN
    _launch = VerbLaunch._launch

    _PY = (
        "python3() { case $1 in "
        '*/resolve_session.py) print -r -- x >> "$_DROPSET_REPO/resolve.log"; '
        "if (( ${argv[(Ie)--last-session]} )); then "
        'print -r -- "LAST $*" >> "$_DROPSET_REPO/last.log"; '
        '[[ -n "${LAST_SID-sid-9}" ]] && print -r -- "${LAST_SID-sid-9}"; '
        "return 0; fi; "
        'print -r -- "${RESOLVED_MODE:-continue}"; '
        'print -r -- "${RESOLVED_SID-sid-9}"; print ;; '
        '*/session_metrics.py) shift; print -r -- "METRICS $*"; '
        '[[ -n "$METRICS_ERR" ]] && print -u2 -r -- "$METRICS_ERR"; '
        "return ${METRICS_RC:-0} ;; "
        "esac; }; "
    )

    def _metrics_lines(self, out):
        return [line for line in out.splitlines() if line.startswith("METRICS ")]

    def test_every_launch_path_prices_the_session_it_recorded(self):
        for verb in (
            "schedule",
            "_dropset_architect_start 12 anthropic",
            "_dropset_chore_start 12 bedrock",
            "_dropset_task_start 7 bedrock",
        ):
            with self.subTest(verb=verb):
                result, out = self._launch(
                    f"rm -rf $_DROPSET_SUBSTRATE_DIR; {self._PY}{verb}; "
                    "print -r -- MARKED $_DROPSET_SUBSTRATE_DIR/sessions/*(N:t)",
                    env=self._TOKEN,
                )
                metrics = self._metrics_lines(out)
                self.assertEqual(len(metrics), 1, result.stderr)
                sid = out.split("MARKED ", 1)[1].split()[0]
                self.assertEqual(
                    metrics[0],
                    f"METRICS --brief --session-id {sid} --estimate-out "
                    f"{self.repo}/.claude/session-substrate/sessions/{sid}.estimate",
                )

    def test_a_failed_estimate_warns_once_and_keeps_the_exit_status(self):
        result, out = self._launch(
            "claude() { return 3; }; " + self._PY + "_dropset_task_start 7 bedrock",
            env={**self._TOKEN, "METRICS_RC": "1"},
        )
        self.assertIn("RC=3", out)
        self.assertEqual(result.stderr.count("no session estimate"), 1, result.stderr)
        self.assertIn("session_metrics.py exited 1: no error text", result.stderr)

    def test_a_retired_flag_names_its_error_and_the_stale_shell(self):
        # The 12-10 failure: a shell sourced before the tool dropped a flag
        # still passes it, argparse exits 2, and the reason was swallowed.
        err = (
            "usage: session_metrics.py\n"
            "session_metrics.py: error: unrecognized arguments: --lines"
        )
        result, out = self._launch(
            self._PY + "_dropset_task_start 7 bedrock",
            env={**self._TOKEN, "METRICS_RC": "2", "METRICS_ERR": err},
        )
        self.assertIn("RC=0", out, result.stderr)
        # The block's stdout still reaches the terminal.
        self.assertEqual(len(self._metrics_lines(out)), 1, result.stderr)
        self.assertIn(
            "session_metrics.py exited 2: session_metrics.py: error: "
            "unrecognized arguments: --lines",
            result.stderr,
        )
        self.assertNotIn("usage:", result.stderr)
        self.assertIn("this shell predates the tool", result.stderr)

    def test_a_missing_script_names_its_error_without_the_stale_shell_hint(self):
        # Python's own exit 2 for a script it cannot open has no usage line.
        err = "python3: can't open file 'session_metrics.py': [Errno 2]"
        result, _ = self._launch(
            self._PY + "_dropset_task_start 7 bedrock",
            env={**self._TOKEN, "METRICS_RC": "2", "METRICS_ERR": err},
        )
        self.assertIn(f"session_metrics.py exited 2: {err}", result.stderr)
        self.assertNotIn("this shell predates the tool", result.stderr)

    def test_a_removed_worktree_runs_the_estimate_from_the_base(self):
        # The session closed its own worktree, so the shell sits in a deleted
        # directory, where a real `python3` dies before doing any work.
        gone = Path(self._tmp.name) / "gone"
        result = self._zsh(
            f'mkdir "{gone}"; cd "{gone}"; rmdir "{gone}"; '
            'python3() { [[ -d $PWD ]] && print -r -- "RAN $PWD"; }; '
            '_dropset_exit_estimate sid-1; print -r -- "RC=$?"',
        )
        self.assertIn(f"RAN {self.repo}", result.stdout, result.stderr)
        self.assertIn("RC=0", result.stdout)
        self.assertNotIn("no session estimate", result.stderr)

    def test_an_unreachable_base_warns_once_and_returns_zero(self):
        gone = Path(self._tmp.name) / "gone"
        result = self._zsh(
            f'mkdir "{gone}"; cd "{gone}"; rmdir "{gone}"; '
            f'_DROPSET_REPO="{self._tmp.name}/no-such-base"; '
            "python3() { print -r -- RAN; }; "
            '_dropset_exit_estimate sid-1; print -r -- "RC=$?"',
        )
        self.assertNotIn("RAN", result.stdout)
        self.assertIn("RC=0", result.stdout)
        self.assertEqual(result.stderr.count("no session estimate"), 1, result.stderr)

    def test_a_success_keeps_the_exit_status_too(self):
        result, out = self._launch(
            "claude() { return 4; }; " + self._PY + "schedule", env=self._TOKEN
        )
        self.assertIn("RC=4", out, result.stderr)
        self.assertNotIn("no session estimate", result.stderr)

    def test_a_continue_resume_resolves_the_session_by_tag_after_exit(self):
        result, out = self._launch(self._PY + "_dropset_task_resume 9")
        self.assertIn("ARGS=--continue", out, result.stderr)
        metrics = self._metrics_lines(out)
        self.assertEqual(len(metrics), 1, result.stderr)
        self.assertIn("--brief --session-id sid-9 ", metrics[0])
        # Once to launch, once after exit.
        self.assertEqual(self._resolver_calls(), 2)
        # After exit it asks for the newest transcript written since the
        # launch, the form that survives a removed worktree.
        (last,) = self._last_calls()
        self.assertRegex(last, r"--tag 9 .*--last-session --since \d+$")

    def _resolver_calls(self):
        log = self.repo / "resolve.log"
        return len(log.read_text().splitlines()) if log.exists() else 0

    def _last_calls(self):
        log = self.repo / "last.log"
        return log.read_text().splitlines() if log.exists() else []

    def test_a_session_that_removed_its_worktree_is_still_priced(self):
        # The launch resolved `continue`; the session then closed its own
        # worktree, and `--last-session` still finds its transcript.
        result, out = self._launch(
            self._PY + "_dropset_task_resume 9", env={"LAST_SID": "sid-gone"}
        )
        self.assertIn("--brief --session-id sid-gone ", out, result.stderr)
        self.assertNotIn("no session estimate", result.stderr)

    def test_a_continue_whose_slug_is_gone_prices_the_id_it_launched(self):
        # An adopted transcript: its worktree-slug link went with the
        # worktree, its original sits under the base's slug, and `--continue`
        # kept the id it resumed.
        result, out = self._launch(
            self._PY + "_dropset_task_resume 9", env={"LAST_SID": ""}
        )
        self.assertIn("--brief --session-id sid-9 ", out, result.stderr)
        self.assertNotIn("no session estimate", result.stderr)

    def test_a_resume_by_id_prices_the_id_it_launched_without_resolving_again(self):
        result, out = self._launch(
            self._PY + "_dropset_task_resume 9", env={"RESOLVED_MODE": "resume"}
        )
        self.assertIn("ARGS=--resume sid-9", out, result.stderr)
        self.assertIn("--brief --session-id sid-9 ", self._metrics_lines(out)[0])
        self.assertEqual(self._resolver_calls(), 1)

    def test_a_picker_resume_asks_the_worktree_slug_after_exit(self):
        # Priced only when the picked session wrote under the worktree's slug
        # (the stub answers as if it did); one under the base's warns.
        result, out = self._launch(
            self._PY + "_dropset_task_resume 9",
            env={"RESOLVED_MODE": "picker", "RESOLVED_SID": ""},
        )
        self.assertIn("ARGS=--resume 9", out, result.stderr)
        self.assertIn("--session-id sid-9 ", self._metrics_lines(out)[0])

    def test_an_unresolved_session_warns_and_prices_nothing(self):
        result, out = self._launch(
            self._PY + "_dropset_task_resume 9",
            env={"RESOLVED_MODE": "picker", "RESOLVED_SID": "", "LAST_SID": ""},
        )
        self.assertIn("ARGS=--resume 9", out, result.stderr)
        self.assertEqual(self._metrics_lines(out), [])
        self.assertIn("did not resolve", result.stderr)
        self.assertIn("RC=0", out)


class ModelsVerb(SubstrateHarness):
    """`models` — the offline table, and `check` against a stubbed `aws`."""

    #: Logs each `aws` argv to a file (`models` discards the call's own output)
    #: and answers ACTIVE only for `known-*` profiles. `env -u VAR` is stubbed
    #: to drop its two arguments and run the rest.
    _AWS = (
        'aws() { print -r -- "AWS $*" >> "$_DROPSET_REPO/aws.log"; '
        '[[ "$*" == *known-* ]]; }; '
        # Refuses unless the call really strips the bearer token, so dropping
        # `env -u AWS_BEARER_TOKEN_BEDROCK` from `models` fails the suite.
        'env() { [[ "$1 $2" == "-u AWS_BEARER_TOKEN_BEDROCK" ]] || return 9; '
        'shift 2; "$@"; }; '
    )

    def _models(self, args, env=None):
        result = self._zsh(
            self._AWS + f'models {args}; print -r -- "RC=$?"; '
            '[[ -f "$_DROPSET_REPO/aws.log" ]] && print -r -- "$(<$_DROPSET_REPO/aws.log)"',
            env={**_CONFIG, **(env or {})},
        )
        return result, result.stdout

    def test_the_table_is_offline_and_complete(self):
        result, out = self._models("")
        # Not a configured value: a launch takes its verb's word or issue token's.
        self.assertIn(
            "advisor  judge-model[1m]  (the launch's substrate)", out, result.stderr
        )
        self.assertIn("executor  work-model[1m]  (the issue token's)", out)
        self.assertIn("helper  help-model[1m]  (the issue token's)", out)
        self.assertIn("background  bg-profile-id", out)
        self.assertNotIn("AWS ", out)
        self.assertIn("RC=0", out)

    def test_an_unset_tier_makes_the_table_fail(self):
        result, out = self._models("", env={"models.executor": ""})
        self.assertIn("advisor  judge-model[1m]", out)
        self.assertNotIn("executor  ", out)
        self.assertIn("RC=1", out)

    def test_check_maps_first_party_ids_in_every_tier(self):
        result, out = self._models(
            "check",
            env={
                "models.advisor": "claude-known-judge[1m]",
                "models.executor": "us.anthropic.known-work",
                "models.helper": "claude-known-help[1m]",
                "models.background": "claude-known-bg[1m]",
                "aws.profile": "admin",
            },
        )
        self.assertIn("ok     advisor us.anthropic.claude-known-judge", out)
        self.assertIn("ok     executor us.anthropic.known-work", out)
        self.assertIn("ok     helper us.anthropic.claude-known-help", out)
        # Background is mapped too, the way Claude Code maps it.
        self.assertIn(
            "--inference-profile-identifier us.anthropic.claude-known-bg", out
        )
        self.assertIn("--profile admin", out)
        self.assertIn("RC=0", out)

    def test_check_passes_a_bedrock_form_background_id_through(self):
        result, out = self._models(
            "check", env={"models.background": "us.anthropic.claude-known-bg"}
        )
        self.assertIn("ok     background us.anthropic.claude-known-bg", out)
        self.assertNotIn("us.anthropic.us.anthropic", out)
        self.assertIn("RC=0", out)

    def test_check_fails_a_background_alias(self):
        result, out = self._models(
            "check",
            env={
                "models.advisor": "claude-known-judge[1m]",
                "models.executor": "claude-known-work[1m]",
                "models.background": "haiku",
            },
        )
        # Claude Code resolves `haiku` through this very slot, so an alias
        # here is circular and fails rather than being skipped.
        self.assertIn("FAIL   background haiku", out)
        self.assertIn("RC=1", out)

    def test_check_fails_on_an_unknown_profile(self):
        result, out = self._models(
            "check", env={"models.advisor": "claude-missing[1m]"}
        )
        self.assertIn("FAIL   advisor us.anthropic.claude-missing", out)
        # A non-`claude-*`, non-Bedrock id is an alias, reported not failed.
        self.assertIn("skip   executor work-model[1m]", out)
        self.assertIn("RC=1", out)


class TagAndWorktree(SubstrateHarness):
    """`_dropset_tag_of` / `_dropset_worktree_of` — the bare-number name, and the seam
    that still reaches a worktree created under a retired prefix."""

    def test_every_issue_spelling_is_the_bare_number(self):
        result = self._zsh(
            "for t in 882 eng-882 ENG-882 ceo-882 exp-882 0882 exp-pricing; "
            "do _dropset_tag_of $t; done"
        )
        self.assertEqual(
            result.stdout.split(), ["882"] * 6 + ["exp-pricing"], result.stderr
        )

    def _trees(self, *names):
        for name in names:
            (self.repo / ".claude" / "worktrees" / name).mkdir(parents=True)

    def test_the_bare_directory_wins(self):
        self._trees("5", "eng-5")
        result = self._zsh("_dropset_worktree_of 5")
        self.assertEqual(result.stdout.strip(), "5")

    def test_a_pre_rename_directory_is_reached(self):
        # The fleet-resume miss: an architect thread lives in `ceo-<n>`.
        self._trees("ceo-6", "eng-7")
        result = self._zsh("_dropset_worktree_of 6; _dropset_worktree_of 7")
        self.assertEqual(result.stdout.split(), ["ceo-6", "eng-7"])

    def test_no_directory_is_non_zero(self):
        result = self._zsh('_dropset_worktree_of 9; print -r -- "rc=$?"')
        self.assertEqual(result.stdout.strip(), "rc=1")


class MarkerRoundTrip(SubstrateHarness):
    """`_dropset_substrate_write` / `_dropset_substrate_read`."""

    def test_absent_marker_reads_as_anthropic(self):
        # The conservative default, and the one every pre-marker session gets.
        result = self._zsh("_dropset_substrate_read eng-999")
        self.assertEqual(result.stdout.strip(), "anthropic")

    def test_the_retired_seat_spelling_reads_as_anthropic(self):
        # Markers written before the vocabulary change must resume unchanged.
        result = self._zsh(
            "_dropset_substrate_write eng-5 seat; _dropset_substrate_read eng-5"
        )
        self.assertEqual(result.stdout.strip(), "anthropic")

    def test_marker_presence_is_the_resume_tier(self):
        result = self._zsh(
            "_dropset_substrate_write eng-6 anthropic; _dropset_resume_tier eng-6; "
            "_dropset_resume_tier eng-998"
        )
        self.assertEqual(result.stdout.split(), ["executor", "advisor"])

    def test_an_advisor_tier_file_beats_marker_presence(self):
        # The marker stays one bare word for session_metrics.py; the tier rides
        # beside it, and a tier-less rewrite (a `task` launch) drops it again.
        result = self._zsh(
            "_dropset_substrate_write 6 bedrock advisor; _dropset_resume_tier 6; "
            '_dropset_substrate_read 6; print -r -- "$(<$_DROPSET_SUBSTRATE_DIR/6)"; '
            "_dropset_substrate_write 6 bedrock; _dropset_resume_tier 6"
        )
        self.assertEqual(
            result.stdout.split(), ["advisor", "bedrock", "bedrock", "executor"]
        )

    def test_a_helper_tier_file_is_read_back(self):
        result = self._zsh(
            "_dropset_substrate_write 6 bedrock helper; _dropset_resume_tier 6"
        )
        self.assertEqual(result.stdout.strip(), "helper")

    def test_a_launch_records_its_filed_estimate_and_a_later_one_clears_it(self):
        substrate = self.repo / ".claude" / "session-substrate"
        self._zsh(
            "_dropset_launch_claude=yes _dropset_launch_estimate=450 "
            "_dropset_substrate_write 6 bedrock"
        )
        self.assertEqual((substrate / "6.estimate").read_text(), "450\n")
        self._zsh("_dropset_launch_claude=no _dropset_substrate_write 6 bedrock")
        self.assertFalse((substrate / "6.estimate").exists())
        # A write that is no new launch (no flag) leaves the record alone.
        (substrate / "6.estimate").write_text("9\n")
        self._zsh("_dropset_substrate_write 6 bedrock")
        self.assertEqual((substrate / "6.estimate").read_text(), "9\n")

    def test_the_guards_est_word_is_found_wherever_it_sits(self):
        for words, want in (
            ("task bedrock claude est=450", "450"),
            ("task bedrock est=7", "7"),
            ("task bedrock est=ab", ""),
            ("task bedrock claude", ""),
        ):
            with self.subTest(words=words):
                result = self._zsh(
                    f"local -a words=({words}); local e=''; "
                    '(( ${words[(I)est=<->]} )) && e="${${words[(r)est=<->]}#est=}"; '
                    'print -r -- "[$e]"'
                )
                self.assertEqual(result.stdout.strip(), f"[{want}]", result.stderr)

    def test_bedrock_round_trips(self):
        result = self._zsh(
            "_dropset_substrate_write eng-1 bedrock; _dropset_substrate_read eng-1"
        )
        self.assertEqual(result.stdout.strip(), "bedrock")

    def test_anthropic_round_trips(self):
        result = self._zsh(
            "_dropset_substrate_write eng-2 anthropic; _dropset_substrate_read eng-2"
        )
        self.assertEqual(result.stdout.strip(), "anthropic")

    def test_a_garbage_marker_reads_as_anthropic(self):
        # Same reasoning as the absent case: an unparseable value must not be
        # taken as license to spend credits.
        result = self._zsh(
            "_dropset_substrate_write eng-3 wat; _dropset_substrate_read eng-3"
        )
        self.assertEqual(result.stdout.strip(), "anthropic")

    def test_write_survives_an_unwritable_state_directory(self):
        # Best-effort by design: a marker is an optimization over the subscription
        # default, so failing to write one must never fail a launch.
        blocked = self.repo / ".claude" / "session-substrate"
        blocked.write_text("not a directory\n", encoding="utf-8")
        result = self._zsh("_dropset_substrate_write eng-4 bedrock; print -r -- rc=$?")
        self.assertIn("rc=0", result.stdout)


class SubscriptionGuard(SubstrateHarness):
    """`_dropset_subscription_guard` — the subscription pin is an absence, so it must be made true."""

    #: Probes EVERY variable `_dropset_substrate_unset` touches. Reviewing an
    #: earlier version found it asserted four of five — `FAST` was missing, so
    #: deleting that name from the unset list kept this suite green while a
    #: subscription session's background sub-turns went on billing to Bedrock credits.
    #: That is exactly the silent-in-production class the module docstring
    #: names as its selection criterion, so the probe is kept exhaustive.
    _PROBE = (
        'print -r -- "USE=${CLAUDE_CODE_USE_BEDROCK-unset}"; '
        'print -r -- "MODEL=${ANTHROPIC_MODEL-unset}"; '
        'print -r -- "FAST=${ANTHROPIC_DEFAULT_HAIKU_MODEL-unset}"; '
        'print -r -- "REGION=${AWS_REGION-unset}"; '
        'print -r -- "TOKEN=${AWS_BEARER_TOKEN_BEDROCK-unset}"; '
        'print -r -- "CACHE=${ENABLE_PROMPT_CACHING_1H-unset}"'
    )

    def test_the_OWNED_bedrock_exports_are_cleared(self):
        # The concrete slip: run a Bedrock task, quit, then `schedule` in the same tab.
        # Without this the scheduler session runs on credits with its Fable pin
        # dropped, and nothing anywhere reports it.
        #
        # Asserts only the four variables this launcher OWNS. `AWS_REGION` and
        # the bearer token are shared with the operator's environment and are
        # restored rather than cleared, which cannot be exercised by hand-set
        # exports like these — there is no recorded launch to undo. Their real
        # behavior is covered end-to-end by `SharedVariableRoundTrip` below.
        result = self._zsh(
            f"_dropset_subscription_guard schedule; {self._PROBE}",
            env={
                "CLAUDE_CODE_USE_BEDROCK": "1",
                "ANTHROPIC_MODEL": "us.anthropic.claude-opus-5[1m]",
                "ANTHROPIC_DEFAULT_HAIKU_MODEL": "us.anthropic.claude-haiku-x",
                "ENABLE_PROMPT_CACHING_1H": "1",
            },
        )
        self.assertIn("USE=unset", result.stdout)
        self.assertIn("MODEL=unset", result.stdout)
        self.assertIn("FAST=unset", result.stdout)
        self.assertIn("CACHE=unset", result.stdout)

    def test_a_subscription_verb_in_a_FRESH_tab_leaves_shared_variables_alone(self):
        # `AWS_REGION` and the token are shared with the operator's own
        # environment. With no launch recorded in this shell they were never
        # ours, so a plain `schedule` in a fresh tab must not destroy an
        # `AWS_REGION` the shell profile exported.
        result = self._zsh(
            f"_dropset_subscription_guard schedule; {self._PROBE}",
            env={
                "AWS_REGION": "eu-central-1",
                "AWS_BEARER_TOKEN_BEDROCK": "operator-supplied",
            },
        )
        self.assertIn("REGION=eu-central-1", result.stdout)
        self.assertIn("TOKEN=operator-supplied", result.stdout)


@unittest.skipUnless(shutil.which("zsh"), _NEEDS_ZSH)
class SharedVariableRoundTrip(SubstrateHarness):
    """End-to-end: drive `_dropset_bedrock_env` for real, then run the subscription guard.

    These exist because the first attempt at provenance tracking was tested by
    hand-setting its marker, which is exactly where its two bugs lived: the
    marker went stale on a SECOND launch in one tab (so a launcher-resolved
    token then survived a subscription verb), and a hand-swapped token was destroyed
    anyway. Neither is reachable from a test that sets the marker itself.
    """

    _PROBE = SubscriptionGuard._PROBE

    #: Enough for `_dropset_bedrock_env` to succeed without touching 1Password.
    _TOKEN_ENV = {"AWS_BEARER_TOKEN_BEDROCK": "operator-supplied"}

    def test_an_operator_token_and_region_survive_a_real_launch_and_guard(self):
        result = self._zsh(
            f"_dropset_bedrock_env; _dropset_subscription_guard schedule; {self._PROBE}",
            env={**self._TOKEN_ENV, "AWS_REGION": "eu-central-1"},
        )
        self.assertIn("USE=unset", result.stdout)
        self.assertIn("REGION=eu-central-1", result.stdout)
        self.assertIn("TOKEN=operator-supplied", result.stdout)

    def test_a_region_the_launcher_installed_is_undone(self):
        # No operator region beforehand, so the restore is to "absent".
        result = self._zsh(
            f"_dropset_bedrock_env; _dropset_subscription_guard schedule; {self._PROBE}",
            env=dict(self._TOKEN_ENV),
        )
        self.assertIn("REGION=unset", result.stdout)

    def test_a_FAILED_launch_does_not_destroy_the_operators_region(self):
        # `_dropset_bedrock_env` exports AWS_REGION before it can discover it has no
        # token, and its failure path rolls back through the same function the
        # subscription guard uses. The rollback must undo the launch, not clear.
        result = self._zsh(
            f"_dropset_bedrock_env; {self._PROBE}",
            env={"AWS_REGION": "eu-central-1"},
        )
        self.assertIn("no Bedrock bearer token", result.stderr)
        self.assertIn("REGION=eu-central-1", result.stdout)

    def test_a_SECOND_launch_in_one_tab_still_restores_the_operators_values(self):
        # The staleness bug: recording again on the second launch would capture
        # the FIRST launch's values as "prior", so the restore would put
        # Bedrock's region back instead of the operator's.
        result = self._zsh(
            f"_dropset_bedrock_env; _dropset_bedrock_env; _dropset_subscription_guard schedule; {self._PROBE}",
            env={**self._TOKEN_ENV, "AWS_REGION": "eu-central-1"},
        )
        self.assertIn("REGION=eu-central-1", result.stdout)
        self.assertIn("TOKEN=operator-supplied", result.stdout)

    def test_a_token_swapped_BY_HAND_after_a_launch_is_left_alone(self):
        # It no longer matches what the launch installed, so it is the
        # operator's and stays — the vice-versa of the case above.
        result = self._zsh(
            "_dropset_bedrock_env; export AWS_BEARER_TOKEN_BEDROCK=swapped-by-hand; "
            f"_dropset_subscription_guard schedule; {self._PROBE}",
            env=dict(self._TOKEN_ENV),
        )
        self.assertIn("TOKEN=swapped-by-hand", result.stdout)


@unittest.skipUnless(shutil.which("zsh"), _NEEDS_ZSH)
class IssueKindMarker(SubstrateHarness):
    """`issue <n>` marks its tab with the role it resolved and the promotion
    cap, for `iterm-reorder.py`, and clears both however the launch ends."""

    # Stub the title read, the start and the iTerm write: only the marker's
    # order around the launch is under test.
    _STUBS = (
        '_dropset_iterm_var() { print -r -- "VAR $1=$2" }; '
        "_dropset_handoff_take() { :; }; _dropset_op_signout() { :; }; "
        "_dropset_issue_line() { REPLY='chore bedrock' }; "
    )

    def test_a_fresh_launch_sets_then_clears_the_kind_and_cap(self):
        result = self._zsh(
            self._STUBS + "_dropset_chore_start() { print -r -- START; return 3 }; "
            'issue 12; print -r -- "rc=$?"',
            env={"iterm.tab_promote_minutes": "7"},
        )
        lines = [
            line for line in result.stdout.splitlines() if not line.startswith("12:")
        ]
        self.assertEqual(
            lines,
            [
                "VAR dropset_role=chore",
                "VAR dropset_promote_min=7",
                "START",
                "VAR dropset_role=",
                "VAR dropset_promote_min=",
                "rc=3",
            ],
        )

    def _marks(self, result):
        return [
            line for line in result.stdout.splitlines() if not line.startswith("12:")
        ]

    def test_an_empty_knob_passes_an_empty_cap(self):
        result = self._zsh(
            self._STUBS + "_dropset_chore_start() { print -r -- START }; issue 12",
            env={"iterm.tab_promote_minutes": ""},
        )
        self.assertEqual(
            self._marks(result)[:3],
            ["VAR dropset_role=chore", "VAR dropset_promote_min=", "START"],
        )

    # A recorded launch: the marker exists and its session is found, so the
    # verb reopens by the recorded tier with no title read.
    _REOPEN = (
        "_dropset_marker_key() { print -r -- marker-12 }; "
        'mkdir -p "$_DROPSET_SUBSTRATE_DIR"; : >| "$_DROPSET_SUBSTRATE_DIR/marker-12"; '
        "_dropset_issue_recorded() { return 0 }; _dropset_substrate_read() { print bedrock }; "
        "_dropset_task_resume() { print -r -- RESUME }; "
        "_dropset_architect_start() { print -r -- ARCHITECT }; "
    )

    def _reopen(self, tier):
        return self._zsh(
            self._STUBS
            + self._REOPEN
            + f"_dropset_resume_tier() {{ print {tier} }}; issue 12",
            env={"iterm.tab_promote_minutes": "7"},
        )

    def test_a_reopened_chore_is_marked_a_chore(self):
        self.assertEqual(
            self._marks(self._reopen("helper")),
            [
                "VAR dropset_role=chore",
                "VAR dropset_promote_min=7",
                "RESUME",
                "VAR dropset_role=",
                "VAR dropset_promote_min=",
            ],
        )

    def test_a_reopened_architect_is_marked_an_architect(self):
        self.assertEqual(
            self._marks(self._reopen("advisor"))[:3],
            ["VAR dropset_role=architect", "VAR dropset_promote_min=7", "ARCHITECT"],
        )

    def test_the_picker_carries_the_cap_but_no_kind(self):
        result = self._zsh(
            self._STUBS + "_dropset_task_resume() { print -r -- PICKER }; issue resume",
            env={"iterm.tab_promote_minutes": "7"},
        )
        self.assertEqual(
            result.stdout.splitlines(),
            [
                "VAR dropset_promote_min=7",
                "PICKER",
                "VAR dropset_role=",
                "VAR dropset_promote_min=",
            ],
        )


class LauncherResolvedToken(SubstrateHarness):
    """The 1Password path — the one an actual operator launch takes.

    Every other case here supplies `AWS_BEARER_TOKEN_BEDROCK` directly, which
    exercises the `${VAR:-…}` escape hatch and skips the resolution entirely.
    A stub `op` on PATH reaches the real branch at no extra cost, and it is the
    only way to test the direction that matters most: a token the LAUNCHER
    produced must not outlive a subscription verb.
    """

    _PROBE = SubscriptionGuard._PROBE
    _RESOLVED = "stub-resolved-token"

    def _op_env(self):
        bin_dir = Path(self._tmp.name) / "bin"
        bin_dir.mkdir(exist_ok=True)
        stub = bin_dir / "op"
        stub.write_text(f"#!/bin/sh\necho {self._RESOLVED}\n", encoding="utf-8")
        stub.chmod(0o755)
        return {
            "PATH": f"{bin_dir}:{os.environ.get('PATH', '')}",
            "secrets.onepassword_account_ref": "example.1password.com",
            "secrets.bedrock_api_key_ref": "op://vault/item/credential",
        }

    def test_the_token_is_resolved_from_the_configured_reference(self):
        result = self._zsh(
            f'_dropset_bedrock_env; print -r -- "rc=$?"; {self._PROBE}',
            env=self._op_env(),
        )
        self.assertIn("rc=0", result.stdout)
        self.assertIn(f"TOKEN={self._RESOLVED}", result.stdout)

    def test_a_launcher_resolved_token_does_NOT_outlive_a_subscription_verb(self):
        result = self._zsh(
            f"_dropset_bedrock_env; _dropset_subscription_guard schedule; {self._PROBE}",
            env=self._op_env(),
        )
        self.assertIn("USE=unset", result.stdout)
        self.assertIn("TOKEN=unset", result.stdout)

    def test_it_still_does_not_outlive_a_SECOND_launch_in_the_same_tab(self):
        # The staleness bug in the first provenance attempt: the second launch
        # saw a token already present, concluded it was the operator's, and the
        # subscription guard then preserved a launcher-resolved credential in a
        # subscription tab. Two launches, one guard, token must still be gone.
        result = self._zsh(
            f"_dropset_bedrock_env; _dropset_bedrock_env; _dropset_subscription_guard schedule; {self._PROBE}",
            env=self._op_env(),
        )
        self.assertIn("TOKEN=unset", result.stdout)

    def test_clearing_is_announced(self):
        # The warning is kept alongside the correction: a silent fix hides that
        # the tab was in an unexpected state to begin with.
        result = self._zsh(
            "_dropset_subscription_guard schedule", env={"CLAUDE_CODE_USE_BEDROCK": "1"}
        )
        self.assertIn("schedule:", result.stderr)
        self.assertIn("subscription verb", result.stderr)

    def test_a_clean_shell_is_silent(self):
        result = self._zsh(f"_dropset_subscription_guard schedule; {self._PROBE}")
        self.assertEqual(result.stderr.strip(), "")
        self.assertIn("USE=unset", result.stdout)


class RateWarning(SubstrateHarness):
    """`_dropset_rate_warn` — one warning for an unrated model, never a refusal."""

    #: Placeholder entries, as packed lines `_dev_config` types into the
    #: `[models.rates]` table: the repo states no real price.
    _RATES = "\nclaude-test-1  1 2 3 4\nclaude-test-2-20990101 1 2 3 4\n"

    def _warn(self, model, rates=_RATES):
        return self._zsh(
            f"_dropset_rate_warn '{model}'; print rc=$?",
            env={"models.rates": rates},
        )

    def test_an_unrated_model_warns_once_by_name_and_launches(self):
        result = self._warn("claude-test-9[1m]")
        self.assertIn("rc=0", result.stdout)
        self.assertEqual(result.stderr.count("dropset:"), 1, result.stderr)
        self.assertIn("claude-test-9 has no [models.rates] entry", result.stderr)

    def test_a_rated_model_in_any_spelling_is_silent(self):
        for model in (
            "claude-test-1",
            "claude-test-1[1m]",
            "us.anthropic.claude-test-1-v1:0[1m]",
            "global.anthropic.claude-test-2-20990101-v1:0",
        ):
            with self.subTest(model=model):
                result = self._warn(model)
                self.assertIn("rc=0", result.stdout)
                self.assertEqual(result.stderr, "")

    def test_a_bedrock_spelled_line_matches_its_bare_id(self):
        # The loader keys a Bedrock-spelled line under its bare id, so the
        # warning must reduce the line's id the same way.
        rates = "us.anthropic.claude-test-3-v1:0 1 2 3 4\n"
        result = self._warn("claude-test-3[1m]", rates=rates)
        self.assertEqual(result.stderr, "")

    def test_an_alias_is_silent(self):
        result = self._warn("opus")
        self.assertEqual(result.stderr, "")

    def test_the_table_unset_warns_for_every_model(self):
        result = self._warn("claude-test-1", rates="")
        self.assertIn("rc=0", result.stdout)
        self.assertIn("claude-test-1 has no [models.rates] entry", result.stderr)

    def test_the_shell_is_handed_no_rate(self):
        # The reader's shell form of the table is its ids alone.
        result = self._zsh(
            'local models_rates; _dropset_cfg models.rates; print -r -- "$models_rates"',
            env={"models.rates": self._RATES},
        )
        self.assertEqual(
            result.stdout.split(), ["claude-test-1", "claude-test-2-20990101"]
        )


class BedrockEnvGate(SubstrateHarness):
    """`_dropset_bedrock_env` — non-zero means do not launch."""

    def test_no_token_is_a_hard_failure(self):
        # The gate exists because launching without a token produces an opaque
        # provider error several turns in, long after work has started.
        result = self._zsh("_dropset_bedrock_env")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("no Bedrock bearer token", result.stderr)

    def test_a_failed_gate_leaves_no_half_set_environment(self):
        # A launch that is refused must not leave the tab pinned to Bedrock —
        # that would make the NEXT subscription verb in the same tab wrong too.
        result = self._zsh(
            '_dropset_bedrock_env; print -r -- "USE=${CLAUDE_CODE_USE_BEDROCK-unset}"'
        )
        self.assertIn("USE=unset", result.stdout)

    def test_an_exported_token_satisfies_the_gate(self):
        # The `${VAR:-…}` override path: a key pinned by hand wins, which is
        # also the escape hatch when no 1Password coordinates are configured.
        result = self._zsh(
            '_dropset_bedrock_env; print -r -- "rc=$?"; '
            'print -r -- "MODEL=$ANTHROPIC_MODEL"; '
            'print -r -- "REGION=$AWS_REGION"; '
            'print -r -- "FAST=$ANTHROPIC_DEFAULT_HAIKU_MODEL"; '
            'print -r -- "CACHE=$ENABLE_PROMPT_CACHING_1H"',
            env={**_CONFIG, "AWS_BEARER_TOKEN_BEDROCK": "placeholder-key"},
        )
        self.assertIn("rc=0", result.stdout)
        # The model is NOT exported: the verb scopes it to its one `claude`
        # command, so it cannot linger in the tab.
        self.assertIn("MODEL=\n", result.stdout)
        self.assertIn("REGION=us-west-2", result.stdout)
        self.assertIn("CACHE=1", result.stdout)
        # No sub-agent slot is exported into the tab either: `_dropset_claude` binds
        # them per command (asserted in `test_shell_launcher.py`).
        self.assertIn("FAST=\n", result.stdout)

    def test_an_unset_background_tier_warns_and_pins_nothing(self):
        # Background failures degrade niceties only, so this warns rather than
        # refusing — and must not leave a stale pin from an earlier launch.
        result = self._zsh(
            '_dropset_bedrock_env; print -r -- "rc=$?"; '
            'print -r -- "FAST=${ANTHROPIC_DEFAULT_HAIKU_MODEL-unset}"',
            env={
                "AWS_BEARER_TOKEN_BEDROCK": "placeholder-key",
                "ANTHROPIC_DEFAULT_HAIKU_MODEL": "stale-id",
            },
        )
        self.assertIn("rc=0", result.stdout)
        self.assertIn("FAST=unset", result.stdout)
        self.assertIn("models.background is unset", result.stderr)

    def test_the_opus_alias_is_the_executor_and_a_subscription_verb_clears_it(self):
        # The `schedule` skill's lever fold names `model: opus`; on Bedrock that
        # must be the executor, not the advisor the session itself runs.
        # The slot is bound for the one `claude` command, not the tab.
        probe = 'print -r -- "OPUS=${ANTHROPIC_DEFAULT_OPUS_MODEL-unset}"'
        stub = (
            'claude() { print -r -- "IN=$(printenv ANTHROPIC_DEFAULT_OPUS_MODEL)"; }; '
        )
        result = self._zsh(
            f"{stub}_dropset_bedrock_env; _dropset_claude m; {probe}; _dropset_subscription_guard schedule; "
            f"{probe}",
            env={**_CONFIG, "AWS_BEARER_TOKEN_BEDROCK": "placeholder-key"},
        )
        self.assertIn("IN=work-model[1m]\nOPUS=unset\nOPUS=unset\n", result.stdout)
        # Unset, no stale pin from an earlier launch survives.
        result = self._zsh(
            f"_dropset_bedrock_env; {probe}",
            env={
                "AWS_BEARER_TOKEN_BEDROCK": "placeholder-key",
                "ANTHROPIC_DEFAULT_OPUS_MODEL": "stale-id",
            },
        )
        self.assertIn("OPUS=unset", result.stdout)

    def test_the_region_is_the_stacks_unless_the_config_moves_it(self):
        # The key works only in the agent stack's region, the row's default; an
        # environment name never moves it, the pinned row does.
        probe = '_dropset_bedrock_env; print -r -- "REGION=$AWS_REGION"'
        token = {"AWS_BEARER_TOKEN_BEDROCK": "placeholder-key"}
        result = self._zsh(probe, env={**token, "DROPSET_BEDROCK_REGION": "x-1"})
        self.assertIn("REGION=us-west-2", result.stdout)
        result = self._zsh(probe, env={**token, "bedrock.region": "us-east-1"})
        self.assertIn("REGION=us-east-1", result.stdout)


class BedrockGateHint(SubstrateHarness):
    """A launch that cannot reach Bedrock names the source-address gate."""

    #: The address lookup answers one address; any other call is a refusal.
    _CURL = (
        'curl() { if [[ "$*" == *checkip* ]]; then '
        'print -r -- "${ADDR_REPLY-203.0.113.7}"; '
        "else cat >/dev/null; printf '%s\\n%s' 'User is not authorized' 403; fi; }; "
    )
    _ENV = {"AWS_BEARER_TOKEN_BEDROCK": "placeholder-key"}

    def _probe(self, env=None):
        return self._zsh(
            self._CURL
            + "_dropset_bedrock_env; _dropset_model_probe 'claude-work-model[1m]'; "
            'print -r -- "RC=$?"',
            env={**self._ENV, **(env or {})},
        )

    def test_a_refused_probe_prints_the_address_and_the_parameter(self):
        result = self._probe()
        self.assertIn("RC=1", result.stdout)
        self.assertIn("User is not authorized", result.stderr)
        self.assertIn("public address is 203.0.113.7", result.stderr)
        self.assertIn("AllowedSourceCidr", result.stderr)
        self.assertIn("dropset-bedrock-agent", result.stderr)
        # One cause among several, so it never claims to be the cause.
        self.assertIn("may be the cause", result.stderr)

    def test_a_failed_lookup_still_names_the_parameter(self):
        result = self._probe(env={"ADDR_REPLY": "<html>error</html>"})
        self.assertIn("public address is unknown", result.stderr)
        self.assertIn("AllowedSourceCidr", result.stderr)

    def test_a_marketplace_refusal_names_the_agreement_not_the_gate(self):
        curl = self._CURL.replace("User is not authorized", "aws-marketplace:Subscribe")
        result = self._zsh(
            curl + "_dropset_bedrock_env; _dropset_model_probe 'claude-work-model[1m]'",
            env=self._ENV,
        )
        self.assertIn("model agreement is missing", result.stderr)
        self.assertNotIn("AllowedSourceCidr", result.stderr)

    def test_a_handed_token_the_secrets_gate_fails_prints_the_hint(self):
        tools = self.repo / ".claude/tools"
        tools.mkdir(parents=True)
        (tools / "secrets_probe.py").write_text(
            "print('bedrock: FAIL — unreachable (403)')\nraise SystemExit(1)\n"
        )
        result = self._zsh(
            self._CURL + "_dropset_handed=(AWS_BEARER_TOKEN_BEDROCK); "
            "export CLAUDE_CODE_USE_BEDROCK=1; _dropset_secrets_gate; "
            'print -r -- "RC=$?"',
            env={**self._ENV, "fleet.secrets_verify": "1"},
        )
        self.assertIn("RC=1", result.stdout)
        self.assertIn("bedrock: FAIL", result.stderr)
        self.assertIn("AllowedSourceCidr", result.stderr)


@unittest.skipUnless(shutil.which("zsh"), _NEEDS_ZSH)
class VerbSurface(unittest.TestCase):
    """The retired verbs are gone and the new ones exist — a clean cut.

    No aliases: the family is small and every launcher is the operator's
    own muscle memory, so a second name for a verb is the outcome to avoid.
    `dev`, which starts the development session, is a verb of its own.
    """

    def _defined(self, name):
        result = subprocess.run(
            ["zsh", "-c", f'source "{INIT}" 2>/dev/null; whence -w {name}'],
            capture_output=True,
            text=True,
            check=False,
        )
        return f"{name}: function" in result.stdout

    def test_new_verbs_are_defined(self):
        for verb in (
            "issue",
            "schedule",
            "dev",
            "fleet",
            "cdds",
            "models",
        ):
            with self.subTest(verb=verb):
                self.assertTrue(self._defined(verb), f"{verb} is not defined")

    def test_retired_verbs_are_gone(self):
        # `housekeeping` too: deleted, not aliased, once the scheduler's verb
        # absorbed it; `explore`, retired into `architect` with no alias or
        # stub; `plan`, renamed `schedule` with no alias; and `task`, `chore`
        # and `architect`, which `issue <n>` replaced outright.
        retired = ("aps", "raps", "naps", "rnaps", "paps", "haps", "caps", "faps")
        old = ("housekeeping", "explore", "plan", "task", "chore", "architect")
        for verb in (*retired, *old):
            with self.subTest(verb=verb):
                self.assertFalse(
                    self._defined(verb), f"{verb} still defined; the cut is not clean"
                )


if __name__ == "__main__":
    unittest.main()
