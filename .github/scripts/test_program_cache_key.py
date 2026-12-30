"""Tests for program_cache_key.py: which changes move the key, and drift."""

import contextlib
import io
import tempfile
import unittest
from pathlib import Path

import program_cache_key as pck

REPO = Path(__file__).resolve().parents[2]

LOCK = """\
version = 4

[[package]]
name = "dropset"
version = "0.1.0"
dependencies = [
 "anchor-lang",
 "dropset-math-core",
 "dup 1.0.0 (git+https://example.com/dup)",
 "serde 1.0.0",
]

[[package]]
name = "dropset-math-core"
version = "0.1.0"
dependencies = ["bytes"]

[[package]]
name = "dropset-cpi-caller"
version = "0.1.0"
dependencies = ["dropset", "pinocchio"]

[[package]]
name = "anchor-lang"
version = "1.0.0"
source = "git+https://example.com/anchor.git?branch=next#1111"

[[package]]
name = "dup"
version = "1.0.0"
source = "git+https://example.com/dup#9999"

[[package]]
name = "dup"
version = "1.0.0"
source = "registry+https://github.com/rust-lang/crates.io-index"
checksum = "eeee"

[[package]]
name = "pinocchio"
version = "1.0.0"
source = "registry+https://github.com/rust-lang/crates.io-index"
checksum = "ffff"

[[package]]
name = "serde"
version = "1.0.0"
source = "registry+https://github.com/rust-lang/crates.io-index"
checksum = "aaaa"

[[package]]
name = "serde"
version = "2.0.0"
source = "registry+https://github.com/rust-lang/crates.io-index"
checksum = "bbbb"

[[package]]
name = "bytes"
version = "1.0.0"
source = "registry+https://github.com/rust-lang/crates.io-index"
checksum = "cccc"

[[package]]
name = "tokio"
version = "1.0.0"
source = "registry+https://github.com/rust-lang/crates.io-index"
checksum = "dddd"
"""

FILES = {
    "programs/dropset/src/lib.rs": "fn main() {}\n",
    "programs/dropset/src/asm/entrypoint.s": "exit\n",
    "programs/dropset/Cargo.toml": "[package]\n",
    "programs/dropset/build.rs": "fn main() {}\n",
    "programs/dropset/tests/swap.rs": "#[test] fn t() {}\n",
    "programs/dropset/release/sbf_build.py": "print()\n",
    "programs/dropset/release/test_sbf_build.py": "print()\n",
    "programs/dropset/program.mk": "program:\n",
    "programs/cpi-caller/src/lib.rs": "fn f() {}\n",
    "programs/cpi-caller/Cargo.toml": "[package]\n",
    "sdk/math-core/src/lib.rs": "pub fn f() {}\n",
    "sdk/math-core/Cargo.toml": "[package]\n",
    "Cargo.toml": "[workspace]\n",
    "Anchor.toml": "[programs]\n",
    "rust-toolchain.toml": "[toolchain]\n",
    "keys/AAAA.json": "[1, 2]\n",
    ".github/scripts/program_cache_key.py": "# script\n",
    "Makefile": (
        "include programs/dropset/program.mk\n"
        "IDL_OUT ?= sdk/idl/dropset.json\n"
        "idl: program-keypair\n"
        "\tanchor idl build -o $(IDL_OUT)\n"
        "\n"
        "sdk:\n"
        "\tcodama\n"
    ),
    "frontend/package.json": "{}\n",
    "Cargo.lock": LOCK,
}

ENV = {
    "RUNNER_OS": "Linux",
    "SOLANA_VERSION": "v4.5.0",
    "ANCHOR_VERSION": "1.2.2",
    "SBF_VERSION": "4.6.0",
    "PLATFORM_TOOLS_VERSION": "v1.57",
}

# One representative file per input class, for every variant.
INPUTS = (
    "programs/dropset/src/lib.rs",
    "programs/dropset/src/asm/entrypoint.s",
    "programs/dropset/Cargo.toml",
    "programs/dropset/build.rs",
    "sdk/math-core/src/lib.rs",
    "sdk/math-core/Cargo.toml",
    "Cargo.toml",
    "Anchor.toml",
    "rust-toolchain.toml",
    "keys/AAAA.json",
    "programs/dropset/release/sbf_build.py",
    "programs/dropset/program.mk",
    ".github/scripts/program_cache_key.py",
)

DROPPED = (
    "Makefile",
    "programs/dropset/tests/swap.rs",
    "programs/dropset/release/test_sbf_build.py",
    "frontend/package.json",
)


class KeyTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        for rel, text in FILES.items():
            path = self.root / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text)

    def tearDown(self):
        self._tmp.cleanup()

    def key(self, variant, env=ENV):
        return pck.cache_key(self.root, variant, dict(env))

    def keys(self):
        return {v: self.key(v) for v in pck.VARIANTS}

    def edit(self, rel, text="// changed\n"):
        path = self.root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a") as out:
            out.write(text)

    def test_shape_names_variant_and_literals(self):
        self.assertRegex(
            self.key("no-teardown"),
            r"^sbf-no-teardown-Linux-v4\.5\.0-1\.2\.2-4\.6\.0-v1\.57-[0-9a-f]{64}$",
        )

    def test_stable_across_runs(self):
        self.assertEqual(self.keys(), self.keys())

    def test_variants_differ(self):
        self.assertEqual(len(set(self.keys().values())), len(pck.VARIANTS))

    def test_each_input_moves_every_key(self):
        for rel in INPUTS:
            with self.subTest(rel=rel):
                before = self.keys()
                self.edit(rel)
                after = self.keys()
                for variant in pck.VARIANTS:
                    self.assertNotEqual(before[variant], after[variant])

    def test_new_source_file_moves_key(self):
        before = self.key("default")
        self.edit("programs/dropset/src/new.rs")
        self.assertNotEqual(before, self.key("default"))

    def test_absent_build_script_appearing_moves_key(self):
        (self.root / "programs/dropset/build.rs").unlink()
        before = self.key("parity")
        self.edit("programs/dropset/build.rs")
        self.assertNotEqual(before, self.key("parity"))

    def test_cpi_caller_moves_only_default(self):
        before = self.keys()
        self.edit("programs/cpi-caller/src/lib.rs")
        after = self.keys()
        self.assertNotEqual(before["default"], after["default"])
        self.assertEqual(before["no-teardown"], after["no-teardown"])
        self.assertEqual(before["parity"], after["parity"])

    def replace(self, rel, old, new):
        path = self.root / rel
        text = path.read_text()
        self.assertIn(old, text)
        path.write_text(text.replace(old, new))

    def test_idl_rule_moves_only_default(self):
        # The default entry holds the IDL copy, so the rule generating it
        # (and the default its recipe expands) keys that entry alone.
        for old, new in (
            ("-o $(IDL_OUT)", "--no-docs -o $(IDL_OUT)"),
            ("IDL_OUT ?= sdk/idl/dropset.json", "IDL_OUT ?= out.json"),
            ("idl: program-keypair", "idl: check-toolchain program-keypair"),
        ):
            with self.subTest(old=old):
                before = self.keys()
                self.replace("Makefile", old, new)
                after = self.keys()
                self.assertNotEqual(before["default"], after["default"])
                self.assertEqual(before["no-teardown"], after["no-teardown"])
                self.assertEqual(before["parity"], after["parity"])

    def test_any_assignment_form_of_an_expanded_variable_keys(self):
        self.replace("Makefile", "IDL_OUT ?= sdk/idl/dropset.json", "IDL_OUT := a.json")
        before = self.key("default")
        self.replace("Makefile", "IDL_OUT := a.json", "IDL_OUT:=b.json")
        self.assertNotEqual(before, self.key("default"))

    def test_other_makefile_rules_leave_every_key(self):
        before = self.keys()
        self.replace("Makefile", "\tcodama\n", "\tcodama --fmt\n")
        self.assertEqual(before, self.keys())

    def test_missing_idl_rule_refuses(self):
        self.replace("Makefile", "idl: program-keypair", "idl-old: program-keypair")
        with self.assertRaises(pck.CacheKeyError):
            self.key("default")
        self.key("parity")

    def test_dropped_inputs_leave_every_key(self):
        for rel in DROPPED:
            with self.subTest(rel=rel):
                before = self.keys()
                self.edit(rel, "# changed\n")
                self.assertEqual(before, self.keys())

    def test_each_literal_moves_key(self):
        before = self.key("default")
        for name in ENV:
            with self.subTest(name=name):
                env = dict(ENV, **{name: ENV[name] + "x"})
                self.assertNotEqual(before, self.key("default", env))

    def test_missing_literal_refuses(self):
        env = dict(ENV)
        del env["PLATFORM_TOOLS_VERSION"]
        with self.assertRaisesRegex(pck.CacheKeyError, "PLATFORM_TOOLS"):
            self.key("default", env)

    def set_lock(self, old, new):
        path = self.root / "Cargo.lock"
        text = path.read_text()
        self.assertIn(old, text)
        path.write_text(text.replace(old, new))

    def test_unsafe_literal_refuses(self):
        for bad in ("v1.57\nkey=x", "1.2.2'", "a,b"):
            with self.subTest(bad=bad):
                env = dict(ENV, SBF_VERSION=bad)
                with self.assertRaisesRegex(pck.CacheKeyError, "unsafe"):
                    self.key("default", env)

    def test_dependency_outside_closure_leaves_key(self):
        # tokio is unreached; serde 2.0.0 shares a reached name; the
        # registry `dup` shares the reached git `dup`'s name and version.
        before = self.keys()
        self.set_lock('checksum = "dddd"', 'checksum = "d0d0"')
        self.set_lock('checksum = "bbbb"', 'checksum = "b0b0"')
        self.set_lock('checksum = "eeee"', 'checksum = "e0e0"')
        self.assertEqual(before, self.keys())

    def test_git_commit_moves_key(self):
        # A branch-tracked git dependency has no checksum; its commit is
        # only in the source, which a `cargo update` alone rewrites.
        for old, new in (("#1111", "#2222"), ("dup#9999", "dup#8888")):
            with self.subTest(old=old):
                before = self.keys()
                self.set_lock(old, new)
                after = self.keys()
                for variant in pck.VARIANTS:
                    self.assertNotEqual(before[variant], after[variant])

    def test_cpi_caller_dependency_moves_only_default(self):
        before = self.keys()
        self.set_lock('checksum = "ffff"', 'checksum = "f0f0"')
        after = self.keys()
        self.assertNotEqual(before["default"], after["default"])
        self.assertEqual(before["no-teardown"], after["no-teardown"])
        self.assertEqual(before["parity"], after["parity"])

    def test_dependency_inside_closure_moves_key(self):
        for old, new in (
            ('checksum = "aaaa"', 'checksum = "a0a0"'),
            ('checksum = "cccc"', 'checksum = "c0c0"'),
        ):
            with self.subTest(old=old):
                before = self.keys()
                self.set_lock(old, new)
                after = self.keys()
                for variant in pck.VARIANTS:
                    self.assertNotEqual(before[variant], after[variant])

    def test_unresolvable_dependency_refuses(self):
        self.set_lock('dependencies = ["bytes"]', 'dependencies = ["nope"]')
        with self.assertRaisesRegex(pck.CacheKeyError, "nope"):
            self.key("default")

    def test_real_tree_keys_every_variant(self):
        # The test workflow's code filter skips `.github/scripts/**`, so a
        # PR editing only program_cache_key.py runs no key step; this test
        # is its check.
        keys = {v: pck.cache_key(REPO, v, dict(ENV)) for v in pck.VARIANTS}
        self.assertEqual(len(set(keys.values())), len(pck.VARIANTS))
        lock = (REPO / "Cargo.lock").read_text(encoding="utf-8")
        lines = pck.lock_closure(lock, pck.CLOSURE_ROOTS)
        self.assertTrue(any(line.startswith("dropset ") for line in lines))

    def test_cli_github_output(self):
        out_file = self.root / "gh_output"
        env = dict(ENV, GITHUB_OUTPUT=str(out_file))
        argv = ["key", "parity", "--github-output", "--root", str(self.root)]
        old_env = dict(pck.os.environ)
        pck.os.environ.update(env)
        try:
            with contextlib.redirect_stdout(io.StringIO()) as stdout:
                self.assertEqual(pck.main(argv), 0)
        finally:
            pck.os.environ.clear()
            pck.os.environ.update(old_env)
        printed = stdout.getvalue().strip()
        self.assertEqual(out_file.read_text(), f"key={printed}\n")


MAKEFILE_TEXT = """\
ANCHOR_CLI_VERSION := 1.2.2
PLATFORM_TOOLS_VERSION := v1.57
SBF_MIN_VERSION_RE := ^cargo-build-sbf\\
\t(4\\.([6-9]|[1-9][0-9])|[5-9]\\.|[1-9][0-9]+\\.)
SOLANA_MIN_VERSION_RE := ( 4\\.([4-9]|[1-9][0-9])| [5-9]\\.| [1-9][0-9]+\\.)
"""

WORKFLOW_TEXT = """\
env:
  ANCHOR_VERSION: '{anchor}'
  PLATFORM_TOOLS_VERSION: '{tools}'
  SBF_VERSION: '{sbf}'
  SOLANA_VERSION: '{solana}'
"""

GOOD = {"anchor": "1.2.2", "tools": "v1.57", "sbf": "4.6.0", "solana": "v4.5.0"}


class CheckVersionsTest(unittest.TestCase):
    def check(self, **overrides):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / ".github/workflows").mkdir(parents=True)
            (root / pck.WORKFLOW).write_text(
                WORKFLOW_TEXT.format(**dict(GOOD, **overrides))
            )
            (root / pck.MAKEFILE).write_text(MAKEFILE_TEXT)
            return pck.check_versions(root)

    def test_real_tree_agrees(self):
        self.assertEqual(pck.check_versions(REPO), [])

    def test_admin_localnet_pins_mirror_the_tests_workflow(self):
        tests = (REPO / pck.WORKFLOW).read_text(encoding="utf-8")
        path = REPO / ".github/workflows/admin-localnet.yml"
        mirror = path.read_text(encoding="utf-8")
        for name in pck.VERSION_ENV:
            with self.subTest(name=name):
                self.assertEqual(
                    pck.workflow_env(mirror, name), pck.workflow_env(tests, name)
                )

    def test_cli_exit_codes(self):
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(pck.main(["check-versions", "--root", str(REPO)]), 0)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / ".github/workflows").mkdir(parents=True)
            (root / pck.WORKFLOW).write_text(
                WORKFLOW_TEXT.format(**dict(GOOD, anchor="9.9.9"))
            )
            (root / pck.MAKEFILE).write_text(MAKEFILE_TEXT)
            with contextlib.redirect_stderr(io.StringIO()) as err:
                self.assertEqual(pck.main(["check-versions", "--root", tmp]), 1)
            self.assertIn("ANCHOR_VERSION", err.getvalue())
            (root / pck.MAKEFILE).write_text("")
            with contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(pck.main(["check-versions", "--root", tmp]), 2)

    def test_agreeing_fixture(self):
        self.assertEqual(self.check(), [])

    def test_newer_floors_pass(self):
        self.assertEqual(self.check(sbf="5.0.1", solana="v4.10.0"), [])

    def test_each_drift_named(self):
        for field, value, word in (
            ("anchor", "1.2.3", "ANCHOR_VERSION"),
            ("sbf", "4.5.9", "SBF_VERSION"),
            ("solana", "v4.3.2", "SOLANA_VERSION"),
            ("tools", "v1.58", "PLATFORM_TOOLS_VERSION"),
        ):
            with self.subTest(field=field):
                problems = self.check(**{field: value})
                self.assertEqual(len(problems), 1)
                self.assertIn(word, problems[0])


if __name__ == "__main__":
    unittest.main()
