<!-- cspell:word backticked -->

# `schedule` close-out

The close-out branch of [`SKILL.md`](SKILL.md) step 6, and its
step 7 tail. Read this file when the close-out is offered or
`cycle` runs it; the in-session write rules stay in the skill.

## Gate the close-out; don't wait to be told

When the operator signals wrap-up, or the conversation lulls after
significant decisions, offer via `AskUserQuestion` — "close out
now? (brings the Planning doc to the current state of play)" —
recommended first.

**On the yes, stop the curator first.** `ListAgents`; a live
curator gets one `SendMessage`, "closing for the day", and its
`curate` stop tail ends in `CLEAR TO CLOSE`. Do not wait for an
answer. None live: report `curator: not live`.

**Then wind the fleet down** (`docs/conventions/fleet-winddown.md`):
run `fleet down`, send each open-tab session its one-line message
verbatim from the listing (its finish-or-pause verdict and a pointer
to the doc's stand-down section, which it reads itself; never paste
the rule), and count the stand-down replies (re-running the listing
on each) until every session messaged has stood down or gone
unreachable; dismiss every PR's notifications (below); then, with
the roll-call complete, wipe the cargo lanes unasked
(`python3 .claude/tools/cargo_lanes.py --apply`, a cache clean whose
build probe holds any busy lane); then print the day report, its
third line the wipe's one-line summary plus each held entry named
from the tool's per-entry rows, and append it under
`Session-metrics state`; then the close-out proper.

**A `cycle` skips this gate, the curator stop and the wind-down** — the day goes
on under the relaunched session — and runs only the section-patched write below.

## The deliverable: the whole document, section-patched

**The close-out deliverable is the whole document, brought** to
the ephemeral shape the skill's "The Planning document is the
living state" section names and nothing else: superseded
phases, dated addenda and the session's incremental notes
disappear (it is still no append log: `In-session notes` is
swept), and no ruling, doctrine or method text survives outside
`In-session notes`. Carry no operator-actions list: an open
operator action is an
`[Operator]` issue, never document text. **Write only the
sections that changed**, never the whole body: put each changed
top-level section in one file and run
`planning_doc.py replace-sections --file <path>` (`--drop '# <heading>'`
deletes one; `--dry-run` first). A section owns its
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

These rules live in the `schedule` skill only (this file); the
document's one-line header points at the skill rather than
restating them.

## The audit-state table and the upkeep report

**The close-out carries the audit-state table forward — and
writes no directive** (why: [`history.md`](history.md)). The
table is state-shaped: a row is **replaced** when its unit is
audited again, so its size is bounded by the registry, and the
board holds the history. A table growing rows per audit has
become the log it exists to avoid. **Update the rows for
whatever landed this cycle** — an audit issue pulled and
completed sets its unit's date, count and pointer; one filed but
unpulled changes nothing, since the row records what was
audited, not scheduled. **Carry the upkeep report forward
verbatim** — its heading through its `End of upkeep report.`
line: the tool splices only between the two and refuses a
section whose end line is gone.

## Dismiss every PR's notifications

One bare call, the shutdown sweep, so the day leaves no PR thread
showing, an open PR's included:

```sh
python3 .claude/tools/pr_notifications.py dismiss --all --apply
```

It selects every PR thread, whatever the PR's or its issue's
state, ignores a merged PR's thread before marking it done, and
marks any other done with its subscription kept. It prints
counts, not threads; say its `summary` line in the close-out
report. A failure is that line, never a blocker.

## Step 7: `/session-metrics`

Run `/session-metrics`, the shared tail, before the final
document write. Its id comes from
`resolve_session.py --daily-id plan` (`--date YYYYMMDD`,
`--cycle N` for an earlier one; [`history.md`](history.md)), and
the rewrite carries its `session_metrics.py --cost-line` output
as one line under `Session-metrics state`.
