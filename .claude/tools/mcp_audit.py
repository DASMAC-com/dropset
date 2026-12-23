#!/usr/bin/env python3
"""What still connects an MCP server to a session beyond its launch set.

The startup pass's ``mcp-servers`` row (its checks step) runs this with
``--json`` and hands the findings to the auditor as one item, shown only when
there is at least one. It READS; it never changes a setting. Two kinds, each a
server that connected OUTSIDE the role's knob:

* ``record``: a session record naming added MCP servers, one
  ``<key>.servers`` file (a name per line) beside the session's substrate
  marker, under ``.claude/session-substrate/`` or its ``sessions/``. The
  record holds the issue body's ``**Servers**:`` names too, and those are the
  launch set, so the body is read live and only the names beyond it are listed.
* ``setting``: a client setting that would load an MCP server for every
  session: a project-scope ``mcpServers`` in ``~/.claude.json`` for a path
  under the repo, a repo-root ``.mcp.json`` naming one, or
  ``enableAllProjectMcpServers`` / ``enabledMcpjsonServers`` in a settings
  file. The user-scope ``mcpServers`` is not one: it is the set tool's
  definition source, and every launch passes ``--strict-mcp-config``.

A role's own knob (the dev config's ``mcp_servers.<role>``) is the launch set
itself: a server it names is configured, not surplus, so it is never listed
here. Whether a role still needs the server its knob names is an attended
read of a managed session's server list.

``--repo`` (the base checkout, default this file's) and ``--home`` locate the
records and settings.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path

import linear_api
import mcp_server_set
import verb_check
from verb_check import VerbCheckError

REPO = Path(__file__).resolve().parents[2]
SUBSTRATE = Path(".claude/session-substrate")
RECORD_SUFFIX = ".servers"
#: Seconds the body reads may take in all, inside the startup pass's bound.
BODY_READ_BUDGET = 60.0
SETTINGS = (".claude/settings.json", ".claude/settings.local.json")
PROJECT_FLAGS = ("enableAllProjectMcpServers", "enabledMcpjsonServers")


def body_servers(key: str) -> list[str]:
    """The names on the `**Servers**:` line of issue ``key``'s body, read live;
    ``[]`` for a daily role's key (no issue) or when the body cannot be read, so
    an unreadable body leaves the record's names listed."""
    if not key.isdigit():
        return []
    try:
        api_key = linear_api.env_var("DROPSET_LINEAR_API_KEY", error=VerbCheckError)
        return mcp_server_set.body_names(
            verb_check.fetch_description(api_key, f"ENG-{key}")
        )
    except (VerbCheckError, OSError):
        return []


def record_findings(repo: Path, body_names=body_servers) -> list[str]:
    """Each record's names beyond its launch set. A record holds the issue
    body's `**Servers**:` names plus any the launch added (`+name`), and the
    body's are the launch set, so only the rest are surplus."""
    base = repo / SUBSTRATE
    out = []
    # The reads are serial and the startup pass bounds this whole tool, so past
    # the budget the remaining records stay listed, as an unreadable body does.
    deadline = time.monotonic() + BODY_READ_BUDGET
    for directory in (base, base / "sessions"):
        for path in sorted(directory.glob(f"*{RECORD_SUFFIX}")):
            try:
                names = path.read_text(encoding="utf-8").split()
            except (OSError, ValueError):
                continue
            if names:
                held = set(body_names(path.stem)) if time.monotonic() < deadline else ()
                names = [n for n in names if n not in held]
            if names:
                key = path.relative_to(base).as_posix()[: -len(RECORD_SUFFIX)]
                out.append(f"record {key}: {' '.join(names)}")
    return out


def _load(path: Path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _under(project: str, repo: Path) -> bool:
    root = str(repo)
    return project == root or project.startswith(root + os.sep)


def _servers(obj) -> list[str]:
    """The server names of a JSON object's ``mcpServers``; any other shape
    names none."""
    servers = obj.get("mcpServers") if isinstance(obj, dict) else None
    return sorted(servers) if isinstance(servers, dict) else []


def setting_findings(repo: Path, home: Path) -> list[str]:
    out = []
    client = _load(home / ".claude.json")
    projects = client.get("projects") if isinstance(client, dict) else None
    for project, entry in sorted(
        (projects if isinstance(projects, dict) else {}).items()
    ):
        names = _servers(entry)
        if names and _under(project, repo):
            rel = os.path.relpath(project, repo)
            out.append(f"setting ~/.claude.json project {rel}: {' '.join(names)}")
    names = _servers(_load(repo / ".mcp.json"))
    if names:
        out.append(f"setting .mcp.json: {' '.join(names)}")
    files = [("~/.claude/settings.json", home / ".claude/settings.json")]
    files += [(rel, repo / rel) for rel in SETTINGS]
    for label, path in files:
        data = _load(path)
        if not isinstance(data, dict):
            continue
        for flag in PROJECT_FLAGS:
            if data.get(flag):
                out.append(f"setting {label} {flag}: {json.dumps(data[flag])}")
    return out


def audit(repo: Path, home: Path, body_names=body_servers) -> list[str]:
    """Every finding: a server connected outside the role's knob."""
    return record_findings(repo, body_names) + setting_findings(repo, home)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--repo", type=Path, default=REPO)
    parser.add_argument("--home", type=Path, default=Path.home())
    parser.add_argument("--json", action="store_true", help="print {found: [...]}")
    args = parser.parse_args(argv)
    found = audit(args.repo, args.home)
    if args.json:
        print(json.dumps({"found": found}))
    else:
        print("\n".join(found) or "nothing connects an MCP server beyond the set")
    return 0


if __name__ == "__main__":
    sys.exit(main())
