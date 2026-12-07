#!/usr/bin/env python3
# cspell:word ftruncate
# cspell:word RDWR
"""Machine-wide slots for the heavy check runs: at most N at once.

The merge gate (``verify_head.py --full``) and a bare ``make tools-tests``
each take one **slot** for their whole run; the abridged forms take none.
Sessions do not know about each other, so without a limit several gates
finishing together fight for the same cores, each runs several times slower,
and the dispatcher's load limit refuses every launch meanwhile. Compilation
is already bounded by the cargo lanes; this bounds the rest (rustdoc, the
test binaries, the frontend checks, the file hooks, the tools tests).

A slot is ``slot-<i>.lock`` under ``gate-slots/`` in the base checkout's
substrate directory, held with ``flock`` for the life of the holding
process, so a killed session frees its slot with no cleanup. The holder
writes its worktree name and pid into the file, for the wait line.

* **The number** is ``DS_GATE_SLOTS``, read at each run (a change needs no
  relaunch): default ``4``; ``off`` turns slots off; zero or anything that is
  not a whole number is refused by name.
* **Waiting** sleeps between attempts (no CPU spent) and prints one line on
  the first miss and one every :data:`REPORT_S` seconds after: that it is
  waiting, for how long so far, and which worktrees hold the slots. Locks are
  not granted in arrival order, so a run can wait through several others; a
  holder that hangs keeps its slot while it lives, and the line names it.
* **Nesting**: the holder exports ``DS_GATE_SLOT_HELD`` (the slot's path) to
  its children, and a run that finds it set takes no slot, so the gate's own
  ``make tools-tests`` never waits on the gate's slot.

Usage::

    python3 .claude/tools/gate_slots.py run -- make tools-tests-inner
    python3 .claude/tools/gate_slots.py status

``run`` exits with the command's status, or 2 on a refused ``DS_GATE_SLOTS``.
``--state-dir`` overrides the substrate directory (the tests' seam).
Standard library only (``docs/conventions/skill-tooling.md``). Tests:
``tests/test_gate_slots.py``, via ``make tools-tests``.
"""

from __future__ import annotations

import argparse
import contextlib
import fcntl
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Callable, Iterator, TextIO

import machine_load

SLOTS_ENV = "DS_GATE_SLOTS"
HELD_ENV = "DS_GATE_SLOT_HELD"
DEFAULT = "4"
OFF = "off"
SUBDIR = "gate-slots"
POLL_S = 2.0
REPORT_S = 60.0


class SlotConfigError(ValueError):
    pass


def slot_count(env) -> int | None:
    """``DS_GATE_SLOTS`` as a count, or ``None`` when slots are off."""
    raw = env.get("DS_GATE_SLOTS", "4").strip()
    if raw == OFF:
        return None
    if raw.isdecimal() and int(raw) >= 1:
        return int(raw)
    raise SlotConfigError(
        f"{SLOTS_ENV}={raw!r} is refused: set a whole number of at least 1, "
        f"or {OFF!r} to turn slots off"
    )


def slot_dir(state_dir: Path | None = None) -> Path:
    return (state_dir or machine_load.default_state_dir()) / SUBDIR


def worktree_name() -> str:
    """This checkout's directory name: the worktree tag, or the base repo's."""
    return Path(__file__).resolve().parents[2].name


def _holder(path: Path) -> str:
    try:
        text = path.read_text().strip()
    except OSError:
        return "?"
    return text or "?"


def _try(path: Path) -> int | None:
    """An fd holding ``path``'s lock, or ``None`` when another process has it."""
    fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o644)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        os.close(fd)
        return None
    return fd


def holders(directory: Path, count: int) -> list[str]:
    """The holder text of each slot currently locked by another process."""
    held = []
    for i in range(count):
        path = directory / f"slot-{i}.lock"
        if not path.exists():
            continue
        fd = _try(path)
        if fd is None:
            held.append(_holder(path))
        else:
            os.close(fd)
    return held


def wait_line(waited: float, held: list[str], count: int) -> str:
    names = ", ".join(held) if held else "none readable"
    return (
        f"gate-slots: waiting {int(waited)}s for one of {count} slot(s); "
        f"held by {names}"
    )


@contextlib.contextmanager
def hold(
    env=None,
    state_dir: Path | None = None,
    name: str | None = None,
    out: TextIO | None = None,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
) -> Iterator[Path | None]:
    """Hold one slot for the ``with`` body, exporting it in ``env``.

    Yields the slot's path, or ``None`` when no slot was taken (slots off, or
    a parent already holds one). Raises :class:`SlotConfigError` before any
    wait on a refused count."""
    env = os.environ if env is None else env
    if env.get(HELD_ENV):
        yield None
        return
    count = slot_count(env)
    if count is None:
        yield None
        return
    out = out or sys.stdout
    directory = slot_dir(state_dir)
    directory.mkdir(parents=True, exist_ok=True)
    label = f"{name or worktree_name()} (pid {os.getpid()})"
    began = clock()
    reported: float | None = None
    while True:
        for i in range(count):
            path = directory / f"slot-{i}.lock"
            fd = _try(path)
            if fd is None:
                continue
            try:
                os.ftruncate(fd, 0)
                os.write(fd, (label + "\n").encode())
                env[HELD_ENV] = str(path)
                yield path
            finally:
                env.pop(HELD_ENV, None)
                os.close(fd)
            return
        now = clock()
        if reported is None or now - reported >= REPORT_S:
            print(
                wait_line(now - began, holders(directory, count), count),
                file=out,
                flush=True,
            )
            reported = now
        sleep(POLL_S)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--state-dir", type=Path, default=None)
    sub = parser.add_subparsers(dest="verb", required=True)
    run = sub.add_parser("run", help="hold a slot while running a command")
    run.add_argument("cmd", nargs=argparse.REMAINDER)
    sub.add_parser("status", help="print the slot count and the holders")
    opts = parser.parse_args(argv)
    try:
        count = slot_count(os.environ)
    except SlotConfigError as exc:
        print(f"gate-slots: {exc}", file=sys.stderr)
        return 2
    if opts.verb == "status":
        if count is None:
            print("gate-slots: off")
            return 0
        held = holders(slot_dir(opts.state_dir), count)
        print(
            f"gate-slots: {len(held)}/{count} held"
            + (f" by {', '.join(held)}" if held else "")
        )
        return 0
    cmd = opts.cmd[1:] if opts.cmd[:1] == ["--"] else opts.cmd
    if not cmd:
        parser.error("run needs a command after --")
    with hold(state_dir=opts.state_dir):
        return subprocess.run(cmd, check=False).returncode


if __name__ == "__main__":
    raise SystemExit(main())
