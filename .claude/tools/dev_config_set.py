"""Write one value into the operator's dev config file.

A module with no command line of its own: ``dev_config.py set KEY VALUE``
loads it and calls :func:`run`, so the reader every hook imports stays small.
It is the twin of :mod:`dev_config_drop`: the same module shape, the same
temporary file and rename, the same proof by re-parse.

* one key per call, any key the manifest lists as live, of any kind. A key the
  manifest does not list, lists as retired, or that is a retired alias of a
  live row (the refusal names the current key) is refused;
* ``<rate table>.<model id>`` writes one entry of a rate table: all four
  fields, numbers only;
* ``VALUE`` is TOML: a number, ``true`` / ``false``, a quoted word, a list or
  an inline table, whichever the row holds. The reader's own check
  (``DevConfig._validate``) is the type proof, so a value of the wrong shape is
  refused before the rename;
* a key the file already sets is replaced where it stands (its comment run
  above stays); a key it does not set is added under its table, the table
  created at the file's end when absent. Every other line, comment and the
  order of the file stay;
* the edit is proved before it is written: the new text, parsed, must equal
  the old parse with that one key changed, or nothing is written. A file that
  changed on disk between the read and the rename is a refusal to run again;
* the write is a temporary file ``.<name>.<random>`` in the file's directory,
  mode 600, then a rename, with no backup. ``--dry-run`` writes nothing.

It prints one line, ``set KEY: OLD -> NEW`` (``default N`` for an old value the
file did not set), and no other line of the file. A TOML error is reduced to
its line number. Standard library only. Tests live in
``tests/test_dev_config_set.py``.
"""

from __future__ import annotations

import argparse
import copy
import os
import re
import sys
import tempfile
import tomllib
from pathlib import Path
from typing import Any

import dev_config as dc
import dev_config_check as dcc
import dev_config_drop as dd


MODEL_NAME = re.compile(r"[A-Za-z0-9._:-]+")


class SetError(Exception):
    """A refusal; the file was not touched."""


def _lines(text: str) -> list[str]:
    # Split on "\n" alone: a comment may hold other line separators.
    return re.findall(r"[^\n]*\n|[^\n]+", text)


def parse_value(raw: str) -> Any:
    """The TOML value ``raw`` spells, or a refusal."""
    try:
        parsed = tomllib.loads("v = " + raw)
    except tomllib.TOMLDecodeError:
        raise SetError("the value is not TOML (quote a string)") from None
    if list(parsed) != ["v"]:
        raise SetError("the value is not one TOML value")
    value = parsed["v"]
    try:
        dc.toml_value(value)
    except TypeError:
        raise SetError("the value is not a number, boolean, string, list or table")
    return value


def resolve(key: str, manifest: dcc.Manifest) -> dc.Row:
    """The live row ``key`` names, or a refusal."""
    if key in manifest.rows:
        if key in manifest.retired_rows:
            raise SetError(f"{key}: a retired row, never set")
        return manifest.rows[key]
    for current, row in manifest.rows.items():
        if key in row.aliases:
            raise SetError(f"{key}: a retired name; set {current}")
    raise SetError(f"{key}: not a key the manifest lists")


def rate_entry(key: str, manifest: dcc.Manifest) -> tuple[dc.Row, str] | None:
    """``(table row, model id)`` when ``key`` names one entry of a rate table.
    The whole remainder is the id, dots included."""
    for table, row in manifest.rows.items():
        if row.kind == dc.RATE_TABLE and key.startswith(f"{table}."):
            model = key[len(table) + 1 :]
            if MODEL_NAME.fullmatch(model):
                return row, model
    return None


def check_entry(key: str, value: Any) -> None:
    """One rate entry: exactly the four fields, each a number of at least 0."""
    if not (
        isinstance(value, dict)
        and set(value) == set(dc.RATE_FIELDS)
        and all(dc._is_number(v) and v >= 0 for v in value.values())
    ):
        fields = ", ".join(dc.RATE_FIELDS)
        raise SetError(f"{key}: an entry is a table of numbers: {fields}")


def _parse(text: str, what: str) -> dict:
    try:
        return tomllib.loads(text)
    except tomllib.TOMLDecodeError as err:
        line = getattr(err, "lineno", None)
        where = f"line {line}" if line else "an unknown line"
        raise SetError(f"{what} is malformed TOML at {where}") from None


def _current(row: dc.Row, data: dict) -> tuple[bool, Any]:
    for name in row.names:
        try:
            found, value = dc._lookup(data, name)
        except dc.DevConfigError:
            continue
        if found:
            return True, value
    return False, row.default


def _with(data: dict, path: tuple, value: Any) -> dict:
    out = copy.deepcopy(data)
    node = out
    *parents, last = path
    for part in parents:
        node = node.setdefault(part, {})
    node[last] = value
    return out


def _body(value: dict, eol: str) -> list[str]:
    return [f"{dc.toml_key(k)} = {dc.toml_value(v)}{eol}" for k, v in value.items()]


def _insert(lines: list[str], entries: list[dict], target: tuple, text: str, eol: str):
    """``lines`` with ``text`` added under the key's table (or a new one)."""
    section = target[:-1]
    heads = [e for e in entries if e["kind"] == "header" and e["path"] == section]
    if heads:
        head = heads[-1]
        after = [
            e for e in entries if e["kind"] == "header" and e["start"] > head["start"]
        ]
        stop = after[0]["start"] if after else len(lines)
        body = [
            e
            for e in entries
            if e["kind"] == "key" and head["start"] < e["start"] < stop
        ]
        at = (max(e["end"] for e in body) if body else head["end"]) + 1
        if at and not lines[at - 1].endswith("\n"):
            lines[at - 1] += eol
        lines.insert(at, text)
        return
    _append(lines, [f"[{'.'.join(dc.toml_key(p) for p in section)}]{eol}", text], eol)


def _append(lines: list[str], block: list[str], eol: str) -> None:
    if lines and not lines[-1].endswith("\n"):
        lines[-1] += eol
    if lines and lines[-1].strip():
        lines.append(eol)
    lines.extend(block)


def edit_text(text: str, target: tuple, value: Any, inline: bool = False) -> str:
    """``text`` with the key at ``target`` set to ``value`` (unproved).
    ``inline`` adds a new table value as one line under its existing table."""
    eol = "\r\n" if "\r\n" in text else "\n"
    lines = _lines(text)
    entries = dd._entries(lines)
    name = dc.toml_key(target[-1])
    exact = [e for e in entries if e["kind"] == "key" and e["path"] == target]
    head = [e for e in entries if e["kind"] == "header" and e["path"] == target]
    if exact:
        e = exact[0]
        lines[e["start"] : e["end"] + 1] = [f"{name} = {dc.toml_value(value)}{eol}"]
    elif head and isinstance(value, dict):
        h = head[0]
        stop = len(lines)
        for other in entries:
            if (
                other["kind"] == "header"
                and other["start"] > h["end"]
                and other["path"][: len(target)] != target
            ):
                stop = dd._above(lines, other["start"])
                break
        body = _body(value, eol) + ([eol] if stop < len(lines) else [])
        lines[h["end"] + 1 : stop] = body
    else:
        if any(e["path"][: len(target)] == target for e in entries):
            text = dd.edit_text(text, [target])
            lines = _lines(text)
            entries = dd._entries(lines)
        section = any(
            e["kind"] == "header" and e["path"] == target[:-1] for e in entries
        )
        if isinstance(value, dict) and not (inline and section):
            header = ".".join(dc.toml_key(p) for p in target)
            _append(lines, [f"[{header}]{eol}", *_body(value, eol)], eol)
        else:
            _insert(
                lines, entries, target, f"{name} = {dc.toml_value(value)}{eol}", eol
            )
    return "".join(lines)


def _show(found: bool, value: Any) -> str:
    if value is None:
        return "none" if found else "default none"
    text = dc.toml_value(value)
    return text if found else f"default {text}"


def set_key(
    key: str,
    raw: str,
    path: Path,
    manifest: dcc.Manifest,
    manifest_path: Path,
    dry_run: bool = False,
) -> str:
    """Set ``key`` in the file at ``path``; the one line to print."""
    entry = rate_entry(key, manifest)
    value = parse_value(raw)
    if entry:
        row, model = entry
        target = (*row.key.split("."), model)
        check_entry(key, value)
    else:
        row = resolve(key, manifest)
        target = tuple(key.split("."))
    # A symlinked file keeps its link; newlines are read and written as is.
    path = path.resolve()
    try:
        with path.open(encoding="utf-8", newline="") as handle:
            old_text = handle.read()
    except (OSError, UnicodeDecodeError) as err:
        raise SetError(f"cannot read {path}: {type(err).__name__}") from None
    old = _parse(old_text, str(path))
    was = _current(row, old)
    if entry:
        before = (was[1] or {}).get(model)
        was = (before is not None, before)
    try:
        new_text = edit_text(old_text, target, value, inline=bool(entry))
    except dd.DropError as err:
        raise SetError(str(err)) from None
    new = _parse(new_text, "the edited text")
    if new != _with(old, target, value):
        raise SetError("the edit would change more than the key; nothing written")
    try:
        dc.DevConfig(manifest=manifest_path, path=path)._validate(path, new)
    except dc.DevConfigError as err:
        raise SetError(str(err)) from None
    line = f"set {key}: {_show(*was)} -> {dc.toml_value(value)}"
    if dry_run:
        return f"would {line}"
    handle, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    try:
        with os.fdopen(handle, "w", encoding="utf-8", newline="") as out:
            out.write(new_text)
        os.chmod(tmp, 0o600)
        try:
            with path.open(encoding="utf-8", newline="") as again:
                unchanged = again.read() == old_text
        except (OSError, UnicodeDecodeError):
            unchanged = False
        if not unchanged:
            raise SetError(f"{path} changed while it was read; run it again")
        os.replace(tmp, path)
    except OSError as err:
        _unlink(tmp)
        raise SetError(f"cannot write {path}: {type(err).__name__}") from None
    except SetError:
        _unlink(tmp)
        raise
    return line


def _unlink(tmp: str) -> None:
    Path(tmp).unlink(missing_ok=True)


def run(args: argparse.Namespace, root: Path | None = None) -> int:
    """The ``set`` subcommand ``dev_config.py`` parsed."""
    root = root or dc.tool_root()
    try:
        manifest_path = getattr(args, "manifest", None) or root / dcc.MANIFEST
        manifest = dcc.load(manifest_path)
        path = args.file or dc.config_path()
        line = set_key(
            args.key, args.value, path, manifest, manifest_path, args.dry_run
        )
    except (dcc.ManifestError, dc.DevConfigError, SetError) as err:
        print(f"dev-config-set: {err}", file=sys.stderr)
        return 1
    print(line)
    return 0
