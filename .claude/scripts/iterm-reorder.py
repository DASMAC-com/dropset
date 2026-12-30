#!/usr/bin/env python3
"""FIFO attention-ordering of iTerm2 tabs (prototype).

A single app-level daemon that keeps each iTerm2 window's tabs sorted into
attention groups so you can park at position 1 and sweep toward last:

    [ yellow: any kind ] [ green board ] [ done ask ] [ closed ] [ promoted ]
    [ green chores ] [ green executors ] [ green designs ]
    [ the rest ] [ audit ] [ plan ] [ curate ]

* Yellow: a tab at a permission prompt, whatever its kind — before every
  green tab. Inside yellow the kinds run board, chores, executors, designs.
* Green board: a curator or scheduler tab (`BOARD_ROLES`) wanting a reply.
* Done ask: a green tab whose tty carries a live done-ask sentinel
  (`.doneask`, written by `iterm_api.py done-ask`, which `post-merge`'s
  `close_session.py --dry-run --mark-done-ask` calls before its "mark it
  Done?" question, deleted when it is answered), seniority by when
  the mark was written.
* Closed: a tab whose tty carries a live parked sentinel (`.parked`, written
  by the session close), whatever its kind or role.
* Promoted: a green chore, executor or design tab that has waited past its
  cap (`user.dropset_promote_min`), oldest first.
* Green chores (chore tabs and a waiting auditor), executors (task tabs and
  any tab of unknown kind), designs (plan tabs).
* The rest, then the resting daily roles: the auditor's, the scheduler's
  (`schedule`), and the curator's, last so Command-9 lands on it.

A tab's kind is the `user.dropset_role` variable its launcher sets
(`.claude/shell/init.zsh`): a daily role (`schedule` / `curate` / `audit`), or
the worker kind `issue <n>` launched (`task` / `chore` / `plan`). Never
its title. A split tab takes its panes' first daily role, else their
first worker kind.

Within each group the order is **FIFO** by seniority: a tab takes its number
when it starts waiting and keeps it until it stops, across a yellow-to-green
change; a closed tab is numbered by when it closed. Clear position 1 and the
next slides into it.

PROMOTION counts only present time: a waiting tab's clock runs while the
operator answered something within `PRESENT_SECONDS`. An answer is the
operator-prompt stamp the painter writes (`OPERATOR_PROMPT_STAMP`: a prompt
the operator typed, or a selector answered), a tab leaving yellow, or a closed
tab being closed. A tab leaving green is not one: an automated wake-up (a
task notification, a cross-session message) turns a green tab neutral too.
The clock is held in memory, so a restart resets it.

This reads the per-TTY color state the bash hooks already write to
`/tmp/iterm-color-<tty>` (see `iterm-colors.sh`) and maps each tab to it via the
session's `tty` variable. Reordering itself is only possible through iTerm2's
**Python API** (`window.async_set_tabs`) — no escape sequence moves a tab — so
this half of the integration is Python, not bash, and is a separate process
from the per-tty color monitor.

Runtime: needs iTerm2's Python API enabled (Prefs → General → Magic → Enable
Python API) and the `iterm2` package. Run it as a long-lived script — drop it in
`~/Library/Application Support/iTerm2/Scripts/AutoLaunch/` (iTerm2 manages its
venv) or run it by hand in a venv with `iterm2` installed. See the
iterm-integration convention doc.
"""

# cspell:word ttys

from __future__ import annotations

import asyncio
import re
import sys
import time
from dataclasses import dataclass, replace
from pathlib import Path

try:
    import iterm2
except ImportError:  # importable for unit-testing the pure ordering logic
    iterm2 = None

# Where the bash hooks record each session's state.
STATE_PREFIX = "/tmp/iterm-color-"

# The palette is READ from iterm-colors.sh rather than copied here. It used to
# be duplicated, and the duplication was a silent trap: `_group_for_color`
# falls through to "neutral" for any hex it does not recognize, so recoloring
# the palette — which the convention doc explicitly invites, saying "edit this
# file to recolor everything" — left the colors correct and killed FIFO
# attention ordering outright, with nothing to see. These values are only a
# last-resort fallback for a deploy where the palette cannot be located.
_FALLBACK_PALETTE = {
    "yellow": frozenset({"3a2c08"}),  # permission request / file edit
    "green": frozenset({"080c2a", "082a0c"}),  # reply wanted / attend mark
}

# `STATE_PERMISSION` is the yellow; `STATE_REPLY` and `STATE_MARK` are both
# greens. `STATE_NEUTRAL` needs no entry — it is the fall-through.
_PALETTE_KEYS = {
    "yellow": ("STATE_PERMISSION",),
    "green": ("STATE_REPLY", "STATE_MARK"),
}

_STATE_ASSIGNMENT = re.compile(r'^(STATE_[A-Z]+)="([0-9a-fA-F]{6})"', re.MULTILINE)

#: The groups, first to last. The resting daily-role groups are named by role.
GROUPS = (
    "yellow",
    "board",
    "doneask",
    "closed",
    "promoted",
    "chores",
    "executors",
    "designs",
    "neutral",
    "audit",
    "schedule",
    "curate",
)
_PRIORITY = {group: rank for rank, group in enumerate(GROUPS)}

#: The kind order inside yellow, first to last.
KINDS = ("board", "chores", "executors", "designs")
_KIND_RANK = {kind: rank for rank, kind in enumerate(KINDS)}

# The iTerm user variable the launchers set on their session, and the values
# that mark them. A daily-role verb launched with the switch off carries no
# marker, so it sorts as an ordinary tab: an executor while it waits.
ROLE_VARIABLE = "user.dropset_role"
SCHEDULE_ROLE = "schedule"
CURATE_ROLE = "curate"
AUDIT_ROLE = "audit"
#: REMOVE-ALIAS(ENG-2989): the auditor's pre-rename role, which a tab opened before
#: the rename still carries, read as the new one.
LEGACY_ROLES = {"analyze": AUDIT_ROLE}
#: The daily roles, in reading order: a tab carrying two reads as the first.
DAILY_ROLES = (CURATE_ROLE, SCHEDULE_ROLE, AUDIT_ROLE)
#: The board sessions, whose waiting tabs head the green tabs.
BOARD_ROLES = (SCHEDULE_ROLE, CURATE_ROLE)
#: The worker kinds `issue <n>` marks, first group first: a split tab whose
#: panes carry two reads as the first.
# `architect` marks a tab an older shell launched. REMOVE-ALIAS(ENG-2989)
WORKER_KINDS = ("chore", "task", "plan", "architect")
_KIND_OF_WORKER = {"chore": "chores", "task": "executors", "plan": "designs"}
_KIND_OF_WORKER["architect"] = _KIND_OF_WORKER["plan"]

#: The iTerm user variable carrying a tab's promotion cap in minutes, passed by
#: the launchers from the dev config's `iterm.tab_promote_minutes`.
PROMOTE_VARIABLE = "user.dropset_promote_min"

#: How long after the operator's last answer they still count as present, the
#: only time a waiting tab's promotion clock runs.
PRESENT_SECONDS = 120.0

#: A done-ask mark older than this is dropped as left behind.
DONE_ASK_MAX_SECONDS = 3600.0

#: The global stamp whose mtime is the operator's last prompt or selector
#: answer, written by `iterm-paint.sh` (`OPERATOR_PROMPT_STAMP` in
#: `iterm-colors.sh`, whose default this must match).
OPERATOR_PROMPT_STAMP = "/tmp/iterm-operator-prompt"

POLL_SECONDS = 0.3


def palette_source() -> Path | None:
    """Where to read `iterm-colors.sh` from, or None if it cannot be found.

    A sibling first, which covers both the in-checkout layout and the
    `~/.claude/scripts/` global deploy (the deploy step copies the whole
    family). The explicit home path covers the iTerm2 `AutoLaunch/` deploy,
    where only this file is copied and there are no siblings.
    """
    for candidate in (
        Path(__file__).resolve().parent / "iterm-colors.sh",
        Path.home() / ".claude" / "scripts" / "iterm-colors.sh",
    ):
        if candidate.is_file():
            return candidate
    return None


def load_palette(path: Path | None = None) -> tuple[dict, bool]:
    """Return ``(palette, from_file)`` — the state hexes and whether they came
    from `iterm-colors.sh` rather than the fallback.

    Reports the provenance instead of swallowing it: a reorderer silently
    running on stale fallback hexes is the very failure this replaced, so the
    caller announces which source it got.
    """
    path = palette_source() if path is None else path
    if path is None:
        return {k: set(v) for k, v in _FALLBACK_PALETTE.items()}, False
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return {k: set(v) for k, v in _FALLBACK_PALETTE.items()}, False

    found = {name: value.lower() for name, value in _STATE_ASSIGNMENT.findall(text)}
    palette = {}
    for group, names in _PALETTE_KEYS.items():
        palette[group] = {found[n] for n in names if n in found}
    # A partial read is worse than no read: it would silently demote whichever
    # state went missing to "neutral". Fall back whole rather than in part.
    if not all(palette.values()):
        return {k: set(v) for k, v in _FALLBACK_PALETTE.items()}, False
    return palette, True


# Loaded once at import. A palette edit therefore needs the reorderer
# restarted — unlike `iterm-monitor.sh`, which re-reads on every state change.
PALETTE, PALETTE_FROM_FILE = load_palette()


def _group_for_color(color: str, palette: dict | None = None) -> str:
    palette = PALETTE if palette is None else palette
    color = color.strip().lower()
    if color in palette["yellow"]:
        return "yellow"
    if color in palette["green"]:
        return "green"
    return "neutral"


def parked_is_stale(sentinel: str | None, session_uuid: str | None) -> bool:
    """Whether a tty's parked sentinel belongs to a tab that is gone.

    A parked tab keeps its green mark past its session's end (see
    `iterm-stop.sh`), and closing it runs nothing, so its state file and
    sentinel stay behind while macOS hands the freed tty to the next tab
    opened. The sentinel names the parked tab's session UUID; a different live
    UUID on that tty means the leftovers are stale. ``sentinel`` is the file's
    content, or None when there is none. An empty sentinel (written with no
    `ITERM_SESSION_ID`) and an unknown live UUID prove nothing, so neither is
    stale.
    """
    parked = (sentinel or "").strip()
    live = (session_uuid or "").strip()
    if not parked or not live:
        return False
    return parked != live


def _clear_stale_parked(name: str, session_uuid: str | None) -> None:
    """Delete ``name``'s parked sentinel and state file when they are stale."""
    sentinel = Path(f"{STATE_PREFIX}{name}.parked")
    try:
        text = sentinel.read_text(encoding="utf-8")
    except (OSError, ValueError):
        return
    if parked_is_stale(text, session_uuid):
        for path in (sentinel, Path(f"{STATE_PREFIX}{name}")):
            path.unlink(missing_ok=True)


def _read_done_ask(tty: str, session_uuid: str | None = None) -> bool:
    """Whether the tab on ``tty`` carries a live done-ask sentinel.

    The sentinel holds the asking tab's session UUID, as the parked one does,
    so one left on a reused tty (the client died with the question open) is
    stale (`parked_is_stale`) and is deleted here, never read as a mark.
    """
    sentinel = Path(f"{STATE_PREFIX}{tty.rsplit('/', 1)[-1]}.doneask")
    try:
        text = sentinel.read_text(encoding="utf-8")
        age = time.time() - sentinel.stat().st_mtime
    except (OSError, ValueError):
        return False
    # A client that ended with the question open never cleared its mark, and
    # its own UUID is never stale, so an old mark expires.
    if age > DONE_ASK_MAX_SECONDS or parked_is_stale(text, session_uuid):
        sentinel.unlink(missing_ok=True)
        return False
    return True


def _read_state(tty: str, session_uuid: str | None = None) -> tuple[str | None, bool]:
    """``(color, closed)`` for the tab on ``tty`` (``/dev/ttysNNN``): its color
    group from the state file, and whether its parked sentinel is live.

    A missing state file (a non-Claude tab) reads as neutral. A torn read — the
    hooks truncate then write, so a poll can see an empty or half-written file —
    reads as None, "unknown this poll", which the queue takes as the color it
    last held: read as neutral, it would count as an answer and reset the
    tab's place and clock. A closed parked tab's leftovers on a reused tty are
    deleted first (`parked_is_stale`), so a new tab there is neither green nor
    closed. An empty sentinel cannot be proven stale, so it reads as closed
    until the next session start on the tty clears it.
    """
    name = tty.rsplit("/", 1)[-1]
    _clear_stale_parked(name, session_uuid)
    closed = Path(f"{STATE_PREFIX}{name}.parked").is_file()
    try:
        color = Path(f"{STATE_PREFIX}{name}").read_text(encoding="utf-8").strip()
    except FileNotFoundError:
        return "neutral", closed
    except (OSError, ValueError):
        return None, closed
    if not color:
        return None, closed
    return _group_for_color(color), closed


def operator_prompt_age(path: str = OPERATOR_PROMPT_STAMP) -> float | None:
    """Seconds since the operator-prompt stamp was written, or None when there
    is none (no prompt since boot), it cannot be read, or it is dated in the
    future: after a wall-clock step back, clamping that to zero would hold the
    operator present until the clock caught up."""
    try:
        age = time.time() - Path(path).stat().st_mtime
    except OSError:
        return None
    return age if age >= 0 else None


def promote_cap(raw) -> float | None:
    """The promotion cap in seconds from a `user.dropset_promote_min` value, or None
    for no promotion: unset, empty, zero, negative or not a number."""
    try:
        minutes = float(str(raw).strip())
    except (TypeError, ValueError):
        return None
    if not minutes > 0 or minutes == float("inf"):
        return None
    return minutes * 60.0


def worker_kind(role: str | None, kind: str | None) -> str:
    """The kind group a tab waits in (`KINDS`): a board role, else chores for a
    chore or the auditor, designs for a plan agent, else executors — a task,
    and a tab of unknown kind, the daily roles with their switch off included.
    """
    if role in BOARD_ROLES:
        return "board"
    if role == AUDIT_ROLE:
        return "chores"
    return _KIND_OF_WORKER.get(kind, "executors")


@dataclass(frozen=True)
class TabView:
    """One poll's reading of a tab: what its sort depends on."""

    tab_id: str
    color: str | None = "neutral"  # yellow, green, neutral; None a torn read
    role: str | None = None  # a daily role
    kind: str | None = None  # a worker kind
    closed: bool = False  # a live parked sentinel
    cap: float | None = None  # promotion cap, seconds
    done_ask: bool = False  # a live done-ask sentinel


@dataclass
class _Held:
    """The per-tab state a queue keeps between polls."""

    color: str
    phase: str | None  # "waiting", "doneask", "closed" or None
    seq: int = 0
    waited: float = 0.0
    closed: bool = False  # the sentinel, whatever the phase


def phase_of(view: TabView) -> str | None:
    """Whether ``view`` is waiting, asking to be marked Done, closed, or
    neither — what seniority keys on.

    Yellow is waiting even on a closed tab: a prompt outranks the close. A
    closed tab is closed even with a done-ask mark: the close answered it.
    """
    if view.color == "yellow":
        return "waiting"
    if view.closed:
        return "closed"
    if view.done_ask and view.color == "green":
        return "doneask"
    return "waiting" if view.color == "green" else None


class Queue:
    """Pure FIFO ordering with present-time promotion, across every window.

    ``plan`` is called once per window per poll, with ``now`` a monotonic clock
    reading; ``forget`` once per poll with every live tab id. Nothing here
    touches iTerm, so the whole ordering is unit-testable.
    """

    def __init__(self) -> None:
        self.held: dict[str, _Held] = {}
        self.counter = 0
        self.last_answer: float | None = None
        self.last_tick: float | None = None

    def present(self, now: float) -> bool:
        """Whether the operator answered something within `PRESENT_SECONDS`."""
        return (
            self.last_answer is not None and now - self.last_answer <= PRESENT_SECONDS
        )

    def note_answer(self, at: float) -> None:
        """Record an answer at monotonic time ``at``, never moving the last one
        back: the stamp is re-read every poll at the same age."""
        if self.last_answer is None or at > self.last_answer:
            self.last_answer = at

    def _tick(self, now: float) -> None:
        # Every waiting tab's clock runs for the interval since the last call,
        # whichever window it is in, but only while the operator is present.
        if self.last_tick is not None and now > self.last_tick and self.present(now):
            elapsed = now - self.last_tick
            for held in self.held.values():
                if held.phase == "waiting":
                    held.waited += elapsed
        self.last_tick = now

    def _observe(self, view: TabView, now: float) -> _Held:
        phase = phase_of(view)
        held = self.held.get(view.tab_id)
        if held is None:
            held = self.held[view.tab_id] = _Held(view.color, None)
        elif held.color == "yellow" and view.color != "yellow":
            # A tab leaving yellow is the operator answering its dialog. Leaving
            # green is not: a wake-up clears green too, so the stamp decides.
            self.note_answer(now)
        held.color = view.color
        held.closed = view.closed
        if phase != held.phase:
            # Entering waiting or closed takes a fresh number at the back;
            # yellow-to-green stays "waiting", so it keeps the number it has.
            held.phase = phase
            held.waited = 0.0
            if phase is None:
                held.seq = 0
            else:
                self.counter += 1
                held.seq = self.counter
        return held

    def group(self, view: TabView, held: _Held) -> tuple[str, int]:
        """``(group, kind rank)`` for a tab already observed."""
        kind = worker_kind(view.role, view.kind)
        if view.color == "yellow":
            return "yellow", _KIND_RANK[kind]
        if view.closed:
            return "closed", 0
        if view.color == "green":
            if kind == "board":
                return "board", 0
            if view.done_ask:
                return "doneask", 0
            if view.cap is not None and held.waited >= view.cap:
                return "promoted", 0
            return kind, 0
        if view.role in DAILY_ROLES:
            return view.role, 0
        return "neutral", 0

    def plan(self, views: list[TabView], now: float) -> list[int]:
        """The indices of ``views`` (one window, current order) first to last."""
        self._tick(now)
        ranked = []
        for index, view in enumerate(views):
            if view.color is None:
                # A torn read: hold the color last seen, never a false change.
                held = self.held.get(view.tab_id)
                view = replace(view, color=held.color if held else "neutral")
            held = self._observe(view, now)
            group, rank = self.group(view, held)
            ranked.append((_PRIORITY[group], rank, held.seq, index))
        return [index for *_, index in sorted(ranked)]

    def forget(self, live: set, now: float) -> None:
        """Drop the state of tabs gone since the last poll. A closed tab gone —
        one carrying a live sentinel, yellow included — is the operator
        closing it, which counts as an answer."""
        for tab_id in [t for t in self.held if t not in live]:
            if self.held.pop(tab_id).closed:
                self.note_answer(now)


def renew_presence(queue: Queue, now: float, path: str = OPERATOR_PROMPT_STAMP):
    """Feed the operator-prompt stamp to ``queue`` as an answer at monotonic
    ``now`` less its wall-clock age."""
    age = operator_prompt_age(path)
    if age is not None:
        queue.note_answer(now - age)


def _first(values, order):
    return next((value for value in order if value in values), None)


async def _tab_markers(tab) -> tuple[str | None, str | None, float | None]:
    """``(daily role, worker kind, promotion cap)`` read across EVERY pane of
    ``tab``: the first daily role (`DAILY_ROLES`), the first worker kind
    (`WORKER_KINDS`), and the first readable cap.

    Every pane, not just the focused one, to match the dispatcher's lookup in
    `iterm_api._tab_role`: focusing a sibling pane of a split daily-role
    tab must not drop it out of its resting slot.
    """
    found, cap = set(), None
    for session in tab.sessions:
        role = await session.async_get_variable(ROLE_VARIABLE)
        found.add(LEGACY_ROLES.get(role, role))
        if cap is None:
            cap = promote_cap(await session.async_get_variable(PROMOTE_VARIABLE))
    return _first(found, DAILY_ROLES), _first(found, WORKER_KINDS), cap


async def _view(tab) -> TabView:
    session = tab.current_session
    if session is None:
        return TabView(tab.tab_id)
    color, closed, done_ask = "neutral", False, False
    tty = await session.async_get_variable("tty")
    if tty:
        # `session_id` is the bare UUID, the form the sentinels hold.
        color, closed = _read_state(tty, session.session_id)
        done_ask = _read_done_ask(tty, session.session_id)
    role, kind, cap = await _tab_markers(tab)
    return TabView(tab.tab_id, color, role, kind, closed, cap, done_ask)


async def _reorder_window(window, queue: Queue, now: float) -> list:
    """Reorder one window's tabs into its attention groups. Returns the
    window's tab ids."""
    tabs = list(window.tabs)
    views = [await _view(tab) for tab in tabs]
    desired = [tabs[i] for i in queue.plan(views, now)]
    if desired != tabs:
        # async_set_tabs preserves the selected tab, so a tab you're working in
        # moves to its queue slot but stays focused — it never steals focus.
        # No code path here selects a tab.
        await window.async_set_tabs(desired)
    return [view.tab_id for view in views]


async def main(connection):
    # Say which palette is in force. Running on the fallback hexes still works
    # but silently drifts the moment someone recolors iterm-colors.sh, and a
    # silent drift here degrades to "no attention ordering at all".
    if PALETTE_FROM_FILE:
        print(f"iterm-reorder: palette read from {palette_source()}")
    else:
        print(
            "iterm-reorder: iterm-colors.sh not found or unreadable — using "
            "built-in fallback hexes. If the palette has been recolored, "
            "attention ordering will not recognize the new states.",
            file=sys.stderr,
        )

    app = await iterm2.async_get_app(connection)
    queue = Queue()
    while True:
        live: set = set()
        clean = True
        now = time.monotonic()
        renew_presence(queue, now)
        for window in app.terminal_windows:
            # A tab or window closing between the snapshot and async_set_tabs is a
            # real race; isolate it so one bad window never kills the daemon.
            try:
                live.update(await _reorder_window(window, queue, now))
            except Exception as exc:  # noqa: BLE001 - daemon must survive any window error
                clean = False
                print(f"iterm-reorder: skipped a window: {exc}", file=sys.stderr)
        # Only prune when every window enumerated cleanly, so a transiently-erroring
        # window's live tabs aren't dropped (which would reset their FIFO slot).
        if clean:
            queue.forget(live, now)
        await asyncio.sleep(POLL_SECONDS)


if __name__ == "__main__":
    iterm2.run_forever(main)
