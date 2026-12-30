# Review rounds: markers, asks, restatements

The `plan-session` skill's rules for what a round asks and prints, read whole,
once, before the first write to an outline or spec, or on the first peer
message.

## Mark open items so they are greppable

Every open item carries an explicit marker, and **settled text
carries no marker at all**:

| Marker           | Means                              |
| ---------------- | ---------------------------------- |
| `NEEDS-CONFIRM`  | a decision to ratify or overrule   |
| `NEEDS-FEEDBACK` | input wanted, no decision proposed |

Each open item is **listed and inline, both**: an **index of
the open items at the top of the file**, pointing at the marked
sections, so the operator sees the whole ask before reading
anything, **and** the marker itself where the input is wanted.
Searching for `NEEDS-` then walks every one of them in order.
An entry's `§N` or `#anchor` must name the section the
marker's **own line** sits in (or one enclosing it): a real
reference binds, so one naming a sibling fails the check
even when the entry's text matches. An index names sections,
one entry per marker, never a bare item number:

```markdown
- §3 Rollout order — NEEDS-CONFIRM AUD first
- §5 Pricing — NEEDS-FEEDBACK which basis source?
```

A spec or outline file's section heading is two pound signs, a
space, the **bare number**, a full stop and the title
(`## 3. Rollout order`), never a section sign, so the operator can
jump to a section in the editor by typing the pounds and the number;
in the tab and in messages point at one as `§3`, as the index above
does.

A spec or outline file is **wrapped at 80 columns**, a code
span never split (`rewrap.py <spec> --line N`). **Before
announcing any draft** — in this tab or by message — run the
check (markers and wrap), and fix what it names first:

```sh
python3 .claude/tools/spec_markers.py <spec-file>
```

**The no-marker-on-settled-text rule is the substantive half**:
a first read-back once tagged edited regions, and a marker
meaning "I changed this" hid the ones meaning "I need you here".

## One round's asks: questions first, then ticks

A round asks two kinds of thing, each capped for **one round**, never
the whole spec: **questions**, the inline markers
(`spec.max_open_items`), and **ticks**, the unticked `- [ ]` boxes
outside fences and the index (`spec.max_ticks`); a ticked box asks
nothing. Over either cap the check fails, naming the count and the cap;
at the cap is clear.

- **Questions first.** A design's early rounds are its questions; a
  section's boxes appear the round after its questions are answered.
  The check fails a section holding a marker and an unticked box both.
- **What earns a tick**: one box per concrete detail the operator could
  overrule alone (a type's shape, one enum variant, one method's
  contract). Boxes are never merged to pass the count, and a decision is
  never demoted to unboxed prose to pass it; only a restated consequence
  of a ticked item goes unboxed.
- **Over the cap, hold sections back.** The round carries boxes for as
  many sections as fit, in dependency order. Each held section keeps its
  decision paragraph and the line `Ticks: a later round`; a section
  larger than the cap splits at a sub-heading. Nothing is cut.
- **The task boxes get a round of their own, the last.** A round carries
  spec boxes or task boxes, never both: the section headed **Tasks this
  session will file** (a spec under the old "Tasks this spec will file"
  heading is still read) is asked only once every other box is ticked and
  every comment folded, since the tasks memorialize the rest of the spec.
  A fold that changes the spec after the task round re-opens the task
  round. The check refuses a mixed round; task boxes count toward
  `spec.max_ticks` like any other.
- **A ticked box the session later changes** is unticked again and named
  in the announcement.
- **A design with any box uses a spec file**, never the issue body
  alone, since the check reads only a file.

## A message mid-review restates the state

Assume the operator has not looked at the session since last giving
feedback: they tend other sessions while a round waits. So **every
message from another session that changes the round state** ends in a
restatement, unasked: **one line** naming the sender and what it
changed, then **only the sections it changed**, of these, in order:

1. **Where the round stands.**
1. **What is new** since the operator's last feedback (before any
   feedback, since the session began), each item marked `(new)`.
1. **What the operator must look at or do now.**

An unchanged section is not reprinted. A section that is printed
**stands alone**, whole: a changed ask list replaces the earlier review
request (an announcement, a tick ask, an `AskUserQuestion`) and never
points back to it for the rest. A message that changes no section is
answered in **one line at most**: a peer's cycle notice or new address,
a hold or ready that does not touch the spec, a relay of a ruling
already applied. A ready line is answered `nothing held` unless
something was held back or its list leaves it out: an edge cross-check or
hand-over it lists is never re-sent.
This binds plan sessions only.
