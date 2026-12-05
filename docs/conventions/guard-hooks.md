# Guard hooks

Both `.claude/settings.json` (hook + permission wiring) and
`.claude/settings.local.json` (the per-machine allowlist) are
git-ignored — the repo *documents* how to configure your own Claude
Code, it does not push hooks or permissions onto a contributor or a CI
runner. So everything here is **opt-in**: a fresh worktree or
a new contributor gets none of it until they wire it into their own
local `settings.json`. That is the intended tradeoff — configuration is
the user's, not the checkout's.

The `$CLAUDE_PROJECT_DIR` variable used in the wiring below resolves to
the active checkout root, so the same `settings.json` block works in the
base repo and in every worktree.

**A committed guard is inert until it is wired.** Committing the script
is *not* the job — half of it is, and it is the half that leaves no
trace when the other half is missing. A guard with no `PreToolUse` entry
pointing at it never runs, while the repo goes on documenting it as a
protection; the script sitting there in `.claude/hooks/` reads as
evidence that it does. Two of the guards (below and in
`guard-hooks-edit-attribution-keys.md`) spent an unknown stretch
in exactly that state, discovered only when someone asked an unrelated
question about hook reach (2026-08-14).

Because the wiring is git-ignored, **CI cannot check this** — a PR
cannot install wiring and a CI runner has none to inspect. The check
therefore runs where the settings actually resolve, on the operator's
machine:

```sh
make hook-wiring
```

It names every committed **guard** hook that cannot fire, and **writes
nothing** — wiring a hook grants it the right to block tool calls,
which stays the operator's decision. The upkeep pass (`upkeep.py`, run
by the `schedule` launcher) runs it daily so the gap cannot re-open silently.

Its scope is the **guard** hooks — every `.py` under `.claude/hooks/`. The
iTerm2 tab-color scripts live in `.claude/scripts/` and their *wiring* is
outside it by design. What it does check for them is **pointer drift**: every
deployed `iterm-*` file (in `~/.claude/scripts/` and iTerm2's `AutoLaunch/`)
must be a link to its committed script in the base checkout, so it reports a
copy, a wrong or dangling link, a committed script never linked, and an
`iterm-*` file with no committed counterpart — each as a `DRIFT` line, exit 1.
With no `iterm-*` file in either folder the integration is "not deployed", not
drift; once either holds one, every target the deploy tool would link is
checked. The fix is `iterm_deploy.py --apply` (see `iterm-integration.md` →
"Deploying to `~/.claude`"); the check, like the rest, writes nothing.

**Wired is not the same as able to fire**, and the report separates
three ways a committed guard stays inert:

- `MISMATCHED` — wired under a `matcher` that never selects the tools
  the guard inspects, so it can never fire. This is the likeliest slip,
  because each guard's paste block below invites copying the compound
  guard's `Bash` block and swapping the script path — and
  `worktree_edit_guard.py` under `"matcher": "Bash"` is inert. The
  private-key guard spans `Bash` and the edit tools, so it is
  `MISMATCHED` until its matchers select **all** of them.
- `MISDIRECTED` — the command's script path resolves to nothing.
- `UNWIRED` — nothing points at it. A script merely *mentioned* in an
  argument is not wiring, so a guard disabled by commenting it into an
  `echo` reports `UNWIRED` rather than reading as protected.

All three used to report `wired`. The path *spelling* stays loose on
purpose (absolute, relative, or through a variable are all valid), so a
path this check cannot resolve is given the benefit of the doubt — the
narrowing is only where the answer is knowable.

A further line, `DENY-MISSING`, is about no guard script: it names a
private-key or inline-code `permissions.deny` rule that is in no
settings file (see `guard-hooks-edit-attribution-keys.md` → "The
private-key guard hook" and "The inline-code deny rules"), and exits 1
the same way.

## Wiring fails open

A guard that **can** fire must also be able to **stop** firing when
its script is gone. `python3 <missing path>` exits **2**, the very
code a `PreToolUse` hook blocks with, so a bare
`python3 "$CLAUDE_PROJECT_DIR/.claude/hooks/…"` wiring blocks **every**
call the moment `$CLAUDE_PROJECT_DIR` names a removed worktree — Bash
(a bare `printenv` included), `Write` and `Edit`, memory saves with
them — leaving the session only Read and MCP. That happened after a
close removed its worktree and the operator then asked for follow-ups
to be filed. The script layer catches slips (see "The
destructive-command guard hook" below) and the private-key guard's
boundary is its deny rules, so a missing script must not brick a
session.
Every paste block below and in `guard-hooks-edit-attribution-keys.md`
therefore probes the path first:

<!-- markdownlint-disable MD013 -->

```sh
test -f "$CLAUDE_PROJECT_DIR/.claude/hooks/<guard>.py" || { echo 'guard script missing: failing open' >&2 ; exit 0 ; } ; python3 "$CLAUDE_PROJECT_DIR/.claude/hooks/<guard>.py"
```

<!-- markdownlint-enable MD013 -->

The `echo` to stderr is the message saying why the guard stood down; a
bare `|| exit 0` and `[ -f … ]` are accepted too, so long as the probe
names the same path the command runs and the message does not (the
check reads up to that path for the `exit 0`). A
wired guard whose reference lacks it reports `FAIL-CLOSED` and exits
1 — it fires today, but it is the brick waiting for a removal. The
private-key guard's `permissions.deny` rules hold with no script
running, so its failing open leaves that layer in force. The close
tools still treat removal as the end of shell access (`post-merge`'s
close question says so), since an operator's wiring may predate this.

The upkeep pass calls `hook_wiring.py` directly rather than this `make`
target, since it is a Python tool composing other tools. The `make`
target is the operator-facing spelling. Both
run the same check — don't collapse them into one.

## The compound-shell guard hook

The [shell-commands](shell-commands.md) conventions are enforced
**mechanically**, not just by convention. A `PreToolUse` Bash hook
(`.claude/hooks/no_compound_bash.py`) inspects each Bash command before
it runs and **blocks** any that contains an unquoted shell compound /
redirect operator — a pipe, `>`, `<`, `;`, `&&`, `||`, `&`, a backtick,
or `$(` — telling the model to split the call and use the Write / Read /
Grep tools instead. The scan is **quote-aware**: an operator inside a
single- or double-quoted string (a commit message's `;`, a regex's `|`)
is legitimate text and passes; command substitution (`` ` `` and `$(`)
is caught even inside double quotes, mirroring real shell. The guard
fails *open* — any payload it can't parse is allowed — so it never
wedges a session.

**Escape hatch.** A genuinely-unavoidable compound (rare) is let
through by adding the literal marker `#compound-ok` as a genuine
**unquoted comment** — it works mid-command, but only at a word
boundary, so a quoted or embedded occurrence (grepping for the literal
string, say) can't silently disable the guard. Reach for it only when
the work truly can't be split.

**A marked bypass is visible in the transcript, and that is all.** This
used to say the marker makes the bypass "auditable", which overstated
it in the one direction that matters: the marker records the bypasses that
*use* it, and a scan that finds nothing leaves no trace at all. Read the
transcript as evidence of a deliberate compound, never as a log of
everything the guard let through.

### Wiring the compound-shell guard

The guard **script** (`.claude/hooks/no_compound_bash.py`) is committed,
but its `PreToolUse` **wiring** is not. To turn the guard on, add this
`PreToolUse` hook to your `.claude/settings.json`:

<!-- markdownlint-disable MD013 -->

```json
{
  "hooks": {
    "PreToolUse": [
      {
        "matcher": "Bash",
        "hooks": [
          {
            "type": "command",
            "command": "test -f \"$CLAUDE_PROJECT_DIR/.claude/hooks/no_compound_bash.py\" || { echo 'guard script missing: failing open' >&2 ; exit 0 ; } ; python3 \"$CLAUDE_PROJECT_DIR/.claude/hooks/no_compound_bash.py\"",
            "statusMessage": "Checking for compound shell",
            "timeout": 10
          }
        ]
      }
    ]
  }
}
```

<!-- markdownlint-enable MD013 -->

Baseline permission allow-rules (the `Bash(prefix:*)` globs the shell
rules produce) go in the same file, or in `settings.local.json` — the
`.claude/tools/allowlist.py` tool maintains the local allowlist for
you. See
"How settings files resolve across worktrees" below for *which* file a
worktree session actually reads and writes: it is one shared file, not
a per-worktree copy.

## How settings files resolve across worktrees

**`.claude/settings.local.json` is one shared file, resolved through
worktrees to the main checkout.** Per the official Claude Code docs
(`settings.md`, `permissions.md`, `worktrees.md`), it is read **and
written** "at the root of the git repository, resolved through
worktrees to the main checkout". So:

- A worktree checkout carries **no settings file of its own** — verify
  with `ls .claude/settings*` in any worktree, which returns nothing.
  (`ls .claude/` is *not* the check: the `hooks`, `scripts`, `shell`,
  `skills` and `tools` trees are tracked, so they are present in every
  worktree and that listing is far from empty. A useful consequence —
  because the guard **scripts** are tracked, a hook command spelled
  with `$CLAUDE_PROJECT_DIR` resolves inside a worktree too.)
- A **"don't ask again" approval inside a worktree session saves to
  the main checkout's file**, and is therefore live in every other
  worktree immediately.
- The `hooks` key resolves the same way. **Guard hooks wired in the
  main checkout's `settings.local.json` do fire in worktree
  sessions** — verified 2026-08-14 by controlled probe: a worktree
  with no settings file of its own, whose only wiring was the base
  repo's, had a deliberate `echo a && echo b` blocked by
  `no_compound_bash.py`.

**Both repo-scoped files resolve this way**, not just the local one. The
controlled probe above exercised `settings.local.json`, which is what
the bullets describe; `.claude/settings.json` is repo-scoped by the same
documented mechanism, and `hook_wiring.py` reads both from the base
checkout on that basis. Worth stating explicitly, because a reader who
sees evidence only for the `.local` file may reasonably assume the plain
one behaves differently.

`permissions.md`'s line about settings keys loading from the cwd's
`.claude` with "no parent-directory fallback" describes **directory
nesting** — it does not override worktree-to-main-checkout resolution,
which is a distinct, explicitly documented mechanism.

**This corrects a superseded model.** An earlier version of this doc
claimed a worktree "does not inherit the base repo's copy
automatically" and that a firming sweep was what propagated it.
That was wrong: there is nothing to propagate, because there is only
one file. Two consequences follow:

- A worktree-plus-base **dual-write is redundant by design** — the
  worktree write already lands in the main checkout's file, which is why
  `allowlist.py` resolves that one path rather than writing twice.
- "User scope is the only thing a fresh worktree inherits" is
  **false**. The real criterion for putting a rule in
  `~/.claude/settings.json` is **cross-*repo* portability** — a rule
  you want in *other* projects too — not worktree inheritance.

What a fresh worktree genuinely lacks is anything *untracked and
per-directory*: `frontend/node_modules`, `frontend/.env.local`, and
`infra/localnet/secrets.local.env`. Those are `init-pr`'s job, and are
unrelated to settings resolution.

The last of those is worth calling out, because the resolution rule
above does **not** cover it. The secrets enclave's operator file is a
plain per-checkout path — nothing resolves it back to the main checkout
— so a fresh worktree has none, and `make collectors-up` there brings
up the keyless feeds and warns that it is skipping the keyed venues.
`init-pr`
symlinks it from the base repo (`init_pr_branch.py --link-env`,
reported as `secrets_env_link`), which is what gives that file the
resolution `settings.local.json` gets for free. Do not generalize from
one to the other.

### Which guards are actually wired

Reach was never the problem — **wiring** is. All **six** guard scripts
are committed under `.claude/hooks/`, but a script only runs if a
`PreToolUse` entry points at it, and a committed-but-unwired guard is a
documented protection that does not exist. That has happened: on
2026-08-14 the main checkout wired **only** `no_compound_bash.py`,
leaving the **two** other guards that existed then inert — including the
worktree edit-path guard, which exists specifically for worktree
sessions. (`no_destructive_bash.py` is newer than that incident, which
is why the count here is two and not three; the inventory in
`local-integrations.md` is six as of today.) Wire the ones you want using
the blocks in each guard's section below and in
`guard-hooks-edit-attribution-keys.md`.

**This doc states no per-guard wiring status, deliberately.** The
paragraph above is history — the incident that prompted the check — not
a claim about your machine. Wiring lives in a git-ignored file and
changes the moment someone edits it, so any status written here would be
stale on arrival, and a stale present-tense claim paired with a note not
to believe it carries less than nothing. The single statement of current
state is the check itself:

```sh
make hook-wiring
```

**Every guard stays on under auto mode**, not only the private-key
rules: the classifier approving a call is never a reason to remove a
guard's wiring.

## The guards' shared shell tokenizer

A guard's shell parse is **best-effort**: a model of the bash an agent
actually types, not bash itself, and every guard here treats it as the
loud first layer, never the last. The quote-aware parse lives once, in
`.claude/hooks/_shell_tokens.py` — a raw pass (comments, `$'…'`, live
versus literal substitutions), one lex with newline as a separator, glued
operators split, commands segmented and unwrapped past wrappers to the
argv that runs — pinned directly by
`.claude/tools/tests/test_shell_tokens.py`, and end to end by the
private-key guard's case table and the git-grep guard's self-test. A
heredoc body is scanned as shell even under a quoted delimiter: a false
block, never a missed command.
It came out of the private-key guard after four adversarial rounds each
found a real quoting misread, so **a new guard imports it** rather than
re-deriving bash quoting under review. The leading underscore keeps it
off the [wired-guard report](#which-guards-are-actually-wired); a guard
importing it keeps its fail-open contract at that boundary, a failed
import (missing, or raising at import) disabling only its parse-driven
checks.

The private-key and git-grep guards use it. Three guards keep their own
parse, since none is a drop-in and each would move a pinned verdict:
the compound-shell guard (a character scanner whose findings are the
operators themselves), the destructive-command guard (a regex
classifier over inert-span masking), and the AI-attribution guard
(it reads message *values* per logical line, and skips a line that
does not lex where the shared parse scans it word by word). Move one
onto it when it is next reworked.

## The git-grep guard hook

The [shell-commands](shell-commands.md) rule "never `git grep`" is also
enforced **mechanically**. A `PreToolUse` Bash hook
(`.claude/hooks/no_git_grep.py`) inspects each Bash command and
**blocks** any that runs `git grep` — including `git -C <path> grep`,
`git --no-pager grep`, `git -c core.pager=cat grep`, `--flag=value`
global-option variants, and a `git grep` that follows a shell control
operator (glued or spaced), a newline, a wrapper (`env`, `sudo`,
`xargs`), or inside a live substitution or `-c` payload. It nudges the
model to the **Grep tool** (or a bare `grep` where Grep is absent). The
scan is the [shared tokenizer](#the-guards-shared-shell-tokenizer), so
quoted text (a commit message) and a single-quoted `$(…)` pass. A
`git grep` whose quoting never closes still blocks, and so does one in a
heredoc body. The guard fails *open* only on an unreadable hook payload
(bad JSON), a tokenizer that does not import, or an internal error, so
it never wedges a session.

Why a guard beats allow-listing `git grep`: a plain `git grep foo`
re-prompts until firmed, and a quoted `\|` alternation trips the
harness's per-subcommand `|` guard so it **can't be firmed at all** —
allow-listing would leave the alternation broken and might *increase*
`git grep` use. The Grep tool sidesteps both (real regex, cross-path,
zero prompts), so — unlike the compound guard — this hook has **no
escape hatch**.

That is deliberate, not an oversight, but it does cost one real
capability: **revision-scoped** content search, which the Grep tool
structurally cannot do. The full adjudication — why a rev-vs-pathspec
carve-out can't be made guard-safe, the indirect workarounds
(`git log -S` / `-G`, `git show <rev>:<path>`, a throwaway
`git worktree add --detach` plus the Grep tool), and the pre-registered
trigger for building a tool instead of a carve-out — is in
[shell-commands](shell-commands.md#why-the-git-grep-ban-stays-absolute).

### Wiring the git-grep guard

Like the compound guard, the **script** (`.claude/hooks/no_git_grep.py`)
is committed with a built-in self-test —
`python3 .claude/hooks/no_git_grep.py --self-test` — but its
`PreToolUse` **wiring** is not. It shares the `Bash` matcher with the
compound guard, so add its `command` entry alongside that guard's under
the same matcher (matching `PreToolUse` hooks all run, order-independent):

<!-- markdownlint-disable MD013 -->

```json
{
  "hooks": {
    "PreToolUse": [
      {
        "matcher": "Bash",
        "hooks": [
          {
            "type": "command",
            "command": "test -f \"$CLAUDE_PROJECT_DIR/.claude/hooks/no_compound_bash.py\" || { echo 'guard script missing: failing open' >&2 ; exit 0 ; } ; python3 \"$CLAUDE_PROJECT_DIR/.claude/hooks/no_compound_bash.py\"",
            "statusMessage": "Checking for compound shell",
            "timeout": 10
          },
          {
            "type": "command",
            "command": "test -f \"$CLAUDE_PROJECT_DIR/.claude/hooks/no_git_grep.py\" || { echo 'guard script missing: failing open' >&2 ; exit 0 ; } ; python3 \"$CLAUDE_PROJECT_DIR/.claude/hooks/no_git_grep.py\"",
            "statusMessage": "Checking for git grep",
            "timeout": 10
          }
        ]
      }
    ]
  }
}
```

<!-- markdownlint-enable MD013 -->

## The destructive-command guard hook

The two guards above check shell **form**; the worktree guard
(`guard-hooks-edit-attribution-keys.md`) checks edit **path**. None checks
command **danger**, and that is the failure discovered latest and most
expensively — a recursive delete or a force-push is noticed after it has run.

`.claude/hooks/no_destructive_bash.py` closes that gap in **two
tiers**:

- **ASK** — a recursive force-delete (`-r` or BSD `-R`), a force-push
  (flag-first, flag-last, or a `+src:dst` refspec), a hard reset, a
  `git clean` that removes untracked files, destructive SQL (`DROP`,
  `TRUNCATE`, a `DELETE` with no `WHERE`), a docker prune or volume
  removal, a forced branch delete. Blocked with a message naming what
  tripped, and **overridable** with the literal marker
  `#destructive-ok` in the command — so a deliberate one stays
  possible and stays auditable in the transcript.
- **DENY** — a very small catastrophic set that **no marker lifts**: a
  recursive delete of `/`, `~`, `$HOME`, or the home directory's
  absolute path (bare, trailing-slash or globbed; force flag or not),
  a force-push to the default branch in any of its spellings, and the
  two environment denies below. An
  `rm` being run — at command position (a line start, a control
  operator, `(` / `$(` / a backtick, a `case` or function `)`, then
  `{`, `!` or `if` / `then` / `do` / `else` / `elif` / `while` /
  `until`, past wrappers like `sudo -u root` or `env FOO=1`), including
  at a command position inside the quoted `-c` payload of a shell that
  is itself at command position — denies with the target among any of
  its operands. Prose — a line of a quoted message, or the body of a
  heredoc not fed to a shell — gets only the flags-only shape; a
  command substitution inside double quotes is not prose, since it
  runs.
- **DENY, the bare environment dump** — `env`, `printenv`, `export` or
  `export -p` with no variable named, `set` with no arguments, or
  `declare` / `typeset` with no name (a `-f` / `-F` function listing
  passes). The session environment carries the session secrets, and a
  dump puts every one of them in the transcript, where the only remedy
  is rotating each (the measured instance forced three). The message
  points to one bare `printenv <NAME>` per variable. Parsed with the
  shared tokenizer, so a dump behind a wrapper, in a pipeline
  (`env | grep X`), with an fd redirect (`2>&1`), in a `-c` or `env -S`
  payload, a shell-fed heredoc or a command substitution is still one;
  `env FOO=1 <cmd>`, a named `printenv NAME` (a session secret
  excepted, below) and a prose heredoc body (a commit message line
  reading `env`) pass. The same deny covers the
  printers not named for it, since a guard keyed on the builtins alone
  let a `make -p -n` through to dump a session's secrets: `make -p` /
  `--print-data-base` (a `p` in a short-flag cluster ahead of any
  value-taking flag, behind a wrapper or `run_quiet.py --`), `ps`
  showing environments (BSD `e`, macOS `-E`), any command naming a
  `/proc/<pid>/environ` file as an argument or input redirect, and a
  `python -c` / `node -e` program using `os.environ` / `process.env`
  whole, a loop of variable-key reads included. A literal named read
  (`os.environ["X"]`, `process.env.X`), `.keys()`, a bare
  `for k in os.environ`, `Object.keys(process.env)` and an `env=` /
  `env:` hand-off to a child process pass; other names-only spellings
  (`sorted(os.environ)`) and the copy-then-modify idiom
  (`env = os.environ.copy(); …`) are denied. A script file, a
  heredoc-fed interpreter, one behind `uv run`, a runtime-native object
  (`Deno.env`) and a `MAKEFLAGS=p` spelling are not inspected.
- **DENY, a named read of a session secret** — `printenv` naming
  `LINEAR_API_KEY`, `GITHUB_MCP_PAT` or `AWS_BEARER_TOKEN_BEDROCK`, or
  a `$NAME` / `${NAME…}` word of one handed to `echo`, `printf` or
  `print`, through the same wrappers, pipelines and payloads. A named
  read prints the secret into the transcript as surely as a dump. The
  message points to `test -n "$NAME"` for a presence check; `printenv`
  on every other name passes, since the filing skills read the Linear
  ids that way. Quotes are stripped before the match, so a
  single-quoted literal (`echo '$LINEAR_API_KEY'`) is refused too; a
  script, a here-string or a name reached through another variable is
  not inspected.

Every git rule matches through git's global options, so
`git -C <path> push --force origin main` is the same deny as the bare
spelling.

**Two places the coverage is deliberately narrow, so it is not
over-read:**

- **Destructive SQL is recognized only when a SQL client is named on
  the same line** (`psql`, `mysql`, `sqlite3`, `sqlx`, `pg_dump`,
  `cockroach`, `clickhouse`). Un-gated, the patterns matched ordinary
  English and blocked ordinary commit messages: a subject line of
  `Drop table borders` tripped it. A guard that blocks `git commit` is
  a guard that gets turned off, the worse security outcome. The cost is
  that a
  heredoc or a piped `echo … | psql` puts the keyword on a different
  line from the client and is not seen; two of those three shapes are
  already barred by the compound guard.

- **`git clean` is exempted only by a real dry-run flag** — a short
  cluster containing `n`, or `--dry-run`. A looser test read any flag
  containing an `n` as a preview, so an ordinary
  `--exclude=node_modules` made a real `git clean -fdx` look like a dry
  run and go unclassified. This is the failure mode to watch for across
  this whole file: **a false-positive fix opening a real hole.**

- **A quoted argument is treated as data only for a small allowlist of
  read-only search programs** (`grep`, `rg`, `search_source.py` and
  friends). A read-only search whose *pattern* contained `rm -f` was
  denied as a recursive force-delete: the `rm` inside the quoted pattern
  paired with the `-f` in it and the `r` in a later `--dir` flag to
  satisfy both lookaheads. The command deleted nothing.

  The allowlist is the whole safety argument, and the scope is why this
  is not the hole the bullet above warns about. Suppressing *every*
  quoted match would pass `bash -c "rm -rf /"` and `sh -c '…'`
  straight through, because there the quoted text genuinely *is* shell;
  it would also break the deny tier, whose catastrophic targets are
  matched in their quoted forms (`"$HOME"`, `'$HOME'`) on purpose. Only
  the command **name** inside an argument to a search tool is ignored,
  and only the match's start position is tested — so an unquoted
  destructive command sharing a line with a search still classifies. An
  unterminated quote contributes no quoted span, deliberately: this
  filter can only ever suppress, so a stray quote must not become a way
  to hide a command behind it.

  **The force-push patterns widen that allowlist to prose commands** —
  `git commit` / `tag` / `notes` (with only `-C <path>` before the
  subcommand, since `-c core.editor=…` runs the message file),
  `gh pr` / `issue` / `release` / `api`, and `echo` — not `printf`,
  whose zsh `-v` evaluates a subscript. A commit message that merely
  quoted a push to `main`
  hit the deny tier, so the only way through was rewording it. Quotes are
  tracked over the whole command, so a multi-line message's body lines
  are covered too. The gate is an allowlist of prose **subcommands**, not
  a test of whether `git` sits at command position. A position test
  would have to enumerate every executor that runs its unquoted argv
  (`ssh`, `timeout`, `xargs`, `find -exec`) and fails open on a missed
  one, while a missed prose command only fails closed.

  **Both carve-outs trust quote tracking only on PLAIN quoting**, and
  that test is a character allowlist too (`plain_quoting`). Outside the
  quotes a command may use only letters, digits, whitespace and
  `./:=@%+,-`. Inside double quotes the only `$` allowed is a plain
  `$NAME` / `${NAME}`, with no backtick or backslash. Every quote must
  close. Anything else, and nothing is suppressed. A denylist of
  dangerous constructs lost three rounds of adversarial review in a row:
  substitutions, quotes nested in an expansion, an escaped brace, zsh's
  `=(…)` and glob qualifiers, a heredoc, and `$'…'` each either ran a
  quoted string or made a wrongly paired quote hide a real push on a
  later line. A construct nobody has thought of yet now fails closed.
  `eval`, `xargs`, `source` and `sh` / `bash` / `zsh` outside the quotes
  disable suppression as before.

Two implementation notes worth keeping, because both were found by the
script's own self-test rather than in review:

- **The tier is decided before the marker is read.** Reading the
  escape hatch first would hand the deny tier an override. The
  self-test pins this.
- **The command is classified with its trailing comment removed.** A
  shell comment is inert, so this is faithful — and it closes a real
  bypass: the deny patterns anchor the target path at end-of-command,
  so `rm -rf / #destructive-ok` failed to match deny, fell through to
  ask, and was then lifted by the very marker deny must ignore.
- **Lines are classified one at a time, but a trailing backslash is
  collapsed first.** Newline is a command separator, so a multi-line
  payload is several commands and must not be matched as one blob —
  except after a `\`, where the newline is *not* a separator and
  splitting on it cut `rm -rf \` away from its `/` target, dropping a
  deny to a liftable ask.

**It is a best-effort advisory stop, not a policy boundary.** It
matches patterns over one command string; it is not a sandbox, and an
unusual spelling gets through. Its job is to catch the slip, and it is
worth having on exactly that basis.

Self-test: `python3 .claude/hooks/no_destructive_bash.py --self-test`.
Wire it under the same `Bash` matcher as the two above:

<!-- markdownlint-disable MD013 -->

```json
{
  "type": "command",
  "command": "test -f \"$CLAUDE_PROJECT_DIR/.claude/hooks/no_destructive_bash.py\" || { echo 'guard script missing: failing open' >&2 ; exit 0 ; } ; python3 \"$CLAUDE_PROJECT_DIR/.claude/hooks/no_destructive_bash.py\"",
  "statusMessage": "Checking for destructive commands",
  "timeout": 10
}
```

<!-- markdownlint-enable MD013 -->
