#!/usr/bin/env python3
"""Does a PR adding a node migration carry its revert rehearsal's verdict?

A node migration is proved revertible on the staging clone before it reaches
prod (``node_deploy.py rehearse-revert staging``, ``docs/node-deploy.md``),
and the PR carries the ``REHEARSE-REVERT PASS`` line in its description.
GitHub Actions hold no AWS identity, so no required check can run it: this is
the review's look, run by ``review-pr`` over the body file it scans.

Usage::

    python3 .claude/tools/rehearse_revert_check.py --body <body.md>

One line on stdout, ``rehearse-revert-check | <verdict> | <detail>``:

``no-migration``
    The branch adds no file directly under ``node/migrations/``. Exit 0.
``present``
    It adds one, and the body carries a ``REHEARSE-REVERT PASS`` line. Exit 0.
``skipped``
    It adds one and the body carries no such line, but the node has never
    been deployed (``node.deployed`` in the dev config is false, its
    default), so there is no staging clone to rehearse against. Exit 0; the
    PR must say in its description that it merges under the skip, which
    the review confirms (this check does not read for it).
``absent``
    It adds one, the node has been deployed, and the body carries no pass
    line (a ``FAIL`` or ``SKIP`` line is not one). Exit 1: report it as a
    finding.
``hold``
    The body file, the diff or the dev config could not be read. Exit 2:
    unanswered, never clean.

Every PR adding a node migration takes a staging turn, release or not
(``docs/conventions/node-staging.md``, "Which PRs take a turn"); setting
``node.deployed = true`` after the node's first deploy is what makes the
check bind.

Stdlib only.
"""

from __future__ import annotations

import argparse
import re
import subprocess
import sys
from typing import Callable

import dev_config

MIGRATIONS_DIR = "node/migrations/"
DEFAULT_BASE = "origin/main"
DEPLOYED_KEY = "node.deployed"
# The tool's own line, alone at a line's start (indent or a list or quote
# marker allowed), so a placeholder in a comment or a mention in a code
# span does not pass.
_PASS = re.compile(r"^[ \t>*+-]*(?:\d+\.[ \t]*)?REHEARSE-REVERT PASS:", re.M)


def node_migrations(paths: list[str]) -> list[str]:
    """The migration files among ``paths``; the seeds' subdirectory is not one."""
    return [p for p in paths if p.startswith(MIGRATIONS_DIR) and p.endswith(".sql")
            and "/" not in p[len(MIGRATIONS_DIR):]]  # fmt: skip


def check(added: list[str], body: str,
          deployed: Callable[[], bool]) -> tuple[str, str, int]:  # fmt: skip
    """(verdict, detail, exit) for the added paths and the PR body.

    ``deployed`` is asked only when a migration is added and the body carries
    no pass line, so the other verdicts never depend on the dev config.
    """
    migrations = node_migrations(added)
    if not migrations:
        return "no-migration", "the branch adds no node migration", 0
    names = ", ".join(sorted(migrations))
    if _PASS.search(body):
        return "present", f"{names}; the body carries REHEARSE-REVERT PASS", 0
    if not deployed():
        return ("skipped", f"{names}; the node has never been deployed "
                f"({DEPLOYED_KEY} is false), so there is no staging clone to "
                "rehearse against: state in the description that the PR "
                "merges under the skip", 0)  # fmt: skip
    return ("absent", f"{names}; the body carries no REHEARSE-REVERT PASS line: "
            "run node_deploy.py rehearse-revert staging in the staging turn and "
            "paste its line", 1)  # fmt: skip


def read_deployed() -> bool:
    """The dev config's ``node.deployed``; a bad file raises DevConfigError."""
    return dev_config.get("node.deployed") is True


def added_paths(base: str) -> list[str]:
    proc = subprocess.run(
        # --no-renames: a migration renumbered or copied from another file
        # is still a new one.
        ["git", "diff", "--name-only", "--no-renames", "--diff-filter=A",
         f"{base}...HEAD", "--",
         MIGRATIONS_DIR],
        capture_output=True, text=True, check=False,
    )  # fmt: skip
    if proc.returncode != 0:
        raise RuntimeError(proc.stderr.strip() or f"git diff exited {proc.returncode}")
    return [ln for ln in proc.stdout.splitlines() if ln.strip()]


def main(argv: list[str] | None = None,
         deployed: Callable[[], bool] = read_deployed) -> int:  # fmt: skip
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--body", required=True, help="the PR body, as a file")
    parser.add_argument("--base", default=DEFAULT_BASE)
    args = parser.parse_args(argv)
    try:
        with open(args.body, encoding="utf-8") as handle:
            body = handle.read()
        added = added_paths(args.base)
        verdict, detail, code = check(added, body, deployed)
    except (OSError, RuntimeError, dev_config.DevConfigError) as exc:
        print(f"rehearse-revert-check | hold | could not read: {exc}")
        return 2
    print(f"rehearse-revert-check | {verdict} | {detail}")
    return code


if __name__ == "__main__":
    sys.exit(main())
