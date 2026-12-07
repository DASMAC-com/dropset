#!/usr/bin/env python3
"""Dependency advisories across the workspace — ``cargo audit`` over
``Cargo.lock`` and ``pnpm audit --prod`` over ``pnpm-lock.yaml`` — reduced to a
ranked summary. ``make deps-audit`` runs it by hand; the daily upkeep pass runs
it for its one ``deps`` line.

Usage (from the repo root):

    python3 .claude/tools/deps_audit.py [--full] [--json] [--top N] [--state PATH]
                                        [--advisories-out PATH] [--install]
    python3 .claude/tools/deps_audit.py check-ignores

**Default output** is the count by severity and the top ``--top`` (5)
advisories, each with its crate or package, the locked version and the fixed
range. ``--full`` lists every advisory, with the dependency path pnpm reports;
``--json`` prints the structured twin, which carries the upkeep ``line``.

**Severity.** pnpm's own (critical / high / moderate / low / info). A cargo
vulnerability carries a CVSS vector, not a rating, so its rating is the CVSS 3.x
base score's band; a vector this tool cannot score reads ``unrated``. cargo's
unmaintained / unsound / yanked warnings rank last, as ``warning``.

**Standing exceptions.** ``cfg/audit.toml`` (cargo-audit's own format,
``[advisories] ignore = [...]``, RUSTSEC ids) and ``cfg/pnpm-audit.toml`` (the
same shape, GHSA ids). Every id carries a trailing
``# until YYYY-MM-DD: reason`` comment on its own line; ``check-ignores`` exits
1 naming any with no reason or no expiry, and the tests run it over the
committed files. An ignored advisory still counts as ``ignored``; one past its
expiry is **due** — listed as such and counted live again, so the analyst files
it like any other — and an ignore matching nothing is reported ``stale`` so the
list shrinks when a fix lands. The tool applies both lists itself, so the two
audits share one rule.

**The advisory list.** ``--json`` always carries ``advisories``: every finding,
ignored ones included, as ``id``, ``ecosystem`` (``rust`` / ``javascript``),
``severity``, ``package``, ``fixed`` (``null`` with no patched release) and
``ignored``, plus ``version`` and ``title``. ``--advisories-out PATH`` writes
the same list, stamped, for ``deps_bumps.py``; the upkeep pass keeps PATH
beside its stamp. A live high or critical advisory with no fix is listed under
the head as **awaiting a fix**: it is never filed, and becomes an ignore only
on the operator's word.

**Delta.** ``--state PATH`` reads the previous run's advisory ids from PATH and
reports what is new and what resolved since — an id that merely joined an
ignore list is not counted resolved — then rewrites PATH, but only when both
audits ran. A failed scanner never resets the baseline and reports no delta,
since half the ids would read as resolved. A scanner fails when it exits
outside 0 / 1 **or** prints JSON without its findings key: pnpm reports a
registry failure as exit 1 with an ``error`` object, which would otherwise read
as an all-clear. The upkeep pass keeps PATH untracked beside its own stamp.

**Install on demand, never unattended.** ``cargo-audit`` is not a toolchain
prerequisite. Under ``--install`` (which ``make deps-audit`` passes) an absent
``cargo audit`` is built once at the pinned ``CARGO_AUDIT_VERSION`` with
``--locked``; without it — the upkeep pass — absence is a failed-scanner line
naming the make target, so no crate build script runs unwatched.

Exit status: 0 no unignored advisory, 1 advisories found, 2 a scanner failed
(the output names it; the other scanner's findings still print).

Stdlib only; a skill-tool under ``.claude/tools/``, deliberately **not** a Cargo
workspace member. Tests live in ``tests/test_deps_audit.py``.
"""

from __future__ import annotations

import argparse
import json
import math
import re
import subprocess
import sys
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Callable

REPO_ROOT = Path(__file__).resolve().parents[2]
CARGO_IGNORES = Path("cfg/audit.toml")
PNPM_IGNORES = Path("cfg/pnpm-audit.toml")

# Ranked most-severe first; anything else sorts after `warning`.
SEVERITIES = ("critical", "high", "moderate", "low", "info", "unrated", "warning")
TOP = 5

# The bands a bump task is filed for; the rest stay a count in the report.
FILED_SEVERITIES = ("critical", "high")
# The ecosystem each scanner covers, the bump tasks' batching key.
ECOSYSTEMS = {"cargo": "rust", "pnpm": "javascript"}
# The advisory list's contract with `deps_bumps.py`; `version` and `title`
# ride along for the task body.
ADVISORY_FIELDS = ("id", "ecosystem", "severity", "package", "fixed", "ignored")
NO_FIX = "no fix"
NPM_UNPATCHED = "<0.0.0"

# The cargo-audit release `--install` builds; bump it deliberately, by hand.
CARGO_AUDIT_VERSION = "0.22.2"

# cargo-audit is built from source on first use, which takes minutes.
TIMEOUT_INSTALL = 900
TIMEOUT_AUDIT = 300

Runner = Callable[[list[str], float, "str | None"], "tuple[int, str, str]"]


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
    for line in text.splitlines():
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
            unreasoned.append(stripped)
            continue
        ident = match.group(1)
        reason, expires = parse_comment((match.group(2) or "").strip())
        if not reason:
            unreasoned.append(f"{ident}: no reason")
            continue
        reasons[ident] = {
            "reason": reason,
            "expires": expires.isoformat() if expires else None,
        }
        if expires is None:
            unreasoned.append(f"{ident}: no expiry")
    return reasons, unreasoned


def due_ignores(ignores: dict[str, dict], today: date) -> list[str]:
    """The ignored ids past their expiry: due, so counted live again."""
    return sorted(
        ident
        for ident, entry in ignores.items()
        if entry.get("expires") and date.fromisoformat(entry["expires"]) < today
    )


def load_ignores(root: Path, rel: Path) -> tuple[dict[str, dict], list[str]]:
    try:
        return parse_ignores((root / rel).read_text("utf-8"))
    except FileNotFoundError:
        return {}, []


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
                    or NO_FIX,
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


def summarize(
    findings: list[dict],
    ignores: dict[str, dict],
    previous: list[str] | None,
    errors: list[str],
    top: int = TOP,
    today: date | None = None,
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
        "delta": delta,
        "errors": errors,
    }
    summary["head"] = upkeep_head(summary)
    summary["parts"] = upkeep_parts(summary)
    summary["line"] = upkeep_line(summary)
    return summary


def counts_text(counts: dict[str, int]) -> str:
    return ", ".join(f"{n} {s}" for s, n in counts.items()) or "none"


def upkeep_head(summary: dict) -> str:
    """The upkeep report's deps line: advisories by severity."""
    return f"{summary['total']} advisories ({counts_text(summary['counts'])})"


def upkeep_parts(summary: dict) -> list[str]:
    """The items the upkeep report lists under :func:`upkeep_head`, one per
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
    if summary["ignored"]:
        parts.append(f"{len(summary['ignored'])} ignored")
    if summary["due_ignores"]:
        parts.append(f"due (ignore expired): {', '.join(summary['due_ignores'])}")
    if summary["awaiting_fix"]:
        parts.append(f"awaiting a fix: {', '.join(summary['awaiting_fix'])}")
    if summary["stale_ignores"]:
        parts.append(f"stale ignores: {', '.join(summary['stale_ignores'])}")
    parts += [f"FAILED: {e}" for e in summary["errors"]]
    return parts


def upkeep_line(summary: dict) -> str:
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
    bad = []
    for rel in (CARGO_IGNORES, PNPM_IGNORES):
        _reasons, unreasoned = load_ignores(root, rel)
        bad += [f"{rel}: {problem}" for problem in unreasoned]
    for line in bad:
        print(f"ignore needs `# until YYYY-MM-DD: reason`: {line}")
    return 1 if bad else 0


def write_advisories(path: Path, summary: dict, now: datetime) -> None:
    """The advisory list, stamped, for ``deps_bumps.py``. Written on a partial
    run too: the filer files only what it reads, and its dedup holds the rest."""
    path.write_text(
        json.dumps(
            {
                "ran_at": now.isoformat(),
                "errors": summary["errors"],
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
) -> dict:
    now = now or datetime.now(timezone.utc)
    findings: list[dict] = []
    errors: list[str] = []
    for name, audit, parse in (
        ("cargo", audit_cargo, parse_cargo),
        ("pnpm", audit_pnpm, parse_pnpm),
    ):
        try:
            findings += parse(audit(run, root, install))
        # An unexpected JSON shape is one scanner's failure, not the tool's.
        except (RuntimeError, ValueError, AttributeError, TypeError) as e:
            errors.append(f"{name}: {first_line(str(e))}")
    ignores = {
        **load_ignores(root, CARGO_IGNORES)[0],
        **load_ignores(root, PNPM_IGNORES)[0],
    }
    previous = read_state(state) if state else None
    summary = summarize(findings, ignores, previous, errors, top, today=now.date())
    if state and not errors:
        write_state(state, summary["ids"], now)
    if advisories_out:
        write_advisories(advisories_out, summary, now)
    return summary


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("command", nargs="?", choices=("check-ignores",))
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
    summary = run_audit(
        args.root,
        state=args.state,
        top=args.top,
        install=args.install,
        advisories_out=args.advisories_out,
    )
    if args.json:
        if not args.full:
            summary.pop("findings")
        print(json.dumps(summary, indent=2))
    else:
        print(render(summary, args.full))
    if summary["errors"]:
        return 2
    return 1 if summary["total"] else 0


if __name__ == "__main__":
    sys.exit(main())
