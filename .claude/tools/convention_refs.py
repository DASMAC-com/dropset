#!/usr/bin/env python3
"""convention_refs.py — report skill, doc and tool citations that no longer resolve.

``CLAUDE.md``'s own preamble requires that changing a convention updates both
its ``docs/conventions/`` file **and** any skill that references it. Nothing
checked that mechanically: ``housekeeping`` step 5 specified the check in prose
("list the headings in ``CLAUDE.md``", "grep the skills for references", "flag
dangling references"), and executing it took **eight ad-hoc greps** — a
101-line citation sweep to yield a 12-name set, a 25-line one for a 6-name set,
four heading listings, and a targeted grep to confirm one anchor by hand — for
a verdict that is one line. ~1.2k per pass, every pass.

Every input is mechanical: the anchor sets, the citation forms, the set
difference. That is exactly the ``CLAUDE.md`` → "Skill tooling" test, and the
precedent is in the same skill — steps 7a and 7b call ``allowlist.py cruft``
and ``hook_wiring.py`` rather than describing their checks in prose.

**Two behaviors the prose did not settle, both of which arose in practice:**

1. **A citation may target a BOLDED PARAGRAPH, not a heading.** Anchoring on
   headings alone reports false drift — the live instance was
   ``"Relations and state belong in the CREATING call"``, a bold lead-in rather
   than a section. So bold spans count as anchors.
1. **Citations come in more than one form** — a root path or a bare doc
   name, in one backtick (markdown), two (a docstring) or none (a Makefile
   comment), then an arrow and the quoted anchor — so the extractor needs the
   set, not one literal.

**A code citer's string joins.** A citation built by joining string literals
can fool the extractor at a seam between two literals (an anchor opening or
closing on a borrowed ``'``, reported ``seam-anchor``) or at one literal's own
closing quote (a curly open closed by a plain ``"``, reported
``mismatched-quotes``). A third join already fails safe without a check: an
*interior* join, a plain-quoted anchor split across joined single-quoted
strings, captures the join and the second literal's text along with the
anchor, which matches no heading, so it reports as ``missing-anchor`` rather
than passing.

**The pointer budget.** A citation in a file a session reads as instructions
(``POINTER_CITER_GLOBS``) is a *pointer*, and following one costs its target
extent: a heading's block, a bold lead-in's run to the next lead-in, or for a
file named with no anchor, the whole file. An extent of a bounded file over
``POINTER_BUDGET`` fails unless ``POINTER_BASELINE`` freezes its target (file
plus anchor) at a ceiling; that baseline was seeded once, is closed, and only
ratchets down (``--write``). A house-form pointer to a cold file fails too;
naming one in plain prose does not. The report closes with each entry file's
pointer count, information only. The rules: ``docs/conventions/context-economy.md``
→ "A pointer is bounded too".

Usage::

    python3 .claude/tools/convention_refs.py              # human-readable
    python3 .claude/tools/convention_refs.py --json       # machine-readable
    python3 .claude/tools/convention_refs.py --budget     # the lint hook's form
    python3 .claude/tools/convention_refs.py --over-budget  # every pointer over
    python3 .claude/tools/convention_refs.py --over-budget --target <path> --count
    python3 .claude/tools/convention_refs.py --extents <path>  # plan a cut
    python3 .claude/tools/convention_refs.py --write      # ratchet the baseline

Exit status is grep-shaped, like ``hook_wiring.py``: ``0`` when every citation
resolves and every pointer is within its bound, ``1`` otherwise, ``2`` when the
scan could not run. ``--budget`` (the ``pointer-budget`` pre-commit hook) exits
``1`` on a budget, cold-target, baseline or stale-entry failure only, never on
drift; ``--over-budget`` and ``--write`` exit ``0``.

Standard library only. A Python skill-tool under ``.claude/tools/`` —
deliberately **not** a Cargo workspace member (see ``CLAUDE.md`` → "Skill
tooling"). Tests live in ``tests/test_convention_refs.py``, run via
``make tools-tests``.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import NamedTuple

from skill_size import ENTRY_NAME, dump_baseline, is_cold, load_baseline

#: Where a citation may live. The skills are the point of the check; the
#: convention docs and `CLAUDE.md` are included because they cite each other,
#: and a dangling cross-reference between two docs is the same defect. Each
#: tool's docstring and the Makefile cite convention sections too, and a doc
#: split strands theirs just as silently: the context-economy split left a
#: dangling docstring citation and two Makefile comments behind a green run.
#: A skill's side files, the shell setup, the crate manifests and the AWS
#: runbook cite sections the same way, so a section rename strands their
#: citations as silently. Each glob names a text file family: the shell entries
#: are named, so a stray binary or dotfile there is never read as a citer.
CITER_GLOBS = (
    "CLAUDE.md",
    ".claude/skills/*/SKILL.md",
    ".claude/skills/*/**/*.md",
    ".claude/shared/*.md",
    "docs/conventions/*.md",
    ".claude/tools/*.py",
    "Makefile",
    ".claude/make/*.mk",
    "node/node.mk",
    "programs/dropset/program.mk",
    ".claude/shell/*.zsh",
    ".claude/shell/rustc-workspace-wrapper",
    "*/Cargo.toml",
    "infra/aws/README.md",
)

#: The citer families whose absence is always a fault rather than a choice.
#: `.claude/shared/*.md` is deliberately excluded — that tree holds optional
#: shared prose fragments and a repo may legitimately have none, so requiring it
#: would make the check cry wolf. The other three are structural to this repo.
REQUIRED_CITER_GLOBS = (
    "CLAUDE.md",
    ".claude/skills/*/SKILL.md",
    "docs/conventions/*.md",
)

#: Where a bare (directory-less) doc name resolves.
CONVENTION_DIR = "docs/conventions"

#: The house citation form: a path ending in the markdown suffix, an arrow (either
#: spelling, any space around it), then the quoted anchor. The path is wrapped
#: in one backtick (markdown), two (a reST docstring), or none at all (a
#: Makefile comment), or is a markdown link's target (``[`x.md`](x.md) →``);
#: a bare path must not follow a path character, so the tail of a wrapped one
#: never matches on its own. ``link`` or ``path`` is the path, ``anchor`` the
#: anchor.
CITATION_RE = re.compile(
    r"(?:\[[^\]]*\]\((?P<link>[A-Za-z0-9_./-]+\.md)\)"
    r"|(?:(?<!`)(?P<tick>`{1,2})|(?<![\w./`-]))"
    r"(?P<path>[A-Za-z0-9_./-]+\.md)(?(tick)(?P=tick)))"
    r"\s*(?:→|->)\s*(?P<open>[\"“])(?P<anchor>[^\"”]+)(?P<close>[\"”])"
)

#: The two quote pairs an anchor may sit in. Any other pairing of the open and
#: close characters is refused in a code citer (see ``scan``).
QUOTE_PAIRS = frozenset({'""', "“”"})

#: A markdown file named with no anchor: the third pointer form, which costs
#: its whole target when followed. Matched only in a pointer citer, and only
#: outside the span of a ``CITATION_RE`` match.
FILE_MENTION_RE = re.compile(r"(?<![\w./-])([A-Za-z0-9_./-]+\.md)(?![\w/-])")

#: A markdown link's text, group 1, whose target follows in parentheses.
LINK_TEXT_RE = re.compile(r"\[([^\]]*)\]\(")

#: Where a pointer lives: the files a session reads as instructions. A tool's
#: docstring or a Makefile comment cites a section for its maintainer, not as
#: an order to load it, so those citers are checked for drift only. A skill's
#: side files, nested ones included, are read as instructions as surely as its
#: entry file, so they are pointer citers too (and drift citers, above).
POINTER_CITER_GLOBS = (
    "CLAUDE.md",
    ".claude/skills/*/SKILL.md",
    ".claude/skills/*/**/*.md",
    ".claude/shared/*.md",
    "docs/conventions/*.md",
)

#: The entry files whose pointer count the report prints (information only).
ENTRY_GLOBS = ("CLAUDE.md", ".claude/skills/*/SKILL.md")

#: The most one target extent may hold, in bytes.
POINTER_BUDGET = 8_000

#: The pointers already over the budget when it arrived, frozen per target.
POINTER_BASELINE = "cfg/pointer-budget-baseline.json"

#: A pointer-baseline ceiling may sit at most this percent above its extent.
POINTER_HEADROOM_PERCENT = 10

WRITE_COMMAND = "python3 .claude/tools/convention_refs.py --write"

#: What an over-budget or over-ceiling failure tells its author to do. The
#: baseline is closed, and a raised ceiling passes the hook (review is the only
#: guard), so the message names that wrong fix explicitly.
REMEDY = (
    "Trim the section back under, re-point its citers to a smaller section, "
    "or split it; never raise or add a baseline entry. A renamed frozen "
    "heading renames its key in the same PR. Rules: "
    'docs/conventions/context-economy.md → "A pointer is bounded too"'
)

HEADING_RE = re.compile(r"^(#{1,6})\s")

#: A list-item marker, stripped before asking whether a line leads in bold.
LIST_MARKER_RE = re.compile(r"^\s*(?:[-*+]|\d+[.)])\s+")

#: A comment marker opening a line of a non-markdown citer: `#`, or the `#:`
#: attribute-doc form. Folding it away is what lets a citation wrapped across
#: two comment lines join, exactly as a wrapped markdown line does.
COMMENT_PREFIX_RE = re.compile(r"^[ \t]*#:?[ \t]?", re.MULTILINE)

#: A bold span. Anchors legitimately point at these, not only at headings.
BOLD_RE = re.compile(r"\*\*(.+?)\*\*")

#: The same, allowed to span lines — because under MD013 a bold span wraps just
#: as a citation does. `DOTALL` is what `BOLD_RE` lacks; joining the lines alone
#: does nothing without it, since `.` does not cross a newline. Captures
#: containing a blank line are discarded by the caller: a real bold span never
#: continues across a paragraph break, so that bound keeps one stray `**` from
#: pairing with another half a document away.
BOLD_MULTILINE_RE = re.compile(r"\*\*(.+?)\*\*", re.DOTALL)

FENCE_RE = re.compile(r"^\s*(?:```|~~~)")

#: A code span. A `**` inside one (a glob, `tests/**`) is no bold marker, and
#: left in place it shifts every bold pairing after it in its paragraph.
CODE_SPAN_RE = re.compile(r"`[^`]*`")


def mask_code_spans(text: str) -> str:
    """``text`` with each code span's ``*`` replaced, length kept.

    Same length, so a match offset into the masked text is one into the
    original.
    """
    return CODE_SPAN_RE.sub(lambda match: match.group(0).replace("*", "\x00"), text)


class ConventionRefsError(Exception):
    """A user-facing failure: surfaced to stderr, exits 2."""


def normalize(text: str) -> str:
    """Fold an anchor to its comparable form.

    Citations quote loosely — backticks kept or dropped, trailing punctuation
    varying, emphasis included — so comparing raw strings reports drift that is
    only transcription. Case, whitespace, emphasis markers, backticks and
    trailing punctuation are all discarded.
    """
    text = text.replace("**", "").replace("`", "").replace("*", "")
    text = re.sub(r"\s+", " ", text).strip()
    return text.strip(" .:;,—–-").lower()


def paragraphs(text: str) -> list[str]:
    """The unfenced paragraphs of ``text``; see ``paragraph_spans``."""
    return [paragraph for _, paragraph in paragraph_spans(text)]


def paragraph_spans(text: str) -> list[tuple[int, str]]:
    """``[(start_line, paragraph), …]``: unfenced paragraphs, 0-based starts.

    Both halves of this tool compare constructs that **wrap** — a citation and
    a bold span alike — so both need to see across a line break, and neither
    ever spans a *paragraph* break. A paragraph is therefore the right unit,
    and it is not merely a convenience:

    Matching with `DOTALL` over the whole document is actively worse than
    per-line matching, which is the trap this function exists to avoid. Bold
    pairing is positional, so a single unpaired `**` anywhere — a literal shown
    as an example, an emphasis inside a code span — shifts every pairing after
    it. Per-line matching *contains* that damage to one line; whole-document
    DOTALL lets it corrupt the rest of the file. Measured while fixing the wrap
    blindness here: joining the whole document turned 2 unresolved citations
    into 5, all of them false, by mispairing spans hundreds of lines away from
    the stray marker. Per paragraph, a desync cannot outlive its own paragraph.
    """
    out: list[tuple[int, str]] = []
    current: list[str] = []
    start = 0
    in_fence = False
    for index, line in enumerate(text.splitlines()):
        if FENCE_RE.match(line) or in_fence or not line.strip():
            if current:
                out.append((start, "\n".join(current)))
                current = []
            if FENCE_RE.match(line):
                in_fence = not in_fence
            continue
        if not current:
            start = index
        current.append(line)
    if current:
        out.append((start, "\n".join(current)))
    return out


def anchors(text: str) -> set[str]:
    """Every anchor a citation may legitimately target in one document.

    Headings **and** bold spans, because the second is what heading-only
    matching gets wrong. Fenced blocks are skipped: a doc that *quotes* a
    heading or a bold field name in an example is not defining an anchor, and
    counting one would let a real dangling citation resolve against a sample.

    **Bold spans are matched over the joined text, symmetrically with
    ``citations``.** A bold span wraps across lines under MD013 just as a
    citation does, and matching per line missed those — the mirror image of the
    same defect, on the other side of the comparison. Fixing only the citation
    half surfaced two "dangling" citations whose anchors existed perfectly well
    as multi-line bold spans, so the two halves are one fix.

    Headings stay per line: a heading is a single-line construct by
    definition, and `^#` on joined text would match a `#` mid-paragraph.
    """
    found: set[str] = set()
    for paragraph in paragraphs(text):
        for line in paragraph.splitlines():
            if line.startswith("#"):
                found.add(normalize(line.lstrip("#")))
        # Masked only to find the spans; the label is the original text.
        for match in BOLD_MULTILINE_RE.finditer(mask_code_spans(paragraph)):
            found.add(normalize(paragraph[match.start(1) : match.end(1)]))
    found.discard("")
    return found


def resolve_target(repo: Path, cited: str, citer: Path | None = None) -> Path | None:
    """The file a citation names, or None when nothing matches.

    A citation may spell the path from the repo root (``docs/conventions/x.md``,
    ``CLAUDE.md``) or by bare name (``x.md``), and both appear in the tree. A
    bare name is tried beside the citer first — a skill's ``history.md`` ledger
    is cited that way — and then in the conventions directory.
    """
    direct = repo / cited
    if direct.is_file():
        return direct
    if "/" not in cited:
        if citer is not None and (citer.parent / cited).is_file():
            return citer.parent / cited
        bare = repo / CONVENTION_DIR / cited
        if bare.is_file():
            return bare
    return None


def iter_citers(repo: Path) -> list[Path]:
    """Every file that may carry a citation, de-duplicated.

    Sorted **within** each glob and concatenated in ``CITER_GLOBS`` order — so
    the result is deterministic but not globally sorted. The docstring used to
    claim "sorted" flatly, which is a different and false statement.
    """
    seen: dict[Path, None] = {}
    for pattern in CITER_GLOBS:
        for path in sorted(repo.glob(pattern)):
            if path.is_file():
                seen.setdefault(path, None)
    return list(seen)


def empty_families(repo: Path) -> list[str]:
    """The ``CITER_GLOBS`` entries that match no file at all.

    The zero-citation refusal in ``run`` cannot catch a renamed or moved
    *family*: several globs feed the scan, so losing the whole skills tree still
    leaves `docs/conventions/*.md` citing and the total non-zero. The count
    stays healthy, the exit stays 0, and the loss is invisible — which is the
    one failure the refusal exists to prevent, arriving one level down.

    Checking for matched **files** rather than a citation floor is deliberate:
    a family may legitimately carry no citations, but one of
    ``REQUIRED_CITER_GLOBS`` matching no files at all is always a moved tree or
    a wrong ``--repo``.
    """
    return [
        pattern
        for pattern in REQUIRED_CITER_GLOBS
        if not any(path.is_file() for path in repo.glob(pattern))
    ]


def citations(text: str, *, comments: bool = False) -> list[tuple[str, str]]:
    """``[(cited_path, anchor), …]`` outside fenced blocks.

    ``comments`` is for a citer that is not markdown — a tool's source, the
    Makefile — whose citations sit in ``#`` comments as well as in prose.
    Every line's comment marker is folded away first, so a wrapped comment
    citation joins like a wrapped markdown one and an empty ``#`` line breaks
    the paragraph. It is never applied to markdown, where a ``#`` line is a
    heading.

    Fence-skipping matters on both sides: a skill that shows a citation inside
    a worked example is documenting the *form*, not making a claim that has to
    resolve, and flagging it would train the reader to ignore this tool.

    **Matched over the joined text, not line by line.** Per-line matching
    required the path, the arrow and the quoted anchor to share one line — and
    under MD013's 80-column limit they routinely do not. When measured, the live
    tree carried **14** citations whose path and arrow end one line with the
    anchor on the next, in `review-pr`, `schedule`, `linear-task`,
    `merge-tasks`, `session-metrics`, `trim-context`, `pr-title-description`,
    `cspell-audit` and two since-retired audit skills — the highest-traffic
    skills, which is to say exactly the drift this tool exists to catch.

    Worse than a static blind spot: `mdformat` re-wrapping a paragraph can move
    a currently-checked citation across a line boundary, silently dropping it
    from the count with no signal at all. `CITATION_RE`'s `\\s*` already spans a
    newline, so joining the surviving lines is the whole fix.
    """
    return [
        (pointer.path, pointer.anchor or "")
        for pointer in pointers(text, comments=comments)
        if pointer.anchor is not None
    ]


class Pointer(NamedTuple):
    """One citation: its 1-based line, the path as written, and its anchor.

    ``anchor`` is ``None`` for the whole-file form. ``quotes`` is the anchor's
    opening and closing quote characters, joined (``'""'``, ``'“”'``, or a
    mismatched pair such as ``'“"'``); ``""`` for the whole-file form.
    """

    line: int
    path: str
    anchor: str | None
    quotes: str = ""


def pointers(
    text: str, *, comments: bool = False, whole_files: bool = False
) -> list[Pointer]:
    """Every citation in ``text``, with its line, in document order.

    The house form always; with ``whole_files``, also each markdown file named
    with no anchor, once per paragraph (a link's text and target are one
    pointer, not two). Comment markers fold as in ``citations``; the fold keeps
    every newline, so line numbers survive it.
    """
    if comments:
        text = COMMENT_PREFIX_RE.sub("", text)
    found: list[Pointer] = []
    for start, paragraph in paragraph_spans(text):
        spans: list[tuple[int, int]] = []
        for match in CITATION_RE.finditer(paragraph):
            spans.append(match.span())
            path = match.group("link") or match.group("path")
            line = start + paragraph.count("\n", 0, match.start()) + 1
            quotes = match.group("open") + match.group("close")
            found.append(Pointer(line, path, match.group("anchor"), quotes))
        if not whole_files:
            continue
        # A link's text is not a second pointer: only its target counts, so
        # `[`x.md`](../conventions/x.md)` is one pointer however it is spelled.
        spans.extend(match.span(1) for match in LINK_TEXT_RE.finditer(paragraph))
        named: set[str] = set()
        for match in FILE_MENTION_RE.finditer(paragraph):
            if match.group(1) in named or any(
                lo <= match.start() < hi for lo, hi in spans
            ):
                continue
            named.add(match.group(1))
            line = start + paragraph.count("\n", 0, match.start()) + 1
            found.append(Pointer(line, match.group(1), None))
    found.sort(key=lambda pointer: pointer.line)
    return found


def _lead_in(lines: list[str], fenced: list[bool], index: int) -> bool:
    """Whether ``lines[index]`` opens a paragraph or list item in bold."""
    line = lines[index]
    if fenced[index] or not line.strip():
        return False
    item = LIST_MARKER_RE.match(line)
    opens = item is not None or index == 0 or not lines[index - 1].strip()
    body = line[item.end() :] if item else line.lstrip()
    return opens and body.startswith("**")


def extent(text: str, anchor: str | None) -> tuple[str, int] | None:
    """``(label, bytes)`` of the part of ``text`` a pointer invites a read of.

    A heading anchor spans its heading block, down to the next heading of the
    same or a shallower level. A bold anchor spans from its paragraph (or list
    item, when the bold leads one) to the next bold lead-in or heading. No
    anchor spans the whole file, labeled ``""``. An exact match beats a
    substring one, and a heading beats a bold span at either; ``None`` when
    nothing matches, which the drift check reports on its own.
    """
    if anchor is None:
        return "", len(text.encode("utf-8"))
    wanted = normalize(anchor)
    blocks = measured_blocks(text)
    for exact in (True, False):
        for kind in ("heading", "bold"):
            for block in blocks:
                title = block["key"]
                if block["kind"] == kind and (
                    title == wanted if exact else wanted in title
                ):
                    return title, block["bytes"]
    return None


def measured_blocks(text: str) -> list[dict]:
    """Every heading and bold span in ``text`` with the extent a pointer to it
    costs, in file order: ``line`` (1-based), ``kind`` (``heading`` /
    ``bold``), ``label`` as written, ``key`` (its normalized form, the
    pointer-baseline key's anchor), ``bytes``, and for a bold whether it
    leads its paragraph or item (``lead_in``)."""
    lines = text.splitlines(keepends=True)
    fenced: list[bool] = []
    in_fence = False
    for line in lines:
        if FENCE_RE.match(line):
            in_fence = not in_fence
            fenced.append(True)
        else:
            fenced.append(in_fence)
    headings = [
        (index, len(match.group(1)), line.lstrip("#").strip())
        for index, line in enumerate(lines)
        if not fenced[index] and (match := HEADING_RE.match(line))
    ]

    def size(begin: int, end: int) -> int:
        return len("".join(lines[begin:end]).encode("utf-8"))

    blocks: list[dict] = []
    for index, level, title in headings:
        end = next(
            (i for i, lv, _ in headings if i > index and lv <= level), len(lines)
        )
        blocks.append(
            {
                "line": index + 1,
                "kind": "heading",
                "label": title,
                "key": normalize(title),
                "bytes": size(index, end),
            }
        )
    # A bold that does not lead its line starts at the nearest list item at
    # or above it, else its paragraph; the end is searched from its own line,
    # so a lead-in item between the block start and the bold can never close
    # the extent first.
    for start, paragraph in paragraph_spans(text):
        for match in BOLD_MULTILINE_RE.finditer(mask_code_spans(paragraph)):
            own = start + paragraph.count("\n", 0, match.start())
            block = own
            lead = _lead_in(lines, fenced, own)
            if not lead:
                block = next(
                    (
                        i
                        for i in range(own, start - 1, -1)
                        if LIST_MARKER_RE.match(lines[i])
                    ),
                    start,
                )
            end = next(
                (
                    i
                    for i in range(own + 1, len(lines))
                    if (HEADING_RE.match(lines[i]) and not fenced[i])
                    or _lead_in(lines, fenced, i)
                ),
                len(lines),
            )
            label = paragraph[match.start(1) : match.end(1)]
            blocks.append(
                {
                    "line": own + 1,
                    "kind": "bold",
                    "label": label,
                    "key": normalize(label),
                    "bytes": size(block, end),
                    "lead_in": lead,
                }
            )
    blocks.sort(key=lambda b: (b["line"], b["kind"] != "heading"))
    return blocks


def render_extents(path: str, text: str, every_bold: bool = False) -> str:
    """The extent planner: each heading and bold lead-in of ``path`` with the
    bytes a pointer to it costs, ``!`` marking one over the budget, so a
    pointer-budget unit picks its cut without a scratch script."""
    rows = [
        b
        for b in measured_blocks(text)
        if b["kind"] == "heading" or every_bold or b["lead_in"]
    ]
    lines = [
        f"{'!' if b['bytes'] > POINTER_BUDGET else ' '}{b['bytes']:>7,}  "
        f"{b['line']:>5}  {'#' if b['kind'] == 'heading' else '*'}  {b['label']}"
        for b in rows
    ]
    over = sum(1 for b in rows if b["bytes"] > POINTER_BUDGET)
    lines.append(
        f"extents | {path}: {len(text.encode('utf-8')):,} bytes, {len(rows)} "
        f"block(s), {over} over {POINTER_BUDGET:,}"
    )
    return "\n".join(lines)


def is_bounded(repo: Path, path: Path) -> bool:
    """Whether ``path`` is a bounded file: a convention doc, a shared fragment,
    or any markdown file under a skill directory but its ``SKILL.md``."""
    try:
        parts = path.resolve().relative_to(repo.resolve()).parts
    except ValueError:
        return False
    if path.suffix != ".md":
        return False
    if len(parts) == 3 and parts[:2] in (
        ("docs", "conventions"),
        (".claude", "shared"),
    ):
        return True
    return (
        len(parts) >= 4
        and parts[:2] == (".claude", "skills")
        and parts[2:] != (parts[2], ENTRY_NAME)
    )


def iter_pointer_citers(repo: Path) -> list[Path]:
    """Every pointer citer, in ``POINTER_CITER_GLOBS`` order."""
    seen: dict[Path, None] = {}
    for pattern in POINTER_CITER_GLOBS:
        for path in sorted(repo.glob(pattern)):
            if path.is_file():
                seen.setdefault(path, None)
    return list(seen)


def pointer_headroom(size: int) -> int:
    """The highest ceiling a pointer-baseline entry may hold for ``size``."""
    return size + size * POINTER_HEADROOM_PERCENT // 100


def budget_scan(repo: Path) -> dict:
    """Bound every pointer's target extent and fail a pointer to a cold file.

    Returns the over-budget pointers (``over``), the failures among them and
    the cold-target pointers (``faults``), the baseline's stale entries, and
    each entry file's pointer count.
    """
    repo = repo.resolve()
    text_cache: dict[Path, str] = {}

    def read(path: Path) -> str:
        if path not in text_cache:
            try:
                text_cache[path] = path.read_text(encoding="utf-8")
            except OSError as exc:
                raise ConventionRefsError(f"could not read {path}: {exc}") from exc
        return text_cache[path]

    baseline_path = repo / POINTER_BASELINE
    entries: dict[str, dict] = {}
    faults: list[dict] = []
    if baseline_path.is_file():
        entries, errors = load_baseline(baseline_path)
        faults.extend(
            {"kind": "baseline", "citer": POINTER_BASELINE, "detail": error}
            for error in errors
        )
    entry_files = {path for pattern in ENTRY_GLOBS for path in repo.glob(pattern)}
    counts: dict[str, int] = {}
    over: list[dict] = []
    largest: dict[str, int] = {}
    for citer in iter_pointer_citers(repo):
        rel = citer.relative_to(repo).as_posix()
        if is_cold(citer):
            continue  # no session reads it, so its pointers invite nothing
        found = pointers(read(citer), whole_files=True)
        if citer in entry_files:
            counts[rel] = len(found)
        for pointer in found:
            target = resolve_target(repo, pointer.path, citer)
            if target is None or target.resolve() == citer.resolve():
                continue  # a doc naming itself loads nothing new
            try:
                target_rel = target.resolve().relative_to(repo).as_posix()
            except ValueError:
                # Outside the repo (a `../` path from a worktree reaching the
                # base checkout): no bound applies to a file this repo lacks.
                continue
            where = f"{rel}:{pointer.line}"
            if pointer.anchor is not None and is_cold(target):
                faults.append(
                    {
                        "kind": "cold-target",
                        "citer": where,
                        "detail": f'{target_rel} → "{pointer.anchor}" is a cold '
                        "file; name it in plain prose, never as a pointer",
                    }
                )
                continue
            if not is_bounded(repo, target) or is_cold(target):
                continue
            measured = extent(read(target), pointer.anchor)
            if measured is None or measured[1] <= POINTER_BUDGET:
                continue
            label, size = measured
            key = f"{target_rel}#{label}" if label else target_rel
            largest[key] = max(largest.get(key, 0), size)
            item = {"citer": where, "key": key, "bytes": size}
            over.append(item)
            entry = entries.get(key)
            if entry is None:
                faults.append(
                    {
                        "kind": "over-budget",
                        "citer": where,
                        "key": key,
                        "detail": f"{key}: {size:,} bytes > the "
                        f"{POINTER_BUDGET:,}-byte pointer budget. {REMEDY}",
                    }
                )
            elif size > entry["ceiling"]:
                faults.append(
                    {
                        "kind": "over-ceiling",
                        "citer": where,
                        "key": key,
                        "detail": f"{key}: {size:,} bytes > its frozen "
                        f"{entry['ceiling']:,}-byte ceiling ({entry['issue']}). "
                        f"{REMEDY}",
                    }
                )
    stale: list[str] = []
    for key, entry in sorted(entries.items()):
        size = largest.get(key)
        if size is None:
            stale.append(f"{key}: no pointer over the budget names it")
        elif entry["ceiling"] > pointer_headroom(size):
            stale.append(
                f"{key}: ceiling {entry['ceiling']:,} is more than "
                f"{POINTER_HEADROOM_PERCENT}% above its {size:,} bytes"
            )
    return {
        "over": over,
        "faults": faults,
        "stale": stale,
        "largest": largest,
        "entries": entries,
        "pointer_counts": counts,
    }


def pointer_line(repo: Path, path: Path) -> str | None:
    """One line for ``path`` as a pointer target: its largest cited extent
    against the budget, or ``None`` when no live pointer names it."""
    repo = repo.resolve()
    try:
        rel = path.resolve().relative_to(repo).as_posix()
    except ValueError:
        return None
    if not is_bounded(repo, path) or is_cold(path):
        return None
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return None
    best: tuple[int, str] | None = None
    for citer in iter_pointer_citers(repo):
        if is_cold(citer) or citer.resolve() == path.resolve():
            continue
        try:
            found = pointers(citer.read_text(encoding="utf-8"), whole_files=True)
        except (OSError, UnicodeDecodeError):
            continue
        for pointer in found:
            target = resolve_target(repo, pointer.path, citer)
            if target is None or target.resolve() != path.resolve():
                continue
            measured = extent(text, pointer.anchor)
            if measured is not None and (best is None or measured[1] > best[0]):
                best = (measured[1], measured[0] or "whole file")
    if best is None:
        return None
    size, label = best
    room = POINTER_BUDGET - size
    warn = f" — {-room:,} bytes over, lint will fail" if room < 0 else ""
    return (
        f"pointer-budget: {rel}: largest cited extent ({label}) {size:,} / "
        f"{POINTER_BUDGET:,}, room {room:,}{warn}"
    )


def write_baseline(repo: Path, result: dict) -> dict[str, dict]:
    """Ratchet the pointer baseline down: never add an entry, never raise one."""
    tightened: dict[str, dict] = {}
    for key, entry in sorted(result["entries"].items()):
        size = result["largest"].get(key)
        if size is None:
            continue
        tightened[key] = {
            "ceiling": min(entry["ceiling"], pointer_headroom(size)),
            "issue": entry["issue"],
        }
    dump_baseline(repo / POINTER_BASELINE, tightened)
    return tightened


def scan(repo: Path) -> dict:
    """Check every citation in the tree and report the ones that dangle."""
    anchor_cache: dict[Path, set[str]] = {}
    dangling: list[dict] = []
    checked = 0

    for citer in iter_citers(repo):
        try:
            text = citer.read_text(encoding="utf-8")
        except OSError as exc:
            raise ConventionRefsError(f"could not read {citer}: {exc}") from exc

        comments = citer.suffix != ".md"
        for pointer in pointers(text, comments=comments):
            cited, anchor = pointer.path, pointer.anchor or ""
            checked += 1
            target = resolve_target(repo, cited, citer)
            rel = str(citer.relative_to(repo))
            if target is None:
                dangling.append(
                    {
                        "citer": rel,
                        "target": cited,
                        "anchor": anchor,
                        "kind": "missing-file",
                    }
                )
                continue
            if target not in anchor_cache:
                try:
                    anchor_cache[target] = anchors(target.read_text(encoding="utf-8"))
                except OSError as exc:
                    raise ConventionRefsError(
                        f"could not read {target}: {exc}"
                    ) from exc
            wanted = normalize(anchor)
            # An anchor that normalizes away entirely resolves against
            # EVERYTHING, because `"" in candidate` is always true — the literal
            # vacuous pass. `normalize` strips emphasis, backticks and trailing
            # punctuation, so `→ "."` and `→ "**"` both reach here empty. Report
            # it rather than letting it count as checked and resolving.
            #
            # An anchor with no word character at all is the same pass one
            # step removed: in a code citer, a string literal ending `→ "`
            # lends the next literal's quotes, so the "anchor" is the seam
            # between them — a lone `'` after folding — which resolves against
            # any heading with an apostrophe in it.
            if not re.search(r"\w", wanted):
                dangling.append(
                    {
                        "citer": rel,
                        "target": str(target.relative_to(repo)),
                        "anchor": anchor,
                        "kind": "empty-anchor",
                    }
                )
                continue
            # The same seam can hold a word: a single-quoted literal ending in
            # the arrow and `"`, a variable joined on, then `'"'`, captures
            # `' + name + '`, which substring matching may still resolve. The
            # borrowed quotes are single-quoted delimiters at the anchor's
            # edges, so a code citer refuses an anchor that opens or closes
            # with one; an apostrophe inside a word stays legal. Either edge
            # alone, never both required: mixing `'` and `"` delimiters
            # borrows on one side only.
            edges = anchor.strip()
            if comments and (edges[:1] == "'" or edges[-1:] == "'"):
                dangling.append(
                    {
                        "citer": rel,
                        "target": str(target.relative_to(repo)),
                        "anchor": anchor,
                        "kind": "seam-anchor",
                    }
                )
                continue
            # A different mechanism, with no quote borrowed: a double-quoted
            # literal that joins strings into an anchor, with the curly opening
            # quote inside it, ends at the literal's own closing `"`. The
            # capture (`The ` from `"→ “The " + name`) holds a word, has no
            # quote at its edge, and resolves by substring against any heading
            # containing it. Its tell is the pair: a curly open closed by a
            # plain quote, or the reverse. A code citer refuses any pair but
            # `""` and `“”`.
            if comments and pointer.quotes not in QUOTE_PAIRS:
                dangling.append(
                    {
                        "citer": rel,
                        "target": str(target.relative_to(repo)),
                        "anchor": anchor,
                        "kind": "mismatched-quotes",
                    }
                )
                continue
            # Substring, not equality: a citation routinely shortens a long
            # heading, and demanding the whole thing would report drift that is
            # only abbreviation. The floor is that `wanted` is non-empty — a
            # deliberate looseness with one hard bound, rather than an unbounded
            # one.
            if not any(wanted in candidate for candidate in anchor_cache[target]):
                dangling.append(
                    {
                        "citer": rel,
                        "target": str(target.relative_to(repo)),
                        "anchor": anchor,
                        "kind": "missing-anchor",
                    }
                )

    return {
        "repo": str(repo),
        "checked": checked,
        "count": len(dangling),
        "dangling": dangling,
    }


def render(result: dict) -> str:
    """The human report: one line per dangling citation, then a verdict."""
    lines = [
        f'  {d["kind"]:<17} {d["citer"]} → {d["target"]} "{d["anchor"]}"'
        for d in result["dangling"]
    ]
    if result["dangling"]:
        lines.append("")
        lines.append(
            f"convention-refs | {result['count']} of {result['checked']} "
            "citation(s) do not resolve. Either the anchor moved (update the "
            "citer) or the section was renamed (update both, per CLAUDE.md's "
            "preamble)."
        )
    else:
        lines.append(f"convention-refs | all {result['checked']} citation(s) resolve")
    budget = result.get("budget")
    if budget is not None:
        lines.extend(render_budget(budget))
    return "\n".join(lines)


def render_budget(budget: dict) -> list[str]:
    """The pointer-budget lines: each failure, a verdict, the entry counts."""
    lines: list[str] = []
    # One line per (kind, target): a byte added to a doc cited from fifteen
    # places is one fault to fix, not fifteen in files the author never read.
    groups: dict[tuple[str, str], list[dict]] = {}
    for fault in budget["faults"]:
        groups.setdefault((fault["kind"], fault.get("key", "")), []).append(fault)
    for (kind, key), faults in groups.items():
        if not key:
            lines.extend(f"  {kind:<15} {f['citer']}: {f['detail']}" for f in faults)
            continue
        where = faults[0]["citer"]
        if len(faults) > 1:
            where += f" and {len(faults) - 1} more"
        lines.append(f"  {kind:<15} {where}: {faults[0]['detail']}")
    for stale in budget["stale"]:
        lines.append(f"  {'stale-entry':<15} {stale} — run `{WRITE_COMMAND}`")
    frozen = len(budget["over"]) - sum(
        fault["kind"] in ("over-budget", "over-ceiling") for fault in budget["faults"]
    )
    lines.append(
        f"pointer-budget | {len(budget['faults']) + len(budget['stale'])} "
        f"failure(s); {frozen} pointer(s) over the {POINTER_BUDGET:,}-byte "
        f"budget frozen in {POINTER_BASELINE}"
    )
    counts = budget["pointer_counts"]
    lines.append(
        "pointers per entry file: "
        + ", ".join(f"{path} {count}" for path, count in counts.items())
    )
    return lines


def render_over(budget: dict) -> str:
    """Every pointer over the budget, grouped by target, largest first.

    Each target line carries its extent, its pointer count and its baseline
    issue (``-`` when unfrozen); its pointers follow, one citer each.
    """
    by_key: dict[str, list[str]] = {}
    for item in budget["over"]:
        by_key.setdefault(item["key"], []).append(item["citer"])
    lines: list[str] = []
    for key in sorted(by_key, key=lambda k: (-budget["largest"][k], k)):
        entry = budget["entries"].get(key)
        issue = entry["issue"] if entry else "-"
        lines.append(
            f"{budget['largest'][key]:>8,}  {len(by_key[key]):>3}  {issue:<9} {key}"
        )
        lines.extend(f"{'':>24}{citer}" for citer in sorted(by_key[key]))
    lines.append(over_summary(budget))
    return "\n".join(lines)


def over_summary(budget: dict) -> str:
    """The ``--over-budget`` report's one closing line, ``--count``'s whole."""
    keys = {item["key"] for item in budget["over"]}
    frozen = sum(1 for key in keys if key in budget["entries"])
    return (
        f"pointer-budget | {len(budget['over'])} pointer(s) over "
        f"{POINTER_BUDGET:,} bytes, {len(keys)} distinct target(s), "
        f"{frozen} frozen"
    )


def filter_targets(budget: dict, targets: list[str]) -> dict:
    """``budget`` with ``over`` kept to the pointers whose target file is one
    of ``targets`` (repo-relative paths, a leading ``./`` ignored)."""
    wanted = {t.removeprefix("./").rstrip("/") for t in targets}
    kept = [i for i in budget["over"] if i["key"].split("#", 1)[0] in wanted]
    return {**budget, "over": kept}


def run(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(
        prog="convention_refs.py",
        description="Report skill/doc citations whose target or anchor is gone.",
    )
    parser.add_argument("--repo", default=".", help="repo root (default: cwd)")
    parser.add_argument("--json", action="store_true", help="machine-readable")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument(
        "--over-budget",
        action="store_true",
        help="list every pointer over the budget, frozen or not, and exit 0",
    )
    mode.add_argument(
        "--budget",
        action="store_true",
        help="check only the pointer budget, the cold rule and the baseline "
        "(the lint hook's form; citation drift stays the startup pass's)",
    )
    mode.add_argument(
        "--write",
        action="store_true",
        help="lower each pointer-baseline ceiling; drop entries no longer needed",
    )
    mode.add_argument(
        "--extents",
        metavar="PATH",
        help="the extent planner: each heading and bold lead-in of PATH with "
        "the bytes a pointer to it costs, and exit 0",
    )
    parser.add_argument(
        "--target",
        action="append",
        default=[],
        metavar="PATH",
        help="with --over-budget: keep only pointers into PATH (repeatable)",
    )
    parser.add_argument(
        "--count",
        action="store_true",
        help="with --over-budget: print only the summary line",
    )
    parser.add_argument(
        "--every-bold",
        action="store_true",
        help="with --extents: list mid-paragraph bold spans too",
    )
    args = parser.parse_args(argv[1:])
    if (args.target or args.count) and not args.over_budget:
        parser.error("--target and --count narrow --over-budget")
    if args.every_bold and not args.extents:
        parser.error("--every-bold narrows --extents")

    repo = Path(args.repo).resolve()
    if not repo.is_dir():
        raise ConventionRefsError(f"--repo is not a directory: {repo}")

    if args.extents:
        path = Path(args.extents)
        path = path if path.is_absolute() else repo / path
        try:
            text = path.read_text(encoding="utf-8")
        except OSError as exc:
            raise ConventionRefsError(f"--extents: {exc}") from exc
        if args.json:
            print(json.dumps(measured_blocks(text), indent=2))
        else:
            print(render_extents(args.extents, text, args.every_bold))
        return 0

    budget = budget_scan(repo)
    if args.over_budget:
        if args.target:
            budget = filter_targets(budget, args.target)
        if args.count:
            keys = {item["key"] for item in budget["over"]}
            print(
                json.dumps({"pointers": len(budget["over"]), "targets": len(keys)})
                if args.json
                else over_summary(budget)
            )
        elif args.json:
            print(json.dumps(budget["over"], indent=2))
        else:
            print(render_over(budget))
        return 0
    if args.write:
        kept = write_baseline(repo, budget)
        print(f"pointer-budget | {POINTER_BASELINE}: {len(kept)} entry(ies) kept")
        return 0

    if args.budget:
        print("\n".join(render_budget(budget)))
        return 1 if budget["faults"] or budget["stale"] else 0

    result = scan(repo)
    result["budget"] = budget

    # A moved or renamed citer family is checked FIRST, because it is the more
    # specific diagnosis: when it fires, the zero-citation refusal below often
    # fires too, and "nothing was checked" sends the reader looking at the
    # citation form when the actual fault is a missing tree.
    #
    # It is also the case the zero-citation refusal cannot reach on its own.
    # Several globs feed the scan, so losing the whole skills tree still leaves
    # `docs/conventions/*.md` citing, the total non-zero and the exit 0 — the
    # loss invisible behind a healthy-looking count.
    missing = empty_families(repo)
    if missing:
        raise ConventionRefsError(
            "these citer families matched no files under "
            f"{repo}: {', '.join(missing)} — a moved tree or a wrong --repo, "
            "either of which hides real drift behind a healthy-looking count"
        )

    # Finding nothing to check is not a clean bill of health either: a changed
    # citation form produces zero citations even with every family present, and
    # returning 0 for that is byte-identical — in the one signal a caller
    # branches on — to "everything resolves".
    if not result["checked"]:
        raise ConventionRefsError(
            f"no citations found under {repo} — nothing was checked, which is "
            "not the same answer as everything resolving"
        )

    if args.json:
        print(json.dumps(result, indent=2))
    else:
        print(render(result))
    failed = result["dangling"] or budget["faults"] or budget["stale"]
    return 1 if failed else 0


def main() -> int:
    try:
        return run(sys.argv)
    except ConventionRefsError as exc:
        print(f"convention-refs: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
