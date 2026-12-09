"""The tools test package. Importing it sets two switches for the whole run,
inherited by every subprocess that inherits the environment (a case passing
its own ``env=`` gets neither):

- iTerm automation off (``iterm_api.DISABLED_ENV``), so no test can open,
  type into or tint a real tab.
- ``GIT_CONFIG_GLOBAL`` pointed at ``locked_signer.gitconfig``: signing on,
  with a signer that always fails. A fixture repository that would sign fails
  on every machine and on CI alike, and the developer's own signer is never
  asked."""

import os
from pathlib import Path

os.environ["DS_ITERM_DISABLED"] = "1"
os.environ["GIT_CONFIG_GLOBAL"] = str(
    Path(__file__).resolve().with_name("locked_signer.gitconfig")
)
