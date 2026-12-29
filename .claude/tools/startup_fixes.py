#!/usr/bin/env python3
"""startup_fixes.py — the auditor's fixes for the startup report's settings gaps
and disk buckets.

The startup pass stays a dry run and ``hook_wiring.py`` stays report-only; this
tool is what the auditor's one ask (the ``audit`` skill, "The destructive
ask") drives, so a gap the report names no longer waits on a hand-filed chore.
Nothing is done unasked: ``plan`` only reads, and ``deny`` / ``wire`` / ``disk``
act on just the items the operator ticked, the tick being the approval.

* ``plan [--days N]`` — the ask's items, one JSON object:

  - ``inline_deny``: each missing inline-code ``permissions.deny`` rule, its
    fix an add to the user-level settings file (``hook_wiring.USER_SETTINGS``).
  - ``guards``: each guard ``hook_wiring`` reports unable to fire (unwired,
    mismatched or misdirected), with the file to wire it in — the file the
    report names for a mismatched or misdirected one, else the file already
    holding the most wired guards, else the shared ``settings.local.json`` —
    and the documented fail-open entry under each of its events
    (``hook_wiring.EVENT_GUARDS``, else ``PreToolUse``), only the missing ones
    for a half-wired guard. A guard with neither listed events nor a known tool
    set is ``wire by hand``: no entry is knowable for it.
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
* ``disk ID`` — the item runner: run the startup pass's disk ``fix`` item
  ``ID`` from the item list beside the stamp, its commands expanded from
  ``disk_report``'s fixed table, and print one line with the bytes freed. An
  id the current list does not hold as a disk ``fix`` is refused (exit 1);
  so is any pair the table does not hold.

The order guard weighs interpreter-led calls only, the spec's scope: a bare
``Bash(*)`` that alone covers ``git`` or ``make`` calls is still offered.

Both write atomically under the settings lock, then report ``parse_ok`` (the
file re-read as JSON) and re-run the scan, so the reply names what is still
missing. Exit 0 when everything asked for is gone from the scan, 1 otherwise,
2 when the scan could not run. Tests: ``tests/test_startup_fixes.py``.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path

import allowlist
import disk_report
import firm_core
import hook_wiring

SHARED_FILE = ".claude/settings.local.json"
# One disk command's bound: a cold `cargo clean` or `brew cleanup` over a big
# store takes minutes, never this long.
DISK_FIX_TIMEOUT = 1800
# The pass runs daily, so an item list older than this is a missed day's.
DISK_LIST_MAX_AGE = timedelta(hours=24)
FAIL_OPEN = (
    'test -f "$CLAUDE_PROJECT_DIR/.claude/hooks/{s}" || '
    "{{ echo 'guard script missing: failing open' >&2 ; exit 0 ; }} ; "
    'python3 "$CLAUDE_PROJECT_DIR/.claude/hooks/{s}"'
)
# The documented silent form of the guards that run after every call.
QUIET_FAIL_OPEN = (
    'test -f "$CLAUDE_PROJECT_DIR/.claude/hooks/{s}" || exit 0 ; '
    'python3 "$CLAUDE_PROJECT_DIR/.claude/hooks/{s}"'
)
QUIET_GUARDS = frozenset({"cycle_due.py"})


def guard_entries(
    script: str,
    missing: list[str] | None = None,
    matchers: dict[str, str] | None = None,
) -> dict | None:
    """The documented entry per hook event for ``script``, or ``None`` when
    neither its tool set nor its event set is known. An event guard gets an
    entry for each of the ``missing`` events (default: all), its matcher cut to
    the part ``matchers`` says nothing covers, so no source runs it twice."""
    form = QUIET_FAIL_OPEN if script in QUIET_GUARDS else FAIL_OPEN
    hook = {"type": "command", "command": form.format(s=script)}
    if script in hook_wiring.EVENT_GUARDS:
        events, timeout = hook_wiring.EVENT_GUARDS[script]
        if timeout:
            hook["timeout"] = timeout
        wanted = {**events, **(matchers or {})}
        return {
            event: {**({"matcher": matcher} if matcher else {}), "hooks": [dict(hook)]}
            for event, matcher in wanted.items()
            if not missing or event in missing
        }
    tools = hook_wiring.EXPECTED_TOOLS.get(script)
    if not tools:
        return None
    return {"PreToolUse": {"matcher": "|".join(sorted(tools)), "hooks": [hook]}}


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
            entries = guard_entries(
                script,
                scan["uncovered"].get(script),
                scan["uncovered_matchers"].get(script),
            )
            items.append(
                {
                    "script": script,
                    "state": state,
                    "file": str(_resolve(source, repo)),
                    "fix": "wire it" if entries else "wire by hand",
                    "entries": entries,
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
        if s not in already and (s not in items or items[s]["entries"] is None)
    ]
    by_file: dict[str, list[tuple[str, dict]]] = {}
    for script in scripts:
        if script not in refused and script not in already:
            by_file.setdefault(items[script]["file"], []).extend(
                items[script]["entries"].items()
            )
    parsed = {}
    for file, entries in by_file.items():

        def mutate(settings, entries=entries):
            hooks = settings.setdefault("hooks", {})
            for event, entry in entries:
                hooks.setdefault(event, []).append(entry)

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


def _run_fix(argv: list[str], cwd: Path) -> tuple[int, str]:
    """One table command, from the base checkout, never reading a terminal: a
    prompt would hang the runner, so stdin is closed."""
    try:
        proc = subprocess.run(
            argv,
            cwd=cwd,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            errors="replace",
            timeout=DISK_FIX_TIMEOUT,
            check=False,
        )
    except subprocess.TimeoutExpired:
        return 124, f"timed out after {DISK_FIX_TIMEOUT}s"
    except OSError as exc:
        return 127, str(exc)
    lines = (proc.stderr or proc.stdout).strip().splitlines()
    return proc.returncode, lines[0] if lines else ""


def _free_bytes(volume: str) -> int:
    st = os.statvfs(volume)
    return st.f_bavail * st.f_frsize


def disk_item(
    repo: Path,
    item_id: int,
    run=_run_fix,
    free=_free_bytes,
    home: Path | None = None,
    now: datetime | None = None,
) -> tuple[str, int]:
    """Run disk item ``item_id`` from the current pass's item list: its
    ``fixes`` pairs expanded through the fixed table (``disk_report.expand``),
    in order, stopping at the first failure. One line and an exit code: 0
    when every command ran, 1 on a refusal or a failed command. The bytes
    freed are the data volume's free-space gain, never below zero.

    The list is the last full pass's (a ``--no-doc`` preview leaves it, so
    its ids stay the document's); one older than ``DISK_LIST_MAX_AGE`` is a
    day the pass did not run, refused, since its buckets are stale."""
    import startup  # lazy: the pass's module is large, and only this reads it

    home = Path.home() if home is None else home
    now = datetime.now(timezone.utc) if now is None else now
    lead = f"disk {item_id}"
    path = startup.items_path(repo)
    try:
        body = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return f"{lead}: refused — no pass item list at {path}", 1
    try:
        ran = datetime.fromisoformat(body["ran_at"])
        age = now - (ran if ran.tzinfo else ran.replace(tzinfo=timezone.utc))
    except (KeyError, TypeError, ValueError):
        return f"{lead}: refused — the item list names no pass time", 1
    if age > DISK_LIST_MAX_AGE:
        return (
            f"{lead}: refused — the item list is from {body['ran_at']}; run the pass",
            1,
        )
    item = next((i for i in body.get("items") or [] if i.get("id") == item_id), None)
    if not (
        item
        and item.get("row") == "disk"
        and item.get("kind") == "fix"
        and item.get("fixes")
    ):
        ran = body.get("ran_at", "an unknown time")
        return f"{lead}: refused — the pass of {ran} emitted no disk fix {item_id}", 1
    try:
        sequence = disk_report.expand(item["fixes"], home, repo)
    except disk_report.FixRefused as exc:
        return f"{lead}: refused — {exc}", 1
    volume = disk_report.data_volume(home)
    before = free(volume)

    def freed() -> str:
        after = free(volume)
        gain = max(0, after - before)
        said = f"{disk_report.human(gain)} ({gain} bytes)"
        span = f"free {disk_report.human(before)} -> {disk_report.human(after)}"
        if gain == 0:
            return f"nothing ({span})"
        return f"{said} ({span})"

    for argv in sequence:
        rc, why = run(argv, repo)
        if rc != 0:
            shown = " ".join(argv)
            return f"{lead}: `{shown}` failed (rc {rc}: {why}); freed {freed()}", 1
    return f"{lead}: freed {freed()} — {item.get('text', '')}", 0


def _commands(days: float) -> list[str]:
    since = datetime.now(timezone.utc) - timedelta(days=days)
    return list(allowlist._iter_bash_commands(allowlist._projects_dir(), since))


def run(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="startup_fixes.py")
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
    sub.add_parser("disk", help="run a ticked disk item").add_argument("item", type=int)
    args = parser.parse_args(argv[1:])
    repo = Path(args.repo) if args.repo else firm_core.main_checkout()
    if repo is None:
        raise hook_wiring.HookWiringError("no worktree is on `main`; nothing scanned")
    user = hook_wiring.USER_SETTINGS
    if args.cmd == "disk":
        line, rc = disk_item(repo, args.item)
        print(line)
        return rc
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
        print(f"startup-fixes: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
