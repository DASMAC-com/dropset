#!/usr/bin/env python3
"""Resolve a branch's files to the CI-mirror manifest's reach classes.

The merge gate (``verify_head.py --full``) runs a manifest target only when a
class it is tagged with is reached (``cfg/ci-mirror.json`` → ``reach``), so a
docs-only branch builds no Rust and a Rust-only branch runs no tools tests (a
reached target can still be skipped as remembered: ``gate_memory.py``):

======== ============================================================
Class    Reached by
======== ============================================================
rust     the affected set ``cargo_scope.test_seeds`` computes (Rust
         source, its data inputs, the program build's inputs, and a
         fixture some Rust file reads)
program  a path the test workflow's ``code`` filter passes (one its
         excludes miss: ``review_diff.touches_ci_code``), as CI gates
         those jobs
frontend :data:`FRONTEND_PATHS`
tools    :data:`TOOLS_PATHS`
always   every branch
======== ============================================================

Two rules keep a gap from ever skipping a check:

* **A path no class claims reaches every class** (:func:`claims` is empty).
  :data:`ALWAYS_PATHS` is the claim that a path needs only the file-level
  hooks, so a docs path is claimed rather than unclaimed.
* **A change to the gate's own inputs or the Makefile reaches every class**
  (:data:`EVERY_CLASS_PATHS`), as does an empty file list: HEAD on its base is
  the tree a ``merge_group`` run checks in full.

The accepted trade (``docs/ci/local-versus-ci.md`` → "The merge gate's reach classes"): the
merge queue still runs everything (the remote decks build excepted), so a
wrong skip costs one dequeue.

Standard library only; not a Cargo workspace member (``CLAUDE.md`` → "Skill
tooling"). Tests: ``tests/test_ci_reach.py``, via ``make tools-tests``.
"""

from __future__ import annotations

import subprocess

import cargo_scope
import ci_mirror
import review_diff

#: The frontend type checks' and the decks build's sources, defined beside
#: the tools reach so :func:`review_diff.reaches_tools_tests` can read them.
FRONTEND_PATHS = review_diff.FRONTEND_PATHS

#: The frontend manifest's pnpm pin, which the remote ``tools`` class claims
#: too (``ci_mirror_check.REMOTE_CLASSES``); defined beside the tools reach.
FRONTEND_PIN_FILES = review_diff.FRONTEND_PIN_FILES

#: What ``make tools-tests`` is run for: ``review_diff.TOOLS_TESTS_REACH``,
#: the one tuple the review's target list reads too, so the gate and the
#: review never disagree on the tools tests. It holds CI's remote ``tools``
#: class whole, every doc and markdown file included. A claimed path no
#: remote class claims (``infra/aws/``, ``.dockerignore``) claims ``tools``
#: too (:func:`claims`), as CI's ``unclaimed`` filter runs it there.
TOOLS_PATHS = review_diff.TOOLS_TESTS_REACH

#: Paths that need only the file-level lint hooks: prose, the dictionary and
#: the CloudFormation templates (``cfn-lint`` is file-level).
ALWAYS_PATHS = (
    "docs/**",
    "**/*.md",
    "**/*.mdx",
    "cfg/dictionary.txt",
    "infra/aws/**",
)

#: The gate's own inputs, and the Makefile every target's recipe lives in
#: (with the program and node recipes it includes): a change to any of them
#: reaches everything. The included ``.claude/make/agent.mk`` is not here: it
#: holds only tools targets (``agent_mk_check.py`` holds it to that), so it
#: claims the tools class through ``.claude/**``.
EVERY_CLASS_PATHS = (
    "cfg/ci-mirror.json",
    ".claude/tools/ci_mirror.py",
    ".claude/tools/ci_reach.py",
    ".claude/tools/verify_head.py",
    ".claude/tools/gate_memory.py",
    ".claude/tools/cargo_scope.py",
    "Makefile",
    "programs/dropset/program.mk",
    "node/node.mk",
)
ALL = frozenset(ci_mirror.CLASSES)


def claims(path: str) -> frozenset[str]:
    """The classes one path claims, ``always`` included when any is; empty
    when no class claims it (the caller reads that as every class)."""
    if review_diff.matches_any(path, EVERY_CLASS_PATHS):
        return ALL
    found = set()
    if review_diff.rust_is_reachable([path]) or any(
        review_diff.matches_any(path, inputs)
        for inputs in cargo_scope.ARTIFACT_INPUTS.values()
    ):
        found.add("rust")
    if review_diff.touches_ci_code([path]):
        found.add("program")
    if review_diff.matches_any(path, FRONTEND_PATHS):
        found.add("frontend")
    if review_diff.matches_any(path, TOOLS_PATHS):
        found.add("tools")
    if found or review_diff.matches_any(path, ALWAYS_PATHS):
        found.add("always")
    # The review's own rule: a tools-reach path, or a claimed one no remote
    # class takes (`infra/aws/`, `.dockerignore`, `Anchor.toml`), which CI's
    # `unclaimed` filter runs the tools tests for. An unclaimed path stays
    # empty, so it still reaches every class.
    if found and review_diff.reaches_tools_tests(path):
        found.add("tools")
    return frozenset(found)


def reached(files: list[str] | None, root: str | None = None) -> frozenset[str]:
    """The classes ``files`` reach. ``None`` (git could not say) and an empty
    list reach every class; so does any path no class claims. ``root`` lets
    ``rust`` also count a fixture some Rust file reads, via
    ``cargo_scope.test_seeds``; ``None`` skips that tree read (tests)."""
    if not files:
        return ALL
    out: set[str] = {"always"}
    for path in files:
        got = claims(path)
        if not got:
            return ALL
        out |= got
    if "rust" not in out and root is not None:
        try:
            seeds = cargo_scope.test_seeds(files, root)
        except (OSError, ValueError, subprocess.SubprocessError):
            seeds = None  # the tree read failed: run the Rust checks
        if seeds != []:
            out.add("rust")
    return frozenset(out)


def unreached_targets(rows: list[ci_mirror.Row], classes: frozenset[str]) -> list[str]:
    """The local targets none of whose classes is in ``classes``, in
    manifest order."""
    return [
        t
        for t in ci_mirror.local_targets(rows)
        if not ci_mirror.target_classes(rows, t) & classes
    ]


def skipped_hooks(hooks: dict[str, str], classes: frozenset[str]) -> list[str]:
    """The reach-gated lint hooks whose class is not in ``classes``."""
    return sorted(h for h, cls in hooks.items() if cls not in classes)
