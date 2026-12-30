# cspell:word setopt
# cspell:word unsetopt
# cspell:word xtrace
"""Tests for the shared launcher ``_dropset_claude`` and the issue verb in
``.claude/shell/init.zsh``.

``claude`` is replaced by a shell function that prints the environment it was
handed, so each test reads back exactly what a real session would start under,
and nothing is launched. Skipped where ``zsh`` is absent.
"""

from __future__ import annotations

import json
import os
import shlex
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from tests import issue_grammar, shell_config

INIT = Path(__file__).resolve().parents[2] / "shell" / "init.zsh"

SLOTS = (
    "ANTHROPIC_MODEL",
    "CLAUDE_CODE_SUBAGENT_MODEL",
    "ANTHROPIC_DEFAULT_OPUS_MODEL",
    "ANTHROPIC_DEFAULT_SONNET_MODEL",
    "ANTHROPIC_DEFAULT_HAIKU_MODEL",
)

#: A stub `claude` that prints each slot it received, then the same read back
#: in the calling shell after the launch returns.
_PROBE = "; ".join(f'print -r -- "{s}=${{{s}-}}"' for s in SLOTS)
#: The MCP server set is `McpServerSetTest`'s; every other case stubs it out.
MCP_STUB = "_dropset_mcp_args() { reply=(); }"
#: `_dropset_worktree_ensure` runs `git worktree add -b eng-<n>` in the real
#: checkout, so a start internal reaching it left a stray `eng-999995` branch
#: there; no case here wants a real worktree.
WORKTREE_STUB = "_dropset_worktree_ensure() { :; }"
SCRIPT = f"""
source "$1" || exit 9
{MCP_STUB}
{WORKTREE_STUB}
claude() {{ print -- '--in--'; {_PROBE}; }}
{{ eval "$2" }}
rc=$?
print -- '--after--'; {_PROBE}
exit $rc
"""

TIERS = {
    "models.executor": "claude-exec-1[1m]",
    "models.helper": "claude-help-1[1m]",
    "models.background": "claude-bg-1",
}


#: The fleet knobs every launch requires (the cargo pair while the pool is
#: on); a test unsets one by passing "".
FLEET = {
    "fleet.total": "16",
    "fleet.cpu_load_max": "16",
    "cargo_pool.lanes": "2",
    "cargo_pool.build_jobs": "8",
}


#: This interpreter first: the shell init's dev config reader needs a Python
#: with `tomllib` (3.11+), which a system `/usr/bin/python3` may not be.
BASE_PATH = (
    f"{os.path.dirname(sys.executable)}:/usr/bin:/bin:/usr/local/bin:/opt/homebrew/bin"
)


#: The test issue numbers' namespace (`999990`, `999995`, ...): no real issue
#: lives here, so any entry under it in the checkout is a suite's leak.
LEAK_GLOB = "eng-9999*"


def leaked_state() -> set[str]:
    """The checkout's `eng-9999*` branches and `9999*` worktree directories."""
    root = INIT.parents[2]
    refs = subprocess.run(
        ["git", "for-each-ref", "--format=%(refname:short)", f"refs/heads/{LEAK_GLOB}"],
        capture_output=True,
        text=True,
        cwd=root,
        check=False,
    ).stdout.split()
    trees = (root / ".claude" / "worktrees").glob("9999*")
    return set(refs) | {t.name for t in trees}


_LEAKED_BEFORE: set[str] = set()


def setUpModule() -> None:
    _LEAKED_BEFORE.update(leaked_state())


def tearDownModule() -> None:
    """The suite leaves the real checkout as it found it: no test may create a
    branch or worktree there, whatever number it launches."""
    leaked = leaked_state() - _LEAKED_BEFORE
    if leaked:
        raise AssertionError(
            f"the suite leaked into the real checkout: {sorted(leaked)}"
        )


def run(command: str, **env: str) -> subprocess.CompletedProcess:
    if "timeouts.op_read_s" in env and "OP_HANG_ON" not in env:
        env["timeouts.op_read_s"] = OP_READ_PATIENT
    return subprocess.run(
        ["zsh", "-fc", SCRIPT, "zsh", str(INIT), command],
        capture_output=True,
        text=True,
        # A dotted key is the case's dev config, written to a fixture file;
        # no launch here reaches the network (`shell_config.BASE`), and
        # `SecretsGateTest` turns the probe back on with a stub in its place.
        env=shell_config.shell_env({"PATH": BASE_PATH, **FLEET, **env}),
        check=False,
    )


def sections(stdout: str) -> dict[str, dict[str, str]]:
    out: dict[str, dict[str, str]] = {}
    current = None
    for line in stdout.splitlines():
        if line in ("--in--", "--after--"):
            current = out.setdefault(line.strip("-"), {})
        elif current is not None and "=" in line:
            key, _, value = line.partition("=")
            current[key] = value
    return out


class SharedLauncherTest(unittest.TestCase):
    def test_a_bedrock_launch_binds_every_slot_to_a_tier(self) -> None:
        got = run(
            '_dropset_claude "claude-adv-1[1m]"', CLAUDE_CODE_USE_BEDROCK="1", **TIERS
        )
        self.assertEqual(got.returncode, 0, got.stderr)
        seen = sections(got.stdout)["in"]
        self.assertEqual(
            seen,
            {
                "ANTHROPIC_MODEL": "claude-adv-1[1m]",
                "CLAUDE_CODE_SUBAGENT_MODEL": "claude-exec-1[1m]",
                "ANTHROPIC_DEFAULT_OPUS_MODEL": "claude-exec-1[1m]",
                "ANTHROPIC_DEFAULT_SONNET_MODEL": "claude-help-1[1m]",
                "ANTHROPIC_DEFAULT_HAIKU_MODEL": "claude-bg-1",
            },
        )

    def test_a_task_launch_binds_sub_agents_to_its_own_tier(self) -> None:
        for model in ("claude-help-1[1m]", "claude-exec-1[1m]"):
            with self.subTest(model=model):
                got = run(
                    f'_dropset_subagent_inherit=yes; _dropset_claude "{model}"',
                    CLAUDE_CODE_USE_BEDROCK="1",
                    **TIERS,
                )
                self.assertEqual(got.returncode, 0, got.stderr)
                seen = sections(got.stdout)["in"]
                self.assertEqual(seen["CLAUDE_CODE_SUBAGENT_MODEL"], model)
                # The per-call `opus` slot keeps its tier.
                self.assertEqual(
                    seen["ANTHROPIC_DEFAULT_OPUS_MODEL"], "claude-exec-1[1m]"
                )

    def test_a_non_task_launch_keeps_the_executor_for_sub_agents(self) -> None:
        for role in ("chore", "plan", "schedule", "curate", "audit"):
            with self.subTest(role=role):
                got = run(
                    f'_dropset_mcp_role={role}; _dropset_claude "claude-help-1[1m]"',
                    CLAUDE_CODE_USE_BEDROCK="1",
                    **TIERS,
                )
                seen = sections(got.stdout)["in"]
                self.assertEqual(
                    seen["CLAUDE_CODE_SUBAGENT_MODEL"], "claude-exec-1[1m]"
                )

    def test_an_unresolved_tier_still_refuses_a_task_launch(self) -> None:
        tiers = {k: v for k, v in TIERS.items() if k != "models.executor"}
        got = run(
            '_dropset_subagent_inherit=yes; _dropset_claude "claude-help-1[1m]"',
            CLAUDE_CODE_USE_BEDROCK="1",
            **tiers,
        )
        self.assertEqual(got.returncode, 1)
        self.assertNotIn("in", sections(got.stdout))

    def test_no_slot_outlives_the_command(self) -> None:
        got = run(
            '_dropset_claude "claude-adv-1[1m]"', CLAUDE_CODE_USE_BEDROCK="1", **TIERS
        )
        self.assertEqual(set(sections(got.stdout)["after"].values()), {""})

    def test_a_subscription_launch_binds_only_the_session_model(self) -> None:
        got = run('_dropset_claude "claude-adv-1[1m]"', **TIERS)
        seen = sections(got.stdout)["in"]
        self.assertEqual(seen.pop("ANTHROPIC_MODEL"), "claude-adv-1[1m]")
        self.assertEqual(set(seen.values()), {""})

    SID = "0f3c2a1b-9d8e-4f70-a1b2-c3d4e5f60718"
    _SID_PROBE = 'claude() { print -r -- "SID=${CLAUDE_SESSION_ID-unset}"; }; '

    def test_the_seeded_or_resumed_id_is_exported_to_the_session(self) -> None:
        for flag in ("--session-id", "--resume"):
            got = run(
                self._SID_PROBE
                + f'_dropset_claude "claude-adv-1[1m]" {flag} {self.SID} -n x; '
                + 'print -r -- "AFTER=${CLAUDE_SESSION_ID-unset}"',
            )
            self.assertEqual(got.returncode, 0, got.stderr)
            self.assertIn(f"SID={self.SID}", got.stdout)
            # Function-local: the tab is not left holding it.
            self.assertIn("AFTER=unset", got.stdout)

    def test_a_launch_naming_no_id_blanks_an_inherited_one(self) -> None:
        for args in ("--continue", "--resume eng-12"):
            got = run(
                self._SID_PROBE + f'_dropset_claude "claude-adv-1[1m]" {args}',
                CLAUDE_SESSION_ID=self.SID,
            )
            self.assertEqual(got.returncode, 0, got.stderr)
            self.assertIn("SID=\n", got.stdout)

    def _startup(self, **env: str) -> Path | None:
        """Run `_dropset_startup` with the pass, the secrets and the repo stubbed;
        return the attend script's argument log, or None when never called."""
        with tempfile.TemporaryDirectory() as d:
            scripts = Path(d) / ".claude" / "scripts"
            scripts.mkdir(parents=True)
            attend = scripts / "iterm-attend.sh"
            log = Path(d) / "attend.log"
            attend.write_text(f'#!/bin/sh\necho "$@" > "{log}"\n')
            attend.chmod(0o755)
            got = run(
                # `TTY` is zsh's own parameter (empty with no terminal), so it
                # is set in the shell, not passed in the environment.
                f"_dropset_secrets() {{ :; }}; python3() {{ :; }}; _DROPSET_REPO='{d}'; "
                "TTY=/dev/ttys999; _dropset_startup",
                TERM_PROGRAM="iTerm.app",
                # The attend mark is a stub here; a case turns iTerm off.
                **{"iterm.disabled": "0", **env},
            )
            self.assertEqual(got.returncode, 0, got.stderr)
            return log.read_text().strip() if log.exists() else None

    def test_the_startup_tab_is_marked_green_when_the_pass_ends(self) -> None:
        self.assertEqual(self._startup(), "--tty /dev/ttys999 --mark")

    def test_iterm_disabled_skips_the_startup_mark(self) -> None:
        self.assertIsNone(self._startup(**{"iterm.disabled": "1"}))

    def test_an_unresolved_helper_refuses_a_bedrock_launch(self) -> None:
        tiers = {k: v for k, v in TIERS.items() if k != "models.helper"}
        got = run(
            '_dropset_claude "claude-adv-1[1m]"', CLAUDE_CODE_USE_BEDROCK="1", **tiers
        )
        self.assertEqual(got.returncode, 1)
        self.assertNotIn("in", sections(got.stdout))
        self.assertIn("models.helper", got.stderr)

    def test_an_unset_fleet_knob_refuses_every_launch_and_names_it(self) -> None:
        for var in FLEET:
            with self.subTest(var=var):
                got = run('_dropset_claude "claude-adv-1[1m]"', **TIERS, **{var: ""})
                self.assertEqual(got.returncode, 1)
                self.assertNotIn("in", sections(got.stdout))
                self.assertIn(f"{var} is unset", got.stderr)

    def test_a_malformed_fleet_knob_refuses_as_the_probe_would(self) -> None:
        for var, raw in (
            ("fleet.total", "2.5"),
            ("fleet.cpu_load_max", "lots"),
            ("cargo_pool.lanes", "0"),
            ("cargo_pool.build_jobs", "8.5"),
        ):
            with self.subTest(var=var, raw=raw):
                got = run('_dropset_claude "claude-adv-1[1m]"', **TIERS, **{var: raw})
                self.assertEqual(got.returncode, 1)
                self.assertNotIn("in", sections(got.stdout))
                self.assertIn(f"{var} ('{raw}') is not", got.stderr)

    def test_no_fleet_knob_is_exported_and_the_job_bound_is(self) -> None:
        # The probe reads the dev config itself, so no knob rides the
        # environment; cargo reads its job bound from it, so a bare shell's
        # launch exports the key's value as `CARGO_BUILD_JOBS`.
        got = run(
            '_dropset_claude m; print -r -- "TOTAL=$(printenv fleet_total)"; '
            'print -r -- "JOBS=$(printenv CARGO_BUILD_JOBS)"',
            **{"fleet.total": "12", "cargo_pool.build_jobs": "6"},
        )
        self.assertEqual(got.returncode, 0, got.stderr)
        self.assertIn("TOTAL=", got.stdout.splitlines())
        self.assertIn("JOBS=6", got.stdout.splitlines())

    def test_an_old_profile_line_stands_in_for_an_unset_key(self) -> None:
        # Both profiles work at once: a profile that still sets the variable
        # satisfies the gate, and its value is the one exported.
        got = run(
            "CARGO_BUILD_JOBS=6; _dropset_claude m; "
            'print -r -- "JOBS=$(printenv CARGO_BUILD_JOBS)"',
            **{"cargo_pool.build_jobs": ""},
        )
        self.assertEqual(got.returncode, 0, got.stderr)
        self.assertIn("JOBS=6", got.stdout.splitlines())

    def test_a_duplicated_job_bound_runs_twice_without_error(self) -> None:
        got = run(
            "export CARGO_BUILD_JOBS=8; _dropset_claude m; "
            'print -r -- "JOBS=$(printenv CARGO_BUILD_JOBS)"',
        )
        self.assertEqual(got.returncode, 0, got.stderr)
        self.assertIn("JOBS=8", got.stdout.splitlines())

    def test_a_malformed_inherited_job_bound_is_refused_not_exported(self) -> None:
        got = run(
            'export CARGO_BUILD_JOBS=abc; _dropset_claude "claude-adv-1[1m]"',
            **TIERS,
        )
        self.assertEqual(got.returncode, 1)
        self.assertIn("cargo_pool.build_jobs ('abc') is not", got.stderr)

    def test_the_cargo_knobs_bind_only_while_the_pool_is_on(self) -> None:
        unset = {"cargo_pool.lanes": "", "cargo_pool.build_jobs": ""}
        refused = run('_dropset_claude "claude-adv-1[1m]"', **TIERS, **unset)
        self.assertEqual(refused.returncode, 1)
        self.assertIn("cargo_pool.build_jobs is unset", refused.stderr)
        off = run(
            '_dropset_claude "claude-adv-1[1m]"',
            **TIERS,
            **unset,
            **{"cargo_pool.enabled": "0"},
        )
        self.assertEqual(off.returncode, 0, off.stderr)


#: The read bound the stub runs under, in seconds. The bound starts when
#: `run_bounded.py` does, so it also covers the interpreter's and the stub
#: shell's start: under the full suite's parallel load a sub-second bound
#: expired before the stub logged its call (a hang test then lacked the
#: `op read` line; a plain read would have been cut off the same way). The
#: stub logs before it hangs, so the one remaining race is that start, and
#: a bound well past any loaded start closes it; a hang test pays the bound.
#: The hand-off read (`timeouts.handoff_read_s`) runs under the same wrapper
#: and takes the same value.
OP_READ_BOUND = "3"
#: The bound a read that is NOT meant to hang gets (`run` applies it): the short
#: one is for a case that hangs the stub on purpose, and a loaded machine (the
#: suite beside other gates) can start `op` through `run_bounded.py` slower than
#: it, which timed out a read that had nothing wrong with it and left the token
#: empty. Nothing waits this long on a passing read.
OP_READ_PATIENT = "60"

#: A stub `op` EXECUTABLE — the reads run through `run_bounded.py`, which execs
#: `op` from PATH, so a shell function would never be reached. Each call is
#: appended to `$OP_LOG`; a read prints `$OP_VALUE` (default `secret`), and one
#: whose reference contains `$OP_HANG_ON` never returns on its own.
OP_BIN = """#!/bin/sh
for last; do :; done
printf 'op %s %s\\n' "$1" "$last" >> "$OP_LOG"
case "$1" in
  read)
    if [ -n "$OP_HANG_ON" ]; then
      case "$last" in *"$OP_HANG_ON"*) exec sleep 30 ;; esac
    fi
    printf '%s\\n' "${OP_VALUE-secret}" ;;
  signout) [ -z "$OP_SIGNOUT_FAILS" ] ;;
esac
"""


def op_env(tmp: str) -> dict[str, str]:
    """Install the `op` stub under `tmp` and return the env that reaches it."""
    bin_dir = Path(tmp) / "bin"
    bin_dir.mkdir()
    stub = bin_dir / "op"
    stub.write_text(OP_BIN)
    stub.chmod(0o755)
    log = Path(tmp) / "op.log"
    log.touch()
    path = f"{bin_dir}:{os.path.dirname(sys.executable)}:{BASE_PATH}"
    return {"PATH": path, "OP_LOG": str(log), "timeouts.op_read_s": OP_READ_BOUND}


#: A stub `claude` that appends to `$OP_LOG` beside the `op` calls; the reads
#: run in a `$(…)` substitution, so a file is the one shared record.
OP_STUBS = """
claude() { print -r -- claude >> "$OP_LOG"; }
"""

OP_REFS = {
    "secrets.onepassword_account_ref": "acct.example.com",
    "secrets.linear_api_key_ref": "op://vault/linear/credential",
    "secrets.bedrock_api_key_ref": "op://vault/bedrock/credential",
}


class OpSignoutTest(unittest.TestCase):
    def launch(
        self, command: str, **env: str
    ) -> tuple[subprocess.CompletedProcess, list[str]]:
        with tempfile.TemporaryDirectory() as tmp:
            stub = op_env(tmp)
            got = run(OP_STUBS + command, **stub, **OP_REFS, **TIERS, **env)
            return got, Path(stub["OP_LOG"]).read_text().splitlines()

    def test_a_timed_out_read_refuses_at_once_and_signs_out(self) -> None:
        got, calls = self.launch(
            '_dropset_secrets && _dropset_claude "claude-adv-1[1m]"',
            OP_HANG_ON="linear",
        )
        self.assertEqual(got.returncode, 1)
        # No second read waits out its own bound, and nothing launches.
        self.assertEqual(
            calls,
            ["op read op://vault/linear/credential", "op signout acct.example.com"],
        )
        self.assertIn(
            f"the 1Password read of DROPSET_LINEAR_API_KEY timed out after {OP_READ_BOUND}s",
            got.stderr,
        )
        self.assertIn("approval prompt was not answered", got.stderr)
        self.assertIn("NOT launching", got.stderr)
        self.assertNotIn("unresolved", got.stderr)

    def test_an_empty_read_reads_differently_from_a_timed_out_one(self) -> None:
        got, calls = self.launch("_dropset_secrets", OP_VALUE="")
        self.assertEqual(got.returncode, 0, got.stderr)
        self.assertEqual(len(calls), 1)
        self.assertIn("_dropset_secrets: DROPSET_LINEAR_API_KEY unresolved", got.stderr)
        self.assertNotIn("timed out", got.stderr)

    def test_a_timed_out_bedrock_read_refuses_and_undoes_the_substrate(self) -> None:
        got, calls = self.launch(
            '_dropset_bedrock_env; print -r -- "rc=$? USE=${CLAUDE_CODE_USE_BEDROCK-unset}"',
            OP_HANG_ON="bedrock",
        )
        self.assertIn("rc=1 USE=unset", got.stdout)
        self.assertIn("read of AWS_BEARER_TOKEN_BEDROCK timed out", got.stderr)
        self.assertNotIn("no Bedrock bearer token", got.stderr)
        self.assertEqual(calls[-1], "op signout acct.example.com")

    def test_a_best_effort_caller_skips_rather_than_refusing(self) -> None:
        got, _ = self.launch(
            "_dropset_op_skipping='the startup pass' _dropset_secrets",
            OP_HANG_ON="linear",
        )
        self.assertNotEqual(got.returncode, 0)
        self.assertIn("dropset: skipping the startup pass.", got.stderr)
        self.assertNotIn("NOT launching", got.stderr)

    def test_a_bedrock_launch_signs_out_once_after_every_read(self) -> None:
        # Chained helpers re-run `_dropset_secrets`; the reads still happen once.
        got, calls = self.launch(
            '_dropset_secrets; _dropset_bedrock_env; _dropset_secrets; _dropset_claude "claude-adv-1[1m]"'
        )
        self.assertEqual(got.returncode, 0, got.stderr)
        self.assertEqual(
            calls,
            [
                "op read op://vault/linear/credential",
                "op read op://vault/bedrock/credential",
                "op signout acct.example.com",
                "claude",
            ],
        )

    def test_no_read_means_no_signout(self) -> None:
        got, calls = self.launch(
            '_dropset_secrets; _dropset_claude "claude-adv-1[1m]"',
            DROPSET_LINEAR_API_KEY="pinned",
        )
        self.assertEqual(got.returncode, 0, got.stderr)
        self.assertEqual(calls, ["claude"])

    def test_a_failed_signout_warns_and_still_launches(self) -> None:
        got, calls = self.launch(
            '_dropset_secrets; _dropset_claude "claude-adv-1[1m]"', OP_SIGNOUT_FAILS="1"
        )
        self.assertEqual(got.returncode, 0, got.stderr)
        self.assertEqual(calls[-1], "claude")
        self.assertIn("op signout failed", got.stderr)

    def test_a_second_launch_in_the_shell_signs_out_only_after_a_new_read(
        self,
    ) -> None:
        got, calls = self.launch(
            "_dropset_secrets; _dropset_claude m; _dropset_secrets; _dropset_claude m; "
            "unset DROPSET_LINEAR_API_KEY; _dropset_secrets; _dropset_claude m"
        )
        self.assertEqual(got.returncode, 0, got.stderr)
        self.assertEqual(
            calls,
            [
                "op read op://vault/linear/credential",
                "op signout acct.example.com",
                "claude",
                "claude",
                "op read op://vault/linear/credential",
                "op signout acct.example.com",
                "claude",
            ],
        )

    def test_a_key_set_without_export_is_still_exported(self) -> None:
        got, calls = self.launch(
            "DROPSET_LINEAR_API_KEY=x; _dropset_secrets; "
            'print -r -- "type=${(t)DROPSET_LINEAR_API_KEY}"'
        )
        self.assertEqual(got.returncode, 0, got.stderr)
        self.assertIn("type=scalar-export", got.stdout)
        self.assertEqual(calls, [])


#: `op` reads return `$OP_VALUE` (default `good`, through the `OP_BIN` stub);
#: the probe stub passes a service whose value starts with `good`, and logs
#: each call to `$OP_LOG` (`probe`, plus the services when any is named). The
#: bounded read runs `command python3`, so this function stands in for the
#: probe alone.
GATE_STUBS = """
python3() {
  shift
  print -r -- "probe${*:+ $*}" >> "$OP_LOG"
  local rc=0
  if [[ "$DROPSET_LINEAR_API_KEY" == good* ]]; then print 'linear: pass'
  elif [[ -z "$DROPSET_LINEAR_API_KEY" ]]; then
    print 'linear: FAIL — DROPSET_LINEAR_API_KEY unset'; rc=1
  else print 'linear: FAIL — rejected (HTTP 401)'; rc=1
  fi
  if (( ${@[(Ie)bedrock]} )); then
    [[ "$AWS_BEARER_TOKEN_BEDROCK" == good* ]] && print 'bedrock: pass' ||
      { print 'bedrock: FAIL — rejected (HTTP 403)'; rc=1; }
  fi
  return $rc
}
claude() { print -r -- claude >> "$OP_LOG"; }
"""


class SecretsGateTest(unittest.TestCase):
    def launch(
        self, command: str, refs: bool = True, **env: str
    ) -> tuple[subprocess.CompletedProcess, list[str]]:
        with tempfile.TemporaryDirectory() as tmp:
            stub = op_env(tmp)
            got = run(
                GATE_STUBS + command,
                **stub,
                **{
                    "fleet.secrets_verify": "1",
                    "OP_VALUE": "good",
                    **(OP_REFS if refs else {}),
                    **env,
                },
            )
            return got, Path(stub["OP_LOG"]).read_text().splitlines()

    def test_a_re_read_that_times_out_refuses_naming_the_secret(self) -> None:
        # Unattended, the gate's one re-read of a rotated value meets the same
        # unanswered prompt; it refuses at once, not with the gate's verdict.
        got, calls = self.launch(
            "_dropset_claude m",
            DROPSET_LINEAR_API_KEY="old-token",
            OP_HANG_ON="linear",
        )
        self.assertEqual(got.returncode, 1)
        self.assertEqual(
            calls,
            [
                "probe",
                "op read op://vault/linear/credential",
                "op signout acct.example.com",
            ],
        )
        self.assertIn("read of DROPSET_LINEAR_API_KEY timed out", got.stderr)
        self.assertNotIn("did not verify", got.stderr)
        self.assertNotIn("old-token", got.stdout + got.stderr)

    def test_working_secrets_launch(self) -> None:
        got, calls = self.launch("_dropset_secrets; _dropset_claude m")
        self.assertEqual(got.returncode, 0, got.stderr)
        self.assertEqual(calls[-3:], ["probe", "op signout acct.example.com", "claude"])

    def test_an_unresolved_secret_refuses_naming_the_service(self) -> None:
        # The 2026-11-30 case: the read met an unanswered prompt, returned
        # nothing, and the session used to start keyless.
        got, calls = self.launch("_dropset_secrets; _dropset_claude m", OP_VALUE="")
        self.assertEqual(got.returncode, 1)
        self.assertIn(
            "dropset: linear: FAIL — DROPSET_LINEAR_API_KEY unset", got.stderr
        )
        self.assertIn("refusing to launch", got.stderr)
        self.assertNotIn("claude", calls)
        # An empty value is not re-read: a second prompt would only hang.
        self.assertEqual(calls.count("probe"), 1)
        self.assertEqual(calls[-1], "op signout acct.example.com")

    def test_a_rejected_held_value_is_re_read_once_and_launches(self) -> None:
        # The rotation case: the tab still holds the token it read before.
        got, calls = self.launch(
            "_dropset_claude m",
            DROPSET_LINEAR_API_KEY="old-token",
        )
        self.assertEqual(got.returncode, 0, got.stderr)
        self.assertEqual(
            calls,
            [
                "probe",
                "op read op://vault/linear/credential",
                "probe",
                "op signout acct.example.com",
                "claude",
            ],
        )
        self.assertIn("re-read linear", got.stderr)
        self.assertNotIn("old-token", got.stderr)

    def test_a_rejected_value_with_no_coordinates_refuses(self) -> None:
        got, calls = self.launch(
            "_dropset_claude m",
            refs=False,
            DROPSET_LINEAR_API_KEY="old",
        )
        self.assertEqual(got.returncode, 1)
        self.assertIn("dropset: linear: FAIL — rejected (HTTP 401)", got.stderr)
        self.assertEqual(calls, ["probe"])

    def test_an_unreachable_service_drops_no_held_value(self) -> None:
        # An outage says nothing about the key: no re-read, no prompt.
        stub = GATE_STUBS.replace(
            "'linear: FAIL — rejected (HTTP 401)'", "'linear: FAIL — HTTP 503'"
        )
        with tempfile.TemporaryDirectory() as tmp:
            log = Path(tmp) / "op.log"
            log.touch()
            got = run(
                stub + '_dropset_claude m; print -r -- "held=$DROPSET_LINEAR_API_KEY"',
                OP_LOG=str(log),
                DROPSET_LINEAR_API_KEY="old",
                **{"fleet.secrets_verify": "1", **OP_REFS},
            )
            calls = log.read_text().splitlines()
        self.assertEqual(got.returncode, 0)  # the print after the refusal
        self.assertIn("dropset: linear: FAIL — HTTP 503", got.stderr)
        self.assertIn("held=old", got.stdout)
        self.assertEqual(calls, ["probe"])

    def test_a_rejected_value_whose_own_ref_is_unset_is_kept(self) -> None:
        refs = {k: v for k, v in OP_REFS.items() if k != "secrets.linear_api_key_ref"}
        got, calls = self.launch(
            '_dropset_claude m; print -r -- "held=$DROPSET_LINEAR_API_KEY"',
            refs=False,
            DROPSET_LINEAR_API_KEY="pinned",
            **refs,
        )
        self.assertIn("linear: FAIL — rejected", got.stderr)
        self.assertIn("held=pinned", got.stdout)
        self.assertEqual(calls, ["probe"])

    def test_the_real_probe_output_drives_the_gate(self) -> None:
        # No stub for python3: the committed probe's own line format reaches
        # the gate. The key is unset, so it answers without the network.
        stub = GATE_STUBS.split("python3() {")[0] + "claude() { print claude; }\n"
        got = run(
            stub + "_dropset_claude m",
            **{"fleet.secrets_verify": "1"},
            OP_LOG="/dev/null",
        )
        self.assertEqual(got.returncode, 1)
        self.assertIn(
            "dropset: linear: FAIL — DROPSET_LINEAR_API_KEY unset", got.stderr
        )
        self.assertNotIn("github", got.stderr)
        self.assertNotIn("claude", got.stdout)

    def test_the_resume_picker_runs_the_gate(self) -> None:
        got, calls = self.launch(
            "_dropset_subscription_guard() { :; }; _dropset_task_resume", OP_VALUE=""
        )
        self.assertNotEqual(got.returncode, 0)
        self.assertIn("refusing to launch", got.stderr)
        self.assertNotIn("claude", calls)

    def test_the_toggle_skips_the_probe(self) -> None:
        got, calls = self.launch("_dropset_claude m", **{"fleet.secrets_verify": "0"})
        self.assertEqual(got.returncode, 0, got.stderr)
        self.assertEqual(calls, ["claude"])


#: Stub hand-off values; no output stream may carry one.
HANDED = {
    "DROPSET_LINEAR_API_KEY": "lin_api_HANDED_STUB1",
}
#: The Linear key and the Bedrock token, as a Bedrock dispatcher hands them.
HANDED_ALL = {**HANDED, "AWS_BEARER_TOKEN_BEDROCK": "bedrock_HANDED_STUB3"}

#: Reports what each secret holds without printing it: `handed` for the
#: handed value, the stub's `secret` for a 1Password read, empty when unset.
HELD = (
    'print -r -- "linear=${${DROPSET_LINEAR_API_KEY:#lin_api_HANDED_STUB1}:-handed}'
    " bedrock=${${AWS_BEARER_TOKEN_BEDROCK:#bedrock_HANDED_STUB3}:-${"
    'AWS_BEARER_TOKEN_BEDROCK:+handed}}"'
)
#: The hand-over variable, the same way, and its parameter type.
PARKED = (
    'print -r -- "parked=${${_DROPSET_HANDOFF_BEDROCK:#bedrock_HANDED_STUB3}:-${'
    '${_DROPSET_HANDOFF_BEDROCK:+handed}:-none}} type=${(t)_DROPSET_HANDOFF_BEDROCK}"'
)
TOOLS = Path(__file__).resolve().parents[1]


class HandoffTakeTest(unittest.TestCase):
    """`_dropset_handoff_take` against the real giver (`secrets_handoff.Handoff`)
    over a real pipe. The `op` stub logs every 1Password call, so a test reads
    which secrets came from the hand-off and which from 1Password."""

    def launch(
        self,
        command: str,
        *,
        key: str | None = "1234",
        env: dict | None = None,
        data: bytes | None = None,
        stale: bool = False,
        stranger: bool = False,
        stubs: str = OP_STUBS,
        **extra: str,
    ) -> tuple[subprocess.CompletedProcess, list[str], Path]:
        import secrets_handoff

        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp) / "substrate"
            state.mkdir()
            handoff = None
            if stale:
                directory = secrets_handoff.handoff_dir(state)
                directory.mkdir(mode=0o700)
                os.mkfifo(secrets_handoff.fifo_path(state, "1234"), 0o600)
            elif key:
                handoff = secrets_handoff.Handoff(
                    state, [key], env=HANDED if env is None else env, timeout=0.5
                )
                if data is not None:
                    handoff._data = data
                handoff.open()
                if stranger:
                    # Another process drains the pipe before the launcher
                    # runs; the giver removes it after its one write.
                    with open(secrets_handoff.fifo_path(state, key), "rb") as pipe:
                        pipe.read()
            stub = op_env(tmp)
            # One mapping, so a case's own entry overrides a default.
            merged = {
                **stub,
                **OP_REFS,
                **TIERS,
                "timeouts.handoff_read_s": OP_READ_BOUND,
            }
            got = run(
                f"{stubs}_DROPSET_SUBSTRATE_DIR='{state}'; {command}",
                **{**merged, **extra},
            )
            if handoff:
                handoff.finish()
            pipes = list(secrets_handoff.handoff_dir(state).glob("*.fifo"))
            calls = Path(stub["OP_LOG"]).read_text().splitlines()
        for value in HANDED.values():
            self.assertNotIn(value, got.stdout + got.stderr)
        self.assertNotIn("HANDED_STUB", got.stdout + got.stderr)
        return got, calls, pipes

    def test_a_full_hand_off_makes_no_1password_read_and_no_signout(self) -> None:
        got, calls, pipes = self.launch(
            f"_dropset_launch_key=1234; _dropset_secrets; {HELD}; _dropset_claude m"
        )
        self.assertEqual(got.returncode, 0, got.stderr)
        self.assertIn("linear=handed", got.stdout)
        self.assertEqual(calls, ["claude"])
        self.assertEqual(pipes, [])

    def test_tracing_is_off_while_the_pipe_is_read(self) -> None:
        got, _, _ = self.launch(
            "setopt xtrace; _dropset_launch_key=1234; _dropset_secrets; unsetopt xtrace"
        )
        self.assertEqual(got.returncode, 0, got.stderr)

    def test_a_partial_hand_off_reads_only_the_missing_secret(self) -> None:
        got, calls, _ = self.launch(
            f"_dropset_launch_key=1234; _dropset_secrets; {HELD}; _dropset_claude m",
            env={"AWS_BEARER_TOKEN_BEDROCK": HANDED_ALL["AWS_BEARER_TOKEN_BEDROCK"]},
        )
        self.assertEqual(got.returncode, 0, got.stderr)
        self.assertIn("linear=secret", got.stdout)
        self.assertEqual(
            calls,
            [
                "op read op://vault/linear/credential",
                "op signout acct.example.com",
                "claude",
            ],
        )

    def test_a_typed_verb_with_no_pipe_reads_1password(self) -> None:
        got, calls, _ = self.launch(
            f"_dropset_launch_key=1234; _dropset_secrets; {HELD}", key=None
        )
        self.assertEqual(got.returncode, 0, got.stderr)
        self.assertIn("linear=secret", got.stdout)
        self.assertEqual(calls, ["op read op://vault/linear/credential"])
        self.assertNotIn("hand-off", got.stderr)

    def test_a_pipe_for_another_launch_is_not_read(self) -> None:
        got, calls, _ = self.launch(
            f"_dropset_launch_key=56; _dropset_secrets; {HELD}", key="1234"
        )
        self.assertIn("linear=secret", got.stdout)
        self.assertEqual(len(calls), 1)

    def test_a_pipe_another_process_read_first_falls_back(self) -> None:
        got, calls, pipes = self.launch(
            f"_dropset_launch_key=1234; _dropset_secrets; {HELD}", stranger=True
        )
        self.assertEqual(got.returncode, 0, got.stderr)
        self.assertIn("linear=secret", got.stdout)
        self.assertEqual(len(calls), 1)
        self.assertEqual(pipes, [])

    def test_a_stale_pipe_times_out_is_removed_and_falls_back(self) -> None:
        got, calls, pipes = self.launch(
            f"_dropset_launch_key=1234; _dropset_secrets; {HELD}", stale=True
        )
        self.assertEqual(got.returncode, 0, got.stderr)
        self.assertIn(
            f"no secrets hand-off for 1234 arrived within {OP_READ_BOUND}s",
            got.stderr,
        )
        self.assertIn("linear=secret", got.stdout)
        self.assertEqual(len(calls), 1)
        self.assertEqual(pipes, [])

    def test_a_malformed_payload_is_discarded_whole(self) -> None:
        good = b"DROPSET_LINEAR_API_KEY=lin_api_HANDED_STUB1\n"
        bedrock = b"AWS_BEARER_TOKEN_BEDROCK="
        for label, data in (
            ("unknown name", good + b"EVIL=lin_api_HANDED_STUB1\n"),
            # A giver from before the removal still lists the retired name: the
            # payload is refused whole and the launch reads 1Password.
            (
                "the retired GitHub name",
                good + b"DROPSET_GITHUB_MCP_PAT=good_HANDED_STUB2\n",
            ),
            ("a space", good + bedrock + b"bedrock_HANDED_STUB3 x\n"),
            ("a repeat", good + good),
            ("no equals", good + b"AWS_BEARER_TOKEN_BEDROCK\n"),
            ("oversized", good + bedrock + b"x" * 16400 + b"\n"),
            # Whole lines, one byte over the cap, ending on a newline: a
            # `$(…)` that stripped it would read the cap exactly and pass.
            (
                "one byte over, newline-ended",
                good + bedrock + b"x" * (16385 - len(good) - len(bedrock) - 1) + b"\n",
            ),
            ("a non-ASCII value", good + bedrock + "café\n".encode()),
            ("cut short, no final newline", good + bedrock + b"bedrock_HAND"),
        ):
            with self.subTest(label):
                got, calls, _ = self.launch(
                    f"_dropset_launch_key=1234; _dropset_secrets; {HELD}", data=data
                )
                self.assertIn("malformed — discarded whole", got.stderr)
                self.assertIn("linear=secret", got.stdout)
                self.assertEqual(len(calls), 1)

    def test_a_subscription_launch_parks_the_token_and_never_exports_it(
        self,
    ) -> None:
        got, calls, _ = self.launch(
            f"_dropset_launch_key=1234; _dropset_secrets; _dropset_subscription_guard x; {HELD}; "
            f"{PARKED}",
            env=HANDED_ALL,
        )
        self.assertEqual(got.returncode, 0, got.stderr)
        # Absent from the exported Bedrock variable, held exported under the
        # hand-over name for this session's own dispatches.
        self.assertIn("linear=handed bedrock=\n", got.stdout)
        self.assertIn("parked=handed type=scalar-export\n", got.stdout)
        self.assertEqual(calls, [])

    def test_the_parked_token_reaches_the_next_hand_off_under_its_own_name(
        self,
    ) -> None:
        # The subscription session's own giver, run from its shell: the names
        # it would hand a Bedrock tab, never a value.
        giver = (
            f"PYTHONPATH='{TOOLS}' command python3 -c "
            "'import secrets_handoff; print(*secrets_handoff.payload()[1])'"
        )
        got, _, _ = self.launch(
            f"_dropset_launch_key=1234; _dropset_secrets; _dropset_subscription_guard x; {giver}",
            env=HANDED_ALL,
        )
        self.assertEqual(got.returncode, 0, got.stderr)
        self.assertIn(
            "DROPSET_LINEAR_API_KEY AWS_BEARER_TOKEN_BEDROCK\n",
            got.stdout,
        )

    def test_a_bedrock_tab_promotes_the_handed_token_and_reads_no_1password(
        self,
    ) -> None:
        got, calls, _ = self.launch(
            f"_dropset_launch_key=1234; _dropset_secrets; _dropset_bedrock_env; {HELD}; {PARKED}; "
            f"_dropset_substrate_unset; {HELD}",
            env=HANDED_ALL,
        )
        self.assertEqual(got.returncode, 0, got.stderr)
        self.assertIn("bedrock=handed\n", got.stdout)
        self.assertIn("parked=none type=\n", got.stdout)
        # The restore treats the handed token like a read one.
        held = [line for line in got.stdout.splitlines() if line.startswith("linear=")]
        self.assertEqual(held[-1].split()[-1], "bedrock=")
        self.assertEqual(calls, [])

    def test_a_fresh_hand_off_replaces_a_parked_token(self) -> None:
        got, _, _ = self.launch(
            f"_dropset_launch_key=1234; _dropset_secrets; {PARKED}",
            env=HANDED_ALL,
            # Not a `HANDED_STUB`, so the assertion below, not the search,
            # is what catches a stale token kept.
            _DROPSET_HANDOFF_BEDROCK="stale0",
        )
        self.assertIn("parked=handed type=scalar-export\n", got.stdout)

    def test_the_parked_token_lives_only_as_long_as_the_client(self) -> None:
        # The stub client reports what it inherited; the tab's shell after it.
        client = (
            'claude() { print -r -- "client=${_DROPSET_HANDOFF_BEDROCK:+set}'
            ' type=${(t)_DROPSET_HANDOFF_BEDROCK}"; }; '
        )
        got, _, _ = self.launch(
            f"_dropset_launch_key=1234; _dropset_secrets; _dropset_subscription_guard x; "
            f"_dropset_claude m; {PARKED}",
            env=HANDED_ALL,
            stubs=client,
        )
        self.assertEqual(got.returncode, 0, got.stderr)
        self.assertIn("client=set type=scalar-local-export\n", got.stdout)
        self.assertIn("parked=none type=\n", got.stdout)

    def test_a_pinned_bedrock_token_wins_over_the_handed_one(self) -> None:
        got, _, _ = self.launch(
            f"_dropset_launch_key=1234; _dropset_secrets; _dropset_bedrock_env; {HELD}",
            env=HANDED_ALL,
            AWS_BEARER_TOKEN_BEDROCK="pinned",
        )
        self.assertIn("bedrock=pinned\n", got.stdout)

    def test_the_bedrock_tab_off_switch_reads_1password_itself(self) -> None:
        got, calls, pipes = self.launch(
            f"_dropset_launch_key=1234; _dropset_secrets; _dropset_bedrock_env; {HELD}",
            env=HANDED_ALL,
            **{"fleet.secrets_handoff": "0"},
        )
        self.assertEqual(got.returncode, 0, got.stderr)
        self.assertIn("linear=secret bedrock=secret\n", got.stdout)
        self.assertEqual(len([c for c in calls if c.startswith("op read")]), 2)
        self.assertNotIn("hand-off", got.stderr)
        # Its pipe was never read; the giver's bound removed it.
        self.assertEqual(pipes, [])

    def test_a_parked_token_is_not_promoted_with_the_switch_off(self) -> None:
        got, calls, _ = self.launch(
            f"_dropset_bedrock_env; {HELD}; {PARKED}",
            key=None,
            **{"fleet.secrets_handoff": "0"},
            _DROPSET_HANDOFF_BEDROCK="bedrock_HANDED_STUB3",
        )
        self.assertIn("bedrock=secret\n", got.stdout)
        self.assertIn("parked=none", got.stdout)
        self.assertEqual(calls, ["op read op://vault/bedrock/credential"])

    def test_a_refused_launch_leaves_no_parked_token(self) -> None:
        """Every verb that takes the hand-off clears the parked Bedrock token
        on a refusal before the client, so none stays exported in the tab."""
        for key, command in (
            ("1234", "_dropset_issue_line() { return 1; }; issue 1234"),
            ("schedule", "_dropset_daily_role() { return 1; }; schedule"),
            (
                "dev",
                "_dropset_dev_fresh_day() { return 1; }; _dropset_daily_role() { return 1; }; dev",
            ),
            # The fresh-day pre-launch, refused at its sign-in gate.
            (
                "dev",
                "_dropset_dev_fresh_day() { :; }; _dropset_op_gate() { return 1; }; dev",
            ),
            ("curate", "_dropset_daily_role() { return 1; }; curate"),
            ("audit", "_dropset_op_gate() { return 1; }; audit"),
        ):
            with self.subTest(command):
                got, _, _ = self.launch(
                    f"{command}; print -r -- rc=$?; {PARKED}",
                    key=key,
                    env=HANDED_ALL,
                )
                self.assertIn("rc=1\n", got.stdout)
                self.assertIn("parked=none type=\n", got.stdout)

    def test_the_issue_verb_takes_its_pipe_before_anything_else(self) -> None:
        got, calls, _ = self.launch(
            f"_dropset_issue_line() {{ {HELD}; return 1; }}; issue 1234"
        )
        self.assertIn("linear=handed", got.stdout)
        self.assertEqual(calls, [])

    def test_a_stale_handed_linear_key_is_re_read_once_naming_the_dispatcher(
        self,
    ) -> None:
        stale = {"DROPSET_LINEAR_API_KEY": "old_HANDED_STUB1"}
        got, calls, _ = self.launch(
            "_dropset_launch_key=1234; _dropset_secrets; _dropset_claude m",
            env=stale,
            stubs=GATE_STUBS,
            **{"fleet.secrets_verify": "1"},
            OP_VALUE="good",
        )
        self.assertEqual(got.returncode, 0, got.stderr)
        self.assertIn(
            "DROPSET_LINEAR_API_KEY from the dispatcher's hand-off was rejected",
            got.stderr,
        )
        self.assertIn("the dispatcher holds a stale value", got.stderr)
        self.assertEqual(
            calls,
            [
                "probe",
                "op read op://vault/linear/credential",
                "probe",
                "op signout acct.example.com",
                "claude",
            ],
        )

    #: The Bedrock launch a dispatched tab makes, then what it holds after.
    BEDROCK_LAUNCH = (
        "_dropset_launch_key=1234; _dropset_secrets; _dropset_bedrock_env && _dropset_claude m; "
        'print -r -- "bedrock=${AWS_BEARER_TOKEN_BEDROCK:#*HANDED_STUB*}"'
    )

    def bedrock_launch(self, bedrock: str | None, prefix: str = "", **extra: str):
        """Hand over a good Linear key and, unless `None`, this Bedrock token;
        `prefix` runs first in the launching shell."""
        env = {"DROPSET_LINEAR_API_KEY": "good_HANDED_STUB1"}
        if bedrock is not None:
            env["AWS_BEARER_TOKEN_BEDROCK"] = bedrock
        return self.launch(
            prefix + self.BEDROCK_LAUNCH,
            env=env,
            stubs=GATE_STUBS,
            **{"fleet.secrets_verify": "1"},
            OP_VALUE="good",
            **extra,
        )

    def test_a_good_handed_bedrock_token_is_probed_and_not_re_read(self) -> None:
        got, calls, _ = self.bedrock_launch("good_HANDED_STUB3")
        self.assertEqual(got.returncode, 0, got.stderr)
        self.assertEqual(calls, ["probe linear bedrock", "claude"])
        self.assertNotIn("stale value", got.stderr)

    def test_a_stale_handed_bedrock_token_is_re_read_once_naming_the_dispatcher(
        self,
    ) -> None:
        got, calls, _ = self.bedrock_launch("old_HANDED_STUB3")
        self.assertEqual(got.returncode, 0, got.stderr)
        self.assertIn(
            "AWS_BEARER_TOKEN_BEDROCK from the dispatcher's hand-off was rejected",
            got.stderr,
        )
        self.assertIn("re-read bedrock from 1Password", got.stderr)
        self.assertEqual(
            calls,
            [
                "probe linear bedrock",
                "op read op://vault/bedrock/credential",
                "probe linear bedrock",
                "op signout acct.example.com",
                "claude",
            ],
        )
        self.assertIn("bedrock=good\n", got.stdout)

    def test_an_unattended_stale_bedrock_token_refuses_and_restores(self) -> None:
        got, calls, _ = self.bedrock_launch("old_HANDED_STUB3", OP_HANG_ON="bedrock")
        self.assertIn("read of AWS_BEARER_TOKEN_BEDROCK timed out", got.stderr)
        self.assertNotIn("claude", calls)
        # The refusal undid the launch: no token is left in the tab.
        self.assertIn("bedrock=\n", got.stdout)

    def test_a_later_subscription_launch_in_the_tab_skips_the_bedrock_probe(
        self,
    ) -> None:
        got, calls, _ = self.launch(
            "_dropset_launch_key=1234; _dropset_secrets; _dropset_bedrock_env && _dropset_claude m; "
            "_dropset_subscription_guard x; _dropset_claude m; "
            'print -r -- "handed=${_dropset_handed[*]}"',
            env={
                "DROPSET_LINEAR_API_KEY": "good_HANDED_STUB1",
                "AWS_BEARER_TOKEN_BEDROCK": "good_HANDED_STUB3",
            },
            stubs=GATE_STUBS,
            **{"fleet.secrets_verify": "1"},
        )
        self.assertEqual(got.returncode, 0, got.stderr)
        self.assertEqual(calls, ["probe linear bedrock", "claude", "probe", "claude"])
        self.assertNotIn("AWS_BEARER_TOKEN_BEDROCK", got.stdout)

    def test_a_stale_handed_bedrock_token_with_no_reference_refuses(self) -> None:
        got, calls, _ = self.bedrock_launch(
            "old_HANDED_STUB3", **{"secrets.bedrock_api_key_ref": ""}
        )
        self.assertIn("dropset: bedrock: FAIL — rejected (HTTP 403)", got.stderr)
        self.assertIn("refusing to launch", got.stderr)
        self.assertEqual(calls, ["probe linear bedrock"])
        # The refusal's restore removed the handed token from the tab.
        self.assertIn("bedrock=\n", got.stdout)

    def test_a_token_swapped_by_hand_drops_the_handed_mark(self) -> None:
        got, _, _ = self.launch(
            "_dropset_launch_key=1234; _dropset_secrets; _dropset_bedrock_env; "
            "AWS_BEARER_TOKEN_BEDROCK=mine; _dropset_substrate_unset; "
            'print -r -- "handed=${_dropset_handed[*]} held=$AWS_BEARER_TOKEN_BEDROCK"',
            env=HANDED_ALL,
        )
        self.assertEqual(got.returncode, 0, got.stderr)
        self.assertIn("held=mine\n", got.stdout)
        self.assertNotIn("AWS_BEARER_TOKEN_BEDROCK", got.stdout)

    def test_a_bedrock_token_not_handed_over_is_not_probed(self) -> None:
        got, calls, _ = self.bedrock_launch(None)
        self.assertEqual(got.returncode, 0, got.stderr)
        self.assertEqual(
            calls,
            [
                "op read op://vault/bedrock/credential",
                "probe",
                "op signout acct.example.com",
                "claude",
            ],
        )

    def test_an_unattended_stale_value_refuses_naming_the_secret(self) -> None:
        stale = {"DROPSET_LINEAR_API_KEY": "old_HANDED_STUB1"}
        got, calls, _ = self.launch(
            "_dropset_launch_key=1234; _dropset_secrets; _dropset_claude m",
            env=stale,
            stubs=GATE_STUBS,
            **{"fleet.secrets_verify": "1"},
            OP_VALUE="good",
            OP_HANG_ON="linear",
        )
        self.assertEqual(got.returncode, 1)
        self.assertIn("read of DROPSET_LINEAR_API_KEY timed out", got.stderr)
        self.assertIn("NOT launching", got.stderr)
        self.assertNotIn("claude", calls)


class StaleSchedulerRetireTest(unittest.TestCase):
    """A scheduler started by hand before the pre-launch is retired by moving
    the day's cycle counter, so the dispatch creates a fresh session rather
    than resuming one older than the state of play."""

    def retire(
        self,
        *,
        exists: bool,
        live_rc: int,
        counter: str | None = None,
        day: str = "20261216",
    ):
        with tempfile.TemporaryDirectory() as tmp:
            file = Path(tmp) / f"schedule-cycle-{day}"
            if counter is not None:
                file.write_text(counter + "\n")
            got = run(
                f"_DROPSET_SUBSTRATE_DIR={shlex.quote(tmp)}; "
                f"_dropset_session_exists() {{ return {0 if exists else 1}; }}; "
                f'python3() {{ print -r -- "$*" >> {shlex.quote(tmp)}/probe; '
                f"return {live_rc}; }}; "
                f"_dropset_dev_retire_stale_scheduler {day}"
            )
            after = file.read_text().strip() if file.exists() else None
            probe = Path(tmp, "probe")
            self.probed = probe.read_text() if probe.exists() else ""
        return got, after

    def test_the_probe_names_the_unpadded_day(self) -> None:
        self.retire(exists=True, live_rc=1, day="20261206")
        self.assertTrue(self.probed.rstrip().endswith("live-name schedule-6"))

    def test_a_dead_hand_started_session_moves_the_counter(self) -> None:
        got, after = self.retire(exists=True, live_rc=1)
        self.assertEqual(got.returncode, 0, got.stderr)
        self.assertEqual(after, "1")
        self.assertIn("fresh one", got.stderr)

    def test_the_counter_moves_past_a_cycled_session(self) -> None:
        _, after = self.retire(exists=True, live_rc=1, counter="2")
        self.assertEqual(after, "3")

    def test_a_live_session_is_left_for_the_live_guard(self) -> None:
        _, after = self.retire(exists=True, live_rc=0)
        self.assertIsNone(after)

    def test_an_unanswered_probe_retires_nothing(self) -> None:
        _, after = self.retire(exists=True, live_rc=2)
        self.assertIsNone(after)

    def test_the_pre_launch_calls_it_after_writing_its_marker(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            got = run(
                f"_DROPSET_SUBSTRATE_DIR={shlex.quote(tmp)}; "
                "_dropset_substrate_unset() { :; }; _dropset_op_gate() { :; }; "
                "_dropset_aws_login() { :; }; _dropset_startup() { :; }; "
                "_dropset_handoff_bedrock_read() { :; }; python3() { return 1; }; "
                "audit() { :; }; "
                f"_dropset_dev_retire_stale_scheduler() {{ "
                f'print -r -- "retire=$1 marker=$(test -f {shlex.quote(tmp)}/'
                'dev-prelaunch-20261216 && print yes)"; }; '
                "_dropset_dev_prelaunch 20261216 ''"
            )
        self.assertIn("retire=20261216 marker=yes\n", got.stdout)

    def test_no_session_today_retires_nothing(self) -> None:
        _, after = self.retire(exists=False, live_rc=1)
        self.assertIsNone(after)


class RemovedVerbsTest(unittest.TestCase):
    """`task`, `chore` and `plan` are gone with no alias or stub, and the
    start internals `issue` calls refuse anything but a number and a
    substrate, so nothing launches a new session without the title read."""

    def test_the_old_verbs_are_not_defined(self) -> None:
        for verb in ("task", "chore", "plan"):
            with self.subTest(verb=verb):
                got = run(f"{verb} 999990")
                self.assertEqual(got.returncode, 127, got.stderr)
                self.assertIn(f"command not found: {verb}", got.stderr)

    def test_a_reload_drops_an_old_verb_a_stale_shell_still_holds(self) -> None:
        got = run(f'task() {{ print OLD; }}; source "{INIT}"; task 999990')
        self.assertEqual(got.returncode, 127, got.stderr)
        self.assertNotIn("OLD", got.stdout)

    def test_each_start_refuses_a_word_zero_or_no_substrate(self) -> None:
        stub = '_dropset_substrate_enter() { print -u2 "enter: $1"; return 1; }; '
        for role in ("task", "chore", "plan"):
            for args in ("my-thing bedrock", "0 bedrock", "999990"):
                with self.subTest(role=role, args=args):
                    got = run(f"{stub}_dropset_{role}_start {args}", **TIERS)
                    self.assertEqual(got.returncode, 1)
                    self.assertIn("launch it with `issue <n>`", got.stderr)
                    self.assertNotIn("enter:", got.stderr)
                    self.assertNotIn("in", sections(got.stdout))

    def test_each_start_enters_the_substrate_it_is_handed(self) -> None:
        stub = (
            '_dropset_substrate_enter() { print -u2 "enter: $1"; return 1; }; '
            "_dropset_base() { :; }; _dropset_secrets() { :; }; "
        )
        with tempfile.TemporaryDirectory() as home:
            env = {"CLAUDE_CONFIG_DIR": home, "models.advisor": "claude-adv-1[1m]"}
            env.update(TIERS)
            for role in ("task", "chore", "plan"):
                with self.subTest(role=role):
                    got = run(
                        f"{stub}_dropset_{role}_start eng-999990 anthropic", **env
                    )
                    self.assertEqual(got.returncode, 1, got.stderr)
                    self.assertIn("enter: anthropic", got.stderr)


class IssueVerbTest(unittest.TestCase):
    """`issue <n>`: a recorded launch reopens, anything else reads the title
    and starts the role it names through its start internal."""

    #: Each start internal and the resume route print what they were handed
    #: and launch nothing.
    STARTS = (
        "".join(
            f'_dropset_{role}_start() {{ print -u2 "start: {role} $*"; }}; '
            for role in ("task", "chore", "plan")
        )
        + '_dropset_task_resume() { print -u2 "resume: [$*]"; }; '
    )

    def issue(self, command: str, *, marker: str = "", tier: str = "", **env: str):
        """Run `command` with the substrate dir and config home in a temp
        tree; `marker` / `tier` pre-record a launch for 999995."""
        with tempfile.TemporaryDirectory() as d:
            state = Path(d) / "substrate"
            state.mkdir()
            if marker:
                (state / "999995").write_text(marker + "\n")
            if tier:
                (state / "999995.tier").write_text(tier + "\n")
            (Path(d) / ".claude.json").write_text(
                json.dumps(
                    {
                        "mcpServers": {
                            n: {"type": "http", "url": "https://example.invalid/" + n}
                            for n in issue_grammar.SERVERS
                        }
                    }
                )
            )
            return run(
                f"_DROPSET_SUBSTRATE_DIR={state}; {self.STARTS}{command}",
                CLAUDE_CONFIG_DIR=d,
                **env,
            )

    def test_usage_and_a_word_refuse(self) -> None:
        for command, why in (
            ("issue", "Usage: issue <n> [+<server>|-<server>]... | issue resume"),
            (
                "issue bedrock 999995",
                "Usage: issue <n> [+<server>|-<server>]... | issue resume",
            ),
            (
                "issue 999995 fresh",
                "Usage: issue <n> [+<server>|-<server>]... | issue resume",
            ),
            ("issue resume 999995", "`issue resume` takes no number"),
            ("issue my-thing", "issue: takes a Linear issue number"),
        ):
            with self.subTest(command=command):
                got = self.issue(command)
                self.assertEqual(got.returncode, 1)
                self.assertIn(why, got.stderr)
                self.assertNotIn("start:", got.stderr)
                self.assertNotIn("resume:", got.stderr)

    def test_issue_follows_the_shared_grammar_table(self) -> None:
        """The shell's column of the table `session_dispatch`'s test reads too:
        a form is accepted when a start or the resume route is reached, and
        with the tag the row names."""
        reach = "".join(
            f'_dropset_{fn}() {{ print -r -- "REACHED[$1]"; }}; '
            for fn in ("task_start", "chore_start", "plan_start", "task_resume")
        )
        lines = [reach, '_dropset_issue_line() { REPLY="task bedrock"; }; ']
        for i, case in enumerate(issue_grammar.CASES):
            words = " ".join(shlex.quote(w) for w in case.words)
            lines.append(
                f'out="$(issue {words} 2>/dev/null)"; '
                f"print -r -- \"case {i} ${{out//$'\\n'/|}}\"; "
            )
        got = self.issue("".join(lines))
        verdicts = {}
        for line in got.stdout.splitlines():
            if line.startswith("case "):
                _, i, out = (line.split(" ", 2) + [""])[:3]
                verdicts[i] = next(
                    (p for p in out.split("|") if p.startswith("REACHED")), ""
                )
        for i, case in enumerate(issue_grammar.CASES):
            want = f"REACHED[{case.tag}]" if case.shell else ""
            with self.subTest(words=case.words):
                self.assertEqual(verdicts.get(str(i)), want, got.stderr)

    def test_bare_resume_is_the_picker(self) -> None:
        got = self.issue("issue resume")
        self.assertEqual(got.returncode, 0, got.stderr)
        self.assertIn("resume: []", got.stderr)

    #: A start that records its marker the way the real ones do, then prints
    #: the token file beside it.
    WRITE = (
        '_dropset_{role}_start() {{ _dropset_substrate_write "$1" "$2" {tier}; '
        'print -r -- "token: $(<$_DROPSET_SUBSTRATE_DIR/$1.token)"; }}; '
    )

    def test_a_new_launch_records_its_issue_token(self) -> None:
        """`fleet_cost.py`'s by-verb key: the role and substrate the title's
        token named, written beside the marker by the tier file's helper."""
        for line, tier, token in (
            ("task bedrock", "", "Task/Bedrock"),
            ("chore anthropic", "helper", "Chore/Anthropic"),
            ("plan anthropic", "advisor", "Plan/Anthropic"),
        ):
            role = line.split()[0]
            with self.subTest(line=line):
                got = self.issue(
                    self.WRITE.format(role=role, tier=tier)
                    + f'_dropset_issue_line() {{ REPLY="{line}"; }}; issue 999995'
                )
                self.assertEqual(got.returncode, 0, got.stderr)
                self.assertIn(f"token: {token}\n", got.stdout)

    def test_a_new_launch_records_its_claude_flag(self) -> None:
        """The guard's third word becomes `<n>.claude`, `yes` or `no`."""
        write = (
            '_dropset_task_start() { _dropset_substrate_write "$1" "$2"; '
            'print -r -- "flag: $(<$_DROPSET_SUBSTRATE_DIR/$1.claude)"; }; '
        )
        for line, flag in (("task bedrock claude", "yes"), ("task bedrock", "no")):
            with self.subTest(line=line):
                got = self.issue(
                    write + f'_dropset_issue_line() {{ REPLY="{line}"; }}; issue 999995'
                )
                self.assertEqual(got.returncode, 0, got.stderr)
                self.assertIn("999995: task on bedrock\n", got.stdout)
                self.assertIn(f"flag: {flag}\n", got.stdout)

    #: A start printing the record the launch left, `none` when absent.
    SHOW = (
        '_dropset_task_start() {{ print -r -- "record: $(cat '
        '"$_DROPSET_SUBSTRATE_DIR/$1.servers" 2>/dev/null | tr "\\n" " ")"; }}; '
        "{extra}"
    )

    def test_the_body_line_reaches_the_record_at_first_launch(self) -> None:
        got = self.issue(
            self.SHOW.format(extra="")
            + '_dropset_issue_line() { REPLY="task bedrock claude servers=aws-docs"; }; '
            "issue 999995"
        )
        self.assertEqual(got.returncode, 0, got.stderr)
        self.assertIn("record: aws-docs \n", got.stdout)

    def test_typed_words_follow_the_body_line_and_an_unknown_name_refuses(self) -> None:
        line = '_dropset_issue_line() { REPLY="task bedrock servers=aws-docs"; }; '
        got = self.issue(self.SHOW.format(extra="") + line + "issue 999995 +linear")
        self.assertIn("record: aws-docs linear \n", got.stdout)
        got = self.issue(self.SHOW.format(extra="") + line + "issue 999995 -aws-docs")
        self.assertIn("record: \n", got.stdout)
        got = self.issue(self.SHOW.format(extra="") + line + "issue 999995 +nope")
        self.assertEqual(got.returncode, 1)
        self.assertIn("configured: aws-docs linear", got.stderr)
        self.assertNotIn("record:", got.stdout)

    def test_a_reopen_adds_to_the_record_and_a_bare_reopen_keeps_it(self) -> None:
        show = (
            '_dropset_task_resume() { print -r -- "resume: $(cat '
            '"$_DROPSET_SUBSTRATE_DIR/999995.servers" 2>/dev/null | tr "\\n" " ")"; }; '
            "_dropset_issue_recorded() { return 0; }; "
        )
        got = self.issue(
            show + "issue 999995 +aws-docs; issue 999995", marker="bedrock"
        )
        self.assertEqual(got.returncode, 0, got.stderr)
        self.assertEqual(got.stdout.count("resume: aws-docs \n"), 2, got.stdout)

    def test_resume_the_picker_takes_no_server_words(self) -> None:
        got = self.issue("issue resume +aws-docs")
        self.assertEqual(got.returncode, 1)
        self.assertIn("takes no server words", got.stderr)
        self.assertNotIn("resume:", got.stderr)

    def test_the_daily_verbs_split_the_words_off_the_substrate_word(self) -> None:
        for verb in ("schedule", "curate", "audit"):
            with self.subTest(verb=verb):
                got = self.issue(
                    "_dropset_handoff_take() { :; }; _dropset_dev_notice() { :; }; "
                    '_dropset_dev_role_run() { shift; "$@"; }; '
                    '_dropset_daily_role() { print -r -- "role: $* [$_dropset_mcp_edits]"; }; '
                    '_dropset_audit() { print -r -- "role: audit $* [$_dropset_mcp_edits]"; }; '
                    f"{verb} bedrock +aws-docs -linear"
                )
                self.assertEqual(got.returncode, 0, got.stderr)
                self.assertIn("bedrock [+aws-docs -linear]", got.stdout)
                self.assertNotIn("Usage", got.stderr)

    def test_a_reopen_never_rewrites_the_token(self) -> None:
        """The plan agent reopen re-enters its start, which rewrites the marker
        but not the token: the launch's token is what the money was spent as."""
        got = self.issue(
            self.WRITE.format(role="plan", tier="advisor")
            + "_dropset_issue_recorded() { return 0; }; "
            + 'print -r -- Plan/Bedrock >| "$_DROPSET_SUBSTRATE_DIR/999995.token"; '
            + '_dropset_issue_line() { REPLY="task anthropic claude"; }; issue 999995; '
            + '[[ -e "$_DROPSET_SUBSTRATE_DIR/999995.claude" ]] || print -r -- "no flag"',
            marker="bedrock",
            tier="advisor",
        )
        self.assertEqual(got.returncode, 0, got.stderr)
        self.assertIn("(reopen)", got.stdout)
        self.assertIn("token: Plan/Bedrock\n", got.stdout)
        # Nor does it write a flag: the reopen sets no launch flag.
        self.assertIn("no flag\n", got.stdout)

    def test_nothing_recorded_starts_the_titles_role(self) -> None:
        for line in ("task bedrock", "chore anthropic", "plan anthropic"):
            role, substrate = line.split()
            with self.subTest(line=line):
                got = self.issue(
                    f'_dropset_issue_line() {{ REPLY="{line}"; }}; issue eng-999995'
                )
                self.assertEqual(got.returncode, 0, got.stderr)
                self.assertIn(f"999995: {role} on {substrate}\n", got.stdout)
                self.assertIn(f"start: {role} 999995 {substrate}\n", got.stderr)
                self.assertNotIn("resume:", got.stderr)

    def test_a_recorded_launch_reopens_on_its_record_without_a_title_read(
        self,
    ) -> None:
        """The marker wins over the title, whichever role wrote it."""
        title = (
            '_dropset_issue_line() { print -u2 "title read"; REPLY="chore bedrock"; }; '
        )
        recorded = "_dropset_issue_recorded() { return 0; }; "
        # A plan agent reopens by its computed id on the recorded substrate,
        # with no title-read flag.
        for tier, marker, role, route in (
            ("", "bedrock", "task", "resume: [999995]"),
            (
                "advisor",
                "anthropic",
                "plan",
                "start: plan 999995 anthropic\n",
            ),
            ("helper", "bedrock", "chore", "resume: [999995]"),
        ):
            with self.subTest(role=role):
                got = self.issue(
                    title + recorded + "issue 999995", marker=marker, tier=tier
                )
                self.assertEqual(got.returncode, 0, got.stderr)
                self.assertIn(f"999995: {role} on {marker} (reopen)", got.stdout)
                self.assertIn(route, got.stderr)
                self.assertNotIn("title read", got.stderr)
                self.assertEqual(got.stderr.count("start:"), role == "plan")

    #: A transcript for the computed session id of `<role>` on 999995.
    @staticmethod
    def transcript(role: str) -> str:
        return (
            'mkdir -p "$CLAUDE_CONFIG_DIR/projects/x"; '
            f': >| "$CLAUDE_CONFIG_DIR/projects/x/$(_dropset_topic_sid {role} 999995).jsonl"; '
        )

    def test_a_live_computed_id_session_reopens(self) -> None:
        """The real check: a chore's or a plan agent's transcript under its
        computed id is a recorded session, whatever its worktree's state."""
        title = (
            '_dropset_issue_line() { print -u2 "title read"; REPLY="task bedrock"; }; '
        )
        for tier, role in (("helper", "chore"), ("advisor", "plan")):
            with self.subTest(role=role):
                got = self.issue(
                    title + self.transcript(role) + "issue 999995",
                    marker="bedrock",
                    tier=tier,
                )
                self.assertEqual(got.returncode, 0, got.stderr)
                self.assertIn(f"999995: {role} on bedrock (reopen)", got.stdout)
                self.assertNotIn("title read", got.stderr)

    # REMOVE-ALIAS(ENG-2989)
    def test_a_thread_created_under_the_retired_seed_reopens_on_it(self) -> None:
        """Only the old seed has a transcript: the reopen resolves to it, and
        once the new seed has one, that wins."""
        title = (
            '_dropset_issue_line() { print -u2 "title read"; REPLY="task bedrock"; }; '
        )
        reopened = self.issue(
            title + self.transcript("architect") + "issue 999995",
            marker="bedrock",
            tier="advisor",
        )
        self.assertEqual(reopened.returncode, 0, reopened.stderr)
        self.assertIn("999995: plan on bedrock (reopen)", reopened.stdout)
        self.assertNotIn("title read", reopened.stderr)
        for seeds, want in (
            (("architect",), "architect"),
            (("architect", "plan"), "plan"),
        ):
            with self.subTest(seeds=seeds):
                got = self.issue(
                    "".join(self.transcript(role) for role in seeds)
                    + '[[ "$(_dropset_plan_sid 999995)" == '
                    + f'"$(_dropset_topic_sid {want} 999995)" ]] && print same',
                )
                self.assertIn("same", got.stdout, got.stderr)

    # REMOVE-ALIAS(ENG-2989)
    def test_a_checkout_from_before_the_rename_gets_the_old_skill_name(self) -> None:
        got = self.issue(
            'export _DROPSET_REPO="$CLAUDE_CONFIG_DIR/repo"; '
            'mkdir -p "$_DROPSET_REPO/.claude/worktrees/1" '
            '"$_DROPSET_REPO/.claude/worktrees/2/.claude/skills/plan-session"; '
            ': >| "$_DROPSET_REPO/.claude/worktrees/2/.claude/skills/plan-session/SKILL.md"; '
            "git() { return 1 }; "
            "for n in 1 2 3; do _dropset_plan_prompt $n $n; done",
        )
        self.assertIn(
            "/architect ENG-1\n/plan-session ENG-2\n/plan-session ENG-3\n",
            got.stdout,
            got.stderr,
        )

    def test_a_stale_marker_falls_through_to_a_new_launch(self) -> None:
        """No transcript for a chore's or a plan agent's computed id, and the
        real resolver finding no session for a task marker: each reads the
        title, none picks."""
        title = '_dropset_issue_line() { REPLY="plan bedrock"; }; '
        for tier in ("helper", "advisor", ""):
            with self.subTest(tier=tier or "executor"):
                got = self.issue(title + "issue 999995", marker="bedrock", tier=tier)
                self.assertEqual(got.returncode, 0, got.stderr)
                self.assertIn("999995: plan on bedrock\n", got.stdout)
                self.assertIn("start: plan 999995 bedrock\n", got.stderr)
                self.assertNotIn("resume:", got.stderr)

    def test_a_resolver_with_no_answer_refuses(self) -> None:
        """A task marker the resolver could not judge starts nothing."""
        got = self.issue(
            '_dropset_issue_line() { print -u2 "title read"; REPLY="task bedrock"; }; '
            "python3() { return 2; }; issue 999995",
            marker="bedrock",
        )
        self.assertEqual(got.returncode, 1)
        self.assertIn("the session resolver gave no answer", got.stderr)
        self.assertNotIn("title read", got.stderr)
        self.assertNotIn("start:", got.stderr)
        self.assertNotIn("resume:", got.stderr)

    def test_an_unreadable_title_refuses_a_new_session(self) -> None:
        """The real guard, with no key to read the title by."""
        got = self.issue(
            "_dropset_secrets() { :; }; issue 999995", DROPSET_LINEAR_API_KEY=""
        )
        self.assertEqual(got.returncode, 1)
        self.assertIn("issue: refusing ENG-999995 — title not read", got.stderr)
        self.assertNotIn("start:", got.stderr)
        self.assertNotIn("999995:", got.stdout)

    def test_a_refused_title_signs_the_1password_cli_out(self) -> None:
        """No launch follows a refusal to sign out, so the refusal does."""
        got = self.issue(
            '_dropset_op_signout() { print -u2 "signed out"; }; '
            "_dropset_secrets() { :; }; issue 999995",
            DROPSET_LINEAR_API_KEY="",
        )
        self.assertEqual(got.returncode, 1)
        self.assertEqual(got.stderr.count("signed out"), 1, got.stderr)
        self.assertNotIn("start:", got.stderr)


class IssueRefusalSignoutTest(unittest.TestCase):
    """Every refusal `issue <n>` makes before `_dropset_claude` signs the
    1Password CLI out exactly once, through the verb's one exit path, with
    the real start internals running."""

    #: A sign-out that, like the real one, acts only on a pending read; the
    #: rest pass, so each case below breaks exactly one step.
    STUBS = (
        "_dropset_op_signout() { [[ -n $_DROPSET_OP_READ ]] || return 0; "
        '_DROPSET_OP_READ=""; print -u2 "signed out"; }; '
        "_dropset_base() { :; }; _dropset_secrets() { :; }; _dropset_substrate_enter() { :; }; "
        "_dropset_model_probe() { :; }; _dropset_claude() { print -u2 launched; }; "
        "_dropset_claude_pooled() { print -u2 launched; }; _dropset_session() { print -u2 launched; }; "
    )

    #: A new launch's title read, as a 1Password read that ran.
    TITLE = '_dropset_issue_line() {{ _DROPSET_OP_READ=1; REPLY="{line}"; }}; '

    CASES = (
        ("task, unresolved tier", "task bedrock", "", {"models.executor": ""}),
        (
            "task, base-repo refusal",
            "task bedrock",
            "_dropset_base() { return 1; }; ",
            {},
        ),
        (
            "task, substrate-enter refusal",
            "task bedrock",
            "_dropset_substrate_enter() { return 1; }; ",
            {},
        ),
        ("task, no session id", "task bedrock", "_dropset_new_sid() { :; }; ", {}),
        ("chore, unresolved tier", "chore bedrock", "", {"models.helper": ""}),
        (
            "chore, substrate-enter refusal",
            "chore bedrock",
            "_dropset_substrate_enter() { return 1; }; ",
            {},
        ),
        (
            "chore, model probe refusal",
            "chore bedrock",
            "_dropset_model_probe() { return 1; }; ",
            {},
        ),
        ("plan, unresolved tier", "plan bedrock", "", {}),
        (
            "plan, substrate-enter refusal",
            "plan bedrock",
            "_dropset_substrate_enter() { return 1; }; ",
            {"models.advisor": "claude-adv-1[1m]"},
        ),
        ("no launch role", "bogus bedrock", "", {}),
    )

    def issue(self, command: str, *, marker: bool = False, **env: str):
        with tempfile.TemporaryDirectory() as d:
            state = Path(d) / "substrate"
            state.mkdir()
            if marker:
                (state / "999995").write_text("bedrock\n")
            return run(
                f"_DROPSET_SUBSTRATE_DIR={state}; {self.STUBS}{command}",
                CLAUDE_CONFIG_DIR=d,
                **{**TIERS, **env},
            )

    def assert_signed_out_once(self, got: subprocess.CompletedProcess) -> None:
        self.assertEqual(got.returncode, 1, got.stderr)
        self.assertEqual(got.stderr.count("signed out"), 1, got.stderr)
        self.assertNotIn("launched", got.stderr)

    def test_each_new_launch_refusal_signs_out(self) -> None:
        for name, line, breaks, env in self.CASES:
            with self.subTest(name):
                got = self.issue(
                    self.TITLE.format(line=line) + breaks + "issue 999995", **env
                )
                self.assert_signed_out_once(got)

    def test_a_refused_title_signs_out(self) -> None:
        got = self.issue(
            "_dropset_issue_line() { _DROPSET_OP_READ=1; return 1; }; issue 999995"
        )
        self.assert_signed_out_once(got)

    def test_a_reopen_refusal_after_a_read_signs_out(self) -> None:
        """A Bedrock reopen reads its token entering the substrate; the
        resolver's `refuse`, or a worktree gone before the `cd`, then returns
        before any launch."""
        for name, verdict, why in (
            ("resolver refuse", "print refuse", ""),
            (
                "worktree gone",
                "print -l resume sid /nonexistent-999995",
                "is gone — not resuming sid",
            ),
        ):
            with self.subTest(name):
                got = self.issue(
                    "_dropset_issue_recorded() { return 0; }; "
                    "_dropset_substrate_enter() { _DROPSET_OP_READ=1; }; "
                    f'python3() {{ [[ "$*" == *resolve_session.py* ]] && {verdict}; }}; '
                    "issue 999995",
                    marker=True,
                )
                self.assert_signed_out_once(got)
                self.assertIn("(reopen)", got.stdout)
                self.assertIn(why, got.stderr)

    def test_a_launch_signs_out_only_in_the_launcher(self) -> None:
        """After a launch the exit path finds no pending read: one sign-out."""
        got = self.issue(
            "_dropset_claude() { _dropset_op_signout; print -u2 launched; }; "
            "_dropset_session() { _dropset_claude; }; "
            + self.TITLE.format(line="chore bedrock")
            + "issue 999995"
        )
        self.assertEqual(got.returncode, 0, got.stderr)
        self.assertEqual(got.stderr.count("signed out"), 1, got.stderr)
        self.assertIn("launched", got.stderr)


class FleetVerbTest(unittest.TestCase):
    """`fleet` hands each accepted form to the resume tool, and only those."""

    STUBS = (
        "_dropset_base() { :; }; _dropset_secrets() { :; }; _dropset_op_signout() { :; }; "
        'python3() { print -r -- "tool ${@:2}"; }; '
    )

    def test_each_form_reaches_the_tool_with_its_flags(self) -> None:
        for words, flags in (
            ("", ""),
            ("go", "--apply"),
            ("go --over-budget", "--apply --over-budget"),
        ):
            with self.subTest(words=words):
                got = run(self.STUBS + f"fleet {words}")
                self.assertEqual(got.returncode, 0, got.stderr)
                self.assertIn(f"tool {flags}\n", got.stdout)

    def test_down_reaches_the_winddown_tool(self) -> None:
        stubs = self.STUBS.replace("${@:2}", "$1")
        got = run(stubs + "fleet down")
        self.assertEqual(got.returncode, 0, got.stderr)
        self.assertIn("fleet_winddown.py", got.stdout)

    #: The tool stub reports the hand-over variable without printing it.
    HANDOVER_STUBS = (
        "_dropset_base() { :; }; _dropset_secrets() { :; }; _dropset_op_signout() { :; }; "
        'python3() { print -r -- "tool handover=${_DROPSET_HANDOFF_BEDROCK:+set}'
        ' type=${(t)_DROPSET_HANDOFF_BEDROCK}"; }; '
    )

    def fleet(self, words: str, **env: str) -> tuple[str, list[str]]:
        with tempfile.TemporaryDirectory() as tmp:
            stub = op_env(tmp)
            got = run(
                self.HANDOVER_STUBS
                + f"fleet {words}; "
                + 'print -r -- "after=${_DROPSET_HANDOFF_BEDROCK:+set}"',
                **stub,
                **OP_REFS,
                **{"OP_VALUE": "bedrock_HANDED_STUB9", **env},
            )
            calls = Path(stub["OP_LOG"]).read_text().splitlines()
        self.assertEqual(got.returncode, 0, got.stderr)
        self.assertNotIn("HANDED_STUB", got.stdout + got.stderr)
        return got.stdout, calls

    def test_go_reads_the_token_for_the_dispatch_call_alone(self) -> None:
        out, calls = self.fleet("go")
        # Exported to the dispatch call, gone from the operator's shell after.
        self.assertIn("tool handover=set type=scalar-local-export\n", out)
        self.assertIn("after=\n", out)
        self.assertEqual(calls, ["op read op://vault/bedrock/credential"])

    def test_go_under_tracing_shows_no_value(self) -> None:
        # `fleet` and the read turn tracing off; the helper checks the streams.
        out, _ = self.fleet("go; setopt xtrace; fleet go; unsetopt xtrace")
        self.assertIn("tool handover=set", out)

    def test_a_timed_out_read_skips_the_hand_off_and_still_dispatches(self) -> None:
        out, calls = self.fleet("go", OP_HANG_ON="bedrock")
        self.assertIn("tool handover= ", out)
        self.assertEqual(calls, ["op read op://vault/bedrock/credential"])

    def test_a_held_token_needs_no_read(self) -> None:
        _, calls = self.fleet("go", AWS_BEARER_TOKEN_BEDROCK="pinned")
        self.assertEqual(calls, [])

    def test_the_listing_and_the_off_switch_read_no_token(self) -> None:
        for words, env in (("", {}), ("go", {"fleet.secrets_handoff": "0"})):
            with self.subTest(words=words, env=env):
                out, calls = self.fleet(words, **env)
                self.assertIn("tool handover= ", out)
                self.assertEqual(calls, [])

    def test_a_stray_word_is_refused(self) -> None:
        for words in ("go --over", "go --over-budget now", "stop", "down now"):
            with self.subTest(words=words):
                got = run(self.STUBS + f"fleet {words}")
                self.assertEqual(got.returncode, 1)
                self.assertNotIn("tool", got.stdout)
                self.assertIn("Usage: fleet [go [--over-budget] | down]", got.stderr)


class ClassStampTest(unittest.TestCase):
    """The launcher's class record names the pid that runs `claude`."""

    def _launch(
        self, key: str, cls: str, recorded: str | None = None
    ) -> tuple[str, str]:
        with tempfile.TemporaryDirectory() as state:
            if recorded is not None:
                Path(state, f"{key}.class").write_text(recorded)
            got = run(
                f'_DROPSET_SUBSTRATE_DIR={state}; _dropset_class_key={key}; _dropset_class="{cls}"; '
                'claude() { zmodload zsh/system; print -r -- "pid=$sysparams[pid]"; }; '
                "_dropset_claude m"
            )
            self.assertEqual(got.returncode, 0, got.stderr)
            pid = got.stdout.split("pid=")[1].split()[0]
            return Path(state, f"{key}.class").read_text().strip(), pid

    def test_a_fixed_class_is_stamped_with_claude_s_pid(self) -> None:
        record, pid = self._launch("2258", "building", recorded="free\n")
        self.assertEqual(record, f"building {pid}")

    def test_an_empty_class_keeps_the_recorded_one(self) -> None:
        record, pid = self._launch("2240", "", recorded="free\n")
        self.assertEqual(record, f"free {pid}")

    def test_an_empty_class_with_no_record_is_building(self) -> None:
        record, pid = self._launch("sessions/abc", "")
        self.assertEqual(record, f"building {pid}")

    def test_an_executable_claude_keeps_the_stamped_pid(self) -> None:
        # The real path: the subshell `exec`s, so the pid it stamped is the
        # one the probe will find running `claude`.
        with (
            tempfile.TemporaryDirectory() as state,
            tempfile.TemporaryDirectory() as bin_dir,
        ):
            stub = Path(bin_dir, "claude")
            stub.write_text('#!/bin/sh\necho "pid=$$"\n')
            stub.chmod(0o755)
            got = subprocess.run(
                [
                    "zsh",
                    "-fc",
                    f'source "$1" || exit 9; {MCP_STUB}; _DROPSET_SUBSTRATE_DIR={state}; '
                    "_dropset_class_key=7; _dropset_class=free; _dropset_claude m",
                    "zsh",
                    str(INIT),
                ],
                capture_output=True,
                text=True,
                env=shell_config.shell_env(
                    {
                        "PATH": f"{bin_dir}:{os.path.dirname(sys.executable)}:/usr/bin:/bin",
                        **FLEET,
                    }
                ),
                check=False,
            )
            self.assertEqual(got.returncode, 0, got.stderr)
            pid = got.stdout.split("pid=")[1].split()[0]
            self.assertEqual(Path(state, "7.class").read_text().strip(), f"free {pid}")


class RoleTierTest(unittest.TestCase):
    """Each role's tier comes from its `tier.*` key, and every issue-keyed
    launch records the one it resolved in `<n>.ran-tier`."""

    MODELS = {**TIERS, "models.advisor": "claude-adv-1[1m]"}
    #: Everything a start internal or the resume route does after resolving its
    #: tier: nothing is launched, and no worktree or repo is touched.
    STUBS = (
        "".join(
            f"_dropset_{name}() {{ :; }}; "
            for name in (
                "base secrets substrate_enter session_mark load_record kickoff "
                "claude_pooled exit_estimate session pull class_resolve mcp_record"
            ).split()
        )
        + "_dropset_launch_dir() { print dir; }; "
        + "_dropset_worktree_of() { return 1; }; "
        + 'python3() { case "$1" in *resolve_session.py) print -l continue "" "";; '
        + '*) command python3 "$@";; esac; }; '
    )

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.state = Path(tmp.name, "substrate")

    def launch(self, body: str, **env: str) -> subprocess.CompletedProcess:
        got = run(
            f"_DROPSET_SUBSTRATE_DIR='{self.state}'; {self.STUBS}{body}",
            **{**self.MODELS, **env},
        )
        self.assertEqual(got.returncode, 0, got.stderr)
        return got

    def record(self, name: str) -> str:
        return Path(self.state, name).read_text().strip()

    def test_each_role_resolves_from_its_own_key(self) -> None:
        boards = ("curate", "schedule", "audit")
        env = {f"substrate.{role}": "anthropic" for role in boards}
        # Each row sets a tier its role would not fall back to, so an ignored
        # key shows.
        for key, call, tier in (
            ("tier.chore", "_dropset_role_tier chore", "executor"),
            ("tier.plan", "_dropset_role_tier plan", "helper"),
            ("tier.task.product", "_dropset_task_tier_pick bedrock", "helper"),
            (
                "tier.task.claude",
                "_dropset_launch_claude=yes; _dropset_task_tier_pick bedrock",
                "helper",
            ),
            *(
                (f"tier.{role}", f"_dropset_board_pick {role}", "helper")
                for role in boards
            ),
        ):
            with self.subTest(key=key):
                # Every other board key holds a different tier, so a role
                # reading a neighbor's key shows.
                others = {f"tier.{role}": "advisor" for role in boards}
                got = self.launch(call, **{**env, **others, key: tier})
                self.assertEqual(got.stdout.split("--after--")[0].split()[0], tier)

    def test_a_plan_role_on_the_executor_still_reopens_as_a_plan_session(self) -> None:
        got = self.launch(
            "_dropset_architect_start 999995 anthropic; "
            "_dropset_issue_recorded() { return 0; }; "
            '_dropset_architect_start() { print -r -- "REOPENED $*"; }; '
            "issue 999995",
            **{"tier.plan": "executor"},
        )
        self.assertIn("999995: architect on anthropic (reopen)", got.stdout)
        self.assertIn("REOPENED 999995 anthropic", got.stdout)
        self.assertEqual(self.record("999995.tier"), "advisor")
        self.assertEqual(self.record("999995.ran-tier"), "executor")

    def test_each_start_records_the_tier_it_resolved(self) -> None:
        for role, key in (
            ("task", "tier.task.product"),
            ("chore", "tier.chore"),
            ("architect", "tier.plan"),
        ):
            with self.subTest(role=role):
                # One role's record must not satisfy the next one's assertion.
                Path(self.state, "999995.ran-tier").unlink(missing_ok=True)
                self.launch(
                    f"_dropset_{role}_start 999995 anthropic", **{key: "executor"}
                )
                self.assertEqual(self.record("999995.ran-tier"), "executor")

    def test_a_reopen_rewrites_the_record_with_the_tier_it_resumes_on(self) -> None:
        self.state.mkdir()
        Path(self.state, "999995").write_text("anthropic\n")
        Path(self.state, "999995.task-tier").write_text("helper\n")
        Path(self.state, "999995.ran-tier").write_text("executor\n")
        self.launch("_dropset_task_resume 999995")
        self.assertEqual(self.record("999995.ran-tier"), "helper")

    def test_the_picker_says_it_runs_the_default_model_before_it_launches(
        self,
    ) -> None:
        got = self.launch(
            "_dropset_subscription_guard() { :; }; _dropset_secrets_gate() { :; }; "
            "_dropset_op_signout() { :; }; "
            "claude() { print -r -- LAUNCHED; }; _dropset_task_resume"
        )
        line = got.stdout.index("runs the client's default model")
        self.assertIn("`issue <n>` to keep its tier", got.stdout)
        self.assertLess(line, got.stdout.index("LAUNCHED"))


class McpServerSetTest(unittest.TestCase):
    """Every launch passes the strict pair and one resolved set file."""

    ROOT = INIT.parents[2]
    SERVERS = {
        "github": {
            "type": "http",
            "url": "https://example.invalid/gh",
            "headers": {"Authorization": "Bearer ${DROPSET_GITHUB_MCP_PAT}"},
        },
        "linear": {
            "type": "http",
            "url": "https://example.invalid/linear",
            "headers": {"Authorization": "Bearer ${DROPSET_LINEAR_API_KEY}"},
        },
        "docs": {"type": "http", "url": "https://example.invalid/docs"},
    }

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name, "home")
        self.home.mkdir()
        Path(self.home, ".claude.json").write_text(
            json.dumps({"mcpServers": self.SERVERS})
        )
        self.state = Path(tmp.name, "state")
        self.dev_toml = Path(tmp.name, "dev.toml")
        self.dev_toml.write_text("")

    def launch(self, body: str) -> subprocess.CompletedProcess:
        return run(
            # Sourced again to undo the harness's stub (the worktree stub
            # re-applied, so no case here can add one to the real checkout);
            # the worktree's own tool and a scratch substrate directory,
            # never the operator's.
            'source "$1" 2>/dev/null; '
            f"{WORKTREE_STUB}; "
            f"_DROPSET_REPO='{self.ROOT}'; _DROPSET_SUBSTRATE_DIR='{self.state}'; "
            'claude() { print -r -- "ARGS=$*"; }; ' + body,
            CLAUDE_CONFIG_DIR=str(self.home),
            # The knobs' manifest defaults, over an empty scratch dev config.
            DROPSET_DEV_CONFIG=str(self.dev_toml),
            DROPSET_DEV_CONFIG_TEST_RUN="1",
        )

    def args(self, got: subprocess.CompletedProcess) -> list[str]:
        line = next(x for x in got.stdout.splitlines() if x.startswith("ARGS="))
        return line.removeprefix("ARGS=").split()

    def held(self, name: str) -> dict:
        return json.loads(Path(self.state, "mcp", f"{name}.json").read_text())

    def test_a_task_launch_passes_the_strict_pair_and_its_set(self) -> None:
        got = self.launch(
            "_dropset_mcp_role=task; _dropset_class_key=3006; _dropset_claude m -n x"
        )
        self.assertEqual(got.returncode, 0, got.stderr)
        set_file = str(Path(self.state, "mcp", "3006.json"))
        self.assertEqual(
            self.args(got), ["--strict-mcp-config", "--mcp-config", set_file, "-n", "x"]
        )
        # No role has a default set, so a task session loads no server.
        self.assertEqual(self.held("3006"), {"mcpServers": {}})
        self.assertIn("MCP servers: (none)", got.stderr)

    def test_a_plan_launch_loads_no_mcp_server(self) -> None:
        got = self.launch(
            "_dropset_mcp_role=plan; _dropset_class_key=7; _dropset_claude m"
        )
        self.assertEqual(got.returncode, 0, got.stderr)
        self.assertEqual(self.args(got)[:2], ["--strict-mcp-config", "--mcp-config"])
        self.assertEqual(self.held("7"), {"mcpServers": {}})

    def test_a_launch_naming_no_role_refuses(self) -> None:
        got = self.launch("_dropset_claude m")
        self.assertEqual(got.returncode, 1)
        self.assertNotIn("ARGS=", got.stdout)
        self.assertIn("names no MCP role", got.stderr)

    def test_the_start_check_refuses_a_set_file_that_differs(self) -> None:
        forged = Path(self.state, "forged.json")
        self.state.mkdir()
        forged.write_text(json.dumps({"mcpServers": self.SERVERS}))
        forged.chmod(0o600)
        got = self.launch(
            'python3() { if [[ "$2" == write ]]; then '
            f"print -r -- \"{forged}\"$'\\t'github; "
            'else command python3 "$@"; fi; }; '
            "_dropset_mcp_role=task; _dropset_class_key=3006; _dropset_claude m"
        )
        self.assertEqual(got.returncode, 1)
        self.assertNotIn("ARGS=", got.stdout)
        self.assertIn("start check failed", got.stderr)

    def test_a_write_naming_no_set_file_refuses(self) -> None:
        for line in ("no-tab-here", f"{self.state}/absent.json\\tgithub"):
            with self.subTest(line=line):
                got = self.launch(
                    f"python3() {{ print -r -- $'{line}'; }}; "
                    "_dropset_mcp_role=task; _dropset_class_key=3006; _dropset_claude m"
                )
                self.assertEqual(got.returncode, 1)
                self.assertNotIn("ARGS=", got.stdout)
                self.assertIn("wrote no set file", got.stderr)

    def test_a_chore_reopened_through_task_resume_takes_the_chore_set(self) -> None:
        # The real `_dropset_task_resume` hands off to the real `_dropset_chore_start`,
        # whose own `local _dropset_mcp_role=chore` must win over the caller's.
        got = self.launch(
            "_dropset_resume_tier() { print helper; }; "
            "_dropset_substrate_read() { print anthropic; }; "
            "_dropset_tier() { print m; print anthropic; }; "
            "_dropset_substrate_enter() { :; }; _dropset_substrate_write() { :; }; "
            "_dropset_session() { _dropset_claude m; }; "
            "_dropset_task_resume 7"
        )
        self.assertEqual(got.returncode, 0, got.stderr)
        self.assertEqual(self.held("7"), {"mcpServers": {}})

    def test_the_picker_passes_the_task_set(self) -> None:
        got = self.launch(
            "_dropset_subscription_guard() { :; }; _dropset_secrets() { :; }; "
            "_dropset_secrets_gate() { :; }; _dropset_op_signout() { :; }; _dropset_task_resume"
        )
        self.assertEqual(got.returncode, 0, got.stderr)
        self.assertEqual(self.args(got)[:2], ["--strict-mcp-config", "--mcp-config"])
        self.assertIn("--resume", self.args(got))
        self.assertEqual(self.held("picker"), {"mcpServers": {}})

    def daily(self, words: str, cycles: int) -> subprocess.CompletedProcess:
        """The real `_dropset_daily_role` for `curate`, its gates, session start and
        login stubbed; the stub session asks for a relaunch until `cycles`
        have run. Each `mcp_server_set.py` call is logged to `self.log`."""
        self.log = Path(self.state.parent, "calls.log")
        return self.launch(
            # `md5`, which names the session id, lives in /sbin on macOS.
            "PATH=$PATH:/sbin:/usr/sbin; "
            "_dropset_op_gate() { :; }; _dropset_live_guard() { :; }; "
            "_dropset_session_exists() { return 1; }; _dropset_iterm_role() { :; }; "
            "_dropset_relaunch_knobs() { :; }; _dropset_stray_transcript() { :; }; "
            "_dropset_tier() { print m; print bedrock; }; "
            "_dropset_board_pick() { print advisor; print bedrock; }; "
            "_dropset_substrate_enter() { export CLAUDE_CODE_USE_BEDROCK=1 "
            "ANTHROPIC_MODEL=m; }; "
            f'n=0; _dropset_session() {{ print -r -- "SESSION $1"; (( ++n < {cycles} )) '
            '&& : >| "$_DROPSET_SUBSTRATE_DIR/curate-cycle-pending"; return 0; }; '
            'python3() { case "$1" in '
            "*daily_cycle.py) return 1;; "
            f'*mcp_server_set.py) print -r -- "$*" >> {self.log};; esac; '
            'command python3 "$@"; }; '
            f"_dropset_mcp_edits=({words}); _dropset_daily_role curate curate; rc=$?; "
            'print -r -- "RC=$rc BEDROCK=${CLAUDE_CODE_USE_BEDROCK-unset}"'
        )

    def sessions(self, got: subprocess.CompletedProcess) -> list[str]:
        return [
            x.removeprefix("SESSION ")
            for x in got.stdout.splitlines()
            if x.startswith("SESSION ")
        ]

    def record(self, sid: str) -> list[str]:
        path = Path(self.state, "sessions", f"{sid}.servers")
        return path.read_text().split() if path.exists() else []

    def test_the_daily_record_holds_the_typed_words_for_the_first_cycle(self) -> None:
        got = self.daily("+github +docs -github", 1)
        self.assertIn("RC=0", got.stdout, got.stderr)
        (first,) = self.sessions(got)
        self.assertEqual(self.record(first), ["docs"])

    def test_a_cycle_relaunch_carries_the_record_and_skips_the_words(self) -> None:
        got = self.daily("+github +docs -github", 2)
        self.assertIn("RC=0", got.stdout, got.stderr)
        first, second = self.sessions(got)
        self.assertNotEqual(first, second)
        # The new id's key holds the previous cycle's record, and the first is
        # left as it was.
        self.assertEqual(self.record(first), ["docs"])
        self.assertEqual(self.record(second), ["docs"])
        calls = [x for x in self.log.read_text().splitlines() if " record " in x]
        self.assertEqual(len(calls), 2, calls)
        self.assertIn(f"--key sessions/{first} ", calls[0])
        self.assertNotIn("--from", calls[0])
        self.assertTrue(calls[0].endswith("-- +github +docs -github"), calls[0])
        self.assertIn(f"--key sessions/{second} ", calls[1])
        self.assertIn(f"--from sessions/{first}", calls[1])
        # The typed words are not applied a second time.
        self.assertTrue(calls[1].endswith(" --"), calls[1])

    def test_a_refused_word_returns_non_zero_and_leaves_no_bedrock_export(
        self,
    ) -> None:
        got = self.daily("+absent", 1)
        self.assertIn("RC=1 BEDROCK=unset", got.stdout, got.stderr)
        self.assertEqual(self.sessions(got), [])
        self.assertIn("no configured MCP server named", got.stderr)

    def test_every_launch_entry_names_its_role(self) -> None:
        text = INIT.read_text()
        for fn, role in (
            ("_dropset_task_start", "task"),
            ("_dropset_task_resume", "task"),
            ("_dropset_chore_start", "chore"),
            ("_dropset_plan_start", "plan"),
            ("_dropset_audit", "audit"),
            ("_dropset_daily_role", '"$verb"'),
        ):
            body = text.split(f"\n{fn}() {{\n", 1)[1].split("\n}\n", 1)[0]
            self.assertIn(f"_dropset_mcp_role={role}", body, fn)


if __name__ == "__main__":
    unittest.main()
