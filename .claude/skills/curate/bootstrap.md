# `curate`: the full bootstrap

Read from the entry's "Bootstrap: the state of play" when the document's
`Bootstrap stamp` is not today's.

1. **Verify overnight landings with `git log`** and the In Review
   listing, never the Done column; name each chain a landing
   released. Check each PR the last close-out listed as
   `queued at close` against the log, naming it landed, or not landed
   with its resume brief on the issue (`fleet-winddown.md` → "The
   terminal session"), and ask the operator about any provisional-ruling
   entry unfiled 14 days (`planning-document.md` → "Provisional
   rulings").

1. **Say the startup report's highlights.** The pre-launch ran
   `.claude/tools/startup.py` and spliced its report under the
   document's `Startup report` heading, so the spill holds it; never
   re-run the pass. Say a failed sign-in as the one
   re-authentication it names (the steps it gates skipped, not
   broken), the `Cost` block's last dev session row and drift line, and
   the count of `For the auditor` items, which are the auditor's,
   never acted on here. A run stamp older than today means the pass
   did not reach the document — say so.

1. **Read the board**, two calls; `list` defaults to Backlog,
   milestoned issues dropped:

   ```sh
   python3 .claude/tools/board_batch.py list --include-milestoned \
     --show-milestone
   ```

   ```sh
   python3 .claude/tools/board_batch.py list --state Todo --compact
   ```

   Say three counts: the inbox (untagged Backlog), its Urgent subset, and Todo
   (compact; edges come from Next, below), then each parked milestone's count
   from the first read's milestoned rows. Pull a body only when a decision
   turns on it.

1. **Bump stale Todo**, once, beside that read — one atomic
   batch, no per-item tick (the rule: `linear-curator.md` →
   "Priorities: the curator writes them"):

   ```sh
   python3 .claude/tools/board_batch.py aged --write
   ```

   Say the set here and in the first batch ask, and message a live
   scheduler one line in the same turn: the set, reason aged. None
   live: the write stands, named in the state of play. A bump on
   work the direction lowered is the prompt to propose its cancel.

1. **Read Next as the operator sees it** (`board_batch.py view`)
   and **verify it against the holds**: name each row the
   scheduler should not dispatch, with its blocker. A hold is an
   edge or it does not exist, so each one rides the first ask's
   question 2 as an edge proposal; the state of play records it as
   pending until the tick. Look for the two scheduling smells too —
   an edge whose blocker is already closed, an unblocked Urgent
   issue sitting behind one — and propose each fix in the first
   ask.

1. **Cut the collision clusters from file overlap**, per
   `docs/conventions/linear-filing.md` → "Overlap is a
   cluster, never an ordering": per shared area, as prose, judged
   from the titles and any prose already held — a body only where
   the overlap turns on it. It is a
   **first cut**: the scheduler's revisions arrive in its notes.

1. **Write the state of play** in its shape
   (`docs/conventions/planning-document.md` → "The sections"), under the
   composition rules (no inline code spans, no emphasis span
   crossing a newline, no machine-parsed field opening with a bare
   hostname-valid `name.ext`). The file's preamble: the header,
   today's `Bootstrap stamp`, no `Close-out stamp`. Every read
   runs either way; `planning_doc.py stamps` picks the write:

   - **`closed`**: a **delta** — the preamble plus only the
     sections the session's reads changed, the rest carried byte for
     byte; a foreign note that arrived overnight makes
     `Notes for the next planning session` changed.
   - **`open`**: the **wholesale** rewrite — the preamble, then
     every section: the direction, fleet state, parked counts,
     clusters, the startup report verbatim through
     `End of startup report.`, every foreign or unconsolidated note
     swept in.

   Either way `In-session notes` is carried unread; the close-out
   sweeps it. **A sweep deletes**: a handoff consolidated into its
   section is removed from the notes whole, with no `Swept at` line
   and no copy. Write it in one call,
   `planning_doc.py replace-sections --file <path>` (a section the
   shape retires is a `--drop`), which reads the write back. Name
   the sections written in your summary.
   The close-out rewrite is the curator's other write
   (the entry's "Lifecycle"); the scheduler's is its notes alone.

1. **Send `state of play written`**, exactly, once, in one turn:
   `ListAgents`, then one `SendMessage` to the live `audit-<day>`
   (its cue to open the scheduler's tab; REMOVE-ALIAS(ENG-2989): a tab
   opened before the rename is `analyze-<day>`, so send to whichever is
   live) and one to a live
   `schedule-<day>` (an operator who started it by hand). Neither
   live: say `auditor: not live` and tell the operator to type
   `schedule` in a new tab. An auditor that comes up **after** the send
   messages `auditor up`; answer it with `state of play written`
   again, once, so it opens the scheduler. An `auditor up` that
   arrives **before** the write gets no reply: the one send covers
   it.
