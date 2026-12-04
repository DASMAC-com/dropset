"""Tests for ``cfn_lint_bundled.py``: the pin onto cfn-lint's bundled schemas.

cfn-lint itself is not installed in the tools environment, so each case
builds a stand-in ``cfnlint`` package on disk: ``schema/manager.py`` beside
``data/schemas``, the layout the wheel ships.
"""

from __future__ import annotations

import importlib.util
import io
import sys
import tempfile
import types
import unittest
from contextlib import redirect_stderr
from pathlib import Path
from unittest import mock

import cfn_lint_bundled as clb

MANAGER_SRC = """
from pathlib import Path

class _Manager:
    def __init__(self):
        self._providers_dir = Path("/cache/providers")
        self._resources_dir = Path("/cache/resources")
        self.resets = 0

    def reset(self):
        self.resets += 1

PROVIDER_SCHEMA_MANAGER = _Manager()
"""


class Fixture:
    """A stand-in ``cfnlint`` package rooted in a temporary directory."""

    def __init__(self, root: Path, *, bundled: bool = True, src: str = MANAGER_SRC):
        pkg = root / "cfnlint"
        (pkg / "schema").mkdir(parents=True)
        (pkg / "schema" / "manager.py").write_text(src)
        self.providers = (pkg / "data" / "schemas" / "providers").resolve()
        self.resources = (pkg / "data" / "schemas" / "resources").resolve()
        self.providers.mkdir(parents=True)
        self.resources.mkdir(parents=True)
        if bundled:
            (self.providers / "us-east-1.json").write_text("{}")
        spec = importlib.util.spec_from_file_location(
            "fake_cfnlint_manager", pkg / "schema" / "manager.py"
        )
        self.module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.module)


class PinTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def test_points_singleton_at_bundled_set_and_resets(self):
        fx = Fixture(self.root)
        got = clb.pin(fx.module)
        manager = fx.module.PROVIDER_SCHEMA_MANAGER
        self.assertEqual(got, fx.providers)
        self.assertEqual(manager._providers_dir, fx.providers)
        self.assertEqual(manager._resources_dir, fx.resources)
        self.assertEqual(manager.resets, 1)

    def test_refuses_a_release_with_no_bundled_schemas(self):
        fx = Fixture(self.root, bundled=False)
        with self.assertRaisesRegex(clb.PinError, "no bundled us-east-1.json"):
            clb.pin(fx.module)
        # The cache path stands: nothing was half-pinned.
        self.assertEqual(
            fx.module.PROVIDER_SCHEMA_MANAGER._providers_dir, Path("/cache/providers")
        )

    def test_refuses_a_set_missing_the_anchor_region(self):
        # Another region's file is not enough: cfn-lint downloads when
        # us-east-1.json is absent, whatever else is there.
        fx = Fixture(self.root, bundled=False)
        (fx.providers / "eu-west-1.json").write_text("{}")
        with self.assertRaisesRegex(clb.PinError, "us-east-1.json"):
            clb.pin(fx.module)

    def test_refuses_a_renamed_private_attribute(self):
        src = MANAGER_SRC.replace("self._resources_dir", "self._resources")
        fx = Fixture(self.root, src=src)
        with self.assertRaisesRegex(clb.PinError, "_resources_dir"):
            clb.pin(fx.module)

    def test_refuses_a_missing_singleton(self):
        fx = Fixture(self.root, src="X = 1\n")
        with self.assertRaisesRegex(clb.PinError, "PROVIDER_SCHEMA_MANAGER"):
            clb.pin(fx.module)


class RunTest(unittest.TestCase):
    """The exit-code mapping: a lint failure must never read green."""

    def setUp(self):
        saved = sys.argv
        self.addCleanup(setattr, sys, "argv", saved)

    def _exits(self, code):
        def entry():
            raise SystemExit(code)

        return entry

    def test_an_int_exit_passes_through(self):
        self.assertEqual(clb.run(self._exits(2), ["t.yml"]), 2)
        self.assertEqual(clb.run(self._exits(0), ["t.yml"]), 0)

    def test_a_none_exit_is_zero(self):
        self.assertEqual(clb.run(self._exits(None), ["t.yml"]), 0)

    def test_a_message_exit_is_one_and_prints_the_message(self):
        err = io.StringIO()
        with redirect_stderr(err):
            self.assertEqual(clb.run(self._exits("bad config"), ["t.yml"]), 1)
        self.assertIn("bad config", err.getvalue())

    def test_a_returning_entry_is_zero(self):
        self.assertEqual(clb.run(lambda: None, ["t.yml"]), 0)

    def test_the_entry_sees_the_args_as_its_argv(self):
        seen = []
        clb.run(lambda: seen.append(list(sys.argv)), ["a.yml", "b.yml"])
        self.assertEqual(seen, [["cfn-lint", "a.yml", "b.yml"]])


class MainTest(unittest.TestCase):
    def test_exits_2_when_cfn_lint_is_absent(self):
        err = io.StringIO()
        with mock.patch.dict(sys.modules, {"cfnlint": None}), redirect_stderr(err):
            self.assertEqual(clb.main(["t.yml"]), 2)
        self.assertIn("not importable", err.getvalue())

    def test_exits_2_and_never_lints_when_the_pin_is_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            fx = Fixture(Path(tmp), bundled=False)
            entry = mock.Mock()
            pkg, schema, runner = (
                types.ModuleType(n)
                for n in ("cfnlint", "cfnlint.schema", "cfnlint.runner")
            )
            pkg.schema, pkg.runner = schema, runner
            schema.manager = fx.module
            runner.main = entry
            modules = {
                "cfnlint": pkg,
                "cfnlint.schema": schema,
                "cfnlint.schema.manager": fx.module,
                "cfnlint.runner": runner,
            }
            err = io.StringIO()
            with mock.patch.dict(sys.modules, modules), redirect_stderr(err):
                self.assertEqual(clb.main(["t.yml"]), 2)
        entry.assert_not_called()
        self.assertTrue(err.getvalue().startswith("cfn-lint-bundled: no bundled"))


if __name__ == "__main__":
    unittest.main()
