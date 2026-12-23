# cspell:word RDWR
"""Permission-rule generalization and coverage — the source of truth.

Pure-stdlib helpers behind ``allowlist.py`` (the firming and startup reader)
and ``hook_wiring.py``. Turns a just-approved tool call into the
reusable allow-rule it should have been (``generalize``), decides whether an
allowlist already covers a rule (``is_covered``), and flags the two dangerous
outcomes the safety floor forbids: a hazardous verb's bare wildcard
(``is_bareverb_wildcard``) and an interpreter or command-runner wildcard
(``interpreter_wildcard_reason``).

**The ``generalize`` half currently has no caller.** It served
``firm_last.py``, the fast-firm tool retired with the ``firm-perms`` skill on
2026-09-10; ``allowlist.py`` uses only the coverage and settings halves. It is
kept for now because the generalization rules it encodes are the ones
``docs/conventions/shell-commands.md`` states, and a caller that firms a rule
from a raw tool call would need them again — but treat it as unreferenced, not
as load-bearing.

It also owns the ``settings.local.json`` read/write pair
(``load_settings`` / ``write_settings`` / ``firm_into``) so every tool that
appends a rule does it one way — and, crucially, does it **without a prior
whole-file read** of an allowlist that can run to several hundred entries.

The generalization rules mirror ``docs/conventions/shell-commands.md``:
widen the *variable* parts (worktree tag, trailing args)
while keeping the command + subcommand prefix literal, so a rule never grants
more verb than the approval did.
"""

# cspell:word chgrp
# cspell:word rustup
# cspell:word setsid

from __future__ import annotations

import contextlib
import fcntl
import functools
import json
import os
import re
import shlex
import subprocess
import tempfile
from pathlib import Path
from urllib.parse import urlparse

# The settings file's canonical repo-relative location. Claude Code resolves it
# through a worktree to the main checkout, so this path is only ever joined
# onto `main_checkout()` — never onto the cwd.
SETTINGS_RELPATH = ".claude/settings.local.json"


def parse_worktree_list(porcelain: str) -> Path | None:
    """The worktree checked out on ``main``, parsed from
    ``git worktree list --porcelain`` output. ``None`` if there isn't one.

    Split out from the subprocess call so the parsing — which is the part that
    can actually regress on porcelain ordering or a detached worktree — is
    testable without spawning git.
    """
    current: str | None = None
    for line in porcelain.splitlines():
        if line.startswith("worktree "):
            current = line[len("worktree ") :].strip()
        elif line.strip() == "branch refs/heads/main" and current:
            return Path(current)
    return None


def main_checkout() -> Path | None:
    """The main checkout — the one worktree whose branch is ``refs/heads/main``.

    This is where ``settings.local.json`` actually lives: Claude Code resolves
    that file through a worktree to the main checkout for reads *and* writes,
    so every tool that touches the allowlist must agree on this one answer.
    It lives here rather than in each tool because two separately-written
    copies of it drifted, and the drift was a real behavioral divergence.
    """
    try:
        out = subprocess.run(
            ["git", "worktree", "list", "--porcelain"],
            capture_output=True,
            text=True,
            check=False,
        ).stdout
    except (OSError, ValueError):
        return None
    return parse_worktree_list(out)


def main_settings_path() -> Path | None:
    """``settings.local.json`` at the main checkout, or ``None``."""
    base = main_checkout()
    return None if base is None else base / SETTINGS_RELPATH


# Programs whose bare-verb wildcard (``git:*``, ``rm:*``) would grant far more
# than any single approval, so the safety floor refuses to auto-firm one without
# a subcommand kept. Two kinds live here: programs that take subcommands (``git``,
# ``cargo``) and no-subcommand programs whose *arguments* are the whole hazard
# (``rm``, ``dd``, ``chmod``, ``curl``). ``is_bareverb_wildcard`` reads this set.
#
# **This is a deny-list of hazardous programs, not a floor over every verb**, and
# that distinction has been misread. A read-only verb absent from this set —
# ``grep``, ``tail``, ``head`` — is *deliberately* out of scope: it has no
# subcommand to pin, so "keep the subcommand literal" has nothing to bite on,
# and granting the whole program grants only reading. So ``Bash(grep:*)`` is
# **acceptable by design**; the `cruft` audit not flagging it is correct, and so
# is `allowlist.py add` firming it.
#
# Recorded because a filed finding asserted the opposite — that the write path
# refuses such a rule while the audit path lets it through, making "the two
# halves of the same floor disagree". They do not: both consult this set, so
# both allow `grep:*` and both refuse `git:*`. There is no write/audit split to
# reconcile. What is true is that a bare `grep` on a log still costs *context*,
# which is a context-economy rule, not a permission one.
#
# Adding a verb here is a real decision: it makes the fast firm refuse that
# shape outright. Add one only when the whole program is hazardous.
NO_BARE_WILDCARD = {
    # subcommand-taking programs
    "git",
    "gh",
    "pnpm",
    "npm",
    "npx",
    "yarn",
    "cargo",
    "rustup",
    "docker",
    "kubectl",
    "make",
    "anchor",
    "solana",
    "brew",
    "pip",
    "pip3",
    "apt",
    "apt-get",
    "systemctl",
    "go",
    "terraform",
    # no-subcommand programs whose args are the hazard
    "rm",
    "kill",
    "pkill",
    "dd",
    "chmod",
    "chown",
    "chgrp",
    "cp",
    "mv",
    "ln",
    "tee",
    "rsync",
    "scp",
    "curl",
    "wget",
    "ssh",
    "shred",
    "truncate",
}

# Command-runners / wrappers whose real verb is a *child* command they prefix —
# firming the runner (``Bash(sudo:*)``, ``Bash(env:*)``, ``Bash(xargs:*)``)
# grants arbitrary execution, and reconstructing the child safely is more than a
# fast firm should attempt. Refuse them outright (like ``cd`` / ``jq``).
_COMMAND_RUNNERS = {
    "sudo",
    "doas",
    "env",
    "xargs",
    "nohup",
    "nice",
    "timeout",
    "time",
    "watch",
    "stdbuf",
    "command",
    "setsid",
}

# Programs that never reduce to a safe rule at all.
_REFUSE_PROGRAMS = {"cd", "jq"} | _COMMAND_RUNNERS

# Interpreters: firm the *script path* they run, not a bare ``python3:*`` (which
# would subsume ``python3 -c '<arbitrary>'`` — the inline-code shape refused
# below). Any leading flag (``-c`` / ``-m`` / ``-e`` / …) can't reduce safely.
_INTERPRETERS = {
    "python",
    "python3",
    "node",
    "deno",
    "bun",
    "ruby",
    "perl",
    "bash",
    "sh",
    "zsh",
}

# Value-taking flags that name a *stable* path/dir, so they stay in the literal
# prefix with their value (``git -C <path> <sub>``, ``pnpm --dir frontend <sub>``).
_VALUE_FLAGS = {"-C", "--dir"}

# A worktree path segment: `.claude/worktrees/<tag>` -> `.claude/worktrees/*`.
_WORKTREE_RE = re.compile(r"(\.claude/worktrees/)[^/\s]+")

# Shell compound / redirect operators — a newline is a real separator too, so a
# multi-line command is a compound. (Command substitution is checked separately,
# before quotes are stripped.)
_OPERATOR_RE = re.compile(r"\|\||&&|<<|[|;<>&\n\r]")


def collapse_worktree_tags(text: str) -> str:
    """Replace any ``.claude/worktrees/<tag>`` segment with ``.claude/worktrees/*``."""
    return _WORKTREE_RE.sub(r"\1*", text)


def _has_compound(command: str) -> bool:
    """Whether the command carries a shell compound / redirect that can't reduce
    to an allow-rule. Command substitution (backtick, ``$(``) counts even inside
    quotes; the other operators are checked after quoted spans are removed, so a
    quoted ``;`` or ``|`` in a message is not a false positive.
    """
    if "`" in command or "$(" in command:
        return True
    stripped = re.sub(r"'[^']*'", "", command)
    stripped = re.sub(r'"[^"]*"', "", stripped)
    return bool(_OPERATOR_RE.search(stripped))


def _is_subcommand_word(token: str) -> bool:
    """A stable subcommand word: two-plus lowercase ASCII letters and hyphens,
    no digits — so ``status`` / ``rev-parse`` qualify but ``-A`` / ``eng-1`` /
    ``HEAD`` do not.
    """
    return bool(re.fullmatch(r"[a-z][a-z-]+", token))


def _stable_head(rest: list[str]) -> list[str]:
    """The run of leading tokens (after the program) that belong in the literal
    prefix: value-flags with their value, global long-options that precede the
    subcommand (``git --no-pager <sub>``), and subcommand words. Stops at the
    first token that looks like a variable argument.
    """
    kept: list[str] = []
    i = 0
    seen_subcommand = False
    while i < len(rest):
        tok = rest[i]
        if tok in _VALUE_FLAGS and i + 1 < len(rest):
            kept.append(tok)
            kept.append(rest[i + 1])
            i += 2
            continue
        # A global long-option before the subcommand (e.g. `git --no-pager diff`)
        # must stay in the literal prefix, or the rule won't match the command.
        if not seen_subcommand and tok.startswith("--") and "=" not in tok:
            kept.append(tok)
            i += 1
            continue
        if _is_subcommand_word(tok):
            kept.append(tok)
            seen_subcommand = True
            i += 1
            continue
        break
    return kept


def generalize_bash(command: str) -> str | None:
    """Generalize a Bash command into a ``Bash(<prefix>:*)`` rule, or ``None`` if
    the command can't reduce to a safe rule (a compound/redirect, a ``cd``, a
    ``jq``, a command-runner like ``sudo`` / ``env``, or an interpreter
    inline-code one-liner). A runner's lookup (``command -v pnpm``) is the
    one runner form kept, as ``Bash(command -v:*)``.
    """
    command = command.strip()
    if not command or _has_compound(command):
        return None
    try:
        tokens = shlex.split(command)
    except ValueError:
        return None
    if not tokens:
        return None
    prog = tokens[0]
    if is_runner_lookup(prog, tokens[1:]):
        return _live_bash_rule(f"{prog} {tokens[1]}")
    if prog in _REFUSE_PROGRAMS:
        return None
    if prog in _INTERPRETERS:
        # Keep the script path; refuse inline-code / module / bare-REPL forms
        # (any leading flag), which can't reduce to a rule narrower than the
        # whole interpreter.
        if len(tokens) >= 2 and not tokens[1].startswith("-"):
            return _live_bash_rule(f"{prog} {tokens[1]}")
        return None
    return _live_bash_rule(" ".join([prog, *_stable_head(tokens[1:])]))


def _live_bash_rule(literal: str) -> str | None:
    """``Bash(<literal>:*)``, or ``None`` if that rule would be a dead glob.

    Worktree tags are **not** collapsed here, unlike a file-access rule: in a
    ``:*`` rule only the trailing ``:*`` is a glob, so a collapsed
    ``.claude/worktrees/*`` segment is a literal star that no command carries.
    Every worktree rule this used to mint was dead on arrival (31 of them
    reached the allowlist, each warned about at every startup). The exact path
    is the only form that matches; it goes stale with its worktree, which
    ``cruft`` already reports as ``machine-path-stale``.
    """
    rule = f"Bash({literal}:*)"
    return None if is_dead_glob(rule) else rule


def _make_verbatim_bash(command: str) -> str | None:
    """The exact-mode rule for a Bash command: the command verbatim. ``None``
    for a compound, a program that can't be firmed even verbatim, or a command
    carrying a literal ``*`` (which the rule would read as a dead glob).
    """
    command = command.strip()
    if not command or _has_compound(command):
        return None
    words = command.split()
    if words[0] in _REFUSE_PROGRAMS and not is_runner_lookup(words[0], words[1:]):
        return None
    return _live_bash_rule(command)


def _webfetch_rule(tool_input: dict) -> str | None:
    url = tool_input.get("url")
    if not isinstance(url, str) or not url:
        return None
    host = urlparse(url).hostname
    return f"WebFetch(domain:{host})" if host else None


def _path_rule(tool_name: str, tool_input: dict) -> str | None:
    """A file-access rule (``Read(...)`` etc.) with worktree tags collapsed."""
    path = tool_input.get("file_path") or tool_input.get("notebook_path")
    if not isinstance(path, str) or not path:
        return None
    return f"{tool_name}({collapse_worktree_tags(path)})"


def generalize(tool_name: str, tool_input: dict, exact: bool = False) -> str | None:
    """The reusable allow-rule a tool call should have been, or ``None`` if the
    call can't reduce to one.

    ``exact`` keeps a Bash command verbatim (still collapsing worktree tags)
    instead of widening it to the subcommand prefix; the other tool kinds have a
    single canonical rule either way.
    """
    if not isinstance(tool_input, dict):
        tool_input = {}
    if tool_name == "Bash":
        command = tool_input.get("command", "")
        if not isinstance(command, str):
            return None
        return _make_verbatim_bash(command) if exact else generalize_bash(command)
    if tool_name == "WebFetch":
        return _webfetch_rule(tool_input)
    if tool_name == "Skill":
        name = tool_input.get("skill") or tool_input.get("name")
        return f"Skill({name})" if isinstance(name, str) and name else None
    if tool_name.startswith("mcp__"):
        # MCP tool permissions are keyed by the tool name itself, no args.
        return tool_name
    if tool_name in {"Read", "Edit", "Write", "NotebookEdit"}:
        return _path_rule(tool_name, tool_input)
    return None


def _split_rule(rule: str) -> tuple[str, str] | None:
    """Split ``Tool(inner)`` into ``(tool, inner)``; ``None`` if not that shape."""
    match = re.fullmatch(r"([A-Za-z_][\w]*)\((.*)\)", rule, re.DOTALL)
    if not match:
        return None
    return match.group(1), match.group(2)


def _bash_prefix(inner: str) -> str:
    """The literal command prefix of a Bash rule inner, dropping a trailing
    ``:*`` or `` *`` (the canonical any-args markers, which are equivalent).
    """
    if inner.endswith(":*"):
        return inner[:-2]
    if inner.endswith(" *"):
        return inner[:-2]
    return inner


def _glob_to_regex(glob: str) -> re.Pattern:
    """Translate a permission glob (``*`` = any run without ``/``-crossing for a
    single star, ``**`` = any run) into an anchored regex. A conservative
    approximation good enough for subsumption checks.
    """
    out = []
    i = 0
    while i < len(glob):
        ch = glob[i]
        if ch == "*":
            if glob[i : i + 2] == "**":
                out.append(".*")
                i += 2
                continue
            out.append("[^/]*")
            i += 1
            continue
        out.append(re.escape(ch))
        i += 1
    return re.compile("^" + "".join(out) + "$", re.DOTALL)


def is_dead_glob(rule: str) -> bool:
    """Whether a Bash rule mixes a mid-pattern ``*`` with the trailing ``:*``.

    The harness treats ``*`` as a glob only in that trailing position; anywhere
    further left it is a literal character, so a rule like
    ``Bash(git -C /r/.claude/worktrees/* status:*)`` matches only a command
    carrying that literal star — in practice, none (Claude Code warns about
    each one at startup). File-access rules are unaffected: their ``*`` /
    ``**`` really are globs. A non-string entry is not a rule and is not dead.

    Probed on Claude Code 2.1.337 (12-06), a headless ``dontAsk`` run whose
    only allow rule came from ``--settings``, against ``cksum -o 1 README.md``:
    no rule and ``Bash(cksum -o * README.md:*)`` were both denied, while
    ``Bash(cksum -o 1 README.md:*)`` and ``Bash(cksum -o * README.md)`` (no
    trailing marker) both ran. So the documented any-position ``*`` holds only
    without the ``:*`` suffix, which is the form this function leaves live and
    :func:`_bash_glob_covers` matches.
    """
    if not isinstance(rule, str):
        return False
    parsed = _split_rule(rule)
    if parsed is None or parsed[0] != "Bash":
        return False
    inner = parsed[1]
    return inner.endswith(":*") and "*" in inner[:-2]


def _bash_glob_covers(
    pattern: str, inner: str, new_prefix: str, takes_args: bool
) -> bool:
    """Whether a Bash glob rule (a ``*`` the trailing-wildcard strip left in
    place, as in ``python3 .claude/tools/*``) grants every command ``inner``
    does. A ``*`` there matches any text, spaces included (Claude Code's
    permissions docs), so a pattern ending in ``*`` absorbs the candidate's
    trailing arguments too, as does a stripped trailing ``:*`` / `` *``
    marker (``takes_args``, at a space); any other pattern covers only a
    literal candidate it matches whole."""
    body = ".*".join(re.escape(part) for part in pattern.split("*"))
    if pattern.endswith("*"):
        return re.fullmatch(body, new_prefix, re.DOTALL) is not None
    if takes_args:
        return re.fullmatch(body + "(?: .*)?", new_prefix, re.DOTALL) is not None
    return "*" not in inner and re.fullmatch(body, inner, re.DOTALL) is not None


def is_covered(rule: str, allow_rules: list[str]) -> bool:
    """Whether ``rule`` is already granted by ``allow_rules`` — by an exact
    match, or by a broader existing rule that subsumes it.

    Subsumption handled: a Bash rule whose literal prefix is a prefix of the new
    rule's (an existing ``Bash(git:*)`` covers ``Bash(git status:*)``); a
    file-access glob that matches the new rule's path; and an exact match for the
    verbatim rule kinds (WebFetch / mcp / Skill).

    A stored :func:`is_dead_glob` rule covers **nothing**, not even its exact
    twin: it matches no real command, so reporting it as coverage was a false
    answer that kept the live rule from ever being firmed.

    A stored :func:`interpreter_wildcard_reason` rule covers nothing either:
    ``Bash(python3 *)`` must not stop a narrow ``python3 <script>`` rule from
    being firmed beneath it, or the blanket could never be removed without
    re-prompting every script. (A bare-verb ``git:*`` still counts as
    coverage; ``cruft`` flags it on its own.)
    """
    allow_rules = [
        r
        for r in allow_rules
        if not is_dead_glob(r) and interpreter_wildcard_reason(r) is None
    ]
    if rule in allow_rules:
        return True
    parsed = _split_rule(rule)
    if parsed is None:
        return False
    tool, inner = parsed

    if tool == "Bash":
        new_prefix = _bash_prefix(inner)
        for existing in allow_rules:
            ex = _split_rule(existing)
            if ex is None or ex[0] != "Bash":
                continue
            ex_prefix = _bash_prefix(ex[1])
            if new_prefix == ex_prefix or new_prefix.startswith(ex_prefix + " "):
                return True
            takes_args = ex[1].endswith((":*", " *"))
            if "*" in ex_prefix and _bash_glob_covers(
                ex_prefix, inner, new_prefix, takes_args
            ):
                return True
        return False

    if tool in {"Read", "Edit", "Write", "NotebookEdit"}:
        for existing in allow_rules:
            ex = _split_rule(existing)
            if ex is None or ex[0] != tool:
                continue
            if "*" in ex[1] and _glob_to_regex(ex[1]).match(inner):
                return True
        return False

    return False


def is_bareverb_wildcard(rule: str) -> bool:
    """Whether the rule is an over-broad bare-verb wildcard the safety floor
    forbids — a single hazardous program reduced to ``prog:*`` / ``prog *`` with
    no subcommand kept (``git:*``, ``pnpm:*``, ``rm:*``, ``curl:*``).
    """
    parsed = _split_rule(rule)
    if parsed is None or parsed[0] != "Bash":
        return False
    prefix = _bash_prefix(parsed[1]).strip()
    return prefix in NO_BARE_WILDCARD


# The interpreter-class floor. `NO_BARE_WILDCARD` names hazardous *verbs*; an
# interpreter or command runner is a hazard of a different kind — its argument
# is arbitrary code — so a wildcard on one grants every program at once. The
# live case was `Bash(python3 *)` in the shared allowlist: neither `add` nor
# `cruft` saw it, because the two sets below were read only by
# `generalize_bash`. `interpreter_wildcard_reason` is the one classifier, and it
# is pattern-only (no guard import, no file read; the one git call, resolving
# the main checkout, refuses when it fails), so it has no fail-open path.
#
# There is no ratified-exception mechanism for this class, by decision.

#: The only directory wildcards an interpreter rule may carry: the committed
#: code directories, relative or under the main checkout.
COMMITTED_CODE_DIRS = (".claude/tools/", ".claude/hooks/")

#: Flags that run no code. `-n` (parse only) is a shell's; the rest are any's.
_NON_EXECUTING_FLAGS = {"--version", "-V"}
_SHELL_PARSE_ONLY = ("sh", "bash", "zsh")

#: Runner flags that only look a program up and run nothing: `command -v`
#: prints where a name resolves, `command -V` describes it. Every other form
#: of a runner stays refused.
_RUNNER_LOOKUP_FLAGS = {"command": {"-v", "-V"}}


def is_runner_lookup(prog: str, args: list[str]) -> bool:
    """Whether ``prog args`` is a runner's lookup-only form (``command -v``).

    Only the first argument decides: the words after a lookup flag are names
    to resolve, never a child command, so ``command -v:*`` grants no code.
    Only the ``:*`` marker comes off the flag: ``-v*`` is a glob that also
    matches other flags, and stays refused.
    """
    if not args:
        return False
    flag = args[0][:-2] if args[0].endswith(":*") else args[0]
    return flag in _RUNNER_LOOKUP_FLAGS.get(prog, ())


#: Roots an interpreter must never run a script from: anything there is
#: session-written code nobody has reviewed.
#: Each with its macOS real path, since a script can be named by either.
_TEMP_ROOTS = ("/tmp", "/private/tmp", "/var/folders", "/private/var/folders")

#: The per-worktree task scratch directory (git-ignored, session-written), as
#: a path segment: it is named relative to a checkout or under one, so it is
#: matched anywhere in the token rather than as a root.
_SCRATCH_DIR = ".claude/scratch/"

_UNSET = object()


@functools.lru_cache(maxsize=1)
def _main_checkout_text() -> str | None:
    base = main_checkout()
    return None if base is None else str(base)


_ENV_ASSIGNMENT_RE = re.compile(r"[A-Za-z_]\w*=")


def interpreter_class(words: list[str]) -> tuple[str, list[str]] | None:
    """``(program, rest)`` when ``words`` lead with an interpreter or runner.

    Leading ``NAME=value`` assignments are skipped (``FOO=1 python3 x``), the
    program is read by basename (``/usr/bin/python3``), and a versioned name
    counts as its interpreter (``python3.12``), so none of the three slips
    past the floor.
    """
    i = 0
    while i < len(words) and _ENV_ASSIGNMENT_RE.match(words[i]):
        i += 1
    if i >= len(words):
        return None
    name = os.path.basename(words[i].rstrip(":*"))
    if name not in _INTERPRETERS and name not in _COMMAND_RUNNERS:
        name = re.sub(r"[\d.]+$", "", name)
        if name not in _INTERPRETERS:
            return None
    return name, words[i + 1 :]


def is_temp_path(token: str) -> bool:
    """Whether ``token`` sits under a temp or scratchpad root, or in a task
    scratch directory (``.claude/scratch/``, relative or absolute)."""
    if "scratchpad" in token:
        return True
    # The trailing slash makes the bare directory (`--out .claude/scratch`)
    # match the same segment as a file under it.
    slashed = token if token.endswith("/") else token + "/"
    if slashed.removeprefix("./").startswith(_SCRATCH_DIR) or (
        "/" + _SCRATCH_DIR in slashed
    ):
        return True
    return any(token == root or token.startswith(root + "/") for root in _TEMP_ROOTS)


def _committed_dir(path: str, base: str | None) -> bool:
    """Whether ``path`` (ending ``/``) is a committed code directory."""
    if path in COMMITTED_CODE_DIRS:
        return True
    if base is None:
        return False
    return any(path == f"{base.rstrip('/')}/{d}" for d in COMMITTED_CODE_DIRS)


def interpreter_wildcard_reason(rule: str, main_checkout_dir=_UNSET) -> str | None:
    """The refused form ``rule`` takes, or ``None`` if it is not refused.

    Only an **interpreter-class** rule — a ``Bash(...)`` rule whose first word
    is in ``_INTERPRETERS`` or ``_COMMAND_RUNNERS`` — can be refused here; every
    other rule returns ``None`` (``Bash(grep:*)`` is unaffected). The allowed
    forms are a committed code directory (``python3 .claude/tools/*``), an
    exact script with no :func:`is_temp_path` word, a non-executing flag
    (``zsh -n:*``, ``--version``, ``-V``), a runner's lookup (``command -v:*``,
    ``command -V:*``), and a fully literal command (``xargs basename -a``).

    ``main_checkout_dir`` names the main checkout for the absolute directory
    form; left unset, it is resolved (once, through git) only when a rule
    actually carries an absolute committed-directory path.
    """
    parsed = _split_rule(rule.strip()) if isinstance(rule, str) else None
    if parsed is None or parsed[0] != "Bash":
        return None
    inner = parsed[1].strip()
    words = inner.split()
    # A `*` before the script word is checked before the class lookup: it can
    # stand for an interpreter (`pyth*n3`, `/*/python3`) or for a whole
    # command (`FOO=* python3 x.py` matches `FOO=1 python3 -c '…' python3
    # x.py`), so the first word alone cannot place the rule outside the class.
    i = 0
    while i < len(words) and _ENV_ASSIGNMENT_RE.match(words[i]):
        if "*" in words[i]:
            return "wildcard in a leading assignment — can stand for any command"
        i += 1
    if i < len(words):
        # Only the `:*` marker is stripped: a bare trailing star on the word
        # (`py*`) is a glob over program names, and `py*` matches `python3`.
        program = words[i][:-2] if words[i].endswith(":*") else words[i]
        if not program or "*" in program:
            return "wildcard in the program word — can match an interpreter"
    lead = interpreter_class(words)
    if lead is None:
        return None
    prog, rest = lead
    runner = prog in _COMMAND_RUNNERS
    if runner and is_runner_lookup(prog, rest):
        return None  # a lookup (`command -v`) runs nothing
    if any(is_temp_path(tok.rstrip(":*")) for tok in rest):
        return "interpreter script under a temp or scratchpad root"
    if "*" not in inner:
        return None  # fully literal: exactly one command
    # Only the trailing `:*` / ` *` marker comes off: a star stuck to the
    # script word (`scripts/x*`) is a glob over scripts, judged below.
    head = _bash_prefix(inner).strip().split()
    _, args = interpreter_class(head) or (prog, [])
    if not args:
        kind = "command-runner" if runner else "interpreter"
        return f"bare {kind} wildcard — grants arbitrary code ({prog} *)"
    if runner:
        return "command runner with a trailing wildcard — grants any child command"
    script = args[0]
    if script.startswith("-"):
        non_executing = script in _NON_EXECUTING_FLAGS or (
            script == "-n" and prog in _SHELL_PARSE_ONLY
        )
        if non_executing and len(args) == 1:
            return None
        return f"flag-led interpreter wildcard ({prog} {script}) — runs inline code"
    if "*" in script or script.endswith("/"):
        directory = script.rstrip("*")
        if directory.endswith("/") and len(args) == 1:
            if directory.startswith("/"):
                base = (
                    _main_checkout_text()
                    if main_checkout_dir is _UNSET
                    else main_checkout_dir
                )
            else:
                base = None
            if _committed_dir(directory, base):
                return None
        return (
            "interpreter directory or script glob outside .claude/tools/ and "
            ".claude/hooks/ — grants every script it matches"
        )
    return None


class SettingsError(Exception):
    """The settings file exists but can't be safely rewritten."""


def load_settings(path: Path) -> tuple[dict, list[str]]:
    """Load a settings.local.json into ``(settings_dict, allow_list)``.

    A **missing** file yields empty scaffolding so a first firm can create it. A
    file that exists but does not parse raises :class:`SettingsError` instead of
    scaffolding — otherwise a stray trailing comma, or a mistyped ``--settings``
    pointing at some other JSON, would be silently *replaced* by a fresh
    ``{"permissions": {"allow": […]}}`` document, destroying whatever was there.
    The file is git-ignored, so there would be nothing to restore from.
    """
    try:
        raw = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return {}, []
    except OSError as exc:
        raise SettingsError(f"cannot read {path}: {exc}") from exc
    if not raw.strip():
        return {}, []
    try:
        settings = json.loads(raw)
    except ValueError as exc:
        raise SettingsError(
            f"{path} exists but is not valid JSON ({exc}) — refusing to "
            f"overwrite it; fix or move it by hand"
        ) from exc
    if not isinstance(settings, dict):
        raise SettingsError(
            f"{path} is valid JSON but not an object — refusing to overwrite it"
        )
    allow = settings.get("permissions", {}).get("allow")
    if not isinstance(allow, list):
        allow = []
    return settings, allow


def write_settings(path: Path, settings: dict, allow: list[str]) -> None:
    """Write the settings file **atomically**, owner-only.

    A plain ``write_text`` truncates before writing, so an interrupt or a full
    disk between truncate and flush would leave an empty or half-written
    allowlist — and since the file is git-ignored there is no copy to recover
    from. Writing a sibling temp file and ``os.replace``-ing it makes the swap
    atomic: a reader sees either the old file or the new one, never a partial.

    The mode is ``0o600`` because the file holds local configuration (extra
    directories, machine paths, any ``env`` block) and is the authority for this
    agent's own permissions.
    """
    settings.setdefault("permissions", {})
    settings["permissions"]["allow"] = allow
    path.parent.mkdir(parents=True, exist_ok=True)
    body = json.dumps(settings, indent=2, ensure_ascii=False) + "\n"

    # A UNIQUE temp name per write: a fixed `<name>.tmp` was shared by every
    # concurrent writer, so one could rename another's half-written file into
    # place. `mkstemp` creates it 0o600 already.
    fd, tmp_name = tempfile.mkstemp(
        prefix=path.name + ".", suffix=".tmp", dir=path.parent
    )
    tmp = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(body)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    except BaseException:
        # Never leave the temp file behind to be mistaken for real settings.
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def firm_into(path: Path, rule: str) -> bool:
    """Add ``rule`` to a settings file's allow array if not already covered.
    Returns whether the file was changed.

    Writes **without** any caller having to read the file first, which is the
    whole point: an ``Edit`` requires a prior ``Read``, and reading a
    several-hundred-entry ``settings.local.json`` into context to append one line
    is exactly the cost this tool family exists to avoid.

    The read-modify-write runs under :func:`settings_lock`, so parallel adds —
    from one session or from several worktrees sharing the one file — cannot
    lose each other's rules.
    """
    with settings_lock(path):
        settings, allow = load_settings(path)
        if is_covered(rule, allow):
            return False
        # Drop any existing entry the new (broader) rule now subsumes, so firming a
        # generalized rule doesn't leave the redundant narrower ones behind.
        allow = [r for r in allow if not is_covered(r, [rule])]
        allow.append(rule)
        write_settings(path, settings, allow)
        return True


@contextlib.contextmanager
def settings_lock(path: Path):
    """Hold an exclusive ``flock`` on ``path``'s sidecar ``<name>.lock``.

    Every load-mutate-write of the settings file takes it. The atomic rename
    alone stops a torn file, not a lost update: two writers that both read the
    old array each write back their own one-rule addition, and the second
    rename silently drops the first rule. The lock lives on a sidecar, never on
    the settings file itself, because the rename replaces that file's inode and
    a lock on the old inode would guard nothing. Blocks until it is free; the
    critical section is a JSON load and write, milliseconds long.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    # Resolved, so two spellings of one file (a symlinked or relative
    # `--settings`) take the same sidecar and actually exclude each other.
    real = path.resolve()
    lock_path = real.with_name(real.name + ".lock")
    fd = os.open(lock_path, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)  # closing the descriptor releases the lock
