#!/usr/bin/env python3
# cspell:word sinclude
"""Keep the agent-tooling makefile out of the Rust suite's reach.

``.claude/make/agent.mk`` sits under ``.claude/``, a tree the test workflow's
Detect changes filter excludes, so a PR that edits only it skips the Rust
suite's heavy steps. That is safe only while nothing the Rust suite depends on
lives there. This check is what keeps the filter fail-closed: it fails when

- a non-comment line of the file names cargo, anchor or nextest (any case,
  inside a longer word too, so a variable such as ``CARGO_TARGET`` counts);
- a rule's prerequisite is a target the file does not define;
- a recipe's ``$(MAKE)`` call names a target the file does not define, or
  passes ``-C`` / ``-f`` (a make run somewhere else);
- the root Makefile does not pull the file in with a plain ``include`` (a
  ``-include`` or ``sinclude`` would let a missing file pass silently).

Run by the ``agent-mk-check`` lint hook. Exits 0 clean, 1 on a problem.

Standard library only; not a Cargo workspace member (``CLAUDE.md`` → "Skill
tooling"). Tests: ``tests/test_agent_mk_check.py``, via ``make tools-tests``.
"""

from __future__ import annotations

import argparse
import re
import subprocess
import sys
from pathlib import Path

AGENT_MK = ".claude/make/agent.mk"  # store-writes: ok (read only)
MAKEFILE = "Makefile"

#: Substrings no non-comment line may carry, matched case-insensitively.
FORBIDDEN = ("cargo", "anchor", "nextest")

_FORBIDDEN_RE = re.compile("|".join(FORBIDDEN), re.IGNORECASE)
#: A rule line: targets, one colon (not an assignment's ``:=`` / ``::=``),
#: prerequisites.
_RULE_RE = re.compile(r"^([^\t#=:][^=:]*?)\s*::?(?!=)(.*)$")
#: A variable assignment, every flavor (``=``, ``:=``, ``::=``, ``:::=``,
#: ``?=``, ``+=``, ``!=``), optionally exported or overridden.
_ASSIGN_RE = re.compile(r"^(?:(?:export|override)\s+)*[^\s:#=]+\s*(?::{1,3}=|[?+!]?=)")
_INCLUDE_RE = re.compile(rf"^(-|s)?include\s+{re.escape(AGENT_MK)}\s*$", re.M)
_MAKE_CALL_RE = re.compile(r"\$[({]MAKE[)}]((?:\s+[^\s;&|]+)*)")
_ELSEWHERE_FLAGS = ("-C", "-f", "--file", "--directory", "--makefile")


def logical_lines(text: str) -> list[str]:
    """The file's lines with backslash continuations joined."""
    out: list[str] = []
    pending = ""
    for line in text.splitlines():
        if line.endswith("\\"):
            pending += line[:-1] + " "
            continue
        out.append(pending + line)
        pending = ""
    if pending:
        out.append(pending)
    return out


def _is_comment(line: str) -> bool:
    return line.lstrip().startswith("#")


def rules(lines: list[str]) -> list[tuple[list[str], list[str], list[str]]]:
    """Each rule as (targets, prerequisites, recipe lines)."""
    out: list[tuple[list[str], list[str], list[str]]] = []
    for line in lines:
        if line.startswith("\t"):
            if out:
                out[-1][2].append(line)
            continue
        if not line.strip() or _is_comment(line) or _ASSIGN_RE.match(line):
            continue
        match = _RULE_RE.match(line)
        if not match:
            continue
        targets = match.group(1).split()
        deps = match.group(2).split("#", 1)[0].replace("|", " ").split()
        out.append((targets, deps, []))
    return out


def check_agent_mk(text: str) -> list[str]:
    """Every problem in the agent makefile's own text."""
    problems = []
    lines = logical_lines(text)
    for line in lines:
        if _is_comment(line):
            continue
        hit = _FORBIDDEN_RE.search(line)
        if hit:
            problems.append(
                f"`{line.strip()}` names `{hit.group(0)}`: a target the Rust "
                f"suite depends on belongs in the root Makefile, not the "
                f"excluded {AGENT_MK}"
            )
    parsed = rules(lines)
    defined = {t for targets, _, _ in parsed for t in targets if not t.startswith(".")}
    for targets, deps, recipe in parsed:
        if any(t.startswith(".") for t in targets):
            continue
        name = " ".join(targets)
        for dep in deps:
            if dep not in defined:
                problems.append(
                    f"`{name}` depends on `{dep}`, which {AGENT_MK} does not define"
                )
        for line in recipe:
            for call in _MAKE_CALL_RE.finditer(line):
                for arg in call.group(1).split():
                    if arg.split("=", 1)[0] in _ELSEWHERE_FLAGS or (
                        arg.startswith("-C") and len(arg) > 2
                    ):
                        problems.append(
                            f"`{name}` runs make with `{arg}`, a run outside {AGENT_MK}"
                        )
                    elif not arg.startswith("-") and "=" not in arg:
                        if "$" in arg or arg not in defined:
                            problems.append(
                                f"`{name}` runs `$(MAKE) {arg}`, which "
                                f"{AGENT_MK} does not define"
                            )
    return problems


def check_include(makefile: str) -> list[str]:
    """Problems with how the root Makefile pulls the agent makefile in."""
    found = _INCLUDE_RE.findall(makefile)
    if not found:
        return [f"{MAKEFILE} never includes {AGENT_MK}"]
    if any(prefix for prefix in found):
        return [
            f"{MAKEFILE} pulls in {AGENT_MK} with `-include` / `sinclude`; "
            f"use `include`, so a missing file fails the make run"
        ]
    return []


def check(root: Path) -> list[str]:
    problems = []
    for rel, fn in ((AGENT_MK, check_agent_mk), (MAKEFILE, check_include)):
        try:
            text = (root / rel).read_text(encoding="utf-8")
        except OSError as exc:
            problems.append(f"cannot read {rel}: {exc}")
            continue
        problems.extend(fn(text))
    return problems


def find_root() -> Path:
    out = subprocess.run(
        ["git", "rev-parse", "--show-toplevel"],
        stdout=subprocess.PIPE,
        check=True,
        text=True,
    ).stdout
    return Path(out.strip())


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="agent_mk_check.py",
        description=(
            f"Assert {AGENT_MK} holds nothing the Rust suite depends on, so the "
            "test workflow may skip a PR that edits only it."
        ),
    )
    parser.add_argument(
        "--root", default=None, help="checkout root (default: the git toplevel)"
    )
    args = parser.parse_args(argv)
    root = Path(args.root) if args.root else find_root()
    problems = check(root)
    if problems:
        print("\n".join(f"agent-mk-check: {p}" for p in problems), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
