#!/usr/bin/env python3
"""Remember the merge gate's local passes across a head move.

A session's branch moves after a gate run: a rebase onto main, one more
commit. ``verify_head.py --full`` used to start again from its first target
and re-run everything, though most files were the same bytes as a minute
before. This module lets the gate skip a target whose **inputs** are
byte-for-byte what they were when it last passed locally.

**A target's inputs** are the tracked (and untracked-not-ignored) files whose
reach classes (``ci_reach.claims``) meet the target's classes in the CI-mirror
manifest (``cfg/ci-mirror.json``), plus three kinds that keep a gap from ever
skipping a check:

* a path **no class claims** belongs to every target, the reach rule;
* a path that claims **every** class (``ci_reach.EVERY_CLASS_PATHS``: the
  Makefile, the reach and mirror tools) belongs to every target;
* a **Rust test fixture** (``review_diff.rust_test_fixtures``) belongs to
  every target tagged ``rust`` or ``program``, since both run cargo tests.

A target tagged ``always`` (``lint``) therefore takes the whole tree. Each
target's key is the content fingerprint of its inputs
(``tree_fingerprint.compute_sets``, the same framing as ``compute``) together
with the argv it runs, so a ``lint`` with another pre-commit ``SKIP`` set is a
different key. The record keeps one pass per target, the latest, so runs
alternating between two keys (a ``--force`` run's ``lint`` has no ``SKIP``)
re-run that target each time: a wasted run, never a wrong skip.

**The record** is ``gate-memory.json`` in this worktree's git-ignored scratch
directory (``scratch_path.scratch_dir``), never read from another worktree. It
holds an **epoch**, the fingerprint of :data:`EPOCH_PATHS` (the manifest, the
gate's tools, the toolchain pin and the lock files); a different epoch drops
every pass at once. Only a **local** pass is recorded, and only when the
target's key is unchanged after the race (a hook that rewrote a file voids
it); a local red forgets the target, and so does a remembered target whose
inputs moved during the race (the gate then reads ``HEAD-MOVED``, not
``GREEN``). A pass on a dirty tree names HEAD as its commit, though only the
content key decides a match. A CI green is never recorded, and a
remembered pass never settles a remote check: only CI marks a required
context.

The failure path: a target whose result depends on a file outside its input
set is remembered wrongly. The merge queue runs everything but its queue
classes, so the bound is one dequeue (for ``test-postgres``, a red push to
main).

Standard library only; not a Cargo workspace member (``CLAUDE.md`` → "Skill
tooling"). Tests: ``tests/test_gate_memory.py``, via ``make tools-tests``.
"""

from __future__ import annotations

import hashlib
import json
import os
from dataclasses import dataclass, field
from pathlib import Path

import cargo_scope
import ci_mirror
import ci_reach
import review_diff
import scratch_path
import tree_fingerprint

#: The record's file name in the worktree's scratch directory.
RECORD_NAME = "gate-memory.json"

#: A change to any of these drops the whole record: what the gate runs and how
#: (the manifest, the gate's own tools), and what every build resolves against
#: (the toolchain pin, the lock files).
EPOCH_PATHS = (
    "cfg/ci-mirror.json",
    ".claude/tools/verify_head.py",
    ".claude/tools/gate_memory.py",
    ".claude/tools/tree_fingerprint.py",
    "rust-toolchain.toml",
    "Cargo.lock",
    "**/Cargo.lock",
    "pnpm-lock.yaml",
)

#: The classes whose targets run cargo tests, so a Rust test fixture is theirs.
CARGO_CLASSES = frozenset({"rust", "program"})


def _is_fixture(path: str, fixtures: frozenset[str]) -> bool:
    return path in fixtures or any(path.startswith(k + "/") for k in fixtures)


def input_sets(
    rows: list[ci_mirror.Row],
    targets: list[str],
    paths: list[str],
    fixtures: frozenset[str] = frozenset(),
) -> dict[str, list[str]]:
    """Each target's input paths, in ``paths`` order (see the module doc)."""
    claimed = {p: ci_reach.claims(p) for p in paths}
    out: dict[str, list[str]] = {}
    for target in targets:
        classes = ci_mirror.target_classes(rows, target)
        cargo = bool(classes & CARGO_CLASSES)
        out[target] = [
            p
            for p in paths
            if not claimed[p]
            or claimed[p] & classes
            or (cargo and _is_fixture(p, fixtures))
        ]
    return out


def target_key(inputs: str, cmd: list[str]) -> str:
    """One target's key: its inputs' fingerprint and the argv it runs."""
    return hashlib.sha256(f"{inputs}\0{json.dumps(cmd)}".encode()).hexdigest()


def epoch_of(paths: list[str], root: str) -> str:
    """The fingerprint of the tracked :data:`EPOCH_PATHS`."""
    held = [p for p in paths if review_diff.matches_any(p, EPOCH_PATHS)]
    return tree_fingerprint.compute_sets({"": held}, root)[""]


def tree_keys(
    rows: list[ci_mirror.Row],
    stages: tuple[tuple[str, list[str]], ...],
    root: str,
) -> tuple[str, dict[str, str]]:
    """The tree's epoch and each stage's key, from one walk of the tree."""
    paths = tree_fingerprint.tracked_paths()
    # The scan reads every Rust file the input sets hold, an untracked one
    # included (a new test's fixture is an input too), less any deleted from
    # disk, which `tracked_rust_files` drops and the scan could not read.
    rust = cargo_scope.tracked_rust_files(root) | {
        p for p in paths if p.endswith(".rs") and os.path.isfile(os.path.join(root, p))
    }
    readers = review_diff.rust_test_fixtures(sorted(rust), Path(root))
    sets = input_sets(rows, [t for t, _ in stages], paths, frozenset(readers))
    digests = tree_fingerprint.compute_sets(sets, root)
    keys = {t: target_key(digests[t], cmd) for t, cmd in stages}
    return epoch_of(paths, root), keys


@dataclass
class Memory:
    """The loaded record: its epoch and each remembered pass."""

    path: Path
    epoch: str
    passes: dict[str, dict] = field(default_factory=dict)
    forgot: bool = False  # passes were held under another epoch, and dropped


def load(path: Path, epoch: str) -> Memory:
    """The record at ``path`` under ``epoch``; a missing or corrupt record is
    empty, and one under another epoch is dropped whole."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return Memory(path, epoch)
    if not isinstance(data, dict) or not isinstance(data.get("passes"), dict):
        return Memory(path, epoch)
    if data.get("epoch") != epoch:
        return Memory(path, epoch, forgot=bool(data["passes"]))
    passes = {
        t: e
        for t, e in data["passes"].items()
        if isinstance(e, dict) and isinstance(e.get("key"), str)
    }
    return Memory(path, epoch, passes)


def remembered(memory: Memory, keys: dict[str, str]) -> dict[str, str]:
    """Each target whose key matches its recorded pass, to that pass's SHA."""
    return {
        t: str(memory.passes[t].get("sha", ""))
        for t, key in keys.items()
        if t in memory.passes and memory.passes[t]["key"] == key
    }


def update(
    memory: Memory,
    before: dict[str, str],
    after: dict[str, str],
    results: dict[str, bool],
    sha: str,
) -> list[str]:
    """Record each local green whose key held across the race, forget each
    local red; returns the targets recorded."""
    recorded = []
    for target, green in results.items():
        if not green:
            memory.passes.pop(target, None)
        elif target in before and before[target] == after.get(target):
            memory.passes[target] = {"key": before[target], "sha": sha}
            recorded.append(target)
    return recorded


def save(memory: Memory) -> None:
    """Write the record owner-only, through a temporary file renamed into
    place so a concurrent reader never loads a half-written one. Best-effort,
    like the scratch it lives in: a failed write costs a re-run next time."""
    tmp = memory.path.with_name(f"{memory.path.name}.{os.getpid()}.tmp")
    try:
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(
                {"epoch": memory.epoch, "passes": memory.passes},
                handle,
                indent=2,
                sort_keys=True,
            )
            handle.write("\n")
        os.replace(tmp, memory.path)
    except OSError:
        tmp.unlink(missing_ok=True)


def record_path() -> Path:
    """This worktree's record, its scratch directory created if absent."""
    return scratch_path.scratch_dir() / RECORD_NAME
