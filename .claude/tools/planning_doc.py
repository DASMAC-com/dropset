#!/usr/bin/env python3
"""Scoped reader for the Planning Linear document.

**Why this exists.** The MCP `get_document` returns the *entire* content with
no slice accessor, and the Planning document only grows between close-out
rewrites — so the cost rises over time for every session that needs one fact
from it. Measured (session fa6fc519, the ENG-978 seam audit): a single
`get_document` was the **largest single main-loop result of the session at
≈7.9k**, more than double the next non-filing result. It was consumed for
four short passages — the audit-state row for the seam, a note raising the
issue to High, the ratified no-level-price-bound rule, and the
never-hardcode-slot-duration rule — out of a document also covering the board
schema, four live tracks, the current phase, feeds roster detail, migration
numbering, the calendar track, session-metrics pipeline state, standing
decisions and verification debt.

That read was *justified* — the operator had asked whether an audit's scope
was sufficient, which is a question only this document answers. It will recur
for every worktree session that checks itself against planning direction,
which is a habit worth **encouraging**. So the fix makes the check cheap
rather than rarer.

The document is fetched in this process and only the matching sections are
printed, the same read-it-outside-the-model design `session_metrics.py` and
`trim_levers.py` already use. It resolves the document id itself from the dev
config (``linear.planning_doc_id``), so every invocation reduces to one
allow-rule.

Usage::

    python3 .claude/tools/planning_doc.py --headings
    python3 .claude/tools/planning_doc.py --section 'Collision clusters'
    python3 .claude/tools/planning_doc.py --grep 'slot duration' --context 2
    python3 .claude/tools/planning_doc.py --grep '2606|2600' --within '^Notes'
    python3 .claude/tools/planning_doc.py --out <scratch>/planning.md

``--grep`` clips each line to about 300 characters around each match
(``--window <chars>`` resizes it; ``--full-line`` prints the line whole),
since many sections are one long line per paragraph.

``--headings`` prints each section's size in bytes beside its line number,
marking ``OVER <limit>`` past the section's own limit in :data:`SECTIONS`, else
``planning.section_max_bytes`` (default :data:`SECTION_BOUND_DEFAULT`). The
sections, their limits and the one refusal (a ``replace-sections`` write
leaving the direction or the rulings over 8,000 bytes) are in
``docs/conventions/planning-document.md`` → "The sections" and "Limits". The
summary line marks the whole document ``OVER <bound>`` the same way, past
``planning.total_max_bytes`` (default :data:`TOTAL_BOUND_DEFAULT`).

``--out`` spills the whole content to a file and prints only a heading map, for
when several sections are wanted: slice that file with ``read_result.py``
afterwards rather than re-fetching.

The curator's choice of bootstrap write, from the preamble alone::

    python3 .claude/tools/planning_doc.py stamps

prints the bootstrap and close-out dates and ``closed`` (the close-out
stamp is on or after the bootstrap stamp: a delta write) or ``open`` (the
wholesale rewrite).

Three write modes. The curator's bootstrap and close-out rewrites::

    python3 .claude/tools/planning_doc.py replace-sections \
        --file <scratch>/changed.md [--drop '## Old addendum'] \
        [--keep '## Startup report …'] [--close-out-stamp] [--dry-run]

Each top-depth section in the file replaces the stored section with the same
heading text and depth (exactly one match, else nothing is written); every
other section is carried byte for byte, and the result is read back. Text
before the file's first heading replaces the stored preamble, so a file
holding the preamble and every section is the wholesale rewrite in one call.
``--close-out-stamp`` (the curator's close-out write only) sets the
preamble's ``Close-out stamp: <today>`` line; a file that carries the
line itself is refused, so the stamp is never composed by hand. A read-back
that mismatches is re-read with a short backoff before it is reported, since
Linear briefly serves the pre-write body after an update.

And an in-session anchored edit, in place of the MCP ``save_document``
``patch``::

    python3 .claude/tools/planning_doc.py patch --ops <scratch>/ops.json \
        [--dry-run]
    python3 .claude/tools/planning_doc.py patch --verify <hash>
    python3 .claude/tools/planning_doc.py patch --verify-file <written.md>

The ops are ``linear_patch.py``'s (same vocabulary, same atomic abort). The
write is read back, and only the body's hash and the changed headings are
printed; ``--verify`` later confirms the stored body still has that hash.
``--verify-file`` is the curator's read-back after its wholesale write: the
stored body is compared to the file it wrote, and only the first differing
line number is printed. Every read-back compares after normalizing
whitespace: a difference only in trailing spaces, blank-line runs or a
blank line between list items reports
success and names the normalization, and exit 1 is kept for a content
difference.

And another session's handoff note, under the one heading it may write::

    python3 .claude/tools/planning_doc.py append-under --file <note.md> \
        [--heading 'Notes for the next planning session'] [--dry-run]

The heading resolves by its text at any depth, the note lands at the end of
the heading's own text (before any subheading), and a note with an inline code
span, an emphasis or strikethrough span open across a line break, or a bare
file name with its extension is refused before anything is written.

**A live scheduler is still the better source when there is one.** It
answers the question rather than the text — one session that read the document
then messaged its scheduler peer got the state of both blockers, the operator's
posture, a ruling on the actual question, and an unprompted correction to a
figure in the document that had gone stale. A stale line reads exactly like a
current one. Use `ListAgents` first; use this when none is live, or
unattended.

Standard library only. A Python skill-tool under ``.claude/tools/`` —
deliberately **not** a Cargo workspace member (see ``CLAUDE.md`` → "Skill
tooling"). Tests live in ``tests/test_planning_doc.py``, run via
``make tools-tests``.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
import time
from collections.abc import Callable
from datetime import date
from typing import NamedTuple

import dev_config
import linear_api
import linear_patch
import read_result

#: Hex digits of the sha256 printed as a body's hash — enough to tell two
#: versions of one document apart, short enough to carry in a later command.
HASH_LEN = 12

#: The knob bounding one section's size in ``--headings``. A section past it
#: is marked ``OVER``, never refused: the map reports growth, a write never
#: consults it. The handoff notes measured 54.8KB, swept text still in them,
#: when no read showed a size.
SECTION_BOUND_KEY = "planning.section_max_bytes"
#: Its committed default; the manifest row's ``default`` must equal it.
SECTION_BOUND_DEFAULT = 16000
#: The whole document's bound, beside the section one: past it the heading
#: summary says the document is over, and no write is refused. Its default is
#: the document's size when the key landed (61,139 B), rounded up to the next
#: thousand, so it records that size and cuts nothing.
TOTAL_BOUND_KEY = "planning.total_max_bytes"
TOTAL_BOUND_DEFAULT = 62000


class Section(NamedTuple):
    """One row of :data:`SECTIONS`: a title and its limit in bytes.

    ``limit`` is ``None`` for the section knob. A ``hard`` limit refuses a
    ``replace-sections`` write that leaves the section over it; every other
    limit only marks the heading map. ``aliases`` are other titles the stored
    document may carry for the same section.
    """

    title: str
    limit: int | None = None
    hard: bool = False
    aliases: tuple[str, ...] = ()


DIRECTION = "Current direction and checkpoints"
RULINGS = "Provisional rulings"
HARD_LIMIT = 8000

#: The document's sections, in document order (writers and readers:
#: ``docs/conventions/planning-document.md``). A heading this list names and
#: the stored document lacks can be added at its place here; any other new
#: heading is refused.
SECTIONS = (
    Section(DIRECTION, HARD_LIMIT, hard=True),
    Section(RULINGS, HARD_LIMIT, hard=True),
    Section("Fleet state and chains"),
    Section("Collision clusters"),
    Section("Session-metrics state"),
    Section("In-session notes"),
    Section(
        "Notes for the next planning session",
        aliases=("Notes for the next scheduler session",),
    ),
)

_DOC_QUERY = """
query Doc($id: String!) {
  document(id: $id) { title content }
}
"""


class PlanningDocError(Exception):
    """A failure worth one clean stderr line, never a traceback."""


def planning_doc_id() -> str:
    """The Planning document's id, from the dev config."""
    return linear_api.planning_doc_id(error=PlanningDocError)


def fetch(api_key: str, doc_id: str) -> tuple[str, str]:
    """``(title, content)`` for the planning document."""
    data = linear_api.post(api_key, _DOC_QUERY, {"id": doc_id}, error=PlanningDocError)
    doc = data.get("document") or {}
    content = doc.get("content")
    if not isinstance(content, str) or not content.strip():
        raise PlanningDocError(
            f"document {doc_id} returned no content — check "
            "linear.planning_doc_id names the Planning document"
        )
    return str(doc.get("title") or "(untitled)"), content


_UPDATE_MUTATION = """
mutation SetDoc($id: String!, $content: String!) {
  documentUpdate(id: $id, input: { content: $content }) { success }
}
"""


def _file_blocks(text: str) -> list[tuple[int, str, str]]:
    """``(depth, heading, block)`` for each top-depth section of ``text``.

    The top depth is the first heading's; a deeper heading stays inside its
    block, a shallower one is refused (it would own sections the caller did
    not name). Text before the first heading is the document's **preamble**:
    it comes back first as a depth-0 block with an empty heading and replaces
    the stored preamble, so a wholesale rewrite is one call — measured on two
    curator bootstraps, each of which needed a separate header ``patch`` (and
    one a scratch splice script) because this mode refused it.
    """
    plain = text.splitlines()
    kept = text.splitlines(keepends=True)
    heads = list(read_result.iter_headings(plain))
    if not heads:
        raise PlanningDocError("the sections file holds no heading")
    preamble = []
    if any(line.strip() for line in plain[: heads[0][0]]):
        preamble = [(0, "", "".join(kept[: heads[0][0]]).lstrip("\n"))]
    top = heads[0][1]
    starts = []
    for index, depth, heading in heads:
        if depth < top:
            raise PlanningDocError(
                f"heading {heading!r} is shallower than the file's first "
                f"({'#' * top}) — one depth of section per file"
            )
        if depth == top:
            starts.append((index, heading))
    blocks = []
    for n, (index, heading) in enumerate(starts):
        end = starts[n + 1][0] if n + 1 < len(starts) else len(kept)
        blocks.append((top, heading, "".join(kept[index:end])))
    names = [b[1] for b in blocks]
    dupes = sorted({h for h in names if names.count(h) > 1})
    if dupes:
        raise PlanningDocError(f"the sections file repeats heading(s): {dupes}")
    return preamble + blocks


def _stored_range(plain: list[str], depth: int, heading: str) -> tuple[int, int]:
    """Line range ``[start, end)`` of the stored section titled exactly ``heading``.

    Exact text at the same depth, matched exactly once: a regex or a prefix
    match would let ``Notes`` replace ``Notes for the next planning session``.
    """
    heads = list(read_result.iter_headings(plain))
    found = [i for i, d, text in heads if d == depth and text == heading]
    if len(found) != 1:
        raise PlanningDocError(
            f"{'#' * depth} {heading!r} matches {len(found)} stored heading(s), "
            "not exactly one — run --headings and use its exact text"
        )
    start = found[0]
    end = next((i for i, d, _ in heads if i > start and d <= depth), len(plain))
    return start, end


def _heading_arg(flag: str, heading: str) -> tuple[int, str]:
    """``(depth, title)`` from a ``--drop`` / ``--keep`` full heading line."""
    hashes, _, title = heading.partition(" ")
    if not hashes or set(hashes) != {"#"} or not title.strip():
        raise PlanningDocError(
            f"{flag} {heading!r} must be a full heading line, e.g. '## Notes'"
        )
    return len(hashes), title.strip()


def listed(heading: str) -> int | None:
    """Index in :data:`SECTIONS` of the section ``heading`` names (title or alias)."""
    for n, section in enumerate(SECTIONS):
        if heading.strip() in (section.title, *section.aliases):
            return n
    return None


def _titles(heading: str) -> tuple[str, ...]:
    """Every title ``heading``'s section may carry; ``heading`` alone if unlisted."""
    n = listed(heading)
    if n is None:
        return (heading,)
    return (SECTIONS[n].title, *SECTIONS[n].aliases)


def _block_range(plain: list[str], depth: int, heading: str) -> tuple[int, int]:
    """``[start, end)`` of the stored section ``heading``, or where it goes.

    A listed section the stored document lacks comes back as an empty range at
    its listed place: after the nearest earlier listed section stored, else
    before the nearest later one, else at the end. A stored section matches by
    any of its titles; an unlisted heading must match exactly once.
    """

    here = {t for _, d, t in read_result.iter_headings(plain) if d == depth}

    def find(title: str) -> tuple[int, int] | None:
        for each in _titles(title):
            if each in here:
                return _stored_range(plain, depth, each)
        return None

    n = listed(heading)
    if n is None:
        return _stored_range(plain, depth, heading)
    found = find(heading)
    if found:
        return found
    top = min((d for _, d, _ in read_result.iter_headings(plain)), default=depth)
    if depth != top:
        # Added only at the document's section depth, never as a subsection.
        return _stored_range(plain, depth, heading)
    for m in range(n - 1, -1, -1):
        found = find(SECTIONS[m].title)
        if found:
            return found[1], found[1]
    for m in range(n + 1, len(SECTIONS)):
        found = find(SECTIONS[m].title)
        if found:
            return found[0], found[0]
    return len(plain), len(plain)


def replace_sections(
    content: str, blocks: list, drops: list[str], keeps: list[str] = ()
) -> tuple[str, int]:
    """``content`` with each named section replaced (or dropped); and the count.

    Every unnamed section is carried byte for byte, so the result equals the
    wholesale rewrite that changed only those sections. Every range is
    resolved against the stored text before any splice, so one bad heading
    refuses the whole set.

    A section owns its subsections, so a stored subsection the replacement
    does not re-supply would vanish — the machine-written ``## Startup report``
    under the notes heading is the live case. That is refused unless the
    subsection is named in ``drops`` (the loss made deliberate) or ``keeps``.
    A kept subsection is carried forward from ``content`` itself — the live
    fetch, not a copy the caller read earlier, which a later startup run may
    have superseded — and lands after the block's own text, in stored order.
    """
    plain = content.splitlines()
    kept = content.splitlines(keepends=True)
    heads = list(read_result.iter_headings(plain))
    named = [listed(h) for d, h, _ in blocks if d and listed(h) is not None]
    if len(named) != len(set(named)):
        raise PlanningDocError("two blocks name one section (a title and its alias?)")
    # Sections added at one place land in list order, whatever the file's.
    blocks = sorted(blocks, key=lambda b: -1 if listed(b[1]) is None else listed(b[1]))
    dropped: list[tuple[int, int]] = [
        _stored_range(plain, *_heading_arg("--drop", h)) for h in drops
    ]
    carried = [_stored_range(plain, *_heading_arg("--keep", h)) for h in keeps]
    edits = []
    for depth, heading, text in blocks:
        if depth == 0:
            # The preamble: everything before the first stored heading. It
            # owns no subsection, so there is nothing to carry or refuse.
            end = heads[0][0] if heads else len(kept)
            if end < len(kept):
                text = text.rstrip("\n") + "\n\n"
            edits.append((0, end, text))
            continue
        start, end = _block_range(plain, depth, heading)
        if start == end:
            # A listed section the stored text lacks: added at its place.
            text = text.rstrip("\n") + "\n"
            if start and kept[start - 1].strip():
                text = ("\n" if kept[start - 1].endswith("\n") else "\n\n") + text
        supplied = {(d, t) for _, d, t in read_result.iter_headings(text.splitlines())}
        mine = sorted(r for r in carried if start < r[0] < end)
        for i, d, t in heads:
            if not start < i < end or (d, t) in supplied:
                continue
            if any(ks <= i < ke for ks, ke in mine):
                continue  # carried forward whole, its own children included
            line = f"{'#' * d} {t}"
            named_drop = [x for x in dropped if x[0] == i]
            if not named_drop:
                raise PlanningDocError(
                    f"replacing {'#' * depth} {heading!r} would delete its "
                    f"stored subsection {line!r} — re-supply it in the file, "
                    f"--keep {line!r} to carry the live copy forward, or "
                    f"--drop {line!r} to delete it on purpose"
                )
            dropped.remove(named_drop[0])  # inside this splice; not its own edit
        if mine:
            text = text.rstrip("\n") + "\n\n"
            text += "".join("".join(kept[ks:ke]) for ks, ke in mine)
        for r in mine:
            carried.remove(r)
        edits.append((start, end, text))
    if carried:
        raise PlanningDocError(
            "--keep names a section that is not a subsection of a replaced one"
        )
    edits += [(start, end, "") for start, end in dropped]
    # Position only: two sections added at one place keep the file's order.
    edits.sort(key=lambda edit: edit[:2])
    for (_, prev_end, _), (start, _, _) in zip(edits, edits[1:]):
        if start < prev_end:
            raise PlanningDocError("two named sections overlap — name each once")
    out, cursor = [], 0
    for start, end, text in edits:
        if text and 0 < end < len(kept):
            # Keep the stored spacing before the next heading: a range ending in
            # a blank separator gets one back, else the next heading would butt
            # against this block (or glue onto its last line, with no newline).
            if not kept[end - 1].strip() and not text.endswith("\n\n"):
                text = text.rstrip("\n") + "\n\n"
            elif not text.endswith("\n"):
                text += "\n"
        out.append("".join(kept[cursor:start]))
        out.append(text)
        cursor = end
    out.append("".join(kept[cursor:]))
    return "".join(out), len(edits)


#: The preamble lines ``stamps`` reads, by the label it prints.
STAMP_LABELS = {
    "bootstrap": "Bootstrap stamp",
    "close-out": "Close-out stamp",
}
_STAMP_LINE = re.compile(r"^(Bootstrap stamp|Close-out stamp):\s*(\d{4}-\d{2}-\d{2})")
CLOSE_OUT_STAMP = "Close-out stamp"


def _preamble_end(lines: list[str]) -> int:
    """Index of the first heading line, or ``len(lines)`` with none."""
    plain = [line.rstrip("\n") for line in lines]
    return next((i for i, _, _ in read_result.iter_headings(plain)), len(lines))


def stamps(content: str) -> dict[str, str | None]:
    """Each stamp's date from the preamble, by ``STAMP_LABELS`` key, or None.

    Only the preamble is read: a body line that merely mentions a stamp is
    not one.
    """
    lines = content.splitlines()
    found: dict[str, str | None] = dict.fromkeys(STAMP_LABELS)
    names = {v: k for k, v in STAMP_LABELS.items()}
    for line in lines[: _preamble_end(lines)]:
        match = _STAMP_LINE.match(line.strip())
        if match and found[names[match.group(1)]] is None:
            found[names[match.group(1)]] = match.group(2)
    return found


def stamp_verdict(found: dict[str, str | None]) -> str:
    """``closed`` when the close-out stamp is on or after the bootstrap stamp.

    Anything else is ``open``: no close-out stamp (a crashed close-out, a hand
    close, or a day the curator's bootstrap dropped it and no close-out ran),
    one older than the bootstrap, or no bootstrap stamp to compare against.
    ``open`` sends the curator to the wholesale rewrite, the safe direction.
    """
    boot, close = found["bootstrap"], found["close-out"]
    return "closed" if boot and close and close >= boot else "open"


def _is_close_out_line(line: str) -> bool:
    """Whether ``line`` is a close-out stamp line, matched as ``stamps`` reads
    it (leading whitespace ignored), so the setter, the refusal and the
    reader agree on an indented one."""
    return line.strip().startswith(f"{CLOSE_OUT_STAMP}:")


def set_close_out_stamp(content: str, day: str) -> str:
    """``content`` with its preamble's close-out stamp set to ``day``.

    Any stored close-out stamp line is replaced; the line closes the preamble
    as its own paragraph, before the first heading.
    """
    lines = content.splitlines(keepends=True)
    end = _preamble_end(lines)
    head: list[str] = []
    dropped = False
    for ln in lines[:end]:
        if _is_close_out_line(ln):
            dropped = True
            continue
        if dropped and not ln.strip() and (not head or not head[-1].strip()):
            continue  # the blank line the removed stamp's paragraph left
        dropped = False
        head.append(ln)
    while head and not head[-1].strip():
        head.pop()
    text = "".join(head)
    if text and not text.endswith("\n"):
        text += "\n"
    text += ("\n" if text else "") + f"{CLOSE_OUT_STAMP}: {day}\n"
    rest = "".join(lines[end:])
    return text + ("\n" + rest if rest else "")


def run_stamps(argv: list[str]) -> int:
    """``stamps``: the two preamble dates and the curator's verdict word.

    The curator's bootstrap reads it to choose its write: ``closed`` (its
    own close-out landed after the last bootstrap) is the delta
    write, ``open`` the wholesale rewrite. No body line is printed.
    """
    parser = argparse.ArgumentParser(
        prog="planning_doc.py stamps",
        description="Print the Planning document's stamps and closed / open.",
    )
    parser.add_argument(
        "--id", default=None, help="default: dev config linear.planning_doc_id"
    )
    args = parser.parse_args(argv)
    doc_id = args.id or planning_doc_id()
    api_key = linear_api.env_var("DROPSET_LINEAR_API_KEY", error=PlanningDocError)
    _, content = fetch(api_key, doc_id)
    found = stamps(content)
    dates = " | ".join(f"{k} {v or 'none'}" for k, v in found.items())
    print(f"{dates} | {stamp_verdict(found)}")
    return 0


def run_replace(argv: list[str]) -> int:
    """``replace-sections``: the close-out's section-scoped write.

    Measured on two scheduler close-outs: the wholesale rewrite re-sent 44k
    characters to carry eleven unchanged sections forward, and in another the
    spill was re-read whole twice (about 37k and 74k characters) because the
    rewrite needed the full body — while a save race with a plan agent's
    appends lost two patches. Here the stored body is fetched, spliced and
    written inside this process: the transcript carries only the changed
    sections, and the read-modify-write window shrinks from the minutes a
    model takes to compose a body to one round trip (a re-fetch just before
    the write re-splices over an edit that landed meanwhile).
    """
    parser = argparse.ArgumentParser(
        prog="planning_doc.py replace-sections",
        description="Replace named sections of the Planning document in one write.",
    )
    parser.add_argument(
        "--file",
        required=True,
        help="the changed sections; text before the first heading replaces "
        "the stored preamble",
    )
    parser.add_argument(
        "--drop",
        action="append",
        default=[],
        metavar="HEADING",
        help="a stored section to delete, as its heading line (repeatable)",
    )
    parser.add_argument(
        "--keep",
        action="append",
        default=[],
        metavar="HEADING",
        help="a stored subsection of a replaced section to carry forward from "
        "the live document, as its heading line (repeatable)",
    )
    parser.add_argument(
        "--close-out-stamp",
        action="store_true",
        help="the curator's close-out write only: set the preamble's "
        "Close-out stamp line to today",
    )
    parser.add_argument(
        "--id", default=None, help="default: dev config linear.planning_doc_id"
    )
    parser.add_argument("--dry-run", action="store_true", help="write nothing")
    args = parser.parse_args(argv)

    try:
        with open(args.file, encoding="utf-8") as fh:
            blocks = _file_blocks(fh.read())
    except OSError as exc:
        raise PlanningDocError(f"cannot read {args.file}: {exc}") from exc
    if any(
        _is_close_out_line(line)
        for depth, _, text in blocks
        if depth == 0
        for line in text.splitlines()
    ):
        raise PlanningDocError(
            f"the file's preamble carries a {CLOSE_OUT_STAMP} line — the tool "
            "writes it (--close-out-stamp), never the file"
        )
    today = date.today().isoformat()

    def compose(base: str) -> tuple[str, int]:
        out, n = replace_sections(base, blocks, args.drop, args.keep)
        refusals, warnings = limit_check(out, [h for d, h, _ in blocks if d], base)
        if refusals:
            raise PlanningDocError(
                "nothing was written: " + "; ".join(refusals) + " — trim and re-run"
            )
        for warning in warnings:
            print(f"planning-doc | WARNING {warning}", file=sys.stderr)
        if args.close_out_stamp:
            out = set_close_out_stamp(out, today)
        return out, n

    doc_id = args.id or planning_doc_id()
    api_key = linear_api.env_var("DROPSET_LINEAR_API_KEY", error=PlanningDocError)
    title, stored = fetch(api_key, doc_id)
    composed, count = compose(stored)
    if composed == stored:
        raise PlanningDocError("the sections match what is stored — nothing to write")
    stamp_note = f", {CLOSE_OUT_STAMP} {today}" if args.close_out_stamp else ""
    summary = (
        f"{title} | {count} section(s), {len(stored)} -> {len(composed)} chars"
        f"{stamp_note}"
    )
    if args.dry_run:
        print(f"planning-doc | WOULD REPLACE {summary}", file=sys.stderr)
        return 0
    # Linear's GraphQL `documentUpdate` takes whole content only — there is no
    # server-side anchored patch to call — so a write that lands between our
    # fetch and our update is overwritten. Re-fetching immediately before the
    # write and re-splicing on any change narrows that window to one round
    # trip; a second change in that window refuses rather than guesses.
    _, fresh = fetch(api_key, doc_id)
    if fresh != stored:
        composed, count = compose(fresh)
        _, again = fetch(api_key, doc_id)
        if again != fresh:
            raise PlanningDocError(
                "the document is changing under this write (two concurrent edits "
                "in a row) — wait for the other writer and re-run"
            )
        stored = fresh
        summary = (
            f"{title} | {count} section(s), {len(stored)} -> {len(composed)} chars "
            f"(re-spliced over a concurrent edit){stamp_note}"
        )
    return _write_and_read_back(
        api_key, doc_id, composed, "REPLACED", summary, before=stored
    )


#: Seconds to wait before each re-read of a mismatched read-back. Measured
#: (the 12-01 curator bootstrap): the read-back two seconds after a
#: successful write returned the pre-write body (the mismatch fell on the one
#: line the write changed, the Bootstrap stamp), and ``--verify-file`` four
#: seconds later matched. Linear serves a stale copy briefly after an update,
#: so a mismatch is re-read before it is reported.
READ_BACK_RETRY_DELAYS = (1.0, 2.0, 4.0)


def _write_and_read_back(
    api_key: str,
    doc_id: str,
    composed: str,
    verb: str,
    summary: str,
    before: str | None = None,
) -> int:
    """Write ``composed``, read it back, and print one line; 0 when identical.

    ``before`` is the body the write replaced: a read-back still equal to it
    after every re-read is named as Linear serving the pre-write copy, with
    the hash a later ``patch --verify`` checks, rather than as a content
    difference.
    """
    data = linear_api.post(
        api_key,
        _UPDATE_MUTATION,
        {"id": doc_id, "content": composed},
        error=PlanningDocError,
    )
    if not (data.get("documentUpdate") or {}).get("success"):
        raise PlanningDocError(f"documentUpdate failed for {doc_id}")
    # The read-back the close-out requires, done here without an echo: a
    # writer landing after ours, or Linear's markdown re-parse, shows as a
    # mismatch. (One landing before ours is what the re-fetch above narrows.)
    _, after = fetch(api_key, doc_id)
    match = read_back_match(composed, after)
    retries = 0
    for delay in READ_BACK_RETRY_DELAYS:
        if match is not None:
            break
        time.sleep(delay)
        retries += 1
        _, after = fetch(api_key, doc_id)
        match = read_back_match(composed, after)
    if match is None:
        if before is not None and after == before:
            print(
                f"planning-doc | {verb} {summary} — but {retries} re-read(s) "
                "still return the pre-write body (Linear serving a stale copy, "
                f"or the write lost): confirm with patch --verify "
                f"{content_hash(composed)} before trusting it",
                file=sys.stderr,
            )
            return 1
        print(
            f"planning-doc | {verb} {summary} — but the read-back differs from "
            f"line {_first_difference(composed, after)} (stored hash "
            f"{content_hash(after)}): slice it "
            "(--grep / --section) before trusting it",
            file=sys.stderr,
        )
        return 1
    settled = f" after {retries} re-read(s)" if retries else ""
    print(
        f"planning-doc | {verb} {summary}; read-back {match}{settled}, "
        f"hash {content_hash(after)}",
        file=sys.stderr,
    )
    return 0


WHITESPACE_NORMALIZATION = (
    "identical after normalizing whitespace "
    "(trailing spaces, blank-line runs, blank lines between list items)"
)

_LIST_ITEM = re.compile(r"^\s*(?:[-*+]|\d+[.)])\s")


def normalize_whitespace(text: str) -> str:
    """``text`` with trailing spaces stripped, blank-line runs collapsed to
    one, and a blank line between two list lines dropped.

    Linear's markdown re-parse (and an edit that leaves a stray blank line
    between two bullets, the measured case) changes only whitespace; a
    read-back compares under this form so a write that landed is not reported
    as a mismatch. A blank line between two paragraphs is kept, so a
    paragraph split or merge is still a content difference; leading
    indentation is kept too, since it nests a list.
    """
    lines: list[str] = []
    for line in (ln.rstrip() for ln in text.splitlines()):
        if line or (lines and lines[-1]):
            lines.append(line)
    while lines and not lines[-1]:
        lines.pop()

    def in_list(line: str) -> bool:
        return bool(_LIST_ITEM.match(line)) or line.startswith(" ")

    return "\n".join(
        ln
        for i, ln in enumerate(lines)
        if ln or not (in_list(lines[i - 1]) and in_list(lines[i + 1]))
    )


def read_back_match(expected: str, actual: str) -> str | None:
    """How ``actual`` matches ``expected``: ``"identical"``, the whitespace
    normalization's name, or ``None`` on a content difference."""
    if actual.rstrip("\n") == expected.rstrip("\n"):
        return "identical"
    if normalize_whitespace(actual) == normalize_whitespace(expected):
        return WHITESPACE_NORMALIZATION
    return None


def _first_difference(expected: str, actual: str) -> int:
    """The 1-based line where ``actual`` first departs from ``expected``."""
    old, new = expected.splitlines(), actual.splitlines()
    return next(
        (n + 1 for n, (a, b) in enumerate(zip(old, new)) if a != b),
        min(len(old), len(new)) + 1,
    )


def content_hash(content: str) -> str:
    """A short, stable digest of the stored body — the ``--verify`` key."""
    return hashlib.sha256(content.encode("utf-8")).hexdigest()[:HASH_LEN]


def _own_texts(content: str) -> dict[tuple[str, int], str]:
    """Each heading's *own* text (up to the next heading of any depth).

    Keyed by the heading line and its occurrence count, so a repeated heading
    is still told apart; the preamble before the first heading keys as ``""``.
    """
    lines = content.splitlines()
    heads = list(read_result.iter_headings(lines))
    bounds = [(0, "")] + [(i, f"{'#' * d} {t}") for i, d, t in heads]
    seen: dict[str, int] = {}
    out = {}
    for n, (start, line) in enumerate(bounds):
        end = bounds[n + 1][0] if n + 1 < len(bounds) else len(lines)
        seen[line] = seen.get(line, 0) + 1
        out[(line, seen[line])] = "\n".join(lines[start:end]).strip()
    return out


def changed_headings(before: str, after: str) -> list[str]:
    """The heading lines whose own text a patch changed, added or removed.

    Order follows ``after``, then any heading the patch removed. Text before
    the first heading reports as ``(preamble)``.
    """
    old, new = _own_texts(before), _own_texts(after)
    hits = [k for k in new if old.get(k) != new[k]]
    hits += [k for k in old if k not in new]
    return [line or "(preamble)" for line, _ in hits]


def run_patch(argv: list[str]) -> int:
    """``patch``: anchored ops on the Planning document, zero echo.

    Measured (the 2026-11-22 scheduler session): the whole document was
    re-read five times only to confirm a patch had landed, because the MCP
    ``save_document`` response kept returning a stale timestamp. Here the ops
    (``linear_patch.py``'s vocabulary and atomic abort) are applied in this
    process, the write is read back, and only a hash plus the changed
    headings are printed; ``--verify <hash>`` later confirms the stored body
    is still that one, without reading it into the transcript.
    """
    parser = argparse.ArgumentParser(
        prog="planning_doc.py patch",
        description="Apply anchored ops to the Planning document, or verify one.",
        epilog=linear_patch.OPS_EPILOG,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--ops", metavar="FILE", help="a JSON array of patch ops")
    mode.add_argument(
        "--verify",
        metavar="HASH",
        help="confirm the stored body still has this hash; write nothing",
    )
    mode.add_argument(
        "--verify-file",
        metavar="FILE",
        help="confirm the stored body equals FILE (a wholesale write's source); "
        "print only the first differing line",
    )
    parser.add_argument(
        "--id", default=None, help="default: dev config linear.planning_doc_id"
    )
    parser.add_argument("--dry-run", action="store_true", help="write nothing")
    args = parser.parse_args(argv)

    doc_id = args.id or planning_doc_id()
    api_key = linear_api.env_var("DROPSET_LINEAR_API_KEY", error=PlanningDocError)
    if args.verify_file is not None:
        try:
            with open(args.verify_file, encoding="utf-8") as fh:
                wanted = fh.read()
        except OSError as exc:
            raise PlanningDocError(f"cannot read {args.verify_file}: {exc}") from exc
        title, stored = fetch(api_key, doc_id)
        match = read_back_match(wanted, stored)
        if match is not None:
            how = "equals" if match == "identical" else f"{match}, equals"
            print(
                f"planning-doc | VERIFIED {title} | {how} {args.verify_file}, "
                f"hash {content_hash(stored)}",
                file=sys.stderr,
            )
            return 0
        print(
            f"planning-doc | MISMATCH {title} | differs from {args.verify_file} "
            f"at line {_first_difference(wanted, stored)}: slice it "
            "(--grep / --section) before trusting it",
            file=sys.stderr,
        )
        return 1
    if args.verify is not None:
        title, stored = fetch(api_key, doc_id)
        actual = content_hash(stored)
        if actual == args.verify.strip().lower():
            print(f"planning-doc | VERIFIED {title} | hash {actual}", file=sys.stderr)
            return 0
        print(
            f"planning-doc | MISMATCH {title} | stored hash {actual}, expected "
            f"{args.verify} — another write landed since; slice before trusting it",
            file=sys.stderr,
        )
        return 1

    try:
        with open(args.ops, encoding="utf-8") as fh:
            ops = json.load(fh)
    except OSError as exc:
        raise PlanningDocError(f"cannot read {args.ops}: {exc}") from exc
    except json.JSONDecodeError as exc:
        raise PlanningDocError(f"decoding {args.ops}: {exc}") from exc
    title, stored = fetch(api_key, doc_id)
    composed = linear_patch.apply_ops(stored, ops)
    if composed == stored:
        raise PlanningDocError("the ops produced an identical body — nothing to write")
    check_rulings(stored, composed)

    def summarize(before: str, after: str, note: str = "") -> str:
        heads = changed_headings(before, after)
        named = "; ".join(heads) or "(blank lines only)"
        return (
            f"{title} | {len(ops)} op(s), {len(before)} -> {len(after)} chars{note} "
            f"| changed: {named}"
        )

    if args.dry_run:
        print(
            f"planning-doc | WOULD PATCH {summarize(stored, composed)}", file=sys.stderr
        )
        return 0
    # The same one-round-trip race guard as `replace-sections`: ops re-applied
    # over an edit that landed since the first fetch, or a refusal on two.
    _, fresh = fetch(api_key, doc_id)
    note = ""
    if fresh != stored:
        try:
            composed = linear_patch.apply_ops(fresh, ops)
        except linear_patch.LinearPatchError as exc:
            raise PlanningDocError(
                f"a concurrent edit landed since the first read and the ops no "
                f"longer apply ({exc}) — re-read the section and re-anchor"
            ) from exc
        if composed == fresh:
            raise PlanningDocError(
                "a concurrent edit already made this change — nothing to write"
            )
        _, again = fetch(api_key, doc_id)
        if again != fresh:
            raise PlanningDocError(
                "the document is changing under this write (two concurrent edits "
                "in a row) — wait for the other writer and re-run"
            )
        stored, note = fresh, " (re-applied over a concurrent edit)"
    return _write_and_read_back(
        api_key,
        doc_id,
        composed,
        "PATCHED",
        summarize(stored, composed, note),
        before=stored,
    )


#: File extensions refused in a bare ``name.ext``. Some are country-code TLDs
#: Linear linkifies (``.py``, ``.rs``, ``.md``, ``.sh``, ``.so``); the rest are
#: kept on purpose, since which names its linkifier takes is unmeasured and an
#: over-refusal costs only a reword, where an under-refusal mangles the write.
_LINKIFIED_EXTS = (
    "py|rs|md|ts|tsx|js|json|toml|yaml|yml|sh|zsh|sql|txt|lock|css|html|so"
)
_BARE_NAME_EXT = re.compile(
    rf"(?<![\w/.~-])[A-Za-z0-9_-]+\.(?:{_LINKIFIED_EXTS})\b(?![/\w])"
)
_LIST_ITEM = re.compile(r"^\s*(?:[-*+]|\d+[.)])\s")


def composition_problems(note: str) -> list[str]:
    """Where ``note`` breaks the Planning document's composition rules.

    The document re-parses on every write, so the shapes the convention's
    write-mangle rules name are refused before the write rather than repaired
    after it: an inline code span, a ``*`` / ``**`` / ``~~`` span left open
    across a line break, and a bare ``name.ext`` (linkified as a hostname).
    Only those shapes are checked, not every rule the convention states.
    Measured: one
    handoff note took a third ``save_document`` only to strip code spans the
    document's header forbids, which the writer had no way to check.
    """
    problems = []
    for n, line in enumerate(note.splitlines(), 1):
        if "`" in line:
            problems.append(f"line {n}: an inline code span (write the name plainly)")
        body = _LIST_ITEM.sub("", line, count=1)
        if body.count("**") % 2:
            problems.append(f"line {n}: a ** emphasis span not closed on its line")
        elif body.replace("**", "").count("*") % 2:
            problems.append(f"line {n}: a * emphasis span not closed on its line")
        # `_` is not checked: an underscore inside a word (a snake_case name)
        # is not emphasis, and counting it would refuse ordinary prose.
        if line.count("~~") % 2:
            problems.append(f"line {n}: a ~~ strikethrough not closed on its line")
        for match in _BARE_NAME_EXT.finditer(line):
            problems.append(
                f"line {n}: bare {match.group(0)!r} is linkified as a hostname "
                "(name it without the extension, or give its directory)"
            )
    return problems


def append_under(content: str, heading: str, note: str) -> str:
    """``content`` with ``note`` appended at the end of the section ``heading``.

    The heading is matched by its text at any depth, so the caller never
    guesses its markdown level (a guessed level was a measured aborted
    anchor); exactly one match, else nothing is composed. The note lands at
    the end of the heading's OWN text, before its first subheading: several
    sessions write under the notes heading, and a note placed after its last
    subsection would read as that subsection's (an ``### From the plan agent``
    block, say). The note follows the last non-blank line of that text — directly
    when both are list items, so a bullet list stays one list, else after a
    blank line — and the blank lines before the next heading are kept.
    """
    text = note.strip("\n")
    if not text.strip():
        raise PlanningDocError("the note is empty — nothing to append")
    lines = content.splitlines(keepends=True)
    plain = [line.rstrip("\n") for line in lines]
    heads = list(read_result.iter_headings(plain))
    wanted = heading.lstrip("#").strip()
    titles = _titles(wanted)
    found = [(i, d) for i, d, t in heads if t.strip() in titles]
    if len(found) != 1:
        raise PlanningDocError(
            f"heading {wanted!r} matches {len(found)} stored heading(s), not "
            "exactly one — run --headings and use its exact text"
        )
    start = found[0][0]
    end = next((i for i, _, _ in heads if i > start), len(lines))
    last = end
    while last > start + 1 and not plain[last - 1].strip():
        last -= 1
    tight = (
        last > start + 1
        and _LIST_ITEM.match(plain[last - 1])
        and _LIST_ITEM.match(text.splitlines()[0])
    )
    before = lines[:last]
    if before and not before[-1].endswith("\n"):
        before[-1] += "\n"
    inserted = ("" if tight else "\n") + text + "\n"
    after = lines[last:]
    if after and after[0].strip():
        # The section ran straight into the next heading: keep one blank line.
        inserted += "\n"
    return "".join(before) + inserted + "".join(after)


def run_append_under(argv: list[str]) -> int:
    """``append-under``: add a note under one Planning document heading.

    Measured (session c09bcba8, a worker's post-merge handoff note): three
    ``save_document`` calls for one line — an anchor aborted on a guessed
    heading level, the insert, then a rewrite to strip inline code spans. Here
    the heading resolves by text, the note is linted before any write, and the
    write is guarded and read back like ``patch``, printing only a hash.
    """
    parser = argparse.ArgumentParser(
        prog="planning_doc.py append-under",
        description="Append a note at the end of one Planning document section.",
    )
    parser.add_argument(
        "--heading",
        default="Notes for the next planning session",
        help="the section's heading text, any depth (default: %(default)s)",
    )
    parser.add_argument("--file", required=True, help="the note to append")
    parser.add_argument(
        "--id", default=None, help="default: dev config linear.planning_doc_id"
    )
    parser.add_argument("--dry-run", action="store_true", help="write nothing")
    args = parser.parse_args(argv)

    try:
        with open(args.file, encoding="utf-8") as fh:
            note = fh.read()
    except OSError as exc:
        raise PlanningDocError(f"cannot read {args.file}: {exc}") from exc
    problems = composition_problems(note)
    if problems:
        raise PlanningDocError(
            "the note breaks the document's composition rules, so nothing was "
            "written:\n  " + "\n  ".join(problems)
        )
    doc_id = args.id or planning_doc_id()
    api_key = linear_api.env_var("DROPSET_LINEAR_API_KEY", error=PlanningDocError)
    title, stored = fetch(api_key, doc_id)
    composed = append_under(stored, args.heading, note)
    check_rulings(stored, composed)
    summary = (
        f"{title} | under {args.heading!r}, {len(stored)} -> {len(composed)} chars"
    )
    if args.dry_run:
        print(f"planning-doc | WOULD APPEND {summary}", file=sys.stderr)
        return 0
    # The same one-round-trip race guard as `patch`.
    _, fresh = fetch(api_key, doc_id)
    if fresh != stored:
        composed = append_under(fresh, args.heading, note)
        check_rulings(fresh, composed)
        _, again = fetch(api_key, doc_id)
        if again != fresh:
            raise PlanningDocError(
                "the document is changing under this write (two concurrent edits "
                "in a row) — wait for the other writer and re-run"
            )
        summary += " (re-applied over a concurrent edit)"
    return _write_and_read_back(
        api_key, doc_id, composed, "APPENDED", summary, before=fresh
    )


# Many sections are written one long line per paragraph, so a whole matching
# line measured 2.3-6.7k tokens where a sentence mattered. `--grep` prints
# this many characters around each match instead; `--full-line` opts out.
GREP_WINDOW = 300
ELLIPSIS = "…"


def clip_line(text: str, rx: re.Pattern[str], window: int) -> str:
    """``text`` cut to ``window`` characters around each match of ``rx``,
    overlapping windows merged and every cut marked with an ellipsis. A line
    no longer than ``window`` is returned whole; a line with no match (a
    ``--context`` neighbor) keeps its first ``window`` characters. Each match
    gets its own window, so k distant matches print about k windows. A
    zero-length match (``x*``, a trailing ``|``) anchors none, which would
    otherwise span the whole line, unless no match has width (a lookahead
    such as ``(?=ENG-1)``): then the first one anchors the window."""
    if len(text) <= window:
        return text
    half = window // 2
    matches = list(rx.finditer(text))
    wide = [m for m in matches if m.start() != m.end()]
    spans: list[list[int]] = []
    for m in wide or matches[:1]:
        lo, hi = max(0, m.start() - half), min(len(text), m.end() + half)
        if spans and lo <= spans[-1][1]:
            spans[-1][1] = max(spans[-1][1], hi)
        else:
            spans.append([lo, hi])
    if not spans:
        return text[:window] + ELLIPSIS
    parts = [text[lo:hi] for lo, hi in spans]
    head = ELLIPSIS if spans[0][0] > 0 else ""
    tail = ELLIPSIS if spans[-1][1] < len(text) else ""
    return head + f" {ELLIPSIS} ".join(parts) + tail


def clip_grep(out: list[str], pattern: str, window: int) -> tuple[list[str], int]:
    """``read_result.grep``'s ``<line>:<text>`` entries, each text clipped by
    :func:`clip_line`; returns the entries and how many were clipped. The
    ``--`` run separators pass through."""
    rx = re.compile(pattern)
    clipped, kept = 0, []
    for entry in out:
        num, sep, text = entry.partition(":")
        if entry == "--" or not sep:
            kept.append(entry)
            continue
        short = clip_line(text, rx, window)
        clipped += short != text
        kept.append(f"{num}:{short}")
    return kept, clipped


def _bound(
    key: str, default: int, raw: object, read: Callable[[], object]
) -> tuple[int, str | None]:
    """A byte bound from knob ``key``, and a note when it was unusable.

    ``raw`` is the knob's value; ``None`` reads it from the dev config. The
    map only reports, so an unreadable config falls back with a note rather
    than failing a read that was given ``--id``.
    """
    if raw is None:
        try:
            raw = read()
        except dev_config.DevConfigError as err:
            return default, f"{err}; using {default} for {key}"
    if raw is None:
        return default, None
    try:
        whole = isinstance(raw, (int, str)) and not isinstance(raw, bool)
        bound = int(raw) if whole else 0
    except ValueError:
        bound = 0
    if bound > 0:
        return bound, None
    return default, f"{key} is {raw!r}, not a positive integer; using {default}"


def section_bound(raw: object = None) -> tuple[int, str | None]:
    """The section ``OVER`` bound in bytes, and a note when the knob failed."""
    return _bound(
        SECTION_BOUND_KEY,
        SECTION_BOUND_DEFAULT,
        raw,
        lambda: dev_config.get("planning.section_max_bytes"),
    )


def total_bound(raw: object = None) -> tuple[int, str | None]:
    """The whole-document bound in bytes, and a note when the knob failed."""
    return _bound(
        TOTAL_BOUND_KEY,
        TOTAL_BOUND_DEFAULT,
        raw,
        lambda: dev_config.get("planning.total_max_bytes"),
    )


def section_limit(heading: str, bound: int) -> int:
    """The byte limit of ``heading``: its listed one, else the knob ``bound``."""
    n = listed(heading)
    limit = None if n is None else SECTIONS[n].limit
    return bound if limit is None else limit


def _sized(lines: list[str]) -> list[tuple[int, int, str, int]]:
    """``(line index, depth, heading, UTF-8 bytes)`` per heading.

    A section runs to the next heading of its depth or shallower, so a
    parent's size includes its subsections.
    """
    heads = list(read_result.iter_headings(lines))
    out = []
    for n, (i, depth, text) in enumerate(heads):
        end = next((j for j, d, _ in heads[n + 1 :] if d <= depth), len(lines))
        size = sum(len(line.encode("utf-8")) + 1 for line in lines[i:end])
        out.append((i, depth, text, size))
    return out


def sized_headings(lines: list[str], bound: int) -> list[str]:
    """The heading map, each line with its section's UTF-8 size in bytes.

    A size past the heading's own limit (:func:`section_limit`: the listed
    one, else ``bound``) is marked ``OVER <limit>``.
    """
    out = []
    for i, depth, text, size in _sized(lines):
        limit = section_limit(text, bound)
        mark = f" OVER {limit}" if size > limit else ""
        out.append(f"{i + 1}:{'  ' * (depth - 1)}{text} | {size} B{mark}")
    return out


def byte_figures(content: str) -> tuple[int, int, list[tuple[str, int, int]]]:
    """``(total, total limit, [(heading, bytes, limit)])`` for the start-up report.

    The sections are the top-level ones, each against its own limit; the
    limits are this tool's, so a report prints no size constant of its own.
    """
    lines = content.splitlines()
    bound, _ = section_bound()
    total_cap, _ = total_bound()
    sized = _sized(lines)
    top = min((depth for _, depth, _, _ in sized), default=0)
    rows = [
        (text, size, section_limit(text, bound))
        for _, depth, text, size in sized
        if depth == top
    ]
    return len(content.encode("utf-8")), total_cap, rows


ROLES = ("all", "plan", "task", "chore", "board")
ENTRY_MAX_BYTES = 600
_ROLE_LIST = rf"(?:{'|'.join(ROLES)})(?:, ?(?:{'|'.join(ROLES)}))*"
_ENTRY = re.compile(
    rf"^[*-] For: (?P<roles>{_ROLE_LIST})\. "
    r"Since: (?P<since>\d{4}-\d{2}-\d{2})\. "
    r"Until merged: (?P<until>unfiled|\d+(?:, ?\d+)*)\. "
    r"(?P<text>\S.*)$"
)


class Ruling(NamedTuple):
    """One parsed entry of the Provisional rulings section."""

    roles: tuple[str, ...]
    since: str
    until: tuple[str, ...]
    line: str


def rulings_body(content: str) -> list[tuple[int, str]]:
    """``(line number, line)`` of the rulings section's body; empty with none."""
    lines = content.splitlines()
    heads = list(read_result.iter_headings(lines))
    for k, (i, depth, text) in enumerate(heads):
        if text.strip() != RULINGS:
            continue
        end = next((j for j, d, _ in heads[k + 1 :] if d <= depth), len(lines))
        return [(n + 1, lines[n]) for n in range(i + 1, end)]
    return []


def rulings_changed(before: str, after: str) -> bool:
    """Whether the section's text differs, line numbers (which shift) aside."""
    return [line for _, line in rulings_body(before)] != [
        line for _, line in rulings_body(after)
    ]


def check_rulings(before: str, after: str) -> None:
    """Refuse a write that leaves a changed rulings section malformed."""
    if not rulings_changed(before, after):
        return
    _, bad = parse_rulings(after)
    if bad:
        raise PlanningDocError(
            f"nothing was written: the {RULINGS!r} section is malformed: "
            + "; ".join(bad)
        )


def _split(field: str) -> tuple[str, ...]:
    return tuple(part.strip() for part in field.split(","))


def parse_rulings(content: str) -> tuple[list[Ruling], list[str]]:
    """``(entries, problems)`` for the Provisional rulings section.

    A problem names its line: a non-blank line that is no entry, a role outside
    the five, a field out of order, or an entry past :data:`ENTRY_MAX_BYTES`.
    """
    entries, problems = [], []
    for n, line in rulings_body(content):
        if not line.strip():
            continue
        m = _ENTRY.match(line)
        if not m:
            problems.append(
                f"line {n}: not an entry (`* For: <roles>. Since: <date>. "
                f"Until merged: <numbers|unfiled>. <text>`, roles from "
                f"{', '.join(ROLES)})"
            )
            continue
        size = len(line.encode("utf-8"))
        if size > ENTRY_MAX_BYTES:
            problems.append(
                f"line {n}: {size} B, over the {ENTRY_MAX_BYTES} B entry bound"
            )
            continue
        entries.append(Ruling(_split(m["roles"]), m["since"], _split(m["until"]), line))
    return entries, problems


def select_rulings(
    entries: list[Ruling], role: str | None, since: str | None
) -> list[Ruling]:
    """Entries binding ``role`` (or all) and made on or after ``since``."""
    return [
        e
        for e in entries
        if (role is None or role in e.roles or "all" in e.roles)
        and (since is None or e.since >= since)
    ]


def run_rulings(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(
        prog="planning_doc.py rulings",
        description="Read the Provisional rulings entries; ends with a count line.",
    )
    parser.add_argument("--id", default=None, help="document id")
    parser.add_argument("--for", dest="role", choices=ROLES, default=None)
    parser.add_argument("--since", default=None, metavar="YYYY-MM-DD")
    parser.add_argument(
        "--numbers",
        action="store_true",
        help="print one line: the task numbers the entries wait on",
    )
    args = parser.parse_args(argv)
    if args.since is not None and not re.fullmatch(r"\d{4}-\d{2}-\d{2}", args.since):
        parser.error("--since takes a date, YYYY-MM-DD")
    doc_id = args.id or planning_doc_id()
    api_key = linear_api.env_var("DROPSET_LINEAR_API_KEY", error=PlanningDocError)
    _, content = fetch(api_key, doc_id)
    entries, problems = parse_rulings(content)
    for problem in problems:
        print(f"the {RULINGS} section is malformed, {problem}", file=sys.stderr)
    shown = select_rulings(entries, args.role, args.since)
    if args.numbers:
        nums = sorted({n for e in shown for n in e.until if n != "unfiled"}, key=int)
        print(", ".join(nums))
    else:
        for e in shown:
            print(e.line)
    print(f"shown {len(shown)} of {len(entries)}")
    return 1 if problems else 0


def limit_check(
    content: str, written: list[str], stored: str
) -> tuple[list[str], list[str]]:
    """``(refusals, warnings)`` for a composed document against its stored one.

    Only a hard section the write touched is held to its limit (named in
    ``written``, or its size changed, as a subsection write does), so a write
    to another section is never wedged by one already over. Until the *stored*
    document has the rulings section, the direction's overage is a warning,
    not a refusal (the holdover before its binding-words triage).
    """
    if content == stored:
        return [], []
    before = {text: size for _, _, text, size in _sized(stored.splitlines())}
    sized = _sized(content.splitlines())
    has_rulings = RULINGS in before
    names = {listed(h) for h in written}
    refusals, warnings = [], []
    for _, _, text, size in sized:
        n = listed(text)
        if n is None or not SECTIONS[n].hard:
            continue
        if n not in names and before.get(text) == size:
            continue
        limit = SECTIONS[n].limit
        if size <= limit:
            continue
        line = f"{text!r} is {size:,} B, over its {limit:,} B limit"
        if SECTIONS[n].title == DIRECTION and not has_rulings:
            warnings.append(f"{line} (a warning until the document has {RULINGS!r})")
        else:
            refusals.append(line)
    if rulings_changed(stored, content):
        _, bad = parse_rulings(content)
        refusals += [f"{RULINGS!r} {problem}" for problem in bad]
    return refusals, warnings


def run(argv: list[str]) -> int:
    if argv[1:2] == ["replace-sections"]:
        return run_replace(argv[2:])
    if argv[1:2] == ["patch"]:
        return run_patch(argv[2:])
    if argv[1:2] == ["append-under"]:
        return run_append_under(argv[2:])
    if argv[1:2] == ["stamps"]:
        return run_stamps(argv[2:])
    if argv[1:2] == ["rulings"]:
        return run_rulings(argv[2:])
    parser = argparse.ArgumentParser(
        prog="planning_doc.py",
        description="Read named sections of the Planning document, not all of it.",
        epilog="The write modes: planning_doc.py replace-sections --help, "
        "planning_doc.py patch --help, planning_doc.py append-under --help; "
        "the stamps verdict: planning_doc.py stamps; the provisional rulings: "
        "planning_doc.py rulings --help",
    )
    parser.add_argument(
        "--id",
        default=None,
        help="document id (default: dev config linear.planning_doc_id)",
    )
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument(
        "--headings", action="store_true", help="the heading map — start here"
    )
    mode.add_argument("--section", default=None, metavar="RE", help="one section")
    mode.add_argument(
        "--sections",
        default=None,
        metavar="RE",
        help="every matching section, in document order",
    )
    mode.add_argument("--grep", default=None, metavar="RE", help="matching lines")
    mode.add_argument(
        "--out",
        default=None,
        metavar="FILE",
        help="spill the whole content to FILE and print only a heading map",
    )
    parser.add_argument(
        "--context", type=int, default=0, help="context lines for --grep"
    )
    parser.add_argument(
        "--within",
        default=None,
        metavar="RE",
        help="scope --grep to the sections whose heading matches RE",
    )
    parser.add_argument(
        "--window",
        type=int,
        default=None,
        metavar="CHARS",
        help=f"clip each --grep line to CHARS around each match "
        f"(default {GREP_WINDOW})",
    )
    parser.add_argument(
        "--full-line",
        action="store_true",
        help="print each --grep line whole",
    )
    args = parser.parse_args(argv[1:])
    if args.within is not None and args.grep is None:
        parser.error("--within scopes --grep and takes no other mode")
    if (args.window is not None or args.full_line) and args.grep is None:
        parser.error("--window / --full-line shape --grep and take no other mode")
    if args.window is not None and args.full_line:
        parser.error("--window and --full-line are exclusive")
    if args.window is not None and args.window <= 0:
        parser.error("--window takes a positive character count")

    doc_id = args.id or planning_doc_id()
    api_key = linear_api.env_var("DROPSET_LINEAR_API_KEY", error=PlanningDocError)
    title, content = fetch(api_key, doc_id)
    lines = content.splitlines()

    # `is not None`, matching its siblings below. Dispatching on truthiness sent
    # `--out ''` down the chain to the terminal `grep` branch with
    # `args.grep is None`, producing a traceback instead of the one clean stderr
    # line this tool's exception class promises.
    if args.out is not None:
        try:
            handle = os.open(args.out, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(handle, "w", encoding="utf-8") as fh:
                # `O_CREAT`'s mode applies only when the file is CREATED, so a
                # re-spill over an existing world-readable file left its mode
                # untouched — and `--out <scratch>/planning.md` is exactly
                # the re-run-to-the-same-path shape this tool recommends, so the
                # owner-only guarantee held precisely in the case that does not
                # recur. `fchmod` makes it unconditional.
                os.fchmod(handle, 0o600)
                fh.write(content)
        except OSError as exc:
            raise PlanningDocError(f"cannot write {args.out}: {exc}") from exc
        out = read_result.headings(lines)
        summary = (
            f"{title} | spilled {len(content)} char(s) to {args.out}; "
            f"{len(out)} heading(s) — slice it with read_result.py"
        )
    elif args.headings:
        bound, note = section_bound()
        if note:
            print(f"planning-doc | {note}", file=sys.stderr)
        out = sized_headings(lines, bound)
        over = sum(bool(re.search(r" OVER \d+$", line)) for line in out)
        total = len(content.encode("utf-8"))
        total_cap, total_note = total_bound()
        if total_note:
            print(f"planning-doc | {total_note}", file=sys.stderr)
        mark = f" OVER {total_cap}" if total > total_cap else ""
        summary = (
            f"{title} | {len(out)} heading(s) of {len(lines)} line(s), "
            f"{total} B{mark}; {over} section(s) over their limit "
            f"(the knob's {bound} B unless listed)"
        )
    elif args.section is not None:
        block, start = read_result.section(lines, args.section)
        out = block
        summary = f"{title} | section at line {start}, {len(block)} line(s)"
    elif args.sections is not None:
        block, count = read_result.sections(lines, args.sections)
        out = block
        summary = f"{title} | {count} section(s), {len(block)} line(s)"
    elif args.within is not None:
        # A plan agent wanting a prior handoff needs only the lines naming its
        # own issue out of the handoff notes, which grow without bound: a whole
        # three-section `--sections` read including them measured 69-89KB and
        # was spilled each time. Line numbers are relative to the concatenated
        # block, and a `--context` window can run across a section seam.
        block, count = read_result.sections(lines, args.within)
        out = read_result.grep(block, args.grep, args.context)
        summary = (
            f"{title} | {len(out)} matching line(s) of {len(block)} "
            f"in {count} section(s); line numbers are block-relative"
        )
    else:
        out = read_result.grep(lines, args.grep, args.context)
        summary = f"{title} | {len(out)} matching line(s) of {len(lines)}"

    if args.grep is not None and not args.full_line:
        out, clipped = clip_grep(out, args.grep, args.window or GREP_WINDOW)
        if clipped:
            summary += f"; {clipped} long line(s) clipped (--full-line for whole)"

    print(f"planning-doc | {summary}", file=sys.stderr)
    for line in out:
        print(line)
    return 0


def main() -> int:
    try:
        return run(sys.argv)
    except (
        PlanningDocError,
        read_result.ReadResultError,
        linear_patch.LinearPatchError,
    ) as exc:
        print(f"planning-doc: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
