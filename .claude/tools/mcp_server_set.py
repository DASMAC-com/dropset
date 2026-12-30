#!/usr/bin/env python3
# cspell:word AKIA
"""Resolve and write the MCP server set one session launches with.

A session's MCP server set is the union of three inputs and nothing else: its
role's default (empty for every role), the `**Servers**:` line of its issue
body, and its per-session record. The body line is read once, at a first launch
(`verb_check.py`), and copied into the record, so the record is the one
per-session input: `<key>.servers` in the session-substrate directory (a name
per line; a daily role's key is `sessions/<id>`), which every launch and reopen
reads.

    mcp_server_set.py write --role task --key 3006
    mcp_server_set.py check --role task --key 3006 --file <set file>
    mcp_server_set.py record --key 3006 [--role task] [--from KEY] +aws-docs -linear
    mcp_server_set.py body-names < body

`record` applies a launch's trailing words to the record: `+<name>` adds a
configured server, `-<name>` removes one the record holds. `body-names` prints
the names on a body's `**Servers**:` line, comma-separated.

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
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any

#: Every launch role. Each has an empty default set: the last knob (`linear`
#: for task, schedule and curate) is gone, so a set is the issue body's and the
#: record's additions alone.
ROLES = ("task", "audit", "schedule", "curate", "plan", "chore")

#: REMOVE-ALIAS(ENG-2989): the auditor's pre-rename role, accepted so a tab opened
#: before the rename still resolves its set.
#: `architect` is the plan role's, passed by a shell opened before its rename.
LEGACY_ROLES = ("analyze", "architect")

#: Each knobbed role's dev config key, for a reader that audits the knobs
#: (`mcp_audit.py`); empty while no role has one.
KNOB_KEYS: dict[str, str] = {}

HOSTED_PREFIX = "claude.ai "

#: The git-ignored session-substrate directory.
SUBSTRATE_DIR = Path(__file__).resolve().parents[1] / "session-substrate"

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


def role_default(role: str, config: Any = None) -> list[str]:
    """The role's default set: empty for every role (no knob remains).
    `config` is kept for the caller's signature and read by no role."""
    del config
    if role not in ROLES and role not in LEGACY_ROLES:
        raise Refusal(f"unknown role {role!r} — one of: {' '.join(sorted(ROLES))}")
    return []


#: A server name as a launch word or a body line writes it: no dot (Linear
#: linkifies a hostname-valid token and corrupts it), no leading dash.
NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]*")
#: The body's `**Servers**: <name>, <name>` line.
_BODY_LINE = re.compile(r"^\*\*Servers\*\*:[ \t]*(.*)$", re.M)


def body_names(body: str) -> list[str]:
    """The names on the body's `**Servers**:` line (the first one), else []."""
    found = _BODY_LINE.search(body)
    if not found:
        return []
    names: list[str] = []
    # Backticks are tolerated; a note after the names (`aws-docs (for CFN)`)
    # ends the list at its first token that is no name.
    for token in re.split(r"[,\s]+", found.group(1).replace("`", " ").strip()):
        if not token:
            continue
        if not NAME.fullmatch(token):
            break
        names.append(token)
    return names


def record_path(directory: Path, key: str) -> Path:
    """The per-session record: `<key>.servers`, beside the `.tier` and `.token`
    markers (a daily role's key is `sessions/<id>`)."""
    if not key or key.startswith("/") or ".." in key.split("/"):
        raise Refusal(f"{key!r} is not a session key")
    return directory / f"{key}.servers"


def record_servers(key: str, directory: Path | None = None) -> list[str]:
    """The names the per-session record holds, [] when there is none."""
    path = record_path(directory or SUBSTRATE_DIR, key)
    try:
        lines = path.read_text().splitlines()
    except FileNotFoundError:
        return []
    return resolve(line.strip() for line in lines if line.strip())


def parse_words(words: Iterable[str]) -> list[tuple[str, str]]:
    """Each `+name` / `-name` launch word as `(sign, name)`, else a Refusal."""
    parsed = []
    for word in words:
        if not (word[:1] in ("+", "-") and NAME.fullmatch(word[1:])):
            raise Refusal(
                f"{word!r} is not a server word — `+<name>` adds one,"
                " `-<name>` removes one (a name has no dot)"
            )
        parsed.append((word[0], word[1:]))
    return parsed


def edit_record(
    directory: Path,
    key: str,
    words: Iterable[str],
    configured: Iterable[str],
    defaults: Iterable[str] = (),
    copy_from: str | None = None,
) -> list[str]:
    """Apply the launch words to the record, in order, and write it (removing
    the file when it ends empty). `configured` names the servers `+` may add;
    `defaults` the role's own, which a `-` cannot remove. Returns the names."""
    path = record_path(directory, key)
    names = record_servers(key, directory)
    if copy_from and not names:
        names = record_servers(copy_from, directory)
    known = sorted(configured)
    unknown = f"no configured MCP server named {{}} — configured: {' '.join(known) or '(none)'}"
    for sign, name in parse_words(words):
        if sign == "+":
            if name not in known:
                raise Refusal(unknown.format(name))
            names = resolve(names, [name])
        elif name in defaults:
            raise Refusal(f"{name} is in this role's default set, not its record")
        elif name not in names and name not in known:
            raise Refusal(unknown.format(name))
        else:
            names = [n for n in names if n != name]
    if names:
        write_private(path, "".join(f"{n}\n" for n in names))
    else:
        path.unlink(missing_ok=True)
    return names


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
    role: str,
    key: str,
    env: Mapping[str, str],
    config: Any = None,
    directory: Path | None = None,
) -> tuple[list[str], dict]:
    names = resolve(role_default(role, config), record_servers(key, directory))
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
            default=SUBSTRATE_DIR,
            help="the session-substrate directory",
        )
        if cmd == "check":
            p.add_argument("--file", type=Path, required=True)
    rec = sub.add_parser("record")
    rec.add_argument("--key", required=True)
    rec.add_argument("--role")
    rec.add_argument("--from", dest="copy_from", help="a key seeding an empty record")
    rec.add_argument("--dir", type=Path, default=SUBSTRATE_DIR)
    rec.add_argument("words", nargs="*")
    sub.add_parser("body-names")
    # `-name` words look like options to argparse, so they come back as extras.
    args, extra = parser.parse_known_args(argv)
    if args.cmd == "body-names":
        print(",".join(body_names(sys.stdin.read())))
        return 0
    if args.cmd == "record":
        try:
            names = edit_record(
                args.dir,
                args.key,
                [*args.words, *extra],
                configured_servers(user_config_path(env)),
                role_default(args.role, config) if args.role else (),
                args.copy_from,
            )
        except Refusal as exc:
            print(f"mcp_server_set: {exc}. Refusing.", file=sys.stderr)
            return 2
        print(" ".join(names))
        return 0
    if extra:
        parser.error(f"unrecognized arguments: {' '.join(extra)}")
    try:
        names, doc = expected(args.role, args.key, env, config, args.dir)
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
