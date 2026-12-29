#!/usr/bin/env python3
# cspell:word valueonly
"""Race the abridged local checks against CI for one HEAD, in one call.

A verification point used to be turns: run ``make lint-abridged``, read it,
run ``make test-abridged``, read it, then wait on CI for the same commit and
read that. Each wait was a turn replayed on every later one. This tool does
the whole fall-through inside one Bash call::

    python3 .claude/tools/verify_head.py
    python3 .claude/tools/verify_head.py --pr 656 --timeout 2400
    python3 .claude/tools/verify_head.py --full
    python3 .claude/tools/verify_head.py --print-doctest-retry <log>

1. **Record HEAD's SHA** and start the local run: ``make lint-abridged``,
   then ``make test-abridged`` — sequential, since both want the cargo pool
   lock. Each stage is its own process group, logged under the checks
   watcher's log directory (``wait_for_checks.py``), never to the session.
2. **Poll CI when HEAD is pushed and the tree clean** (HEAD is its
   upstream, nothing uncommitted — CI checks the commit, the local stages
   the tree): every ``--interval`` seconds (default ``gate.pr_poll_s``, else
   20 — the one knob every PR wait reads), one
   ``gh pr view --json headRefOid`` and the watcher's own
   ``gh pr checks --json`` read, believed only while the PR's head is this
   SHA. Otherwise the run is local only and the verdict says why.
3. **Each check settles on whichever side finishes first.** Every ``Lint*``
   check green (``Lint``, ``Lint (clippy)``, ``Lint (rustdoc)``,
   ``Lint (tools-tests)``) kills the local lint; every ``Tests*`` check
   green — which is how
   CI's ``code`` filter reports a PR no test can see — kills or skips the
   local test. A ``skipping`` job verified nothing (its ``Detect changes``
   failed), so it never settles a check. A
   local pass is a pass: CI's full sweep still completes behind it, and the
   merge queue runs it again, so nothing reaches main on an abridged run.
4. **A red on either side ends the race.** A CI failure kills the local run
   and names the job; a local failure names the log line and leaves CI
   running.
   **One exception: the E0463 doctest race.** A local test red whose only
   failures are doctests that could not find a crate (``error[E0463]``,
   every other test binary green) is taken as the unlocked doctest phase
   racing the cargo pool, not the change: a sibling's rewrite of a shared
   upstream slot (an unhashed cdylib crate's rlib before cargo 1.100).
   That covers rustdoc failing to
   compile the crate itself before any doctest ran. The doctests alone are
   rerun once, at the same scope less every crate whose lib sets
   ``doctest = false`` (an explicit ``--doc`` overrides the flag), and that
   rerun settles the check; the
   verdict line carries ``recovered=doctest-e0463`` (before ``ci=``) so the
   retry is never silent. Whenever the retry starts, the line also carries
   ``race=lane:<CARGO_BUILD_BUILD_DIR>,key:<RUSTC_WORKSPACE_WRAPPER>,crate:<name>``,
   naming the lane and key the sibling's rewrite hit and the crate rustdoc
   then could not resolve (one on the stale edge, not necessarily the
   rewritten file).
   ``--print-doctest-retry LOG`` prints that retry for a plain
   ``make test`` log and exits, racing nothing.
5. **HEAD moving** ends the race (commit, then call again). A failed head
   read is unknown, not a move: the race reads again, and
   :data:`MAX_HEAD_ERRORS` failures in a row end it ``GIT-UNREADABLE``. No
   ``GREEN`` is emitted on a tick whose read failed. ``--timeout``
   bounds it; a CI read failing :data:`MAX_CI_ERRORS` times in a row stops
   the polling, and the local side settles alone.
6. **The kill is a process-group signal** (``killpg``, never the leader
   alone), so no orphan ``rustc`` keeps the pool lock. That lock is a file
   lock released on process death, and cargo discards a partial artifact on
   its next run.

**``--full`` is the merge gate's run.** The stages become the CI-mirror
manifest's distinct local targets (``cfg/ci-mirror.json``, read by
``ci_mirror.py``) in manifest order: ``lint`` first, then ``decks-build``,
``tools-tests``, ``test`` and the rest, each its own process group as
above, the E0463 recovery kept for the ``test`` stage. **Only what the
branch reaches runs** (:func:`reach_plan`): the merge-base diff plus the
uncommitted tree resolves to the manifest's reach classes (``ci_reach.py``),
and a target none of whose classes is reached is skipped, as is a
reach-gated ``lint`` hook (``clippy``, ``rustdoc``, the frontend checks,
passed as pre-commit's ``SKIP``); the file-level hooks always run. Each skip
prints one line before the race, and the verdict carries
``skipped=<targets>,lint:<hook>``; a git failure or an unclaimed path skips
nothing. CI settles a stage
only when every context that target mirrors is
green, and the verdict line carries ``mode=full`` after the SHA. A context
with no local mirror (``Frontend``, ``Detect changes``, ``Semantic PR``) is
never read here: a GREEN covers the local mirrors only, and the CI wait
gates the rest.

**``--full`` remembers its local passes** (``gate_memory.py``): a target whose
input files (those its reach classes claim) and command are byte-for-byte what
they were at its last local pass is not run, prints one
``verify-head: remembered <target> …`` line naming that pass's commit, and
the verdict carries ``remembered=<target>@<sha12>``. The record lives in the
worktree's scratch directory and is dropped whole when the manifest, the
gate's tools, the toolchain pin or a lockfile changes. The keys are read
inside the gate slot and again after the race; a remembered target whose
inputs moved meanwhile is forgotten and the verdict reads ``HEAD-MOVED``. A
remembered pass settles no remote check. **``--force``** runs every manifest
target, ignoring the reach classes and the record.

**``--full`` holds a machine-wide gate slot** (``gate_slots.py``) for its
whole run, waiting asleep while ``gate.slots`` others are in progress; the
wait precedes the race's clock, so it counts toward no ``--timeout``, and the
stages inherit the slot, so the ``tools-tests`` stage never waits on it.

**``--remote-started``** is the gate's race (``ci_runs.py gate``): HEAD is
the trigger commit, whose remote run is already going. A read finding no
check on it is not started, never green or red, and :data:`NO_CHECKS_READS`
such reads in a row end the race ``NO-CHECKS``, a refusal. While the run
waits for a slot, CI is read every ``--interval``: a raced check red, or
every one green, gives up the wait and settles the verdict from CI with
nothing run locally. The red rule's cancel of the remote run is the gate's.

**A head carrying ``skip-checks: true``** started no remote run, so CI is
not polled and ``ci=`` reads ``not-consulted(skipped-by-trailer)``: a race on
an intermediate head settles locally rather than waiting out the timeout.
The one trailer-free head is the trigger commit ``ci_runs.py`` makes.

**``--gate-out PATH``** (abridged runs only) folds in the freshness re-check
that used to follow a green verify as its own turn: after a ``GREEN`` it runs
``review_diff.py --base <--base> --gate-only``, writes that JSON to ``PATH``
and prints ``verify-head: gate ready=… fresh=… head=… fingerprint=…
run=<targets>`` (``blocker=`` when not ready, ``run=withheld(rebase due)``
while ``targets`` is null; ``gate unread`` / ``gate unwritten`` when it has
no capture to act on). The exit stays the verify's; act on ``ready`` as on
the capture's.

Prints one verdict line, then appends the machine-load probe's ``--sample``
line to the fleet log (best-effort)::

    verify-head: GREEN sha=0123456789ab \
lint=ci:green[Lint,Lint (clippy),Lint (rustdoc),Lint (tools-tests)] \
test=local:green[/…/verify-head-0123456789ab-test.log] wall=212s \
killed=lint ci=consulted

``outcome`` is ``GREEN`` / ``RED`` / ``HEAD-MOVED`` / ``GIT-UNREADABLE`` /
``TIMEOUT`` / ``NO-CHECKS``. A ``HEAD-MOVED`` carries ``moved=``, the path
that fired: ``head:<sha12>`` (the SHA now checked out) or
``inputs:<targets>`` (remembered targets whose inputs changed). Each check
is ``<side>:<state>[<detail>]``, ``side`` ``ci`` / ``local`` / ``-`` (never
settled), detail the job name or the log path (``path:line: text`` on a
local red). ``ci`` is ``consulted`` or ``not-consulted(<why>)``: on
``unpushed`` or ``dirty`` push for the full sweep, and on ``unreachable`` run
``make lint`` / ``make test`` before trusting a local green. **Compare the
``sha`` with HEAD before acting on the verdict.**

Exit 0 on ``GREEN``, 1 on anything else, 2 on a usage error.

Standard library only; not a Cargo workspace member (``CLAUDE.md`` → "Skill
tooling"). Tests: ``tests/test_verify_head.py``, via ``make tools-tests``.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shlex
import signal
import subprocess
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

import ci_mirror
import ci_reach
import ci_verdicts
import gate_memory
import gate_slots
import tree_fingerprint
import wait_for_checks as wfc

#: The two checks, in local run order, and the make target each runs.
STAGES = (("lint", ["make", "lint-abridged"]), ("test", ["make", "test-abridged"]))

#: CI's check for each stage: every ``Lint*`` job, and every ``Tests*`` job.
CI_LINT = re.compile(r"^Lint\b")
CI_TEST = re.compile(r"^Tests\b")

#: The jobs that must all have registered before a check reads green, so a
#: subset that registered (and passed) first cannot settle it early. The
#: cargo-backed hooks and the tools tests run in their own jobs, so ``Lint``
#: alone is not lint.
LINT_JOBS = frozenset({"Lint", "Lint (clippy)", "Lint (rustdoc)", "Lint (tools-tests)"})
TEST_JOBS = frozenset(
    {"Tests", "Tests (no teardown)", "Tests (asm parity)", "Tests (Postgres)"}
)

#: Each stage's CI check: the pattern naming its jobs, and the jobs that
#: must all have registered.
Buckets = dict[str, tuple[re.Pattern, frozenset[str]]]
ABRIDGED_BUCKETS: Buckets = {"lint": (CI_LINT, LINT_JOBS), "test": (CI_TEST, TEST_JOBS)}

DEFAULT_TIMEOUT = 3600

#: Consecutive failed CI reads before the race stops consulting CI.
MAX_CI_ERRORS = 3

#: The outcome of a ``--remote-started`` race whose head still had no check
#: after :data:`NO_CHECKS_READS` reads in a row: a refusal, never a pass.
NO_CHECKS = "NO-CHECKS"

#: Those reads: the CI wait's own bound on a no-checks read.
NO_CHECKS_READS = wfc.MAX_NONE_ROUNDS

#: The outcome when HEAD could not be read :data:`MAX_HEAD_ERRORS` times in a
#: row: git is failing, and nothing says the head moved. Never a pass.
GIT_UNREADABLE = "GIT-UNREADABLE"

#: Those reads, one per tick.
MAX_HEAD_ERRORS = 5

#: Seconds between local-process polls; CI is polled every ``interval``.
TICK = 1.0

#: Seconds a killed group gets after SIGTERM before SIGKILL.
KILL_GRACE = 5.0

#: The first line of a local log that names a failure, else its last line.
_FAIL_LINE = re.compile(r"\.Failed$|FAILED|^error(\[|:)|panicked at")

#: The pseudo-stage that reruns only the doctests after the E0463 race.
DOC_RETRY = "test-doc"

#: The ``recovered=`` value naming that recovery on the verdict line.
DOCTEST_RACE = "doctest-e0463"

#: The ``recovered=`` value for a stage rerun after the shared sbpf toolchain
#: was briefly not found (another session touching it); a plain re-run was green.
TOOLCHAIN_FLAKE = "sbpf-toolchain-missing"

#: A log line saying the sbpf toolchain could not be found or is not installed.
_TOOLCHAIN_MISSING = re.compile(
    r"toolchain.*sbpf.*(not (found|installed)|no such|cannot find)"
    r"|(not (found|installed)|no such|cannot find).*toolchain.*sbpf"
    r"|sbpf.*toolchain.*(not (found|installed)|no such|cannot find)",
    re.IGNORECASE,
)

#: Where cargo's doctest run for one crate begins in a ``cargo test`` log.
_DOC_HEADER = re.compile(r"^\s*Doc-tests\s+\S+")

#: One failing test's block header in the test harness's ``failures:`` section.
_FAILURE_HEADER = re.compile(r"^---- .+ stdout ----$")

#: A compiler error's code, e.g. ``E0463`` in ``error[E0463]: …``.
_ERROR_CODE = re.compile(r"^error\[(E\d+)\]")

#: The crate an E0463 names; rustc backticks it, a pasted log may not.
_MISSING_CRATE = re.compile(r"error\[E0463\]: can't find crate for `?(\w+)`?")

#: The ``cargo metadata`` target kinds of a lib whose doctests ``--doc``
#: compiles: cargo reports a lib's kind as its crate types.
LIB_KINDS = frozenset({"lib", "rlib", "dylib", "proc-macro"})

#: Seconds the retry waits on ``cargo metadata`` before skipping nothing.
#: Kept short: the read runs inside ``start``'s spawn window, where a
#: signal is held until the stage is recorded.
METADATA_TIMEOUT = 10

#: The scoped test command ``cargo_scope.py`` echoes before running it.
_SCOPED_TEST = re.compile(r"^cargo_scope: (cargo test\b.*)$")

#: The ``ci=`` field when CI was not consulted, last on the line so it can
#: carry the instruction that goes with it.
NOT_PUSHED = "not-consulted(unpushed) - push for the full sweep"
DIRTY = "not-consulted(dirty) - commit and push for the full sweep"
UNREACHABLE = "not-consulted(unreachable) - run make lint and make test"
SKIPPED_BY_TRAILER = "not-consulted(skipped-by-trailer)"


#: The ``lint`` target, whose reach-gated hooks a gate run can skip.
LINT_TARGET = "lint"

#: ``--gate-out``'s freshness re-check, the verify's other order: the
#: ``--gate-only`` capture ``review-pr`` step 11 reads its suites from.
REVIEW_DIFF = Path(__file__).with_name("review_diff.py")


def gate_check(base: str, out: Path, run=subprocess.run) -> str:
    """Run ``review_diff.py --base <base> --gate-only``, write its JSON to
    ``out`` and return one ``verify-head: gate …`` line digesting it.

    Never ``--verify``, which runs this tool: the call cannot recurse. A
    capture that printed no JSON object is reported on the line, never read
    as ready, and leaves ``out`` absent; one that cannot be written reads
    ``gate unwritten``, never ready, and the verify's exit stands.
    """
    try:
        out.unlink(missing_ok=True)
    except OSError as exc:
        return f"verify-head: gate unwritten - {exc}"
    proc = run(
        [sys.executable, str(REVIEW_DIFF), "--base", base, "--gate-only"],
        capture_output=True,
        text=True,
        errors="replace",
        check=False,
    )
    try:
        verdict = json.loads(proc.stdout)
    except ValueError:
        verdict = None
    if not isinstance(verdict, dict):
        lines = (proc.stderr or proc.stdout or "").strip().splitlines()
        return f"verify-head: gate unread - {lines[-1] if lines else 'no output'}"
    try:
        out.write_text(json.dumps(verdict, indent=2) + "\n")
    except OSError as exc:
        # Never a `ready=` line over a file that is not there.
        return f"verify-head: gate unwritten - {exc}"
    ready = bool(verdict.get("ready"))
    parts = [
        f"ready={str(ready).lower()}",
        f"fresh={str(bool(verdict.get('base_fresh'))).lower()}",
        f"head={str(verdict.get('head') or '')[:12]}",
        f"fingerprint={str(verdict.get('fingerprint') or '')[:12]}",
    ]
    targets = verdict.get("targets")
    if isinstance(targets, list):
        run_now = [
            str(t.get("target"))
            for t in targets
            if isinstance(t, dict) and t.get("run")
        ]
        parts.append(f"run={','.join(run_now) or 'none'}")
    else:
        parts.append("run=withheld(rebase due)")
    if not ready:
        blockers = verdict.get("blockers") or ["not ready"]
        parts.append(f"blocker={blockers[0]}")
    return f"verify-head: gate {' '.join(parts)} | {out}"


def full_plan(
    rows: list[ci_mirror.Row],
    skip: frozenset[str] = frozenset(),
    skip_hooks: tuple[str, ...] = (),
) -> tuple[tuple[tuple[str, list[str]], ...], Buckets]:
    """``--full``'s stages, one per distinct local target in the manifest
    less ``skip``, and each stage's CI check: exactly the contexts that
    target mirrors. ``skip_hooks`` reaches the lint stage as pre-commit's
    ``SKIP``, which ``lint_paths.py`` keeps."""
    targets = [t for t in ci_mirror.local_targets(rows) if t not in skip]

    def cmd(t: str) -> list[str]:
        if t == LINT_TARGET and skip_hooks:
            return ["env", f"SKIP={','.join(skip_hooks)}", "make", t]
        return ["make", t]

    stages = tuple((t, cmd(t)) for t in targets)
    buckets: Buckets = {}
    for t in targets:
        contexts = ci_mirror.contexts_for(rows, t)
        names = "|".join(re.escape(c) for c in sorted(contexts))
        buckets[t] = (re.compile(f"^(?:{names})$"), contexts)
    return stages, buckets


@dataclass
class Settled:
    side: str  # ci | local
    green: bool
    detail: str


@dataclass
class Race:
    sha: str
    settled: dict[str, Settled] = field(default_factory=dict)
    killed: list[str] = field(default_factory=list)
    outcome: str = ""
    ci_note: str = ""
    recovered: str = ""
    race: str = ""  # :func:`race_attribution`, set only when the retry starts
    order: list[str] = field(default_factory=lambda: [n for n, _ in STAGES])
    mode: str = ""  # "" for the abridged pair, "full" under --full
    skipped: list[str] = field(default_factory=list)  # targets out of reach
    remembered: list[str] = field(default_factory=list)  # "<target>@<sha12>"
    moved: str = ""  # which path set HEAD-MOVED


def log_path_for(sha: str, stage: str) -> Path:
    """A stage's log, in the checks watcher's directory, keyed on the SHA."""
    return wfc.log_dir() / f"verify-head-{sha[:12]}-{stage}.log"


def failure_line(log: Path) -> str:
    """``path:line: text`` for the line a local red should be read at."""
    try:
        lines = log.read_text(errors="replace").splitlines()
    except OSError:
        return str(log)
    hit = next(
        (i for i, text in enumerate(lines) if _FAIL_LINE.search(text.strip())), None
    )
    if hit is None:
        hit = max((i for i, text in enumerate(lines) if text.strip()), default=-1)
    if hit < 0:
        return str(log)
    return f"{log}:{hit + 1}: {lines[hit].strip()[:160]}"


def _doc_section(log: Path) -> tuple[list[str], list[str]] | None:
    """A test log split at its first ``Doc-tests`` header, or ``None`` when
    it is unreadable or has no doctest section."""
    try:
        lines = log.read_text(errors="replace").splitlines()
    except OSError:
        return None
    first_doc = next((i for i, t in enumerate(lines) if _DOC_HEADER.match(t)), None)
    if first_doc is None:
        return None
    return lines[:first_doc], lines[first_doc:]


def is_doctest_race(log: Path) -> bool:
    """Whether a red test log is the pool's E0463 doctest race and nothing else.

    The shape: every unit and integration binary passed (cargo runs the
    doctests last and stops at the first red binary, so reaching them proves
    that), and the doctest section failed only on ``error[E0463]`` — a crate
    not found although the rlib is on disk. It comes in two forms: every
    failing doctest's block carries the E0463, or rustdoc failed compiling
    the crate itself before any doctest ran, so there are no blocks and the
    E0463 sits directly under the ``Doc-tests`` header. A real doctest
    failure beside it, any other error code in the section, or an E0463
    outside the doctests (a genuine build break), is not the race.
    """
    split = _doc_section(log)
    if split is None:
        return False
    before, doc = split
    if any("E0463" in t or "test result: FAILED" in t for t in before):
        return False
    blocks: list[list[str]] = []
    open_block = False
    for text in doc:
        if _FAILURE_HEADER.match(text.strip()):
            blocks.append([])
            open_block = True
        elif text.strip() == "failures:" or text.startswith("test result:"):
            open_block = False  # The name list that follows is not a block.
        elif open_block:
            blocks[-1].append(text)
    if blocks:
        return all(any("E0463" in t for t in b) for b in blocks)
    # The crate-compile form: no doctest ran, so only E0463 errors may appear.
    codes = [m.group(1) for t in doc if (m := _ERROR_CODE.match(t.strip()))]
    return bool(codes) and all(c == "E0463" for c in codes)


def is_toolchain_missing(log: Path) -> bool:
    """Whether a red stage log names the sbpf toolchain as not found — the one
    environment flake the gate re-runs (once per stage); nothing else is."""
    try:
        text = log.read_text(errors="replace")
    except OSError:
        return False
    return any(_TOOLCHAIN_MISSING.search(line) for line in text.splitlines())


def race_attribution(log: Path, env=None) -> str:
    """The ``race=`` field naming what the E0463 race ran under.

    ``lane`` is the session's ``CARGO_BUILD_BUILD_DIR``, else any set
    ``CARGO_TARGET_DIR`` (a pre-split session's lane), ``key`` its
    ``RUSTC_WORKSPACE_WRAPPER`` (``-`` when unset), and ``crate`` every crate
    rustdoc could not find in the doctest section, ``+``-joined. The trigger is
    a sibling's rewrite of a shared upstream slot; the crate named sits on
    the stale edge and need not be the rewritten one. A key naming another
    checkout points at a shared key; one naming this checkout points at a
    slot the key cannot reach, an unhashed cdylib rlib (a cargo before 1.100,
    or a layout change ``test_shell_cargo_pool.py`` flags).
    """
    env = os.environ if env is None else env
    split = _doc_section(log)
    crates: list[str] = []
    for text in split[1] if split else []:
        hit = _MISSING_CRATE.search(text)
        if hit and hit.group(1) not in crates:
            crates.append(hit.group(1))
    lane = env.get("CARGO_BUILD_BUILD_DIR") or env.get("CARGO_TARGET_DIR") or "-"
    key = env.get("RUSTC_WORKSPACE_WRAPPER") or "-"
    return f"lane:{lane},key:{key},crate:{'+'.join(crates) or '-'}"


def workspace_metadata() -> dict | None:
    """A live ``cargo metadata --no-deps``, or ``None`` when cargo cannot
    answer (the retry then skips nothing)."""
    try:
        proc = subprocess.run(
            ["cargo", "metadata", "--format-version", "1", "--no-deps"],
            capture_output=True,
            text=True,
            timeout=METADATA_TIMEOUT,
        )
        found = json.loads(proc.stdout) if proc.returncode == 0 else None
    except (OSError, ValueError, subprocess.SubprocessError):
        return None
    return found if isinstance(found, dict) else None


def doc_off_packages(metadata: dict | None) -> set[str]:
    """Every workspace member whose lib target sets ``doctest = false``.

    A plain ``cargo test`` honors the flag, but an explicit ``--doc``
    overrides it and compiles that crate's doctests anyway, so the retry
    has to leave these crates out by name.
    """
    if not metadata:
        return set()
    members = set(metadata.get("workspace_members", []))
    return {
        package["name"]
        for package in metadata.get("packages", [])
        if package.get("id") in members
        and any(
            LIB_KINDS & set(target.get("kind", [])) and target.get("doctest") is False
            for target in package.get("targets", [])
        )
    }


def _drop_packages(cmd: list[str], skip: set[str]) -> list[str]:
    """``cmd`` without the ``-p`` selections in ``skip`` or their
    ``--features`` entries."""
    out: list[str] = []
    args = iter(cmd)
    for arg in args:
        if arg in ("-p", "--package"):
            name = next(args, "")
            if name not in skip:
                out += [arg, name]
        elif arg == "--features":
            kept = [
                feature
                for feature in next(args, "").split(",")
                if feature and feature.split("/", 1)[0] not in skip
            ]
            if kept:
                out += [arg, ",".join(kept)]
        else:
            out.append(arg)
    return out


def doctest_retry_cmd(log: Path, metadata=None) -> list[str]:
    """``cargo test --doc`` at the scope the failed run used, less every
    crate whose doctests are off.

    ``cargo_scope.py`` echoes each command it runs, so the last echoed
    ``cargo test`` line is the failed run's exact package and feature set;
    with none to read, the workspace doctests. The crates
    :func:`doc_off_packages` names are dropped from a ``-p`` scope and
    ``--exclude``-d from a workspace one; when ``metadata`` is ``None`` it is
    read live.
    """
    skip = doc_off_packages(workspace_metadata() if metadata is None else metadata)
    try:
        lines = log.read_text(errors="replace").splitlines()
    except OSError:
        lines = []
    cmd = ["cargo", "test"]
    for text in reversed(lines):
        hit = _SCOPED_TEST.match(text.strip())
        if hit:
            cmd = shlex.split(hit.group(1))
            break
    if any(arg in ("-p", "--package") for arg in cmd):
        cmd = _drop_packages(cmd, skip)
        if not any(arg in ("-p", "--package") for arg in cmd):
            # Every selected crate has its doctests off: nothing to rerun.
            return ["true"]
    elif skip:
        if "--workspace" not in cmd:
            cmd.append("--workspace")
        for name in sorted(skip):
            cmd += ["--exclude", name]
    return [*cmd, "--doc"]


class Stage:
    """One local stage, run as its own process group."""

    def __init__(self, name: str, cmd: list[str], log: Path):
        self.name = name
        self.log = log
        with open(log, "wb") as out:
            self.proc = subprocess.Popen(
                cmd, stdout=out, stderr=subprocess.STDOUT, start_new_session=True
            )

    def poll(self) -> int | None:
        return self.proc.poll()

    def kill(self) -> None:
        """SIGTERM the group, then SIGKILL it whatever the leader did.

        The leader exiting inside the grace does not empty the group: a
        child ignoring SIGTERM would outlive it holding the pool lock. The
        grace waits without reaping, so the zombie leader keeps the pgid
        from being recycled before the SIGKILL lands.
        """
        if not _signal_group(self.proc.pid, signal.SIGTERM):
            self.proc.wait()
            return
        self._await_exit(KILL_GRACE)
        self.force()

    def force(self) -> None:
        """SIGKILL the group and reap the leader; a no-op on an empty group."""
        _signal_group(self.proc.pid, signal.SIGKILL)
        self.proc.wait()

    def _await_exit(self, grace: float) -> None:
        """Wait up to ``grace`` for the leader to exit, leaving it a zombie."""
        if self.proc.returncode is not None or not hasattr(os, "waitid"):
            try:
                self.proc.wait(timeout=grace)
            except subprocess.TimeoutExpired:
                pass
            return
        deadline = time.monotonic() + grace
        flags = os.WEXITED | os.WNOHANG | os.WNOWAIT
        while time.monotonic() < deadline:
            try:
                if os.waitid(os.P_PID, self.proc.pid, flags) is not None:
                    return
            except ChildProcessError:
                return
            time.sleep(0.05)


def _signal_group(pgid: int, sig: int) -> bool:
    """``killpg``; ``False`` when the group is gone rather than signalled.

    A group already gone is ESRCH on Linux but EPERM on macOS when only
    zombies remain, and EPERM too when the pgid was recycled to another
    user's group. Either way there is nothing left of the stage to stop.
    (A pgid recycled to a group of this user's would still be signalled;
    keeping the leader a zombie through :meth:`Stage.kill` is the guard.)
    """
    try:
        os.killpg(pgid, sig)
    except (ProcessLookupError, PermissionError):
        return False
    return True


def _git(args: list[str]) -> str:
    done = subprocess.run(["git", *args], capture_output=True, text=True, check=False)
    return done.stdout.strip() if done.returncode == 0 else ""


def read_head() -> str:
    return _git(["rev-parse", "HEAD"])


def diff_files(base: str = "origin/main") -> list[str] | None:
    """The paths the local stages would test that differ from ``base``:
    the merge-base diff to HEAD plus the uncommitted tree, renames split
    into both sides as the CI path filter sees them. ``None`` when git
    cannot say, so nothing is skipped."""
    merge_base = _git(["merge-base", "HEAD", base])
    if not merge_base:
        return None
    files: list[str] = []
    for args in (
        ["diff", "--name-only", "--no-renames", merge_base, "HEAD"],
        ["diff", "--name-only", "--no-renames", "HEAD"],
        ["ls-files", "--others", "--exclude-standard"],
    ):
        done = subprocess.run(
            ["git", *args],
            capture_output=True,
            text=True,
            check=False,
        )
        if done.returncode != 0:
            return None
        files += done.stdout.splitlines()
    return sorted(set(filter(None, files)))


@dataclass(frozen=True)
class ReachPlan:
    """What a gate run skips: targets and lint hooks out of reach, each with
    its one printed line."""

    targets: list[str]
    hooks: list[str]
    lines: list[str]

    @property
    def verdict(self) -> list[str]:
        """The verdict's ``skipped=`` entries: targets, then ``lint:<hook>``."""
        return [*self.targets, *(f"{LINT_TARGET}:{h}" for h in self.hooks)]


def reach_plan(
    rows: list[ci_mirror.Row],
    hooks: dict[str, str],
    files: list[str] | None,
    root: str | None = None,
) -> ReachPlan:
    """Resolve ``files`` to reach classes (``ci_reach.reached``) and name
    every target and gated hook none of whose classes is reached."""
    classes = ci_reach.reached(files, root)
    have = ",".join(c for c in ci_mirror.CLASSES if c in classes)
    targets = ci_reach.unreached_targets(rows, classes)
    gated = ci_reach.skipped_hooks(hooks, classes)
    lines = [
        f"verify-head: skipped {t} (reach "
        f"{','.join(sorted(ci_mirror.target_classes(rows, t)))}; branch reaches {have})"
        for t in targets
    ]
    lines += [
        f"verify-head: skipped {LINT_TARGET} hook {h} (reach {hooks[h]}; "
        f"branch reaches {have})"
        for h in gated
    ]
    return ReachPlan(targets, gated, lines)


def skipped_by_trailer(sha: str) -> bool:
    """Whether the commit carries a ``skip-checks: true`` trailer, the one
    GitHub reads to start no ``pull_request`` run for a pushed head."""
    values = _git(["log", "-1", "--format=%(trailers:key=skip-checks,valueonly)", sha])
    return any(v.strip().lower() == "true" for v in values.splitlines())


def local_only_reason(sha: str) -> str:
    """Why CI cannot speak for this tree, or ``""`` when it can.

    CI checks the pushed commit and the local stages check the working tree,
    so a CI verdict settles a check only when the two are the same bytes:
    HEAD is its upstream and nothing is uncommitted. A head carrying the
    ``skip-checks: true`` trailer started no remote run at all, so there is
    nothing to wait for and the race settles locally.
    """
    if skipped_by_trailer(sha):
        return SKIPPED_BY_TRAILER
    if _git(["rev-parse", "@{upstream}"]) != sha:
        return NOT_PUSHED
    if _git(["status", "--porcelain"]):
        return DIRTY
    return ""


def bucket_state(
    checks: list[dict], pattern: re.Pattern, expected: frozenset[str]
) -> tuple[str, str]:
    """``green`` / ``red`` / ``pending`` for the checks ``pattern`` names.

    Only ``pass`` is green. CI's ``code`` filter reports an excluded PR's
    Tests jobs as passing; a ``skipping`` one means its ``Detect changes``
    failed, so it verified nothing and stays pending for the local side to
    settle. Green also needs every ``expected`` job registered, so a passing
    subset reads as pending. ``cancel`` reads as pending too: a run cancelled
    on this SHA verified nothing, and the gate's red rule cancels only once
    the race has ended, so a cancel the race reads is never this race's
    (an earlier gate run on the same SHA may have made it). On PR 1027 it
    was a re-run of a stale SHA's Lint run, which shared the PR's
    concurrency group and evicted the head's; read as red, that one
    foreign cancel made the gate cancel the other runs and exit 4. Pending
    leaves the stage to the local side, which still settles it.
    """
    mine = [c for c in checks if pattern.search(c.get("name") or "")]
    red = [c for c in mine if c.get("bucket") == "fail"]
    if red:
        return "red", ",".join(c["name"] for c in red)
    names = {c.get("name") for c in mine}
    if expected <= names and all(c.get("bucket") == "pass" for c in mine):
        return "green", ",".join(c["name"] for c in mine)
    return "pending", ""


def read_ci(
    sha: str, pr: str, repo: str, buckets: Buckets = ABRIDGED_BUCKETS
) -> dict[str, tuple[str, str]] | None:
    """Each stage's CI state for ``sha``, or ``None`` while CI is on another head.

    ``{}`` when the head has no check at all yet: the first seconds after a
    push, which the race reads as not started, never green or red.
    Raises :class:`wfc.WaitForChecksError` when either read fails.
    """
    # `gh pr view --repo` needs an argument, so with no PR name the branch.
    target = pr or _git(["rev-parse", "--abbrev-ref", "HEAD"])
    view = ["pr", "view", target, "--repo", repo, "--json", "number,headRefOid"]
    code, out, err = wfc._gh(view)
    if code != 0:
        raise wfc.WaitForChecksError(f"gh pr view failed: {err.strip()}")
    head = json.loads(out)
    if not isinstance(head, dict):
        raise wfc.WaitForChecksError("gh pr view --json did not return an object")
    if head.get("headRefOid") != sha:
        return None
    checks = wfc.read_checks(int(head["number"]), repo)
    if not checks:
        return {}
    return {
        name: bucket_state(checks, pattern, expected)
        for name, (pattern, expected) in buckets.items()
    }


def race(
    sha: str,
    local_only: str,
    *,
    start: Callable[[str], object],
    ci: Callable[[], dict[str, tuple[str, str]] | None],
    head: Callable[[], str],
    dirty: Callable[[], bool],
    clock: Callable[[], float],
    sleep: Callable[[float], None],
    interval: float,
    timeout: float,
    order: list[str] | None = None,
    mode: str = "",
    bound: int = 0,
) -> Race:
    """The race itself, with every side effect injected (see the tests).

    ``local_only`` is :func:`local_only_reason`'s answer: non-empty, CI is
    never read and the reason is the verdict's ``ci=`` field. ``dirty`` is
    re-asked after each local stage: a hook that rewrote files leaves a tree
    CI's commit no longer matches, and CI stops being believed from then on.
    ``order`` is the stage names in run order (default: :data:`STAGES`'s).
    ``bound`` (``--remote-started``) is the CI reads in a row that may find
    no check on the head before the race ends :data:`NO_CHECKS`; ``0`` waits
    as long as the timeout.
    """
    r = Race(sha=sha, ci_note=local_only or "consulted", mode=mode)
    if order is not None:
        r.order = list(order)
    order = r.order
    polling = not local_only
    errors = 0
    blind = 0  # head reads in a row that failed
    unseen = 0  # CI reads in a row that found no check on the head
    began = clock()
    next_ci = began
    current = None  # (name, Stage)
    retried = False  # The doctest-race retry was started (at most once).
    toolchain_retried: set[str] = set()  # Stages rerun once for the sbpf flake.

    def stop_local(name: str | None = None) -> None:
        nonlocal current
        if current and (name is None or current[0] == name):
            current[1].kill()
            r.killed.append(current[0])
            current = None

    while True:
        now = head()
        blind = 0 if now else blind + 1
        if now and now != sha:
            stop_local()
            r.outcome, r.moved = "HEAD-MOVED", f"head:{now[:12]}"
            return r
        if blind >= MAX_HEAD_ERRORS:
            stop_local()
            r.outcome = GIT_UNREADABLE
            return r
        if clock() - began >= timeout:
            stop_local()
            r.outcome = "TIMEOUT"
            return r

        if polling and clock() >= next_ci:
            next_ci = clock() + interval
            try:
                states = ci()
                errors = 0
            except (wfc.WaitForChecksError, ValueError, KeyError):
                states = None
                errors += 1
                if errors >= MAX_CI_ERRORS:
                    polling = False
                    r.ci_note = UNREACHABLE
            else:
                # No check yet (or the PR still on the old head) is not
                # started: never green, never red, until the bound refuses.
                # Once a check is seen (-1) the count stops for good.
                if unseen >= 0:
                    unseen = unseen + 1 if not states else -1
                if bound and unseen >= bound:
                    stop_local()
                    r.outcome = NO_CHECKS
                    return r
            for name, (state, jobs) in (states or {}).items():
                if name in r.settled or state == "pending":
                    continue
                r.settled[name] = Settled("ci", state == "green", jobs)
                if state == "red":
                    stop_local()
                    r.outcome = "RED"
                    return r
                stop_local(name)

        if current and current[0] in r.settled:
            stop_local(current[0])
        if current:
            code = current[1].poll()
            if code is not None:
                name, stage = current
                current = None
                if name == "test" and retried:
                    # Named only once the retry itself settles the check: one
                    # killed by CI, HEAD moving or the timeout recovered nothing.
                    r.recovered = DOCTEST_RACE
                if name in toolchain_retried and code == 0:
                    r.recovered = ",".join(filter(None, [r.recovered, TOOLCHAIN_FLAKE]))
                if code == 0:
                    r.settled[name] = Settled("local", True, str(stage.log))
                    if polling and dirty():
                        polling = False
                        r.ci_note = DIRTY
                elif name == "test" and not retried and is_doctest_race(stage.log):
                    # Once only: a second E0463 is no longer a race to retry.
                    retried = True
                    r.race = race_attribution(stage.log)
                    current = (name, start(DOC_RETRY))
                elif name not in toolchain_retried and is_toolchain_missing(stage.log):
                    # Once per stage, and only this signature: the retry is
                    # stated on the verdict line as `recovered=`.
                    toolchain_retried.add(name)
                    current = (name, start(name))
                else:
                    r.settled[name] = Settled("local", False, failure_line(stage.log))
                    r.outcome = "RED"
                    return r
        if current is None:
            todo = [n for n in order if n not in r.settled]
            # A pass needs this tick's read to have confirmed the SHA: an
            # unread HEAD only postpones it.
            if not todo and now == sha:
                r.outcome = "GREEN"
                return r
            if todo:
                current = (todo[0], start(todo[0]))
        sleep(TICK)


def stage_cmd(name: str, sha: str, stages=None) -> list[str]:
    """The argv a stage runs: its make target, or the doctest retry, scoped
    from the failed test stage's own log."""
    if name == DOC_RETRY:
        return doctest_retry_cmd(log_path_for(sha, "test"))
    return dict(STAGES if stages is None else stages)[name]


def render(r: Race, wall: float) -> str:
    def check(name: str) -> str:
        s = r.settled.get(name)
        if s is None:
            return f"{name}=-:unsettled"
        return f"{name}={s.side}:{'green' if s.green else 'red'}[{s.detail}]"

    return " ".join(
        [
            f"verify-head: {r.outcome}",
            f"sha={r.sha[:12]}",
            *([f"moved={r.moved}"] if r.moved else []),
            *([f"mode={r.mode}"] if r.mode else []),
            *(check(name) for name in r.order),
            *([f"skipped={','.join(r.skipped)}"] if r.skipped else []),
            *([f"remembered={','.join(r.remembered)}"] if r.remembered else []),
            f"wall={round(wall)}s",
            f"killed={','.join(r.killed) or '-'}",
            *([f"recovered={r.recovered}"] if r.recovered else []),
            *([f"race={r.race}"] if r.race else []),
            f"ci={r.ci_note}",
        ]
    )


def sample_fleet() -> None:
    """Append the machine-load probe's sample line; best-effort, silent."""
    probe = Path(__file__).with_name("machine_load.py")
    try:
        subprocess.run(
            [sys.executable, str(probe), "--sample"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
            timeout=60,
        )
    except (OSError, subprocess.SubprocessError):
        pass


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--pr", default="", help="PR number (default: the branch's)")
    parser.add_argument("--repo", default=wfc.DEFAULT_REPO)
    parser.add_argument("--interval", type=int, default=wfc.poll_interval())
    parser.add_argument("--timeout", type=int, default=DEFAULT_TIMEOUT)
    parser.add_argument(
        "--full",
        action="store_true",
        help="run the CI-mirror manifest's local targets, not the abridged pair",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="with --full: run every manifest target, ignoring reach and "
        "remembered passes",
    )
    parser.add_argument(
        "--remote-started",
        action="store_true",
        help="with --full: HEAD is the trigger commit (the gate's race); a head "
        "with no check is refused, and the slot wait ends when CI settles first",
    )
    parser.add_argument(
        "--print-doctest-retry",
        metavar="LOG",
        type=Path,
        help="print the E0463 doctest retry for a failed test log, then exit",
    )
    parser.add_argument(
        "--gate-out",
        metavar="PATH",
        type=Path,
        help="after a GREEN abridged run, write the review_diff.py --gate-only "
        "capture here and print its one-line digest",
    )
    parser.add_argument(
        "--base", default="main", help="with --gate-out: the capture's base"
    )
    opts = parser.parse_args(argv)
    if opts.print_doctest_retry is not None:
        print(shlex.join(doctest_retry_cmd(opts.print_doctest_retry)))
        return 0
    if opts.interval < 1 or opts.timeout < 1:
        parser.error("--interval and --timeout must be positive")
    if (opts.force or opts.remote_started) and not opts.full:
        parser.error("--force and --remote-started need --full")
    if opts.gate_out is not None and opts.full:
        parser.error("--gate-out is the abridged run's; the gate captures its own")

    sha = read_head()
    if not sha:
        print("verify-head: cannot read HEAD", file=sys.stderr)
        return 2
    if not opts.full:
        code = _verify(opts, sha, STAGES, ABRIDGED_BUCKETS, "", [])
        if code == 0 and opts.gate_out is not None:
            print(gate_check(opts.base, opts.gate_out), flush=True)
        return code
    try:
        rows = ci_mirror.load()
        hooks = ci_mirror.load_hooks()
    except ci_mirror.ManifestError as exc:
        print(f"verify-head: bad CI-mirror manifest: {exc}", file=sys.stderr)
        return 2
    # Run only what the branch reaches, so a docs-only diff pays no
    # minutes of builds (or a pool race); the merge queue runs it all.
    # No toplevel means the fixture scan cannot run: skip nothing.
    root = _git(["rev-parse", "--show-toplevel"])
    if opts.force:
        plan = ReachPlan([], [], [])
    else:
        plan = reach_plan(rows, hooks, diff_files() if root else None, root or None)
    stages, buckets = full_plan(rows, frozenset(plan.targets), tuple(plan.hooks))
    for line in plan.lines:
        print(line, flush=True)
    # The full gate holds a machine-wide slot for its whole run; the wait
    # comes before `began`, so it counts toward no timeout of the race's.
    try:
        gate_slots.slot_count()
    except gate_slots.SlotConfigError as exc:
        print(f"verify-head: {exc}", file=sys.stderr)
        return 2
    # The gate's race triggered first, so the remote can settle every check
    # while the local side still waits for a slot: then nothing runs here.
    watch = None
    if opts.remote_started and not local_only_reason(sha):
        watch = RemoteWatch(
            lambda: read_ci(sha, opts.pr, opts.repo, buckets), opts.interval
        )
    bound = NO_CHECKS_READS if opts.remote_started else 0
    # The wait and the cores the run used, which the race record carries to
    # the gate record (taken at the slot and the run only, never in between).
    measures: dict = {}
    try:
        with gate_slots.hold(abandon=watch, report=measures):
            # Fingerprinted inside the slot, so an edit made during the wait
            # for one cannot leave a stale skip.
            memory = GateMemory.open(rows, stages, root, opts.force)
            for line in memory.lines:
                print(line, flush=True)
            stages = tuple(s for s in stages if s[0] not in memory.hits)
            buckets = {t: b for t, b in buckets.items() if t not in memory.hits}
            meter = gate_slots.CoreMeter()
            meter.start()
            try:
                return _verify(
                    opts,
                    sha,
                    stages,
                    buckets,
                    "full",
                    plan.verdict,
                    memory,
                    bound,
                    measures,
                    meter,
                )
            finally:
                meter.stop()
                measures.update(meter.figures)
    except gate_slots.SlotAbandoned:
        result = remote_ended(sha, [n for n, _ in stages], watch.states)
        result.skipped = plan.verdict
        print(render(result, watch.waited), flush=True)
        record_race(
            result,
            sha,
            slot_abandoned=True,
            measures={"slot_wait_s": round(watch.waited)},
        )
        return 0 if result.outcome == "GREEN" else 1


class RemoteWatch:
    """The slot wait's ``abandon``: reads CI at most every ``interval``
    seconds and answers ``True`` once any raced check is red or every one is
    green, keeping the states it read. No check yet, a failed read or the PR
    on another head is not settled."""

    def __init__(self, read, interval: float, clock=time.monotonic):
        self.read, self.interval, self.clock = read, interval, clock
        self.began = clock()
        self.next = self.began
        self.states: dict[str, tuple[str, str]] = {}

    @property
    def waited(self) -> float:
        return self.clock() - self.began

    def __call__(self) -> bool:
        if self.clock() < self.next:
            return False
        self.next = self.clock() + self.interval
        try:
            states = self.read()
        except (wfc.WaitForChecksError, ValueError, KeyError):
            return False
        if not states:
            return False
        kinds = {state for state, _ in states.values()}
        if "red" in kinds or kinds == {"green"}:
            self.states = states
            return True
        return False


def remote_ended(sha: str, order: list[str], states) -> Race:
    """The verdict when the remote settled the race before the local side
    held a slot: every check CI's, nothing run or killed here."""
    r = Race(sha=sha, ci_note="consulted", mode="full", order=list(order))
    for name, (state, jobs) in states.items():
        if state != "pending":
            r.settled[name] = Settled("ci", state == "green", jobs)
    red = any(not s.green for s in r.settled.values())
    r.outcome = "RED" if red else "GREEN"
    return r


#: What fingerprinting the tree can raise; any of them leaves the memory inert.
_MEMORY_ERRORS = (
    tree_fingerprint.TreeFingerprintError,
    OSError,
    ValueError,
    subprocess.SubprocessError,
)


@dataclass
class GateMemory:
    """``--full``'s remembered passes (``gate_memory.py``): each target's key
    before the race, the targets it skips, and the lines it printed. Inert
    (``keys`` empty) when the tree cannot be fingerprinted."""

    rows: list[ci_mirror.Row]
    stages: tuple[tuple[str, list[str]], ...]
    root: str
    memory: gate_memory.Memory | None = None
    keys: dict[str, str] = field(default_factory=dict)
    hits: dict[str, str] = field(default_factory=dict)  # target -> its pass's SHA
    lines: list[str] = field(default_factory=list)
    after: dict[str, str] | None = None  # the keys :meth:`settle` re-read

    @classmethod
    def open(cls, rows, stages, root: str, force: bool) -> GateMemory:
        gate = cls(rows, stages, root)
        try:
            if not root:
                raise OSError("no toplevel")
            epoch, gate.keys = gate_memory.tree_keys(rows, stages, root)
            gate.memory = gate_memory.load(gate_memory.record_path(), epoch)
        except _MEMORY_ERRORS as exc:
            gate.keys = {}
            gate.lines.append(f"verify-head: no remembered passes ({exc})")
            return gate
        if gate.memory.forgot:
            gate.lines.append(
                "verify-head: forgot remembered passes (the manifest, the gate's "
                "tools, the toolchain pin or a lock file changed)"
            )
        if force:
            return gate
        gate.hits = gate_memory.remembered(gate.memory, gate.keys)
        gate.lines += [
            f"verify-head: remembered {t} (inputs unchanged since it passed "
            f"on {s[:12]})"
            for t, s in gate.hits.items()
        ]
        return gate

    @property
    def verdict(self) -> list[str]:
        """The verdict's ``remembered=`` entries, ``<target>@<sha12>``."""
        return [f"{t}@{s[:12]}" for t, s in self.hits.items()]

    def settle(self, result: Race) -> None:
        """Re-key the tree after the race, before the verdict prints: a
        remembered target whose inputs moved meanwhile was never run on
        them, so its pass is forgotten and a GREEN reads ``HEAD-MOVED``
        (call again), as a commit mid-race does."""
        self.after = None
        if self.memory is None:
            return
        try:
            _, self.after = gate_memory.tree_keys(self.rows, self.stages, self.root)
        except _MEMORY_ERRORS:
            return
        moved = [t for t in self.hits if self.after.get(t) != self.keys.get(t)]
        for target in moved:
            self.memory.passes.pop(target, None)
            print(
                f"verify-head: remembered {target}'s inputs moved during the race; "
                "its pass is forgotten",
                flush=True,
            )
        if moved and result.outcome == "GREEN":
            result.outcome = "HEAD-MOVED"
            result.moved = f"inputs:{','.join(moved)}"

    def record(self, result: Race) -> None:
        """Remember each local green whose inputs held across the race, and
        write the record (an epoch change's empty one included)."""
        if self.memory is None or self.after is None:
            return
        local = {n: s.green for n, s in result.settled.items() if s.side == "local"}
        gate_memory.update(self.memory, self.keys, self.after, local, result.sha)
        gate_memory.save(self.memory)


def _verify(
    opts: argparse.Namespace,
    sha: str,
    stages: tuple[tuple[str, list[str]], ...],
    buckets: Buckets,
    mode: str,
    skipped: list[str],
    memory: GateMemory | None = None,
    bound: int = 0,
    measures: dict | None = None,
    meter: gate_slots.CoreMeter | None = None,
) -> int:
    started: list[Stage] = []
    deferred: list[int] = []
    spawning = False

    def start(name: str) -> Stage:
        # A signal between the spawn and the append would leave the child
        # unrecorded and so never killed: hold it until the stage is on the list.
        nonlocal spawning
        spawning = True
        try:
            started.append(
                Stage(name, stage_cmd(name, sha, stages), log_path_for(sha, name))
            )
        finally:
            spawning = False
        if deferred:
            raise SystemExit(128 + deferred[0])
        return started[-1]

    def leave(number, _frame):
        if spawning:
            deferred.append(number)
            return
        raise SystemExit(128 + number)

    # The stages run in their own sessions, so a signal aimed at this call's
    # group never reaches them: turn it into the exception the cleanup sees.
    for sig in (signal.SIGTERM, signal.SIGHUP, signal.SIGINT):
        signal.signal(sig, leave)

    began = time.monotonic()
    try:
        result = race(
            sha,
            local_only_reason(sha),
            start=start,
            ci=lambda: read_ci(sha, opts.pr, opts.repo, buckets),
            head=read_head,
            dirty=lambda: bool(_git(["status", "--porcelain"])),
            clock=time.monotonic,
            sleep=time.sleep,
            interval=opts.interval,
            timeout=opts.timeout,
            order=[name for name, _ in stages],
            mode=mode,
            bound=bound,
        )
        result.skipped = skipped
        result.remembered = memory.verdict if memory is not None else []
    except BaseException:
        # An interrupt or a crash must not leave a stage holding the pool lock.
        # No second signal may cut this short, and a dead leader does not mean
        # an empty group (the first signal may have landed inside a kill), so
        # every started group gets SIGKILL.
        for sig in (signal.SIGTERM, signal.SIGHUP, signal.SIGINT):
            signal.signal(sig, signal.SIG_IGN)
        for stage in started:
            stage.force()
        raise
    if memory is not None:
        memory.settle(result)
    print(render(result, time.monotonic() - began), flush=True)
    if memory is not None:
        memory.record(result)
    if meter is not None and measures is not None:
        meter.stop()
        measures.update(meter.figures)
    record_race(result, sha, measures=measures)
    sample_fleet()
    return 0 if result.outcome == "GREEN" else 1


def record_race(
    result: Race,
    sha: str,
    slot_abandoned: bool = False,
    measures: dict | None = None,
) -> None:
    """Append the race's record, keyed by the raced commit's tree, which the
    gate's re-sign and trigger commit both keep, so the checks verdict that
    follows can pair with it. A dirty tree raced content no commit holds, so
    it records nothing. ``measures`` (``slot_wait_s``, ``mean_cores``,
    ``peak_cores``) ride on the record for the gate's to copy."""
    local = {n: s.green for n, s in result.settled.items() if s.side == "local"}
    sides = {n: s.side for n, s in result.settled.items()}
    if not _git(["status", "--porcelain"]):
        ci_verdicts.append(
            ci_verdicts.race_record(
                result.outcome, sha, local, sides, slot_abandoned, measures
            ),
            ci_verdicts.head_tree(sha),
        )


if __name__ == "__main__":
    raise SystemExit(main())
