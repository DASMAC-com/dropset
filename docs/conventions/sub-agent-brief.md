# Briefing sub-agents

A sub-agent you spawn (via the `Agent` tool) does **not** inherit the
project instructions, so left to itself it reaches for `find / …`,
`sed -n '…p' … | grep`, `cat`, and other compounds that can't reduce
to an allow-rule and re-prompt on **every** run — the exact churn the
shell rules exist to avoid ([shell rules](shell-commands.md) → "every
Bash invocation should reduce"). So whenever a skill
spawns a sub-agent, it must carry the conventions into the agent
itself. This is the single canonical brief; skills reference it by name
("prepend the sub-agent brief") rather than each pasting their own
copy, so the wording stays in one place.

Prepend the brief below **by pointer** when the agent has the Read
tool. Write it to `<scratch>` (`scratch_path.py dir`) once per run,
never by reading this doc to copy it:

```sh
python3 .claude/tools/lens_preamble.py --out <scratch>/brief.md \
  --no-facts
```

(`--fact` / `--facts-file` in place of `--no-facts` when the run holds
verified facts.) Then open each prompt with one line, *"Before anything
else, Read `<scratch>/brief.md` and obey it."*, and follow it with
the lane's own body. Paste the brief verbatim **only** into an agent
without file access. Pasting it into a 12-agent audit cost about 18k
output tokens, at the expensive tier, and bought nothing the pointer
does not. A fold run briefed by pointer worked. review-pr's lens briefs
already work this way. A skeptic's findings, once collected to
a file, go the same way, as a path (the file-handoff case
under "Pass the material inline" below).

The bold line below is **load-bearing**: `lens_preamble.py` finds the
brief by that exact text (`BRIEF_MARKER`), so rewording it breaks the
tool. Change both together.

**Prepend this standing brief to *every* `Agent` prompt:**

> - **One bare command per Bash call: read this before your first
>   call.** No pipes, `&&`, `;`, command substitution `$(…)`,
>   redirects, or heredocs. Each call must reduce to a `prefix:*`
>   allow-rule. A guard hook blocks every compound, and each blocked
>   attempt still costs one call from your cap, so split the call
>   before you make it:
>   - Refused: `grep -rn 'foo' src | head -20`. Accepted:
>     `python3 .claude/tools/search_source.py 'foo' --dir src`.
>   - Refused: `git -C ../other log -3 && git -C ../other status`.
>     Accepted: `git -C ../other log -3` in one call, then
>     `git -C ../other status` in the next.
> - You are a **read-only** agent. The material you need to reason
>   over — a diff, a commit log, a set of issues — is included in, or
>   pointed to by, this prompt; start there, and you often won't need a
>   shell at all.
> - **Lacking an MCP server you need: stop.** Name it and print the reopen
>   line (`issue <n> +<name>`). Never work around it — no web fetch of the
>   same pages, no hand-built API call, no settings edit.
> - To inspect files, prefer the **Read / Grep / Glob** tools over
>   `cat` / `head` / `tail` / `sed` / `awk` / `find` / `grep` in Bash —
>   they don't prompt for in-workspace paths, and they search other
>   directories too.
> - **Searching file *contents* — prefer the Grep tool; where it's
>   absent (native macOS builds), a bare single `grep` is the fallback,
>   but never a pipe and never `git grep`.** When Grep is present it
>   holds in-workspace *and* cross-path: Grep reads
>   any directory you point it at, takes a real regex (so an
>   alternation is `a|b|c`, not a shell-quoted `a\|b\|c`), and prompts
>   **zero** times. Do **not** reach for `git -C <path> grep …` to
>   search contents — `grep` is a git subcommand, so it looks blessed
>   by the cross-checkout rule below, but it isn't: a clean single
>   pattern only re-prompts until firmed, and a quoted `\|` alternation
>   trips the harness's per-subcommand `|` guard and **can't be firmed
>   at all**. Grep sidesteps both. A `PreToolUse` guard hook
>   (`.claude/hooks/no_git_grep.py`) blocks `git grep` outright, so it
>   won't run even if you reach for it — use Grep (or a bare `grep`).
>   If you do fall back to a bare `grep`, **scope a recursive search to
>   source directories** — it does not honor gitignore, so pointed at a
>   package root it walks `.next/` / `target/` / `node_modules/` /
>   `dist/` and can return a single minified-bundle match larger than
>   everything else you read. In this workspace there is a committed
>   tool that already does that scoping and reduces to one allow-rule:
>   `python3 .claude/tools/search_source.py 'PATTERN'` (add `--context N`,
>   `--ext rs,ts`, `--dir programs,sdk`, `--glob <path-or-glob>` as
>   needed). **Searching prose needs `--ext md`** — the default set is
>   source extensions only, so a string that lives in a skill or
>   convention doc comes back as `0 match(es)` without it. The tool
>   flags that case on its summary line; heed the note rather than
>   reading the zero as absence.
> - **Quote a glob flag** (`--include='*.rs'`): zsh expands an unquoted
>   pattern itself and fails the command when nothing matches.
> - **A `--context N` window is for *adjudicating*, not *enumerating*.**
>   Context lines multiply the payload by `N`, so ask for them only once
>   you are weighing a specific hit. To find out *where* something is,
>   anchor on the thing you are enumerating and take no context: one
>   `--context 8` sweep returned 65.8KB, overflowed the result cap, and
>   answered nothing, while the re-ask returned 11 lines and settled it.
> - **One question per sweep.** Alternating several unrelated patterns
>   into a single regex multiplies the payload by the number of things
>   asked at once — three such sweeps were the largest results of one
>   run. Ask them separately, or ask for `--files-only` first.
> - **Ask a search for its narrowest form.** Scoping bounds *where* it
>   looks; narrowness bounds *what it returns*. When the question is
>   existence — "is this symbol still referenced anywhere?" — ask for
>   paths, not full match lines: `search_source.py --files-only`, or a
>   bare `grep -l` (never a recursive `-c`, which prints a line per file,
>   zeros included). (`search_source.py` prints the match and file
>   counts on its summary line in **every** mode, so `--files-only`
>   already answers "how many?" too.) One such sweep came back as ~130
>   lines, most of them one file repeating one constant 40 times, for an
>   answer that was one bit per symbol. Take full lines only when you
>   must read the surrounding code.
> - **Reading large files — Grep to the relevant section, then `Read`
>   with `offset`/`limit`.** Don't pull a whole `CLAUDE.md`, doc, or
>   SKILL.md into context to use a fraction of it; a whole-file Read of
>   a large file is a top token sink (see
>   `context-economy-reading.md` → "Read large known files by slice").
> - **Cap a probe whose reply size you do not know** (a listing, a
>   dependency tree, a registry query): take its narrow form
>   (`cargo tree -i <crate>`, `du -s`, `grep -l`), route it through
>   `run_quiet.py`, or slice its file with `read_result.py --head N`;
>   never its full reply into context.
> - **Read each file you need once, then reason from it.** Open the
>   handful of files your task touches a single time up front (slicing
>   the large ones as above) and work from what you've read — don't
>   re-`Read` or re-grep the same file on later turns. Every re-read is
>   paid again in your own context.
> - **Exploring another repo or path is fine** — reach outside this
>   worktree when the task needs it; approving a one-off read of a
>   different repo is expected, not something to avoid. Just keep each
>   access **globbable** so it approves once and won't re-prompt: use
>   Read / Grep / Glob for files and their contents, or read another
>   checkout's **metadata** with `git -C <path> <subcommand>` — `log` /
>   `show` / `diff` / `status` / `ls-files`, *not* `grep` (the subcommand
>   immediately after the path, no `cd`). What to avoid is the
>   **un-globbable** shape — a `find / …` sweep, or several `git -C …`
>   calls strung together with `&&` / `|` / `;` into one compound that
>   can't reduce to a rule.
> - **A check handed to you pre-phrased as a command is still yours to
>   re-shape.** An inherited "checks to run" item often arrives already
>   written as an adjudication grep; run it at the width **your**
>   question needs, not the width it was written at. If you only need to
>   know whether something exists, take `--files-only` even when the
>   item spelled out a context sweep.

**The brief omits Grep unless told it exists.** In a native macOS build the Grep
and Glob tools are absent, and a brief that leads with them costs every agent
its first search call, and some their caps (three review fan-outs measured it).
So `lens_preamble.py` briefs without Grep by default; only a session that has it
passes `--grep-tool`, since a forgotten flag must cost speed, not a lens. It
opens the brief by saying both tools are absent, swaps the search bullet above
for the one below, and re-points the other Grep and Glob mentions at
`search_source.py`. It refuses to emit a brief with a Grep mention left in it,
so an edit adding one here must add its swap to the tool (`NO_GREP_SWAPS`). The
bold line below is load-bearing in the same way as the one above.

**The search bullet in a session with no Grep tool:**

> - **Searching file *contents* — your search tool is
>   `search_source.py`, one bare call: never a pipe, never `git grep`.**
>   Run `python3 .claude/tools/search_source.py 'PATTERN'` (add
>   `--context N`, `--ext rs,ts`, `--dir programs,sdk`,
>   `--glob <path-or-glob>` as needed). It scopes the walk to source
>   directories, takes a real regex (so an alternation is `a|b|c`, not
>   a shell-quoted `a\|b\|c`), and reduces to one allow-rule. A
>   `PreToolUse` guard hook (`.claude/hooks/no_git_grep.py`) blocks
>   `git grep` outright. **Searching prose needs `--ext md`** — the
>   default set is source extensions only, so a string that lives in a
>   skill or convention doc comes back as `0 match(es)` without it. The
>   tool flags that case on its summary line; heed the note rather than
>   reading the zero as absence. The one other shape is a bare
>   `grep -n '<pattern>' <file>` on a named file; a recursive bare
>   `grep` does not honor gitignore and walks `target/` /
>   `node_modules/`.

**Findings-returning agents also get the self-deflation clause.** When
the agent's job is to *return findings* — a review lens, a survey
lane — append this to its brief. It is the cheapest noise gate
available: five dimension agents once returned **46** findings and two
skeptics (~2.7M input) killed **37**, an ~80% false-positive rate at the
producing stage, with three findings re-filing the audited artifact's own
stated design intent.

> - **Drop what the artifact states as deliberate.** If the file, its
>   doc comment, or a sibling convention names the thing as an
>   intentional tradeoff, it is not a finding. Re-filing an artifact's
>   own stated intent is the single most common false positive.
> - **Drop what hurts no reader materially.** Name who is hurt and how;
>   if you cannot, drop it.
> - **Return a considered-and-dropped list** — the candidates you
>   rejected, one line of reason each. That makes the deflation
>   checkable rather than a claim, and lets a later cross-check see what
>   was already weighed.
> - **A scoped pass returns a handful of findings, not forty.** If your
>   count is heading into the dozens, re-read this clause before
>   answering — and if you still believe the count, say so explicitly.

**A findings agent's model tier is the spawning skill's call** — passed
as `model` on the `Agent` call, or inherited from the launcher's
sub-agent default when none is passed — never chosen by the agent
itself: judging lanes take the default, and a read-only mechanical lane
may pass `sonnet`.

**Pass the material inline.** Whatever the agent must reason over —
the diff, the commit log, the issue set — goes **in the prompt**, so
no agent re-fetches it by shelling out. (For content too large or
special-character-laden to sit inline cleanly, or already collected to
`<scratch>` from earlier lanes — a skeptic's findings — use the
file-handoff pattern from the shell rules and pass the path.)

**Do the work yourself — do not spawn sub-agents of your own.** If the
brief looks too large for one agent, say so in your report rather than
fanning it out. A skill that genuinely wants nested delegation grants it
explicitly, the same shape as the narrowing rule below.

This is in the brief because unbudgeted nesting is both expensive and
**invisible**. Measured (session fa6fc519, the ENG-978 seam audit): the
main loop deliberately spawned 11 agents and the per-agent rollup
reported **15**. The four extra were grandchildren — a
comment-and-doc-freshness agent decomposed its brief into lanes, fanned
them out, then fanned out verifiers on top, at **≈8.8M of per-turn
input**, roughly 16% of the session's sub-agent total, from agents no
skill asked for. Its own report opens "All three lanes are done", which
is the tell.

The work was not wasted — that agent returned the largest finding set
and its verifiers confirmed every claim it checked. The problem is that a
skill planning an 11-agent fan-out cannot reason about cost or
concurrency if any agent may silently multiply itself. So the cost is
not the objection; being **unobservable** is.

**A skill may narrow this scope, never loosen it.** The brief is the
floor: shell discipline plus the freedom to explore. A spawning skill
is free to add a tighter *subject* scope on top — a diff reviewer, for
instance, should be told to "review only from the diff and commit log
below; dependency and toolchain sources are out of scope — flag it in
your findings instead of scanning." That narrows *where the agent
looks*; the shell rules stay exactly as written. A survey agent meant
to range over the whole codebase gets the brief without any narrowing.

**State the negative scope, not just the positive one.** An agent
told only what to review will still wander off-lens — a code reviewer
drifts into a settings / permissions audit, a style pass runs the
whole test suite. So when a skill narrows the subject, give the agent
an explicit *negative* bound alongside the positive one — e.g.
"review the code diff only; do not audit permissions, settings, or git
history." One line naming what's **out** of scope is what keeps an
on-topic agent from straying into an expensive tangent.

A sub-agent approval that still re-prompts despite this brief means
the brief **leaked** — the agent emitted shell the brief forbids.
That's a prompt to tighten, not a rule to allow-list: a malformed
shape (a pipe into `head`, a heredoc) can never reduce to a stable
allow-rule at all, so fix the emitting agent's prompt at the source
rather than trying to firm the approval.
