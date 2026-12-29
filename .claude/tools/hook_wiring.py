#!/usr/bin/env python3
"""hook_wiring.py — report committed guard hooks that cannot fire, and iTerm drift.

Scope is the **guard** hooks: every ``.py`` under ``.claude/hooks/``, so read
every "every committed hook" claim about this tool — here or in the
conventions — as *every committed guard hook*. The iTerm2 tab-color scripts
under ``.claude/scripts/`` get a separate, narrower check (see "iTerm pointer
drift" below): their *wiring* is not inspected, only whether the deployed
files are still links into the checkout.

A guard script under ``.claude/hooks/`` does **nothing** until a hook
entry in a settings file points at it. The scripts are committed; the wiring
deliberately is not (``settings.json`` and ``settings.local.json`` are both
git-ignored, per ``docs/conventions/guard-hooks.md``). That combination
is exactly the condition under which a guard sits committed and inert
indefinitely with nobody noticing — the repo documents a protection, the script
is right there, and **nothing anywhere checks that the two are connected**.

It happened: as of 2026-08-14, of the guards committed at the time only
``no_compound_bash.py`` was wired. The worktree edit-path guard — which exists
to stop a worktree session mutating a base-repo path, a slip the conventions
call recurring and expensive — had been documented as active protection while
providing none. (That is history, not current state; the guard set has grown
since. ``make hook-wiring`` is the only statement of what is live on a given
machine, which is the whole reason this tool exists.)

**Wired is not the same as able to fire**, which is the second thing this
reports. A hook entry carries a ``matcher`` naming the tools it applies to, so
``worktree_edit_guard.py`` filed under ``"matcher": "Bash"`` is pointed at
tools it can never see — the likeliest operator slip, because each guard's
documented paste block invites copying the compound guard's ``Bash`` block and
swapping the script path. A command path that resolves to nothing is inert the
same way. Both used to report ``wired``. They now report ``MISMATCHED`` and
``MISDIRECTED``, and matching is anchored to the command's **executable
position** so a script merely *mentioned* in an argument (the shape a guard
disabled by commenting it into an ``echo`` takes) no longer counts as wiring.

CI cannot catch this. The settings files are git-ignored, so a PR cannot
install wiring and a CI runner has none to inspect; the check has to run on the
machine that owns the settings. ``startup.py`` is the driver — it runs the
day's startup from the base repo, where the settings resolve.

**iTerm pointer drift.** The live iTerm integration is meant to be pure
pointers — ``~/.claude/scripts/iterm-*`` and the AutoLaunch reorderer are
symlinks into the base checkout, made by ``iterm_deploy.py --apply`` — because
the hand-made copies they replaced ran three months behind ``main`` with nobody
noticing. Nothing re-checked that after a deploy, so a copy dropped back in by
hand would silently re-open the same gap. This reports every deployed file
that is not a link to its committed script (a copy, a wrong or dangling link,
a committed script never linked) and every ``iterm-*`` file with no committed
counterpart, using ``iterm_deploy``'s own classification so the two tools
cannot disagree about what "linked" means. With no ``iterm-*`` file in either
folder the integration is not deployed on this machine, which is not drift;
once either holds one, every target the deploy tool would link is checked.

**This tool reports; it never writes.** Wiring a guard grants a hook the right
to block tool calls, which is the operator's decision, not an agent's — the
same posture as the rest of the local-integrations story. Output names the
unwired scripts plainly rather than printing a settings diff. The write is
``startup_fixes.py``'s, on the operator's tick in the auditor's one ask.

Usage::

    python3 .claude/tools/hook_wiring.py            # human-readable report
    python3 .claude/tools/hook_wiring.py --json     # machine-readable

Exit status is grep-shaped, so a caller can branch on it without parsing:
``0`` when every committed guard hook can fire and no iTerm file has drifted,
``1`` when at least one guard cannot (unwired, mismatched, or misdirected), a
wired guard fails closed (see :func:`fails_open`), a private-key or
inline-code ``permissions.deny`` rule is in no settings file, or an iTerm file has
drifted, and ``2`` when the scan itself could not run (no main checkout, unreadable settings). A clean scan and a broken
scan must never look alike — that is the failure this tool exists to prevent,
and it would be ironic to reproduce it.

Standard library only. A Python skill-tool under ``.claude/tools/`` —
deliberately **not** a Cargo workspace member (see ``CLAUDE.md`` → "Skill
tooling"). Tests live in ``tests/test_hook_wiring.py``, run via
``make tools-tests``.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shlex
import sys
from pathlib import Path

import firm_core
import iterm_deploy

# Every settings file that can carry a `hooks` key, in the order Claude Code
# layers them. All three are git-ignored or user-local, so none is guaranteed to
# exist — a missing file is a normal outcome, not an error.
#
# The two repo-scoped files resolve **through a worktree to the main checkout**
# (see guard-hooks.md → "How settings files resolve across worktrees"),
# so they are read from the base repo rather than the cwd. Reading them from a
# worktree would find nothing and report every guard unwired — a false alarm
# that would train the reader to ignore this tool.
REPO_SETTINGS = ("settings.json", "settings.local.json")
USER_SETTINGS = Path.home() / ".claude" / "settings.json"

# Where the iTerm integration is deployed. Read at call time rather than bound
# as defaults, so a test can point them at a scratch directory and never see
# the developer's real deployment.
ITERM_SCRIPTS_DIR = iterm_deploy.SCRIPTS_DIR
ITERM_AUTOLAUNCH_DIR = iterm_deploy.AUTOLAUNCH_DIR

# What each drift state means, for the report.
ITERM_DRIFT_REASONS = {
    "stale-copy": "not a link to its committed script (a copy, or a folder "
    "linked somewhere else)",
    "wrong-link": "a link that does not resolve to its committed script",
    "missing": "a committed script that was never linked here",
    "orphan": "no committed counterpart",
    "dangling-link": "a link to nothing",
}

# Hook events that can point at a guard script. `PreToolUse` is the one most of
# this repo's guards use, but a script wired to any event is wired (reporting a
# `PostToolUse` hook as "unwired" would be a false positive), except an
# `EVENT_GUARDS` guard, which needs each event listed for it.
HOOK_EVENTS = (
    "PreToolUse",
    "PostToolUse",
    "UserPromptSubmit",
    "Notification",
    "PermissionRequest",
    "Stop",
    "SubagentStop",
    "SessionStart",
    "SessionEnd",
    "PreCompact",
)


# The tools each guard must be able to see. A guard filed under a matcher that
# selects none of these is inert however correct its path is — and unlike the
# deliberately-loose path matching below, this is cheaply checkable, because
# each guard's required tool set is knowable from what the guard inspects.
#
# A script not listed here is unconstrained: a new guard should be added to the
# table, but until it is, "no expectation" must mean "don't cry wolf" rather
# than a spurious MISMATCHED.
EXPECTED_TOOLS = {
    "no_ai_attribution.py": frozenset({"Bash"}),
    "no_compound_bash.py": frozenset({"Bash"}),
    "no_git_grep.py": frozenset({"Bash"}),
    "no_destructive_bash.py": frozenset({"Bash"}),
    "worktree_edit_guard.py": frozenset({"Edit", "Write", "MultiEdit", "NotebookEdit"}),
    "no_private_key_access.py": frozenset({"Bash", "Edit", "Write", "MultiEdit"}),
    # One GitHub MCP write stands for the family: a matcher selecting it
    # (`mcp__github__.*`) selects every write the guard inspects.
    "no_pointer_branch_access.py": frozenset({"Bash", "mcp__github__create_branch"}),
}

# The hooks that are not a `PreToolUse` tool guard: each event one must be wired
# under, with that entry's matcher (`None` for none), and the timeout in
# seconds (`None` to set none). Each must be wired under EVERY event listed, and
# a reference under any other event does not count. The paste block in
# cycle-due-hook.md → "Wiring" documents `cycle_due.py`'s;
# `test_startup_fixes.py` pins the two together.
EVENT_GUARDS = {
    "cycle_due.py": (
        {
            "PreToolUse": "AskUserQuestion",
            "PostToolUse": None,
            "UserPromptSubmit": None,
            "PreCompact": None,
            "SessionStart": "startup|resume|compact",
        },
        10,
    ),
    "discussion_pending.py": ({"UserPromptSubmit": None, "Stop": None}, 20),
    "skill_size_headroom.py": ({"PostToolUse": "Edit|Write|MultiEdit"}, None),
}

# Guards whose matchers must between them select EVERY expected tool, not just
# one. The others inspect one family of tools, so "selects any" is the right
# test; the private-key guard spans Bash and the edit tools, and the
# pointer-branch guard Bash and the GitHub MCP. Wired under only one of them
# (the shared `Bash` block is the likeliest paste) either reads as wired while
# half of it never fires.
REQUIRE_ALL_TOOLS = frozenset(
    {"no_private_key_access.py", "no_pointer_branch_access.py"}
)

# The `permissions.deny` rules the private-key guard's other layer needs. A
# deny rule is evaluated ahead of every allow and is not consulted by the
# auto-mode classifier, so it holds with no script running — which is why its
# absence is reported exactly like an unwired guard. The paste block in
# guard-hooks-edit-attribution-keys.md → "Wiring the private-key guard" must list exactly these;
# `test_hook_wiring.py` pins the two together.
#
# Two path-rule facts shape the file rules. An `Edit(...)` rule covers every
# built-in file-editing tool, while `Write(...)` parses but never matches — so
# there is no Write twin. And `**/x` matches only under the session's cwd,
# missing the base checkout's copy from a worktree; `//**/x` is anchored at the
# filesystem root, so it matches every checkout's copy.
REFERENCE_FILES = (
    "//**/tui/private-keys.env",
    "//**/infra/localnet/secrets.local.env",
    "//**/frontend/.env.local",
    "~/.config/1Password/ssh/agent.toml",
)
REQUIRED_DENY_RULES = (
    "Bash(op:*)",
    "Bash(make tui-mainnet:*)",
    "Bash(dropset-admin:*)",
    "Bash(cargo run -p dropset-admin:*)",
    *(f"Edit({path})" for path in REFERENCE_FILES),
)

# The `permissions.deny` rules for the literal inline-code spellings: a deny
# outranks every allow, so a blanket `Bash(python3 *)` that a "don't ask again"
# prompt wrote into a settings file still cannot run `python3 -c`. A backstop,
# not a boundary — a prefix rule does not see `python3 -I -c`, `bash -lc`,
# `env python3 -c`, an absolute interpreter path, or a here-string.
# The paste block in guard-hooks-edit-attribution-keys.md → "The inline-code
# deny rules" must list exactly these; `test_hook_wiring.py` pins the two
# together.
REQUIRED_INLINE_DENY_RULES = (
    "Bash(python3 -c:*)",
    "Bash(python -c:*)",
    "Bash(bash -c:*)",
    "Bash(sh -c:*)",
    "Bash(zsh -c:*)",
    "Bash(node -e:*)",
)

# Programs that run a script passed as an argument. Used only to decide whether
# a script name sits in executable position, never to validate the interpreter.
INTERPRETERS = frozenset({"python", "python3", "env", "uv", "sh", "bash", "zsh"})


class HookWiringError(Exception):
    """A user-facing failure: surfaced to stderr, exits 2."""


def matcher_selects(matcher, tools) -> bool:
    """Whether a hook ``matcher`` can select at least one of ``tools``.

    Claude Code treats the matcher as a regex over the tool name, with an
    absent or ``*`` matcher meaning every tool. An unparseable matcher is
    treated as selecting — this tool's job is to catch the operator slip of
    filing a guard under the wrong tool, not to lint regex syntax, and a false
    MISMATCHED is exactly the noise that gets a checker ignored.
    """
    if not tools:
        return True
    if matcher is None:
        return True
    if not isinstance(matcher, str) or matcher.strip() in ("", "*"):
        return True
    try:
        pattern = re.compile(matcher)
    except re.error:
        return True
    return any(pattern.search(tool) for tool in tools)


# A leading `VAR=value` is an environment assignment, not the program.
_ASSIGNMENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")

# Tokens that end one executable segment and begin another. `shlex.split` does
# not treat these specially, so they arrive as ordinary tokens.
_SEGMENT_SEPARATORS = frozenset({"&&", "||", ";", "|", "&"})


def _segments(tokens: list[str]) -> list[list[str]]:
    """``tokens`` split on shell separators into executable segments."""
    segments: list[list[str]] = []
    current: list[str] = []
    for token in tokens:
        if token in _SEGMENT_SEPARATORS:
            if current:
                segments.append(current)
            current = []
        else:
            current.append(token)
    if current:
        segments.append(current)
    return segments


def script_reference(command: str, script: str, _depth: int = 0) -> str | None:
    """The token that would **execute** ``script``, or None for a mere mention.

    This is the tightening that stops ``echo skipping no_compound_bash.py``
    from reporting three guards wired. A script counts when it is the command
    itself, or the argument of an interpreter; named anywhere else it is text.

    **Executable position is not the same as token 0, and reading it that way
    cried wolf.** The first version tested `tokens[0] == token` or
    `basename(tokens[0])` against the interpreter list, which reports a
    perfectly good wiring as broken in three ordinary shapes:

    - `VAR=1 python3 .claude/hooks/x.py` — token 0 is the assignment, so the
      guard read as **unwired**;
    - `cd "$CLAUDE_PROJECT_DIR" && python3 .claude/hooks/x.py` — token 0 is
      `cd`, likewise **unwired**;
    - `sh -c "python3 .claude/hooks/x.py"` — the payload is one token whose
      *basename* is the script, so it matched, was returned whole, and
      `path_status` then failed to resolve `python3 .claude/hooks/x.py` as a
      path — reporting **misdirected**, i.e. accusing a working hook of a typo.

    That last one is the worst of the three: this module's own docstring says a
    false positive is the outcome to avoid, because an operator who is told a
    wired guard is broken goes looking for a defect that is not there. So:
    assignments are skipped, separators split the command into segments that are
    each considered on their own, and a whitespace-bearing argument to a shell
    is recursed into rather than mistaken for a path. The returned token is
    always whitespace-free, which is what `path_status` needs to resolve it.
    """
    if not isinstance(command, str) or _depth > 2:
        return None
    try:
        tokens = shlex.split(command, comments=False)
    except ValueError:
        # An unbalanced quote is a user-authored typo, not a reason to crash.
        tokens = command.split()
    if not tokens:
        return None

    for segment in _segments(tokens):
        index = 0
        while index < len(segment) and _ASSIGNMENT_RE.match(segment[index]):
            index += 1
        segment = segment[index:]
        if not segment:
            continue

        # The program itself is the script: `.claude/hooks/x.py` run directly.
        if os.path.basename(segment[0]) == script:
            return segment[0]

        program = os.path.basename(segment[0])
        if program not in INTERPRETERS and not program.startswith("python"):
            # `echo skipping x.py` lands here — a mention, not an execution.
            continue

        for arg in segment[1:]:
            # A shell payload (`sh -c "python3 …"`) is a whole command inside
            # one token. Recurse rather than treating it as a path.
            if any(char.isspace() for char in arg):
                inner = script_reference(arg, script, _depth + 1)
                if inner is not None:
                    return inner
                continue
            if os.path.basename(arg) == script:
                return arg
    return None


def fails_open(command: str, token: str) -> bool:
    """Whether ``command`` exits 0 when the script ``token`` names is gone.

    ``python3 <missing path>`` exits 2, and 2 is the code a ``PreToolUse`` hook
    blocks with — so a bare ``python3 "$CLAUDE_PROJECT_DIR/…"`` wiring blocks
    **every** call once ``$CLAUDE_PROJECT_DIR`` is a removed worktree, ``Write``
    and a bare ``printenv`` included. The documented spelling probes first,
    ``test -f "<path>" || { echo '…' >&2 ; exit 0 ; } ; python3 "<path>"``
    (a bare ``|| exit 0`` and ``[ -f … ]`` count too), the probe naming the
    same path token as the execution and the message not naming it.
    """
    try:
        tokens = shlex.split(command, comments=False)
    except ValueError:
        return False
    for i in range(len(tokens) - 2):
        if tokens[i] not in ("test", "[") or tokens[i + 1 : i + 3] != ["-f", token]:
            continue
        rest = tokens[i + 3 :]
        if tokens[i] == "[" and rest[:1] == ["]"]:
            rest = rest[1:]
        if rest[:1] != ["||"]:
            continue
        for j, word in enumerate(rest[1:], 1):
            if word == token:
                break
            if word == "exit" and rest[j + 1 : j + 2] in (["0"], ["0;"]):
                return True
    return False


def path_status(token: str, repo: Path) -> str:
    """``ok`` / ``missing`` / ``unknown`` for the script path a command names.

    ``$CLAUDE_PROJECT_DIR`` is the documented spelling and resolves to the
    scanned checkout. Any *other* unresolved variable yields ``unknown``, which
    is treated as fine — the loose-path tradeoff the original docstring owned
    is kept exactly where it was earned, and narrowed only where the answer is
    knowable.
    """
    expanded = token
    for var in ("${CLAUDE_PROJECT_DIR}", "$CLAUDE_PROJECT_DIR"):
        expanded = expanded.replace(var, str(repo))
    if "$" in expanded:
        return "unknown"
    path = Path(os.path.expanduser(expanded))
    if not path.is_absolute():
        path = repo / path
    return "ok" if path.is_file() else "missing"


def iter_hook_entries(
    settings: dict, events: tuple[str, ...] = HOOK_EVENTS
) -> list[tuple[object, str]]:
    """Every ``(matcher, command)`` pair under ``events`` in one settings mapping.

    The matcher rides along because a command alone cannot say whether the
    guard can ever fire. It is returned raw (possibly ``None``, possibly not a
    string) and interpreted by ``matcher_selects``.

    Shape-tolerant on purpose: this walks a user-authored, git-ignored file
    that no schema validates, so anything unexpected is skipped rather than
    raised on. A malformed entry should cost one missed match, not a crashed
    startup run.
    """
    entries: list[tuple[object, str]] = []
    hooks = settings.get("hooks")
    if not isinstance(hooks, dict):
        return entries
    for event in events:
        for matcher_entry in hooks.get(event) or []:
            if not isinstance(matcher_entry, dict):
                continue
            matcher = matcher_entry.get("matcher")
            for hook in matcher_entry.get("hooks") or []:
                if not isinstance(hook, dict):
                    continue
                command = hook.get("command")
                if isinstance(command, str):
                    entries.append((matcher, command))
    return entries


def load_settings(path: Path) -> dict:
    """Parse one settings file. Missing is ``{}``; malformed is an error.

    The asymmetry is deliberate. A missing file genuinely means "nothing wired
    here" and is the common case. A file that exists but does not parse means
    the scan's answer is unknown — and reporting "all wired" from a file the
    tool could not read is precisely the silent-clean-result this exists to
    prevent.
    """
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise HookWiringError(f"could not read {path}: {exc}") from exc
    return data if isinstance(data, dict) else {}


def normalize_rule(rule: str) -> str:
    """One spelling per permission rule: whitespace trimmed, and the legacy
    ``Bash(x:*)`` prefix form folded into the current ``Bash(x *)`` form, so
    an operator who pasted either is not told the rule is missing."""
    rule = rule.strip()
    if rule.endswith(":*)"):
        rule = rule[: -len(":*)")] + " *)"
    return rule


def deny_rules(settings: dict) -> set[str]:
    """Every normalized ``permissions.deny`` rule in one settings mapping.

    Shape-tolerant for the same reason as ``iter_hook_entries``."""
    permissions = settings.get("permissions")
    if not isinstance(permissions, dict):
        return set()
    deny = permissions.get("deny")
    if not isinstance(deny, list):
        return set()
    return {normalize_rule(rule) for rule in deny if isinstance(rule, str)}


def committed_hooks(repo: Path) -> list[str]:
    """Base names of every guard ``.py`` under ``.claude/hooks/``.

    A leading underscore marks a shared module the guards import (the shell
    tokenizer), not a guard, so it is never reported ``UNWIRED``.

    Tracked-ness is deliberately not checked: the directory holds committed
    guards, so listing it is the same answer without shelling out to git. The
    residual is that an untracked scratch script dropped in there reports as
    ``UNWIRED`` — noise in a report whose value depends on not crying wolf, but
    a cheaper failure than a git call that has to work in a worktree.
    """
    hooks_dir = repo / ".claude" / "hooks"
    if not hooks_dir.is_dir():
        return []
    return sorted(
        p.name
        for p in hooks_dir.iterdir()
        if p.is_file() and p.suffix == ".py" and not p.name.startswith("_")
    )


def _iterm_entries(directory: Path) -> list[Path]:
    """The ``iterm-*`` entries of one deploy dir.

    ``os.listdir`` rather than ``Path.glob``: glob swallows a
    ``PermissionError`` and returns nothing, so an unreadable deploy dir would
    read as "not deployed" — a clean answer the scan never earned.
    """
    return sorted(
        directory / name for name in os.listdir(directory) if name.startswith("iterm-")
    )


def iterm_drift(repo: Path, scripts_dir: Path, autolaunch_dir: Path) -> dict:
    """``{"deployed": bool, "drift": {path: state}}`` for the iTerm integration.

    The integration counts as deployed once **either** directory holds an
    ``iterm-*`` file; with neither, the operator never set it up here, and
    reporting every committed script ``missing`` would cry wolf on every
    machine without iTerm. Once deployed, every target ``iterm_deploy.py``
    would link is checked — so deleting the lone AutoLaunch reorderer reads as
    ``missing``, exactly as the deploy tool's own report says, rather than as
    a folder that was never set up.
    """
    source = repo / ".claude" / "scripts"
    present = [d for d in (scripts_dir, autolaunch_dir) if d.is_dir()]
    entries = {d: _iterm_entries(d) for d in present}
    if not any(entries.values()):
        return {"deployed": False, "drift": {}}
    if not source.is_dir():
        # Deployed against a checkout with nothing to point at: every entry
        # would be an orphan, and a clean report here would be false.
        raise HookWiringError(
            f"iTerm files are deployed but {source} does not exist — nothing "
            "to compare them against"
        )

    pairs = iterm_deploy.targets(source, scripts_dir, autolaunch_dir)
    drift = {}
    for link, src in pairs:
        state = iterm_deploy.status(link, src)
        if state not in iterm_deploy.LINKED_STATES:
            drift[str(link)] = state
    expected = {link for link, _ in pairs}
    for directory in present:
        for path in entries[directory]:
            if path in expected:
                continue
            dangling = path.is_symlink() and not path.exists()
            drift[str(path)] = "dangling-link" if dangling else "orphan"
    return {"deployed": True, "drift": dict(sorted(drift.items()))}


def _alternatives(matcher: str | None) -> list[str]:
    return matcher.split("|") if matcher else []


def _scan_event_guard(repo: Path, script: str, loaded: dict[str, dict]) -> dict:
    """Where an :data:`EVENT_GUARDS` guard is referenced, event by event.

    ``missing`` is the expected events no runnable reference covers, ``stray``
    the files naming it under an event it ignores, or under a matcher that
    selects none of that event's expected one.
    """
    expected = EVENT_GUARDS[script][0]
    ok, bad_path, stray, closed = set(), set(), set(), set()
    # Per event, the matcher alternatives the entries select between them.
    covered: dict[str, set[str]] = {}
    for source, data in loaded.items():
        for event in HOOK_EVENTS:
            for matcher, command in iter_hook_entries(data, (event,)):
                token = script_reference(command, script)
                if token is None:
                    continue
                if not fails_open(command, token):
                    closed.add(source)
                wanted = _alternatives(expected.get(event))
                hit = {t for t in wanted if matcher_selects(matcher, [t])}
                if event not in expected or (wanted and not hit):
                    stray.add(source)
                elif path_status(token, repo) == "missing":
                    bad_path.add(source)
                else:
                    ok.add(source)
                    covered.setdefault(event, set()).update(hit)
    missing, matchers = [], {}
    for event, matcher in expected.items():
        wanted = _alternatives(matcher)
        left = [t for t in wanted if t not in covered.get(event, ())]
        if event not in covered or left:
            missing.append(event)
            if wanted:
                matchers[event] = "|".join(left)
    return {
        "ok": sorted(ok),
        "bad_path": sorted(bad_path),
        "stray": sorted(stray),
        "closed": sorted(closed),
        "missing": sorted(missing),
        "matchers": matchers,
    }


def scan(repo: Path, user_settings: Path | None = None) -> dict:
    """Report which committed hooks are wired, and by which settings file.

    Matching is by **base name in executable position** within a hook's command
    string. The path *spelling* stays deliberately loose: the wiring in this
    repo is
    ``python3 "$CLAUDE_PROJECT_DIR/.claude/hooks/no_compound_bash.py"``, and an
    operator may reasonably spell it absolutely, relatively, or through a
    different variable. A loose match risks calling a guard wired when a typo'd
    path means it never runs; a strict one risks crying wolf on every valid
    spelling. Between a rare false negative and routine false positives, the
    false positives are worse — they are what makes a checker get ignored.

    Three outcomes are separated out from the old binary, each because the
    answer *is* knowable and reporting ``wired`` for it was false assurance:

    * ``MISMATCHED`` — a reference filed under a matcher that selects none of
      the tools the guard inspects, so it can never fire; or an
      :data:`EVENT_GUARDS` guard missing one of its events.
    * ``MISDIRECTED`` — a reference whose script path resolves to nothing.
    * ``UNWIRED`` — no reference at all (a bare mention in an argument is not
      a reference).
    """
    # Resolved at call time, not as the parameter's default: a default binds
    # once at definition, so patching ``USER_SETTINGS`` never reached it and
    # the operator's real user settings leaked into every test run.
    if user_settings is None:
        user_settings = USER_SETTINGS
    loaded: dict[str, dict] = {}
    for name in REPO_SETTINGS:
        loaded[f".claude/{name}"] = load_settings(repo / ".claude" / name)
    loaded[str(user_settings)] = load_settings(user_settings)
    sources = {source: iter_hook_entries(data) for source, data in loaded.items()}
    # A deny rule in any scope applies, so the union is what is in force.
    denied = set().union(*(deny_rules(data) for data in loaded.values()))
    deny_missing = [
        rule for rule in REQUIRED_DENY_RULES if normalize_rule(rule) not in denied
    ]
    inline_deny_missing = [
        rule
        for rule in REQUIRED_INLINE_DENY_RULES
        if normalize_rule(rule) not in denied
    ]

    wired: dict[str, list[str]] = {}
    mismatched: dict[str, list[str]] = {}
    misdirected: dict[str, list[str]] = {}
    unwired: list[str] = []
    uncovered: dict[str, list[str]] = {}
    uncovered_matchers: dict[str, dict[str, str]] = {}
    fail_closed: dict[str, list[str]] = {}

    for script in committed_hooks(repo):
        if script in EVENT_GUARDS:
            found = _scan_event_guard(repo, script, loaded)
            if found["closed"]:
                fail_closed[script] = found["closed"]
            if not found["missing"]:
                wired[script] = found["ok"]
                continue
            uncovered[script] = found["missing"]
            uncovered_matchers[script] = found["matchers"]
            if found["bad_path"]:
                misdirected[script] = found["bad_path"]
            elif found["ok"] or found["stray"]:
                mismatched[script] = found["ok"] or found["stray"]
            else:
                unwired.append(script)
            continue
        expected = EXPECTED_TOOLS.get(script, frozenset())
        ok: list[str] = []
        closed: list[str] = []
        bad_path: list[str] = []
        bad_matcher: list[str] = []
        covered: set[str] = set()
        for source, entries in sources.items():
            for matcher, command in entries:
                token = script_reference(command, script)
                if token is None:
                    continue
                # Any reference that runs can block, whatever else is wrong
                # with it — so a good one elsewhere never masks it.
                if not fails_open(command, token):
                    closed.append(source)
                if not matcher_selects(matcher, expected):
                    bad_matcher.append(source)
                elif path_status(token, repo) == "missing":
                    bad_path.append(source)
                else:
                    ok.append(source)
                    covered.update(t for t in expected if matcher_selects(matcher, [t]))
        # A guard is a hazard when any of its references would block every
        # call once its script path is gone.
        if closed:
            fail_closed[script] = sorted(set(closed))
        partial = script in REQUIRE_ALL_TOOLS and bool(ok) and covered != expected
        # One good reference is enough — a guard wired correctly once fires,
        # whatever else also names it — unless the guard needs every tool and
        # its good references leave some uncovered.
        if ok and not partial:
            wired[script] = sorted(set(ok))
        elif bad_path:
            misdirected[script] = sorted(set(bad_path))
        elif partial:
            mismatched[script] = sorted(set(ok))
            uncovered[script] = sorted(expected - covered)
        elif bad_matcher:
            mismatched[script] = sorted(set(bad_matcher))
        else:
            unwired.append(script)

    try:
        iterm = iterm_drift(repo, ITERM_SCRIPTS_DIR, ITERM_AUTOLAUNCH_DIR)
    except OSError as exc:
        # An unreadable deploy dir is a scan that could not run (exit 2),
        # never a traceback and never a clean answer.
        raise HookWiringError(f"could not read the iTerm deploy dirs: {exc}") from exc

    return {
        "repo": str(repo),
        "wired": wired,
        "mismatched": mismatched,
        "misdirected": misdirected,
        "unwired": unwired,
        "uncovered": uncovered,
        "uncovered_matchers": uncovered_matchers,
        "fail_closed": fail_closed,
        "deny_missing": deny_missing,
        "inline_deny_missing": inline_deny_missing,
        "scanned_settings": [source for source, entries in sources.items() if entries],
        "iterm": iterm,
    }


def guard_config(env, config=None) -> dict | None:
    """What the private-key guard reads from the dev config, by count.

    ``{"counts": {key: n}, "problem": str | None}``: never a value, so the
    vault names and the key titles stay out of every report. It reads with the
    guard's own :func:`deny_list`, so a value the guard would read as nothing
    is reported as nothing, and ``problem`` is exactly what makes the guard
    fail closed (it names a key or a reader error, never a value). ``None``
    when the guard cannot be imported. Informational, never a gap: the guard
    denies on a problem rather than turning a check off.
    """
    hooks = str(Path(__file__).resolve().parent.parent / "hooks")
    if hooks not in sys.path:
        sys.path.insert(0, hooks)
    try:
        import no_private_key_access as guard

        vaults, titles, problem = guard.deny_list(config, env)
        return {
            "counts": {guard.VAULTS_KEY: len(vaults), guard.ITEMS_KEY: len(titles)},
            "problem": problem,
        }
    except Exception:
        return None


def inert_count(result: dict) -> int:
    """How many committed guards cannot fire, for any of the three reasons."""
    return (
        len(result["unwired"]) + len(result["mismatched"]) + len(result["misdirected"])
    )


def render(result: dict) -> str:
    """The human report. Names the affected scripts; prints no settings diff."""
    lines = []
    for script, sources in sorted(result["wired"].items()):
        lines.append(f"  wired    {script}  ({', '.join(sources)})")
    for script, sources in sorted(result["mismatched"].items()):
        expected = "/".join(sorted(EXPECTED_TOOLS.get(script, ())))
        missing = result.get("uncovered", {}).get(script)
        if script in EVENT_GUARDS:
            lines.append(
                f"  MISMATCHED  {script}  ({', '.join(sources)}) — not wired under "
                f"{'/'.join(missing)}, so it cannot fire there"
            )
            continue
        if missing:
            lines.append(
                f"  MISMATCHED  {script}  ({', '.join(sources)}) — its matchers "
                f"never select {'/'.join(missing)}, so that half of it cannot fire"
            )
            continue
        lines.append(
            f"  MISMATCHED  {script}  ({', '.join(sources)}) — wired under a "
            f"matcher that never selects {expected}, so it cannot fire"
        )
    for script, sources in sorted(result["misdirected"].items()):
        lines.append(
            f"  MISDIRECTED {script}  ({', '.join(sources)}) — the command's "
            "script path resolves to nothing"
        )
    for script in result["unwired"]:
        lines.append(f"  UNWIRED  {script}  — committed, but nothing points at it")
    if not lines:
        lines.append("  no committed hooks found under .claude/hooks/")

    inert = inert_count(result)
    if inert:
        # Say what to do about it. A report that only states a fact gets read
        # as noise; the whole point is that the operator, not this tool, wires
        # it — so name where the block to copy lives.
        lines.append("")
        lines.append(
            f"hook-wiring | {inert} committed guard(s) never fire. Each "
            "guard's section in docs/conventions/guard-hooks.md, "
            "docs/conventions/guard-hooks-edit-attribution-keys.md, "
            "docs/conventions/cycle-due-hook.md or "
            "docs/conventions/node-staging.md carries the hook block to paste into the main checkout's "
            "settings; wiring is the operator's call, so nothing was written."
        )
    else:
        lines.append("")
        lines.append("hook-wiring | every committed guard hook is wired")

    lines.append("")
    if result["fail_closed"]:
        for script, sources in sorted(result["fail_closed"].items()):
            lines.append(f"  FAIL-CLOSED {script}  ({', '.join(sources)})")
        lines.append("")
        lines.append(
            f"fail-open | {len(result['fail_closed'])} guard(s) block every call "
            "once their script path is gone (a removed worktree). Prefix each "
            "command with the probe in "
            'docs/conventions/guard-hooks.md → "Wiring fails open"; '
            "nothing was written."
        )
    else:
        lines.append("fail-open | every wired guard fails open on a missing script")

    lines.append("")
    if result["deny_missing"]:
        for rule in result["deny_missing"]:
            lines.append(f"  DENY-MISSING  {rule}")
        lines.append("")
        lines.append(
            f"deny-rules | {len(result['deny_missing'])} private-key deny "
            "rule(s) are in no settings file. The permissions.deny block to "
            "paste is in "
            'docs/conventions/guard-hooks-edit-attribution-keys.md → "Wiring the private-key guard"; '
            "nothing was written."
        )
    else:
        lines.append("deny-rules | every private-key deny rule is in force")

    lines.append("")
    inline = result.get("inline_deny_missing", [])
    if inline:
        for rule in inline:
            lines.append(f"  DENY-MISSING  {rule}")
        lines.append("")
        lines.append(
            f"inline-deny | {len(inline)} inline-code deny rule(s) are in no "
            "settings file. The permissions.deny block to paste is in "
            'docs/conventions/guard-hooks-edit-attribution-keys.md → "The inline-code deny rules"; '
            "nothing was written."
        )
    else:
        lines.append("inline-deny | every inline-code deny rule is in force")

    guard = result.get("guard_config")
    if guard is not None:
        lines.append("")
        for name, count in guard["counts"].items():
            state = f"{count} set" if count else "UNSET"
            lines.append(f"  {state:<10} {name}")
        lines.append(
            "guard-config | the private-key guard cannot read its deny-list, so "
            "it denies every `op` command and every `op://` reference: "
            f"{guard['problem']}. Fix .claude/config/dev.toml in the base checkout"
            if guard["problem"]
            else "guard-config | the private-key guard's deny-list is set"
        )

    iterm = result["iterm"]
    lines.append("")
    if iterm["drift"]:
        for path, state in iterm["drift"].items():
            lines.append(f"  DRIFT    {path}  — {ITERM_DRIFT_REASONS[state]}")
        lines.append("")
        lines.append(
            f"iterm | {len(iterm['drift'])} deployed iTerm file(s) are not a link "
            "into the checkout. `python3 .claude/tools/iterm_deploy.py --apply` "
            "from the base repo links the committed scripts again; an orphan or "
            "dangling link is the operator's to remove. Nothing was written."
        )
    elif iterm["deployed"]:
        lines.append("iterm | every deployed iTerm file links into the checkout")
    else:
        lines.append("iterm | the iTerm integration is not deployed on this machine")
    return "\n".join(lines)


def run(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="hook_wiring.py")
    parser.add_argument(
        "--repo",
        default=None,
        help="main checkout to scan (default: the worktree that is on `main`)",
    )
    parser.add_argument("--json", action="store_true", help="machine-readable output")
    args = parser.parse_args(argv[1:])

    if args.repo:
        repo = Path(args.repo)
    else:
        base = firm_core.main_checkout()
        if base is None:
            raise HookWiringError(
                "no worktree is on `main`, so the shared settings files can't "
                "be located — nothing scanned"
            )
        repo = Path(base)

    if not repo.is_dir():
        raise HookWiringError(f"--repo is not a directory: {repo}")

    result = scan(repo)
    result["guard_config"] = guard_config(os.environ)

    # Finding nothing is not a clean bill of health. Point `--repo` at a typo'd
    # path, a checkout predating `.claude/hooks/`, or a future rename, and the
    # scan legitimately has nothing to say — but returning 0 for it would be
    # byte-identical, in the one signal a caller branches on, to "every guard is
    # wired". This module's whole premise is that those two must never look
    # alike, so refusing here is not defensive padding; it is the tool declining
    # to reproduce the exact bug it was written to catch.
    if not result["wired"] and not inert_count(result):
        raise HookWiringError(
            f"no hook scripts found under {repo}/.claude/hooks/ — nothing was "
            "checked, which is not the same answer as everything being wired"
        )

    if args.json:
        print(json.dumps(result, indent=2))
    else:
        print(render(result))
    gap = (
        inert_count(result)
        or result["fail_closed"]
        or result["deny_missing"]
        or result["inline_deny_missing"]
        or result["iterm"]["drift"]
    )
    return 1 if gap else 0


def main() -> int:
    try:
        return run(sys.argv)
    except HookWiringError as exc:
        print(f"hook-wiring: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
