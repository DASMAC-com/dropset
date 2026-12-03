---
name: review-pr
description: Adversarial pre-review — mark the Linear issue In Progress on invocation, verify its checklist is fully addressed, lint, catalogue issues, fix what's mechanical, ready the PR, wait for GitHub CI to pass, print the review summary, then at the merge-queue handoff re-check the PR still merges cleanly before moving the issue In Review and enqueuing the PR (unasked for an in-band Todo task, else offered), then watch the queue itself through to merged or dequeued and, on a merge, hand straight to post-merge for the close.
user-invocable: true
---

<!-- cspell:word unstarted -->

<!-- cspell:word pathspec -->

<!-- cspell:word retarget -->

<!-- cspell:word sortedness -->

# `review-pr`

**Deferred tools, loaded in one `ToolSearch` `select:` at entry:**
`SendMessage`, `mcp__linear__get_issue`,
`mcp__github__update_pull_request`, `mcp__github__pull_request_read`.

Review adversarially before the human does: lint, audit the diff,
catalogue every issue, fix what is mechanical, mark the PR ready only
when clean, wait for green CI, print the summary. Run it once the work
is committed and pushed. The Linear issue goes **In Progress** on
invocation (even from In Review) and **In Review** only at the
merge-queue handoff.

**Transport.** GitHub goes through the MCP (`owner: "DASMAC-com"`,
`repo: "dropset"`) bar the `gh` exceptions in
`docs/conventions/github-mcp.md`: the merge-queue enqueue and dequeue
probe, and the repeated `gh pr checks` / field-selected `gh pr view`
reads.

<!-- render:begin task-scratch -->

**Task scratch is `.claude/scratch/` in this worktree** — every
`<scratchpad>` path below means that directory. It is per-worktree,
git-ignored and durable across an overnight resume, which
`/private/tmp` and the harness scratchpad are not: a resumed session
finds its spec, facts, briefs, verdicts and body files where it left
them, rather than re-authoring each one. Never write a task artifact
to a shared temp root or the harness scratchpad. The directory goes
with the worktree when the upkeep prune removes it, so nothing there
outlives the issue.

<!-- render:end task-scratch -->

## The entry gate: one opt-down question

Step 0, and the only interactive gate before the merge-queue handoff.
**Invoking this skill pre-approves the regular sub-agent fan-out**, the
same way invoking `audit-scope` authorizes its own
(`docs/conventions/decision-classification.md`). No spawn question is
asked, here or later. The one `AskUserQuestion` exists only so the
operator can opt **down** to an abridged tier (`history.md` → "Fan-out
without a yes"); reached through `init-pr`'s handoff, that question is
this gate.

Scope the tier from `review_diff.py`'s verdict, not vibes: files
changed, total lines, whether it touches program code, the SDK surface,
migrations or generation inputs, and whether it spans crates.

- **The default is the regular tier**: the full adversarial suite,
  offered first and labeled recommended, never inline, never silently
  reduced. An unanswered gate proceeds at the regular tier; it does not
  wait.
- **Offer the abridged tier only when the verdict's
  `abridged_eligible` is true**: ≤ 5 files, ≤ 60 changed lines
  (lock files included), none of those four surfaces, one crate; the
  threshold lives in `review_tier.py`. It is a starting calibration
  (drawn from a four-line single-file fix whose full suite the operator
  had to talk down), so state the signals in the question. When false
  there is nothing to offer, so ask nothing and proceed.
- The abridged tier still runs at least one independent sub-agent;
  zero-agent inline is a stop condition (step 5), not a tier.
- Tier scoping changes how many lenses run on a trivially small diff.
  It never trims the cross-check's depth or turn cap on an ordinary one
  — a proposal to trim that cap was rejected (a canceled record the
  fingerprint probe finds).

## Steps

1. **Locate the PR.**

   ```sh
   gh pr view --json number,title,state,isDraft,baseRefName
   ```

   No PR (`gh` exits non-zero, "no pull requests found") → stop and
   tell the user to run `/init-pr`. **`baseRefName` is `<base>`** in
   every base-relative step below (`origin/<base>`): `main` normally,
   another PR's branch when stacked.

   **If `<base>` is not `main`, check whether it already merged —
   before anything expensive:**

   ```sh
   gh pr view <baseRefName> --json number,state,mergedAt
   ```

   On `MERGED` (almost certainly squashed, so it no longer shares this
   branch's ancestry), retarget — now, or whenever it merges
   mid-review: `mcp__github__update_pull_request` with `base: "main"`,
   `git rebase --onto origin/main <old-base>`, and `main` as `<base>`
   from then on, never a per-command patch. Step 2's rebase and step 5's
   `base_fresh` gate both miss this: they compare against a fresh
   `origin/<base>`, and it is the base itself that is stale. (A review
   that missed it went green and turned `CONFLICTING` only at step 16,
   costing ≈25 min of rebase and full re-runs; `history.md` → "Merged
   stacked base".)

1. **Clean tree, then rebase onto the PR's base.** If `git status`
   shows uncommitted changes, stop and tell the user to commit (or
   `/commit-changes`). Then one call, **before** the rebase, captures
   the merge-base, fetches and triages what the base gained:

   ```sh
   python3 .claude/tools/rebase_overlap.py --base <base>
   ```

   **Probe signing first if the session has idled since its last signed
   commit** — here, and at every later re-rebase (steps 5, 6 and 11)
   after a fan-out, CI wait or pause: a rebase re-signs every commit it
   replays, so a locked signer leaves the worktree mid-rebase
   (`history.md` → "Signer locked mid-rebase"). Exit 2 is git failing,
   not the signer — report its line:

   ```sh
   python3 .claude/tools/signing_probe.py
   ```

   Then rebase — on `signed`:

   ```sh
   git rebase origin/<base>
   ```

   **On `LOCKED`, never stop: rebase unsigned and carry on**
   (`docs/conventions/commits-and-prs.md` → "Signing defers to the merge
   gate"). The whole flow — lint, fixes, CI — runs on unsigned commits,
   and step 20 signs the branch once:

   ```sh
   git rebase --no-gpg-sign origin/<base>
   ```

   Every "commit signed" below means the same one call,
   `commit_push.py --message <file> <path> ...` (`commit-changes`): the
   skip trailer always, `-S` while the signer answers and
   `--no-gpg-sign` once it does not, then the push. A rebase signs the
   same way, by its own flag.
   **State the unsigned count at every gate** — this step, the step-12
   push, the CI wait, the handoff — in one line, so the exposure stays
   visible:

   ```sh
   python3 .claude/tools/resign_branch.py count --base <base>
   ```

   - **On conflict, resolve it here — the operator is never asked to
     rebase** (`docs/conventions/commits-and-prs.md`). **Mechanical**
     (generated families, lock files, formatting, union-merge files,
     the sorted dictionary): resolve by the rules below, silently.
     **Semantic** (both sides changed the same logic): resolve toward
     both intents, read from the merged sibling's commit message and
     issue body; step 5's lenses re-run over the resolution hunks, and
     the summary reports it. **Irreconcilable** (both intents cannot
     hold): `SendMessage` the live `curate` session both intents and a
     proposed resolution, and proceed on its reply; with none live, or
     no reply within a turn, append the question to the issue and park
     In Progress. Every resolution is audited, a sorted list's above
     all — an adjacent insertion lints clean after silently losing one
     side (`history.md` → "Merge-completeness evidence"):

     ```sh
     python3 .claude/tools/merge_completeness.py --path <file>
     ```

     List the conflicted files with
     `git diff --name-only --diff-filter=U`, then size each one's hunks
     before reading any:

     ```sh
     python3 .claude/tools/merge_completeness.py --path <file> --inspect
     ```

     A hunk with an **empty side** is the delete/modify shape — one
     side deleted a region the other edited inside — and the tool
     prints the surviving side's own diff for the file in its place
     (the base's, when this branch did the deleting): carry those few
     lines forward and never read the conflicted block (once 146 lines,
     for a 2-line change). Inspect the other hunks with `Read`
     `offset` / `limit` (`history.md` → "Conflict inspection").

     **Format every resolution before `git rebase --continue`.**
     No commit here runs the formatters (no git `pre-commit` hook is
     installed), so an unformatted resolution reaches CI and turns
     `Lint` red — a fix commit and a whole CI cycle. Run the hooks over
     just the resolved files until green, re-stage whatever they
     rewrote, then continue; a checker red is a stop, not a re-stage:

     ```sh
     python3 .claude/tools/run_quiet.py -- \
       python3 .claude/tools/lint_paths.py --files <resolved files>
     ```

     ```sh
     git add <resolved files>
     ```

   - **The committed WASM binary is never hand-resolved**
     (`sdk/ts/src/wasm/dropset_interface_bg.wasm`; the triage's
     `artifact_gates` reason names it). Its only correct content is a
     rebuild, so it lives in its own `Rebuild WASM bindings` commit
     (step 9's tool). On a base move drop each such commit in place,
     rebase, and let step 9 rebuild — never skipped after a drop, never
     a `reset --soft` (`history.md` → "WASM binary overlap"):

     ```sh
     git rebase --onto <wasm-commit>~1 <wasm-commit>
     ```

     Abort a rebase the conflict already stopped first. A binary inside
     a source commit: rebase, take either side, step 9 rebuilds.

   - **A clean rebase that integrated base commits** can still hide a
     *semantic* conflict (the base renamed something this branch
     calls): flag it for steps 5 and 11. History was rewritten, so step
     12 force-pushes with `--force-with-lease`. A fix the rebase forces
     (a broken helper) is committed first, and the push is a later call
     made only once that commit returns success.

   **Act on the triage's `rerun` block**: each of `lint`, `program`,
   `frontend_install`, `artifact_gates`, `skill_size` and
   `may_enqueue_unverified` is a `run` boolean with its `reason` (the rules and
   their incidents: the tool's docstring; `history.md` → "Hand-rolled rebase
   triage"). The rebase and every freshness gate always run; only re-runs vary.
   `lint: false` means assert — note "base moved to `<sha>`; overlap empty;
   results from `<sha>` still stand"; `lint: true` re-runs `review_diff.py` too.
   A `warning` field means the triage ran after a rebase that was **not triaged
   first** — re-run with the `--from` it names; after one already triaged here,
   it is noise. `program` → `python3 .claude/tools/run_quiet.py -- make program`
   before any suite; `frontend_install` →
   `python3 .claude/tools/run_quiet.py -- pnpm --dir frontend install` before
   any typecheck or lint, with `pnpm` replaced by
   `npx --yes pnpm@<frontend/package.json packageManager pin>` when the binary
   is off PATH. `skill_size` → step 20's capped-file re-check before the
   enqueue. `runs_artifact_gates` stays for step 9's rebase re-run question
   (step 11 reads `review_diff.py`'s `targets` instead); `--full` adds the file
   lists. A **hot surface** (overlap with several open PRs, per
   `review_diff.py --overlap`) predicts repeated rebases — advisory, for a
   narrower *next* PR (`history.md` → "Hot-surface tails").

   **Key a skip to content, not a SHA** (an amend or no-overlap rebase
   moves the SHA, not the bytes): record after a green lint, check before
   any re-run:

   ```sh
   python3 .claude/tools/tree_fingerprint.py record --check lint
   ```

   ```sh
   python3 .claude/tools/tree_fingerprint.py check --check lint
   ```

   `fresh` (exit 0) → assert and skip; `stale` → re-run; `missing` →
   run and record. It serves any check that is a function of tree
   content alone (`tools-tests`, the artifact gates), never CI or the
   queue.

1. **Check the Linear task, mark it In Progress, and tick what's
   done.** Autonomous runs ship partial checklists; confirm the diff
   delivers all of it before reviewing anything else.

   - **Resolve the tag** from the PR title scope (`type(ENG-###): …`),
     falling back to the branch name (the two share one number). If
     neither yields one, skip this step and say so in the report.

   - **Hold the body once per session**: the one `init-pr` already
     has, and its `comments.md` spill, else one `get_issue` plus
     `linear_issue.py comments --out <path> ENG-<n>` (`history.md` →
     "Cross-skill echo budget").

   - **Grade every requirement** — checkboxes (an `[x]` is a claim to
     verify) and requirement-phrased scope bullets — from
     `git diff origin/<base>..HEAD` and the commits, as **addressed**,
     **partial** or **missing**. **A part the PR does not satisfy is
     addressed only when filed or dropped**: filed through
     `/linear-task`, named by number in the summary, its box ticked
     and `deferred to ENG-###` appended; or put to the live `curate`
     session with its reason and dropped on its ruling, the summary
     and the issue body both saying what went and why. A PR-body or
     summary note alone is a **blocking finding**; a silent omission
     is missing.

   - **One write**: the addressed ticks and the move to In Progress,
     zero-echo, one `--box` per box (any unique part of its text, with
     backticks and emphasis dropped, since the match ignores them; a
     duplicate box is named once per tick; text the shell guard
     refuses inline goes one per line in a `--box-file`):

     ```sh
     python3 .claude/tools/linear_issue.py tick --id <ENG-###> \
       --box "<box text>" --box "<box text>"
     ```

     It reclaims In Review, never regresses Done / Canceled, writes
     nothing when there is nothing to do, matches tag-bearing boxes,
     and retries a failed write once from a fresh read before stopping
     — its one line says which. A refusal (an unknown or ambiguous box)
     writes nothing: quote more of the box and re-run. Never invent a
     box for a non-checkbox requirement.

   - **Ticks that must wait for the fan-out ride step 20's In Review
     write** (`tick --state "In Review"`) — never a write of their own
     (`history.md` → "Deferred-tick echoes").

   - **A body addition that ticks nothing** — a `deferred to ENG-###`
     or dropped-and-why record, a remaining-scope line — goes through
     `linear_issue.py append --id <ENG-###> --file <path>`, never
     `save_issue` (`CLAUDE.md` → "Partial edits").

   - Catalogue every **partial** or **missing** requirement as
     **blocking** (step 7), quoting the checklist text and the deciding
     `file:line` or absence.

   - **"This will not fit in one PR" is not a second PR** on the same
     issue: finish this one self-contained and message the live
     scheduler the remainder as pullable units; it files them, and
     each number it returns is recorded as above
     (`docs/conventions/commits-and-prs.md`).

1. **Run lint — every lint point is one call** running the abridged
   lint and tests for HEAD, local-only until step 17's trigger
   (`docs/ci.md` → "8. Local-first remote runs"):

   ```sh
   python3 .claude/tools/verify_head.py
   ```

   Run it with `run_in_background: true` (it can outlast a foreground
   call). Its one line gives each check's settling side and log; act
   on it only when its `sha` is HEAD's.
   `ci=not-consulted(skipped-by-trailer)` is the expected reading, not
   a fault. To narrow one hook, call
   `lint_paths.py --changed -- <hook-id>`, or `--files <paths> --`,
   backgrounded too when a cargo-backed hook runs; a
   local full sweep in between is a mistake unless a hook is
   repo-global (`history.md` → "Full-sweep loops").
   **Never edit the tree while a backgrounded lint or cargo run is in
   flight**: start a full sweep only after the last fix commit lands,
   and check in between with `lint_paths.py --changed`. A sweep over a
   half-edited tree fails on edits still in flight and is run again
   (`history.md` → "Sweep over a half-edited tree").

   **The tool absorbs the by-design failures**: when a hook rewrites
   files (`mdformat`, `ruff format`, `biome`, the dictionary sorter) it
   re-runs once and reports only the second result; when `biome` /
   `tsc` / `tsc-sdk` lack `node_modules` it installs them, and if that
   fails, or `pnpm` is off PATH, skips them; when a hook's pre-commit
   environment will not install, it skips that repo's hooks and re-runs.
   Each skip prints `UNVERIFIABLE locally` with its reason — never gate
   on such a hook; CI runs it. SDK type-checking is the `tsc-sdk` hook,
   never the frontend `tsc`. A rewrite that then passed is still
   uncommitted, and the quiet runner hides the notice on a pass, so
   check `git status --short` after every lint run and commit any
   rewrite signed.

   **Spelling pre-flight before the first full run** whenever the diff
   adds any comment, doc comment or markdown. The trigger is the SHAPE
   of what the diff adds, not the file extension, so a doc-heavy `.rs`
   change counts:

   ```sh
   python3 .claude/tools/run_quiet.py -- \
     python3 .claude/tools/lint_paths.py --prose
   ```

   Take the whole unknown-word list in one pass (`history.md` →
   "Serial spelling rounds"): write the US form of a variant, reword a
   coined word once to plain English, and place a real term per
   `CLAUDE.md` → "Docs and skills prose".

   **A formatter invalidates every line you hold for that file**:
   order edits before it runs, then one bounded read
   (`docs/conventions/context-economy.md` → "The levers"; `history.md`
   → "Formatter re-read loop"); see what it changed in the step-5
   captured diff, never a `git diff` of the file.

   **The `Lint` workflow also runs `make tools-tests` and
   `make decks-build`** — not hooks, so step 18's reproduce-the-hook
   advice does not apply. When the diff touches what a `.claude/tools/`
   checker validates (`.claude/tools/**`, `market-data/grafana/**`),
   run `make tools-tests` (quiet by itself), whole,
   before pushing — it runs every tree even past a failing one, and
   make's `-k` epilogue names each failed `tools-tests-<tree>`; CI
   runs on Linux, so a macOS-only test needs a `unittest.skipUnless`
   guard (`history.md` → "Lint workflow beyond
   the hooks").

   **Reading lint output and config**: filter a captured log with
   `python3 .claude/tools/run_quiet.py inspect <log> --grep 'Failed|error\['`,
   never a whole `Read`, a shell `tail` or a `grep -A`. The `Failed`
   lines are one per hook, so the default ceiling suffices there; a
   compiler or test log is a cascade, so its error grep takes
   `--max 3`. Grep
   `cfg/pre-commit-lint.yml` and the workflow as indexes, never read
   whole (`history.md` → "Log filtering", "Config-index reads"). Never
   hand-verify what the gate owns — an `awk` width check counts bytes.

   **Verify at checkpoints, matched to the edit.** An unchanged tree
   since the last lint → assert, don't re-run. A copy- or comment-only
   change needs lint, not a build or typecheck. `tsc --noEmit` is
   whole-project, so its lever is frequency: once, after the TypeScript
   edits are done (`history.md` → "Inner-loop checks").

   **A failure the tool reports is a real violation** → fix everything
   mechanical (formatting, imports, whitespace, spelling), stage by
   explicit path, commit signed, and confirm with the
   scoped run. Whatever still fails is **blocking** (step 7); don't
   mark the PR ready.

1. **Adversarial diff review.** Write the diff to **one file in
   `.claude/scratch/`** and hand every agent that path, never inlined
   copies (`CLAUDE.md` → "Context economy"); `/tmp` is shared across
   sessions, so a sibling's stale `review-diff.txt` can sit at the same
   path (`history.md` → "Diff hygiene"), and it does not survive an
   overnight resume. Every review artifact (diff, facts, briefs, lens
   material, verdicts) goes in that per-worktree directory, never a
   temp root or the harness scratchpad. `review_diff.py` and
   `lens_preamble.py` write there when `--out` is omitted (in a
   worktree only; a base checkout must pass it) and refuse one directly
   under a shared root (`scratch_path.py`). One
   `review_diff.py` call does the fetch, range checks and excluded
   diff, and returns one verdict that also **proposes the tier, its
   lenses and the lens gates**:

   - **Ref `origin/<base>...HEAD`, from the merge base** — the tool
     fetches the base itself; three dots keep a base that moves later
     out of the diff.
   - **Generated families excluded** (`DIFF_EXCLUDES`;
     `--print-grep-excludes` lists them); step 9 regenerates and
     gate-checks them. `files` stays **unfiltered**, which is how step
     9 sees it must run, and `generated_share` reports their share. A
     generated family **not yet listed** is added to `DIFF_EXCLUDES` in
     this PR; until then, name its paths in the material so completeness
     and the cross-check skim past them (`history.md` → "Generated
     output dominating the diff").

   **Finish your own edits before capturing the diff.** Composing the
   briefs is when you notice your own stale prose: one read-through for
   self-inflicted staleness, fixed in one pass, then capture. A lens
   handed a stale diff fails **silently**; the spawn check below
   refuses a diff whose header fingerprint no longer matches the
   branch.

   ```sh
   python3 .claude/tools/review_diff.py --base <base> \
     --out <scratchpad>/review-diff.txt
   ```

   The verdict's shape is in the tool's docstring. The fields this step
   reads:

   | field                             | use                                                                            |
   | --------------------------------- | ------------------------------------------------------------------------------ |
   | `ready`, `blockers`, `base_drift` | the gate: nothing is spawned until `ready`                                     |
   | `tier`                            | the proposed tier and its one-line reason                                      |
   | `lenses`                          | each lens, `why` (`tier` or `gate:<name>`), `required`, `ask_to_skip`          |
   | `gates`                           | `security`, `freshness`, `new_tree`, `prose_heavy`, each with its trigger path |
   | `test_shape`                      | test hunks and lines, inline `#[cfg(test)]` included                           |
   | `generated_share`, `subdivide`    | excluded share; `--only` groups for an oversized diff                          |
   | `abridged_eligible`               | the entry gate's opt-down offer (above)                                        |
   | `integrity`                       | gate-integrity hits (below)                                                    |
   | `commits`, `files`, `code_crates` | sizing, inline in the material                                                 |

   **`ready` is the gate.** It is exactly `not blockers`, and the tool
   exits non-zero when false: a stale base **whose delta interacts with
   the branch**, a **failed fetch** (`--no-fetch` accepts the local ref
   deliberately), nothing changed, or every changed path an excluded
   family. On a stale verdict the tool prints only the gate fields —
   the inventory would list the base's own commits — so rebase onto
   `origin/<base>`, triage as in step 2 (signing probe first), and
   re-run. **A disjoint drift (`ready: true`, `base_fresh: false`)
   needs no rebase**: note "base moved; drift disjoint" and carry on
   (`history.md` → "Phantom deletion").

   The tool **owns** its path lists — the generated-family excludes,
   the mirror of `test.yml`'s `code` filter, the generation inputs, and
   (in `review_tier.py`) the security, freshness, meta and infra
   surfaces. Change them there, never in prose. `--out` defaults to
   `review-diff.txt` in the worktree's `.claude/scratch/` and is
   refused only when it sits directly in a shared temp root; every
   run but `--gate-only` and `--spawn-check` rewrites it, owner-only.

   **Echo the tier, or override it with a stated reason.** The tier is
   a proposal from paths and shapes: `trivial`, `reduced-infra`,
   `reduced-move`, `reduced-reformat`, `reduced-rewiring`,
   `reduced-test-only`, `small-single-crate`, `meta` or `full`
   (`history.md` → "Trivial-diff spend", "Reduced-fan-out band", "Small
   single-crate escalations"). Override **upward** freely — when in
   doubt, fan out; the scale-downs are for the clearly narrow, not the
   merely-small-but-subtle. An override names the field it disagrees
   with, and the summary names the tier, any override with its reason,
   and every lens a gate added. On `reduced-move`, hand `move-fidelity`
   the Grep-tool straggler hit-list and add one small new-logic lens
   only for genuinely new additions (`history.md` → "Straggler grep
   into build output"). A meta-tier Python helper with real logic is
   still reviewed under correctness / completeness; the security gate
   adds security back for a `.claude/hooks/**` guard, and the session
   adds it (an upward override) for a helper that reads untrusted
   input. `reduced-rewiring` is judged on the change's shape, not its
   crate count: one value mirrored across crates and languages still
   takes it, and the verdict's `mirrored_literal` says when every copy
   swaps the same single value. **A reduced tier
   is sufficient BECAUSE of the excerpt rule, not instead of it**
   (`history.md` → "Reduced tiers that held").

   **Gates only add.** `lenses` already holds every fired gate's lens:
   `security` on the trust surface (an off-tier security lens is
   justified, not a trim target; `history.md` → "Security lens on
   tooling", "Off-tier security lenses"); `doc-freshness` and
   `ci-skip-list` on the freshness surface, a new top-level tree or an
   added build manifest (`history.md` → "Freshness lens yield");
   `comment-accuracy` on
   `prose_heavy`, handed the diff's added comments and the items they
   document — a **quality** gate, never a token lever (`history.md` →
   "The prose-heavy gate"). Never drop a listed lens on judgment.

   **The cross-check is in every tier's list and is required.** Only
   on the trivial tier is it `ask_to_skip`: the session may offer to
   skip it through one `AskUserQuestion` (run it, recommended, first),
   the entry gate's opt-down shape — never silently (`history.md` →
   "Cross-check at every tier").

   **Every lens and the cross-check read the one captured diff.** The
   per-lens slices are retired (`history.md` → "Slice retirement"):
   each lens's material names `diff_path` and states the region its
   question lives in, with `test_shape` telling completeness whether
   the diff moved any test at all. **Only past `subdivide`** (a measured
   threshold, in `review_tier.py`) does a lens whose question sits
   inside one tree — style, a single-crate correctness question — take
   its group's `--only` diff, with its own `--out` stem:

   ```sh
   python3 .claude/tools/review_diff.py --base main \
     --out <scratchpad>/review-diff-programs.txt --only 'programs/**'
   ```

   A cross-file or prose lens keeps the whole diff, and that exemption
   **lifts its turn cap with it**, passed as `--cap` (`history.md` →
   "Slice size"). The captured diff IS the diff — for the main loop
   too: never re-derive it with `git diff`; a per-file question takes
   `--only '<path>'` (`--paths-only` prints just where it landed) or
   `read_result.py --grep '<path>'` plus a slice-read (`history.md` →
   "Re-deriving the sliced diff").

   **The spawn is already authorized — do not ask again.** The
   invocation **is** the spawn approval (`history.md` → "The second
   spawn question"). **The one hard gate is tooling**: with no `Agent`
   tool, do not spawn, do not silently skip, and **do not substitute an
   inline pass** — stop and let the user decide (`history.md` → "Why
   the inline path was removed").

   **Compose each lens's brief with the tool, never by hand** — the
   shell rules, `lens-standing.md` and the lens's file under `lenses/`
   are assembled in its own process (`history.md` → "Preamble
   economics"). One call per lens, the cross-check included:

   ```sh
   python3 .claude/tools/lens_preamble.py \
     --out <scratchpad>/brief-<lens>.md --lens <lens> \
     --facts-file <scratchpad>/facts.md
   ```

   **Add `--no-grep-tool` when this session has no Grep tool**, so no
   lens spends its first call on it (`sub-agent-brief.md`).

   **The facts are the highest-leverage input in this step**: they
   cover **what you know isn't there** ("no test harness here", "zero
   call sites"), which a lens cannot tell from "nobody told me"
   (`history.md` → "Facts-block evidence"). Compose `facts.md` from
   what **this** run verified, one claim per line, negatives included;
   never paste a worked example. A formula states its **width**,
   **rounding direction** and whether it **saturates or wraps**; quote
   an expression **whole, guard included**, or label it a paraphrase;
   for a key or wire format hoist **both ends**. A known risk that
   spans every lens's scope is stated **once**, for each lens to
   confirm, not to re-derive. A line asserting that a guard fires
   needs a mutation or a test run behind it, or it is dropped
   (`history.md` → "Facts-block evidence").

   **The integrity hits are facts and an operator question, never a
   fix.** Each `integrity` hit (a removed or skipped test, a deleted
   assertion, a snapshot changed without its test, a placeholder, a
   suppression pragma, a gate bypass, a relaxed timeout / retry /
   tolerance / exact count, a swallowed exception) goes into `facts.md`
   for completeness and the cross-check. After the catalogue, raise
   **every** hit — grouped by kind, one question per group (`by_kind`
   counts all; past the 20 hits listed, name the count), the session's
   own read stated as context but never as a filter —
   through `AskUserQuestion` with four options: **restore**, **keep as
   justified**, **keep for another reason**, **leave open**. Record each
   answer in the catalogue. Never auto-fix one, and never dismiss one
   on the session's or a commit message's say-so.

   **The spawn gate is one call, immediately before spawning.** A
   session resume can strip a file emitted earlier, and the fan-out
   then runs with no shell rules while reading as normal (`history.md`
   → "Missing preamble"):

   ```sh
   python3 .claude/tools/review_diff.py --base <base> \
     --out <scratchpad>/review-diff.txt --spawn-check \
     --brief <scratchpad>/brief-<lens>.md --facts <scratchpad>/facts.md
   ```

   Pass every brief (`--brief` repeats). It checks `ready`, that the
   diff, each brief and the facts file exist and are non-empty, and
   that the diff's header fingerprint is the branch's and its scope the
   one asked for (a `subdivide` group's diff is checked with the same
   `--only` globs); it fails closed when the fingerprint cannot be
   computed, writes nothing, and exits non-zero naming each miss —
   re-emit and re-check. Run it **alone**, and spawn only once it has
   returned clean: batched with the spawn, a refusal arrives after the
   agents are already reading.

   **The per-lens material travels by file too**:
   `<scratchpad>/lens-<name>.md` holds handler semantics, fixture
   helpers, known negatives, measured values and the diff path, so a
   retry re-sends a path (`history.md` → "Per-lens retries"). The
   spawn prompt is three lines:

   ```txt
   Read <scratchpad>/brief-<name>.md first — it is your brief.
   Then read <scratchpad>/lens-<name>.md, the material for your lens.
   Then: <scope line, and at most three sub-questions>
   ```

   **Excerpts inline: if the main loop has read it, the excerpt goes
   in the material** — the single highest-value lever here, for every
   lens (`history.md` → "Cold-reading held context"). Never name a
   path the main loop could have quoted; pass any file → symbol map the
   implement phase produced; **carry line numbers**; name the region
   before a whole read. Each lens file's "What you are handed" section
   shapes its material, and its "never" half is what the material must
   not hand over.

   **Bound every lens**: the briefs carry the cap and report wording
   (`history.md` → "Hard-stop wording"); the material supplies a
   non-default `--cap`, **at most three sub-questions** (answer any the
   main loop can; `history.md` → "Sub-question count"), and a cap the
   ask can satisfy — hoist the extraction, or state the higher cap and
   why. **Run each lens's "checks to run"** in the main loop before
   step 7, re-shaped for existence (`history.md` → "Checks to run");
   exemplar figures are summed per-turn input (`history.md` →
   "Exemplar figures").

   **Gate a lens on its historical yield**: zero findings across ten
   or more dispatches is auto-skipped and named in the summary;
   insurance lenses (security, and any whose absence surfaces only in
   production) are exempt, and the cross-check is never yield-gated
   (`history.md` → "Yield gating"). **A resume is a report-now order**
   (`history.md` → "Resumed lenses"). **On repeated 529s, back off
   once, probe with one lens**, then relaunch or park the review —
   never inline, never the batch on a loop (`history.md` → "529
   fan-out failures").

   **Check for in-flight overlapping PRs before spending the fan-out** — one
   that lands during the review passes every check and still invalidates it
   (`history.md` → "Overlap invalidation"). Add `--overlap` to the capture call;
   it reports, never blocks. On a substantial overlap decide before spawning:
   wait, or proceed with the re-run cost recorded; gate a consolidation's
   straggler fixes on it. Answer a peer's "do we collide?" from the captured
   diff, never `git diff`. Read an overlapping PR's change to a file **once**,
   sliced through `show_at_ref.py`; a generated family takes `--stat` only
   (`history.md` → "Sibling diffs read twice"). **Ask whether an amendment is
   pending** (`ListAgents`, one message): fold it in first, or spawn and say a
   re-spawn is coming; a late one gets a scoped re-review (`history.md` → "Late
   amendment").

   **Scope every broad-scan lens to the diff** (`history.md` →
   "Broad-scan sweeps"):

   - **Probe whether any convention governs the surface** — one
     `search_source.py --files-only` over `docs/conventions/` and
     `CLAUDE.md`; an empty probe is a catalogue line and skips the
     lens.
   - **Run the citation check in the main loop**
     (`python3 .claude/tools/convention_refs.py`) and hand the lens
     only the judgment half.
   - **Cap the freshness lens at two named sections, excerpts
     inline**, the implicated passage located by the main loop
     (`history.md` → "Audit-registry inlining").
   - **Assert the known negatives** (`history.md` → "Known
     negatives"); before a security lens, sweep the diff for
     credential-shaped strings and pass the result.
   - **Hoist every repo-wide grep into the main loop** and hand over
     the result set, `--files-only` by default, `--ext md` for prose
     (`docs/conventions/context-economy.md` → "The levers";
     `history.md` → "Hoisted sweeps"); hoist what a lens will
     predictably need, its consumers included (`history.md` →
     "Consumers never hoisted").

   **Run a uniqueness / straggler sweep whenever the diff introduces
   or consolidates a named identifier** — unconditional for a
   consolidation (`history.md` → "Straggler sweeps"):
   `python3 .claude/tools/search_source.py '<identifier>' --files-only`,
   its result set handed to the lenses. **The lint gate owns the
   compile-time facts** (`history.md` → "Re-deriving compile facts"):
   the facts say which hook covered the diff's languages and whether
   one could not run; run the dead-code grep **once**, for
   completeness and the cross-check. The standing suppressions and the
   pre-emit gate are in every brief (`history.md` → "Speculative
   findings", "Convention by analogy").

   Spawn the lenses as parallel `Agent` calls in a single message,
   after a commit and push (unsigned if the signer is locked;
   `history.md` → "Worktree deleted under a wait"). **While the
   fan-out is in flight, do not re-read git state, CI state or agent
   liveness**; do genuinely independent work, or say once you are
   waiting and stop calling tools (`ListAgents` for peer sessions
   stays allowed).

   **A trim proposal against any rule in this step argues against
   `history.md` → "Exemplars"**, naming the figure it expects to move.
   Lens framings: `correctness` (`history.md` → "Healthy while
   broken"), `security` (`history.md` → "Guard-bypass lens framing").

   **Collapse duplicates once two or more lenses report**: write the
   findings as a JSON list and run
   `review_summary.py --dedup <findings.json>` (shape in its
   docstring), so a nit three lenses raised is one row naming all
   three, triaged once (`history.md` → "Duplicate lens nits").

1. **Adversarial cross-check.** Runs at every tier; only a trivial
   diff's `ask_to_skip` lets the operator opt out, through step 5's one
   question.

   **Re-check base freshness first** — the fan-out window is where
   `main` moves (`history.md` → "Drift during the fan-out"), and where
   the signer locks, so a forced re-rebase takes step 2's signing probe
   first:

   ```sh
   python3 .claude/tools/review_diff.py --base <base> --gate-only
   ```

   Pass `--base <base>` **bare**: the tool prepends `origin/` itself,
   so `--base origin/main` exits 2 on `HEAD..origin/origin/main`
   (`history.md` → "Origin-prefixed base"). **`--gate-only` is the
   default for every freshness probe in this skill**: it emits only
   the verdict fields, with the gating and exit status unchanged, and
   writes **no** diff, so the probe can never overwrite the
   `review-diff.txt` the cross-check is about to read (`history.md` →
   "Gate-only verdicts"). If the probe blocks and a rebase changes the
   diff, re-run the affected lenses and then a full
   `--out <scratchpad>/review-diff.txt` run — not before.

   Spawn a fresh sub-agent on the `cross-check` brief
   (`--lens cross-check`), its material naming the **full**
   `<scratchpad>/review-diff.txt` (never a `subdivide` group), the
   deduplicated findings in a file of their own, the hoisted grep result
   set, and the fix commits when they apply. The brief orders it to read
   the diff and list its own findings **before** opening the findings
   file, then adjudicate, so independent misses and false positives are
   both caught in the one agent; its cap, the lint carve-out and the
   stale-prose rule are in it too (`history.md` → "Cross-check cap",
   "Refuted against the fixed text").

   **Point it at the fix commits too** whenever the fan-out's own fixes
   span artifact types (code, SQL, dashboard JSON, YAML, prose): every
   other gate keys on the original diff, and a defect a fix creates
   post-dates every lens report (`history.md` → "Cross-check value").
   Its integrity-hit facts are the same file the lenses read. **Defend
   the checks-to-run list against any future trim**: most of one
   review's blocking findings came from following a lens's
   unresolved-check items, not its findings (`history.md` →
   "Checks-to-run").

   On material disagreements, iterate: re-spawn the relevant topic
   agent with the challenge to defend or retract, at most 2
   additional rounds, then accept the surviving findings.

   **Checkpoint the findings catalogue before going further** — each
   surviving finding's file, line, severity and one-line claim, via
   `Write(<scratchpad>/review-findings.md)`. The tail to CI green
   (fixes, regeneration, suites, rebase churn) is where a compaction
   lands, and the catalogue is the one not-yet-acted-on artifact whose loss
   means re-running the fan-out. Later, re-read it rather than
   re-deriving.

1. **Fix blocking issues** that are mechanical
   (e.g. unused imports, missing error handling,
   trivial bugs). Stage each fix by path and commit it signed.

   Do **not** fix issues that require design
   decisions — leave those as warnings for the
   human reviewer.

   - **A doc fix is a NEW claim.** Verify a corrected comment against
     the code before committing, as you would the claim it replaces —
     one such fix added a false "impossible by construction" clause
     that only the cross-check caught (`history.md` → "Doc fix, new
     false claim"). Likewise, a fix that relies on a CLI default is
     a claim about someone else's tool: check it against `--help`.
   - **Group the surviving findings BY FILE before applying
     anything.** A file with three or more findings gets **one**
     section-map read (`read_result.py --headings` for markdown, a
     declaration grep for source) and every slice comes off it
     (`history.md` → "By-file grouping"). The slice tally is **per
     file per session**: a file sliced during the study phase carries
     those slices forward.
   - **A changed signature, public type or field shape sweeps its
     call sites before compiling**
     (`search_source.py '<symbol>' --files-only`), fixed in one pass.
     Consecutive builds returning one error class at different sites
     mean the compiler is *enumerating* rather than *checking*.
   - **A line-length failure (MD013, yamllint) is one `rewrap.py`
     call per flagged block**, never a hand split of the flagged
     line: `python3 .claude/tools/rewrap.py <path> --line N`
     re-flows the whole paragraph or `#` comment block to the
     linter's cap (`docs/conventions/docs-and-style.md` → "Line
     length").
   - **Every inline quick-check confirming a fix goes through the
     quiet runner** — usually `cargo` (`check`, a scoped `test`,
     `clippy`), though the runner wraps any command
     (`python3 .claude/tools/run_quiet.py -- cargo check`, per
     `CLAUDE.md` → "Context economy"). A **deliberate negative test**
     proving a new guard fires is worth running, and is included: the
     failure is the point, and what you want is the one assertion
     line, not each guarded test's copy of it (`history.md` →
     "Unwrapped cargo runs").
   - **Mutate files with `Edit` / `Write`, never an inline
     interpreter** (`python3 -c`). The shape cannot reduce to an
     allow-rule, so each repetition is an unfirmable prompt that no
     size-ranked metric shows. A rename's count is reported by
     `replace_all: true`; a perturbation's revert is the inverse
     `Edit` (`history.md` → "Inline-interpreter churn").

1. **Re-lint after fixes.** If the previous step committed fixes,
   push and re-run step 4's `verify_head.py` call — it re-tests the
   affected crates too — with step 4's fix-and-retry logic, scoped
   per-hook re-run included. Run a fast
   suite **whole, through the wrapper, at checkpoints rather than
   after every edit** — the lever is frequency, not scope
   (`history.md` → "Fast-suite frequency").

1. **Regenerate committed generated artifacts
   (mirror the IDL / SDK / vectors / WASM CI gates).** CI fails the
   PR on a committed generated file stale against its source:
   `test.yml` regenerates the **IDL**, and `sdk.yml` the **SDK
   clients**, the **conformance vectors** and the **committed WASM
   glue**. One call applies step 5's path gate, runs all four targets
   in dependency order through the quiet runner's capture, and commits
   any diff signed under its canonical message:

   ```sh
   python3 .claude/tools/regen_artifacts.py --base <base>
   ```

   Launch it with `run_in_background: true`: on the fleet's shared
   cargo pool it outlasts the 600-second foreground cap. Read each
   family's `status` and record it in the summary:
   `fresh`, `committed`, `skipped` (no generation input changed — a
   rule, not a judgment call), `failed` (a build or commit error:
   read its `log`, and it is blocking), or **`unverifiable`** (a
   toolchain check aborted the target: name it, continue with the
   committed artifact, and never count it as green — the tool exits
   3). It runs all four whenever any input moved, even when the
   author says they regenerated, since a subset spot-check has twice
   let a stale artifact reach a required-CI failure (`history.md` →
   "Partial regeneration"). **Run it again after any step-7 / step-8
   fix that touches a generation input** — it is not one-shot
   (`history.md` → "Stale twice"). A run that seems hung is the cargo
   build lock until shown otherwise (its `⏳` line names it): wait, or
   ask the user to stop the other build.

   **When the `vectors` family reports `committed`**, learn whether
   book behavior moved or only the embedded market bytes from the
   one-line-per-file verdict (exit 1 when an expected output changed),
   never a `git diff` of the byte arrays. Compare against the parent
   of the family's reported `commit` — the default `HEAD` already holds
   the regenerated vectors, so it reads `unchanged` whatever moved:

   ```sh
   python3 .claude/tools/vector_diff.py --ref <commit>~1
   ```

   When `lint_rerun` is `true`, re-run `verify_head.py` with step 4's
   fix-and-retry logic — a regenerated file
   can still trip the whitespace / EOF hooks.

   **A re-run forced by a rebase asks a narrower question.** The
   first run over the author's own diff stands as above; when this
   step re-runs only because `main` moved, the question is *can the
   base delta have staled anything?* Assert the gates once, skip the
   rebuild and note it in the summary when either holds:

   - step 2's `rebase_overlap.py` reports `runs_artifact_gates: false`
     — the base delta touched no generation input; or
   - `review_diff.py`'s `runs_artifact_gates` is `false` (this
     branch touches no input) **and** `rebase_overlap.py --full`'s
     `base_files` includes the regenerated artifacts alongside the
     inputs that changed (the base's commits merged through the
     queue, which regenerates them).

   The merge queue's fail-closed re-run covers the residual risk
   (`history.md` → "Redundant rebase rebuilds").

   **Whether CI runs a gate is per-WORKFLOW, not per-diff.**
   `make idl`'s gate sits inside `test.yml`'s path-filtered job
   (whose filter step 11's `targets` mirrors); `make sdk`,
   `make check-conformance-vectors`, the WASM glue gate and the
   `sdk/ts` suite live in **`sdk.yml`, which has no path filter** and
   so applies to every PR (`history.md` → "Per-workflow
   re-derivation").

   **Two gates sit on the WASM glue.** `sdk.yml` compares the
   committed glue against a fresh build (the optimized `.wasm` binary
   excluded, since `wasm-opt` isn't byte-reproducible), and
   `sdk/ts/src/wasm.conformance.test.ts` runs the **committed**
   binary against the conformance vectors — so a stale binary is a
   real behavioral divergence, not a formatting nit. Step 2 drops the
   WASM rebuild commit on its own, so **never fold it into another**
   (no squash, no amend).

1. **Refresh the Audit registry if the diff changed the
   platform shape.** Rotations read the subsystems,
   inter-subsystem interfaces and skip-globs from
   `docs/conventions/audit-registry.md`; that registry is
   kept current on the PR path — here, on every run.
   Inspect the diff for any of three additions and, when
   one is present, **append** the matching entry:

   - a **new subsystem / platform** (a new top-level tree
     or build manifest the registry doesn't list) → add a
     `name (kind, risk): roots` line to the subsystems
     block;
   - a **new seam between subsystems** (a new contract
     crossing a boundary — an event schema, a generated
     surface, a documented interface) → add an
     `A <-> B: contract` line to the interfaces block;
   - a **new generated-file family** (a tree or extension
     the audit should never pick) → add its glob to the
     skip-globs block. This also covers **data-only or
     fixture JSON with no auditable logic** — e.g. the
     committed `keys/*.json` throwaway localnet keypairs
     (skipped as a family, while `keys/**` stays a
     `ci-infra` root so `keys/README.md` keeps
     doc-freshness coverage).

   **Append only** — never drop an existing entry — and
   keep the three blocks lint-clean (MD013, mdformat). If
   the diff introduces none of these, this is a no-op.
   Commit any change signed.

   **A named gate with no committed artifact is a finding.** When a
   spec, doc or issue in this diff designates a **re-runnable
   acceptance check** ("the query in §6.1 is the gate"), that
   artifact must exist as a **file in the repo**: prose describing a
   gate is not a gate, since nothing re-runs it. Flag it as blocking
   and land the artifact with the spec — a query in the market-data
   analytics directory's `psql -v` idiom, a check under
   `.claude/tools/` with a test (`history.md` → "Gate in prose
   only").

1. **Run the test suite (mirror CI).** Read the suites from a
   base-freshness re-check — **its own call, awaited before the push
   or any suite launch**, since step 5's verdict is several steps old
   and a sibling session merging its PR moves `origin/<base>`
   underneath this one (worktrees share one `.git`):

   ```sh
   python3 .claude/tools/review_diff.py --base <base> --gate-only
   ```

   **`targets` is `null` while a rebase is due** (a stale base that
   interacts with the branch, or an unverified one): rebase onto
   `origin/<base>` — signing probe first (step 2) — and re-check, so
   the expensive builds run once, against the tree that will merge
   (`history.md` → "Suites before the rebase"). Switch to a full
   `--out` run only when the captured diff needs recapturing.
   Otherwise `targets` lists every suite in run order as
   `{target, run, reason}`. A `make test` entry is step 17's
   `verify_head.py --full`; run each other `run: true` entry
   through the quiet runner (`python3 .claude/tools/run_quiet.py -- <target>`),
   and record every skip with its `reason` in the summary — never
   re-derive the list. It resolves CI's `code` filter
   (`CODE_FILTER_EXCLUDES`, kept in parity with `test.yml`), whether
   a cargo build can reach the diff, the fixtures a Rust test reads,
   an asm relayout (`make test-parity` — plain `make test` silently
   skips `asm_parity` without its oracle, so only a `test-parity` pass
   is the evidence), a file holding an `#[ignore]`d test
   (`make test-postgres`), and a tools / Grafana change
   (`make tools-tests`) — the provenance is in `history.md` →
   "Unreachable suites", "Fixture-coupled dequeue" and "Ignored test
   reddened CI". The `code` filter is **`pull_request`-only**, so a
   `merge_group` run executes the full suite regardless.

   Two calls stay judgement, outside the list:

   - **The inverse half**: run a check when some changed path is
     reachable from it even if the diff misses its trigger's
     enumerated tree list (`history.md` → "Missed trigger").
   - **The CI-mirror carve-out**: when the diff is confined to
     `.github/**` and CI is already green on the head commit, treat
     CI as the mirror and skip the local suite (`history.md` →
     "Half-applied build").

   **Batch independent program mutations into one sBPF build.**
   Verifying a finding by mutating the program costs a
   `make program` per state, so apply every independent mutation,
   build once, run once, revert once; only a mutation another would
   mask needs its own cycle.

   **When the FIX is a new test, mutation-verify it** — a green
   suite is exactly what a worthless test produces. Reintroduce the
   defect and confirm the new test fails **on its behavioral
   assertion**, not on a precondition:

   - **Verify by test count, not exit code.** The runner's summary
     line carries the counts, and this prints the deltas between two
     runs' logs:

     ```sh
     python3 .claude/tools/run_quiet.py inspect <mutated> --compare <baseline>
     ```

     Its verdict is `caught` (more tests failed — a fail-fast run that
     stopped early still counts), `not-caught`, or `inconclusive` (no
     new failure and fewer ran — the invocation excluded the target).
     A feature-gated target needs `--all-features` (or the explicit
     `--features`), and the same holds for any conditional
     compilation; take the invocation CI uses, and narrow `--files` /
     `--test`, never the package set. After adding tests, confirm
     `passed` moved by the number added.

   - **Expect the first fixture not to bite**; budget one rewrite per
     mutation-verified test.

   - **A mutation that passes means the TEST is wrong until proven
     otherwise, not the fix** — never remove a correct fix on that
     reading.

   - **This lever deliberately adds cost** and must not be folded
     into a saving: budget two extra suite runs per mutation and say
     so, so a later metrics pass does not read them as churn. Batch
     test mutations the same way as program ones (`history.md` →
     "Mutation verification").

   **If the diff edits both a source file and a doc citing
   `file:line` in it, citations are a FINAL step**: apply every
   source edit first, then derive and write all citations in one
   pass. A citation written before a later edit to the same file is
   stale — re-derive it, never arithmetic it forward (`history.md` →
   "Forward-computed citations"; `docs/conventions/docs-and-style.md`).

   **One cargo target at a time per worktree** — a blocked build is
   **waited on, never raced**: two builds on one `target/` produced a
   spurious `E0463 can't find crate for dropset_sdk` doctest failure
   (`history.md` → "Raced cargo builds"). Other worktrees sharing the
   cargo pool can still race it. **Rerun the doctests alone, never a
   second `make test`**, which only races again and stops at the first
   failing doctest crate: `verify_head.py` does this
   (`recovered=doctest-e0463`); after a plain `make test`, on an
   `E0463` doctest failure with zero test failures in the log, run the
   retry this prints once, through the quiet runner, and read the pair
   as the green `make test`:

   ```sh
   python3 -c "import sys; sys.path[:0] = ['.claude/tools']; \
   import verify_head as v; \
   print(*v.doctest_retry_cmd(v.Path(sys.argv[1])))" <log>
   ```

   **Run the suites only once the fix commits have landed**: the build
   compiles the tree as it finds it, so hold them while the fan-out is
   still reporting or fixes are still going in (`history.md` →
   "Half-applied build"). Background any other suite alongside the
   `verify_head.py` call (`run_in_background: true`).

   - Both depend on the Solana/Anchor toolchain via
     `check-toolchain`. If the toolchain is absent
     and a target aborts before any test runs, you
     **cannot** verify that workflow locally — say
     so explicitly in the report (do not claim CI
     will pass), rather than counting it as green.

   - The `sdk/ts` suite is the *only* local gate that catches an
     on-chain layout change breaking the SDK's hand-built fixture
     (`market.test.ts`); install its deps once if needed
     (`pnpm --filter @dropset/sdk install`).

   - If a test fails, fix it when the fix is
     mechanical (commit signed, then re-run the
     failed target), otherwise catalogue it as a
     **blocking** issue. Never mark the PR ready
     with a failing or unverified test target.

1. **Push the branch.** The step-2 rebase rewrote history, so push
   with lease — it lands the rebased history with any review-fix
   commits and refuses to clobber a concurrent push:

   ```sh
   git push --force-with-lease
   ```

   ```sh
   python3 .claude/tools/ci_runs.py cancel-stale --pr <number>
   ```

   **Push only once every fix commit succeeded — never in the same
   parallel batch as a `git commit`.** A batched push still runs when
   its commit fails, landing the tree without the fix. `commit_push.py`
   orders the two itself; this rule binds a hand-run push.

   **If the branch carries unsigned commits and the signer answers
   now, sign here instead** — the tool pushes with its own pinned
   lease and cancels stale runs, so step 17 has nothing to sign. On
   `LOCKED` (exit 1) it moved nothing: push as above and leave the
   signing to step 17. On exit 2, read the refusal:
   a merge commit or a dirty tree still pushes as above, unsigned —
   never hold work back before the CI wait; only **"never held"** (the
   remote carries a commit this branch lacks) holds, since a forced
   push of any kind would drop it — report it and reconcile:

   ```sh
   python3 .claude/tools/resign_branch.py resign --base <base>
   ```

1. **Update the PR title and description.** Invoke
   `/pr-title-description` so both reflect the branch's final state
   (after lint and review fixes). **No Linear tags in the body or in
   any PR comment this skill posts** (`CLAUDE.md` → "Keep Linear tags
   out of PR bodies and comments"); the title's `ENG-###` scope is the
   one exception, and the terminal `AskUserQuestion` prompts below
   print the tag deliberately, as terminal chrome.

1. **Scan the final PR body for AI attribution.** The rule is
   absolute (`CLAUDE.md` → "Commits and PRs"): no Claude / Anthropic
   `Co-Authored-By:` trailer and no "Generated with Claude Code"
   footer, in the title, the description, or any comment this skill
   posts. Ask the guard, so the patterns have one owner — write the
   stored title and body to a scratchpad file and scan it:

   ```sh
   python3 .claude/hooks/no_ai_attribution.py --scan <scratchpad>/body.md
   ```

   Exit 0 is clean; **exit 1 means attribution is present** — strip
   it, re-run `/pr-title-description`, re-scan. Exit 2 is a usage
   error (a missing path), so a typo cannot read as clean. It is a
   step, not a habit, because the `PreToolUse` guard sees only Bash
   while the title, body and comments go through the GitHub MCP —
   against a live harness instruction to append both
   (`history.md` → "Harness attribution conflict"). This is the
   *opposite* posture from the standing lens, which correctly does
   **not** report absence as a finding: this step checks the
   convention **held**.

1. **Verify the PR title passes `Semantic PR`.** The workflow needs a
   Conventional-Commits type, a scope matching `^ENG-[0-9]+$`, and a
   subject matching `^[A-Z].*$` — `feat(ENG-451): Add …`. If it
   doesn't conform, re-run `/pr-title-description`. It also sets
   `validateSingleCommit`: with exactly one commit on the branch, that
   commit's message must match the title — squash or reword.

1. **Confirm the PR still merges cleanly.** The base can advance again
   during a long review. One call reads the mergeability tri-state,
   settling an `UNKNOWN` itself; step 20 makes the same call:

   ```sh
   python3 .claude/tools/wait_for_checks.py --mergeable <number> \
     --verdict-out <scratchpad>/mergeable.json
   ```

   Act on `hint.gate`: `green` (`mergeable`) proceeds; `blocking`
   (`conflicting`) means don't mark ready — rebase onto
   `origin/<base>`, resolve by step 2's tiers, and re-run from step 2;
   `unverified` (`unknown`, `probe_failed`) holds.

1. **Gate.** Mark the PR ready only when **every** local CI-mirroring
   check is green: **zero blocking issues** (every Linear checklist
   item addressed); a `verify_head.py --full` verdict (backgrounded,
   as in step 4: the CI-mirror manifest's local targets, less any its
   `skipped=` names as out of the diff's reach) is `GREEN` for
   HEAD's `sha`, any hook `lint_paths.py` printed
   `UNVERIFIABLE` noted, not gated; the generated artifacts
   are fresh and committed (every `regen_artifacts.py` family fresh,
   committed or skipped, or an `unverifiable` one honestly reported);
   every `run: true` entry of step 11's `targets` passes or is
   honestly reported unverifiable, and the **`sdk/ts` node suite
   passes** (always runnable); the title
   passes `Semantic PR`; and step 16's gate is `green`. Then:

   ```txt
   mcp__github__update_pull_request(
     owner: "DASMAC-com",
     repo: "dropset",
     pullNumber: <number>,
     draft: false,
   )
   ```

   **Record the reviewed fingerprint here**, once every disposition of
   the catalogue is committed: `fingerprint` and `head` from
   `review_diff.py --base <base> --gate-only` (a hash of the change that
   a rebase or re-sign keeps). Step 20's enqueue refuses any other.

   **Then sign, trigger CI and wait, in one call.** Signing comes
   first so the commit CI verifies is the commit that merges
   (`docs/ci.md` → "8. Local-first remote runs"). The call blocks
   through step 18's wait (up to an hour, past the foreground cap), so
   launch it with `run_in_background: true` and say once that CI is in
   flight; its exit is the wake-up:

   ```sh
   python3 .claude/tools/ci_runs.py gate --pr <number> --base <base> \
     --snapshot <scratchpad>/pre-wait.diff --verdict-out <scratchpad>/ci.json
   ```

   It runs `resign_branch.py resign`, then `ci_runs.py trigger`, then
   step 18's `wait_for_checks.py --pr`, and prints one `ci-runs | gate`
   line. The re-sign replays the branch onto its merge base, signing
   each commit with the tree unchanged, and force-pushes with a pinned
   lease; `nothing to sign` is the common case. The trigger makes the
   one commit without the skip trailer, pushes it and cancels stale
   runs. Read the exit:

   - **0**: `hint.gate` is `green`. Print the summary.
   - **1**: any other verdict. Read `<scratchpad>/ci.json` and act on
     it as step 18 says. The tool clears that file before the wait, so a
     line reading `no verdict written` has no file to read: the trigger
     landed, and step 18's standalone wait resumes it.
   - **2**: a re-sign or trigger refusal (a dirty tree, a merge commit,
     a remote commit this branch never held), or a verdict path it
     could not clear. It is a blocker. Report it; nothing was waited
     on.
   - **3**: the signer is `LOCKED`. **The trigger is held**: print the
     summary, and step 20's ask carries the tail.

   Ready lets the human enable "Merge when ready" while CI finishes,
   but it does **not** end the run: success is reported only once real
   CI is green and the summary is printed. **The Linear state** for
   the rest of the run: **In Progress** through the gate, the CI wait
   and the summary; **In Review** only at the step-20 handoff; and
   nothing after that writes a state except the operator-approved
   close (`CLAUDE.md` → "The Linear state tracks the session, not the
   PR").

   On any remaining blocker — an unaddressed checklist item, failing
   or unverified tests, a non-conforming title, a conflict — leave the
   PR in draft and the issue where it is, **skip the CI wait**, and
   report the blockers.

1. **Wait for GitHub CI to pass.** Local checks only *mirror* CI; the
   real run on the pushed commits is authoritative, and the only signal
   when the toolchain was absent locally. It is the run step 17's
   trigger started, on a tree it left pushed, so the wait is
   survivable (`history.md` → "Worktree deleted under a wait"); a
   commit after it moves the head off the run, so a fix goes back
   through step 17.

   **Wait with the tool — never poll.** Step 17's `gate` call runs this
   wait itself; the standalone form below is for a re-wait (after an
   interruption, or for a run that was triggered by hand). One call
   snapshots the working diff (uncommitted and untracked work
   included, so recovery is one `git apply` on `snapshot.merge_base`
   even when the commit could not be made), blocks until the checks
   settle, and prints one compact verdict. It polls the head SHA's
   check runs every `DS_PR_POLL_S` seconds (default 20) with
   conditional reads, so an unchanged poll is a free 304, and backs
   off to 60 under a fifth of the rate limit; the tool's docstring has
   the schema:

   ```sh
   python3 .claude/tools/wait_for_checks.py --pr <number> \
     --snapshot <scratchpad>/pre-wait.diff --base <base> \
     --verdict-out <scratchpad>/ci.json
   ```

   A `snapshot.error` means the spill did not happen — say so: the wait
   is running with that work unprotected.

   **The never-poll rule, for every wait in this skill** (this one,
   the step-20 mergeability re-read, the step-22 queue watch): no
   shell `while … sleep` loop, no `jq` filter, and never a **bare**
   `gh pr checks --watch` or `gh run watch`, which re-prints its whole
   table every refresh into one replayed result (`history.md` → "Bare
   watch cost"); the tool's own loop is the only poller.

   **Say once, then silent** — the same rule for the step-22 queue
   watch: tell the human once that CI is in flight, then say nothing
   until the verdict. If the session was interrupted and the wait is
   gone, run the tool with `--no-watch` for one current read, then
   plain to resume.

   **Act on `hint`** — `gate` is exhaustive and `do` names the action:
   `green` (`pass`, or a `none` whose conflict probe read `MERGEABLE`)
   prints the summary; `blocking` is `conflicting` (no run will ever
   arrive, or the base moved mid-wait — rebase from `base_gained`) or
   `fail`; `unverified` (`timeout`, an unsettled
   `none`, any other conclusion) is never a pass; `retry` (a
   `--no-watch` `pending`) re-runs plain.

   **On `fail`**, catalogue each `failing` entry as **blocking** with
   its `link`, then run each non-null `failed_steps[].next_command` (an
   `external` check's third-party `link` is opened, never run) — the tool
   has read the step conclusions and routed on the step's `kind`
   (`note` says how to read the result). Never `gh api` a job log, and
   a `fetch_failed` record is not "nothing found". A `lint_hook`
   reproduces through `lint_paths.py`, never bare `pre-commit run`,
   which cannot see an un-added file; skip a hook that can't run here,
   as step 4 does.

   **Need the PR's file list to place a failure?** Take
   `gh pr view <number> --json files --jq '.files[].path'`, never
   `pull_request_read` `get_files`: `minimal_output: true` does not
   suppress its per-file patch text (`docs/conventions/github-mcp.md`).

   Then re-draft the PR, which also cancels a pending "Merge when
   ready", leave the issue where it is, report the failures, and do
   **not** report the run finished — the user fixes them and re-runs
   `/review-pr`:

   ```txt
   mcp__github__update_pull_request(
     owner: "DASMAC-com",
     repo: "dropset",
     pullNumber: <number>,
     draft: true,
   )
   ```

1. **Print the review summary.** With CI green, print it now —
   *before* the merge-queue prompt, so the human sees the full picture
   at the moment they decide. The queue outcome is not known yet; it
   is reported by step 22.

   Write the facts only this session holds to
   `<scratchpad>/summary-facts.json` — `review_summary.py --schema`
   prints its shape, so never grep the tool for it — then render; the
   CI and merge lines come from the verdict files, never from the
   facts:

   ```sh
   python3 .claude/tools/review_summary.py \
     --facts <scratchpad>/summary-facts.json \
     --ci <scratchpad>/ci.json --mergeable <scratchpad>/mergeable.json
   ```

   The facts carry: each checklist item addressed / partial / missing;
   the tier that ran (and the proposed one, so an override is named),
   the lenses that ran, and each skipped lens with its reason — **a
   yield skip is never silent**; the cross-check; in-flight overlap
   and what was decided; lint and artifacts as pass / fail /
   **unverified**, never a guessed pass; each `targets` entry likewise,
   or `skipped: <reason>` for a suite step 11 skips **by rule** — a
   by-rule skip is not a gap, so never mark it unverified, and never
   run a suite the rule skips just to have a value to report (`tests`
   is never `{}`: a prose-only review lists each skipped suite); the
   freshness and skip-list
   verdicts, or "skipped (surface gate)"; findings found / fixed /
   blocking-open, the fix-cycle count, and each warning or nit with
   `file:line` and rationale. Write the **findings paragraph** — the
   one part in prose. Print the output; a `Converged: NO` (exit 1)
   means a blocking finding, a missing item or a red gate is still
   open, and the run does not proceed to step 20.

1. **Move the issue to In Review and offer to add the PR to the merge
   queue.** Only when the CI wait took the **all-checks-green** path
   (or step 17 held the trigger on `LOCKED`) and the summary is
   printed; otherwise skip this entirely.

   **For an in-band Todo task the enqueue is unasked**
   (`docs/conventions/commits-and-prs.md` → "The PR workflow and skill
   handoffs"): the issue was dispatched from Todo (the bootstrap's
   `linear_state` step read `[Todo]`), the diff is over the reduced-tier
   threshold and at most 1,000 changed lines, no design question is open and the
   signer answers. That ratification authorizes both the In Review move and the
   enqueue: run every check below as usual, and where the ask would be, say one
   line naming both identifiers instead and take the **On approve** path. Auto
   mode may still deny the call; that ends in **On approve**'s one ask and one
   retry. **Otherwise — a session with no bootstrap `[Todo]` line in context
   included — the handoff is one `AskUserQuestion`**: it authorizes both. Never
   advance the issue and enqueue without either, and never substitute a
   plain-text "shall I enqueue?". The only paths that skip both are the
   non-happy ones below.

   **First, re-read mergeability** — a PR `MERGEABLE` at the gate can
   turn `CONFLICTING` while CI ran:

   ```sh
   python3 .claude/tools/wait_for_checks.py --mergeable <number>
   ```

   With the stakes raised: on `blocking` neither enqueue nor advance
   the issue — rebase and resolve by step 2's tiers, then re-run from
   step 2. On `unverified`, say so and hold. Only `green` proceeds.

   **Re-grade step 3's unsatisfied parts**: one neither filed nor
   dropped on the curator's ruling blocks the handoff.

   **Then re-read each PR step 5's overlap probe named** — one that
   lands while this PR is queued dequeues it with `merge_conflict`
   (`history.md` → "Overlap PR landed in the queue"). One read each;
   free when it named none:

   ```sh
   gh api graphql -F n=<N> -F query=@.claude/tools/queue_state.graphql
   ```

   **`MERGED`** → rebase (step 2) and re-verify before enqueueing. **A
   non-null `mergeQueueEntry`** → park (below) until it lands, or
   enqueue and say a dequeue is likely. Otherwise proceed.

   **If this branch adds a migration, check for a cross-branch number
   collision before enqueueing.** The ascend guard and the schema-fence
   tests see one tree from an empty database, so a duplicate number is
   invisible until both files meet on the merge-group branch — and an
   applied migration is **immutable**, so renumbering the **wrong**
   branch wedges the shared dev Postgres, fixable only by manual
   surgery or a wipe that destroys collected market data
   (`history.md` → "Migration collisions"). One call; the tool does
   the open-PR read itself:

   ```sh
   python3 .claude/tools/migration_collisions.py --others-from-gh
   ```

   Its stderr line leads with the verdict: **`clear` proceeds;
   `collision` and `hold` (it could not answer) stop**, the rest of the
   line saying why — including how this branch's own PR was excluded,
   so a collision it flags as a probable self-match is confirmed before
   anything renumbers. **On a collision, coordinate the renumber: the
   branch whose number is already applied to the shared dev DB keeps
   it; the other renumbers.**

   **A rebase-forced re-run may enqueue BEFORE re-verifying.** `main` lands
   about as often as a full local re-verify takes, so re-running locally after
   every rebase invites the next one (`history.md` → "Rebase race"). When the
   **only** reason for a re-run is a rebase, push, sign and trigger (step 17),
   enqueue, and let the queue verify — it re-runs the whole Rust suite against
   the merged result, fail-closed. Both required: `rebase_overlap.py`'s
   `rerun.may_enqueue_unverified` is `true` (no overlap, or a **prose-only**
   one, either auto-merged cleanly or hand-resolved with a `merge_completeness`
   audit that read `COMPLETE`; the queue's full run covers any delta), and the
   branch's own diff is **unchanged** since the last green local pass. Otherwise
   verify locally. Say in the summary that the re-verify was skipped and why.

   **A capped file in the overlap is re-checked before any enqueue**,
   skipped re-verify or not. On `rerun.skill_size: true`, run this on
   the rebased tree:

   ```sh
   python3 .claude/tools/run_quiet.py -- \
     python3 .claude/tools/lint_paths.py --changed -- skill-size
   ```

   Two edits that each fit the cap can merge over it, and the queue's
   Lint then dequeues (`history.md` → "Capped file over the cap after a
   rebase").

   **A green PR held behind another PR is parked, not watched.** On a
   hold (the operator, planning, or the re-check above), leave the
   issue In Progress with the PR pushed and green, append a resume
   brief (`linear_issue.py append`, one paragraph opening
   `**Resume brief**: PR #<N>` — then the PR waited on, gates still
   owed) and end the session — a
   resident tail replays the whole review's prefix per rebase
   (`history.md` → "Held-PR tails"). The ending is one call, the
   session's last:

   ```sh
   python3 .claude/tools/close_session.py --park [--no-exit]
   ```

   It writes no state, keeps the worktree and branch, appends the cost line,
   then **ends this client** (SIGTERM, last of all, after the result prints) so
   the fleet slot frees; `--no-exit` keeps the tab for a human-driven park. With
   no session lock (a resumed session) the client is the nearest `claude`
   ancestor running in this worktree; `--no-exit` is the re-run only when
   there is none. A stale lock
   (its pid not running) is released, said, and ends no client. It refuses —
   naming what is missing — on a dirty or unpushed tree, no brief naming the
   open PR, or a live worktree lock that does not name this session's `claude`
   client; a failed cost-line append exits 1 and leaves the client running,
   since a killed client never reads the result. Its tab is marked green and
   moved leftmost before the kill. A fresh session resumes from the brief alone
   at step 2, re-running no lens unless the rebase overlaps.

   **A fleet wind-down message** replaces the queue watch with the
   linear-path rule: finish only while the path to merge needs no
   local work, else stand down at once by this park
   (`docs/conventions/fleet-winddown.md`).

   **Nothing is enqueued unsigned**: step 17 signed before its
   trigger, so CI verified the commits that merge. When it held on
   `LOCKED`, the question below is the one operator turn the deferral
   costs, "unlock 1Password and I sign, trigger CI, wait for it and
   enqueue": one yes re-runs step 17's `gate` call (sign, trigger and
   wait), then the enqueue. A re-sign keeps the reviewed fingerprint.

   Then move the issue (the step-3 tag) to **In Review**, with or just
   before the prompt (or the in-band line) — skip only if no tag
   resolved. A state-only write
   takes the zero-echo path
   (`docs/conventions/linear-automation.md` → "Field-only writes go
   through `board_batch.py`, not the MCP"); the session has held the
   body since step 3:

   ```sh
   python3 .claude/tools/board_batch.py state \
     --id <ENG-###> --state "In Review"
   ```

   With step-3 ticks deferred to here, the same move carries them in
   one write instead:
   `linear_issue.py tick --id <ENG-###> --state "In Review" --box …`
   (or `--box-file`, as in step 3).

   **One write, no retry loop**: if it disagrees, verify once, report
   the discrepancy and move on (`history.md` → "State-write echo").

   When asking, ask with `AskUserQuestion`, printing **both
   identifiers** — the Linear tag (`ENG-536`) and the PR number
   (`#138`) — with "yes, add it to the merge queue" **first** and
   "skip, I'll merge by hand" second. With the signer locked, the
   first option reads "unlocked — sign, trigger, wait and enqueue",
   and the unsigned count is in the question.

   - **On approve**, enqueue with one call — the skill's one `gh`
     **write**, made inside the tool (the MCP's `merge_pull_request`
     merges immediately, bypassing the queue):

     ```sh
     python3 .claude/tools/wait_for_checks.py --enqueue <number> \
       --reviewed-fingerprint <step-17 fingerprint>
     ```

     It refuses before any write when the local HEAD is not the PR's
     head, or the diff moved since review (`refused`, `error` naming
     which): run a **scoped re-review of the delta**
     (`git range-diff <base> <step-17 head> HEAD`), then pass its
     fingerprint. Otherwise it enqueues the way the base's rules want
     and probes the queue entry, since `--auto` can exit 0 and never
     queue (`history.md` → "Exit 0, never queued"). **`queued`,
     `merged`, `auto_merge_pending` and `probe_failed` (it may have
     queued) proceed to step 22's watch; `not_queued` re-runs it once;
     `enqueue_failed` reports `attempts` and holds, as does exit 2
     (`error:` on stderr, no verdict).**

     **A permission denial of that call is no verdict: the tool never
     ran.** Auto mode's classifier can refuse the unasked enqueue
     (`history.md` → "Enqueue refused by the classifier"). Ask once
     via `AskUserQuestion`, both identifiers, "yes, retry the
     enqueue" first and "skip, I'll merge by hand" second, so the
     operator's yes is in the transcript, then retry the **same**
     call once, after the asked handoff too: that question never
     asked about a refusal. A skip or a second denial is the decline
     path. Never route around it: no other command, no MCP merge, no
     permission edit. The operator's switch to accept-edits mode
     cleared one such denial; no allow-rule is verified to.

   - **On decline**, leave the PR ready and the issue In Review, and
     note they can merge it (or enable "Merge when ready") themselves.

1. **The close is `/post-merge`'s.** Session metrics, the cost, what
   landed, the leftovers and the one Done question all run there,
   after a confirmed merge (`history.md` → "Metrics ask retired"). On
   a path that ends without a merge (a declined enqueue, a dequeue left
   for the user), say that session metrics were **not** captured.

1. **Surface the merge-queue outcome.** Only if the enqueue was
   approved. **Watch the queue yourself: "come back and tell me when
   it merged" is never an acceptable ending for a queued PR** — the
   enqueue yes authorizes the watch, and the wait is never handed to
   the human (`history.md` → "Queue wait handed to the operator").

   Immediately after the enqueue, start **one backgrounded** command
   (`run_in_background`); its exit is the wake-up:

   ```sh
   python3 .claude/tools/wait_for_checks.py --queue <number>
   ```

   It owns the merged-versus-dequeued reasoning (a terminal `MERGED` from any
   source wins — `docs/conventions/github-mcp.md` → "The merge-queue handoff"),
   anchors itself on the PR's own enqueue time, dismisses the PR's notifications
   on every exit but `probe_failed`, and writes the full verdict beside its log.
   Say once that the PR is queued, then stay silent until the exit. **Exit 0 is
   `merged`, so it needs no field-select** — but the exit notification does not
   carry the command's stdout, so take the merged line `/post-merge` relays from
   the background command's output file in one call:
   `read_result.py <output> --tail 3`, whose first line it is (the other two are
   the harness's exit trailer). A non-zero exit needs the verdict, in one call
   (`read_result.py <output> --field conclusion`, which tolerates that trailer),
   never a grep fallback. Where a background command is unavailable, a
   session-scoped cron runs the same command about every 12 minutes with
   `--timeout 540`; it needs no `--since`, deletes itself on a terminal verdict,
   and stays silent on a `timeout`. A cron firing's own result already holds the
   stdout, so neither read applies there. If the classifier denies the cron, ask
   the operator to approve it here; never hand over the wait. **If your own read
   says `MERGED`, never act on an older non-merged verdict**, and never re-read
   a file at the merge ref to confirm the landing.

   Branch on the verdict — the re-enqueue decision is yours:

   - **`merged`** (one line, carrying `Today's merge count is now N.`)
     → the issue **stays In Review**; enter `/post-merge` at once,
     unasked, with the merged line in hand (the `--tail 3` read's first
     line, or a cron firing's result).
   - **`closed`** → abandoned, not landed; the close is
     `/post-merge`'s closed-not-merged branch.
   - **`not_queued`**, acted on once (a second holds) → when
     `not_queued.classification` is present an earlier cycle failed and
     this watch began too late to see it: branch on its `cause` as the
     `dequeued` bullet does, unless you already fixed that failure.
     Otherwise re-run step 20's `--enqueue`, then the watch. This is the
     both-null shape (auto-merge off, no entry).
   - **`auto_merge_waiting`** → auto-merge is enabled but the PR never
     entered the queue (the PR 548 shape): auto-merge waits on every
     pending check, required or not, and `last.pending_checks` usually
     names a non-required holdout (empty means the hold is elsewhere —
     review or `last.merge_state_status`). Re-run step 20's
     `--enqueue`, whose plain `gh pr merge` goes first under the merge
     queue, then the watch — **once**: with `pending_checks` empty and
     `merge_state_status` `BLOCKED`, a re-enqueue only re-enables
     auto-merge, so report the hold and stop instead.
   - **`queued_no_group`** → the entry exists (`last.entry_state`,
     `last.entry_position`) but no merge-group run started within
     `--await-group-seconds` of its enqueue (a cron firing included);
     report it and restart the watch, any cron too, with
     `--await-group-seconds` at twice the bound that concluded (default
     1200), since it counts from the enqueue — a long queue ahead is the
     usual cause.
   - **`conflicting`** (or `dequeue_reason: merge_conflict`) → step 2's
     rebase straight from `dequeue.base_gained`, then re-run; on
     `dequeue.error`, read by hand only what is `null`. A null
     `dequeue_reason` means the watch saw it while still queued.
   - **`dequeued`** → `dequeue.classification.cause`: **`transient`**
     re-enqueue, saying why; **`integration`** do **not** — catalogue
     it as blocking, re-draft, rebase, fix it here and re-run from
     step 2; **`unknown`** read `next_command` (or weigh the
     `reason`) before deciding. Report the removal naming the job.
   - **`timeout`** / **`probe_failed`** → report `last` and `error`,
     restart the watch; never report it as queued-and-fine.
   - **`stopped`** → act on what you learned instead.

   **On `merged`, the session goes on in `/post-merge`** — its
   checklist, the cost and the one Done question; this skill ends
   here.
