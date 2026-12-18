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
- an assigned name lies outside the file's namespace (``TOOLS_`` /
  ``tools_``): a name the root reads but never assigns (``ARGS``), or one
  make takes from the environment and re-exports once assigned (``PATH``,
  ``RUSTFLAGS``), would reach the Rust suite's recipes;
- a target or assigned variable shares a name with one the root Makefile or
  another included file defines or expands, a recipe expands a variable
  assigned there, or a target is a pattern (``%``) or computed one;
- a special target other than ``.PHONY``, a special variable (``SHELL``,
  ``MAKEFLAGS`` and the like), or a directive that reaches other recipes
  (``export``, ``override``, ``vpath``, ``define``, ``include``, ``$(eval``)
  appears;
- a top-level line is neither an assignment nor a rule (a conditional or a
  bare function call), or anything runs at parse time: a ``!=`` assignment,
  ``$(file``, or any ``$(shell`` but a one-word ``command -v`` probe;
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
    r"|-?include|sinclude)(?=\s|$)"
)
_EVAL_RE = re.compile(r"\$[({]eval\b")
#: The prefixes every name this file assigns must carry: a name the root reads
#: but never assigns (``ARGS``), or one make takes from the environment and
#: re-exports once assigned (``PATH``, ``RUSTFLAGS``), cannot be listed as a
#: collision, so the file is held to its own namespace instead.
NAMESPACES = ("TOOLS_", "tools_")
#: The one parse-time shell form allowed: a ``command -v`` probe of one word,
#: as ``TOOLS_PY`` uses. Any other ``$(shell`` or ``$(file`` runs (or writes)
#: on every make invocation, the Rust jobs' included.
_ALLOWED_SHELL_RE = re.compile(r"\$\(shell command -v [\w.-]+\)")
_PARSE_TIME_RE = re.compile(r"\$[({](shell|file|guile)\b")
#: ``$(call NAME,…)``: make runs a builtin when ``call`` names one
#: (``$(call shell,…)``), so only the file's own ``tools_`` functions are
#: allowed.
_CALL_RE = re.compile(r"\$[({]call\s+([^,)}\s]*)")
_SHELL_ASSIGN_RE = re.compile(r"^[^\s:#=]+\s*!=")
_INCLUDE_RE = re.compile(r"^(-|s)?include\s+(\S+)\s*$", re.M)
_MAKE_CALL_RE = re.compile(r"\$[({]MAKE[)}]((?:\s+[^\s;&|]+)*)")
#: ``make`` as a command word: at a line start or after a shell separator.
_BARE_MAKE_RE = re.compile(r"(?:^|[\s;&|(`@])make(?:\s|$)")
#: A plain variable reference, ``$(NAME)`` / ``${NAME}`` (not a function call).
_REF_RE = re.compile(r"\$[({]([A-Za-z_][\w.-]*)[)}]")
_ELSEWHERE_FLAGS = ("-C", "-f", "--file", "--directory", "--makefile", "--eval")


def _is_comment(line: str) -> bool:
    return line.lstrip().startswith("#")


def _is_rule(line: str) -> bool:
    return bool(_RULE_RE.match(line)) and not _ASSIGN_RE.match(line)


def tag_lines(lines: list[str]) -> list[tuple[bool, str]]:
    """Each logical line as (is a recipe line, text). As make reads it, a
    tab-led line is a recipe only while a rule is open: a rule line opens one,
    blank, comment and recipe lines keep it open, any other line closes it. A
    tab-led line with no rule open is a normal makefile line (``\\tARGS :=
    x`` after an assignment assigns ``ARGS``), returned with its tabs
    stripped."""
    out: list[tuple[bool, str]] = []
    rule_open = False
    for line in lines:
        if line.startswith("\t") and rule_open:
            out.append((True, line))
            continue
        body = line.lstrip("\t")
        if body.strip() and not _is_comment(body):
            rule_open = _is_rule(body)
        out.append((False, body))
    return out


def rules(lines: list[str]) -> list[tuple[list[str], list[str], list[str]]]:
    """Each rule as (targets, prerequisites, recipe lines)."""
    out: list[tuple[list[str], list[str], list[str]]] = []
    for is_recipe, line in tag_lines(lines):
        if is_recipe:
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


#: What a makefile defines: (targets, assigned names, expanded names).
Defs = tuple[set[str], set[str], set[str]]


def definitions(text: str) -> Defs:
    """The targets a makefile defines, the names it assigns and every plain
    ``$(NAME)`` it expands."""
    lines = makefile_logical_lines(text)
    targets = {
        t for names, _, _ in rules(lines) for t in names if not t.startswith(".")
    }
    assigned: set[str] = set()
    expanded: set[str] = set()
    for is_recipe, line in tag_lines(lines):
        if _is_comment(line):
            continue
        match = _ASSIGN_RE.match(line)
        if match and not is_recipe:
            assigned.add(match.group(1))
        expanded.update(_REF_RE.findall(line))
    return targets, assigned, expanded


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
    if not _is_comment(line) and _BARE_MAKE_RE.search(_MAKE_CALL_RE.sub(" ", line)):
        problems.append(
            f"`{name}` runs a bare `make`; use `$(MAKE)` on a target {AGENT_MK} defines"
        )
    return problems


def check_agent_mk(text: str, others: Defs | None = None) -> list[str]:
    """Every problem in the agent makefile's text; ``others`` is what the root
    Makefile and its other includes define (``definitions``)."""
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
    other_targets, other_assigned, other_expanded = others or (set(), set(), set())
    for is_recipe, line in tag_lines(lines):
        if is_recipe or not line.strip() or _is_comment(line):
            continue
        directive = _DIRECTIVE_RE.match(line)
        if directive:
            problems.append(
                f"`{line.strip()}` uses `{directive.group(1)}`, which reaches "
                f"beyond {AGENT_MK}'s own recipes"
            )
        if _SHELL_ASSIGN_RE.match(line):
            problems.append(
                f"`{line.strip()}` is a `!=` assignment, a shell run on every "
                f"make invocation"
            )
        match = _ASSIGN_RE.match(line)
        if match:
            var = match.group(1)
            if var in SPECIAL_VARS or var.startswith("."):
                problems.append(
                    f"`{var}` is a special variable: it changes every recipe"
                )
            elif not var.startswith(NAMESPACES):
                problems.append(
                    f"`{var}` lies outside {AGENT_MK}'s namespace; every name "
                    f"it assigns starts with {' or '.join(NAMESPACES)}"
                )
            elif var in other_assigned | other_expanded:
                problems.append(
                    f"`{var}` is also assigned or expanded outside {AGENT_MK}; "
                    f"included last, this assignment would change it"
                )
        elif not directive and not _RULE_RE.match(line):
            problems.append(
                f"`{line.strip()}` is neither an assignment nor a rule (a "
                f"conditional or a bare function call), which the check cannot "
                f"read"
            )
    for line in lines:
        if _is_comment(line):
            continue
        if _EVAL_RE.search(line):
            problems.append(
                f"`{line.strip()}` uses `$(eval`, which the check cannot read"
            )
        parse_time = _PARSE_TIME_RE.search(_ALLOWED_SHELL_RE.sub("", line))
        if parse_time:
            problems.append(
                f"`{line.strip()}` uses `$({parse_time.group(1)}`; the only "
                f"one allowed is `$(shell command -v <word>)`"
            )
        for fn in _CALL_RE.findall(line):
            if not fn.startswith("tools_"):
                problems.append(
                    f"`{line.strip()}` calls `{fn}`; `$(call` may name only "
                    f"this file's own `tools_` functions (a builtin named by "
                    f"call runs)"
                )
        for ref in _REF_RE.findall(line):
            if ref in other_assigned:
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
            for dep in deps:
                if dep not in defined:
                    problems.append(
                        f"`.PHONY` names `{dep}`, which {AGENT_MK} does not "
                        f"define; marking an outside target phony reruns it"
                    )
            continue
        name = " ".join(targets)
        for target in targets:
            if "%" in target or "$" in target:
                problems.append(
                    f"`{target}` is a pattern or computed target, which can "
                    f"supply a recipe for a file outside {AGENT_MK}"
                )
            elif target in other_targets:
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


def other_definitions(root: Path, makefile: str) -> Defs:
    """``definitions`` over the root Makefile and every literal include but
    the agent makefile, merged; an unreadable include is skipped (its absence
    fails the make run itself)."""
    merged = definitions(makefile)
    for _, rel in _INCLUDE_RE.findall(makefile):
        if rel == AGENT_MK or "$" in rel:
            continue
        try:
            text = (root / rel).read_text(encoding="utf-8")
        except OSError:
            continue
        for acc, more in zip(merged, definitions(text)):
            acc |= more
    return merged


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
        others = other_definitions(root, texts[MAKEFILE]) if MAKEFILE in texts else None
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
