# cspell:word binexe
# cspell:word libunhashed
# cspell:word nocapture
"""Tests for the cargo pool's per-checkout keys in ``.claude/shell/init.zsh``.

Four parts. The launcher part sources a copy of the file placed in a
throwaway base checkout (the file derives its repo root from its own location)
with a stub ``claude`` that prints the keys it was handed, so it reads back
what a real session would start under. The cargo part builds one tiny
workspace from two checkouts into one shared build directory, the lane's
shape, and shows a sibling's build is never reused under per-checkout wrappers
— and is under a shared one, which is what makes the first assertion mean
something. The binary part repeats the build-lane binary race against the
hook's own exports. The cdylib part shows each checkout gets its own unit
directory for a cdylib-plus-rlib crate with no hash switch exported. Skipped
where ``zsh`` or a cargo with build-dir is absent.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

from tests import shell_config

SHELL = Path(__file__).resolve().parents[2] / "shell"
INIT = SHELL / "init.zsh"
WRAPPER = SHELL / "rustc-workspace-wrapper"
TOOLCHAIN = Path(__file__).resolve().parents[3] / "rust-toolchain.toml"
KEYS = ("CARGO_BUILD_BUILD_DIR", "RUSTC_WORKSPACE_WRAPPER", "CLIPPY_CONF_DIR")
#: The retired hash switch (cargo-internal), which an older hook exported.
LIB_METADATA = "__CARGO_DEFAULT_LIB_METADATA"
#: What a launch is probed for: the keys, plus two the hook must not export:
#: the retired hash switch, and the target dir (the lane is the build dir, so
#: final artifacts stay per checkout).
PROBED = (*KEYS, LIB_METADATA, "CARGO_TARGET_DIR")

_PROBE = "; ".join(f'print -r -- "{k}=${{{k}-}}"' for k in PROBED)
#: Every step of `_ds_task_start` that reaches outside the shell is stubbed,
#: so only the launch's own keying runs.
SCRIPT = f"""
source "$1" || exit 9
for fn in _ds_base _ds_secrets _ds_substrate_enter \\
  _ds_substrate_write _ds_session_mark _ds_load_record _ds_exit_estimate \\
  _ds_worktree_ensure _ds_op_signout; do
  functions[$fn]=':'
done
_ds_tier() {{ print model; print bedrock; }}
_ds_new_sid() {{ print sid-1; }}
_ds_mcp_args() {{ reply=(); }}
claude() {{ print -- '--in--'; {_PROBE}; print -r -- "ARGV=$*"; }}
cd "$2" || exit 8
{{ eval "$3" }}
print -- '--after--'; {_PROBE}
"""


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


@unittest.skipUnless(shutil.which("zsh"), "needs zsh")
class LaunchKeysTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.repo = Path(self.tmp.name).resolve() / "repo"
        self.worktree = self.repo / ".claude" / "worktrees" / "2281"
        for root in (self.repo, self.worktree):
            (root / ".claude" / "shell").mkdir(parents=True)
            shutil.copy(WRAPPER, root / ".claude" / "shell" / WRAPPER.name)
        shutil.copy(INIT, self.repo / ".claude" / "shell" / "init.zsh")
        # The copy finds the dev config reader beside it, as the real one does.
        (self.repo / ".claude" / "tools").symlink_to(SHELL.parent / "tools")

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def launch(self, command: str) -> dict[str, dict[str, str]]:
        init = self.repo / ".claude" / "shell" / "init.zsh"
        result = subprocess.run(
            ["zsh", "-fc", SCRIPT, "zsh", str(init), str(self.repo), command],
            capture_output=True,
            text=True,
            # A dotted key is the case's dev config, a fixture file; no launch
            # here reaches the network secrets probe (`shell_config.BASE`).
            env=shell_config.shell_env(
                {
                    "PATH": f"{os.path.dirname(sys.executable)}:"
                    "/usr/bin:/bin:/usr/local/bin:/opt/homebrew/bin",
                    "HOME": self.tmp.name,
                    "CLAUDE_CONFIG_DIR": self.tmp.name,
                    # The fleet knobs every launch requires, the pool's pair
                    # included.
                    "cargo_pool.lanes": "2",
                    "CARGO_BUILD_JOBS": "8",
                    "fleet.total": "16",
                    "fleet.cpu_load_max": "16",
                }
            ),
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        out = sections(result.stdout)
        self.argv = out.get("in", {}).pop("ARGV", "")
        return out

    def keys_of(self, root: Path, lane: str) -> dict[str, str]:
        return {
            "CARGO_BUILD_BUILD_DIR": f"{self.tmp.name}/.cargo/target/dropset{lane}",
            "RUSTC_WORKSPACE_WRAPPER": str(root / ".claude" / "shell" / WRAPPER.name),
            "CLIPPY_CONF_DIR": str(root),
            LIB_METADATA: "",
            "CARGO_TARGET_DIR": "",
        }

    def test_a_task_launch_hands_its_session_the_worktree_s_keys(self) -> None:
        # The launcher runs in the base checkout and `-w` moves inside the CLI,
        # so a launch that skips the keying starts on the base's slots.
        out = self.launch("_ds_task_start 2281 bedrock")
        self.assertEqual(out["in"], self.keys_of(self.worktree, "-1"))
        self.assertEqual(out["after"], self.keys_of(self.repo, ""))

    def test_a_resume_from_the_base_slug_still_gets_the_worktree_s_keys(
        self,
    ) -> None:
        # A transcript filed under another slug is first adopted into the
        # worktree's (`resolve_session.py --adopt-session`, in the tools
        # beside the init), and the keying must not depend on that `cd` either.
        slug = Path(self.tmp.name) / "projects" / "-base-slug"
        slug.mkdir(parents=True)
        (slug / "sid-2.jsonl").write_text("{}\n")
        out = self.launch("_ds_session sid-2 2281 '' model 2281")
        # The resume branch ran, not the fresh one (same keys, other flags).
        self.assertIn("--resume sid-2", self.argv)
        self.assertEqual(out["in"], self.keys_of(self.worktree, "-1"))
        # The resume ran from inside the worktree, so the tab is left there,
        # keyed for it, exactly as after a worktree-slug resume.
        self.assertEqual(out["after"], self.keys_of(self.worktree, "-1"))

    def test_a_worded_tag_is_refused_before_the_pool_is_keyed(self) -> None:
        # Its worktree would exist only once the CLI made it, after the keying,
        # so the session would build on the base checkout's slots. Refused, it
        # never reaches `claude` and the tab keeps its own keys.
        for command in (
            "_ds_task_start my-thing bedrock",
            "_ds_architect_start feeds bedrock",
        ):
            with self.subTest(command=command):
                out = self.launch(command)
                self.assertNotIn("in", out)
                self.assertEqual(out["after"], self.keys_of(self.repo, ""))
                self.assertEqual(
                    [p.name for p in self.worktree.parent.iterdir()], ["2281"]
                )

    def test_the_launch_s_exit_status_survives_the_restore(self) -> None:
        out = self.launch(
            "claude() { return 3; }; _ds_claude_pooled 2281 model; rc=$?; "
            "print -- --in--; print -r -- RC=$rc"
        )
        self.assertEqual(out["in"]["RC"], "3")

    def test_a_launch_with_no_worktree_keeps_the_base_keys(self) -> None:
        out = self.launch("_ds_claude_pooled '' model")
        self.assertEqual(out["in"], self.keys_of(self.repo, ""))

    def test_only_the_pooled_launcher_calls_the_bare_one(self) -> None:
        # A launch calling `_ds_claude` directly is the bug this guards: a
        # `-w` session would build on the base checkout's slots. Keyed on the
        # call itself, not its flags, so a flag on a continuation line or in
        # an array (`"${worktree_flag[@]}"`) cannot slip past.
        callers, fn = [], None
        for line in INIT.read_text().splitlines():
            head = re.match(r"^(\w+)\(\) \{", line)
            if head:
                fn = head.group(1)
            elif line.startswith("}"):
                fn = None
            if line.lstrip().startswith("#"):
                continue
            if re.search(r"(^|[\s;(&|])_ds_claude(\s|$)", line):
                callers.append(fn)
        self.assertEqual(callers, ["_ds_claude_pooled"])


CRATE_A = "pub struct Level {\n    pub price: u64,\n}\n"
CRATE_B = "pub fn price(l: &a::Level) -> u64 {\n    l.price\n}\n"


def _cargo_at_least(major: int, minor: int) -> bool:
    try:
        out = subprocess.run(
            ["cargo", "--version"], capture_output=True, text=True, check=True
        ).stdout
    except (OSError, subprocess.CalledProcessError):
        return False
    hit = re.search(r"cargo (\d+)\.(\d+)", out)
    return bool(hit) and (int(hit.group(1)), int(hit.group(2))) >= (major, minor)


#: The build dir (`CARGO_BUILD_BUILD_DIR`) is stable from cargo 1.91; an older
#: cargo ignores it, so the cargo halves would not build on a shared lane.
HAS_BUILD_DIR = bool(shutil.which("cargo")) and _cargo_at_least(1, 91)


@unittest.skipUnless(HAS_BUILD_DIR, "needs cargo with build-dir")
class TwoCheckoutsTest(unittest.TestCase):
    """Checkout B breaks crate `a` BEFORE A builds, so B's source is older than
    the shared slot's last build — the case mtime freshness gets wrong."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name).resolve()
        for name in "AB":
            ws = self.root / name
            (ws / "Cargo.toml").parent.mkdir(parents=True)
            (ws / "Cargo.toml").write_text(
                '[workspace]\nmembers = ["a", "b"]\nresolver = "2"\n'
            )
            for crate, body, deps in (
                ("a", CRATE_A, ""),
                ("b", CRATE_B, '\n[dependencies]\na = { path = "../a" }\n'),
            ):
                (ws / crate / "src").mkdir(parents=True)
                (ws / crate / "Cargo.toml").write_text(
                    f'[package]\nname = "{crate}"\nversion = "0.1.0"\n'
                    f'edition = "2021"\n{deps}'
                )
                (ws / crate / "src" / "lib.rs").write_text(f"//! {crate}\n{body}")
            shutil.copy(WRAPPER, ws / WRAPPER.name)
        lib = self.root / "B" / "a" / "src" / "lib.rs"
        lib.write_text(lib.read_text().replace("pub price", "pub price_ppm"))
        time.sleep(1.1)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def cargo(self, checkout: str, wrapper_of: str, *args: str) -> int:
        return self.spawn(checkout, wrapper_of, *args).wait()

    def spawn(self, checkout: str, wrapper_of: str, *args: str) -> subprocess.Popen:
        env = {
            k: v
            for k, v in os.environ.items()
            # A host RUSTC_WRAPPER (sccache) could serve a cached artifact
            # across the two checkouts and mask the key.
            if k not in (*PROBED, "RUSTC_WRAPPER") and not k.startswith("CARGO_BUILD")
        }
        # The lane's shape: a shared build dir, each checkout's own target/.
        env["CARGO_BUILD_BUILD_DIR"] = str(self.root / "lane")
        env["RUSTC_WORKSPACE_WRAPPER"] = str(self.root / wrapper_of / WRAPPER.name)
        return subprocess.Popen(
            ["cargo", *args, "--quiet"],
            cwd=self.root / checkout,
            env=env,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )

    def test_each_checkout_builds_its_own_source(self) -> None:
        for args in (["check"], ["test", "--no-run"]):
            with self.subTest(args=args):
                self.assertEqual(self.cargo("A", "A", *args), 0)
                # B's `b` reads a field B's `a` no longer has: it must fail.
                self.assertNotEqual(self.cargo("B", "B", *args), 0)

    def test_concurrent_builds_stay_isolated(self) -> None:
        # Both at once on the one build dir: cargo's lock serializes the
        # compiles and the keys give each its own slot, so neither reads the
        # other's artifact mid-build. (Doctests run after cargo drops the lock
        # and are not covered here.)
        for _ in range(3):
            (self.root / "A" / "a" / "src" / "lib.rs").touch()
            (self.root / "B" / "a" / "src" / "lib.rs").touch()
            a, b = self.spawn("A", "A", "check"), self.spawn("B", "B", "check")
            # Reap both before asserting, so a failure leaves no cargo running.
            rc_a, rc_b = a.wait(), b.wait()
            self.assertEqual(rc_a, 0)
            self.assertNotEqual(rc_b, 0)

    def test_a_shared_key_reuses_the_sibling_s_build(self) -> None:
        # The control: B under A's key passes on A's artifacts, never having
        # compiled its own broken source — the false green the key prevents.
        self.assertEqual(self.cargo("A", "A", "check"), 0)
        self.assertEqual(self.cargo("B", "A", "check"), 0)


BIN_MAIN = 'fn main() {{\n    println!("{name}");\n}}\n'
BIN_TEST = (
    "#[test]\nfn which() {\n"
    '    let out = std::process::Command::new(env!("CARGO_BIN_EXE_binexe"))\n'
    "        .output()\n        .unwrap();\n"
    '    print!("{}", String::from_utf8_lossy(&out.stdout));\n}\n'
)


class HookPool:
    """Two worktrees of one fake base repo under `self.repo`, and the pool
    the real hook exports in each (`setUp` is the test class's)."""

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def wt(self, tag: str) -> Path:
        return self.repo / ".claude" / "worktrees" / tag

    def hook_env(self, tag: str) -> dict[str, str]:
        """The pool variables the hook exports inside worktree `tag`, on one
        lane under a scratch cargo home (cargo itself keeps the real one)."""
        out = subprocess.run(
            [
                "zsh",
                "-fc",
                f'source "$1" || exit 9; cd "$2" || exit 8; {_PROBE}',
                "zsh",
                str(self.repo / ".claude" / "shell" / "init.zsh"),
                str(self.wt(tag)),
            ],
            capture_output=True,
            text=True,
            check=True,
            env={
                "PATH": "/usr/bin:/bin:/usr/local/bin:/opt/homebrew/bin",
                "HOME": self.tmp.name,
                "CARGO_HOME": f"{self.tmp.name}/.cargo",
                "cargo_pool.lanes": "1",
            },
        ).stdout
        pairs = dict(line.partition("=")[::2] for line in out.splitlines())
        return {k: v for k, v in pairs.items() if v}

    def cargo(self, tag: str, pool: dict[str, str], *args: str) -> str:
        env = {
            k: v
            for k, v in os.environ.items()
            if k not in (*PROBED, "RUSTC_WRAPPER") and not k.startswith("CARGO_BUILD")
        }
        env.update(pool)
        return subprocess.run(
            ["cargo", *args, "--quiet"],
            cwd=self.wt(tag),
            env=env,
            capture_output=True,
            text=True,
            check=True,
        ).stdout


@unittest.skipUnless(shutil.which("zsh"), "needs zsh")
@unittest.skipUnless(HAS_BUILD_DIR, "needs cargo with build-dir")
class OwnBinaryTest(HookPool, unittest.TestCase):
    """The build-lane binary race, against the hook's own exports. Two
    worktrees of one fake base repo, on one lane, each hold package `binexe`
    whose binary prints the worktree's tag. Worktree 2 compiles its test
    without running it, worktree 3 builds its binary, then 2's test runs: its
    `CARGO_BIN_EXE_binexe` must name 2's own binary. The control shares the
    lane as the target dir, the pre-split shape, and runs 3's binary."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.repo = Path(self.tmp.name).resolve() / "repo"
        (self.repo / ".claude" / "shell").mkdir(parents=True)
        shutil.copy(INIT, self.repo / ".claude" / "shell" / "init.zsh")
        for tag in ("2", "3"):
            wt = self.repo / ".claude" / "worktrees" / tag
            (wt / ".claude" / "shell").mkdir(parents=True)
            shutil.copy(WRAPPER, wt / ".claude" / "shell" / WRAPPER.name)
            (wt / "src").mkdir()
            (wt / "tests").mkdir()
            (wt / "Cargo.toml").write_text(
                '[package]\nname = "binexe"\nversion = "0.1.0"\n'
                'edition = "2021"\n\n[workspace]\n'
            )
            (wt / "src" / "main.rs").write_text(BIN_MAIN.format(name=f"wt-{tag}"))
            (wt / "tests" / "which.rs").write_text(BIN_TEST)

    def race(self, pools: dict[str, dict[str, str]]) -> str:
        """Run the sequence and return what worktree 2's test printed."""
        built = self.cargo("2", pools["2"], "test", "--no-run", "--message-format=json")
        exe = next(
            msg["executable"]
            for msg in map(json.loads, built.splitlines())
            if msg.get("reason") == "compiler-artifact"
            and msg.get("executable")
            and msg["target"]["kind"] == ["test"]
        )
        self.cargo("3", pools["3"], "build")
        # Run the test binary directly: a fresh `cargo test` would re-copy 2's
        # binary over the top-level path first and hide the race.
        return subprocess.run(
            [exe, "--nocapture", "--quiet"],
            capture_output=True,
            text=True,
            check=True,
        ).stdout

    def test_a_checkout_s_test_runs_its_own_binary(self) -> None:
        pools = {tag: self.hook_env(tag) for tag in ("2", "3")}
        # Both on the one lane, as the build dir, and no target dir exported.
        self.assertEqual(
            pools["2"]["CARGO_BUILD_BUILD_DIR"], pools["3"]["CARGO_BUILD_BUILD_DIR"]
        )
        self.assertNotIn("CARGO_TARGET_DIR", pools["2"])
        self.assertIn("wt-2", self.race(pools))

    def test_the_lane_as_target_dir_runs_the_sibling_s_binary(self) -> None:
        # The control: the pre-split shape, the lane as the target dir.
        pools = {}
        for tag in ("2", "3"):
            pool = self.hook_env(tag)
            pool["CARGO_TARGET_DIR"] = pool.pop("CARGO_BUILD_BUILD_DIR")
            pools[tag] = pool
        self.assertIn("wt-3", self.race(pools))


@unittest.skipUnless(shutil.which("zsh"), "needs zsh")
@unittest.skipUnless(HAS_BUILD_DIR, "needs cargo with build-dir")
class CdylibUnitDirTest(HookPool, unittest.TestCase):
    """The tripwire for the cdylib workspace crates. Cargo names a
    dylib-type crate's library output without a hash, so what keeps two
    checkouts on one lane apart is cargo 1.100's unit directory,
    `build/<package>/<hash>/`, whose hash takes the wrapper key. Two
    worktrees, each pinned to the repo's toolchain, build a cdylib-plus-rlib
    crate under the hook's exports, which carry no hash switch: each must get
    its own directory, and the second build must leave the first's rlib as it
    was. A cargo whose layout drops the per-unit directory fails this test; the
    control shows the wrapper key is what separates the two.
    """

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.repo = Path(self.tmp.name).resolve() / "repo"
        (self.repo / ".claude" / "shell").mkdir(parents=True)
        shutil.copy(INIT, self.repo / ".claude" / "shell" / "init.zsh")
        for tag in ("2", "3"):
            wt = self.wt(tag)
            (wt / ".claude" / "shell").mkdir(parents=True)
            shutil.copy(WRAPPER, wt / ".claude" / "shell" / WRAPPER.name)
            # A real worktree carries the pin, so the build runs on it.
            shutil.copy(TOOLCHAIN, wt / TOOLCHAIN.name)
            (wt / "src").mkdir()
            (wt / "Cargo.toml").write_text(
                '[package]\nname = "unhashed"\nversion = "0.1.0"\n'
                'edition = "2021"\n\n[lib]\ncrate-type = ["cdylib", "rlib"]\n\n'
                "[workspace]\n"
            )
            (wt / "src" / "lib.rs").write_text(f'pub const TAG: &str = "wt-{tag}";\n')

    def rlibs(self, lane: Path) -> dict[Path, tuple[int, str]]:
        """Every `unhashed` rlib on the lane, mapped to its mtime and digest."""
        return {
            p.relative_to(lane): (
                p.stat().st_mtime_ns,
                hashlib.sha256(p.read_bytes()).hexdigest(),
            )
            for p in lane.rglob("libunhashed*.rlib")
        }

    def build_both(self, pools: dict[str, dict[str, str]]) -> tuple[dict, dict]:
        """Build worktree 2, then 3; the lane's rlibs after each."""
        lane = Path(pools["2"]["CARGO_BUILD_BUILD_DIR"])
        self.cargo("2", pools["2"], "build")
        first = self.rlibs(lane)
        self.cargo("3", pools["3"], "build")
        return first, self.rlibs(lane)

    def test_each_checkout_gets_its_own_unit_dir(self) -> None:
        pools = {tag: self.hook_env(tag) for tag in ("2", "3")}
        self.assertNotIn(LIB_METADATA, pools["2"])
        first, after = self.build_both(pools)
        self.assertEqual(len(first), 1, sorted(map(str, first)))
        self.assertEqual(len({p.parent for p in after}), 2, sorted(map(str, after)))
        ((path, stamp),) = first.items()
        self.assertEqual(after.get(path), stamp, "worktree 3 rewrote 2's rlib")

    def test_a_shared_key_shares_the_unit_dir(self) -> None:
        # The control: worktree 3 under 2's keys gets no directory of its own.
        # It lands in 2's and, its source older than 2's build, reuses 2's
        # rlib (`TwoCheckoutsTest`'s false fresh), so the separate directories
        # above are the key's doing.
        pool = self.hook_env("2")
        first, after = self.build_both({"2": pool, "3": pool})
        self.assertEqual(len(first), 1, sorted(map(str, first)))
        self.assertEqual(after, first, sorted(map(str, after)))


if __name__ == "__main__":
    unittest.main()
