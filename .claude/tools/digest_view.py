#!/usr/bin/env python3
"""The fold auditor's compact view of a session digest.

``trim-context`` step 1 reads the digest once, and that read is replayed on
every later auditor turn, so the whole file (tens of thousands of tokens) is
paid about fifty times. Most of it the fold never uses: the per-entry CI list,
the per-PR list, an ask table of unmarked rows and the session blocks whose
account reads "no account" with nothing flagged.

The view keeps the header (its flagged list included), every section but three
whole, and rolls the rest into counts:

* ``## CI``: the non-list lines and the list lines marked ``FLAGGED`` or
  ``NOT GREEN``; the other ``- pr-`` entries become a count.
* ``## Operator asks``: every line but the shape bullets without a
  ``**lever**`` mark; those become a count.
* ``## Sessions``: a block with a Session account stays whole. One with no
  account stays for a hardening candidate, a private target directory or a
  ``live`` title, without its per-model and largest-results lines; the rest is
  one count. The resident-prose lever mark alone keeps nothing.

``--out`` spills the view to a file and prints only its size, the form every
tool result here takes; with neither flag the view prints to stdout.
"""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

CI_MARKS = ("FLAGGED", "NOT GREEN")
LEVER_MARK = "**lever**"
SHAPE_PREFIX = "- `"
HARDENING = "- **Hardening**:"
ACCOUNT = "- **Session account**"
NO_ACCOUNT = "- **Session account**: no account"
PRIVATE_DIR = "**Private target dir**"
MODELS = "- **Models**"
LARGEST = "- **Largest results**:"
_ENTRY_RE = re.compile(r"^\s+- pr-\d+ ")


def split_sections(lines: list[str]) -> list[tuple[str, list[str]]]:
    """``(heading, body)`` pairs; the header before the first ``## `` has the
    empty heading. A ``###`` line never splits one."""
    out: list[tuple[str, list[str]]] = [("", [])]
    for line in lines:
        if line.startswith("## "):
            out.append((line, []))
        else:
            out[-1][1].append(line)
    return out


def compact_ci(body: list[str]) -> list[str]:
    kept: list[str] = []
    rolled = 0
    for line in body:
        if _ENTRY_RE.match(line) and not any(m in line for m in CI_MARKS):
            rolled += 1
        else:
            kept.append(line)
    if rolled:
        kept.append(f"- ({rolled} unflagged per-entry / per-PR line(s) rolled up)")
    return kept


def compact_asks(body: list[str]) -> list[str]:
    """Roll the shape bullets (``- `fingerprint` — N ask(s)…``, as
    ``operator_asks._shape_line`` writes them) that carry no lever mark."""
    kept: list[str] = []
    rolled = 0
    for line in body:
        if line.startswith(SHAPE_PREFIX) and LEVER_MARK not in line:
            rolled += 1
        else:
            kept.append(line)
    if rolled:
        kept.append(f"- ({rolled} unmarked ask shape(s) rolled up)")
    return kept


def split_blocks(body: list[str]) -> tuple[list[str], list[list[str]]]:
    """The lines before the first ``### `` block, and each block."""
    lead: list[str] = []
    blocks: list[list[str]] = []
    for line in body:
        if line.startswith("### "):
            blocks.append([line])
        elif blocks:
            blocks[-1].append(line)
        else:
            lead.append(line)
    return lead, blocks


def has_account(block: list[str]) -> bool:
    # Whole lines: an account quoting these words sits behind a ``>``.
    return any(
        line.startswith(ACCOUNT) and not line.startswith(NO_ACCOUNT) for line in block
    )


def block_matters(block: list[str]) -> bool:
    text = "\n".join(block)
    return (
        has_account(block)
        or PRIVATE_DIR in text
        or HARDENING in text
        or block[0].rstrip().endswith("· live")
    )


def trim_block(block: list[str]) -> list[str]:
    """``block`` without its largest-results line and its model list (the
    ``**Models**`` line and the indented bullets under it)."""
    kept: list[str] = []
    in_models = False
    for line in block:
        if in_models and line.startswith("  "):
            continue
        in_models = line.startswith(MODELS)
        if not in_models and not line.startswith(LARGEST):
            kept.append(line)
    return kept


def compact_sessions(body: list[str]) -> list[str]:
    lead, blocks = split_blocks(body)
    kept = list(lead)
    rolled = 0
    for block in blocks:
        if block_matters(block):
            kept += block if has_account(block) else trim_block(block)
        else:
            rolled += 1
    if rolled:
        kept += [
            f"({rolled} session block(s) with no account and nothing flagged "
            "rolled up)",
            "",
        ]
    return kept


def compact(text: str) -> str:
    out: list[str] = []
    for heading, body in split_sections(text.splitlines()):
        if heading == "## CI":
            body = compact_ci(body)
        elif heading == "## Operator asks":
            body = compact_asks(body)
        elif heading == "## Sessions":
            body = compact_sessions(body)
        if heading:
            out.append(heading)
        out += body
    return "\n".join(out).rstrip("\n") + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("digest", type=Path, help="a digest-<date>.md file")
    parser.add_argument("--out", type=Path, help="write the view here, print sizes")
    args = parser.parse_args(argv)
    try:
        text = args.digest.read_text()
    except OSError as exc:
        print(f"digest_view: cannot read {args.digest}: {exc}", file=sys.stderr)
        return 2
    view = compact(text)
    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(view)
        print(
            f"VIEW {args.digest.name} -> {args.out}: {len(view)} of {len(text)} bytes"
        )
    else:
        sys.stdout.write(view)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
