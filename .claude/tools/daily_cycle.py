#!/usr/bin/env python3
"""The daily roles' cycle mechanics — the `schedule` skill's "Cycling" section.

A daily-role session (the scheduler's `schedule`, the curator's `curate`) is a
hub, so its prefix only grows: every consult, board write and handoff is
replayed on every later turn, and session cost is roughly quadratic in length
(``docs/conventions/context-economy.md``). Cycling bounds that: close out, exit,
and let the launcher relaunch a fresh session in the same tab under the same
display name.

Usage::

    python3 .claude/tools/daily_cycle.py check
    python3 .claude/tools/daily_cycle.py snooze
    python3 .claude/tools/daily_cycle.py cycle
    python3 .claude/tools/daily_cycle.py live-name schedule-8
    python3 .claude/tools/daily_cycle.py hold curate-2 audit-2
    python3 .claude/tools/daily_cycle.py release
    python3 .claude/tools/daily_cycle.py --kind curate check

The daily kind defaults to ``$DROPSET_DAILY_KIND``, which each launcher sets, else
``schedule``; each kind keeps its own counter, marker and snooze file.

* ``check`` prints one JSON line — the session's prefix (input + cache read +
  cache write on the last assistant usage), the role's threshold, its billed
  turns and turn limit, ``reached``, ``due``, and two dollar figures priced at
  that usage's model's configured rate (``session_metrics.rates_for``). ``due``
  fires on whichever limit is reached first: the dev config's
  ``cycle.prefix.<role>`` (250,000 tokens when the key is absent) or
  ``cycle.turns.<role>`` (no turn limit when unset, and ``turns`` is then
  ``null``). ``replay_usd`` is the prefix at the cache-read rate
  — what replaying it costs each turn; ``next_turn_usd`` adds the last turn's
  cache write, the expected next one, at the 1h write rate; ``session_usd`` is
  the session to date, sub-agents included, priced as session metrics prices
  it. A Claude subscription session records the same model id as a Bedrock
  one, so it is priced at Bedrock rates too, as ``fleet_cost.py`` prices it; a
  model with no row prints no dollar figure, and the line says so. Exit 0
  either way; the caller branches on ``due``.
* ``snooze`` is the "No" answer: it moves each reached line past the current
  value by a fifth of the role's configured limit.
* ``cycle`` writes the marker the launcher looks for, then ends this session's
  client. Run it only after the scheduler's checkpoint has verified.
* ``hold [NAME...]`` records the live senders a due session told to hold
  their messages (session names only; bare when none is live) and the holding
  session, which opens its ask gate; ``release`` prints them and clears the
  list, run by the replacement session once it is up (or after a "No"), which
  sends each one ``READY_LINE``.
* ``nudge``, ``ask_gate``, ``pending_release`` and the compaction-trigger pair
  (no subcommand: ``.claude/hooks/cycle_due.py`` calls them) are the busy path
  — ``check`` without the session price: a due line once per crossing, and
  every ask withheld until the hold, so a session that never idles still
  meets the cycle ask first.
* ``live-name NAME`` is the launcher's guard: exit 0 when a live session already
  holds NAME, 1 when none does. A relaunch under a live session's name would
  give the fleet two sessions answering to it and break worker addressing.

A relaunch needs no knob re-read here: the launcher's gate and every fleet
tool read the dev config live, so a value raised since the tab opened reaches
the cycled session as it is.

The session's own id is computed exactly as the launcher computes it
(``resolve_session.daily_session_id`` plus the LAUNCH day's cycle counter, the
day arriving as ``DROPSET_DAILY_DATE``), never found by listing the projects
directory.

Standard library only; tests in ``tests/test_daily_cycle.py``, run via
``make tools-tests``.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import signal
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import dev_config  # noqa: E402
import resolve_session as rs  # noqa: E402
import session_metrics as sm  # noqa: E402

#: The prefix size a role cycles at when its dev config key is absent, matching
#: the manifest's default so a daily session never loses its cycle check.
DEFAULT_PREFIX_TOKENS = 250_000

#: A no to the cycle ask moves the line out by this fraction of the threshold.
SNOOZE_DIVISOR = 5

PER_MTOK = 1_000_000

#: How much of the transcript's tail is read to find the last usage. The prefix
#: is on the most recent assistant record, so the head is never needed; a miss
#: falls back to the whole file.
TAIL_BYTES = 1 << 20

#: The env var the launcher sets to the daily kind it launched, so a bare
#: `daily_cycle.py check` from inside a curator session serves `curate`.
KIND_ENV = "DROPSET_DAILY_KIND"


def marker_name(kind: str) -> str:
    return f"{kind}-cycle-pending"


def snooze_name(kind: str) -> str:
    return f"{kind}-cycle-snooze"


class DailyCycleError(Exception):
    """A user-facing failure: surfaced to stderr, exits 2."""


def _limit(value: object) -> int | None:
    """A configured limit, or ``None`` for one unset or not a positive integer."""
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        return None
    return value


def prefix_threshold(kind: str) -> int:
    """The prefix size at which this kind's role is asked to cycle.

    An absent key, an unreadable config or a value below one all fall back to
    the default: the cycle check must never be lost to a config problem.
    """
    try:
        # Literal keys, so the manifest check finds each reader. A new daily
        # role is a branch here and in `turn_threshold`, and its manifest rows.
        if kind == "schedule":
            value = dev_config.get("cycle.prefix.scheduler")
        elif kind == "curate":
            value = dev_config.get("cycle.prefix.curator")
        else:
            return DEFAULT_PREFIX_TOKENS
    except dev_config.DevConfigError:
        return DEFAULT_PREFIX_TOKENS
    return _limit(value) or DEFAULT_PREFIX_TOKENS


def turn_threshold(kind: str) -> int | None:
    """The turn count at which this kind's role is asked to cycle, or ``None``
    for no turn limit: unset, unreadable or not a positive integer."""
    try:
        if kind == "schedule":
            value = dev_config.get("cycle.turns.scheduler")
        elif kind == "curate":
            value = dev_config.get("cycle.turns.curator")
        else:
            return None
    except dev_config.DevConfigError:
        return None
    return _limit(value)


def snooze_step(limit: int) -> int:
    """How far a no moves a line: a fifth of the role's configured limit."""
    return max(limit // SNOOZE_DIVISOR, 1)


def default_repo() -> Path:
    # This file sits at <repo>/.claude/tools/, and a scheduler session runs in
    # the base checkout, so its own location names the state directory.
    return Path(__file__).resolve().parents[2]


def session_id(repo: Path, date: str, kind: str = "schedule") -> str:
    return rs.daily_session_id(kind, date, rs.read_cycle(repo, date, kind))


def transcript_path(repo: Path, sid: str) -> Path:
    return rs.claude_home() / "projects" / rs.slugify(repo) / f"{sid}.jsonl"


def _assistant_usage(line: str) -> tuple[dict, str] | None:
    """An assistant record's usage block and the model it recorded.

    A zero-usage record — a failed request, recorded as a ``<synthetic>`` model
    — is skipped, so the search walks back to the last real prefix. Failures
    cluster in long sessions, exactly where a zero would hide a due cycle.
    """
    try:
        entry = json.loads(line)
    except json.JSONDecodeError:
        return None
    if entry.get("type") != "assistant":
        return None
    message = entry.get("message") or {}
    usage = message.get("usage")
    if not isinstance(usage, dict) or not prefix_of(usage):
        return None
    return usage, sm._model_of(message)


def last_usage(transcript: Path) -> tuple[dict, str]:
    """The last assistant usage — the prefix the next turn replays — and its model."""
    size = transcript.stat().st_size
    with transcript.open("rb") as fh:
        fh.seek(max(size - TAIL_BYTES, 0))
        tail = fh.read().decode("utf-8", errors="replace")
    lines = tail.splitlines()
    if size > TAIL_BYTES:
        lines = lines[1:]  # the first line of a mid-file seek is partial
    for line in reversed(lines):
        found = _assistant_usage(line)
        if found is not None:
            return found
    if size > TAIL_BYTES:
        for line in reversed(transcript.read_text(errors="replace").splitlines()):
            found = _assistant_usage(line)
            if found is not None:
                return found
    return {}, sm.UNRECORDED_MODEL


def _tokens(usage: dict, key: str) -> int:
    return int(usage.get(key) or 0)


def prefix_of(usage: dict) -> int:
    return sum(
        _tokens(usage, k)
        for k in (
            "input_tokens",
            "cache_read_input_tokens",
            "cache_creation_input_tokens",
        )
    )


def replay_usd(usage: dict, rates: sm.Rates) -> float:
    """The whole prefix read back from cache: what grows with length."""
    return prefix_of(usage) * rates.cache_read / PER_MTOK


def next_turn_usd(usage: dict, rates: sm.Rates) -> float:
    """The next turn's cost: the replay plus a cache write the size of the last
    one. Output is left out — it is not known yet, and it is not what grows
    with the prefix.
    """
    written = _tokens(usage, "cache_creation_input_tokens")
    return replay_usd(usage, rates) + written * rates.cache_write_1h / PER_MTOK


def session_usd(transcript: Path, sid: str) -> float | None:
    """The session to date, sub-agents included, its rated models only, or
    ``None`` when no billable model in it has a configured rate (session
    metrics withholds the figure then).
    """
    cost = sm.aggregate(transcript, sid)["total_cost"]
    return None if cost is None else cost.total()


def turns_of(transcript: Path) -> int:
    """The session's billed turns so far: each main-session assistant message
    with any billable tokens, once, however many records it is split over. The
    digest's turn rows count the same way, so a suggested limit and the enforced
    one share a unit.
    """
    seen: set[str] = set()
    anonymous = 0
    with transcript.open(errors="replace") as fh:
        for line in fh:
            if '"usage"' not in line:
                continue
            try:
                entry = json.loads(line)
            except json.JSONDecodeError:
                continue
            if entry.get("type") != "assistant":
                continue
            message = entry.get("message") or {}
            usage = message.get("usage")
            if not isinstance(usage, dict):
                continue
            if not (prefix_of(usage) or _tokens(usage, "output_tokens")):
                continue
            if message.get("id"):
                seen.add(message["id"])
            else:
                anonymous += 1
    return len(seen) + anonymous


def _snoozed(repo: Path, sid: str, kind: str) -> dict[str, int]:
    """The lines this session's snoozes moved, by ``tokens`` and ``turns``.

    Keyed by session id, so a snooze never outlives the session it was given in:
    a fresh cycle starts from the configured values. A file in a retired shape
    (message count, or the dollar pair) reads by its token field or as no snooze.
    """
    try:
        saved = json.loads((repo / rs.STATE_DIR / snooze_name(kind)).read_text())
        if saved.get("sid") != sid or "messages" in saved:
            return {}
        return {k: int(saved[k]) for k in ("tokens", "turns") if k in saved}
    except (OSError, ValueError, TypeError, AttributeError):
        return {}


def check(
    repo: Path, date: str, kind: str = "schedule", price_session: bool = True
) -> dict:
    """The due verdict. ``price_session=False`` skips ``session_usd`` — a whole
    transcript read, sub-agents included — for the hook's per-call path."""
    sid = session_id(repo, date, kind)
    transcript = transcript_path(repo, sid)
    if not transcript.is_file():
        raise DailyCycleError(
            f"no transcript for this cycle's session {sid} at {transcript} — "
            f"was this session started by the `{kind}` launcher?"
        )
    usage, model = last_usage(transcript)
    prefix = prefix_of(usage)
    snoozed = _snoozed(repo, sid, kind)
    tokens = snoozed.get("tokens", prefix_threshold(kind))
    turns = turn_limit = turn_threshold(kind)
    if turn_limit is not None:
        turns = turns_of(transcript)
        turn_limit = snoozed.get("turns", turn_limit)
    reached = ["prefix"] if prefix >= tokens else []
    if turns is not None and turns >= turn_limit:
        reached.append("turns")
    status = {
        "sid": sid,
        "model": model,
        "prefix_tokens": prefix,
        "token_threshold": tokens,
        # Both `None` with no turn limit: the count is a whole-transcript read,
        # taken only when a limit can use it.
        "turns": turns,
        "turn_threshold": turn_limit,
        "reached": reached,
        "due": bool(reached),
    }
    rates = sm.rates_for(model)
    if rates is None:
        status.update(
            replay_usd=None,
            next_turn_usd=None,
            session_usd=None,
            fallback=f"no {sm.RATES_KEY} entry for {model}: no dollar figure",
        )
        return status
    session = session_usd(transcript, sid) if price_session else None
    status.update(
        replay_usd=round(replay_usd(usage, rates), 6),
        next_turn_usd=round(next_turn_usd(usage, rates), 6),
        session_usd=None if session is None else round(session, 6),
    )
    return status


def snooze(repo: Path, date: str, kind: str = "schedule") -> dict:
    """Move each reached line past the current value, or every set line when
    none is reached (a no to a typed ``cycle``)."""
    status = check(repo, date, kind)
    reached = status["reached"]
    saved = {"sid": status["sid"], **_snoozed(repo, status["sid"], kind)}
    if "prefix" in reached or not reached:
        saved["tokens"] = max(
            status["prefix_tokens"], status["token_threshold"]
        ) + snooze_step(prefix_threshold(kind))
    if status["turns"] is not None and ("turns" in reached or not reached):
        saved["turns"] = max(status["turns"], status["turn_threshold"]) + snooze_step(
            turn_threshold(kind)
        )
    state = repo / rs.STATE_DIR
    state.mkdir(parents=True, exist_ok=True)
    (state / snooze_name(kind)).write_text(json.dumps(saved) + "\n")
    return saved


#: The daily kinds with a cycle loop; `audit` has none, so the hook skips it.
CYCLING_KINDS = rs.CYCLING_KINDS

#: The words a due session sends each live sender. They carry the sender's
#: side, so no sender's skill needs it: keep the hand-over, never drop it.
HOLD_LINE = (
    "Hold your messages. I'm not ready. I need to cycle. Keep any hand-over "
    "and re-send it when my replacement says ready."
)

NUDGE = (
    "cycle due ({reasons}): before any other ask or "
    'filing, run the busy-path cycle (`schedule` → "Cycling"): send each '
    'live sender "' + HOLD_LINE + '", record them with `daily_cycle.py hold '
    "NAME...` (a bare `hold` when none is live), then ask once: cycle now? "
    "Every ask is withheld until the hold is recorded."
)

COMPACTED = (
    "this {kind} session just auto-compacted. A cycling verb cycles, never "
    "compacts, so the compaction is a defect: say so to the operator in "
    'this turn, then run the busy-path cycle (`schedule` → "Cycling"). '
    "After a compaction `daily_cycle.py check` reads the shrunken prefix, "
    "so it cannot show the missed cycle."
)

#: The one "ready" wording, on a relaunch and after a "No" alike. Like
#: ``HOLD_LINE`` it carries the sender's side: a sender holding nothing
#: answers in one line instead of re-sending its state.
READY_LINE = (
    "Ready. Send only what you held back, never what you already sent. "
    'Nothing held: reply "nothing held".'
)

RELEASE = (
    "senders are holding their messages for this {kind} session: run "
    "`daily_cycle.py release` and send each name it prints '"
    + READY_LINE
    + '\' followed by "I have: ...", naming what your notes and the board '
    "hold from that sender (an edge cross-check, a hand-over), or `nothing`"
)

#: A session name as the launchers and `ListAgents` spell it (`curate-2`,
#: `task-2626`, `schedule-3`): no space or newline can split a recipient.
NAME_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")


def nudged_name(kind: str) -> str:
    return f"{kind}-cycle-nudged"


def held_name(kind: str) -> str:
    return f"{kind}-cycle-held"


def compact_name(kind: str) -> str:
    return f"{kind}-compact-trigger"


def session_name(value: str) -> str:
    """argparse ``type=`` for ``hold``: a session name, never free text."""
    if not NAME_RE.fullmatch(value):
        raise argparse.ArgumentTypeError(f"{value!r} is not a session name")
    return value


def nudge(repo: Path, date: str, kind: str = "schedule") -> str | None:
    """The hook's due line, or ``None``: once per crossing, never every call.

    A crossing is keyed by session id, each limit's snoozed threshold and how
    many snooze steps the session now stands past it, so a session that lets the
    first line pass gets it again one step later (or when the other limit is
    reached too), and a snooze re-arms it.
    """
    status = check(repo, date, kind, price_session=False)
    path = repo / rs.STATE_DIR / nudged_name(kind)
    if not status["due"]:
        # A compaction shrinks the prefix under the same sid and threshold, so
        # a stale key would swallow the re-crossing once it grows back.
        path.unlink(missing_ok=True)
        return None
    steps, line = _due_line(status, kind)
    key = {
        "sid": status["sid"],
        "threshold": status["token_threshold"],
        "turn_threshold": status["turn_threshold"],
        "steps": steps,
    }
    try:
        if json.loads(path.read_text()) == key:
            return None
    except (OSError, ValueError):
        pass
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(key) + "\n")
    return line


def _due_line(status: dict, kind: str) -> tuple[dict[str, int], str]:
    """The snooze steps a due status stands past each reached limit, and its
    line, which names each of them.

    The prefix figure carries the dollar cost per turn of replaying it beside it
    when the model has a rate.
    """
    steps, reasons = {}, []
    if "prefix" in status["reached"]:
        past = status["prefix_tokens"] - status["token_threshold"]
        steps["prefix"] = past // snooze_step(prefix_threshold(kind))
        figure = f"{status['prefix_tokens']} tokens"
        if status["replay_usd"] is not None:
            figure += f", ${status['replay_usd']:.3f} replay per turn"
        reasons.append(
            f"prefix limit: {figure} against {status['token_threshold']} tokens"
        )
    if "turns" in status["reached"]:
        past = status["turns"] - status["turn_threshold"]
        steps["turns"] = past // snooze_step(turn_threshold(kind))
        reasons.append(
            f"turn limit: {status['turns']} turns against "
            f"{status['turn_threshold']} turns"
        )
    return steps, NUDGE.format(reasons="; ".join(reasons))


def ask_gate(repo: Path, date: str, kind: str = "schedule") -> str | None:
    """The reason to withhold an ask, or ``None`` to let it through.

    Not deduped: while the session is due and has recorded no hold of its own,
    **every** ask is withheld, so no batch ask reaches the operator ahead of
    the cycle ask whichever call first saw the crossing. The hold (a bare
    ``hold`` when no sender is live) opens the gate for the cycle ask; a
    snooze ends the due.
    """
    status = check(repo, date, kind, price_session=False)
    if not status["due"] or _hold_record(repo, date, kind)["sid"] == status["sid"]:
        return None
    return _due_line(status, kind)[1]


def hold(repo: Path, date: str, kind: str, names: list[str]) -> list[str]:
    """Record the senders told to hold, merged with any already held today,
    and the holding session, whose ask gate the record opens.

    The file outlives the cycle, so the replacement session's `release` finds
    whom to tell it is up. A list from another day reads as empty.
    """
    names = list(dict.fromkeys(names))
    held = [n for n in _held(repo, date, kind) if n not in names] + names
    saved = {"date": date, "sid": session_id(repo, date, kind), "names": held}
    path = repo / rs.STATE_DIR / held_name(kind)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(saved) + "\n")
    return held


def _hold_record(repo: Path, date: str, kind: str) -> dict:
    """Today's hold as ``{"sid", "names"}``; an absent, stale or corrupt file
    reads as no hold."""
    record: dict = {"sid": None, "names": []}
    try:
        saved = json.loads((repo / rs.STATE_DIR / held_name(kind)).read_text())
        if saved.get("date") != date:
            return record
        names = saved.get("names")
        if isinstance(names, list):
            record["names"] = [
                n for n in names if isinstance(n, str) and NAME_RE.fullmatch(n)
            ]
        if isinstance(saved.get("sid"), str):
            record["sid"] = saved["sid"]
    except (OSError, ValueError, TypeError, AttributeError):
        pass
    return record


def _held(repo: Path, date: str, kind: str) -> list[str]:
    return _hold_record(repo, date, kind)["names"]


MID_CYCLE = (
    "this {kind} session held its senders and did not finish cycling (a "
    "crash before `daily_cycle.py cycle`): finish the procedure (`schedule` → "
    '"Cycling": the checkpoint, then `daily_cycle.py cycle`).'
)


def mid_cycle(repo: Path, date: str, kind: str) -> bool:
    """Today's hold is this very session's: it was resumed before it cycled."""
    return _hold_record(repo, date, kind)["sid"] == session_id(repo, date, kind)


def pending_release(repo: Path, date: str, kind: str) -> bool:
    """Senders are held by **another** session — the one this replaced. A
    resume of the holding session itself is still due, so it gets no release."""
    record = _hold_record(repo, date, kind)
    return bool(record["names"]) and record["sid"] != session_id(repo, date, kind)


def release(repo: Path, date: str, kind: str) -> list[str]:
    """The senders to tell ``READY_LINE``, clearing the list."""
    held = _held(repo, date, kind)
    (repo / rs.STATE_DIR / held_name(kind)).unlink(missing_ok=True)
    return held


def record_compact(repo: Path, kind: str, trigger: str) -> None:
    """``PreCompact``'s trigger (``manual`` / ``auto``), for the start to read:
    ``SessionStart`` does not say which, and only ``auto`` is the defect —
    a manual compaction is the operator's lever."""
    path = repo / rs.STATE_DIR / compact_name(kind)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(trigger + "\n")


def take_compact(repo: Path, kind: str) -> str | None:
    """The recorded trigger, cleared; ``None`` when none was recorded."""
    path = repo / rs.STATE_DIR / compact_name(kind)
    try:
        trigger = path.read_text().strip()
    except OSError:
        return None
    path.unlink(missing_ok=True)
    return trigger


def live_sessions() -> list[dict]:
    """Every Claude Code session registered as running, live pid only.

    The client writes ``<claude_home>/sessions/<pid>.json`` while it runs; a
    crashed client can leave one behind, so the pid is probed rather than trusted.
    A pid owned by another user is not live for this purpose: the registry is
    per-user, so such a pid can only be a stale file's number reused.
    """
    found = []
    for path in sorted((rs.claude_home() / "sessions").glob("*.json")):
        try:
            entry = json.loads(path.read_text())
            pid = int(entry["pid"])
        except (OSError, ValueError, KeyError, TypeError):
            continue
        try:
            os.kill(pid, 0)
        except (ProcessLookupError, PermissionError):
            continue
        found.append(entry)
    return found


def _started(entry: dict) -> int:
    """A registry entry's start time; malformed reads as oldest, never raises."""
    try:
        return int(entry.get("startedAt") or 0)
    except (TypeError, ValueError):
        return 0


def cycle(repo: Path, date: str, kind: str = "schedule") -> str:
    """Write the marker, then end this session's client. Returns its pid.

    The id is deterministic, so a crashed earlier client of the same session
    can leave a registry file naming it; when several live entries match, the
    most recently started is this one.
    """
    sid = session_id(repo, date, kind)
    state = repo / rs.STATE_DIR
    state.mkdir(parents=True, exist_ok=True)
    (state / marker_name(kind)).write_text(sid + "\n")
    mine = [e for e in live_sessions() if e.get("sessionId") == sid]
    if mine:
        entry = max(mine, key=_started)
        os.kill(int(entry["pid"]), signal.SIGTERM)
        return str(entry["pid"])
    raise DailyCycleError(
        f"marker written, but no live client holds session {sid} — type /exit "
        f"and the launcher relaunches."
    )


def run(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(
        prog="daily_cycle.py", description="The daily roles' cycle mechanics."
    )
    parser.add_argument(
        "--repo", default=None, help="base checkout (default: this file's repo)"
    )
    parser.add_argument(
        "--date",
        default=None,
        metavar="YYYYMMDD",
        help="the launch date (default: $DROPSET_DAILY_DATE, which the launcher "
        "sets, else today)",
    )
    parser.add_argument(
        "--kind",
        default=None,
        choices=rs.DAILY_KINDS,
        help=f"the daily kind (default: ${KIND_ENV}, which the launcher sets, "
        "else schedule)",
    )
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("check", help="report prefix, dollar figures and whether due")
    sub.add_parser("snooze", help="push the threshold out (the 'No' answer)")
    sub.add_parser("cycle", help="write the marker and end this client")
    live = sub.add_parser("live-name", help="exit 0 iff a live session holds NAME")
    live.add_argument("name")
    held = sub.add_parser("hold", help="record the senders told to hold their messages")
    held.add_argument("names", nargs="*", metavar="NAME", type=session_name)
    sub.add_parser("release", help="print the held senders to tell 'ready', and clear")
    args = parser.parse_args(argv[1:])

    repo = Path(os.path.abspath(args.repo)) if args.repo else default_repo()
    date = args.date or rs.launch_date()
    if args.command == "live-name":
        # Name-keyed only: a stray kind must not block the launcher's guard.
        holders = [s for s in live_sessions() if s.get("name") == args.name]
        return 0 if holders else 1
    kind = args.kind or os.environ.get(KIND_ENV) or "schedule"
    if kind not in rs.DAILY_KINDS:
        raise DailyCycleError(
            f"${KIND_ENV} is {kind!r}, not one of {', '.join(rs.DAILY_KINDS)}"
        )

    if args.command == "check":
        print(json.dumps(check(repo, date, kind)))
    elif args.command == "snooze":
        print(json.dumps(snooze(repo, date, kind)))
    elif args.command == "hold":
        held = hold(repo, date, kind, args.names)
        print(f"holding: {' '.join(held)}" if held else "holding: none live")
    elif args.command == "release":
        names = release(repo, date, kind)
        print(f"release: {' '.join(names)}" if names else "release: none held")
    else:
        print(f"cycling: ended client pid {cycle(repo, date, kind)}")
    return 0


def main() -> int:
    try:
        return run(sys.argv)
    except (DailyCycleError, rs.ResolveSessionError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
