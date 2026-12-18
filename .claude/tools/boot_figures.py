#!/usr/bin/env python3
"""What a session loaded in its bootstrap, the Planning reads after it, and an
plan session's rounds: three figures read off the main transcript, one
call per record from :class:`session_metrics.SessionAggregator`.

**Bootstrap contents** are the bytes the transcript records before the
bootstrap ends (``bootstrap_marker``), by kind, converted to tokens with the
session's bytes-per-token ratio: the resident instructions files, the skills
(the listing and each invoked body), the Planning document, the issue and its
comments, other files read, and everything else. Each tool result lands in
exactly one kind, chosen by the call that made it; a call matching none lands
in ``other``. The system prompt and tool schemas are not in the transcript, so
they are not counted.

**Planning reads after** counts the ``planning_doc.py`` calls (a ``patch`` is a
write, not a read) made once the bootstrap has ended.

**Plan session rounds** (the ``architect`` key): ``spec_markers.py fold`` prints the spec's line, open,
tick and round counts on every fold; each fold whose output carries them is one
round, closed at that fold's turn. A round's turns and cost are the main-loop
turns since the previous fold (the first from the bootstrap's end). A session
with no fold output has no rounds. Tasks filed are the ``linear_issue.py
create`` calls. Stdlib only; tests live in ``tests/test_boot_figures.py``.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

KINDS = ("instructions", "skills", "planning", "issue", "files", "other")

# A tool call is the command's head (an optional ``python3`` and ``run_quiet``
# wrapper before it), so ``git add .../planning_doc.py`` or a search naming the
# file is no call.
_HEAD = r"^\s*(?:python3?\s+\S*run_quiet\.py\s+(?:--\s+)?)?(?:python3?\s+)?(?:\S*/)?"
_PLANNING_CALL = re.compile(_HEAD + r"planning_doc\.py\b(?!\s+patch\b)")
_PLANNING_ANY = re.compile(_HEAD + r"planning_doc\.py\b")
_ISSUE_CALL = re.compile(_HEAD + r"linear_issue\.py\s+(?:read|comments)\b")
_CREATE_CALL = re.compile(_HEAD + r"linear_issue\.py\s+create\b")
_FOLD_CALL = re.compile(r"spec_markers\.py\s+fold\b")
_MCP_ISSUE = re.compile(r"^mcp__\S*linear\S*__(?:get_issue|list_comments)$", re.I)
_MCP_PLANNING = re.compile(r"^mcp__\S*linear\S*__get_document$", re.I)
# ``lines 540/400 OVER, open 7/8, ticks 3/20, rounds 3/8``; a limit may be ``?``.
_SIZES = re.compile(
    r"lines (\d+)/[^,\n]*, open (\d+)/[^,\n]*, ticks (\d+)/[^,\n]*, rounds (\d+)/"
)
_ISSUE_FILES = frozenset({"spec.md", "comments.md"})
# ``planning_doc.py --out <scratch>/planning.md`` is the one spill the skills
# name, so only that basename is the Planning document; a decoy such as
# ``planning-notes.md`` is an ordinary file.
_PLANNING_SPILL = "planning.md"


def classify(name: str, tool_input) -> str:
    """The kind of bootstrap content one tool call's result is."""
    data = tool_input if isinstance(tool_input, dict) else {}
    if _MCP_PLANNING.match(name):
        return "planning"
    if _MCP_ISSUE.match(name):
        return "issue"
    if name == "Bash":
        command = data.get("command")
        command = command if isinstance(command, str) else ""
        if _PLANNING_ANY.search(command):
            return "planning"
        if _ISSUE_CALL.search(command):
            return "issue"
        return "other"
    if name == "Read":
        path = data.get("file_path")
        path = path if isinstance(path, str) else ""
        base = path.rsplit("/", 1)[-1]
        if base == _PLANNING_SPILL:
            return "planning"
        return "issue" if base in _ISSUE_FILES else "files"
    return "other"


@dataclass
class Fold:
    lines: int
    open: int
    ticks: int
    rounds: int
    turn: int  # main-loop turns billed when the fold's output arrived


@dataclass
class Tracker:
    bytes: dict[str, int] = field(default_factory=lambda: dict.fromkeys(KINDS, 0))
    planning_after: int = 0
    tasks: int = 0
    folds: list[Fold] = field(default_factory=list)
    _kind_of: dict[str, str] = field(default_factory=dict)
    _seen: set[str] = field(default_factory=set)
    _fold_calls: set[str] = field(default_factory=set)

    def add(self, kind: str, size: int) -> None:
        self.bytes[kind if kind in KINDS else "other"] += size

    def observe_tool_use(self, tid: str, name: str, tool_input, in_bootstrap: bool):
        if tid in self._seen:
            return
        self._seen.add(tid)
        command = tool_input.get("command") if isinstance(tool_input, dict) else None
        command = command if isinstance(command, str) else ""
        if name == "Bash":
            if _CREATE_CALL.search(command):
                self.tasks += 1
            if _FOLD_CALL.search(command):
                self._fold_calls.add(tid)
        if in_bootstrap:
            self._kind_of[tid] = classify(name, tool_input)
        elif name == "Bash" and _PLANNING_CALL.search(command):
            self.planning_after += 1

    def observe_tool_result(self, tid: str, size: int, text: str, turn: int) -> None:
        kind = self._kind_of.pop(tid, None)
        if kind is not None:
            self.add(kind, size)
        if tid in self._fold_calls:
            self._fold_calls.discard(tid)
            found = _SIZES.search(text)
            if found:
                self.folds.append(Fold(*map(int, found.groups()), turn))

    def finish(self, ratio: float, rows: list[dict], boot_rows: int) -> dict:
        """The report figures: ``contents`` (tokens by kind), ``bytes`` (the raw
        count by kind), the later Planning reads and the ``architect`` block (the
        plan session's rounds; ``None`` with no fold output)."""
        contents = {k: round(v / ratio) for k, v in self.bytes.items()}
        rounds = []
        start = boot_rows
        for fold in self.folds:
            if fold.turn < start:
                continue  # a fold inside the bootstrap is no round
            end = fold.turn
            rounds.append(
                {
                    "turns": end - start,
                    "questions": fold.open,
                    "ticks": fold.ticks,
                    "lines": fold.lines,
                    "rows": rows[start:end],
                }
            )
            start = end
        return {
            "contents": contents,
            "bytes": dict(self.bytes),
            "planning_after": self.planning_after,
            "architect": ({"rounds": rounds, "tasks": self.tasks} if rounds else None),
        }
