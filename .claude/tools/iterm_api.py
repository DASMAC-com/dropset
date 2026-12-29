#!/usr/bin/env python3
# cspell:word getppid
"""Drive iTerm2 through its Python API. The one owner of iTerm automation.

Two tab openers, and both now want the same thing: `session_dispatch.py` (open a tab
per dispatched verb and type it) and `fleet_resume.py` (open one tab per
in-flight issue and type a resume verb into each). A third caller signals a
parked tab rather than opening one: `close_session.py` in-process (every
session kind's end: a park, a Done close, `--end`, a chore's pause included; no
tool closes a tab). There is no signal-only CLI: a parked mark on a client left
running is repainted by its own hooks, so a signal without the client's end
never parks. The openers used to reach for
AppleScript; this retires it from the toolbox entirely, which was the point of
consolidating them here rather than letting the second caller grow its own copy.
The one CLI verb, `need`, drives no iTerm at all: it raises the painter's
needs-the-operator flag for the caller's tab (:func:`raise_need`).

So `open_tabs` is the only window-creating entry point. A `open_window` op used to
sit beside it for the dispatcher, on a since-reversed rule that each session got
its own window; the operator ruled on 2026-09-10 that a dispatch belongs in the
dispatching session's window, which left that op with no caller and retired it.

"The dispatching session's window" means the window HOLDING THE CALLER, found
by its tty — never iTerm's current window. Those differ whenever the operator
has moved focus elsewhere, and resolving the focused one put a twelve-verb
dispatch into the window running the demo stack. See :func:`caller_tty`.

WHY A SEPARATE PROCESS. `iterm2` is not stdlib, and the repo's tools convention
is stdlib-only so nothing here needs a pip install. iTerm ships its own Python
environment with `iterm2` already in it, so this module stays importable from
ordinary `python3` and shells out to that interpreter — running THIS SAME FILE
in `--_driver` mode — for the handful of calls that need the library. The
convention holds and the operator installs nothing.

The wire format between the two halves is one JSON request on stdin and one
JSON response on stdout, which keeps the boundary explicit and lets the pure
half be tested without an iTerm anywhere in sight.

BEST EFFORT IS THE BAR. Every entry point reports failure as data rather than
raising, and every caller is expected to carry on and tell the operator what it
could not do. iTerm's API needs the API enabled in settings, needs macOS
Automation permission, and breaks on some iTerm upgrades; over SSH it does
nothing useful at all. None of that may be allowed to take down the tool that
was merely trying to open a tab.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

#: Where iTerm keeps the Python environments it ships. Each version directory is
#: a full interpreter; the newest one carrying `iterm2` is the one to use.
ITERM_ENV_ROOT = (
    Path.home()
    / "Library"
    / "Application Support"
    / "iTerm2"
    / "iterm2env"
    / "versions"
)

#: The API socket iTerm listens on. Its ABSENCE is the one failure diagnosable
#: precisely and cheaply, so it is checked before anything expensive: it means
#: the Python API is switched off in iTerm's settings, which is an operator fix
#: (Settings > General > Magic > Enable Python API) that no retry will clear.
ITERM_SOCKET = (
    Path.home() / "Library" / "Application Support" / "iTerm2" / "private" / "socket"
)

#: The dev config toggle: set, and every driver call refuses before touching
#: iTerm, and the attend mark is skipped. The tools tests' fixture sets it,
#: because a harness that runs a real launch verb reaches the real
#: dispatcher: one did, and the tabs it opened typed `plan anthropic`, which
#: resumed the live scheduler session into a second client.
DISABLED_KEY = "iterm.disabled"


def disabled_reason() -> str | None:
    """Why iTerm automation is off, or None. Fails closed: a dev config
    that cannot be read (or a reader that will not import, under an old
    interpreter) turns it off and says so, rather than driving tabs on a
    switch nobody can read. Imported here, not at the top, so the driver
    half never needs ``tomllib``."""
    try:
        import dev_config

        off = dev_config.get("iterm.disabled")
    except Exception as err:  # noqa: BLE001 — every failure is a reason
        return f"iTerm automation is off: the dev config is unreadable ({err})"
    return f"iTerm automation is disabled ({DISABLED_KEY})" if off else None


#: Base wait on the driver: connection setup plus one round trip. Bounded,
#: because a hung driver would otherwise hang a session launcher and the whole
#: family's contract is "fatal never".
DRIVER_TIMEOUT_SECONDS = 60

#: Added per tab on a batch op. A fixed budget that is generous for one tab is
#: not generous for twenty, and the failure it produces is the worst kind: the
#: driver is killed mid-batch with tabs already open and typed into, while the
#: caller is told the whole batch failed.
PER_TAB_TIMEOUT_SECONDS = 10

#: How far up the process tree :func:`caller_tty` climbs. The measured chain is
#: two hops (tool -> the harness's shell -> `claude`); the bound only exists so
#: a malformed `ps` answer cannot loop forever.
CALLER_TTY_MAX_HOPS = 32

#: The iTerm user variable the `schedule`, `curate` and `audit` launchers set, and
#: their values. Read here to place new tabs before the daily-role tabs resting
#: last; `iterm-reorder.py` reads the same pairs to keep them there.
#: In reading order: a tab whose panes carry two reads as the first. The `issue`
#: launcher sets the same variable to a worker kind (`task`, `chore`,
#: `architect`), which is no daily role here.
ROLE_VARIABLE = "user.dropset_role"
SCHEDULE_ROLE = "schedule"
CURATE_ROLE = "curate"
AUDIT_ROLE = "audit"
#: REMOVE-ALIAS(ENG-2989): the auditor's pre-rename role, which a tab opened before
#: the rename still carries, read as the new one.
LEGACY_ROLES = {"analyze": AUDIT_ROLE}
DAILY_ROLES = (CURATE_ROLE, SCHEDULE_ROLE, AUDIT_ROLE)

#: The attend-mark script, shared by both launchers.
ATTEND_SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "iterm-attend.sh"


class ItermUnavailable(Exception):
    """iTerm automation cannot run here. Carries a one-line operator-facing why.

    ``ttys`` carries the PARTIAL positional result of a batch op that failed
    partway through — the tabs the driver reached before it broke. It is the empty
    list for every failure that reached nothing, which is the safe default: an
    unknown failure then reads as having run nothing.

    **Reaching a tab is not the same as running the command in it**, and reading
    the list as "how many commands were dispatched" is the bug this class was
    changed to prevent: a tab the driver opened but could not type into occupies a
    position too. Ask :meth:`unfinished` rather than measuring ``ttys``.

    Why it lives on the exception rather than in a return value: the batch DID
    fail, and a caller that gets an ordinary return has no reason to check
    whether it is complete. Raising keeps the failure impossible to miss while
    still handing over what survived. See :func:`open_tabs` for the contract.
    """

    def __init__(
        self,
        message: str,
        ttys: list[str | None] | None = None,
        untyped: list[int] | None = None,
    ):
        super().__init__(message)
        #: Length is the number of commands whose fate the driver RECORDED, so
        #: `commands[len(ttys):]` is what the driver never reached. An entry may
        #: be None while still counting — but a None means only "no tty", and it
        #: does NOT by itself mean the command ran: see `untyped`.
        #:
        #: Hardened against a malformed driver response rather than trusting it.
        #: `list("abc")` would silently become a 3-entry over-count, and
        #: `list(5)` raises TypeError from inside the `raise` statement — so the
        #: caller's `except ItermUnavailable` never fires and the operator gets a
        #: traceback instead of the hand-run list, losing exactly the
        #: information this class exists to carry.
        self.ttys: list[str | None] = list(ttys) if isinstance(ttys, list) else []
        #: Indices into `ttys` that were NOT typed into: the driver created a tab
        #: but could not reach a session in it, so it recorded the position and
        #: moved on without sending anything.
        #:
        #: This exists because `None` in `ttys` aliases two states with OPPOSITE
        #: handling — "typed, tty unreadable" (must not be retried) and "never
        #: typed" (must be retried) — and the length contract alone cannot tell
        #: them apart. Without it, a batch that hit an unreachable session and
        #: then failed reported that command as already done and it was silently
        #: DROPPED: for `fleet_resume` an issue that never got an agent, which is
        #: quieter and harder to notice than the double-resume being fixed.
        self.untyped: list[int] = (
            [n for n in untyped if isinstance(n, int)]
            if isinstance(untyped, list)
            else []
        )

    def unfinished(self, count: int) -> list[int]:
        """Indices in ``range(count)`` that still need running.

        The single owner of that arithmetic, so the two consumers cannot drift:
        everything the driver never reached, plus everything it reached but
        could not type into.
        """
        reached = min(len(self.ttys), count)
        pending = {n for n in self.untyped if 0 <= n < reached}
        return [n for n in range(count) if n >= reached or n in pending]


def bundled_interpreter(root: Path | None = None) -> Path | None:
    """The newest iTerm-bundled interpreter that actually has ``iterm2``.

    Sorted by version TUPLE rather than lexically: iTerm keeps several versions
    side by side, and a string sort puts ``3.8.19`` above ``3.14.0``, which
    would pick a years-old interpreter whenever both are present. Measured on a
    machine carrying 3.7, 3.8, 3.10 and 3.14 at once.

    Presence is checked by looking for the package directory rather than by
    importing it, since importing would mean running the other interpreter — a
    subprocess per candidate, on a path that runs at every dispatch.
    """
    root = ITERM_ENV_ROOT if root is None else root
    if not root.is_dir():
        return None

    def version_key(path: Path) -> tuple:
        return tuple(
            int(chunk) if chunk.isdigit() else -1 for chunk in path.name.split(".")
        )

    for version_dir in sorted(root.iterdir(), key=version_key, reverse=True):
        if not version_dir.is_dir():
            continue
        interpreter = version_dir / "bin" / "python3"
        if not interpreter.exists():
            continue
        if any(version_dir.glob("lib/python*/site-packages/iterm2")):
            return interpreter
    return None


def preflight() -> str | None:
    """A one-line reason iTerm automation cannot work, or None. Cheap checks."""
    off = disabled_reason()
    if off:
        return off
    if sys.platform != "darwin":
        return "iTerm2 is macOS-only, and this is not macOS"
    if not ITERM_SOCKET.exists():
        return (
            "iTerm2's Python API socket is absent — enable it in Settings > "
            "General > Magic > Enable Python API, and make sure iTerm2 is running"
        )
    if bundled_interpreter() is None:
        return (
            "no iTerm2-bundled Python carrying the `iterm2` package under "
            f"{ITERM_ENV_ROOT}"
        )
    return None


def _call(request: dict, *, timeout: int | None = None) -> dict:
    """Run one request through the driver. Raises ``ItermUnavailable``.

    ``timeout`` defaults to :data:`DRIVER_TIMEOUT_SECONDS`. A batch op passes a
    larger one: the budget has to cover N round trips to a GUI app, and a fixed
    figure that is generous for one tab is not generous for twenty.
    """
    reason = preflight()
    if reason is not None:
        raise ItermUnavailable(reason)

    budget = DRIVER_TIMEOUT_SECONDS if timeout is None else timeout
    interpreter = bundled_interpreter()
    try:
        completed = subprocess.run(
            [str(interpreter), str(Path(__file__).resolve()), "--_driver"],
            input=json.dumps(request),
            capture_output=True,
            text=True,
            check=False,
            timeout=budget,
        )
    except subprocess.TimeoutExpired as exc:
        raise ItermUnavailable(
            f"the iTerm2 driver did not answer within {budget}s"
        ) from exc
    except OSError as exc:
        raise ItermUnavailable(f"cannot run the iTerm2 driver: {exc}") from exc

    if not completed.stdout.strip():
        detail = (completed.stderr or "").strip().splitlines()
        raise ItermUnavailable(
            f"the iTerm2 driver returned nothing ({detail[-1] if detail else 'no detail'})"
        )
    try:
        response = json.loads(completed.stdout)
    except json.JSONDecodeError as exc:
        raise ItermUnavailable(f"unparseable iTerm2 driver response: {exc}") from exc

    if not response.get("ok"):
        # The partial travels with the error. The driver publishes `ttys` before
        # its per-tab loop precisely so a mid-batch failure still reports the
        # tabs already opened, and this used to discard it — every caller was
        # told the whole batch failed, so a retry re-ran the commands that had
        # already been typed. An op that opened nothing carries no `ttys` key and
        # the exception's list is then empty, which is the same as "none
        # dispatched".
        raise ItermUnavailable(
            response.get("error") or "the iTerm2 API call failed",
            ttys=response.get("ttys"),
            untyped=response.get("untyped"),
        )
    return response


def _ps_row(pid: int) -> tuple[int, str] | None:
    """``(parent pid, tty)`` for ``pid`` from `ps`, or None when it cannot say."""
    try:
        completed = subprocess.run(
            ["ps", "-o", "ppid=,tty=", "-p", str(pid)],
            capture_output=True,
            text=True,
            check=False,
            timeout=5,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    fields = completed.stdout.split()
    if len(fields) != 2 or not fields[0].isdigit():
        return None
    return int(fields[0]), fields[1]


def caller_tty(pid: int | None = None, ps=_ps_row) -> str | None:
    """The tty of the nearest ancestor that has one, as iTerm spells it.

    Not the tty of a standard stream, and not ``/dev/tty``: a tool run from the
    agent harness has pipes on all three streams and no controlling terminal
    (opening ``/dev/tty`` fails with "Device not configured" — measured). The tty lives
    further up, on the `claude` process the operator's tab is running, so this
    climbs parents until `ps` reports one. iTerm's session ``tty`` variable is
    the full ``/dev/ttysNNN`` path, while `ps` prints ``ttysNNN``, hence the
    prefix. A process with no terminal reads ``??`` (``?`` on some systems).

    Known limit: the FIRST ancestor with a tty wins. Under tmux or screen that
    is the multiplexer's own pty, which no iTerm session holds, so the dispatch
    falls back to the focused window — said on stderr by :func:`open_tabs`.
    """
    pid = os.getppid() if pid is None else pid
    for _ in range(CALLER_TTY_MAX_HOPS):
        row = ps(pid)
        if row is None:
            return None
        parent, tty = row
        if tty.strip("?-"):
            return tty if tty.startswith("/dev/") else f"/dev/{tty}"
        if parent <= 1 or parent == pid:
            return None
        pid = parent
    return None


def session_names() -> list[str]:
    """Every open iTerm session's name, across every window and tab.

    Session, not tab: the two are equivalent for the one-pane tabs these helpers
    create, but the distinction matters if a tab is ever split.
    """
    return list(_call({"op": "session_names"}).get("names") or [])


def mark_attention(tty: str, parked: bool = False) -> bool:
    """Apply the green attend mark to ``tty``. True on success.

    Exactly what the operator's Attend shortcut does, so a launched tab reads as
    one they marked themselves. Shells out to the committed `iterm-attend.sh`
    rather than re-emitting the escape here, so the palette has one owner.
    `--mark` sets green outright instead of toggling: a toggle's outcome depends
    on the tab's history, and a launcher wants green, not "the other one".

    ``parked`` adds `--parked`: the session on ``tty`` is ending itself, so the
    mark must outlive its client's SessionEnd hook. Only :func:`signal_parked`
    passes it; a launched tab is not parked.
    """
    # Not a driver call, so `preflight` never sees it: the test switch is
    # checked here too, or a test reaching this would tint a real tab.
    if disabled_reason() or not ATTEND_SCRIPT.exists():
        return False
    argv = [str(ATTEND_SCRIPT), "--tty", tty, "--mark"]
    if parked:
        argv.append("--parked")
    try:
        completed = subprocess.run(
            argv,
            capture_output=True,
            text=True,
            check=False,
        )
    except OSError:
        # `.exists()` is not `.access(X_OK)`: a checkout that stripped the exec
        # bit raises PermissionError here. Uncaught, it would surface as a raw
        # traceback AFTER every tab is already open and typed into. The tint is
        # the only casualty; report it like any other failed mark.
        return False
    return completed.returncode == 0


def move_to_first(tty: str) -> bool:
    """Move the tab holding the session on ``tty`` to the first position of
    its window. True on success; every failure is a ``False``, never a raise.

    Placement at open time is :func:`insert_index`'s; this is the one move of an
    existing tab, for a session that has parked and waits only on its close.
    """
    try:
        return bool(_call({"op": "move_to_first", "tty": tty}).get("moved"))
    except ItermUnavailable:
        return False


def signal_parked(tty: str | None = None) -> list[str]:
    """Give the caller's own tab the green attend mark, then move it first.

    Every session end's last visible act (``close_session``): one green tab
    first in the window per parked session, waiting on exactly one operator action,
    its close. The mark is a parked one, so it survives the client's exit.
    ``tty`` must be the caller's OWN tab: the parked sentinel records the
    caller's iTerm session UUID, and the reorderer deletes a mark whose UUID is
    not that of the tab on its tty.
    Best-effort — returns what could not be done, one line each, and ``[]`` on
    full success; never raises.
    """
    tty = tty or caller_tty()
    if not tty:
        return ["no caller tty: the tab is left as it is"]
    misses = []
    if not mark_attention(tty, parked=True):
        misses.append(f"could not mark {tty}")
    if not move_to_first(tty):
        misses.append(f"could not move {tty}")
    return misses


#: The tab painter's per-tty record prefix (`iterm-colors.sh`'s STATE_PREFIX),
#: overridable the same way so a test never touches a live tab's records.
STATE_PREFIX_ENV = "ITERM_STATE_PREFIX"
DEFAULT_STATE_PREFIX = "/tmp/iterm-color-"


def need_operator_path(tty: str) -> Path:
    """The needs-the-operator flag the painter reads for the tab on ``tty``."""
    prefix = os.environ.get(STATE_PREFIX_ENV) or DEFAULT_STATE_PREFIX
    return Path(f"{prefix}{os.path.basename(tty)}.need")


def raise_need(tty: str | None = None) -> str:
    """Raise the needs-the-operator flag on the caller's tab; one report line.

    A daily tab's message-started turn ends neutral unless the session needs
    the operator (`docs/conventions/iterm-integration.md` → "Quiet message
    turns"); this record is how it says so. The operator's next prompt clears
    it. Best effort, like the rest of this module: no tty is a report, not an
    error.
    """
    tty = tty or caller_tty()
    if not tty:
        return "need: no caller tty; the flag is not raised"
    path = need_operator_path(tty)
    try:
        path.touch()
    except OSError as exc:
        return f"need: could not write {path}: {exc}"
    return f"need: raised for {tty}"


def done_ask_path(tty: str) -> Path:
    """The done-ask sentinel the reorderer reads for the tab on ``tty``."""
    prefix = os.environ.get(STATE_PREFIX_ENV) or DEFAULT_STATE_PREFIX
    return Path(f"{prefix}{os.path.basename(tty)}.doneask")


def mark_done_ask(tty: str | None = None) -> str:
    """Mark the caller's tab as asking "mark it Done?"; one report line.

    The sentinel holds the tab's session UUID (the bare tail of
    ``ITERM_SESSION_ID``), so the reorderer deletes one left on a reused tty.
    The reorderer drops a mark an hour old (a client that ended with the
    question open). Best effort: no tty is a
    report, not an error.
    """
    tty = tty or caller_tty()
    if not tty:
        return "done-ask: no caller tty; the mark is not written"
    path = done_ask_path(tty)
    uuid = os.environ.get("ITERM_SESSION_ID", "").rsplit(":", 1)[-1]
    try:
        path.write_text(f"{uuid}\n", encoding="utf-8")
    except OSError as exc:
        return f"done-ask: could not write {path}: {exc}"
    return f"done-ask: marked {tty}"


def clear_done_ask(tty: str | None = None) -> str:
    """Remove the caller's done-ask mark once the question is answered."""
    tty = tty or caller_tty()
    if not tty:
        return "done-clear: no caller tty; nothing to clear"
    try:
        done_ask_path(tty).unlink(missing_ok=True)
    except OSError as exc:
        return f"done-clear: could not remove the mark on {tty}: {exc}"
    return f"done-clear: cleared {tty}"


def first_order(tabs: list, target) -> list | None:
    """``tabs`` with ``target`` moved to the front, or None when it is absent or
    already first (no reorder is owed)."""
    if target not in tabs or tabs[0] is target:
        return None
    return [target] + [tab for tab in tabs if tab is not target]


def open_tabs(
    commands: list[str],
    *,
    tty: str | None = None,
    roles: list[str | None] | None = None,
) -> list[str | None]:
    """Open one tab per command in the caller's window, typing each. Returns ttys.

    ``roles`` names the daily role each command's tab will carry (positional,
    None for a worker), which places it by :func:`insert_index`; omitted, every
    tab is a worker's.

    The caller's window is the one with a session on ``tty``, which defaults to
    :func:`caller_tty`. When no session matches (or no tty resolves) the driver
    falls back to the current window and this says so on stderr: the tabs still
    open, but possibly somewhere the operator is not looking.

    One driver round trip for the whole batch rather than one per tab: a
    per-command process would pay interpreter startup N times and interleave
    badly with the tabs it is creating. The returned list is positional, so a
    ``None`` marks the tab whose tty could not be read — never a silent gap.

    ON FAILURE, ``ItermUnavailable`` CARRIES THE PARTIAL, and
    :meth:`ItermUnavailable.unfinished` turns it into the exact set of command
    indices that still need running. A caller that re-runs the whole batch
    instead double-runs the commands already typed — for `fleet_resume` a
    double-resume of k sessions, and for `session_dispatch` a second copy of k
    verbs typed into new tabs.

    **Use `unfinished()`; do not derive the answer from `len(ttys)` alone.** The
    length says how far the driver got, and that is not the same question: a
    position the driver reached but could not type into is recorded in
    ``untyped``, and treating it as done DROPS that command silently. Deriving
    the retry set from the length alone was a real bug in the first version of
    this change.

    The partial is deliberately NOT padded to ``len(commands)`` the way the
    success path is. Padding would make "opened, tty unreadable" and "never
    opened" indistinguishable, and those two need opposite handling: the first
    must not be retried, the second must. On the success path every command was
    dispatched, so there the pad is a pure length repair.

    Two bounds on what this recovers, both real:

    * **A driver that ANSWERED.** If it was killed at the timeout, or returned
      nothing at all, there is no response to read a partial out of and the lists
      are empty — so tabs may exist that no caller can know about. That is what
      :data:`PER_TAB_TIMEOUT_SECONDS` exists to make unlikely, not something this
      can repair.
    * **A send that raised mid-line.** The entry is appended only after
      ``async_send_text`` returns, so a raising send reports the command as never
      reached and it will be retried. That is the safe direction — no newline was
      delivered, so nothing executed — but the tab exists and may hold a partial
      line, which the operator will see and no caller reports.
    """
    if not commands:
        return []
    tty = caller_tty() if tty is None else tty
    request = {"op": "open_tabs", "commands": list(commands), "caller_tty": tty}
    if roles:
        request["roles"] = list(roles)
    response = _call(
        request,
        # One round trip per tab against a GUI app, so the budget scales.
        timeout=DRIVER_TIMEOUT_SECONDS + PER_TAB_TIMEOUT_SECONDS * len(commands),
    )
    # Before the refusal below, so a refused batch still says where its typed
    # tabs landed.
    window = response.get("window")
    if window != "caller":
        where = tty or "none resolved"
        landed = "a new window" if window == "created" else "the focused window"
        print(
            f"iterm_api: no iTerm session holds the caller's tty ({where}), so "
            f"the tabs opened in {landed} instead",
            file=sys.stderr,
        )
    # Enforced here rather than merely promised by the driver. The driver reports
    # not-ok when it could not type into a tab, but THIS is the half that is
    # testable, and it is also the half whose return type — a flat list of ttys —
    # has nowhere to put `untyped`. So an ok response carrying one would have its
    # field silently discarded and drop a command, which is the exact bug the
    # `untyped` list was added to close. Refuse it instead of trusting the other
    # side of a subprocess boundary to have got it right.
    stranded = [n for n in response.get("untyped") or [] if isinstance(n, int)]
    if stranded:
        raise ItermUnavailable(
            f"the iTerm2 driver opened {len(stranded)} tab(s) it could not type "
            "into, but reported success",
            ttys=response.get("ttys"),
            untyped=stranded,
        )

    ttys = list(response.get("ttys") or [])
    # Positional contract, defended here rather than trusted. Note precisely
    # what the pad buys: it restores the LENGTH, so `zip` cannot drop trailing
    # tags. It cannot repair a gap in the MIDDLE — everything after such a gap
    # is still shifted, and the pad then lets `zip` consume it. The driver makes
    # that unreachable by appending None in place, so gaps are positional by
    # construction; this is a guard on the length invariant alone.
    ttys += [None] * (len(commands) - len(ttys))
    return ttys[: len(commands)]


# ---------------------------------------------------------------------------
# Driver half. Everything below runs under iTerm's own interpreter.
# ---------------------------------------------------------------------------


def _first_session(container):
    """The session to type into, given a Tab — or, defensively, a Window.

    **Every caller today passes a Tab.** ``open_tabs`` is the only op that reaches
    here, and it always hands over the Tab it just created; the Window branch
    below is retained as a fallback rather than because something calls it that
    way. It was live when an ``open_window`` op existed, which was retired once a
    dispatch became a tab in the operator's own window rather than a new one.

    **Taking a Tab is not hypothetical generality — it is a fixed bug.** An
    earlier version inspected only the Window attributes, so when ``open_tabs``
    passed a Tab both lookups missed, this returned None for every tab, and the
    driver appended a null tty and moved on WITHOUT TYPING ANYTHING. `fleet
    --apply` opened one blank tab per in-flight issue and resumed none of them,
    while reporting ``opened: 0`` — visible, but only if someone read the
    summary. Confirmed live: a probe whose typed command would have created a
    marker file produced the tab and no marker. That history is why the Window
    branch stays: the failure it guards was silent, and the branch is six lines.

    The two blocks are disjoint in practice — a Window exposes no
    ``.sessions``, a Tab no ``.tabs`` — so their relative order is not what
    makes this correct; handling BOTH shapes is. Stated plainly because the
    opposite claim invites a future reader to preserve a constraint that does
    not exist, and because reverting the block order would leave every test
    green.

    The order that IS load-bearing sits inside the Window branch: tabs come
    before ``current_tab``, since ``current_tab`` is None on a window this
    process only just created — that attribute reads the app's cached state,
    which has not caught up with a window the cache does not know exists. Also
    measured live, on the dispatcher's first run.
    """
    # Tab-shaped: answers directly.
    sessions = getattr(container, "sessions", None) or []
    if sessions:
        return sessions[0]
    current = getattr(container, "current_session", None)
    if current is not None:
        return current

    # Window-shaped: walk its tabs, with current_tab as the late fallback.
    for tab in getattr(container, "tabs", None) or []:
        sessions = getattr(tab, "sessions", None) or []
        if sessions:
            return sessions[0]
        current = getattr(tab, "current_session", None)
        if current is not None:
            return current
    tab = getattr(container, "current_tab", None)
    return getattr(tab, "current_session", None) if tab is not None else None


async def _reselect(tab) -> bool:
    """Re-select the tab the operator was on. Best effort; True on success.

    ``async_create_tab`` selects the tab it creates, so a dispatch used to yank
    the operator out of whatever session they were reading. Typing needs no
    focus — ``async_send_text`` reaches an unselected session — so the only
    thing the selection ever bought was the steal. ``order_window_front=False``
    because the window is already where it was; raising it would be a second,
    smaller steal.

    A failure here must not fail the batch: the commands were typed, and
    reporting not-ok would put them in the caller's retry set and double them.
    So it is swallowed and only counted, never raised.
    """
    if tab is None:
        return True
    try:
        await tab.async_select(order_window_front=False)
    except Exception:  # noqa: BLE001 - a lost focus is not a lost command
        return False
    return True


async def _caller_window(windows, tty):
    """``(window, tab)`` holding the session on ``tty``, or ``(None, None)``.

    The tab is the caller's own — only a fallback for the one focus is handed
    back to; see :func:`_focus_to_restore`. A session whose tty cannot be read
    is skipped rather than failing the lookup: the fallback is a usable window,
    not a lost dispatch.
    """
    if not tty:
        return None, None
    for window in windows or []:
        for tab in getattr(window, "tabs", None) or []:
            for session in getattr(tab, "sessions", None) or []:
                try:
                    if await session.async_get_variable("tty") == tty:
                        return window, tab
                except Exception:  # noqa: BLE001 - one unreadable session
                    continue
    return None, None


def _focus_to_restore(window, caller_tab):
    """The tab to hand focus back to: the window's SELECTED tab, which is the
    one the operator is reading, and the caller's own tab only when no
    selection is known.

    This used to be the caller's tab outright. The caller is the
    dispatching session, so a dispatch made while the operator was reading
    some other tab pulled them onto the dispatcher's tab — the steal the re-select exists to
    prevent, merely redirected.
    """
    current = getattr(window, "current_tab", None)
    return current if current is not None else caller_tab


async def _tab_role(tab) -> str | None:
    """The daily role if ANY pane of ``tab`` carries one, else None — the
    first in `DAILY_ROLES` order when panes carry two."""
    found = set()
    for session in getattr(tab, "sessions", None) or []:
        try:
            role = await session.async_get_variable(ROLE_VARIABLE)
            found.add(LEGACY_ROLES.get(role, role))
        except Exception:  # noqa: BLE001 - an unreadable role is no daily-role tab
            continue
    return next((role for role in DAILY_ROLES if role in found), None)


async def _tab_roles(window) -> list[str | None]:
    """Each tab's daily role, first to last."""
    return [await _tab_role(tab) for tab in getattr(window, "tabs", None) or []]


def insert_index(tab_roles: list[str | None], role: str | None) -> int | None:
    """Where a new tab that will carry ``role`` is created, given each existing
    tab's daily role first to last; None is iTerm's default, the end.

    * The curator's (``curate``) goes LAST, where Command-9 reaches it.
    * Any other daily role goes just before the last curator tab, so a
      later one lands nearest the curator: the pre-launch's `curate + audit`
      batch, then a dispatched `schedule`, rests as curate, plan, audit from
      the end, and any other order is the reorderer's to repair. With no
      curator tab a daily role takes a worker's place.
    * Everything else goes just before the run of daily-role tabs resting
      last, so they stay last without waiting on a reorder pass. While the
      reorderer runs, a daily-role tab not in that run is in an attention group
      first in the window, and appending is then already its resting order.
      iTerm has no tab pin to use instead.
    """
    if role == CURATE_ROLE:
        return None
    if role in DAILY_ROLES:
        curators = [i for i, r in enumerate(tab_roles) if r == CURATE_ROLE]
        if curators:
            return curators[-1]
    index = len(tab_roles)
    while index and tab_roles[index - 1] in DAILY_ROLES:
        index -= 1
    return None if index == len(tab_roles) else index


async def _open_and_type(
    window, original, commands, ttys, untyped, tab_roles=None, roles=None
) -> None:
    """The ``open_tabs`` loop: one tab per command, typed, focus handed back.

    Mutates ``ttys`` / ``untyped`` in place. The driver published both into its
    result before calling, which is what lets a mid-batch failure report them.
    ``tab_roles`` is the window's from :func:`_tab_roles`, or None to append
    every tab; ``roles`` the daily role each command's tab will carry. Each new
    tab's role is booked into ``tab_roles`` as it is created, since its shell
    has not set the variable yet — so a ``plan + audit`` batch puts the
    auditor before the scheduler tab it just opened.
    """
    roles = list(roles or [])
    for index, command in enumerate(commands):
        role = roles[index] if index < len(roles) else None
        insert_at = None if tab_roles is None else insert_index(tab_roles, role)
        if insert_at is None:
            tab = await window.async_create_tab()
        else:
            tab = await window.async_create_tab(index=insert_at)
        if tab_roles is not None:
            tab_roles.insert(len(tab_roles) if insert_at is None else insert_at, role)
        # Straight back, before typing: the steal then lasts one round trip
        # rather than the whole batch, since typing needs no selection.
        await _reselect(original)
        session = _first_session(tab) if tab is not None else None
        if session is None:
            # Positional: record the gap rather than dropping the entry, so
            # the caller can name which tab it could not reach. The index
            # also goes in `untyped` — nothing was sent to this tab, so a
            # caller that treated the entry as done would silently drop the
            # command. `_first_session` returning None is a real, measured
            # case, not a theoretical one; see its docstring.
            ttys.append(None)
            untyped.append(index)
            continue
        await session.async_send_text(command + "\n")
        # Appended BEFORE the tty is read, then filled in. The text is
        # already typed at this point, so the entry has to exist even if the
        # read raises — truncating here would put an already-typed command
        # back into the retry set. Note the placeholder is the same VALUE the
        # branch above appends but not the same MEANING: there it marks a tab
        # that ran nothing, here one that ran and whose tty is unknown. That
        # is exactly why `untyped` exists.
        ttys.append(None)
        ttys[-1] = await session.async_get_variable("tty")


async def _driver_body(connection, request, result):  # pragma: no cover
    import iterm2

    op = request.get("op")

    if op == "session_names":
        app = await iterm2.async_get_app(connection)
        names = []
        for window in app.terminal_windows:
            for tab in window.tabs:
                for session in tab.sessions:
                    name = await session.async_get_variable("autoName")
                    if name:
                        names.append(name)
        result["names"] = names
        result["ok"] = True
        return

    if op == "move_to_first":
        app = await iterm2.async_get_app(connection)
        window, tab = await _caller_window(app.terminal_windows, request.get("tty"))
        if window is None:
            result["error"] = "no window holds the session on that tty"
            return
        desired = first_order(list(window.tabs), tab)
        if desired is not None:
            # Preserves the selected tab, as the reorderer relies on.
            await window.async_set_tabs(desired)
        result["moved"] = True
        result["ok"] = True
        return

    if op == "open_tabs":
        app = await iterm2.async_get_app(connection)
        window, caller_tab = await _caller_window(
            app.terminal_windows, request.get("caller_tty")
        )
        # Captured BEFORE any tab exists, since every create moves the selection.
        original = _focus_to_restore(window, caller_tab)
        result["window"] = "caller"
        if window is None:
            # The fallback `open_tabs` reports on stderr. Resolving this window
            # FIRST was the bug: it is whichever has focus, not the caller's.
            window = app.current_terminal_window
            result["window"] = "current"
            # Captured BEFORE any tab exists, since every create moves the
            # selection. A window this process creates has nothing to restore.
            original = window.current_tab if window is not None else None
        if window is None:
            result["window"] = "created"
            window = await iterm2.Window.async_create(connection)
        if window is None:
            result["error"] = "iTerm2 refused to create a window"
            return
        # Published into `result` BEFORE the loop, and mutated in place, so a
        # failure partway through a batch still reports the tabs already opened.
        # Otherwise the caller is told the whole batch failed and prints every
        # verb as "run these by hand" — which double-resumes the first k
        # sessions, since those tabs are open and running. `_call` carries this
        # list out on the raised `ItermUnavailable`; nothing else would ever see
        # it, since the error path returns no value.
        ttys = []
        result["ttys"] = ttys
        # Published before the loop for the same reason `ttys` is. This records
        # the positions the loop reached but could NOT type into, which `ttys`
        # cannot express: a None there means "no tty", and that is true both of a
        # tab that was typed into and of one that was never reachable. Those two
        # need opposite handling on a retry, so the distinction travels
        # separately rather than being inferred from a falsy entry.
        untyped = []
        result["untyped"] = untyped
        tab_roles = await _tab_roles(window)
        try:
            await _open_and_type(
                window,
                original,
                request["commands"],
                ttys,
                untyped,
                tab_roles,
                request.get("roles"),
            )
        finally:
            # Once more on the way out, failure path included: a batch that
            # broke mid-loop must not leave the operator on a half-made tab.
            result["focus_restored"] = await _reselect(original)

        # A tab that was opened and typed nothing is NOT a success, and saying so
        # here is what makes the `untyped` list reach a caller at all. `open_tabs`
        # returns a flat list on the ok path, so anything the driver learned
        # beyond a tty is discarded there — which left the silent-drop bug fully
        # live on the path that actually fires, since an unreachable session does
        # not raise and so completed the loop with ok: true.
        #
        # Reporting not-ok loses nothing: the exception carries `ttys` and
        # `untyped`, so both callers still name the tabs that DID run as
        # do-not-re-run and list only the rest for a hand-run. It also keeps the
        # success path honest — `ok: true` now means every command was typed,
        # which is what lets `fleet_resume`'s `no_tty` mean "typed, tty
        # unreadable" rather than aliasing the two cases the way `ttys` did.
        if untyped:
            result["error"] = (
                f"{len(untyped)} of {len(request['commands'])} tab(s) opened but "
                "could not be typed into"
            )
            return
        result["ok"] = True
        return

    result["error"] = f"unknown op {op!r}"


def _driver() -> int:  # pragma: no cover - needs iTerm's own interpreter
    try:
        request = json.loads(sys.stdin.read() or "{}")
    except json.JSONDecodeError as exc:
        json.dump({"ok": False, "error": f"bad request: {exc}"}, sys.stdout)
        return 1

    result: dict = {"ok": False}

    try:
        import iterm2
    except ImportError as exc:
        json.dump({"ok": False, "error": f"cannot import iterm2: {exc}"}, sys.stdout)
        return 1

    async def body(connection):
        # Caught HERE rather than around `run_until_complete`, because that
        # wrapper prints its own traceback and calls `sys.exit(1)` — so an
        # `except Exception` outside it never runs (`SystemExit` derives from
        # `BaseException`) and the operator gets a raw iTerm traceback instead
        # of a diagnosis. Measured on the dispatcher's first live run.
        #
        # Broad on purpose: the API raises a zoo of connection, authentication
        # and protocol errors that are not a stable surface across iTerm
        # versions, and the recovery is identical for every one of them.
        try:
            await _driver_body(connection, request, result)
        except Exception as exc:
            result["ok"] = False
            result["error"] = f"iTerm2 API call failed: {exc}"

    try:
        iterm2.run_until_complete(body)
    except SystemExit:
        if not result.get("error"):
            result["error"] = (
                "the iTerm2 API connection failed — if macOS has not been told "
                "to allow it, grant Automation access in System Settings > "
                "Privacy & Security > Automation"
            )

    json.dump(result, sys.stdout)
    return 0 if result.get("ok") else 1


if __name__ == "__main__":
    if "--_driver" in sys.argv[1:]:
        sys.exit(_driver())
    if sys.argv[1:] == ["need"]:
        print(raise_need())
        sys.exit(0)
    if sys.argv[1:] == ["done-ask"]:
        print(mark_done_ask())
        sys.exit(0)
    if sys.argv[1:] == ["done-clear"]:
        print(clear_done_ask())
        sys.exit(0)
    print(__doc__.strip().splitlines()[0], file=sys.stderr)
    print(
        "This module is a library, save `need` (raise the needs-the-operator "
        "flag) and `done-ask` / `done-clear` (mark and unmark a tab asking to "
        "be marked Done); a session parks its tab through close_session.py, which also "
        "ends the client.",
        file=sys.stderr,
    )
    sys.exit(2)
