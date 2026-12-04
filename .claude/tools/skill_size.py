#!/usr/bin/env python3
"""Resident-size gate: a hard byte cap on what every session carries.

Three residency classes exist. ``session_metrics.py`` ranks the third as tool
results and reports the first two as its resident-instruction-prose line:

* **Class A** — resident on *every* turn of *every* session: the project
  instructions file and every skill's ``description``. The harness loads all of
  them before the operator types a word.
* **Class B** — a skill's entry file (``SKILL.md``), resident from the moment
  the skill is invoked to the end of the session.
* **Class C** — sibling files, convention docs, tool results: read at a
  trigger, ranked by ``session_metrics.py`` like any other tool result.

This tool caps A and B, and only **reports** C (``--report``): a sibling is a
tool result and is already ranked, and a per-skill *total* would penalize the
progressive loading the budget exists to encourage.

**Bytes, not tokens or lines — and no conversion between them.** Bytes are
what ``wc -c`` reports, need no tokenizer, and do not move when the model does.
A cap is a byte budget in its own right, not a token budget translated at some
assumed ratio, so a measured bytes-per-token figure (``session_metrics.py``
calibrates one per session for its token-turn line) is never a reason to move
a cap. A rendered ``.claude/shared/`` region counts in full: rendering solves
sync, not size.

**One cap per subject, no exceptions.** ``--check`` fails any subject larger
than its cap. There is no baseline, ceiling or admission path: an over-cap
file is split into siblings or its procedure moved into a tool, never
excused.

**A watch below the cap.** ``--check`` also notes, without failing, every
subject above ``WATCH_PERCENT`` of its cap, so a file nearing the cap is
flagged on every lint run before it blocks a commit. ``--utilization`` prints
size, cap and percent for every subject and exits nonzero listing each one
above the watch; the upkeep pass parses its rows, and ``trim_levers.py``
calls ``utilization()`` directly.

Stdlib only. This is a Python skill-tool under ``.claude/tools/`` — deliberately
**not** a Cargo workspace member (see ``CLAUDE.md`` → "Skill tooling").
"""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path
from typing import NamedTuple

ENTRY_CAP = 32_000
DESCRIPTION_CAP = 1_024
PROJECT_CAP = 32_000

# The watch: `--check` notes and `--utilization` fails a subject above this
# percent of its cap. A warning, never a lowered cap.
WATCH_PERCENT = 95

PROJECT_FILE = "CLAUDE.md"
SKILLS_DIR = ".claude/skills"
ENTRY_NAME = "SKILL.md"
DESCRIPTION_SUFFIX = "#description"

# YAML block-scalar header: `>` or `|`, then an optional chomping indicator and
# an optional indentation digit (1-9) in either order (`>-`, `|+`, `>2`, `>2-`,
# `>-2`), then an optional trailing comment.
_BLOCK_SCALAR_RE = re.compile(r"^[>|](?:[1-9][+-]?|[+-][1-9]?)?(?:\s+#.*)?$")


class Subject(NamedTuple):
    """One capped thing: a file, or one skill's description."""

    key: str
    size: int
    cap: int


def description_value(text: str) -> str | None:
    """Return the frontmatter ``description`` value of a ``SKILL.md``.

    Handles the plain one-line form every skill uses today and every way a
    writer may wrap a long one: a block scalar (``>`` / ``|`` header), a plain
    scalar continued on indented lines, or an empty value followed by indented
    text. Each is folded with the indented lines that follow, up to the next
    unindented line or the closing ``---``, because under-measuring a wrapped
    description is the one way this gate could fail open. ``None`` when there
    is no frontmatter or no key.
    """
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        return None
    for index, line in enumerate(lines[1:], start=1):
        if line.strip() == "---":
            return None
        if not line.startswith("description:"):
            continue
        value = line[len("description:") :].strip()
        parts = [] if _BLOCK_SCALAR_RE.match(value) else [value]
        for follow in lines[index + 1 :]:
            if follow.strip() == "---" or (follow and not follow[0].isspace()):
                break
            parts.append(follow.strip())
        return " ".join(part for part in parts if part)
    return None


def collect(root: Path) -> list[Subject]:
    """Measure every capped subject under ``root``, in a stable order."""
    subjects: list[Subject] = []
    project = root / PROJECT_FILE
    if project.is_file():
        subjects.append(Subject(PROJECT_FILE, project.stat().st_size, PROJECT_CAP))
    # `*/SKILL.md` only: a sibling (a history ledger, a reference doc) is class
    # C and must never be measured as an entry file.
    for entry in sorted((root / SKILLS_DIR).glob(f"*/{ENTRY_NAME}")):
        rel = entry.relative_to(root).as_posix()
        subjects.append(Subject(rel, entry.stat().st_size, ENTRY_CAP))
        description = description_value(entry.read_text(encoding="utf-8"))
        if description is not None:
            subjects.append(
                Subject(
                    rel + DESCRIPTION_SUFFIX,
                    len(description.encode("utf-8")),
                    DESCRIPTION_CAP,
                )
            )
    return subjects


def percent(subject: Subject) -> float:
    """The subject's size as a percent of its cap."""
    return 100 * subject.size / subject.cap


def check(subjects: list[Subject]) -> tuple[list[str], list[str]]:
    """Return ``(failures, notices)`` for the measured subjects.

    A failure is a subject over its cap. A notice is a subject within its cap
    but above the ``WATCH_PERCENT`` watch: harmless today, and the next
    compression task before it blocks a commit.
    """
    failures: list[str] = []
    notices: list[str] = []
    for subject in subjects:
        if subject.size > subject.cap:
            failures.append(
                f"{subject.key}: {subject.size:,} bytes > cap {subject.cap:,}"
            )
        elif percent(subject) > WATCH_PERCENT:
            notices.append(
                f"{subject.key}: {subject.size:,} bytes, {percent(subject):.1f}% "
                f"of its {subject.cap:,} cap (watch {WATCH_PERCENT}%)"
            )
    return failures, notices


def report(root: Path, subjects: list[Subject], show_all: bool) -> list[str]:
    """Per-skill sizes, largest entry file first, siblings reported not capped."""
    by_key = {subject.key: subject for subject in subjects}
    rows: list[tuple[int, str]] = []
    skills = root / SKILLS_DIR
    skill_dirs = (
        sorted(p for p in skills.iterdir() if p.is_dir()) if skills.is_dir() else []
    )
    for skill_dir in skill_dirs:
        entry_key = f"{SKILLS_DIR}/{skill_dir.name}/{ENTRY_NAME}"
        entry = by_key.get(entry_key)
        description = by_key.get(entry_key + DESCRIPTION_SUFFIX)
        siblings = [
            p for p in skill_dir.rglob("*") if p.is_file() and p.name != ENTRY_NAME
        ]
        sibling_bytes = sum(p.stat().st_size for p in siblings)
        entry_size = entry.size if entry else 0
        flag = "*" if entry and entry.size > entry.cap else " "
        rows.append(
            (
                entry_size,
                f"{flag} {skill_dir.name:<24} entry {entry_size:>8,}  "
                f"desc {description.size if description else 0:>6,}  "
                f"siblings {sibling_bytes:>8,} ({len(siblings)})",
            )
        )
    rows.sort(key=lambda row: -row[0])
    limit = None if show_all else 10
    lines = [line for _, line in rows[:limit]]
    if limit is not None and len(rows) > limit:
        lines.append(f"  … {len(rows) - limit} more (--all)")
    project = by_key.get(PROJECT_FILE)
    if project is not None:
        lines.append(f"  {PROJECT_FILE:<24} {project.size:>14,}  (cap {project.cap:,})")
    lines.append(
        f"  caps: entry {ENTRY_CAP:,}, description {DESCRIPTION_CAP:,}, "
        f"project {PROJECT_CAP:,}; * = entry over cap"
    )
    return lines


def utilization(subjects: list[Subject]) -> tuple[list[str], list[str]]:
    """Return ``(lines, flagged)``: every subject's use of its cap, and the
    keys above ``WATCH_PERCENT``. Lines run highest percent first.
    """
    rows = sorted(subjects, key=lambda subject: (-percent(subject), subject.key))
    lines: list[str] = []
    flagged: list[str] = []
    for subject in rows:
        over = percent(subject) > WATCH_PERCENT
        if over:
            flagged.append(subject.key)
        lines.append(
            f"{'!' if over else ' '} {percent(subject):5.1f}%  {subject.size:>9,} / "
            f"{subject.cap:>9,}  {subject.key}"
        )
    return lines, flagged


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="skill_size.py",
        description="Hard byte caps on skill entry files, descriptions and CLAUDE.md.",
    )
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument(
        "--check",
        action="store_true",
        help=f"fail on any over-cap subject, note any above {WATCH_PERCENT}%% "
        "(default)",
    )
    mode.add_argument(
        "--report", action="store_true", help="per-skill sizes, siblings included"
    )
    mode.add_argument(
        "--utilization",
        action="store_true",
        help=f"size / cap per subject; fail on any above {WATCH_PERCENT}%%",
    )
    parser.add_argument(
        "--all", action="store_true", help="with --report: every skill, not the top 10"
    )
    parser.add_argument(
        "--root", type=Path, default=Path(__file__).resolve().parents[2]
    )
    args = parser.parse_args(argv)

    subjects = collect(args.root)
    if args.report:
        print("\n".join(report(args.root, subjects, args.all)))
        return 0

    if args.utilization:
        lines, flagged = utilization(subjects)
        print("\n".join(lines))
        if not flagged:
            return 0
        print(
            f"skill-size: {len(flagged)} subject(s) above {WATCH_PERCENT}% "
            "of their cap:",
            file=sys.stderr,
        )
        for key in flagged:
            print(f"skill-size:   {key}", file=sys.stderr)
        return 1

    failures, notices = check(subjects)
    for notice in notices:
        print(f"skill-size: note: {notice}", file=sys.stderr)
    if not failures:
        return 0
    for failure in failures:
        print(f"skill-size: {failure}", file=sys.stderr)
    print(
        f"\nskill-size: {len(failures)} subject(s) over their resident-size cap. "
        "Move material into a sibling read at its trigger, or into a tool — "
        "there is no exception to admit.",
        file=sys.stderr,
    )
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
