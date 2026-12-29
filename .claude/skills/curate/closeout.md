<!-- cspell:word backticked -->

# `curate` close-out

The close-out branch of [`SKILL.md`](SKILL.md) → "Lifecycle". Read
this file on the scheduler's "closed out, notes written", or when
the operator closes out by hand. The curator owns the Planning
document: the bootstrap rewrite and this one are both its
writes.

## The order

1. Take **no new batch**; finish a batch that is mid-tick — its
   writes and its message to the scheduler.

1. **Close every read discussion**, one call each: a `--dry-run` of
   each first, whose `OPEN` lines the one carry is filed from, then the
   real closes, the carry's number in their ledger file
   (`linear-curator.md` → "The day's discussion"):

   ```sh
   python3 .claude/tools/ratify_staged.py close-discussion --id <n> \
     --topics <topics> --ledger-file <scratch>/ledger.md \
     --date <bootstrap date>
   ```

1. **The close sweep**: clear every remaining `Curator pending`
   mark, so a count left on the board means a curator stopped
   without closing, an unread discussion's mark aside (the sweep
   never clears an open discussion's):

   ```sh
   python3 .claude/tools/ratify_staged.py unmark --all
   ```

1. **The close-out rewrite** (below), from the scheduler's
   `In-session notes` and the board. The brief is that section,
   never the message, so it survives the scheduler's tab being gone.

1. State the **inbox remaining** and the **operator items
   remaining**: each count and its ids — ids only, never the
   actions restated.

1. Session metrics, unprompted (`session-metrics`), and the day's
   cost in one line.

1. **End the session**, the last tool call. On the scheduler's
   "closed out, notes written" it runs unasked, that message being
   the day's last hand-over; closed out by hand with no such
   message, ask "end this session?" via `AskUserQuestion` first:

   ```sh
   python3 .claude/tools/close_session.py --end
   ```

   No issue and no state: the cost line is only printed. The tab
   stays, green and first, for the operator to close; the
   outcome is on the tab and in the close log.

If this session is not live at the close, nothing ends it and
nothing is lost: the notes are already in the document, carried
unread by the next bootstrap and swept at the next close-out.

## The deliverable: the whole document, section-patched

**The close-out deliverable is the whole document, brought** to the ephemeral
shape `docs/conventions/planning-document.md` → "The sections" names and nothing
else. **It holds what current and ongoing objectives need; history is deleted,
never archived.** A passage whose issues are all Done or canceled, or that a
later state of play supersedes, is deleted whole: there is no archive document,
since what a design decided stays on its issue. The scheduler's notes fold into
their sections; `In-session notes` is swept, keeping only the dated notes whose
task has not merged, and no doctrine or method text survives outside
`In-session notes`. A provisional ruling is an entry, never a note: lift each
whose tasks have all landed by the git log (the `--numbers` read of
`planning_doc.py rulings`), saying which in your tab (`planning-document.md` →
"Provisional rulings"). A handoff consolidated from
`Notes for the next planning session` is deleted, never annotated `Swept at`
(`bootstrap.md` → "Write the state of play"). A decision the scheduler did not
checkpoint is not in the notes and is lost; write only what the notes and the
board show. Carry no operator-actions list: an open operator action is an
`[Operator]` issue, never document text. Read the scratch rewrite back by
section (`read_result.py <scratch>/<file> --section '<heading>'`), never whole.

**Answer every over-target size line.** The startup report's `planning`
step sizes each top-level section and the whole document in bytes against the
tool's limits (`planning-document.md` → "Limits"). For each line marked `OVER`,
the close-out either deletes under the rule above or names a one-line reason in
your tab beside the inbox and operator counts. The report never fails on a size.

**The day report** goes under `Session-metrics state`, carried from the
scheduler's last checkpoint: the PRs merged today
(`N merged, M queued at close`), the spend since the previous close-out, the
lane wipe's line (`docs/conventions/fleet-winddown.md` → "The day report") and
the scheduler's cost line.

**Carry the terminal sessions** the scheduler's checkpoint lists under
`Fleet state` as `queued at close` (issue, PR, stage), so a session still on its
checks or in the queue is on record. The next bootstrap checks each listed PR
against the git log, a landed or a not-landed one with its resume brief on the
issue (`fleet-winddown.md` → "The terminal session").

**Read it by section, as at the bootstrap.** Take
`planning_doc.py --headings` (each section's size), then
`planning_doc.py --section <re>` for each section the close-out
rewrites, once; never the dump whole, nor a section re-read that is
already in context. One close-out read an 8.8k document whole and then
re-read its whole `Fleet state` section.

**Write only the sections that changed**, never the whole body:
put each changed top-level section in one file and run
`planning_doc.py replace-sections --file <path> --close-out-stamp`
(`--drop '# <heading>'` deletes one; `--dry-run` first). The flag
makes the tool write the preamble's `Close-out stamp: <today>` line
— never compose it; a file carrying one is refused — and it is
what the next bootstrap's `stamps` reads as `closed`, its delta
write. Pass it on this write alone. Each bootstrap drops the stamp,
so a close-out that stops before this write leaves it absent and
the next bootstrap `open`, the wholesale rewrite. A section owns its
subsections: re-supply each one changed, `--keep` one carried
unchanged (always the machine-written startup report, so the live
copy is written, never a stale paste), or `--drop` it, else the
write is refused.
Unchanged sections are carried byte for byte, any heading not
matching exactly once refuses the whole write, and the tool
reads the document back itself — exit 1 names the first
differing line, so slice it. A section written this way still
re-parses on the round trip, so compose it:

- **without inline code spans** — plain names, not backticked;
- with **no emphasis span crossing a newline**;
- with **no machine-parsed field starting with a bare
  hostname-valid `name.ext`**.

These rules live here and in the bootstrap's write step; the
document's one-line header points at the skills rather than
restating them.

## The startup report

**Carry the startup report forward verbatim** — its heading through its
`End of startup report.` line: the tool splices only between the two and refuses
a section whose end line is gone.
