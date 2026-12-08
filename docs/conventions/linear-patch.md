<!-- cspell:word strikethrough -->

# Linear body patches: the `patch` argument, anchors and write-mangle

The `patch` argument, the zero-echo carve-out, anchors, the
write-mangle rules and the write floor's read-once assumption. Split
out of [`linear-automation.md`](linear-automation.md), where the
field-only writes and the echo budget stay.

## Partial edits — the `patch` argument

`save_issue` and `save_document` both accept a **`patch`** array as an
alternative to the full `description` / `content` field, so a caller can
add to or amend part of a body without re-sending it. Passing
`description` / `content` **does** replace the body wholesale — that
much is true — but it is not the only option. The ops are `append`,
`prepend`, `insert_before`, `insert_after`, `replace` and
`replace_range`; they apply in order and **atomically** (one failing op
aborts the whole save), up to 50 per call. `patch` is **update-only**
and mutually exclusive with the full-content field — pass one or the
other, never both.

Each op carries `op` plus its own fields. The literal argument names
matter and are easy to guess wrong — only the `replace` shape is
memorable, so `append` gets handed an `old_string` and is rejected.
That cost three wasted round trips across two sessions, each one
paying the fixed full-body echo for nothing:

| `op`            | arguments                                          |
| --------------- | -------------------------------------------------- |
| `append`        | `text`                                             |
| `prepend`       | `text`                                             |
| `insert_before` | `anchor`, `text`                                   |
| `insert_after`  | `anchor`, `text`                                   |
| `replace`       | `old_string`, `new_string`, optional `replace_all` |
| `replace_range` | `from`, `to`, `new_string`                         |

Every one of those strings takes **literal newlines**, never the
escape sequence `\n`.

The committed **zero-echo writers** have spellings of their own, and
they differ in whether the issue is a flag or a positional. Guessed
wrong, each call exits 2, usually on the fallback path after an MCP
failure, which is the worst moment for it:

| call                       | arguments                                      |
| -------------------------- | ---------------------------------------------- |
| `board_batch.py state`     | `--id ENG-###`, `--state <name>`               |
| `linear_issue.py append`   | `--id ENG-###`, one of `--file` / `--text`     |
| `linear_issue.py read`     | `ENG-###` (positional or `--id`), `--out`      |
| `linear_issue.py create`   | `--title` + `--body-file`, or `--body-dir`     |
| `linear_patch.py read`     | `ENG-###` (positional), `--out <file>`         |
| `linear_patch.py patch`    | `ENG-###` (positional), `--ops <file>`         |
| `linear_patch.py comment`  | `ENG-###` (positional), `--body <file>`        |
| `linear_gate.py resolve`   | comment id, optional resolving id (positional) |
| `linear_gate.py approvals` | `ENG-###` … (positional, one or more)          |

Every one takes `--dry-run` except the two `read`s and
`linear_gate.py approvals`, also a read. `board_batch.py fields`,
`priorities` and `edges` each take one write as flags in place of
the file (`--id` with `--set FIELD=VALUE` / `--priority N|name`;
`--blocker` with `--blocked`). `linear_gate.py` covers the
dispatch gate's calls the MCP cannot reach: `approvals` is the
gate's read half, exiting non-zero on any state other than Todo and
printing each issue's open-thread count as information only, never a
refusal (the gate itself is state Todo plus unblocked — see "Backlog
reviews, Todo pulls"); `resolve` runs `commentResolve`, the fold's last
call.

**Insertions include no separator of their own.** `append`, `prepend`,
`insert_before` and `insert_after` splice the text in *immediately*
adjacent to the anchor (or the end / start of the body), so the `text`
has to carry whatever blank line or indent the surrounding markdown
needs. An anchor that sits mid-line — the tail of a list item, say —
will otherwise leave the inserted text glued onto that line instead of
starting its own.

**With `replace_range`, the `to` anchor stays in place — never repeat it
in `new_string`.** The range is exclusive of `to`: only the text between
the anchors is replaced, and `to` itself survives. Restating it in the
replacement therefore stores it twice. One scheduler session did exactly
that and had to spend a full extra echo (≈8k) to remove the doubled
field token it stored.

**Two newlines, never one, before an appended heading or rule.** The
separator has to clear the previous paragraph, and the count that matters
is the one in the **stored** body — which may carry one fewer trailing
newline than your local copy, because Linear strips trailing whitespace
when it stores. Getting this one short puts a `---` directly under a
paragraph, which is setext heading syntax, so the round trip re-parses
that paragraph as an `##` heading. Observed twice in one session on real
issues, each costing a follow-up patch write to repair. The asymmetry is
what decides it: one newline too many is an invisible blank line, one too
few silently rewrites prose into a heading.

What `patch` buys:

- **The write payload scales with the edit, not the body.** A wholesale
  save of a 60KB document spends 60KB of input tokens to add one entry;
  the equivalent `append` spends the length of that entry.
- **No transcription risk.** The server applies the edit, so a
  hand-rebuilt body can't garble the parts it wasn't meant to touch.
- **A pure `append` needs no prior read.** There is nothing to anchor
  against, so the fetch a full-body rebuild depends on can be skipped
  outright.
- **Failure is cheap and safe.** A non-matching anchor aborts the whole
  save and returns a short error, so a stale anchor costs one small
  error rather than a mangled body.

What `patch` does **not** buy is **a smaller response echo**. Both calls
echo the saved object back regardless of how the write was expressed:
`save_issue` returns the **full** `description` whether it was sent
wholesale, sent as a `patch`, or not sent at all — a state-only
transition echoes the whole body too — and `save_document` returns a
**truncated** `content` in every one of those cases. The echo is a fixed
cost per call, so the lever on it is **fewer calls**, not `patch`.

**Patch reduces what you SEND, never what you RECEIVE — so on a large
body, new narrative goes in a COMMENT.** This is the practical rule the
sentence above implies and which kept being missed: a comment is
additive and chronological, and creating one echoes **no body at all**.
Measured: ten saves against one large-bodied issue cost **~41.1k** in
echoes to add ~2k of new content, and one of those was a bare state
transition paying the full echo for a one-field write.

So split by what the write actually is:

- **Narrative** — a progress note, a disposition, a finding, a summary
  of what a session did → a **comment**.
- **Structure** — a checklist tick, a machine-parsed field, a
  supersession, an edit to the spec itself → a **body** edit, because a
  comment cannot change what the body says.

And for the automated paths, use the zero-echo writer rather than either:
`.claude/tools/linear_patch.py` applies patch ops, adds comments, and
makes state transitions while printing **one line**. See the carve-out
below.

### Carve-out: a high-volume automated pipeline may bypass the MCP

The rule above — body edits go through the MCP `patch` path — governs
**interactive filing and planning flows**, where a human is reading along
and the echo is the confirmation that the write landed as intended. It is
not a claim that the echo is unavoidable.

For a pipeline that writes many small bodies unattended, the echo is pure
waste, and the lever is a raw-GraphQL tool that prints one line per
write, doing its read-modify-write **inside the tool process** so a
growing body never enters a transcript. The analyst files through
`linear_issue.py create` / `append` this way.

Two conditions on using this carve-out: the write must be **automated and
repeated** (a one-off interactive edit stays on the MCP path, where the
echo is worth its cost), and the tool must **print enough to confirm the
write** — identifier and url — so the saving is in the body, not in the
audit trail.

**The general writer: `.claude/tools/linear_patch.py`** works against
**any** issue:

```sh
python3 .claude/tools/linear_patch.py read  ENG-942 --out <scratch>/body.md
python3 .claude/tools/linear_patch.py patch ENG-942 --ops <scratch>/ops.json
python3 .claude/tools/linear_patch.py comment ENG-942 --body <scratch>/note.md
python3 .claude/tools/linear_patch.py state ENG-942 --state 'In Review'
```

The ops file is the same vocabulary as the MCP `patch` array (`append`,
`prepend`, `insert_before`, `insert_after`, `replace`, `replace_range`),
applied in order and atomically, capped at 50. Its `replace_range` is
end-exclusive like the MCP's, so the end anchor survives, and a refusal
numbers ops from 1, as the ops file reads.

**The pre-read stays; only the echo goes.** Anchors must match the
stored text, so `patch` still fetches the body — but into its own
process, applying the ops there and printing a size delta. `read` spills
the body to a file for slicing with `read_result.py` rather than printing
it. Anchors carrying an `ENG-###` are refused up front, since Linear
stores those as mention nodes and the anchor can never match.

Named consumers: the `curate` and `merge-tasks` amendment paths, and any
apply-and-cancel flow — the accumulator shapes where the echo compounds
worst (44 saves for ~153.2k on one scheduler session, its eight largest
results all echoes of the same growing batch).

### Anchors must match the *stored* text

Every anchor (`old_string`, `anchor`, `from` / `to`) must match the current
content **exactly once** — `replace` also takes `replace_all` when a unique
match isn't wanted. The trap is that stored text can differ from what was
written: **Linear rewrites an `ENG-###` in content into an issue-mention node**,
so text saved as `ENG-123` reads back as an
`<issue id="…" href="…">ENG-123</issue>` element and an anchor carrying a Linear
tag **will not match**. Anchor on tag-free text — a date, a session id, a
heading — or use `append`, which needs no anchor at all. (This is **not** the
"Keep Linear tags out of PR bodies and comments" rule in `linear-automation.md`
— that one governs GitHub surfaces, and a tag in a Linear body is perfectly
fine. The corollary here is narrower: prefer tag-free text for anything you
expect to *anchor* on later.)

Related: **`updatedAt` in a `save_document` response is not a reliable
concurrency signal** — it has been observed unchanged across
successive successful writes. Don't gate a write on comparing it against
an earlier fetch. `patch`'s atomicity and exactly-once anchors are the
real protection: they fail loudly instead of clobbering a concurrent
edit.

**A stale echo is not evidence the write failed.** A `description`
write has been observed returning the *pre-write* body with an
unchanged `updatedAt`; the session concluded it hadn't landed and
compensated with an append, which was that run's single largest
avoidable cost. Never compensate — re-read.

**For the Planning document, the re-read is the tool's, not yours.** One
scheduler session re-read the whole document five times only to confirm a patch
had landed, because the `save_document` response kept returning a stale
timestamp. An in-session edit goes through `planning_doc.py patch --ops <file>`:
it applies these same ops in process, reads the write back itself (re-reading
after a short backoff while Linear still serves the pre-write body, as it did
two seconds after one replace-sections write), and prints only the body's hash
and the changed headings. `patch --verify <hash>` later confirms the stored body
is still that one, and `patch --verify-file <path>` checks a wholesale write
against the file it came from. Neither prints the body. Another session's
handoff note goes through `planning_doc.py append-under --file <note>`: it
matches the heading (by default `Notes for the next planning session`) by its
text at any depth, appends at the end of the heading's own text, before any
subheading, and refuses, before anything is written, a note with an inline code
span, a `*` / `**` / `~~` span open across a line break, or a bare `name.ext`.
That is a subset of the write-mangle rules below; the rest stay the writer's to
keep.

**The op payload field is `text`, not `content`.** An invalid-input
error naming the patch field is what a wrong field name looks like.

**A ticked checkbox stores as `- [X]`, uppercase.** Linear normalizes
the `x` on write, so a later op anchoring on `- [x] …` matches nothing
even though that is exactly what the previous write sent. Anchor a
re-tick or an un-tick on `- [X]`, and read the box state back from the
stored body rather than from what you wrote.

**Ticking many boxes is three ops, not one per box.** A `replace` with
`replace_all` over the bare `- [ ]` prefix ticks every open box in one
op; follow it, in the same array, with one `replace` per box that
should stay open, flipping it back. Ops apply **in order and
atomically**, so the result is "all but these". This matters at scale:
a consolidated issue can carry more boxes than the 50-op cap allows,
and it keeps the write anchor-based — which is what makes it fail
loudly instead of clobbering a concurrent amendment. A full-body
`description` write would silently overwrite one.

### Write-mangle rules for every body you file

Linear's writer rewrites some markdown on the way in, so these shapes
must never appear in a filed body:

- **No emphasis span may wrap a newline.** A bolded run crossing a line
  break stores garbled — `**a\nb**` comes back as `**a****\n****b**`.
  Close the emphasis on the line that opens it.
- **No span marker may cross an inline-code boundary.** This is the
  general rule the newline case is one instance of, and it was learned
  the expensive way: a strikethrough drawn across inline code stored
  **broken at every code-span boundary**, costing one ~3.1k pure-repair
  echo. Any span marker — `**`, `_`, `~~` — that opens outside a code
  span and closes inside one (or vice versa) will not survive the round
  trip.
- **Supersede prose by prefixing or quoting it, never by striking it
  through.** That is the practical consequence of the rule above, and it
  is the shape that actually comes up: marking a paragraph obsolete.
  Write `SUPERSEDED (date):` in front of it, or move it under a
  `>` quote, and leave the text unmarked.
- **No machine-parsed field may start with a bare hostname-valid
  `name.ext`.** It gets linkified. This is the fingerprint rule in
  `linear-filing.md` → "Structured filing fields", stated once more
  here because it binds any field a reader or a search is expected to
  match on.

Two things that **do** survive, confirmed by measurement and recorded so
they are not worked around unnecessarily: a **bold** patch anchor does
match on an issue body, and a checked box stores as an uppercase
`- [X]` (so anchor on that spelling, not `- [x]`).

A **wholesale** content replacement re-parses the entire body, so it is
where every rule here bites hardest — the `curate` skill's state-of-play
write is one on an `open` morning (`planning_doc.py stamps`). On a
`closed` one it writes only the changed sections, as the close-out
always does (`planning_doc.py replace-sections`), but each section it
writes still re-parses, so every write composes without inline code
spans for this reason.

### The write floor assumes the body is read once

The per-issue floor in `linear-automation.md` ("buffer folds; write them once")
assumes a session reads the body at the start and holds it. **Amendment breaks
that assumption**, and the resulting extra write is expected rather than a
lapse.

Concretely: when a body is amended under an implementation session
*already working from* it, that session cannot see the change until its
next echo returns it — so a second write it could not have batched is
structural, not indiscipline. Do not read the floor as blaming a session
for a cost it had no way to avoid.

**The avoidance is a message, not a tighter budget.** A change to an
in-flight issue goes to the worktree session **as a message** — the
message is the amendment (the `schedule` skill's coordinate-with-in-flight-
sessions step), and the curator is handed only what must persist on the
body. That turns an invisible amendment into a message and removes the
wasted round trip entirely.
