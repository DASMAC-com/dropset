#!/usr/bin/env python3
"""Check that a doc split moved text and lost, changed or stranded nothing.

The original is read at ``--ref`` and the parts from the working tree. Both
are cut into blocks at blank lines (a fenced block stays whole), and:

* every original block is in some part, byte for byte (``missing``);
* no original block is in the parts more often than it was (``duplicated``);
* each part holds its original blocks in the original order (``reordered``);
* no citation of the original or of a part dangles (``dangling``, from
  ``convention_refs.py``, which matches an anchor by substring).

It does not check which section a block ends up under, so read where a moved
paragraph landed relative to its heading.

Text the parts add (titles, pointers to each other) is counted, not failed.
Blank lines between blocks are not compared. Name every file that holds
original text, the original itself included when it survives::

    python3 .claude/tools/doc_split_check.py --original docs/conventions/a.md \\
      docs/conventions/a.md docs/conventions/a-part.md

Exit 0 clean, 1 on a finding, 2 when a file or the ref cannot be read.
"""

from __future__ import annotations

import argparse
import subprocess
import sys
from collections import Counter
from pathlib import Path

import convention_refs as cr

DEFAULT_REF = "origin/main"
#: Findings printed per kind without ``--all``.
SHOWN = 5


def blocks(text: str) -> list[tuple[int, str]]:
    """``(line, block)`` for each blank-line-delimited block, 1-based."""
    out: list[tuple[int, str]] = []
    current: list[str] = []
    start = 0
    fence = ""  # the open fence's marker run, "" outside one
    for number, line in enumerate(text.split("\n"), 1):
        if cr.FENCE_RE.match(line):
            body = line.strip()
            run = body[: len(body) - len(body.lstrip(body[0]))]
            if not fence:
                fence = run
            elif run.startswith(fence) and body == run:
                fence = ""
        if line.strip() or fence:
            if not current:
                start = number
            current.append(line)
        elif current:
            out.append((start, "\n".join(current)))
            current = []
    if current:
        out.append((start, "\n".join(current)))
    return out


def reassembly(original: str, parts: dict[str, str]) -> tuple[dict, int]:
    """The findings by kind, and how many blocks the parts added."""
    source = blocks(original)
    wanted = Counter(block for _, block in source)
    held: Counter = Counter()
    findings: dict[str, list[str]] = {"missing": [], "duplicated": [], "reordered": []}
    added = 0
    for name, text in parts.items():
        cursor = 0
        for line, block in blocks(text):
            if block not in wanted:
                added += 1
                continue
            held[block] += 1
            # The next occurrence at or after the last one this part matched.
            at = next(
                (i for i in range(cursor, len(source)) if source[i][1] == block), None
            )
            if at is None:
                findings["reordered"].append(f"{name}:{line} {_head(block)}")
            else:
                cursor = at + 1
    seen: Counter = Counter()
    for line, block in source:
        seen[block] += 1
        if seen[block] > held[block]:
            findings["missing"].append(f"original:{line} {_head(block)}")
    for block, count in held.items():
        if count > wanted[block]:
            findings["duplicated"].append(f"×{count} {_head(block)}")
    return findings, added


def _head(block: str) -> str:
    return repr(block.split("\n", 1)[0][:70])


def dangling(repo: Path, names: set[str]) -> list[str]:
    """Citations of any of ``names`` that no longer resolve."""
    bases = {Path(name).name for name in names}
    return [
        f'{d["citer"]} → {d["target"]} "{d["anchor"]}" ({d["kind"]})'
        for d in cr.scan(repo)["dangling"]
        if d["target"] in names
        or (d["kind"] == "missing-file" and Path(d["target"]).name in bases)
    ]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--original", required=True, help="repo-relative path")
    parser.add_argument("--ref", default=DEFAULT_REF, help="ref holding it")
    parser.add_argument("--repo", default=".", help="repo root (default: cwd)")
    parser.add_argument("--all", action="store_true", help="print every finding")
    parser.add_argument("parts", nargs="+", help="files now holding its text")
    args = parser.parse_args(argv)
    repo = Path(args.repo).resolve()
    try:
        # The spelling ``scan`` reports, so ``./a.md`` or an absolute path
        # cannot slip past the dangling filter.
        source, *names = [
            (repo / p).resolve().relative_to(repo).as_posix()
            for p in (args.original, *args.parts)
        ]
        original = subprocess.run(
            ["git", "show", f"{args.ref}:{source}"],
            cwd=repo,
            capture_output=True,
            check=True,
        ).stdout.decode("utf-8")
        parts = {p: (repo / p).read_bytes().decode("utf-8") for p in names}
        findings, added = reassembly(original, parts)
        findings["dangling"] = dangling(repo, {source, *names})
    except (
        OSError,
        ValueError,  # outside the repo, or not UTF-8
        subprocess.CalledProcessError,
        cr.ConventionRefsError,
    ) as exc:
        print(f"doc_split_check: cannot check: {exc}", file=sys.stderr)
        return 2
    total = sum(len(found) for found in findings.values())
    print(
        f"doc-split-check: {'FAIL' if total else 'ok'}: {len(blocks(original))} "
        f"original block(s), {len(parts)} part(s), {added} added block(s)"
    )
    for kind, found in findings.items():
        if found:
            print(f"{kind} ({len(found)}):")
            for item in found if args.all else found[:SHOWN]:
                print(f"  {item}")
    return 1 if total else 0


if __name__ == "__main__":
    raise SystemExit(main())
