"""The hermetic child environment every zsh-driven suite here spawns under.

Each `test_*.py` that sources the real `init.zsh` used to build its own child
env from `os.environ` minus a hand-kept tuple of names, so isolation drifted
between suites: one isolated `CLAUDE_CONFIG_DIR`, a sibling did not, and when
`plan` gained a transcript-existence check the sibling found the operator's live
transcript, passed locally and failed on CI, which has none. The rule now lives
once: scrub every family a launcher reads operator state from, and point the
transcript tree at a scratch dir the caller owns. A new launcher read of one of
those families therefore cannot pass locally on the operator's state.

Not a `test_*` module, so discovery skips it; the suites import it bare, since
`unittest discover -s .claude/scripts` puts this directory on `sys.path`.
"""

from __future__ import annotations

import os
import tempfile
from collections.abc import Mapping
from pathlib import Path

#: Holds the `du` that refuses any path outside the temp root; first on PATH.
GUARD_BIN = Path(__file__).resolve().parent / "guard_bin"

#: Every inherited name with one of these prefixes is dropped: the runtime config
#: and helper state (`DS_*`, `_DS_*`), the model pins (`ANTHROPIC_*`,
#: `CLAUDE_CODE_*`), the AWS session and Bedrock token (`AWS_*`), and the
#: 1Password CLI's session and account (`OP_*`).
SCRUBBED_PREFIXES = ("DS_", "_DS_", "ANTHROPIC_", "AWS_", "CLAUDE_CODE_", "OP_")

#: Single names outside those families that change what a launcher does.
SCRUBBED_NAMES = ("CLAUDE_CONFIG_DIR", "ENABLE_PROMPT_CACHING_1H")


def hermetic_env(
    claude_home: str | Path,
    *also_scrub: str,
    env: Mapping[str, str] | None = None,
) -> dict[str, str]:
    """`os.environ` with the operator's state removed, ready for `subprocess`.

    `claude_home` becomes `CLAUDE_CONFIG_DIR`, so no case sees real transcripts,
    and `ZDOTDIR`, so no operator `.zshenv` runs; it need not exist, and must
    not hold a `.zshenv`. The system `/etc/zshenv` still runs, by design: no
    variable or flag of a `zsh -c` child can skip it, and it is not where an
    operator's runtime config lives. `also_scrub` names a suite's own extra variables (the
    cargo pool's `CARGO_*`, say). `env` is applied last and wins over all of it,
    which is how a case sets a `DS_*` knob it means to test. `DS_ITERM_DISABLED`
    is forced on so no case can reach a real iTerm tab (`iterm_api.DISABLED_ENV`),
    and `DS_SECRETS_VERIFY=0` so no launch runs the network secrets probe.
    One thing outranks `env`: `GUARD_BIN` is prepended to whatever PATH results,
    so a `du` of any path outside the temp root is refused before it walks.
    """
    drop = set(SCRUBBED_NAMES) | set(also_scrub)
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
    child["DS_ITERM_DISABLED"] = "1"
    # No launch may reach the network for the secrets probe; a case testing
    # the gate itself sets it back through `env`.
    child["DS_SECRETS_VERIFY"] = "0"
    child.update(env or {})
    # After `env`, so a case that rebuilds PATH still reaches the guard first:
    # no case may walk the operator's disk with `du` (`guard_bin/du`).
    child["PATH"] = os.pathsep.join([str(GUARD_BIN), child.get("PATH", "")])
    child["DS_DU_GUARD_ROOT"] = os.path.realpath(tempfile.gettempdir())
    return child
