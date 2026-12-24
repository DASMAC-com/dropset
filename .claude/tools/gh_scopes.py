#!/usr/bin/env python3
"""The GitHub CLI token scopes the repo's tools need, and how to read them.

This is the one needed-scope set. Both the startup auth preflight
(`startup.py`) and the init-pr bootstrap's `notifications` note
(`init_pr_bootstrap.py`) read it, so the two always agree on what is missing
and on the refresh command that adds it.

The scopes come from the ``- Token scopes:`` line that ``gh auth status``
prints for a classic or OAuth token. A fine-grained token reports no scopes
(gh omits the line), so its scopes are **unknown**: the token is never
reported as missing a scope.

Stdlib only. This is a Python skill-tool under ``.claude/tools/``, not a Cargo
workspace member (see ``CLAUDE.md`` → "Skill tooling").
"""

from __future__ import annotations

import re

HOST = "github.com"

# Each needed scope, mapped to the calls that depend on it. Ordered as the
# refresh command names them.
NEEDED: dict[str, str] = {
    "repo": "every gh pr / run / workflow / api call on the private repo",
    "read:org": "gh's own minimum for an org repo (the PR and merge-queue reads)",
    "workflow": "a git push over https touching .github/workflows",
    "notifications": "the init-pr bootstrap's notification mute and the "
    "startup notification sweep",
}

# A scope GitHub grants through a broader one.
IMPLIED_BY: dict[str, tuple[str, ...]] = {
    "read:org": ("write:org", "admin:org"),
}

_SCOPES_LINE = re.compile(r"Token scopes:\s*(.*)$", re.MULTILINE)
_QUOTED = re.compile(r"'([^']+)'")


def host_block(status_text: str, host: str = HOST) -> str:
    """The part of a ``gh auth status`` output under ``host``'s unindented
    header line, so a second signed-in host's scopes are never read. An
    output with no such header is returned whole."""
    lines = status_text.splitlines()
    start = next((i for i, ln in enumerate(lines) if ln.strip() == host), None)
    if start is None:
        return status_text
    end = next(
        (
            i
            for i in range(start + 1, len(lines))
            if lines[i].strip() and not lines[i][0].isspace()
        ),
        len(lines),
    )
    return "\n".join(lines[start:end])


def token_scopes(status_text: str) -> frozenset[str] | None:
    """The scopes the github.com block's ``Token scopes:`` line names, or None
    when no line is present (a fine-grained token: unknown, not empty).
    ``none`` is an empty set; an older gh's unquoted list splits on commas."""
    m = _SCOPES_LINE.search(host_block(status_text))
    if m is None:
        return None
    field = m.group(1).strip()
    if field == "none":
        return frozenset()
    quoted = _QUOTED.findall(field)
    if quoted:
        return frozenset(quoted)
    return frozenset(s.strip() for s in field.split(",") if s.strip())


def missing(scopes: frozenset[str]) -> list[str]:
    """The needed scopes ``scopes`` lacks, in ``NEEDED`` order."""
    return [
        s
        for s in NEEDED
        if s not in scopes and not any(b in scopes for b in IMPLIED_BY.get(s, ()))
    ]


def refresh_argv(scopes: list[str]) -> list[str]:
    """The refresh command adding every scope in ``scopes``."""
    return ["gh", "auth", "refresh", "-h", HOST, "-s", ",".join(scopes)]


def refresh_command(scopes: list[str]) -> str:
    return " ".join(refresh_argv(scopes))


def check(status_text: str) -> tuple[str, list[str]]:
    """``("present", [])``, ``("missing", [scope, …])`` or ``("unknown", [])``
    for a ``gh auth status`` output."""
    scopes = token_scopes(status_text)
    if scopes is None:
        return "unknown", []
    lacking = missing(scopes)
    return ("missing", lacking) if lacking else ("present", [])
