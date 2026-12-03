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

So **the default scratch directory is per worktree**: ``scratch_dir()`` is
``.claude/scratch/`` under the checkout's top level, owner-only, and it lives as
long as the worktree does. ``review_diff.py``, ``lens_preamble.py`` and
``init_pr_bootstrap.py`` write there when their out path is not given
(``default_out``) — in a linked worktree only. A base checkout hosts several
concurrent sessions, so there the out path stays required.

Standard library only; tests live in ``tests/test_scratch_path.py``.
"""

from __future__ import annotations

import subprocess
import tempfile
from pathlib import Path

# The roots every session shares. `tempfile.gettempdir()` is added at call
# time, since it reads the environment.
SHARED_ROOTS = ("/tmp", "/private/tmp", "/var/tmp")

# A task session's own scratch, relative to its worktree root (git-ignored).
TASK_SCRATCH = ".claude/scratch"
SCRATCH_DIR = Path(TASK_SCRATCH)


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


def default_out(name: str, cwd: str | Path | None = None) -> Path:
    """``name`` in this worktree's scratch directory.

    Refused (``ValueError``) in a base checkout: the scheduler, curator,
    analyst and chore sessions all run there at once, so one shared
    ``brief.md`` would be each other's to overwrite. They pass the out path,
    as they had to before this default existed."""
    if is_base_checkout(cwd):
        raise ValueError(
            f"no default for {name} in the base checkout, where concurrent "
            "sessions share one scratch directory — pass the out path "
            "explicitly (a session-private directory)"
        )
    return scratch_dir(cwd) / name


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
        "sibling session's file of the same name is overwritten; write it to a "
        "session-private directory instead — the worktree's own "
        f"{TASK_SCRATCH}/{Path(out).name}, which also survives a resume"
    )
