#!/usr/bin/env python3
# cspell:word foobarbaz
"""Run a command quietly: capture its output to a log, surface only a summary.

Per the project's context-economy rule (docs/conventions/context-economy.md),
a tool result is fetched once but replayed as input on every later turn, so a
verbose build log — a ``cargo`` "Compiling …" cascade, a ``make lint`` run, a
``docker`` pull — is paid many times over for a green result that carries zero
information. This wrapper runs
the command with its output redirected to a temp log *inside Python* (so the
model's command line stays free of shell redirects and passes the
``no_compound_bash.py`` guard), then prints:

* on success — a single line naming the command, its exit code, the line count,
  and the log path;
* on failure — first an index of every *failed-hook* result line found anywhere
  in the log (a ``make lint`` / pre-commit run prints one
  ``<hook name>………Failed`` line per hook, and the one that actually failed
  often scrolls off the top past the ``--tail`` window), then the same for
  every unittest ``FAIL:`` / ``ERROR:`` header (``make tools-tests`` runs
  through this wrapper, and its tail shows only the last traceback), then an index of the
  distinct spelling offenders (``Unknown word (…)``) with the file each was
  found in, then the last ``--tail`` lines of the log, the exit code, and the
  log path, so the model can ``Read`` more of the log by slice if it needs to.

Note that nothing is printed until the command **exits**: output is captured, so
polling this tool's log while a backgrounded run is still in flight returns
nothing. One session made seven such ``tail`` calls, all empty. Wait for the
completion notification instead — a skill that starts work in the background
should say so rather than prescribe a poll.

One class of line is echoed *while the run is still in flight*: cargo's
``Blocking waiting for file lock on <target>`` status. Buffering it into the log
makes a lock-blocked build indistinguishable from a slow one — the task's output
is simply empty — and that has cost a run several content-free polls plus a
``pgrep`` to work out that a concurrent ``make demo`` held the build lock. So
the child's output is teed through a pipe rather than written straight to the
log, and a lock-wait line is surfaced to stdout the moment it appears. It is
also noted in the final summary, so a run that took minutes because it was
blocked says so rather than looking merely slow.

The failed-hook index exists because trusting the tail alone has bitten us: a
``make lint`` failure in an *early* hook (yamllint, cspell) scrolled off the
50-line tail behind a later hook's output and the run was wrongly judged clean,
costing CI round-trips. Scanning the whole log for ``…Failed`` result lines
surfaces every failing hook regardless of where it sits.

The child's exit code is propagated, so callers (and CI) still see pass/fail.

**Tree drift.** The run reads ``HEAD`` and a hash of the dirty tree at start
and at exit; when they differ (an edit, or a rebase landing, while a suite
ran) a ``⚠ tree changed during run`` line follows the summary, so a green
from a tree that has since moved is never counted unremarked.

Usage::

    python3 .claude/tools/run_quiet.py [--tail N] [--label L] -- CMD ARGS...

``--`` separates the wrapper's own options from the command to run. The command
runs with ``shell=False`` — it is exec'd directly, not through a shell, so shell
operators in CMD ARGS are passed verbatim as arguments rather than interpreted.

The tool fails safe: a launch error (missing binary, etc.) prints a clear
message and exits non-zero rather than raising an uncaught traceback.

**Reading a log back**, which is the other half of the job::

    python3 .claude/tools/run_quiet.py inspect LOG [--grep RE] [--context N] [--max N]
    python3 .claude/tools/run_quiet.py inspect LOG [--tail N]
    python3 .claude/tools/run_quiet.py inspect LOG --failing

With no flags this reprints the failure summary — the failed-hook index, the
spelling index, and the tail — which is what you want after coming back to a
run whose summary has scrolled away. A compiler or test log is a cascade, so
an error-block grep wants ``--max 3``: the first few blocks answer the
question, and ``--max`` only ever lowers the built-in ceiling.

**Test counts.** A run whose log carries cargo, nextest or ``node --test``
summaries appends their totals to its one-line result (``— 120 passed, 0
failed, 3 skipped``), and ``inspect MUTATED --compare BASELINE`` prints the
per-key deltas between two runs plus a mutation verdict — ``caught`` (more
failed, even if a fail-fast run stopped early), ``not-caught``, or
``inconclusive`` (no new failure and fewer ran, so the invocation may have
excluded the target). It exits 0 only on ``caught``. Mutation
verification compares counts because an exit code cannot tell a caught
mutation from a run that silently selected less.

This subcommand exists because the logs live under the system temp dir, outside
the workspace, and a session that needs more than the summary has to reach in
there. The Grep tool handles it and is the prescribed path — but it is not
always offered, and the sessions that lacked it paid: one made **58 shell**
``grep`` **calls (≈8.7k)**, largely reading these very logs. Filtering in this
process instead of printing the matched region into a tool result is the whole
saving, and it rides the directory-wide ``Bash(python3 .claude/tools/*)``
allow-rule that every other tool here already uses.

*Correction worth keeping, because the surrounding argument used to be wrong:*
this is justified on **context cost alone**. The "unfirmable prompt churn"
framing once attached to it does not hold on this machine — ``Bash(grep:*)`` is
already in the shared allowlist and the cruft classifier does not flag it, so a
bare ``grep`` prompts for nothing. Do not restate that rationale.

**There is deliberately no ``--latest`` or glob resolution.** Pass the log path
the runner printed for *that* run. A ``make-*.log`` wildcard matches every
historical run in the directory, and resolving "the newest" silently picks a
different run's log when two are in flight — both of which are how a reader ends
up confidently diagnosing the wrong failure (see
``docs/conventions/context-economy-commands.md`` → "Inspect a run_quiet log by
its printed path, not a glob").

Tests live in ``tests/test_run_quiet.py`` (stdlib ``unittest``), run via the
repo's ``make tools-tests``.
"""

from __future__ import annotations

import collections
import hashlib
import os
import re
import subprocess
import sys
import tempfile

# Default number of trailing log lines shown on failure.
DEFAULT_TAIL = 50

# Cap on how many failed-hook index lines to surface, so a pathological log that
# prints "…Failed" thousands of times can't balloon the summary.
MAX_FAILED_LINES = 40

# cspell reports one line per offending token, e.g.
#   docs/foo.md:12:5 - Unknown word (foobarbaz)
# "Forbidden word" is the same shape for a word banned rather than merely absent.
# Indexing these is the fix for the wrapper's worst-behaved case: cspell runs the
# tree in CHUNKS, so the tail window routinely showed a *later, passing* chunk's
# file listing — "Issues found: 0 in 0 files" printed directly beside a Failed
# hook — while the real failure sat in an earlier chunk. Sessions then paid a
# follow-up grep over the log to find the word, one of them four separate times.
UNKNOWN_WORD_RE = re.compile(r"\b(?:Unknown|Forbidden) word \(([^)]+)\)")

# cargo prints its failure detail under a bare `failures:` line, AFTER the run's
# passing `test … ok` lines. So a last-N-lines tail lands on the passing lines
# and the final `test result:` summary, and shows the assertion only if the
# failure happened to be near the end. Measured: 25 wrapped runs spending ~40
# tail lines each to convey one assertion, ~5.5k — a top hardening candidate
# DESPITE already being wrapped. Anchoring on this marker is what makes the
# window land on the detail.
CARGO_FAILURES_RE = re.compile(r"^\s*failures:\s*$")

# Where the window STOPS. A workspace runs several test binaries, so without a
# terminator the window would run from the first failure to end-of-log and
# swallow every later binary's passing output — re-buying exactly the region
# this replaces. `test result:` closes the failing binary's report.
CARGO_RESULT_RE = re.compile(r"^\s*test result:")

# The test-count summaries of the three runners this repo wraps, summed over the
# whole log. They exist for mutation verification, where an exit code is the
# wrong signal: a mutated run that fails because it selected FEWER tests looks
# exactly like one that caught the mutation (``inspect --compare``).
#   cargo:   `test result: ok. 12 passed; 0 failed; 1 ignored; …` (one per binary)
#   nextest: `Summary [ 1.2s] 12 tests run: 11 passed, 1 failed, 3 skipped`
#            (`3/12 tests run: …` when a failure cancelled the rest)
#   node:    `# pass 12` / `ℹ fail 0` (the TAP and spec reporters)
CARGO_COUNTS_RE = re.compile(
    r"^\s*test result: \w+\. (\d+) passed; (\d+) failed; (\d+) ignored"
)
NEXTEST_SUMMARY_RE = re.compile(
    r"^\s*Summary \[[^\]]*\]\s+\d+(?:/\d+)? tests? run: (.*)$"
)
# A test that timed out or failed to launch is a failure for verification's purpose: a
# mutation that makes a test hang has been caught.
NEXTEST_PART_RE = re.compile(r"(\d+) (passed|failed|skipped|timed out|exec failed)\b")
NEXTEST_KEYS = {"timed out": "failed", "exec failed": "failed"}
NODE_COUNT_RE = re.compile(r"^[#ℹ] (pass|fail|skipped) (\d+)\s*$")
NODE_KEYS = {"pass": "passed", "fail": "failed", "skipped": "skipped"}

# Cap on the failure window, so a suite failing in fifty places still reports a
# bounded amount. Larger than the default tail because this region is the
# actionable payload rather than incidental trailing output.
MAX_FAILURE_LINES = 60

# Cap on distinct spelling offenders surfaced. The first run over a new doc can
# legitimately produce dozens; the index is meant to name the fix, not to
# reproduce the log.
MAX_UNKNOWN_WORDS = 40

# Where captured logs land: a stable subdir of the system temp dir (usually
# /tmp/claude-run-quiet). One file per run, named for the command and pid so
# concurrent runs don't collide.
LOG_DIR = os.path.join(tempfile.gettempdir(), "claude-run-quiet")

# Exit code used when the command can't be launched at all (mirrors the shell's
# 127 "command not found").
LAUNCH_FAILURE_CODE = 127

# Cargo's status line when another cargo process holds the build lock, e.g.
# "Blocking waiting for file lock on build directory". Captured silently it is
# invisible, and a blocked build then reads as a hung one, so this is the one
# line the wrapper echoes live (see the module docstring).
LOCK_WAIT_MARKER = "Blocking waiting for file lock"

# Ceiling on the echoed lock-wait line. The marker is a substring match on child
# output, so the "line" carrying it is attacker-influenced and may have no
# newline for megabytes; `sanitize_for_echo` clamps it to this.
MAX_ECHO_CHARS = 200

# The log-reading subcommand's verb, recognized as the first argument.
INSPECT_VERB = "inspect"

# Cap on matched regions `inspect --grep` prints. The point of filtering in this
# process is that the caller pays for the answer and not the log, so an
# over-broad pattern must degrade into "narrow your pattern" rather than into a
# reproduction of the file.
MAX_GREP_MATCHES = 40

# Seconds each git read of the tree-drift check may take; a slower one skips
# the check rather than stall the run's summary.
GIT_STATE_TIMEOUT_S = 30


class UsageError(Exception):
    """A malformed invocation: surfaced to stderr, exits non-zero."""


def parse_args(argv):
    """Parse ``[--tail N] [--label L] -- CMD ARGS...`` into (tail, label, cmd).

    Options are read until the ``--`` separator; everything after it is the
    command to run. A missing ``--`` or an empty command is a UsageError.
    """
    tail = DEFAULT_TAIL
    label = None
    i = 0
    n = len(argv)
    while i < n and argv[i] != "--":
        arg = argv[i]
        if arg == "--tail":
            if i + 1 >= n:
                raise UsageError("--tail needs a value")
            tail = _parse_tail(argv[i + 1])
            i += 2
        elif arg.startswith("--tail="):
            tail = _parse_tail(arg[len("--tail=") :])
            i += 1
        elif arg == "--label":
            if i + 1 >= n:
                raise UsageError("--label needs a value")
            label = argv[i + 1]
            i += 2
        elif arg.startswith("--label="):
            label = arg[len("--label=") :]
            i += 1
        else:
            raise UsageError("unknown option: %s" % arg)
    if i >= n:
        raise UsageError("missing '--' separator before the command")
    cmd = argv[i + 1 :]
    if not cmd:
        raise UsageError("no command given after '--'")
    return tail, label, cmd


def _parse_tail(value):
    """Parse a --tail value into a non-negative int, or raise UsageError."""
    try:
        tail = int(value)
    except ValueError:
        raise UsageError("--tail must be an integer, got %r" % value)
    if tail < 0:
        raise UsageError("--tail must be non-negative, got %d" % tail)
    return tail


def _parse_max(value):
    """Parse a --max value into a match cap in 1..MAX_GREP_MATCHES.

    A value above the ceiling is clamped rather than refused: the ceiling is
    the guarantee, and ``--max`` exists only to tighten it.
    """
    try:
        cap = int(value)
    except ValueError:
        raise UsageError("--max must be an integer, got %r" % value)
    if cap < 1:
        raise UsageError("--max must be at least 1, got %d" % cap)
    return min(cap, MAX_GREP_MATCHES)


def sanitize(cmd):
    """Build a filesystem-safe stem from the command tokens.

    Joins the tokens with '-', keeps only alphanumerics / '-' / '_' / '.', and
    truncates so the filename stays short. Empty results fall back to "cmd".
    """
    joined = "-".join(cmd)
    safe = "".join(c if (c.isalnum() or c in "-_.") else "-" for c in joined)
    safe = safe.strip("-._")
    safe = safe[:40].strip("-._")
    return safe or "cmd"


def is_failed_hook_line(line):
    """True for a pre-commit / ``make lint`` per-hook result line that failed.

    Pre-commit prints one ``<hook name>………Failed`` line per hook (passing
    hooks end in ``Passed``); the actual failure detail follows below it.
    Matching the
    result line on a trailing ``Failed`` gives a compact index of *which* hooks
    failed, independent of where in the log they sit.
    """
    return line.rstrip().endswith("Failed")


def is_lock_wait_line(line):
    """True for cargo's "Blocking waiting for file lock on …" status line."""
    return LOCK_WAIT_MARKER in line


def parse_unknown_word(line):
    """``(word, location)`` for a cspell offender line, or ``None``.

    The location is whatever cspell printed before the ``-`` separator — the
    ``path:line:col`` prefix — trimmed. It is kept because the word alone does
    not say which file to escape, and the escape decision is per-file (an inline
    ``cspell:word`` for a single-file term, the shared dictionary for a term in
    two or more; see ``CLAUDE.md`` → "Docs and skills prose").
    """
    match = UNKNOWN_WORD_RE.search(line)
    if not match:
        return None
    word = match.group(1).strip()
    if not word:
        return None
    location = line.split(" - ", 1)[0].strip() if " - " in line else ""
    return word, location


def sanitize_for_echo(line):
    """Make one line of child output safe to print, and bound its length.

    The wrapper's entire value is that child output does **not** reach the
    terminal or the model's context. The lock-wait echo is a deliberate hole in
    that, so what goes through it is scrubbed rather than passed through: any
    build script, vendored dependency, test, or Makefile recipe can emit a line
    containing the marker, and without scrubbing it could carry ANSI/OSC escapes
    (repositioning the cursor, clearing the screen, setting the title) or simply
    append a convincing fake summary line so a failing run reads as clean. The
    same text lands in the tool result, so it is a prompt-injection channel too.

    Control characters are dropped, and the result is truncated — a child can
    emit megabytes with no newline at all, which would otherwise arrive as one
    enormous "line". The full text is still in the log either way.
    """
    cleaned = "".join(c for c in line if c.isprintable())
    cleaned = cleaned.strip()
    if len(cleaned) > MAX_ECHO_CHARS:
        cleaned = cleaned[:MAX_ECHO_CHARS] + "… (truncated; see the log)"
    return cleaned


def stream_to_log(cmd, log_file):
    """Run `cmd`, tee its output into `log_file`, return (exit_code, lock_wait).

    The child writes into a pipe rather than straight to the log so a *blocking*
    status line can be surfaced while the run is still in flight; every other
    line is captured silently, which is the whole point of the wrapper. Output is
    handled a line at a time, so a huge log never sits in memory in full — though
    a child that emits no newline for a long stretch does buffer that stretch as
    one "line", which is the other reason the echo is length-clamped.

    ``lock_wait`` is the first lock-wait line seen, **scrubbed and truncated** by
    ``sanitize_for_echo`` (the echo is a channel out of the capture, so nothing
    reaches it raw), or None. It is echoed to stdout on sight — and flushed, so
    it can't sit in a buffer behind the very wait it is reporting. Only the
    *first* is echoed; cargo repeats the line while it waits.
    """
    lock_wait = None
    proc = subprocess.Popen(
        cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        stdin=subprocess.DEVNULL,
        text=True,
        errors="replace",
        bufsize=1,
    )
    with proc:
        for line in proc.stdout:
            log_file.write(line)
            if lock_wait is None and is_lock_wait_line(line):
                lock_wait = sanitize_for_echo(line)
                log_file.flush()
                sys.stdout.write("⏳ %s\n" % lock_wait)
                sys.stdout.flush()
    return proc.returncode, lock_wait


#: What one pass over a captured log yields. A named result rather than a tuple
#: because it has grown twice — the failed-hook index, then the spelling index —
#: and each growth would otherwise have to renumber every unpacking call site.
LogSummary = collections.namedtuple(
    "LogSummary",
    "lines tail_text failed truncated unknown_words unknown_truncated "
    "failure_text failure_truncated failure_closed failure_blocks counts "
    "failing_tests",
    defaults=((),),
)

# A unittest failure header — `FAIL: test_x (module.Class.test_x)` or
# `ERROR: …` — one per failing test, printed above its traceback. A red
# `make tools-tests` run interleaves several suites, so the headers scroll off
# above the tail that shows only the last traceback; indexing them names every
# failing test regardless of where it sits, as the failed-hook index does.
# Anchored on unittest's `<name> (` shape: pip, hooks and scripts print bare
# `ERROR: …` lines too, which a looser pattern listed as failing tests.
UNITTEST_FAILED_RE = re.compile(r"^(?:FAIL|ERROR): \S+ \(")


def add_test_counts(line, counts):
    """Fold one log line's test-count summary into ``counts``; True on a match.

    ``counts`` is a ``{"passed", "failed", "skipped"}`` dict summed over every
    summary line, since a workspace run prints one per test binary. cargo's
    ``ignored`` is folded into ``skipped``: both mean "selected, not run".
    """
    match = CARGO_COUNTS_RE.match(line)
    if match:
        for key, value in zip(("passed", "failed", "skipped"), match.groups()):
            counts[key] += int(value)
        return True
    match = NEXTEST_SUMMARY_RE.match(line)
    if match:
        for value, key in NEXTEST_PART_RE.findall(match.group(1)):
            counts[NEXTEST_KEYS.get(key, key)] += int(value)
        return True
    match = NODE_COUNT_RE.match(line)
    if match:
        counts[NODE_KEYS[match.group(1)]] += int(match.group(2))
        return True
    return False


def format_counts(counts):
    """``"12 passed, 0 failed, 3 skipped"``, or ``""`` when nothing was parsed."""
    if counts is None:
        return ""
    return "%(passed)d passed, %(failed)d failed, %(skipped)d skipped" % counts


def compare_counts(baseline, mutated):
    """The mutation-verification verdict for two runs' counts.

    Returns ``(verdict, reason)``. More failures → ``caught``, whatever the
    total: ``cargo test`` and nextest are fail-fast by default, so a run that
    caught the mutation routinely stops before the later binaries. No new
    failure with fewer tests run → ``inconclusive``, since the invocation may
    have excluded the target; otherwise ``not-caught``, which means the TEST is
    wrong until proven otherwise, never the fix.
    """
    if mutated["failed"] > baseline["failed"]:
        return "caught", "%d new failure(s)" % (mutated["failed"] - baseline["failed"])
    ran_before = baseline["passed"] + baseline["failed"]
    ran_after = mutated["passed"] + mutated["failed"]
    if ran_after < ran_before:
        return "inconclusive", "%d test(s) ran, %d in the baseline" % (
            ran_after,
            ran_before,
        )
    return "not-caught", "no new failure"


def read_tail_and_count(path, tail):
    """Summarize a captured log in one pass. Returns a :class:`LogSummary`.

    ``failed`` is the list of ``…Failed`` result lines found anywhere in the log
    (newline-stripped, order preserved, capped at MAX_FAILED_LINES) — surfaced on
    failure so a failing hook that scrolled off the tail window is still
    reported. ``truncated`` is True only when *more* than MAX_FAILED_LINES such
    lines were found (so the list holds just the first MAX_FAILED_LINES) — this
    is what distinguishes a genuine cap from a log with exactly
    MAX_FAILED_LINES failures and no more.

    ``unknown_words`` is the same idea one level down, for the hook whose failure
    detail the tail is least likely to hold: ``[(word, location)]`` for each
    *distinct* cspell offender, first occurrence winning, in encounter order.

    Uses a bounded deque so a huge log never sits in memory in full, and scans
    for both indexes in the single pass rather than re-reading the file.
    """
    count = 0
    dq = collections.deque(maxlen=tail if tail > 0 else 0)
    failed = []
    truncated = False
    unknown = {}
    unknown_truncated = False
    failure_lines = []
    failure_started = False
    failure_done = False
    failure_truncated = False
    failure_closed = False
    failure_blocks = 0
    counts = {"passed": 0, "failed": 0, "skipped": 0}
    counted = False
    failing_tests = []
    with open(path, "r", encoding="utf-8", errors="replace") as fh:
        for line in fh:
            count += 1
            if tail > 0:
                dq.append(line)
            counted = add_test_counts(line, counts) or counted
            # Collect from the FIRST `failures:` marker onward. First, not last:
            # cargo prints the marker twice — once before the per-test detail and
            # once before the bare name list — and the detail is the half worth
            # having.
            if CARGO_FAILURES_RE.match(line):
                # Counted for EVERY block, so a workspace run where three
                # crates fail can say so rather than showing the first block as
                # though it were the whole failure.
                failure_blocks += 1
                if not failure_started and not failure_done:
                    failure_started = True
            if failure_started:
                if len(failure_lines) < MAX_FAILURE_LINES:
                    failure_lines.append(line)
                else:
                    failure_truncated = True
                # `test result:` closes the failing binary's report. Stop there
                # and never restart, so a later binary's output stays out.
                if CARGO_RESULT_RE.match(line):
                    failure_started = False
                    failure_done = True
                    failure_closed = True
            if UNITTEST_FAILED_RE.match(line):
                # One past the cap marks truncation; the writer drops it.
                if len(failing_tests) <= MAX_FAILED_LINES:
                    failing_tests.append(line.rstrip("\n"))
            if is_failed_hook_line(line):
                if len(failed) < MAX_FAILED_LINES:
                    failed.append(line.rstrip("\n"))
                else:
                    truncated = True
            # Deliberately NOT `continue`. The two matchers are disjoint today
            # only by accident — a failed-hook line ends in "Failed" and an
            # offender line in ")" — so skipping the word scan for a hook line
            # would silently drop a real offender the day cspell appends
            # anything after the parenthesis. The two indexes are independent by
            # intent; one extra regex search per hook line is the whole cost.
            found = parse_unknown_word(line)
            if found is not None and found[0] not in unknown:
                if len(unknown) < MAX_UNKNOWN_WORDS:
                    unknown[found[0]] = found[1]
                else:
                    unknown_truncated = True
    return LogSummary(
        count,
        "".join(dq),
        failed,
        truncated,
        list(unknown.items()),
        unknown_truncated,
        "".join(failure_lines),
        failure_truncated,
        failure_closed,
        failure_blocks,
        counts if counted else None,
        tuple(failing_tests),
    )


def write_failing_tests(summary):
    """Print the unittest failure-header index, when the log has one."""
    if summary.failing_tests:
        shown = summary.failing_tests[:MAX_FAILED_LINES]
        more = (
            " (truncated, more omitted)"
            if len(summary.failing_tests) > MAX_FAILED_LINES
            else ""
        )
        sys.stdout.write("--- failing tests (%d)%s ---\n" % (len(shown), more))
        for line in shown:
            sys.stdout.write(line + "\n")


def _git_out(*args):
    """A git call's stdout bytes, or ``None`` when it fails or cannot run."""
    try:
        proc = subprocess.run(
            ["git", *args], capture_output=True, timeout=GIT_STATE_TIMEOUT_S
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return proc.stdout if proc.returncode == 0 else None


def tree_state():
    """``(HEAD, dirty-tree hash)`` for the current directory's checkout, or
    ``None`` outside one. The hash covers the tracked diff against ``HEAD``
    and the status listing (so an untracked file's arrival counts, though not
    its later edits). Compared at start and exit by :func:`run`."""
    head = _git_out("rev-parse", "HEAD")
    if head is None:
        return None
    diff = _git_out("diff", "HEAD", "--no-ext-diff", "--binary")
    status = _git_out("status", "--porcelain", "-z")
    if diff is None or status is None:
        return None
    digest = hashlib.sha256(diff + b"\0" + status).hexdigest()
    return head.decode().strip(), digest


def drift_line(before, after):
    """The ``tree changed during run`` warning, or ``None`` when the tree held
    (or either read failed). A command that writes the tree itself (a
    generator) trips it by design; for a suite it means the result may
    describe neither the tree it started on nor the one now checked out."""
    if before is None or after is None or before == after:
        return None
    if before[0] != after[0]:
        what = "HEAD moved %s -> %s" % (before[0][:12], after[0][:12])
    else:
        what = "the working tree was edited"
    return (
        "⚠ tree changed during run (%s): this result may not describe the "
        "current tree; unless the command wrote it, re-run before counting it\n" % what
    )


def run(tail, label, cmd, state=tree_state):
    """Run `cmd`, capture output to a log, print a summary, return its exit code.

    A launch failure (missing binary, permission error) is reported and mapped
    to LAUNCH_FAILURE_CODE rather than raising. ``state`` is read before and
    after the command; a difference prints :func:`drift_line` under the
    summary line, so a green from a stale tree never passes unremarked.
    """
    before = state()
    try:
        return _run(tail, label, cmd)
    finally:
        warning = drift_line(before, state())
        if warning:
            sys.stdout.write(warning)


def _run(tail, label, cmd):
    """:func:`run`'s body."""
    display = label if label else " ".join(cmd)
    # A captured log can hold secrets a wrapped command surfaced (a token in a
    # failing build, an env dump), so keep the dir and file owner-only.
    os.makedirs(LOG_DIR, mode=0o700, exist_ok=True)
    log_path = os.path.join(LOG_DIR, "%s-%d.log" % (sanitize(cmd), os.getpid()))

    try:
        with open(log_path, "w", encoding="utf-8", errors="replace") as log_file:
            os.chmod(log_path, 0o600)
            code, lock_wait = stream_to_log(cmd, log_file)
    except FileNotFoundError:
        sys.stderr.write("✗ %s — command not found: %s\n" % (display, cmd[0]))
        return LAUNCH_FAILURE_CODE
    except OSError as exc:
        sys.stderr.write("✗ %s — could not launch: %s\n" % (display, exc))
        return LAUNCH_FAILURE_CODE

    summary = read_tail_and_count(log_path, tail)
    # A run that spent minutes queued behind another cargo process should say so
    # in its one-line result, not just look slow.
    waited = " — waited on a cargo file lock" if lock_wait else ""
    # A test run reports what it ran, pass or fail, so a mutation check or a
    # "did N passed move by the tests I added" read needs no second call.
    tests = " — %s" % format_counts(summary.counts) if summary.counts else ""

    if code == 0:
        sys.stdout.write(
            "✓ %s (exit 0, %d lines; log: %s)%s%s\n"
            % (display, summary.lines, log_path, tests, waited)
        )
        return 0

    sys.stdout.write(
        "✗ %s (exit %d, %d lines; log: %s)%s%s\n"
        % (display, code, summary.lines, log_path, tests, waited)
    )
    if summary.failed:
        more = " (truncated, more omitted)" if summary.truncated else ""
        sys.stdout.write("--- failed hooks (%d)%s ---\n" % (len(summary.failed), more))
        for fl in summary.failed:
            sys.stdout.write(fl + "\n")
    write_failing_tests(summary)
    # Before the tail, not after: the spelling index is the actionable payload,
    # and the tail it would otherwise sit below is precisely the window that
    # tends to show an unrelated passing chunk.
    if summary.unknown_words:
        more = " (truncated, more omitted)" if summary.unknown_truncated else ""
        sys.stdout.write(
            "--- unknown words (%d)%s ---\n" % (len(summary.unknown_words), more)
        )
        for word, location in summary.unknown_words:
            sys.stdout.write("%s%s\n" % (word, " — %s" % location if location else ""))
    write_failure_region(summary, tail)
    return code


def write_failure_region(summary, tail):
    """Print the failures window when there is one, else the tail.

    They are alternatives, not both: the whole point is that on a cargo failure
    the tail shows the *passing* lines that precede the failures block, so
    printing both would keep paying for exactly the region this replaces.

    **The window is only preferred when it is genuinely cargo's.** The marker is
    a bare `failures:` line, which is not cargo-specific — any wrapped log that
    happens to contain one (a different runner, a build script, a fixture echoed
    into the output) would otherwise have its tail replaced by 60 lines starting
    at an irrelevant marker, hiding the real error at end-of-log. Requiring the
    closing `test result:` line is what makes it cargo's block rather than a
    coincidence.
    """
    if summary.failure_text and summary.failure_closed:
        more = " (truncated, more omitted)" if summary.failure_truncated else ""
        # cargo emits the marker twice per failing binary (detail, then the
        # bare name list), so >2 means more than one binary failed and this
        # window shows only the first.
        if summary.failure_blocks > 2:
            more += " — %d failure block(s) in the log; only the first is shown" % (
                summary.failure_blocks
            )
        sys.stdout.write("--- from cargo's failures block%s ---\n" % more)
        sys.stdout.write(summary.failure_text)
        if not summary.failure_text.endswith("\n"):
            sys.stdout.write("\n")
        return
    if tail > 0 and summary.tail_text:
        shown = min(tail, summary.lines)
        sys.stdout.write("--- last %d line(s) ---\n" % shown)
        sys.stdout.write(summary.tail_text)
        if not summary.tail_text.endswith("\n"):
            sys.stdout.write("\n")


#: What ``inspect`` was asked for.
#:
#: ``grep`` takes precedence: given both, the grep view is printed and
#: ``failing`` is ignored. They are separate views of one log rather than
#: composable filters, and a caller asking for both wants the narrower one.
#: With neither, the full failure summary is reprinted.
#: ``compare`` (a baseline log path) takes precedence over both: it prints the
#: two runs' test counts and the mutation verdict, and nothing else.
#: ``max`` caps the grep view's matched regions, never above
#: ``MAX_GREP_MATCHES``.
InspectArgs = collections.namedtuple(
    "InspectArgs", "path grep context tail failing compare max"
)


def parse_inspect_args(argv):
    """Parse ``inspect LOG [--grep RE] [--context N] [--max N] [--tail N]
    [--failing] [--compare BASELINE]``.

    ``argv`` still carries the ``inspect`` verb as its first element, so the
    caller does not have to strip it.
    """
    rest = argv[1:]
    path = None
    grep = None
    context = 0
    tail = DEFAULT_TAIL
    failing = False
    compare = None
    cap = MAX_GREP_MATCHES
    i = 0
    n = len(rest)
    while i < n:
        arg = rest[i]
        if arg == "--compare":
            if i + 1 >= n:
                raise UsageError("--compare needs a baseline log path")
            compare = rest[i + 1]
            i += 2
        elif arg.startswith("--compare="):
            compare = arg[len("--compare=") :]
            i += 1
        elif arg == "--grep":
            if i + 1 >= n:
                raise UsageError("--grep needs a pattern")
            grep = rest[i + 1]
            i += 2
        elif arg.startswith("--grep="):
            grep = arg[len("--grep=") :]
            i += 1
        elif arg == "--context":
            if i + 1 >= n:
                raise UsageError("--context needs a value")
            context = _parse_tail(rest[i + 1])
            i += 2
        elif arg.startswith("--context="):
            context = _parse_tail(arg[len("--context=") :])
            i += 1
        elif arg == "--max":
            if i + 1 >= n:
                raise UsageError("--max needs a value")
            cap = _parse_max(rest[i + 1])
            i += 2
        elif arg.startswith("--max="):
            cap = _parse_max(arg[len("--max=") :])
            i += 1
        elif arg == "--tail":
            if i + 1 >= n:
                raise UsageError("--tail needs a value")
            tail = _parse_tail(rest[i + 1])
            i += 2
        elif arg.startswith("--tail="):
            tail = _parse_tail(arg[len("--tail=") :])
            i += 1
        elif arg == "--failing":
            failing = True
            i += 1
        elif arg.startswith("-"):
            raise UsageError("unknown option: %s" % arg)
        elif path is None:
            path = arg
            i += 1
        else:
            # Refuse rather than silently inspecting the first of several. A
            # second positional is almost always a shell glob that expanded —
            # exactly the mistake the no-glob rule exists to prevent.
            raise UsageError(
                "inspect takes one log path; got a second (%s). Pass the path the "
                "runner printed for that run, never a glob." % arg
            )
    if path is None:
        raise UsageError("inspect needs a log path")
    return InspectArgs(path, grep, context, tail, failing, compare, cap)


def grep_log(path, pattern, context, cap=MAX_GREP_MATCHES):
    """Matching lines from ``path``, with ``context`` lines either side, at
    most ``cap`` matched regions.

    Returns ``(rendered_lines, match_count, truncated)``. Regions are separated
    by ``--`` and numbered, so a hit can be slice-read from the log afterwards
    without re-grepping. Reads a line at a time and keeps only the context
    window, so an enormous log never sits in memory.
    """
    try:
        compiled = re.compile(pattern)
    except re.error as exc:
        raise UsageError("bad --grep pattern: %s" % exc)

    out = []
    matches = 0
    truncated = False
    before = collections.deque(maxlen=context if context > 0 else 0)
    after_remaining = 0
    last_emitted = 0
    with open(path, "r", encoding="utf-8", errors="replace") as fh:
        for lineno, line in enumerate(fh, start=1):
            text = line.rstrip("\n")
            if compiled.search(text):
                if matches >= cap:
                    # Test BEFORE counting, so `matches` is what was actually
                    # printed. Counting first reported 41 for a capped run that
                    # emitted 40 regions — a number that was neither what the
                    # caller saw nor what the log holds.
                    truncated = True
                    break
                matches += 1
                start = lineno - len(before)
                if last_emitted and start > last_emitted + 1:
                    out.append("--")
                for offset, prior in enumerate(before):
                    out.append("%d:%s" % (start + offset, prior))
                out.append("%d:%s" % (lineno, text))
                last_emitted = lineno
                before.clear()
                after_remaining = context
            elif after_remaining > 0:
                out.append("%d:%s" % (lineno, text))
                last_emitted = lineno
                after_remaining -= 1
                if context > 0:
                    before.clear()
            elif context > 0:
                before.append(text)
    return out, matches, truncated


def inspect(args):
    """Reprint part of a captured log. Returns an exit code."""
    try:
        summary = read_tail_and_count(args.path, args.tail)
    except OSError as exc:
        sys.stderr.write("run_quiet.py: cannot read %s: %s\n" % (args.path, exc))
        return 2

    if args.compare is not None:
        return compare_logs(args.compare, summary)

    if args.grep is not None:
        lines, matches, truncated = grep_log(
            args.path, args.grep, args.context, args.max
        )
        for line in lines:
            sys.stdout.write(line + "\n")
        note = ""
        if truncated:
            # A cap the caller asked for is the answer, not a sign the
            # pattern was too broad.
            if args.max < MAX_GREP_MATCHES:
                note = "+ (capped at %d by --max)" % args.max
            else:
                note = "+ (capped at %d — narrow the pattern)" % args.max
        sys.stdout.write(
            "run-quiet inspect | %d match(es)%s of %d line(s)\n"
            % (matches, note, summary.lines)
        )
        # Non-zero on no match, so a caller checking only the status can tell
        # "not present" from "present" without parsing the summary.
        return 0 if matches else 1

    if summary.failed:
        more = " (truncated, more omitted)" if summary.truncated else ""
        sys.stdout.write("--- failed hooks (%d)%s ---\n" % (len(summary.failed), more))
        for fl in summary.failed:
            sys.stdout.write(fl + "\n")
    write_failing_tests(summary)
    if summary.unknown_words:
        more = " (truncated, more omitted)" if summary.unknown_truncated else ""
        sys.stdout.write(
            "--- unknown words (%d)%s ---\n" % (len(summary.unknown_words), more)
        )
        for word, location in summary.unknown_words:
            sys.stdout.write("%s%s\n" % (word, " — %s" % location if location else ""))
    if not args.failing:
        write_failure_region(summary, args.tail)
    sys.stdout.write("run-quiet inspect | %d line(s)\n" % summary.lines)
    return 0


def compare_logs(baseline_path, summary):
    """Print a mutated run's counts against its baseline's, and the verdict.

    Exit 0 on ``caught``, 1 on ``not-caught`` or ``inconclusive``, 2 when
    either log carries no test summary — so a status-only caller cannot read a
    run that never reached the tests as a caught mutation.
    """
    try:
        baseline = read_tail_and_count(baseline_path, 0).counts
    except OSError as exc:
        sys.stderr.write("run_quiet.py: cannot read %s: %s\n" % (baseline_path, exc))
        return 2
    missing = [
        name
        for name, counts in (
            (baseline_path, baseline),
            ("the inspected log", summary.counts),
        )
        if counts is None
    ]
    if missing:
        sys.stdout.write(
            "run-quiet compare | no test summary in %s\n" % " or ".join(missing)
        )
        return 2
    for key in ("passed", "failed", "skipped"):
        before, after = baseline[key], summary.counts[key]
        sys.stdout.write("%s %d → %d (%+d)\n" % (key, before, after, after - before))
    verdict, reason = compare_counts(baseline, summary.counts)
    sys.stdout.write("run-quiet compare | %s: %s\n" % (verdict, reason))
    return 0 if verdict == "caught" else 1


USAGE = (
    "usage: run_quiet.py [--tail N] [--label L] -- CMD ARGS...\n"
    "       run_quiet.py inspect LOG [--grep RE] [--context N] [--max N] "
    "[--tail N] [--failing]\n"
    "       run_quiet.py inspect LOG --compare BASELINE_LOG\n"
)


def main(argv):
    if argv and argv[0] == INSPECT_VERB:
        try:
            return inspect(parse_inspect_args(argv))
        except UsageError as exc:
            sys.stderr.write("run_quiet.py: %s\n" % exc)
            sys.stderr.write(USAGE)
            return 2
    try:
        tail, label, cmd = parse_args(argv)
    except UsageError as exc:
        sys.stderr.write("run_quiet.py: %s\n" % exc)
        sys.stderr.write(USAGE)
        return 2
    return run(tail, label, cmd)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
