#!/usr/bin/env python3
# cspell:word ftruncate
# cspell:word getrusage
# cspell:word pcpu
# cspell:word RDWR
# cspell:word RUSAGE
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

* **The number** is ``gate.slots`` in the dev config (``dev_config.py``),
  read at each run (a change needs no relaunch): default ``4``, also taken
  with a note when the file cannot be read; ``"off"`` turns slots off; zero
  or anything that is not a whole number is refused by name.
* **Waiting** sleeps between attempts (no CPU spent) and prints one line on
  the first miss and one every :data:`REPORT_S` seconds after: that it is
  waiting, for how long so far, and which worktrees hold the slots. Locks are
  not granted in arrival order, so a run can wait through several others; a
  holder that hangs keeps its slot while it lives, and the line names it.
* **Nesting**: the holder exports ``DROPSET_GATE_SLOT_HELD`` (the slot's path) to
  its children, and a run that finds it set takes no slot, so the gate's own
  ``make tools-tests`` never waits on the gate's slot.

Usage::

    python3 .claude/tools/gate_slots.py run [--measure] -- make lint
    python3 .claude/tools/gate_slots.py status

``run`` exits with the command's status and ``status`` with 0; either exits
2 on a refused ``gate.slots``. ``--measure`` prints one
``gate-slots: measured`` line when the command ends: its wall time, CPU
time, mean cores (the CPU time of the reaped descendants, the sampler's own
``ps`` runs included, over the wall) and peak cores (the highest
per-second ``ps`` sample of the command's process tree), the figure the
operator sets ``gate.slots`` from.
``--state-dir`` overrides the substrate directory (the tests' seam).
Standard library only (``docs/conventions/skill-tooling.md``). Tests:
``tests/test_gate_slots.py``, via ``make tools-tests``.
"""

from __future__ import annotations

import argparse
import contextlib
import fcntl
import os
import resource
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Callable, Iterator, MutableMapping, TextIO

import dev_config
import machine_load
import time_by_cause

SLOTS_KEY = "gate.slots"
#: Its committed default; the manifest row's ``default`` must equal it.
SLOTS_DEFAULT = 4
HELD_ENV = "DROPSET_GATE_SLOT_HELD"
OFF = "off"
SUBDIR = "gate-slots"
POLL_S = 2.0
REPORT_S = 60.0


class SlotConfigError(ValueError):
    pass


class SlotAbandoned(Exception):
    """The wait for a slot was given up: no slot is held."""


def slot_count() -> int | None:
    """``gate.slots`` from the dev config as a count, or ``None`` when slots
    are off. An unreadable dev config takes :data:`SLOTS_DEFAULT` with a
    note on stderr, so a heavy run stays bounded and every ``make`` target
    still runs on a machine with no file."""
    try:
        raw = dev_config.get("gate.slots")
    except dev_config.DevConfigError as err:
        print(
            f"gate-slots: {err}; using {SLOTS_DEFAULT} for {SLOTS_KEY}",
            file=sys.stderr,
        )
        return SLOTS_DEFAULT
    if raw == OFF:
        return None
    if isinstance(raw, int) and not isinstance(raw, bool) and raw >= 1:
        return raw
    raise SlotConfigError(
        f"{SLOTS_KEY}={raw!r} is refused: set a whole number of at least 1, "
        f"or {OFF!r} to turn slots off"
    )


def slot_dir(state_dir: Path | None = None) -> Path:
    return (state_dir or machine_load.default_state_dir()) / SUBDIR


def slot_path(directory: Path, i: int) -> Path:
    return directory / f"slot-{i}.lock"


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
    except BaseException:
        os.close(fd)
        raise
    return fd


def _held_by_ancestor(value: str) -> bool:
    """Whether ``DROPSET_GATE_SLOT_HELD``'s slot is really locked. A stale
    value (a shell opened inside a finished run) names a slot anyone can
    take, and must not turn slots off for everything started from it."""
    path = Path(value)
    if not path.exists():
        return False
    fd = _try(path)
    if fd is None:
        return True
    os.close(fd)
    return False


def holders(directory: Path, count: int) -> list[str]:
    """The holder text of each slot currently locked by another process."""
    held = []
    for i in range(count):
        path = slot_path(directory, i)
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
    env: MutableMapping[str, str] | None = None,
    state_dir: Path | None = None,
    name: str | None = None,
    out: TextIO | None = None,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
    abandon: Callable[[], bool] | None = None,
    report: dict | None = None,
) -> Iterator[Path | None]:
    """Hold one slot for the ``with`` body, exporting it in ``env``. A
    ``report`` dict gets ``slot_wait_s``, the whole seconds waited, once a
    slot is taken.

    Yields the slot's path, or ``None`` when no slot was taken (slots off, or
    an ancestor really holds the slot ``DROPSET_GATE_SLOT_HELD`` names; a
    stale value is ignored). Raises :class:`SlotConfigError` before any wait
    on a refused count, and :class:`SlotAbandoned` when ``abandon``, asked
    after each miss, answers ``True`` (the gate's remote run settled while
    the local side waited)."""
    env = os.environ if env is None else env
    inherited = env.get(HELD_ENV)
    if inherited and _held_by_ancestor(inherited):
        yield None
        return
    count = slot_count()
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
            path = slot_path(directory, i)
            fd = _try(path)
            if fd is None:
                continue
            if report is not None:
                report["slot_wait_s"] = round(clock() - began)
            try:
                os.ftruncate(fd, 0)
                os.write(fd, (label + "\n").encode())
                env[HELD_ENV] = str(path)
                yield path
            finally:
                if inherited:
                    env[HELD_ENV] = inherited
                else:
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
        if abandon is not None and abandon():
            raise SlotAbandoned()
        sleep(POLL_S)


def tree_cores(table: str, root: int) -> float:
    """The cores ``root`` and its descendants use, from a
    ``ps -o pid=,ppid=,pcpu=`` table (macOS's ``%cpu`` is a decaying average,
    so a sample smooths)."""
    children: dict[int, list[int]] = {}
    pcpu: dict[int, float] = {}
    for line in table.splitlines():
        parts = line.split()
        if len(parts) != 3:
            continue
        try:
            pid, ppid, cpu = int(parts[0]), int(parts[1]), float(parts[2])
        except ValueError:
            continue
        children.setdefault(ppid, []).append(pid)
        pcpu[pid] = cpu
    total, stack, seen = 0.0, [root], set()
    while stack:
        pid = stack.pop()
        if pid in seen:
            continue
        seen.add(pid)
        total += pcpu.get(pid, 0.0)
        stack.extend(children.get(pid, []))
    return total / 100


class CoreMeter:
    """The cores this process's tree uses between :meth:`start` and
    :meth:`stop`, for a ``with`` body that is not a command to wrap (the
    local gate). Samples from a thread that lives only for the body, never
    beyond it. ``figures`` is ``{"mean_cores", "peak_cores"}`` once stopped;
    the mean is the reaped children's CPU time over the wall, the peak the
    highest sampled tree reading (the sampler's own ``ps`` is in the tree)."""

    def __init__(self, interval: float = 1.0) -> None:
        self.interval = interval
        self.figures: dict[str, float] = {}
        self._peak = 0.0
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._sample, daemon=True)

    def _sample(self) -> None:
        while not self._stop.is_set():
            table = subprocess.run(
                ["ps", "-A", "-o", "pid=,ppid=,pcpu="],
                capture_output=True,
                text=True,
                check=False,
            ).stdout
            self._peak = max(self._peak, tree_cores(table, os.getpid()))
            self._stop.wait(self.interval)

    def start(self) -> None:
        self._before = resource.getrusage(resource.RUSAGE_CHILDREN)
        self._began = time.monotonic()
        self._thread.start()

    def stop(self) -> None:
        if self.figures or self._stop.is_set():
            return
        self._stop.set()
        self._thread.join()
        wall = time.monotonic() - self._began
        after = resource.getrusage(resource.RUSAGE_CHILDREN)
        cpu = (after.ru_utime - self._before.ru_utime) + (
            after.ru_stime - self._before.ru_stime
        )
        self.figures = {
            "mean_cores": round(cpu / max(wall, 1e-9), 1),
            "peak_cores": round(self._peak, 1),
        }


def measured(cmd: list[str], interval: float = 1.0) -> tuple[int, str]:
    """Run ``cmd``, sampling its process tree: ``(status, summary line)``.
    The mean is the reaped descendants' CPU time over the wall (the sampler's
    own ``ps`` runs included; a process that outlives its parent or a server
    outside the tree is missed); the peak is the highest sampled ``ps`` reading of
    the command's own tree, which the sampler is not part of."""
    before = resource.getrusage(resource.RUSAGE_CHILDREN)
    began = time.monotonic()
    proc = subprocess.Popen(cmd)
    peak, samples = 0.0, 0
    while proc.poll() is None:
        table = subprocess.run(
            ["ps", "-A", "-o", "pid=,ppid=,pcpu="],
            capture_output=True,
            text=True,
            check=False,
        ).stdout
        peak = max(peak, tree_cores(table, proc.pid))
        samples += 1
        time.sleep(interval)
    wall = time.monotonic() - began
    after = resource.getrusage(resource.RUSAGE_CHILDREN)
    cpu = (after.ru_utime - before.ru_utime) + (after.ru_stime - before.ru_stime)
    return proc.returncode, (
        f"gate-slots: measured exit={proc.returncode} wall={wall:.0f}s "
        f"cpu={cpu:.0f}s mean={cpu / max(wall, 1e-9):.1f} cores "
        f"peak={peak:.1f} cores samples={samples}"
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--state-dir", type=Path, default=None)
    sub = parser.add_subparsers(dest="verb", required=True)
    run = sub.add_parser("run", help="hold a slot while running a command")
    run.add_argument(
        "--measure",
        action="store_true",
        help="print the command's mean and peak cores when it ends",
    )
    run.add_argument(
        "--label",
        default=None,
        help="record the command's wall time under this label (time_by_cause)",
    )
    run.add_argument("cmd", nargs=argparse.REMAINDER)
    sub.add_parser("status", help="print the slot count and the holders")
    opts = parser.parse_args(argv)
    try:
        count = slot_count()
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
    # Nested means inside a holder's slot: with `gate.slots` off no holder
    # exports the marker, so a gate's own tools' tests read as bare and the
    # table counts them in both local checks and the tools' tests row.
    held = os.environ.get(HELD_ENV, "")
    nested = bool(held) and _held_by_ancestor(held)
    with hold(state_dir=opts.state_dir):
        began = time.monotonic()
        if not opts.measure:
            status = subprocess.run(cmd, check=False).returncode
        else:
            status, line = measured(cmd)
            print(line, flush=True)
        if opts.label:
            # The slot wait is outside this: only the command's own wall.
            time_by_cause.record(
                opts.label,
                time.monotonic() - began,
                status,
                opts.state_dir,
                nested=nested,
            )
        return status


if __name__ == "__main__":
    raise SystemExit(main())
