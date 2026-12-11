#!/usr/bin/env python3
"""Fail a skill or convention doc that tells a session to write a working
file to a temp root or the client's scratchpad.

A session never chooses where a working file goes: it asks
``scratch_path.py dir`` and writes to that ``<scratch>`` directory, which
is per session, git-ignored and survives a resume (``.claude/shared/
task-scratch.md``). Before that rule the skills disagreed — one sent its
scratch to ``/private/tmp``, one to the client's scratchpad, one to fixed
``/tmp/merge-*.json`` names two sessions could share. This lint keeps a
new instruction of that kind from landing.

**It matches write instructions, not mentions.** Documents legitimately
name a temp root — the iTerm per-tty state, a tool's log, the rule itself
saying "never a temp root" — so a bare path passes. A line fails on:

* an **output flag** whose value is a temp-root or ``<scratchpad>`` path
  (``--out /tmp/x.json``, ``--ops-out=/private/tmp/…``, ``-F /tmp/m.txt``);
* a **write in prose** — a write verb, then ``to`` / ``in`` / ``into`` /
  ``under`` and, within a few words, a temp root or a scratchpad
  ("written to the session scratchpad", "go under ``/private/tmp``") —
  unless a negation governs the verb ("never write … to a temp root"); a
  ``not`` elsewhere in the clause does not count.

A line carrying ``scratch-writes: ok`` is exempt, for the rare document
that must quote a bad instruction.

Scope is the caller's (pre-commit's ``files:``), as for
``check_home_paths.py``. Stdlib only; tests in
``tests/test_scratch_writes.py``.
"""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

# A temp root, the client's scratchpad, or the retired placeholder.
TEMP = r"(?:/private)?/tmp\b|/var/tmp\b|/var/folders\b|\$\{?TMPDIR\b"
TARGET = rf"(?:{TEMP}|<scratchpad>|\bscratchpad\b)"

# An output flag, or git's `-F`, taking a temp-root or `<scratchpad>` path.
# Case-sensitive, so a read's `-f` (`tail -f`) is not taken for `-F`.
FLAG_RE = re.compile(rf"(?:--[a-z][\w-]*|-F)(?:\s+|=)[`'\"]?(?:{TEMP}|<scratchpad>)")

WRITE_VERBS = (
    "write|writes|writing|written|wrote|save|saves|saved|saving|spill|spills|"
    "spilled|park|parks|parked|put|puts|store|stores|stored|go|goes|land|lands"
)
# Verb, a short stretch, a preposition, at most three words, then the target.
# A verb right after a dot or backtick is a name (the `.parked` sentinel). The
# stretch may hold a dot only between word characters (`merge-ops.json`), so a
# sentence stop or a `.parked` name still ends it.
PROSE_RE = re.compile(
    rf"(?<![.`\w])(?:{WRITE_VERBS})\b(?:[^.;]|(?<=\w)\.(?=\w)){{0,60}}?"
    rf"\b(?:to|in|into|under)\s+(?:[\w'’-]+\s+){{0,3}}?[`'\"]?{TARGET}",
    re.IGNORECASE,
)
# A negation counts only where it governs the verb — right before it, or
# with a lone `to` between ("never write", "not to save", "rather than
# writing") — so a `not` elsewhere in the clause never hides a write.
NEGATION = r"\b(?:never|not|no|nor|don't|do not|instead of|rather than)\b"
GOVERNS_RE = re.compile(rf"{NEGATION}\s+(?:to\s+)?$", re.IGNORECASE)
NEGATION_RE = re.compile(NEGATION, re.IGNORECASE)
# A clause ends at a sentence stop, a semicolon, an em dash, a blank line or
# the start of a list item (a bullet carries no stop of its own).
CLAUSE_END_RE = re.compile(r"\n[ \t]*\n|\n(?=[ \t]*[-*+][ \t])|[.;!?](?=\s)| — ")

ESCAPE = "scratch-writes: ok"


def clauses(text: str):
    """``(start, clause)`` pairs covering ``text``."""
    start = 0
    for m in CLAUSE_END_RE.finditer(text):
        yield start, text[start : m.start()]
        start = m.end()
    yield start, text[start:]


def findings(text: str) -> list[tuple[int, str]]:
    """``(line, excerpt)`` per write instruction, sorted, one per line."""
    lines = text.split("\n")
    hits: dict[int, str] = {}

    def add(offset: int, length: int) -> None:
        line = text.count("\n", 0, offset) + 1
        last = text.count("\n", 0, offset + length) + 1
        # The escape may sit on any line the instruction spans.
        if any(ESCAPE in lines[n - 1] for n in range(line, last + 1)):
            return
        excerpt = " ".join(text[offset : offset + length].split())
        hits.setdefault(line, excerpt)

    for m in FLAG_RE.finditer(text):
        add(m.start(), m.end() - m.start())
    for start, clause in clauses(text):
        flat = clause.replace("\n", " ")
        for m in PROSE_RE.finditer(flat):
            if GOVERNS_RE.search(flat[: m.start()]) or NEGATION_RE.search(m.group(0)):
                continue
            add(start + m.start(), m.end() - m.start())
    return sorted(hits.items())


def run(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(
        prog="scratch_writes.py",
        description="Fail a temp-root or scratchpad write instruction.",
    )
    parser.add_argument("paths", nargs="*")
    args = parser.parse_args(argv)
    failed = 0
    for name in args.paths:
        try:
            text = Path(name).read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        for line, excerpt in findings(text):
            failed += 1
            print(
                f"{name}:{line}: write instruction names a temp root or "
                f"the scratchpad: {excerpt!r}"
            )
    if failed:
        print(
            f"scratch-writes: {failed} instruction(s) — point each at "
            "<scratch>/… (`scratch_path.py dir`), or mark a quoted one "
            f"with `{ESCAPE}`",
            file=sys.stderr,
        )
        return 1
    return 0


def main() -> int:
    return run(sys.argv[1:])


if __name__ == "__main__":
    sys.exit(main())
