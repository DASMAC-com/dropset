---
name: init-pr
description: Bootstrap a worktree — pre-check the gh credential and signing first, then fetch main, set up the branch, and push a draft PR.
disable-model-invocation: true
user-invocable: true
---

# `init-pr`

Bootstrap the current worktree: fetch main, set up the branch, push a
draft PR that every later tool keys on. This is the first skill an
agent runs after `claude --worktree <tag>` starts.

Every deterministic act of the bootstrap is **one tool call**; the
skill keeps only the turns that hold a judgment — adjudicating a stop.
The tool's two cheap pre-checks still come **first**, before anything
that mutates the worktree: the `gh` credential, and whether the issue
already has a merged PR. Commit signing is probed too, but only to
decide whether to commit signed — it never stops the run.

There is **no model check**: `issue <n>`, launching a task, pins the
executor tier's model and refuses to start when it does not resolve
(see `docs/conventions/session-helpers.md` → "The verb table"), so
a turn spent asking which model is running buys nothing.

The measured incidents behind the rules below live in the history
ledger beside this file — one provenance line here, each citing its
entry, and the figures there.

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
after its last write (the upkeep purge's `scratch` bucket, removed at
the analyst's purge ask).

<!-- render:end task-scratch -->

## Step 0: run the bootstrap

```sh
python3 .claude/tools/init_pr_bootstrap.py --tag <n>
```

`--spec-out` defaults to `.claude/scratch/spec.md` in the worktree.

In order: the `gh` credential, the merged-PR pre-check, the branch
helper (`init_pr_branch.py --link-env` — tag, operator-file symlinks,
measured facts, signing verdict), `git fetch origin main`, the
`worktree-` rename, the rebase onto `origin/main`, the frontend install
when `node_modules` is absent, the empty commit (signed when the
signer answers)
`chore(<ENG-###>): Bootstrap the worktree`, carrying the
`skip-checks: true` trailer after two empty lines
(`commit_message.py`, `--cleanup=verbatim`) so its push starts no
remote run, the push, the draft PR with that subject as its title
(byte-identical, which the Semantic PR workflow compares while one
commit is on the branch; every later tool keys on the PR's number,
and only `review-pr`'s gate triggers CI), the notification
mute, the Linear In Progress move, and the issue body spilled to
`--spec-out` (a missing parent directory is created). The manifest's
shape is in the tool's docstring; report the PR URL, any `failed`
step and any `notes` in a line each.

**Every step is idempotent, so the remedy for any stop is to fix the
cause and re-run the same command** — it resumes, never redoes. Read
`stopped_at`:

| `stopped_at`   | Cause                                                                                                             | Action                                                                                                                                                                                                                                                                           |
| -------------- | ----------------------------------------------------------------------------------------------------------------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `auth`         | No valid `gh` credential                                                                                          | Tell the user to re-authenticate. Nothing was mutated.                                                                                                                                                                                                                           |
| `merged_check` | A **merged** PR on this branch or scoped to this issue; or an invalid tag                                         | Merged: `AskUserQuestion` — stand down, or proceed with genuine follow-up scope (re-run with `--allow-merged`). Done means operator-ratified, not merged, so a merged issue in the queue is a contradiction, not an instruction. Invalid tag: ask for a valid `###` / `eng-###`. |
| `branch`       | The helper failed, or `signing_probe.py` printed a `cannot run` line (git failing, not the signer) — see `detail` | Fix what `detail` names, then re-run.                                                                                                                                                                                                                                            |
| `rebase`       | A conflict or a dirty tree, or a signer that locked after the probe; any rebase in progress was already aborted   | A signer: re-run (its probe now defers). Otherwise tell the user; never resolve it here.                                                                                                                                                                                         |
| `commit`       | The commit failed **even unsigned** — git itself, not the signer                                                  | **An unpushed-state alarm**: say so, fix the cause, re-run.                                                                                                                                                                                                                      |
| `pr`           | `gh pr create` failed or printed no URL                                                                           | Fix the cause (`detail`) and re-run; the open PR is reused.                                                                                                                                                                                                                      |
| anything else  | The step's `detail` (an unexpected reply reads `<ExceptionType>: …`)                                              | Fix the cause and re-run. Steps never reached are in `remaining`.                                                                                                                                                                                                                |

On a stop, ask rather than retrying more than once or working around
it.

**A signer that cannot sign is never a stop** — signing defers to the
merge gate (`docs/conventions/commits-and-prs.md` → "Signing defers to
the merge gate"). `external-signer` proves only that the signing path
is **wired**, so the `branch` step also runs the dangling-commit probe
(`signing_probe.py`); on `LOCKED`, `external-signer-missing` or
`agent-locked`, the tool rebases and commits with `--no-gpg-sign`;
when only the signed bootstrap commit fails, the commit alone falls
back. Either way it pushes and sets `facts.signing_deferred`. A signer
that locks between the probe and a rebase with commits to replay stops
at `rebase`; the re-run's probe reads `LOCKED` and defers. Report the
note's unlock instruction in one line and **start the task anyway** —
never wait for the unlock; `review-pr` signs the branch in one pass
at the gate. Add no agent probe (`ssh-add -l`, `ssh-keygen -Y sign`),
which an external signer never consults, nor a `--show-signature`
read, which tests verification, not signing.

A `failed` step is best-effort and never stops the run: `mute` fails without the
`notifications` scope (the note names the refresh for every missing scope, which
an attended upkeep pass runs; its notification sweep catches the rest once the
issue closes — the analyst's `upkeep.py prune --apply`, or by hand);
`linear_state` — say so; `install` — re-run
`python3 .claude/tools/run_quiet.py -- pnpm --dir frontend install` by hand,
since the `biome` and `tsc` hooks fail the first full `make lint` without it;
`spec` — fall back to `get_issue`.

**`facts.pnpm: absent`** means the binary is off PATH, and
`facts.pnpm_command` holds the `npx --yes pnpm@<pin>` fallback (any
install this run made went through it). Use that prefix for any later
`pnpm` command, never a corepack shim; a `null` means npx is missing
too. `lint_paths.py` skips the `biome` / `tsc` /
`tsc-sdk` hooks and reports them `UNVERIFIABLE locally`, so say so
once and never gate on them. An install that failed even through `npx`
is the same note.

Two **measured facts** in `facts` are acted on, not reasoned about
from the diff:

- **`env_link`** / **`secrets_env_link`** (`frontend/.env.local`, and
  the secrets enclave file `make collectors-up` reads): `failed` means
  copy that file by hand; `no-source` / `no-base` just mean there was
  nothing to link.
- **`program_so`: on `absent`, do not build at bootstrap.** Any
  litesvm test under `programs/dropset/tests/` needs
  `python3 .claude/tools/run_quiet.py -- make program` first (it
  copies the committed keypair; the failing tests' own
  `anchor keys sync && anchor build` suggestion is wrong for this
  repo).
- **A cold worktree's first cargo build or test goes in the
  background** (`run_in_background: true`). With no warm `target/`
  it can outrun the 600 s foreground cap, which blocks the session
  for the full ten minutes before the harness moves it anyway
  ([`history.md`](history.md) → "Cold first build").

The tool fetches from inside this worktree and never runs
`git -C <base_repo> pull` — the harness's worktree isolation refuses
git operations outside it; fast-forwarding the base checkout is
whoever works there's job.

## Input

<!-- render:begin pr-target -->

**The planned PR size is the dev config's `breakdown.pr_target_lines`**: read
it with `python3 .claude/tools/dev_config.py get breakdown.pr_target_lines`,
and plan each PR at or under it. It binds when work is planned, never on a PR
in flight, and no session asks about size at review or whether to review,
split or go on: a PR past it goes into the regular review. A task's
`**Estimate**` line past it is said to the curator, who decides whether it
splits before it starts.

<!-- render:end pr-target -->

An optional Linear tag like `eng-123`; otherwise infer it from the
worktree directory name — the bare number (`123`), or `eng-123` in
a pre-rename worktree; the tool normalizes either to `eng-123`,
the form the branch and the PR scope carry. If it is neither
(case-insensitive), stop and ask.

**With no other context** — just the tag, no task instructions — the
linked Linear issue is the full specification: surface its
description and checklist as the plan of work (step 1) and proceed
straight into the task. Instructions the user *did* give win.

## Decision points use `AskUserQuestion`

Every decision the session needs — a design choice, an open question,
the closing `/review-pr` handoff — goes through the `AskUserQuestion`
selector, never a free-text prompt, with concrete options and the
sensible default **first**, labeled "(Recommended)". This mirrors
`review-pr`'s merge-queue handoff one stage earlier.

## A fleet wind-down message

**Pause**: reach the first safe point, push a checkpoint, append the
next step as a resume brief, then park (`close_session.py --park`, no
PR needed). **Finish-on-green** (a ready PR waiting only on checks):
start nothing new, wait once (`--timeout 1800`); on green, gate and
enqueue; on anything else, pause. Both:
`docs/conventions/fleet-winddown.md` → "The stand-down (read this
when messaged)".

## The implement phase: context discipline

The context economy `review-pr` enforces applies equally to the
implement phase this skill hands into — it slips here because no skill
is driving. The rules live in `docs/conventions/context-economy.md` →
"The levers" and bind the **main loop**, not only sub-agents. Read
them there; what follows is only what is specific to this phase or not
stated there.

The four rules specific to `init-pr`:

1. **Confirm a disposition another session owns before mapping
   anything.** The tell is a spec whose headline item is phrased as a
   settled decision you did not watch being made ("drop the X tier",
   "now that Y is retired"). A filed issue is a snapshot of its
   discovery commit; one message to the owning session costs a
   fraction of one map, and a reversed premise invalidates the map.
   **A headline figure is a premise too**: when the issue's premise
   rests on a measured number ("costs about 285k CU", "fails 3 runs in
   10"), re-measure that number against `HEAD` before any design or
   survey; an incidental estimate or past cost in the body is not one.
   A probe costs a few turns; a misread figure invalidates everything
   built on it.

1. **Survey with a scoped `Explore` agent, or not at all.** A survey
   **locates** code; it never maps code you are about to edit. When
   the main loop will imitate a pattern it must read anyway, read the
   2–3 exemplar regions directly by slice — a survey of them is paid
   twice. For a survey of reference code (external or in-repo), spawn
   `Explore`, not `general-purpose`, with an explicit **named-path
   allowlist**, caps in **turns and tool calls** stated as a hard stop
   with a report-now clause ("≤ 8 turns, ≤ 12 tool calls; at either
   cap, stop and report what you have"), and a compact file →
   responsibility → key symbols map as the deliverable. A ≤ ~3-file
   question is cheaper Read directly. Compose the brief with the
   committed tool, never by reading the convention doc to quote it:

   ```sh
   python3 .claude/tools/lens_preamble.py --out <scratch>/brief.md \
     --no-facts
   ```

   `--no-facts` is required when you hold no verified facts (the tool
   exits 2 with none of `--fact`, `--facts-file`, `--no-facts`); pass
   facts instead when you have them. Add `--grep-tool` only when this
   session has the Grep tool.

1. **An exemplar you imitate once is a slice, not a whole read.**
   Grep for the declaration first, then `Read` with `offset` /
   `limit`. Learning a sibling's *shape* — its trait seam, its
   constructor, a test helper — holds none of the four whole-read
   licenses (`docs/conventions/context-economy-reading.md` →
   "Four sufficient conditions").
   An early whole read is replayed on every later turn: five read in
   the first ~20 turns of a 201-turn session cost about 8M
   token-turns ([`history.md`](history.md) → "Exemplar whole reads").

1. **Ask a live scheduler before reading the Planning
   document.** `ListAgents` is the liveness check. The document getter
   returns the whole, growing body with no slice accessor, and a stale
   line reads exactly like a current one; a scheduler session answers
   with the current ruling. Read the document only when none is live,
   the scheduler approved the read, or the task's subject is the
   document itself (it needs the text, not a ruling, so it reads
   without asking). **Every read of the document goes through
   `planning_doc.py`** (`--headings` then `--section <re>`, or
   `--out <file>` to spill the body and print only its heading map),
   never `get_document`.

The convention owns the rules this phase slips on most — the four
whole-read licenses, declaration-only section maps, `run_quiet.py` by
shape (dry runs included), never polling a backgrounded log,
`make tools-tests` whole, `wait_for_checks.py` for CI, and never
re-reading what you authored. A refused search leaves its question
unanswered, never zero hits (`docs/conventions/shell-commands.md` →
"A refused or blocked call").
The reminders neither states:

- **Test one tools module with the wrapper**:
  `make tools-test T=test_<tool>` (`K=<name>` narrows). It resolves the
  tree and the `-s` / `-t` pair, which a hand-typed
  `python3 -m unittest <path>` gets wrong. `make tools-tests` whole
  stays the checkpoint run.

- **Lint the changed set** with one bare command; the full form runs
  at the gate only:

  ```sh
  python3 .claude/tools/run_quiet.py -- \
    python3 .claude/tools/lint_paths.py --changed
  ```

  Append `-- <hook-id>` to narrow it to one hook. Scope the **file
  list**, never the crate set — a crate-scoped
  `cargo clippy` reports false dead-code errors; verify in the form
  CI runs. A broken hook environment is skipped and reported
  `UNVERIFIABLE locally`, not a dead run, so never sweep hook by hook.
  The SDK's type-check is the `tsc-sdk` hook; the `tsc` hook covers
  only the frontend.

  **Every commit checkpoint spell-checks its staged files**:
  `commit_push.py` refuses naming every unknown word at once, so fix
  the list and re-run it. To check before a checkpoint, when the edit
  adds comments, doc comments or markdown, run the pre-flight over the
  branch's changed set:

  ```sh
  python3 .claude/tools/run_quiet.py -- \
    python3 .claude/tools/lint_paths.py --prose
  ```

  The US-spelling and coinage rules are `review-pr` step 4's, and the
  cheapest fix is to avoid coining a word at all (no new `un-` / `-ed`
  forms).

- **Rewrap a whole paragraph in one `Edit`.** An edit that lengthens
  or shortens a line in a wrapped paragraph rewraps it from the edit
  point to the paragraph's end, with `old_string` and `new_string`
  each running from a line start to a line end. Neither markdownlint nor
  mdformat rewraps, so a one-line fix pushes the overflow down a line
  and costs a lint run per line; and an `old_string` that ends mid-line
  glues that line's tail onto the replacement. Straight after the
  edit, and on any MD013 (or yamllint line-length) failure, run
  `python3 .claude/tools/rewrap.py <path> --line N` on the edited
  line, which re-flows its whole paragraph or comment block in one
  call, never a hand fix of the single line; add `--changed-only`
  when the paragraph is wrapped narrower than the cap, so only the
  over-cap line onward re-flows
  (`docs/conventions/docs-and-style.md` → "Line length").

- **Don't re-derive a diff.** Read a diff `review_diff.py` captured
  from that file; reach for `git diff` only for a change you have not
  read (a rebase, a hook autofix, a sibling session), and take
  `--stat` first when the question is which files moved. A sibling
  branch's change to one file is read **once**, sliced through
  `show_at_ref.py` or `review_diff.py --only`. **A
  generated artifact gets `--stat` and nothing more** — the families
  `review_diff.py`'s `DIFF_EXCLUDES` names (lock files,
  `sdk/*/src/generated`, the IDL, `sdk/conformance`, the Grafana SQL
  mirror); their content is the generator's, owned by its gate where
  it has one (`docs/conventions/context-economy-commands.md` →
  "on a generated artifact").

- **Probe in-flight overlap before building on a shared surface.**
  When the work reaches past the issue's own surface — the SDK, a
  generated artifact, a shared type — commit the first edit there as
  a checkpoint (`commit-changes`, so it carries the skip trailer),
  then run the probe (it reads committed changes only) and read
  `overlapping_prs`:

  ```sh
  python3 .claude/tools/review_diff.py --base main \
    --out <scratch>/overlap.txt --overlap
  ```

  When an open PR already shapes the same surface, build on its shape
  and tell the live scheduler, rather than learning it at `review-pr`
  step 5 ([`history.md`](history.md) → "Late overlap").

- **Size a file at another ref without printing it.**
  `git show <ref>:<path>` prints the whole blob — `--stat` and
  `--no-patch` suppress a diff, never a blob. Take `wc -c` on the
  worktree file, or `show_at_ref.py <ref> <path> --count` for the base
  (the skill-size cap's question,
  `docs/conventions/context-economy.md` → "Resident size has a hard
  cap").

- **Cap a build or test log's error grep at the first few matches.**
  A compiler log is a cascade — one root cause, dozens of identical
  blocks — so take
  `run_quiet.py inspect <log> --grep '<re>' --max 3`, then slice one
  region; never a shell `grep`, least of all `-A` / `-B`
  (`docs/conventions/context-economy-commands.md` → "A compiler or
  test log is a cascade").

- **Write the issue body on the zero-echo path.** The bootstrap read
  it without an echo; keep it that way. A body **append** (a progress
  or deferral note) goes through
  `python3 .claude/tools/linear_issue.py append --id <ENG-###> --file <path>`,
  never `save_issue`, which echoes the whole body again, larger
  each time it grows. Only an **anchored** edit stays on the MCP
  `patch`, where the abort is worth the echo — checklist ticks
  excepted, via `linear_issue.py tick`.

- **A commit checkpoint is one call**, `commit-changes`'s
  `python3 .claude/tools/commit_push.py --message <file> <path> ...`:
  it shapes the skip trailer, runs the fixers over the wholly staged
  files, commits signed or unsigned, pushes and counts. Never run the
  `commit_message.py` → `git commit` → `git push` chain by hand; those
  are three turns, and each one replays the prefix.

- **A false compile error on code you just wrote is the cargo pool
  first.** When `RUSTC_WORKSPACE_WRAPPER` does not name this
  worktree's own wrapper, rebuild under the right key, never a clean:
  `cargo clean -p` wipes that crate for every checkout on the lane
  (`docs/conventions/fleet-and-cargo-pool.md` → "A false error on
  code you just wrote").

- **`replace_all` is safe only when search and replacement are
  disjoint.** A replacement that contains the search string rewrites
  sites already renamed (`MAX_ATTEMPTS` → `REALIZED_FILL_MAX_ATTEMPTS`
  mangles an existing import), and surfaces as an error naming the
  *correct* symbol.

- **A Makefile edit is verified by `make -n` on every target that
  expands the changed variable or recipe, re-run after each edit.**
  Lint (the Makefile linter included), the suites and CI all pass a
  lazily expanded `=` variable that fails to parse (before GNU make
  4.3, macOS's 3.81 included, a bare `#` inside `$(shell …)` starts a
  comment); only the recipes that expand it fail
  ([`history.md`](history.md) → "Makefile dry-run").

- **Run a rename or retirement sweep as one census, then one context
  pass per tree.** Take
  `python3 .claude/tools/search_source.py '<term>' --all-text --files-only`
  once, then one `--all-text --context 2 --dir <tree>` pass per tree
  the census reported, as a repo-root path (`.claude/tools`,
  `.claude/skills`, `docs`), and batch the `Edit` calls per file. A
  re-census or a per-file context grep buys the same lines again
  ([`history.md`](history.md) → "Retirement sweep").

- **Map a session verb's marker sharers and re-entry paths before
  editing it** in `.claude/shell/init.zsh`: every verb writing the
  same substrate marker key, and every path that re-enters its
  sessions (`issue <n>`, `fleet`, `session_dispatch.py`'s grammar).
  Its tests are `.claude/scripts/test_ds_substrate.py`, outside the
  `.claude/tools/tests` tree a scoped search reaches
  (`docs/conventions/session-helpers.md` → "Substrate
  stickiness"; [`history.md`](history.md) → "Verb edits").

## Steps

1. **Surface the task when no other context was given.**

   - **Read the spec from the manifest's `spec_path` — once, whole,
     to plan.** The bootstrap wrote it there with zero echo; after
     that, Grep its `^#` headings and slice-read a section, never the
     whole file again. Use `get_issue` only if the `spec` step
     failed. Do pull the comments — acceptance criteria sometimes
     live in an anchored one — zero-echo, beside the spec, never
     through `list_comments`:
     `linear_issue.py comments --out <scratch>/comments.md ENG-<n>`.
     It prints `N comment(s), B bytes`; read the file only when N > 0.
     `review-pr` reuses it.

   - **An ambiguous tag gets an `AskUserQuestion`, never a
     speculative fetch of candidates.**

   - **Treat the issue's `file:line` citations — and its "already
     landed" claims — as a snapshot of its discovery commit.** Verify
     each against `HEAD`; the stable key is the `**Fingerprint**`
     slug, never a line number. A sibling's "is it Done?" is
     `linear_issue.py state ENG-<a> ENG-<b>`, one line each, never
     its body.

   - **A re-scope that changes the subject gets its own issue — ask
     first.** When the body carries a re-scope section that changes
     what the issue is about, not just its size, stop before mapping
     anything. The tell: the current title would no longer describe
     the work, and an added deliverable that is a different feature
     counts. Consult the live scheduler first, then ask via
     `AskUserQuestion`: file the new scope as its own issue, or widen
     this one. The branch, PR and title all inherit this issue's
     identity, so a subject change found later costs a split, a
     retitle and a force-push.

   - **Check the declared parts against the planned size** (4–5 parts, the
     `breakdown.pr_target_lines` above; `docs/conventions/context-economy.md`
     → "The line band"). An overage is said, not asked: message the live
     curator (the scheduler copied) and go on, and a **test-heavy or
     prose-deletion** one needs no message, since a split would ship inert
     code. **Never a second PR on this issue** later
     (`commits-and-prs.md` → "Every PR is linked to its own task").

     **Size honestly, and from the parts.** Estimate new Rust at
     formatted size, about 1.4× a hand count. For an enum-dispatched
     surface (the TUI `Action` enum), add a per-variant cost: count
     the `match self` tables once, and every new variant touches each
     of them plus the all-variants fixture. When the issue states an
     estimate, sum its parts list and flag a mismatch now. Then
     re-ask the split question at the **first commit checkpoint**,
     while a split is still cheap: this PR finishes its
     self-contained half, and the remainder goes to the curator as
     pullable units, never a second PR here.

   Present the description and checklist as the plan of work, then
   **grade the plan against each requirement**: beside every checkbox
   and requirement-phrased scope bullet, name the planned change that
   serves it, and name any the plan does not yet cover with how it
   will be met. It is `review-pr` step 3's grading run before the code
   exists, when a dropped part costs nothing. The user's own
   instructions win.

   **Then start implementing in the same turn — the bootstrap is not
   a checkpoint.** The dispatch was the authorization to build, so a
   plan stated and then left waiting for "proceed" costs the operator
   one guaranteed turn per launch. State the plan as a report in
   passing, never as a question. The only legitimate stops are a
   genuine decision point (consult the live scheduler first,
   then `AskUserQuestion`) or a blocked precondition.

1. **Claim the migration number now if the task adds one** under
   `db-schema/migrations/`:

   ```sh
   python3 .claude/tools/migration_collisions.py --others-from-gh
   ```

   At branch time the file doesn't exist, so the tool reports
   `status: "nothing_claimed"` and `clear: true` — a vacuous
   all-clear. **Read `next_free_number`** (one past the highest in the
   tree or any open PR, never a hole) and take it; re-run once the
   file is written so the compare actually runs. This is a branch-time
   step because the in-tree ascend guard first fires at rebase, and an
   applied migration is immutable — renumbering the wrong side against
   the shared dev database wedges it.

1. **Hand off to `/review-pr` when the work is ready.** Once the
   task is complete and every open question is resolved, compute the
   signals from a real diff. The tool diffs from the merge base, so a
   stale base cannot leak main's commits into `files`; no rebase is
   needed first:

   ```sh
   python3 .claude/tools/review_diff.py --base main \
     --out <scratch>/review-diff.txt
   ```

   Read `files` and per-file `changes`. A non-zero exit with
   `base_drift.disjoint: false` still leaves `files` correct; the
   rebase it asks for is `review-pr` step 2's, so go on anyway.

   **An in-band Todo task enters `/review-pr` unasked** at the regular tier
   (`docs/conventions/commits-and-prs.md` → "The PR workflow and skill
   handoffs"): the bootstrap's `linear_state` step moved the issue from
   `[Todo]`, the diff is over the reduced-tier threshold below, and no design
   question is open. That ratification is the pre-approval, so say one line ("in
   band, entering `/review-pr`") and route straight in, however long the
   implement phase ran: no skill suggests a fresh session for review
   ([`history.md`](history.md) → "Review on a long prefix"). Auto mode can deny
   the in-band unasked enqueue; review-pr then asks once and retries once. The
   operator's switch to accept-edits mode cleared one such denial; no allow-rule
   is verified to.

   Otherwise ask via `AskUserQuestion` whether to run `/review-pr`
   now. **This question is `review-pr`'s entry gate** — a yes is the
   invocation, which pre-approves the regular fan-out, and the
   reduced-tier option is its abridged-tier opt-down (see its "The
   entry gate" section):

   - **"Yes — full adversarial suite"** — first, recommended.
   - **"Yes — reduced tier"** — *only* under `review-pr`'s small-diff
     threshold (≤ 5 files, ≤ 60 changed lines, no program / SDK /
     migration / generation-input path, single crate), naming the
     actual signals in the option.
   - **"Not yet"** — stop and leave the PR as it is.

   On a yes, route straight into `/review-pr` with the tier.
   **Write no "delivered" narrative onto the Linear issue here** — the
   adversarial pass has not run and may invalidate it; the disposition
   is `review-pr`'s to record. Don't surface `/pr-title-description`
   as its own step: `review-pr` calls it.
