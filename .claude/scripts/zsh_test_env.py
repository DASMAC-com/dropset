"""The hermetic child environment every zsh-driven suite here spawns under.

Each `test_*.py` that sources the real `init.zsh` used to build its own child
env from `os.environ` minus a hand-kept tuple of names, so isolation drifted
between suites: one isolated `CLAUDE_CONFIG_DIR`, a sibling did not, and when
`schedule` gained a transcript-existence check the sibling found the operator's live
transcript, passed locally and failed on CI, which has none. The rule now lives
once: scrub every family a launcher reads operator state from, and point the
transcript tree at a scratch dir the caller owns. A new launcher read of one of
those families therefore cannot pass locally on the operator's state.

Not a `test_*` module, so discovery skips it; the suites import it bare, since
`unittest discover -s .claude/scripts` puts this directory on `sys.path`.
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
from collections.abc import Mapping
from pathlib import Path
from typing import Any

#: Holds the `du` that refuses any path outside the temp root; first on PATH.
GUARD_BIN = Path(__file__).resolve().parent / "guard_bin"

_TOOLS = Path(__file__).resolve().parents[1] / "tools"
sys.path.insert(0, str(_TOOLS))
import dev_config  # noqa: E402

#: Every inherited name with one of these prefixes is dropped: helper state and
#: the old config names (`DROPSET_*`, `_DROPSET_*`), the model pins (`ANTHROPIC_*`,
#: `CLAUDE_CODE_*`), the AWS session and Bedrock token (`AWS_*`), and the
#: 1Password CLI's session and account (`OP_*`).
SCRUBBED_PREFIXES = (
    "DROPSET_",
    "_DROPSET_",
    "ANTHROPIC_",
    "AWS_",
    "CLAUDE_CODE_",
    "OP_",
)

#: Single names outside those families that change what a launcher does.
SCRUBBED_NAMES = ("CLAUDE_CONFIG_DIR", "ENABLE_PROMPT_CACHING_1H")

_MANIFEST = json.loads(
    (_TOOLS.parent / "config" / "dev.manifest.json").read_text(encoding="utf-8")
)

#: Every retired config name the dev config manifest lists, whatever its prefix
#: (`DROPSET_*`, `LINEAR_*`): config is read from the fixture file alone.
CONFIG_NAMES = frozenset(_MANIFEST["retired"])

#: Every environment name the manifest says a launcher sets (a Linear key, a
#: GitHub token, the plan date): a live one in the parent must not reach a
#: child, so a suite that wants one sets it after the scrub, through `env`.
LAUNCHER_SET_NAMES = frozenset(
    row["name"] for row in _MANIFEST["environment"] if row["kind"] == "launcher-set"
)

#: The fixture every case starts from: no case can reach a real iTerm tab, and
#: no launch runs the network secrets probe (a case testing the gate sets it
#: back through `config`). It also states the board roles' required tier and
#: default substrate, so a case refusing on one passes "" for it.
BASE_CONFIG = {
    "iterm.disabled": True,
    "fleet.secrets_verify": False,
    "tier.schedule": "advisor",
    "tier.curate": "advisor",
    "tier.audit": "executor",
    "substrate.schedule": "bedrock",
    "substrate.curate": "bedrock",
    "substrate.audit": "anthropic",
}


def typed_config(entries: Mapping[str, str]) -> dict[str, Any]:
    """Dotted-key entries written as text (`"16"`, `"1"`, packed rate lines)
    as the fixture's typed values, by the reader's own conversion. `""` leaves
    the key unset, which is how a case exercises a refusal."""
    rows = dev_config.load_manifest(dev_config.default_manifest())
    return {
        key: dev_config.from_text(rows[key], text) if text != "" else None
        for key, text in entries.items()
    }


def write_config(path: str | Path, config: Mapping[str, Any]) -> Path:
    """Write `config` (dotted key -> value, typed as the reader types it) as a
    dev config file at `path`. A `None` value leaves the key unset."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    values = {k: v for k, v in config.items() if v is not None}
    path.write_text(dev_config.render_toml(values), encoding="utf-8")
    return path


def hermetic_env(
    claude_home: str | Path,
    *also_scrub: str,
    env: Mapping[str, str] | None = None,
    config: Mapping[str, Any] | None = None,
) -> dict[str, str]:
    """`os.environ` with the operator's state removed, ready for `subprocess`.

    `claude_home` becomes `CLAUDE_CONFIG_DIR`, so no case sees real transcripts,
    and `ZDOTDIR`, so no operator `.zshenv` runs; it is created if absent, and
    must not hold a `.zshenv`. The system `/etc/zshenv` still runs, by design:
    no variable or flag of a `zsh -c` child can skip it. `also_scrub` names a
    suite's own extra variables (the cargo pool's `CARGO_*`, say). `env` is
    applied last and wins over all of it.

    Config never rides the environment: every old config name and every
    launcher-set name the manifest lists is scrubbed, and
    `BASE_CONFIG` overlaid with `config` (dotted keys, typed values) is written
    to `claude_home/dev.toml`, which `DROPSET_DEV_CONFIG` points the reader at,
    vouched for by this run's held lock (`dev_config.hold_test_run`) so the
    zsh child's reader honours it; `iterm_api.py` reads `iterm.disabled`
    there, and `DROPSET_ITERM_DISABLED` stays forced on beside it for the suites
    that assert the variable. One thing outranks `env`: `GUARD_BIN` is
    prepended to whatever PATH results, so a `du` of any path outside the
    temp root is refused before it walks.
    """
    drop = set(SCRUBBED_NAMES) | set(also_scrub) | CONFIG_NAMES | LAUNCHER_SET_NAMES
    child = {
        name: value
        for name, value in os.environ.items()
        if name not in drop and not name.startswith(SCRUBBED_PREFIXES)
    }
    child["CLAUDE_CONFIG_DIR"] = str(claude_home)
    # zsh sources `$ZDOTDIR/.zshenv` (default `~/.zshenv`) even for `zsh -c`,
    # so an operator `.zshenv` would re-export what the scrub just removed.
    # The scratch dir holds no `.zshenv`, so pointing ZDOTDIR there skips it.
    child["ZDOTDIR"] = str(claude_home)
    fixture = write_config(
        Path(claude_home) / "dev.toml", {**BASE_CONFIG, **(config or {})}
    )
    child[dev_config.ENV_OVERRIDE] = str(fixture)
    child[dev_config.RUN_ENV] = str(dev_config.hold_test_run())
    child["DROPSET_ITERM_DISABLED"] = "1"
    child.update(env or {})
    # After `env`, so a case that rebuilds PATH still reaches the guard first:
    # no case may walk the operator's disk with `du` (`guard_bin/du`).
    child["PATH"] = os.pathsep.join([str(GUARD_BIN), child.get("PATH", "")])
    child["DROPSET_DU_GUARD_ROOT"] = os.path.realpath(tempfile.gettempdir())
    return child
