#!/usr/bin/env python3
# cspell:word AKIA
"""Resolve and write the MCP server set one session launches with.

A session's MCP server set is the union of three inputs and nothing else: its
role's default (a dev config knob, `mcp_servers.<role>`), the
`**Servers**:` line of its issue body, and its per-session record. The last two
are empty inputs here (`body_servers`, `record_servers`); their readers are the
next task's.

    mcp_server_set.py write --role task --key 3006
    mcp_server_set.py check --role task --key 3006 --file <set file>

`write` reads the user-scope MCP server definitions from the client's user
config (`$CLAUDE_CONFIG_DIR/.claude.json`, else `~/.claude.json`), copies the
named entries into one set file in the `mcpServers` shape `--mcp-config`
takes, under the git-ignored session-substrate directory, mode 600, and prints
one line: the path, a tab, the names (space-separated, or `(none)`).

`check` is the launcher's start check: it re-resolves the set and exits 1
unless the file holds exactly the document `write` would write, at mode 600.

Refusals exit 2 with the fix on stderr: an unknown role, a name that matches
no configured MCP server (the configured names are listed), a hosted
(claude.ai) connector, and an entry holding a literal secret in a header,
argument, environment value or URL query (move the value to a variable and
reference it as `${NAME}`).
"""

from __future__ import annotations

import argparse
import json
import os
import re
import stat
import sys
import tempfile
from collections.abc import Callable, Iterable, Mapping
from pathlib import Path
from typing import Any

import dev_config as dc

#: Every launch role, and the read of the dev config knob holding its default
#: set (`[mcp_servers]`; the manifest holds each default). Each read names its
#: key as a literal, which is how `dev_config_check.py` finds it. A role with
#: no knob (architect, chore) has an empty default.
ROLE_KNOBS: dict[str, Callable[[Any], Any] | None] = {
    "task": lambda config: config.get("mcp_servers.task"),
    "analyze": lambda config: config.get("mcp_servers.analyze"),
    "schedule": lambda config: config.get("mcp_servers.schedule"),
    "curate": lambda config: config.get("mcp_servers.curate"),
    "architect": None,
    "chore": None,
}

#: Each knobbed role's dev config key, for a reader that audits the knobs.
KNOB_KEYS: dict[str, str] = {
    role: f"mcp_servers.{role}" for role, read in ROLE_KNOBS.items() if read
}

HOSTED_PREFIX = "claude.ai "

#: A whole `${NAME}` (or `${NAME:-default}`) variable reference.
_REF = re.compile(r"\$\{[A-Za-z_][A-Za-z0-9_]*\}")
#: A reference with a fallback, `${NAME:-default}`: the default is literal text.
_REF_DEFAULT = re.compile(r"\$\{[A-Za-z_][A-Za-z0-9_]*:-([^}]*)\}")
#: The authorization scheme words a referenced credential may follow.
_SCHEME = re.compile(r"\b(?:bearer|basic|token)\b", re.I)
#: The flags that pass one HTTP header as the next argument (`Name: value`).
_HEADER_FLAG = re.compile(r"^(?:-H|--header)$")
#: A header, env, flag or query name that carries a credential.
_SECRET_NAME = re.compile(
    r"auth|token|key|secret|password|cookie|credential|bearer|session", re.I
)
#: A value shaped like a well-known credential, whatever name it sits under.
_SECRET_SHAPE = re.compile(
    r"(?:ghp_|gho_|ghs_|github_pat_|lin_api_|sk-|xox[abp]-|AKIA)[A-Za-z0-9_\-]{8,}"
)


class Refusal(Exception):
    """A launch the set refuses, with the fix in its message."""


def user_config_path(env: Mapping[str, str]) -> Path:
    base = env.get("CLAUDE_CONFIG_DIR") or str(Path.home())
    return Path(base) / ".claude.json"


def configured_servers(path: Path) -> dict[str, dict]:
    """The user-scope `mcpServers` table, or {} when the config is absent."""
    try:
        doc = json.loads(path.read_text())
    except FileNotFoundError:
        return {}
    servers = doc.get("mcpServers") or {}
    if not isinstance(servers, dict):
        raise Refusal(f"{path}: mcpServers is not an object")
    return servers


def split_names(value: str) -> list[str]:
    return value.split()


def role_default(role: str, config: Any = None) -> list[str]:
    """The role's knob as names: unset is the manifest default, empty is none.
    `config` is a `dev_config.DevConfig`, this checkout's reader when None."""
    if role not in ROLE_KNOBS:
        raise Refusal(f"unknown role {role!r} — one of: {' '.join(sorted(ROLE_KNOBS))}")
    read = ROLE_KNOBS[role]
    if read is None:
        return []
    try:
        # The module's own `get` reads this checkout's file.
        value = read(dc if config is None else config)
    except dc.DevConfigError as exc:
        raise Refusal(str(exc)) from None
    return split_names(str(value or ""))


def body_servers(key: str) -> list[str]:
    """The issue body's `**Servers**:` line — an empty input for now."""
    del key
    return []


def record_servers(key: str) -> list[str]:
    """The per-session record — an empty input for now."""
    del key
    return []


def resolve(*sources: Iterable[str]) -> list[str]:
    """The union of the sources, in first-seen order."""
    seen: dict[str, None] = {}
    for source in sources:
        for name in source:
            seen.setdefault(name, None)
    return list(seen)


def _literal(value: str) -> bool:
    """True when `value` carries text beyond `${NAME}` references and an
    authorization scheme word: a literal, or a `${NAME:-default}` fallback,
    sitting where a credential belongs."""
    rest = _REF_DEFAULT.sub(r"\1", value)
    rest = _SCHEME.sub("", _REF.sub("", rest))
    return bool(re.search(r"[A-Za-z0-9]", rest))


def literal_secrets(entry: Mapping) -> list[str]:
    """Where `entry` holds a secret as a literal rather than a `${NAME}`."""
    found: list[str] = []

    def shaped(where: str, value: object) -> None:
        if isinstance(value, str) and _SECRET_SHAPE.search(_REF.sub("", value)):
            found.append(where)

    def named(where: str, name: str, value: str) -> bool:
        """A credential-named pair holding a literal: recorded, True."""
        if _SECRET_NAME.search(name) and value and _literal(value):
            found.append(where)
            return True
        return False

    for table in ("headers", "env"):
        for name, value in (entry.get(table) or {}).items():
            where = f"{table}.{name}"
            if isinstance(value, str) and not named(where, str(name), value):
                shaped(where, value)
    args = [a for a in entry.get("args") or [] if isinstance(a, str)]
    for i, arg in enumerate(args):
        where = f"args[{i}]"
        prev = args[i - 1] if i else ""
        # `--api-key=v`, and an `-e NAME=v` environment pair.
        flag, eq, value = arg.partition("=")
        if eq and named(where, flag, value):
            continue
        # A header passed whole after `-H` / `--header`: `Name: value`.
        name, colon, value = arg.partition(":")
        if _HEADER_FLAG.match(prev) and colon and named(where, name, value):
            continue
        # `--token v`: a credential-named flag, its value the next argument.
        if (
            prev.startswith("-")
            and "=" not in prev
            and not arg.startswith("-")
            and named(where, prev, arg)
        ):
            continue
        shaped(where, arg)
    url = entry.get("url")
    if isinstance(url, str):
        before_query, _, query = url.partition("?")
        authority = before_query.partition("://")[2].partition("/")[0]
        userinfo, at, _ = authority.rpartition("@")
        password = userinfo.partition(":")[2] if at else ""
        if password and _literal(password):
            found.append("url userinfo")
        for pair in query.split("&") if query else []:
            name, _, value = pair.partition("=")
            if named(f"url query {name}", name, value):
                break
        else:
            shaped("url", url)
    return found


def build(names: list[str], servers: Mapping[str, dict]) -> dict:
    """The set file's document, or a Refusal naming the fix."""
    for name in names:
        if name.startswith(HOSTED_PREFIX):
            raise Refusal(
                f"{name!r} is a hosted (claude.ai) connector — those are off for"
                " every session and cannot be named for one"
            )
    unknown = [n for n in names if n not in servers]
    if unknown:
        listed = " ".join(sorted(servers)) or "(none)"
        raise Refusal(
            f"no configured MCP server named {' '.join(unknown)} — configured: {listed}"
        )
    for name in names:
        entry = servers[name]
        bad = (
            [t for t in ("headers", "env") if not isinstance(entry.get(t) or {}, dict)]
            if isinstance(entry, dict)
            else []
        )
        if not isinstance(entry, dict) or bad:
            raise Refusal(
                f"MCP server {name}'s entry in the user config is malformed"
                f"{' (' + ', '.join(bad) + ' is not an object)' if bad else ''}"
                " — fix it there"
            )
        where = literal_secrets(entry)
        if where:
            raise Refusal(
                f"MCP server {name} holds a literal secret in {', '.join(where)}"
                " — move the value to an environment variable and reference it"
                " as ${NAME} in the user config"
            )
    return {"mcpServers": {name: servers[name] for name in names}}


def set_file(directory: Path, key: str) -> Path:
    slug = re.sub(r"[^A-Za-z0-9._-]+", "-", key).strip("-.") or "session"
    return directory / "mcp" / f"{slug}.json"


def render(doc: dict) -> str:
    return json.dumps(doc, indent=2, sort_keys=True) + "\n"


def write_private(path: Path, text: str) -> None:
    """Write `text` to `path` atomically, owner-readable only."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w") as fh:
            fh.write(text)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def expected(
    role: str, key: str, env: Mapping[str, str], config: Any = None
) -> tuple[list[str], dict]:
    names = resolve(role_default(role, config), body_servers(key), record_servers(key))
    return names, build(names, configured_servers(user_config_path(env)))


def check(path: Path, doc: dict) -> str | None:
    """None when `path` holds `doc` at mode 600, else what differs."""
    try:
        mode = stat.S_IMODE(path.stat().st_mode)
        held = json.loads(path.read_text())
    except (OSError, ValueError) as exc:
        return f"cannot read {path}: {exc}"
    if mode != 0o600:
        return f"{path} is mode {mode:o}, not 600"
    if held != doc:
        have = sorted((held.get("mcpServers") or {}) if isinstance(held, dict) else [])
        want = sorted(doc["mcpServers"])
        if have != want:
            return (
                f"{path} names {have or '(none)'}, the resolved set {want or '(none)'}"
            )
        return f"{path} differs from the resolved set's definitions"
    return None


def main(
    argv: list[str] | None = None,
    env: Mapping[str, str] | None = None,
    config: Any = None,
) -> int:
    env = os.environ if env is None else env
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="cmd", required=True)
    for cmd in ("write", "check"):
        p = sub.add_parser(cmd)
        p.add_argument("--role", required=True)
        p.add_argument("--key", required=True, help="the session's marker key")
        p.add_argument(
            "--dir",
            type=Path,
            default=Path(__file__).resolve().parents[1] / "session-substrate",
            help="the session-substrate directory",
        )
        if cmd == "check":
            p.add_argument("--file", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        names, doc = expected(args.role, args.key, env, config)
    except Refusal as exc:
        print(f"mcp_server_set: {exc}. Refusing.", file=sys.stderr)
        return 2
    if args.cmd == "check":
        problem = check(args.file, doc)
        if problem:
            print(f"mcp_server_set: start check failed — {problem}.", file=sys.stderr)
            return 1
        return 0
    path = set_file(args.dir, args.key)
    write_private(path, render(doc))
    print(f"{path}\t{' '.join(names) or '(none)'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
