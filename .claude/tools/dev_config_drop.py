"""Remove dead keys from the operator's dev config file.

A module with no command line of its own: ``dev_config.py drop <key>...``
loads it and calls :func:`run`, so the reader every hook imports stays small.

The file is kept by hand, comments included, so this is the only way an agent
removes a key from it, and it removes nothing else:

* a key that is, holds or sits under a live manifest row is refused; only a
  key the manifest does not hold, or a retired row's key, is deleted. A key
  that names a table drops the whole table;
* a key some on-disk worktree's manifest still reads is refused unless
  ``--force`` (the analyst never passes it);
* the key's lines go with the unbroken run of comment lines directly above it
  (no blank line between) and a comment on its own line; every other comment
  and the order of the file stay. A table header left with no key goes the
  same way, and a blank line the removal doubles is cut to one;
* the edit is proved before it is written: the new text is parsed and must
  equal the old parse minus exactly the named keys (and the tables that only
  they held), or nothing is written;
* the write is a temporary file then a rename, mode 600, with no backup.

Only key names are printed, never a value, and a TOML error is reduced to its
line number. Keys are dotted paths of plain names; a key whose name is not one
(a model id in a rate table) is never named by ``compare`` and is not
droppable here. An array of tables is refused. Standard library only. Tests
live in ``tests/test_dev_config_drop.py``.
"""

from __future__ import annotations

import argparse
import copy
import json
import os
import re
import sys
import tempfile
import tomllib
from pathlib import Path

import dev_config as dc
import dev_config_check as dcc

PLAIN_KEY = re.compile(r"[a-z_][a-z0-9_]*(?:\.[a-z_][a-z0-9_]*)*")
BARE = re.compile(r"[A-Za-z0-9_-]+")


class DropError(Exception):
    """A refusal; the file was not touched."""


def _scan_key(line: str, i: int) -> tuple[tuple[str, ...], int] | None:
    """The dotted key at ``line[i:]`` and the index after it, or None."""
    parts: list[str] = []
    while True:
        while i < len(line) and line[i] in " \t":
            i += 1
        if i >= len(line):
            return None
        if line[i] in "\"'":
            quote = line[i]
            j = i + 1
            while j < len(line) and line[j] != quote:
                j += 2 if quote == '"' and line[j] == "\\" else 1
            if j >= len(line):
                return None
            raw = line[i + 1 : j]
            try:
                parts.append(json.loads(f'"{raw}"') if quote == '"' else raw)
            except ValueError:
                return None
            i = j + 1
        else:
            match = BARE.match(line, i)
            if not match:
                return None
            parts.append(match.group())
            i = match.end()
        while i < len(line) and line[i] in " \t":
            i += 1
        if i < len(line) and line[i] == ".":
            i += 1
            continue
        return tuple(parts), i


def _value_end(lines: list[str], row: int, col: int) -> int:
    """The last line of the value starting at ``lines[row][col:]``."""
    depth = 0
    multi = ""
    while row < len(lines):
        text = lines[row]
        while col < len(text):
            if multi:
                if multi == '"""' and text[col] == "\\":
                    col += 2
                    continue
                if text.startswith(multi, col):
                    multi = ""
                    col += 3
                    continue
                col += 1
                continue
            if text.startswith('"""', col) or text.startswith("'''", col):
                multi = text[col : col + 3]
                col += 3
                continue
            char = text[col]
            if char in "\"'":
                col += 1
                while col < len(text) and text[col] != char:
                    col += 2 if char == '"' and text[col] == "\\" else 1
            elif char == "#":
                break
            elif char in "[{":
                depth += 1
            elif char in "]}":
                depth -= 1
            col += 1
        if depth <= 0 and not multi:
            return row
        row += 1
        col = 0
    return len(lines) - 1


def _entries(lines: list[str]) -> list[dict]:
    """Each table header and key of the file with its line span."""
    out: list[dict] = []
    table: tuple[str, ...] = ()
    i = 0
    while i < len(lines):
        text = lines[i]
        stripped = text.strip()
        if not stripped or stripped.startswith("#"):
            i += 1
            continue
        if stripped.startswith("[["):
            raise DropError(f"line {i + 1}: an array of tables is not supported")
        if stripped.startswith("["):
            found = _scan_key(text, text.index("[") + 1)
            if found is None:
                raise DropError(f"line {i + 1}: a table header is unreadable")
            table = found[0]
            out.append({"kind": "header", "path": table, "start": i, "end": i})
            i += 1
            continue
        found = _scan_key(text, 0)
        if found is None or found[1] >= len(text) or text[found[1]] != "=":
            raise DropError(f"line {i + 1}: a key is unreadable")
        end = _value_end(lines, i, found[1] + 1)
        out.append({"kind": "key", "path": table + found[0], "start": i, "end": end})
        i = end + 1
    return out


def _above(lines: list[str], start: int) -> int:
    """``start`` moved up over the comment run directly above it."""
    while start > 0 and lines[start - 1].lstrip().startswith("#"):
        start -= 1
    return start


def _within(path: tuple[str, ...], targets: list[tuple[str, ...]]) -> bool:
    return any(path[: len(t)] == t for t in targets)


def _removed_lines(lines: list[str], targets: list[tuple[str, ...]]) -> set[int]:
    entries = _entries(lines)
    gone: set[int] = set()
    headers = [e for e in entries if e["kind"] == "header"]
    for n, head in enumerate(headers):
        if _within(head["path"], targets):
            nxt = headers[n + 1] if n + 1 < len(headers) else None
            stop = _above(lines, nxt["start"]) if nxt else len(lines)
            gone.update(range(_above(lines, head["start"]), stop))
    for entry in entries:
        if entry["kind"] == "key" and _within(entry["path"], targets):
            gone.update(range(_above(lines, entry["start"]), entry["end"] + 1))
    # A header the removal left with no key (and no child table) goes too;
    # repeated until none changes, since a child's removal can empty its parent.
    changed = True
    while changed:
        changed = False
        for n, head in enumerate(headers):
            if head["start"] in gone:
                continue
            nxt = headers[n + 1]["start"] if n + 1 < len(headers) else len(lines)
            body = [
                e
                for e in entries
                if e["kind"] == "key" and head["start"] < e["start"] < nxt
            ]
            below = [
                e
                for e in entries
                if e is not head
                and e["start"] in gone
                and e["path"][: len(head["path"])] == head["path"]
            ]
            # A keyless header goes only when the removal emptied what it held.
            if (body and any(e["start"] not in gone for e in body)) or not (
                body or below
            ):
                continue
            if any(
                h["start"] not in gone
                and h["path"][: len(head["path"])] == head["path"]
                and h is not head
                for h in headers
            ):
                continue
            gone.update(range(_above(lines, head["start"]), head["end"] + 1))
            changed = True
    return gone


def edit_text(text: str, targets: list[tuple[str, ...]]) -> str:
    """``text`` without ``targets`` and what is tied to them (unproved)."""
    # Split on "\n" alone: a comment may hold other line separators.
    lines = re.findall(r"[^\n]*\n|[^\n]+", text)
    gone = _removed_lines(lines, targets)
    out: list[str] = []
    junctions: set[int] = set()
    for n, line in enumerate(lines):
        if n in gone:
            if n == 0 or (n - 1) not in gone:
                junctions.add(len(out))
        else:
            out.append(line)
    for at in sorted(junctions, reverse=True):
        if at == 0:
            if out and not out[0].strip():
                del out[0]
        elif at >= len(out):
            if not out[-1].strip():
                del out[-1]
        elif not out[at - 1].strip() and not out[at].strip():
            del out[at]
    if out and not out[-1].endswith("\n"):
        out[-1] += "\n"
    return "".join(out)


def _without(data: dict, targets: list[tuple[str, ...]]) -> dict:
    """``data`` minus the targets, and any table that only they held."""
    out = copy.deepcopy(data)
    for path in targets:
        chain = [out]
        for part in path[:-1]:
            chain.append(chain[-1][part])
        del chain[-1][path[-1]]
        for depth in range(len(path) - 1, 0, -1):
            if chain[depth]:
                break
            del chain[depth - 1][path[depth - 1]]
    return out


def _parse(text: str, what: str) -> dict:
    try:
        return tomllib.loads(text)
    except tomllib.TOMLDecodeError as err:
        line = getattr(err, "lineno", None)
        raise DropError(
            f"{what} is malformed TOML at {f'line {line}' if line else 'an unknown line'}"
        ) from None


def refusals(
    keys: list[str],
    data: dict,
    manifest: dcc.Manifest,
    worktrees: Path,
    force: bool,
) -> list[str]:
    """Why each key may not be dropped; empty when all may."""
    live = set(manifest.rows) - manifest.retired_rows
    found = [k for k in keys if PLAIN_KEY.fullmatch(k)]
    held = dcc.worktree_readers(found, worktrees) if not force else {}
    out = []
    for key in keys:
        if not PLAIN_KEY.fullmatch(key):
            out.append(f"{key}: not a dotted path of plain names")
            continue
        try:
            present, _ = dc._lookup(data, key)
        except dc.DevConfigError:
            present = False
        if not present:
            out.append(f"{key}: not set in the file")
        elif any(
            r == key or r.startswith(key + ".") or key.startswith(r + ".") for r in live
        ):
            out.append(f"{key}: a live manifest row, never dropped")
        elif held.get(key):
            out.append(f"{key}: still read by {', '.join(held[key])}")
    return out


def drop(
    keys: list[str],
    path: Path,
    manifest: dcc.Manifest,
    worktrees: Path,
    force: bool = False,
) -> list[str]:
    """Remove ``keys`` from the file at ``path``; the keys dropped."""
    keys = list(dict.fromkeys(keys))
    # A symlinked file keeps its link; newlines are read and written as is.
    path = path.resolve()
    try:
        with path.open(encoding="utf-8", newline="") as handle:
            old_text = handle.read()
    except (OSError, UnicodeDecodeError) as err:
        raise DropError(f"cannot read {path}: {type(err).__name__}") from None
    old = _parse(old_text, str(path))
    problems = refusals(keys, old, manifest, worktrees, force)
    if problems:
        raise DropError("; ".join(problems))
    named = [tuple(k.split(".")) for k in keys]
    # A key inside another named key goes with it.
    targets = [t for t in named if not any(o != t and t[: len(o)] == o for o in named)]
    new_text = edit_text(old_text, targets)
    if _parse(new_text, "the edited text") != _without(old, targets):
        raise DropError(
            "the edit would change more than the named keys; nothing written"
        )
    handle, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    try:
        with os.fdopen(handle, "w", encoding="utf-8", newline="") as out:
            out.write(new_text)
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    except OSError as err:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise DropError(f"cannot write {path}: {type(err).__name__}") from None
    return keys


def run(args: argparse.Namespace, root: Path | None = None) -> int:
    """The ``drop`` subcommand ``dev_config.py`` parsed."""
    root = root or dc.tool_root()
    try:
        manifest = dcc.load(getattr(args, "manifest", None) or root / dcc.MANIFEST)
        path = args.file or dc.config_path()
        worktrees = args.worktrees or dcc.default_worktrees()
        dropped = drop(args.keys, path, manifest, worktrees, args.force)
    except (dcc.ManifestError, dc.DevConfigError, DropError) as err:
        print(f"dev-config-drop: {err}", file=sys.stderr)
        return 1
    print(f"dev-config-drop: dropped {', '.join(dropped)}")
    return 0
