"""The column cap the development session's reports print under, and the wrap that holds it.

The startup report (`startup.py`, its terminal print and its Planning-document
copy) prints into the launch tab and the disk digest (`disk_report.py`, run
by hand) into a terminal, where a line past ``WIDTH`` columns wraps mid-word
and stops reading as one item. Each renderer lays out short lines first; :func:`fit` is the backstop
for a value no layout can bound (a path, an advisory id, an error).

The wrap breaks only at spaces, never inside a word: a path cut in two is no
longer copyable, and a cut ``rm -rf`` path can name a real parent directory.
So a single word longer than the room left keeps its own line whole — the one
line allowed past the cap (the operator's ruling on the 12-06 review).
"""

from __future__ import annotations

import textwrap

WIDTH = 100
# The shell line continuation a wrapped command's lines end with.
CONTINUE = " \\"


def fit(line: str, width: int = WIDTH, command: bool = False) -> list[str]:
    """``line`` as one or more lines of at most ``width`` columns, a word
    longer than the room left excepted (it is never broken).

    A continuation keeps the line's own indent plus two columns, so under a
    ``- `` bullet it stays inside the item in markdown and under an aligned
    column it reads as the same entry. With ``command``, every line but the
    last ends in a shell continuation, so the lines paste as one command."""
    if len(line) <= width:
        return [line]
    body = line.lstrip(" ")
    lead = line[: len(line) - len(body)]
    room = width - len(CONTINUE) if command else width
    # The indent is passed in, not left in the text: textwrap drops leading
    # whitespace when the first word goes past the room, which would print a
    # long path at column 0.
    out = textwrap.wrap(
        _protect_quotes(body),
        room,
        initial_indent=lead,
        subsequent_indent=lead + "  ",
        break_long_words=False,
        break_on_hyphens=False,
    )
    out = [part.replace(_QUOTED_SPACE, " ") for part in out]
    if command:
        out = [part + CONTINUE for part in out[:-1]] + out[-1:]
    return out


# Stands in for a space inside double quotes while textwrap runs, so a quoted
# path with a space (`quote()`'s `~/"Library/Application Support/…"`) is one
# word: split there, the pasted continuation would put the next line's
# indent inside the quotes and name a path that does not exist.
_QUOTED_SPACE = "\x00"


def _protect_quotes(text: str) -> str:
    # A stray quote (an error message's) pairs with nothing: protecting from it
    # would make the rest of the line one word that never wraps.
    if text.count('"') % 2:
        return text
    out, quoted = [], False
    for ch in text:
        if ch == '"':
            quoted = not quoted
        out.append(_QUOTED_SPACE if quoted and ch == " " else ch)
    return "".join(out)


def fit_all(lines: list[str], width: int = WIDTH) -> list[str]:
    """Every line through :func:`fit`, in order."""
    return [part for line in lines for part in fit(line, width)]


def over(line: str, width: int = WIDTH) -> bool:
    """Is ``line`` past the cap for a reason other than one unbreakable word
    (with or without a trailing continuation)? The tests' width assertion."""
    if len(line) <= width:
        return False
    body = line.strip().removesuffix(CONTINUE.strip()).strip()
    return " " in _protect_quotes(body)
