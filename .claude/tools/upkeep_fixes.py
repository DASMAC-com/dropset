#!/usr/bin/env python3
"""upkeep_fixes.py — the analyst's fixes for the upkeep report's settings gaps.

The upkeep pass stays a dry run and ``hook_wiring.py`` stays report-only; this
tool is what the analyst's one ask (the ``analyze`` skill, "The destructive
ask") drives, so a gap the report names no longer waits on a hand-filed chore.
Nothing is written unasked: ``plan`` only reads, and ``deny`` / ``wire`` write
just the items the operator ticked, the tick being the approval.

* ``plan [--days N]`` — the ask's items, one JSON object:

  - ``inline_deny``: each missing inline-code ``permissions.deny`` rule, its
    fix an add to the user-level settings file (``hook_wiring.USER_SETTINGS``).
  - ``guards``: each guard ``hook_wiring`` reports unable to fire (unwired,
    mismatched or misdirected), with the file to wire it in — the file the
    report names for a mismatched or misdirected one, else the file already
    holding the most wired guards, else the shared ``settings.local.json`` —
    and the documented fail-open entry. A guard with no known tool set is
    ``wire by hand``: no matcher is knowable for it.
  - ``over_broad``: the **order guard**. Each over-broad allow rule, in either
    file, is offered for removal (``offer: remove``) only when the window's
    replay finds no interpreter-led command it serves that a narrow rule could
    cover but none yet does (a narrow rule in ``.claude/settings.json``
    counts as cover). Otherwise the offer is
    ``add-narrow`` with those rules, and the removal waits for the next run —
    removing the blanket ``python3`` rule while it was the only cover of the
    tool scripts would make nearly every tool call prompt. A shape with no
    rule by design (inline code, a temp-root script) never holds a removal:
    its prompt is the point.

* ``deny RULE...`` — append each inline-code rule to the user-level
  ``permissions.deny``; any other rule is ``refused``, never written.
* ``wire SCRIPT...`` — append each guard's entry to its ``plan`` file; one
  that already fires is ``already_wired``, a success.

The order guard weighs interpreter-led calls only, the spec's scope: a bare
``Bash(*)`` that alone covers ``git`` or ``make`` calls is still offered.

Both write atomically under the settings lock, then report ``parse_ok`` (the
file re-read as JSON) and re-run the scan, so the reply names what is still
missing. Exit 0 when everything asked for is gone from the scan, 1 otherwise,
2 when the scan could not run. Tests: ``tests/test_upkeep_fixes.py``.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path

import allowlist
import firm_core
import hook_wiring

SHARED_FILE = ".claude/settings.local.json"
FAIL_OPEN = (
    'test -f "$CLAUDE_PROJECT_DIR/.claude/hooks/{s}" || '
    "{{ echo 'guard script missing: failing open' >&2 ; exit 0 ; }} ; "
    'python3 "$CLAUDE_PROJECT_DIR/.claude/hooks/{s}"'
)


def guard_entry(script: str) -> dict | None:
    """The documented ``PreToolUse`` entry for ``script``, or ``None`` when its
    tool set is unknown."""
    tools = hook_wiring.EXPECTED_TOOLS.get(script)
    if not tools:
        return None
    return {
        "matcher": "|".join(sorted(tools)),
        "hooks": [{"type": "command", "command": FAIL_OPEN.format(s=script)}],
    }


def _resolve(source: str, repo: Path) -> Path:
    path = Path(source)
    return path if path.is_absolute() else repo / path


def guard_items(scan: dict, repo: Path) -> list[dict]:
    """One item per guard that cannot fire, with the file its fix writes."""
    homes = Counter(src for sources in scan["wired"].values() for src in sources)
    default = homes.most_common(1)[0][0] if homes else SHARED_FILE
    items = []
    for state in ("unwired", "mismatched", "misdirected"):
        named = scan[state]
        for script in sorted(named):
            sources = named[script] if isinstance(named, dict) else []
            source = sources[0] if sources else default
            entry = guard_entry(script)
            items.append(
                {
                    "script": script,
                    "state": state,
                    "file": str(_resolve(source, repo)),
                    "fix": "wire it" if entry else "wire by hand",
                    "entry": entry,
                }
            )
    return items


def _allow_of(path: Path) -> list[str]:
    try:
        return firm_core.load_settings(path)[1]
    except firm_core.SettingsError:
        return []


def over_broad_items(
    files: dict[str, Path], commands: list[str], covers: tuple[Path, ...] = ()
) -> list[dict]:
    """The order guard over every over-broad rule in ``files``. A narrow rule
    in ``covers`` (the committed-or-not ``.claude/settings.json``) counts as
    cover, though that file's rules are no item. Any over-broad class holds:
    a bare ``Bash(*)`` covering the tool calls is the same hazard as
    ``python3 *``."""
    allow = {name: _allow_of(path) for name, path in files.items()}
    live = [
        r
        for rules in [*allow.values(), *(_allow_of(p) for p in covers)]
        for r in rules
        if allowlist._over_broad_reason(r) is None
    ]
    uncovered = [
        c
        for c in commands
        if allowlist._interpreter_program(c) is not None
        and not any(allowlist.rule_matches(r, c) for r in live)
    ]
    items = []
    for name, rules in allow.items():
        for rule in rules:
            reason = allowlist._over_broad_reason(rule)
            if reason is None:
                continue
            narrow: Counter = Counter()
            for command in uncovered:
                if allowlist.rule_matches(rule, command):
                    fix = allowlist._shape(command)[1]
                    if fix is not None:
                        narrow[fix] += 1
            items.append(
                {
                    "rule": rule,
                    "file": str(files[name]),
                    "reason": reason,
                    "offer": "add-narrow" if narrow else "remove",
                    "narrow": [r for r, _ in narrow.most_common()],
                }
            )
    return items


def settings_files(repo: Path, user: Path) -> dict[str, Path]:
    return {"allowlist": repo / SHARED_FILE, "allowlist-user": user}


def plan(repo: Path, user: Path, commands: list[str]) -> dict:
    scan = hook_wiring.scan(repo, user)
    return {
        "inline_deny": [
            {"rule": r, "file": str(user)} for r in scan["inline_deny_missing"]
        ],
        "guards": guard_items(scan, repo),
        "over_broad": over_broad_items(
            settings_files(repo, user), commands, (repo / ".claude" / "settings.json",)
        ),
    }


def _write(path: Path, mutate) -> bool:
    """Load, mutate and atomically write ``path`` under the settings lock;
    whether it re-reads as a JSON object."""
    with firm_core.settings_lock(path):
        settings, allow = firm_core.load_settings(path)
        mutate(settings)
        firm_core.write_settings(path, settings, allow)
    try:
        return isinstance(json.loads(path.read_text(encoding="utf-8")), dict)
    except (OSError, ValueError):
        return False


def add_deny(repo: Path, user: Path, rules: list[str]) -> dict:
    """Only the inline-code rules the scan checks are written: a mistyped
    rule is refused rather than written and reported fixed."""
    known = set(hook_wiring.REQUIRED_INLINE_DENY_RULES)
    refused = [r for r in rules if r not in known]
    accepted = [r for r in rules if r in known]

    def mutate(settings):
        deny = settings.setdefault("permissions", {}).setdefault("deny", [])
        for rule in accepted:
            if rule not in deny:
                deny.append(rule)

    parse_ok = _write(user, mutate) if accepted else True
    missing = set(hook_wiring.scan(repo, user)["inline_deny_missing"])
    return {
        "file": str(user),
        "parse_ok": parse_ok,
        "refused": refused,
        "still_missing": [r for r in accepted if r in missing],
    }


def wire(repo: Path, user: Path, scripts: list[str]) -> dict:
    scripts = list(dict.fromkeys(scripts))  # one entry per guard, however asked
    before = hook_wiring.scan(repo, user)
    items = {i["script"]: i for i in guard_items(before, repo)}
    already = [s for s in scripts if s not in items and s in before["wired"]]
    refused = [
        s
        for s in scripts
        if s not in already and (s not in items or items[s]["entry"] is None)
    ]
    by_file: dict[str, list[dict]] = {}
    for script in scripts:
        if script not in refused and script not in already:
            by_file.setdefault(items[script]["file"], []).append(items[script]["entry"])
    parsed = {}
    for file, entries in by_file.items():

        def mutate(settings, entries=entries):
            hooks = settings.setdefault("hooks", {})
            hooks.setdefault("PreToolUse", []).extend(entries)

        parsed[file] = _write(Path(file), mutate)
    after = hook_wiring.scan(repo, user)
    inert = set(after["unwired"]) | set(after["mismatched"]) | set(after["misdirected"])
    return {
        "files": sorted(by_file),
        "parse_ok": all(parsed.values()),
        "already_wired": already,
        "refused": refused,
        "still_inert": [s for s in scripts if s in inert],
    }


def _commands(days: float) -> list[str]:
    since = datetime.now(timezone.utc) - timedelta(days=days)
    return list(allowlist._iter_bash_commands(allowlist._projects_dir(), since))


def run(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="upkeep_fixes.py")
    parser.add_argument("--repo", default=None, help="main checkout (default: on main)")
    sub = parser.add_subparsers(dest="cmd", required=True)
    p_plan = sub.add_parser("plan", help="the ask's items; writes nothing")
    p_plan.add_argument(
        "--days", type=float, default=allowlist.DEFAULT_WOULD_PROMPT_DAYS
    )
    sub.add_parser("deny", help="add ticked deny rules").add_argument(
        "rules", nargs="+"
    )
    sub.add_parser("wire", help="wire ticked guards").add_argument("scripts", nargs="+")
    args = parser.parse_args(argv[1:])
    repo = Path(args.repo) if args.repo else firm_core.main_checkout()
    if repo is None:
        raise hook_wiring.HookWiringError("no worktree is on `main`; nothing scanned")
    user = hook_wiring.USER_SETTINGS
    if args.cmd == "plan":
        result, rc = plan(repo, user, _commands(args.days)), 0
    elif args.cmd == "deny":
        result = add_deny(repo, user, args.rules)
        bad = result["refused"] or result["still_missing"]
        rc = 0 if result["parse_ok"] and not bad else 1
    else:
        result = wire(repo, user, args.scripts)
        bad = result["refused"] or result["still_inert"]
        rc = 0 if result["parse_ok"] and not bad else 1
    print(json.dumps(result, indent=2))
    return rc


def main() -> int:
    try:
        return run(sys.argv)
    except (hook_wiring.HookWiringError, firm_core.SettingsError) as exc:
        print(f"upkeep-fixes: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
