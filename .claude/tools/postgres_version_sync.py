#!/usr/bin/env python3
"""Fail when the node's Postgres versions drift apart.

The node database runs one Postgres version everywhere, so a migration that
passes CI is a migration production accepts. Four places name it:

* the template's ``EngineVersion`` parameter default
  (``infra/aws/node-database.yml``);
* the production parameter file's ``EngineVersion`` value
  (``infra/aws/params/node-database.prod.json``);
* the node's container tests' image tag, the ``IMAGE`` constant
  (``node/src/db/tests/container.rs``);
* the shared Postgres the node's process tests run against, the Makefile's
  ``NODE_TEST_POSTGRES``.

Each is read from its file and all four must be equal, so a later bump moves
all of them or none. A source that is missing, or that no longer holds the
shape this tool reads, is itself a failure: a reworded constant must not turn
the check vacuous.

Usage::

    python3 .claude/tools/postgres_version_sync.py
    python3 .claude/tools/postgres_version_sync.py --show

Standard library only. A Python skill-tool under ``.claude/tools/`` —
deliberately **not** a Cargo workspace member (see ``CLAUDE.md`` → "Skill
tooling"). Tests live in ``tests/test_postgres_version_sync.py``, run via
``make tools-tests``.
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path

TEMPLATE = "infra/aws/node-database.yml"
PARAMS = "infra/aws/params/node-database.prod.json"
TESTS = "node/src/db/tests/container.rs"
MAKEFILE = "Makefile"

#: The parameter the template and the parameter file both name.
PARAMETER = "EngineVersion"

#: The test image constant, as the container test declares it.
IMAGE_RE = re.compile(
    r'const\s+IMAGE\s*:\s*\(&str,\s*&str\)\s*=\s*\(\s*"postgres"\s*,\s*"([^"]+)"\s*\)'
)

#: The process tests' image, as the Makefile assigns it.
MAKE_RE = re.compile(r"^NODE_TEST_POSTGRES\s*:=\s*postgres:(\S+)\s*$")

#: A block-style YAML key line: its indent and its name.
KEY_RE = re.compile(r"^( *)([A-Za-z0-9_]+):(.*)$")


def _unquote(value: str) -> str:
    value = re.sub(r"\s+#.*$", "", value).strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
        return value[1:-1]
    return value


def template_default(text: str) -> str | None:
    """The ``Default`` of ``Parameters.EngineVersion``, or ``None``.

    The template is block style (yamllint holds it so), so the parameter is a
    two-space-indented key under a top-level ``Parameters:`` and its
    ``Default`` a direct child, one level deeper; a deeper line (a scalar's
    continuation) is never read as it. A trailing ``# comment`` is dropped.
    """
    section = None
    in_param = False
    param_indent = 0
    for line in text.splitlines():
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        match = KEY_RE.match(line)
        indent = len(line) - len(line.lstrip(" "))
        if indent == 0:
            section = match.group(2) if match else None
            in_param = False
            continue
        if section != "Parameters" or not match:
            continue
        if in_param and indent <= param_indent:
            in_param = False
        if not in_param:
            if match.group(2) == PARAMETER and not match.group(3).strip():
                in_param, param_indent = True, indent
            continue
        if (
            indent == param_indent + 2
            and match.group(2) == "Default"
            and match.group(3).strip()
        ):
            return _unquote(match.group(3))
    return None


def params_value(text: str) -> str | None:
    """The ``EngineVersion`` value of a CloudFormation parameter file."""
    try:
        rows = json.loads(text)
    except json.JSONDecodeError:
        return None
    if not isinstance(rows, list):
        return None
    for row in rows:
        if isinstance(row, dict) and row.get("ParameterKey") == PARAMETER:
            value = row.get("ParameterValue")
            return value if isinstance(value, str) else None
    return None


def image_tag(text: str) -> str | None:
    """The ``postgres`` image tag of the container tests' ``IMAGE``.

    A commented-out line is skipped, so an old constant kept as a comment is
    never read in place of the live one.
    """
    for line in text.splitlines():
        if line.lstrip().startswith("//"):
            continue
        match = IMAGE_RE.search(line)
        if match:
            return match.group(1)
    return None


def make_tag(text: str) -> str | None:
    """The ``postgres`` tag of the Makefile's ``NODE_TEST_POSTGRES``."""
    for line in text.splitlines():
        match = MAKE_RE.match(line)
        if match:
            return match.group(1)
    return None


#: Each source: its path, what it names, and its reader.
SOURCES = (
    (TEMPLATE, f"Parameters.{PARAMETER}.Default", template_default),
    (PARAMS, f"{PARAMETER} ParameterValue", params_value),
    (TESTS, "the postgres IMAGE tag", image_tag),
    (MAKEFILE, "the NODE_TEST_POSTGRES tag", make_tag),
)


def read_versions(root: Path) -> tuple[dict[str, str], list[str]]:
    """Each source's version, keyed by path, and the problems reading them."""
    versions: dict[str, str] = {}
    problems: list[str] = []
    for path, what, reader in SOURCES:
        try:
            text = (root / path).read_text(encoding="utf-8")
        except OSError as err:
            problems.append(f"{path}: cannot read ({err})")
            continue
        version = reader(text)
        if version is None:
            problems.append(f"{path}: no {what} found")
        else:
            versions[path] = version
    return versions, problems


def check(root: Path) -> list[str]:
    """Every drift or read problem, as a human-readable line; empty means in sync."""
    versions, problems = read_versions(root)
    if problems:
        return problems
    if len(set(versions.values())) > 1:
        named = ", ".join(f"{path} names {v}" for path, v in versions.items())
        return [f"the Postgres versions differ: {named}; bump them all together"]
    return []


def find_root() -> Path:
    out = subprocess.run(
        ["git", "rev-parse", "--show-toplevel"],
        stdout=subprocess.PIPE,
        check=True,
        text=True,
    ).stdout
    return Path(out.strip())


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="postgres_version_sync.py",
        description=(
            "Assert the Aurora engine default, the prod parameter and the "
            "node's two test images name one Postgres version."
        ),
    )
    parser.add_argument(
        "--root", default=None, help="checkout root (default: the git toplevel)"
    )
    parser.add_argument(
        "--show",
        action="store_true",
        help="print each source's version, then exit 0",
    )
    args = parser.parse_args(argv)
    root = Path(args.root) if args.root else find_root()

    if args.show:
        versions, problems = read_versions(root)
        for path, version in versions.items():
            print(f"{path}: {version}")
        for problem in problems:
            print(f"(unread) {problem}")
        return 0

    problems = check(root)
    if problems:
        print(
            "\n".join(f"postgres-version-sync: {p}" for p in problems),
            file=sys.stderr,
        )
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
