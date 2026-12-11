"""A dev config fixture for the suites that run the shell init under zsh.

The shell init reads its config through ``dev_config.py shell`` at each point
of use, so a case's config is a file, never the environment. ``shell_env``
splits a case's mapping: a dotted key (``fleet.total``) is a dev config key,
written to a fresh fixture file the child's reader is pointed at; any other
name is the child's environment. Values are written as text (``"16"``,
``"1"``) and typed by the reader's own conversion; ``""`` leaves a key unset,
which is how a case exercises a refusal.

Not a ``test_*`` module, so discovery skips it.
"""

from __future__ import annotations

import atexit
import shutil
import tempfile
from collections.abc import Mapping
from pathlib import Path

import dev_config

#: What every case starts from: no case reaches a real iTerm tab, and no
#: launch runs the network secrets probe (a case testing it sets it back).
BASE = {"iterm.disabled": "1", "fleet.secrets_verify": "0"}

_DIR = Path(tempfile.mkdtemp(prefix="shell-config-"))
atexit.register(shutil.rmtree, _DIR, True)
_ROWS = dev_config.load_manifest(dev_config.default_manifest())
_COUNT = 0


def write(config: Mapping[str, str]) -> Path:
    """A fresh fixture file holding ``BASE`` overlaid with ``config``."""
    global _COUNT
    _COUNT += 1
    values = {}
    for key, text in {**BASE, **config}.items():
        if text != "":
            values[key] = dev_config._from_env(_ROWS[key], text)
    path = _DIR / f"dev-{_COUNT}.toml"
    path.write_text(dev_config.render_toml(values), encoding="utf-8")
    return path


def shell_env(entries: Mapping[str, str]) -> dict[str, str]:
    """The child's environment for ``entries``, its dotted keys moved to a
    fixture file the child's reader honours, vouched for by this run's held
    lock (``dev_config.hold_test_run``)."""
    env = {k: v for k, v in entries.items() if "." not in k}
    path = write({k: v for k, v in entries.items() if "." in k})
    env[dev_config.ENV_OVERRIDE] = str(path)
    env[dev_config.RUN_ENV] = str(dev_config.hold_test_run())
    return env
