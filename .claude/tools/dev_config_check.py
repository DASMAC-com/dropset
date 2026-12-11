#!/usr/bin/env python3
"""Check the dev config manifest against the code, and the file against both.

``.claude/config/dev.manifest.json`` holds one row per key of the untracked
``dev.toml`` (read by ``dev_config.py``): its kind, default, whether it is
required, whether it is ``pinned`` (read once, by the launcher) and, during
the migration, ``env``, the environment name the code still reads. A row
marked ``moved`` has left the environment. Launcher-set session state stays
keyed by environment name, in the manifest's ``environment`` list.

``--static`` reads only committed files, so CI enforces it (a lint hook
beside the old ``runtime-config-check``, which keeps running until the
migration's last step):

* every getter call names a row: ``dev_config.get`` / ``require`` with a
  literal key anywhere, and, in a file importing the module, any ``get`` /
  ``require`` call (bare, aliased or on an instance) whose literal key starts
  with a manifest section; every key a ``dev_config.py shell`` / ``get``
  command names in the shell init or a skill; and every literal key of a
  ``_ds_cfg`` call in the shell init, its backslash continuations joined.
  Any other call split across lines is not seen; a non-config call shaped
  like one (``d.get("models.x")``) in an importing file reports an unknown
  key, failing loud rather than open;
* every row is read, by a getter or still by its ``env`` name (a whole name
  on a non-comment shell init line, a quoted literal in a tool or hook, a
  ``printenv`` in a skill);
* a knob or toggle row's default equals every literal default the code
  applies to its ``env`` name (``${NAME:-d}``, ``("NAME", d)``), compared as
  the reader types it, and a row with no default has none in the code;
* the example file sets every row, sets nothing else, and passes the reader's
  own validation;
* ``[secrets]`` names end in ``_ref`` (the reader's manifest load refuses any
  other, reported as a manifest error);
* no getter call for a pinned key sits outside the launcher's path (the
  shell init); a pinned row's ``env`` read is not held to it, since the
  readers still on the environment move in later steps;
* a row marked ``moved`` has no remaining ``env`` read.

``--live`` reads the file (the reader's own resolution, or ``--file``): each
required row set or ``MISSING`` (a ``required_unless`` map lifts it while
another key holds that value), each optional row at default or set, each key
the file sets that the manifest does not know (an unknown table named once,
not walked, and any name segment that is not a plain lowercase name masked,
since a rate table's keys are model ids), and each key whose file value
differs from the environment's ``env`` value, by name only (an unset toggle
equals ``0``). A model id, a rate, a coordinate, a guard name or a Linear id
is never printed: only a knob or toggle value appears, and only under
``--verbose``. ``--live --json`` prints one object instead, for the upkeep
pass's ``config`` step: ``line`` (leading with any missing row), ``missing``,
``unknown`` and ``differs``, or ``line`` and ``error`` for an unreadable file.

Exit 0 clean, 1 drift (static) or a missing required row or unreadable file
(live), 2 on an unreadable or malformed manifest. Standard library only.
Tests live in ``tests/test_dev_config_check.py``.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import dev_config as dc

REPO = Path(__file__).resolve().parents[2]
MANIFEST = dc.CONFIG_DIR / dc.MANIFEST_NAME
EXAMPLE = dc.CONFIG_DIR / dc.EXAMPLE_NAME
SHELL_FILES = (Path(".claude/shell/init.zsh"),)
#: Where a pinned key may be read: the launcher builds the launch there.
LAUNCHER_FILES = SHELL_FILES
PYTHON_DIRS = (Path(".claude/tools"), Path(".claude/hooks"))
SKILLS_DIR = Path(".claude/skills")
#: Files that name every row without reading one.
NOT_READERS = frozenset(
    {"dev_config.py", "dev_config_check.py", "runtime_config_check.py"}
)

#: Kinds whose default the code's literal defaults are held to.
DEFAULTED = (dc.KNOB, dc.TOGGLE)
#: Kinds `--live` may print a value of, under --verbose.
SHOWN = (dc.KNOB, dc.TOGGLE)
ENV_NAME = re.compile(r"[A-Z][A-Z0-9_]*[A-Z0-9]")

#: The reader's ``KEY_SHAPE`` with its group made non-capturing, for findall.
KEY = r"[a-z_][a-z0-9_]*(?:\.[a-z0-9_]+)+"
PY_IMPORT = re.compile(r"^\s*(?:import dev_config\b|from dev_config import\b)", re.M)
PY_QUALIFIED = re.compile(rf"""\bdev_config\.(?:get|require)\(\s*["']({KEY})["']""")
#: In an importing file: any get / require call, bare, aliased or on an
#: instance, filtered to keys whose first segment is a manifest section.
PY_ANY = re.compile(rf"""\b(?:get|require)\(\s*["']({KEY})["']""")
#: The keys after a CLI call, up to a redirect, comment or separator. A quote
#: does not stop it: a key may be quoted, and `"$(...)"` already ends at `)`.
CLI_CALL = re.compile(r"""dev_config\.py["']?\s+(?:shell|get)\s+([^\n;|&)`<>#]*)""")
#: The shell init's own reader helper, ``_ds_cfg <key>...`` (``_dropset_cfg``
#: once the internal prefix is renamed), whose keys are what it reads.
SHELL_CALL = re.compile(r"""\b_(?:ds|dropset)_cfg\s+([^\n;|&)`<>#]*)""")
CLI_KEY = re.compile(rf"(?<![\w.-])({KEY})(?![\w.])")
#: A name segment `--live` may print; any other (a model id) is masked.
PLAIN_NAME = re.compile(r"[a-z_][a-z0-9_]*")


class ManifestError(Exception):
    pass


@dataclass
class Manifest:
    rows: dict[str, dc.Row]
    raw: dict[str, dict]
    environment: set[str]

    @property
    def sections(self) -> set[str]:
        return {row.top for row in self.rows.values()}


def load(path: Path) -> Manifest:
    """The reader's rows plus the fields only this check reads, validated."""
    try:
        rows = dc.load_manifest(path)
    except dc.DevConfigError as err:
        raise ManifestError(str(err)) from None
    data = json.loads(path.read_text(encoding="utf-8"))
    raw = {r["key"]: r for r in data["rows"]}
    envs: dict[str, str] = {}
    for key, r in raw.items():
        row = rows[key]
        if not isinstance(r.get("required"), bool):
            raise ManifestError(f"{key}: `required` must be true or false")
        if not isinstance(r.get("pinned", False), bool) or not isinstance(
            r.get("moved", False), bool
        ):
            raise ManifestError(f"{key}: `pinned` and `moved` are true or false")
        if row.default is not None and (r["required"] or row.kind not in DEFAULTED):
            raise ManifestError(
                f"{key}: only an optional knob or toggle carries a default"
            )
        if row.env is not None:
            if not isinstance(row.env, str) or not ENV_NAME.fullmatch(row.env):
                raise ManifestError(f"{key}: `env` is an environment name")
            if row.env in envs:
                raise ManifestError(f"{key}: `env` {row.env} is {envs[row.env]}'s")
            envs[row.env] = key
        unless = r.get("required_unless", {})
        if not isinstance(unless, dict) or (unless and not r["required"]):
            raise ManifestError(f"{key}: `required_unless` is a map on a required row")
        for other in unless:
            if other not in rows:
                raise ManifestError(
                    f"{key}: `required_unless` names {other}, not a row"
                )
    environment: set[str] = set()
    for entry in data.get("environment", []):
        name = entry.get("name") if isinstance(entry, dict) else None
        if not isinstance(name, str) or not ENV_NAME.fullmatch(name):
            raise ManifestError(f"environment: {name!r} is not an environment name")
        if name in envs:
            raise ManifestError(f"environment: {name} is {envs[name]}'s env too")
        if name in environment:
            raise ManifestError(f"environment: {name} is listed twice")
        environment.add(name)
    return Manifest(rows=rows, raw=raw, environment=environment)


@dataclass
class Reads:
    """Getter sites per key, env-read sites and literal defaults per name."""

    getters: dict[str, list[str]] = field(default_factory=dict)
    env: dict[str, list[str]] = field(default_factory=dict)
    defaults: dict[str, set[str]] = field(default_factory=dict)

    def getter(self, key: str, where: str) -> None:
        self.getters.setdefault(key, []).append(where)


def _lines(path: Path, comments: str | None):
    for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if comments and line.lstrip().startswith(comments):
            continue
        yield n, line


def _cli_keys(line: str, calls: tuple[re.Pattern, ...] = (CLI_CALL,)) -> list[str]:
    return [
        k for call in calls for m in call.finditer(line) for k in CLI_KEY.findall(m[1])
    ]


def _joined(lines):
    """Shell lines with each backslash continuation folded into its first line,
    which keeps that line's number: a reader call may wrap its keys."""
    held: tuple[int, str] | None = None
    for n, line in lines:
        if held:
            n, line = held[0], held[1] + " " + line
            held = None
        if line.endswith("\\"):
            held = (n, line[:-1])
            continue
        yield n, line
    if held:
        yield held


def scan(root: Path, manifest: Manifest) -> Reads:
    reads = Reads()
    names = sorted({r.env for r in manifest.rows.values() if r.env})
    alt = "|".join(map(re.escape, names)) or r"(?!)"
    word = re.compile(rf"(?<![A-Za-z0-9_])({alt})(?![A-Za-z0-9_])")
    quoted = re.compile(rf"""["']({alt})["']""")
    shell_default = re.compile(rf"\$\{{({alt}):-([^}}]*)\}}")
    tool_default = re.compile(
        rf"""\(\s*["']({alt})["']\s*,\s*(\d+(?:\.\d+)?|"[^"]*"|'[^']*')\s*[,)]"""
    )
    printenv = re.compile(rf"printenv\s+({alt})(?![A-Za-z0-9_])")

    def default(name: str, value: str) -> None:
        reads.defaults.setdefault(name, set()).add(value.strip("\"'"))

    for rel in SHELL_FILES:
        if not (root / rel).exists():
            continue
        for n, line in _lines(root / rel, "#"):
            where = f"{rel}:{n}"
            for name in word.findall(line):
                reads.env.setdefault(name, []).append(where)
            for name, value in shell_default.findall(line):
                default(name, value)
        for n, line in _joined(_lines(root / rel, "#")):
            for key in _cli_keys(line, (CLI_CALL, SHELL_CALL)):
                reads.getter(key, f"{rel}:{n}")
    for directory in PYTHON_DIRS:
        for path in sorted((root / directory).glob("*.py")):
            if path.name in NOT_READERS:
                continue
            rel = path.relative_to(root)
            text = path.read_text(encoding="utf-8")
            imports = PY_IMPORT.search(text) is not None
            for n, line in enumerate(text.splitlines(), 1):
                where = f"{rel}:{n}"
                for name in quoted.findall(line):
                    reads.env.setdefault(name, []).append(where)
                for name, value in tool_default.findall(line):
                    default(name, value)
                keys = PY_QUALIFIED.findall(line)
                if imports:
                    keys += [
                        k
                        for k in PY_ANY.findall(line)
                        if k.partition(".")[0] in manifest.sections
                    ]
                for key in dict.fromkeys(keys):
                    reads.getter(key, where)
    for path in sorted((root / SKILLS_DIR).rglob("*.md")):
        rel = path.relative_to(root)
        for n, line in _lines(path, None):
            where = f"{rel}:{n}"
            for name in printenv.findall(line):
                reads.env.setdefault(name, []).append(where)
            for key in _cli_keys(line):
                reads.getter(key, where)
    return reads


def _typed(row: dc.Row, text: str) -> Any:
    try:
        return dc._from_env(row, text)
    except dc.DevConfigError:
        return text


def static_problems(root: Path, manifest: Manifest, reads: Reads) -> list[str]:
    rows = manifest.rows
    problems: list[str] = []
    for key in sorted(reads.getters):
        if key not in rows:
            problems.append(f"unknown key: {key} ({reads.getters[key][0]})")
    for key, row in sorted(rows.items()):
        env_sites = reads.env.get(row.env, []) if row.env else []
        getters = reads.getters.get(key, [])
        if not getters and not env_sites:
            problems.append(f"stale row: {key} is read nowhere")
        if manifest.raw[key].get("moved") and env_sites:
            problems.append(
                f"moved row: {key} still read as {row.env} ({env_sites[0]})"
            )
        if row.pinned:
            for site in getters:
                if Path(site.rsplit(":", 1)[0]) not in LAUNCHER_FILES:
                    problems.append(
                        f"pinned read: {key} is read outside the launcher ({site})"
                    )
        if row.kind in DEFAULTED and row.env:
            code = reads.defaults.get(row.env, set()) - {""}
            if row.default is None and code:
                problems.append(
                    f"default drift: {key} has none, the code applies {sorted(code)}"
                    f" to {row.env}"
                )
            elif row.default is not None and any(
                _typed(row, d) != row.default for d in code
            ):
                problems.append(
                    f"default drift: {key} manifest {row.default!r}, code"
                    f" {sorted(code)} for {row.env}"
                )
    problems += example_problems(root, manifest)
    return problems


def _leaves(data: dict, known: set[str], prefix: tuple[str, ...] = ()) -> list[str]:
    """Each key path the file sets that is no row, printable.

    A row's own table (the rate table) is never searched inside, and an
    unknown table is named once, not walked: a mistyped ``[models.rate]``
    holds model ids as its keys. A segment that is not a plain lowercase name
    prints as ``<key>`` for the same reason.
    """
    out = []
    for name, value in data.items():
        # Segments, never a split of the joined path: a quoted key may hold dots.
        parts = (*prefix, name)
        path = ".".join(parts)
        if path in known:
            continue
        if isinstance(value, dict) and any(k.startswith(path + ".") for k in known):
            out += _leaves(value, known, parts)
        else:
            shown = (p if PLAIN_NAME.fullmatch(p) else "<key>" for p in parts)
            out.append(".".join(shown))
    return out


def _reader(root: Path, manifest: Manifest, path: Path | None) -> dc.DevConfig:
    """A reader over ``path`` that reuses the rows this check already loaded."""
    reader = dc.DevConfig(manifest=root / MANIFEST, path=path)
    reader._rows = manifest.rows
    return reader


def example_problems(root: Path, manifest: Manifest) -> list[str]:
    path = root / EXAMPLE
    try:
        with path.open("rb") as handle:
            data = tomllib.load(handle)
    except (OSError, tomllib.TOMLDecodeError) as err:
        return [f"example unreadable: {EXAMPLE} ({type(err).__name__})"]
    problems = []
    for key in sorted(manifest.rows):
        try:
            found, _ = dc._lookup(data, key)
        except dc.DevConfigError as err:
            return [f"example invalid: {err}"]
        if not found:
            problems.append(f"example gap: {key} is not set in {EXAMPLE}")
    for key in _leaves(data, set(manifest.rows)):
        problems.append(f"example extra: {key} in {EXAMPLE} is no row")
    try:
        _reader(root, manifest, path)._validate(path, data)
    except dc.DevConfigError as err:
        problems.append(f"example invalid: {err}")
    return problems


def _lifted(config: dc.DevConfig, raw: dict) -> bool:
    return any(
        config.get(other) == value
        for other, value in raw.get("required_unless", {}).items()
    )


def live_report(
    manifest: Manifest, config: dc.DevConfig, environ: dict[str, str]
) -> tuple[list[str], list[str], list[str], list[str]]:
    """``(missing, set_lines, unknown, differs)``; raises on an unreadable file."""
    data = config.data()
    missing, set_lines, differs = [], [], []
    for key, row in sorted(manifest.rows.items()):
        raw = manifest.raw[key]
        found, value = dc._lookup(data, key)
        if not found:
            if raw["required"] and not _lifted(config, raw):
                missing.append(key)
        elif row.kind in SHOWN:
            set_lines.append(
                f"set: {key} = {dc.scalar_text(value)}"
                f" (default {dc.scalar_text(row.default) or 'none'})"
            )
        else:
            set_lines.append(f"set: {key}")
        text = environ.get(row.env, "") if row.env else ""
        if text.strip():
            try:
                theirs, ours = dc._from_env(row, text), config.get(key)
            except dc.DevConfigError:
                theirs, ours = text, None
            if row.kind == dc.TOGGLE:
                # An unset toggle is off, the meaning the shell gives `0`.
                theirs, ours = bool(theirs), bool(ours)
            if theirs != ours:
                differs.append(f"{key} ({row.env})")
    unknown = _leaves(data, set(manifest.rows))
    return missing, set_lines, unknown, differs


def main(argv: list[str] | None = None, env=None, root: Path = REPO) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--static", action="store_true", help="manifest vs the code")
    mode.add_argument("--live", action="store_true", help="the file vs the manifest")
    parser.add_argument(
        "--file", type=Path, help="the dev config (live; default: the reader's)"
    )
    parser.add_argument("--verbose", action="store_true", help="live: every set row")
    parser.add_argument(
        "--json", action="store_true", help="live: one object, the upkeep step's"
    )
    args = parser.parse_args(argv)
    try:
        manifest = load(root / MANIFEST)
    except (ManifestError, OSError, ValueError) as err:
        print(f"dev-config-check: manifest: {err}", file=sys.stderr)
        return 2
    if args.static:
        problems = static_problems(root, manifest, scan(root, manifest))
        for line in problems:
            print(line)
        print(
            f"dev-config-check: {len(problems)} problem(s) over"
            f" {len(manifest.rows)} rows"
        )
        return 1 if problems else 0
    config = _reader(root, manifest, args.file)
    environ = dict(os.environ) if env is None else env
    try:
        missing, set_lines, unknown, differs = live_report(manifest, config, environ)
    except dc.DevConfigError as err:
        if args.json:
            line = f"config: unreadable: {err}"
            print(json.dumps({"line": line, "missing": [], "error": str(err)}))
        else:
            print(f"dev-config-check: {err}", file=sys.stderr)
        return 1
    summary = (
        f"{len(missing)} required missing, {len(set_lines)} set,"
        f" {len(manifest.rows) - len(set_lines) - len(missing)} at default or unset,"
        f" {len(unknown)} unknown, {len(differs)} differ from the environment"
    )
    if args.json:
        # One line leading with what is missing; names only, never a value.
        lead = f"MISSING {', '.join(missing)}; " if missing else ""
        out = {"line": f"config: {lead}{summary}", "missing": missing}
        print(json.dumps({**out, "unknown": unknown, "differs": differs}))
        return 1 if missing else 0
    print(f"dev-config-check: {summary}")
    for key in missing:
        print(f"MISSING: {key}")
    for key in unknown:
        print(f"unknown: {key}")
    for item in differs:
        print(f"differs: {item}")
    if args.verbose:
        for line in set_lines:
            print(line)
    return 1 if missing else 0


if __name__ == "__main__":
    sys.exit(main())
