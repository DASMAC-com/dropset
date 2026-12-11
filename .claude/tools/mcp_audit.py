#!/usr/bin/env python3
"""What still connects an MCP server to a session beyond its launch set.

The upkeep pass's ``mcp-servers`` row (its checks step) runs this with
``--json`` and hands the findings to the analyst as one item, shown only when
there is at least one. It READS; it never changes a setting. Three kinds:

* ``knob``: a role knob (``DROPSET_MCP_SERVERS_<ROLE>``) whose set is not yet
  empty. An unset knob means the role's default. The knobs and defaults are
  ``mcp_server_set.py``'s; until that tool exists, no knob is checked.
* ``record``: a session record naming added MCP servers, one
  ``<key>.servers`` file (a name per line) beside the session's substrate
  marker, under ``.claude/session-substrate/`` or its ``sessions/``.
* ``setting``: a client setting that would load an MCP server for every
  session: a project-scope ``mcpServers`` in ``~/.claude.json`` for a path
  under the repo, a repo-root ``.mcp.json`` naming one, or
  ``enableAllProjectMcpServers`` / ``enabledMcpjsonServers`` in a settings
  file. The user-scope ``mcpServers`` is not one: it is the set tool's
  definition source, and every launch passes ``--strict-mcp-config``.

``--repo`` (the base checkout, default this file's) and ``--home`` locate
everything, and the knobs are read from the environment.
"""

from __future__ import annotations

import argparse
import importlib
import json
import os
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
SUBSTRATE = Path(".claude/session-substrate")
RECORD_SUFFIX = ".servers"
SETTINGS = (".claude/settings.json", ".claude/settings.local.json")
PROJECT_FLAGS = ("enableAllProjectMcpServers", "enabledMcpjsonServers")


def _knob_table() -> tuple[dict[str, str], dict[str, str]] | None:
    """``(role -> knob, knob -> default)`` from the set tool, or ``None``
    while it does not exist."""
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    try:
        mod = importlib.import_module("mcp_server_set")
        return dict(mod.ROLE_KNOBS), dict(mod.KNOB_DEFAULTS)
    except (ImportError, AttributeError):
        return None
    finally:
        sys.path.pop(0)


def knob_findings(env: dict[str, str], table=None) -> list[str]:
    table = _knob_table() if table is None else table
    if not table:
        return []
    roles, defaults = table
    out = []
    for role, knob in sorted(roles.items()):
        value = env[knob] if knob in env else defaults.get(knob, "")
        if value.split():
            how = "set" if knob in env else "default"
            out.append(f"knob {knob} ({role}, {how}): {' '.join(value.split())}")
    return out


def record_findings(repo: Path) -> list[str]:
    base = repo / SUBSTRATE
    out = []
    for directory in (base, base / "sessions"):
        for path in sorted(directory.glob(f"*{RECORD_SUFFIX}")):
            try:
                names = path.read_text(encoding="utf-8").split()
            except OSError:
                continue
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


def setting_findings(repo: Path, home: Path) -> list[str]:
    out = []
    client = _load(home / ".claude.json")
    projects = client.get("projects") if isinstance(client, dict) else None
    for project, entry in sorted((projects or {}).items()):
        servers = entry.get("mcpServers") if isinstance(entry, dict) else None
        if servers and _under(project, repo):
            rel = os.path.relpath(project, repo)
            names = " ".join(sorted(servers))
            out.append(f"setting ~/.claude.json project {rel}: {names}")
    mcp = _load(repo / ".mcp.json")
    if isinstance(mcp, dict) and mcp.get("mcpServers"):
        out.append(f"setting .mcp.json: {' '.join(sorted(mcp['mcpServers']))}")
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


def audit(repo: Path, home: Path, env: dict[str, str], table=None) -> list[str]:
    return (
        knob_findings(env, table) + record_findings(repo) + setting_findings(repo, home)
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--repo", type=Path, default=REPO)
    parser.add_argument("--home", type=Path, default=Path.home())
    parser.add_argument("--json", action="store_true", help="print {found: [...]}")
    args = parser.parse_args(argv)
    found = audit(args.repo, args.home, dict(os.environ))
    if args.json:
        print(json.dumps({"found": found}))
    else:
        print("\n".join(found) or "nothing connects an MCP server beyond the set")
    return 0


if __name__ == "__main__":
    sys.exit(main())
