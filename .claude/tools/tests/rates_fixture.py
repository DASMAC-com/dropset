"""The rate table every pricing test runs against, written to a dev config
file as ``models.rates`` (``session_metrics.RATES_KEY``).

These are test fixtures, not prices: no committed file states a model's real
rate, which lives in the operator's untracked dev config. The figures are
the ones the committed table carried before it moved there, so a test pinning
a session's dollars here proves the move changed no figure.

A module installs the table for all of its tests with::

    from tests import rates_fixture

    def setUpModule():
        rates_fixture.install()

    def tearDownModule():
        rates_fixture.uninstall()

The file also holds the run fixture's Linear ids and iTerm switch, so a
module that installs it keeps both.
"""

from __future__ import annotations

import contextlib
import dataclasses
import os
import tempfile
from pathlib import Path
from typing import Iterator
from unittest import mock

import dev_config
import session_metrics as sm
from tests import dev_config_fixture

FIXTURE = """
claude-opus-5             5.50 27.50 0.55  11.00
claude-opus-5-5           4.40 22.00 0.22  8.80
claude-haiku-5-5          0.11 0.55  0.011 0.22
claude-haiku-4-5-20251001 1.10 5.50  0.11  2.20
claude-fable-5-1          11.00 55.00 0.275 22.00
claude-fable-5-2          8.80 44.00 0.22  17.60
claude-sonnet-5-5         2.20 11.00 0.11  4.40
claude-sonnet-5           2.20 11.00 0.22  4.40
"""

_stack = contextlib.ExitStack()


def as_table(text: str) -> dict[str, dict[str, float]]:
    """The packed lines in ``text`` as a ``models.rates`` table."""
    return {
        model: dataclasses.asdict(rates)
        for model, rates in sm.parse_rates(text)[0].items()
    }


@contextlib.contextmanager
def rates(text: str = FIXTURE, body: str | None = None) -> Iterator[Path]:
    """A dev config whose rate table is ``text``'s lines, read for the
    ``with`` body; ``body`` writes the file verbatim instead (a broken one)."""
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "dev.toml"
        if body is None:
            values = {
                **dev_config_fixture.SAFE,
                **dev_config_fixture.LINEAR,
                sm.RATES_KEY: as_table(text),
            }
            body = dev_config.render_toml(values)
        path.write_text(body, encoding="utf-8")
        with (
            mock.patch.dict(os.environ, {dev_config.ENV_OVERRIDE: str(path)}),
            mock.patch.object(dev_config, "_default", dev_config.DevConfig(path=path)),
        ):
            yield path


def table() -> dict[str, sm.Rates]:
    """The fixture parsed, for a test that needs one model's figures."""
    return sm.parse_rates(FIXTURE)[0]


def install() -> None:
    _stack.enter_context(rates())


def uninstall() -> None:
    _stack.close()
