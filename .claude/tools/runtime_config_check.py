#!/usr/bin/env python3
"""Check the untracked runtime config against its committed manifest.

The runtime config is the operator's shell profile: the model tiers, the
1Password coordinates, the Linear ids and the machine's fleet knobs. It is
never committed (model ids and secret coordinates are ruled out of the repo),
so its SHAPE is: ``.claude/shell/runtime-config.manifest.json`` holds one row
per variable the shell init or a tool reads — its kind, whether it is required,
the repo default where one exists, the verbs that need it and the convention
anchor — and ``.claude/shell/runtime-config.example.zsh`` is a placeholder
copy of the config itself.

``--static`` checks the manifest against the code, reading only committed
files, so CI enforces it (a lint hook beside ``skill-size``):

* every ``DS_*`` / ``LINEAR_*`` / ``CARGO_*`` name read in the shell init (a
  name on a non-comment line) or under ``.claude/tools/`` or ``.claude/hooks/``
  (a quoted literal, tests excluded) is a manifest row or a listed
  ``external`` name;
* every row is read somewhere — a stale row fails as an undocumented read does
  — save a row the dev config manifest names, whose reads ``dev_config_check``
  judges;
* a knob or toggle row's ``default`` equals every literal default the code
  applies to it (``${NAME:-d}`` in the shell, ``("NAME", d)`` in a tool), and
  a row with no default has none in the code;
* every row the config sets is named in the example, so it cannot drift
  either, and every row a Python tool or hook reads is assigned there with an
  explicit ``export`` (an ``export gap`` otherwise);
* a row's optional ``maps_to`` (``{"file": ..., "name": ...}``, knob or toggle
  only) names the script variable the shell init hands it to: some shell init
  line must hand it over, and the script's own ``${name:-d}`` fallback must
  equal the row's default;
* a row's optional ``successor`` is its ``DROPSET_`` name, mid-migration from
  the ``DS_`` prefix: known, not yet read. Once any row carries one, every
  live ``DS_`` row must (a ``successor gap`` otherwise). No shell init line
  or quoted tool literal may read it (an ``early read``), and the example
  shows it above its old name, exported wherever the old one must be;
* a row NAMED ``DROPSET_`` (a knob new since the move began, with no old
  name) is held like a ``DS_`` row, matched by its whole name since the
  prefix scan leaves ``DROPSET_`` out: read somewhere, in the example, and
  exported there when a tool reads it.

A read through an indirection the scan cannot see (a name built at runtime)
fails open on that one variable; ``--live`` then lists it as unknown when it
appears in the environment.

``--live`` reads the environment it is handed: each required row ``set`` or
``MISSING``, each optional knob at its default or ``pinned: NAME=value
(default d)``, and every ``DS_*`` / ``LINEAR_*`` name the manifest does not
know. A row's ``required_unless`` map (``{"DS_CARGO_POOL": "0"}``) makes it
optional while another variable holds that value. The value of a model id, a
rate table, a secret reference or a Linear id is never printed, only ``set`` — and such a
row may carry no default, so no ``pinned:`` line can print one either. A Python process sees only EXPORTED variables, so a profile's plain
assignments reach it only through a caller that hands them over — the
``_ds_upkeep`` shell helper does, for the upkeep pass's ``config`` step. It
also names, in ``DS_CONFIG_UNEXPORTED``, each variable it had to export
itself; a row a tool or hook reads that it names is reported ``UNEXPORTED``
and counted missing, required or not, since every other Python child reads it
unset. ``--names`` prints the row names that helper passes, one per line,
each config row's ``successor`` included.

``--live`` also reports the rename: each successor still unset where its old
name is set, each pair whose two values differ (the names only, never the
values) and each successor set while its old name is not, which nothing reads
yet. Launcher-set rows are left out. One summary line when all three are
empty. None of it changes the exit code: the code still reads the old names.

Exit 0 clean, 1 drift (static) or a missing required or unexported tool-read
row (live), 2 on an
unreadable or malformed manifest. Standard library only; a skill-tool, not a
Cargo workspace member. Tests live in ``tests/test_runtime_config_check.py``.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
MANIFEST = Path(".claude/shell/runtime-config.manifest.json")
EXAMPLE = Path(".claude/shell/runtime-config.example.zsh")
DEV_MANIFEST = Path(".claude/config/dev.manifest.json")
SHELL_FILES = (Path(".claude/shell/init.zsh"),)
TOOLS_DIR = Path(".claude/tools")
#: Python read the same way as the tools: a quoted name is a read.
PYTHON_DIRS = (TOOLS_DIR, Path(".claude/hooks"))

KINDS = (
    "knob",
    "launcher-set",
    "linear-id",
    "model-id",
    "rate-table",
    "retired",
    "secret-ref",
    "toggle",
)
#: Kinds whose value is never printed, only whether it is set. A rate table is
#: one: its value is a multi-line list of model ids and prices.
OPAQUE = ("linear-id", "model-id", "rate-table", "secret-ref")
#: Kinds the config never sets: the launcher sets them for one child, or the
#: shell names them only to warn that they are retired.
NOT_CONFIG = ("launcher-set", "retired")
#: Kinds whose repo default the static mode holds against the code's.
DEFAULTED = ("knob", "toggle")

#: The prefix the runtime-config names are moving to. It is not in `PREFIX`:
#: product code reads `DROPSET_*` names of its own (the database URL), so only
#: a row's `successor` is held to it, never every `DROPSET_` name in sight.
NEW_PREFIX = "DROPSET_"
OLD_PREFIX = "DS_"
PREFIX = r"(?:DS|LINEAR|CARGO)_[A-Z0-9_]*[A-Z0-9]"
NAME_RE = re.compile(rf"(?<![A-Za-z0-9_])({PREFIX})(?![A-Za-z0-9_])")
QUOTED_RE = re.compile(rf"""["']({PREFIX})["']""")
SHELL_DEFAULT_RE = re.compile(rf"\$\{{({PREFIX}):-([^}}]*)\}}")
#: An example line assigning a name, commented out or not, and whether it says
#: `export`; a `NAME=v cmd` per-command prefix is matched apart, as no profile
#: line.
ASSIGN_RE = re.compile(rf"^#?\s*(export\s+)?({PREFIX})=")
#: The same two, for a successor name.
NEW_NAME = rf"{NEW_PREFIX}[A-Z0-9_]*[A-Z0-9]"
NEW_ASSIGN_RE = re.compile(rf"^#?\s*(export\s+)?({NEW_NAME})=")
PREFIX_LINE_RE = re.compile(
    rf"""^#?\s*(?:{PREFIX}|{NEW_NAME})=(?:'[^']*'|"[^"]*"|[^\s'"]\S*|)\s+[^#\s]"""
)
#: The names `_ds_upkeep` had to export itself, space separated: assigned in
#: the profile but not exported, so every other Python child reads them unset.
UNEXPORTED_ENV = "DS_CONFIG_UNEXPORTED"
TOOL_DEFAULT_RE = re.compile(
    rf"""\(\s*["']({PREFIX})["']\s*,\s*(\d+(?:\.\d+)?|"[^"]*"|'[^']*')\s*[,)]"""
)


@dataclass
class Reads:
    """Where each name is read, and the literal defaults applied to it."""

    sites: dict[str, list[str]] = field(default_factory=dict)
    defaults: dict[str, set[str]] = field(default_factory=dict)

    def add(self, name: str, where: str) -> None:
        self.sites.setdefault(name, []).append(where)

    def default(self, name: str, value: str) -> None:
        self.defaults.setdefault(name, set()).add(value.strip("\"'"))


class ManifestError(Exception):
    pass


def load_manifest(path: Path) -> dict:
    try:
        data = json.loads(path.read_text())
    except (OSError, ValueError) as e:
        raise ManifestError(f"cannot read {path}: {e}") from None
    rows = data.get("variables")
    if not isinstance(rows, list) or not isinstance(data.get("external"), dict):
        raise ManifestError(f"{path}: needs a `variables` list and `external` map")
    seen: set[str] = set()
    for row in rows:
        name = row.get("name")
        if row.get("kind") not in KINDS:
            raise ManifestError(f"{name}: kind {row.get('kind')!r} not in {KINDS}")
        if not isinstance(row.get("required"), bool):
            raise ManifestError(f"{name}: `required` must be true or false")
        if row.get("required") and row.get("default") is not None:
            raise ManifestError(f"{name}: a required row carries no default")
        # A default is printed beside a pinned value, so an opaque kind with one
        # would put its value in the report.
        if row.get("kind") in OPAQUE and row.get("default") is not None:
            raise ManifestError(f"{name}: a {row['kind']} row carries no default")
        unless = row.get("required_unless", {})
        # String values only: the environment holds strings, so a JSON 0
        # would never match and the requirement would silently never lift.
        if (
            not isinstance(unless, dict)
            or (unless and not row.get("required"))
            or not all(isinstance(v, str) for v in unless.values())
        ):
            raise ManifestError(
                f'{name}: `required_unless` is a {{NAME: "value"}} map on a '
                "required row"
            )
        maps_to = row.get("maps_to")
        # A default is required: the check holds the script's own fallback to
        # it, so a row without one could never pass.
        if maps_to is not None and (
            row.get("kind") not in DEFAULTED
            or row.get("default") is None
            or not isinstance(maps_to, dict)
            or set(maps_to) != {"file", "name"}
            or not all(isinstance(v, str) and v for v in maps_to.values())
        ):
            raise ManifestError(
                f'{name}: `maps_to` is a {{"file": ..., "name": ...}} map on a '
                "knob or toggle row with a default"
            )
        successor = row.get("successor")
        # Only the prefix moves: the suffix is the name an operator knows, and
        # a retired row gets no new name.
        if successor is not None and (
            row.get("kind") == "retired"
            or not name.startswith(OLD_PREFIX)
            or successor != NEW_PREFIX + name.removeprefix(OLD_PREFIX)
        ):
            raise ManifestError(
                f"{name}: `successor` is {NEW_PREFIX}<suffix> on a live "
                f"{OLD_PREFIX} row"
            )
        if name in seen:
            raise ManifestError(f"{name}: listed twice")
        seen.add(name)
    for row in rows:
        for key in row.get("required_unless", {}):
            if key not in seen:
                raise ManifestError(
                    f"{row['name']}: `required_unless` names {key}, not a row"
                )
    return data


def native_names(manifest: dict) -> set[str]:
    """The rows named in the new prefix from the start (no `DS_` name to
    move from). `PREFIX` leaves ``DROPSET_`` out, so each is matched by its
    whole name rather than by the prefix."""
    return {
        r["name"] for r in manifest["variables"] if r["name"].startswith(NEW_PREFIX)
    }


def _whole(names: set[str]) -> re.Pattern | None:
    if not names:
        return None
    joined = "|".join(sorted(map(re.escape, names)))
    return re.compile(rf"(?<![A-Za-z0-9_])({joined})(?![A-Za-z0-9_])")


def scan(root: Path, native: set[str] = frozenset()) -> Reads:
    """Every read of a prefixed name, and of each `native` row by name."""
    reads = Reads()
    whole = _whole(set(native))
    quoted = (
        re.compile(rf"""["']({"|".join(sorted(map(re.escape, native)))})["']""")
        if native
        else None
    )
    for rel in SHELL_FILES:
        path = root / rel
        if not path.exists():
            continue
        for n, line in enumerate(path.read_text().splitlines(), 1):
            if line.lstrip().startswith("#"):
                continue
            for name in NAME_RE.findall(line) + (whole.findall(line) if whole else []):
                reads.add(name, f"{rel}:{n}")
            for name, value in SHELL_DEFAULT_RE.findall(line):
                reads.default(name, value)
    for directory in PYTHON_DIRS:
        for path in sorted((root / directory).glob("*.py")):
            rel = path.relative_to(root)
            for n, line in enumerate(path.read_text().splitlines(), 1):
                found = QUOTED_RE.findall(line)
                if quoted and path.name != Path(__file__).name:
                    found += quoted.findall(line)
                for name in found:
                    reads.add(name, f"{rel}:{n}")
                for name, value in TOOL_DEFAULT_RE.findall(line):
                    reads.default(name, value)
    return reads


def successors(manifest: dict) -> dict[str, str]:
    """Each row's successor name, keyed by its old name."""
    return {
        r["name"]: r["successor"] for r in manifest["variables"] if r.get("successor")
    }


def early_reads(manifest: dict, root: Path) -> list[str]:
    """A successor read before its rename: a whole name on a non-comment shell
    init line, or a quoted literal in a tool or hook (this check excepted,
    tests excluded). `scan` cannot see these, since `PREFIX` leaves
    ``DROPSET_`` out."""
    new = set(successors(manifest).values())
    if not new:
        return []
    word = re.compile(
        rf"(?<![A-Za-z0-9_])({NEW_PREFIX}[A-Z0-9_]*[A-Z0-9])(?![A-Za-z0-9_])"
    )
    quoted = re.compile(rf"""["']({NEW_PREFIX}[A-Z0-9_]*[A-Z0-9])["']""")
    problems: list[str] = []
    for rel in SHELL_FILES:
        path = root / rel
        if not path.exists():
            continue
        for n, line in enumerate(path.read_text().splitlines(), 1):
            if line.lstrip().startswith("#"):
                continue
            for name in set(word.findall(line)) & new:
                problems.append(f"early read: {name} ({rel}:{n}) before its rename")
    for directory in PYTHON_DIRS:
        for path in sorted((root / directory).glob("*.py")):
            if path.name == Path(__file__).name:
                continue
            rel = path.relative_to(root)
            for n, line in enumerate(path.read_text().splitlines(), 1):
                for name in set(quoted.findall(line)) & new:
                    problems.append(f"early read: {name} ({rel}:{n}) before its rename")
    return problems


def tool_reads(reads: Reads) -> set[str]:
    """The names a Python tool or hook reads, which only an EXPORTED variable
    reaches: a plain profile assignment satisfies the shell's own checks and
    reads as unset to every subprocess. This check's own mentions are not
    reads — it names every row."""
    own = Path(__file__).name
    return {
        name
        for name, sites in reads.sites.items()
        for site in sites
        if (path := site.rsplit(":", 1)[0]).endswith(".py") and Path(path).name != own
    }


def moved_to_dev_config(root: Path) -> set[str]:
    """The old names the dev config manifest takes over.

    A tool reading one through ``dev_config.get`` is invisible to this scan, so
    whether such a row is still read is ``dev_config_check.py``'s call, which
    sees both forms. Read as plain JSON: this check runs where ``tomllib`` may
    not exist.
    """
    try:
        rows = json.loads((root / DEV_MANIFEST).read_text(encoding="utf-8"))["rows"]
    except (OSError, ValueError, KeyError, TypeError):
        # Absent or malformed: nothing is taken over, and dev_config_check
        # fails on the malformed file itself.
        return set()
    return {r["env"] for r in rows if isinstance(r, dict) and r.get("env")}


def static_problems(
    manifest: dict, reads: Reads, example: str = "", moved: set[str] = frozenset()
) -> list[str]:
    rows = {r["name"]: r for r in manifest["variables"]}
    external = manifest["external"]
    problems: list[str] = []
    native = native_names(manifest)
    named = set(NAME_RE.findall(example))
    if whole := _whole(native):
        named |= set(whole.findall(example))
    for name, row in sorted(rows.items()):
        if row["kind"] not in NOT_CONFIG and name not in named:
            problems.append(f"example gap: {name} is not in {EXAMPLE}")
    exported = tool_reads(reads)
    renamed = successors(manifest)
    # A successor stands for its old name: it must be exported wherever the
    # old one must, ready for the read that moves to it.
    old_of = {new: old for old, new in renamed.items()}
    for line in example.splitlines():
        match = ASSIGN_RE.match(line)
        new = NEW_ASSIGN_RE.match(line)
        if PREFIX_LINE_RE.match(line):
            continue
        if match and not match[1]:
            name = match[2]
        elif new and not new[1] and (new[2] in old_of or new[2] in native):
            name = new[2]
        else:
            continue
        old = old_of.get(name, name)
        if old in exported and rows.get(old, {}).get("kind") not in NOT_CONFIG:
            problems.append(
                f"export gap: {name} is read by a tool or hook, so {EXAMPLE} "
                "must show it exported"
            )
    # Mid-migration (any row names a successor), every live `DS_` row names
    # its new name, so a row added
    # meanwhile cannot slip past the rename. A static problem, not a manifest
    # error: `--live` and `--names` keep working on a manifest missing one.
    for name, row in sorted(rows.items()):
        if (
            renamed
            and name.startswith(OLD_PREFIX)
            and row["kind"] != "retired"
            and not row.get("successor")
        ):
            problems.append(
                f"successor gap: {name} names no {NEW_PREFIX} successor in {MANIFEST}"
            )
    first = _first_assignments(example)
    for old, new in sorted(renamed.items()):
        if rows[old]["kind"] in NOT_CONFIG:
            continue
        if new not in first:
            problems.append(f"example gap: {new} (for {old}) is not in {EXAMPLE}")
        elif old in first and first[new] > first[old]:
            problems.append(f"example order: {new} must come before {old}")
    for name in sorted(reads.sites):
        if name not in rows and name not in external:
            problems.append(f"undocumented read: {name} ({reads.sites[name][0]})")
    for name in sorted({*rows, *external} - moved):
        if name not in reads.sites:
            problems.append(f"stale row: {name} is read nowhere")
    for name, row in sorted(rows.items()):
        # Only a knob or toggle has a default to drift; an empty fallback is
        # "unset" spelled out, and another kind's fallback is a display word
        # (`${DS_MODEL_BACKGROUND:-<unset>}`), not a value the code runs on.
        if row["kind"] not in DEFAULTED:
            continue
        code = reads.defaults.get(name, set()) - {""}
        want = row.get("default")
        if want is None and code:
            problems.append(
                f"default drift: {name} has none in the manifest, "
                f"the code applies {sorted(code)}"
            )
        elif want is not None and code and code != {str(want)}:
            problems.append(
                f"default drift: {name} manifest {want!r}, code {sorted(code)}"
            )
    return problems


def _first_assignments(example: str) -> dict[str, int]:
    """The line index of each name's first assignment in the example."""
    first: dict[str, int] = {}
    for n, line in enumerate(example.splitlines()):
        for regex in (ASSIGN_RE, NEW_ASSIGN_RE):
            if match := regex.match(line):
                first.setdefault(match[2], n)
    return first


def _shell_defaults(text: str, target: str) -> set[str]:
    """The literal ``${target:-d}`` defaults on the non-comment lines of text."""
    pattern = re.compile(rf"\$\{{{re.escape(target)}:-([^}}]*)\}}")
    found: set[str] = set()
    for line in text.splitlines():
        if not line.lstrip().startswith("#"):
            found.update(pattern.findall(line))
    return found


def mapping_problems(manifest: dict, root: Path) -> list[str]:
    """Hold each ``maps_to`` row to the script variable it feeds.

    A row with ``maps_to`` is a config name the shell init hands to a variable
    a script reads under its own name (``ITERM_PERM_DEBOUNCE_SECONDS``). Two
    things can drift there that the name scan cannot see: the shell may stop
    handing the value over, and the script's own fallback may stop matching
    the row's default, which is what an unmanaged session (no launcher) runs
    on.
    """
    shell = "\n".join(
        (root / rel).read_text() for rel in SHELL_FILES if (root / rel).exists()
    )
    problems: list[str] = []
    for row in manifest["variables"]:
        maps_to = row.get("maps_to")
        if not maps_to:
            continue
        name, target, rel = row["name"], maps_to["name"], maps_to["file"]
        # An assignment of the target that expands the row's name, whole names
        # on both sides, so `DS_WAIT` never matches `${DS_WAITER}`.
        hand_over = re.compile(
            rf"(?<![A-Za-z0-9_]){re.escape(target)}=.*"
            rf"\$\{{{re.escape(name)}(?![A-Za-z0-9_])"
        )
        handed = any(
            hand_over.search(line)
            for line in shell.splitlines()
            if not line.lstrip().startswith("#")
        )
        if not handed:
            problems.append(f"mapping gap: no shell init line hands {name} to {target}")
        path = root / rel
        if not path.exists():
            problems.append(f"mapping gap: {name} maps to {rel}, which does not exist")
            continue
        code = _shell_defaults(path.read_text(), target) - {""}
        want = row.get("default")
        if not code:
            problems.append(f"mapping gap: {rel} applies no default to {target}")
        elif code != {str(want)}:
            problems.append(
                f"mapping drift: {name} manifest {want!r}, {rel} {target} {sorted(code)}"
            )
    return problems


def live_rows(
    manifest: dict, env, tool_read: set[str] | frozenset[str] = frozenset()
) -> tuple[list[str], list[str], list[str]]:
    """``(missing, lines, unknown)``: the required rows unset, one line per
    config row, and the prefixed names in `env` the manifest does not know.

    A row a tool reads (`tool_read`) that `UNEXPORTED_ENV` names is counted
    missing too, required or not: every Python child but this one reads it
    unset, which is how the private-key hook's vault check went silently off.
    """
    missing: list[str] = []
    lines: list[str] = []
    unexported = set(env.get(UNEXPORTED_ENV, "").split()) & set(tool_read)
    known = {r["name"] for r in manifest["variables"]} | set(manifest["external"])
    for row in manifest["variables"]:
        name, kind = row["name"], row["kind"]
        if kind in NOT_CONFIG:
            continue
        value = env.get(name, "")
        default = row.get("default")
        # Required unless another variable switches its consumer off — the
        # cargo pair while `DS_CARGO_POOL=0`, as the launch refusal reads it.
        unless = row.get("required_unless", {})
        required = row["required"] and not any(
            env.get(k, "") == v for k, v in unless.items()
        )
        if not value:
            if required:
                missing.append(name)
                lines.append(f"MISSING {name}")
            elif default is not None:
                lines.append(f"{name} at default ({default})")
            else:
                lines.append(f"{name} unset")
        elif name in unexported:
            missing.append(name)
            lines.append(f"UNEXPORTED {name}")
        elif kind in OPAQUE:
            # Checked first: an opaque value is never printed, pinned or not.
            lines.append(f"{name} set")
        elif default is not None and value != str(default):
            lines.append(f"pinned: {name}={value} (default {default})")
        else:
            lines.append(f"{name}={value}")
    # CARGO_* is left out here: cargo reads many of its own (CARGO_INCREMENTAL,
    # CARGO_PROFILE_*), which an operator may export for reasons of their own.
    unknown = sorted(
        k
        for k in env
        if NAME_RE.fullmatch(k)
        and not k.startswith("CARGO_")
        and k not in known
        and env.get(k)
    )
    return missing, lines, unknown


@dataclass
class Rename:
    """Where a profile stands on the ``DS_`` → ``DROPSET_`` move."""

    #: Successors unset while the old name is set: still to add.
    lacking: list[str] = field(default_factory=list)
    #: Old names whose successor holds a different value.
    differing: list[str] = field(default_factory=list)
    #: Successors set while the old name is not: nothing reads them yet.
    ahead: list[str] = field(default_factory=list)

    def lines(self) -> list[str]:
        out = [f"lacking: {n}" for n in self.lacking]
        out += [f"differs: {n}" for n in self.differing]
        out += [f"ahead of its read: {n}" for n in self.ahead]
        return out

    def summary(self) -> str:
        if not (self.lacking or self.differing or self.ahead):
            return f"rename: every set name has its {NEW_PREFIX} pair, values agree"
        parts = []
        if self.lacking:
            parts.append(_count(self.lacking, "new name", "lacking"))
        if self.differing:
            parts.append(_count(self.differing, "pair", "differs", "differ"))
        if self.ahead:
            parts.append(
                _count(
                    self.ahead,
                    "new name",
                    "set ahead of its read",
                    "set ahead of their read",
                )
            )
        return "rename: " + "; ".join(parts)


def _count(items: list, noun: str, verb: str, plural_verb: str = "") -> str:
    """``1 pair differs`` / ``2 pairs differ``; a participle verb stays put."""
    if len(items) == 1:
        return f"1 {noun} {verb}"
    return f"{len(items)} {noun}s {plural_verb or verb}"


def rename_report(manifest: dict, env) -> Rename:
    """The rename's progress in `env`, launcher-set rows left out: the launcher
    sets those for one child, so a profile never carries either name. A pair
    that differs is named by its old name, its values never printed — an
    opaque kind's would leak."""
    report = Rename()
    for row in manifest["variables"]:
        new = row.get("successor")
        if not new or row["kind"] in NOT_CONFIG:
            continue
        old_value, new_value = env.get(row["name"], ""), env.get(new, "")
        if old_value and not new_value:
            report.lacking.append(new)
        elif new_value and not old_value:
            report.ahead.append(new)
        elif old_value != new_value:
            report.differing.append(f"{row['name']} / {new}")
    return report


def live_summary(missing: list[str], lines: list[str], unknown: list[str]) -> str:
    """One report line, leading with any missing required or unexported row."""
    pinned = sum(1 for line in lines if line.startswith("pinned:"))
    unset = sum(1 for line in lines if line.endswith(" unset"))
    unexported = [n for n in missing if f"UNEXPORTED {n}" in lines]
    absent = [n for n in missing if n not in unexported]
    parts = []
    if absent:
        parts.append(f"{len(absent)} required missing ({', '.join(absent)})")
    if unexported:
        parts.append(
            f"{len(unexported)} assigned but not exported ({', '.join(unexported)})"
        )
    settled = len(lines) - len(missing) - unset
    parts.append(f"{settled} of {len(lines)} rows set or defaulted")
    if pinned:
        parts.append(f"{pinned} pinned")
    if unknown:
        parts.append(f"{len(unknown)} unknown ({', '.join(unknown)})")
    return "config: " + "; ".join(parts)


def main(argv: list[str] | None = None, env=None, root: Path = REPO) -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    mode = p.add_mutually_exclusive_group(required=True)
    mode.add_argument("--static", action="store_true", help="manifest vs code")
    mode.add_argument("--live", action="store_true", help="manifest vs env")
    mode.add_argument("--names", action="store_true", help="the config rows")
    p.add_argument("--json", action="store_true", help="--live as JSON")
    args = p.parse_args(argv)
    try:
        manifest = load_manifest(root / MANIFEST)
    except ManifestError as e:
        print(f"runtime_config_check: {e}", file=sys.stderr)
        return 2
    if args.names:
        for row in manifest["variables"]:
            if row["kind"] not in NOT_CONFIG:
                print(row["name"])
                if row.get("successor"):
                    print(row["successor"])
        return 0
    if args.static:
        example = root / EXAMPLE
        text = example.read_text() if example.exists() else ""
        problems = static_problems(
            manifest,
            scan(root, native_names(manifest)),
            text,
            moved_to_dev_config(root),
        )
        problems += mapping_problems(manifest, root)
        problems += early_reads(manifest, root)
        for line in problems:
            print(line)
        if not problems:
            print(
                f"runtime config manifest: {len(manifest['variables'])} rows, in sync"
            )
        return 1 if problems else 0
    env = os.environ if env is None else env
    missing, lines, unknown = live_rows(
        manifest, env, tool_reads(scan(root, native_names(manifest)))
    )
    line = live_summary(missing, lines, unknown)
    rename = rename_report(manifest, env)
    if args.json:
        out = {
            "line": line,
            "missing": missing,
            "rename": {
                "ahead": rename.ahead,
                "differing": rename.differing,
                "lacking": rename.lacking,
                "line": rename.summary(),
            },
            "rows": lines,
            "unknown": unknown,
        }
        print(json.dumps(out))
    else:
        print(line)
        for row in lines:
            print(f"  {row}")
        for name in unknown:
            print(f"  unknown: {name}")
        print(rename.summary())
        for row in rename.lines():
            print(f"  {row}")
    return 1 if missing else 0


if __name__ == "__main__":
    sys.exit(main())
