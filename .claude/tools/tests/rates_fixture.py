"""The rate table every pricing test runs against, set in the test's own
environment as ``DROPSET_MODEL_RATES`` (``session_metrics.RATES_ENV``).

These are test fixtures, not prices: no committed file states a model's real
rate, which lives in the operator's untracked runtime config. The figures are
the ones the committed table carried before it moved there, so a test pinning
a session's dollars here proves the move changed no figure.

A module installs the table for all of its tests with::

    from tests import rates_fixture

    def setUpModule():
        rates_fixture.install()

    def tearDownModule():
        rates_fixture.uninstall()
"""

from __future__ import annotations

import os
from unittest import mock

import session_metrics as sm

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

_patches: list = []


def rates(text: str = FIXTURE):
    """A patch putting ``text`` in the environment as the rate table."""
    return mock.patch.dict(os.environ, {sm.RATES_ENV: text})


def table() -> dict[str, sm.Rates]:
    """The fixture parsed, for a test that needs one model's figures."""
    return sm.parse_rates(FIXTURE)[0]


def install() -> None:
    patch = rates()
    patch.start()
    _patches.append(patch)


def uninstall() -> None:
    while _patches:
        _patches.pop().stop()
