"""The dev config a tools test reads, through ``DROPSET_DEV_CONFIG``.

A tool reads its config through ``dev_config.get`` / ``require``, never the
environment, so a test sets a value by writing a fixture file rather than by
patching ``os.environ``. :func:`use` writes ``{key: value}`` to a fresh file,
points the override at it and pins the module reader to it for the case, so
a test that later clears the environment still reads the fixture, never the
operator's own file.

The package's ``__init__`` pins :data:`RUN` for the whole run (:func:`pin`):
the Linear ids in :data:`LINEAR` and no knob, so a knob a test does not set
reads its manifest default, on every machine and on CI alike.
"""

from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

import dev_config

RUN = Path(__file__).resolve().with_name("dev_config_tests.toml")

# The ids a Linear tool's test passes to its stubbed transport; RUN holds them.
LINEAR = {
    "linear.team_id": "t",
    "linear.project_id": "p",
    "linear.assignee_id": "a",
    "linear.planning_doc_id": "doc-1",
}


def pin(path: Path) -> None:
    """Point the override and the module reader at ``path``, process-wide.

    The test-run marker rides with it, so a reader a test spawns as a command
    (outside this unittest process) honours the same file."""
    os.environ[dev_config.ENV_OVERRIDE] = str(path)
    os.environ[dev_config.TEST_RUN_ENV] = "1"
    dev_config._default = dev_config.DevConfig(path=path)


def use(case: unittest.TestCase, values: dict[str, Any] | None = None) -> Path:
    """Read ``values`` (dotted keys) as the dev config for this case.

    The file holds only ``values``: pass ``{**LINEAR, ...}`` to keep the ids.
    """
    tmp = tempfile.TemporaryDirectory()
    case.addCleanup(tmp.cleanup)
    path = Path(tmp.name) / "dev.toml"
    path.write_text(dev_config.render_toml(values or {}), encoding="utf-8")
    for patcher in (
        mock.patch.dict(os.environ, {dev_config.ENV_OVERRIDE: str(path)}),
        mock.patch.object(dev_config, "_default", dev_config.DevConfig(path=path)),
    ):
        patcher.start()
        case.addCleanup(patcher.stop)
    return path
