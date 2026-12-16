"""Fixture git repositories whose own config turns commit signing off.

A test that commits in a temporary repository must not depend on the
host's global `commit.gpgsign` (a locked signer would fail it), so the
repository carries the setting itself and its commits need no
per-command signing flag.
"""

from __future__ import annotations

import subprocess

IDENTITY = (
    ("user.email", "t@example.com"),
    ("user.name", "Test"),
    ("commit.gpgsign", "false"),
    ("tag.gpgsign", "false"),
)


def configure(root: str) -> None:
    """Give the repository at `root` an identity and signing off."""
    for key, value in IDENTITY:
        subprocess.run(
            ["git", "-C", root, "config", key, value],
            check=True,
            capture_output=True,
        )


def init_repo(root: str, branch: str = "main") -> None:
    """`git init` at `root` on `branch`, then `configure` it."""
    subprocess.run(
        ["git", "init", "-q", "-b", branch, root],
        check=True,
        capture_output=True,
    )
    configure(root)
