#!/usr/bin/env python3
"""Check that a spec's open-items index and its inline markers agree.

The architect process marks every open item in a spec file with
``NEEDS-CONFIRM`` or ``NEEDS-FEEDBACK`` **inline**, where the input is
wanted, and lists them in an index at the top. **Both halves are needed**:
the operator reads the file in an editor and jumps from marker to marker, so
an index alone cannot show them where. On 2026-10-26 a second draft carried
its markers in the index only, and the operator could not find where input was
wanted. The rule was prose until then; this makes it mechanical::

    python3 .claude/tools/spec_markers.py 2217-curator.md

Exits 1, naming each failure, when:

- an index entry carries a marker with no matching inline occurrence of its
  own;
- an inline marker has no matching index entry of its own (pairing is one
  to one both ways: two entries cannot share a marker, nor two markers an
  entry);
- the file carries markers but no index;
- the index says "None" while an inline marker remains;
- a code fence left open hides a marker;
- a prose line runs past 80 columns (below);
- a round asks too much: open markers or unticked boxes over their cap, or
  a section holding both (below).

**The index** is the body of a heading named ``Open items``, or failing that
the first list carrying a marker before the first section heading (a leading
title heading does not count as a section). **An entry matches** an inline
marker of the same kind when it references the marker's section or an
ancestor of it — by ``§N`` number or ``#anchor`` slug when the entry carries
one, else by the heading's title — or when one's text contains the other's.
Fenced code blocks are skipped, and a fence left open over a marker is a
failure. A marker in an inline code span still counts, since index entries are
often written that way: to mention the marker literally, write the bare
``NEEDS-`` prefix or use a fence. A file with no markers at all is clear of
the index check.

**Line width.** A spec is wrapped at 80 columns, the repo's Markdown cap
(``docs/conventions/docs-and-style.md`` → "Line length"); a worktree-root
spec is never linted, and on 2026-12-03 an outline arrived a second time with
one unwrapped line per paragraph. The check fails only a line that **could
have been wrapped**: one with a space past column 80 outside a code span or a
link (its text and destination) — markdownlint's non-strict ``MD013`` test,
those atoms unbreakable, so a long URL passes. Fenced code, table rows
(quoted or pipe-less ones included), ATX headings and leading front
matter are exempt; indented code is not, since it cannot be told from a list
item's continuation, so fence it. A fence left open, which hides the rest of
the file, is a failure when an over-long line follows it. All such lines are
one failure, naming the first ten.

Exit 0 prints one line, the open-item count and the size counts (below), and
a second line when a break-down is due; ``--quiet`` drops the clear line
unless a break-down is due. Exit 2 is an unreadable file. A failure of the index (an unpaired entry or marker, or
no index at all) also prints the expected entry shape, one example line, so the
pairing rule need not be learned from this docstring.

**Read-back by diff.** After the operator edits a spec, a whole re-read buys
the file again each round; two subcommands keep an earlier copy to diff
against instead::

    python3 .claude/tools/spec_markers.py snapshot <spec>
    python3 .claude/tools/spec_markers.py diff <spec>

``snapshot`` copies the spec to ``<store>/<basename>.snapshot`` — run it after
every agent write. ``diff`` prints a unified diff of the spec against that
copy, which is the operator's edits since, or one ``unchanged`` line. It never
advances the snapshot: fold the edits, then ``snapshot`` again (or ``fold``,
below, which snapshots). Exit 2 is an
unreadable spec or a missing snapshot.

``--store`` defaults to the enclosing worktree's ``.claude/scratch/``
(git-ignored, kept with the worktree), else the spec's own directory outside
any worktree. A session scratchpad is cleared, and its path changes, across an
overnight park, which left the first resume with nothing to diff against
(three architect sessions rebuilt a lost snapshot); the worktree's scratch
survives the park. A snapshot the earlier beside-the-spec default wrote is
still read while no scratch one exists.

**Size limits and round caps.** The check's result also reports four counts
against four runtime-config knobs (the limits shown are illustrative)::

    spec-markers | 7 open item(s); index and inline agree; lines 540/400 OVER,
    open 7/8, ticks 3/20, rounds 3/8
    spec-markers | BREAK-DOWN DUE: DS_SPEC_MAX_LINES

Two count one round's asks, and **bind**. ``open`` counts the inline
``NEEDS-`` markers, the round's questions (``DROPSET_SPEC_MAX_OPEN_ITEMS``,
falling back to ``DS_SPEC_MAX_OPEN_ITEMS`` while the manifest row carries that
name and its successor). ``ticks`` counts the unticked task-list boxes
(``- [ ]``) outside fences and the index (``DROPSET_SPEC_MAX_TICKS``); a
ticked one asks nothing. Over either cap is a failure naming the count and the
cap; at the cap is clear. A section (a line's nearest heading above it) that
holds an open marker and an unticked box both fails too: its boxes wait for
the round after its questions are answered, and the failure names it and their
lines.

Two are **advisory**: a spec that keeps growing is due to be broken down.
``lines`` counts the spec file's lines (``DS_SPEC_MAX_LINES``) and ``rounds``
the read-backs that found operator edits (``DS_SPEC_MAX_ROUNDS``). Either at
its limit reads ``AT``, past it ``OVER``, and one more line follows,
``BREAK-DOWN DUE`` naming each tripped knob — printed under ``--quiet`` too;
neither **changes the exit code**. Each limit is the environment's value, else
the knob's ``default`` in ``.claude/shell/runtime-config.manifest.json``; no
limit is written here, and one that resolves to nothing reads ``/?`` and binds
nothing. The counts follow a failure's lines as well.

**The round counter** is ``<store>/<basename>.rounds``, beside the snapshot:
one content hash per line. A ``diff`` that prints edits records the spec's
hash unless it is already there, so re-running ``diff`` over the same edit
counts it once; an ``unchanged`` diff records nothing. A missing file is zero
rounds, so a reset before any read-back found edits says ``rounds already 0``
— not an error — naming the store only when no snapshot is there either.
After an accepted break-down, or once an outline's altitude is answered,
restart the count::

    python3 .claude/tools/spec_markers.py reset-rounds <spec>

**One call per fold round.** After folding the operator's edits, a round
stripped each answered marker by hand (one session made ten edit calls), then
ran the check, the snapshot and the issue's spec replace as three calls (one
session paid that over eight rounds). ``fold`` is all of it::

    python3 .claude/tools/spec_markers.py fold <spec> --answered 41 \
      --answered 88 --issue ENG-123

Each ``--answered`` line names a marker, by its inline line or its index
entry's; both lose the marker token, and the entry's line is deleted once it
carries none. Then the check runs as above, the spec is snapshotted (always,
so the next ``diff`` is only the operator's), and with ``--issue`` the issue's
``# Design spec`` section is replaced through ``linear_issue.py spec``'s
zero-echo write — **only from a clear check**, so a broken index never becomes
the durable copy. With no ``--answered`` it is check, snapshot and replace.
Exit 1 is a failed check, 2 an unreadable spec, a line naming no marker, or a
failed write.

Stdlib only, and deliberately **not** a Cargo workspace member — see
``docs/conventions/skill-tooling.md``. Tests live in
``tests/test_spec_markers.py``, run via ``make tools-tests``.
"""

from __future__ import annotations

import argparse
import contextlib
import difflib
import hashlib
import json
import os
import re
import shutil
import sys
from dataclasses import dataclass, field
from pathlib import Path

MARKER = re.compile(r"NEEDS-(CONFIRM|FEEDBACK)")
HEADING = re.compile(r"^(#{1,6})\s+(.*?)\s*#*\s*$")
LIST_ITEM = re.compile(r"^\s*(?:[-*+]|\d+[.)])\s+")
FENCE = re.compile(r"^\s*(`{3,}|~{3,})")
CLOSE_FENCE = re.compile(r"^\s*(`{3,}|~{3,})\s*$")
INDEX_TITLE = re.compile(r"^open items\b", re.IGNORECASE)
SECTION_NUMBER = re.compile(r"^§?(\d+(?:\.\d+)*)\.?\s+")
SECTION_REF = re.compile(r"(?:§|\bsection\s+)(\d+(?:\.\d+)*)", re.IGNORECASE)
ANCHOR_REF = re.compile(r"\(#([^)\s]+)\)")
NONE_ENTRY = re.compile(r"^\W*none\W*$", re.IGNORECASE)

# Below this, a text containment match is too likely to be accidental.
MIN_TEXT_MATCH = 12

#: A spec file's line cap: markdownlint ``MD013``'s, which the repo's lint
#: applies to every committed Markdown file but never reaches a worktree-root
#: spec.
WIDTH = 80
#: A table row with a leading pipe, in a blockquote or not.
TABLE_ROW = re.compile(r"^\s*(?:>\s*)*\|")
#: A table's delimiter row, leading pipe or not: it, the header row above it
#: and every row below it in its block are table rows, so a pipe-less GFM
#: table is exempt too.
TABLE_DELIMITER = re.compile(r"^\s*(?:>\s*)*\|?\s*:?-+:?\s*(?:\|\s*:?-+:?\s*)+\|?\s*$")
#: What wrapping must never split, so a space inside one is no break point: a
#: code span (opened by a whole backtick run), an inline link or image (its
#: text and destination) and a full reference link. Bracketed prose with no
#: destination is no link. An autolink or bare URL holds no space, so it is
#: matched only to keep a backtick or bracket inside it from opening an atom.
ATOM = re.compile(
    r"(?<!`)(`+)(?!`)[\s\S]*?(?<!`)\1(?!`)"
    r"|!?\[[^\]]*\](?:\([^)]*\)|\[[^\]]*\])"
    r"|<[a-z][a-z0-9+.-]*:[^>\s]*>"
    r"|\b[a-z][a-z0-9+.-]*://\S+",
    re.IGNORECASE,
)

# The failures a wrong index shape produces, and the shape it wants: one entry
# per inline marker, naming the section that marker's own line sits in.
INDEX_FAILURE = re.compile(r"index entry|no open-items index")
INDEX_EXAMPLE = (
    "expected index entry: '- §3 Rollout order — NEEDS-CONFIRM AUD first', "
    "one per inline marker, citing the section (§N, #anchor or its title) "
    "that marker sits in — not a bare item number"
)

SUBCOMMANDS = ("snapshot", "diff", "reset-rounds")

#: A task-list checkbox on a list item, in a blockquote or not: its mark is
#: a space when unticked, ``x`` or ``X`` when ticked.
TASK_BOX = re.compile(r"^\s*(?:>\s*)*(?:[-*+]|\d+[.)])\s+\[([ xX])\](?=\s|$)")

#: Each count's label and the knob holding its limit. The limits themselves
#: live in the manifest's rows, never here.
KNOBS = (
    ("lines", "DS_SPEC_MAX_LINES"),
    ("open", "DS_SPEC_MAX_OPEN_ITEMS"),
    ("ticks", "DROPSET_SPEC_MAX_TICKS"),
    ("rounds", "DS_SPEC_MAX_ROUNDS"),
)
#: The two caps on one round's asks: over either, the check fails. The other
#: knobs only advise a break-down.
CAPS = {
    "DS_SPEC_MAX_OPEN_ITEMS": "open marker(s)",
    "DROPSET_SPEC_MAX_TICKS": "unticked box(es)",
}
#: Knobs whose manifest row's ``successor`` is read before the row's own
#: name. The successor is taken from the row, so it stays unquoted here.
SUCCESSOR_FIRST = {"DS_SPEC_MAX_OPEN_ITEMS"}

#: The manifest whose rows carry the knobs' defaults.
MANIFEST = (
    Path(__file__).resolve().parents[2] / ".claude/shell/runtime-config.manifest.json"
)


@dataclass
class Heading:
    line: int
    level: int
    title: str


@dataclass
class Occurrence:
    """One marker: an index entry, or an inline line."""

    line: int
    kind: str
    text: str
    sections: list[Heading] = field(default_factory=list)


def normalize(text: str) -> str:
    return " ".join(re.sub(r"[^0-9a-z]+", " ", text.lower()).split())


def slug(title: str) -> str:
    """GitHub's heading anchor: lowercase, punctuation dropped, spaces dashed."""
    return re.sub(r"[^\w\- ]", "", title.lower()).replace(" ", "-")


def strip_marker(text: str) -> str:
    return normalize(MARKER.sub(" ", LIST_ITEM.sub("", text)))


def scan(lines: list[str]) -> tuple[list[Heading], list[int], int | None]:
    """Headings, the line numbers (1-based) outside fenced code, and the line
    of a fence left unclosed at end of file (which would hide every marker
    after it)."""
    headings: list[Heading] = []
    live: list[int] = []
    fence: tuple[int, str] | None = None
    for n, line in enumerate(lines, 1):
        match = FENCE.match(line)
        if fence is None and match:
            fence = (n, match.group(1))
            continue
        if fence is not None:
            # Only a bare run of the opening character, at least as long,
            # closes it; a line with an info string does not.
            close = CLOSE_FENCE.match(line)
            if close and close.group(1)[0] == fence[1][0]:
                if len(close.group(1)) >= len(fence[1]):
                    fence = None
            continue
        live.append(n)
        match = HEADING.match(line)
        if match:
            headings.append(Heading(n, len(match.group(1)), match.group(2)))
    return headings, live, fence[0] if fence else None


def title_of(headings: list[Heading]) -> Heading | None:
    """The document's title: the first heading, when it is level 1 and the
    heading after it is deeper. A spec sectioned by level-1 headings has no
    title; a trailing ``# Appendix`` does not take it away."""
    if headings and headings[0].level == 1:
        if len(headings) == 1 or headings[1].level > 1:
            return headings[0]
    return None


def find_index(
    lines: list[str], headings: list[Heading], live: list[int]
) -> range | None:
    """The 1-based line range of the open-items index, or None."""
    title = title_of(headings)
    sections = [h for h in headings if h is not title]
    for i, heading in enumerate(headings):
        if INDEX_TITLE.match(SECTION_NUMBER.sub("", heading.title)):
            later = headings[i + 1 :]
            level = heading.level
            near_top = all(h is title for h in headings[:i])
            if level == 1 and near_top and later and all(h.level > 1 for h in later):
                # An `# Open items` atop `## 1.` sections would otherwise
                # swallow the whole document: end it at the section level. A
                # trailing one among `#` sections keeps its `##` groups.
                level = min(h.level for h in later)
            end = next((h.line for h in later if h.level <= level), len(lines) + 1)
            return range(heading.line + 1, end)

    # No heading: the first marked list before the first section heading.
    limit = sections[0].line if sections else len(lines) + 1
    start = None
    blank = False
    for n in live:
        if n >= limit:
            break
        line = lines[n - 1]
        if LIST_ITEM.match(line):
            if start is None:
                start = n
        elif (
            start is not None
            and line.strip()
            and (line.startswith("#") or (blank and not line[:1].isspace()))
        ):
            # A lazy (unindented) continuation stays in the list, as does an
            # indented one after a blank line; an unindented paragraph after a
            # blank line, or the title heading, ends it.
            block = range(start, n)
            if any(MARKER.search(lines[m - 1]) for m in block):
                return block
            start = None
        blank = not line.strip()
    if start is not None:
        block = range(start, limit)
        if any(MARKER.search(lines[m - 1]) for m in block):
            return block
    return None


def sections_of(line: int, headings: list[Heading]) -> list[Heading]:
    """The heading owning ``line`` and each ancestor, nearest first — so an
    entry citing ``§2`` covers a marker under ``### 2.1``."""
    chain: list[Heading] = []
    for heading in headings:
        if heading.line > line:
            break
        chain = [h for h in chain if h.level < heading.level] + [heading]
    return chain[::-1]


def keys(section: Heading) -> set[str]:
    """The explicit references that name a section: its number, its slugs."""
    title = SECTION_NUMBER.sub("", section.title)
    found = {f"#{slug(title)}", f"#{slug(section.title)}"}
    number = SECTION_NUMBER.match(section.title)
    if number:
        found.add(number.group(1))
    return found


def explicit(entry: str) -> set[str]:
    return set(SECTION_REF.findall(entry)) | {
        f"#{a}" for a in ANCHOR_REF.findall(entry)
    }


def references(entry: str, section: Heading, known: set[str]) -> bool:
    """Whether an index entry's text points at this section.

    An entry whose explicit ``§N`` or ``(#anchor)`` reference names a real
    section (one in ``known``) matches by that alone: matching its words
    against every heading title would let it claim a marker meant for another
    section. A reference naming no section (``§1`` against unnumbered
    headings) falls back to the title words.
    """
    cited = explicit(entry) & known
    if cited:
        return bool(cited & keys(section))
    wanted = strip_marker(SECTION_NUMBER.sub("", section.title))
    return bool(wanted) and f" {wanted} " in f" {strip_marker(entry)} "


DIRECT, ANCESTOR = 2, 1


def matches(entry: Occurrence, inline: Occurrence, known: set[str]) -> int:
    """``DIRECT`` when the entry names the marker's own section or shares its
    text, ``ANCESTOR`` when it names only an enclosing section, else 0."""
    if entry.kind != inline.kind:
        return 0
    if explicit(entry.text) & known:
        # A real section reference binds: matching text elsewhere must not
        # hide a stale `§3`.
        for depth, section in enumerate(inline.sections):
            if references(entry.text, section, known):
                return ANCESTOR if depth else DIRECT
        return 0
    ours, theirs = strip_marker(entry.text), strip_marker(inline.text)
    short = min(len(ours), len(theirs))
    if short >= MIN_TEXT_MATCH and (ours in theirs or theirs in ours):
        return DIRECT
    for depth, section in enumerate(inline.sections):
        if references(entry.text, section, known):
            return ANCESTOR if depth else DIRECT
    return 0


def pair(direct: list[list[int]], full: list[list[int]]) -> dict[int, int]:
    """A maximum one-to-one pairing of entries to inline markers, as
    ``{entry: marker}`` — so two entries citing one section cannot both be
    satisfied by the single marker one of them owns. Direct matches pair
    first, so when a marker is short it is the entry citing only an enclosing
    section that goes unpaired. Augmenting paths; specs hold a handful of
    items, so the quadratic cost is nothing."""
    owner: dict[int, int] = {}

    def claim(i: int, edges: list[list[int]], seen: set[int]) -> bool:
        for j in edges[i]:
            if j in seen:
                continue
            seen.add(j)
            if j not in owner or claim(owner[j], edges, seen):
                owner[j] = i
                return True
        return False

    for edges in (direct, full):
        paired = set(owner.values())
        for i in range(len(edges)):
            if i not in paired:
                claim(i, edges, set())
    return {i: j for j, i in owner.items()}


def could_wrap(line: str) -> bool:
    """Whether a line runs past ``WIDTH`` though it could have been wrapped:
    it has a break point — a space outside every ``ATOM`` — beyond the cap,
    markdownlint's non-strict test. A heading and a table row cannot wrap."""
    line = line.rstrip()
    if len(line) <= WIDTH or HEADING.match(line) or TABLE_ROW.match(line):
        return False
    atoms = [m.span() for m in ATOM.finditer(line)]
    return any(
        ch.isspace() and not any(a <= i < b for a, b in atoms)
        for i, ch in enumerate(line[WIDTH:], WIDTH)
    )


def table_lines(lines: list[str]) -> set[int]:
    """The 1-based lines of every table: a delimiter row, the header row
    directly above it, and the non-blank rows below. A paragraph line further
    above stays prose, as GFM reads it."""
    found: set[int] = set()
    for n, line in enumerate(lines, 1):
        if n in found or not TABLE_DELIMITER.match(line):
            continue
        start = n - 1 if n > 1 and lines[n - 2].strip() else n
        end = n
        while end < len(lines) and lines[end].strip():
            end += 1
        found.update(range(start, end + 1))
    return found


def width_failure(lines: list[str], live: list[int]) -> str | None:
    """One failure naming every could_wrap over-long line outside a fence and
    a leading YAML front matter block, which markdownlint skips too."""
    front = 0
    if lines and lines[0].strip() == "---":
        front = next(
            (n for n in range(2, len(lines) + 1) if lines[n - 1].strip() == "---"), 0
        )
    table = table_lines(lines)
    over = [
        n for n in live if n > front and n not in table and could_wrap(lines[n - 1])
    ]
    if not over:
        return None
    shown = ", ".join(map(str, over[:10])) + (", …" if len(over) > 10 else "")
    return (
        f"{len(over)} prose line(s) over {WIDTH} columns: {shown} — wrap each "
        f"paragraph at {WIDTH}, never splitting a code span "
        "(`python3 .claude/tools/rewrap.py <spec> --line N`); indented code "
        "is checked, so fence it"
    )


def check(text: str) -> tuple[int, list[str]]:
    """``(open_item_count, failures)`` for a spec's text: the index check's
    failures, then the line-width one, then each section holding a marker and
    an unticked box."""
    lines = text.splitlines()
    _, live, unclosed = scan(lines)
    count, failures = check_index(text)
    if (
        unclosed is not None
        and not any(f.startswith(f"line {unclosed}: code fence") for f in failures)
        and any(len(x.rstrip()) > WIDTH for x in lines[unclosed:])
    ):
        # Everything after it was skipped, over-long lines included.
        failures.append(
            f"line {unclosed}: code fence never closed — every line after it "
            "is unchecked for width"
        )
    width = width_failure(lines, live)
    return count, failures + ([width] if width else []) + boxed_markers(text)


@dataclass
class Markers:
    """A spec's markers: the index's line numbers (``None`` when it has no
    index), its entries, the inline occurrences, the line of an index entry
    saying "None", and every section key an entry may cite."""

    index: list[int] | None
    entries: list[Occurrence]
    inline: list[Occurrence]
    says_none: int | None
    known: set[str]

    def pairing(self) -> dict[int, int]:
        """Each claimed entry's index mapped to its inline occurrence's."""
        ranks = [
            [matches(entry, other, self.known) for other in self.inline]
            for entry in self.entries
        ]
        direct = [[j for j, r in enumerate(row) if r == DIRECT] for row in ranks]
        candidates = [[j for j, r in enumerate(row) if r] for row in ranks]
        return pair(direct, candidates)


def collect(lines: list[str], headings: list[Heading], live: list[int]) -> Markers:
    index = find_index(lines, headings, live)
    in_index = set(index or ())
    # The title is every section's ancestor; matching an entry against it
    # would pair the entry with every marker in the file.
    title = title_of(headings)
    sectioned = [h for h in headings if h is not title]
    known = set().union(*(keys(h) for h in sectioned))

    entries: list[Occurrence] = []
    inline: list[Occurrence] = []
    says_none = None
    for n in live:
        line = lines[n - 1]
        if n in in_index:
            if says_none is None and NONE_ENTRY.match(LIST_ITEM.sub("", line)):
                says_none = n
            for match in MARKER.finditer(line):
                entries.append(Occurrence(n, match.group(0), line))
            continue
        for match in MARKER.finditer(line):
            inline.append(
                Occurrence(n, match.group(0), line, sections_of(n, sectioned))
            )
    return Markers(index, entries, inline, says_none, known)


def check_index(text: str) -> tuple[int, list[str]]:
    """``(open_item_count, failures)`` for the index and inline markers."""
    lines = text.splitlines()
    headings, live, unclosed = scan(lines)
    found = collect(lines, headings, live)
    index, entries, inline, says_none = (
        found.index,
        found.entries,
        found.inline,
        found.says_none,
    )

    failures: list[str] = []
    if unclosed is not None and any(MARKER.search(x) for x in lines[unclosed:]):
        # Everything after it was skipped, markers included.
        failures.append(
            f"line {unclosed}: code fence never closed — every marker after "
            "it is unchecked"
        )
    if not entries and not inline:
        return 0, failures
    if index is None:
        failures.append(
            f"{len(inline)} marker(s) but no open-items index — add an "
            "'Open items' heading, or a marked list before the first section"
        )
        return len(inline), failures
    # A "None" under one group of a grouped index is not the whole index
    # saying None.
    if says_none is not None and inline and not entries:
        failures.append(
            f"line {says_none}: the index says None while "
            f"{len(inline)} inline marker(s) remain"
        )
    claimed = found.pairing()
    for i, entry in enumerate(entries):
        if i not in claimed:
            failures.append(
                f"line {entry.line}: index entry {entry.kind} has no inline "
                f"occurrence of its own: {entry.text.strip()}"
            )
    paired = set(claimed.values())
    for j, other in enumerate(inline):
        # One entry per marker: a second open item added to an indexed
        # section needs its own entry, or the index hides it.
        if j not in paired:
            failures.append(
                f"line {other.line}: inline {other.kind} has no index entry "
                f"of its own: "
                f"{other.text.strip()}"
            )
    return len(entries), failures


#: One marker token as a spec writes it — bare, in a code span or bold — with
#: a colon and the spaces after it, so stripping it leaves the prose around it.
MARKER_TOKEN = re.compile(
    r"(?:\*\*NEEDS-(?:CONFIRM|FEEDBACK):?\*\*|`NEEDS-(?:CONFIRM|FEEDBACK)`"
    r"|NEEDS-(?:CONFIRM|FEEDBACK)):?[ \t]*"
)


class FoldError(Exception):
    """An ``--answered`` line that names no marker."""


def strip_token(line: str, kind: str) -> str:
    """``line`` with its first ``kind`` marker token removed and the spacing
    it left closed up — at the seam only, so table padding, a code span's
    spaces and a hard line break elsewhere on the line survive."""
    for match in MARKER_TOKEN.finditer(line):
        if kind in match.group(0):
            head, tail = line[: match.start()], line[match.end() :]
            if not tail.strip():
                # The token ended the line: drop the space that led to it.
                return head.rstrip(" \t") + tail.lstrip(" \t")
            if head.endswith((" ", "\t")):
                head = head.rstrip(" \t") + " "
            return head + tail
    return line


def strip_answered(text: str, answered: list[int]) -> tuple[str, int, int]:
    """``(text, markers_stripped, entries_dropped)``: each answered line's
    inline markers removed, and each one's paired index entry with it — the
    entry's line deleted once it carries no marker. An ``answered`` line may
    name the inline line or its index entry; either names the pair."""
    lines = text.splitlines()
    headings, live, _ = scan(lines)
    found = collect(lines, headings, live)
    claimed = found.pairing()
    entry_of = {j: i for i, j in claimed.items()}
    chosen: set[int] = set()
    for n in answered:
        hits = [j for j, o in enumerate(found.inline) if o.line == n]
        hits += [
            claimed[i]
            for i, e in enumerate(found.entries)
            if e.line == n and i in claimed
        ]
        if not hits:
            raise FoldError(
                f"line {n} holds no paired NEEDS- marker — pass the line of an "
                "inline marker or of its index entry"
            )
        chosen.update(hits)
    edited = list(lines)
    dropped: set[int] = set()
    for j in sorted(chosen):
        inline = found.inline[j]
        edited[inline.line - 1] = strip_token(edited[inline.line - 1], inline.kind)
        i = entry_of.get(j)
        if i is None:
            continue
        entry = found.entries[i]
        edited[entry.line - 1] = strip_token(edited[entry.line - 1], entry.kind)
        if not MARKER.search(edited[entry.line - 1]):
            dropped.add(entry.line)
    kept = [line for n, line in enumerate(edited, 1) if n not in dropped]
    trail = "\n" if text.endswith("\n") else ""
    return "\n".join(kept) + trail, len(chosen), len(dropped)


def open_markers(text: str) -> int:
    """The inline ``NEEDS-`` markers: those outside the index and any fence."""
    lines = text.splitlines()
    headings, live, _ = scan(lines)
    in_index = set(find_index(lines, headings, live) or ())
    return sum(len(MARKER.findall(lines[n - 1])) for n in live if n not in in_index)


def unticked_boxes(text: str) -> list[int]:
    """The lines of unticked task-list boxes outside the index and any fence;
    a ticked box asks nothing."""
    lines = text.splitlines()
    headings, live, _ = scan(lines)
    in_index = set(find_index(lines, headings, live) or ())
    return [
        n
        for n in live
        if n not in in_index
        and (box := TASK_BOX.match(lines[n - 1]))
        and box.group(1) == " "
    ]


def boxed_markers(text: str) -> list[str]:
    """A failure for each section holding both an open marker and an unticked
    box: its boxes wait for the round after its questions are answered. The
    section is a line's nearest heading above it."""
    lines = text.splitlines()
    headings, live, _ = scan(lines)
    in_index = set(find_index(lines, headings, live) or ())

    def section(n: int) -> int:
        """The line of ``n``'s section heading, 0 before the first."""
        return max((h.line for h in headings if h.line <= n), default=0)

    marked = {
        section(n) for n in live if n not in in_index and MARKER.search(lines[n - 1])
    }
    boxes: dict[int, list[int]] = {}
    for n in unticked_boxes(text):
        if section(n) in marked:
            boxes.setdefault(section(n), []).append(n)
    titles = {h.line: h.title for h in headings}
    failures = []
    for start, found in sorted(boxes.items()):
        where = f"line {start}: section '{titles[start]}'" if start else "the preamble"
        failures.append(
            f"{where} holds an open marker and unticked box(es) at line(s) "
            f"{', '.join(map(str, found))} — its boxes wait for the round after "
            "its questions are answered"
        )
    return failures


def cap_failures(counts: dict[str, int], limits: dict[str, int | None]) -> list[str]:
    """A failure for each count over its cap; at the cap is clear."""
    failures = []
    for label, name in KNOBS:
        limit = limits.get(name)
        if name in CAPS and limit is not None and counts[label] > limit:
            failures.append(
                f"{counts[label]} {CAPS[name]}, over the cap of {limit} ({name}) "
                "— hold the rest back to a later round"
            )
    return failures


def manifest_rows(path: Path) -> dict[str, dict]:
    """Each knob's manifest row by name; a manifest that cannot be read gives
    none."""
    try:
        rows = json.loads(path.read_text(encoding="utf-8")).get("variables") or []
    except (OSError, ValueError, AttributeError):
        return {}
    if not isinstance(rows, list):
        return {}
    wanted = {name for _, name in KNOBS}
    return {
        row["name"]: row
        for row in rows
        if isinstance(row, dict) and row.get("name") in wanted
    }


def manifest_defaults(path: Path) -> dict[str, str]:
    """Each knob row's ``default``; a manifest that cannot be read gives none."""
    return {
        name: str(row["default"])
        for name, row in manifest_rows(path).items()
        if row.get("default") is not None
    }


def positive(raw: str) -> int | None:
    raw = raw.strip()
    return int(raw) if raw.isdecimal() and int(raw) > 0 else None


def resolve_limits(
    env, manifest_path: Path = MANIFEST
) -> tuple[dict[str, int | None], list[str]]:
    """Each knob's limit — the environment's, else the manifest default — and
    a note for every value that is not a positive whole number. A
    ``SUCCESSOR_FIRST`` knob reads its row's ``successor`` before its own
    name; the limit stays keyed by the row's name."""
    rows = manifest_rows(manifest_path)
    defaults = manifest_defaults(manifest_path)
    limits: dict[str, int | None] = {}
    notes: list[str] = []
    for _, name in KNOBS:
        successor = rows.get(name, {}).get("successor")
        names = [successor, name] if name in SUCCESSOR_FIRST and successor else [name]
        for read in names:
            raw = (env.get(read) or "").strip()
            if not raw:
                continue
            limit = positive(raw)
            if limit is not None:
                limits[name] = limit
                break
            notes.append(
                f"{read} is {raw!r}, not a positive whole number — ignoring it"
            )
        else:
            limits[name] = positive(defaults.get(name, ""))
    return limits, notes


def size_report(
    counts: dict[str, int], limits: dict[str, int | None]
) -> tuple[str, list[str]]:
    """``lines 540/400 OVER, open 7/8, ticks 3/20, rounds 3/8`` and the
    tripped advisory knobs; a cap's OVER is a failure (``cap_failures``)."""
    parts: list[str] = []
    tripped: list[str] = []
    for label, name in KNOBS:
        count, limit = counts[label], limits.get(name)
        if limit is None:
            parts.append(f"{label} {count}/?")
            continue
        mark = " OVER" if count > limit else " AT" if count == limit else ""
        parts.append(f"{label} {count}/{limit}{mark}")
        if mark and name not in CAPS:
            tripped.append(name)
    return ", ".join(parts), tripped


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="spec_markers.py",
        description=(
            "Check a spec's open-items index against its inline markers, "
            "and its prose lines against the 80-column cap. "
            "The `snapshot` and `diff` subcommands read an edited spec back "
            "as a diff."
        ),
    )
    parser.add_argument("file", help="the spec or findings file")
    parser.add_argument(
        "--quiet",
        action="store_true",
        help="print nothing when the file is clear and no break-down is due",
    )
    add_store(parser)
    return parser


def add_store(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--store",
        default=None,
        help=(
            "the directory holding the snapshot and the round counter "
            "(default: the worktree's .claude/scratch/, else the spec's own)"
        ),
    )


DESCRIPTIONS = {
    "snapshot": "Copy a spec to the store after an agent write.",
    "diff": "Print the operator's edits since the last snapshot.",
    "reset-rounds": "Restart the round counter after an accepted break-down.",
}


def build_snapshot_parser(command: str) -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog=f"spec_markers.py {command}", description=DESCRIPTIONS[command]
    )
    parser.add_argument("file", help="the spec or findings file")
    add_store(parser)
    return parser


SCRATCH = os.path.join(".claude", "scratch")


def _worktree_root(start: str) -> str | None:
    """The nearest ancestor of ``start`` holding a ``.git`` entry, else None.

    A linked worktree's ``.git`` is a file, the main checkout's a directory;
    either marks the root.
    """
    here = start
    while True:
        if os.path.exists(os.path.join(here, ".git")):
            return here
        parent = os.path.dirname(here)
        if parent == here:
            return None
        here = parent


def store_of(spec: str, store: str | None) -> str:
    """The snapshot directory: ``store`` when given, else the default.

    The default is the enclosing worktree's ``.claude/scratch/`` — git-ignored
    and kept with the worktree across a park — or the spec's own directory
    outside any worktree. A snapshot an earlier default left beside the spec
    still wins while the scratch one is absent, so an in-flight session's
    resume keeps its diff base — and, since its re-snapshots land there too,
    that spec stays on the old store for good.

    The scratch store keys the snapshot and the round counter by basename
    alone, so two same-named specs in different directories of one worktree
    would share them; specs are issue-prefixed and sit at the worktree root,
    so this is a known limit, not a guard.
    """
    if store:
        return store
    beside = os.path.dirname(os.path.abspath(spec))
    root = _worktree_root(beside)
    if root is None:
        return beside
    scratch = os.path.join(root, SCRATCH)
    if not os.path.exists(snapshot_path(spec, scratch)) and os.path.exists(
        snapshot_path(spec, beside)
    ):
        return beside
    return scratch


def snapshot_path(spec: str, store: str) -> str:
    return os.path.join(store, os.path.basename(spec) + ".snapshot")


def rounds_path(spec: str, store: str) -> str:
    return os.path.join(store, os.path.basename(spec) + ".rounds")


def recorded_rounds(path: str) -> list[str]:
    """The content hashes of the rounds recorded so far; none when the file
    is missing or unreadable."""
    try:
        with open(path, encoding="utf-8") as handle:
            return [line.strip() for line in handle if line.strip()]
    except (OSError, UnicodeDecodeError):
        return []


def record_round(path: str, text: str) -> None:
    """Record one round for this content, unless it is already recorded."""
    digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
    if digest in recorded_rounds(path):
        return
    with open(path, "a", encoding="utf-8") as handle:
        handle.write(digest + "\n")


def read(path: str) -> str | None:
    try:
        with open(path, encoding="utf-8") as handle:
            return handle.read()
    except (OSError, UnicodeDecodeError) as exc:
        print(f"error: cannot read {path}: {exc}", file=sys.stderr)
        return None


def diff_text(old: str, new: str, name: str) -> str:
    """A unified diff from the snapshot to the spec, or ``""`` when equal.

    A last line with no newline would otherwise run into the next diff line,
    so it gets the standard ``\\ No newline at end of file`` marker."""
    out = []
    for line in difflib.unified_diff(
        old.splitlines(keepends=True),
        new.splitlines(keepends=True),
        # The from / to labels, positionally.
        f"{name} (snapshot)",
        name,
    ):
        out.append(line)
        if not line.endswith("\n"):
            out.append("\n\\ No newline at end of file\n")
    return "".join(out)


def run_snapshot(command: str, argv: list[str]) -> int:
    args = build_snapshot_parser(command).parse_args(argv)
    store = store_of(args.file, args.store)
    target = snapshot_path(args.file, store)
    counter = rounds_path(args.file, store)
    if command == "reset-rounds":
        try:
            os.remove(counter)
        except FileNotFoundError:
            # Already zero: no read-back has found edits since the counter
            # was last reset or created (an outline whose
            # altitude was answered in the tab, say). Only a missing snapshot
            # too hints at a mistyped spec or store, so only then is it named.
            note = (
                "nothing to reset"
                if os.path.exists(target)
                else f"no snapshot or counter in {store}; check the path"
            )
            print(f"spec-markers | {args.file}: rounds already 0 ({note})")
            return 0
        except OSError as exc:
            print(f"error: cannot reset {counter}: {exc}", file=sys.stderr)
            return 2
        print(f"spec-markers | {args.file}: rounds reset to 0")
        return 0
    if command == "snapshot":
        try:
            os.makedirs(store, exist_ok=True)
            shutil.copyfile(args.file, target)
        except OSError as exc:
            print(f"error: cannot snapshot {args.file}: {exc}", file=sys.stderr)
            return 2
        print(f"spec-markers | snapshot {target}")
        return 0
    new = read(args.file)
    if new is None:
        return 2
    if not os.path.exists(target):
        print(
            f"error: no snapshot at {target} — run `spec_markers.py snapshot "
            f"{args.file}"
            f"{f' --store {args.store}' if args.store else ''}` after the "
            "agent's write",
            file=sys.stderr,
        )
        return 2
    old = read(target)
    if old is None:
        return 2
    patch = diff_text(old, new, args.file)
    if not patch:
        print(f"spec-markers | {args.file}: unchanged since the snapshot")
        return 0
    try:
        record_round(counter, new)
    except OSError as exc:
        # The diff is still the read-back; only the count is lost.
        print(f"error: cannot record the round in {counter}: {exc}", file=sys.stderr)
    sys.stdout.write(patch)
    return 0


def build_fold_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="spec_markers.py fold",
        description=(
            "One call per fold round: strip the answered markers, check the "
            "rest, snapshot the spec and replace the issue's spec section."
        ),
    )
    parser.add_argument("file", help="the spec file")
    parser.add_argument(
        "--answered",
        type=int,
        action="append",
        default=[],
        metavar="LINE",
        help=(
            "the line of an answered marker, inline or its index entry; "
            "strips both (repeatable)"
        ),
    )
    parser.add_argument(
        "--issue",
        metavar="ENG-###",
        help="replace this issue's `# Design spec` section once the check is clear",
    )
    add_store(parser)
    return parser


def write_issue_spec(identifier: str, spec: str) -> str:
    """``linear_issue.py spec``'s zero-echo replace, imported lazily so the
    check and the snapshot never need the Linear key."""
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import linear_api
    import linear_issue

    api_key = linear_api.env_var("LINEAR_API_KEY", error=linear_issue.LinearIssueError)
    return linear_issue.write_spec(api_key, identifier, spec, dry_run=False)


def run_fold(argv: list[str], env=None, spec_writer=write_issue_spec) -> int:
    """Strip, check, snapshot, replace — in that order. The snapshot follows
    every strip, so the next ``diff`` is only the operator's edits; the issue
    copy is replaced only from a clear check, so a broken index never becomes
    the durable copy."""
    args = build_fold_parser().parse_args(argv)
    text = read(args.file)
    if text is None:
        return 2
    try:
        folded, stripped, dropped = strip_answered(text, args.answered)
    except FoldError as exc:
        print(f"error: {args.file}: {exc}", file=sys.stderr)
        return 2
    store = store_of(args.file, args.store)
    try:
        if folded != text:
            # Beside the spec, then renamed over it: the operator's only copy
            # is never left empty or half-written by a failed write.
            partial = args.file + ".fold-tmp"
            with open(partial, "w", encoding="utf-8") as handle:
                handle.write(folded)
            os.replace(partial, args.file)
        os.makedirs(store, exist_ok=True)
        shutil.copyfile(args.file, snapshot_path(args.file, store))
    except OSError as exc:
        # Never leave the half-written copy beside the operator's spec.
        with contextlib.suppress(OSError):
            os.unlink(args.file + ".fold-tmp")
        print(f"error: cannot fold {args.file}: {exc}", file=sys.stderr)
        return 2
    print(
        f"spec-markers | fold {args.file}: {stripped} marker(s) stripped, "
        f"{dropped} index {'entry' if dropped == 1 else 'entries'} dropped; "
        f"snapshot {snapshot_path(args.file, store)}"
    )
    failed = report(args.file, folded, store, env, quiet=False)
    if args.issue is None:
        return 1 if failed else 0
    if failed:
        print(
            f"spec-markers | {args.issue} NOT replaced: fix the failures above, "
            f"then `spec_markers.py fold {args.file} --issue {args.issue}`"
        )
        return 1
    try:
        print(spec_writer(args.issue, folded))
    except Exception as exc:  # the snapshot stands; only the copy is late
        print(
            f"error: the spec section of {args.issue} was not replaced: "
            f"{type(exc).__name__}: {exc}",
            file=sys.stderr,
        )
        return 2
    return 0


def report(path: str, text: str, store: str | None, env, quiet: bool) -> bool:
    """Print the check's failures and size counts; whether it failed."""
    count, failures = check(text)
    limits, notes = resolve_limits(os.environ if env is None else env)
    for note in notes:
        print(f"spec-markers | {note}", file=sys.stderr)
    counter = rounds_path(path, store_of(path, store))
    counts = {
        "lines": len(text.splitlines()),
        "open": open_markers(text),
        "ticks": len(unticked_boxes(text)),
        "rounds": len(recorded_rounds(counter)),
    }
    sizes, tripped = size_report(counts, limits)
    failures += cap_failures(counts, limits)
    for failure in failures:
        print(f"spec-markers | {path}: {failure}")
    if any(INDEX_FAILURE.search(failure) for failure in failures):
        print(f"spec-markers | {INDEX_EXAMPLE}")
    if failures:
        print(f"spec-markers | {path}: {sizes}")
    elif not quiet or tripped:
        print(f"spec-markers | {count} open item(s); index and inline agree; {sizes}")
    if tripped:
        print(f"spec-markers | BREAK-DOWN DUE: {', '.join(tripped)}")
    return bool(failures)


def run(argv: list[str], env=None) -> int:
    if len(argv) > 1 and argv[1] == "fold":
        return run_fold(argv[2:], env)
    if len(argv) > 1 and argv[1] in SUBCOMMANDS:
        return run_snapshot(argv[1], argv[2:])
    args = build_parser().parse_args(argv[1:])
    text = read(args.file)
    if text is None:
        return 2
    return 1 if report(args.file, text, args.store, env, args.quiet) else 0


if __name__ == "__main__":
    sys.exit(run(sys.argv))
