#!/usr/bin/env python3
"""Refuse a review artifact written directly into a shared temp root.

Every session on the machine shares ``/tmp`` (``/private/tmp`` on macOS),
``/var/tmp`` and the per-user ``tempfile.gettempdir()``. A review file named
``lens-completeness.md`` or ``review-diff.txt`` written straight into one of
them collides with a sibling session's file at the same path: one review's
``Write`` reported "updated" on a sibling's lens material and cost about ten
turns to unpick. So the tools that write review artifacts (``review_diff.py``,
``lens_preamble.py``) refuse an ``--out`` whose **parent** is a shared root.
A session-keyed subdirectory beneath one (``/tmp/eng-123/…``) passes, but the
directory a task session should use is ``.claude/scratch/`` in its own
worktree: git-ignored, never shared, and — unlike any temp root or the harness
scratchpad — still there after an overnight resume. The refusal names it.
(``/tmp`` can be cleared during a multi-day park, and the resumed session then
rewrites what it lost; one refused a hand-written stand-in for its vanished
facts file.)

**A session never chooses a path for a working file; it asks this tool.**
``session_dir()`` (the ``dir`` subcommand) is that directory, created
owner-only:

* in a linked worktree, ``.claude/scratch/`` under its top level, which lives
  as long as the worktree does;
* in the base checkout, ``.claude/scratch/<session>/``. Several sessions run
  there at once (the scheduler, the curator, the auditor, a chore), so one
  shared directory would be each other's to overwrite. The key is the
  session's own id, ``$CLAUDE_SESSION_ID``: every launch verb exports it, and a
  base-checkout verb derives it from its topic (``_dropset_topic_sid`` in
  ``.claude/shell/init.zsh``), so a parked session reopened by the same verb
  resumes under the same id and gets the same directory back. ``--session``
  overrides it; with neither, the tool refuses rather than guess.

The startup purge's dry run (``prune_conversations.py``, its ``scratch``
bucket) lists a base-checkout session's directory once nothing under it was
written for 7 days, and the auditor's purge ask removes it; a worktree's goes
with the worktree. ``review_diff.py``,
``lens_preamble.py`` and ``init_pr_bootstrap.py`` write to the same
directory when their out path is not given (``default_out``).

Usage::

    python3 .claude/tools/scratch_path.py dir [--session <key>]

Standard library only; tests live in ``tests/test_scratch_path.py``.
"""

from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
import tempfile
from collections.abc import Mapping
from pathlib import Path

# The roots every session shares. `tempfile.gettempdir()` is added at call
# time, since it reads the environment.
SHARED_ROOTS = ("/tmp", "/private/tmp", "/var/tmp")

# A task session's own scratch, relative to its worktree root (git-ignored).
TASK_SCRATCH = ".claude/scratch"
SCRATCH_DIR = Path(TASK_SCRATCH)

# The variable every launch verb exports, keying a base-checkout session.
SESSION_ENV = "CLAUDE_SESSION_ID"
# One path segment: a UUID, or a hand-given name like `curate-12-10`.
SESSION_KEY_RE = re.compile(r"[A-Za-z0-9._-]+")


def toplevel(cwd: str | Path | None = None) -> Path:
    """The checkout's top level, or ``cwd`` itself outside a git tree."""
    here = Path(cwd) if cwd is not None else Path.cwd()
    try:
        done = subprocess.run(
            ["git", "rev-parse", "--show-toplevel"],
            cwd=here,
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return here
    top = done.stdout.strip()
    return Path(top) if done.returncode == 0 and top else here


def scratch_dir(cwd: str | Path | None = None) -> Path:
    """This worktree's scratch directory, created owner-only if absent."""
    path = toplevel(cwd) / SCRATCH_DIR
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    return path


def is_base_checkout(cwd: str | Path | None = None) -> bool:
    """Whether ``cwd`` is in a repo's main checkout rather than a linked
    worktree: there ``--git-dir`` is the common directory itself."""
    here = Path(cwd) if cwd is not None else Path.cwd()
    try:
        done = subprocess.run(
            ["git", "rev-parse", "--absolute-git-dir", "--git-common-dir"],
            cwd=here,
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    lines = done.stdout.split()
    if done.returncode != 0 or len(lines) != 2:
        return False
    git_dir, common = Path(lines[0]), Path(lines[1])
    if not common.is_absolute():
        common = here / common
    return git_dir.resolve() == common.resolve()


def session_key(
    explicit: str | None = None, environ: Mapping[str, str] | None = None
) -> str | None:
    """The base-checkout session's directory name: ``explicit``, else
    ``$CLAUDE_SESSION_ID``, else ``None``. Refused (``ValueError``) when it
    is not a single safe path segment, so a key can never climb out of the
    scratch root."""
    env = os.environ if environ is None else environ
    key = (explicit or env.get(SESSION_ENV, "")).strip()
    if not key:
        return None
    if not SESSION_KEY_RE.fullmatch(key) or key.strip(".") == "":
        raise ValueError(f"session key {key!r} is not a single path segment")
    return key


def session_dir(
    cwd: str | Path | None = None,
    session: str | None = None,
    environ: Mapping[str, str] | None = None,
) -> Path:
    """This session's own scratch directory, created owner-only.

    A linked worktree's is its ``.claude/scratch/`` (``session`` is
    ignored: the worktree is already the session's). A base checkout's is
    ``.claude/scratch/<key>/`` (:func:`session_key`); with no key it is
    refused (``ValueError``) rather than shared."""
    if not is_base_checkout(cwd):
        return scratch_dir(cwd)
    key = session_key(session, environ)
    if key is None:
        raise ValueError(
            "no session key in the base checkout, where concurrent sessions "
            f"would share one scratch directory — ${SESSION_ENV} is unset (a "
            "launch verb exports it); pass --session <key>"
        )
    path = scratch_dir(cwd) / key
    # A link would aim the session elsewhere, past the purge (which skips
    # links); a file of the key's name would make `mkdir` raise.
    if path.is_symlink() or (path.exists() and not path.is_dir()):
        raise ValueError(f"{path} exists and is not a directory — pass another key")
    path.mkdir(mode=0o700, exist_ok=True)
    return path


def default_out(name: str, cwd: str | Path | None = None) -> Path:
    """``name`` in this session's scratch directory (:func:`session_dir`),
    refused (``ValueError``) in a base checkout with no session key."""
    return session_dir(cwd) / name


def _resolved(path: Path) -> Path:
    try:
        return path.expanduser().resolve()
    except OSError:
        return path.expanduser().absolute()


def shared_roots() -> set[Path]:
    """The shared temp roots, resolved (so ``/tmp`` and ``/private/tmp`` agree)."""
    return {_resolved(Path(p)) for p in (*SHARED_ROOTS, tempfile.gettempdir())}


def shared_root_refusal(out: str | Path, flag: str = "--out") -> str | None:
    """Why ``out`` must not be written, or ``None`` when it may be.

    Refused only when the file sits **directly** in a shared root; anything
    deeper is taken to be a session-private directory.
    """
    parent = _resolved(Path(out)).parent
    if parent not in shared_roots():
        return None
    return (
        f"{flag} {out} is directly under the shared temp root {parent}, where a "
        "sibling session's file of the same name is overwritten; write it to "
        f"<scratch>/{Path(out).name} instead, <scratch> being the "
        "session-private directory `scratch_path.py dir` prints, which also "
        "survives a resume"
    )


def run(argv: list[str], environ: Mapping[str, str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="scratch_path.py", description="Print this session's scratch."
    )
    sub = parser.add_subparsers(dest="command", required=True)
    cmd = sub.add_parser("dir", help="print the directory, creating it")
    cmd.add_argument("--session", help=f"the key (default ${SESSION_ENV})")
    cmd.add_argument("--cwd", help="the checkout to resolve (default: here)")
    args = parser.parse_args(argv)
    try:
        path = session_dir(args.cwd, args.session, environ)
    except ValueError as e:
        print(f"scratch_path: {e}", file=sys.stderr)
        return 2
    print(path)
    return 0


def main() -> int:
    return run(sys.argv[1:])


if __name__ == "__main__":
    sys.exit(main())
