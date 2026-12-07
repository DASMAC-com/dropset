#!/usr/bin/env python3
"""The daily roles' cycle mechanics — the `schedule` skill's "Cycling" section.

A daily-role session (the scheduler's `schedule`, the curator's `curate`) is a
hub, so its prefix only grows: every consult, board write and handoff is
replayed on every later turn, and session cost is roughly quadratic in length
(``docs/conventions/context-economy.md``). Cycling bounds that: close out, exit,
and let the launcher relaunch a fresh session in the same tab under the same
display name.

Usage::

    python3 .claude/tools/plan_cycle.py check
    python3 .claude/tools/plan_cycle.py snooze
    python3 .claude/tools/plan_cycle.py cycle
    python3 .claude/tools/plan_cycle.py live-name schedule-8
    python3 .claude/tools/plan_cycle.py knobs
    python3 .claude/tools/plan_cycle.py hold curate-2 analyze-2
    python3 .claude/tools/plan_cycle.py release
    python3 .claude/tools/plan_cycle.py --kind curate check

The daily kind defaults to ``$DS_DAILY_KIND``, which each launcher sets, else
``plan``; each kind keeps its own counter, marker and snooze file.

* ``check`` prints one JSON line — the session's prefix (input + cache read +
  cache write on the last assistant usage), two dollar figures priced at that
  usage's model's configured rate (``session_metrics.rates_for``), the thresholds, and
  ``due``. ``replay_usd`` is the prefix at the cache-read rate — the replay a
  cycle saves; ``next_turn_usd`` adds the last turn's cache write, the expected
  next one, at the 1h write rate; ``session_usd`` is the session to date,
  sub-agents included, priced as session metrics prices it. ``due`` fires on
  ``replay_usd``: a fresh session pays the write too, so cycling does not save
  it, and at 40-80x the read rate one tool result's write would otherwise swamp
  the length signal. A Claude subscription session records the same model id as a Bedrock one, so it is
  priced at Bedrock rates too, as ``fleet_cost.py`` prices it; only a model
  with no row falls back to the token threshold, and the line says so. Exit 0
  either way; the caller branches on ``due``.
* ``snooze`` is the "No" answer: it moves both thresholds past the current
  values by ``SNOOZE_USD`` / ``SNOOZE_TOKENS``.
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
* ``knobs`` is the launcher's re-read before a relaunch: one ``NAME=value``
  line per fleet or cargo knob (``RELAUNCH_KNOBS``) the runtime config sets
  now, and a stderr note per knob that differs from this shell's, so a value
  raised since the tab opened reaches the cycled session, and per knob line
  the re-read skips (indented, or not a plain literal). The launcher
  exports them, then runs the launch gate on the result.

The session's own id is computed exactly as the launcher computes it
(``resolve_session.daily_session_id`` plus the LAUNCH day's cycle counter, the
day arriving as ``DS_PLAN_DATE``), never found by listing the projects
directory.

Standard library only; tests in ``tests/test_plan_cycle.py``, run via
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

import resolve_session as rs  # noqa: E402
import session_dispatch as sd  # noqa: E402
import session_metrics as sm  # noqa: E402

#: Ratified starting values (the cycle design, 2026-10-05). Now only the
#: fallback for a model with no configured rate, and the source of the dollar values.
TOKEN_THRESHOLD = 250_000
SNOOZE_TOKENS = 50_000

PER_MTOK = 1_000_000

#: The advisor tier's cache-read rate per million tokens when the dollar
#: threshold replaced the token one. The dollar values below are the token
#: points priced at it, so on the advisor model the replay trips at exactly
#: 250k and day-one behavior is unchanged. Re-derive both after about a week of priced planning
#: days from the measured bootstrap cost: a cycle pays when a fresh bootstrap
#: costs less than the replay it saves.
ADVISOR_CACHE_READ = 0.275
USD_THRESHOLD = TOKEN_THRESHOLD * ADVISOR_CACHE_READ / PER_MTOK
SNOOZE_USD = SNOOZE_TOKENS * ADVISOR_CACHE_READ / PER_MTOK

#: How much of the transcript's tail is read to find the last usage. The prefix
#: is on the most recent assistant record, so the head is never needed; a miss
#: falls back to the whole file.
TAIL_BYTES = 1 << 20

#: The env var the launcher sets to the daily kind it launched, so a bare
#: `plan_cycle.py check` from inside a curator session serves `curate`.
KIND_ENV = "DS_DAILY_KIND"


def marker_name(kind: str) -> str:
    return f"{kind}-cycle-pending"


def snooze_name(kind: str) -> str:
    return f"{kind}-cycle-snooze"


#: The marker the launcher's loop checks on exit, beside the substrate markers,
#: and the snooze file — the scheduler's; each daily kind has its own pair
#: (`marker_name` / `snooze_name`), so the two daily roles never trip each other.
MARKER = marker_name("plan")
SNOOZE = snooze_name("plan")


class PlanCycleError(Exception):
    """A user-facing failure: surfaced to stderr, exits 2."""


def default_repo() -> Path:
    # This file sits at <repo>/.claude/tools/, and a scheduler session runs in
    # the base checkout, so its own location names the state directory.
    return Path(__file__).resolve().parents[2]


def session_id(repo: Path, date: str, kind: str = "plan") -> str:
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


def thresholds(repo: Path, sid: str, kind: str = "plan") -> tuple[float, int]:
    """The snoozed thresholds for this session, or the ratified defaults.

    Keyed by session id, so a snooze never outlives the session it was given in:
    a fresh cycle starts from the defaults. A file in the retired message-count
    shape reads as no snooze.
    """
    try:
        saved = json.loads((repo / rs.STATE_DIR / snooze_name(kind)).read_text())
        if saved.get("sid") == sid:
            return float(saved["usd"]), int(saved["tokens"])
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        pass
    return USD_THRESHOLD, TOKEN_THRESHOLD


def check(
    repo: Path, date: str, kind: str = "plan", price_session: bool = True
) -> dict:
    """The due verdict. ``price_session=False`` skips ``session_usd`` — a whole
    transcript read, sub-agents included — for the hook's per-call path."""
    sid = session_id(repo, date, kind)
    transcript = transcript_path(repo, sid)
    if not transcript.is_file():
        raise PlanCycleError(
            f"no transcript for this cycle's session {sid} at {transcript} — "
            f"was this session started by the `{kind}` launcher?"
        )
    usage, model = last_usage(transcript)
    prefix = prefix_of(usage)
    usd, tokens = thresholds(repo, sid, kind)
    status = {
        "sid": sid,
        "model": model,
        "prefix_tokens": prefix,
        "token_threshold": tokens,
        "usd_threshold": round(usd, 6),
    }
    rates = sm.rates_for(model)
    if rates is None:
        status.update(
            replay_usd=None,
            next_turn_usd=None,
            session_usd=None,
            fallback=f"no {sm.RATES_ENV} line for {model}: due on the token threshold",
            due=prefix >= tokens,
        )
        return status
    replay = replay_usd(usage, rates)
    session = session_usd(transcript, sid) if price_session else None
    status.update(
        replay_usd=round(replay, 6),
        next_turn_usd=round(next_turn_usd(usage, rates), 6),
        session_usd=None if session is None else round(session, 6),
        due=replay >= usd,
    )
    return status


def snooze(repo: Path, date: str, kind: str = "plan") -> dict:
    status = check(repo, date, kind)
    replay = status["replay_usd"] or 0.0
    saved = {
        "sid": status["sid"],
        "usd": max(replay, status["usd_threshold"]) + SNOOZE_USD,
        "tokens": max(status["prefix_tokens"], status["token_threshold"])
        + SNOOZE_TOKENS,
    }
    state = repo / rs.STATE_DIR
    state.mkdir(parents=True, exist_ok=True)
    (state / snooze_name(kind)).write_text(json.dumps(saved) + "\n")
    return saved


#: The daily kinds with a cycle loop; `analyze` has none, so the hook skips it.
CYCLING_KINDS = ("plan", "curate")

#: The words a due session sends each live sender. They carry the sender's
#: side, so no sender's skill needs it: keep the hand-over, never drop it.
HOLD_LINE = (
    "Hold your messages. I'm not ready. I need to cycle. Keep any hand-over "
    "and re-send it when my replacement says ready."
)

NUDGE = (
    "cycle due ({figure} against {threshold}): before any other ask or "
    'filing, run the busy-path cycle (`schedule` → "Cycling"): send each '
    'live sender "' + HOLD_LINE + '", record them with `plan_cycle.py hold '
    "NAME...` (a bare `hold` when none is live), then ask once: cycle now? "
    "Every ask is withheld until the hold is recorded."
)

COMPACTED = (
    "this {kind} session just auto-compacted. A cycling verb cycles, never "
    "compacts, so the compaction is a defect: say so to the operator in "
    'this turn, then run the busy-path cycle (`schedule` → "Cycling"). '
    "After a compaction `plan_cycle.py check` reads the shrunken prefix, "
    "so it cannot show the missed cycle."
)

#: The one "ready" wording, on a relaunch and after a "No" alike.
READY_LINE = "Ready: re-send what you held."

RELEASE = (
    "senders are holding their messages for this {kind} session: run "
    '`plan_cycle.py release` and send each name it prints "' + READY_LINE + '"'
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


def nudge(repo: Path, date: str, kind: str = "plan") -> str | None:
    """The hook's due line, or ``None``: once per crossing, never every call.

    A crossing is keyed by session id, the snoozed threshold and how many
    snooze steps the prefix now stands past it, so a session that lets the
    first line pass gets it again one step later, and a snooze re-arms it.
    """
    status = check(repo, date, kind, price_session=False)
    path = repo / rs.STATE_DIR / nudged_name(kind)
    if not status["due"]:
        # A compaction shrinks the prefix under the same sid and threshold, so
        # a stale key would swallow the re-crossing once it grows back.
        path.unlink(missing_ok=True)
        return None
    past, step, line = _due_line(status)
    key = {
        "sid": status["sid"],
        "threshold": status["usd_threshold"],
        # Rounded first: a dollar prefix exactly one step past reads 0.999...
        "step": int(round(past / step, 6)),
    }
    try:
        if json.loads(path.read_text()) == key:
            return None
    except (OSError, ValueError):
        pass
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(key) + "\n")
    return line


def _due_line(status: dict) -> tuple[float, float, str]:
    """How far past the threshold a due status stands, its step, and its line."""
    if status["replay_usd"] is None:
        past = status["prefix_tokens"] - status["token_threshold"]
        figure = f"{status['prefix_tokens']} tokens"
        threshold = f"{status['token_threshold']}"
        step: float = SNOOZE_TOKENS
    else:
        past = status["replay_usd"] - status["usd_threshold"]
        figure = f"${status['replay_usd']:.3f} replay"
        threshold = f"${status['usd_threshold']:.3f}"
        step = SNOOZE_USD
    return past, step, NUDGE.format(figure=figure, threshold=threshold)


def ask_gate(repo: Path, date: str, kind: str = "plan") -> str | None:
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
    return _due_line(status)[2]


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
    "crash before `plan_cycle.py cycle`): finish the procedure (`schedule` → "
    '"Cycling": the checkpoint, then `plan_cycle.py cycle`).'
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


def cycle(repo: Path, date: str, kind: str = "plan") -> str:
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
    raise PlanCycleError(
        f"marker written, but no live client holds session {sid} — type /exit "
        f"and the launcher relaunches."
    )


#: The knobs a cycle relaunch re-reads: the machine-load probe's four, the
#: cargo pool's two and the pool's off switch, which decides whether the
#: launch gate (`_ds_fleet_knobs`) requires the pair at all.
RELAUNCH_KNOBS = (
    *sd.FLEET_KNOBS,
    "DS_CARGO_LANES",
    "CARGO_BUILD_JOBS",
    "DS_CARGO_POOL",
)

#: Every assignment of a relaunch knob, anywhere on a line: after a declarer,
#: after `&&` or `then`, or the second of several.
_KNOB_ASSIGN = re.compile(r"(?<![A-Za-z0-9_])(" + "|".join(RELAUNCH_KNOBS) + r")=")
#: A value that opens a substitution, which the lexer would split at its first
#: space and so make look like a per-command prefix.
_SUBSTITUTION = ("`", "$(", '"$(', '"`')


def skipped_knob_lines(text: str) -> list[tuple[int, str, str]]:
    """``(line, name, why)`` for each knob assignment the re-read cannot take.

    `read_runtime_config` takes literal column-zero assignments from a line's
    first command only (`session_dispatch.line_assignments`), so an indented
    one (a function or conditional body), one after `&&` or a one-line `if`,
    or a non-literal value (a substitution, an arithmetic expansion, another
    variable) is left out, and its knob silently keeps the shell's value.
    Naming each one turns that documented gap into a visible one. Every knob
    assignment on every line is held against what the reader took from that
    line. A `NAME=v cmd` per-command prefix sets nothing in the profile, so it
    is not one, indented or not; a comment line is not either.
    """
    found = []
    for n, line in enumerate(text.splitlines(), 1):
        if line.lstrip().startswith("#"):
            continue
        taken = sd.line_assignments(line)
        for match in _KNOB_ASSIGN.finditer(line):
            name = match[1]
            if name in taken:
                continue
            rest = line[match.end() :]
            words = sd._first_command(line[match.start() :])
            substituted = rest.startswith(_SUBSTITUTION)
            if not substituted and words and not all("=" in w for w in words):
                continue  # a per-command prefix
            value = words[0].partition("=")[2] if words else ""
            if line[:1].isspace():
                why = "indented"
            elif substituted or not sd._LITERAL.fullmatch(value):
                why = "not a plain literal"
            else:
                why = "not the line's first command"
            found.append((n, name, why))
    return found


def relaunch_knobs(env, path: Path) -> tuple[dict[str, str], list[str]]:
    """The relaunch knobs the runtime config sets now, and a note per change.

    A daily-role tab's shell holds the knobs it was opened with, so a value the
    operator raised since then would never reach a cycled session. The config
    is read the way the dispatcher reads it (`session_dispatch.
    read_runtime_config`: literal column-zero assignments only); a knob it does
    not set, or an unreadable config, leaves the shell's value standing. Each
    knob line it skips gets a note (`skipped_knob_lines`), so a stale value is
    never silent.
    """
    config = sd.read_runtime_config(path)
    if config is None:
        return {}, [
            f"runtime config {path} unreadable; relaunching on this shell's knobs"
        ]
    values: dict[str, str] = {}
    notes = []
    try:
        text = path.read_text(errors="replace")
    except OSError:
        text = ""  # gone since the read above: nothing left to name
    for n, name, why in skipped_knob_lines(text):
        notes.append(
            f"{name}: line {n} of {path} is {why}, which the relaunch re-read "
            "skips; "
            + (
                f"relaunching on the literal {name}={config[name]} it also sets"
                if name in config
                else "relaunching on this shell's value"
            )
        )
    for name in RELAUNCH_KNOBS:
        if name not in config:
            continue
        held = env.get(name)
        if held != config[name]:
            notes.append(
                f"{name}: this shell holds {held or 'nothing'}, the runtime "
                f"config {config[name]}; relaunching on {config[name]}"
            )
        values[name] = config[name]
    return values, notes


def run(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(
        prog="plan_cycle.py", description="The planning hub's cycle mechanics."
    )
    parser.add_argument(
        "--repo", default=None, help="base checkout (default: this file's repo)"
    )
    parser.add_argument(
        "--date",
        default=None,
        metavar="YYYYMMDD",
        help="the launch date (default: $DS_PLAN_DATE, which the launcher "
        "sets, else today)",
    )
    parser.add_argument(
        "--kind",
        default=None,
        choices=rs.DAILY_KINDS,
        help=f"the daily kind (default: ${KIND_ENV}, which the launcher sets, "
        "else plan)",
    )
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("check", help="report prefix, dollar figures and whether due")
    sub.add_parser("snooze", help="push both thresholds out (the 'No' answer)")
    sub.add_parser("cycle", help="write the marker and end this client")
    live = sub.add_parser("live-name", help="exit 0 iff a live session holds NAME")
    live.add_argument("name")
    sub.add_parser("knobs", help="print the relaunch knobs the runtime config sets now")
    held = sub.add_parser("hold", help="record the senders told to hold their messages")
    held.add_argument("names", nargs="*", metavar="NAME", type=session_name)
    sub.add_parser("release", help="print the held senders to tell 'ready', and clear")
    args = parser.parse_args(argv[1:])

    if args.command == "knobs":
        values, notes = relaunch_knobs(os.environ, sd.runtime_config_path())
        for note in notes:
            print(f"cycle: {note}", file=sys.stderr)
        for name, value in values.items():
            print(f"{name}={value}")
        return 0
    repo = Path(os.path.abspath(args.repo)) if args.repo else default_repo()
    date = args.date or rs.launch_date()
    if args.command == "live-name":
        # Name-keyed only: a stray kind must not block the launcher's guard.
        holders = [s for s in live_sessions() if s.get("name") == args.name]
        return 0 if holders else 1
    kind = args.kind or os.environ.get(KIND_ENV) or "plan"
    if kind not in rs.DAILY_KINDS:
        raise PlanCycleError(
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
    except (PlanCycleError, rs.ResolveSessionError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
