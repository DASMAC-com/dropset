<!-- cspell:word empts -->

<!-- cspell:word EMPTS -->

# Docs, prose, and spelling

## Docs and skills prose

**Refer to users in the abstract, never by name.** Committed docs and
skills (`.claude/skills/**`, `CLAUDE.md`, `docs/**`) should read as if
written for any user of the tool, so a particular individual's name
never appears in the prose — write "the user", "you", or "whoever runs
it" instead. The skill suite is general-purpose tooling; hard-coding
one person's name makes it read as bespoke and dates poorly. This is
about **prose only** — the env-var-resolved assignee / filing-destination
ids (`LINEAR_ASSIGNEE_ID`, etc.) are configuration, not prose, and are
unaffected.

**Never state where the operator works.** No committed doc, README, PR
description, Linear spec or task body, or kick-off text says where the
operator physically works, or what kind of place or network that is.
The same holds for a hand-off message another session might copy into
one of those places. State the constraint generically instead: "a
network's shared public address", not the place behind it.

**Docs move with behavior.** A PR that changes behavior the program
spec (`docs/program/`) or interface docs describe updates those docs in
the same PR, and every dispatch says so in its kick-off (2026-10-26).

## No roadmap in the repo

**The repo specifies what exists or is about to be coded, and nothing
else.** Checkpoints, milestones, dated plans, phase plans, statements of
what gets built later and when, and commercial or business-development
reasoning are never committed — in docs, READMEs, skills or code
comments. They live in Linear and the Planning document, where a plan
can change without leaving a stale claim behind in version control.
Where a sentence carries both a plan and a current fact, keep only the
fact. The company's location is not stated either.

Two uses are not roadmap and stay: the **process** vocabulary of these
conventions (a commit checkpoint, a Linear parking milestone such as
`Session pending`), and a recorded operator ruling that binds current
behavior. A committed artifact whose subject is itself commercial (a
pitch deck and its spec) is a specification of that artifact; if it is
ever retired, that is a code change, not a trim under this rule.

## Line length

Docs and Markdown wrap at **80 columns** (MD013), and code at the
project's configured limit — both enforced by the `make lint` hook set
(the "Lines over 80 columns" hook for code, markdownlint for docs). So
**let the hook flag over-long lines** rather than pre-checking with a
manual `grep -nE '^.{81,}$'`: the manual grep just re-buys a result
`make lint` already produces, and its output lands in context (per
`docs/conventions/context-economy-commands.md` → "Don't hand-run a check
a hook already owns").

**Rewrap the whole paragraph in one `Edit`, never the flagged line.**
Neither markdownlint nor mdformat rewraps a long line, so a manual
split of one line pushes the overflow onto the next, and each step
costs another lint run. Measured: one paragraph took three runs, and a
docs-heavy session failed MD013 on nine of fourteen scoped runs, in
three- and four-step cascades. So an edit that lengthens or shortens a
line in a wrapped paragraph rewraps it from the edit point to its end,
in the same `Edit`. Select whole lines: an `old_string` that ends
mid-line glues the rest of that line onto the replacement and builds
the very overlong line the fix was for. The same holds for yamllint's
line length.

**Or let the tool do it.** `.claude/tools/rewrap.py <path> --line N` (or
`--anchor <text>`) re-flows the one paragraph, list item or `#` comment block
holding that line to the cap its linter applies: 80 for markdown and YAML,
Makefile, Dockerfile and TOML comments; 100 for Rust `//` / `///` / `//!` runs;
88 for Python comments and docstring interiors; `--width` otherwise. It keeps
quote and list-marker prefixes and indentation, never breaks a code span,
refuses a fence or the front matter, and prints only the changed range. It is
the default response to an MD013 or yamllint line-length failure, and the
cheapest way to settle a paragraph after any edit that changed a line's length.

**Add `--changed-only` when the paragraph is wrapped narrower than the cap.**
A plain rewrap re-flows a markdown block to 80, so a one-clause edit in a
paragraph wrapped at 60 becomes a 27- to 65-line diff. With the flag, the lines
above the block's first over-cap line keep their wrap and only that line to the
block's end re-flows.

**A comment block keeps its own width.** With no `--width`, a multi-line
comment block or docstring paragraph re-flows to its widest existing line,
never past the cap, so a module doc wrapped at 72 stays at 72. A blank
comment line between blocks is refused, naming the blocks above and below.

**Run it straight after the edit, before the lint.** Six sessions lost a lint
round or a commit to mdformat joining or splitting a code span, or realigning a
table, in a paragraph edited by hand. Two traps survive a rewrap. A code span
over about 60 characters cannot wrap, so move its content into prose. And
widening one table cell realigns the whole table, so the diff (and the "changed
on disk" notes) covers every row.

**Never place a line wrap inside an inline code span.** `mdformat`
rejoins a line break that falls between backticks, and the rejoined
line is then long enough for markdownlint to fail it on MD013 — so the
two hooks fight, and the fix→lint loop does not converge on its own.
One session ran `make lint` **15 times (≈9.1k)**, four of them the same
failure, before the cause was identified. The autofix-vs-violation rule
in `review-pr` handles the *response*; this is the *cause*, and it is an
authoring rule: keep an inline code span entirely on one line, and wrap
before or after it. If that makes the line unavoidably long, shorten the
prose around the span rather than breaking the span.

## Rust intra-doc links

Intra-doc links are gated: the `rustdoc` hook in
`cfg/pre-commit-lint.yml` runs the workspace doc build with
`-D warnings`, so a broken, private, or redundantly-targeted link fails
`make lint` and CI. Two authoring rules follow, and both exist because
the failure they prevent is **remote** — it surfaces somewhere other
than the file you edited.

**A doc comment on an IDL-captured item takes a code span, never an
intra-doc link.** Codama copies the text of a doc comment on an
`#[account]` struct, a field of an instruction's `Accounts`, or any
IDL-carried type verbatim into `sdk/rs/src/generated/`, where a path
that resolves in the program crate resolves to nothing. The gate
enforces it, but it fails pointing at a generated file you never
edited — which is exactly why the rule needs stating rather than
discovering.

It applies **only** to items the IDL actually carries, and
`programs/dropset/src/state/market/layout.rs` holds both halves of the
distinction about 200 lines apart, so copy from there rather than from
the rule alone. `MarketHeader.head` is IDL-carried, so its doc writes
`` `NULL_SECTOR` ``. `Vault::next` is not — `Vault` is a bytemuck slab
struct the IDL never sees — so its doc writes
`` [`super::NULL_SECTOR`] ``, a working link. Prefer the link wherever
the item is not IDL-carried: a code span there is a loss, not a
safeguard.

**Never satisfy the gate by widening an item's visibility.** Making a
private item `pub` does make a public-docs link to it resolve, but
visibility is API surface in every crate — and in a consensus-critical
one it is a trust surface as well. Either way it is a real change made
to settle a docs lint. Degrade the link to a code span instead, or
re-path it (`[`Self::method`]` for a sibling method,
`[`super::CONST`]` for a parent-module const) when a real path exists.

The same holds one layer down, in the **generated** SDK: when a copied
link resolves there but hits a private generated module, widening
Codama's output is the identical trade and is equally not the answer.
The fix belongs in the program's doc comment, which is the one place
that owns the text.

One gap worth knowing: the gate does not pass
`--document-private-items`, so a broken link inside a **private**
module's `//!` block is not checked. Keep those correct by hand.

## `file:line` citations are derived LAST

When a change edits a source file **and** a doc that cites `file:line`
inside it, derive every citation **once, after all source edits have
landed** — never interleaved. Treat a citation written before a later
edit to the same file as presumed stale, and re-derive it.

**Do not arithmetic it forward.** Computing a new line number from hunk
offsets is a plausible-looking way to be wrong: one adversarial
cross-check did exactly that and got **255** where the real value was
**252**, caught only because it was then re-derived with a search.

This is filed for correctness rather than tokens — the token cost is
about 1k. One session derived its citations **three times**: after the
initial change (`context.rs:92`); after a review fix rewrote a doc
comment above that field, moving it to 94 and silently invalidating the
written citation; and after a cross-check nit added one more line,
moving it to 95 and the struct's closing brace from 169 to 170. Both
citations written in the second pass were wrong again. The branch had
already found pre-existing citations stale by 7 lines on one file and 3
on another, and its own spec instructed a future auditor to re-derive
rather than trust — so shipping a freshly stale citation in the commit
that fixes stale citations would have been self-refuting.

It is structurally likely to recur, which is why it is a rule and not a
note: `review-pr` applies fixes after the lens fan-out **and** again
after the cross-check, so any branch touching both code and a
line-citing doc gets at least two shift opportunities.

(A lint hook parsing `path:line` out of `docs/**` is worth considering
if this recurs; it is not proposed now — the prose rule is cheap, and
untested tooling here would need its own accuracy story.)

## Never copy a claim out of an applied migration

An applied migration is **immutable**: the runner hashes the raw file
bytes and rejects any changed hash, so a shipped migration's text can
never be corrected — not even a comment. That makes prose inside a
migration a permanent anchor for whatever it said on the day it landed.

So a claim must have **one home, and it must be a mutable one**:

- **Don't copy a claim out of a migration into prose.** Reference the
  migration and state the **current** claim in the mutable doc, so a
  correction has exactly one place to land.
- **When a shipped migration's comment proves wrong**, record the
  correction in the schema doc (or the next migration's text) with a
  back-reference. Never restate the frozen version alongside it as
  though both were current.
- **Prefer a sidecar to a SQL comment** for anything expected to
  evolve. The fence-sidecar design chose separate files over in-SQL
  comments for exactly this reason, and it is the working precedent.

Three measured instances, two of them the same day. An asymmetry claim
documented in migrations 0003 and 0008 was copied into two prose docs;
the world it described was later corrected, the migrations could not be,
and the prose copies went stale silently. A liveness doc named a helper
a merged PR had retired. And migration 0009 states that a source writes
bars or ticks and never both — false for the coinbase source, whose
candle and ticker binaries share a source label deliberately — with the
correction stated in 0010 because 0009 cannot be touched.

A migration's immutability makes it the *least* authoritative statement
of current behavior, which inverts the usual instinct to trust the
schema.

## Spelling (cspell)

`cfg/dictionary.txt` is the **project-wide** spelling allow-list —
reserve it for terms that recur across the codebase. The rule: a word
belongs in `dictionary.txt` only if it appears in **≥ 2 files**. A term
used in just one file gets an inline escape in that file instead, by
comment style:

- Rust / TS / JS — `// cspell:word foo`
- Markdown — `<!-- cspell:word foo -->`
- YAML / TOML / shell — `# cspell:word foo`

The lone exception is a file that can't carry a comment (e.g.
`.json`), where the dictionary is the only option.

**A third placement exists for files whose BYTES are fixed by something
outside the repo: `ignorePaths` in `cfg/cspell.yml`, by path.** The two
placements above both assume the file can host an escape. That fails
when the file's exact bytes are the thing under test — adding a comment
would change them and break the check. The live case is
`brand-assets/token-icons/**`: committed issuer artwork stored
byte-for-byte as upstream serves it, audited for byte-identity against
that upstream by `.github/workflows/token-icon-audit.yml`. Three of
those files are SVG, so cspell reads their markup and flags attribute
values and a drawing tool's watermark — none of it this repo's
vocabulary, and none of it escapable in place.

Note this is **not** the can't-carry-a-comment exception: an SVG can
carry one perfectly well. The trigger is narrower — the bytes are
externally pinned — so keep it that way rather than reaching for
`ignorePaths` as a general convenience for an inconvenient file. The
other members of the class would be vendored or generated-and-diffed
artifacts under the same kind of byte-exact gate.

**A source file's doc comments are usage sites like any other.** The
≥ 2 files rule is framed around prose, so a term appearing in two Rust
module headers reads as "one file" or as not counting at all — it
counts. The same goes the other way: a `.rs` change that adds module
headers, item docs or long explanatory comments **is** a prose change
for spelling purposes, and gets the pre-flight below.

**cspell splits on hyphens and checks each part**, so a hyphenated
coinage is only as safe as its halves — `pre-empts` is checked as `pre`
plus `empts`, and fails on the second. Prefer an unhyphenated synonym
(`overrides`, `takes precedence over`) to adding a fragment to the
dictionary: a fragment is not a word, it would be a permanent entry
blessing a misspelling repo-wide, and the `--unique` sorter would keep
it alive.

**The dictionary is US-spelling by construction, so a British variant
fails by construction — and is never a dictionary candidate.** Both
halves of that are already true and the failure was still discovered
one word at a time: one session's lint failed on spelling in **two
separate rounds**, each surfacing three more `-our` / `-ise` variants.
So when a change authors much prose, run the spelling pre-flight once
before the first full round rather than finding them a round at a time:

```sh
python3 .claude/tools/run_quiet.py -- \
  python3 .claude/tools/lint_paths.py --prose
```

`--prose` runs only the cspell hook over this branch's changed files,
and takes **no arguments** — which is the mechanism, not a convenience.
The reason the full sweep kept winning is that it needed no arguments
while the prescribed narrow form needed a hook id and a path list; that
is the same asymmetry `--changed` exists to remove, one level down. What
it buys is *fewer failed rounds*, not narrower output — the scoped form
fails identically on an unknown word.

Sessions still skipped it, so the commit checkpoint now runs the same
hook itself: `commit_push.py` spell-checks the wholly staged files
after its fixers and refuses the commit naming every unknown word
(`--no-spell` skips it). The pre-flight stays for checking before a
checkpoint; the checkpoint makes skipping it cost one re-run of the
call, not a red lint round.

The failure is invisible until a full lint round-trip spends itself on
it, which is why this is worth stating rather than discovering. One run
wrote "it pre-empts every median and pair row below" into a Rust doc
comment and the matching sentence in a doc; `make lint` then failed on
two unknown words that appear nowhere in the source — `empts` and
`EMPTS`. The split survives case, and neither reported word can be
found by searching for the word actually typed: a reader diagnosing the
failure searches for `empts` and finds nothing. The same split hits any
`re-`, `pre-`, `non-` or `co-` coinage, and this repo's prose carries a
lot of them.

**Placement: one block at the top of the file, one word per line.**
All of a file's inline escapes go together in a single block at the
very top, never scattered beside each usage, and **each escaped word
gets its own directive on its own line** — never pack multiple words
into one comment. In **line-comment** files (Rust / TS / JS `//`, YAML
/ TOML / shell `#`) that's one directive per word on consecutive lines
with no blank lines between. In **Markdown** it's one
`<!-- cspell:word foo -->` per word, but mdformat inserts a blank line
between adjacent HTML comments, so the block is a blank-line-separated
stack of single-word comments — that's expected and stable, not drift.
"Top" means the first line, except where syntax forces something else
to lead: after a `---` YAML frontmatter block, after a `#!` shebang, or
after a leading module doc-comment / inner-attribute header. One known
place, one word per line, means a reader — and the audit — finds every
escape at a glance instead of hunting the file.

**Placing new words: use the helper, don't hand-loop cspell.** When a
diff introduces cspell-unknown words, don't iterate
`pre-commit run cspell` deciding dictionary-vs-inline by hand (that loop
has run ~20 round-trips and still slipped a word to CI). Ask
`.claude/tools/cspell_place.py`, which counts each word's spread across
the repo and prints the verdict per the ≥2-file rule — the dictionary
target, or the inline directive in the right comment style for the file:

```sh
python3 .claude/tools/cspell_place.py scan \
  --files path/to/changed.rs path/to/other.md
```

`scan` runs cspell to list the unknown words first (needs the cspell
CLI); `verdict WORD...` skips cspell and just places words you already
have.

The `cspell-audit` skill reconciles the dictionary against actual usage
**and** normalizes escape placement on these rules; run it when the
dictionary grows or escapes drift. Nothing runs it on a schedule.

## The dictionary's union merge

**The dictionary union-merges — don't resolve its conflicts by hand.**
One sorted word per line means two branches that each add a word collide
at the same line by construction, and with several worktrees live that
was a recurring tax paid for a conflict with no semantic content. So
`.gitattributes` gives `cfg/dictionary.txt` git's built-in
`merge=union` driver: git keeps both sides' lines instead of raising a
conflict. Being built into git, it needs no `merge.*.driver`
configuration, so any clone resolves an add/add collision the same way.
Union merge neither sorts nor de-duplicates, so the merged file can be
out of order with a word twice. Both of those heal, because the
`file-contents-sorter` hook runs with `--unique`. Be precise about
**when**, though: this repo does not install pre-commit as a git hook, so
healing happens at the next **`make lint`** that includes the file — not
at commit time, and not in the merge commit itself. That is still
fail-closed rather than best-effort, and it is CI that closes it: the
`Lint` job runs the hook set over `--all-files`, so `cfg/dictionary.txt`
is in scope on **every** PR whether or not the PR touches it, and the
hook is a fixer — it exits non-zero when it rewrites. An out-of-order
dictionary therefore cannot survive a PR at all. A local `make lint` is
the path-scoped counterpart, which is why the healing commit is whichever
one happens to include the file. Nothing breaks in the interim either — cspell
tolerates both states.

One divergence is **not** self-healing, and `--unique` cannot help:
union merge keeps a line the other side **deleted**, and an edit is a
delete plus an add, so it also keeps both spellings of a reworded word.
That is a live shape rather than a hypothetical, because `cspell-audit`
drops a word that has fallen to a single file — so such a removal,
merged against a nearby addition, can come back. It is accepted rather
than fixed: a resurrected entry only over-permits one spelling, and the
next hygiene pass re-detects it. Don't expect the sorter to catch it.

**When you do resolve this file by hand, check completeness
mechanically** — the linters here verify *sortedness*, and sortedness
survives dropping a line, so a resolution that lost one side's word
lints perfectly clean:

```sh
python3 .claude/tools/merge_completeness.py --path cfg/dictionary.txt
```

It reports how many lines each side added, how many survived, and
itemizes every apparent loss so each one is explained rather than
assumed. This is the dictionary's sharpest need because `merge=union`
makes the *deletion* case silent in the other direction too.

Union merge is sound here **only** because the dictionary is an
unordered set that happens to be stored sorted. Do not extend the
attribute to a file where a dropped, doubled, or reordered line changes
meaning.
The same reasoning is why the Makefile declares each target's `.PHONY`
beside its own rule instead of in one central sorted block — a sorted
list is a merge-conflict generator, so prefer a layout that has no
single insertion point over resolving the collisions it creates.
