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

This tool caps A and B with no exception, and caps the **bounded** files of
class C — every ``docs/conventions/*.md``, every markdown file under a skill
directory but its ``SKILL.md``, and every ``.claude/shared/*.md`` — the docs a
session is told to read by pointer. A **cold** bounded file — one no session
is told to read, which says so with the ``COLD_MARKER`` comment in its first
``COLD_LINES`` lines — is skipped.

Product docs under ``docs/`` outside ``conventions/`` are out of scope.
``--report`` adds each skill's sibling total, uncapped (a per-skill *total*
cap would penalize the progressive loading the budget exists to encourage),
and lists the bounded files.

**Bytes, not tokens or lines — and no conversion between them.** Bytes are
what ``wc -c`` reports, need no tokenizer, and do not move when the model does.
A cap is a byte budget in its own right, not a token budget translated at some
assumed ratio, so a measured bytes-per-token figure (``session_metrics.py``
calibrates one per session for its token-turn line) is never a reason to move
a cap. A rendered ``.claude/shared/`` region counts in full: rendering solves
sync, not size.

**One cap per subject, no exceptions** — for A and B. ``--check`` fails any
subject larger than its cap; an over-cap entry file is split into siblings or
its procedure moved into a tool, never excused.

**The doc baseline: seeded once, closed, ratcheted down.** The bounded files
already over the cap when it arrived are frozen in
``cfg/doc-size-baseline.json`` (a ``ceiling`` and the retiring ``issue`` per
entry). The baseline is closed: no flag adds an
entry or raises a ceiling, and a hand edit that does either is a blocking
review finding. ``--check`` fails an entry's file over its ceiling, and also
fails a ceiling left more than ``DOC_HEADROOM_PERCENT`` above its file's size,
an entry whose file is now under the cap, and an entry naming no bounded file —
so the PR that shrinks a file lowers its ceiling too. ``--write`` is the fix:
it lowers each ceiling to the file's size plus that headroom (never above the
old ceiling) and drops every entry that no longer needs one.

**A watch below the cap.** ``--check`` also notes, without failing, every
subject without a ceiling above ``WATCH_PERCENT`` of its cap, so a file nearing
the cap is flagged on every lint run before it blocks a commit.
``--utilization`` prints size, cap and percent for every subject and exits
nonzero listing each one without a ceiling above the watch (a frozen subject's
row is marked ``=`` and never flagged: it already names its retiring issue);
the upkeep pass parses its rows, and ``trim_levers.py`` calls
``utilization()`` directly.

**The branch's delta.** ``--changed [--base main]`` measures only the subjects
whose file the branch touches since its merge base with ``--base`` (committed,
staged, unstaged or untracked): size, the signed delta against the merge base,
the limit (a frozen file's ceiling, else its cap) and the headroom left, so a
session editing a capped file reads its remaining bytes in one call instead of
``wc -c`` after every edit. It exits nonzero when a row is over its limit. The
section map of one file is ``convention_refs.py --extents <path>``.

Stdlib only. This is a Python skill-tool under ``.claude/tools/`` — deliberately
**not** a Cargo workspace member (see ``CLAUDE.md`` → "Skill tooling").
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path
from typing import NamedTuple

ENTRY_CAP = 32_000
DESCRIPTION_CAP = 1_024
PROJECT_CAP = 32_000
DOC_CAP = 32_000

# The watch: `--check` notes and `--utilization` fails a subject above this
# percent of its cap. A warning, never a lowered cap.
WATCH_PERCENT = 95

# A doc-baseline ceiling may sit at most this percent above its file's size.
DOC_HEADROOM_PERCENT = 10

PROJECT_FILE = "CLAUDE.md"
SKILLS_DIR = ".claude/skills"
ENTRY_NAME = "SKILL.md"
DESCRIPTION_SUFFIX = "#description"
CONVENTIONS_DIR = "docs/conventions"
SHARED_DIR = ".claude/shared"
DOC_BASELINE = "cfg/doc-size-baseline.json"

# A cold file names itself in an HTML comment opening with this token, within
# its first `COLD_LINES` lines: `<!-- cold-file: why no session reads it -->`.
COLD_MARKER = re.compile(r"<!--\s*cold-file\b")
COLD_LINES = 5

WRITE_COMMAND = "python3 .claude/tools/skill_size.py --write"

# YAML block-scalar header: `>` or `|`, then an optional chomping indicator and
# an optional indentation digit (1-9) in either order (`>-`, `|+`, `>2`, `>2-`,
# `>-2`), then an optional trailing comment.
_BLOCK_SCALAR_RE = re.compile(r"^[>|](?:[1-9][+-]?|[+-][1-9]?)?(?:\s+#.*)?$")

_ISSUE_RE = re.compile(r"ENG-[0-9]+")


class Subject(NamedTuple):
    """One capped thing: a file, or one skill's description.

    ``bounded`` marks a class C file; ``ceiling`` is its doc-baseline entry's
    ceiling, ``None`` for every subject the baseline does not name.
    """

    key: str
    size: int
    cap: int
    bounded: bool = False
    ceiling: int | None = None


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


def is_cold(path: Path) -> bool:
    """Whether ``path`` carries the cold-file marker in its first lines."""
    with path.open(encoding="utf-8") as handle:
        for _, line in zip(range(COLD_LINES), handle):
            if COLD_MARKER.search(line):
                return True
    return False


def bounded_files(root: Path) -> list[Path]:
    """Every bounded file under ``root`` that is not cold."""
    found: set[Path] = set()
    found.update((root / CONVENTIONS_DIR).glob("*.md"))
    found.update((root / SHARED_DIR).glob("*.md"))
    skills = root / SKILLS_DIR
    if skills.is_dir():
        for skill_dir in (p for p in skills.iterdir() if p.is_dir()):
            found.update(
                p for p in skill_dir.rglob("*.md") if p != skill_dir / ENTRY_NAME
            )
    return sorted(path for path in found if path.is_file() and not is_cold(path))


def load_baseline(path: Path) -> tuple[dict[str, dict], list[str]]:
    """Return ``(entries, errors)`` from the baseline at ``path``.

    Each entry is ``{"ceiling": int, "issue": "ENG-###"}`` keyed by its
    repository-relative path. A malformed entry is an error, never skipped.
    """
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return {}, [f"{path}: unreadable baseline ({exc})"]
    files = raw.get("files") if isinstance(raw, dict) else None
    if not isinstance(files, dict):
        return {}, [f"{path}: expected an object with a 'files' object"]
    entries: dict[str, dict] = {}
    errors: list[str] = []
    for key, entry in sorted(files.items()):
        ceiling = entry.get("ceiling") if isinstance(entry, dict) else None
        issue = entry.get("issue") if isinstance(entry, dict) else None
        if not isinstance(ceiling, int) or isinstance(ceiling, bool) or ceiling < 0:
            errors.append(f"{key}: 'ceiling' must be a non-negative integer")
        elif not isinstance(issue, str) or not _ISSUE_RE.fullmatch(issue):
            errors.append(f"{key}: 'issue' must name the retiring issue (ENG-###)")
        else:
            entries[key] = {"ceiling": ceiling, "issue": issue}
    return entries, errors


def dump_baseline(path: Path, entries: dict[str, dict]) -> None:
    payload = {"files": {key: entries[key] for key in sorted(entries)}}
    path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")


def load_doc_baseline(root: Path) -> tuple[dict[str, dict], list[str]]:
    """``(entries, errors)`` from the doc baseline; empty when it is absent."""
    path = root / DOC_BASELINE
    if not path.is_file():
        return {}, []
    return load_baseline(path)


def collect(root: Path) -> list[Subject]:
    """Measure every capped subject under ``root``, in a stable order."""
    subjects: list[Subject] = []
    project = root / PROJECT_FILE
    if project.is_file():
        subjects.append(Subject(PROJECT_FILE, project.stat().st_size, PROJECT_CAP))
    # `*/SKILL.md` only: a sibling (a history ledger, a reference doc) is class
    # C, measured below as a bounded file, never as an entry file.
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
    entries, _ = load_doc_baseline(root)
    for path in bounded_files(root):
        rel = path.relative_to(root).as_posix()
        entry = entries.get(rel)
        subjects.append(
            Subject(
                rel,
                path.stat().st_size,
                DOC_CAP,
                bounded=True,
                ceiling=entry["ceiling"] if entry else None,
            )
        )
    return subjects


def percent(subject: Subject) -> float:
    """The subject's size as a percent of its cap."""
    return 100 * subject.size / subject.cap


def headroom(size: int) -> int:
    """The highest ceiling a doc-baseline entry may hold for a ``size`` file."""
    return size + size * DOC_HEADROOM_PERCENT // 100


def check(
    subjects: list[Subject], entries: dict[str, dict] | None = None
) -> tuple[list[str], list[str]]:
    """Return ``(failures, notices)`` for the measured subjects.

    A failure is a subject over its cap without a ceiling, a frozen file
    over its ceiling, or a stale doc-baseline entry (slack beyond the
    headroom, a file now under the cap, or no bounded file at its key). A
    notice is a subject without a ceiling within its cap but above the
    ``WATCH_PERCENT`` watch: harmless today, and the next compression task
    before it blocks a commit.
    """
    failures: list[str] = []
    notices: list[str] = []
    for subject in subjects:
        if subject.ceiling is not None:
            failures.extend(_frozen(subject))
        elif subject.size > subject.cap:
            failures.append(
                f"{subject.key}: {subject.size:,} bytes > cap {subject.cap:,}"
            )
        elif percent(subject) > WATCH_PERCENT:
            notices.append(
                f"{subject.key}: {subject.size:,} bytes, {percent(subject):.1f}% "
                f"of its {subject.cap:,} cap (watch {WATCH_PERCENT}%)"
            )
    measured = {subject.key for subject in subjects if subject.bounded}
    for key in sorted(set(entries or {}) - measured):
        failures.append(
            f"{key}: doc-baseline entry names no bounded file (deleted, moved "
            f"or cold) — run `{WRITE_COMMAND}` to drop it"
        )
    return failures, notices


def _frozen(subject: Subject) -> list[str]:
    """The failures for one subject carrying a doc-baseline ceiling."""
    ceiling = subject.ceiling
    assert ceiling is not None
    # Under the cap first: such an entry goes whatever its ceiling says.
    if subject.size <= subject.cap:
        return [
            f"{subject.key}: {subject.size:,} bytes, now under the "
            f"{subject.cap:,} cap — run `{WRITE_COMMAND}` to drop its entry"
        ]
    if subject.size > ceiling:
        return [
            f"{subject.key}: {subject.size:,} bytes > its frozen {ceiling:,}-byte "
            "ceiling. Make room in this PR: move evidence or history to a cold "
            "sibling, compress, or split a section into a new bounded file"
        ]
    if ceiling > headroom(subject.size):
        return [
            f"{subject.key}: ceiling {ceiling:,} is more than "
            f"{DOC_HEADROOM_PERCENT}% above its {subject.size:,} bytes — run "
            f"`{WRITE_COMMAND}` to lower it to {headroom(subject.size):,}"
        ]
    return []


def write(root: Path, entries: dict[str, dict]) -> dict[str, dict]:
    """Ratchet the doc baseline down: never add an entry, never raise one.

    Each entry whose bounded file is still over the cap keeps
    ``min(ceiling, headroom(size))``; every other entry is dropped.
    """
    sizes = {subject.key: subject.size for subject in collect(root) if subject.bounded}
    tightened: dict[str, dict] = {}
    for key, entry in entries.items():
        size = sizes.get(key)
        if size is None or size <= DOC_CAP:
            continue
        tightened[key] = {
            "ceiling": min(entry["ceiling"], headroom(size)),
            "issue": entry["issue"],
        }
    return tightened


def report(root: Path, subjects: list[Subject], show_all: bool) -> list[str]:
    """Per-skill sizes, largest entry file first, then the bounded files."""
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
    bounded = sorted((s for s in subjects if s.bounded), key=lambda s: (-s.size, s.key))
    lines.append(f"  bounded files (cap {DOC_CAP:,}, cold files skipped):")
    for subject in bounded[:limit]:
        flag = "*" if subject.size > subject.cap else " "
        frozen = (
            f"  (ceiling {subject.ceiling:,})" if subject.ceiling is not None else ""
        )
        lines.append(f"{flag}   {subject.size:>9,}  {subject.key}{frozen}")
    if limit is not None and len(bounded) > limit:
        lines.append(f"    … {len(bounded) - limit} more (--all)")
    lines.append(
        f"  caps: entry {ENTRY_CAP:,}, description {DESCRIPTION_CAP:,}, "
        f"project {PROJECT_CAP:,}, bounded {DOC_CAP:,}; * = over cap"
    )
    return lines


def utilization(subjects: list[Subject]) -> tuple[list[str], list[str]]:
    """Return ``(lines, flagged)``: every subject's use of its cap, and the
    keys above ``WATCH_PERCENT``. Lines run highest percent first.

    A frozen subject (one with a doc-baseline ceiling) is marked ``=`` and
    never flagged: it already names its retiring issue, and ``--check``
    governs it against its ceiling.
    """
    rows = sorted(subjects, key=lambda subject: (-percent(subject), subject.key))
    lines: list[str] = []
    flagged: list[str] = []
    for subject in rows:
        frozen = subject.ceiling is not None
        over = not frozen and percent(subject) > WATCH_PERCENT
        if over:
            flagged.append(subject.key)
        mark = "=" if frozen else "!" if over else " "
        lines.append(
            f"{mark} {percent(subject):5.1f}%  {subject.size:>9,} / "
            f"{subject.cap:>9,}  {subject.key}"
        )
    return lines, flagged


EXTENTS_COMMAND = "python3 .claude/tools/convention_refs.py --extents <path>"


def _git(root: Path, *args: str) -> subprocess.CompletedProcess:
    # Unquoted paths, so a non-ASCII name still matches its subject key.
    return subprocess.run(
        ["git", "-C", str(root), "-c", "core.quotePath=false", *args],
        capture_output=True,
        text=True,
        check=False,
    )


def file_key(key: str) -> str:
    """The file a subject key measures: a description key names its entry."""
    return key.removesuffix(DESCRIPTION_SUFFIX)


def branch_files(root: Path, base: str) -> tuple[str, set[str]]:
    """``(merge_base, paths)``: every path the branch touches since its merge
    base with ``base`` — committed, staged, unstaged or untracked.

    Raises ``ValueError`` naming the git failure when ``base`` does not
    resolve or ``root`` is not a work tree.
    """
    # `--end-of-options`: a dash-led `--base` is refused, never read as a flag.
    merge = _git(root, "merge-base", "--end-of-options", base, "HEAD")
    if merge.returncode != 0:
        raise ValueError(f"no merge base with {base!r}: {merge.stderr.strip()}")
    merge_base = merge.stdout.strip()
    paths: set[str] = set()
    for args in (
        ("diff", "--name-only", merge_base),
        ("ls-files", "--others", "--exclude-standard"),
    ):
        listed = _git(root, *args)
        if listed.returncode != 0:
            raise ValueError(f"git {args[0]} failed: {listed.stderr.strip()}")
        paths.update(line for line in listed.stdout.splitlines() if line)
    return merge_base, paths


def base_size(root: Path, ref: str, key: str) -> int | None:
    """The subject's size at ``ref``; ``None`` when the file is new there."""
    path = file_key(key)
    if key.endswith(DESCRIPTION_SUFFIX):
        # The raw blob: `cat-file` applies no text conversion, as `show` may.
        shown = _git(root, "cat-file", "blob", f"{ref}:{path}")
        if shown.returncode != 0:
            return None
        description = description_value(shown.stdout)
        return None if description is None else len(description.encode("utf-8"))
    sized = _git(root, "cat-file", "-s", f"{ref}:{path}")
    return int(sized.stdout) if sized.returncode == 0 else None


def delta_rows(
    subjects: list[Subject], base_sizes: dict[str, int | None]
) -> tuple[list[str], list[str]]:
    """Return ``(lines, over)`` for the subjects ``base_sizes`` names.

    Each line carries the subject's size, its signed delta against the base
    (``new`` when it had none there), its limit — a frozen file's ceiling,
    else its cap — and the headroom left. ``over`` lists each key past its
    limit, marked ``!``; one above the watch is marked ``w``.
    """
    lines: list[str] = []
    over: list[str] = []
    for subject in subjects:
        if subject.key not in base_sizes:
            continue
        before = base_sizes[subject.key]
        delta = "new" if before is None else f"{subject.size - before:+,}"
        limit = subject.ceiling if subject.ceiling is not None else subject.cap
        room = limit - subject.size
        if room < 0:
            over.append(subject.key)
            mark = "!"
        elif subject.ceiling is None and percent(subject) > WATCH_PERCENT:
            mark = "w"
        else:
            mark = " "
        kind = "ceiling" if subject.ceiling is not None else "cap"
        lines.append(
            f"{mark} {delta:>8}  {subject.size:>9,} / {limit:>9,} {kind:<7} "
            f"room {room:>8,}  {subject.key}"
        )
    return lines, over


def changed(root: Path, base: str) -> int:
    """Print the branch's delta for every capped subject it touches."""
    try:
        merge_base, paths = branch_files(root, base)
    except ValueError as exc:
        print(f"skill-size: --changed: {exc}", file=sys.stderr)
        return 2
    subjects = [s for s in collect(root) if file_key(s.key) in paths]
    sizes = {s.key: base_size(root, merge_base, s.key) for s in subjects}
    lines, over = delta_rows(subjects, sizes)
    if lines:
        print("\n".join(lines))
    print(
        f"changed | {len(lines)} capped subject(s) vs {base} "
        f"(merge base {merge_base[:9]}), {len(over)} over its limit; "
        f"! = over, w = above the {WATCH_PERCENT}% watch; "
        f"a section map: {EXTENTS_COMMAND}"
    )
    if any(
        s.ceiling is not None
        and (before := sizes[s.key]) is not None
        and s.size < before
        for s in subjects
    ):
        print(f"changed | a frozen file shrank: run `{WRITE_COMMAND}`")
    return 1 if over else 0


def headroom_line(root: Path, path: Path) -> str | None:
    """One line for the capped file at ``path``: its bytes, limit and room, with
    a warning past the watch mark; ``None`` for a file no cap measures.

    The edit-time read the ``skill_size_headroom.py`` hook prints, so a session
    learns a file's room right after the edit, not from a lint failure.
    """
    try:
        rel = path.resolve().relative_to(root.resolve()).as_posix()
    except ValueError:
        return None
    for subject in collect(root):
        if subject.key != rel:
            continue
        limit = subject.ceiling if subject.ceiling is not None else subject.cap
        kind = "ceiling" if subject.ceiling is not None else "cap"
        room = limit - subject.size
        used = 100 * subject.size / limit
        warn = ""
        if room < 0:
            warn = f" — {-room:,} bytes over, lint will fail"
        elif used > WATCH_PERCENT:
            warn = f" — past {WATCH_PERCENT}%, trim before the next edit"
        return (
            f"skill-size: {rel}: {subject.size:,} / {limit:,} {kind} "
            f"({used:.1f}%), room {room:,}{warn}"
        )
    return None


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="skill_size.py",
        description="Hard byte caps on skill entry files, descriptions, CLAUDE.md "
        "and the bounded docs.",
    )
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument(
        "--check",
        action="store_true",
        help=f"fail on any over-cap subject or stale doc-baseline entry, note "
        f"any above {WATCH_PERCENT}%% (default)",
    )
    mode.add_argument(
        "--report", action="store_true", help="per-skill sizes, then bounded files"
    )
    mode.add_argument(
        "--utilization",
        action="store_true",
        help=f"size / cap per subject; fail on any without a ceiling above "
        f"{WATCH_PERCENT}%%",
    )
    mode.add_argument(
        "--write",
        action="store_true",
        help=f"lower each doc-baseline ceiling to its file's size plus "
        f"{DOC_HEADROOM_PERCENT}%%; drop entries no longer over the cap or "
        "naming no bounded file",
    )
    mode.add_argument(
        "--changed",
        action="store_true",
        help="size, delta against the merge base, limit and room for each "
        "capped subject the branch touches",
    )
    mode.add_argument(
        "--path",
        type=Path,
        help="one line of bytes, limit and room for this file, when a cap "
        "measures it (prints nothing otherwise)",
    )
    parser.add_argument(
        "--base",
        default="origin/main",
        help="with --changed: the base ref (default origin/main, which a stale "
        "local main cannot skew)",
    )
    parser.add_argument(
        "--all", action="store_true", help="with --report: every row, not the top 10"
    )
    parser.add_argument(
        "--root", type=Path, default=Path(__file__).resolve().parents[2]
    )
    args = parser.parse_args(argv)

    entries, errors = load_doc_baseline(args.root)
    if errors:
        for line in errors:
            print(f"skill-size: {line}", file=sys.stderr)
        return 1

    if args.write:
        tightened = write(args.root, entries)
        if tightened != entries:
            dump_baseline(args.root / DOC_BASELINE, tightened)
        print(f"skill-size: {len(tightened)} doc-baseline entries in {DOC_BASELINE}")
        return 0

    if args.path is not None:
        line = headroom_line(args.root, args.path)
        if line:
            print(line)
        # Lazy: convention_refs imports this module.
        try:
            from convention_refs import pointer_line

            pointed = pointer_line(args.root, args.path)
        except Exception:  # best-effort: the headroom line above stands alone
            pointed = None
        if pointed:
            print(pointed)
        return 0

    if args.changed:
        return changed(args.root, args.base)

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

    failures, notices = check(subjects, entries)
    for notice in notices:
        print(f"skill-size: note: {notice}", file=sys.stderr)
    if not failures:
        return 0
    for failure in failures:
        print(f"skill-size: {failure}", file=sys.stderr)
    print(
        f"\nskill-size: {len(failures)} failure(s). An entry file, description "
        "or CLAUDE.md over its cap moves material into a sibling or a tool; a "
        "bounded file makes room in the same PR. There is no exception to "
        f"admit, and the doc baseline ({DOC_BASELINE}) is closed.",
        file=sys.stderr,
    )
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
