#!/usr/bin/env python3
# cspell:word lineterm
# cspell:word tofile
"""Slice-reader over a persisted tool-result file — read a huge payload in *this*
process and emit only the part that answers the question.

When a tool result overflows the harness's inline cap it is spilled to a JSON
file under the session's ``tool-results/`` directory and only a 2KB preview
reaches the transcript. The payload is then stuck: ``Read`` on the file pulls the
whole thing into context, which is exactly what the spill avoided, so sessions
have twice now written a throwaway scratchpad script to grep it instead — a
>49KB Linear issue body mined with hand-rolled slices, then a 67.0k-character
inbox document mined the same way. This is that script, committed once, so the
shape reduces to a single allow-rule instead of being re-authored per session.

The envelope is unwrapped for you: a persisted file holds a JSON array of
``{"type": "text", "text": ...}`` blocks, and for an MCP result that inner text
is itself JSON. ``--field`` walks into it, so a Linear issue body is
``--field description`` rather than a hand-written ``json.loads`` chain.

Usage::

    # What sections does this 40-part issue have, and where?
    python3 .claude/tools/read_result.py <file> --field description --headings

    # Just one section, by heading pattern
    python3 .claude/tools/read_result.py <file> --field description \\
        --section 'Part 24'

    # Narrow searches and explicit line ranges
    python3 .claude/tools/read_result.py <file> --grep 'PAGE_SIZE' --context 2
    python3 .claude/tools/read_result.py <file> --slice 120:180
    python3 .claude/tools/read_result.py <log> --tail 5
    python3 .claude/tools/read_result.py <probe> --head 20

    # What changed between two fetches of the same object?
    python3 .claude/tools/read_result.py <new> --field description --diff <old>

    # One scalar, no mode needed — the commonest thing this is wanted for
    python3 .claude/tools/read_result.py <file> --field status

    # Buy a long spec ONCE: write it to disk, get back only a heading map
    python3 .claude/tools/read_result.py <file> --field description \\
        --spill <scratchpad>/spec.md
    # ...then every later consultation addresses the spill, not the source
    python3 .claude/tools/read_result.py <scratchpad>/spec.md --section 'Part 7'

``--field`` alone prints a field of at most ``FIELD_PRINT_MAX_LINES`` lines.
That case — reading one scalar back out of a spilled MCP echo, an issue's
``status`` after a state-only write — used to error with "pick a mode" and had
to be spelled ``--field status --slice 1:1``.

**On a longer field it prints the HEAD and says how much it withheld**, because
``--field`` on a long field is a whole-read wearing a slicing tool's clothes and
does not look like one at the call site: the three largest results of one
session were the same issue body, read three times through this flag (~14.8k).
The summary line names the narrower flags, so the next call is a slice.

Every mode prints to stdout and a one-line summary to stderr. Prefer the
narrowest mode that answers the question — ``--headings`` to navigate,
``--section`` or ``--slice`` to read, ``--grep`` to locate, and ``--count`` when
the question is merely *how many* (per
``docs/conventions/context-economy-reading.md``: match the search shape to the
question type). Standard library
only. A Python skill-tool under ``.claude/tools/`` — deliberately **not** a Cargo
workspace member (see ``CLAUDE.md`` → "Skill tooling"). Tests live in
``tests/test_read_result.py``, run via ``make tools-tests``.
"""

from __future__ import annotations

import argparse
import difflib
import json
import re
import sys
from pathlib import Path

# ATX markdown headings only. A persisted payload is machine-written, so the
# setext form (an underline of ``=`` or ``-``) shows up mostly as an artifact of
# a body whose paragraph abuts a rule — which is a bug to find, not a heading to
# navigate by, so treating it as prose here is deliberate.
HEADING_RE = re.compile(r"^(#{1,6})\s+(.*)$")

# A fenced code block, opening or closing. Tracking fences is not optional here:
# these payloads are Linear issue bodies full of ```sh / ```json blocks whose
# lines routinely start with `#` (a shell comment). Read as depth-1 headings,
# those end a section early — so `--section` returned a SILENTLY TRUNCATED block
# and `--headings` listed phantom entries. Caught in review.
FENCE_RE = re.compile(r"^\s*(```+|~~~+)")

# How long a field may be before ``--field`` alone refuses to print it and names
# a mode instead. Past this the modes are the point: the payload was spilled to
# disk precisely to stay out of a transcript, and dumping it whole would undo
# that. The commonest real use is one scalar — an issue's ``status`` after a
# state-only write — which is why passing ``--field`` by itself works at all.
FIELD_PRINT_MAX_LINES = 20

# How many headings a ``--spill`` prints as its navigation map. A spill exists to
# keep a payload OUT of the transcript, so what it prints in exchange has to be
# bounded too — a 200-heading body would otherwise trade a whole-read for a
# heading dump, which is the same failure wearing a different flag. Past this the
# total is stated and the map truncated, which is still enough to pick a
# ``--section`` pattern.
SPILL_HEADING_MAX = 40


class ReadResultError(Exception):
    """A user-facing failure: surfaced to stderr, exits non-zero."""


def unwrap(raw: str) -> str:
    """The text payload of a persisted tool-result file.

    Accepts the harness's block-array envelope, a bare JSON string, or plain
    text — so the tool is equally usable on a spilled result and on any other
    oversized file. Unparseable input is returned verbatim rather than raising:
    a truncated spill is still worth grepping.
    """
    try:
        doc = json.loads(raw)
    except (json.JSONDecodeError, ValueError):
        return raw

    if isinstance(doc, str):
        return doc
    if isinstance(doc, list):
        texts = [
            block["text"]
            for block in doc
            if isinstance(block, dict) and isinstance(block.get("text"), str)
        ]
        if texts:
            # Announce a dropped block rather than silently returning a subset:
            # an image block or a null `text` beside real text would otherwise
            # make a partial payload read as the whole one, which is the same
            # silent-truncation failure this tool exists to avoid.
            dropped = len(doc) - len(texts)
            if dropped:
                print(
                    f"read-result | NOTE: {dropped} non-text block(s) in the "
                    "envelope were not part of this payload",
                    file=sys.stderr,
                )
            return "\n".join(texts)
    return raw


def _first_container(
    decoder: json.JSONDecoder, text: str, path: str
) -> tuple[object, int, int] | None:
    """The first JSON object or array in ``text``: ``(node, start, end)``.

    Each ``{`` / ``[`` is tried in order, so a bracket in prose (`[exited with
    code 1]`, `{placeholder}`) that does not decode is passed over.

    A candidate that fails past its first character (`[2026-12-10 10:00]`,
    `[1/3]`, or JSON cut off at a spill cap) is skipped WHOLE: the scan resumes
    where it failed, and from then on takes only a candidate that starts a line.
    Walking into a broken payload's nested records would return an inner
    object's field as if it were the payload's (and re-decode the blob once per
    bracket). Truncated JSON fails at the end of the text, so nothing follows it
    and it raises.
    """
    i = 0
    broken: json.JSONDecodeError | None = None
    while True:
        starts = [p for p in (text.find("{", i), text.find("[", i)) if p >= 0]
        if not starts:
            break
        i = min(starts)
        at_line_start = i == 0 or text[i - 1] == "\n"
        if broken is not None and not at_line_start:
            i += 1
            continue
        try:
            node, end = decoder.raw_decode(text, i)
        except json.JSONDecodeError as e:
            # The first non-blank character after the bracket: prose fails here.
            first = len(text) - len(text[i + 1 :].lstrip())
            if e.pos > first:
                broken = e
                i = max(e.pos, i + 1)
            else:
                i += 1
            continue
        except ValueError:
            i += 1
            continue
        if isinstance(node, (dict, list)):
            return node, i, end
        i += 1
    if broken is not None:
        raise ReadResultError(
            f"--field {path} needs a JSON payload, but the JSON is truncated or "
            f"malformed: {broken.msg} at char {broken.pos}; read it with "
            "--grep <RE> (or --slice A:B) instead"
        ) from broken
    return None


def extract_field(text: str, path: str) -> str:
    """Walk a dotted ``path`` into ``text`` parsed as JSON.

    A list index is written as a bare integer (``attachments.0.url``). The value
    is returned as-is when it is a string and re-serialized when it is not, so
    ``--field labels`` prints readable JSON instead of a Python ``repr``.

    Only the LEADING JSON value is parsed; text after it is ignored, with a note
    on stderr. Some payloads append prose to their JSON (a tool's trailing
    advisory, a second block), and a strict ``json.loads`` rejected the whole
    file as "Extra data" — a refused call for a field that was right there.

    LEADING text is skipped too: when the text does not open with a JSON object
    or array, the first ``{`` / ``[`` that starts one is used, with a note on
    stderr. A tool that prints a status line before its JSON (mixed text plus
    JSON) refused ``--field`` outright, so the session spent a call on it.
    """
    stripped = text.lstrip()
    decoder = json.JSONDecoder()
    node: object = None
    end = 0
    leading = 0
    try:
        node, end = decoder.raw_decode(stripped)
        opened = True
    except (json.JSONDecodeError, ValueError):
        opened = False
    if not opened or (
        # Prose that merely opens with a JSON token (`1. First item`, `true
        # story`) is not a JSON payload: look for one further in.
        not isinstance(node, (dict, list)) and stripped[end:].strip()
    ):
        found = _first_container(decoder, stripped, path)
        if found is None:
            raise ReadResultError(
                f"--field {path} needs a JSON payload, but the text is not JSON "
                "and holds no JSON object or array; read it with --grep <RE> "
                "(or --slice A:B) instead"
            )
        node, leading, end = found
    if leading:
        print(
            f"read-result | NOTE: skipped {leading} char(s) of leading text "
            "before the JSON value",
            file=sys.stderr,
        )
    trailing = stripped[end:].strip()
    if trailing:
        print(
            f"read-result | NOTE: ignored {len(trailing)} char(s) of trailing text "
            "after the JSON value",
            file=sys.stderr,
        )

    for part in path.split("."):
        if isinstance(node, list):
            try:
                node = node[int(part)]
            except (ValueError, IndexError) as e:
                raise ReadResultError(
                    f"--field {path}: {part!r} is not a valid index into a "
                    f"{len(node)}-element list"
                ) from e
        elif isinstance(node, dict):
            if part not in node:
                available = ", ".join(sorted(node)[:12]) or "(none)"
                raise ReadResultError(
                    f"--field {path}: no key {part!r}; available: {available}"
                )
            node = node[part]
        else:
            raise ReadResultError(
                f"--field {path}: cannot descend into {type(node).__name__} at {part!r}"
            )

    return node if isinstance(node, str) else json.dumps(node, indent=2)


def iter_headings(lines: list[str]):
    """Yield ``(index, depth, text)`` for each ATX heading outside a code fence.

    One scanner, used by both :func:`headings` and :func:`section`, so the two
    cannot disagree about what counts as a heading.
    """
    in_fence = False
    for i, line in enumerate(lines):
        if FENCE_RE.match(line):
            in_fence = not in_fence
            continue
        if in_fence:
            continue
        m = HEADING_RE.match(line)
        if m:
            yield i, len(m.group(1)), m.group(2).strip()
    if in_fence:
        # An unclosed fence swallows every heading after it, so `--headings`
        # would return a short list that reads as complete and `--section` would
        # report "no heading matches" for a heading that is really there. Say so:
        # a truncated spill is a documented input to this tool (see `unwrap`), so
        # this is reachable, and silent truncation is the failure it exists to
        # prevent.
        print(
            "read-result | WARNING: unclosed code fence — headings after it were "
            "not scanned; the payload may be truncated",
            file=sys.stderr,
        )


def headings(lines: list[str], max_depth: int | None = None) -> list[str]:
    """Every ATX heading as ``<line>:<indent><text>``, indented by depth.

    This is the navigation mode: it turns a 40-part body into a table of
    contents a few hundred bytes wide, which is what makes the follow-up
    ``--section`` read narrow instead of speculative.

    ``max_depth`` keeps only headings at that hash count or shallower. The map
    itself is the thing that grows without bound here: on a parked-pool body
    dump (the retired trim-lever listing was one) every item contributes its own
    internal headings (``The lever``, ``Evidence …``, ``Cost label``), so a pool
    survey that wants only the ``## ENG-#### | <title>`` identifier lines pays
    for roughly 3.6x the lines it reads — measured at 116 headings where 32 were
    wanted, and it scales linearly with a pool nothing bounds. The deep headings
    are not waste in general; they are simply consumed later and selectively,
    through ``--sections``.
    """
    return [
        f"{i + 1}:{'  ' * (depth - 1)}{text}"
        for i, depth, text in iter_headings(lines)
        if max_depth is None or depth <= max_depth
    ]


def section(lines: list[str], pattern: str) -> tuple[list[str], int]:
    """The heading block whose heading matches ``pattern``, and its start line.

    Runs to the next heading of the same or shallower depth, so asking for a
    part returns its sub-bullets and checklist with it. Matching is a
    case-insensitive search, which is why ``--section 'Part 24'`` is enough.
    """
    try:
        rx = re.compile(pattern, re.IGNORECASE)
    except re.error as e:
        raise ReadResultError(f"--section {pattern!r} is not a valid regex: {e}") from e

    found = [(i, d, text) for i, d, text in iter_headings(lines) if rx.search(text)]
    if not found:
        raise ReadResultError(
            f"no heading matches {pattern!r} — run --headings to see what is there"
        )
    if len(found) > 1:
        # Report rather than guess. `--section 'Part 2'` would otherwise return
        # `Part 24` if it came first, silently.
        where = ", ".join(f"line {i + 1} ({text})" for i, _, text in found)
        raise ReadResultError(
            f"{len(found)} headings match {pattern!r} ({where}) — narrow the "
            "pattern (anchor it, e.g. 'Part 2 —') so the section is unambiguous"
        )

    start, depth, _ = found[0]
    end = len(lines)
    for i, d, _ in iter_headings(lines):
        if i > start and d <= depth:
            end = i
            break
    return lines[start:end], start + 1


def sections(lines: list[str], pattern: str) -> tuple[list[str], int]:
    """**Every** heading block whose heading matches ``pattern``, concatenated.

    The deliberate counterpart to ``section``, which refuses an ambiguous
    pattern so `--section 'Part 2'` cannot silently return `Part 24`. That
    refusal is right for a single-section read and stops applying at exactly
    the scale where slicing matters most: a fold needs the same two sections
    out of every lever in a dump, which is N matches by construction, so
    `--section` rejects it (`4 headings match … narrow the pattern`) and the
    compliant-looking move becomes reading the whole file.

    Measured: one pass wrote all 41 parked bodies to a file correctly and then
    spent ~8.5k across 7 `--slice` calls to fold 12 of them, because
    "the lever plus the edit for these 12 identifiers" was not expressible in
    one call. Asking for multiple matches explicitly is what makes it one.

    Blocks are emitted in file order, each running to the next heading of the
    same or shallower depth — the same bound ``section`` uses.

    **A nested match is not emitted twice.** A parent block runs to the next
    heading of its own depth, so it already contains its children; a child
    heading that also matches the pattern was then emitted a second time, and
    a pattern matching a word that appears at two depths duplicated everything
    between them. That is payload inflation in the one tool whose entire
    purpose is shrinking a payload, so a match falling inside an
    already-emitted block is skipped and the returned count reflects blocks
    actually emitted rather than headings matched.
    """
    try:
        rx = re.compile(pattern, re.IGNORECASE)
    except re.error as e:
        raise ReadResultError(
            f"--sections {pattern!r} is not a valid regex: {e}"
        ) from e

    heads = list(iter_headings(lines))
    found = [(i, d, text) for i, d, text in heads if rx.search(text)]
    if not found:
        raise ReadResultError(
            f"no heading matches {pattern!r} — run --headings to see what is there"
        )

    out: list[str] = []
    emitted = 0
    covered_to = -1
    for start, depth, _ in found:
        if start < covered_to:
            # Already inside a block emitted above — a nested heading whose
            # parent also matched. Emitting it again would duplicate every line
            # between the two.
            continue
        end = len(lines)
        for i, d, _ in heads:
            if i > start and d <= depth:
                end = i
                break
        out.extend(lines[start:end])
        covered_to = end
        emitted += 1
    return out, emitted


def grep(lines: list[str], pattern: str, context: int) -> list[str]:
    """Matching lines as ``<line>:<text>``, with ``--`` between context runs.

    ``context`` defaults to 0 on purpose: a persisted payload is exactly the
    place where a wide context window buys the file twice over, which is the
    density rule in ``context-economy-reading.md``.
    """
    try:
        rx = re.compile(pattern)
    except re.error as e:
        raise ReadResultError(f"--grep {pattern!r} is not a valid regex: {e}") from e

    keep: set[int] = set()
    hits = 0
    for i, line in enumerate(lines):
        if rx.search(line):
            hits += 1
            lo = max(0, i - context)
            hi = min(len(lines), i + context + 1)
            keep.update(range(lo, hi))

    if not hits:
        return []

    out: list[str] = []
    previous = None
    for i in sorted(keep):
        if previous is not None and i != previous + 1:
            out.append("--")
        out.append(f"{i + 1}:{lines[i]}")
        previous = i
    return out


def parse_slice(spec: str, total: int) -> tuple[int, int]:
    """``START:END`` as a 1-indexed inclusive range clamped to the payload.

    Either side may be empty (``:40``, ``400:``). Clamping rather than raising
    means a range aimed past the end still returns the tail.
    """
    if ":" not in spec:
        raise ReadResultError(f"--slice {spec!r} must look like START:END")
    lo_s, hi_s = spec.split(":", 1)
    try:
        lo = int(lo_s) if lo_s.strip() else 1
        hi = int(hi_s) if hi_s.strip() else total
    except ValueError as e:
        raise ReadResultError(f"--slice {spec!r} needs integer bounds: {e}") from e
    # Negative bounds are refused rather than clamped: `1:-1` most likely means
    # "all but the last line" (a Python habit) and clamping it to an empty range
    # reported "start is past end", which is not what went wrong.
    if lo < 0 or hi < 0:
        raise ReadResultError(
            f"--slice {spec!r} has a negative bound; use 1-indexed line numbers "
            "(an open side is allowed: ':40', '400:')"
        )
    lo = max(1, lo)
    hi = min(total, hi)
    if lo > hi:
        raise ReadResultError(f"--slice {spec!r} is empty (start is past end)")
    return lo, hi


def diff(old: list[str], new: list[str], context: int, old_name: str) -> list[str]:
    """A unified diff of two payloads.

    The mode that answers "what changed since I last read this" — the case that
    prompted this tool, where a peer session reports an object was amended and
    re-reading it whole would cost the same as the first read.
    """
    return list(
        difflib.unified_diff(
            old, new, fromfile=old_name, tofile="(this file)", n=context, lineterm=""
        )
    )


def payload(path: Path, field: str | None) -> str:
    try:
        raw = path.read_text(encoding="utf-8")
    except OSError as e:
        raise ReadResultError(f"cannot read {path}: {e}") from e
    text = unwrap(raw)
    return extract_field(text, field) if field else text


def spill(text: str, dest: Path) -> tuple[bool, str]:
    """Write ``text`` to ``dest`` once; report whether it was actually written.

    Idempotent by content, which is the whole point rather than a nicety: a
    session consults one long spec many times, and the rule this serves is that
    the payload is bought **once**. Re-running the same spill therefore must not
    rewrite the file or re-echo the body — it reports ``unchanged`` and the
    caller carries on slicing. Returns ``(written, note)``.
    """
    try:
        if dest.exists() and dest.read_text(encoding="utf-8") == text:
            return False, "unchanged"
    except (OSError, UnicodeDecodeError):
        # An unreadable existing file is no reason to refuse the write — the
        # write below surfaces any real permission problem with a better message
        # than a read failure would.
        #
        # `UnicodeDecodeError` is caught explicitly because it is a subclass of
        # `ValueError`, not of `OSError`: an existing file holding invalid UTF-8
        # would otherwise escape uncaught and produce a traceback, which is the
        # exact opposite of the fall-through-and-overwrite this comment claims.
        pass
    try:
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(text, encoding="utf-8")
    except OSError as e:
        raise ReadResultError(f"cannot write {dest}: {e}") from e
    return True, "written"


def run(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(
        prog="read_result.py",
        description="Emit a slice of a persisted tool-result file.",
    )
    parser.add_argument("path", help="the persisted tool-result (or any text) file")
    parser.add_argument(
        "--field",
        default=None,
        metavar="DOTTED",
        help="dotted path into the payload parsed as JSON (e.g. description). "
        "Only the leading JSON value is parsed; trailing text after it is "
        f"ignored. May be passed alone to print a field of at most "
        f"{FIELD_PRINT_MAX_LINES} lines",
    )
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument(
        "--headings",
        action="store_true",
        help="list markdown headings with line numbers",
    )
    mode.add_argument(
        "--section",
        default=None,
        metavar="RE",
        help="one heading block. RE matches the heading TEXT with the leading "
        "hashes already stripped, case-insensitively and unanchored — so a "
        "'^#+ ' prefix can never match, and a bare word matches inside longer "
        "headings. Anchor with ^...$ when you mean the whole heading.",
    )
    mode.add_argument(
        "--sections",
        default=None,
        metavar="RE",
        help="EVERY matching heading block, in file order — the deliberate "
        "multi-match form, for when N matches is the point (a fold wanting "
        "the same two sections out of every lever) rather than an ambiguity. "
        "Same matching contract as --section: hash-stripped heading text, "
        "IGNORECASE, unanchored; anchor with ^...$ to avoid matching a word "
        "inside a title.",
    )
    mode.add_argument("--grep", default=None, metavar="RE", help="matching lines")
    parser.add_argument(
        "--max-depth",
        type=int,
        default=None,
        metavar="N",
        help="with --headings, keep only headings N hashes deep or shallower. "
        "`--headings --max-depth 2` over a dump with one `## <id> | <title>` "
        "section per item, whose own headings sit below it, returns just the "
        "identifier lines (plus any shallower title)",
    )
    mode.add_argument(
        "--slice", default=None, metavar="A:B", help="inclusive line range"
    )
    mode.add_argument(
        "--tail",
        type=int,
        default=None,
        metavar="N",
        help="the last N lines, numbered — a background log's verdict line",
    )
    mode.add_argument(
        "--head",
        type=int,
        default=None,
        metavar="N",
        help="the first N lines, numbered — a probe's shape before its bulk",
    )
    mode.add_argument(
        "--diff", default=None, metavar="FILE", help="unified diff against FILE"
    )
    mode.add_argument(
        "--count",
        action="store_true",
        help="print size only — lines, characters, headings",
    )
    mode.add_argument(
        "--spill",
        default=None,
        metavar="FILE",
        help="write the payload to FILE once and print only a heading map, so "
        "every later consultation slices the file instead of re-buying the "
        "field. Idempotent by content",
    )
    parser.add_argument(
        "--context",
        type=int,
        default=0,
        help="context lines for --grep (default 0) and --diff (default 3)",
    )
    args = parser.parse_args(argv[1:])

    if args.max_depth is not None:
        # Refused rather than ignored. A flag that silently does nothing on the
        # wrong mode teaches that it was applied, which on a narrowing flag means
        # believing a result is smaller than it is.
        if not args.headings:
            parser.error("--max-depth applies to --headings")
        if args.max_depth < 1:
            parser.error("--max-depth must be at least 1")

    text = payload(Path(args.path), args.field)
    lines = text.splitlines()
    summary: str

    if args.count:
        out = [
            f"{len(lines)} line(s)",
            f"{len(text)} character(s)",
            f"{len(headings(lines))} heading(s)",
        ]
        summary = "count"
    elif args.headings:
        out = headings(lines, args.max_depth)
        summary = f"{len(out)} heading(s) of {len(lines)} line(s)"
        if args.max_depth is not None:
            # Name the filter in the summary. A depth-filtered map looks exactly
            # like a complete one, so a reader who did not write the call has no
            # way to tell a shallow document from a deep document read shallowly.
            deeper = len(headings(lines)) - len(out)
            summary += f", depth <= {args.max_depth} ({deeper} deeper hidden)"
    elif args.section is not None:
        block, start = section(lines, args.section)
        out = block
        summary = f"section at line {start}, {len(block)} line(s)"
    elif args.sections is not None:
        block, count = sections(lines, args.sections)
        out = block
        summary = f"{count} section(s), {len(block)} line(s) of {len(lines)}"
    elif args.grep is not None:
        out = grep(lines, args.grep, max(0, args.context))
        shown = sum(1 for line in out if line != "--")
        summary = f"{shown} line(s) of {len(lines)}"
    elif args.slice is not None:
        lo, hi = parse_slice(args.slice, len(lines))
        out = [f"{i}:{lines[i - 1]}" for i in range(lo, hi + 1)]
        summary = f"lines {lo}-{hi} of {len(lines)}"
    elif args.tail is not None:
        if args.tail < 1:
            parser.error("--tail must be at least 1")
        lo = max(1, len(lines) - args.tail + 1)
        out = [f"{i}:{lines[i - 1]}" for i in range(lo, len(lines) + 1)]
        summary = f"last {len(out)} of {len(lines)} line(s)"
    elif args.head is not None:
        if args.head < 1:
            parser.error("--head must be at least 1")
        hi = min(len(lines), args.head)
        out = [f"{i}:{lines[i - 1]}" for i in range(1, hi + 1)]
        summary = f"first {len(out)} of {len(lines)} line(s)"
    elif args.spill is not None:
        dest = Path(args.spill)
        _, note = spill(text, dest)
        # Print the heading MAP, never the payload. The spill's entire purpose is
        # to keep the body out of the transcript, so echoing it here would undo
        # the call in the one place most likely to look correct — and the map is
        # what makes the NEXT call a `--section` rather than another `--field`.
        found = headings(lines)
        out = found[:SPILL_HEADING_MAX]
        elided = len(found) - len(out)
        summary = (
            f"spilled to {dest} ({note}), {len(lines)} line(s), "
            f"{len(text)} character(s), {len(found)} heading(s)"
        )
        if elided:
            summary += f", {elided} not listed"
        # Name the follow-up form explicitly. The failure this flag exists to fix
        # was a session re-reading one body three times through `--field`, so the
        # summary has to say plainly where to go next.
        if found:
            summary += (
                f". Slice it with: read_result.py {dest} --section <RE> "
                f"(or --headings, --slice) — do NOT re-run --field on the source"
            )
        else:
            summary += (
                f". No headings, so navigate with: read_result.py {dest} "
                f"--grep <RE> or --slice A:B — do NOT re-run --field on the source"
            )
    elif args.diff is not None:
        # --diff is the one mode where zero context is unhelpful: a bare changed
        # line gives no anchor for where in the body it landed.
        n = args.context if args.context else 3
        old = payload(Path(args.diff), args.field).splitlines()
        out = diff(old, lines, n, args.diff)
        summary = f"{len(out)} diff line(s)" if out else "identical"
    elif args.field:
        if len(lines) > FIELD_PRINT_MAX_LINES:
            # Print the HEAD and say what was withheld, rather than either
            # dumping the field or refusing outright. `--field` on a long field
            # is a whole-read wearing a slicing tool's clothes, and it does not
            # look like one at the call site: the three largest results of one
            # session were the same issue body read three times (~14.8k) through
            # this flag. A head plus an explicit withheld count orients the
            # reader in a bounded number of lines and names the narrower flag to
            # reach for next.
            withheld = len(lines) - FIELD_PRINT_MAX_LINES
            out = lines[:FIELD_PRINT_MAX_LINES]
            summary = (
                f"field {args.field}, HEAD {FIELD_PRINT_MAX_LINES} of "
                f"{len(lines)} line(s) — {withheld} withheld. --field is NOT a "
                f"slice: narrow with --headings, --section, --grep, --slice or "
                f"--count"
            )
        else:
            out = lines
            summary = f"field {args.field}, {len(lines)} line(s)"
    else:
        raise ReadResultError(
            "pick a mode: --headings, --section, --grep, --slice, --head, "
            "--tail, --diff, --count, or --spill. (--field may be passed alone "
            "for a short field.)"
        )

    for line in out:
        print(line)
    print(f"read-result | {summary}", file=sys.stderr)
    return 0


def main() -> int:
    try:
        return run(sys.argv)
    except ReadResultError as e:
        print(f"error: {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
