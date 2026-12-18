#!/usr/bin/env python3
# cspell:word sinclude
# cspell:word endef
# cspell:word GNUMAKEFLAGS
# cspell:word MFLAGS
# cspell:word MAKEFILES
# cspell:word MAKELEVEL
# cspell:word MAKEOVERRIDES
"""Keep the agent-tooling makefile out of the Rust suite's reach.

``.claude/make/agent.mk`` sits under ``.claude/``, a tree the test workflow's
Detect changes filter excludes, so a PR that edits only it skips the Rust
suite's heavy steps. That is safe only while nothing the Rust suite depends on
lives there, and the file is included last, so a definition there wins over
the root Makefile's. This check is what keeps the filter fail-closed: it fails
when

- a non-comment line of the file names cargo, anchor or nextest (any case,
  inside a longer word too, so a variable such as ``CARGO_TARGET`` counts);
  physical lines are scanned, so a backslash-continued comment hides nothing;
- a target or assigned variable shares a name with one the root Makefile or
  another included file defines, or a recipe expands such a variable (a
  redefinition, an added prerequisite or a borrowed value would reach the
  Rust suite's targets);
- a special target other than ``.PHONY``, a special variable (``SHELL``,
  ``MAKEFLAGS`` and the like), or a directive that reaches other recipes
  (``export``, ``override``, ``vpath``, ``define``, ``include``, ``$(eval``)
  appears;
- a rule's prerequisite is a target the file does not define;
- a recipe runs make other than ``$(MAKE)`` on a target the file defines: a
  bare ``make``, an undefined or computed target, or ``-C`` / ``-f`` /
  ``--eval`` (a make run somewhere else);
- the root Makefile does not pull this file and ``node/node.mk`` in with a
  plain ``include`` (a ``-include`` or ``sinclude`` would let a missing file
  pass silently).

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

from review_diff import makefile_logical_lines

AGENT_MK = ".claude/make/agent.mk"  # store-writes: ok (read only)
MAKEFILE = "Makefile"
#: The files the root Makefile must pull in with a plain ``include``.
REQUIRED_INCLUDES = (AGENT_MK, "node/node.mk")

#: Substrings no non-comment line may carry, matched case-insensitively.
FORBIDDEN = ("cargo", "anchor", "nextest")
#: Variables whose value changes how make runs every recipe.
SPECIAL_VARS = frozenset(
    {
        "SHELL",
        "MAKEFLAGS",
        "GNUMAKEFLAGS",
        "MFLAGS",
        "MAKEFILES",
        "MAKE",
        "MAKELEVEL",
        "MAKEOVERRIDES",
        "VPATH",
        "SUFFIXES",
    }
)

_FORBIDDEN_RE = re.compile("|".join(FORBIDDEN), re.IGNORECASE)
#: A rule line: targets, one colon (not an assignment's ``:=`` / ``::=``),
#: prerequisites.
_RULE_RE = re.compile(r"^([^\t#=:][^=:]*?)\s*::?(?!=)(.*)$")
#: A variable assignment, every flavor (``=``, ``:=``, ``::=``, ``:::=``,
#: ``?=``, ``+=``, ``!=``), optionally exported or overridden; group 1 is
#: the name.
_ASSIGN_RE = re.compile(
    r"^(?:(?:export|override|private)\s+)*([^\s:#=]+)\s*(?::{1,3}=|[?+!]?=)"
)
_DIRECTIVE_RE = re.compile(
    r"^\s*(export|unexport|override|private|vpath|define|endef|undefine"
    r"|-?include|sinclude)\b"
)
_EVAL_RE = re.compile(r"\$[({]eval\b")
_INCLUDE_RE = re.compile(r"^(-|s)?include\s+(\S+)\s*$", re.M)
_MAKE_CALL_RE = re.compile(r"\$[({]MAKE[)}]((?:\s+[^\s;&|]+)*)")
#: ``make`` as a command word: at a line start or after a shell separator.
_BARE_MAKE_RE = re.compile(r"(?:^|[\s;&|(`@])make(?:\s|$)")
#: A plain variable reference, ``$(NAME)`` / ``${NAME}`` (not a function call).
_REF_RE = re.compile(r"\$[({]([A-Za-z_][\w.-]*)[)}]")
_ELSEWHERE_FLAGS = ("-C", "-f", "--file", "--directory", "--makefile", "--eval")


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


def definitions(text: str) -> tuple[set[str], set[str]]:
    """The (targets, assigned variable names) a makefile defines."""
    lines = makefile_logical_lines(text)
    targets = {
        t for names, _, _ in rules(lines) for t in names if not t.startswith(".")
    }
    variables = set()
    for line in lines:
        match = _ASSIGN_RE.match(line)
        if match and not line.startswith("\t"):
            variables.add(match.group(1))
    return targets, variables


def _make_problems(name: str, line: str, defined: set[str]) -> list[str]:
    problems = []
    for call in _MAKE_CALL_RE.finditer(line):
        for arg in call.group(1).split():
            flag = arg.split("=", 1)[0]
            attached = len(arg) > 2 and arg[:2] in ("-C", "-f")
            if flag in _ELSEWHERE_FLAGS or attached:
                problems.append(
                    f"`{name}` runs make with `{arg}`, a run outside {AGENT_MK}"
                )
            elif not arg.startswith("-") and "=" not in arg:
                if "$" in arg or arg not in defined:
                    problems.append(
                        f"`{name}` runs `$(MAKE) {arg}`, which {AGENT_MK} "
                        f"does not define"
                    )
    if _BARE_MAKE_RE.search(_MAKE_CALL_RE.sub(" ", line)):
        problems.append(
            f"`{name}` runs a bare `make`; use `$(MAKE)` on a target {AGENT_MK} defines"
        )
    return problems


def check_agent_mk(
    text: str,
    others: tuple[set[str], set[str]] = (set(), set()),
) -> list[str]:
    """Every problem in the agent makefile's text; ``others`` is the
    (targets, variables) the root Makefile and its other includes define."""
    problems = []
    for line in text.splitlines():
        if _is_comment(line):
            continue
        hit = _FORBIDDEN_RE.search(line)
        if hit:
            problems.append(
                f"`{line.strip()}` names `{hit.group(0)}`: a target the Rust "
                f"suite depends on belongs in the root Makefile, not the "
                f"excluded {AGENT_MK}"
            )
    lines = makefile_logical_lines(text)
    other_targets, other_vars = others
    for line in lines:
        if line.startswith("\t") or _is_comment(line):
            continue
        directive = _DIRECTIVE_RE.match(line)
        if directive:
            problems.append(
                f"`{line.strip()}` uses `{directive.group(1)}`, which reaches "
                f"beyond {AGENT_MK}'s own recipes"
            )
        match = _ASSIGN_RE.match(line)
        if match:
            var = match.group(1)
            if var in SPECIAL_VARS or var.startswith("."):
                problems.append(
                    f"`{var}` is a special variable: it changes every recipe"
                )
            elif var in other_vars:
                problems.append(
                    f"`{var}` is also assigned outside {AGENT_MK}; included "
                    f"last, this assignment would override it"
                )
    for line in lines:
        if not _is_comment(line) and _EVAL_RE.search(line):
            problems.append(
                f"`{line.strip()}` uses `$(eval`, which the check cannot read"
            )
        for ref in _REF_RE.findall(line):
            if ref in other_vars:
                problems.append(
                    f"`{line.strip()}` expands `$({ref})`, which is assigned "
                    f"outside {AGENT_MK}"
                )
    parsed = rules(lines)
    defined = {t for targets, _, _ in parsed for t in targets if not t.startswith(".")}
    for targets, deps, recipe in parsed:
        special = [t for t in targets if t.startswith(".") and t != ".PHONY"]
        if special:
            problems.append(
                f"`{' '.join(special)}` is a special target: it changes every recipe"
            )
        if ".PHONY" in targets:
            continue
        name = " ".join(targets)
        for target in targets:
            if target in other_targets:
                problems.append(
                    f"`{target}` is also a target outside {AGENT_MK}; included "
                    f"last, this rule would change it"
                )
        for dep in deps:
            if dep not in defined:
                problems.append(
                    f"`{name}` depends on `{dep}`, which {AGENT_MK} does not define"
                )
        for line in recipe:
            problems.extend(_make_problems(name, line, defined))
    return problems


def check_include(makefile: str) -> list[str]:
    """Problems with how the root Makefile pulls the required files in."""
    found: dict[str, list[str]] = {}
    for prefix, rel in _INCLUDE_RE.findall(makefile):
        found.setdefault(rel, []).append(prefix)
    problems = []
    for rel in REQUIRED_INCLUDES:
        if rel not in found:
            problems.append(f"{MAKEFILE} never includes {rel}")
        elif any(found[rel]):
            problems.append(
                f"{MAKEFILE} pulls in {rel} with `-include` / `sinclude`; use "
                f"`include`, so a missing file fails the make run"
            )
    return problems


def other_definitions(root: Path, makefile: str) -> tuple[set[str], set[str]]:
    """The targets and variables the root Makefile and every literal include
    but the agent makefile define; an unreadable include is skipped (its
    absence fails the make run itself)."""
    targets, variables = definitions(makefile)
    for _, rel in _INCLUDE_RE.findall(makefile):
        if rel == AGENT_MK or "$" in rel:
            continue
        try:
            text = (root / rel).read_text(encoding="utf-8")
        except OSError:
            continue
        more_targets, more_vars = definitions(text)
        targets |= more_targets
        variables |= more_vars
    return targets, variables


def check(root: Path) -> list[str]:
    problems = []
    texts = {}
    for rel in (MAKEFILE, AGENT_MK):
        try:
            texts[rel] = (root / rel).read_text(encoding="utf-8")
        except OSError as exc:
            problems.append(f"cannot read {rel}: {exc}")
    if MAKEFILE in texts:
        problems.extend(check_include(texts[MAKEFILE]))
    if AGENT_MK in texts:
        others = (
            other_definitions(root, texts[MAKEFILE])
            if MAKEFILE in texts
            else (set(), set())
        )
        problems.extend(check_agent_mk(texts[AGENT_MK], others))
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
