# The Planning document: sections and limits

The Planning document is the Linear document whose id is the dev config's
`linear.planning_doc_id`; `planning_doc.py` reads and writes it. This file
records its shape once: the sections in order, who writes and reads each,
and the limits on them. The tool holds the same list as data
(`SECTIONS`, title and limit only), so the two move together.

## What the document is

**Ephemeral state only.** Every standing instruction is committed in the
skill or convention doc it governs, and work items live in issues. The
document is not an append log, and it is the **curator's**: its bootstrap and
close-out rewrites produce exactly the sections below, in this order, and
nothing else. History is deleted, never archived.

Above the first section sits a one-line header that states the ownership,
and the `Bootstrap stamp` line (the close-out adds its own stamp through
the tool).

If the dev config key is unset, the tool's first call refuses, naming it:
say so and stop, and never search Linear for the document by title.

## The sections

In this order.

| Section                             | For                                                                           | Writer             | Readers                               | Limit                |
| ----------------------------------- | ----------------------------------------------------------------------------- | ------------------ | ------------------------------------- | -------------------- |
| Current direction and checkpoints   | posture, phase, prose holds, standing facts                                   | curator            | plan agents, scheduler                | 8,000 bytes, refused |
| Provisional rulings                 | the operator's provisional rulings, one entry each                            | curator            | every session                         | 8,000 bytes, refused |
| Fleet state and chains              | in flight, stood down, chains, designs handed off                             | curator            | scheduler                             | section knob, warned |
| Collision clusters                  | the first cut of overlaps                                                     | curator            | scheduler                             | section knob, warned |
| Session-metrics state               | the day report                                                                | curator            | curator, auditor                      | section knob, warned |
| In-session notes                    | scheduler checkpoints; the curator's findings, owed writes and practice notes | scheduler, curator | a relaunched scheduler, the close-out | section knob, warned |
| Notes for the next planning session | other sessions' handoffs; the start-up report as its subsection               | other sessions     | the bootstrap                         | section knob, warned |

Rules beside the table:

- No ruling text stands in the direction or under In-session notes, which
  keeps findings, owed writes and practice notes.
- There is no Kick-off inputs section: per-issue inputs live on the issue
  (the test, below).
- The notes section is the only one other sessions write under. The upkeep
  tool's machine-written report is its level-2 subsection, carried verbatim.
- The last section's title is being renamed Notes for the next scheduler
  session; the tool matches either.
- The scheduler's checkpoint notes go under In-session notes; a close-out
  sweeps it, keeping only the dated notes whose task has not merged.

## Provisional rulings

A ruling is **provisional** when the operator's word says so: in effect at
once, recorded here, gone when its home in the repo has merged. A permanent one
is filed as a task that writes it into the repo. The curator is the one writer;
a session that hears one messages it that day (`linear-curator.md` → "Where a
ruling or finding goes").

**The entry** is one bullet, its fields in this order, each ending in a full
stop, then the text:

```text
* For: plan. Since: 2026-12-15. Until merged: 3117. Print the state in full.
```

- **For**: who it binds: `all`, `plan`, `task`, `chore`, `board`, comma-listed.
- **Since**: the date it was made.
- **Until merged**: bare task numbers (Linear rewrites a prefixed id),
  comma-listed, or the word `unfiled`.
- At most **600 bytes**; a longer ruling states its rule in brief and names the
  issue that carries the detail.

**The read**: `planning_doc.py rulings` prints the entries; `--for <role>`
keeps those naming the role or `all`, `--since <date>` those made on or after
it, `--numbers` prints the task numbers the entries wait on. It ends with
`shown N of M` (`shown 0 of 0` with no section). A write changing the section
is refused, naming the line, when a bullet does not parse, a role is not one
of the five or an entry passes 600 bytes. A read prints the valid entries and
names each bad line on standard error, exiting non-zero, so one hand edit never
blocks a reader.

**Who reads**: a plan, task or chore session runs `rulings --for <role>` as its
first step (a reopened one does not, and a failed read is said in the tab, not a
block); the scheduler and the curator read the section whole with the document,
the auditor with its start-up read. The scheduler sends a new entry to the live
sessions it is for, and a resumed session gets the entries since its stand-down.

**The curator's rules**:

- **Writing**: on a relayed ruling, add the entry and message the live
  scheduler, naming who it is for.
- **Unfiled**: an entry may stand with no task for 14 days; after that raise it
  in the tab at each bootstrap as a plain question.
- **Lifting**: at the close-out delete each entry whose tasks have all landed
  by the git log, saying which in the tab. A canceled task does not lift its
  entry; the 14-day raise catches it.

**The one-time reshape**, run once at a close-out: add the section; triage the
direction's paragraph of binding words line by line with the operator in the
tab (committed or no longer wanted: delete; not yet committed: an entry, with
a task filed on the operator's yes) until it is gone; move the dated ruling
notes under In-session notes into entries in the same write. Once the section
exists the direction's 8,000-byte limit refuses.

## Limits

One measure: bytes, taken by the tool (`planning_doc.py --headings`, which
shows each section against its own limit).

- **The whole document**: the dev config knob `planning.total_max_bytes`.
- **The direction and the rulings**: 8,000 bytes each, a committed value in
  the section list, not a dev config key.
- **Every other section**: the knob `planning.section_max_bytes`.
- A `replace-sections` write that leaves the direction or the rulings over its
  limit, by replacing the section or one of its subsections, is **refused**,
  naming the size and the limit; nothing is written. A write to another
  section is never wedged by one already over.
- Any other section over its limit is marked `OVER <limit>` in the heading
  map and never refused. `append-under` is never refused on size.
- The upkeep report's planning step prints the same figures against the same
  limits, with no size constant of its own. An `OVER` line is answered at the
  close-out by a deletion or a one-line reason in the curator's tab.

## The test: where a launch's context lives

A launch's context has four homes, set by who needs it and how long.

| Who                   | How long            | Home                                                                 |
| --------------------- | ------------------- | -------------------------------------------------------------------- |
| every agent of a role | for good            | the repo: project instructions, the role's skill, the standing lines |
| every agent of a role | until a task merges | a provisional ruling in the Planning document                        |
| one issue             | the issue's life    | the issue's brief                                                    |
| one launch            | that day            | a kick-off line: sequencing or board state only                      |

- **The dispatch records the kick-off**: `session_dispatch.py` appends an
  issue's kick-off to its body under a dated `## Kick-off inputs` heading
  before the session starts, adding only text not already there; a failed
  append is reported and never stops the launch.
- **The curator appends the rest**: a per-issue input learned ahead of a
  launch goes under that heading, as a clarification inside the scope. It
  does not drop a Todo issue to Backlog; an input that grows the scope is a
  fold and does.
- **The 3-day question**: a line sent to every session of a role for over 3
  days (the scheduler dates each line in its day notes file and names the
  old ones in its checkpoint) is put to the operator by the curator at the
  bootstrap: memorialize, keep sending, or drop. A task is filed only on a
  yes.

### The curator's one-time move

Once, after this lands: append each per-issue input in Fleet state to its issue,
then delete the list. Of the standing notices line, drop the four items already
committed or linted (the doc cap and pointer budget, the entry files near their
cap, the shell exporting no config value, the manifest's required description)
and the stale note on worktrees cut before PR 1100; record the interim node
staging rule as a provisional ruling; put the Rust pin's deprecation note to the
operator as the first 3-day question.

## Adding a section

`replace-sections` can add a section the list names and the stored document
lacks, at its listed place (after the nearest earlier listed section stored,
else before the nearest later one, else last). A heading the list does not
name is refused, as before. A stored section is found by any of its titles,
so a copy of the tool older than a rename keeps working on the reshaped
document: reads and appends resolve a section by title.

## Both shapes are valid

A document without the Provisional rulings section reads and writes as
before. Until it has that section, a direction over its limit is **warned, not
refused**, so the curator is never blocked before the reshape above.

## Composition rules

A body written to the document carries no inline code spans, no emphasis
span crossing a newline, and no machine-parsed field opening with a bare
hostname-valid `name.ext` (`linear-patch.md` → "Write-mangle rules for every
body you file"). The tool lints an appended note against these before any
write.

A new ruling or finding is messaged to the curator that day
(`linear-curator.md` → "Where a ruling or finding goes").
