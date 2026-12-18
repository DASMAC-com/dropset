"""The tools test package. Importing it pins the dev config to a committed
fixture (``dev_config_fixture.pin``), so no test reads the operator's own
file: iTerm automation is off there (``iterm.disabled``), so no test can
open, type into or tint a real tab. The pin is vouched for to every
subprocess that inherits the environment (a case passing its own ``env=``
without it gets none, and its child's read is refused).

It also sets two switches in the environment for the whole run:

- ``DROPSET_ITERM_DISABLED``, kept beside the fixture's ``iterm.disabled`` for
  the suites that still assert the variable in a child's environment.
- ``GIT_CONFIG_GLOBAL`` pointed at ``locked_signer.gitconfig``: signing on,
  with a signer that always fails. A fixture repository that would sign fails
  on every machine and on CI alike, and the developer's own signer is never
  asked."""

import os
from pathlib import Path

from . import dev_config_fixture

os.environ["DROPSET_ITERM_DISABLED"] = "1"
os.environ["GIT_CONFIG_GLOBAL"] = str(
    Path(__file__).resolve().with_name("locked_signer.gitconfig")
)
dev_config_fixture.pin(dev_config_fixture.RUN)
