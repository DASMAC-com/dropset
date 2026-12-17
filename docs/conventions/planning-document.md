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

- No ruling stands in the direction or under In-session notes.
- There is no Kick-off inputs section: per-issue inputs live on the issue.
- The notes section is the only one other sessions write under. The upkeep
  tool's machine-written report is its level-2 subsection, carried verbatim.
- The last section's title is being renamed Notes for the next scheduler
  session; the tool matches either.
- The scheduler's checkpoint notes go under In-session notes; a close-out
  sweeps it, keeping only the dated notes whose task has not merged.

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
- The upkeep report's planning step prints the same byte figures against the
  same limits and carries no size constant of its own. An `OVER` line is
  answered at the close-out by a deletion or a one-line reason in the
  curator's tab.

## Adding a section

`replace-sections` can add a section the list names and the stored document
lacks, at its listed place (after the nearest earlier listed section stored,
else before the nearest later one, else last). A heading the list does not
name is refused, as before. A stored section is found by any of its titles,
so a copy of the tool older than a rename keeps working on the reshaped
document: reads and appends resolve a section by title.

## Both shapes are valid

A document without the Provisional rulings section reads and writes as
before. Until the stored document has that section, a direction over its
limit is **warned, not refused**, so the curator is never blocked before it
triages the direction's binding words into rulings; the curator adds the
section itself at a close-out.

## Composition rules

A body written to the document carries no inline code spans, no emphasis
span crossing a newline, and no machine-parsed field opening with a bare
hostname-valid `name.ext` (`linear-patch.md` → "Write-mangle rules for every
body you file"). The tool lints an appended note against these before any
write.

A new ruling or finding is messaged to the curator that day
(`linear-curator.md` → "Where a ruling or finding goes").
