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
``absent``
    It adds one, and the body carries none (a ``FAIL`` or ``SKIP`` line is
    not one). Exit 1: report it as a finding.
``hold``
    The body file or the diff could not be read. Exit 2: unanswered, never
    clean.

Today only a release PR takes a staging turn, so a non-release PR adding a
migration cannot produce the line: the finding stands, and the PR says so.

Stdlib only.
"""

from __future__ import annotations

import argparse
import re
import subprocess
import sys

MIGRATIONS_DIR = "node/migrations/"
DEFAULT_BASE = "origin/main"
# The tool's own line, alone at a line's start (indent or a list or quote
# marker allowed), so a placeholder in a comment or a mention in a code
# span does not pass.
_PASS = re.compile(r"^[ \t>*+-]*(?:\d+\.[ \t]*)?REHEARSE-REVERT PASS:", re.M)


def node_migrations(paths: list[str]) -> list[str]:
    """The migration files among ``paths``; the seeds' subdirectory is not one."""
    return [p for p in paths if p.startswith(MIGRATIONS_DIR) and p.endswith(".sql")
            and "/" not in p[len(MIGRATIONS_DIR):]]  # fmt: skip


def check(added: list[str], body: str) -> tuple[str, str, int]:
    """(verdict, detail, exit) for the added paths and the PR body."""
    migrations = node_migrations(added)
    if not migrations:
        return "no-migration", "the branch adds no node migration", 0
    names = ", ".join(sorted(migrations))
    if _PASS.search(body):
        return "present", f"{names}; the body carries REHEARSE-REVERT PASS", 0
    return ("absent", f"{names}; the body carries no REHEARSE-REVERT PASS line: "
            "run node_deploy.py rehearse-revert staging in the staging turn and "
            "paste its line", 1)  # fmt: skip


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


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--body", required=True, help="the PR body, as a file")
    parser.add_argument("--base", default=DEFAULT_BASE)
    args = parser.parse_args(argv)
    try:
        with open(args.body, encoding="utf-8") as handle:
            body = handle.read()
        added = added_paths(args.base)
    except (OSError, RuntimeError) as exc:
        print(f"rehearse-revert-check | hold | could not read: {exc}")
        return 2
    verdict, detail, code = check(added, body)
    print(f"rehearse-revert-check | {verdict} | {detail}")
    return code


if __name__ == "__main__":
    sys.exit(main())
