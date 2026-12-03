#!/usr/bin/env python3
"""Print one verb's slice of the schedule skill's rulings file, never the whole of it.

Measured (2026-11-30): ``.claude/skills/schedule/rulings.md`` (28 KB, about 7.5k
tokens) was read whole at the bootstrap of nine advisor sessions in one day —
seven architects, the scheduler and the curator — though each needs a handful
of its rulings. A first-turn payload is replayed on every later turn.

The file's ``## Reading by verb`` table names, per verb, the numbered rulings
and the ``##`` sections that verb's bootstrap reads. The rulings keep their
stable numbers (issues cite "ruling 7"), so the slice is cut by number rather
than by regrouping the file::

    python3 .claude/tools/rulings.py --verb curate
    python3 .claude/tools/rulings.py --ruling 7 --ruling 27
    python3 .claude/tools/rulings.py --check

``--verb`` prints the verb's rulings (each under its number) and sections,
after one header line naming the slice and its size against the file's.
``--ruling`` prints the named rulings alone — the read when one is in
question. ``--check`` prints nothing but a verdict: every table row must name
a known verb's rulings by an in-range number and its sections by an existing
heading. Exit 0 on success, 2 on a usage or table error.
"""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

RULINGS = Path(__file__).resolve().parents[1] / "skills" / "schedule" / "rulings.md"
NUMBERED = "The numbered rulings"
TABLE = "Reading by verb"


class RulingsError(Exception):
    """A malformed rulings file or an unknown verb, ruling or section."""


def sections(text: str) -> dict[str, str]:
    """Each ``## `` heading's name mapped to its text, heading line included."""
    out: dict[str, str] = {}
    name, lines = None, []
    for line in text.splitlines():
        if line.startswith("## "):
            if name is not None:
                out[name] = "\n".join(lines).rstrip()
            name, lines = line[3:].strip(), [line]
        elif name is not None:
            lines.append(line)
    if name is not None:
        out[name] = "\n".join(lines).rstrip()
    return out


def numbered(text: str) -> list[str]:
    """The numbered rulings in order; index ``n - 1`` is ruling ``n``.

    A ruling opens at a column-zero ``1.`` (the file numbers by position) and
    runs through its indented continuation lines.
    """
    body = sections(text).get(NUMBERED)
    if body is None:
        raise RulingsError(f"no '## {NUMBERED}' section")
    items: list[list[str]] = []
    for line in body.splitlines()[1:]:
        if re.match(r"\d+\. ", line):
            items.append([line])
        elif items and (line.startswith(" ") or not line.strip()):
            items[-1].append(line)
    return ["\n".join(item).rstrip() for item in items]


def verb_table(text: str) -> dict[str, tuple[list[int], list[str]]]:
    """The ``Reading by verb`` rows: verb -> (ruling numbers, section names)."""
    body = sections(text).get(TABLE)
    if body is None:
        raise RulingsError(f"no '## {TABLE}' section")
    rows: dict[str, tuple[list[int], list[str]]] = {}
    for line in body.splitlines():
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if not line.startswith("|") or len(cells) != 3 or cells[0] == "Verb":
            continue
        if set(cells[0]) <= {"-", ":", " "}:
            continue
        nums = [int(n) for n in re.findall(r"\d+", cells[1])]
        names = [s.strip() for s in cells[2].split(",") if s.strip() not in ("", "—")]
        rows[cells[0].strip("`")] = (nums, names)
    if not rows:
        raise RulingsError(f"'## {TABLE}' has no verb rows")
    return rows


def _ruling(items: list[str], n: int) -> str:
    if not 1 <= n <= len(items):
        raise RulingsError(f"no ruling {n} (the file numbers 1-{len(items)})")
    return re.sub(r"^\d+\.", f"{n}.", items[n - 1], count=1)


def check(text: str) -> list[str]:
    """Every problem in the table: an out-of-range ruling, a missing section,
    or a live ruling (one not struck through) no verb reads — a bootstrap
    would never see it.
    """
    items, heads = numbered(text), sections(text)
    problems, read = [], set()
    for verb, (nums, names) in verb_table(text).items():
        read.update(nums)
        problems += [f"{verb}: no ruling {n}" for n in nums if not 1 <= n <= len(items)]
        problems += [f"{verb}: no section '{s}'" for s in names if s not in heads]
    problems += [
        f"ruling {n} is in no verb's row"
        for n, item in enumerate(items, 1)
        if n not in read and not re.match(r"\d+\.\s+~~", item)
    ]
    return problems


def verb_slice(text: str, verb: str) -> str:
    """The verb's rulings under their numbers, then its sections, headed."""
    table = verb_table(text)
    if verb not in table:
        raise RulingsError(f"unknown verb '{verb}'; the table has {sorted(table)}")
    nums, names = table[verb]
    items, heads = numbered(text), sections(text)
    parts = [f"## {NUMBERED} (the {verb} slice)"]
    parts += [_ruling(items, n) for n in nums]
    for name in names:
        if name not in heads:
            raise RulingsError(f"{verb}: no section '{name}'")
        parts.append(heads[name])
    body = "\n\n".join(parts)
    head = (
        f"rulings | {verb}: rulings {', '.join(map(str, nums))}; sections "
        f"{', '.join(names) or 'none'} | {len(body)} of {len(text)} chars; "
        "one ruling in question: --ruling <n>"
    )
    return f"{head}\n\n{body}\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--verb", help="print this verb's slice")
    mode.add_argument(
        "--ruling", type=int, action="append", help="print ruling N (repeatable)"
    )
    mode.add_argument("--check", action="store_true", help="validate the table")
    parser.add_argument("--file", type=Path, default=RULINGS, help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    try:
        text = args.file.read_text(encoding="utf-8")
        if args.check:
            problems = check(text)
            for p in problems:
                print(f"rulings | {p}", file=sys.stderr)
            if problems:
                return 2
            print(f"rulings | OK {len(verb_table(text))} verb row(s)")
            return 0
        if args.verb:
            sys.stdout.write(verb_slice(text, args.verb))
            return 0
        items = numbered(text)
        sys.stdout.write("\n\n".join(_ruling(items, n) for n in args.ruling) + "\n")
        return 0
    except (OSError, RulingsError) as exc:
        print(f"rulings | error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
