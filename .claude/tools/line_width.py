"""The column cap the morning reports print under, and the wrap that holds it.

The upkeep report (`upkeep.py`, its terminal print and its Planning-document
copy) and the disk digest (`disk_report.py`) both print into the launch tab,
where a line past ``WIDTH`` columns wraps mid-word and stops reading as one
item. Each renderer lays out short lines first; :func:`fit` is the backstop
for a value no layout can bound (a path, an advisory id, an error).
"""

from __future__ import annotations

import textwrap

WIDTH = 100


def fit(line: str, width: int = WIDTH) -> list[str]:
    """``line`` as one or more lines of at most ``width`` columns.

    A continuation keeps the line's own indent plus two columns, so under a
    ``- `` bullet it stays inside the item in markdown and under an aligned
    column it reads as the same entry. A word longer than the room left (a
    long path) is broken, since the cap is the point."""
    if len(line) <= width:
        return [line]
    lead = line[: len(line) - len(line.lstrip(" "))]
    # The first line's own indent survives the wrap (textwrap keeps leading
    # whitespace when text follows it); only the continuations need one.
    return textwrap.wrap(
        line, width, subsequent_indent=lead + "  ", break_on_hyphens=False
    )


def fit_all(lines: list[str], width: int = WIDTH) -> list[str]:
    """Every line through :func:`fit`, in order."""
    return [part for line in lines for part in fit(line, width)]
