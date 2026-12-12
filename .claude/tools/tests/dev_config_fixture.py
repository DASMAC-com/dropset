"""The dev config a tools test reads, through ``DROPSET_DEV_CONFIG``.

A tool reads its config through ``dev_config.get`` / ``require``, never the
environment, so a test sets a value by writing a fixture file rather than by
patching ``os.environ``. :func:`use` writes ``{key: value}`` to a fresh file,
points the override at it and pins the module reader to it for the case, so
a test that later clears the environment still reads the fixture, never the
operator's own file.

The package's ``__init__`` pins :data:`RUN` for the whole run (:func:`pin`):
the Linear ids in :data:`LINEAR`, iTerm automation off and no knob, so a
knob a test does not set reads its manifest default, on every machine and on
CI alike.

A subprocess a test starts (a tool run as a script, a make target) is not a
``unittest`` process, so :func:`pin` also holds an exclusive lock on a run
file for the whole run (``dev_config.hold_test_run``) and names it in
``DROPSET_DEV_CONFIG_RUN``: a child
inheriting the environment reads the fixture the parent points it at,
whether the run's or a case's from :func:`use`, and a child of a finished
run is refused (``dev_config.run_vouched``).
"""

from __future__ import annotations

import contextlib
import os
import tempfile
import unittest
from pathlib import Path
from typing import Any, Iterator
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

# What every fixture file holds unless the case overrides it: no test may
# open, type into or tint a real tab. RUN holds it too.
SAFE = {"iterm.disabled": True}


def pin(path: Path) -> None:
    """Point the override and the module reader at ``path``, process-wide,
    vouched for to every subprocess the run starts."""
    dev_config.hold_test_run()
    os.environ[dev_config.ENV_OVERRIDE] = str(path)
    dev_config._default = dev_config.DevConfig(path=path)


def use(case: unittest.TestCase, values: dict[str, Any] | None = None) -> Path:
    """Read ``values`` (dotted keys) as the dev config for this case.

    The file holds :data:`SAFE` and ``values`` only: pass ``{**LINEAR, ...}``
    to keep the ids. A subprocess inheriting the environment reads it too.
    """
    stack = contextlib.ExitStack()
    case.addCleanup(stack.close)
    return stack.enter_context(applied(values))


@contextlib.contextmanager
def applied(values: dict[str, Any] | None = None) -> Iterator[Path]:
    """:func:`use` for the ``with`` block alone, for a helper no case owns."""
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "dev.toml"
        path.write_text(
            dev_config.render_toml({**SAFE, **(values or {})}), encoding="utf-8"
        )
        with (
            mock.patch.dict(os.environ, {dev_config.ENV_OVERRIDE: str(path)}),
            mock.patch.object(dev_config, "_default", dev_config.DevConfig(path=path)),
        ):
            yield path
