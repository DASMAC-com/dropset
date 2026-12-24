#!/usr/bin/env python3
"""Account for every entry of local agent state against the store manifest.

The manifest (``.claude/config/stores.manifest.json``) names every store a
session or tool keeps on local disk: the directories it sits in, the anchored
shape of its entries, its writer, its reader and its purge rule. This walk
lists what is actually there and reports each entry that matches **no** store,
with its path, size and age. It **deletes nothing**: an unknown entry is
either a new store that needs a manifest row and a purge rule, or a leak whose
writer needs fixing, and which it is is the operator's call. The startup pass
runs it each morning as its ``stores`` step, and each unknown entry is an
``operator`` item in the auditor's ask.

What it walks:

* **The checkout's agent directory**, untracked and ignored entries only
  (``git ls-files --others``, with and without ``--ignored``): a tracked file
  is code, not state. A directory the manifest names as a store's ``dirs`` is
  opened one level and each child matched; anything else is one entry. So a
  worktree is one entry, never walked (the base's worktrees hold gigabytes).
  A store marked ``base_only`` applies in the base checkout alone, and its
  directory is not opened in a worktree, where it is that session's own.
* **The project's share of the home stores**: the client's projects
  directories for this checkout and its worktrees (``<project>`` in a
  manifest dir). Home stores marked ``listed_only`` are named for the record and
  not walked: they are not partitioned by project.

Every pattern is matched whole (``re.fullmatch``) and must be written
anchored, ``^…$``; :func:`load` refuses one that is not, or one loose enough
to match a planted sentinel name, so a pattern can never quietly accept
anything.

Exit 0 when every entry is accounted for, 1 when any is unknown, 2 on an
unreadable or invalid manifest or a failed walk (git failing, or no projects
directory found for this checkout). Stdlib only; tests in
``tests/test_store_check.py``.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path

import prune_conversations

TOOLS = Path(__file__).resolve().parent
REPO = TOOLS.parent.parent
MANIFEST = REPO / ".claude" / "config" / "stores.manifest.json"
AGENT_DIR = ".claude"
PROJECT = "<project>"
# A name no honest pattern accepts; a pattern matching it is too loose.
SENTINEL = "zz-store-check-sentinel.unknown"
# A directory's size stops counting here, so one huge unknown tree cannot stall
# the walk; the size is then reported as a floor.
SIZE_FILE_CAP = 20_000
TIMEOUT_GIT = 60
SHOWN = 10


class ManifestError(Exception):
    pass


@dataclass(frozen=True)
class Store:
    name: str
    dirs: tuple[str, ...]
    entries: tuple[re.Pattern, ...]
    anywhere: bool = False
    base_only: bool = False
    listed_only: bool = False


def load(path: Path = MANIFEST) -> list[Store]:
    """The manifest's stores, each pattern checked anchored and tight."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise ManifestError(f"{path}: unreadable ({e})") from e
    stores = []
    for row in data.get("stores") or []:
        name = row.get("name") or "?"
        for key in ("writer", "reader", "purge"):
            if not row.get(key):
                raise ManifestError(f"store {name!r}: no {key}")
        patterns = []
        for text in row.get("entries") or []:
            if not (text.startswith("^") and text.endswith("$")):
                raise ManifestError(f"store {name!r}: pattern {text!r} not anchored")
            try:
                pattern = re.compile(text)
            except re.error as e:
                raise ManifestError(f"store {name!r}: pattern {text!r}: {e}") from e
            if pattern.fullmatch(SENTINEL):
                raise ManifestError(
                    f"store {name!r}: pattern {text!r} accepts anything"
                )
            patterns.append(pattern)
        if not patterns:
            raise ManifestError(f"store {name!r}: no entry pattern")
        stores.append(
            Store(
                name=name,
                dirs=tuple(row.get("dirs") or ()),
                entries=tuple(patterns),
                anywhere=bool(row.get("anywhere")),
                base_only=bool(row.get("base_only")),
                listed_only=bool(row.get("listed_only")),
            )
        )
    return stores


def slugify(path: Path) -> str:
    """The client's projects-directory name for a working directory (the
    scheme ``prune_conversations.slugify`` documents)."""
    return "".join("-" if c in "/." else c for c in str(path))


def is_base(root: Path) -> bool:
    """A worktree's ``.git`` is a file; the base checkout's a directory."""
    return (root / ".git").is_dir()


def applies(store: Store, base: bool) -> bool:
    return base or not store.base_only


def match(stores: list[Store], parent: str, name: str, base: bool) -> Store | None:
    """The store an entry ``name`` under directory ``parent`` belongs to."""
    for store in stores:
        if not applies(store, base) or store.listed_only:
            continue
        if not (store.anywhere or parent in store.dirs):
            continue
        if any(p.fullmatch(name) for p in store.entries):
            return store
    return None


def opened(stores: list[Store], rel: str, base: bool) -> bool:
    """Whether a directory is opened a level: some applicable store sits in
    it, and none that sits in it is held to the base when this is not."""
    sitting = [s for s in stores if rel in s.dirs]
    if not sitting:
        return False
    return base or not any(s.base_only for s in sitting)


def untracked(root: Path, run=subprocess.run) -> list[str]:
    """Untracked and ignored paths under the agent directory, relative to the
    root, a wholly untracked directory collapsed to one path."""
    out: set[str] = set()
    # Untracked-but-not-ignored, then ignored: two lists disjoint by path.
    for extra in (["--exclude-standard"], ["--ignored", "--exclude-standard"]):
        proc = run(
            [
                "git",
                "ls-files",
                "--others",
                "--directory",
                "-z",
                *extra,
                "--",
                AGENT_DIR,
            ],
            cwd=str(root),
            capture_output=True,
            text=True,
            timeout=TIMEOUT_GIT,
            check=False,
        )
        if proc.returncode != 0:
            raise RuntimeError(f"git ls-files failed: {proc.stderr.strip()[:200]}")
        out.update(p.rstrip("/") for p in proc.stdout.split("\0") if p)
    # An untracked directory collapsed by the first pass can hold an ignored
    # child the second lists on its own; keep only the outermost path.
    return sorted(
        p for p in out if not any(p.startswith(q + "/") for q in out if q != p)
    )


def size_of(path: Path) -> tuple[int, bool]:
    """Bytes under ``path`` and whether the count stopped at the cap."""
    try:
        if not path.is_dir() or path.is_symlink():
            return path.lstat().st_size, False
    except OSError:
        return 0, False
    total, files = 0, 0
    for here, _dirs, names in os.walk(path):
        for n in names:
            files += 1
            if files > SIZE_FILE_CAP:
                return total, True
            try:
                total += (Path(here) / n).lstat().st_size
            except OSError:
                # A file a live session removed mid-walk: it only lowers a
                # reported size, never a reason to fail the morning check.
                pass
    return total, False


def unknown_row(path: Path, shown: str, now: float) -> dict:
    size, capped = size_of(path)
    try:
        age = max(0.0, (now - path.lstat().st_mtime) / 86400)
    except OSError:
        age = 0.0
    return {"path": shown, "bytes": size, "capped": capped, "age_days": round(age, 1)}


def walk_checkout(
    root: Path, stores: list[Store], now: float, paths: list[str] | None = None
) -> tuple[int, list[dict]]:
    """``(known, unknown rows)`` over the checkout's untracked agent state."""
    base = is_base(root)
    known, unknown = 0, []
    entries: list[tuple[str, str]] = []
    for rel in paths if paths is not None else untracked(root):
        if opened(stores, rel, base) and (root / rel).is_dir():
            for child in sorted(os.listdir(root / rel)):
                entries.append((rel, child))
        else:
            parent, _, name = rel.rpartition("/")
            entries.append((parent, name))
    for parent, name in entries:
        if match(stores, parent, name, base):
            known += 1
        else:
            rel = f"{parent}/{name}" if parent else name
            unknown.append(unknown_row(root / rel, rel, now))
    return known, unknown


def project_dirs(projects: Path, root: Path) -> list[Path]:
    """This checkout's projects directories: its own, its worktrees'
    (``<slug>--claude-worktrees-<tag>``) and those of sessions started in a
    sub-directory (``<slug>-<sub>``). A sibling checkout whose path extends
    this one's (``dropset-old``) is read as a sub-directory too: over-read,
    never a miss.

    Finding none is an error, never an empty walk: an unreadable projects
    tree, or a slug that no longer matches the client's scheme, would
    otherwise read as a clean home half."""
    slug = slugify(root)
    under = slug + "-"
    try:
        names = sorted(os.listdir(projects))
    except OSError as e:
        raise RuntimeError(f"projects tree unreadable: {e}") from e
    found = [projects / n for n in names if n == slug or n.startswith(under)]
    if not found:
        raise RuntimeError(f"no projects directory named {slug} under {projects}")
    return found


def walk_home(
    projects: Path, root: Path, stores: list[Store], now: float
) -> tuple[int, list[dict]]:
    """``(known, unknown rows)`` over the project's share of the home stores."""
    homed = [s for s in stores if s.anywhere or any(PROJECT in d for d in s.dirs)]
    known, unknown = 0, []
    for project in project_dirs(projects, root):
        for name in sorted(os.listdir(project)):
            if any(any(p.fullmatch(name) for p in s.entries) for s in homed):
                known += 1
            else:
                shown = f"~/.claude/projects/{project.name}/{name}"
                unknown.append(unknown_row(project / name, shown, now))
    return known, unknown


def human(size: int, capped: bool = False) -> str:
    value = float(size)
    for unit in ("B", "K", "M", "G"):
        if value < 1024 or unit == "G":
            text = f"{value:.0f}{unit}" if unit == "B" else f"{value:.1f}{unit}"
            return f"≥{text}" if capped else text
        value /= 1024
    return str(size)


def entry_text(row: dict) -> str:
    return (
        f"{row['path']} ({human(row['bytes'], row['capped'])},"
        f" {row['age_days']:g} days old)"
    )


def check(root: Path, projects: Path | None, stores: list[Store], now: float) -> dict:
    known, unknown = walk_checkout(root, stores, now)
    home = ""
    if projects is not None:
        home_known, home_unknown = walk_home(projects, root, stores, now)
        known += home_known
        unknown += home_unknown
        home = f" ({home_known} under the home projects tree)"
    noun = "entry" if known == 1 else "entries"
    line = f"{known} {noun}{home} in {len(stores)} store(s)"
    line += f"; {len(unknown)} unknown" if unknown else "; every entry accounted for"
    return {"line": line, "known": known, "unknown": unknown}


def default_projects() -> Path:
    """The client's projects tree, resolved as the purge resolves it."""
    return prune_conversations.projects_root()


def run(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(
        prog="store_check.py",
        description="Report local agent state the store manifest does not name.",
    )
    parser.add_argument("--repo", type=Path, default=REPO, help="the checkout root")
    parser.add_argument("--manifest", type=Path, default=MANIFEST)
    parser.add_argument(
        "--projects", type=Path, default=None, help="the client's projects tree"
    )
    parser.add_argument("--no-home", action="store_true", help="walk the checkout only")
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--all", action="store_true", help="list every unknown entry")
    args = parser.parse_args(argv)
    try:
        stores = load(args.manifest)
    except ManifestError as e:
        print(f"stores: invalid manifest: {e}", file=sys.stderr)
        return 2
    try:
        projects = None if args.no_home else (args.projects or default_projects())
    except prune_conversations.PruneError as e:
        print(f"stores: walk failed: {e}", file=sys.stderr)
        return 2
    try:
        result = check(args.repo.resolve(), projects, stores, time.time())
    except (RuntimeError, OSError, subprocess.SubprocessError) as e:
        print(f"stores: walk failed: {e}", file=sys.stderr)
        return 2
    if args.json:
        print(json.dumps(result, indent=2))
    else:
        print(f"stores: {result['line']}")
        rows = sorted(result["unknown"], key=lambda r: -r["bytes"])
        for row in rows if args.all else rows[:SHOWN]:
            print(f"  unknown: {entry_text(row)}")
        if not args.all and len(rows) > SHOWN:
            print(f"  … {len(rows) - SHOWN} more (--all)")
    return 1 if result["unknown"] else 0


def main() -> int:
    return run(sys.argv[1:])


if __name__ == "__main__":
    sys.exit(main())
