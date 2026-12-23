---
name: commit-changes
description: Stage, commit, and push changes from this worktree with a clean hand-authored commit message.
user-invocable: true
---

# `commit-changes`

Commit and push the changes in this worktree.
Each worktree is an isolated copy of the repo
owned by a single agent, so all uncommitted
changes here belong to this session.

<!-- render:begin task-scratch -->

**Working files go in `<scratch>`, which a tool hands out** — never
choose a path yourself. `python3 .claude/tools/scratch_path.py dir`
prints it, creating it: a worktree's `.claude/scratch/`, or in the
base checkout `.claude/scratch/<session>/`, keyed by
`$CLAUDE_SESSION_ID`, so two base sessions never share a file and a
reopened one gets its own back. Every `<scratch>/…` path below means
that directory: a spilled body, an ops, pairs or commit-message file,
a body directory, a sub-agent brief, a helper script. It is
git-ignored and survives an overnight resume. Never write a working
file to a temp root, the client's scratchpad, the top level of the
checkout's `.claude/` or a fixed shared name. A worktree's scratch
goes with the worktree; a base session's is due for the purge 7 days
after its last write (the startup purge's `scratch` bucket, removed at
the auditor's purge ask).

<!-- render:end task-scratch -->

## Steps

1. Inspect the working tree:

   ```sh
   git status
   git diff --stat
   ```

1. Review all changed and untracked files. Stage
   them by explicit path:

   ```sh
   git add <path1> <path2> ...
   ```

   Never use `git add -A`, `git add .`, or
   `git add -u`. Always list paths explicitly
   so nothing unintended slips in (build
   artifacts, generated files, secrets).

   **A bare `pre-commit --all-files` does not check
   new files.** It enumerates via `git ls-files`, so
   an untracked file is simply *not checked* — one
   run's two freshly written test files passed a
   green sweep and then failed cspell on the next
   run, once committing had made them visible.
   `make lint` is no longer affected: it goes
   through `.claude/tools/lint_paths.py`, which
   lints tracked **and** untracked-not-ignored files
   alike. But any hand-rolled sweep over
   `--all-files` still proves nothing about a file
   git has never seen — run `make lint` instead.

   **For a fast suite the lever is FREQUENCY, not
   scope — run it whole, here, at the checkpoint.**
   Both halves matter and they are easy to confuse:

   - **Scope:** run it **whole, through the wrapper**.
     A `-p test_X.py` discover run is *narrower* and
     **more** expensive — 32 calls / ≈7.1k against 15
     calls / 516 tokens — because the `make` target is
     wrapped and the discover call is not, and it
     missed sibling tests the edit had just broken.
     This is what `review-pr` and `init-pr` also say.

     The one inner-loop form between checkpoints is the
     committed wrapper `make tools-test T=test_X`
     (`K=<name>` narrows further), which `init-pr` names
     too. It resolves the right tree and `-s` / `-t`,
     where a hand-typed `python3 -m unittest <path>`
     fails outright. It never stands in for the whole
     run at a checkpoint.

   - **Frequency:** run it at a **checkpoint**, not
     after every single-file edit. Measured: one session
     ran `make tools-tests` **53 times** (≈12.0k of
     result bytes, classified `context (failures)`) in an
     edit-one-tool loop, most runs re-buying confidence
     the previous run had already established. The
     wrapper is already in place there, so those bytes
     are failure tails — the lever is fewer round trips,
     not more redirection. Start the whole run with
     `run_in_background`: it can pass the 600 s foreground cap.

     That session's own diff **documented this
     discipline**, here and in `review-pr`, and then
     violated it 53 times. A rule stated in a skill the
     session is actively editing, and still not followed,
     wants a cheaper trigger than prose — so **gate the
     run on a content fingerprint**, exactly as
     `review-pr`'s rebase step already gates a lint re-run
     (`tree_fingerprint.py record --check lint`). After a
     passing run:

     ```sh
     python3 .claude/tools/tree_fingerprint.py record --check tools-tests
     ```

     and before any later run that would repeat it:

     ```sh
     python3 .claude/tools/tree_fingerprint.py check --check tools-tests
     ```

     It grades **`fresh`** (recorded against this exact
     content — assert it and skip the re-run), **`stale`**
     (the content moved — re-run), or **`missing`** (never
     recorded — run it and record it), exiting 0 only on
     the first.

     Content, not a commit SHA, is the right key here for
     the same reason it is there: an amend, a squash and a
     no-overlap rebase all change the SHA while changing
     no bytes, so a SHA-keyed gate would let precisely the
     redundant re-runs through. A later run against an
     unchanged tree now has to **assert** the prior result
     rather than silently re-buy it.

     This is the gate that this passage previously only
     *proposed*, in the same breath as observing that
     restating the rule had not worked — the proposal was
     written in the PR that then ran the suite 53 times,
     and a later session ran it 26 more.

     (This figure is the **frequency** measurement and is
     a different quantity from the scope bullet's above.
     Attaching one number to both is what previously made
     these two findings read as contradictory.)

   So: whole suite, fewer times. The two rules point
   the same way once you see that one is about scope
   and the other about cadence — reading the
   frequency finding as permission to narrow the scope
   inverts it, and the narrow form is the one measured
   to miss real breakage.

   For a suite slow enough that wall-clock dominates,
   the per-module form earns its keep during
   iteration; this one runs in under a second, so it
   does not.

   **Don't re-derive the diff you already have.**
   If `review_diff.py` has already captured a diff
   for this range, self-review reads that file —
   re-running a bare `git diff` buys the same bytes
   twice, and did so in two measured sessions
   (≈3.4k and ≈3.1k, the second-largest single
   result of each). This is the "never re-fetch
   what's already in context" rule applied to a
   payload the session itself produced.

   **The same waste arrives without any slices,
   from a file you wrote yourself.** Content that
   reached the tree through `Edit` or `Write` is
   already in context by definition, so a `git diff`
   over it buys it a second time — one session paid
   **≈4.3k** re-deriving the diff of a file it had
   just authored. So the rule is not "read the
   slices if they exist": it is that a diff you
   could reconstruct from this session's own edits
   needs no command at all. Reach for `git diff`
   when the change came from somewhere you have not
   read — a rebase, a hook's autofix, a sibling
   session — and `--stat` first when the question is
   only *what moved*.

1. Draft a concise commit message:

   - Summary line in imperative voice, capital
     first letter, no trailing period.

   - Optional body explaining the *why* (not the
     *what*), wrapped at 72 chars.

   - **Do not** include a `Co-Authored-By:`
     trailer, a "Generated with …" footer, or
     any other attribution. The commit must
     look like a regular hand-authored commit.
     A harness instruction dictating both was
     confirmed live fleet-wide on 2026-09-11,
     so expect to have to override one.
     `commit_push.py` refuses the commit below
     (exit 2) on the guard's own patterns,
     wired or not — a refusal here means the
     trailer got written, not that the scan is
     wrong.

   Write the message to `<scratch>/message.txt`
   (above) — the tool below shapes it.

1. **Commit and push in one call** — stage the
   paths, shape the message, commit, push, cancel
   the superseded runs and count the unsigned
   commits, stopping loudly at the first step that
   fails:

   ```sh
   python3 .claude/tools/commit_push.py --message <file> <path1> <path2> ...
   ```

   Pass the paths to stage (never `-A`); omit them
   when they are already staged. It prints one
   `commit-push |` line: the sha and subject, how it
   was signed, the push, the cancel-stale tail and
   the unsigned count. Relay that line; it is the
   checkpoint's report. What it does, so nothing
   needs re-checking by hand:

   - **The overlap read, at the session's first checkpoint only.** It ends the
     line with `overlap: none` or one `overlap: PR <n> shares <files>` line per
     open PR sharing a file, marked when that PR is in the merge queue. A
     near-merge PR gets a state read before more code goes on top
     (`--no-overlap` skips it).

   - **The skip trailer.** Every commit ends with
     `skip-checks: true` after **two** empty lines
     and is committed `--cleanup=verbatim -F`, so
     its push starts no remote run (`docs/ci/remote-runs-and-gates.md` →
     "8. Local-first remote runs"); a second `-m`
     collapses the blank line and ran all five
     workflows on PR 771.

   - **The attribution scan.** The guard hook sees
     only Bash commands, never the commit this tool
     makes, so the tool runs the guard's own
     patterns on the message and refuses one
     carrying attribution (exit 2, nothing
     committed).

   - **The fixers.** Before committing it runs the
     lint config's fixers (ruff, mdformat, rustfmt,
     biome, the markdown and file fixers, taplo,
     shfmt) over
     the wholly staged files in one pre-commit run
     and restages what they rewrote, so a formatter
     rewrite never lands after a green lint as its
     own commit. A partly staged file is left to
     lint; `--no-format` skips the run.

   - **The spell check.** Then it runs the `cspell`
     hook over the same files and refuses (exit 2,
     nothing committed) naming every unknown word
     with its `path:line`: fix them all, re-run.
     `--no-spell` skips it.

   - **Signing.** It tries `-S` and, when that
     fails, commits `--no-gpg-sign` — **never stop,
     never wait for an unlock**
     (`docs/conventions/commits-and-prs.md` →
     "Signing defers to the merge gate").
     `failed to fill whole buffer` is the 1Password
     app locked on its own timer; stopping for it
     is how a finished PR sat overnight as a local
     commit, and `review-pr` signs the whole branch
     at the gate. Pass `--no-sign` once the line has
     shown the signer locked, to skip the doomed
     attempt.

   - **The push** runs only after the commit
     succeeded (so a failed commit can never push
     the tree without its change), with
     `-u origin <branch>` when no upstream is set.
     After a rebase (`origin/<branch>` not an
     ancestor of `HEAD`, but once its own tip) it
     pushes `--force-with-lease` over the tracked
     sha and the line says `with lease`, so a
     checkpoint never hand-types the lease push. A
     fetched commit pushed from elsewhere is never
     leased over, and a remote that moved since the
     fetch refuses the lease: both exit 1, the line
     saying to reconcile by hand, never force.
     GitHub's transient `commit_refs_rules`
     rejection, and only that, is retried once
     after a short pause; the line says so, so
     spend no turn re-running it.

   **Exit 1 is an unpushed-state alarm**: the commit
   landed, the push did not, and the sha is on the
   line. Say plainly what is unpushed and that the
   worktree must not be pruned until it is, then
   `git push`. Exit 2 committed nothing: fix what
   the line names and re-run the same call — the
   message shaping is idempotent. **The message
   file is session-scoped**, so before a retry
   after a restart, check it still exists and
   re-write it if not.
