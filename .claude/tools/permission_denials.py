#!/usr/bin/env python3
"""Permission-mode denials per session, for the daily digest's
``## Permission denials`` section.

A **denial** is a tool result flagged ``is_error`` whose text carries one of
:data:`DENIAL_PHRASES`. Only error results count: a file read or an issue
body that merely quotes the phrase is not a denial, nor is an error result
quoting it past its opening :data:`PHRASE_WINDOW`. Only the main transcript is
scanned: the review tools run in the main loop, so a sub-agent's denial is
outside the count. When a client version
words the denial differently the count goes to zero silently, so the phrases
live in this one list and the test fixture pins the current wording.

Each denial is keyed by the denied tool — for a Bash call the script or
command name (``review_diff.py``, ``git``) — and carries the classifier's
reason and the call that preceded it, both truncated with hash-like arguments
redacted. Nothing else of the conversation is reported.

When either review tool (:data:`PROBE_TOOLS`) appears in a day's count, the
line says an attended probe is owed; the session reading the digest hands
that to the curator.

Stdlib only; tests live in ``tests/test_permission_denials.py``.
"""

from __future__ import annotations

import json
import re
import shlex
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

import session_metrics as sm

# The permission-mode wording, current client. Keep every variant here.
DENIAL_PHRASES = (
    "Blocked by auto mode",
    "denied by the Claude Code auto mode classifier",
)
# A denial of either names an owed attended probe.
PROBE_TOOLS = ("review_diff.py", "wait_for_checks.py")
# Truncation for the reason and the preceding call, and for a tool key.
MAX_TEXT = 80
MAX_KEY = 40
# The phrase must open the result (the client's own wording leads it); an
# error result quoting it further in — a failing test's output — is not one.
PHRASE_WINDOW = 200
INTERPRETERS = frozenset({"python", "python3", "node", "bash", "sh", "zsh"})
INLINE_FLAGS = frozenset({"-c", "-e"})
# A word that only launches the next one (`env python3 x.py`).
LAUNCHERS = frozenset({"env", "exec", "command"})
_VERSIONED_RE = re.compile(r"^python3\.\d+$")
_HASH_RE = re.compile(r"\b[0-9a-f]{7,64}\b")
_ENV_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")


@dataclass(frozen=True)
class Denial:
    stamp: str
    tool: str
    reason: str
    preceded_by: str
    # The denied call's id: a resumed session's copy of a record keeps it, so
    # the digest counts a denial once across transcripts.
    use_id: str = ""

    @property
    def day(self) -> str:
        return self.stamp[:10]


def redact(text: str, limit: int = MAX_TEXT) -> str:
    """One line, hash-like runs replaced, cut at ``limit``."""
    line = " ".join(text.split())
    line = _HASH_RE.sub("<hash>", line)
    return line if len(line) <= limit else line[: limit - 1] + "…"


def bash_name(command: str) -> str:
    """The script or command a shell line runs: the interpreter's script for
    ``python3 .claude/tools/x.py …``, else the first word past any ``VAR=``."""
    try:
        words = shlex.split(command)
    except ValueError:
        words = command.split()
    words = [w for w in words if not _ENV_RE.match(w)]
    while words and Path(words[0]).name in LAUNCHERS:
        words = words[1:]
    if not words:
        return "Bash"
    first = Path(words[0]).name
    if first in INTERPRETERS or _VERSIONED_RE.match(first):
        rest = iter(words[1:])
        for word in rest:
            if word in INLINE_FLAGS:
                # Inline code is never a key: it may carry anything.
                return first
            if word == "-m":
                return next(rest, first)
            if not word.startswith("-"):
                return Path(word).name
    return first


def tool_key(name: str, tool_input: dict) -> str:
    command = tool_input.get("command") if isinstance(tool_input, dict) else None
    key = bash_name(command) if name == "Bash" and isinstance(command, str) else name
    return redact(key or "unknown", MAX_KEY).replace("`", "'")


def call_summary(name: str, tool_input: dict) -> str:
    command = tool_input.get("command") if isinstance(tool_input, dict) else None
    if name == "Bash" and isinstance(command, str):
        return redact(command)
    return name or "unknown"


def _result_text(part: dict) -> str:
    content = part.get("content")
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(
            c["text"]
            for c in content
            if isinstance(c, dict) and isinstance(c.get("text"), str)
        )
    return ""


def _reason(text: str) -> str:
    """The classifier's words after the phrase, else the whole text."""
    for phrase in DENIAL_PHRASES:
        at = text.find(phrase)
        if at >= 0:
            tail = text[at + len(phrase) :].lstrip(" :.,—-")
            return redact(tail or phrase)
    return redact(text)


def scan_records(
    records, since: str | None = None, until: str | None = None
) -> list[Denial]:
    """The denials in one transcript's records, stamped in ``[since, until)``."""
    calls: dict[str, tuple[str, dict]] = {}
    order: list[str] = []
    out: list[Denial] = []
    for rec in records:
        if not isinstance(rec, dict):
            continue
        content = (rec.get("message") or {}).get("content")
        if not isinstance(content, list):
            continue
        if rec.get("type") == "assistant":
            for part in content:
                if (
                    isinstance(part, dict)
                    and part.get("type") == "tool_use"
                    and part.get("id")
                ):
                    calls[part["id"]] = (part.get("name"), part.get("input") or {})
                    order.append(part["id"])
            continue
        if rec.get("type") != "user":
            continue
        stamp = sm.utc_stamp(rec.get("timestamp")) or ""
        if (since and stamp < since) or (until and stamp >= until):
            continue
        for part in content:
            if not (
                isinstance(part, dict)
                and part.get("type") == "tool_result"
                and part.get("is_error") is True
            ):
                continue
            text = _result_text(part)
            head = text.lstrip()[:PHRASE_WINDOW]
            if not any(p in head for p in DENIAL_PHRASES):
                continue
            use_id = part.get("tool_use_id")
            name, tool_input = calls.get(use_id, ("unknown", {}))
            at = order.index(use_id) if use_id in order else 0
            before = calls.get(order[at - 1]) if at > 0 else None
            out.append(
                Denial(
                    stamp=stamp,
                    tool=tool_key(name, tool_input),
                    reason=_reason(text),
                    preceded_by=call_summary(*before) if before else "(none)",
                    use_id=use_id or "",
                )
            )
    return out


def scan(
    path: Path, since: str | None = None, until: str | None = None
) -> list[Denial]:
    def records():
        for line in sm._read_lines(path):
            try:
                yield json.loads(line)
            except ValueError:
                continue

    return scan_records(records(), since, until)


def day_lines(sessions: dict[str, list[Denial]]) -> tuple[list[str], list[str]]:
    """One summary line per UTC day, tools ranked by count; and the flagged
    lines (an owed probe)."""
    by_day: dict[str, Counter] = {}
    touched: dict[str, set[str]] = {}
    for session, denials in sessions.items():
        for d in denials:
            by_day.setdefault(d.day, Counter())[d.tool] += 1
            touched.setdefault(d.day, set()).add(session)
    if not by_day:
        return ["No permission denial."], []
    out, flags = [], []
    for day in sorted(by_day):
        counts = by_day[day]
        ranked = ", ".join(f"`{t}` {n}" for t, n in counts.most_common())
        line = (
            f"- {day}: {sum(counts.values())} denial(s) over "
            f"{len(touched[day])} session(s) — {ranked}"
        )
        owed = [t for t in PROBE_TOOLS if t in counts]
        if owed:
            probe = f"attended probe owed ({', '.join(owed)}): hand it to the curator"
            line += f"; {probe}"
            flags.append(f"{day}: {probe}")
        out.append(line)
    return out, flags


def session_rows(sessions: dict[str, list[Denial]], label) -> list[str]:
    """The per-session series: one row per denial, ``label`` naming the
    session."""
    out = [
        "| session | at (UTC) | tool | reason | preceded by |",
        "|---|---|---|---|---|",
    ]
    for session, denials in sessions.items():
        for d in denials:
            cells = [label(session), d.stamp, d.tool, d.reason, d.preceded_by]
            cells = [c.replace("|", "\\|").replace("`", "'") for c in cells]
            out.append(
                f"| {cells[0]} | {cells[1]} | `{cells[2]}` | {cells[3]} | "
                f"`{cells[4]}` |"
            )
    return out


def digest_section(
    sessions: dict[str, list[Denial]], label=str, full: bool = False
) -> tuple[list[str], list[str]]:
    """The ``## Permission denials`` body and its flagged lines. The
    per-session rows only with ``full``; otherwise a pointer to the flag."""
    seen: set[str] = set()
    unique: dict[str, list[Denial]] = {}
    for session, denials in sessions.items():
        for d in denials:
            if d.use_id and d.use_id in seen:
                continue
            seen.add(d.use_id)
            unique.setdefault(session, []).append(d)
    sessions = unique
    lines, flags = day_lines(sessions)
    if sessions:
        lines.append("")
        if full:
            lines += session_rows(sessions, label)
        else:
            lines.append("_Per-session rows: `--denials-full`._")
    return lines, flags
