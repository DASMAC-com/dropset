<!-- cspell:word ETIMEDOUT -->

# `init-pr` history ledger

The measured incidents behind the rules in [`SKILL.md`](SKILL.md),
kept here so the entry file states each rule once. Read on demand,
never on invocation. The entry file grew 12k → 15k → 45k → 83k bytes
from July to October before this split. A figure
`docs/conventions/context-economy.md` already carries lives there and
is not repeated here.

## Pre-checks

- **Credential (step 0b).** One run reached the push step — renamed,
  rebased, signed empty commit — before `git push` died with "could
  not read Username" on an expired token. Diagnosis took five calls
  plus two `printenv` probes, and `git ls-remote` came back clean
  because anonymous reads succeed on this repo.
- **Signing dispatch.** An unconditional `ssh-add -l` pre-check
  hard-stopped every bootstrap on an external-signer (`op-ssh-sign`)
  machine four times, each an operator round trip; the fourth session
  fixed it, and its own bootstrap commit signed in the state the probe
  called broken. `ssh-keygen -Y sign` under the ambient environment
  fails the same way; `--show-signature` errors when local
  verification has no `allowedSignersFile`. A locked agent with only
  `user.signingkey` checked passes silently — measured on a locked
  1Password agent. The real step-6 failure reads
  `failed to fill whole buffer`, then
  `fatal: failed to write commit object`.
- **Already merged (step 0c).** 2026-09-03, the ENG-1060 session: the
  issue merged as PR #381, landed In Review, then moved back to
  Backlog fourteen minutes later (In Progress 09-01 22:45, In Review
  09-02 00:14, Backlog 09-02 00:28). A worker bootstrapped against it
  a day later and hit the signing pre-check before discovering there
  was nothing to build. The backwards move's cause is unknown.

## Implement-phase discipline

- **Disposition first.** One session spent ≈3.5k mapping every
  reference for a tier deletion; a planning ruling minutes later
  reversed the premise and the map was reverted.
- **Measured premise.** An issue's 285k-CU "cold flush" was a
  one-atom priming sell, found only after the SDK and three clients
  were built against it (≈\$25, 239 turns, most traced to it); a probe
  test up front was ≈5 turns.
- **Scoped surveys.** A `general-purpose` survey of reference repos
  pulled 2–2.5M input each; an open-ended in-repo "map the TUI and the
  bots" survey was the top sink of three consecutive sessions, each
  needing only ~3–6 named modules the main loop then Read anyway. A
  scoped survey briefed "≤ 10 turns / ≤ 15 tool calls" took 11 and 18
  (≈585k summed input, more than any of six review lenses), and the
  main loop then re-read its exemplar regions by slice to imitate
  them.
- **Log cascades.** `grep -nE -A4 '^error…'` over a 70-error E0603
  cascade (one private module) gave a session its two largest results,
  ≈6.8k each; the first three blocks answered it.
- **Planning document.** A whole-document read cost ≈9.6k (2.4× the
  next result) to answer a ~six-line question; the live
  scheduler then answered better, correcting a stale fact the document
  still carried. A worker that needed it as source material took it
  through `get_document` (≈9.1k, its largest result, replayed for
  ~120 turns) where `planning_doc.py --out` prints only a heading map.
- **Whole reads.** Router modules read whole after a map (≈8.6k, 62%
  of a session's Read cost).
- **Exemplar whole reads.** Five sibling files read whole in a
  session's first ~20 turns, to learn a seam trait, a test table, two
  parsers and a module list (≈45k together, ≈13.3k the largest), were
  replayed for ~180 more: ≈8M token-turns, ≈\$1.8 at the cache-read
  rate and the session's largest avoidable sink (\$25, 201 turns). The
  needed regions were 20–90 lines each, about a tenth of the reads.
- **Retirement sweep.** A ~50-file retirement located its sites through
  four census passes plus per-file `grep -B3 -A3` calls (≈5.9k for one
  shape, three more results of 3.3–5.0k), then issued 166 `Edit` calls
  over 179 turns (\$19): census, re-census and per-file context bought
  the same lines several times.
- **Verb edits.** A shell-verb change handled the verb's own launch but
  not the substrate marker other verbs write on the same tag, nor the
  `task resume` / `fleet` re-entry; all four lenses found it, and three
  review fix cycles cost ~60 turns at a 250k–350k prefix (≈\$6–8 of
  \$17). A scoped search missed the verb tests under `.claude/scripts/`,
  and the first full `make tools-tests` caught two stale assertions.
- **Section maps.** `^///` over `schema_fence.rs` cost ≈1.8k.
- **Quiet runner.** Unwrapped cspell cascade (≈2.5k); 7 bare
  collector-stack runs (3.5k); a cold `pnpm install` full of registry
  `ETIMEDOUT` retries (≈2.0k).
- **Lint.** 13 full `make lint` sweeps (≈5.8k) while editing the rule
  forbidding them; a crate-scoped clippy reported five false dead-code
  errors CI did not.
- **`replace_all`.** `MAX_ATTEMPTS` → `REALIZED_FILL_MAX_ATTEMPTS`
  produced `REALIZED_FILL_REALIZED_FILL_MAX_ATTEMPTS` and 14 failing
  tests reading `ReferenceError: REALIZED_FILL_MAX_ATTEMPTS is not defined`.
- **Diffs.** A bare `git diff` was one session's largest result
  (≈2.9k, 4.3k over 6 calls); another diffed its own authored file
  (≈4.3k).
- **Manual CI polls.** Four `gh pr checks` calls (922 tokens) before
  one `wait_for_checks.py` (≈200).
- **Makefile dry-run.** A late edit tightened a grep inside a
  `$(shell …)` held in a recursive `=` variable to `'^[^#]*op://'`;
  the bare `#` started a make comment and left the call unterminated.
  `make -n` had run before that edit, not after. Lint (the Makefile
  linter included), `make test`, CI and a five-lens review all passed it;
  a post-rebase dry-run caught it, at one extra commit, lint pass and
  CI cycle.
- **Late overlap.** 2026-10-20 (\$15, 149 turns): a session exposed a
  vault fee rate through the WASM reader and its summary type, then
  regenerated the WASM, while an open PR already added the same fields
  under the same names. `review-pr` step 5's overlap probe found 11
  shared files after implementation, lint and commit; dropping the SDK
  edits and reworking the branch cost ≈25 turns at a 200k+ prefix.

## Steps

- **Cold frontend (step 3).** A docs-only diff's first `make lint`
  failed only on `Command "biome" not found` and
  `Command "tsc" not found`; the install had been skipped because the
  diff did not touch the frontend.
- **Missing program (step 3).** A cold worktree fails every litesvm
  test with a 125-line tail; the branch that measured it changed only
  `programs/dropset/tests/**`.
- **Cold first build (step 0).** With no `target/`, a first
  `cargo test -p dropset-tui --lib` through `run_quiet.py` blocked the
  session for the full 600 s foreground cap before the harness moved
  it to the background.
- **Bare-tag PR title (step 8).** Every PR this skill created failed
  its `opened` Semantic PR run; on PR #329 the residue read as a check
  bypass and cost an operator investigation.
- **Echo reuse (steps 10, 12).** Re-fetching after the In-Progress
  write cost two ≈1.1k echoes for one payload; one session read the
  same long body three times (≈14.8k); a speculative fetch to
  disambiguate an "8.5.9" reference cost ≈4.5k and settled nothing.
- **Stale citations (step 1).** All four `(§4 row 5)` citations in
  one spec had been rewritten away by an unrelated PR, making the item
  moot, established via four greps including a ≈1.1k sweep.
- **Subject re-scope (step 1).** A wallet-bug issue carried a
  same-day re-scope to a different feature; the session built both
  under the old issue, and the split (new issue, retitle, strip,
  recommit, rebase, force-push, second preview) cost ≈30 turns at a
  200k+ prefix.
- **Scope pre-flight (step 1).** An issue named two conformance
  suites; the implement phase covered one, and the gap surfaced at
  `review-pr`'s grading — a fix commit, a second rebase and re-run
  gates at a ≈300k+ prefix (189 turns, ≈\$21).
- **Scope sizing (step 1).** A TUI feature estimated at ≈550 lines
  landed +1,261 / −137 (\$29, 193 turns): rustfmt expanded the new
  module ≈1.4×, and each new `Action` variant touched ≈10 match tables
  plus the all-variants fixture. The overage surfaced only after
  implementing, when a further split was no longer allowed.
- **Migration numbers (step 13).** Two branches took the same number
  twice in one week; the two-command form routed every open PR's file
  list through context (~4.0k).
- **Stale base at handoff (step 14).** A base three commits behind
  returned 85 files from main's own commits (≈2.0k) against a 6-file
  branch diff; a premature "delivered" note was invalidated by the
  adversarial pass, forcing a second corrections append.
- **Review on a long prefix (step 3).** A fresh-session offer, past
  ~100 turns or a ~200k prefix, was retired on 12-06. Over the 13
  surviving task transcripts that ran review, review entered at a
  median 150K prefix and ran a median 40 turns (≈\$2.87 main loop);
  the modelled saving of a fresh session had a median of −\$0.35, over
  \$2 in 1 of 13 and over \$5 in none, since the replayed prefix bills
  at the cached-read rate and a fresh session pays its own cold start.
  A cycled builder also meets review findings without its context.
  The handoff question itself once ranked as the day's top wait cause
  (12.8h over 24 sessions), with overnight tails of a 20h gap (63% of
  dollars after it) and an 18.8h stall (84% of tokens after it); the
  in-band task entering review unasked is what answers that wait. One
  account spent 7 of its 15 operator-wait minutes on the scope-band
  ask for a test-heavy overage, which now settles without asking.
