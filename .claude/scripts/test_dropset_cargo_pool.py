#!/usr/bin/env python3
# cspell:word getaffinity
"""`_dropset_cargo_pool` — the build-dir lane and job bound the init exports.

Each case sources the real init in a fresh zsh, changes directory the way a
shell does, and reads the two variables back, so what is under test is what an
operator's shell actually carries. Two cases are load-bearing: the off switch
(`[cargo_pool] enabled = false` must leave both unset, or the documented switch does not
restore today's behavior) and the scope (outside a dropset checkout both must be
unset, because in another Anchor repo a pooled target dir re-keys its program).
"""

from __future__ import annotations

import os
import pty
import shutil
import subprocess
import tempfile
import unittest
import uuid
from pathlib import Path

from zsh_test_env import hermetic_env

INIT = Path(__file__).resolve().parents[1] / "shell" / "init.zsh"

#: The checkout the init treats as the repo: sourcing this copy makes its own
#: root `_DROPSET_REPO`, so "inside" is any directory under it.
REPO = INIT.parents[2]

ZSH = shutil.which("zsh")

# Same guard and reason as the sibling shell suites: the helpers are zsh and the
# Linux CI runner ships none unless the workflow installs it.
_NEEDS_ZSH = "the session helpers are zsh; no zsh on this machine"

#: Cleared from the inherited environment on top of `hermetic_env`'s families,
#: so a case tests the helper rather than the operator's own shell, which
#: exports all of them.
_SUITE_OWNED_ENV = (
    "CARGO_BUILD_BUILD_DIR",
    "CARGO_BUILD_JOBS",
    "CARGO_HOME",
    "CARGO_TARGET_DIR",
    "CLIPPY_CONF_DIR",
    "RUSTC_WORKSPACE_WRAPPER",
)

#: The per-checkout key, relative to a checkout root.
WRAPPER = Path(".claude") / "shell" / "rustc-workspace-wrapper"

_KEYS = ("RUSTC_WORKSPACE_WRAPPER", "CLIPPY_CONF_DIR")

_UNSET = "<unset>"

#: The dev config's off switch.
_OFF = {"cargo_pool.enabled": False}


@unittest.skipUnless(ZSH, _NEEDS_ZSH)
class CargoPoolHarness(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.outside = self._tmp.name

    def _pool(
        self,
        *dirs,
        env=None,
        config=None,
        resource=False,
        pin="",
        init=INIT,
        names=("CARGO_BUILD_BUILD_DIR", "CARGO_BUILD_JOBS"),
    ):
        """Source `init` in `dirs[0]`, `cd` through the rest, and return the
        `names` variables as the last directory sees them.
        `resource` sources it a second time first, as `_dropset_reload_init` does;
        `pin` runs before the hops, the way an operator pins a value by hand."""
        start, *rest = dirs
        source = 'source "%s" 2>/dev/null; ' % init
        hops = "".join('cd "%s"; ' % d for d in rest)
        script = 'cd "%s"; %s%s%s%s' % (
            start,
            source,
            source if resource else "",
            pin,
            hops,
        )
        script += "; ".join('print -r -- "${%s-%s}"' % (n, _UNSET) for n in names)
        child_env = hermetic_env(
            Path(self.outside) / "claude-home",
            *_SUITE_OWNED_ENV,
            env=env,
            config=config,
        )
        result = subprocess.run(
            [ZSH, "-c", script],
            capture_output=True,
            text=True,
            check=True,
            env=child_env,
        )
        return tuple(result.stdout.splitlines())


class TheSwitchOffLeavesBothUnset(CargoPoolHarness):
    def test_switch_off_exports_neither_variable(self):
        self.assertEqual(self._pool(REPO, config=_OFF), (_UNSET, _UNSET))


class OnlyADropsetCheckoutPools(CargoPoolHarness):
    def test_another_repo_gets_neither_variable(self):
        self.assertEqual(self._pool(self.outside), (_UNSET, _UNSET))

    def test_a_subdirectory_of_the_checkout_pools(self):
        target, _ = self._pool(REPO / "tui", env={"CARGO_HOME": "/opt/cargo"})
        self.assertEqual(target, "/opt/cargo/target/dropset")

    def test_cd_into_the_checkout_pools(self):
        target, _ = self._pool(self.outside, REPO, env={"CARGO_HOME": "/opt/cargo"})
        self.assertEqual(target, "/opt/cargo/target/dropset")

    def test_leaving_the_checkout_unsets_both(self):
        self.assertEqual(self._pool(REPO, self.outside), (_UNSET, _UNSET))

    def test_a_reload_still_unsets_on_leaving(self):
        self.assertEqual(
            self._pool(REPO, self.outside, resource=True), (_UNSET, _UNSET)
        )


class TheDefaultPools(CargoPoolHarness):
    def test_the_directory_sits_under_cargo_home(self):
        target, _ = self._pool(REPO, env={"CARGO_HOME": "/opt/cargo"})
        self.assertEqual(target, "/opt/cargo/target/dropset")

    def test_an_unset_cargo_home_means_the_default_one(self):
        target, _ = self._pool(REPO, env={"HOME": "/home/user"})
        self.assertEqual(target, "/home/user/.cargo/target/dropset")

    def test_an_unset_key_exports_no_job_bound(self):
        # The launch gate names the missing key; the hook guesses nothing.
        _, jobs = self._pool(REPO)
        self.assertEqual(jobs, _UNSET)

    def test_the_key_is_exported_as_the_job_bound(self):
        _, jobs = self._pool(REPO, config={"cargo_pool.build_jobs": 6})
        self.assertEqual(jobs, "6")

    def test_a_malformed_key_exports_no_job_bound(self):
        for bad in ("0", "2.5", "many"):
            with self.subTest(bad=bad):
                _, jobs = self._pool(REPO, config={"cargo_pool.build_jobs": bad})
                self.assertEqual(jobs, _UNSET)

    def test_a_shell_outside_any_checkout_exports_no_bound(self):
        _, jobs = self._pool(self.outside, config={"cargo_pool.build_jobs": 6})
        self.assertEqual(jobs, _UNSET)

    def test_leaving_the_checkout_unsets_the_hooks_bound(self):
        _, jobs = self._pool(REPO, self.outside, config={"cargo_pool.build_jobs": 6})
        self.assertEqual(jobs, _UNSET)

    def test_a_hand_pin_of_the_job_bound_survives_the_key(self):
        _, jobs = self._pool(
            REPO,
            pin="export CARGO_BUILD_JOBS=8; _dropset_cargo_pool; ",
            config={"cargo_pool.build_jobs": 6},
        )
        self.assertEqual(jobs, "8")

    def test_a_hand_pin_of_the_job_bound_survives(self):
        _, jobs = self._pool(
            REPO, pin="export CARGO_BUILD_JOBS=8; _dropset_cargo_pool; "
        )
        self.assertEqual(jobs, "8")


class AnExportedValueWins(CargoPoolHarness):
    PINNED = {"CARGO_BUILD_BUILD_DIR": "/scratch/t", "CARGO_BUILD_JOBS": "3"}

    def test_an_operator_pinned_value_is_not_overwritten(self):
        self.assertEqual(self._pool(REPO, env=self.PINNED), ("/scratch/t", "3"))

    def test_a_pinned_value_survives_leaving_the_checkout(self):
        self.assertEqual(
            self._pool(REPO, self.outside, env=self.PINNED), ("/scratch/t", "3")
        )

    def test_a_pin_made_after_the_export_survives_leaving(self):
        pin = "export CARGO_BUILD_BUILD_DIR=/scratch/t; "
        target, jobs = self._pool(REPO, self.outside, pin=pin)
        self.assertEqual((target, jobs), ("/scratch/t", _UNSET))


class EachCheckoutGetsItsOwnKeys(CargoPoolHarness):
    """The per-checkout keys, against a fake base repo with two worktrees: one
    carrying the wrapper, one whose branch predates it. `:A` resolves the temp
    directory through any symlink, so expectations use the resolved path."""

    def setUp(self):
        super().setUp()
        self.base = Path(self.outside).resolve() / "repo"
        self.init = self.base / ".claude" / "shell" / "init.zsh"
        self.init.parent.mkdir(parents=True)
        shutil.copy(INIT, self.init)
        (self.base / ".claude" / "tools").symlink_to(REPO / ".claude" / "tools")
        self.worktree = self.base / ".claude" / "worktrees" / "7"
        self.stale = self.base / ".claude" / "worktrees" / "6"
        for checkout in (self.base, self.worktree):
            wrapper = checkout / WRAPPER
            wrapper.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy(REPO / WRAPPER, wrapper)
        (self.worktree / "tui").mkdir()
        self.stale.mkdir(parents=True)

    def _keys(self, *dirs, **kwargs):
        return self._pool(*dirs, init=self.init, names=_KEYS, **kwargs)

    def test_the_base_repo_keys_on_itself(self):
        self.assertEqual(
            self._keys(self.base), (str(self.base / WRAPPER), str(self.base))
        )

    def test_a_worktree_subdirectory_keys_on_the_worktree(self):
        self.assertEqual(
            self._keys(self.worktree / "tui"),
            (str(self.worktree / WRAPPER), str(self.worktree)),
        )

    def test_the_keys_follow_a_cd_between_checkouts(self):
        self.assertEqual(
            self._keys(self.base, self.worktree),
            (str(self.worktree / WRAPPER), str(self.worktree)),
        )

    def test_a_branch_without_the_wrapper_gets_no_keys(self):
        self.assertEqual(self._keys(self.worktree, self.stale), (_UNSET, _UNSET))

    def test_leaving_the_checkout_unsets_the_keys(self):
        self.assertEqual(self._keys(self.worktree, self.outside), (_UNSET, _UNSET))

    def test_the_switch_off_exports_no_keys(self):
        self.assertEqual(self._keys(self.worktree, config=_OFF), (_UNSET, _UNSET))

    def test_a_pinned_key_survives_a_cd_between_checkouts(self):
        pinned = {"CLIPPY_CONF_DIR": "/scratch/c"}
        _, conf = self._keys(self.base, self.worktree, env=pinned)
        self.assertEqual(conf, "/scratch/c")

    def _inherited(self, checkout):
        """The keys a child shell inherits from one keyed on `checkout`: the
        exports arrive, the ownership map does not."""
        return {
            "RUSTC_WORKSPACE_WRAPPER": str(checkout / WRAPPER),
            "CLIPPY_CONF_DIR": str(checkout),
        }

    def test_an_inherited_key_still_follows_a_cd(self):
        self.assertEqual(
            self._keys(self.worktree, self.base, env=self._inherited(self.worktree)),
            (str(self.base / WRAPPER), str(self.base)),
        )

    def test_an_inherited_key_is_unset_on_leaving(self):
        self.assertEqual(
            self._keys(self.outside, env=self._inherited(self.worktree)),
            (_UNSET, _UNSET),
        )

    def test_an_inherited_key_is_dropped_on_a_stale_branch(self):
        self.assertEqual(
            self._keys(self.stale, env=self._inherited(self.worktree)),
            (_UNSET, _UNSET),
        )

    def test_a_pin_of_another_shape_is_not_mistaken_for_a_key(self):
        pinned = {
            "RUSTC_WORKSPACE_WRAPPER": str(self.worktree / "other-wrapper"),
            "CLIPPY_CONF_DIR": str(self.worktree / "tui"),
        }
        self.assertEqual(
            self._keys(self.base, self.outside, env=pinned),
            (pinned["RUSTC_WORKSPACE_WRAPPER"], pinned["CLIPPY_CONF_DIR"]),
        )

    def test_the_wrapper_passes_its_command_through(self):
        out = subprocess.run(
            [str(REPO / WRAPPER), "printf", "%s|", "a b", "c"],
            capture_output=True,
            text=True,
            check=True,
        ).stdout
        self.assertEqual(out, "a b|c|")


class EachWorktreeGetsItsLane(CargoPoolHarness):
    """The lanes, against a fake base repo: a worktree builds in lane <its
    issue number> modulo `cargo_pool.lanes` (2 here, as the dev config sets
    it; unset is the single pool), the base repo and a worded tag in lane 0,
    which is the original `dropset` directory."""

    POOL = "/opt/cargo/target/dropset"

    def setUp(self):
        super().setUp()
        self.base = Path(self.outside).resolve() / "repo"
        self.init = self.base / ".claude" / "shell" / "init.zsh"
        self.init.parent.mkdir(parents=True)
        shutil.copy(INIT, self.init)
        (self.base / ".claude" / "tools").symlink_to(REPO / ".claude" / "tools")
        for checkout in (self.base, *map(self._wt, ("2260", "2261", "eng-2263"))):
            wrapper = checkout / WRAPPER
            wrapper.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy(REPO / WRAPPER, wrapper)
        self._wt("scratch").mkdir()
        self._wt("fix3").mkdir()

    def _wt(self, tag):
        return self.base / ".claude" / "worktrees" / tag

    def _lane(self, n):
        return f"{self.POOL}-{n}" if n else self.POOL

    def _target(self, *dirs, lanes="2", **kwargs):
        env = {"CARGO_HOME": "/opt/cargo", **kwargs.pop("env", {})}
        config = {"cargo_pool.lanes": lanes, **kwargs.pop("config", {})}
        (target,) = self._pool(
            *dirs,
            init=self.init,
            names=("CARGO_BUILD_BUILD_DIR",),
            env=env,
            config=config,
            **kwargs,
        )
        return target

    def test_the_base_repo_is_lane_zero(self):
        self.assertEqual(self._target(self.base), self._lane(0))

    def test_a_worktree_takes_its_number_modulo_the_lane_count(self):
        self.assertEqual(self._target(self._wt("2260")), self._lane(0))
        self.assertEqual(self._target(self._wt("2261")), self._lane(1))

    def test_an_unset_lane_count_is_the_single_pool(self):
        # Required from the dev config, so no repo default of 2 applies.
        self.assertEqual(self._target(self._wt("2261"), lanes=None), self._lane(0))

    def test_one_lane_is_the_single_pool(self):
        self.assertEqual(self._target(self._wt("2261"), lanes="1"), self._lane(0))

    def test_a_malformed_lane_count_is_the_single_pool(self):
        for bad in ("0", "two", "-3"):
            with self.subTest(bad=bad):
                self.assertEqual(
                    self._target(self._wt("2261"), lanes=bad), self._lane(0)
                )

    def test_a_prefixed_tag_keys_on_its_number_a_worded_one_on_lane_zero(self):
        self.assertEqual(self._target(self._wt("eng-2263"), lanes="3"), self._lane(1))
        self.assertEqual(self._target(self._wt("scratch"), lanes="3"), self._lane(0))
        self.assertEqual(self._target(self._wt("fix3"), lanes="3"), self._lane(0))

    def test_the_switch_off_unsets_an_inherited_lane_inside_a_worktree(self):
        env = {"CARGO_BUILD_BUILD_DIR": self._lane(1)}
        self.assertEqual(self._target(self._wt("2261"), env=env, config=_OFF), _UNSET)

    def test_a_near_miss_under_the_pool_root_is_a_hand_pin(self):
        for pin in (f"{self.POOL}-foo", f"{self.POOL}x"):
            with self.subTest(pin=pin):
                env = {"CARGO_BUILD_BUILD_DIR": pin}
                self.assertEqual(self._target(self._wt("2261"), env=env), pin)

    def test_the_lane_follows_a_cd_between_checkouts(self):
        self.assertEqual(self._target(self._wt("2261"), self.base), self._lane(0))

    def test_an_inherited_lane_is_recomputed(self):
        env = {"CARGO_BUILD_BUILD_DIR": self._lane(0)}
        self.assertEqual(self._target(self._wt("2261"), env=env), self._lane(1))

    def test_an_inherited_lane_is_unset_on_leaving(self):
        env = {"CARGO_BUILD_BUILD_DIR": self._lane(1)}
        self.assertEqual(self._target(self.outside, env=env), _UNSET)

    def _dirs(self, *dirs, **kwargs):
        """The (build dir, target dir) pair `dirs[-1]` sees, on 2 lanes."""
        env = {"CARGO_HOME": "/opt/cargo", **kwargs.pop("env", {})}
        config = {"cargo_pool.lanes": 2, **kwargs.pop("config", {})}
        return self._pool(
            *dirs,
            init=self.init,
            names=("CARGO_BUILD_BUILD_DIR", "CARGO_TARGET_DIR"),
            env=env,
            config=config,
            **kwargs,
        )

    def test_the_lane_is_the_build_dir_and_no_target_dir_is_exported(self):
        # Final artifacts then land in the checkout's own target/, so a test's
        # `CARGO_BIN_EXE_<name>` names this checkout's binary, not a sibling's.
        self.assertEqual(self._dirs(self._wt("2261")), (self._lane(1), _UNSET))

    def test_a_pre_split_lane_target_dir_is_unset(self):
        # A shell that predates the split inherits the lane as its target dir.
        for env in (
            {"CARGO_TARGET_DIR": self._lane(1)},
            {"CARGO_TARGET_DIR": self._lane(0)},
        ):
            with self.subTest(env=env):
                self.assertEqual(
                    self._dirs(self._wt("2261"), env=env), (self._lane(1), _UNSET)
                )

    def test_a_pre_split_lane_target_dir_is_unset_on_leaving(self):
        env = {"CARGO_TARGET_DIR": self._lane(1)}
        for config in ({}, _OFF):
            with self.subTest(config=config):
                self.assertEqual(
                    self._dirs(self.outside, env=env, config=config), (_UNSET, _UNSET)
                )

    def test_a_reload_unsets_the_old_hook_s_owned_target_dir(self):
        old = (
            "_DROPSET_CARGO_POOL_OWNED[CARGO_TARGET_DIR]=%s; "
            "export CARGO_TARGET_DIR=%s; _dropset_cargo_pool; "
        ) % (self._lane(1), self._lane(1))
        self.assertEqual(self._dirs(self._wt("2261"), pin=old), (self._lane(1), _UNSET))

    def test_a_hand_pinned_target_dir_survives_beside_the_lane(self):
        env = {"CARGO_TARGET_DIR": "/scratch/t"}
        self.assertEqual(
            self._dirs(self._wt("2261"), self.outside, env=env), (_UNSET, "/scratch/t")
        )
        self.assertEqual(
            self._dirs(self._wt("2261"), env=env), (self._lane(1), "/scratch/t")
        )

    def test_a_named_directory_is_evaluated_instead_of_the_cwd(self):
        """The launcher's form: from the base checkout, for the worktree it
        is about to start."""
        wt = self._wt("2261")
        pin = '_dropset_cargo_pool "%s"; ' % wt
        self.assertEqual(
            self._pool(
                self.base,
                init=self.init,
                pin=pin,
                env={"CARGO_HOME": "/opt/cargo"},
                config={"cargo_pool.lanes": 2},
                names=("CARGO_BUILD_BUILD_DIR", "RUSTC_WORKSPACE_WRAPPER"),
            ),
            (self._lane(1), str(wt / WRAPPER)),
        )

    def test_a_new_session_inherits_its_worktree_s_pool_and_the_tab_reverts(self):
        """`_dropset_session` launches from the base checkout; a stub `claude`
        prints the pool it inherited and fails, then the session's status and
        the tab's own pool are read back."""
        probe = 'print -r -- "$CARGO_BUILD_BUILD_DIR"; print -r -- "$RUSTC_WORKSPACE_WRAPPER"'
        stubs = "".join(
            "%s() { :; }; " % fn
            for fn in (
                "_dropset_secrets",
                "_dropset_session_mark",
                "_dropset_worktree_ensure",
                "_dropset_exit_estimate",
                "_dropset_op_signout",
            )
        )
        stubs += "_dropset_mcp_args() { reply=(); }; "
        pin = (
            stubs
            + '_dropset_base() { cd "$_DROPSET_REPO"; }; '
            + "claude() { %s; return 5; }; " % probe
            + "_dropset_session sid name '' model 2261; print -r -- $?; "
        )
        wt = self._wt("2261")
        self.assertEqual(
            self._pool(
                self.base,
                init=self.init,
                pin=pin,
                env={
                    "CARGO_HOME": "/opt/cargo",
                    "HOME": self.outside,
                    "CARGO_BUILD_JOBS": "8",
                },
                # The fleet knobs every launch requires, the pool's pair
                # included (its job bound is cargo's own, above).
                config={
                    "fleet.total": 16,
                    "fleet.cpu_load_max": 16,
                    "cargo_pool.lanes": 2,
                },
                names=("CARGO_BUILD_BUILD_DIR", "RUSTC_WORKSPACE_WRAPPER"),
            ),
            (
                self._lane(1),
                str(wt / WRAPPER),
                "5",
                self._lane(0),
                str(self.base / WRAPPER),
            ),
        )


@unittest.skipUnless(ZSH, _NEEDS_ZSH)
class TheItermLinesRunTwice(CargoPoolHarness):
    """The init carries the profile's old tty and title lines: with a profile
    that still has them, both run twice without error."""

    def setUp(self):
        super().setUp()
        # The init writes the map at a fixed /tmp path keyed by this id, which
        # every checkout's run of the suite shares: a constant would let one
        # run write or delete another's file mid-test.
        self.uuid = f"3156-test-{uuid.uuid4().hex}"

    def _tty_stdin(self):
        """A pty slave to stand in for the terminal the map is written from."""
        master, slave = pty.openpty()
        self.addCleanup(os.close, master)
        self.addCleanup(os.close, slave)
        return slave

    def _source(self, *, disabled=False, twice=True):
        tty_file = Path("/tmp") / f"iterm-session-tty-{self.uuid}"
        self.addCleanup(lambda: tty_file.unlink(missing_ok=True))
        tty_file.unlink(missing_ok=True)
        source = 'source "%s"; ' % INIT
        script = (
            'tty > "/tmp/iterm-session-tty-${ITERM_SESSION_ID##*:}"; '
            "DISABLE_AUTO_TITLE=true; "
            + source * (2 if twice else 1)
            + 'print -r -- "title=$DISABLE_AUTO_TITLE"'
        )
        result = subprocess.run(
            [ZSH, "-c", script],
            capture_output=True,
            text=True,
            stdin=self._tty_stdin(),
            env=hermetic_env(
                Path(self.outside) / "claude-home",
                *_SUITE_OWNED_ENV,
                env={"ITERM_SESSION_ID": f"w0t0p0:{self.uuid}"},
                config={"iterm.disabled": disabled},
            ),
        )
        return result, tty_file

    def test_the_map_and_the_title_switch_are_written_twice_harmlessly(self):
        result, tty_file = self._source()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("title=true", result.stdout.splitlines())
        self.assertTrue(tty_file.exists())

    def _init_alone(self, disabled, *, tty=True):
        # No stand-in profile line: only the init writes the map.
        tty_file = Path("/tmp") / f"iterm-session-tty-{self.uuid}"
        self.addCleanup(lambda: tty_file.unlink(missing_ok=True))
        tty_file.unlink(missing_ok=True)
        subprocess.run(
            [ZSH, "-c", 'source "%s"' % INIT],
            capture_output=True,
            text=True,
            check=True,
            stdin=self._tty_stdin() if tty else subprocess.DEVNULL,
            env=hermetic_env(
                Path(self.outside) / "claude-home",
                *_SUITE_OWNED_ENV,
                env={"ITERM_SESSION_ID": f"w0t0p0:{self.uuid}"},
                config={"iterm.disabled": disabled},
            ),
        )
        return tty_file

    def test_the_init_writes_the_map_keyed_by_the_bare_uuid(self):
        self.assertTrue(self._init_alone(disabled=False).exists())

    def test_a_non_tty_shell_writes_no_map(self):
        self.assertFalse(self._init_alone(disabled=False, tty=False).exists())

    def test_the_opt_out_writes_no_map_from_the_init(self):
        self.assertFalse(self._init_alone(disabled=True).exists())


if __name__ == "__main__":
    unittest.main()
