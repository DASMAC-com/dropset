<!-- cspell:word backticked -->

# `curate` close-out

The close-out branch of [`SKILL.md`](SKILL.md) → "Lifecycle". Read
this file on the scheduler's "closed out, notes written", or when
the operator closes this tab by hand. The curator owns the Planning
document (ruling 2): the bootstrap rewrite and this one are both its
writes.

## The order

1. Take **no new batch**; finish a batch that is mid-tick — its
   writes and its message to the scheduler.

1. **The close sweep**: clear every remaining `Curator pending`
   mark, so a count left on the board means a curator stopped
   without closing:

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

1. Print one line, so the tab goes yellow once:

   ```text
   CLEAR TO CLOSE — close this window
   ```

If this session is not live at the close, nothing is lost: the
notes are already in the document, and the next morning's bootstrap
rewrite consolidates them.

## The deliverable: the whole document, section-patched

**The close-out deliverable is the whole document, brought** to the ephemeral
shape `schedule` → "The Planning document is the living state" names and nothing
else: superseded phases, dated addenda and the scheduler's notes disappear into
their sections (it is still no append log: `In-session notes` is swept, keeping
only the dated notes whose task has not merged), and no ruling, doctrine or
method text survives outside `In-session notes`. A decision the scheduler did
not checkpoint is not in the notes and is lost; write only what the notes and
the board show. Carry no operator-actions list: an open operator action is an
`[Operator]` issue, never document text.

**The day report** goes under `Session-metrics state`, carried from
the scheduler's last checkpoint: the PRs merged today, the spend
since the previous close-out, the lane wipe's line
(`docs/conventions/fleet-winddown.md` → "The day report") and the
scheduler's cost line.

**Write only the sections that changed**, never the whole body:
put each changed top-level section in one file and run
`planning_doc.py replace-sections --file <path> --close-out-stamp`
(`--drop '# <heading>'` deletes one; `--dry-run` first). The flag
makes the tool write the preamble's `Close-out stamp: <today>` line
— never compose it; a file carrying one is refused — and it is
what the next bootstrap's `stamps` reads as `closed`, its delta
write. Pass it on this write alone: it is the day's last document
write, so a close-out that stops before it leaves the stamp absent
and the morning `open`, the wholesale rewrite. A section owns its
subsections: re-supply each one changed, `--keep` one carried
unchanged (always the machine-written upkeep report, so the live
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

## The audit-state table and the upkeep report

**The close-out carries the audit-state table forward — and
writes no directive** (why: `schedule`'s
[`history.md`](../schedule/history.md)). The table is state-shaped: a
row is **replaced** when its unit is audited again, so its size is
bounded by the registry, and the board holds the history. A table
growing rows per audit has become the log it exists to avoid.
**Update the rows for whatever landed today** — an audit issue
pulled and completed sets its unit's date, count and pointer; one
filed but unpulled changes nothing, since the row records what was
audited, not scheduled. **Carry the upkeep report forward
verbatim** — its heading through its `End of upkeep report.` line:
the tool splices only between the two and refuses a section whose
end line is gone.
