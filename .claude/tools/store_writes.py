#!/usr/bin/env python3
"""Fail a tool that names a local agent-state path no store manifest entry covers.

Every store of local state is a row in ``.claude/config/stores.manifest.json``
(read by ``store_check.py``, the startup pass's accounting walk). A tool that
starts writing a new file under the agent directory without adding its row
would surface there only as an unknown entry, a morning later. This lint
catches it at commit time, **as far as path constants show it**.

It reads each tool's syntax tree and collects the agent-directory paths it can
resolve statically:

* a string literal starting ``.claude/`` (``".claude/scratch/close-log.jsonl"``);
* a ``/`` chain through a literal ``".claude"`` (or ``Path(".claude")``) and
  the operands after it that are string literals or module-level string
  constants (``base / ".claude" / STAMP_NAME``), up to the first it cannot
  resolve.

A path is covered when, walking it from the agent directory down, it reaches
a manifest store (an entry matching a store's pattern in that directory, or a
store's directory itself) before it leaves the tracked tree. A tracked path
(``.claude/tools/x.py``) is code, not state, and passes.

**What it cannot see**: a path built from a runtime value (a function
argument, an f-string, ``os.path.join`` over variables, a directory constant
joined far from its ``.claude`` root, such as a sub-directory name later
joined onto the substrate directory), and every write under the home
directory, whose stores the client owns. Nor can it tell which checkout a
tool runs in, so it takes ``.claude/scratch/`` as a worktree's own scratch
and passes any path under it; in the base checkout only per-session
directories and the close log belong there, which the morning walk checks.
Those are the morning walk's to catch. A line carrying ``store-writes: ok``
is exempt; for a chain spanning lines, the marker goes on its first line.

Scope is the caller's (pre-commit's ``files:``); naming the manifest itself
re-checks every tool, since an edit there can drop a row one relies on.
Stdlib only; tests in
``tests/test_store_writes.py``.
"""

from __future__ import annotations

import argparse
import ast
import subprocess
import sys
from pathlib import Path

import store_check

ESCAPE = "store-writes: ok"
ROOT = store_check.AGENT_DIR


def constants(tree: ast.Module) -> dict[str, str]:
    """Module-level ``NAME = "text"`` assignments."""
    out = {}
    for node in tree.body:
        if isinstance(node, ast.Assign) and isinstance(node.value, ast.Constant):
            if isinstance(node.value.value, str):
                for target in node.targets:
                    if isinstance(target, ast.Name):
                        out[target.id] = node.value.value
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            value = node.value
            if isinstance(value, ast.Constant) and isinstance(value.value, str):
                out[node.target.id] = value.value
    return out


def text_of(node: ast.AST, names: dict[str, str]) -> str | None:
    """A node's static string: a literal, a known constant, or ``Path("x")``."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.Name):
        return names.get(node.id)
    if (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id in {"Path", "PurePath"}
        and len(node.args) == 1
        and not node.keywords
    ):
        return text_of(node.args[0], names)
    return None


def operands(node: ast.BinOp) -> list[ast.AST]:
    """A left-nested ``a / b / c`` chain's operands, left to right."""
    if isinstance(node.left, ast.BinOp) and isinstance(node.left.op, ast.Div):
        return [*operands(node.left), node.right]
    return [node.left, node.right]


def parts(text: str) -> list[str]:
    return [p for p in text.split("/") if p and p != "."]


def plausible(text: str) -> bool:
    """A literal that reads as a path, not prose or a glob."""
    return not any(c in text for c in " *{}<>?\n")


def paths(source: str) -> list[tuple[int, list[str]]]:
    """``(line, components)`` per agent-directory path the source names."""
    tree = ast.parse(source)
    names = constants(tree)
    found: list[tuple[int, list[str]]] = []
    inner: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Div):
            if id(node) in inner:
                continue
            chain = operands(node)
            for sub in ast.walk(node):
                if sub is not node and isinstance(sub, ast.BinOp):
                    inner.add(id(sub))
            comps: list[str] | None = None
            for op in chain:
                text = text_of(op, names)
                if comps is None:
                    if text is not None and parts(text)[:1] == [ROOT]:
                        comps = parts(text)
                    continue
                if text is None or not plausible(text):
                    break
                comps.extend(parts(text))
            if comps and len(comps) > 1:
                found.append((node.lineno, comps))
        elif isinstance(node, ast.Constant) and isinstance(node.value, str):
            text = node.value
            if text.startswith(ROOT + "/") and plausible(text):
                comps = parts(text)
                if len(comps) > 1:
                    found.append((node.lineno, comps))
    return sorted({(line, tuple(c)) for line, c in found})


def tracked_tree(root: Path) -> set[str]:
    """Every tracked path under the agent directory and each of its parents."""
    proc = subprocess.run(
        ["git", "ls-files", "-z", "--", ROOT],
        cwd=str(root),
        capture_output=True,
        text=True,
        timeout=store_check.TIMEOUT_GIT,
        check=False,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"git ls-files failed: {proc.stderr.strip()[:200]}")
    out: set[str] = set()
    for path in proc.stdout.split("\0"):
        bits = parts(path)
        for k in range(1, len(bits) + 1):
            out.add("/".join(bits[:k]))
    return out


def covered(
    comps: list[str], stores: list[store_check.Store], tracked: set[str]
) -> bool:
    """Whether walking ``comps`` down from the agent directory reaches a store
    before it leaves the tracked tree. A store's directory covers the path
    naming that directory itself; a path below it must match an entry."""
    store_dirs = {d for s in stores for d in s.dirs}
    for k in range(2, len(comps) + 1):
        parent, name = "/".join(comps[: k - 1]), comps[k - 1]
        here = f"{parent}/{name}"
        if store_check.match(stores, parent, name, base=True):
            return True
        if here in store_dirs:
            if k == len(comps):
                return True
            continue
        if here not in tracked:
            return False
    return True


def run(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(
        prog="store_writes.py",
        description="Fail a tool naming local state no store manifest entry covers.",
    )
    parser.add_argument("--manifest", type=Path, default=store_check.MANIFEST)
    parser.add_argument("--repo", type=Path, default=store_check.REPO)
    parser.add_argument("paths", nargs="*")
    args = parser.parse_args(argv)
    try:
        stores = store_check.load(args.manifest)
    except store_check.ManifestError as e:
        print(f"store-writes: invalid manifest: {e}", file=sys.stderr)
        return 2
    try:
        tracked = tracked_tree(args.repo)
    except (RuntimeError, OSError, subprocess.SubprocessError) as e:
        print(f"store-writes: {e}", file=sys.stderr)
        return 2
    targets = list(args.paths)
    # A manifest edit can drop a row a tool relies on: re-check every tool.
    if any(Path(p).name == args.manifest.name for p in targets):
        tools = sorted((args.repo / ".claude" / "tools").glob("*.py"))
        targets = [str(p) for p in tools]
    failed = 0
    for name in targets:
        try:
            source = Path(name).read_text(encoding="utf-8")
            found = paths(source)
        except (OSError, UnicodeDecodeError, SyntaxError):
            continue
        lines = source.split("\n")
        for line, comps in found:
            if ESCAPE in lines[line - 1] or covered(list(comps), stores, tracked):
                continue
            failed += 1
            print(f"{name}:{line}: {'/'.join(comps)} is in no store manifest entry")
    if failed:
        print(
            f"store-writes: {failed} path(s) — add the store to "
            ".claude/config/stores.manifest.json (place, entry pattern, writer, "
            f"reader, purge rule), or mark a non-state path `{ESCAPE}`",
            file=sys.stderr,
        )
        return 1
    return 0


def main() -> int:
    return run(sys.argv[1:])


if __name__ == "__main__":
    sys.exit(main())
