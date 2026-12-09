#!/usr/bin/env python3
"""The ``**Grows**:`` filing field: its one line shape, parsed, checked, summed.

A filed task that adds text to a size-limited file carries one line,
``**Grows**: <path> +~<bytes>``, entries comma-separated, each path holding a
directory (``./CLAUDE.md``, never a bare ``name.ext``). The rule's wording is
``docs/conventions/linear-filing.md`` → "Structured filing fields"; this module
is the shape's one source, so every writer emits and checks the same line:

- ``linear_issue.py create`` refuses a body whose line is malformed — the
  scheduler's live-day filing and every other filer on that path;
- ``trim_levers.py compose`` lifts each part's line into one summed line per
  batch, so a fold batch carries one line however many parts grow a file;
- ``merge_tasks.py assemble`` sums the survivor's and the folded bodies' lines
  per path onto the survivor.

A line inside a fence is quoted material, never the field: a part *about* this
convention quotes the shape. Byte counts accept thousands commas (``+~1,200``)
and render without them. Stdlib only; tests in ``tests/test_grows_field.py``.

Usage::

    python3 .claude/tools/grows_field.py check --file <body.md>
"""

from __future__ import annotations

import argparse
import re
import sys

FIELD = "**Grows**:"

_FENCE_RE = re.compile(r"^\s*(```+|~~~+)")
_LIST_MARKERS = ("- ", "* ")
# One entry: a path (in a code span or bare) and its approximate byte count.
_ENTRY = r"`?([^\s`,]+)`?\s+\+~(\d{1,3}(?:,\d{3})+|\d+)"
_ENTRY_RE = re.compile(_ENTRY)
_VALUE_RE = re.compile(rf"^\s*{_ENTRY}(?:\s*,\s*{_ENTRY})*\s*$")

SHAPE = "**Grows**: <dir>/<file> +~<bytes>[, <dir>/<file> +~<bytes>]"


class GrowsError(ValueError):
    """A malformed ``**Grows**:`` line: surfaced to the filer, never filed."""


def _field_text(line: str) -> str | None:
    """The text after ``**Grows**:`` when ``line`` is the field, else None."""
    s = line.strip()
    for marker in _LIST_MARKERS:
        if s.startswith(marker):
            s = s[len(marker) :]
            break
    return s[len(FIELD) :] if s.startswith(FIELD) else None


def parse_value(value: str) -> dict[str, int]:
    """``{path: bytes}`` from one line's value, summing a repeated path."""
    if not _VALUE_RE.match(value):
        raise GrowsError(f"{FIELD}{value!r} is not {SHAPE}")
    totals: dict[str, int] = {}
    for path, count in _ENTRY_RE.findall(value):
        if "/" not in path:
            # The write-mangle rule: Linear linkifies a bare `name.ext`.
            raise GrowsError(
                f"{FIELD} path {path!r} holds no directory — Linear linkifies a "
                f"bare name.ext; write ./{path}"
            )
        totals[path] = totals.get(path, 0) + int(count.replace(",", ""))
    return totals


def add(*parts: dict[str, int]) -> dict[str, int]:
    """Per-path sums of several ``{path: bytes}`` maps, first-seen order kept."""
    out: dict[str, int] = {}
    for part in parts:
        for path, count in part.items():
            out[path] = out.get(path, 0) + count
    return out


def extract(body: str) -> tuple[str, dict[str, int], list[str]]:
    """Split ``body`` into (body without its field lines, summed totals, the
    raw lines as stored). Fenced lines stay; a trailing blank run is trimmed."""
    kept: list[str] = []
    raw: list[str] = []
    totals: dict[str, int] = {}
    in_fence = False
    for line in body.splitlines():
        if _FENCE_RE.match(line):
            in_fence = not in_fence
        elif not in_fence:
            value = _field_text(line)
            if value is not None:
                totals = add(totals, parse_value(value))
                raw.append(line)
                continue
        kept.append(line)
    return "\n".join(kept).rstrip(), totals, raw


def check(body: str) -> dict[str, int]:
    """Every field line in ``body`` validated; their summed totals."""
    return extract(body)[1]


def render(totals: dict[str, int]) -> str:
    """The one line for ``totals``; empty when nothing grows."""
    if not totals:
        return ""
    return FIELD + " " + ", ".join(f"{p} +~{n}" for p, n in totals.items())


def run(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description="Check a body's **Grows**: line.")
    sub = parser.add_subparsers(dest="cmd", required=True)
    chk = sub.add_parser("check", help="validate a body file's field lines")
    chk.add_argument("--file", required=True)
    args = parser.parse_args(argv)
    try:
        with open(args.file, encoding="utf-8") as fh:
            totals = check(fh.read())
    except (OSError, UnicodeDecodeError, GrowsError) as exc:
        print(f"grows-field: {exc}", file=sys.stderr)
        return 1
    print(f"grows-field: {render(totals) or 'no line'}")
    return 0


def main() -> int:
    return run(sys.argv[1:])


if __name__ == "__main__":
    sys.exit(main())
