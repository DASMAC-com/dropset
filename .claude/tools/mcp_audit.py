#!/usr/bin/env python3
"""What still connects an MCP server to a session beyond its launch set.

The upkeep pass's ``mcp-servers`` row (its checks step) runs this with
``--json`` and hands the findings to the analyst as one item, shown only when
there is at least one. It READS; it never changes a setting. Three kinds:

* ``knob``: a role knob (the dev config's ``mcp_servers.<role>``) whose set
  is not yet empty, resolved by ``mcp_server_set.role_default`` (unset is the
  role's default). Until that tool exists, no knob is checked.
* ``record``: a session record naming added MCP servers, one
  ``<key>.servers`` file (a name per line) beside the session's substrate
  marker, under ``.claude/session-substrate/`` or its ``sessions/``.
* ``setting``: a client setting that would load an MCP server for every
  session: a project-scope ``mcpServers`` in ``~/.claude.json`` for a path
  under the repo, a repo-root ``.mcp.json`` naming one, or
  ``enableAllProjectMcpServers`` / ``enabledMcpjsonServers`` in a settings
  file. The user-scope ``mcpServers`` is not one: it is the set tool's
  definition source, and every launch passes ``--strict-mcp-config``.

``--repo`` (the base checkout, default this file's) and ``--home`` locate the
records and settings.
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


class Unavailable(Exception):
    """The set tool exists but cannot be imported."""


def _set_tool():
    """``mcp_server_set``, or ``None`` while it does not exist; a present
    tool that fails to import raises :class:`Unavailable`."""
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    try:
        mod = importlib.import_module("mcp_server_set")
    except ImportError as exc:
        if exc.name == "mcp_server_set":
            return None
        raise Unavailable(f"{type(exc).__name__}: {exc}") from exc
    finally:
        sys.path.pop(0)
    # A set tool predating these names checks no knob, rather than failing.
    if all(hasattr(mod, n) for n in ("KNOB_KEYS", "role_default", "Refusal")):
        return mod
    return None


def knob_findings(tool=None) -> list[str]:
    """Each role whose resolved knob (``role_default``: unset is the
    default, an empty string none) still names a server. An unreadable dev
    config is the upkeep config row's to report, so it adds nothing here; a
    set tool that will not import is one finding, so the records and settings
    are still checked."""
    try:
        tool = _set_tool() if tool is None else tool
    except Unavailable as exc:
        return [f"knob check unavailable: {exc}"]
    if not tool:
        return []
    out = []
    for role, key in sorted(tool.KNOB_KEYS.items()):
        try:
            names = list(tool.role_default(role))
        except tool.Refusal:
            continue
        if names:
            out.append(f"knob {key} ({role}): {' '.join(names)}")
    return out


def record_findings(repo: Path) -> list[str]:
    base = repo / SUBSTRATE
    out = []
    for directory in (base, base / "sessions"):
        for path in sorted(directory.glob(f"*{RECORD_SUFFIX}")):
            try:
                names = path.read_text(encoding="utf-8").split()
            except (OSError, ValueError):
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


def audit(repo: Path, home: Path, tool=None) -> list[str]:
    """Every finding; ``tool`` stands in for ``mcp_server_set`` (``False``:
    absent)."""
    return knob_findings(tool) + record_findings(repo) + setting_findings(repo, home)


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
