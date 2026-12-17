#!/usr/bin/env python3
"""Run a session's commit checkpoint in one call: shape, commit, push, report.

The checkpoint used to be three judgment-free turns — ``commit_message.py``,
``git commit --cleanup=verbatim -F``, ``git push`` — plus the stale-run cancel
and the unsigned count. This tool runs them in order and stops loudly at the
first step that fails::

    python3 .claude/tools/commit_push.py --message <file> [<path> ...]

1. **Shape** the message file in place (``commit_message.with_skip_trailer``:
   ``skip-checks: true`` after two empty lines, last; ``--no-skip-trailer``
   omits it, for a node staging commit that must start a run), then scan it
   with the ``no_ai_attribution.py`` guard's own patterns. The guard is a
   ``PreToolUse`` hook on Bash, so it never sees a commit this tool makes; the
   scan here is its stand-in, and an attribution refuses the commit.
2. **Stage** each ``<path>`` given (``git add -- <path> ...``, never ``-A``),
   then refuse when nothing is staged. **Format** the wholly staged files
   with the lint config's fixers (:data:`FIXER_HOOKS`, one pre-commit run)
   and restage what they rewrote (:func:`format_staged`; ``--no-format``
   skips it), so a formatter rewrite lands here, never as a commit after a
   green lint. Then refuse when a staged skill file's rendered region
   differs from its ``.claude/shared/`` source (:func:`render_drift`, which
   names the source to edit instead), or HEAD is detached. Last, since it is
   the slowest, **spell-check** the same files with the config's ``cspell``
   hook and refuse naming every unknown word and each place it occurs
   (:func:`spell_staged`; ``--no-spell`` skips it), so a coined word never
   reaches the first lint round.
3. **Commit** ``-S --cleanup=verbatim -F <file>``; when the signed commit
   fails, commit again with ``--no-gpg-sign``. A locked signer defers signing
   to the merge gate (``docs/conventions/commits-and-prs.md`` → "Signing
   defers to the merge gate"), never stops the checkpoint. ``--no-sign`` skips
   the signed attempt when the session already knows the signer is locked.
4. **Push** — ``git push`` to an ``origin/<branch>`` upstream, else
   ``git push -u origin <branch>``. Only after the commit returned success, so a failed commit can
   never push the tree without the change. A **rebased** branch — one whose
   ``origin/<branch>`` is not an ancestor of ``HEAD`` but was once its own
   tip — pushes with ``--force-with-lease=<branch>:<tracked sha>``
   (:func:`lease`), so a rebase costs no refused push and no hand-typed
   lease; a fetched commit from elsewhere is never leased over. GitHub's transient
   ``commit_refs_rules`` rejection, and only that, is retried once after a
   short pause, and the line says it retried.
5. **Cancel** the runs the push superseded (``resign_branch.cancel_superseded``,
   which finds the branch's open PR itself) and **count** the unsigned commits
   since ``origin/<base>`` — both best-effort, reported on the line.
6. With ``--fresh``, **re-check** the base: the line ends with the
   ``review_diff.py --base <base> --gate-only`` verdict's ``fresh:`` segment
   (``ci_runs.freshness``: base freshness, the fingerprint, any blocker), the
   call a checkpoint that re-gates used to make as a turn of its own.
   Best-effort: it never changes the exit.
7. With ``--recapture``, **re-capture** the review diff at the new head
   (``review_diff.py --base <base> --paths-only``): the line ends with its
   ``recapture:`` verdict, the re-diff a fix commit used to need a turn for.
   Best-effort too.

Prints one line starting ``commit-push |``. Exit 0 when pushed; **1 when the
commit landed but the push failed** — an unpushed-state alarm, the sha is on
the line and a re-run of ``git push`` lands it; 2 when nothing was committed
(a missing or subject-less message, an attribution, a failed ``git add``,
nothing staged, an unknown word, a rendered region's drift, a detached HEAD,
or a commit that failed even unsigned). A
git call that times out counts as failed, so a signer hung on its prompt
falls through to the unsigned commit. The bare ``git push`` runs only when
the upstream is ``origin/<branch>``; any other upstream (a branch cut from
``origin/main`` with auto-tracking) gets ``-u origin <branch>``.

Standard library only; not a Cargo workspace member (``CLAUDE.md`` → "Skill
tooling"). Tests: ``tests/test_commit_push.py``, via ``make tools-tests``.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Callable, TypeVar

from commit_message import SKIP_TRAILER, with_skip_trailer

PREFIX = "commit-push |"

#: Seconds an overdue git gets after SIGTERM to clean its locks.
TERM_GRACE_S = 10

#: GitHub's intermittent push rejection, the one failure retried. Any other
#: rejection (a non-fast-forward, a real ruleset refusal) stops at once.
TRANSIENT_PUSH_ERROR = "commit_refs_rules"

#: A refusal because the remote holds work ``HEAD`` lacks: a plain push's
#: non-fast-forward, or a lease the remote's move made stale. Re-running the
#: push cannot land it, and forcing it drops that work.
DIVERGED_PUSH_ERRORS = ("non-fast-forward", "fetch first", "stale info")

#: Seconds to wait before the one retry of a transient rejection.
PUSH_RETRY_PAUSE_S = 5

#: What a push line carries once it retried, at both push sites.
RETRIED_NOTE = f" (retried once after {TRANSIENT_PUSH_ERROR})"

T = TypeVar("T")

# The retry's pause, a seam of its own so a test can stub it without stubbing
# `time.sleep` for subprocess's own waits.
_sleep = time.sleep

#: The guard that scans authored text; this tool reuses its patterns.
HOOKS = Path(__file__).resolve().parents[1] / "hooks"

#: The lint config whose fixers run over the staged files before the commit.
LINT_CONFIG = "cfg/pre-commit-lint.yml"

#: The fix-then-fail hooks of :data:`LINT_CONFIG`: each rewrites a file it
#: would otherwise fail, so running them first means a formatter rewrite
#: lands in this commit instead of surfacing after a green run as its own.
#: The checkers stay ``make lint``'s.
FIXER_HOOKS = frozenset(
    {
        "biome",
        "end-of-file-fixer",
        "file-contents-sorter",
        "markdownlint-fix",
        "mdformat",
        "mixed-line-ending",
        "pretty-format-json",
        "ruff-check",
        "ruff-format",
        "rustfmt",
        "shfmt",
        "taplo",
    }
)

#: A hook's ``id:`` key in the config's lint-enforced block style.
_HOOK_ID = re.compile(r"^\s+(?:- )?id: '([\w-]+)'$", re.M)

#: Seconds the fixer run may take; a first run installs its environments.
FIXER_TIMEOUT_S = 300

#: The spelling hook of :data:`LINT_CONFIG`, run over the staged files once
#: the fixers have: an unknown word refuses the commit, so a coined word costs
#: this call, not a red lint round.
SPELL_HOOK = "cspell"

#: A cspell finding, ``path:line:col - Unknown word (word)``, once the color
#: codes are stripped.
_UNKNOWN_WORD = re.compile(
    r"^(?P<path>.+?):(?P<line>\d+):\d+ - Unknown word \((?P<word>[^)]+)\)", re.M
)
_ANSI = re.compile(r"\x1b\[[0-9;]*m")

#: How many unknown words the refusal names before it counts the rest.
SPELL_LIST_MAX = 20


class Stop(Exception):
    """A failed step; ``code`` is the exit, the message the line's tail."""

    def __init__(self, code: int, message: str) -> None:
        super().__init__(message)
        self.code = code
        #: A push the remote refused because it holds work ``HEAD`` lacks.
        self.diverged = False


def _git(*args: str, timeout: int = 120) -> subprocess.CompletedProcess:
    """Run git; a timeout is a failed call (exit 124), never a traceback.
    See :func:`_run`."""
    return _run(["git", *args], timeout)


def _run(
    argv: list[str], timeout: int = 120, env: dict[str, str] | None = None
) -> subprocess.CompletedProcess:
    """Run ``argv``; a timeout is a failed call (exit 124), never a traceback.

    A signed commit blocked on a locked signer's prompt must fall through to
    the unsigned retry, not escape with an exit code that reads "pushed".
    The overdue git gets SIGTERM first, SIGKILL only after a grace period, so
    it can clean up after itself. (A SIGKILL mid-sign was measured to leave
    no lock that refuses the retry; the grace period is a courtesy.)
    """
    proc = subprocess.Popen(
        argv,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        errors="replace",
        env=env,
    )
    try:
        out, err = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        proc.terminate()
        try:
            proc.communicate(timeout=TERM_GRACE_S)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.communicate()
        return subprocess.CompletedProcess(argv, 124, "", f"timed out after {timeout}s")
    return subprocess.CompletedProcess(argv, proc.returncode, out, err)


def _tail(proc: subprocess.CompletedProcess, width: int = 160) -> str:
    lines = (proc.stderr or proc.stdout).strip().splitlines()
    return (lines[-1] if lines else f"exit {proc.returncode}")[:width]


def attribution(text: str) -> list[str]:
    """The attribution shapes the guard names in ``text``."""
    if str(HOOKS) not in sys.path:
        sys.path.insert(0, str(HOOKS))
    import no_ai_attribution

    return no_ai_attribution.findings(text)


def shape(path: Path, trailer: bool = True) -> str:
    """Rewrite the message file in place; return its subject line.
    ``trailer=False`` (``--no-skip-trailer``) leaves the message without the
    skip trailer, for the one commit that must start a remote run."""
    try:
        text = with_skip_trailer(path.read_text(encoding="utf-8"))
        if not trailer:
            text = text.removesuffix(f"\n\n\n{SKIP_TRAILER}\n") + "\n"
    except (OSError, ValueError) as exc:
        raise Stop(2, f"{path}: {exc}") from exc
    hits = attribution(text)
    if hits:
        raise Stop(2, f"{path} carries {'; '.join(hits)}; strip it, nothing committed")
    path.write_text(text, encoding="utf-8")
    return text.splitlines()[0]


def _names(*args: str) -> list[str]:
    """The paths a ``-z`` git listing prints."""
    return [n for n in _git(*args).stdout.split("\0") if n]


def run_fixers(files: list[str]) -> str | None:
    """Run :data:`FIXER_HOOKS` over ``files`` in one pre-commit run, every
    other hook of :data:`LINT_CONFIG` in ``SKIP`` (a skipped hook installs no
    environment). ``None`` when they ran — exit 1 is a fixer's rewrite (or a
    failure ``make lint`` reports) — else why they did not run whole: absent,
    timed out, or pre-commit's own failure (exit 3, an environment that will
    not install). A timeout stops only pre-commit itself, not a fixer it
    spawned; a rewrite either made is still restaged."""
    done = _run_hooks(files, FIXER_HOOKS)
    return done if isinstance(done, str) else None


def _run_hooks(
    files: list[str], hooks: frozenset[str]
) -> subprocess.CompletedProcess | str:
    """One pre-commit run of ``hooks`` over ``files``, every other hook of
    :data:`LINT_CONFIG` in ``SKIP``. The finished run (exit 0 or 1), else why
    it did not run whole: no config, no pre-commit, a timeout, or pre-commit's
    own failure."""
    config = Path(LINT_CONFIG)
    if not config.is_file():
        return f"no {LINT_CONFIG}"
    if shutil.which("pre-commit") is None:
        return "pre-commit not on PATH"
    ids = set(_HOOK_ID.findall(config.read_text(encoding="utf-8")))
    prior = [s for s in os.environ.get("SKIP", "").split(",") if s]
    if not (hooks & ids) - set(prior):
        # pre-commit would run nothing and exit 0, which reads as clean.
        return f"none of {', '.join(sorted(hooks))} would run (absent or in SKIP)"
    env = {**os.environ, "SKIP": ",".join(prior + sorted(ids - hooks))}
    argv = ["pre-commit", "run", "--config", LINT_CONFIG, "--files", *files]
    done = _run(argv, FIXER_TIMEOUT_S, env)
    if done.returncode == 124:
        return f"timed out after {FIXER_TIMEOUT_S}s"
    if done.returncode not in (0, 1):
        return f"pre-commit failed: {_tail(done, 100)}"
    return done


def unknown_words(output: str) -> list[str]:
    """Each distinct unknown word in a cspell run's ``output``, in output
    order, as ``word (path:line, path:line)`` naming every place it occurs:
    a word in two files belongs in the dictionary, not a per-file escape, and
    hiding the second place would make that fix look like the wrong one."""
    seen: dict[str, list[str]] = {}
    for m in _UNKNOWN_WORD.finditer(_ANSI.sub("", output)):
        seen.setdefault(m["word"], []).append(f"{m['path']}:{m['line']}")
    return [f"{word} ({', '.join(where)})" for word, where in seen.items()]


def run_spelling(files: list[str]) -> tuple[list[str], str | None]:
    """Run :data:`SPELL_HOOK` over ``files``: the unknown words it names, and
    why it did not run when it did not. A failed run that names no word (a
    config error, say) is a reason, never a refusal: ``make lint`` reports it."""
    done = _run_hooks(files, frozenset({SPELL_HOOK}))
    if isinstance(done, str):
        return [], done
    output = done.stdout + done.stderr
    words = unknown_words(output)
    if done.returncode == 1 and not words:
        return [], f"{SPELL_HOOK} failed naming no word: {_tail(done, 100)}"
    return words, None


def _wholly_staged() -> tuple[list[str], int]:
    """The staged, undeleted files with no unstaged change too, and how many
    staged files were left out for being partly staged."""
    staged = _names("diff", "--cached", "--name-only", "--diff-filter=d", "-z")
    unstaged = set(_names("diff", "--name-only", "-z"))
    whole = [n for n in staged if n not in unstaged]
    return whole, len(staged) - len(whole)


def spell_staged(
    spell: Callable[[list[str]], tuple[list[str], str | None]] | None = None,
) -> str:
    """Check the wholly staged files' spelling; refuse the commit naming every
    unknown word at once, so one fix clears them all. A partly staged file is
    left to lint, as for the fixers: its working copy is not what commits.
    Returns the line's note."""
    whole, partial = _wholly_staged()
    tail = f", {partial} partly staged file(s) left to lint" if partial else ""
    if not whole:
        return f"spelling: nothing wholly staged{tail}"
    words, why_not = (spell or run_spelling)(whole)
    if words:
        shown = ", ".join(words[:SPELL_LIST_MAX])
        more = len(words) - SPELL_LIST_MAX
        rest = f", and {more} more" if more > 0 else ""
        raise Stop(
            2,
            f"{len(words)} unknown word(s): {shown}{rest} — fix the spelling, "
            "or escape a one-file word with a top-of-file `cspell:word` "
            "(`cfg/dictionary.txt` is for words in two or more files), "
            "stage it; nothing committed",
        )
    note = f"spelling skipped ({why_not})" if why_not else "spelling clean"
    return note + tail


def format_staged(fix: Callable[[list[str]], str | None] | None = None) -> str:
    """Run the fixers over the fully staged files and restage what they
    rewrote, so a formatter's rewrite lands in this commit rather than
    surfacing after a green lint as a commit of its own. A file with unstaged
    changes too is left alone (restaging it would commit those changes), and
    so is a deleted one. Returns the line's note."""
    whole, partial = _wholly_staged()
    tail = f", {partial} partly staged file(s) left to lint" if partial else ""
    if not whole:
        return f"fixers: nothing wholly staged{tail}"
    why_not = (fix or run_fixers)(whole)
    # Literal: a staged name is a path, never a glob that could sweep in a
    # partly staged file's unstaged hunks.
    literal = "--literal-pathspecs"
    rewrote = _names(literal, "diff", "--name-only", "-z", "--", *whole)
    if rewrote:
        added = _git(literal, "add", "--", *rewrote)
        if added.returncode != 0:
            raise Stop(2, f"restaging the fixers' rewrite failed ({_tail(added)})")
        if _git("diff", "--cached", "--quiet").returncode == 0:
            raise Stop(2, "nothing staged once the fixers ran; nothing committed")
    note = f"fixers rewrote {len(rewrote)} file(s)" if rewrote else "fixers clean"
    if why_not:
        note = (
            f"fixers skipped ({why_not})"
            if not rewrote
            else f"{note}, then stopped ({why_not})"
        )
    return note + tail


def render_drift() -> list[str]:
    """One line per skill file the commit would land out of sync with its
    shared sources.

    A hand edit inside a ``render:begin`` region passes every local check
    but ``make render-check``, then fails only at the merge queue's
    ``tools-tests``, a review cycle late. The check judges what the commit
    holds: each candidate's **index** blob is rendered against the **index**
    copies of ``.claude/shared/`` (a loader seam on
    ``render_skills.render_text``), never the working tree, and compared
    whole, as ``make render-check`` compares. The candidates are the staged
    ``.claude/skills/*/SKILL.md`` files, plus every tracked one when any
    ``.claude/shared/*.md`` is staged, since a source edit with no re-render
    stages no skill file at all. A file that does not render (an unclosed
    region, a source missing from the index) is drift too; a skill deleted
    by the commit is skipped.
    """
    import render_skills

    staged = _git("diff", "--cached", "--name-only", "--diff-filter=d", "-z")
    names = [n for n in staged.stdout.split("\0") if n]
    shared = render_skills.SHARED_DIR.as_posix() + "/"
    candidates = [n for n in names if render_skills.is_skill_file(n)]
    if any(n.startswith(shared) for n in names):
        tracked = _git("ls-files", "-z", "--", ".claude/skills/*/SKILL.md")
        candidates += [
            n
            for n in tracked.stdout.split("\0")
            if n and render_skills.is_skill_file(n) and n not in candidates
        ]

    def from_index(source: str) -> str:
        path = f"{shared}{source}.md"
        blob = _git("show", f":{path}")
        if blob.returncode != 0:
            raise render_skills.RenderError(f"no shared block {source!r} in the index")
        return blob.stdout

    problems: list[str] = []
    for name in candidates:
        blob = _git("show", f":{name}")
        if blob.returncode != 0 or "render:" not in blob.stdout:
            continue
        try:
            rendered = render_skills.render_text(
                Path("."), blob.stdout, name, from_index
            )
            stale = render_skills.stale_sources(
                Path("."), blob.stdout, name, from_index
            )
        except render_skills.RenderError as exc:
            problems.append(f"{name} does not render ({exc})")
            continue
        if rendered == blob.stdout:
            continue
        # A render copies everything outside its regions, so a drifted file
        # names a source; the bare form is only a guard on that invariant.
        sources = ", ".join(f"{shared}{s}.md" for s in stale) or "its render"
        problems.append(f"{name} is out of sync with {sources}")
    return problems


def commit(path: Path, sign: bool) -> str:
    """Commit the index from ``path``; return how it was signed."""
    argv = ["commit", "-q", "--cleanup=verbatim", "-F", str(path)]
    signed_err = ""
    if sign:
        done = _git(argv[0], "-S", *argv[1:])
        if done.returncode == 0:
            return "signed"
        signed_err = _tail(done, 100)
    done = _git(argv[0], "--no-gpg-sign", *argv[1:])
    if done.returncode != 0:
        raise Stop(2, f"commit failed even unsigned ({_tail(done)}); nothing pushed")
    return f"unsigned (signed attempt: {signed_err})" if signed_err else "unsigned"


def transient_push_rejection(output: str) -> bool:
    """Whether a failed push's output is GitHub's transient rules rejection."""
    return TRANSIENT_PUSH_ERROR in output


def retry_transient(
    attempt: Callable[[], T],
    failed_output: Callable[[T], str | None],
    sleep: Callable[[float], None] | None = None,
) -> tuple[T, str]:
    """Run a push ``attempt``; on the transient rules rejection, pause and run
    it once more. ``failed_output`` reads a result's output, or ``None`` when
    it succeeded. Returns the last result and ``RETRIED_NOTE`` (or ``""``), so
    both push sites say they retried in the same words."""
    result = attempt()
    output = failed_output(result)
    if output is None or not transient_push_rejection(output):
        return result, ""
    (sleep or _sleep)(PUSH_RETRY_PAUSE_S)
    return attempt(), RETRIED_NOTE


def lease(branch: str) -> str | None:
    """The ``--force-with-lease`` argument a rebased branch's push needs.

    ``None`` when ``origin/<branch>`` is absent (a first push) or is an
    ancestor of ``HEAD`` (a fast-forward). Otherwise the branch diverged, and
    it leases only when the tracked sha was once this branch's own tip (an
    entry in its reflog): a rebase onto main or a re-sign rewrote what this
    checkout pushed. A fetched commit pushed from elsewhere (an MCP file
    commit, a branch update, another clone) was never a local tip, so it
    takes no lease and the plain push refuses as a non-fast-forward rather
    than dropping it. The lease names the tracked sha, so a remote that moved
    since the last fetch still refuses the overwrite.
    """
    tracked = _git("rev-parse", "--verify", "-q", f"refs/remotes/origin/{branch}")
    sha = tracked.stdout.strip()
    if tracked.returncode != 0 or not sha:
        return None
    if _git("merge-base", "--is-ancestor", sha, "HEAD").returncode == 0:
        return None
    # The re-sign's own guard, so the two cannot drift: past the ancestor
    # check above, it is true only for a tip in the branch's reflog.
    import resign_branch

    if not resign_branch._was_branch_tip(branch, sha, "HEAD"):
        return None
    return f"--force-with-lease={branch}:{sha}"


def push(branch: str) -> str:
    upstream = _git("rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{u}")
    where = upstream.stdout.strip() if upstream.returncode == 0 else ""
    leased = lease(branch)
    # A bare push only to the branch's own namesake: a worktree branch cut
    # from `origin/main` with auto-tracking would otherwise push to main.
    argv = ["push", "-q"]
    if leased:
        argv += [leased]
    if where != f"origin/{branch}":
        argv += ["-u", "origin", branch]
        where = f"origin/{branch} (upstream set)"
    elif leased:
        argv += ["origin", branch]
    if leased:
        where += f" (with lease over {leased.rsplit(':', 1)[1][:12]})"
    done, retried = retry_transient(
        lambda: _git(*argv),
        lambda d: (d.stderr + d.stdout) if d.returncode != 0 else None,
    )
    if done.returncode != 0:
        output = done.stderr + done.stdout
        stop = Stop(1, f"push failed{retried} ({_tail(done)})")
        stop.diverged = any(s in output for s in DIVERGED_PUSH_ERRORS)
        raise stop
    return f"pushed {where}{retried}"


def checkpoint(
    message: Path,
    paths: list[str],
    sign: bool = True,
    base: str = "main",
    cancel: Callable[[str, str], str] | None = None,
    count: Callable[[str], tuple[int, str]] | None = None,
    fix: Callable[[list[str]], str | None] | None = None,
    format_first: bool = True,
    fresh: Callable[[str], str] | None = None,
    spell: Callable[[list[str]], tuple[list[str], str | None]] | None = None,
    spell_first: bool = True,
    overlap: Callable[[str], str] | None = None,
    trailer: bool = True,
    recapture: Callable[[str], str] | None = None,
) -> str:
    """Run the checkpoint; return the success line's tail or raise ``Stop``.
    ``recapture`` (``--recapture``: :func:`recapture_segment`) re-captures the
    review diff after the push; ``fresh`` (``--fresh``:
    :func:`base_freshness`) adds its segment last;
    ``spell`` stands in for :func:`run_spelling`; ``overlap``
    (:func:`overlap_segment`) adds the in-flight overlap read at the
    session's first checkpoint only."""
    import resign_branch

    cancel = cancel or resign_branch.cancel_superseded
    count = count or resign_branch.count
    subject = shape(message, trailer)
    if paths:
        added = _git("add", "--", *paths)
        if added.returncode != 0:
            raise Stop(2, f"`git add` failed ({_tail(added)}); nothing committed")
    if _git("diff", "--cached", "--quiet").returncode == 0:
        raise Stop(2, "nothing staged; name the paths to commit")
    formatted = format_staged(fix) if format_first else "fixers off"
    drift = render_drift()
    if drift:
        raise Stop(
            2,
            f"{'; '.join(drift)} — edit the source, run `make render-skills`, "
            "stage the result; nothing committed",
        )
    branch = _git("symbolic-ref", "--short", "HEAD").stdout.strip()
    if not branch:
        raise Stop(2, "HEAD is detached; check out the branch, nothing committed")
    # Last of the refusals: the slowest, so a cheap one never waits behind it.
    spelled = spell_staged(spell) if spell_first else "spelling off"
    signed = commit(message, sign)
    head = _git("rev-parse", "HEAD").stdout.strip()
    done = f"{head[:12]} {subject} | {signed} | {formatted} | {spelled}"
    try:
        pushed = push(branch)
    except Stop as exc:
        then = (
            "the remote holds work this branch lacks: fetch and reconcile by "
            "hand, never force"
            if exc.diverged
            else "re-run `git push`"
        )
        raise Stop(1, f"{done} | {exc} — UNPUSHED; {then}") from exc
    try:
        cancelled = cancel(branch, head)
    except Exception as exc:  # best-effort: the push has landed
        cancelled = f"cancel-stale failed: {exc}"
    try:
        _, counted = count(base)
        counted = counted.removeprefix(resign_branch.PREFIX).strip()
    except Exception as exc:
        counted = f"unsigned count failed: {exc}"
    line = f"{done} | {pushed} | {cancelled} | {counted}"
    if fresh is not None:
        try:
            line += f" | {fresh(base)}"
        except Exception as exc:  # best-effort: the push has landed
            line += f" | fresh: unread, {exc}"
    if recapture is not None:
        try:
            line += f" | {recapture(base)}"
        except Exception as exc:  # best-effort: the push has landed
            line += f" | recapture: unread, {exc}"
    if overlap is not None:
        try:
            if first_checkpoint(base):
                found = overlap(base)
                line += ("\n" if "\n" in found else " | ") + found
        except Exception as exc:  # best-effort: the push has landed
            line += f" | overlap: unread, {exc}"
    return line


def first_checkpoint(base: str) -> bool:
    """Whether the branch holds at most the bootstrap commit and this one past
    ``origin/<base>``: the session's first checkpoint, where the overlap probe
    runs once."""
    counted = _git("rev-list", "--count", f"origin/{base}..HEAD")
    return counted.returncode == 0 and counted.stdout.strip() in ("1", "2")


def overlap_segment(base: str) -> str:
    """In-flight overlap with open PRs, for the first checkpoint.

    A clean probe is one ``overlap: none`` segment; each overlapping PR gets a
    line of its own (number, shared files, and whether it is in the merge
    queue), so a near-merge PR gets a state read before more code goes on top.
    Advisory: an unreadable probe says so and never fails the checkpoint.
    """
    import review_diff

    listed = _git("diff", "--name-only", f"origin/{base}...HEAD")
    paths = [name for name in listed.stdout.splitlines() if name]
    result = review_diff.overlapping_prs(paths)
    if not result["checked"]:
        return f"overlap: unchecked ({result['error']})"
    hits = result["prs"]
    if not hits:
        return "overlap: none"
    lines = []
    for hit in hits:
        shared = hit["shared_files"]
        shown = ", ".join(shared[:3]) + (
            f" +{len(shared) - 3}" if len(shared) > 3 else ""
        )
        queue = (
            " (enqueued or set to auto-merge: may land first)" if hit["queued"] else ""
        )
        lines.append(f"overlap: PR {hit['number']} shares {shown}{queue}")
    return "\n".join(lines)


def base_freshness(base: str) -> str:
    """``ci_runs.freshness`` with no reviewed fingerprint: the gate-only
    re-check's segment, imported lazily so a plain checkpoint loads none of
    the CI tooling."""
    import ci_runs

    return ci_runs.freshness(base, None)


def recapture_segment(base: str) -> str:
    """``review_diff.py --base <base> --paths-only`` run in-process: the diff
    file re-written at the new head, as the `review_diff.py` turn after a fix
    commit did, and the segment says its verdict. Lazy, like the others."""
    import contextlib
    import io

    import review_diff

    buf, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(err):
        code = review_diff.run(["review_diff.py", "--base", base, "--paths-only"])
    try:
        shown = json.loads(buf.getvalue())
    except ValueError as exc:
        said = (err.getvalue().strip().splitlines() or [str(exc)])[-1]
        raise RuntimeError(f"review_diff printed no verdict: {said}") from exc
    blockers = shown.get("blockers") or []
    return (
        f"recapture: {'ready' if shown.get('ready') else 'NOT ready'} "
        f"{shown.get('diff_lines')} lines, fingerprint {shown.get('fingerprint')}"
        + (f", {blockers[0]}" if blockers else "")
        + (f" (exit {code})" if code else "")
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="commit_push.py", description=__doc__.splitlines()[0]
    )
    parser.add_argument(
        "--message", required=True, type=Path, help="the message file, shaped in place"
    )
    parser.add_argument("paths", nargs="*", help="paths to stage before committing")
    parser.add_argument(
        "--no-sign", action="store_true", help="skip the signed attempt (signer locked)"
    )
    parser.add_argument("--base", default="main", help="the PR's base branch")
    parser.add_argument(
        "--no-format",
        action="store_true",
        help="skip the fixer run over the staged files",
    )
    parser.add_argument(
        "--no-spell",
        action="store_true",
        help="skip the cspell run over the staged files",
    )
    parser.add_argument(
        "--no-overlap",
        action="store_true",
        help="skip the open-PR overlap read at the session's first checkpoint",
    )
    parser.add_argument(
        "--no-skip-trailer",
        action="store_true",
        help="commit without the skip-checks trailer, for the one commit that "
        "must start a remote run (a node staging candidate or give-back)",
    )
    parser.add_argument(
        "--fresh",
        action="store_true",
        help="after the push, end the line with review_diff.py --gate-only's "
        "freshness segment (base fresh or stale, fingerprint, blockers)",
    )
    parser.add_argument(
        "--recapture",
        action="store_true",
        help="after the push, re-capture the review diff at the new head "
        "(review_diff.py --paths-only) and end the line with its verdict",
    )
    args = parser.parse_args(argv)
    try:
        code, line = (
            0,
            checkpoint(
                args.message,
                args.paths,
                not args.no_sign,
                args.base,
                format_first=not args.no_format,
                spell_first=not args.no_spell,
                fresh=base_freshness if args.fresh else None,
                overlap=None if args.no_overlap else overlap_segment,
                trailer=not args.no_skip_trailer,
                recapture=recapture_segment if args.recapture else None,
            ),
        )
    except Stop as exc:
        code, line = exc.code, str(exc)
    print(f"{PREFIX} {line}", file=sys.stdout if code == 0 else sys.stderr)
    return code


if __name__ == "__main__":
    raise SystemExit(main())
