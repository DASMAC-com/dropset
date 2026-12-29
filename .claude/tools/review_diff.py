#!/usr/bin/env python3
# cspell:word textconv
"""Run ``review-pr`` step 5's diff-and-freshness preamble and print one verdict.

The preamble was six fixed commands in a fixed order on **every** review —
``git fetch origin <base>``, ``git log HEAD..origin/<base>``, the
``git diff --output`` carrying the generated-family excludes,
``git log origin/<base>..HEAD``, ``git diff --stat``, and a ``wc -l`` — all of
it pure string/path logic resolving to a mechanical verdict: is the base fresh,
is the diff non-empty, which files changed, and which gates does that imply?
That is the settled-and-repeated shape ``docs/conventions/skill-tooling.md``
names, so it lives here and the skill drives it: six tool results collapse into
one compact JSON object (per ``CLAUDE.md`` → "Context economy").

The second reason it is a tool: the path lists that used to sit as prose in
the skill, re-typed by hand each run, are now **data with one owner** —

* ``DIFF_EXCLUDES`` — the generated families kept out of the review diff.
* ``CODE_FILTER_EXCLUDES`` — a mirror of ``.github/workflows/test.yml``'s
  ``code`` path filter, which decides whether CI runs the Rust suites at all.
* ``GENERATION_INPUTS`` — the sources a committed generated artifact is built
  from, which decides whether an artifact can even be stale.
* ``SEARCH_EXCLUDE_DIRS`` — the never-search trees a recursive ``grep`` must skip
  (it does not honor gitignore), exposed with the generated families through
  ``--print-grep-excludes``.

Two further gate facts are **derived by scanning rather than enumerated**, because
a hand-kept list cannot learn what changed under it:

* ``rust_fixture_hits`` — the diff paths some Rust test reads, whether compiled
  in with ``include_str!`` or read at runtime from a ``CARGO_MANIFEST_DIR``
  path. A list of globs cannot know a test started reading a new fixture, and
  the blind spot is silent in the direction that costs a dequeue.
* ``prose_heavy`` — whether the diff's added lines are mostly comment prose. A
  diff can be documentation-heavy without touching a documentation *path*, which
  the path-keyed lens gate cannot see.

Usage::

    python3 .claude/tools/review_diff.py --base main
    python3 .claude/tools/review_diff.py --base main \
        --out .claude/scratch/review-diff.txt --spawn-check \
        --brief .claude/scratch/brief-correctness.md \
        --facts .claude/scratch/facts.md
    python3 .claude/tools/review_diff.py --print-grep-excludes

Options: ``--base`` (default ``main``), ``--out`` (where the diff is written —
by default ``review-diff.txt`` in this worktree's ``.claude/scratch/``; required
with ``--spawn-check``, and refused directly under a shared temp root; see
``scratch_path.py``),
``--no-fetch`` (skip the network fetch and read the local ref), ``--gate-only``
(emit just the verdict fields and write no diff — for a mid-review re-check),
``--paths-only`` (print just ``diff_path``, ``diff_lines``, ``fingerprint``,
``ready`` and ``blockers`` — for a run made only to land a diff file),
``--after-output FILE`` (print a backgrounded run's last line and exit code
to stderr first, so no ``read_result.py`` turn precedes the capture),
``--spawn-check`` with ``--brief`` (repeatable) and ``--facts`` (the spawn
gate, see :func:`spawn_check`; writes nothing), ``--print-grep-excludes``
(print the exclude flags a hoisted repo-wide grep should reuse, and exit),
``--rebase`` (on a stale base, ``rebase_overlap.py``'s triaged rebase, then a
re-gate of the rebased tree: :func:`rebase_and_recheck`), ``--verify`` (with
``--rebase``: the landed rebase's ``verify_head.py`` run too, passed through),
``--no-push`` (with ``--rebase``: leave the landed rebase unpushed; by default
that tool pushes it with the lease, under ``--verify`` only once green).

A stale base always carries ``rebase_overlap``, that tool's compact triage
(:func:`rebase_triage`), its summary line on stderr, so no second call is
needed to learn what the rebase would re-run; a triage that failed is an
``{"error": …}`` stub, never a gate failure. After a ``--rebase`` that landed,
the field is still the pre-rebase triage, kept for its ``rerun`` block:
read freshness from ``base_fresh``.

An ``--only`` run (a ``subdivide`` group) prints just ``diff_path``,
``diff_lines``, ``files``, ``ready`` and ``blockers`` — the full verdict was
read on the first run — unless ``--full`` is passed. A **stale** verdict (a
rebase is due) prints the ``--gate-only`` projection whatever was asked, since
its inventory would list the base's own commits. ``--gate-only`` wins over all,
then ``--paths-only``, then the ``--only`` projection. ``--spawn-check`` takes
the same ``--only`` globs to check a subdivision diff's scope.

The captured diff's first line records the fingerprint it was taken at
(``# review-diff fingerprint=<sha256> head=<sha>``, not counted in
``diff_lines``), so the spawn check can refuse a stale or foreign file.

The tier, lens, gate and gate-integrity fields are computed by
``review_tier.py`` (see its docstring for the rules they enforce).

The diff and the file inventory are taken from the **merge base**
(``origin/<base>...HEAD``), so a base that moved after the rebase cannot put
phantom hunks in either.

Prints JSON::

    {
      "base": "main",
      "base_ref": "origin/main",
      "fetched": true,
      "base_fresh": true,          // false iff base_ahead is non-empty
      "base_ahead": [],            // commits the base has that HEAD lacks
      "base_drift": null,          // when stale: {files, overlap, lint_config,
                                   //   generation_input, fixture_readers,
                                   //   disjoint}
      "rebase_overlap": null,      // when stale: rebase_overlap.py's compact
                                   //   triage (overlap, rerun, summary)
      "rebase": …,                 // --rebase only: rebase_overlap's block
      "commits": ["abc1234 Subject", …],
      "diff_path": ".claude/scratch/review-diff.txt",
      "diff_lines": 1234,
      "diff_empty": false,
      "files": [{"path": "…", "changes": 12}],
      "crates": {"sdk": {"source": 12, "docs": 0, "tests": 0,
                         "has_source": true}},
      "code_crates": 1,           // trees with an actual source change
      "tier": {"name": "meta", "reason": "…"},  // a proposal; echo or override
      "mirrored_literal": false,  // one value swapped in every copy (rewiring)
      "lenses": [{"lens": "correctness", "why": "tier", "required": true,
                  "ask_to_skip": false}, …, {"lens": "cross-check", …}],
      "gates": {"security": {"fires": false, "path": null}, "freshness": …,
                "new_tree": …, "prose_heavy": …},
      "abridged_eligible": false,  // the entry gate may offer the opt-down
      "test_shape": {"hunks": 3, "lines": 40},  // inline #[cfg(test)] included
      "rendered_regions": [],      // [{"path", "source", "lines"}]: hunks in a
                                   // region rendered from .claude/shared/
      "generated_share": 0.0,      // excluded generated families / all changes
      "subdivide": null,           // [{"only": "sdk/**", "changes": n}] when huge
      "integrity": {"count": 0, "by_kind": {}, "hits": [], "asks": []},
                                   // asks: the AskUserQuestion payload per kind
      "runs_rust_suites": false,   // any path outside the CI code filter?
      "rust_reachable": false,     // any path a cargo build actually consumes?
      "rust_fixture_hits": [],     // …including via a fixture a test reads
      "runs_artifact_gates": false,// any generation input touched?
      "ignored_test_changed": false,// a changed .rs file holds an #[ignore]d test?
      "runs_tools_tests": false,   // a tools / hooks / scripts / keys / Grafana path?
      "targets": [                 // step 11's suites; null when a rebase is due
        {"target": "make test", "run": false, "reason": "…"}, …
      ],
      "added_shape": {"added": 412, "comment": 250, "ratio": 0.607},
      "prose_heavy": true,         // added lines are mostly comment prose
      "ready": true,               // exactly `not blockers`
      "blockers": [],              // why ready is false, if it is
      "stale": false               // a rebase is due; the CLI then prints
                                   //   only the --gate-only projection
    }

``ready: false`` means **do not fan out**. It is defined as ``not blockers``, so
it can never drift from the reasons. Four things block:

* the base advanced past the rebase **and** its delta interacts with the
  branch — a shared file, the lint config or a hook script, a generation input
  both sides touch, or a new Rust reader of a branch file (:func:`base_drift`). A disjoint delta is reported under ``base_drift`` and
  does not block: the merge-base diff is unaffected by it, and the merge queue
  tests the merged result;
* the ``git fetch`` **failed**, so freshness is *unverified* rather than
  verified-fresh — pass ``--no-fetch`` to accept the local ref deliberately;
* nothing changed at all;
* something changed but every changed path is an excluded generated family, so
  there is no source to review (the step 9/11 gates still apply — this is
  reported as its own reason rather than as "nothing to review").

``targets`` is the skip predicates resolved into the suite list step 11 runs
(:func:`resolve_targets`), one reason per entry. It is ``null`` while the base
is stale and interacting, or unverified: a suite launched before the rebase
runs against a tree that will not merge, so the list is withheld until the
freshness check passes rather than trusted to be read in order.

``--gate-only`` keeps the verdict fields — including the skip predicates
(``runs_rust_suites`` / ``rust_reachable`` / ``rust_fixture_hits`` /
``runs_artifact_gates``), ``prose_heavy`` and ``targets``, which together answer
"what may I skip?" — and drops the unbounded inventory (``commits``, ``files``,
``diff_path``, ``diff_lines``) and every fan-out field (``tier`` through
``integrity`` in the shape above). ``GATE_ONLY_FIELDS`` is the allowlist. ``added_shape`` is dropped too, but for a
different reason: three integers are bounded by construction, so it is not
inventory — it merely *justifies* a fan-out choice, and a fan-out reads the full
verdict anyway. The full payload is what a
**fan-out** needs; a mid-review *re-check* consumes only ``base_fresh`` /
``ready`` / ``blockers``, and one measured run printed a 70-file ``files`` array
to answer exactly that — for a diff that had just been rebased away. The gating
still runs in full and the exit status is unchanged; only the projection
narrows. Making the re-check nearly free is the point, because a check that
costs a payload is a check that quietly stops being run.

Standard library only. A Python skill-tool under ``.claude/tools/`` —
deliberately **not** a Cargo workspace member (see ``CLAUDE.md`` → "Skill
tooling"). Tests live in ``tests/test_review_diff.py``, run via
``make tools-tests``.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import posixpath
import re
import subprocess
import sys
import tempfile
from pathlib import Path

import review_tier
from review_tier import diff_header_path as _diff_header_path
from review_tier import matches as matches  # re-exported for callers
from review_tier import matches_any
from scratch_path import default_out, shared_root_refusal

# Generated families excluded from the review diff: machine-authored, reviewed
# by their regeneration gate (step 9) rather than by eye, and large enough to
# swamp the diff the lenses actually read.
# NOTE for editors: `grep_excludes()` and `search_source.excluded_dir_names()`
# classify each entry as file-vs-directory by whether its last segment contains a
# dot. Every entry below obeys that (`generated` is the only directory, and it
# carries no dot), but a *dotted directory* added here would be read as a file
# and emitted as `--exclude=<name>` instead of being pruned as a tree. Put a
# dotted directory in SEARCH_EXCLUDE_DIRS below, which is taken verbatim.
DIFF_EXCLUDES = (
    "pnpm-lock.yaml",
    "Cargo.lock",
    "sdk/ts/src/generated",
    "sdk/rs/src/generated",
    "sdk/idl/dropset.json",
    # The Grafana dashboard SQL mirror, emitted by
    # `market-data/grafana/tools/dashboard_sql.py` from the dashboard JSON.
    # Machine-authored, and gated by `make dashboard-sql-check` (its own
    # regeneration check), so reviewing it by eye adds nothing — and it is
    # one file per panel, so it would otherwise swamp the diff the lenses read.
    # The JSON it is generated FROM stays in the diff, which is where a query
    # change should be reviewed.
    "market-data/grafana/sql",
    # The conformance vectors, emitted by the committed generators and gated by
    # `make check-conformance-vectors` — generated output in exactly the sense the
    # entries above are, and reviewing their diff by eye adds nothing.
    #
    # On a vectors PR the omission dominated the fan-out: a 5783-line diff of
    # which ~3460 lines were regenerated vector JSON, so even the `--split` tests
    # slice came out at 4872 lines and the category split could not isolate the
    # 1532 lines of hand-written material either. The two lenses handed the full
    # diff were the two most expensive of that review, at 2.6-2.9x the cheapest,
    # and both had been told to "skim past" the JSON — prompt discipline standing
    # in for a slice that should not have contained it.
    "sdk/conformance",
)

# Directories a recursive source search must never descend into. These are
# *not* in DIFF_EXCLUDES because `git diff` never shows them — they're
# gitignored or VCS internals — but `grep -r` walks them happily and does not
# honor gitignore, so a hoisted grep that omits them is unusable in this repo
# (`target/` alone is multi-GB). `--print-grep-excludes` emits these together
# with the generated families, since a search needs both lists.
SEARCH_EXCLUDE_DIRS = (
    ".git",
    "node_modules",
    "target",
    ".next",
    "dist",
    "__pycache__",
    # Tool caches. These store content-addressed blobs of the very source being
    # searched, so a symbol sweep hits each match twice — once in the file and
    # once in the cache — which is how `.ruff_cache` turned up in a real sweep
    # for a tool's callers.
    ".ruff_cache",
    ".pytest_cache",
    ".mypy_cache",
    # Live worktrees, which sit under the base repo's `.claude/worktrees/` and
    # are each a *full checkout of this same repo*. Searching from the base
    # repo therefore returns every match once per live worktree: one measured
    # scheduler session paid ~10.7k across two sweeps that were ~6x duplicated.
    # A worktree's own session searches its own root, so nothing is lost by
    # pruning the tree here.
    "worktrees",
    # A session's scratch directory (`.claude/scratch/`, `scratch_path.py`):
    # the review diff and the lens briefs quote the very patterns a review
    # searches for, so a prose sweep would match each one again there.
    "scratch",
)

# Which kind a changed path is (``slice_for``) — docs, tests or source. Ordered
# most-specific-first: a path is classified by the first list it matches, so
# `docs/x.md` is docs and `sdk/rs/tests/y.rs` is tests even though both would
# also match a broader rule below them.
# `decks/` is narrowed to its PROSE rather than listed as a whole tree. The
# whole tree was on the wrong side of this module's own stated rationale — that
# everything unmatched is source, because a misfiled source file is a *missed
# review* while a misfiled doc is only a wasted read. Listing `decks/**`
# traded the safe failure for the unsafe one across a package: one diff of six
# `.tsx` / `.ts` / `.css` files carrying state, effects, URL parsing and a
# third-party selector produced `source: 0 lines` / `docs: 224 lines`, so the
# correctness, security and style lenses were each handed an **empty file** and
# the run had to notice and pass them the full diff instead. A slide-heavy deck
# component now lands in source, which costs a lens a little prose to read.
DOCS_PATTERNS = (
    "**/*.md",
    "docs/**",
    "decks/**/*.md",
    "**/*.mdx",
)

# File-level test patterns only. Rust's convention puts unit tests *inline* in
# the source file under `#[cfg(test)]`, so those are found by region instead
# (`rust_test_ranges`), and a hunk reaching one counts toward `test_shape`.
TESTS_PATTERNS = (
    "**/tests/**",
    "**/test_*.py",
    "**/*_test.rs",
    "**/*.test.ts",
    "**/*.test.tsx",
    "**/*.spec.ts",
    "sdk/conformance/**",
)

# A mirror of the ``code`` filter in .github/workflows/test.yml, which runs with
# ``predicate-quantifier: every`` — so a diff whose every path matches one of
# these makes all four Tests jobs pass in seconds as path-filtered no-ops, and
# running the Rust suites locally mirrors nothing.
#
# Drift here is silent and its only symptom is wasted wall-clock: the list once
# omitted the frontend workflow file, so a PR touching it got a false
# runs-Rust-suites verdict and `review-pr` ran the 20-to-40-minute local suite to
# mirror a CI job that was never going to run. ``tests/test_review_diff.py`` now
# asserts parity against the workflow itself, which is what makes the next drift
# loud instead — the freshness lens is a second check, not the first.
CODE_FILTER_EXCLUDES = (
    "frontend/**",
    "decks/**",
    "brand-assets/**",
    "docs/**",
    "**/*.md",
    "sdk/ts/**",
    "sdk/codama/**",
    ".claude/**",
    ".github/workflows/admin-localnet.yml",
    ".github/workflows/explorer-image.yml",
    ".github/workflows/frontend.yml",
    ".github/workflows/lint.yml",
    ".github/workflows/node-image-build.yml",
    ".github/workflows/node-image.yml",
    ".github/workflows/node-staging.yml",
    ".github/workflows/node-version.yml",
    ".github/workflows/program-image.yml",
    ".github/workflows/sdk.yml",
    ".github/workflows/semantic-pr.yml",
    ".github/workflows/token-icon-audit.yml",
    ".github/scripts/**",
    "pnpm-lock.yaml",
    "pnpm-workspace.yaml",
    "cfg/**",
    ".gitignore",
    "infra/aws/**",
    "market-data/grafana/**",
)

# Where that filter actually lives, for the parity test.
TESTS_WORKFLOW = ".github/workflows/test.yml"

# The sources each committed generated artifact is built from. A diff touching
# none of these cannot have staled any of them, so the three regeneration gates
# are provably no-ops:
#   programs/**                      -> sdk/idl/dropset.json  (anchor idl build)
#   sdk/idl/**, sdk/codama/**        -> the TS + Rust clients (codama)
#   sdk/math-core/**, sdk/interface/** -> sdk/conformance/*.json (generators)
GENERATION_INPUTS = (
    "programs/**",
    "sdk/idl/**",
    "sdk/codama/**",
    "sdk/math-core/**",
    "sdk/interface/**",
)


def is_program_test(path: str) -> bool:
    """Whether ``path`` is a program's integration test (``programs/*/tests/**``).

    Those tests link the built ``.so`` but are never compiled into it, so the
    IDL build never reads them: a test-only change under ``programs/`` cannot
    stale any generated artifact. Spelled as a segment check because the
    path-filter shapes :func:`review_tier.matches` supports have no
    mid-pattern ``*``.
    """
    parts = path.split("/")
    return len(parts) > 3 and parts[0] == "programs" and parts[2] == "tests"


class ReviewDiffError(Exception):
    """A user-facing failure: surfaced to stderr, exits non-zero."""


def touches_generation_input(paths) -> bool:
    """Whether any path is a source a committed generated artifact is built from.

    Exported because ``rebase_overlap.py`` asks the same question of a *base
    delta* rather than a review diff. Sharing the **predicate**, not just
    :data:`GENERATION_INPUTS`, is the point: two copies of the ``any(...)`` can
    drift the moment either grows a qualifying clause, and both callers use the
    answer to license skipping an expensive regeneration gate. A program's
    integration tests (:func:`is_program_test`) are carved out of
    ``programs/**`` here, so both callers inherit the exclusion.
    """
    return any(
        matches_any(p, GENERATION_INPUTS) and not is_program_test(p) for p in paths
    )


def touches_ci_code(paths) -> bool:
    """Whether any path falls outside CI's ``code`` path filter.

    The companion to :func:`touches_generation_input`, shared for the same
    reason — note the inverted sense (a path is relevant when it does *not*
    match an exclude), which is exactly the kind of detail a second copy gets
    wrong.
    """
    return any(not matches_any(p, CODE_FILTER_EXCLUDES) for p in paths)


#: Paths a `cargo` build or test can actually reach. Deliberately a positive
#: list, unlike `CODE_FILTER_EXCLUDES`: the question here is "can this diff move
#: a Rust suite's result", which is answered by what the build *consumes*, not by
#: what CI's filter happens not to exclude.
#: Note this is deliberately NOT "Rust source" — a Rust suite's result also moves
#: with the DATA it reads, and a source-only list would license skipping the one
#: suite such a diff can break. The migration fence tests are Rust tests whose
#: input is `.sql`; the conformance gate replays committed vector JSON; cargo
#: consumes `.cargo/config.toml` on every invocation; and the root
#: `clippy.toml` moves the clippy result.
RUST_REACHABLE = (
    "**/*.rs",
    "**/Cargo.toml",
    "Cargo.lock",
    "rust-toolchain.toml",
    "**/build.rs",
    "**/*.s",
    # Data inputs a Rust suite reads. Omitting these made the skip the flag
    # licenses unsound for exactly the diffs most able to break a suite.
    "**/migrations/**",
    "sdk/conformance/**",
    ".cargo/config.toml",
    "clippy.toml",
)


def rust_is_reachable(paths) -> bool:
    """Whether any path in the diff is reachable from the Rust build.

    **This is a different question from `touches_ci_code`, and conflating them
    misfires in both directions.** That flag mirrors CI's path filter — "will CI
    run the suites" — and is fail-open by design; it does not answer "can this
    diff change the suites' outcome", which is the only thing local mirroring
    buys.

    Measured on one 45-file diff with **zero** Rust files: `runs_rust_suites`
    read true solely because `.dockerignore` is not on the test workflow's
    exclude list — correctly, since it affects the Docker build context — and the
    session ran both Rust suites against what was effectively the base's code,
    where they could not have failed. That misfire is common rather than exotic:
    the flag reads true for any diff touching the dockerignore, a Makefile, or
    any non-Rust path the filter does not exclude.

    So a caller mirroring CI's Rust suites should skip when this is ``False``
    even though `runs_rust_suites` is ``True``, and record the skip with its
    reason. The inverse half of the same principle — run a cheap check the diff
    *can* break even when it misses an enumerated trigger list — is a judgement
    the skill still makes, since it spans checks this tool does not model.

    **The list covers DATA inputs, not only Rust source, and that is the part
    worth stating.** A source-only list reads as complete and is not: a
    migration-only diff, or a conformance-vectors regeneration, moves a Rust
    suite's result while touching no ``.rs`` file at all — so it would have read
    ``False`` here and, per the rule above, skipped the only suite it could
    break. Anything else a Rust test reads as a fixture belongs here too; when in
    doubt, add it, because the failure direction of an over-broad entry is a
    suite that runs unnecessarily.
    """
    return any(matches_any(p, RUST_REACHABLE) for p in paths)


#: Paths the assembly fast path's offsets move with. `make test` runs
#: `asm_parity` too, but that target SKIPS silently when the reference build
#: (`dropset_ref.so`) is absent, so a green `make test` on a relayout is
#: vacuous; only `make test-parity` builds the oracle and refuses to skip.
ASM_PARITY_INPUTS = (
    "programs/dropset/src/asm/**",
    "programs/dropset/src/asm_offsets.rs",
    "programs/dropset/src/state/market/layout.rs",
)

#: Trees whose Python tests `make tools-tests` runs — the lint workflow's step,
#: which no path filter skips. The Grafana mirror is here because its
#: dashboard checks live among the tool tests, and ``infra/aws/sql/`` because
#: its render-script tests do (``tools-tests-infra``).
TOOLS_TESTS_INPUTS = (
    ".claude/tools/**",
    ".claude/hooks/**",
    ".claude/scripts/**",
    ".github/scripts/**",
    "infra/aws/sql/**",
    "keys/**",
    "market-data/grafana/**",
)


#: The frontend manifest, whose ``packageManager`` pin a tools test resolves
#: on the real tree.
FRONTEND_PIN_FILES = ("frontend/package.json",)

#: The ``cfg/`` files only an ungated lint hook or a ``.claude/tools`` tool
#: reads, so a change to one reaches the ungated Lint job and the tools tests
#: alone: the CI mirror manifest, the skill-size and pointer-budget
#: baselines, and the linters' own configs. The remote ``tools`` class claims
#: them (``ci_mirror_check.REMOTE_CLASSES``) so a change to one alone stays
#: off the reach action's ``unclaimed`` filter. ``cfg/pre-commit-lint.yml`` is
#: not one: it sets the clippy and rustdoc hooks the rust class runs, so it
#: stays unclaimed.
TOOL_CFG_FILES = (
    "cfg/ci-mirror.json",
    "cfg/cspell.yml",
    "cfg/markdownlint.yml",
    "cfg/pointer-budget-baseline.json",
    "cfg/sqlfluff-dashboards.cfg",
    "cfg/sqlfluff.cfg",
    "cfg/taplo.toml",
    "cfg/yamllint.yml",
)

#: The frontend type checks' and the decks build's sources (the decks build
#: reads brand images): the local gate's ``frontend`` class and CI's remote
#: one alike (``ci_reach.FRONTEND_PATHS`` is this tuple).
FRONTEND_PATHS = (
    "frontend/**",
    "sdk/ts/**",
    "decks/**",
    "brand-assets/**",
    "pnpm-lock.yaml",
    "pnpm-workspace.yaml",
    "package.json",
)

#: The paths CI's remote ``tools`` class claims, and the files a tools test
#: reads from the real tree that CI reaches by another route: the review's
#: target list and the merge gate both read it (``ci_reach.TOOLS_PATHS`` is
#: this tuple), through :func:`reaches_tools_tests`. It holds every glob of
#: the remote ``tools`` class and ``every`` class
#: (``ci_mirror_check.REMOTE_CLASSES``, whose reach finding enforces both):
#: all of ``.claude/``, ``.github/scripts/``, the Grafana tree,
#: ``infra/aws/sql/``, every doc and markdown file, the dictionary, the
#: frontend pin and :data:`TOOL_CFG_FILES`. The rest are ``keys/``, the reach
#: action (the mirror check), ``.gitignore`` (the scratch-path check) and the
#: release tree.
TOOLS_TESTS_REACH = (
    *TOOLS_TESTS_INPUTS,
    *FRONTEND_PIN_FILES,
    *TOOL_CFG_FILES,
    ".claude/**",
    "docs/**",
    "**/*.md",
    "cfg/dictionary.txt",
    ".github/actions/reach/action.yml",
    ".gitignore",
    "programs/dropset/release/**",
)


def reaches_tools_tests(path: str) -> bool:
    """Whether CI's ``Lint (tools-tests)`` runs for a change to ``path``: a
    :data:`TOOLS_TESTS_REACH` path, or one no remote class claims (neither
    :data:`RUST_REACHABLE`, :data:`FRONTEND_PATHS` nor the tools reach),
    which the reach action's ``unclaimed`` filter sends to every class. So a
    template under ``infra/aws/``, the ``Makefile`` or a workflow runs the
    tools tests here as it does in CI."""
    if matches_any(path, TOOLS_TESTS_REACH):
        return True
    return not matches_any(path, (*RUST_REACHABLE, *FRONTEND_PATHS))


#: How many paths a target's reason names before summarizing the rest.
REASON_PATHS = 3

#: The attribute an `#[ignore]`d test carries, with or without a reason.
IGNORE_ATTR = "#[ignore"

#: Test files `make test-postgres` filters out of its crates. Empty while the
#: target filters none; mirror a file-level filter here when one is added.
POSTGRES_TEST_EXCLUDES: tuple[str, ...] = ()

#: The Makefile variable that owns `make test-postgres`'s crate selection.
POSTGRES_TEST_CRATES_VAR = "POSTGRES_TEST_CRATES"

_PACKAGE_NAME_RE = re.compile(r"""^\s*name\s*=\s*["']([^"']+)["']""", re.MULTILINE)


def package_name(cargo_toml: str) -> str | None:
    """The ``name`` in a manifest's ``[package]`` table, or ``None``.

    Read from that table only: a ``[[bin]]`` or ``[lib]`` table also carries a
    ``name``, and in this tree one often precedes ``[package]``.
    """
    match = re.search(
        r"^\[package\][ \t]*(?:#[^\n]*)?$(.*?)(?=^\[|\Z)", cargo_toml, re.M | re.S
    )
    if not match:
        return None
    name = _PACKAGE_NAME_RE.search(match.group(1))
    return name.group(1) if name else None


def makefile_logical_lines(makefile: str) -> list[str]:
    """The Makefile's lines with backslash continuations joined."""
    return re.sub(r"\\\n[ \t]*", " ", makefile).splitlines()


def makefile_variable(makefile: str, name: str) -> list[str] | None:
    """The words of a simple ``name := …`` (or ``=``) assignment, or ``None``.

    A trailing ``#`` comment is not part of the value, so its words are never
    read as list entries.
    """
    for line in makefile_logical_lines(makefile):
        match = re.match(rf"^{re.escape(name)}\s*:?=(.*)$", line)
        if match:
            return match.group(1).split("#", 1)[0].split()
    return None


def postgres_test_roots(root: Path | None = None) -> tuple[str, ...]:
    """What `make test-postgres` selects: the tree of each crate the Makefile's
    `POSTGRES_TEST_CRATES` names, as `<dir>/**` globs.

    Read from the Makefile and the tracked manifests on every run, never a
    hand-kept mirror: the mirror stayed empty after the list named a crate, so
    an added file of Docker-gated tests resolved no Postgres target. An ignored
    test outside this set runs in no CI job, so its change triggers nothing. A
    missing Makefile or variable, or a name no manifest declares, selects
    nothing; `postgres_ci_wiring.py` keeps the target itself honest. Only the
    plain `:=` / `=` line is read, so a crate added by `+=` is missed here and
    reported by that hook, which reads the same line.
    """
    root = root or repo_root()
    try:
        makefile = (root / "Makefile").read_text(encoding="utf-8")
    except OSError:
        return ()
    names = set(makefile_variable(makefile, POSTGRES_TEST_CRATES_VAR) or ())
    if not names:
        return ()
    manifests = _git(
        ["ls-files", "-z", "--full-name", "--", ":(top,glob)**/Cargo.toml"],
        cwd=root,
    )
    roots = []
    for rel in sorted(p for p in manifests.split("\0") if p):
        try:
            text = (root / rel).read_text(encoding="utf-8")
        except OSError:
            continue
        if package_name(text) in names:
            crate = posixpath.dirname(rel)
            roots.append(f"{crate}/**" if crate else EVERY_PATH)
    return tuple(roots)


#: The root a crate at the repo root selects. `matches_any` reads a bare `**`
#: as a literal path, never as "everything", so it is matched by equality.
EVERY_PATH = "**"


def ignored_test_files(paths, read=None, roots=None) -> list[str]:
    """The changed `.rs` files under `make test-postgres`'s selection whose
    post-image holds an `#[ignore]`d test.

    Every other local Rust target skips ignored tests, so a change to one can
    otherwise only ever fail in CI's Tests (Postgres) job. Keyed on the FILE,
    not on the attribute line: editing an ignored test's body leaves the
    attribute untouched, and the over-broad direction costs one suite run. The
    post-image is what is read, so an added file and a modified file gaining
    its first ignored test both count. ``roots`` defaults to
    :func:`postgres_test_roots`, and the default read resolves each path
    against the repo root, so a run from a subdirectory reads the same files.
    """
    rs = [p for p in paths if p.endswith(".rs")]
    if not rs:
        return []
    if read is None or roots is None:
        root = repo_root()
        if read is None:

            def read(p: str) -> str | None:
                return _read_post_image(str(root / p))

        if roots is None:
            roots = postgres_test_roots(root)
    every = EVERY_PATH in roots
    return sorted(
        p
        for p in rs
        if (every or matches_any(p, roots))
        and p not in POSTGRES_TEST_EXCLUDES
        and IGNORE_ATTR in (read(p) or "")
    )


def resolve_targets(
    runs_rust_suites: bool,
    rust_reachable: bool,
    rust_fixture_hits: list[str],
    parity_hits: list[str],
    ignored_hits: list[str],
    tools_hits: list[str],
) -> list[dict]:
    """The step-11 suite list: every target, whether to run it, and why.

    One entry per target, in run order, each ``{"target", "run", "reason"}``;
    the reason is what the review summary records for a skip. `make test`
    stays first by habit only: `make test-no-teardown` now restores the
    default-feature build it replaces, so the old order trap is gone. What stays the session's
    judgement is outside this list: the CI-mirror carve-out for a
    `.github/**`-only diff, and running a cheap check some changed path
    reaches although no flag names it.
    """

    def named(paths):
        # Capped: `--gate-only` carries this list, and its promise is a payload
        # bounded whatever the branch's size.
        shown = ", ".join(paths[:REASON_PATHS])
        extra = len(paths) - REASON_PATHS
        return f"{shown} and {extra} more" if extra > 0 else shown

    if rust_fixture_hits:
        rust = (True, f"a Rust test reads {named(rust_fixture_hits)}")
    elif not runs_rust_suites:
        rust = (
            False,
            "every path is outside CI's code filter, so the PR's Tests job "
            "no-ops (the merge queue still runs it)",
        )
    elif not rust_reachable:
        rust = (False, "no path a cargo build consumes changed")
    else:
        rust = (True, "the diff reaches the Rust build")

    def entry(target, run, reason):
        return {"target": target, "run": run, "reason": reason}

    def gated(target, hits, why_run, why_skip):
        if hits:
            return entry(target, True, f"{why_run}: {named(hits)}")
        return entry(target, False, why_skip)

    return [
        entry("make test", *rust),
        entry("make test-no-teardown", *rust),
        gated(
            "make test-parity",
            parity_hits,
            "the asm offsets moved, and `make test` skips asm_parity without "
            "the oracle",
            "no asm offset input changed",
        ),
        gated(
            "make test-postgres",
            ignored_hits,
            "a file with an #[ignore]d test changed, which the targets above skip",
            "no file with an #[ignore]d test changed",
        ),
        entry(
            "pnpm --filter @dropset/sdk test",
            True,
            "the suite is node-only and cheap, so it runs whatever changed",
        ),
        gated(
            "make tools-tests",
            tools_hits,
            "a path CI's tools-tests reach claims changed",
            "no path CI's tools-tests reach claims changed",
        ),
    ]


#: A Rust ``include_str!`` / ``include_bytes!`` naming a path literal. The target
#: routinely sits on a *following* line in this repo, so the whitespace classes
#: deliberately span newlines; the literal itself may not.
#:
#: **A raw string (``include_str!(r"…")``) is NOT matched**, and the omission is
#: silent in the direction the scan exists to close, so it is named rather than
#: left to be discovered. A computed ``concat!(env!("CARGO_MANIFEST_DIR"), …)``
#: target is caught by :data:`_MANIFEST_RE` instead.
#:
#: The reverse case is benign: this also matches an ``include_str!("…")`` written
#: inside a doc-comment code span, which costs at most one unnecessary suite run.
_INCLUDE_RE = re.compile(r'include_(?:str|bytes)!\s*\(\s*"([^"\n]+)"')

#: A path composed onto the crate root:
#: ``concat!(env!("CARGO_MANIFEST_DIR"), "/../frontend/lib/data")``. This is the
#: shape a test that reads a fixture **at runtime** uses, and the compile-time
#: scan above cannot see it: the read itself takes a variable
#: (``fs::read_to_string(path)``), so the only literal to key on is where the
#: path is built. The target may name a directory that the test joins a file
#: name onto, which is why hits are matched by path prefix.
#:
#: Matching the composition rather than the read is wider than "fixtures": a
#: generator writing to a manifest-relative path matches too. That is the benign
#: direction — one unnecessary suite run. The unmatched shape is a
#: ``PathBuf::from(env!("CARGO_MANIFEST_DIR")).join(…)`` chain, whether its
#: tail is a variable or a literal (``sdk/rs/tests/program_id.rs`` joins
#: ``"../.."`` then a variable); it reads as "no fixture", not "cannot tell".
_MANIFEST_RE = re.compile(r'env!\s*\(\s*"CARGO_MANIFEST_DIR"\s*\)\s*,\s*"([^"\n]+)"')

#: A runtime read of a bare string literal. ``cargo test`` runs each test binary
#: with the crate root as its working directory, so the literal resolves there,
#: the same as a :data:`_MANIFEST_RE` target.
_READ_LITERAL_RE = re.compile(r'fs::read(?:_to_string)?\s*\(\s*"([^"\n]+)"')


def repo_root() -> Path:
    """The top of the working tree — the worktree's own root, not the base repo."""
    return Path(_git(["rev-parse", "--show-toplevel"]).strip())


def tracked_rust_sources() -> list[str]:
    """Every tracked ``.rs`` path, repo-relative, from any cwd inside the repo.

    ``--full-name`` plus a ``:(top,glob)`` pathspec is what makes the result
    cwd-independent, matching how :func:`write_diff` addresses paths.
    """
    out = _git(["ls-files", "-z", "--full-name", "--", ":(top,glob)**/*.rs"])
    return [p for p in out.split("\0") if p]


def manifest_dir(src: str, root: Path, has_file=None) -> str:
    """The repo-relative directory of the crate ``src`` belongs to.

    The nearest ancestor holding a ``Cargo.toml``, which is what
    ``CARGO_MANIFEST_DIR`` names at build time and what ``cargo test`` uses as a
    test's working directory. A file under no crate falls back to the repo root.

    ``has_file`` answers "does this repo-relative path exist?" and defaults to
    the working tree under ``root``; a scan of another ref passes that ref's.
    """
    if has_file is None:

        def has_file(rel: str) -> bool:
            return (root / rel).is_file()

    d = posixpath.dirname(src)
    while d:
        if has_file(f"{d}/Cargo.toml"):
            return d
        d = posixpath.dirname(d)
    return ""


def _repo_relative(base: str, target: str) -> str | None:
    """``target`` joined onto ``base`` and normalized, or ``None`` if it escapes.

    One that escapes the worktree is dropped rather than reported: it cannot be a
    diff path, so it could only ever be a false hit.
    """
    if posixpath.isabs(target):
        return None
    resolved = posixpath.normpath(posixpath.join(base, target))
    # A path COMPONENT test, not a string prefix: a bare `startswith("..")`
    # also drops a legitimate `..data/x.yml` at the repo root.
    if resolved == ".." or resolved.startswith("../"):
        return None
    return resolved


def rust_test_fixtures(
    sources: list[str] | None = None,
    root: Path | None = None,
    read=None,
    has_file=None,
) -> dict[str, list[str]]:
    """Map each path a Rust file reads as a fixture to the files that read it.

    Two families of read, resolved by two different rules:

    * **compile-time** — ``include_str!`` / ``include_bytes!``, resolved
      relative to the **including file's directory**, which is Rust's own rule;
    * **runtime** — a ``CARGO_MANIFEST_DIR``-composed path, or an
      ``fs::read`` / ``fs::read_to_string`` of a bare literal, both resolved
      relative to the **crate root** (:func:`manifest_dir`).

    The runtime family was a blind spot until 2026-09-25: a diff confined to the
    frontend currency roster read as Rust-unreachable with zero hits, which
    licenses skipping both Rust suites, while the maker-bot config test and the
    TUI market test both read that roster at runtime. An additive edit passed
    them; an edit to an existing entry's decimals would have gone green on the PR
    path and been dequeued by the merge queue.

    This is **derived by scanning, not enumerated**, and that is the whole point.
    :data:`RUST_REACHABLE` is a hand-kept glob list, so it cannot learn that a
    test started reading a new fixture — and the resulting blind spot is silent in
    the one direction that costs a merge. A diff whose every path CI's ``code``
    filter excludes makes all four Tests jobs pass in seconds as no-ops, while
    the merge queue runs the **full** suite against the merged result; if one of
    those excluded paths is compiled into a Rust test by ``include_str!``, the
    only signal is a dequeue.

    Measured (2026-09-11): the ENG-1308 dashboard PR was confined to
    ``market-data/grafana/**`` and docs — every path excluded, all four PR-side
    Tests jobs green — and the merge group dequeued it on one real failure,
    because a ``market-data/tests/`` agreement test read the dashboard as a
    venue's supported-widths source.

    The scan over this tree finds **48** fixtures, **31** of which
    :data:`RUST_REACHABLE` does not match, and they split into two failure classes
    rather than one:

    * ``infra/localnet/docker-compose.yml`` was then CI-**excluded** (the filter
      dropped all of ``infra/**``) and pulled in by three Rust files at the
      time, two of them tests. This is the dequeue class exactly: a diff confined to it made
      every Tests job a no-op while the merge queue compiled it into the full
      suite. The filter now excludes only ``infra/aws/**``; the scan still
      guards the next excluded tree a test starts reading.
    * The other thirty are CI-*visible* but still unmatched — every
      ``*/queries/*.sql`` a store module compiles in, ``sdk/idl/dropset.json``,
      and the ``Makefile``. For these ``runs_rust_suites`` is true while
      ``rust_reachable`` was false, so the documented "skip when unreachable" rule
      skipped a **local** suite that CI was about to run against the very file the
      diff changed.

    So folding the scan into ``rust_reachable`` closes a broader hole than the one
    that motivated it, and both halves fail in the same silent direction.

    ``read`` maps a source path to its text (``None`` when unreadable) and
    ``has_file`` answers whether a path exists (for :func:`manifest_dir`); both
    default to the working tree. :func:`measure_drift` passes the pair for the
    base ref, so a reader inside a crate that exists only there resolves
    against that crate.
    """
    if sources is None:
        sources = tracked_rust_sources()
    if root is None:
        root = repo_root()
    if read is None:

        def read(src: str) -> str | None:
            return _read_post_image(str(root / src))

    fixtures: dict[str, list[str]] = {}

    def record(resolved: str | None, src: str) -> None:
        if resolved is None:
            return
        including = fixtures.setdefault(resolved, [])
        if src not in including:
            including.append(src)

    for src in sources:
        text = read(src)
        if text is None:
            continue
        base = posixpath.dirname(src)
        for target in _INCLUDE_RE.findall(text):
            record(_repo_relative(base, target), src)
        composed = _MANIFEST_RE.findall(text)
        literals = _READ_LITERAL_RE.findall(text)
        if composed or literals:
            crate = manifest_dir(src, root, has_file)
            # A composed tail conventionally starts with `/`, which separates it
            # from the manifest dir rather than making it absolute. A read
            # literal gets no such allowance: `/etc/x` really is absolute.
            for target in composed:
                record(_repo_relative(crate, target.lstrip("/")), src)
            for target in literals:
                record(_repo_relative(crate, target), src)
    return {target: sorted(paths) for target, paths in fixtures.items()}


def fixture_hits(paths, fixtures: dict[str, list[str]]) -> list[str]:
    """The ``paths`` a fixture names, either exactly or as a directory under it.

    A runtime read often composes a directory and joins the file name on at run
    time (``format!("{dir}/{name}")``), so a fixture key can be a directory.
    """
    return sorted(
        p for p in paths if any(p == key or p.startswith(key + "/") for key in fixtures)
    )


def slice_for(path: str) -> str:
    """The kind of a changed path: ``docs``, ``tests`` or ``source``.

    Docs is checked before tests so a markdown file under a ``tests/`` tree reads
    as docs, and everything unmatched is source — the default a reviewer wants,
    since a misfiled source file is a missed review while a misfiled doc is only
    noise. The tier, the gates, the crate rollup and step 9's artifact gate all
    read it.
    """
    if matches_any(path, DOCS_PATTERNS):
        return "docs"
    if matches_any(path, TESTS_PATTERNS):
        return "tests"
    return "source"


def is_generated(path: str) -> bool:
    """Whether ``path`` lies in an excluded generated family."""
    return any(path == e or path.startswith(e + "/") for e in DIFF_EXCLUDES)


# The single bucket every repository-root file shares. Angle brackets keep it
# from ever colliding with a real directory name.
ROOT_TREE = "<root>"


def crate_of(path: str) -> str:
    """The top-level tree a changed path belongs to.

    A coarse stand-in for "crate": the first path segment, which is what the
    workspace layout makes it (``programs/…``, ``sdk/rs/…``, ``feeds/…``). It
    exists to answer *how many trees does this diff span*, not to resolve a
    Cargo package, so a coarse answer is the right one.

    **A repository-ROOT file is not a tree, and treating it as one defeated the
    metric.** `Makefile` and `Cargo.toml` have no first segment, so returning
    the path itself made each root file its own "crate" and a diff touching two
    of them read as spanning two crates. Measured on the very diff that added
    this function: `cfg/dictionary.txt` and `.claude/**` gave `code_crates: 2`,
    where one of the two was a two-line dictionary entry — the same
    over-escalation the rollup was written to stop, arriving through the
    denominator instead of the numerator. Root files therefore share one
    bucket.
    """
    head, sep, _ = path.partition("/")
    if not sep:
        return ROOT_TREE
    return head or ROOT_TREE


def crate_rollup(files) -> dict:
    """``{crate: {"source": n, "docs": n, "tests": n, "has_source": bool}}``.

    Why this exists: the review tier's multi-crate trigger weighed the
    **presence** of a second crate rather than what changed in it, so a
    seven-line docs-only change in a second tree escalated a diff to the full
    fan-out. `--split` already separates docs from source per file; what was
    missing was the per-crate rollup that turns that into a predicate.

    Note **docs-only** above means a docs *path* — a `.md` file, or anything
    under `docs/**`. It used to read "doc-comment fix", which the bound below
    contradicts four lines later: a `///` comment lives in a `.rs` file, so it
    classifies as source and still escalates. Stating the motivating case as
    the tool actually decides it matters more than it sounds, because a reader
    tiering a diff takes that sentence as license and then the tool disagrees.

    ``has_source`` is the field a tier decision wants: a crate with no source
    **or test** changes at all should not count toward "spans crates". Note the
    deliberate asymmetry — this discounts such a crate from the *crate count*
    and nothing else. The change is still fully reviewed (one such seven-line
    doc fix was itself a real finding from an earlier PR that had gone stale),
    so the docs and completeness lenses must still see it.

    **Tests count as code.** This was `source > 0` alone, which discounted a
    crate whose only change was to its tests — and a second crate's test change
    is exactly the kind of cross-tree coupling the multi-crate trigger exists
    to catch. The docstring justified the discount for the *docs* case only, so
    excluding tests was scope the rationale never covered, and it failed open on
    the tier decision. Docs remain the only discounted slice.

    **The bound, stated rather than papered over:** this classifies by PATH,
    so it catches a crate whose changes are non-code *files* and not a crate
    whose `.rs` changes happen to be entirely doc comments. Line-level
    classification is not computed here, so a doc-comment-only source change
    still reads as source. That is the conservative direction — it over-counts
    crates rather than under-reviewing one — and closing it would need a
    line-level pass this tool does not do.
    """
    rollup: dict[str, dict] = {}
    for entry in files:
        path = entry["path"] if isinstance(entry, dict) else str(entry)
        changes = entry.get("changes", 0) if isinstance(entry, dict) else 0
        bucket = rollup.setdefault(crate_of(path), {"source": 0, "docs": 0, "tests": 0})
        bucket[slice_for(path)] += max(1, changes)
    for bucket in rollup.values():
        bucket["has_source"] = bucket["source"] > 0 or bucket["tests"] > 0
    return rollup


def _git(args: list[str], cwd: Path | None = None) -> str:
    """Run a read-only git command and return its stdout, or raise."""
    try:
        completed = subprocess.run(
            ["git", *args],
            cwd=str(cwd) if cwd else None,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            errors="replace",
            check=False,
        )
    except OSError as exc:  # git missing entirely
        raise ReviewDiffError(f"cannot run git: {exc}") from exc
    if completed.returncode != 0:
        detail = (completed.stderr or "").strip() or f"exit {completed.returncode}"
        raise ReviewDiffError(f"git {' '.join(args)} failed: {detail}")
    return completed.stdout


def oneline_log(rev_range: str) -> list[str]:
    """``git log <range> --oneline`` as a list of ``<sha> <subject>`` lines."""
    out = _git(["log", rev_range, "--oneline"])
    return [line for line in out.splitlines() if line.strip()]


def changed_files(rev_range: str) -> list[str]:
    """``git diff --name-only <range>``, as a sorted list of repo-relative paths.

    ``--no-renames`` is not optional here. Rename detection is **on by default**
    and reports only the destination path, so a base delta that renamed
    ``sdk/a.rs`` to ``sdk/b.rs`` would yield ``{sdk/b.rs}`` while a branch still
    editing ``sdk/a.rs`` yields ``{sdk/a.rs}`` — an empty intersection, and an
    overlap check cheerfully reporting "disjoint" for the single delta shape most
    likely to have silently dropped the branch's edits. Disabling detection
    surfaces both sides of a rename as changed paths, which is what an overlap
    question actually wants.
    """
    out = _git(["diff", "--no-renames", "--name-only", rev_range])
    return sorted({line.strip() for line in out.splitlines() if line.strip()})


def parse_numstat_z(text: str) -> list[dict]:
    """Parse ``git diff --numstat -z`` into ``[{path, changes}]``, path-sorted.

    ``--numstat`` is used rather than ``--stat`` because it is machine-readable:
    counts in decimal with a raw path, no column padding. **``-z`` is not
    optional**, and this parser only accepts that form. Without it git renders a
    rename as one *pretty* field — ``{infra/aws => cfg}/x.yaml`` — which begins
    with ``{`` and so matches none of the real path prefixes the gates key on;
    a rename that moved a generation input between trees would then read as
    ``runs_artifact_gates: false`` and silently skip the conformance gate. Plain
    output also *quotes* non-ASCII paths (``"na\\303\\257ve dir/f.md"``), quote
    characters and octal escapes included. ``-z`` fixes both.

    The ``-z`` layout is NUL-separated and unambiguous::

        "3\\t4\\tplain/path"        one field: counts and path, tab-separated
        "-\\t-\\tbinary/path"       a binary file reports "-" for both counts
        "0\\t0\\t", "old", "new"    a rename: EMPTY path, then two path fields

    So a rename is detected by the trailing-empty path field, and the two
    following fields are its source and destination; the **destination** is what
    a review cares about. A binary file still changed, so it lands with
    ``changes: 0`` rather than being dropped.
    """
    fields = text.split("\0")
    if fields and fields[-1] == "":
        fields.pop()

    files: list[dict] = []
    i = 0
    while i < len(fields):
        parts = fields[i].split("\t")
        if len(parts) < 3:
            i += 1
            continue
        added, deleted, path = parts[0], parts[1], parts[2]
        if path == "":
            # Rename/copy: consume this record plus its source and destination.
            if i + 2 >= len(fields):
                break  # truncated trailer — nothing trustworthy left to read
            path = fields[i + 2]
            i += 3
        else:
            i += 1
        changes = 0
        for count in (added, deleted):
            if count.isdigit():
                changes += int(count)
        files.append({"path": path, "changes": changes})
    files.sort(key=lambda f: f["path"])
    return files


def write_diff(
    base_ref: str,
    out_path: Path,
    only: list[str] | None = None,
    header: str | None = None,
) -> int:
    """Write the excluded review diff to ``out_path``; return its line count.

    ``header`` (see :func:`diff_header`) is written first and not counted; a
    diff with no body is left an empty file.

    The diff is streamed straight to the file, never through the model's
    context. (``review_shape`` later reads it back whole to classify it; a
    review diff is megabytes at most.)

    ``only`` restricts the diff to the given path globs. That is how an oversized
    slice gets subdivided: the review step asks for slices past ~1k lines to be
    broken up, and until this existed ``--split`` could only cut by *category*,
    so 3,156- and 4,148-line source slices went to every lens whole (the
    costliest single agent on one such run took 634.7k of input). The hand-rolled
    alternative was three separate ``git diff`` calls with literal path lists.

    Three deliberate choices:

    * **Three dots, from the merge base.** ``<base>...HEAD`` is the branch's own
      change however far the base has moved since, so a base that advanced
      mid-review can no longer surface as phantom deletions in the diff. The
      two-dot form compared the two tips, which is what made every base move a
      mandatory rebase before any further review.
    * **The excludes are ``:(top,exclude)``, with no positive pathspec.** A bare
      ``"."`` limiter would resolve against the *process* cwd, so running from a
      subdirectory would silently scope the written diff to that subtree while
      the repo-wide ``--numstat`` call disagreed with it. ``top`` anchors each
      exclude at the repo root, and omitting the positive pattern keeps the diff
      repo-wide from anywhere.
    * **Owner-only mode.** A review diff carries whatever the branch changed —
      possibly an added fixture key or a config token — and it lands in a shared
      temp tree, so it gets ``0o600`` for the same reason ``run_quiet.py`` gives
      its captured logs. Truncating an existing ``out_path`` *is* intended: the
      rewrite-every-run behavior is what retires the stale-diff hazard.
    """
    out_path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    pathspec = [f":(top,exclude){p}" for p in DIFF_EXCLUDES]
    if only:
        # Positive limiters are anchored at the repo root for the same reason the
        # excludes are: an unanchored pattern would resolve against the process
        # cwd and silently scope the diff differently depending on where the tool
        # was run from.
        pathspec = [f":(top,glob){p}" for p in only] + pathspec
    try:
        fd = os.open(out_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8", errors="replace") as fh:
            if header:
                fh.write(header)
                fh.flush()
            completed = subprocess.run(
                ["git", "diff", f"{base_ref}...HEAD", "--", *pathspec],
                stdout=fh,
                stderr=subprocess.PIPE,
                text=True,
                errors="replace",
                check=False,
            )
    except OSError as exc:
        raise ReviewDiffError(f"cannot write {out_path}: {exc}") from exc
    if completed.returncode != 0:
        detail = (completed.stderr or "").strip() or f"exit {completed.returncode}"
        raise ReviewDiffError(f"git diff failed: {detail}")
    body = count_lines(out_path) - (header.count("\n") if header else 0)
    if body == 0:
        # An empty diff stays an empty FILE: a lone header would read as content.
        os.truncate(out_path, 0)
    return body


# The captured diff's first line: the fingerprint it was taken at, so the
# spawn check can prove the file on disk is the diff the verdict describes.
DIFF_HEADER_PREFIX = "# review-diff fingerprint="


def diff_header(
    fingerprint: str | None, head: str, only: list[str] | None = None
) -> str | None:
    """The header line for a captured diff, or ``None`` with no fingerprint.

    An ``--only`` diff records its globs as ``only=…``, so a scoped diff that
    lands on the shared ``--out`` path cannot pass the spawn check as the
    whole diff: the fingerprint is always the whole branch's.
    """
    if fingerprint is None:
        return None
    scope = f" only={','.join(only)}" if only else ""
    return f"{DIFF_HEADER_PREFIX}{fingerprint} head={head}{scope}\n"


def read_diff_header(path: Path) -> dict | None:
    """``{"fingerprint", "head", "only"}`` from a captured diff's header, or ``None``."""
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as fh:
            first = fh.readline()
    except OSError:
        return None
    if not first.startswith(DIFF_HEADER_PREFIX):
        return None
    fields = first[len(DIFF_HEADER_PREFIX) :].split()
    if not fields:
        return None
    rest = dict(f.split("=", 1) for f in fields[1:] if "=" in f)
    return {
        "fingerprint": fields[0],
        "head": rest.get("head"),
        "only": rest["only"].split(",") if "only" in rest else [],
    }


def read_diff_fingerprint(path: Path) -> str | None:
    """The fingerprint a captured diff's header records, or ``None``."""
    header = read_diff_header(path)
    return header["fingerprint"] if header else None


# The fingerprint's diff form, pinned against user config: one context line
# (enough to anchor a hunk, so moving an identical block within a file moves
# it, while a base edit two or more lines away drops out), renames as
# delete-plus-add (so a rename moves it), binary payloads (so a binary edit
# does), one algorithm and fixed prefixes (so `diff.*` settings cannot).
FINGERPRINT_DIFF_ARGS = (
    "--no-renames",
    "--no-ext-diff",
    "--no-textconv",
    "--no-color",
    "--no-relative",
    "--binary",
    "-U1",
    "--diff-algorithm=myers",
    "--src-prefix=a/",
    "--dst-prefix=b/",
)

# A hunk header's line numbers and function-context tail both move when the
# base edits elsewhere in the file; the bare marker keeps the hunk boundary.
_HUNK_HEADER_RE = re.compile(rb"^@@ [^@]* @@.*$")


def diff_fingerprint(base_ref: str) -> str | None:
    """A sha256 of the branch's whole review diff, normalized.

    What the enqueue compares against the fingerprint the findings catalogue
    was reviewed against (``wait_for_checks.py --enqueue``). The diff is
    taken in :data:`FINGERPRINT_DIFF_ARGS`'s form with each ``index`` line
    dropped (its blob ids move whenever the base edits the same file) and each
    hunk header reduced to ``@@``. So a re-sign keeps it, and so does a rebase
    whose base changed nothing within a line of this branch's hunks (closer
    fails closed: a spurious refusal, never a missed edit); any edit to the
    branch's own change moves it — whitespace, a rename, a mode change, a
    binary edit and a block moved within its file included. Excluded generated families are not in it: step 9
    regenerates them from inputs that are. Always the full branch: ``--only``
    narrows what a lens reads, never what was reviewed. ``None`` for an empty
    diff.
    """
    pathspec = [f":(top,exclude){p}" for p in DIFF_EXCLUDES]
    diff = subprocess.run(
        [
            "git",
            "diff",
            *FINGERPRINT_DIFF_ARGS,
            f"{base_ref}...HEAD",
            "--",
            *pathspec,
        ],
        capture_output=True,
        check=False,
    )
    if diff.returncode != 0:
        detail = diff.stderr.decode(errors="replace").strip()
        raise ReviewDiffError(f"git diff failed: {detail or diff.returncode}")
    if not diff.stdout.strip():
        return None
    digest = hashlib.sha256()
    for line in diff.stdout.split(b"\n"):
        if line.startswith(b"index "):
            continue
        digest.update(_HUNK_HEADER_RE.sub(b"@@", line) + b"\n")
    return digest.hexdigest()


def count_lines(path: Path) -> int:
    """Line count of a file, read a line at a time so a huge diff stays cheap."""
    total = 0
    with open(path, "r", encoding="utf-8", errors="replace") as fh:
        for _ in fh:
            total += 1
    return total


# The attribute that marks an inline Rust test module.
_CFG_TEST_RE = re.compile(r"^\s*#\[cfg\(test\)\]")


def rust_test_ranges(text: str) -> list[tuple[int, int]]:
    """1-based inclusive line ranges of every ``#[cfg(test)]`` item in ``text``.

    Rust keeps its unit tests **inside the source file**, so a category split
    that keys on the path alone produces a **zero-line tests slice** on a diff
    that is full of test changes. Measured: a 4,351-line Rust diff split to
    exactly zero test lines, so the test-adequacy lens had to read three source
    slices and became that run's costliest agent at 473.6k.

    Brace matching rather than regex-per-line, because a test module contains
    arbitrary nesting. String and char literals are skipped so a ``"}"`` inside
    a test fixture cannot close the module early; line comments are skipped for
    the same reason. Raw strings (``r#"..."#``) are handled too — they are
    common in test fixtures, which is exactly where this runs.

    **A brace-less annotated item ends at its semicolon.** `#[cfg(test)]` also
    guards declarations with no block at all — `#[cfg(test)] mod test_support;`
    and `#[cfg(test)] use …;` are both common, and the repo contains the first.
    Walking forward to "the next `{`" on those swallows whatever braced item
    happens to follow, which routes **production code into the tests slice**.
    So the walk stops at a `;` that closes the item before any brace opens.

    Block comments (``/* … */``) are **not** handled — a `{` inside one still
    counts. Stated rather than claimed otherwise: it needs multi-line state,
    and an unbalanced brace only ever over-claims a range, which errs toward
    tests rather than losing them.
    """
    lines = text.splitlines()
    ranges: list[tuple[int, int]] = []
    index = 0
    while index < len(lines):
        if not _CFG_TEST_RE.match(lines[index]):
            index += 1
            continue
        start = index
        # Walk forward to the first `{` that opens the annotated item, then brace
        # match to its close. An attribute may be followed by more attributes, a
        # doc comment, or the `mod`/`fn` line itself.
        depth = 0
        opened = False
        cursor = index
        while cursor < len(lines):
            depth, opened_here = _scan_braces(lines[cursor], depth)
            opened = opened or opened_here
            if opened and depth <= 0:
                break
            if not opened and _ends_item_without_block(lines[cursor]):
                # `#[cfg(test)] mod test_support;` — the item is complete and
                # no block ever opens. Claim these lines and nothing more.
                break
            cursor += 1
        if cursor >= len(lines):
            # Unbalanced (a truncated or unparsable file): claim to the end
            # rather than dropping the region, so tests are never lost to source.
            ranges.append((start + 1, len(lines)))
            break
        ranges.append((start + 1, cursor + 1))
        index = cursor + 1
    return ranges


# An item the `#[cfg(test)]` attribute guards that has no block: a `;` closes
# it. Checked only before any brace has opened, so a `;` inside a test body is
# irrelevant. Attribute and comment lines are skipped so `#[cfg(test)]` itself
# (and a doc comment under it) does not end the walk.
def _ends_item_without_block(line: str) -> bool:
    stripped = line.strip()
    if not stripped or stripped.startswith("#[") or stripped.startswith("//"):
        return False
    # A TRAILING comment has to come off before the `;` test, or
    # `#[cfg(test)] mod test_support; // helpers only` does not end the walk and
    # the scan runs on to swallow the next braced item — routing production code
    # into the tests slice, the exact failure this helper exists to prevent.
    # Splitting on `//` can misread a `//` inside a string literal on such a
    # line; that is a vanishingly rare shape, and erring here costs at most one
    # extra line of an already-correct range.
    code = stripped.split("//", 1)[0].rstrip()
    return code.endswith(";")


def _char_literal_end(line: str, start: int) -> int | None:
    """Index just past a Rust char literal at ``start``, or ``None``.

    ``None`` means the `'` is a lifetime, not a literal. The forms accepted are
    `'x'` and an escape `'\\n'` / `'\\''` / `'\\u{1F600}'`.
    """
    if start + 1 >= len(line):
        return None
    if line[start + 1] == "\\":
        close = line.find("'", start + 2)
        return close + 1 if close != -1 else None
    # A plain char literal is exactly one character wide.
    if start + 2 < len(line) and line[start + 2] == "'":
        return start + 3
    return None


def _scan_braces(line: str, depth: int) -> tuple[int, bool]:
    """``(new_depth, saw_open_brace)`` for one line, ignoring braces in literals."""
    opened = False
    i = 0
    while i < len(line):
        ch = line[i]
        if ch == "/" and i + 1 < len(line) and line[i + 1] == "/":
            break  # line comment: nothing after it counts
        if ch == "r" and i + 1 < len(line) and line[i + 1] in '#"':
            # Raw string: r"..." or r#"..."#. Skip to its terminator.
            hashes = 0
            j = i + 1
            while j < len(line) and line[j] == "#":
                hashes += 1
                j += 1
            if j < len(line) and line[j] == '"':
                close = '"' + "#" * hashes
                end = line.find(close, j + 1)
                if end == -1:
                    break  # runs past end of line; the rest cannot hold braces
                i = end + len(close)
                continue
        if ch == "'":
            # A `'` in Rust is a char literal ONLY in `'x'` or `'\n'` form —
            # otherwise it is a LIFETIME (`&'static str`, `where T: 'a`), which
            # has no closing quote. Treating a lifetime as an open literal made
            # the scan run to end-of-line and skip the trailing `{`, so `depth`
            # never incremented while the matching `}` still decremented it —
            # ending the test range an item early and routing the rest of the
            # module back to `source`.
            end = _char_literal_end(line, i)
            if end is None:
                i += 1  # a lifetime: ordinary text, keep scanning this line
                continue
            i = end
            continue
        if ch == '"':
            j = i + 1
            while j < len(line):
                if line[j] == "\\":
                    j += 2
                    continue
                if line[j] == '"':
                    break
                j += 1
            i = j + 1
            continue
        if ch == "{":
            depth += 1
            opened = True
        elif ch == "}":
            depth -= 1
        i += 1
    return depth, opened


def _read_post_image(path: str) -> str | None:
    """The working-tree text of ``path``, or ``None`` if it is gone or binary."""
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as fh:
            return fh.read()
    except OSError:
        return None


#: Comment markers per file extension. Keyed by extension rather than merged
#: into one tuple because the markers genuinely conflict: a leading ``#`` is a
#: comment in Python and YAML but an **attribute** in Rust, and a leading ``--``
#: is a comment in SQL but a decrement elsewhere. A union would read Rust
#: attributes and derive lists as prose and inflate the ratio on exactly the
#: diffs this classification exists to judge.
#:
#: Named ``…_BY_EXT`` because ``search_source.py`` already owns a module-level
#: ``COMMENT_MARKERS`` — a flat tuple, for its comment-in-an-alternation refusal.
#: Same concept, different shape; one name for both invites a misread.
#:
#: The block-comment continuation marker is ``"* "`` **with the space**, not a
#: bare ``*``: a bare one reads ``*self.count += 1;`` and ``*ptr = 0;`` as prose,
#: which errs in the direction this classification promises never to take. Every
#: formatter this repo runs emits ``* `` for a continuation line.
COMMENT_MARKERS_BY_EXT = {
    ".rs": ("///", "//!", "//", "/*", "*/", "* "),
    ".py": ("#", '"""', "'''"),
    ".ts": ("///", "//", "/*", "*/", "* "),
    ".tsx": ("///", "//", "/*", "*/", "* "),
    ".js": ("//", "/*", "*/", "* "),
    ".jsx": ("//", "/*", "*/", "* "),
    ".css": ("/*", "*/", "* "),
    ".sql": ("--",),
    ".sh": ("#",),
    ".zsh": ("#",),
    ".yml": ("#",),
    ".yaml": ("#",),
    ".toml": ("#",),
}

#: Extensions whose prose lives in a **delimited docstring** rather than behind a
#: per-line marker. Without tracking the delimiter these read as code from the
#: second line on, which defeats the flag on its own home surface: everything
#: under ``.claude/tools/`` is Python and its prose is overwhelmingly docstring.
DOCSTRING_EXTS = (".py",)

#: The two Python docstring delimiters.
DOCSTRING_DELIMITERS = ('"""', "'''")

#: Extensions whose every line is prose by construction, so the marker table does
#: not apply. These already trip the freshness gate's *path* triggers; counting
#: them keeps the ratio honest on a mixed diff rather than diluting it.
PROSE_EXTS = (".md", ".mdx")

#: A diff is prose-heavy when this share of its substantive added lines is comment
#: prose. 0.5 is "mostly", and the measured case that motivated the flag sat at
#: ~0.6 (the ENG-1279 review: roughly 60% of added lines were new Rust doc
#: comments, and both genuine defects the review found were comment-accuracy
#: defects in that prose).
PROSE_HEAVY_RATIO = 0.5

#: ...and only once there is enough of it to be worth a lens. Without a floor a
#: three-line diff that happens to add two comments would trip the gate, which
#: would spend ~100k of sub-agent input to review two lines.
PROSE_HEAVY_FLOOR = 20


def added_line_shape(diff_path: Path) -> dict:
    """Classify a diff's ADDED lines as comment prose vs code.

    The point is that **a diff can be documentation-heavy without touching a
    documentation path**. The freshness gate keys on changed paths, so a change
    that is in substance prose — a rewritten module header, newly-documented
    constants, long comments on a failure mode — reads as pure source and skips
    the lenses that would check what it says. This is the same principle the
    spelling pre-flight already states ("the trigger is the shape of what the
    diff adds, not the file extension"), measured one step later in the review.

    Blank added lines count as neither, so the ratio is a share of *substantive*
    added lines. Counting them would let whitespace in a heavily-commented hunk
    quietly pull the ratio under the threshold.

    Classification is by the file's own comment markers
    (:data:`COMMENT_MARKERS_BY_EXT`), tracked across ``diff --git`` headers as the
    walk proceeds. An extension with no entry contributes to ``added`` and never
    to ``comment``: unknown-means-code is the direction that under-reports rather
    than inventing prose. A file with **no extension at all** (``Makefile``,
    ``Dockerfile``) takes that same branch and so reads as pure code.

    **A delimited docstring counts as prose for its whole body, not just its
    opening line** (:data:`DOCSTRING_EXTS`). Matching a marker per line covers
    Rust and TS, whose block comments carry a continuation marker, and silently
    fails for Python, whose interior docstring lines carry nothing — which would
    make the flag blindest on its own home surface, since everything under
    ``.claude/tools/`` is Python and documents itself in docstring form.

    The **state tracking** is deliberately approximate and errs toward code: a
    diff shows added lines only, so a hunk can begin inside a docstring with no
    delimiter in sight, and state therefore resets at every file *and* hunk header
    rather than being carried across a gap it cannot see. A docstring spanning a
    hunk boundary is counted low, never high.

    **The classification itself can err the other way, and that is not the same
    claim.** The branch fires on any line opening a triple-quoted run, not only a
    docstring, so a multi-line *string literal* — embedded SQL, or a diff fixture
    in a test — counts as prose for its whole body. :data:`PROSE_EXTS` is
    over-broad in the same way: a fenced code block in markdown counts as prose.
    Both are left as they are, because over-reporting costs one extra lens on a
    gate whose whole purpose is quality rather than thrift; the point of saying so
    is that "errs toward code" describes the state machine, not the result.

    One further gap in the low direction, accepted: an added line whose own
    content starts with ``++`` is written ``+++…`` and is skipped with the file
    header. A path git **quotes** (non-ASCII) is unescaped by the header
    parser, so its extension is read correctly.
    """
    added = 0
    comment = 0
    ext = ""
    in_docstring = False
    with open(diff_path, "r", encoding="utf-8", errors="replace") as fh:
        for line in fh:
            header = _diff_header_path(line)
            if header is not None:
                ext = posixpath.splitext(header)[1].lower()
                in_docstring = False
                continue
            if line.startswith("@@"):
                # A new hunk is discontinuous with the last, so any docstring
                # state from it is unreliable. Reset rather than carry it.
                in_docstring = False
                continue
            # `+++ b/path` rides in with the file header. Note this also drops an
            # added line whose own content begins with `++`, which is accepted as
            # counting low rather than being the only non-content `+` line.
            if not line.startswith("+") or line.startswith("+++"):
                continue
            body = line[1:].strip()
            if not body:
                continue
            added += 1

            if ext in PROSE_EXTS:
                comment += 1
                continue

            if ext in DOCSTRING_EXTS:
                # Count the delimiter line itself, then every line until the
                # closing one. An odd number of delimiters on a line toggles the
                # state; an even number opens and closes within the line.
                delimiters = sum(body.count(d) for d in DOCSTRING_DELIMITERS)
                if in_docstring:
                    comment += 1
                    if delimiters % 2:
                        in_docstring = False
                    continue
                if delimiters % 2:
                    in_docstring = True
                    comment += 1
                    continue

            markers = COMMENT_MARKERS_BY_EXT.get(ext)
            if markers and body.startswith(markers):
                comment += 1

    # `ratio` is REPORTORIAL — rounded for the verdict a human reads.
    # `is_prose_heavy` recomputes from the counts so the threshold comparison is
    # exact; comparing the rounded value would make a true 0.4995 trip a gate
    # documented as 0.5.
    ratio = round(comment / added, 3) if added else 0.0
    return {"added": added, "comment": comment, "ratio": ratio}


def is_prose_heavy(shape: dict) -> bool:
    """Whether ``shape`` clears both the ratio and the absolute floor.

    Both halves are load-bearing: the ratio alone fires on a trivial diff, and
    the floor alone fires on a large diff with a normal share of comments.

    The ratio is recomputed from the counts rather than read off ``shape``'s
    reportorial ``ratio``, which is rounded to three places — comparing that
    would put the real threshold at 0.4995.
    """
    if shape["comment"] < PROSE_HEAVY_FLOOR:
        return False
    added = shape["added"]
    return bool(added) and shape["comment"] / added >= PROSE_HEAVY_RATIO


def _queue_entries(numbers: list[int]) -> dict[int, bool]:
    """``{pr: in the merge queue}`` from ``mergeQueueEntry``, the field
    ``wait_for_checks.QUEUE_QUERY`` reads; a PR the read did not answer is
    absent, so the caller falls back.

    ``gh pr list`` has no merge-queue field, and ``autoMergeRequest`` is set by
    a PR merely waiting on checks and null on one enqueued without it. One
    aliased query covers every PR; the read stays here, not an import of
    ``wait_for_checks``, which would widen the CI ``every`` class (that tool
    imports this module).
    """
    numbers = [n for n in numbers if isinstance(n, int)]
    if not numbers:
        return {}
    fields = " ".join(
        f"p{n}: pullRequest(number: {int(n)}) {{ mergeQueueEntry {{ state }} }}"
        for n in numbers
    )
    query = (
        "query($owner: String!, $name: String!) "
        f"{{ repository(owner: $owner, name: $name) {{ {fields} }} }}"
    )
    try:
        # `gh` fills `{owner}` and `{repo}` in a field value, not in the query.
        completed = subprocess.run(
            [
                "gh",
                "api",
                "graphql",
                "-F",
                "owner={owner}",
                "-F",
                "name={repo}",
                "-f",
                f"query={query}",
            ],
            capture_output=True,
            text=True,
            errors="replace",
            check=False,
        )
        repository = json.loads(completed.stdout or "{}")["data"]["repository"]
    except (OSError, ValueError, KeyError, TypeError):
        return {}
    if completed.returncode != 0 or not isinstance(repository, dict):
        return {}
    return {
        n: bool(node.get("mergeQueueEntry"))
        for n in numbers
        if isinstance(node := repository.get(f"p{n}"), dict)
    }


def overlapping_prs(paths: list[str], limit: int = 30) -> dict:
    """Open PRs whose changed files intersect ``paths``.

    **The hazard this catches is in-flight overlap, not base drift.** The
    freshness gate compares HEAD against the base and is satisfied whenever the
    base has not moved — so a known-overlapping PR that lands *during* the
    fan-out passes every check and still invalidates the review. Measured: a
    five-lens pass (~1.23M input) was invalidated exactly that way, and the
    overlap had been written in the issue days earlier.

    **Reports, never blocks.** Waiting is sometimes right and sometimes not; the
    decision belongs to the caller, who can see the priorities. This returns the
    evidence.

    The per-PR file lists are collection-valued and large — a ``gh pr list``
    carrying ``files`` measured ~4.0k for a two-line answer across eleven PRs.
    They are fetched **into this process** and only the intersection is
    returned, which is the whole reason this lives in a tool.

    A missing or unauthenticated ``gh`` is not an error: overlap is advisory, so
    the failure is reported in ``error`` and the caller proceeds.
    """
    mine = set(paths)
    if not mine:
        return {"checked": False, "error": "no changed paths", "prs": []}
    try:
        completed = subprocess.run(
            [
                "gh",
                "pr",
                "list",
                "--state",
                "open",
                "--limit",
                str(limit),
                "--json",
                "number,title,headRefName,files,autoMergeRequest",
            ],
            capture_output=True,
            text=True,
            errors="replace",
            check=False,
        )
    except OSError as exc:
        return {"checked": False, "error": f"gh unavailable: {exc}", "prs": []}
    if completed.returncode != 0:
        detail = (completed.stderr or "").strip() or f"exit {completed.returncode}"
        return {"checked": False, "error": detail, "prs": []}
    try:
        rows = json.loads(completed.stdout or "[]")
    except json.JSONDecodeError as exc:
        return {"checked": False, "error": f"decoding gh output: {exc}", "prs": []}

    try:
        current = _git(["rev-parse", "--abbrev-ref", "HEAD"]).strip()
    except ReviewDiffError:
        current = ""

    overlapping = []
    for row in rows:
        if row.get("headRefName") == current:
            continue  # this PR
        theirs = {f.get("path") for f in (row.get("files") or [])}
        shared = sorted(mine & theirs)
        if shared:
            overlapping.append((row, shared))
    entries = _queue_entries([row.get("number") for row, _ in overlapping])
    hits = []
    for row, shared in overlapping:
        queued = entries.get(row.get("number"))
        if queued is None:
            # The queue read failed for this PR: fall back to auto-merge,
            # which the enqueue usually sets.
            queued = bool(row.get("autoMergeRequest"))
        hits.append(
            {
                "number": row.get("number"),
                "title": row.get("title"),
                "branch": row.get("headRefName"),
                "shared_files": shared,
                "shared_count": len(shared),
                "queued": queued,
            }
        )
    hits.sort(key=lambda h: h["shared_count"], reverse=True)
    return {"checked": True, "error": None, "prs": hits}


def grep_excludes() -> dict:
    """The exclude list a hoisted repo-wide grep should reuse, in grep's own flags.

    Step 5 asks for repo-scope greps (a uniqueness sweep, a straggler search), and
    an **unscoped** one returns the whole regenerated SDK surface no lens needs —
    a 658-line generated instruction file was the single largest main-loop result
    of one measured session. This tool already owns ``DIFF_EXCLUDES``, so exposing
    it here means one list with one owner rather than a set re-derived per run.

    ``grep --exclude-dir`` matches a directory's **basename**, not its path, so a
    directory-shaped exclude is reduced to its last segment: excluding
    ``sdk/ts/src/generated`` becomes ``--exclude-dir=generated``, which also
    catches its Rust sibling. That is wider than the diff exclude, and correct —
    a search wants no generated tree.
    """
    dirs: list[str] = []
    globs: list[str] = []
    for entry in DIFF_EXCLUDES:
        basename = entry.rsplit("/", 1)[-1]
        # A dotted last segment is a file; anything else is a directory.
        if "." in basename and not entry.endswith("/"):
            if basename not in globs:
                globs.append(basename)
        elif basename not in dirs:
            dirs.append(basename)
    for entry in SEARCH_EXCLUDE_DIRS:
        if entry not in dirs:
            dirs.append(entry)

    args = [f"--exclude-dir={d}" for d in dirs] + [f"--exclude={g}" for g in globs]
    return {
        "exclude_dirs": dirs,
        "exclude_globs": globs,
        "grep_args": " ".join(args),
    }


#: The lint configuration outside ``cfg/``, which is lint config wholesale (the
#: hook list, the linters' own configs, the spelling dictionary).
LINT_CONFIG_FILES = (".pre-commit-config.yaml",)

#: The one ``cfg/`` file that is NOT treated as lint config. It moves on main
#: constantly, carries ``merge=union`` so it cannot collide, and an added word
#: can only make cspell more permissive — so blocking on it would bring back the
#: rebase churn the drift check exists to remove. A removed word that newly
#: fails the branch is left to the merge queue.
LINT_CONFIG_EXEMPT = ("cfg/dictionary.txt",)

_HOOK_SCRIPT_RE = re.compile(r"entry:\s*'?python3?\s+(\.claude/tools/\S+?\.py)")


def lint_hook_scripts(root: Path | None = None) -> set[str]:
    """The ``.claude/tools`` scripts the lint hooks run, read off the hook list.

    Derived rather than listed, so a new tool-backed hook is covered the day it
    is wired. An unreadable hook list yields nothing; ``cfg/**`` still covers
    the list itself.
    """
    if root is None:
        root = repo_root()
    text = _read_post_image(str(root / "cfg" / "pre-commit-lint.yml"))
    return set(_HOOK_SCRIPT_RE.findall(text or ""))


def is_lint_config(path: str, hook_scripts: set[str]) -> bool:
    """Whether a change to ``path`` can change ``make lint``'s answer elsewhere."""
    if path in LINT_CONFIG_EXEMPT:
        return False
    return path.startswith("cfg/") or path in LINT_CONFIG_FILES or path in hook_scripts


def base_drift(
    base_files: list[str],
    branch_files: list[str],
    hook_scripts: set[str] = frozenset(),
    reader_hits: list[str] = (),
) -> dict:
    """Whether a base that moved past the branch can interact with it.

    With the diff taken from the merge base, a moved base no longer corrupts the
    review diff, so staleness alone is not a reason to stop. It still is when the
    delta could change an answer the review already has:

    * it touched a file this branch changes — a textual or semantic collision.
      ``branch_files`` must come from :func:`changed_files` (``--no-renames``)
      like ``base_files``, or a branch rename of a file the base edited reads as
      disjoint;
    * it changed the lint configuration or a script a lint hook runs, so the set
      or meaning of the checks moved under results the review already holds;
    * it touched a generation input **and so does the branch** — otherwise the
      merged tree's artifacts are simply the base's own, regenerated there;
    * it added or changed a Rust file reading, as a fixture, a path this branch
      changes (``reader_hits``) — the fixture-coupled dequeue, reached through
      the base's reader rather than the branch's.

    Otherwise the drift is reported and does not block. Measured (2026-10): main
    moving four or five times during one review cost 12 to 25 turns of
    rebase-and-re-gate on a 200k-400k prefix, and most of those deltas had an
    empty overlap. The merge queue still tests the merged result, so it remains
    the fail-closed integration gate.
    """
    overlap = sorted(set(base_files) & set(branch_files))
    lint_config = sorted(p for p in base_files if is_lint_config(p, hook_scripts))
    generation_input = touches_generation_input(
        base_files
    ) and touches_generation_input(branch_files)
    readers = sorted(reader_hits)
    return {
        "files": len(base_files),
        "overlap": overlap,
        "lint_config": lint_config,
        "generation_input": generation_input,
        "fixture_readers": readers,
        "disjoint": not (overlap or lint_config or generation_input or readers),
    }


def _show_at(ref: str):
    """A ``read`` callable for :func:`rust_test_fixtures` over the tree at ``ref``."""

    def read(path: str) -> str | None:
        try:
            return _git(["show", f"{ref}:{path}"])
        except ReviewDiffError:
            return None  # deleted on that side

    return read


def _exists_at(ref: str):
    """A ``has_file`` callable for :func:`manifest_dir` over the tree at ``ref``."""

    def has_file(path: str) -> bool:
        try:
            _git(["cat-file", "-e", f"{ref}:{path}"])
            return True
        except ReviewDiffError:
            return False

    return has_file


def measure_drift(base_ref: str) -> dict:
    """:func:`base_drift` for this checkout against ``base_ref``."""
    base_files = changed_files(f"HEAD...{base_ref}")
    branch_files = changed_files(f"{base_ref}...HEAD")
    base_readers = rust_test_fixtures(
        sources=[p for p in base_files if p.endswith(".rs")],
        read=_show_at(base_ref),
        has_file=_exists_at(base_ref),
    )
    return base_drift(
        base_files,
        branch_files,
        hook_scripts=lint_hook_scripts(),
        reader_hits=fixture_hits(branch_files, base_readers),
    )


#: The triage tool, run as a subprocess and never imported: ``cargo_scope.py``
#: imports this module, and ``ci_mirror_check.py`` holds that import closure
#: (lazy imports included) as CI's run-every-class list, which an import of
#: ``rebase_overlap`` would widen by six often-edited tools.
REBASE_TOOL = Path(__file__).resolve().parent / "rebase_overlap.py"

#: ``rebase_overlap.py``'s ``EXIT_UNVERIFIED`` (``--verify`` not green),
#: restated since that module is never imported here.
REBASE_UNVERIFIED = 6

#: Its ``EXIT_UNPUSHED``: the landed rebase's push failed.
REBASE_UNPUSHED = 7


def run_rebase_tool(argv: list[str]) -> tuple[int, dict, str]:
    """Run ``rebase_overlap.py`` with ``argv``: ``(exit, JSON, summary line)``.

    Its stdout is the JSON on every exit but a usage or git error, which
    prints none and is raised here.
    """
    proc = subprocess.run(
        [sys.executable, str(REBASE_TOOL), *argv],
        capture_output=True,
        text=True,
        errors="replace",
        check=False,
    )
    lines = (proc.stderr or "").strip().splitlines()
    try:
        out = json.loads(proc.stdout)
    except json.JSONDecodeError:
        out = None
    if not isinstance(out, dict):
        detail = lines[-1] if lines else f"exit {proc.returncode}"
        raise ReviewDiffError(f"rebase_overlap.py returned no verdict: {detail}")
    return proc.returncode, out, lines[-1] if lines else ""


def rebase_triage(base_ref: str, run=run_rebase_tool) -> dict:
    """``rebase_overlap.py``'s compact triage of the base delta.

    The branch's merge base with the fetched ``base_ref`` is the commit it sits
    on, whoever fetched what, so it is the ``--from`` that tool's ``--base``
    mode would capture. ``summary`` is its one human line.
    """
    previous = _git(["merge-base", "HEAD", base_ref]).strip()
    _, out, line = run(["--from", previous, "--to", base_ref])
    return {**out, "summary": line}


def rebase_and_recheck(
    verdict: dict,
    recheck,
    run=run_rebase_tool,
    verify: bool = False,
    push: bool = True,
) -> tuple[int, dict]:
    """``--rebase``: run the triaged rebase a stale verdict asks for, then
    re-gate the rebased tree, so "stale, rebase, re-check" is one call.
    ``verify`` passes ``--verify`` through, so a landed rebase also runs
    ``verify_head.py``: its ``verify`` block rides the verdict and its exit
    (``EXIT_UNVERIFIED``, 6) is the call's. That tool pushes the landed
    rebase unless ``push`` is false (``--no-push``); its ``push`` block rides
    the verdict, and a failed push (``EXIT_UNPUSHED``, 7) is a blocker.

    Returns ``(rebase exit, verdict)``. Nothing runs when the base is fresh
    or the fetch failed (freshness unverified). A rebase that did not land
    (held, stopped, refused) returns the stale verdict with its ``rebase``
    block; one that landed returns ``recheck()``'s verdict, the triage and
    the block attached, and a lost line in an overlap file's merge
    (``EXIT_INCOMPLETE``) becomes a blocker. The block's ``summary`` is the
    tool's one line, its ``rebase:`` segment included.
    """
    triage = verdict.get("rebase_overlap")
    if not triage or not verdict["fetched"]:
        return 0, verdict
    if "error" in triage:
        # The stale blocker names the `--rebase` command: say why that cannot
        # help, so the caller never loops on it.
        return 0, {
            **verdict,
            "ready": False,
            "blockers": [
                *verdict["blockers"],
                "the triage failed, so --rebase did not run; run "
                f"rebase_overlap.py --base {verdict['base']} --rebase directly",
            ],
        }
    code, out, line = run(
        [
            "--base",
            verdict["base"],
            "--rebase",
            *(["--verify"] if verify else []),
            *([] if push else ["--no-push"]),
        ]
    )
    if not isinstance(out.get("rebase"), dict):
        raise ReviewDiffError(f"rebase_overlap.py --rebase reported no rebase: {line}")
    block = {**out["rebase"], "summary": line}
    if block["outcome"] != "rebased":
        # Not ready, whatever the drift: a disjoint one reads `ready: true`,
        # and the exit code must never disagree with the verdict.
        return code, {
            **verdict,
            "rebase": block,
            "ready": False,
            "blockers": [
                *verdict["blockers"],
                f"--rebase did not land ({block['outcome']}); read `rebase`",
            ],
        }
    # The re-check skips the fetch, but this call fetched: keep that true.
    fresh = {
        **recheck(),
        "fetched": verdict["fetched"],
        "rebase_overlap": triage,
        "rebase": block,
    }
    for key in ("verify", "push"):
        if key in out:
            fresh[key] = out[key]
    lost = block.get("completeness", {}).get("incomplete") or []
    if lost:
        files = ", ".join(f["path"] for f in lost)
        fresh["blockers"] = [
            *fresh["blockers"],
            f"the rebase merged {files} with a side's added line missing; "
            "read the merge before trusting it",
        ]
        fresh["ready"] = False
    if code == REBASE_UNVERIFIED:
        # The exit and the verdict must agree: a red verify, or a capture short
        # of ready, is never a `ready` tree whatever the re-gate read.
        fresh["blockers"] = [
            *fresh["blockers"],
            "the rebased HEAD is not verified (capture or verify_head.py not "
            "green); read `verify`",
        ]
        fresh["ready"] = False
    if code == REBASE_UNPUSHED:
        # The gate refuses an unpushed head, so the tree is not ready for it.
        fresh["blockers"] = [
            *fresh["blockers"],
            "the rebased HEAD is not pushed; read `push`",
        ]
        fresh["ready"] = False
    return code, fresh


def base_trees(base_ref: str) -> set[str] | None:
    """The base's top-level directories, for the new-tree gate; ``None`` on error."""
    try:
        listing = _git(["ls-tree", "-d", "--name-only", base_ref])
    except ReviewDiffError:
        return None
    return {line for line in listing.splitlines() if line}


def rendered_hunks(diffs, read=None) -> list[dict]:
    """Hunks whose change lands inside a ``render:begin`` region.

    Such a region is a rendered copy of a ``.claude/shared/`` source, shared
    with every skill that renders it, so a lens reading the hunk must know a
    fix belongs in the source (then ``make render-skills``), never the copy.
    A hunk counts when an added line falls strictly between the markers, or
    a pure deletion's anchor (the line before it) is the begin marker or
    inside. One entry per hunk: ``path``, ``source``
    (the shared file) and ``lines`` (the post-image span).
    """
    import render_skills

    read = read or _read_post_image
    found: list[dict] = []
    for fd in diffs:
        if not render_skills.is_skill_file(fd.path):
            continue
        post = read(fd.path)
        if not post or "render:begin" not in post:
            continue
        spans = render_skills.regions(post)
        for hunk in fd.hunks:
            added = [n for n, _ in hunk.added]
            # A pure deletion's `+N,0` anchor is the line BEFORE the removed
            # lines, so a deletion just after the begin marker anchors on it.
            anchor = hunk.new_start if hunk.removed and not added else None
            for source, begin, end in spans:
                if any(begin < n < end for n in added) or (
                    anchor is not None and begin <= anchor < end
                ):
                    found.append(
                        {
                            "path": fd.path,
                            "source": str(render_skills.SHARED_DIR / f"{source}.md"),
                            "lines": [
                                hunk.new_start,
                                hunk.new_start + max(hunk.new_len, 1) - 1,
                            ],
                        }
                    )
    return found


def review_shape(
    diff_path: Path,
    files: list[dict],
    code_crates: int,
    prose_heavy: bool,
    diff_lines: int,
    trees: set[str] | None,
) -> dict:
    """The verdict's tier, lens, gate, test, generated and integrity fields.

    ``files`` is the inventory (generated families included); the tier and
    gates read the REVIEWED set, without them, while ``generated_share`` reads
    what they dropped. On an ``--only`` run every field describes the narrowed
    diff — which is why that run's projection omits them.
    """
    reviewed = [f for f in files if not is_generated(f["path"])]
    total = sum(f["changes"] for f in files)
    generated = total - sum(f["changes"] for f in reviewed)
    kinds = {f["path"]: slice_for(f["path"]) for f in reviewed}
    try:
        text = diff_path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        text = ""
    diffs = review_tier.parse_diff(text)
    test_ranges = {}
    for fd in diffs:
        if fd.path.endswith(".rs") and kinds.get(fd.path) == "source":
            post = _read_post_image(fd.path)
            if post is not None:
                test_ranges[fd.path] = rust_test_ranges(post)
    added = {fd.path for fd in diffs if fd.new_file}
    gate_set = review_tier.gates(reviewed, kinds, trees, prose_heavy, added)
    tier = review_tier.classify_tier(
        reviewed, kinds, diffs, test_ranges, code_crates, inventory=files
    )
    return {
        "tier": tier,
        "mirrored_literal": review_tier.mirrored_literal(diffs, kinds),
        "lenses": review_tier.lenses_for(tier["name"], gate_set),
        "gates": gate_set,
        # The inventory, lock files included: the entry gate's threshold is
        # about the whole change.
        "abridged_eligible": review_tier.abridged_eligible(files, code_crates),
        "test_shape": review_tier.test_shape(diffs, kinds, test_ranges),
        "rendered_regions": rendered_hunks(diffs),
        "generated_share": round(generated / total, 3) if total else 0.0,
        "subdivide": review_tier.subdivision(reviewed, diff_lines),
        "integrity": review_tier.integrity_summary(
            review_tier.integrity_hits(diffs, kinds, test_ranges, postgres_test_roots())
        ),
    }


def rebase_command(base: str) -> str:
    """The command a stale-base refusal names (``ci_runs.py gate`` has no
    rebase flag of its own, so the hint must name this tool's)."""
    return (
        f"python3 .claude/tools/review_diff.py --base {base} --gate-only "
        "--rebase --verify"
    )


def gate(
    base: str,
    out: Path,
    fetch: bool = True,
    only: list[str] | None = None,
    overlap: bool = False,
) -> dict:
    """Run the whole preamble and return the verdict dict (see module docs).

    ``ready`` is derived from ``blockers`` — never computed alongside it — so the
    two cannot disagree about whether the fan-out may proceed.
    """
    if base.startswith("-"):
        # `base` is interpolated into argv; a leading dash would be read by git
        # as an option rather than a ref. No shell is involved, so this is option
        # injection rather than command injection, but refuse it regardless.
        raise ReviewDiffError(f"invalid base branch name: {base!r}")

    base_ref = f"origin/{base}"

    fetched = False
    fetch_error = None
    if fetch:
        try:
            _git(["fetch", "origin", base])
            fetched = True
        except ReviewDiffError as exc:
            fetch_error = str(exc)

    base_ahead = oneline_log(f"HEAD..{base_ref}")
    commits = oneline_log(f"{base_ref}..HEAD")
    # Advisory here: a failed fingerprint must not block a fan-out, and the
    # enqueue that consumes it recomputes and fails closed on its own.
    try:
        fingerprint = diff_fingerprint(base_ref)
    except ReviewDiffError:
        fingerprint = None
    head = _git(["rev-parse", "HEAD"]).strip()
    diff_lines = write_diff(
        base_ref, out, only=only, header=diff_header(fingerprint, head, only)
    )
    # `--only` narrows the INVENTORY as well as the diff. Letting git apply the
    # same limiters keeps one owner for the glob semantics — a second matcher
    # here would drift from the pathspec `write_diff` uses, and a single-segment
    # glob like `dir/*.py` is exactly where a hand-rolled one gets it wrong.
    #
    # Note this applies the positive limiters ONLY, never DIFF_EXCLUDES: the
    # inventory stays unfiltered with respect to the generated families.
    numstat = ["diff", "--numstat", "-z", f"{base_ref}...HEAD"]
    if only:
        numstat += ["--", *[f":(top,glob){p}" for p in only]]
    files = parse_numstat_z(_git(numstat))

    # ...but the GATE PREDICATES are computed from the UNLIMITED file list, and
    # that distinction is the whole point of this pair of calls. `--only` is a
    # statement about what to *review*, never about what the branch changed:
    # narrowing to `.claude/**` on a branch that also touched a generation input
    # would otherwise report `runs_artifact_gates: false` and step 9 would skip
    # a gate CI is about to run. One extra cheap git call, only when `--only` is
    # passed, buys a predicate that cannot go blind.
    if only:
        gate_paths = [
            f["path"]
            for f in parse_numstat_z(
                _git(["diff", "--numstat", "-z", f"{base_ref}...HEAD"])
            )
        ]
    else:
        gate_paths = [f["path"] for f in files]
    runs_rust_suites = touches_ci_code(gate_paths)
    # Fixtures a Rust test reads, at compile time or at runtime, DERIVED from the
    # tree rather than enumerated in RUST_REACHABLE. These paths are reachable by
    # `rust_is_reachable`'s own definition — "what the build consumes" — so they
    # fold into that flag rather than sitting beside it as a second boolean the
    # caller has to remember to read. The specific hits ride along separately so
    # the skill can name *why* it is running a suite the path list called
    # unreachable.
    rust_fixture_hits = fixture_hits(gate_paths, rust_test_fixtures())
    rust_reachable = rust_is_reachable(gate_paths) or bool(rust_fixture_hits)
    # The artifact gate consults only the SOURCE-bearing paths. A docs-only path
    # under a generation-input tree is provably incapable of staling the artifact
    # generated from that tree, and firing the gate for one buys three multi-minute
    # builds to confirm nothing moved.
    #
    # The flag stays fail-OPEN everywhere else — that generosity is correct for
    # the marginal case, such as a Rust crate a generator depends on
    # transitively. This narrows exactly one case: the matching paths carry no
    # source at all.
    gate_source_paths = [p for p in gate_paths if slice_for(p) != "docs"]
    runs_artifact_gates = touches_generation_input(gate_source_paths)

    base_fresh = not base_ahead
    # What the base gained since the merge base, measured only when it moved.
    # Over the whole branch, never the `--only` slice: a collision is a property
    # of what the BRANCH changed, not of what this call reviews.
    drift = measure_drift(base_ref) if base_ahead else None
    # The triage the caller's next call used to be: what the rebase this
    # stale base asks for would re-run (`rebase_triage`).
    # Advisory, like the fingerprint: a triage that fails must not turn a stale
    # verdict into a tool error, so it is recorded and the gate still reports.
    try:
        triage = rebase_triage(base_ref) if base_ahead else None
    except ReviewDiffError as exc:
        triage = {"error": str(exc)}
    diff_empty = diff_lines == 0

    # Computed from the WRITTEN diff, deliberately unlike the gate predicates
    # above. Those answer "what will CI do", which is a property of the branch, so
    # they read the unlimited path list. This answers "what kind of content is
    # under review", which is a property of the diff the lenses are handed — so
    # `--only` narrowing it is correct rather than blinding.
    added_shape = (
        added_line_shape(out)
        if not diff_empty
        else {
            "added": 0,
            "comment": 0,
            "ratio": 0.0,
        }
    )

    blockers = []
    if fetch_error is not None:
        # A failed fetch means `base_ahead` was computed against a possibly-stale
        # local ref, so freshness is *unverified* — not verified-fresh. Blocking
        # it is the whole point: an unverified base is exactly the phantom-
        # deletion condition the gate exists to catch. `--no-fetch` is the
        # explicit, deliberate way to review against the local ref.
        blockers.append(
            f"could not fetch {base_ref} ({fetch_error}) — freshness is "
            f"unverified against a possibly-stale local ref; fix the remote, or "
            f"pass --no-fetch to accept the local ref deliberately"
        )
    if drift is not None and not drift["disjoint"]:
        reasons = []
        if drift["overlap"]:
            reasons.append(f"both changed {', '.join(drift['overlap'])}")
        if drift["lint_config"]:
            reasons.append(f"it changed {', '.join(drift['lint_config'])}")
        if drift["generation_input"]:
            reasons.append("both touched a generation input")
        if drift["fixture_readers"]:
            reasons.append(
                f"it reads {', '.join(drift['fixture_readers'])} in a Rust test"
            )
        blockers.append(
            f"{base_ref} has {len(base_ahead)} commit(s) HEAD lacks and they "
            f"interact with this branch ({'; '.join(reasons)}) — `rebase_overlap` "
            f"holds the triage; run `{rebase_command(base)}`"
        )
    if not files and only:
        # Checked BEFORE the bare no-files case: with `--only` the inventory is
        # limited too, so an empty one means the GLOB matched nothing — not that
        # the branch is empty. Reporting "no files changed between the base and
        # HEAD" here would name the wrong cause and send the reader to check the
        # branch instead of the pattern.
        blockers.append(
            f"--only {', '.join(only)} matched none of this branch's changed "
            f"paths — check the glob (it is anchored at the repo root, and `*` "
            f"does not cross a `/`)"
        )
    elif not files:
        blockers.append(
            f"no files changed between {base_ref} and HEAD — nothing to review "
            f"(check the base and the branch)"
        )
    elif diff_empty and only:
        # The limiters matched paths, but every one of them is also an excluded
        # generated family, so the diff came out empty.
        blockers.append(
            f"the review diff is empty: --only {', '.join(only)} matched "
            f"{len(files)} path(s), but all of them are excluded generated "
            f"families ({', '.join(DIFF_EXCLUDES)})"
        )
    elif diff_empty:
        # Distinct from "nothing changed": every changed path is an excluded
        # generated family, so there is no *source* to fan out over — but the
        # step 9/11 artifact and suite gates still have real work to do.
        blockers.append(
            f"the review diff is empty because every changed path is an excluded generated "
            f"family ({', '.join(DIFF_EXCLUDES)}) — no source to review, but the "
            f"regeneration and suite gates still apply"
        )

    crates = crate_rollup(files)
    code_crates = sum(1 for b in crates.values() if b["has_source"])
    prose_heavy = is_prose_heavy(added_shape)
    shape = review_shape(
        out, files, code_crates, prose_heavy, diff_lines, base_trees(base_ref)
    )

    ignored_hits = ignored_test_files(gate_paths)
    tools_hits = [p for p in gate_paths if reaches_tools_tests(p)]
    # No targets on a base that must be rebased first: the suites would run
    # against a tree that will not merge. Withholding the list, rather than
    # trusting a sentence to say "await the gate", is what makes launching a
    # suite in the same message as this check impossible to get right by
    # accident. The other blockers (an empty diff) gate the fan-out, not the
    # suites, so they leave the list alone.
    stale = fetch_error is not None or (drift is not None and not drift["disjoint"])
    targets = (
        None
        if stale
        else resolve_targets(
            runs_rust_suites,
            rust_reachable,
            rust_fixture_hits,
            [p for p in gate_paths if matches_any(p, ASM_PARITY_INPUTS)],
            ignored_hits,
            tools_hits,
        )
    )

    verdict = {
        "base": base,
        "base_ref": base_ref,
        "fetched": fetched,
        "fetch_error": fetch_error,
        "base_fresh": base_fresh,
        "base_ahead": base_ahead,
        # Null when the base is fresh; otherwise why its movement does or does
        # not block (see `base_drift`).
        "base_drift": drift,
        # Null when the base is fresh; otherwise `rebase_overlap.py`'s
        # compact triage of the base delta, its `rerun` block included.
        "rebase_overlap": triage,
        "commits": commits,
        "diff_path": str(out),
        "diff_lines": diff_lines,
        "diff_empty": diff_empty,
        # The whole branch's normalized-diff hash, which `--enqueue` compares (see
        # `diff_fingerprint`); null on an empty diff or a failed read.
        "fingerprint": fingerprint,
        # The head the fingerprint was taken at: a re-review after a refused
        # enqueue reads `git range-diff <base> <head> HEAD` from it.
        "head": head,
        "only": only or [],
        "files": files,
        # The tier decision's crate inputs. `code_crates` is the one to read:
        # it counts only trees with an actual source change, so a docs-only
        # second crate no longer escalates a diff to the full fan-out on
        # presence alone.
        "crates": crates,
        "code_crates": code_crates,
        # The proposed tier and the lenses it implies, the lens gates, the
        # retired slices' measures, and the gate-integrity hits (see
        # `review_shape`). The session echoes the tier or overrides it with a
        # stated reason.
        **shape,
        "runs_rust_suites": runs_rust_suites,
        "rust_reachable": rust_reachable,
        # The diff paths a Rust file reads as a fixture, whether or
        # not CI's `code` filter excludes them — NOT only the excluded ones (the
        # scan's docstring records that thirty of the thirty-one unmatched
        # fixtures are CI-visible). Non-empty is the "run the full local suite
        # despite the path list" signal.
        "rust_fixture_hits": rust_fixture_hits,
        "runs_artifact_gates": runs_artifact_gates,
        "ignored_test_changed": bool(ignored_hits),
        "runs_tools_tests": bool(tools_hits),
        # Step 11's suite list (see `resolve_targets`); null until the base
        # needs no rebase.
        "targets": targets,
        # The added-line prose classification behind `prose_heavy`, reported so the
        # lens decision can be justified rather than merely asserted.
        "added_shape": added_shape,
        "prose_heavy": prose_heavy,
        "ready": not blockers,
        "blockers": blockers,
        # True when a rebase is due (an interacting drift, or an unverified
        # base): the inventory then describes a tree that will not merge, so
        # the CLI prints only the gate fields.
        "stale": stale,
    }
    if overlap:
        # Deliberately NOT a blocker: in-flight overlap is a decision for the
        # caller (wait, or proceed with a documented re-run cost), not a gate.
        # `gate_paths`, for the same reason the predicates use it: overlap with
        # another PR is a property of what this BRANCH changed, not of the slice
        # `--only` asked to review.
        verdict["overlapping_prs"] = overlapping_prs(gate_paths)
    return verdict


# The fields a freshness re-check actually consumes. Everything else in the
# verdict is inventory for the fan-out.
GATE_ONLY_FIELDS = (
    "base",
    "base_ref",
    "fetched",
    "fetch_error",
    "base_fresh",
    "base_ahead",
    "base_drift",
    # The stale base's triage, and `--rebase`'s outcome: both bounded (the
    # triage is the compact form, its base and branch file lists replaced by
    # counts).
    "rebase_overlap",
    "rebase",
    # `--rebase --verify`'s capture and HEAD verify, two short lines, and the
    # landed rebase's push.
    "verify",
    "push",
    "diff_empty",
    # The gate records both for the enqueue's stale-review check: one hash
    # and the head it was taken at.
    "fingerprint",
    "head",
    "ready",
    "blockers",
    "stale",
    "runs_rust_suites",
    "rust_reachable",
    # Both are decisions rather than inventory, and both are bounded — the hits
    # list is empty on almost every diff. `added_shape` is deliberately NOT here:
    # it justifies a fan-out choice, and a fan-out reads the full verdict.
    "rust_fixture_hits",
    "runs_artifact_gates",
    "prose_heavy",
    # Step 11 reads its suites from the re-check, so the list rides along: six
    # entries, bounded by construction.
    "ignored_test_changed",
    "runs_tools_tests",
    "targets",
)


def gate_only(verdict: dict) -> dict:
    """``verdict`` reduced to the fields that answer "may I proceed?".

    The mid-review freshness re-checks the skill prescribes read `base_fresh`,
    `ready` and `blockers` and nothing else — but the full verdict carries the
    whole `files` array, which on a 70-file branch is the bulk of the payload.
    One measured run printed all 70 entries on a re-check whose only consumed
    fields were those three, for a diff that had just been rebased away.

    The point is not the bytes on that one call: it is that a check nobody wants
    to pay for is a check that stops being run. Making it nearly free is what
    makes it actually happen, which is the real payoff.

    `base_ahead` and `fetch_error` come along because they are the *reasons*
    behind a verdict, and both are short (a commit list that is empty on the
    happy path, and a string that is normally absent). `commits` and `files` do
    not: they are unbounded in the branch's size.

    `runs_rust_suites` and `runs_artifact_gates` come along too, and the
    question they answer is why. "May I proceed?" has a second half — "and what
    may I skip?" — which is exactly what those two predicates decide at steps 9
    and 11. Dropping them would mean a re-check that reports `ready` but leaves
    the caller reaching for the full verdict to learn which suites the diff
    still forces, which defeats the purpose. They are two booleans, so unlike
    `commits` / `files` they cost nothing to carry.
    """
    return {k: verdict[k] for k in GATE_ONLY_FIELDS if k in verdict}


# What an `--only` subdivision run consumes. The run that produced the full
# verdict has already been read, so repeating `targets`, `crates` and the tier
# on each scoped diff only adds resident payload — and the tier of a narrowed
# diff is not the review's tier.
ONLY_FIELDS = ("diff_path", "diff_lines", "files", "ready", "blockers")

# What a run made only to land a diff file consumes (`--paths-only`): one
# measured pre-wait run printed an 11-file verdict at a ~430k prefix for these.
PATHS_FIELDS = ("diff_path", "diff_lines", "fingerprint", "ready", "blockers")


def project(verdict: dict, fields) -> dict:
    """``verdict`` reduced to ``fields``, skipping any it lacks."""
    return {k: verdict[k] for k in fields if k in verdict}


def spawn_check(
    verdict: dict,
    diff: Path,
    briefs: list[str],
    facts: str | None,
    only: list[str] | None = None,
) -> dict:
    """The spawn gate in one answer: is every input to the fan-out in place?

    Ready verdict; the captured diff present, non-empty and carrying the
    fingerprint the live branch has (a stale or foreign diff is the failure a
    shared scratchpad invites); every brief and the facts file present and
    non-empty. ``missing`` names each failure.

    Fails CLOSED on the fingerprint: an unreadable branch fingerprint, or a
    diff with no header, can prove nothing, and two ``None`` values matching
    would pass any file. The header's ``--only`` scope must equal ``only``
    (pass the same ``--only`` globs to check a subdivision diff), so a scoped
    diff never passes as the whole one, nor the reverse.
    """
    missing = []
    if not verdict["ready"]:
        missing.append("verdict not ready: " + "; ".join(verdict["blockers"]))
    for label, path in (
        [("diff", str(diff))]
        + [("brief", b) for b in briefs]
        + ([("facts", facts)] if facts else [])
    ):
        p = Path(path)
        if not p.is_file() or p.stat().st_size == 0:
            missing.append(f"{label} {path} is missing or empty")
    if not facts:
        missing.append("no --facts file named")
    if not briefs:
        missing.append("no --brief file named")
    header = read_diff_header(diff)
    live = verdict["fingerprint"]
    if live is None:
        missing.append(
            "the branch fingerprint could not be computed, so the captured diff "
            "cannot be proven current"
        )
    elif diff.is_file() and header is None:
        missing.append(
            f"diff {diff} has no review-diff header — re-run review_diff.py --out"
        )
    elif header is not None and header["fingerprint"] != live:
        missing.append(
            f"diff {diff} was captured at fingerprint {header['fingerprint']}, the "
            f"branch is at {live} — re-run review_diff.py --out"
        )
    expected = list(only or [])
    if header is not None and header["only"] != expected:
        got = ",".join(header["only"]) or "the whole diff"
        want = ",".join(expected) or "the whole diff"
        missing.append(f"diff {diff} is scoped to {got}, expected {want}")
    return {"spawn_ok": not missing, "missing": missing}


def build_parser() -> argparse.ArgumentParser:
    """The command-line parser, split from :func:`run` so a test can read it."""
    parser = argparse.ArgumentParser(prog="review_diff.py")
    parser.add_argument("--base", default="main", help="base branch (default main)")
    parser.add_argument(
        "--out",
        default=None,
        help="where to write the review diff (default: review-diff.txt in this "
        "worktree's .claude/scratch/)",
    )
    parser.add_argument(
        "--no-fetch",
        action="store_true",
        help="skip the network fetch and read the local ref",
    )
    parser.add_argument(
        "--only",
        action="append",
        default=None,
        metavar="GLOB",
        help="restrict the diff to these path globs; repeatable. Use it for "
        "the `subdivide` groups an oversized diff proposes",
    )
    parser.add_argument(
        "--paths-only",
        action="store_true",
        help="print just diff_path, diff_lines, fingerprint, ready and "
        "blockers — for a run made only to land a diff file",
    )
    parser.add_argument(
        "--spawn-check",
        action="store_true",
        help="check the spawn gate: the verdict is ready, and the --out diff "
        "(at the live fingerprint), every --brief and the --facts file exist "
        "and are non-empty. Writes nothing; exits 1 naming what is missing",
    )
    parser.add_argument(
        "--brief",
        action="append",
        default=[],
        metavar="PATH",
        help="with --spawn-check, a lens brief to check; repeatable",
    )
    parser.add_argument(
        "--facts",
        default=None,
        metavar="PATH",
        help="with --spawn-check, the facts file to check",
    )
    parser.add_argument(
        "--overlap",
        action="store_true",
        help="also report open PRs whose files intersect this diff — the "
        "in-flight hazard the base-freshness gate cannot see. Advisory, never a "
        "blocker",
    )
    parser.add_argument(
        "--gate-only",
        action="store_true",
        help="emit just the verdict fields (base freshness, ready, blockers) — "
        "for a mid-review re-check that consumes no inventory",
    )
    parser.add_argument(
        "--full",
        action="store_true",
        help="with --only, print the full verdict instead of the slice summary",
    )
    parser.add_argument(
        "--print-grep-excludes",
        action="store_true",
        help="print the exclude flags a hoisted repo-wide grep should reuse, and exit",
    )
    parser.add_argument(
        "--rebase",
        action="store_true",
        help="on a stale base, also run rebase_overlap.py's triaged rebase "
        "(signer probe, conflict prediction, merge audit) and re-gate the "
        "rebased tree; exits with the rebase's code when it is not 0",
    )
    parser.add_argument(
        "--verify",
        action="store_true",
        help="with --rebase: pass --verify to rebase_overlap.py, so a landed "
        "rebase also runs verify_head.py (exit 6 when not green)",
    )
    parser.add_argument(
        "--no-push",
        action="store_true",
        help="with --rebase: leave the landed rebase unpushed (by default it "
        "is pushed with the lease, under --verify only once green; exit 7 on "
        "a failure)",
    )
    parser.add_argument(
        "--after-output",
        metavar="FILE",
        default=None,
        help="a backgrounded run's output file: its verdict (the last line; a "
        "JSON run's rebase outcome and verify_head; a rebase_overlap.py run's "
        "triage line) and exit code print to stderr before the capture, so no "
        "read_result.py turn precedes it",
    )
    return parser


def after_output_line(path: Path) -> str:
    """``Gate: <last line> (exit code N)`` of a background run's output file,
    the form ``review_summary.py --gate-output`` heads the summary with. A
    trailing harness ``[exited with code N]`` marker is said beside the run's
    own last line. Self-contained on purpose: importing the summary tool here
    would widen the tools' import closure that CI's reach filter mirrors."""
    try:
        lines = [
            ln.strip()
            for ln in path.read_text(encoding="utf-8", errors="replace").splitlines()
            if ln.strip()
        ]
    except OSError as exc:
        raise ReviewDiffError(f"--after-output: cannot read {path}: {exc}") from exc
    marker = re.fullmatch(r"\[exited with code (-?\d+)\]", lines[-1]) if lines else None
    if marker:
        lines.pop()
    suffix = f" (exit code {marker.group(1)})" if marker else ""
    if not lines:
        return f"Gate: (no output){suffix}"
    return f"Gate: {_output_gist(lines)}{suffix}"


def _output_gist(lines: list[str]) -> str:
    """What a background run's output says: its last line, except where that
    line is no verdict. A ``review_diff.py --rebase --verify`` run ends on the
    JSON's closing brace, so the gist is its rebase outcome and ``verify_head``
    line, parsed from the first line that opens the object (a run can print
    text before it); a ``rebase_overlap.py`` run opens on its triage line,
    which leads. A JSON tail with no verdict in it never stands for the run."""
    if lines[-1] == "}" and "{" in lines:
        try:
            doc = json.loads("\n".join(lines[lines.index("{") :]))
        except ValueError:
            doc = None
        if isinstance(doc, dict):
            rebase = doc.get("rebase")
            verify = doc.get("verify")
            parts = [
                f"rebase {rebase['outcome']}"
                if isinstance(rebase, dict) and "outcome" in rebase
                else "",
                verify["verify_head"]
                if isinstance(verify, dict)
                and isinstance(verify.get("verify_head"), str)
                else "",
            ]
            blockers = doc.get("blockers")
            if doc.get("ready") is False and parts[0]:
                # A landed rebase can still leave the tree not ready.
                first = blockers[0] if isinstance(blockers, list) and blockers else "?"
                parts.append(f"NOT READY ({first})")
            gist = "; ".join(p for p in parts if p)
            if gist:
                return gist
    tail = lines[-1]
    if lines[0].startswith("rebase-overlap") and len(lines) > 1:
        # Its JSON tail is no verdict; only a closing line of prose is kept.
        return (
            lines[0]
            if tail.endswith(("}", "]", "},", "],"))
            else f"{lines[0]} … {tail}"
        )
    return lines[0] if tail == "}" and len(lines) > 1 else tail


def run(argv: list[str]) -> int:
    parser = build_parser()
    args = parser.parse_args(argv[1:])
    if args.after_output:
        print(after_output_line(Path(args.after_output)), file=sys.stderr)
    if args.verify and not args.rebase:
        parser.error("--verify needs --rebase: it verifies the rebased tree")
    if args.no_push and not args.rebase:
        parser.error("--no-push needs --rebase: it governs the rebase's push")
    if args.rebase and (args.no_fetch or args.spawn_check or args.only):
        parser.error(
            "--rebase fetches and rewrites HEAD; drop --no-fetch / --spawn-check "
            "/ --only"
        )

    # A pure query about the exclude lists: no repo state, no --out, no git.
    if args.print_grep_excludes:
        json.dump(grep_excludes(), sys.stdout, indent=2)
        sys.stdout.write("\n")
        return 0

    rebase_code = 0

    def run_gate(out: Path) -> dict:
        nonlocal rebase_code
        verdict = gate(
            args.base,
            out,
            fetch=not args.no_fetch,
            only=args.only,
            overlap=args.overlap,
        )
        triage = verdict.get("rebase_overlap")
        # A rebase about to run prints its own line, which repeats the triage's.
        rebases = (
            args.rebase and triage and "error" not in triage and verdict["fetched"]
        )
        if triage and not rebases:
            print(
                triage.get("summary") or f"rebase-overlap: {triage.get('error')}",
                file=sys.stderr,
            )
        if not args.rebase:
            return verdict
        # The re-gate needs no second fetch: the rebase landed on the ref
        # this call just fetched.
        rebase_code, verdict = rebase_and_recheck(
            verdict,
            lambda: gate(
                args.base, out, fetch=False, only=args.only, overlap=args.overlap
            ),
            verify=args.verify,
            push=not args.no_push,
        )
        if "rebase" in verdict:
            print(verdict["rebase"]["summary"], file=sys.stderr)
        return verdict

    if args.spawn_check:
        if args.out is None:
            raise ReviewDiffError("--spawn-check needs --out, the diff to check")
        # Gated on a private diff, like --gate-only, so the check can never
        # rewrite the file it is checking.
        with tempfile.TemporaryDirectory() as tmp:
            verdict = run_gate(Path(tmp) / "spawn-probe.diff")
        result = spawn_check(
            verdict, Path(args.out), args.brief, args.facts, only=args.only
        )
        json.dump(result, sys.stdout, indent=2)
        sys.stdout.write("\n")
        return 0 if result["spawn_ok"] else 1

    if args.gate_only:
        # A probe writes NO diff where a reader would look, whatever `--out`
        # says. It used to rewrite the shared `--out` file, so a mid-review probe
        # against a moved base replaced the diff the cross-check was about to read
        # (a 99-line diff became 2,706 lines carrying a merged PR in reverse).
        # The gating still needs a diff for `diff_empty` and the prose shape, so
        # it gets a private one that dies with the call.
        with tempfile.TemporaryDirectory() as tmp:
            verdict = run_gate(Path(tmp) / "gate-probe.diff")
    else:
        if args.out is None:
            # This worktree's scratch directory, which a multi-day park keeps.
            try:
                args.out = str(default_out("review-diff.txt"))
            except ValueError as e:
                raise ReviewDiffError(f"--out: {e}") from e
        refusal = shared_root_refusal(args.out)
        if refusal is not None:
            raise ReviewDiffError(refusal)
        verdict = run_gate(Path(args.out))
    # Narrow AFTER gating, never instead of it: the exit status below and the
    # blockers both have to reflect the full computation, so --gate-only is a
    # projection of the answer and not a cheaper way of reaching one.
    #
    # A stale base prints the gate fields only, whatever else was asked: its
    # inventory lists the base's own commits as phantom hunks, and the next
    # step is always "rebase and re-run". One such call printed 60 files, 52 of
    # them the base's, plus an 8-PR overlap block.
    if args.gate_only or verdict["stale"]:
        shown = gate_only(verdict)
    elif args.paths_only:
        shown = project(verdict, PATHS_FIELDS)
    elif args.only and not args.full:
        shown = project(verdict, ONLY_FIELDS)
    else:
        shown = verdict
    json.dump(shown, sys.stdout, indent=2)
    sys.stdout.write("\n")
    # Exit non-zero when the gate says don't fan out, so a caller that only
    # checks the status still can't proceed on a stale base. A `--rebase` that
    # held, stopped or lost a line says so in its own code (rebase_overlap's).
    if rebase_code:
        return rebase_code
    return 0 if verdict["ready"] else 1


def main() -> int:
    try:
        return run(sys.argv)
    except ReviewDiffError as e:
        print(f"error: {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
