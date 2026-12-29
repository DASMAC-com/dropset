#!/usr/bin/env python3
"""Triage what a rebase actually pulled in, and whether it can stale anything.

When ``main`` moves under a long-running review, ``review-pr`` rebases and then
has to decide whether its expensive gates — the regeneration checks and the full
local test suite — need re-running against the new base. That decision is pure
path arithmetic, and it was hand-rolled per rebase: fetch the base, ``log`` the
new commits, ``diff --name-only`` in both directions, then intersect the two
file sets by eye. One session ran that identical sequence **three times** as
``main`` moved 15 commits, and re-ran the whole suite (lint + IDL + SDK clients
+ conformance vectors + both Rust targets + SDK node tests) each time — runs 2
and 3 provably redundant, because each rebase delta was TS-only and touched no
input to any generated artifact. The session reasoned that out explicitly and
re-ran anyway.

So this reports the three facts that decision needs:

* **What the base gained** — the commits and the files they touched.
* **What this branch owns** — the files its own commits touch, i.e. since the
  merge base, not since some fixed point.
* **Where those two overlap** — the only files where the base's movement can
  interact with this branch's work, semantically or textually.

Plus the two predicates that say whether a gate can be skipped, delegated to
``review_diff`` so the exclude lists have one owner:

* ``runs_artifact_gates`` — did the base delta touch a **generation input**
  (``programs/**``, ``sdk/idl/**``, ``sdk/codama/**``, ``sdk/math-core/**``,
  ``sdk/interface/**``, less ``programs/*/tests/**``, which the IDL build
  never reads)? If not, no committed artifact can have gone stale.
* ``runs_rust_suites`` — did it touch anything outside CI's code filter?

And a ``rerun`` block that turns those facts into the per-gate verdicts the
caller used to derive by hand from the file lists — re-lint, rebuild the
program, reinstall frontend dependencies, re-run the artifact gates, re-check
a capped skill file's size on the merged tree, and whether a rebase-only re-run
may enqueue before re-verifying — each a ``run`` boolean with its ``reason``.

Usage::

    # Preferred: one call, BEFORE the rebase. The tool captures the merge-base,
    # fetches, and triages; the caller then rebases.
    python3 .claude/tools/rebase_overlap.py --base main
    git rebase origin/main

    # Or one call that also rebases: triage, predict conflicts, probe the
    # signer, then `git rebase [--no-gpg-sign] origin/<base>`, into the stop on
    # a predicted conflict (`rebase_onto` names the held and stopped shapes).
    python3 .claude/tools/rebase_overlap.py --base main --rebase

    # The same, then (on the base, every overlap merge complete) the review
    # fingerprint re-captured and `verify_head.py` run: exit 6 when either is
    # not green. Long-running, so a caller backgrounds it.
    python3 .claude/tools/rebase_overlap.py --base main --rebase --verify

    # `--gate-out PATH` (with `--verify`) has that verify write review-pr step
    # 4's gate file, so the opening rebase starts the first lint gate itself.
    # `verify_head.py` is skipped, said in the summary, when the rerun verdict
    # lets an enqueue go unverified and the capture's fingerprint equals the
    # gate file's (`--gate-out`'s path, else `<scratch>/gate.json`).

    # A landed rebase (`--audit`'s included), verified green under `--verify`,
    # is then pushed with `commit_push.push`'s lease, since the merge gate
    # refuses an unpushed head; exit 7 when the push fails. `--no-push` skips
    # it; a red verify never pushes.

    # After resolving a stopped rebase and `git rebase --continue`: the merge
    # audit of each overlap file, the `next` a stop names (`--verify` too,
    # whose capture then fetches <base>). `--to` is the SHA the rebase landed
    # on, so a later fetch cannot move the audited tip.
    python3 .claude/tools/rebase_overlap.py --from <prev> --to <onto-sha> \\
        --audit <orig> --verify-base <base>

    # A resolution that drops a side's line on purpose: re-run that audit with
    # `--acknowledge '<line>'` (repeatable, `merge_completeness`'s own flag).
    # Each acknowledged line is named on the summary line.

    # `review-pr` step 1 and 2 in one: the PR's state (`--pr`, a `pr` block and
    # a `pr:` segment; a PR on another base refuses before the fetch), then
    # the triaged rebase. A clean rebase audits each overlap file's merge with
    # `merge_completeness`; a line lost there exits 5 (`EXIT_INCOMPLETE`).
    python3 .claude/tools/rebase_overlap.py --base main --pr --rebase

    # Explicit range, when the merge-base was captured by hand:
    python3 .claude/tools/rebase_overlap.py --from <prev> --to origin/main

``--base`` works before the rebase because nothing it measures depends on it:
the base delta is ``<merge-base>..origin/<base>`` either way, and the branch's
own files are ``<merge-base>..HEAD`` before the rebase and
``origin/<base>..HEAD`` after — the same commits, replayed.

Output is a summary by default — counts, ``overlap``, the predicates and the
``rerun`` block. The full ``base_files`` / ``branch_files`` / commit lists sit
behind ``--full``: they ran to 80-odd mostly-generated paths per call, were
replayed on every later turn, and were never read past ``overlap``.

**Pass the merge-base, not** ``git rev-parse origin/main``. ``origin/main`` is a
*shared* ref — worktrees have one ``.git``, so a sibling session's fetch can
advance it long before this runs. Reading it "before the fetch" can therefore
capture a tip this branch was never based on, and the comparison then reports a
0-commit delta for a base that demonstrably moved: a false all-clear, in exactly
the place a false all-clear licenses skipping a gate. (This is not hypothetical
— it happened on the tool's first real invocation.) The merge-base is what the
branch actually sits on, whoever fetched what.

``--from`` is required and deliberately so: once the rebase lands, the old
merge-base is no longer derivable from the branch, and guessing it (``ORIG_HEAD``
is the pre-rebase *branch* head, not the old base) would silently compare the
wrong range. ``--to`` defaults to ``origin/main``; ``--branch`` defaults to
``HEAD``.

**And ``--from`` must be an ancestor of ``--to``, which is checked.** The
warning above covers passing a base tip that *moved*; the opposite slip is
passing the **branch tip**, which makes the range a symmetric tree diff instead
of the base's movement. The branch's own new files then land in ``base_files``
and therefore in ``overlap`` — 42 "overlapping" files in one real session,
including ones only that branch had ever created, which momentarily read as the
branch having already merged. Both slips produce a *plausible* report, which is
why neither can be left to the reader to notice: this one is refused outright,
with the correct merge-base named in the error.

Prints JSON on stdout and a one-line human summary on stderr. Read-only apart
from ``--base``'s ``git fetch`` and ``--rebase``'s rebase: otherwise it runs
only ``git merge-base``, ``git log``, ``git diff --name-only`` and (under
``--rebase``) ``git merge-tree`` and ``git show``, plus ``--pr``'s
``gh pr view --json``, and writes nothing; ``--verify`` adds the gate-only
capture (a private diff that dies with the call) and ``verify_head.py``, and a
landed rebase adds its push.

Standard library only. A Python skill-tool under ``.claude/tools/`` —
deliberately **not** a Cargo workspace member (see ``CLAUDE.md`` → "Skill
tooling"). Tests live in ``tests/test_rebase_overlap.py``, run via
``make tools-tests``.
"""

from __future__ import annotations

import argparse
import functools
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Callable

import dev_config
import merge_completeness
import scratch_path
from review_diff import (
    ReviewDiffError,
    _git,
    changed_files,
    touches_ci_code,
    touches_generation_input,
)
from review_diff import gate as review_gate
from signing_probe import probe as signing_probe
from skill_size import (
    CONVENTIONS_DIR,
    PROJECT_FILE,
    SHARED_DIR,
    SKILLS_DIR,
)

# `--rebase`'s exit codes beside 0 (rebased with every overlap merge complete,
# or already up to date), 1 (a git or probe failure) and 5 below: the rebase
# was withheld on a predicted WASM-binary conflict, or it ran and stopped on a
# conflict — the worktree is mid-rebase.
EXIT_HELD = 3
EXIT_STOPPED = 4
# The rebase ran clean (or `--audit`'s resolved one), but a line one side
# added is missing from an overlap file (`completeness`): read the merge
# before trusting it.
EXIT_INCOMPLETE = 5
# `--verify`: the branch sits on the base, but the re-capture is not ready or
# the HEAD verify is not green. The rebase is kept.
EXIT_UNVERIFIED = 6
# The rebase landed (and, with `--verify`, verified green) but its push
# failed: the merge gate refuses an unpushed head, so push before gating.
EXIT_UNPUSHED = 7

# The HEAD verify `--verify` runs after a landed rebase.
VERIFY_TOOL = Path(__file__).resolve().parent / "verify_head.py"

# Missing lines `completeness` lists per file, at most.
COMPLETENESS_SHOWN = 5

# The `gh pr view` fields `--pr` prints: what `review-pr` step 1 reads.
PR_FIELDS = "number,title,state,isDraft,baseRefName,headRefName,mergeable"


# A base change to any of these changes WHICH checks run or what they accept —
# a word dropped from the dictionary fails cspell on a file the delta never
# touched — so lint re-runs whatever the overlap.
LINT_CONFIG = frozenset(
    {
        "cfg/pre-commit-lint.yml",
        ".pre-commit-config.yaml",
        "cfg/dictionary.txt",
    }
)

# The committed optimized WASM binary: every interface-crate change rebuilds
# it, so on a hot SDK surface it overlaps on every base move.
WASM_BINARY = "sdk/ts/src/wasm/dropset_interface_bg.wasm"


def is_capped(path: str) -> bool:
    """A file the ``skill-size`` hook caps: ``CLAUDE.md``, a skill's entry
    file ``.claude/skills/<name>/SKILL.md``, or a bounded file — markdown
    under ``docs/conventions/``, ``.claude/shared/`` or a skill directory.
    A cold file reads as capped too: re-running the hook costs less
    than reading its marker here.

    Two edits that each fit the cap can merge to a result that does not, so an
    overlap here is checked on the merged tree before the enqueue ("Capped
    file over the cap after a rebase").
    """
    if path == PROJECT_FILE:
        return True
    head, _, name = path.rpartition("/")
    if not name.endswith(".md"):
        return False
    if head in (CONVENTIONS_DIR, SHARED_DIR):
        return True
    return head.startswith(f"{SKILLS_DIR}/")


def is_prose(path: str) -> bool:
    """A markdown file: a merge of one changes no compiled or executed code.

    Markdown is still an input to some checks (the lint hooks, ``make
    render-check``, a tool that reads a lens file), so a bad merge can still
    fail the queue's fail-closed run. The worst case is a dequeue, never a bad
    merge.
    """
    return path.endswith(".md")


def is_frontend_dep(path: str) -> bool:
    """The lockfile or a ``frontend/package*.json``: a base change to either
    leaves the worktree's ``node_modules`` stale, and an install earlier in the
    session does not count."""
    if path == "pnpm-lock.yaml":
        return True
    name = path.removeprefix("frontend/")
    return (
        name != path
        and "/" not in name
        and name.startswith("package")
        and name.endswith(".json")
    )


def commit_subjects(rev_range: str) -> list[str]:
    """``git log <range> --oneline`` as ``<sha> <subject>`` lines."""
    out = _git(["log", rev_range, "--oneline"])
    return [line for line in out.splitlines() if line.strip()]


def merge_base(a: str, b: str) -> str:
    """The merge base of two revisions."""
    return _git(["merge-base", a, b]).strip()


def resolve(rev: str) -> str:
    """``rev`` as a full commit sha, or raise if it names no commit."""
    return _git(["rev-parse", "--verify", f"{rev}^{{commit}}"]).strip()


def is_ancestor(maybe_ancestor: str, descendant: str) -> bool:
    """Whether ``maybe_ancestor`` is reachable from ``descendant``.

    Decided by **merge-base identity** rather than
    ``git merge-base --is-ancestor``, which answers through its *exit status*
    (0 yes, 1 no). ``_git`` raises on any non-zero exit, so that form cannot
    distinguish "no" from a bad revision without inspecting the status it has
    already discarded. The identity `merge-base(a, b) == a` holds exactly when
    ``a`` is an ancestor of ``b``, needs only the helper above, and lets a
    genuinely bad revision surface as the error it is.
    """
    return merge_base(maybe_ancestor, descendant) == resolve(maybe_ancestor)


def check_from_is_ancestor(previous_base: str, new_base: str) -> None:
    """Refuse a ``--from`` that is not an ancestor of ``--to``.

    The documented misuse is passing ``git rev-parse origin/main`` — a tip that
    moved. This guards the **opposite** slip, which the docstring above warns
    about in neither direction: passing the *branch tip* instead of the
    merge-base. That yields a symmetric tree diff rather than a
    base-movement diff, so the branch's own new files land in ``base_files``
    **and** therefore in ``overlap``. In one real session that read as 42
    overlapping files including ones only that branch had ever created, which
    momentarily looked like the branch had already merged.

    The failure mode is what makes the guard worth the call: the wrong answer is
    *plausible*. It is a well-formed report with a believable file count, and
    nothing in it says the range was backwards — so it is acted on. Refusing
    outright, and naming the merge-base the caller should have passed, is the
    only outcome that cannot be mistaken for a result.
    """
    if is_ancestor(previous_base, new_base):
        return
    correct = merge_base(previous_base, new_base)
    raise ReviewDiffError(
        f"--from {previous_base} is not an ancestor of --to {new_base}, so the "
        f"range would be a symmetric tree diff rather than the base's movement "
        f"— the branch's own files would appear in `base_files` and `overlap`. "
        f"Their merge-base is {correct}; pass that (capture it with "
        f"`git merge-base HEAD <base>` BEFORE the fetch/rebase)."
    )


def analyze(previous_base: str, new_base: str, branch: str = "HEAD") -> dict:
    """Compare a base's movement against a branch's own changes.

    ``branch_files`` is measured from the **merge base** of ``branch`` and
    ``new_base``, not from ``previous_base``: after a rebase the branch's commits
    sit on top of the new base, so a ``previous_base..branch`` range would fold
    the base's own movement into the branch's file set and report overlap
    everywhere.
    """
    base_files = changed_files(f"{previous_base}..{new_base}")
    commits = commit_subjects(f"{previous_base}..{new_base}")
    branch_files = changed_files(f"{merge_base(branch, new_base)}..{branch}")

    overlap = sorted(set(base_files) & set(branch_files))
    result = {
        "previous_base": previous_base,
        "new_base": new_base,
        "base_commits": len(commits),
        "base_commit_subjects": commits,
        "base_files": base_files,
        "branch_files": branch_files,
        "overlap": overlap,
        # Predicates over the BASE DELTA only — the question is whether the
        # base's movement could have staled an artifact this branch already
        # regenerated, not whether this branch touched one. Both are `review_diff`
        # functions, not re-implementations, so the logic has one owner as well
        # as the exclude lists.
        "runs_artifact_gates": touches_generation_input(base_files),
        "runs_rust_suites": touches_ci_code(base_files),
    }
    result["rerun"] = rerun_verdicts(result)
    return result


def _verdict(run: bool, reason: str) -> dict:
    return {"run": run, "reason": reason}


def rerun_verdicts(result: dict) -> dict:
    """What a rebase forces the caller to re-run, each with its reason.

    The rebase and every freshness gate always run; only these re-runs vary.
    Each rule is one the review used to apply by eye to ``base_files``, and
    each incident behind it is a ``review-pr`` ``history.md`` entry:

    * ``lint`` — a non-empty overlap re-runs it, ``review_diff.py`` included
      ("Empty-overlap re-runs"), and so does a base change to a ``LINT_CONFIG``
      file ("Lint-config base delta"). An empty overlap asserts the earlier
      result; a cross-file check (clippy, rustdoc, tsc) flipped by an API the
      base changed is the residual the merge queue's re-run catches.
    * ``program`` — a base change under ``programs/`` leaves the built ``.so``
      stale, and a scoped ``cargo test`` against it reports the base's changes
      as this branch's regressions ("Stale program after rebase").
    * ``frontend_install`` — see ``is_frontend_dep`` ("Stale node_modules
      after rebase").
    * ``artifact_gates`` — ``runs_artifact_gates``, restated as a verdict;
      an overlap on the committed WASM binary names the drop → rebase →
      regenerate sequence instead ("WASM binary overlap").
    * ``skill_size`` — an overlap on a capped file (``is_capped``) runs the
      ``skill-size`` hook on the merged tree before the enqueue, whatever the
      enqueue permission says: two edits that each fit can merge over the cap,
      and the queue's Lint then dequeues ("Capped file over the cap after a
      rebase").
    * ``may_enqueue_unverified`` — a re-run forced only by a rebase may push and
      enqueue and let the queue verify, when the overlap is empty: the queue
      runs the whole suite against the merged result whatever the paths, so it
      covers any delta ("Rebase race"). A **prose-only** overlap (every
      overlapping file markdown) may too, provided any hand resolution's
      ``merge_completeness`` audit read ``COMPLETE`` (a clean auto-merge has
      none to read): a merged paragraph changes no compiled code, and the
      queue's run, Lint included, still checks it. The other condition — the
      branch's own diff unchanged since its last green local pass — this
      verdict cannot see; ``--verify`` checks it (``verify``), skipping the
      re-verify when the capture's fingerprint equals the gate file's.
    """
    base_files = result["base_files"]
    overlap = result["overlap"]

    lint_config = sorted(LINT_CONFIG.intersection(base_files))
    if lint_config:
        lint = _verdict(True, f"base changed the lint config: {', '.join(lint_config)}")
    elif overlap:
        lint = _verdict(True, f"{len(overlap)} file(s) overlap this branch")
    else:
        lint = _verdict(False, "overlap empty — earlier lint results still stand")

    programs = [f for f in base_files if f.startswith("programs/")]
    if programs:
        program = _verdict(
            True,
            f"base touched {len(programs)} file(s) under programs/ — "
            "`make program` before any suite",
        )
    else:
        program = _verdict(False, "base touched nothing under programs/")

    deps = [f for f in base_files if is_frontend_dep(f)]
    if deps:
        frontend = _verdict(
            True,
            f"base changed {', '.join(deps)} — install before any typecheck or lint",
        )
    else:
        frontend = _verdict(False, "base changed no frontend dependency manifest")

    if WASM_BINARY in overlap:
        # Git cannot merge it and `wasm-opt` is not reproducible, so the only
        # correct content is a rebuild from the merged tree ("WASM binary
        # overlap").
        reason = (
            f"{WASM_BINARY} overlaps — drop any `Rebuild WASM bindings` "
            "commit, rebase, then let `regen_artifacts.py` rebuild it "
            "(`make wasm`, recommitted under that subject)"
        )
        if result["runs_artifact_gates"]:
            reason += "; base delta also touched a generation input"
        gates = _verdict(True, reason)
    elif result["runs_artifact_gates"]:
        gates = _verdict(True, "base delta touched a generation input")
    else:
        gates = _verdict(False, "base delta touched no generation input")

    capped = [f for f in overlap if is_capped(f)]
    if capped:
        skill_size = _verdict(
            True,
            f"capped file(s) overlap: {', '.join(capped)} — run "
            "`lint_paths.py --changed -- skill-size` on the rebased tree "
            "before the enqueue",
        )
    else:
        skill_size = _verdict(False, "no capped file overlaps")

    unchanged = "the branch's own diff is unchanged since its last green local pass"
    if not overlap:
        enqueue = _verdict(
            True,
            f"overlap empty and the queue re-runs the whole suite — provided {unchanged}",
        )
    elif all(is_prose(f) for f in overlap):
        enqueue = _verdict(
            True,
            f"overlap is prose only ({len(overlap)} markdown file(s)) — provided "
            "any hand resolution's merge_completeness audit is COMPLETE (a clean "
            f"auto-merge needs none) and {unchanged}",
        )
    else:
        enqueue = _verdict(False, "overlap includes non-prose files — verify locally")

    return {
        "lint": lint,
        "program": program,
        "frontend_install": frontend,
        "artifact_gates": gates,
        "skill_size": skill_size,
        "may_enqueue_unverified": enqueue,
    }


def compact(result: dict) -> dict:
    """The default output: the full lists replaced by their counts.

    The decision reads ``overlap``, the commit count, the predicates and the
    ``rerun`` block; the lists themselves were 60–90 mostly-generated paths per
    call that nothing read, replayed as input on every later turn.
    """
    out = {
        k: v
        for k, v in result.items()
        if k not in ("base_commit_subjects", "base_files", "branch_files")
    }
    out["base_file_count"] = len(result["base_files"])
    out["branch_file_count"] = len(result["branch_files"])
    return out


def capture_and_fetch(base: str, branch: str = "HEAD") -> tuple[str, str]:
    """Capture the branch's merge-base with ``origin/<base>``, then fetch.

    Returns ``(previous_base, new_base)``. The merge-base is read **before**
    the fetch — the tool owns the ordering, so no caller can get it backwards.
    """
    tracking = f"origin/{base}"
    previous = merge_base(branch, tracking)
    _git(["fetch", "origin", base])
    return previous, tracking


def last_head_action(branch: str = "HEAD") -> str:
    """The subject of ``branch``'s newest reflog entry, or ``""``."""
    try:
        return _git(["reflog", "-1", "--format=%gs", branch]).strip()
    except ReviewDiffError:
        return ""


def just_rebased_warning(result: dict, base: str, branch: str = "HEAD") -> str | None:
    """A warning when a ``--base`` report may be a post-rebase false all-clear.

    Run AFTER a rebase onto the fetched tip, the branch's merge-base IS that
    tip, so the triage reports a 0-commit delta for a base that moved — the
    plausible false all-clear ``check_from_is_ancestor`` refuses in the
    ``--from`` mode. That shape (newest reflog entry a rebase, 0 commits) is
    also what an honest later re-check looks like when nothing moved, so this
    warns rather than refusing, and names the ``--from`` that triages the
    rebase from ``ORIG_HEAD``, the pre-rebase branch.

    The residual it cannot see: a rebase not triaged first, followed by the base
    moving AGAIN before ``--base`` runs reports the new commits only — a
    partial all-clear with no 0-commit signature. Running ``--base`` before
    every rebase, as the skill orders, is the guard; this is the backstop.
    """
    # `rebase (finish): …`, and `pull --rebase (finish): …` for a pull.
    action = last_head_action(branch).split(":", 1)[0]
    if result["base_commits"] or "rebase" not in action:
        return None
    try:
        previous = merge_base("ORIG_HEAD", f"origin/{base}")
        hint = f"--from {previous} --to origin/{base}"
    except ReviewDiffError:
        hint = f"--from <the pre-rebase merge-base> --to origin/{base}"
    return (
        "HEAD's last action was a rebase and the delta is 0 commits: if that "
        "rebase was not triaged before it ran, this is NOT an all-clear — "
        f"triage it with {hint}"
    )


def predicted_conflicts(new_base: str, branch: str = "HEAD") -> list[str]:
    """The files a merge of ``branch`` and ``new_base`` would conflict on.

    ``git merge-tree --write-tree`` merges in the object store only — no
    worktree, index or ref moves — and exits 1 on a conflict, listing the
    conflicted paths after the tree id. A merge is a proxy for the rebase,
    which replays commit by commit and can stop on an intermediate conflict a
    merge never sees, so ``rebase_onto`` still reports a rebase that stops.
    """
    proc = subprocess.run(
        [
            "git",
            "merge-tree",
            "--write-tree",
            "--name-only",
            "--no-messages",
            branch,
            new_base,
        ],
        capture_output=True,
        text=True,
        errors="replace",
        check=False,
    )
    if proc.returncode == 0:
        return []
    if proc.returncode != 1:
        detail = (proc.stderr or "").strip() or f"exit {proc.returncode}"
        raise ReviewDiffError(f"git merge-tree failed: {detail}")
    # Line 1 is the (partial) tree id; the conflicted paths follow.
    return sorted({p for p in proc.stdout.splitlines()[1:] if p.strip()})


def audit_command(previous_base: str, onto: str, orig: str, base: str) -> str:
    """The ``--audit`` call that checks a resolved rebase's overlap merges.

    ``onto`` is the SHA the rebase replayed onto, never ``origin/<base>``: a
    fetch between the stop and the audit would move that ref, and the newer
    base's lines would read as lost from ``HEAD``.
    """
    return (
        f"python3 .claude/tools/rebase_overlap.py --from {previous_base} "
        f"--to {onto} --audit {orig} --verify-base {base}"
    )


def branch_commit_files(rev_range: str) -> list[str]:
    """Every file any commit in ``rev_range`` touched, a later commit's net
    revert included, where a range's two-dot tree diff would drop it."""
    out = _git(["log", "--format=", "--name-only", "--no-renames", rev_range])
    return sorted({p for p in out.splitlines() if p.strip()})


def rename_map(rev_range: str) -> dict[str, str]:
    """Old path → new path for each file ``rev_range`` renamed (``-M``)."""
    out = _git(["diff", "-M", "--name-status", "--diff-filter=R", rev_range])
    pairs = (line.split("\t") for line in out.splitlines())
    return {p[1]: p[2] for p in pairs if len(p) == 3}


LANDING_CAP = 200


def landed_text(base: str, ours: str) -> str:
    """The head text of every file the branch added or renamed since ``base``
    — where a deleted file's content may have moved (capped)."""
    out = _git(["diff", "-M", "--name-only", "--diff-filter=AR", f"{base}..{ours}"])
    texts = []
    for path in out.splitlines()[:LANDING_CAP]:
        try:
            texts.append(merge_completeness.git_show("HEAD", path, Path(".")))
        except UnicodeDecodeError:
            continue
    return "\n".join(texts)


def unmerged_files() -> list[str]:
    """The paths a stopped rebase left conflicted in the index."""
    out = _git(["diff", "--name-only", "--diff-filter=U"])
    return sorted({p for p in out.splitlines() if p.strip()})


def opening_rebase_on() -> bool:
    """Whether ``review.opening_rebase`` is on (the default).

    An unreadable config reads as on: the rebase is the safe side of the toggle.
    """
    try:
        value = dev_config.get("review.opening_rebase")
    except dev_config.DevConfigError:
        return True
    return value is None or bool(value)


def rebase_onto(
    result: dict, base: str, branch: str = "HEAD", opening: bool = False
) -> tuple[int, dict]:
    """Perform the rebase the triage cleared. Returns ``(exit code, block)``.

    ``opening`` marks the review's second-step rebase, the one
    ``review.opening_rebase`` governs: switched off, it skips unless the
    branch's overlap predicts a conflict (outcome ``switched-off``, nothing
    run), and a re-rebase later in the review never consults the toggle.

    Up to date (0 base commits): nothing runs. Otherwise the signing probe
    picks the form — signed, or ``--no-gpg-sign`` on a locked signer, which
    never stops the run (signing defers to the merge gate); a probe that cannot
    run at all is git failing, exit 1. A non-empty overlap is then checked with
    ``predicted_conflicts``. A predicted conflict on the WASM binary **holds**
    the rebase (``EXIT_HELD``), since its commit is dropped with ``--onto``
    before any rebase, never resolved. Any other predicted conflict rebases
    anyway, into the stop: a hold only made the caller type the same
    ``git rebase`` as a turn of its own, and the prediction was right on every
    one of 50 measured holds. A rebase that stops on a conflict is left in
    progress for the caller to resolve (``EXIT_STOPPED``), never aborted here,
    its block naming the conflicted files and, as ``next``, the ``--audit``
    call to make after ``git rebase --continue``; one git refused to start (a
    dirty tree) leaves none, so it is a git failure, exit 1, as is a rebase
    already stopped here, checked before anything else runs. A clean rebase
    then audits each overlap file's merge (``completeness``), the check a
    caller used to run as a turn of its own; a line lost there is
    ``EXIT_INCOMPLETE``, the rebase kept.
    """
    target = f"origin/{base}"
    if not result["base_commits"]:
        return 0, {"ran": False, "outcome": "up-to-date"}
    # Before the probe and the prediction: with a rebase already stopped here,
    # any `next` command would be refused, so the only answer is to finish it.
    if rebase_in_progress():
        return 1, {"ran": False, "outcome": "in-progress"}
    if (
        opening
        and not opening_rebase_on()
        and not (result["overlap"] and predicted_conflicts(target, branch))
    ):
        return 0, {"ran": False, "outcome": "switched-off"}
    code, line = signing_probe()
    if code == 2:
        return 1, {"ran": False, "outcome": "probe-failed", "probe": line}
    signed = code == 0
    # The pre-rebase head, which the completeness audit reads as "ours".
    orig = resolve(branch)
    cmd = ["git", "rebase", *([] if signed else ["--no-gpg-sign"]), target]
    block = {"ran": False, "signed": signed, "probe": line}
    if result["overlap"]:
        conflicts = predicted_conflicts(target, branch)
        if WASM_BINARY in conflicts:
            block.update(
                outcome="held",
                conflicts=conflicts,
                next=(
                    "drop the WASM rebuild commit (git rebase --onto "
                    f"<wasm-commit>~1 <wasm-commit>), then {' '.join(cmd)}"
                ),
            )
            return EXIT_HELD, block
        if conflicts:
            block["predicted"] = conflicts
    proc = subprocess.run(
        [*cmd[:2], "-q", *cmd[2:]],
        capture_output=True,
        text=True,
        errors="replace",
        check=False,
    )
    block["ran"] = True
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout or "").strip().splitlines()
        stopped = rebase_in_progress()
        block.update(
            outcome="stopped" if stopped else "refused",
            detail=detail[0] if detail else "",
        )
        if not stopped:
            return 1, block
        block.update(
            conflicts=unmerged_files(),
            next=audit_command(result["previous_base"], resolve(target), orig, base),
        )
        return EXIT_STOPPED, block
    block["outcome"] = "rebased"
    block["completeness"] = completeness(
        result["overlap"], result["previous_base"], orig, target
    )
    if block["completeness"]["incomplete"]:
        # The audit to re-run, with `--acknowledge` for a deliberate drop.
        block["next"] = audit_command(
            result["previous_base"], resolve(target), orig, base
        )
        return EXIT_INCOMPLETE, block
    return 0, block


def audit_resolved(
    result: dict, orig: str, target: str, acknowledged: tuple[str, ...] = ()
) -> tuple[int, dict]:
    """``--audit``: the ``completeness`` audit of a rebase the caller resolved
    by hand, once ``git rebase --continue`` has finished it.

    ``orig`` is the pre-rebase head a stopped ``--rebase`` named in its
    ``next``; ``HEAD`` holds the resolutions. The overlap is the base's files
    against every file the branch's commits touched **before** the rebase
    (``previous_base..orig``, commit by commit): a resolution that took the
    base's side leaves the branch no longer touching the file, which is
    exactly the loss to catch, and a file a later commit nets back was still
    replayed, and maybe resolved, on the way. A rebase still in progress is
    exit 1 (nothing to audit yet); a lost line is ``EXIT_INCOMPLETE``.
    """
    if rebase_in_progress():
        return 1, {"outcome": "in-progress"}
    previous = result["previous_base"]
    ours = set(branch_commit_files(f"{previous}..{orig}"))
    paths = sorted(set(result["base_files"]) & ours)
    audit = completeness(paths, previous, orig, target, acknowledged=acknowledged)
    block = {"outcome": "audited", "completeness": audit}
    return (EXIT_INCOMPLETE if audit["incomplete"] else 0), block


def capture(base: str, fetch: bool = False) -> dict:
    """``review_diff.py --base <base> --gate-only``'s verdict on the rebased
    tree. ``--rebase`` passes no ``fetch``, since that call just fetched;
    ``--audit`` fetches, as its rebase landed turns earlier.

    Kept to the fields a caller records: the fingerprint the enqueue compares,
    the head it was taken at, ``ready`` and the blockers.
    """
    with tempfile.TemporaryDirectory() as tmp:
        verdict = review_gate(base, Path(tmp) / "capture.diff", fetch=fetch)
    return {k: verdict.get(k) for k in ("fingerprint", "head", "ready", "blockers")}


def run_verify(gate_out: str | None = None, base: str = "main") -> tuple[int, str]:
    """``verify_head.py`` (the abridged lint and test pair, raced against CI)
    to its verdict line, the way ``ci_runs.run_local`` runs the full gate.
    ``gate_out`` passes ``--gate-out`` through, so the run writes the gate file
    review-pr step 4 reads."""
    cmd = [sys.executable, str(VERIFY_TOOL)]
    if gate_out:
        cmd += ["--gate-out", gate_out, "--base", base]
    proc = subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        errors="replace",
        check=False,
    )
    # `--gate-out` follows a green verdict with a `verify-head: gate …` digest
    # line, which is not the verdict.
    verdicts = [
        line
        for line in proc.stdout.splitlines()
        if line.startswith("verify-head: ")
        and not line.startswith("verify-head: gate ")
    ]
    if verdicts:
        return proc.returncode, verdicts[-1]
    lines = (proc.stderr or proc.stdout).strip().splitlines()
    return (
        proc.returncode or 1,
        f"verify-head: no verdict ({lines[-1] if lines else ''})",
    )


def gate_file(gate_out: str | None) -> Path | None:
    """The gate file the last green verify wrote: ``--gate-out``'s path, else
    review-pr's ``gate.json`` in this session's scratch. ``None`` when the
    scratch cannot be resolved."""
    if gate_out:
        return Path(gate_out)
    try:
        return scratch_path.default_out("gate.json")
    except (ValueError, OSError):
        return None


def recorded_fingerprint(path: Path | None) -> str | None:
    """The fingerprint the gate file records, or ``None`` when it is absent,
    unreadable, carries none or records a gate that was not ready."""
    try:
        data = json.loads(path.read_text()) if path else None
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or data.get("ready") is not True:
        return None
    value = data.get("fingerprint")
    return value if isinstance(value, str) and value else None


def rewrite_gate(base: str, path: Path) -> str:
    """Re-capture the gate file on the rebased head, the freshness re-check a
    green ``verify_head.py --gate-out`` ends with, so a skipped verify leaves
    step 4's and step 11's reader a file whose ``head``, ``base_fresh`` and
    ``targets`` describe this head and base, never an old one patched. Returns
    ``gate_check``'s digest line; a capture it could not write leaves the file
    absent, which only makes the next reader re-run the gate."""
    import verify_head

    return verify_head.gate_check(base, path)


def verify(
    base: str,
    fetch: bool = False,
    gate_out: str | None = None,
    may_skip: bool = False,
) -> tuple[int, dict]:
    """``--verify``: once the branch sits on the base, re-capture the review
    fingerprint and run the HEAD verify, the two calls a session made as turns
    of their own after every landed rebase. ``EXIT_UNVERIFIED`` when the
    capture is not ready or the verify is not green; the rebase is kept. A
    capture short of ready skips the verify, whose minutes buy no verdict.

    ``may_skip`` (``rerun.may_enqueue_unverified`` held) also skips it when the
    capture's fingerprint equals the gate file's: the branch's own diff is
    unchanged since the last green pass, so the verdict's one condition the
    tool could not see is met and the queue's run covers the merged result."""
    try:
        captured = capture(base, fetch)
    except ReviewDiffError as exc:
        captured = {"error": str(exc)}
    if not captured.get("ready"):
        return EXIT_UNVERIFIED, {
            "capture": captured,
            "verify_head": "verify-head: not run, the capture is not ready",
        }
    path = gate_file(gate_out)
    recorded = recorded_fingerprint(path) if may_skip else None
    if recorded and recorded == captured.get("fingerprint"):
        digest = rewrite_gate(base, path)
        return 0, {
            "capture": captured,
            "verify_head": (
                f"verify-head: skipped, the overlap needs no re-verify and the "
                f"fingerprint {recorded[:12]} matches the last green gate | "
                f"{digest}"
            ),
        }
    code, verdict = run_verify(gate_out, base)
    block = {"capture": captured, "verify_head": verdict}
    green = code == 0 and verdict.split()[1:2] == ["GREEN"]
    return (0 if green and captured.get("ready") else EXIT_UNVERIFIED), block


def verify_summary(block: dict) -> str:
    """The ``capture:`` and ``verify-head:`` segments of the summary line."""
    captured = block["capture"]
    if "error" in captured:
        line = f"capture: FAILED, {captured['error']}"
    elif not captured.get("ready"):
        blockers = captured.get("blockers") or ["not ready"]
        line = f"capture: NOT ready, {blockers[0]}"
    else:
        line = (
            f"capture: fingerprint {captured['fingerprint']} at "
            f"{(captured['head'] or '')[:12]}"
        )
    return f"{line} | {block['verify_head']}"


def push_rebased() -> dict:
    """Push the rebased head with ``commit_push.push``, the checkpoint's own
    push: its lease covers a branch this checkout rebased, and a remote holding
    work ``HEAD`` lacks still refuses. The merge gate refuses a rebased head
    that was never pushed, which every session used to learn one gate call
    late. Never raises: a failure is the block's ``detail``."""
    import commit_push

    try:
        branch = _git(["symbolic-ref", "--short", "HEAD"]).strip()
        return {"pushed": True, "detail": commit_push.push(branch)}
    except commit_push.Stop as exc:
        return {"pushed": False, "detail": str(exc), "diverged": exc.diverged}
    except Exception as exc:  # noqa: BLE001 — the rebase landed; report, never raise
        return {"pushed": False, "detail": f"{type(exc).__name__}: {exc}"}


def push_summary(block: dict) -> str:
    """The ``push:`` segment of the summary line."""
    if block["pushed"]:
        return f"push: {block['detail']}"
    if "skipped" in block:
        return f"push: not run, {block['skipped']}"
    then = (
        "the remote holds work this branch lacks; reconcile by hand, never force"
        if block.get("diverged")
        else "re-run `git push`"
    )
    return f"push: FAILED, {block['detail']} — UNPUSHED; {then}"


def completeness(
    paths: list[str],
    base: str,
    ours: str,
    theirs: str,
    show: Callable[[str, str], str] | None = None,
    ours_renames: dict[str, str] | None = None,
    theirs_renames: dict[str, str] | None = None,
    landing: Callable[[], str] | None = None,
    acknowledged: tuple[str, ...] = (),
) -> dict:
    """``merge_completeness``'s audit over each overlap file a rebase merged.

    ``ours_renames`` / ``theirs_renames`` map a path a side renamed to its new
    one (``rename_map``), and ``landing`` yields the text of the files the
    branch added or renamed, standing in for a file the branch deleted. Each
    defaults to git's own answer when ``show`` is not injected.

    A clean rebase merged ``ours`` (the pre-rebase branch head) and
    ``theirs`` (the new base) onto ``HEAD`` with no conflict to resolve, so
    the audit takes ``HEAD``'s blob as the resolution: every line either side
    added since ``base`` must survive in it. Only the overlap can lose one, as
    a file one side alone touched is that side's copy verbatim. A file that is
    not text (the WASM binary) is skipped and counted.
    """
    if show is None:

        def show(rev: str, path: str) -> str:
            return merge_completeness.git_show(rev, path, Path("."))

        if ours_renames is None:
            ours_renames = rename_map(f"{base}..{ours}")
        if theirs_renames is None:
            theirs_renames = rename_map(f"{base}..{theirs}")
        if landing is None:
            landing = functools.cache(functools.partial(landed_text, base, ours))
    ours_renames, theirs_renames = ours_renames or {}, theirs_renames or {}

    checked, skipped, incomplete, residue = 0, [], [], []
    dropped: list[dict] = []
    # Unused only when no file's audit matched it.
    unused = {merge_completeness.normalize(a) for a in acknowledged} - {""}
    for path in paths:
        if path == WASM_BINARY:
            skipped.append(path)
            continue
        # A side that renamed the file holds it at the new path, so each blob is
        # read where its rev keeps it; HEAD carries both renames.
        ours_at = ours_renames.get(path, path)
        theirs_at = theirs_renames.get(path, path)
        head_at = theirs_renames.get(ours_at, ours_at)
        try:
            blobs = [
                show(base, path),
                show(ours, ours_at),
                show(theirs, theirs_at),
                show("HEAD", head_at),
            ]
            # A branch-side delete: the base's added lines are complete when
            # they landed in a file the branch added or renamed instead.
            if not blobs[3] and not blobs[1] and landing is not None:
                blobs[3] = landing()
        except UnicodeDecodeError:
            skipped.append(path)
            continue
        checked += 1
        verdict = merge_completeness.audit(*blobs, acknowledged=acknowledged)
        # Deduplicated: a line both sides added is listed by each.
        superseded = list(
            dict.fromkeys(
                verdict["ours"]["acknowledged"] + verdict["theirs"]["acknowledged"]
            )
        )
        if superseded:
            dropped.append({"path": path, "lines": superseded})
        unused &= set(verdict["unused_acknowledgements"])
        if not verdict["complete"]:
            missing = verdict["ours"]["missing"] + verdict["theirs"]["missing"]
            incomplete.append({"path": path, "missing": missing[:COMPLETENESS_SHOWN]})
        reworded = verdict["ours"]["reworded"] + verdict["theirs"]["reworded"]
        if reworded:
            residue.append({"path": path, "reworded": reworded[:COMPLETENESS_SHOWN]})
    return {
        "checked": checked,
        "skipped": skipped,
        "incomplete": incomplete,
        "reworded": residue,
        "acknowledged": dropped,
        "unused_acknowledgements": sorted(unused),
    }


def rebase_in_progress() -> bool:
    """Whether a rebase is stopped in this worktree (either backend's state
    directory exists), the difference between a conflict and a refusal."""
    for name in ("rebase-merge", "rebase-apply"):
        path = _git(["rev-parse", "--git-path", name]).strip()
        if os.path.isdir(path):
            return True
    return False


def rebase_summary(block: dict, base: str) -> str:
    """The ``rebase:`` segment of the one summary line."""
    outcome = block["outcome"]
    if outcome == "up-to-date":
        return f"rebase: nothing to replay, already on origin/{base}"
    if outcome == "switched-off":
        return (
            "rebase: SKIPPED, review.opening_rebase is off and the branch "
            f"does not conflict with origin/{base}"
        )
    if outcome == "held":
        files = ", ".join(block["conflicts"])
        return f"rebase: HELD, predicted conflict in {files}; {block['next']}"
    if outcome == "probe-failed":
        return "rebase: not run, " + block["probe"]
    if outcome == "in-progress":
        return "rebase: not run, a rebase is already stopped here; finish or abort it"
    if outcome == "refused":
        return f"rebase: REFUSED by git, nothing in progress: {block['detail']}"
    if outcome == "audited":
        line = "audit: resolved rebase"
    else:
        form = (
            "signed" if block["signed"] else "UNSIGNED, signer locked; the gate signs"
        )
        if outcome == "stopped":
            files = ", ".join(block.get("conflicts") or []) or block["detail"]
            return (
                f"rebase: STOPPED mid-rebase ({form}) in {files}; resolve, "
                f"git rebase --continue, then {block['next']}"
            )
        line = f"rebase: onto origin/{base} ({form})"
    audit = block.get("completeness")
    if audit and audit["incomplete"]:
        files = ", ".join(f["path"] for f in audit["incomplete"])
        line += f"; INCOMPLETE merge, a side's line is missing in {files}"
        if outcome == "rebased":
            line += f" (a deliberate drop: {block['next']} --acknowledge '<line>')"
    elif audit and audit["checked"]:
        line += f"; {audit['checked']} overlap file(s) merged complete"
    if audit and audit.get("reworded"):
        files = ", ".join(f["path"] for f in audit["reworded"])
        line += (
            f"; reworded? a side's line looks reworded in {files}, confirm by reading"
        )
    for entry in (audit or {}).get("acknowledged", []):
        for dropped in entry["lines"]:
            line += f"; acknowledged drop in {entry['path']}: {dropped!r}"
    for unused in (audit or {}).get("unused_acknowledgements", []):
        line += f"; WARNING: acknowledgement matched no added line: {unused!r}"
    return line


def pr_state(pr: str) -> dict:
    """The PR's ``PR_FIELDS`` from ``gh pr view`` (the checked-out branch's PR
    when ``pr`` is empty), the read ``review-pr`` step 1 used to make first."""
    proc = subprocess.run(
        ["gh", "pr", "view", *([pr] if pr else []), "--json", PR_FIELDS],
        capture_output=True,
        text=True,
        errors="replace",
        check=False,
    )
    if proc.returncode != 0:
        lines = (proc.stderr or proc.stdout or "").strip().splitlines()
        detail = lines[-1] if lines else f"exit {proc.returncode}"
        raise ReviewDiffError(f"no PR to read ({detail}); run /init-pr")
    try:
        data = json.loads(proc.stdout)
    except json.JSONDecodeError as exc:
        raise ReviewDiffError("gh pr view returned no JSON") from exc
    return {key: data.get(key) for key in PR_FIELDS.split(",")}


def pr_summary(pr: dict) -> str:
    """The ``pr:`` segment of the one summary line."""
    draft = "draft" if pr["isDraft"] else "ready"
    return (
        f"pr: #{pr['number']} {pr['state']} {draft}, {pr['headRefName']} -> "
        f"{pr['baseRefName']}, {pr['mergeable']}"
    )


def summarize(result: dict) -> str:
    """One human line: what moved, what it can stale, and where it collides."""
    parts = [
        f"rebase-overlap | base gained {result['base_commits']} commit(s) "
        f"touching {len(result['base_files'])} file(s)"
    ]
    if result["overlap"]:
        parts.append(f"{len(result['overlap'])} overlap with this branch")
    else:
        parts.append("no overlap with this branch")

    gates = []
    if result["runs_artifact_gates"]:
        gates.append("artifact gates")
    if result["runs_rust_suites"]:
        gates.append("Rust suites")
    if gates:
        parts.append("base delta can stale: " + ", ".join(gates))
    else:
        # The whole point of the tool: name the skip explicitly rather than
        # leaving a reader to infer it from two empty lists.
        parts.append(
            "base delta touches no generation input and nothing outside CI's "
            "code filter — assert the gates once rather than re-running them"
        )
    verdicts = dict(result.get("rerun", {}))
    # A permission, not a re-run, so it is said apart from the list.
    enqueue = verdicts.pop("may_enqueue_unverified", None)
    reruns = [name for name, v in verdicts.items() if v["run"]]
    if reruns:
        parts.append("re-run: " + ", ".join(reruns))
    if enqueue and enqueue["run"]:
        parts.append("a rebase-only re-run may enqueue unverified")
    return " | ".join(parts)


def run(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="rebase_overlap.py")
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument(
        "--base",
        help="the PR's base branch: capture the merge-base with origin/<base>, "
        "fetch it, and triage — run BEFORE the rebase",
    )
    source.add_argument(
        "--from",
        dest="previous_base",
        help="the base the branch was on: git merge-base HEAD <base>, "
        "captured before the fetch/rebase (NOT git rev-parse origin/<base>)",
    )
    parser.add_argument(
        "--to",
        dest="new_base",
        default=None,
        help="the base tip after (with --from; default origin/main)",
    )
    parser.add_argument("--branch", default="HEAD", help="the branch under review")
    parser.add_argument(
        "--full",
        action="store_true",
        help="include the full base_files / branch_files / commit lists",
    )
    parser.add_argument(
        "--rebase",
        action="store_true",
        help="with --base: also probe the signer and rebase onto origin/<base>, "
        "into the stop on a predicted conflict (held only on the WASM binary)",
    )
    parser.add_argument(
        "--opening",
        action="store_true",
        help="with --rebase: this is the review's opening rebase, which "
        "review.opening_rebase may switch off (skipped unless it conflicts)",
    )
    parser.add_argument(
        "--audit",
        metavar="ORIG",
        help="with --from: audit a resolved rebase's overlap merges, ORIG being "
        "the pre-rebase head a stopped --rebase named",
    )
    parser.add_argument(
        "--acknowledge",
        action="append",
        default=[],
        metavar="LINE",
        help="with --audit: a side's line dropped on purpose (repeatable)",
    )
    parser.add_argument(
        "--verify",
        action="store_true",
        help="with --rebase or --audit: once the branch sits on the base, "
        "re-capture review_diff.py --gate-only and run verify_head.py",
    )
    parser.add_argument(
        "--gate-out",
        metavar="PATH",
        help="with --verify: the verify_head.py run writes its gate file there "
        "(review-pr step 4's), so the opening rebase starts the first lint gate",
    )
    parser.add_argument(
        "--verify-base",
        default="main",
        metavar="BASE",
        help="with --audit --verify: the base branch the capture fetches and "
        "compares against (default main; a stop's `next` names it)",
    )
    parser.add_argument(
        "--no-push",
        action="store_true",
        help="with --rebase or --audit: leave a landed rebase unpushed (by "
        "default it is pushed with the lease; under --verify, only once green)",
    )
    parser.add_argument(
        "--pr",
        nargs="?",
        const="",
        default=None,
        metavar="N",
        help="also print the PR's state (the checked-out branch's PR with no "
        "N); with --base, refuse before the fetch when the PR's base differs",
    )
    args = parser.parse_args(argv[1:])
    if args.rebase and not args.base:
        parser.error("--rebase needs --base: it rebases onto origin/<base>")
    if args.rebase and args.branch != "HEAD":
        parser.error("--rebase rebases the checked-out branch; drop --branch")
    if args.audit and (args.base or args.branch != "HEAD"):
        # After the rebase, --base's capture is the new tip: a 0-commit delta.
        parser.error("--audit needs --from, the pre-rebase merge-base, on HEAD")
    if args.acknowledge and not args.audit:
        parser.error("--acknowledge needs --audit")
    if args.verify and not (args.rebase or args.audit):
        parser.error("--verify needs --rebase or --audit")
    if args.gate_out and not args.verify:
        parser.error("--gate-out needs --verify")
    if args.opening and not args.rebase:
        parser.error("--opening needs --rebase")
    if args.no_push and not (args.rebase or args.audit):
        parser.error("--no-push needs --rebase or --audit")

    pr = None
    if args.pr is not None:
        pr = pr_state(args.pr)
        # Before the fetch: a PR on another base (a stacked PR) needs step 1's
        # merged-base check and maybe a retarget, never a rebase onto this one.
        if args.base and pr["baseRefName"] != args.base:
            raise ReviewDiffError(
                f"PR #{pr['number']} targets {pr['baseRefName']}, not "
                f"{args.base}; nothing moved — check that base for a merge, "
                f"then re-run with --base {pr['baseRefName']} or retarget"
            )

    if args.base:
        if args.new_base is not None:
            parser.error("--to applies to --from; --base always means origin/<base>")
        previous_base, new_base = capture_and_fetch(args.base, args.branch)
    else:
        previous_base, new_base = args.previous_base, args.new_base or "origin/main"
    check_from_is_ancestor(previous_base, new_base)
    result = analyze(previous_base, new_base, args.branch)
    if args.base:
        warning = just_rebased_warning(result, args.base, args.branch)
        if warning:
            result["warning"] = warning
            print(f"rebase-overlap: WARNING: {warning}", file=sys.stderr)
    code, line = 0, summarize(result)
    if pr is not None:
        result["pr"] = pr
        line += " | " + pr_summary(pr)
    if args.rebase:
        code, result["rebase"] = rebase_onto(
            result, args.base, args.branch, opening=args.opening
        )
        line += " | " + rebase_summary(result["rebase"], args.base)
    elif args.audit:
        code, result["rebase"] = audit_resolved(
            result, args.audit, new_base, tuple(args.acknowledge)
        )
        line += " | " + rebase_summary(result["rebase"], "")
    # Only a branch now on the base with its overlap merges complete.
    if args.verify and code == 0:
        # `--rebase` just fetched; an audit's rebase landed turns earlier.
        base = args.base or args.verify_base
        code, result["verify"] = verify(
            base,
            fetch=bool(args.audit),
            gate_out=args.gate_out,
            may_skip=bool(result["rerun"]["may_enqueue_unverified"]["run"]),
        )
        line += " | " + verify_summary(result["verify"])
    # A rebase that landed rewrote HEAD; the gate refuses it until pushed.
    landed = result.get("rebase", {}).get("outcome") in ("rebased", "audited")
    if landed:
        if args.no_push:
            result["push"] = {"pushed": False, "skipped": "--no-push"}
        elif code != 0:
            why = {
                EXIT_UNVERIFIED: "the rebased head is not verified",
                EXIT_INCOMPLETE: "an overlap merge is incomplete",
            }.get(code, f"the rebase exited {code}")
            result["push"] = {"pushed": False, "skipped": why}
        else:
            result["push"] = push_rebased()
            if not result["push"]["pushed"]:
                code = EXIT_UNPUSHED
        line += " | " + push_summary(result["push"])
    json.dump(result if args.full else compact(result), sys.stdout, indent=2)
    print()
    print(line, file=sys.stderr)
    return code


def main() -> int:
    # Every failure path here originates in `review_diff._git`, so
    # `ReviewDiffError` is the only exception this module can surface. It
    # deliberately defines no error type of its own: an unraised, unreachable
    # one would just be dead code with a matching dead `except` arm.
    try:
        return run(sys.argv)
    except ReviewDiffError as exc:
        print(f"rebase-overlap: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
