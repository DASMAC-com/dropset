#!/usr/bin/env python3
"""Dependency advisories across the workspace — ``cargo audit`` over
``Cargo.lock``, ``pnpm audit --prod`` over ``pnpm-lock.yaml``, and GitHub's
advisory database over the pinned actions — reduced to a ranked summary, beside
the node's stale base-image pins.
``make deps-audit`` runs it by hand; the daily startup pass runs it for its one
``deps`` line.

Usage (from the repo root):

    python3 .claude/tools/deps_audit.py [--full] [--json] [--top N] [--state PATH]
                                        [--advisories-out PATH] [--install]
    python3 .claude/tools/deps_audit.py check-ignores
    python3 .claude/tools/deps_audit.py add|remove|list|import ...  (see below)

**Default output** is the count by severity and the top ``--top`` (5)
advisories, each with its crate or package, the locked version and the fixed
range. ``--full`` lists every advisory, with the dependency path pnpm reports;
``--json`` prints the structured twin, which carries the startup ``line``.

**Severity.** pnpm's own (critical / high / moderate / low / info), and
GitHub's for an action (its ``medium`` read as ``moderate``). A cargo
vulnerability carries a CVSS vector, not a rating, so its rating is the CVSS 3.x
base score's band; a vector this tool cannot score reads ``unrated``. cargo's
unmaintained / unsound / yanked warnings rank last, as ``warning``.

**Pinned actions.** Every pin in the files the pin lint's hook covers (each
workflow under ``.github/workflows/`` and each ``action.yml`` under
``.github/actions/``, ``.yaml`` included), read with its line reader
(``action_pins.read_uses``): the action and the version in its ``# vX.Y.Z``
comment. One unauthenticated request to GitHub's global advisory database
(``ecosystem=actions``, ``affects`` listing each ``owner/repo@version``, and
each subpath action's full name too, since an advisory may name one) finds the
advisories; the lookup trusts the comment, so the same run resolves each
version's tag in the action's repository (``git ls-remote``, no token) and lists
a pin whose commit differs as a **pin mismatch** — a wrong comment, or a tag
that moved. A pin with no full version in its comment cannot be looked up and
is listed by line as **unchecked**. A failed request, tag lookup or file read
is a failed scanner, under the rule below.

**Base images.** Each external ``FROM`` in ``node/Dockerfile``, pinned by tag
and digest, checked anonymously against Docker Hub's tag API. No advisory names
an image build, so the question is whether a newer build exists: a dated tag
(``bookworm-20261123-slim``) is **stale** when its line has a newer date, and
any tag (``1-bookworm`` too) when its digest is not the pinned one, since the
build uses the digest. Each stale pin is one
item, naming the pinned build and the newest; the tool only reports, and an
ordinary task raises the pin. An unreachable registry, or a reference without
a tag and a digest, is a failed scanner.

**Standing exceptions** are local state, never committed: the store is
``.claude/.deps-audit-ignores/`` in the base checkout (a worktree resolves it
there), beside the run stamp, three files in cargo-audit's own format
(``[advisories] ignore = [...]``): ``audit.toml`` (RUSTSEC ids),
``pnpm-audit.toml`` and ``actions-audit.toml`` (GHSA ids). Every id carries a
trailing ``# until YYYY-MM-DD: reason`` comment on its own line. A malformed
entry fails the audit at load (exit 2, naming the file and line);
``check-ignores`` exits 1 on the same. **A missing store is not an empty one**:
the report says the store is absent, lists every advisory, and the advisory
list carries ``store_absent`` so ``deps_bumps.py`` files nothing. An ignored
advisory still counts as ``ignored``; one past its expiry is **due** — listed
as such and counted live again, so the auditor files it like any other — and an
ignore matching nothing is reported ``stale``; it is removed only on the
operator's tick. The tool applies every list itself, so the three audits share
one rule. The writes, each with ``--dry-run``:

    deps_audit.py add --id ID --ecosystem cargo|pnpm|actions --until DATE --reason TEXT
    deps_audit.py remove --id ID [--ecosystem E]
    deps_audit.py list [--full]
    deps_audit.py import --ecosystem E --file PATH

``add`` refuses a missing reason or date; ``list`` ranks by expiry; ``import``
reads a list in the store's format (a second machine's path) and skips,
counting, ids already present. A list file the store lacks reads as empty, so
restore all three (``import`` once per ecosystem) before the next audit.

**The advisory list.** ``--json`` prints the actionable set: ``advisories``,
the live unignored rows, as ``id``, ``ecosystem`` (``rust`` / ``javascript`` /
``actions``), ``severity``, ``package``, ``fixed`` (``null`` with no patched
release) and ``ignored``, plus ``version`` and ``title``; ``fixed_ids`` and
``unfixed_ids``, the live ids split by whether a fix exists; ``ignored_count``;
and the due and stale ignores, pins and stale images. ``--json --full`` adds
the ignored rows and the ranked ``findings``. A yanked crate's fix is
``cargo update``, never an ignore tick.
``--advisories-out PATH`` writes the full list, stamped, for ``deps_bumps.py``;
the startup pass keeps PATH beside its stamp. A live high or critical advisory
with no fix is listed under the head as **awaiting a fix**: it is never filed,
and becomes an ignore only on the operator's word.

**Delta.** ``--state PATH`` reads the previous run's advisory ids from PATH and
reports what is new and what resolved since — an id that merely joined an
ignore list is not counted resolved — then rewrites PATH, but only when every
audit ran. A failed scanner never resets the baseline and reports no delta,
since half the ids would read as resolved. A scanner fails when it exits
outside 0 / 1 **or** prints JSON without its findings key: pnpm reports a
registry failure as exit 1 with an ``error`` object, which would otherwise read
as an all-clear. The startup pass keeps PATH untracked beside its own stamp.

**Install on demand, never unattended.** ``cargo-audit`` is not a toolchain
prerequisite. Under ``--install`` (which ``make deps-audit`` passes) an absent
``cargo audit`` is built once at the pinned ``CARGO_AUDIT_VERSION`` with
``--locked``; without it — the startup pass — absence is a failed-scanner line
naming the make target, so no crate build script runs unwatched.

Exit status: 0 no unignored advisory, 1 advisories found (or a pin mismatched,
unchecked or stale), 2 a scanner failed (the output names it; the other scanners'
findings still print).

Stdlib only; a skill-tool under ``.claude/tools/``, deliberately **not** a Cargo
workspace member. Tests live in ``tests/test_deps_audit.py``.
"""

from __future__ import annotations

import argparse
import http.client
import json
import math
import re
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Callable

import action_pins
import dev_config

REPO_ROOT = Path(__file__).resolve().parents[2]
# The standing exceptions are local state, one file per scanner, under the base
# checkout's agent directory beside this tool's run stamp.
STORE_DIRNAME = ".deps-audit-ignores"
CARGO_IGNORES = "audit.toml"
PNPM_IGNORES = "pnpm-audit.toml"
ACTIONS_IGNORES = "actions-audit.toml"
IGNORE_NAMES = {
    "cargo": CARGO_IGNORES,
    "pnpm": PNPM_IGNORES,
    "actions": ACTIONS_IGNORES,
}
IGNORE_FILES = tuple(IGNORE_NAMES.values())
IGNORE_HEADER = (
    "# Standing exceptions, one id per line with a trailing\n"
    "# `# until YYYY-MM-DD: reason`; managed by .claude/tools/deps_audit.py.\n"
)
_IGNORE_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")

# Ranked most-severe first; anything else sorts after `warning`.
SEVERITIES = ("critical", "high", "moderate", "low", "info", "unrated", "warning")
TOP = 5

# The bands a bump task is filed for; the rest stay a count in the report.
FILED_SEVERITIES = ("critical", "high")
# The ecosystem each scanner covers, the bump tasks' batching key.
ECOSYSTEMS = {"cargo": "rust", "pnpm": "javascript", "actions": "actions"}
# The advisory list's contract with `deps_bumps.py`; `version` and `title`
# ride along for the task body.
ADVISORY_FIELDS = ("id", "ecosystem", "severity", "package", "fixed", "ignored")
NO_FIX = "no fix"
# A yanked crate is fixed by the lockfile moving, never by an ignore tick.
YANK_FIX = "cargo update"
NPM_UNPATCHED = "<0.0.0"

# The cargo-audit release `--install` builds; bump it deliberately, by hand.
CARGO_AUDIT_VERSION = "0.22.2"

# cargo-audit is built from source on first use, which takes minutes.
TIMEOUT_INSTALL = 900
TIMEOUT_AUDIT = 300
TIMEOUT_HTTP = 30
TIMEOUT_TAG = 60

# GitHub's global advisory database: unauthenticated, about one request a day.
ADVISORY_API = "https://api.github.com/advisories"
# One page; a fuller answer fails closed rather than drop the rest.
ADVISORY_PAGE = 100
# GitHub's severity words onto this tool's bands.
GITHUB_SEVERITY = {"medium": "moderate", "unknown": "unrated"}
# The pin lint hook's file set (`cfg/pre-commit-lint.yml`, `action-pins`), its
# twin: a workflow or action file it covers and this misses goes unaudited.
WORKFLOWS = Path(".github/workflows")
ACTIONS = Path(".github/actions")
YAML_SUFFIXES = (".yml", ".yaml")

# The base images, read anonymously from Docker Hub's tag API.
DOCKERFILE = Path("node/Dockerfile")
DOCKER_HUB_API = "https://hub.docker.com/v2/repositories"
HUB_PAGE = 100
# A dated line held about 200 tags at this writing: two pages.
HUB_PAGES = 10

Runner = Callable[[list[str], float, "str | None"], "tuple[int, str, str]"]
# `(status, body)` for a GET; status 0 is a transport failure, body its reason.
Fetcher = Callable[[str, float], "tuple[int, str]"]


def real_run(cmd: list[str], timeout: float, cwd: str | None = None):
    """``(rc, stdout, stderr)``; a timeout or a missing binary is an rc."""
    try:
        proc = subprocess.run(
            cmd, capture_output=True, text=True, timeout=timeout, cwd=cwd, check=False
        )
    except subprocess.TimeoutExpired:
        return 124, "", f"timed out after {timeout:g}s"
    except OSError as e:
        return 127, "", str(e)
    return proc.returncode, proc.stdout, proc.stderr


def real_fetch(url: str, timeout: float) -> tuple[int, str]:
    """An unauthenticated GET; an HTTP error is its status and GitHub's
    message (a rate limit says so), a transport failure status 0."""
    request = urllib.request.Request(
        url,
        headers={
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "deps-audit",
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return response.status, response.read().decode("utf-8")
    except urllib.error.HTTPError as e:
        return e.code, _error_message(e)
    # A truncated body or a malformed status line is an `HTTPException`,
    # which neither `URLError` nor `OSError` covers.
    except (urllib.error.URLError, OSError, http.client.HTTPException) as e:
        return 0, str(e) or type(e).__name__


def _error_message(error: urllib.error.HTTPError) -> str:
    """GitHub's ``message`` from an error body, else the HTTP reason."""
    try:
        message = json.loads(error.read().decode("utf-8", "replace")).get("message")
    except (OSError, ValueError, AttributeError, http.client.HTTPException):
        message = None
    return str(message or error.reason or "")


def first_line(text: str) -> str:
    return (text.strip().splitlines() or [""])[0][:160]


# --- ignore lists ------------------------------------------------------------

_IGNORE_ENTRY = re.compile(r'^\s*"([^"]+)"\s*,?\s*(?:#\s*(.*?))?\s*$')
_UNTIL = re.compile(r"^until\s+(\S+?):\s*(.*)$")


def parse_comment(comment: str) -> tuple[str, date | None]:
    """``(reason, expiry)`` from ``until YYYY-MM-DD: reason``; a comment with
    no well-formed ``until`` prefix is all reason and no expiry."""
    match = _UNTIL.match(comment)
    if not match:
        return comment, None
    try:
        expires = date.fromisoformat(match.group(1))
    except ValueError:
        return comment, None
    return match.group(2).strip(), expires


def parse_ignores(text: str) -> tuple[dict[str, dict], list[str]]:
    """``({id: {"reason", "expires"}}, [problems])`` from an ``ignore = [...]``
    array written one id per line, each with a trailing
    ``# until YYYY-MM-DD: reason``. An id with no reason is not ignored at all;
    one with a reason but no expiry is ignored and still named a problem, so
    ``check-ignores`` fails on either."""
    reasons: dict[str, dict] = {}
    unreasoned: list[str] = []
    inside = False
    for number, line in enumerate(text.splitlines(), 1):
        stripped = line.strip()
        if not inside:
            if re.match(r"^ignore\s*=\s*\[", stripped):
                inside = True
                stripped = stripped.split("[", 1)[1].strip()
            else:
                continue
        if stripped.startswith("]"):
            inside = False
            continue
        if not stripped or stripped.startswith("#"):
            continue
        match = _IGNORE_ENTRY.match(stripped)
        if not match:
            # An inline `ignore = ["A", "B"]` hides which reason is whose.
            unreasoned.append(f"line {number}: {stripped}")
            continue
        ident = match.group(1)
        reason, expires = parse_comment((match.group(2) or "").strip())
        if not reason:
            unreasoned.append(f"line {number}: {ident}: no reason")
            continue
        reasons[ident] = {
            "reason": reason,
            "expires": expires.isoformat() if expires else None,
        }
        if expires is None:
            unreasoned.append(f"line {number}: {ident}: no expiry")
    return reasons, unreasoned


def due_ignores(ignores: dict[str, dict], today: date) -> list[str]:
    """The ignored ids past their expiry: due, so counted live again."""
    return sorted(
        ident
        for ident, entry in ignores.items()
        if entry.get("expires") and date.fromisoformat(entry["expires"]) < today
    )


def store_dir(root: Path) -> Path:
    """The ignore store: the base checkout's, so a worktree and the base resolve
    one directory. A root with no ``.git`` is its own base."""
    try:
        base = dev_config.base_checkout(root)
    except dev_config.DevConfigError:
        base = root
    return base / ".claude" / STORE_DIRNAME


def load_ignores(store: Path, name: str) -> tuple[dict[str, dict], list[str]]:
    """One list's entries and its problems; a missing file is an empty list
    (a missing *store* is the caller's ``store.is_dir()`` question)."""
    try:
        return parse_ignores((store / name).read_text("utf-8"))
    except FileNotFoundError:
        return {}, []


def entry_line(ident: str, until: str, reason: str) -> str:
    return f'  "{ident}", # until {until}: {reason}\n'


def _write_atomic(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    tmp.replace(path)


def _add_lines(text: str, lines: list[str]) -> str:
    """``text`` with ``lines`` before the array's closing bracket; an empty
    ``text`` gets a fresh file."""
    if not text.strip():
        return f"{IGNORE_HEADER}[advisories]\nignore = [\n{''.join(lines)}]\n"
    rows = text.splitlines(keepends=True)
    close = max(
        (n for n, r in enumerate(rows) if r.strip().startswith("]")), default=None
    )
    if close is None:
        raise ValueError("no closing `]` in the list")
    return "".join(rows[:close] + lines + rows[close:])


def _read_list(store: Path, name: str) -> str:
    try:
        return (store / name).read_text("utf-8")
    except FileNotFoundError:
        return ""


def add_entry(
    store: Path, ecosystem: str, ident: str, until: str, reason: str, dry_run: bool
) -> str:
    """Add one ignore; a missing reason or date, a bad id and a duplicate are
    refused with a ``ValueError``."""
    reason = (reason or "").strip()
    if not _IGNORE_ID.fullmatch(ident or ""):
        raise ValueError(f"not an advisory id: {ident!r}")
    # `parse_ignores` reads by `splitlines`, which splits on more than `\n`; a
    # reason built from an advisory title must not carry a line break.
    if not reason or len(reason.splitlines()) != 1 or not reason.isprintable():
        raise ValueError("an ignore needs a one-line, printable reason")
    try:
        until = date.fromisoformat(until or "").isoformat()
    except ValueError:
        raise ValueError("an ignore needs an expiry date, YYYY-MM-DD") from None
    name = IGNORE_NAMES[ecosystem]
    text = _read_list(store, name)
    if ident in parse_ignores(text)[0]:
        raise ValueError(f"{ident} is already in {name}")
    if not dry_run:
        _write_atomic(
            store / name, _add_lines(text, [entry_line(ident, until, reason)])
        )
    return f"{'would add' if dry_run else 'added'} {ident} to {name}, until {until}"


def remove_entry(store: Path, ident: str, ecosystem: str | None, dry_run: bool) -> str:
    """Remove an id from the named list, or from whichever holds it."""
    names = [IGNORE_NAMES[ecosystem]] if ecosystem else list(IGNORE_FILES)
    for name in names:
        text = _read_list(store, name)
        rows = text.splitlines(keepends=True)
        kept = [
            r
            for r in rows
            if (m := _IGNORE_ENTRY.match(r.strip())) is None or m.group(1) != ident
        ]
        if len(kept) == len(rows):
            continue
        if not dry_run:
            _write_atomic(store / name, "".join(kept))
        return f"{'would remove' if dry_run else 'removed'} {ident} from {name}"
    raise ValueError(f"{ident} is in no list")


def import_entries(store: Path, ecosystem: str, source: Path, dry_run: bool) -> str:
    """Import a list in the store's format into one ecosystem's list. Ids already
    present are skipped and counted; a malformed source imports nothing."""
    entries, problems = parse_ignores(source.read_text("utf-8"))
    if problems:
        raise ValueError(f"{source}: " + "; ".join(problems))
    name = IGNORE_NAMES[ecosystem]
    text = _read_list(store, name)
    present = parse_ignores(text)[0]
    fresh = {i: e for i, e in entries.items() if i not in present}
    skipped = len(entries) - len(fresh)
    if fresh and not dry_run:
        lines = [entry_line(i, e["expires"], e["reason"]) for i, e in fresh.items()]
        _write_atomic(store / name, _add_lines(text, lines))
    verb = "would import" if dry_run else "imported"
    return f"{verb} {len(fresh)} into {name}, skipped {skipped} already present"


def list_entries(store: Path, full: bool, top: int) -> str:
    """The entries ranked by expiry, soonest first; a summary unless ``full``."""
    rows = []
    for ecosystem, name in IGNORE_NAMES.items():
        for ident, e in load_ignores(store, name)[0].items():
            rows.append((e["expires"] or "", ecosystem, ident, e["reason"]))
    rows.sort()
    counts = ", ".join(
        f"{sum(r[1] == eco for r in rows)} {eco}" for eco in IGNORE_NAMES
    )
    out = [f"{len(rows)} ignore(s): {counts}"]
    for until, ecosystem, ident, reason in rows if full else rows[:top]:
        out.append(f"  {until or 'no date':<10} {ecosystem:<7} {ident}  {reason[:80]}")
    if not full and len(rows) > top:
        out.append(f"  … {len(rows) - top} more (--full lists them)")
    return "\n".join(out)


# --- CVSS --------------------------------------------------------------------

_CVSS3 = {
    "AV": {"N": 0.85, "A": 0.62, "L": 0.55, "P": 0.2},
    "AC": {"L": 0.77, "H": 0.44},
    "UI": {"N": 0.85, "R": 0.62},
    "CIA": {"H": 0.56, "L": 0.22, "N": 0.0},
}


def _roundup(value: float) -> float:
    scaled = round(value * 100000)
    if scaled % 10000 == 0:
        return scaled / 100000.0
    return (math.floor(scaled / 10000) + 1) / 10.0


def cvss3_score(vector: str) -> float | None:
    """The CVSS 3.x base score of ``vector``, or None when it is not one."""
    parts = vector.split("/")
    if not parts or not parts[0].startswith("CVSS:3"):
        return None
    try:
        m = dict(p.split(":", 1) for p in parts[1:])
        changed = m["S"] == "C"
        pr = {"N": 0.85, "L": 0.68 if changed else 0.62, "H": 0.5 if changed else 0.27}
        cia = [_CVSS3["CIA"][m[k]] for k in ("C", "I", "A")]
        exploit = (
            8.22
            * _CVSS3["AV"][m["AV"]]
            * _CVSS3["AC"][m["AC"]]
            * pr[m["PR"]]
            * _CVSS3["UI"][m["UI"]]
        )
    except (KeyError, ValueError):
        return None
    iss = 1 - (1 - cia[0]) * (1 - cia[1]) * (1 - cia[2])
    if changed:
        impact = 7.52 * (iss - 0.029) - 3.25 * (iss - 0.02) ** 15
    else:
        impact = 6.42 * iss
    if impact <= 0:
        return 0.0
    total = (impact + exploit) * (1.08 if changed else 1.0)
    return _roundup(min(total, 10.0))


def band(score: float | None) -> str:
    if score is None:
        return "unrated"
    if score >= 9.0:
        return "critical"
    if score >= 7.0:
        return "high"
    if score >= 4.0:
        return "moderate"
    if score > 0:
        return "low"
    return "info"


# --- parsing -----------------------------------------------------------------


def parse_cargo(data: dict) -> list[dict]:
    """Findings from ``cargo audit --json``: its vulnerabilities, then its
    unmaintained / unsound / yanked warnings."""
    found: list[dict] = []
    for vuln in (data.get("vulnerabilities") or {}).get("list") or []:
        adv = vuln.get("advisory") or {}
        pkg = vuln.get("package") or {}
        found.append(
            {
                "source": "cargo",
                "id": adv.get("id", "?"),
                "package": pkg.get("name", adv.get("package", "?")),
                "version": pkg.get("version", "?"),
                "severity": band(cvss3_score(adv.get("cvss") or "")),
                "fixed": ", ".join((vuln.get("versions") or {}).get("patched") or [])
                or NO_FIX,
                "title": adv.get("title", ""),
                "paths": [],
            }
        )
    for kind, warnings in (data.get("warnings") or {}).items():
        for warn in warnings or []:
            adv = warn.get("advisory") or {}
            pkg = warn.get("package") or {}
            name, version = pkg.get("name", "?"), pkg.get("version", "?")
            found.append(
                {
                    "source": "cargo",
                    # A yanked crate has no advisory, so no id of its own.
                    "id": adv.get("id") or f"{kind}:{name}@{version}",
                    "package": name,
                    "version": version,
                    "severity": "warning",
                    "fixed": ", ".join(
                        (warn.get("versions") or {}).get("patched") or []
                    )
                    or (YANK_FIX if kind == "yanked" else NO_FIX),
                    "title": f"{kind}: {adv.get('title') or 'yanked from crates.io'}",
                    "paths": [],
                }
            )
    return found


def parse_pnpm(data: dict) -> list[dict]:
    """Findings from ``pnpm audit --json``, one per advisory, keyed by its GHSA
    id (stable across registries, unlike npm's numeric key)."""
    found: list[dict] = []
    for key, adv in (data.get("advisories") or {}).items():
        findings = adv.get("findings") or []
        versions = sorted({f.get("version", "?") for f in findings})
        paths = [p for f in findings for p in f.get("paths") or []]
        found.append(
            {
                "source": "pnpm",
                "id": adv.get("github_advisory_id") or str(key),
                "package": adv.get("module_name", "?"),
                "version": ", ".join(versions) or "?",
                "severity": adv.get("severity") or "unrated",
                # npm's audit format writes an unpatched advisory's range as
                # `<0.0.0`: no release is patched, so it is no fix.
                "fixed": (
                    NO_FIX
                    if (adv.get("patched_versions") or "").strip()
                    in ("", NPM_UNPATCHED)
                    else adv["patched_versions"]
                ),
                "title": adv.get("title", ""),
                "paths": paths,
            }
        )
    return found


def _patched(vuln: dict) -> str | None:
    """``first_patched_version``: a string, or ``{"identifier": ...}`` in the
    API's older shape."""
    patched = vuln.get("first_patched_version")
    if isinstance(patched, dict):
        patched = patched.get("identifier")
    return patched if isinstance(patched, str) and patched else None


def parse_actions(data: list, pins: list[dict]) -> list[dict]:
    """Findings from the advisory database's answer, one per advisory and
    pinned action it names, by its repository or a subpath action's full name.
    A withdrawn advisory is dropped."""
    by_name: dict[str, list[dict]] = {}
    for pin in pins:
        for name in pin_names(pin):
            by_name.setdefault(name.lower(), []).append(pin)
    found: dict[tuple[str, str], dict] = {}
    for adv in data:
        if adv.get("withdrawn_at"):
            continue
        ident = adv.get("ghsa_id") or "?"
        severity = (adv.get("severity") or "unknown").lower()
        for vuln in adv.get("vulnerabilities") or []:
            pkg = vuln.get("package") or {}
            name = pkg.get("name") or ""
            mine = by_name.get(name.lower())
            if pkg.get("ecosystem") != "actions" or not mine:
                continue
            # Keyed by the pins matched, not the name: an advisory naming both
            # `owner/repo` and a subpath of it is one finding per pin set.
            found.setdefault(
                (ident, tuple(sorted(p["where"] for p in mine))),
                {
                    "source": "actions",
                    "id": ident,
                    "package": name,
                    "version": ", ".join(sorted({p["version"] for p in mine})),
                    "severity": GITHUB_SEVERITY.get(severity, severity),
                    "fixed": _patched(vuln) or NO_FIX,
                    "title": adv.get("summary") or "",
                    "paths": sorted({p["where"] for p in mine}),
                },
            )
    return list(found.values())


def rank(findings: list[dict]) -> list[dict]:
    order = {s: i for i, s in enumerate(SEVERITIES)}
    return sorted(
        findings,
        key=lambda f: (order.get(f["severity"], len(SEVERITIES)), f["id"]),
    )


# --- running -----------------------------------------------------------------


def _json_of(out: str) -> dict:
    data = json.loads(out)
    if not isinstance(data, dict):
        raise ValueError("audit printed JSON that is not an object")
    return data


def _findings_of(out: str, key: str) -> dict:
    """The audit's JSON, refused unless it carries its findings ``key``: exit 1
    is also how pnpm reports its OWN failure, as ``{"error": ...}``, and reading
    that as zero findings would be a silent all-clear."""
    data = _json_of(out)
    error = data.get("error")
    if error is not None or not isinstance(data.get(key), dict):
        detail = error.get("message") if isinstance(error, dict) else error
        reason = f": {first_line(str(detail))}" if detail is not None else ""
        raise ValueError(f"no {key!r} in the audit's JSON{reason}")
    return data


def audit_cargo(run: Runner, root: Path, install: bool = False) -> dict:
    """``cargo audit --json``; with ``install``, building the pinned cargo-audit
    first if it is absent. Exit 1 means advisories found, not failure."""
    rc, _out, _err = run(["cargo", "audit", "--version"], 60, str(root))
    if rc != 0:
        if not install:
            raise RuntimeError("cargo-audit absent; `make deps-audit` installs it")
        rc, _out, err = run(
            [
                "cargo",
                "install",
                "cargo-audit",
                "--version",
                CARGO_AUDIT_VERSION,
                "--locked",
            ],
            TIMEOUT_INSTALL,
            str(root),
        )
        if rc != 0:
            raise RuntimeError(f"cargo-audit install failed: {first_line(err)}")
    rc, out, err = run(["cargo", "audit", "--json"], TIMEOUT_AUDIT, str(root))
    if rc not in (0, 1):
        raise RuntimeError(f"cargo audit exited {rc}: {first_line(err)}")
    return _findings_of(out, "vulnerabilities")


def audit_pnpm(run: Runner, root: Path, install: bool = False) -> dict:
    """``pnpm audit --prod --json`` at the workspace root, which covers every
    workspace package. Exit 1 means advisories found — or pnpm's own failure,
    which ``_findings_of`` tells apart."""
    rc, out, err = run(["pnpm", "audit", "--prod", "--json"], TIMEOUT_AUDIT, str(root))
    if rc not in (0, 1):
        raise RuntimeError(f"pnpm audit exited {rc}: {first_line(err or out)}")
    return _findings_of(out, "advisories")


def pin_files(root: Path) -> list[Path]:
    """The files the pin lint covers: the workflows and every local action."""
    workflows = (root / WORKFLOWS).glob("*")
    actions = [p for s in YAML_SUFFIXES for p in (root / ACTIONS).rglob(f"action{s}")]
    return sorted(p for p in workflows if p.suffix in YAML_SUFFIXES) + sorted(actions)


def read_pins(root: Path) -> tuple[list[dict], list[str]]:
    """``(pins, unchecked)``: each external pin as ``repo`` (``owner/repo``),
    ``action`` (with any subpath), ``version`` (its comment, no ``v``),
    ``tag``, ``commit`` and ``where`` (``path:line``); and, by line, every
    external reference the advisory lookup cannot read — no full version in
    its comment, or not a full-commit pin at all. An unreadable file raises,
    so the caller names a failed scanner."""
    pins: list[dict] = []
    unchecked: list[str] = []
    for path in pin_files(root):
        rel = path.relative_to(root).as_posix()
        for uses in action_pins.read_uses(path.read_text("utf-8")):
            where = f"{rel}:{uses.line}"
            if uses.ref is not None and uses.ref.startswith("./"):
                continue
            if action_pins.judge(uses) is not None:
                unchecked.append(where)
                continue
            # `judge` passed, so the reference matches the lint's grammar.
            rev = action_pins.EXTERNAL.match(uses.ref).group("rev")
            action = uses.ref.removesuffix(f"@{rev}")
            pins.append(
                {
                    "repo": "/".join(action.split("/")[:2]),
                    "action": action,
                    "version": uses.comment.removeprefix("v"),
                    "tag": uses.comment,
                    "commit": rev,
                    "where": where,
                }
            )
    return pins, unchecked


def pin_names(pin: dict) -> set[str]:
    """The package names an advisory may give a pin: its repository, and a
    subpath action's full name (``owner/repo/path``)."""
    return {pin["repo"], pin.get("action") or pin["repo"]}


def audit_actions(fetch: Fetcher, pins: list[dict]) -> list:
    """The advisory database's answer for every pinned name at its version,
    in one request; none at all with no pin."""
    affects = sorted({f"{n}@{p['version']}" for p in pins for n in pin_names(p)})
    if not affects:
        return []
    query = urllib.parse.urlencode(
        {
            "ecosystem": "actions",
            "affects": ",".join(affects),
            "per_page": ADVISORY_PAGE,
        }
    )
    status, body = fetch(f"{ADVISORY_API}?{query}", TIMEOUT_HTTP)
    if status != 200:
        what = f"answered {status}" if status else "failed"
        raise RuntimeError(f"advisory lookup {what}: {first_line(body)}")
    data = json.loads(body)
    if not isinstance(data, list):
        raise ValueError("advisory lookup printed JSON that is not a list")
    if len(data) >= ADVISORY_PAGE:
        raise RuntimeError(f"advisory lookup filled a {ADVISORY_PAGE}-row page")
    return data


def tag_commit(run: Runner, repo: str, tag: str) -> str | None:
    """The commit ``tag`` names in ``repo`` (an annotated tag peeled), or
    ``None`` when the repository has no such tag."""
    ref = f"refs/tags/{tag}"
    rc, out, err = run(
        [
            "env",
            "GIT_TERMINAL_PROMPT=0",
            "git",
            "ls-remote",
            "--tags",
            f"https://github.com/{repo}.git",
            ref,
            f"{ref}^{{}}",
        ],
        TIMEOUT_TAG,
        None,
    )
    if rc != 0:
        raise RuntimeError(f"git ls-remote exited {rc}: {first_line(err)}")
    refs = {}
    for line in out.splitlines():
        sha, _, name = line.partition("\t")
        refs[name.strip()] = sha.strip()
    return refs.get(f"{ref}^{{}}") or refs.get(ref)


def check_pins(run: Runner, pins: list[dict]) -> tuple[list[str], list[str]]:
    """``(mismatched, errors)``: each pin whose commit is not its comment's
    tag, by line; and the failed tag lookups, as one failed-scanner line."""
    mismatched: list[str] = []
    failures: list[str] = []
    resolved: dict[tuple[str, str], str | None] = {}
    failed: set[tuple[str, str]] = set()
    for pin in pins:
        key = (pin["repo"], pin["tag"])
        if key not in resolved and key not in failed:
            try:
                resolved[key] = tag_commit(run, *key)
            except RuntimeError as e:
                failures.append(f"{pin['repo']} {pin['tag']}: {e}")
                failed.add(key)
        if key in failed:
            continue
        actual = resolved[key]
        if actual is None:
            mismatched.append(f"{pin['where']} (no tag {pin['tag']})")
        elif actual != pin["commit"]:
            mismatched.append(f"{pin['where']} ({pin['tag']} is {actual[:12]})")
    errors = (
        [f"actions tags: {len(failures)} lookup(s) failed, first {failures[0]}"]
        if failures
        else []
    )
    return mismatched, errors


# --- base images -------------------------------------------------------------

_FROM = re.compile(
    r"^FROM\s+(?:--platform=\S+\s+)?(?P<ref>\S+)(?:\s+AS\s+(?P<stage>\S+))?\s*$",
    re.IGNORECASE,
)
_IMAGE_PIN = re.compile(
    r"^(?P<image>[a-z0-9][a-z0-9._/-]*):(?P<tag>\w[\w.-]*)"
    r"@(?P<digest>sha256:[0-9a-f]{64})$"
)
# A dated release: the date is the build, the rest of the tag is its line.
_DATED = re.compile(r"^(?P<prefix>.*?-)(?P<date>\d{8})(?P<suffix>(?:-.*)?)$")


def read_images(root: Path) -> list[dict]:
    """Each external ``FROM`` in the node's Dockerfile as ``image``, ``tag``,
    ``digest`` and ``where`` (``path:line``); a ``FROM`` naming an earlier
    stage is skipped. No Dockerfile is no image. An external reference without
    a tag and a digest, or off Docker Hub, raises: it cannot be checked."""
    path = root / DOCKERFILE
    if not path.exists():
        return []
    images: list[dict] = []
    stages: set[str] = set()
    for n, line in enumerate(path.read_text("utf-8").splitlines(), 1):
        match = _FROM.match(line.strip())
        if not match:
            continue
        ref, stage = match.group("ref"), match.group("stage")
        if stage:
            stages.add(stage.lower())
        if ref.lower() in stages:
            continue
        where = f"{DOCKERFILE.as_posix()}:{n}"
        pin = _IMAGE_PIN.match(ref)
        if not pin:
            raise ValueError(f"{where} is not pinned by tag and digest: {ref}")
        first = pin.group("image").split("/")[0]
        if "/" in pin.group("image") and ("." in first or first == "localhost"):
            raise ValueError(f"{where} is not a Docker Hub image: {ref}")
        images.append({**pin.groupdict(), "where": where})
    return images


def hub_repo(image: str) -> str:
    """Docker Hub's repository path: an official image sits under ``library``."""
    return image if "/" in image else f"library/{image}"


def _hub_json(fetch: Fetcher, url: str) -> dict:
    status, body = fetch(url, TIMEOUT_HTTP)
    if status != 200:
        what = f"answered {status}" if status else "failed"
        raise RuntimeError(f"Docker Hub {what}: {first_line(body)}")
    data = json.loads(body)
    if not isinstance(data, dict):
        raise ValueError("Docker Hub printed JSON that is not an object")
    return data


def newest_dated(fetch: Fetcher, pin: dict, dated: re.Match) -> str:
    """The newest tag of the pin's dated line (the same prefix and suffix), the
    pinned tag when none is newer. Pages the tag list to its end."""
    prefix, suffix = dated.group("prefix"), dated.group("suffix")
    line = re.compile(rf"^{re.escape(prefix)}(\d{{8}}){re.escape(suffix)}$")
    # The filter is a substring match; the century narrows it to dated tags.
    name = prefix + dated.group("date")[:2]
    query = urllib.parse.urlencode({"name": name, "page_size": HUB_PAGE})
    url: str | None = f"{DOCKER_HUB_API}/{hub_repo(pin['image'])}/tags?{query}"
    newest = (dated.group("date"), pin["tag"])
    # A list naming no tag of the line is a broken lookup, not a pass; an old
    # pin pruned from the registry still has its line's newer tags.
    seen = False
    for _ in range(HUB_PAGES):
        data = _hub_json(fetch, url)
        for row in data["results"]:
            found = line.match(row["name"])
            seen = seen or found is not None
            if found and found.group(1) > newest[0]:
                newest = (found.group(1), row["name"])
        url = data.get("next")
        if not url:
            if not seen:
                raise ValueError(f"Docker Hub listed no tag of {pin['tag']}'s line")
            return newest[1]
        if not isinstance(url, str) or not url.startswith(f"{DOCKER_HUB_API}/"):
            raise ValueError(f"Docker Hub paged off its API: {str(url)[:80]}")
    raise RuntimeError(f"Docker Hub tag list ran past {HUB_PAGES} pages")


def tag_digest(fetch: Fetcher, pin: dict) -> str:
    """The digest the pin's tag names now: its multi-arch index's."""
    url = f"{DOCKER_HUB_API}/{hub_repo(pin['image'])}/tags/{pin['tag']}"
    digest = _hub_json(fetch, url).get("digest")
    if not isinstance(digest, str) or not digest.startswith("sha256:"):
        raise ValueError(f"Docker Hub gave {pin['tag']} no digest")
    return digest


def check_images(fetch: Fetcher, images: list[dict]) -> tuple[list[str], list[str]]:
    """``(stale, errors)``: one line per stale pin (the image, the pinned build
    and the newest), and the failed lookups as one failed-scanner line. A dated
    tag is stale when its line has a newer date; any pin when its tag's digest
    is not the pinned one."""
    stale: list[str] = []
    failures: list[str] = []
    for pin in images:
        name = f"{pin['image']}:{pin['tag']}"
        dated = _DATED.match(pin["tag"])
        try:
            if dated:
                newest = newest_dated(fetch, pin, dated)
                if newest != pin["tag"]:
                    stale.append(f"{name} -> {newest} ({pin['where']})")
                    continue
            # The build uses the digest: a dated tag raised without it (or a
            # moving tag that moved) still builds the old image.
            digest = tag_digest(fetch, pin)
            if digest != pin["digest"]:
                was, now = pin["digest"][7:19], digest[7:19]
                stale.append(f"{name}@{was} -> @{now} ({pin['where']})")
        except KeyError as e:
            failures.append(f"{name}: Docker Hub reply has no {e}")
        except (RuntimeError, ValueError, TypeError) as e:
            failures.append(f"{name}: {first_line(str(e))}")
    errors = (
        [f"images: {len(failures)} lookup(s) failed, first {failures[0]}"]
        if failures
        else []
    )
    return stale, errors


# --- summary -----------------------------------------------------------------


def read_state(path: Path) -> list[str] | None:
    try:
        ids = json.loads(path.read_text("utf-8")).get("ids")
    except (OSError, ValueError, AttributeError):
        return None
    if not isinstance(ids, list):
        return None
    return [i for i in ids if isinstance(i, str)]


def write_state(path: Path, ids: list[str], now: datetime) -> None:
    path.write_text(
        json.dumps({"ran_at": now.isoformat(), "ids": ids}) + "\n", encoding="utf-8"
    )


def advisory(f: dict, ignored: bool) -> dict:
    """One row of the machine-readable advisory list ``deps_bumps.py`` reads."""
    return {
        "id": f["id"],
        "ecosystem": ECOSYSTEMS.get(f["source"], f["source"]),
        "severity": f["severity"],
        "package": f["package"],
        "fixed": None if f["fixed"] == NO_FIX else f["fixed"],
        "ignored": ignored,
        "version": f["version"],
        "title": f["title"],
    }


def actionable(summary: dict) -> dict:
    """The default ``--json`` view: live advisories split into ``fixed`` and
    ``unfixed``, the due and stale ignores, the pins and stale images. The
    ignored rows and the ranked ``findings`` stay behind ``--full``."""
    live = [a for a in summary.get("advisories", []) if not a["ignored"]]
    out = {
        k: v
        for k, v in summary.items()
        if k not in ("findings", "advisories", "ignored")
    }
    out["advisories"] = live
    out["fixed_ids"] = [a["id"] for a in live if a["fixed"]]
    out["unfixed_ids"] = [a["id"] for a in live if not a["fixed"]]
    out["ignored_count"] = len(summary.get("ignored", []))
    return out


def summarize(
    findings: list[dict],
    ignores: dict[str, dict],
    previous: list[str] | None,
    errors: list[str],
    top: int = TOP,
    today: date | None = None,
    mismatched_pins: list[str] | None = None,
    unchecked_pins: list[str] | None = None,
    stale_images: list[str] | None = None,
    store_absent: bool = False,
) -> dict:
    # An ignore past its expiry is due: it stops hiding its advisory.
    due = due_ignores(ignores, today) if today else []
    listed, ignores = set(ignores), {i: e for i, e in ignores.items() if i not in due}
    live = rank([f for f in findings if f["id"] not in ignores])
    seen = {f["id"] for f in findings}
    counts = {s: 0 for s in SEVERITIES}
    for f in live:
        counts[f["severity"]] = counts.get(f["severity"], 0) + 1
    ids = sorted({f["id"] for f in live})
    # No delta over a partial run: the failed scanner's ids would all read as
    # resolved. An id that only joined an ignore list did not resolve either.
    delta = None
    if previous is not None and not errors:
        delta = {
            "new": sorted(set(ids) - set(previous)),
            "resolved": sorted(set(previous) - set(ids) - listed),
        }
    summary = {
        "total": len(live),
        "counts": {s: n for s, n in counts.items() if n},
        "top": live[:top],
        "findings": live,
        "ids": ids,
        "ignored": sorted(i for i in ignores if i in seen),
        # A failed scanner matched none of its own ignores; calling them stale
        # would ask for exceptions that are still needed to be deleted.
        "stale_ignores": [] if errors else sorted(i for i in listed if i not in seen),
        "due_ignores": [i for i in due if i in seen],
        "awaiting_fix": [
            f["id"]
            for f in live
            if f["severity"] in FILED_SEVERITIES and f["fixed"] == NO_FIX
        ],
        "advisories": [advisory(f, f["id"] in ignores) for f in rank(findings)],
        # The advisory lookup trusts each pin's comment; these it cannot.
        "mismatched_pins": mismatched_pins or [],
        "unchecked_pins": unchecked_pins or [],
        # A base image takes its fixes as a newer build, never an advisory.
        "stale_images": stale_images or [],
        "store_absent": store_absent,
        "delta": delta,
        "errors": errors,
    }
    summary["head"] = startup_head(summary)
    summary["parts"] = startup_parts(summary)
    summary["line"] = startup_line(summary)
    return summary


def counts_text(counts: dict[str, int]) -> str:
    return ", ".join(f"{n} {s}" for s, n in counts.items()) or "none"


def startup_head(summary: dict) -> str:
    """The startup report's deps line: advisories by severity."""
    return f"{summary['total']} advisories ({counts_text(summary['counts'])})"


def startup_parts(summary: dict) -> list[str]:
    """The items the startup report lists under :func:`startup_head`, one per
    line: the delta, the ignores, a failed scanner each."""
    delta = summary["delta"]
    if summary["errors"]:
        parts = ["no delta over a partial run"]
    elif delta is None:
        parts = ["no previous run"]
    else:
        text = (
            f"{len(delta['new'])} new / {len(delta['resolved'])} resolved since"
            " the last run"
        )
        if delta["new"]:
            text += f" (new: {', '.join(delta['new'][:3])})"
        parts = [text]
    if summary["store_absent"]:
        parts.append(
            "ignore store absent: every advisory listed, no filing proposed"
            " (`deps_audit.py import` restores it)"
        )
    if summary["ignored"]:
        parts.append(f"{len(summary['ignored'])} ignored")
    if summary["due_ignores"]:
        parts.append(f"due (ignore expired): {', '.join(summary['due_ignores'])}")
    if summary["awaiting_fix"]:
        parts.append(f"awaiting a fix: {', '.join(summary['awaiting_fix'])}")
    if summary["stale_ignores"]:
        parts.append(f"stale ignores: {', '.join(summary['stale_ignores'])}")
    if summary["mismatched_pins"]:
        parts.append(f"pin mismatch: {', '.join(summary['mismatched_pins'])}")
    if summary["unchecked_pins"]:
        parts.append(
            "unchecked pin (no full version in its comment): "
            + ", ".join(summary["unchecked_pins"])
        )
    parts += [f"stale base image: {s}" for s in summary["stale_images"]]
    parts += [f"FAILED: {e}" for e in summary["errors"]]
    return parts


def startup_line(summary: dict) -> str:
    """The head and its parts on one line, for this tool's own print."""
    return "; ".join([summary["head"], *summary["parts"]])


def finding_line(f: dict) -> str:
    return (
        f"{f['severity']:<9} {f['id']:<20} {f['package']} {f['version']}"
        f" -> {f['fixed']}  ({f['source']}) {f['title']}"
    )


def render(summary: dict, full: bool) -> str:
    lines = [f"deps-audit: {summary['line']}"]
    for f in summary["findings"] if full else summary["top"]:
        lines.append(f"  {finding_line(f)}")
        if full and f["paths"]:
            lines.append(f"    via {f['paths'][0]}")
    hidden = summary["total"] - len(summary["top"])
    if not full and hidden > 0:
        lines.append(f"  … {hidden} more (--full lists them)")
    return "\n".join(lines)


# --- CLI ---------------------------------------------------------------------


def check_ignores(root: Path) -> int:
    store = store_dir(root)
    if not store.is_dir():
        print(f"ignore store absent: {store}")
    bad = []
    for name in IGNORE_FILES:
        _reasons, unreasoned = load_ignores(store, name)
        bad += [f"{name}: {problem}" for problem in unreasoned]
    for line in bad:
        print(f"ignore needs `# until YYYY-MM-DD: reason`: {line}")
    return 1 if bad else 0


def write_advisories(path: Path, summary: dict, now: datetime) -> None:
    """The advisory list, stamped, for ``deps_bumps.py``. Written on a partial
    run too: the filer files only what it reads, and its dedup holds the rest.
    ``store_absent`` tells the filer to propose nothing."""
    path.write_text(
        json.dumps(
            {
                "ran_at": now.isoformat(),
                "errors": summary["errors"],
                "store_absent": summary["store_absent"],
                "advisories": summary["advisories"],
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )


def run_audit(
    root: Path,
    run: Runner = real_run,
    state: Path | None = None,
    now: datetime | None = None,
    top: int = TOP,
    install: bool = False,
    advisories_out: Path | None = None,
    fetch: Fetcher = real_fetch,
) -> dict:
    now = now or datetime.now(timezone.utc)
    findings: list[dict] = []
    errors: list[str] = []
    # An unexpected JSON shape is one scanner's failure, not the tool's.
    shape_errors = (RuntimeError, ValueError, AttributeError, TypeError)
    for name, audit, parse in (
        ("cargo", audit_cargo, parse_cargo),
        ("pnpm", audit_pnpm, parse_pnpm),
    ):
        try:
            findings += parse(audit(run, root, install))
        except shape_errors as e:
            errors.append(f"{name}: {first_line(str(e))}")
    pins: list[dict] = []
    unchecked: list[str] = []
    try:
        # A workflow that is not UTF-8 is a `ValueError`, an unreadable one an
        # `OSError`: either is the scanner's failure, never a traceback.
        pins, unchecked = read_pins(root)
        findings += parse_actions(audit_actions(fetch, pins), pins)
    except (*shape_errors, OSError) as e:
        errors.append(f"actions: {first_line(str(e))}")
    mismatched, tag_errors = check_pins(run, pins)
    errors += tag_errors
    images: list[dict] = []
    stale: list[str] = []
    try:
        images = read_images(root)
        stale, image_errors = check_images(fetch, images)
        errors += image_errors
    except (ValueError, OSError) as e:
        errors.append(f"images: {first_line(str(e))}")
    ignores: dict[str, dict] = {}
    store = store_dir(root)
    store_absent = not store.is_dir()
    for name in IGNORE_FILES:
        found, problems = load_ignores(store, name)
        ignores.update(found)
        # A malformed entry fails the audit, naming the file and line.
        errors += [f"ignores: {store / name}: {p}" for p in problems]
    previous = read_state(state) if state else None
    summary = summarize(
        findings,
        ignores,
        previous,
        errors,
        top,
        today=now.date(),
        mismatched_pins=mismatched,
        unchecked_pins=unchecked,
        stale_images=stale,
        store_absent=store_absent,
    )
    # Evidence the lookup read the pins: an empty glob would also look clean.
    summary["pins_checked"] = len(pins)
    summary["images_checked"] = len(images)
    if state and not errors:
        write_state(state, summary["ids"], now)
    if advisories_out:
        write_advisories(advisories_out, summary, now)
    return summary


def run_ignore_command(
    args: argparse.Namespace, parser: argparse.ArgumentParser
) -> int:
    """add / remove / list / import over the store; a refusal exits 1."""
    store = store_dir(args.root)
    try:
        if args.command == "list":
            print(list_entries(store, args.full, args.top))
            return 0
        if args.command == "add":
            if not args.ecosystem:
                parser.error("add needs --ecosystem")
            line = add_entry(
                store, args.ecosystem, args.id, args.until, args.reason, args.dry_run
            )
        elif args.command == "remove":
            if not args.id:
                parser.error("remove needs --id")
            line = remove_entry(store, args.id, args.ecosystem, args.dry_run)
        else:
            if not (args.ecosystem and args.file):
                parser.error("import needs --ecosystem and --file")
            line = import_entries(store, args.ecosystem, args.file, args.dry_run)
    except (ValueError, OSError) as e:
        print(f"deps-audit: refused: {e}", file=sys.stderr)
        return 1
    print(line)
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument(
        "command",
        nargs="?",
        choices=("check-ignores", "add", "remove", "list", "import"),
    )
    parser.add_argument("--id", help="add / remove: the advisory id")
    parser.add_argument("--ecosystem", choices=tuple(IGNORE_NAMES))
    parser.add_argument("--until", help="add: the expiry, YYYY-MM-DD")
    parser.add_argument("--reason", help="add: why it is ignored")
    parser.add_argument(
        "--file", type=Path, help="import: a list in the store's format"
    )
    parser.add_argument("--dry-run", action="store_true", help="write nothing")
    parser.add_argument("--full", action="store_true", help="list every advisory")
    parser.add_argument("--json", action="store_true", help="print the JSON twin")
    parser.add_argument("--top", type=int, default=TOP)
    parser.add_argument("--state", type=Path, help="previous-run ids, for the delta")
    parser.add_argument(
        "--advisories-out", type=Path, help="write the advisory list, for deps_bumps"
    )
    parser.add_argument(
        "--install", action="store_true", help="build cargo-audit if it is absent"
    )
    parser.add_argument("--root", type=Path, default=REPO_ROOT)
    args = parser.parse_args(argv)
    if args.command == "check-ignores":
        return check_ignores(args.root)
    if args.command:
        return run_ignore_command(args, parser)
    summary = run_audit(
        args.root,
        state=args.state,
        top=args.top,
        install=args.install,
        advisories_out=args.advisories_out,
    )
    if args.json:
        print(json.dumps(summary if args.full else actionable(summary), indent=2))
    else:
        print(render(summary, args.full))
    if summary["errors"]:
        return 2
    pin_problems = (
        summary["mismatched_pins"]
        or summary["unchecked_pins"]
        or summary.get("stale_images")
    )
    return 1 if summary["total"] or pin_problems else 0


if __name__ == "__main__":
    sys.exit(main())
