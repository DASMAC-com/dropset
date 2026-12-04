#!/usr/bin/env python3
"""Closed-file gate: a committed file that may shrink but never grow.

Some files are being emptied on purpose — their content moves, piece by piece,
into the skill or doc each piece governs, and the file is then deleted. Until
the last piece moves, every unrelated PR that appends one more paragraph undoes
the work. This gate refuses that write.

A committed baseline (``cfg/closed-files.json``) names each closed file with a
byte ``ceiling`` and the ``issue`` that empties it. ``--check`` fails any file
larger than its ceiling, with a message saying the file is closed and where a
new rule belongs instead. A file at or under its ceiling passes, and a deleted
file passes — deletion is the goal. Both are noted when the baseline is stale.

**Bytes, not lines.** The emptying PRs rewrite lines as they go (a verb-table
row loses a ruling number), so an added-line diff would fail exactly the
change the gate exists to let through; a byte count fails only growth, and it
reads committed files alone, so CI's lint workflow enforces it too with no
history to fetch.

``--write`` only ever *lowers* a ceiling, to the file's current size (a closed
file gets no headroom — its next legitimate writer only removes), and drops the
entry of a deleted file. It never raises one and never adds one: closing a file
is a hand edit to the baseline, made once and surfaced by review.

**Review is the only guard against two edits.** The gate reads the tree it
checks, so a hand-raised ceiling (or a dropped entry) in the same PR passes, as
does a closed file *moved* to a new path, which reads as a deletion. Either is
a blocking review finding, as a raised ``skill_size.py`` ceiling is.

Stdlib only. This is a Python skill-tool under ``.claude/tools/`` — deliberately
**not** a Cargo workspace member (see ``CLAUDE.md`` → "Skill tooling").
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

DEFAULT_BASELINE = "cfg/closed-files.json"

_ISSUE_RE = re.compile(r"ENG-[0-9]+")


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
            errors.append(f"{key}: 'issue' must name the emptying issue (ENG-###)")
        else:
            entries[key] = {"ceiling": ceiling, "issue": issue}
    return entries, errors


def dump_baseline(path: Path, entries: dict[str, dict]) -> None:
    payload = {"files": {key: entries[key] for key in sorted(entries)}}
    path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")


def check(root: Path, entries: dict[str, dict]) -> tuple[list[str], list[str]]:
    """Return ``(failures, notices)`` for the closed files under ``root``."""
    failures: list[str] = []
    notices: list[str] = []
    for key in sorted(entries):
        ceiling = entries[key]["ceiling"]
        issue = entries[key]["issue"]
        path = root / key
        if not path.is_file():
            notices.append(f"{key}: deleted — run --write to drop its entry")
            continue
        size = path.stat().st_size
        if size > ceiling:
            failures.append(
                f"{key}: {size:,} bytes > its {ceiling:,}-byte ceiling. This file "
                f"is closed to additions (being emptied and deleted under "
                f"{issue}); put the rule in the skill or doc it governs instead."
            )
        elif size < ceiling:
            notices.append(
                f"{key}: {size:,} bytes, under its {ceiling:,}-byte ceiling — "
                "run --write to lower it"
            )
    return failures, notices


def write(root: Path, entries: dict[str, dict]) -> dict[str, dict]:
    """Lower every ceiling to its file's size; drop deleted files' entries."""
    tightened: dict[str, dict] = {}
    for key, entry in entries.items():
        path = root / key
        if not path.is_file():
            continue
        size = path.stat().st_size
        tightened[key] = {
            "ceiling": min(entry["ceiling"], size),
            "issue": entry["issue"],
        }
    return tightened


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Fail when a closed file grows past its recorded ceiling."
    )
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument(
        "--check", action="store_true", help="fail on a file over its ceiling"
    )
    mode.add_argument(
        "--write",
        action="store_true",
        help="lower each ceiling to its file's size; drop deleted files",
    )
    parser.add_argument("--root", type=Path, default=Path.cwd())
    parser.add_argument("--baseline", type=Path, default=None)
    args = parser.parse_args(argv)

    root = args.root
    baseline = args.baseline or root / DEFAULT_BASELINE
    entries, errors = load_baseline(baseline)
    if errors:
        for line in errors:
            print(f"closed-files: {line}", file=sys.stderr)
        return 1

    if args.write:
        tightened = write(root, entries)
        dump_baseline(baseline, tightened)
        print(f"closed-files: {len(tightened)} closed file(s) in {baseline}")
        return 0

    failures, notices = check(root, entries)
    for line in notices:
        print(f"closed-files: note: {line}")
    for line in failures:
        print(f"closed-files: {line}", file=sys.stderr)
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
