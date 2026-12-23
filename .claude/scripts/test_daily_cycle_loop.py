"""The `schedule` launcher's cycle loop, run for real with the client stubbed.

A cycled planning session leaves `schedule-cycle-pending` and ends its client; the
loop must relaunch in place under a fresh id and the same name, bump the day's
counter, and refuse when a live session already holds the name. Each case runs
the real `schedule` with `_dropset_session` replaced by a recorder.

Run with: ``python3 -m unittest discover -s .claude/scripts``
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from datetime import datetime
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
INIT = REPO / ".claude" / "shell" / "init.zsh"
sys.path.insert(0, str(REPO / ".claude" / "tools"))

import resolve_session as rs  # noqa: E402
from zsh_test_env import (  # noqa: E402
    BASE_CONFIG,
    GUARD_BIN,
    hermetic_env,
    typed_config,
    write_config,
)

# No case may reach a real iTerm tab, whatever it forgets to stub: inherited by
# every zsh this spawns (`iterm_api.DISABLED_ENV`).
os.environ["DROPSET_ITERM_DISABLED"] = "1"

ZSH = shutil.which("zsh")
_NEEDS_ZSH = "the session helpers are zsh; no zsh on this machine"

#: Everything `schedule` touches before the launch, stubbed so a case tests only the
#: loop. The recorder writes the marker for the first `$CYCLES` launches, the
#: way a cycling session's `daily_cycle.py cycle` would before its client exits.
_SCRIPT = """
source "$INIT" 2>/dev/null
_DROPSET_REPO="$REPO" _DROPSET_SUBSTRATE_DIR="$STATE"
_dropset_tier() { print -r -- model; print -r -- anthropic }
_dropset_substrate_enter() { : }
_dropset_aws_login() { : }
_dropset_upkeep() { print -r -- upkeep >> "$STATE/upkeep-calls" }
# A tripwire: the launch tab prints no disk digest (the pass's disk step
# replaced it), so a revived call shows up here.
_dropset_disk_report() { print -r -- disk >> "$STATE/disk-calls" }
# Every case here is a warm day; the pre-launch has its own class below.
_dropset_plan_fresh_day() { return 1 }
if [[ -n "$MIDNIGHT" ]]; then
  # The clock rolls from the 10th to the 11th once the first client exits.
  date() {
    local d=20260910 dd=10
    [[ -f "$STATE/rolled" ]] && d=20260911 dd=11
    case "$1" in
      +%Y%m%d) print -r -- $d ;;
      +%-d) print -r -- $dd ;;
      *) command date "$@" ;;
    esac
  }
fi
_dropset_iterm_role() { print -r -- "role:$1" >> "$STATE/role-calls" }
_dropset_session() {
  print -r -- "$1|$2|$3|$DROPSET_PLAN_DATE|$DROPSET_DAILY_KIND" >> "$CALLS"
  # What a child of the launch sees: exported values only.
  zsh -fc 'print -r -- "${CARGO_BUILD_JOBS-}"' >> "$STATE/knobs"
  # The operator's edit to the dev config since the tab opened.
  [[ -n "$NEXT_CONFIG" ]] && cp "$NEXT_CONFIG" "$DROPSET_DEV_CONFIG"
  local n=$(wc -l < "$CALLS")
  (( n <= CYCLES )) && print -r -- "$1" > "$STATE/$KIND-cycle-pending"
  [[ -n "$MIDNIGHT" ]] && : > "$STATE/rolled"
  return ${CLIENT_RC:-0}
}
$VERB
"""


#: A stub `op` EXECUTABLE — the sign-in gate's probe runs through
#: `run_bounded.py`, which execs `op` from PATH, so a shell function would never
#: be reached. Each call appends `op <subcommand>` to `$STATE/calls`; a read
#: exits `$OP_RC` (default 0), or never returns on its own under `$OP_HANG`.
_OP_BIN = """#!/bin/sh
printf 'op %s\\n' "$1" >> "$STATE/calls"
if [ "$1" = read ] && [ -n "$OP_HANG" ]; then exec sleep 30; fi
[ "$1" = read ] && exit "${OP_RC:-0}"
exit 0
"""


def op_env(root: Path) -> dict[str, str]:
    """Install the `op` stub under `root` and return the env that reaches it."""
    bin_dir = root / "bin"
    bin_dir.mkdir(exist_ok=True)
    stub = bin_dir / "op"
    stub.write_text(_OP_BIN)
    stub.chmod(0o755)
    return {
        # Merged after `hermetic_env`, so it re-adds the `du` guard itself.
        "PATH": os.pathsep.join(
            [str(bin_dir), str(GUARD_BIN), os.path.dirname(sys.executable)]
            + [os.environ["PATH"]]
        ),
    }


#: The dev config every `op` stub case reads: a short read bound.
_OP_CONFIG = {"timeouts.op_read_s": "0.5"}

#: A pair of 1Password coordinates, so a read is pending.
_COORDS = {
    "secrets.onepassword_account_ref": "acct",
    "secrets.linear_api_key_ref": "op://v/i/c",
}

#: The fleet and cargo knobs a launch requires (`_dropset_fleet_knobs`), from the
#: dev config; the job bound is cargo's own, from the environment.
_KNOBS = {
    "fleet.total": "16",
    "fleet.cpu_load_max": "16",
    "cargo_pool.lanes": "1",
}
_JOBS = {"CARGO_BUILD_JOBS": "4"}


@unittest.skipUnless(ZSH, _NEEDS_ZSH)
class CycleLoop(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.state = self.root / "state"
        self.state.mkdir()
        self.calls = self.root / "calls"
        self.calls.touch()
        self.home = self.root / "claude"
        (self.home / "sessions").mkdir(parents=True)
        self.day = datetime.now().strftime("%Y%m%d")
        self.name = f"schedule-{datetime.now().day}"

    def _plan(
        self,
        cycles: int,
        client_rc: int = 0,
        midnight: bool = False,
        verb: str = "schedule",
        knobs: dict[str, str] | None = None,
        jobs: dict[str, str] | None = None,
        next_config: dict[str, str] | None = None,
    ) -> subprocess.CompletedProcess:
        # A suite run from inside a planning session inherits the launcher's
        # DROPSET_PLAN_DATE, which would mask a launcher that stopped passing it;
        # `hermetic_env` drops it with every launcher-set name in the manifest.
        env = hermetic_env(
            self.home,
            "MIDNIGHT",
            "CARGO_BUILD_JOBS",
            config=typed_config(_KNOBS if knobs is None else knobs),
        )
        if midnight:
            env["MIDNIGHT"] = "1"
        # Every knob the relaunch gate needs, unless the case says otherwise:
        # the fleet's from the dev config, the job bound from the tab's shell.
        env |= _JOBS if jobs is None else jobs
        # The dev config as the operator left it once the first client exited.
        if next_config is not None:
            config = {**BASE_CONFIG, **typed_config(next_config)}
            env["NEXT_CONFIG"] = str(write_config(self.root / "next.toml", config))
        env |= {
            "VERB": verb,
            # The kind is the verb's own name for every daily role.
            "KIND": verb,
            "CLIENT_RC": str(client_rc),
            "INIT": str(INIT),
            "REPO": str(REPO),
            "STATE": str(self.state),
            "CALLS": str(self.calls),
            "CYCLES": str(cycles),
        }
        return subprocess.run(
            [ZSH, "-c", _SCRIPT], capture_output=True, text=True, env=env, check=False
        )

    def _launches(self) -> list[list[str]]:
        return [line.split("|") for line in self.calls.read_text().splitlines()]

    def test_no_marker_means_one_launch(self):
        self.assertEqual(self._plan(cycles=0).returncode, 0)
        self.assertEqual(len(self._launches()), 1)
        self.assertFalse((self.state / f"schedule-cycle-{self.day}").exists())

    def test_a_warm_day_scheduler_runs_no_pass(self):
        # The pass is the pre-launch's alone, so no cycle repeats it either.
        self.assertEqual(self._plan(cycles=2).returncode, 0)
        self.assertEqual(len(self._launches()), 3)
        self.assertFalse((self.state / "upkeep-calls").exists())

    def test_a_warm_schedule_prints_no_disk_digest(self):
        # The disk buckets are the pass's items now, never a launch-tab print.
        self.assertEqual(self._plan(cycles=2).returncode, 0)
        self.assertFalse((self.state / "disk-calls").exists())

    def test_analyze_is_a_daily_role_of_its_own(self):
        result = self._plan(cycles=0, verb="analyze")
        self.assertEqual(result.returncode, 0, result.stderr)
        seed = f"dropset-analyze-{self.day}".encode()
        raw = hashlib.md5(seed).hexdigest()  # noqa: S324 - an id, not a secret
        sid = f"{raw[:8]}-{raw[8:12]}-{raw[12:16]}-{raw[16:20]}-{raw[20:]}"
        # DROPSET_DAILY_KIND marks the daily tab for the painter; the cycle hook
        # skips `analyze`.
        self.assertEqual(
            self._launches(),
            [[sid, f"analyze-{datetime.now().day}", "/analyze", self.day, "analyze"]],
        )
        roles = (self.state / "role-calls").read_text().splitlines()
        self.assertEqual(roles, ["role:analyze", "role:"])
        self.assertFalse((self.state / "upkeep-calls").exists())

    def test_a_cycle_relaunches_under_a_fresh_id_and_the_same_name(self):
        result = self._plan(cycles=1)
        self.assertEqual(result.returncode, 0, result.stderr)
        (sid0, name0, prompt0, date0, _), (sid1, name1, prompt1, date1, _) = (
            self._launches()
        )
        # The shell seed and resolve_session's must name the same sessions,
        # or daily_cycle.py cannot find its own transcript or client.
        self.assertEqual(sid0, rs.daily_session_id("schedule", self.day, 0))
        self.assertEqual(sid1, rs.daily_session_id("schedule", self.day, 1))
        self.assertEqual((name0, name1), (self.name, self.name))
        self.assertEqual((prompt0, prompt1), ("/schedule", "/schedule"))
        self.assertEqual((date0, date1), (self.day, self.day))
        counter = self.state / f"schedule-cycle-{self.day}"
        self.assertEqual(counter.read_text().strip(), "1")
        self.assertFalse((self.state / "schedule-cycle-pending").exists())

    def test_a_later_reopen_resumes_the_latest_cycle(self):
        self._plan(cycles=1)
        cycled = self._launches()[-1][0]
        self.calls.write_text("")
        self._plan(cycles=0)
        self.assertEqual(self._launches()[0][0], cycled)

    def test_a_cycle_past_midnight_keeps_the_launch_day(self):
        # Worker addressing must not change: the relaunch stays `schedule-10`,
        # on the 10th's ids, even though the clock now reads the 11th.
        result = self._plan(cycles=1, midnight=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        (sid0, name0, _, date0, _), (sid1, name1, _, date1, _) = self._launches()
        self.assertEqual((name0, name1), ("schedule-10", "schedule-10"))
        self.assertEqual((date0, date1), ("20260910", "20260910"))
        self.assertEqual(sid0, rs.daily_session_id("schedule", "20260910", 0))
        self.assertEqual(sid1, rs.daily_session_id("schedule", "20260910", 1))
        self.assertEqual(
            (self.state / "schedule-cycle-20260910").read_text().strip(), "1"
        )

    def test_a_plain_exit_returns_the_clients_status(self):
        self.assertEqual(self._plan(cycles=0, client_rc=3).returncode, 3)
        self.assertEqual(len(self._launches()), 1)

    def test_a_knob_edited_since_the_shell_opened_reaches_the_relaunch(self):
        # The operator broke the load limit after the tab opened: the first
        # client ran, the relaunch reads the file live and refuses by key.
        knobs = {**_KNOBS, "fleet.cpu_load_max": "high"}
        result = self._plan(cycles=1, next_config=knobs)
        self.assertEqual(result.returncode, 1)
        self.assertIn("fleet.cpu_load_max ('high') is not a", result.stderr)
        self.assertIn("not cycling", result.stderr)
        self.assertEqual(len(self._launches()), 1)

    def test_a_relaunch_exports_the_job_bound_and_no_fleet_knob(self):
        result = self._plan(cycles=1)
        self.assertEqual(result.returncode, 0, result.stderr)
        seen = (self.state / "knobs").read_text().splitlines()
        self.assertEqual(seen, ["4", "4"])

    def test_a_knob_still_missing_refuses_the_relaunch_by_name(self):
        # A shell with no job bound: the relaunch is refused, never started
        # unable to dispatch.
        result = self._plan(cycles=1, jobs={})
        self.assertEqual(result.returncode, 1)
        self.assertIn("cargo_pool.build_jobs is unset", result.stderr)
        self.assertIn("not cycling", result.stderr)
        self.assertEqual(len(self._launches()), 1)

    def test_turning_the_pool_off_in_the_config_lifts_the_cargo_pair(self):
        next_config = {**_KNOBS, "cargo_pool.enabled": "0"}
        result = self._plan(cycles=1, jobs={}, next_config=next_config)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(len(self._launches()), 2)

    def test_a_live_same_name_session_blocks_the_relaunch(self):
        (self.home / "sessions" / "1.json").write_text(
            json.dumps({"pid": os.getpid(), "name": self.name, "sessionId": "x"})
        )
        result = self._plan(cycles=1)
        self.assertEqual(result.returncode, 1)
        self.assertIn("not cycling", result.stderr)
        self.assertEqual(len(self._launches()), 1)

    def test_a_reopen_refuses_while_the_session_has_a_live_client(self):
        # Measured: a second `schedule` resumed the live
        # scheduler by id and forked it into a second client. The scheduler and the analyst both refuse.
        for verb, kind, name in (
            ("schedule", "schedule", self.name),
            ("analyze", "analyze", f"analyze-{datetime.now().day}"),
        ):
            with self.subTest(verb=verb, kind=kind):
                seed = f"dropset-{kind}-{self.day}".encode()
                raw = hashlib.md5(seed).hexdigest()  # noqa: S324 - an id
                sid = f"{raw[:8]}-{raw[8:12]}-{raw[12:16]}-{raw[16:20]}-{raw[20:]}"
                project = self.home / "projects" / "x"
                project.mkdir(parents=True, exist_ok=True)
                # Only this case's session exists.
                for earlier in project.glob("*.jsonl"):
                    earlier.unlink()
                (project / f"{sid}.jsonl").write_text("")
                (self.home / "sessions" / "1.json").write_text(
                    json.dumps({"pid": os.getpid(), "name": name, "sessionId": sid})
                )
                self.calls.write_text("")
                result = self._plan(cycles=0, verb=verb)
                self.assertEqual(result.returncode, 1, result.stderr)
                self.assertIn("already has a live client", result.stderr)
                self.assertEqual(self._launches(), [])

    def test_curate_cycles_on_its_own_counter_without_upkeep(self):
        result = self._plan(cycles=1, verb="curate")
        self.assertEqual(result.returncode, 0, result.stderr)
        launches = self._launches()
        name = f"curate-{datetime.now().day}"
        self.assertEqual(
            launches,
            [
                [
                    rs.daily_session_id("curate", self.day, cycle),
                    name,
                    "/curate",
                    self.day,
                    "curate",
                ]
                for cycle in (0, 1)
            ],
        )
        counter = self.state / f"curate-cycle-{self.day}"
        self.assertEqual(counter.read_text().strip(), "1")
        self.assertFalse((self.state / f"schedule-cycle-{self.day}").exists())
        self.assertFalse((self.state / "curate-cycle-pending").exists())
        # Only the pre-launch runs upkeep; the role is set and cleared.
        self.assertFalse((self.state / "upkeep-calls").exists())
        roles = (self.state / "role-calls").read_text().splitlines()
        self.assertEqual(roles, ["role:curate", "role:"])

    def test_schedule_marks_its_tab_and_its_kind(self):
        self.assertEqual(self._plan(cycles=0).returncode, 0)
        self.assertEqual(self._launches()[0][4], "schedule")
        roles = (self.state / "role-calls").read_text().splitlines()
        self.assertEqual(roles, ["role:plan", "role:"])


#: The real `dev` (or `$VERB`) up to its two exits — the pre-launch's dispatch
#: and the warm day's daily role — with every outward call recorded. `python3`
#: answers the stamp read from `$RAN` and the dispatch with `$DISPATCH_OUT` /
#: `$DISPATCH_RC`.
_PRELAUNCH_SCRIPT = """
source "$INIT" 2>/dev/null
_DROPSET_REPO="$REPO" _DROPSET_SUBSTRATE_DIR="$STATE"
rec() { print -r -- "$*" >> "$STATE/calls" }
_dropset_substrate_unset() { : }
_dropset_aws_login() { rec aws; return ${AWS_RC:-0} }
_dropset_upkeep() { rec upkeep }
_dropset_daily_role() { rec "role $*" }
analyze() { rec "analyze $* [${DROPSET_ANALYZE_SCHEDULER}]"; return ${ANALYZE_RC:-0} }
# `op` is the `_OP_BIN` executable on PATH; the gate's bounded probe reaches
# the real `python3` through `command`, past this stub.
python3() {
  if [[ "$*" == *session_dispatch.py* ]]; then
    rec "dispatch ${@[2,-1]}"
    print -r -- "$DISPATCH_OUT"
    return ${DISPATCH_RC:-0}
  fi
  # A tripwire: the pre-launch prints no disk digest; the pass's step replaced it.
  [[ "$*" == *disk_report.py* ]] && rec disk
  [[ "$*" == *ran-today* ]] && print -r -- "$RAN"
}
${VERB:-dev} $WORD
"""


@unittest.skipUnless(ZSH, _NEEDS_ZSH)
class PreLaunch(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.state = self.root / "state"
        self.state.mkdir()
        self.home = self.root / "claude"
        self.home.mkdir()
        self.day = datetime.now().strftime("%Y%m%d")
        self.marker = self.state / f"plan-prelaunch-{self.day}"

    def _plan(self, word: str = "", config: dict | None = None, **extra: str):
        script = extra.pop("SCRIPT", _PRELAUNCH_SCRIPT)
        env = hermetic_env(
            self.home, config=typed_config({**_OP_CONFIG, **(config or {})})
        )
        env |= {
            "INIT": str(INIT),
            "REPO": str(REPO),
            "STATE": str(self.state),
            "WORD": word,
            "DISPATCH_OUT": "curate (free) -> /dev/a\nanalyze (free) -> /dev/b",
            **op_env(self.root),
            **extra,
        }
        proc = subprocess.run(
            [ZSH, "-c", script],
            capture_output=True,
            text=True,
            env=env,
            check=False,
        )
        path = self.state / "calls"
        calls = path.read_text().splitlines() if path.exists() else []
        return proc, calls

    def test_a_fresh_day_runs_the_pass_then_opens_curator_and_analyst(self):
        proc, calls = self._plan()
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("dev: pre-launch", proc.stderr)
        self.assertEqual(calls, ["aws", "upkeep", "dispatch curate + analyze"])
        self.assertEqual(self.marker.read_text().strip(), "schedule")

    def test_the_pre_launch_names_the_tab_it_waits_on(self):
        proc, _ = self._plan()
        day = datetime.now().strftime("%-d")
        self.assertTrue(
            proc.stdout.rstrip().endswith(
                f"  Waiting on curate-{day}'s state of play; the analyst opens the"
                " scheduler on it."
            ),
            proc.stdout,
        )

    def test_the_dispatch_prints_as_one_headed_handoffs_block(self):
        proc, _ = self._plan(
            DISPATCH_OUT="session-dispatch: secrets handed to curate (A_KEY, B_KEY)\n"
            "curate (free) -> /dev/ttys001\n"
            "session-dispatch: secrets handed to analyze (A_KEY, B_KEY)\n"
            "analyze (free) -> /dev/ttys002\n"
            "clients 2 of 22 (builders 0, free 2)"
        )
        lines = proc.stdout.splitlines()
        head = lines.index("Handoffs")
        self.assertEqual(lines[head - 1], "")
        self.assertEqual(
            lines[head + 1 : head + 4],
            [
                "  Opened curate (ttys001), analyze (ttys002). 2 of 22 clients.",
                "  Secrets handed to curate.",
                "  Secrets handed to analyze.",
            ],
        )
        self.assertTrue(lines[-1].startswith("  Waiting on curate-"), lines)
        # A good hand-off names the tab alone, never its keys or the prefix.
        self.assertNotIn("A_KEY", proc.stdout)
        self.assertNotIn("session-dispatch", proc.stdout)

    def test_a_failed_secrets_hand_off_names_its_keys(self):
        proc, _ = self._plan(
            DISPATCH_OUT="curate (free) -> /dev/a\nanalyze (free) -> /dev/b\n"
            "session-dispatch: secrets hand-off for curate (A_KEY) not taken "
            "within 5s; pipe removed, that tab reads 1Password itself"
        )
        self.assertIn(
            "  Secrets hand-off for curate (A_KEY) not taken within 5s;",
            proc.stdout,
        )

    def test_the_dispatch_lines_fold_into_one_opened_line(self):
        proc, _ = self._plan(
            DISPATCH_OUT="curate (free) -> /dev/ttys001\n"
            "analyze (free) +kick-off -> /dev/ttys002\n"
            "sessions now open: curate-2, analyze-2\n"
            "clients 2 of 16 (builders 0, free 2)"
        )
        self.assertEqual(
            proc.stdout.strip().splitlines()[-2],
            "  Opened curate (ttys001), analyze (ttys002). 2 of 16 clients.",
        )
        self.assertNotIn("sessions now open", proc.stdout)
        self.assertNotIn(" -> ", proc.stdout)

    def test_the_substrate_word_rides_the_marker_to_the_analyst(self):
        # The scheduler opens last, from the analyst's tab, so its verb is
        # recorded for the `analyze` helper rather than dispatched here.
        _, calls = self._plan("anthropic")
        self.assertIn("dispatch curate + analyze", calls)
        self.assertEqual(self.marker.read_text().strip(), "schedule anthropic")

    def test_a_refused_login_stops_before_the_pass_and_leaves_the_day_fresh(self):
        proc, calls = self._plan(AWS_RC="1")
        self.assertEqual(proc.returncode, 1)
        self.assertEqual(calls, ["aws"])
        self.assertFalse(self.marker.exists())

    def test_a_signed_out_1password_refuses_before_the_aws_gate(self):
        # Probed even with the keys in this shell: the tabs it opens read anew.
        proc, calls = self._plan(
            OP_RC="1",
            config={
                "secrets.onepassword_account_ref": "acct",
                "secrets.linear_api_key_ref": "op://v/i/credential",
            },
            DROPSET_LINEAR_API_KEY="held",
        )
        self.assertEqual(proc.returncode, 1)
        self.assertEqual(calls, ["op read"])
        # Its new tabs read every key afresh, so `schedule anthropic` is no way round.
        self.assertIn("run `op signin`.", proc.stderr)
        self.assertNotIn("schedule anthropic", proc.stderr)
        self.assertFalse(self.marker.exists())

    def test_a_readable_1password_goes_on_to_the_aws_gate(self):
        _, calls = self._plan(config=_COORDS)
        self.assertEqual(calls[:3], ["op read", "aws", "upkeep"])

    def _transcript(self, kind: str) -> None:
        sid = rs.daily_session_id(kind, self.day, 0)
        (self.home / "projects" / "x").mkdir(parents=True, exist_ok=True)
        (self.home / "projects" / "x" / f"{sid}.jsonl").write_text("")

    def test_a_pre_launch_that_left_no_session_is_fresh_even_when_stamped(self):
        # The 2026-11-29 shape: the pass stamped the day, the development
        # session's tabs failed, and the next `dev` must be a pre-launch.
        self.marker.write_text("schedule")
        proc, calls = self._plan(RAN='{"ran_today": true}')
        self.assertIn("dev: pre-launch", proc.stderr)
        self.assertIn("dispatch curate + analyze", calls)

    def test_a_pre_launch_that_left_a_session_is_warm(self):
        for kind in ("curate", "analyze"):
            with self.subTest(kind=kind):
                shutil.rmtree(self.home / "projects", ignore_errors=True)
                (self.state / "calls").unlink(missing_ok=True)
                self.marker.write_text("schedule")
                self._transcript(kind)
                _, calls = self._plan()
                self.assertEqual(calls, ["role schedule schedule "])

    def test_a_development_session_role_still_starting_keeps_the_day_warm(self):
        # Its tab waits on a 1Password prompt: no transcript yet, shell alive.
        self.marker.write_text("schedule")
        (self.state / f"analyze-starting-{self.day}").write_text(str(os.getpid()))
        _, calls = self._plan()
        self.assertEqual(calls, ["role schedule schedule "])

    def test_a_starting_mark_whose_shell_is_gone_is_ignored(self):
        # A tab closed outright leaves its mark; a pid no longer running.
        dead = subprocess.Popen(["true"])
        dead.wait()
        self.marker.write_text("schedule")
        (self.state / f"curate-starting-{self.day}").write_text(str(dead.pid))
        proc, _ = self._plan()
        self.assertIn("dev: pre-launch", proc.stderr)

    def test_an_analyst_tab_that_did_not_open_runs_here(self):
        proc, calls = self._plan(DISPATCH_OUT="curate (free) -> /dev/a")
        self.assertEqual(calls[-1], "analyze  []")
        self.assertIn("running it in this tab", proc.stdout)

    def test_with_neither_tab_the_analyst_runs_here_and_brings_the_curator(self):
        # A driver failure lists the tabs it DID open on stderr, indented.
        proc, calls = self._plan(
            DISPATCH_OUT="session-dispatch: iTerm went away\n  analyze",
            DISPATCH_RC="1",
        )
        self.assertEqual(calls[-1], "analyze  []")
        self.assertIn("Neither tab opened (dispatch exit 1)", proc.stdout)
        self.assertIn("it dispatches the curator first", proc.stdout)

    def test_a_partial_batch_counts_the_tabs_the_driver_did_open(self):
        _, calls = self._plan(
            DISPATCH_OUT="session-dispatch: 2 tab(s) were already opened\n"
            "  curate -> /dev/a\n  analyze -> tty unknown",
            DISPATCH_RC="1",
        )
        self.assertEqual(calls[-1], "dispatch curate + analyze")

    def test_a_held_analyst_is_said_never_run_here(self):
        # A hold is the machine gate's refusal; a fallback must not undo it.
        proc, calls = self._plan(
            DISPATCH_OUT="curate (free) -> /dev/a\nheld  analyze (free): load 9.1"
        )
        self.assertEqual(calls[-1], "dispatch curate + analyze")
        self.assertIn("held the analyst", proc.stdout)
        # No analyst runs, so nothing will open the scheduler on the curator.
        self.assertNotIn("Waiting on curate-", proc.stdout)

    def test_a_held_analyst_without_its_curator_names_curate_to_type(self):
        proc, calls = self._plan(DISPATCH_OUT="held  analyze (free): load 9.1")
        self.assertEqual(calls[-1], "dispatch curate + analyze")
        self.assertIn("type `curate` in a new tab", proc.stdout)
        self.assertNotIn("the analyst dispatches it first", proc.stdout)

    def test_with_both_held_nothing_runs_here(self):
        proc, calls = self._plan(
            DISPATCH_OUT="held  curate (free): cap 20\nheld  analyze (free): same"
        )
        self.assertEqual(calls[-1], "dispatch curate + analyze")
        self.assertIn("held the curator", proc.stdout)
        self.assertNotIn("Neither tab opened", proc.stdout)
        self.assertNotIn("Waiting on curate-", proc.stdout)

    def test_an_analyst_without_its_curator_dispatches_it_first(self):
        proc, calls = self._plan(DISPATCH_OUT="analyze (free) -> /dev/b")
        self.assertEqual(calls[-1], "dispatch curate + analyze")
        self.assertIn("the analyst dispatches it first", proc.stdout)

    def test_a_stamped_day_is_warm_and_runs_the_scheduler_here(self):
        proc, calls = self._plan(RAN='{"ran_today": true}')
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(calls, ["role schedule schedule "])
        self.assertNotIn("pre-launch", proc.stderr)

    def test_after_the_pre_launch_a_second_dev_is_warm(self):
        # The pass failed to stamp, but the day's marker stops a second
        # pre-launch once it left a session.
        self.marker.write_text("")
        self._transcript("analyze")
        _, calls = self._plan()
        self.assertEqual(calls, ["role schedule schedule "])

    def test_schedule_on_a_fresh_day_starts_the_scheduler_alone(self):
        # No pass, no tabs: the scheduler by hand, after the one-line notice.
        proc, calls = self._plan(VERB="schedule")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(calls, ["role schedule schedule "])
        self.assertNotIn("pre-launch", proc.stderr)
        self.assertIn(
            "Starting the scheduler by hand; no development session was started"
            " today. Run `dev` for the upkeep pass and the other tabs.",
            proc.stderr,
        )
        self.assertFalse(self.marker.exists())

    def test_schedule_after_the_pass_says_nothing(self):
        for marker, ran in ((True, ""), (False, '{"ran_today": true}')):
            with self.subTest(marker=marker):
                self.marker.unlink(missing_ok=True)
                (self.state / "calls").unlink(missing_ok=True)
                if marker:
                    self.marker.write_text("schedule")
                proc, calls = self._plan(VERB="schedule", RAN=ran)
                self.assertEqual(calls, ["role schedule schedule "])
                self.assertNotIn("by hand", proc.stderr)

    def test_curate_and_analyze_say_the_same_on_a_fresh_day(self):
        script = _PRELAUNCH_SCRIPT.replace(
            "analyze() {", "_dropset_dev_role_run() { rec run $1 }\nanalyze_stub() {"
        )
        for verb, role in (("curate", "curator"), ("analyze", "analyst")):
            with self.subTest(verb=verb):
                (self.state / "calls").unlink(missing_ok=True)
                proc, calls = self._plan(VERB=verb, SCRIPT=script)
                self.assertEqual(calls, [f"run {verb}"])
                self.assertIn(f"Starting the {role} by hand;", proc.stderr)
                self.marker.write_text("schedule")
                (self.state / "calls").unlink()
                proc, calls = self._plan(VERB=verb, SCRIPT=script)
                self.assertEqual(calls, [f"run {verb}"])
                self.assertNotIn("by hand", proc.stderr)
                self.marker.unlink()

    def test_a_hand_schedule_then_dev_is_a_pre_launch(self):
        # The notice names `dev` for the pass and the tabs: a scheduler
        # started by hand, with no pass behind it, must not make `dev` warm.
        self._transcript("schedule")
        proc, calls = self._plan()
        self.assertIn("dev: pre-launch", proc.stderr)
        self.assertEqual(calls, ["aws", "upkeep", "dispatch curate + analyze"])

    def test_a_scheduler_session_after_the_pass_keeps_the_day_warm(self):
        # A pre-launch that left a scheduler, or a stamped day: `dev` reopens.
        for marker, ran in ((True, ""), (False, '{"ran_today": true}')):
            with self.subTest(marker=marker):
                self.marker.unlink(missing_ok=True)
                (self.state / "calls").unlink(missing_ok=True)
                if marker:
                    self.marker.write_text("schedule")
                self._transcript("schedule")
                _, calls = self._plan(RAN=ran)
                self.assertEqual(calls, ["role schedule schedule "])


#: The real `analyze` up to its client, which records the scheduler verb the
#: session would dispatch on the curator's `state of play written`.
_ANALYZE_SCRIPT = """
source "$INIT" 2>/dev/null
_DROPSET_REPO="$REPO" _DROPSET_SUBSTRATE_DIR="$STATE"
_dropset_tier() { print -r -- model; print -r -- anthropic }
_dropset_substrate_enter() { : }
_dropset_iterm_role() { : }
_dropset_session() { print -r -- "$2|$DROPSET_ANALYZE_SCHEDULER" >> "$STATE/calls" }
analyze
"""


@unittest.skipUnless(ZSH, _NEEDS_ZSH)
class AnalyzeHelper(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.state = Path(tmp.name) / "state"
        self.state.mkdir()
        self.home = Path(tmp.name) / "claude"
        self.home.mkdir()
        day = datetime.now().strftime("%Y%m%d")
        self.marker = self.state / f"plan-prelaunch-{day}"

    def _scheduler(self, **extra: str) -> str:
        env = hermetic_env(self.home)
        env |= {"INIT": str(INIT), "REPO": str(REPO), "STATE": str(self.state)}
        env |= extra
        proc = subprocess.run(
            [ZSH, "-c", _ANALYZE_SCRIPT],
            capture_output=True,
            text=True,
            env=env,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        (call,) = (self.state / "calls").read_text().splitlines()
        return call.split("|", 1)[1]

    def test_the_pre_launch_marker_names_the_scheduler_verb(self):
        self.marker.write_text("schedule anthropic\n")
        self.assertEqual(self._scheduler(), "schedule anthropic")

    def test_a_marker_from_before_the_rename_names_the_new_verb(self):
        # A pre-launch from before the rename ran the old code; `plan` launches nothing now.
        self.marker.write_text("plan anthropic\n")
        self.assertEqual(self._scheduler(), "schedule anthropic")
        (self.state / "calls").unlink()
        self.marker.write_text("plan\n")
        self.assertEqual(self._scheduler(), "schedule")

    def test_a_callers_verb_wins_over_the_marker(self):
        self.marker.write_text("schedule anthropic\n")
        self.assertEqual(
            self._scheduler(DROPSET_ANALYZE_SCHEDULER="schedule bedrock"),
            "schedule bedrock",
        )

    def test_no_marker_or_an_empty_one_defaults_to_schedule(self):
        self.assertEqual(self._scheduler(), "schedule")
        (self.state / "calls").unlink()
        # A pre-launch from before the marker carried the verb wrote it empty.
        self.marker.write_text("")
        self.assertEqual(self._scheduler(), "schedule")


#: The real daily-role verbs up to their client, `op` stubbed (`_OP_BIN`): the sign-in
#: gate must refuse before anything of the launch exists, and a client that
#: exits having recorded no successful reply (`$TRANSCRIPT` written into the
#: session's transcript) must leave it set aside.
_GATE_SCRIPT = """
source "$INIT" 2>/dev/null
_DROPSET_REPO="$REPO" _DROPSET_SUBSTRATE_DIR="$STATE"
rec() { print -r -- "$*" >> "$STATE/calls" }
_dropset_tier() { print -r -- model; print -r -- anthropic }
_dropset_substrate_enter() { rec enter }
_dropset_iterm_role() { : }
_dropset_live_guard() { : }
# The real AWS gate reads this machine's credentials, so `schedule` would pass here
# and refuse on a runner with an `aws` but no login.
_dropset_aws_login() { : }
# A tripwire in the call log: the pre-launch prints no disk digest any more.
_dropset_disk_report() { print -r -- disk >> "$STATE/calls" }
# A warm day, so `schedule` reaches its daily role; the pre-launch has its own class.
_dropset_plan_fresh_day() { return 1 }
_dropset_session() {
  rec "session $2"
  local -a marks=("$STATE"/*-starting-*(N:t))
  rec "starting ${marks[*]%%-starting-*}"
  mkdir -p "$CLAUDE_CONFIG_DIR/projects/x"
  [[ -n "$TRANSCRIPT" ]] && print -r -- "$TRANSCRIPT" > "$CLAUDE_CONFIG_DIR/projects/x/$1.jsonl"
  return 0
}
$VERB $WORD
"""

_OK_TURN = '{"type":"assistant","message":{"content":[]}}'
_ERROR_TURN = '{"type":"assistant","isApiErrorMessage":true,"message":{}}'


@unittest.skipUnless(ZSH, _NEEDS_ZSH)
class SignInGate(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.state = Path(tmp.name) / "state"
        self.state.mkdir()
        self.home = Path(tmp.name) / "claude"
        self.home.mkdir()

    def _run(self, verb: str, word: str = "", config=None, **extra: str):
        config = typed_config({**_KNOBS, **_OP_CONFIG, **(config or {})})
        env = hermetic_env(self.home, config=config)
        env |= {
            "INIT": str(INIT),
            "REPO": str(REPO),
            "STATE": str(self.state),
            "VERB": verb,
            "WORD": word,
            **op_env(self.state.parent),
            **extra,
        }
        proc = subprocess.run(
            [ZSH, "-c", _GATE_SCRIPT],
            capture_output=True,
            text=True,
            env=env,
            check=False,
        )
        path = self.state / "calls"
        return proc, path.read_text().splitlines() if path.exists() else []

    def test_each_daily_role_refuses_on_a_failed_read_before_it_starts(self):
        for verb in ("curate", "analyze", "schedule"):
            with self.subTest(verb=verb):
                (self.state / "calls").unlink(missing_ok=True)
                proc, calls = self._run(verb, OP_RC="1", config=_COORDS)
                self.assertEqual(proc.returncode, 1)
                self.assertEqual(calls, ["op read"])
                self.assertIn("run `op signin`", proc.stderr)
                self.assertEqual(list(self.home.glob("projects/*/*.jsonl")), [])

    def test_a_probe_that_never_answers_refuses_within_the_bound(self):
        # The refusal names the secret whose reference the probe read.
        for ref, name in (
            ("secrets.linear_api_key_ref", "DROPSET_LINEAR_API_KEY"),
            ("secrets.github_mcp_pat_ref", "DROPSET_GITHUB_MCP_PAT"),
            ("secrets.bedrock_api_key_ref", "AWS_BEARER_TOKEN_BEDROCK"),
        ):
            with self.subTest(ref=ref):
                (self.state / "calls").unlink(missing_ok=True)
                start = time.monotonic()
                proc, calls = self._run(
                    "curate",
                    OP_HANG="1",
                    config={
                        "secrets.onepassword_account_ref": "acct",
                        ref: "op://v/i/c",
                    },
                )
                self.assertLess(time.monotonic() - start, 10)
                self.assertEqual(proc.returncode, 1)
                # Killed at the bound, the CLI signed out, nothing launched.
                self.assertEqual(calls, ["op read", "op signout"])
                self.assertIn(
                    f"the 1Password read of {name} timed out after 0.5s", proc.stderr
                )
                self.assertIn("approval prompt was not answered", proc.stderr)
                self.assertIn("NOT launching", proc.stderr)
                self.assertNotIn("run `op signin`", proc.stderr)
                self.assertEqual(list(self.home.glob("projects/*/*.jsonl")), [])

    def test_anthropic_is_offered_only_when_the_bedrock_token_is_the_read_left(self):
        # The Linear key is still to read, so `anthropic` would refuse too.
        proc, _ = self._run("curate", OP_RC="1", config=_COORDS)
        self.assertNotIn("curate anthropic", proc.stderr)
        coords = {"secrets.bedrock_api_key_ref": "op://v/b/c", **_COORDS}
        proc, _ = self._run(
            "curate", OP_RC="1", DROPSET_LINEAR_API_KEY="held", config=coords
        )
        self.assertIn("launch `curate anthropic` instead", proc.stderr)

    def test_a_development_session_role_holds_its_starting_mark_while_it_runs(self):
        for verb in ("curate", "analyze"):
            with self.subTest(verb=verb):
                (self.state / "calls").unlink(missing_ok=True)
                _, calls = self._run(verb)
                self.assertIn(f"starting {verb}", calls)
                self.assertEqual(list(self.state.glob("*-starting-*")), [])
        # The scheduler is no tab the pre-launch opens, and a refusal clears the mark too.
        (self.state / "calls").unlink()
        _, calls = self._run("schedule")
        self.assertIn("starting ", calls)
        self._run("curate", OP_RC="1", config=_COORDS)
        self.assertEqual(list(self.state.glob("*-starting-*")), [])

    def test_no_pending_read_means_no_probe(self):
        _, calls = self._run("curate", DROPSET_LINEAR_API_KEY="held", config=_COORDS)
        self.assertEqual(calls[0], "enter")

    def test_anthropic_does_not_wait_on_the_bedrock_token(self):
        coords = {
            "secrets.onepassword_account_ref": "acct",
            "secrets.bedrock_api_key_ref": "op://v/b/c",
        }
        _, calls = self._run("curate", "anthropic", OP_RC="1", config=coords)
        self.assertEqual(calls[0], "enter")
        # `analyze` defaults to the subscription, so only its bedrock word reads.
        _, calls = self._run("analyze", OP_RC="1", config=coords)
        self.assertEqual(calls[0], "enter")
        _, calls = self._run("analyze", "bedrock", OP_RC="1", config=coords)
        self.assertEqual(calls[-1], "op read")

    def test_a_launch_with_no_successful_reply_is_set_aside(self):
        for verb, transcript in (("curate", _ERROR_TURN), ("analyze", "{}")):
            with self.subTest(verb=verb):
                proc, _ = self._run(verb, TRANSCRIPT=transcript)
                self.assertEqual(list(self.home.glob("projects/*/*.jsonl")), [])
                self.assertEqual(len(list(self.home.glob("projects/*/*.stray"))), 1)
                self.assertIn("starts it afresh", proc.stderr)
                for f in self.home.glob("projects/*/*.stray"):
                    f.unlink()

    def test_a_session_with_a_successful_reply_is_kept(self):
        transcript = f"{_ERROR_TURN}\n{_OK_TURN}"
        self._run("curate", TRANSCRIPT=transcript)
        self.assertEqual(len(list(self.home.glob("projects/*/*.jsonl"))), 1)
        self.assertEqual(list(self.home.glob("projects/*/*.stray")), [])


#: The real `_dropset_upkeep`, with `python3` and the secrets fetch stubbed: the
#: helper must return 0 whatever the pass does, and skip it on the off switch.
#: A plain assignment in the tab's shell must never reach the pass.
_UPKEEP_SCRIPT = """
source "$INIT" 2>/dev/null
_DROPSET_REPO="$REPO"
_dropset_secrets() { : }
[[ -n "$NOTES" ]] && _dropset_prelaunch_notes() { print -r -- "$NOTES" }
python3() {
  print -r -- "$*" >> "$CALLS"
  print -r -- "SEEN=$(printenv DROPSET_PROBE_KNOB)" >> "$CALLS"
  # A Ctrl-C reaches the whole foreground group; signal the shell as a tty would.
  [[ -n "$INTERRUPT" ]] && { kill -INT $$; return 130 }
  return ${PASS_RC:-0}
}
DROPSET_PROBE_KNOB=plain
_dropset_upkeep
print -r -- "AFTER=$(printenv DROPSET_PROBE_KNOB)" >> "$CALLS"
"""


@unittest.skipUnless(ZSH, _NEEDS_ZSH)
class UpkeepHelper(unittest.TestCase):
    def _upkeep(
        self, config=None, **extra: str
    ) -> tuple[subprocess.CompletedProcess, str]:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        calls = Path(tmp.name) / "calls"
        calls.touch()
        env = hermetic_env(
            Path(tmp.name) / "claude-home", config=typed_config(config or {})
        )
        env |= {"INIT": str(INIT), "REPO": str(REPO), "CALLS": str(calls), **extra}
        proc = subprocess.run(
            [ZSH, "-c", _UPKEEP_SCRIPT],
            capture_output=True,
            text=True,
            env=env,
            check=False,
        )
        return proc, calls.read_text()

    def test_runs_the_pass_with_the_stamp_gate(self):
        proc, calls = self._upkeep()
        self.assertEqual(proc.returncode, 0)
        self.assertIn("upkeep.py run --if-stale", calls)

    def test_each_pre_launch_line_rides_to_the_pass_as_a_note(self):
        # The one place a pre-launch check adds its line, above the report.
        _, calls = self._upkeep(NOTES="disk: 61% used")
        self.assertIn("upkeep.py run --if-stale --note=disk: 61% used", calls)
        _, calls = self._upkeep()
        self.assertNotIn("--note", calls)

    def test_nothing_is_handed_to_the_pass(self):
        # The config step reads the dev config itself; the shell exports
        # nothing to it, so a plain assignment stays the shell's.
        _, calls = self._upkeep()
        self.assertIn("SEEN=", calls.splitlines())
        self.assertIn("AFTER=", calls.splitlines())

    def test_a_failed_pass_warns_and_still_returns_zero(self):
        proc, _ = self._upkeep(PASS_RC="3")
        self.assertEqual(proc.returncode, 0)
        self.assertIn("failed (exit 3)", proc.stderr)

    def test_ctrl_c_skips_the_pass_and_still_returns_zero(self):
        proc, _ = self._upkeep(INTERRUPT="1")
        self.assertEqual(proc.returncode, 0)
        self.assertIn("upkeep interrupted", proc.stderr)
        self.assertNotIn("failed", proc.stderr)


if __name__ == "__main__":
    unittest.main()
