#!/usr/bin/env python3
"""``settings.local.json`` allowlist parser and writer — the context-cheap way to
read or extend the ``permissions.allow`` array without whole-reading the
~400-entry file into the model's context (per ``CLAUDE.md`` → "Context economy" /
"Skill tooling").

This is now the **whole** firming interface: the ``firm-perms`` skill that used to
wrap it was retired on 2026-09-10, measured unused as a verb while the tool itself
stayed in daily use. ``upkeep.py`` drives ``cruft`` and the refresh gate, and
``schedule``'s bootstrap gate acts on what they report; ``prune-dead`` is run by
hand; anything else firms a rule with ``add``.

The allowlist subcommands below (plus the ``refresh-due`` / ``refresh-record``
cadence pair) all print JSON to stdout; ``covers``, ``cruft`` and
``would-prompt`` only read the settings file, while ``add``, ``remove`` and
``prune-dead`` **write** it (``add`` deliberately without reading it first —
that is the whole point). ``--settings PATH`` is a top-level option, so it
precedes the subcommand (``allowlist.py --settings PATH covers RULE``).

**The interpreter-class floor.** A ``Bash(...)`` rule led by an interpreter
(``python3``, ``node``, ``bash`` …) or a command runner (``env``, ``xargs``,
``timeout`` …) grants arbitrary code once it carries a wildcard, so ``add``
refuses and ``cruft`` flags (``over-broad``) every such wildcard except five
allowed forms: the committed code directories (``python3 .claude/tools/*``,
``.claude/hooks/``, relative or under the main checkout; a ``:*`` there
stands but matches no script, see ``rule_matches``), an exact script
outside a temp, scratchpad or ``.claude/scratch/`` path (``is_temp_path``),
a non-executing flag (``zsh -n:*``, ``--version``, ``-V``), a runner's lookup (``command -v:*`` and
``command -V:*``, which run nothing) and a fully literal command. The
classifier is ``firm_core.interpreter_wildcard_reason``. There is **no
ratified-exception mechanism** for this class, and a "don't ask again" answer
on an interpreter prompt is exactly the path that mints one, so decline it and
firm the script path instead:

* ``covers RULE`` — is ``RULE`` already granted by the
  allowlist (exactly, or subsumed by a broader existing rule)? Prints
  ``{covered, shadowed_by, dead, insertion_index, would_subsume, count}`` —
  an interpreter-class over-broad rule is never coverage, so a script rule
  under ``Bash(python3 *)`` reads ``covered: false`` with the blanket named
  in ``shadowed_by`` (and ``add`` writes it); ``dead`` says
  the candidate is itself a ``dead-glob`` (uncovered, but not firmable, so a
  mining pass drops it rather than proposing it), ``insertion_index`` is
  where an uncovered rule would append (end of the array), and
  ``would_subsume`` lists the indices of existing narrower entries the new rule
  would make redundant. The membership + subsumption logic is ``firm_core``'s,
  so ``covers`` and ``add`` can never disagree about what a rule already grants.
* ``add RULE`` — the **write** counterpart of ``covers``, closing the loop so a
  hand-firm never has to read the allowlist at all. ``covers`` already computes
  where the rule would land; ``add`` performs that append (via
  ``firm_core.firm_into``, now the only writer of the allowlist, so subsumed
  narrower entries are pruned in the same pass) and prints
  ``{rule, added, covered, refused, count}``. This exists because ``Edit``
  requires a prior ``Read`` of the file it edits: firming one Bash rule by hand
  cost a whole-file ``Read`` of a 338-entry ``settings.local.json``, which is
  precisely what this module was written to prevent. ``add`` is idempotent — an
  already-covered rule reports ``added: false`` and leaves the file untouched —
  and it enforces the **safety floor**, refusing any rule
  ``_over_broad_reason`` would flag (a bare wildcard, a bare-verb wildcard, an
  interpreter or command-runner wildcard, an unscoped file-access root) with
  a non-zero exit rather than granting it. It
  refuses a ``dead-glob`` rule the same way, since it would match no real
  command.
* ``cruft`` — return only the **suspicious** entries
  (``{index, rule, category, reason}``) plus the total ``count``, so the audit
  reasons over a short shortlist instead of the whole array. Categories:
  ``over-broad`` (a bare-verb wildcard, an interpreter or command-runner
  wildcard, or an unscoped file-access root), ``dead-glob`` (a Bash rule
  with a ``*`` left of its
  trailing ``:*``, which the harness reads as a literal star, so the rule
  matches only a command carrying that star), ``subsumed`` (a narrower rule an earlier one already
  covers — the dead weight ``add`` never prunes), ``dangerous`` (an
  ``rm -rf`` / force-push / pipe-to-shell one-off), ``machine-path`` (a
  malformed path, or an absolute home path in a settings file where one does
  not belong), ``machine-path-stale`` (a path that no longer resolves on
  disk — the shape worktree rules decay into as worktrees are pruned), and
  ``guard-conflict`` (a rule granting a command shape a committed
  ``PreToolUse`` guard blocks outright).

  **``guard-conflict`` is the semantic pass.** Every other category is a
  *pattern* judgment about the rule's own text; this one asks whether the rule
  contradicts a **stated convention that is mechanically enforced elsewhere**,
  which no amount of pattern-matching on the rule alone can see. The live case:
  the allowlist carried
  ``Bash(git -C /…/worktrees/* grep:*)`` while ``CLAUDE.md`` and
  ``local-integrations.md`` say the git-grep guard has **no escape hatch** and
  is "kept absolute on purpose". The entry is inert — the guard blocks at the
  ``PreToolUse`` layer regardless of what the allowlist permits, and a guard
  block is not a permission question — but it is *misleading*, reading as
  sanction for a practice the conventions forbid, and it would become live
  again if the guard were ever unwired.

  It asks the **guard's own predicate**, imported from
  ``.claude/hooks/``, rather than re-deriving "what counts as ``git grep``"
  here. Two copies of that judgment would drift, and the guard's version is
  the one that actually decides at run time. If the guard cannot be imported
  the check reports nothing rather than raising: an audit tool must not break
  because a hook moved.

  **``machine-path`` is file-aware.** In a ``settings.local.json`` — git-ignored
  and machine-local by design — an absolute home path is correct, not drift, so
  it is not flagged there merely for being absolute. Flagging it unconditionally
  produced 39 false positives out of 40 on one real pass, nearly all of them
  load-bearing worktree and skill-tooling rules. The response carries
  ``machine_local_settings`` so a reader knows which rule was in force.
* ``prune-dead`` — delete every ``dead-glob`` rule and print
  ``{removed, count}``. The one category removed without a gate: such a rule
  matches only a command carrying its literal ``*``, so dropping it can only
  add a prompt, never grant anything.
* ``remove RULE [--dry-run]`` — delete an exact rule (every copy) under the
  write lock and
  print ``{rule, removed, dry_run, reason, count}``; a rule not present is
  reported (``removed: false``), not an error.
* ``would-prompt [--days N] [--projects DIR] [--all]`` — replay the window's
  interpreter-led and runner-led Bash commands from the transcripts against
  the allowlist with its over-broad rules left out, and print a ranked
  summary: each uncovered shape, its count, and the allowed-form ``rule``
  that would cover it or ``no rule, by design``. ``--all`` prints the full
  series. A missing or empty transcript directory is a zero summary.

Defaults ``--settings`` to ``.claude/settings.local.json`` in the cwd, and
**resolves that default through a worktree to the main checkout** when the cwd
has no such file. Claude Code itself resolves the file that way, so a worktree
legitimately has none of its own — see ``docs/conventions/local-integrations.md``
→ "How settings files resolve across worktrees". A missing file is therefore
the *normal* case for a worktree, not a usage error, and reads treat it as an
empty allowlist. Stdlib only; a Python skill-tool under ``.claude/tools/`` —
deliberately **not** a Cargo workspace member (see ``CLAUDE.md`` → "Skill
tooling").
"""

from __future__ import annotations

import argparse
import functools
import importlib.util
import json
import math
import re
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import firm_core

DEFAULT_SETTINGS = ".claude/settings.local.json"

# The committed guards live one directory over, and are not importable as a
# package (`.claude` is not a Python root), so they are loaded by path.
_HOOKS_DIR = Path(__file__).resolve().parent.parent / "hooks"

# Absolute home paths, machine-specific by nature.
#
# Flagging these unconditionally made the shortlist unusable: on one pass
# `cruft` returned **40 flagged entries out of 359, and 39 were false
# positives**, every one of them `machine-path`. The file being audited is
# `.claude/settings.local.json`, which is git-ignored and machine-local *by
# design* — so an absolute `/Users/<name>/…` is the correct and only possible
# form there, not drift. Worse, the flagged set was dominated by load-bearing
# rules: the `git -C <base>` entries the base-repo reads rely on,
# the `~/.zshrc` reads the local-integrations doc tells you to make,
# and the `python3 <base>/.claude/tools/*` skill-tooling entry point. Removing
# any of them breaks the workflow it serves, so a human had to reject nearly
# the whole list by hand — which is the work the check was meant to remove.
#
# So an absolute home path is flagged only in a settings file where it does not
# belong. The shapes below are defects in *any* file and stay unconditional.
_MACHINE_PATH_RE = re.compile(r"/(Users|home)/[^/*]+/")

# A doubled slash can never match — this is the one true positive that pass
# found (`Read(//Users/<name>/.cargo/**)`), and it is malformed regardless of
# which settings file it sits in. The lookbehind exempts a URL scheme
# (`https://`, `file://`) and nothing else: a doubled slash *mid*-path is just
# as unmatchable as a leading one, so it must not be exempted too.
_MALFORMED_PATH_RE = re.compile(r"(?<!:)//")

# A path prefix worth resolving on disk. Anchored at the rule's first absolute
# path and stopped before any glob, so `Read(/Users/x/repo/**)` resolves
# `/Users/x/repo`. Worktree rules accumulate as worktrees come and go, so a
# no-longer-resolving path is the version of this check with real value.
#
# `:` is excluded from the path body because in a `Bash(...)` rule it is the
# argument separator, not part of the filename — capturing it turned
# `Bash(python3 /abs/tool.py:*)` into a lookup for `/abs/tool.py:`, which never
# resolves, so every absolute Bash rule would have read as stale.
_ABS_PATH_RE = re.compile(r"(/(?:Users|home)/[^/*\s:]+/[^*\s():]*)")

# Machine-local settings files: absolute home paths are expected here.
_LOCAL_SETTINGS_NAMES = ("settings.local.json",)

# Dangerous one-off shapes: destructive rm, force-push, pipe-to-shell installs.
_DANGEROUS_RES = (
    ("rm -rf / -r -f one-off", re.compile(r"\brm\b.*-\w*r\w*f|\brm\b.*-\w*f\w*r")),
    ("force push", re.compile(r"push.*--force(?!-with-lease)")),
    ("pipe to shell", re.compile(r"(curl|wget).*\|\s*(sudo\s+)?(sh|bash|zsh)")),
)

# File-access tools whose inner path, if it's a bare root wildcard, grants far
# too much (``Read(/**)``, ``Edit(**)``).
_FILE_TOOLS = ("Read", "Edit", "Write", "NotebookEdit")
_UNSCOPED_ROOT_RE = re.compile(r"^/?\*{1,2}/?$")
_RULE_RE = re.compile(r"^([A-Za-z_]\w*)\((.*)\)$", re.DOTALL)

# A Bash rule with a `*` left of its trailing `:*` (see `firm_core.is_dead_glob`).
DEAD_GLOB_REASON = "mid-pattern glob never matches"
DEAD_GLOB_HINT = (
    "in a :* rule only the trailing :* is a glob; name the exact path "
    "(e.g. the one worktree), or leave it to the auto permission mode"
)


class AllowlistError(Exception):
    """A user-facing failure: surfaced to stderr, exits non-zero."""


# Re-exported so callers and tests have one name for it; the implementation
# lives in firm_core because hook_wiring.py needs the identical answer, and two
# separately-written copies of it drifted.
find_main_checkout = firm_core.main_checkout


def resolve_settings_path(path: Path | None, *, explicit: bool = False) -> Path:
    """Where the settings file actually lives.

    Claude Code resolves ``.claude/settings.local.json`` through a worktree to
    the **main checkout**, so a worktree has no copy of its own. When the
    caller did not name a path, the main checkout's copy is used
    **unconditionally** — not only when it already exists.

    That unconditional-ness is the point. Keying the fallback on
    ``resolved.exists()`` looked safer but inverted the fix: on a main checkout
    with no allowlist yet, ``add`` would scaffold into the *worktree* instead —
    a file nothing ever reads, which then exists forever and shadows the real
    one on every later call. So this writes where the file belongs instead.

    An ``explicit`` ``--settings`` path is **never** redirected, even when it
    does not exist. A caller that names a file means that file: silently
    retargeting it would send an ``add`` write to a different allowlist than
    the one asked for, and would leave a caller-supplied path impossible to
    scaffold.
    """
    if explicit:
        if path is None:
            raise AllowlistError("an explicit --settings path cannot be empty")
        return path
    resolved = firm_core.main_settings_path()
    if resolved is not None:
        return resolved
    # No main checkout resolvable (git unavailable, or nothing on `main`).
    # Fall back to the cwd-relative default so a read still has something to
    # look at, rather than erroring on a path we cannot compute.
    return path if path is not None else Path(DEFAULT_SETTINGS)


def load_allow(path: Path) -> list[str]:
    """The ``permissions.allow`` array from a settings file.

    A **missing** file yields an empty list, not an error: under the shared-file
    model a worktree legitimately has no copy of its own, so absence is the
    normal case rather than a bad path. (Callers that need the resolved
    location should run the path through :func:`resolve_settings_path` first.)
    An unreadable or malformed file still raises ``AllowlistError`` — that is a
    real defect, and silently treating a corrupt file as empty would hide it.
    A well-formed file with no ``permissions`` key, or a ``permissions`` object
    with no ``allow`` key, yields an empty list. A file of the wrong **shape**
    is malformed too: a root that is not an object, a ``permissions`` that is
    not an object, or an ``allow`` that is not an array raises, since reading
    it as empty would report a clean allowlist for a broken file.
    """
    try:
        settings = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return []
    except (OSError, ValueError) as exc:
        raise AllowlistError(f"cannot parse {path}: {exc}") from exc
    if not isinstance(settings, dict):
        raise AllowlistError(f"malformed {path}: the root is not an object")
    permissions = settings.get("permissions", {})
    if not isinstance(permissions, dict):
        raise AllowlistError(f"malformed {path}: `permissions` is not an object")
    allow = permissions.get("allow", [])
    if not isinstance(allow, list):
        raise AllowlistError(f"malformed {path}: `permissions.allow` is not an array")
    return [r for r in allow if isinstance(r, str)]


def covers(rule: str, allow: list[str]) -> dict:
    """Whether ``rule`` is already covered, where an uncovered rule would append,
    and which existing entries it would subsume (be broader than).

    An interpreter-class over-broad rule is not coverage (``firm_core`` leaves
    it out), so a ``python3 <script>`` rule under ``Bash(python3 *)`` reports
    ``covered: false`` and names the blanket in ``shadowed_by``.
    """
    covered = firm_core.is_covered(rule, allow)
    would_subsume = [
        i for i, existing in enumerate(allow) if firm_core.is_covered(existing, [rule])
    ]
    shadowed_by = [
        existing
        for existing in allow
        if firm_core.interpreter_wildcard_reason(existing) is not None
        and _grants_prefix(existing, rule)
    ]
    return {
        "rule": rule,
        "covered": covered,
        "shadowed_by": shadowed_by,
        "dead": firm_core.is_dead_glob(rule),
        "insertion_index": len(allow),
        "would_subsume": would_subsume,
        "count": len(allow),
    }


def rule_matches(rule: str, command: str) -> bool:
    """Whether a ``Bash(...)`` allow-rule grants ``command``, as Claude Code's
    permissions docs state it: a trailing ``:*`` is exactly a trailing `` *``,
    whose space is part of the rule (``ls *`` matches ``ls -la``, not
    ``lsof``), any other ``*`` matches any text, and a rule with no star is an
    exact command. So ``python3 .claude/tools/:*`` needs a space after
    ``tools/`` and matches no script there; ``python3 .claude/tools/*`` does.

    Matched against the whole command: the harness also splits a compound
    and needs every part allowed, which this does not model, so a compound
    can read as covered here and still prompt.
    """
    parsed = firm_core._split_rule(rule.strip()) if isinstance(rule, str) else None
    if parsed is None or parsed[0] != "Bash":
        return False
    inner = parsed[1].strip()
    command = command.strip()
    if inner.endswith(":*"):
        if "*" in inner[:-2]:
            return False  # a dead glob: its inner star is literal
        inner = inner[:-2] + " *"
    if inner.endswith(" *") and "*" not in inner[:-2]:
        prefix = inner[:-2]
        return command == prefix or command.startswith(prefix + " ")
    if "*" in inner:
        pattern = ".*".join(re.escape(part) for part in inner.split("*"))
        return re.fullmatch(pattern, command, re.DOTALL) is not None
    return command == inner


def _grants_prefix(existing: str, candidate: str) -> bool:
    """Whether ``existing`` would grant the command ``candidate`` names."""
    parsed = firm_core._split_rule(candidate.strip())
    if parsed is None or parsed[0] != "Bash":
        return False
    return rule_matches(existing, firm_core._bash_prefix(parsed[1].strip()))


def remove(rule: str, path: Path, *, dry_run: bool = False) -> dict:
    """Delete every exact copy of ``rule`` from ``path``'s allow array.

    Runs under the write lock, like every other writer. A rule that is not
    present is reported (``removed: false``), not an error, so a scripted
    removal is idempotent. ``dry_run`` reports what would go and writes
    nothing. Only ``permissions.allow`` is rewritten.
    """
    with firm_core.settings_lock(path):
        settings, allow = firm_core.load_settings(path)
        present = rule in allow
        kept = [r for r in allow if r != rule]
        if present and not dry_run:
            firm_core.write_settings(path, settings, kept)
    return {
        "rule": rule,
        "removed": present,
        "dry_run": dry_run,
        "reason": None if present else "not present in the allowlist",
        "count": len(kept) if present and not dry_run else len(allow),
    }


def add(rule: str, path: Path) -> dict:
    """Append ``rule`` to ``path``'s allow array unless already covered.

    Delegates the write to ``firm_core.firm_into``, so subsumed narrower entries
    are pruned in the same pass, and without needing the allowlist in context.
    Re-reads the array afterwards only to report the new ``count``; the array
    itself never leaves this process.

    **The safety floor is enforced here, not in the writer.** ``firm_into`` has
    no floor of its own — it writes what it is given. So a write path that called
    it directly would grant exactly what this tool refuses, and because
    this tool runs under the pre-approved directory-wide
    ``Bash(python3 .claude/tools/*)`` rule, that would be a single
    non-prompting call that widens the agent's own Bash grant to a whole
    hazardous verb. ``add`` therefore refuses anything ``_over_broad_reason``
    flags — the same classifier ``cruft`` reports with, so this tool can never
    write what its own audit mode would immediately flag — returning
    ``added: false`` with a ``refused`` reason instead.
    """
    over_broad = _over_broad_reason(rule)
    if over_broad is not None:
        refused = f"{over_broad} — narrow it by hand instead of firming"
    elif firm_core.is_dead_glob(rule):
        refused = f"{DEAD_GLOB_REASON} — {DEAD_GLOB_HINT}"
    else:
        refused = None
    if refused is not None:
        return {
            "rule": rule,
            "added": False,
            "covered": False,
            "refused": refused,
            "count": len(load_allow(path)) if path.exists() else 0,
        }
    added = firm_core.firm_into(path, rule)
    allow = load_allow(path)
    return {
        "rule": rule,
        "added": added,
        "covered": not added,
        "refused": None,
        "count": len(allow),
    }


def _unscoped_file_root(rule: str) -> bool:
    m = _RULE_RE.match(rule.strip())
    if m is None or m.group(1) not in _FILE_TOOLS:
        return False
    return bool(_UNSCOPED_ROOT_RE.match(m.group(2).strip()))


def _over_broad_reason(rule: str) -> str | None:
    """The reason ``rule`` is over-broad, or ``None`` if it isn't."""
    if rule.strip() in ("Bash(:*)", "Bash( *)", "Bash(*)"):
        return "bare Bash wildcard — grants every command"
    if firm_core.is_bareverb_wildcard(rule):
        return "bare-verb wildcard — grants the whole program"
    interpreter = firm_core.interpreter_wildcard_reason(rule)
    if interpreter is not None:
        return interpreter
    if _unscoped_file_root(rule):
        return "unscoped file-access root"
    return None


def _is_subsumed(index: int, allow: list[str]) -> bool:
    """Whether ``allow[index]`` is dead weight another entry already covers.
    Checks the **whole** list, not just earlier entries: a narrow rule can have
    the broader one that subsumes it sitting *after* it. ``firm_into`` prunes
    that pair as it writes, so firming no longer *creates* the layout — but a
    hand-edited entry still can, and entries predating the pruning remain. A
    **strictly broader**
    coverer flags the narrow rule regardless of position; an **exact-equivalent**
    duplicate flags only the later copy (so one survives). A coverer that is
    itself **over-broad** is skipped — it's flagged for removal on its own, so
    the entries under it aren't the dead weight to report."""
    rule = allow[index]
    for j, other in enumerate(allow):
        if j == index or _over_broad_reason(other) is not None:
            continue
        if not firm_core.is_covered(rule, [other]):
            continue
        if not firm_core.is_covered(other, [rule]):
            return True  # `other` is strictly broader
        if j < index:
            return True  # exact-equivalent duplicate — keep the earlier one
    return False


@functools.lru_cache(maxsize=None)
def _load_guard(module_name: str):
    """Import a committed ``PreToolUse`` guard by path, or ``None``.

    Returns ``None`` on **any** failure. This is an *audit* tool: it must
    report what it can rather than refuse to run because a hook was moved,
    renamed, or edited into something that no longer imports — and a guard it
    cannot load simply contributes no findings.

    ``except Exception`` is deliberate rather than a list of expected classes.
    An earlier version caught ``(OSError, SyntaxError, ImportError,
    ValueError)``, which covers a *file* rename but not a module whose
    top-level execution raises anything else — so the promise in the paragraph
    above was not actually kept, and one renamed symbol could take down the
    whole ``cruft`` run. The narrow catch was the bug; breadth is the contract.

    Cached: ``classify`` runs per rule, so an uncached load compiles and
    executes the guard once for every entry — 387 times on the real allowlist.
    """
    path = _HOOKS_DIR / f"{module_name}.py"
    try:
        spec = importlib.util.spec_from_file_location(module_name, path)
        if spec is None or spec.loader is None:
            return None
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
    except Exception:
        return None
    return module


def _rule_command(rule: str) -> str | None:
    """The command shape a ``Bash(...)`` rule grants, or ``None``.

    An allow-rule's inner text is a command **prefix** with a trailing wildcard
    (``git -C /x grep:*``), so the suffix is stripped to leave something a
    command-shape predicate can tokenize. Any ``*`` further left is left alone:
    it stands for a path segment, and the guards tokenize on whitespace, so it
    reads as an ordinary argument.
    """
    match = _RULE_RE.match(rule.strip())
    if match is None or match.group(1) != "Bash":
        return None
    inner = match.group(2).strip()
    for suffix in (":*", " *"):
        if inner.endswith(suffix):
            inner = inner[: -len(suffix)]
            break
    return inner.strip() or None


def guard_conflict(rule: str) -> str | None:
    """The reason a committed guard blocks what ``rule`` grants, else ``None``.

    Asks the guard's **own** predicate rather than re-deriving its rule here,
    so the audit and the run-time block cannot drift apart.

    **Two guards are consulted today** — ``no_git_grep`` and
    ``no_private_key_access``, the two with no escape marker, so a grant either
    blocks can never be used — and the boundary is worth stating rather than
    leaving as an accident of implementation:

    * ``no_compound_bash`` is excluded **by policy** — it takes a
      ``#compound-ok`` marker, so a rule granting a compound is not in conflict
      with it. The marker is the sanctioned way through, and flagging those
      would bury the real finding in noise.
    * ``worktree_edit_guard`` is excluded **by construction** — it governs
      file-mutating tools, and :func:`_rule_command` returns ``None`` for any
      non-``Bash`` rule, so a ``Read(...)`` / ``Edit(...)`` grant can never
      reach a guard check at all.

    The predicate is fetched with ``getattr`` rather than attribute access: a
    guard that loads but has had its predicate renamed would otherwise raise
    ``AttributeError`` from inside ``classify`` and take down the whole
    ``cruft`` run — the same class of event ``_load_guard``'s catch exists for,
    arriving one step later.
    """
    command = _rule_command(rule)
    if command is None:
        return None
    guard = _load_guard("no_git_grep")
    predicate = getattr(guard, "is_git_grep", None) if guard else None
    if callable(predicate) and predicate(command):
        return (
            "grants `git grep`, which the no_git_grep guard blocks outright "
            "(no escape hatch, by design) — inert while the guard is wired, "
            "but it reads as sanctioning a practice the conventions forbid"
        )
    guard = _load_guard("no_private_key_access")
    evaluate = getattr(guard, "evaluate", None) if guard else None
    if callable(evaluate):
        code, _ = evaluate({"tool_name": "Bash", "tool_input": {"command": command}})
        if code == 2:
            return (
                "grants a command the no_private_key_access guard blocks "
                "outright (no escape hatch, by design) — agent sessions never "
                "touch the private keys or run mainnet operations"
            )
    return None


def is_machine_local_settings(settings_path: Path | None) -> bool:
    """Whether absolute home paths are *expected* in this settings file."""
    if settings_path is None:
        return False
    return settings_path.name in _LOCAL_SETTINGS_NAMES


def stale_path(rule: str) -> str | None:
    """The first absolute path in ``rule`` that no longer resolves, if any."""
    match = _ABS_PATH_RE.search(rule)
    if not match:
        return None
    candidate = match.group(1).rstrip("/")
    if not candidate:
        return None
    return None if Path(candidate).exists() else candidate


def classify(
    rule: str,
    index: int,
    allow: list[str],
    machine_local: bool = False,
) -> tuple[str, str] | None:
    """Classify ``allow[index]`` as cruft, or ``None`` if it looks fine.

    ``allow`` is the whole array (``index`` names the entry) so the subsumed
    check can see broader rules on either side of it. ``machine_local`` says the
    settings file is one where absolute home paths belong, which suppresses the
    bare ``machine-path`` verdict without suppressing the malformed and stale
    checks — those are defects in any file.
    """
    over_broad = _over_broad_reason(rule)
    if over_broad is not None:
        return "over-broad", over_broad
    # Before every grant-shaped verdict: a rule that matches no real command
    # grants nothing, so whether it *would* be dangerous or guard-blocked is moot.
    if firm_core.is_dead_glob(rule):
        return "dead-glob", DEAD_GLOB_REASON
    for reason, pattern in _DANGEROUS_RES:
        if pattern.search(rule):
            return "dangerous", reason
    # Before the path checks: a guard conflict is about what the rule *grants*,
    # and it would otherwise be masked by the `machine-path` verdict on the
    # absolute worktree path the live instance happens to carry.
    guarded = guard_conflict(rule)
    if guarded is not None:
        return "guard-conflict", guarded
    if _MALFORMED_PATH_RE.search(rule):
        return "machine-path", "doubled slash in the path — this rule can never match"
    if _MACHINE_PATH_RE.search(rule):
        if not machine_local:
            # In a shared settings file the absolute path is *itself* the
            # defect, so report that rather than whether it happens to resolve.
            return "machine-path", "absolute home path pinned into the rule"
        missing = stale_path(rule)
        if missing is not None:
            # Where absolute paths are legitimate, staleness is the real signal
            # — worktree rules accumulate as worktrees come and go.
            return "machine-path-stale", f"path no longer exists on disk: {missing}"
    if _is_subsumed(index, allow):
        return "subsumed", "another rule already covers this"
    return None


def cruft(allow: list[str], settings_path: Path | None = None) -> dict:
    """The suspicious-entry shortlist, keeping the full array out of context."""
    machine_local = is_machine_local_settings(settings_path)
    flagged = []
    for i, rule in enumerate(allow):
        verdict = classify(rule, i, allow, machine_local=machine_local)
        if verdict is not None:
            category, reason = verdict
            flagged.append(
                {"index": i, "rule": rule, "category": category, "reason": reason}
            )
    return {
        "count": len(allow),
        "flagged": flagged,
        # Stated so a reader knows why absolute paths went unflagged.
        "machine_local_settings": machine_local,
    }


def prune_dead(path: Path) -> dict:
    """Delete every ``dead-glob`` rule from ``path``, in one atomic write.

    The one cruft category safe to remove **unattended**: its inner ``*`` is
    literal, so it matches only a command carrying that star, and dropping it
    can only add a prompt, never grant anything. Every other category is a
    judgment call and stays propose-only. Only ``permissions.allow`` is
    rewritten; ``deny``, ``ask`` and every other key round-trip untouched. No write at all
    when nothing is dead, so a clean file's mtime is left alone.
    """
    with firm_core.settings_lock(path):
        settings, allow = firm_core.load_settings(path)
        removed = [r for r in allow if firm_core.is_dead_glob(r)]
        if removed:
            kept = [r for r in allow if r not in removed]
            firm_core.write_settings(path, settings, kept)
    return {"removed": removed, "count": len(allow) - len(removed)}


# ---------------------------------------------------------------------------
# `would-prompt` — what removing the over-broad rules would cost.
#
# Before a blanket interpreter rule comes out, the operator needs the bill: which
# interpreter-led and runner-led commands the fleet actually ran that nothing
# narrower covers. Each uncovered shape gets the allowed-form rule that would
# cover it, or `no rule, by design` (inline code, a temp-root script, a runner
# wildcard) — those prompts are the point of the floor, not a gap to fill.
# ---------------------------------------------------------------------------

DEFAULT_WOULD_PROMPT_DAYS = 7.0
DEFAULT_WOULD_PROMPT_TOP = 15
NO_RULE_BY_DESIGN = "no rule, by design"


def _projects_dir() -> Path:
    """``~/.claude/projects`` (``CLAUDE_CONFIG_DIR`` honored), as the
    transcript tools resolve it."""
    import resolve_session

    return resolve_session.claude_home() / "projects"


def _iter_bash_commands(projects: Path, since: datetime):
    """Every Bash ``tool_use`` command in a transcript touched since ``since``.

    A missing or empty directory yields nothing. Unreadable files and lines
    that are not JSON are skipped: a replay that died on one corrupt line
    would report nothing at all.
    """
    if not projects.is_dir():
        return
    cutoff = since.timestamp()
    for path in sorted(projects.rglob("*.jsonl")):
        try:
            if path.stat().st_mtime < cutoff:
                continue
            handle = path.open(encoding="utf-8", errors="replace")
        except OSError:
            continue
        with handle:
            for line in handle:
                if '"Bash"' not in line:
                    continue
                try:
                    entry = json.loads(line)
                except ValueError:
                    continue
                stamp = _parse_iso(
                    entry.get("timestamp") if isinstance(entry, dict) else None
                )
                if stamp is not None and stamp < since:
                    continue
                message = entry.get("message") if isinstance(entry, dict) else None
                content = message.get("content") if isinstance(message, dict) else None
                if not isinstance(content, list):
                    continue
                for block in content:
                    if (
                        isinstance(block, dict)
                        and block.get("type") == "tool_use"
                        and block.get("name") == "Bash"
                        and isinstance(block.get("input"), dict)
                        and isinstance(block["input"].get("command"), str)
                    ):
                        yield block["input"]["command"]


def _interpreter_program(command: str) -> str | None:
    """The interpreter or runner ``command`` leads with, else ``None``."""
    lead = firm_core.interpreter_class(command.split())
    return None if lead is None else lead[0]


def _shape(command: str) -> tuple[str, str | None]:
    """``(shape, rule)`` for an uncovered command: the allowed-form rule that
    would cover it, or a coarse shape key and ``None`` when none may.

    A suggested rule keeps the command's own lead (any ``NAME=value``
    prefix and the program word exactly as typed, ``/usr/bin/python3`` or
    ``python3.12``), since a rule matches the command text as written.
    """
    words = command.split()
    name, args = firm_core.interpreter_class(words) or (words[0], words[1:])
    head = " ".join(words[: len(words) - len(args)])
    second = args[0] if args else ""
    if name in firm_core._COMMAND_RUNNERS and not firm_core.is_runner_lookup(
        name, args
    ):
        return f"{name} <child command>", None
    # A script in a committed code directory is covered by the directory
    # rule, so one rule stands for every tool rather than a rule per script.
    # Slash-star, not `:*`: the latter needs a space after the `/` and so
    # matches no script in the directory (see `rule_matches`).
    for directory in firm_core.COMMITTED_CODE_DIRS:
        cut = second.find(directory)
        if cut == 0 or (cut > 0 and second[cut - 1] == "/"):
            rule = f"Bash({head} {second[: cut + len(directory)]}*)"
            if _over_broad_reason(rule) is None:
                return rule, rule
    if second and not firm_core._has_compound(command):
        # An exact script, or a flag that may stand (`zsh -n`, `--version`).
        rule = f"Bash({head} {second}:*)"
        if _over_broad_reason(rule) is None:
            return rule, rule
    if any(firm_core.is_temp_path(w) for w in args):
        return f"{name} <temp-root script>", None
    if second.startswith("-"):
        return f"{name} {second}", None
    if not second:
        return f"{name} (bare)", None
    return f"{name} <script> (compound, no single rule)", None


def would_prompt(
    allow: list[str],
    projects: Path,
    days: float,
    *,
    top: int | None = DEFAULT_WOULD_PROMPT_TOP,
    now: datetime | None = None,
) -> dict:
    """Replay the window's interpreter- and runner-led Bash commands against
    ``allow`` with its over-broad rules left out, and rank what would prompt.

    A ranked summary by default (``top`` shapes); ``top=None`` is the full
    series. ``rule`` is the allowed-form rule that would cover a shape, or
    ``None`` with ``note`` set to ``no rule, by design``.
    """
    now = now or datetime.now(timezone.utc)
    since = now - timedelta(days=days)
    excluded = [r for r in allow if _over_broad_reason(r) is not None]
    live = [r for r in allow if _over_broad_reason(r) is None]
    replayed = 0
    shapes: dict[str, dict] = {}
    for command in _iter_bash_commands(projects, since):
        prog = _interpreter_program(command)
        if prog is None:
            continue
        replayed += 1
        if any(rule_matches(r, command) for r in live):
            continue
        shape, rule = _shape(command)
        slot = shapes.setdefault(
            shape,
            {
                "shape": shape,
                "count": 0,
                "rule": rule,
                "note": None if rule is not None else NO_RULE_BY_DESIGN,
            },
        )
        slot["count"] += 1
    ranked = sorted(shapes.values(), key=lambda s: (-s["count"], s["shape"]))
    uncovered = sum(s["count"] for s in ranked)
    return {
        "days": days,
        "replayed": replayed,
        "uncovered": uncovered,
        "shape_count": len(ranked),
        "firmable": sum(1 for s in ranked if s["rule"] is not None),
        "excluded_over_broad": excluded,
        "shapes": ranked if top is None else ranked[:top],
        "truncated": top is not None and len(ranked) > top,
    }


# ---------------------------------------------------------------------------
# The refresh cadence — the ADD side's periodic trigger.
#
# `cruft` prunes and `add` grants, but nothing periodically mined observed usage
# for rules worth ADDING, which is the gap this closes. The per-session firming
# sweep was retired on measurement (the auto permission-mode classifier made
# prompts rare enough that it stopped paying its instruction cost), and the
# retirement was right — but the classifier is precisely why the churn is no
# longer *visible*, so the refresh has to happen on a slow clock instead of a
# per-session one.
#
# Deliberately UNLIKE `memory_scan_gate`, which this otherwise imitates: there
# is no content signature. Keying on the settings file's contents would make the
# refresh fire every time `cruft` removed a rule, and a removal is not evidence
# that new shapes want granting. Elapsed time since the last MINING pass is the
# only honest trigger.
# ---------------------------------------------------------------------------

#: A month, because that is the cadence the operator asked for and because a
#: mining pass reads transcripts — the cost scales with how many have
#: accumulated, so a shorter clock buys proportionally less per run.
DEFAULT_REFRESH_INTERVAL_DAYS = 30.0

REFRESH_MARKER_NAME = ".allowlist-refresh.json"


def _interval_days(value: str) -> float:
    """An `--interval-days` that is finite and not negative.

    `type=float` alone accepts `nan`, and `nan >= x` is **always false** — so a
    single stray argument would report the refresh as never due, silently and
    permanently, with a zero exit. That is the one input that disables the gate
    rather than merely mis-tuning it, so it is rejected at the boundary.
    """
    try:
        days = float(value)
    except ValueError:
        raise argparse.ArgumentTypeError(f"not a number: {value!r}")
    if not math.isfinite(days):
        raise argparse.ArgumentTypeError(
            f"must be finite (a non-finite interval never comes due): {value!r}"
        )
    if days < 0:
        raise argparse.ArgumentTypeError(f"must not be negative: {value!r}")
    return days


def refresh_marker_path(settings_path: Path) -> Path:
    """Beside the settings file, never inside it.

    The marker is cadence bookkeeping; a stray key inside `settings.local.json`
    would at best confuse the allowlist reader and at worst be read as a rule.
    """
    return settings_path.parent / REFRESH_MARKER_NAME


def _read_refresh_marker(path: Path) -> dict | None:
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (ValueError, OSError, RecursionError):
        # A corrupt marker reads as absent — the gate just refreshes again,
        # which is the safe direction: the cost is one extra proposal pass.
        #
        # `ValueError`, not `json.JSONDecodeError`, which is a strict SUBSET of
        # it. `read_text(encoding="utf-8")` raises `UnicodeDecodeError` — also a
        # `ValueError` — on a marker holding one invalid byte, and deeply nested
        # JSON raises `RecursionError`; neither is a `JSONDecodeError`, so both
        # escaped the narrower clause. `main()` catches neither, so a byte of
        # garbage in a bookkeeping file killed the whole command instead of
        # being ignored — the opposite of what this handler is for.
        return None
    return data if isinstance(data, dict) else None


def _parse_iso(value: object) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


def refresh_decide(
    marker: dict | None,
    now: datetime,
    min_interval_days: float = DEFAULT_REFRESH_INTERVAL_DAYS,
) -> tuple[bool, str]:
    """Pure decision: is a permission refresh due? Returns ``(due, reason)``.

    ``now`` and ``min_interval_days`` are injected so the rule is testable
    without a clock. A first run is always due — never having refreshed is the
    strongest possible reason to.
    """
    if not isinstance(marker, dict):
        return True, "no prior refresh recorded"
    last = _parse_iso(marker.get("last_refresh"))
    if last is None:
        return True, "prior refresh has no usable timestamp"
    elapsed_days = (now - last).total_seconds() / 86400.0
    if elapsed_days < 0:
        # A future-dated marker is as unusable as an unparseable one, so it must
        # fail the SAME way — toward refreshing. Without this clause it failed
        # the other way and silently: `-412 >= 30` is false, so the refresh was
        # reported not-due until wall-clock caught up, and the reason string read
        # `only -412.0d since last refresh`. A clock that was ahead at stamp
        # time, or a year typo in a hand-edited marker, would disable the monthly
        # step for a year. Every other bad-marker branch above fails toward
        # refreshing; this one is the odd case out and was the bug.
        return True, f"marker timestamp is {-elapsed_days:.1f}d in the future"
    if elapsed_days >= min_interval_days:
        return (
            True,
            f"{elapsed_days:.1f}d since last refresh (>= {min_interval_days:g}d)",
        )
    return False, f"only {elapsed_days:.1f}d since last refresh"


def refresh_due(settings_path: Path, min_interval_days: float) -> dict:
    marker = _read_refresh_marker(refresh_marker_path(settings_path))
    due, reason = refresh_decide(marker, datetime.now(timezone.utc), min_interval_days)
    return {
        "due": due,
        "reason": reason,
        "last_refresh": marker.get("last_refresh")
        if isinstance(marker, dict)
        else None,
    }


def refresh_record(settings_path: Path, added: int = 0) -> dict:
    """Stamp a completed refresh.

    ``added`` is recorded rather than asserted on: a pass that proposed nothing
    is still a pass, and the point of the stamp is the cadence, not the yield.
    A run of zero-yield refreshes is itself the signal that the interval could
    lengthen.
    """
    path = refresh_marker_path(settings_path)
    payload = {
        "last_refresh": datetime.now(timezone.utc).isoformat(),
        "rules_added": added,
    }
    try:
        path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    except OSError as e:
        # The read side deliberately swallows `OSError`; this side must not
        # simply inherit that asymmetry by accident. A stamp that cannot be
        # written is worth saying out loud rather than escaping as a traceback
        # out of `run()`: the cadence never advances, so the caller would refresh
        # on every pass — which is the per-session behavior this gate replaced.
        raise AllowlistError(f"could not write the refresh marker {path}: {e}")
    return {"recorded": payload["last_refresh"], "rules_added": added}


def run(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="allowlist.py")
    parser.add_argument(
        "--settings",
        # A `None` sentinel, NOT the default string: value-equality against
        # DEFAULT_SETTINGS cannot tell "not passed" from "passed the literal
        # default", so a caller who typed the default path explicitly would be
        # silently redirected — contradicting resolve_settings_path's contract
        # that an explicit path is never redirected.
        default=None,
        help=f"path to the settings file (default: {DEFAULT_SETTINGS} at the "
        "main checkout)",
    )
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_covers = sub.add_parser("covers", help="is a candidate rule already granted?")
    p_covers.add_argument("rule", help="the candidate allow-rule to test")

    p_add = sub.add_parser("add", help="append a rule (no prior read needed)")
    p_add.add_argument("rule", help="the allow-rule to add")

    p_remove = sub.add_parser("remove", help="delete one exact rule")
    p_remove.add_argument("rule", help="the exact allow-rule to delete")
    p_remove.add_argument(
        "--dry-run", action="store_true", help="report what would go; write nothing"
    )

    sub.add_parser("cruft", help="return only the suspicious entries")
    sub.add_parser("prune-dead", help="delete the rules with a literal mid-pattern *")

    p_would = sub.add_parser(
        "would-prompt",
        help="replay interpreter-led commands without the over-broad rules",
    )
    p_would.add_argument(
        "--days",
        type=_interval_days,
        default=DEFAULT_WOULD_PROMPT_DAYS,
        help=f"window in days (default: {DEFAULT_WOULD_PROMPT_DAYS:g})",
    )
    p_would.add_argument(
        "--projects",
        default=None,
        help="transcript root (default: ~/.claude/projects)",
    )
    p_would.add_argument(
        "--all", action="store_true", help="the full series, not the top shapes"
    )

    p_due = sub.add_parser("refresh-due", help="is a permission refresh due?")
    p_due.add_argument(
        "--interval-days",
        type=_interval_days,
        default=DEFAULT_REFRESH_INTERVAL_DAYS,
        help=f"minimum days between refreshes (default: "
        f"{DEFAULT_REFRESH_INTERVAL_DAYS:g})",
    )

    p_rec = sub.add_parser("refresh-record", help="stamp a completed refresh")
    p_rec.add_argument(
        "--added",
        type=int,
        default=0,
        help="how many rules the refresh added (recorded, not asserted on)",
    )

    args = parser.parse_args(argv[1:])
    # Resolve the default to the main checkout — Claude Code resolves the file
    # that way, so a worktree legitimately has no copy of its own. An
    # explicitly passed --settings is honored verbatim.
    settings_path = resolve_settings_path(
        Path(args.settings) if args.settings is not None else None,
        explicit=args.settings is not None,
    )

    if args.cmd == "add":
        result = add(args.rule, settings_path)
    elif args.cmd == "covers":
        result = covers(args.rule, load_allow(settings_path))
    elif args.cmd == "refresh-due":
        result = refresh_due(settings_path, args.interval_days)
    elif args.cmd == "refresh-record":
        result = refresh_record(settings_path, args.added)
    elif args.cmd == "prune-dead":
        result = prune_dead(settings_path)
    elif args.cmd == "remove":
        result = remove(args.rule, settings_path, dry_run=args.dry_run)
    elif args.cmd == "would-prompt":
        projects = Path(args.projects) if args.projects else _projects_dir()
        result = would_prompt(
            load_allow(settings_path),
            projects,
            args.days,
            top=None if args.all else DEFAULT_WOULD_PROMPT_TOP,
        )
    else:
        result = cruft(load_allow(settings_path), settings_path)

    json.dump(result, sys.stdout, indent=2)
    sys.stdout.write("\n")
    # A refused write exits non-zero so a caller that only checks the status
    # can't mistake "the floor rejected this rule" for "the rule was granted".
    if result.get("refused"):
        return 1
    return 0


def main() -> int:
    try:
        return run(sys.argv)
    except (AllowlistError, firm_core.SettingsError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
