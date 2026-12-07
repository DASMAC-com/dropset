<!-- cold-file: provenance only, never told to a session -->

# Shell commands: evidence ledger

The measurements and incident narrative behind the rules in
[`shell-commands.md`](shell-commands.md), kept here so that file states
each rule once. Provenance only: nothing instructs a session to read this
file, and no rule lives here. Entries follow the order of the rules they
support.

## The Grep tool, unconditionally

- **Remembering does not work.** Three separate sessions spelled an
  unscoped recursive shell `grep` from the main loop and got back
  79.2KB (a repo-wide conflict-marker sweep that walked
  `frontend/.next/`), 3.6MB (`decks/.next/`), and 8.6MB. Two landed as
  harness-persisted blobs, so the context hit was small, by luck of the
  transport rather than anything the call did right.
- **A package-root `grep`.** One straggler-reference check ran a bare
  recursive `grep` over the `decks/` root, matched a minified webpack
  chunk under the gitignored `decks/.next/`, and returned a ≈5.1k
  syntax-highlighter grammar blob — 48% of all Bash spend in that
  session, from one call — for a question whose answer was zero hits, as
  the scoped re-run confirmed.

## Patterns that always re-prompt

- **The redirect count.** One session found a central-bank CSV endpoint
  that resolved only through a 301, and caught it only because its
  hand-written `curl` format string happened to include the redirect
  count.
- **A refusal left unanswered.** Two `search_source.py` calls were
  refused in one session. The second was retried in a simpler form and
  answered; the first never was. It had been looking for a summing
  time-budget clause, which turned out to be that review's most
  consequential finding — a page's time budget contradicting the ledger
  by four seconds. A sub-agent found it instead, reporting it as "the
  one item I could not settle" after hitting its tool-call cap.

## Why the `git grep` ban stays absolute

- **The retracted workaround claim.** An earlier version said the
  rev-scoped reading gap had adequate indirect workarounds. Measured
  against the actual constraints, every conforming path failed, and the
  whole-blob `git show` left cost about 4.7k to learn one `Duration`
  default, the largest single result of that run.
- **The trigger that fired.** The pre-registered rule was to build a
  committed `.claude/tools/` wrapper behind one firmable prefix if
  rev-scoped reading was hit twice in the session-metrics record. It
  was, and the shape is now routine, because the review flow's
  freshness gates make cross-reference reads ordinary in any review that
  outlives a merge. `show_at_ref.py` is the tool it produced.
