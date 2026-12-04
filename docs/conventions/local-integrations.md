<!-- cspell:word zshrc -->

<!-- cspell:word isabs -->

<!-- cspell:word venv -->

<!-- cspell:word repoint -->

<!-- cspell:word Zchecksum -->

# Local integrations

This doc covers the **user-local Claude Code configuration** the repo
*documents but does not commit*: the compound-shell guard hook, the
git-grep guard hook, the worktree edit-path guard hook, the
destructive-command guard hook, the AI-attribution guard hook, the
private-key guard hook and its permission deny rules, the iTerm2
tab-color integration, the shell setup they lean on, the session
secrets, the cargo pool, and driving a headless browser — each its own
`##` section below. None of it is enforced on a checkout.

**One exception, and it is new:** the **session helpers** (their own
`##` section: the verb table, architect sessions, the login gates,
substrate, the model tiers and the rest of the verb family) are
*committed*, at `.claude/shell/init.zsh` — the shell profile keeps only
a one-line `source` of them, and only their 1Password coordinates stay
untracked. See "Session helpers" below for why that half moved into the
repo while everything else here stayed out of it.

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
evidence that it does. Two of the guards below spent an unknown stretch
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

Its scope is the **guard** hooks — every `.py` under `.claude/hooks/`.
The iTerm2 tab-color scripts live in `.claude/scripts/` and their
*wiring* is outside it by design. What it does check for them is
**pointer drift**: every deployed `iterm-*` file (in `~/.claude/scripts/`
and iTerm2's `AutoLaunch/`) must be a link to its committed script in
the base checkout, so it reports a copy, a wrong or dangling link, a
committed script never linked, and an `iterm-*` file with no committed
counterpart — each as a `DRIFT` line, exit 1. With no `iterm-*` file
in either folder the integration is "not deployed", not drift; once
either holds one, every target the deploy tool would link is checked. The fix is
`iterm_deploy.py --apply` (see "Deploying to `~/.claude`" below); the
check, like the rest, writes nothing.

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
settings file (see "The private-key guard hook" and "The inline-code
deny rules" below), and exits 1 the same way.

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
Every paste block below therefore probes the path first:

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
is why the count here is two and not three; the inventory above is
six as of today.) Wire the ones you want using
the blocks in each guard's section below.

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

The two guards above check shell **form**; the worktree guard below
checks edit **path**. None checks command **danger**, and that is the
failure discovered latest and most expensively — a recursive delete or
a force-push is noticed after it has run.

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

## The worktree edit-path guard hook

In a worktree session the build and tests run against the *worktree*
checkout, so editing a file through its **base-repo absolute path**
(`/…/dropset/foo.rs`) instead of the worktree path
(`/…/dropset/.claude/worktrees/<tag>/foo.rs`) writes to a copy the
worktree build never sees — a new test "doesn't appear," a fix "doesn't
take," and the slip surfaces only after a wasted rebuild. It is a
recurring, expensive mistake. A `PreToolUse` guard
(`.claude/hooks/worktree_edit_guard.py`) catches it at the tool call:
when the active checkout is a worktree and a **file-mutating** tool
(`Edit` / `Write` / `MultiEdit` / `NotebookEdit`) targets a base-repo
absolute path, it **blocks** and names the worktree-local path to use
instead.

A `Read` of a base path is wasteful, not corrupting, so it gets an
**advisory** tier, never a block: when the worktree holds the same file,
the guard lets the read run and hands the model a one-line "read the
worktree copy" note (`additionalContext`). A deliberate read of the base
copy is sometimes the point. The slip costs both copies: a session that
read a tool file at the base path, then had its Edit refused there,
re-read the same regions at the worktree path, and the first copy could
have diverged from the file it edited. A sibling worktree, a base-only
file and the base settings files get no note.

Two carve-outs pass through: the base `.claude/settings.json` /
`settings.local.json` files (which `allowlist.py add` writes on
purpose), and the env escape `ALLOW_BASE_REPO_EDITS` for a rare
deliberate base edit. The escape needs an **explicit affirmative** —
`1`, `true`, `yes` or `on`. It used to test the variable for mere
truthiness, which disabled the guard for `0`, `false` and `no`, the
spellings someone reaches for believing they are turning the escape
*off*.

The guard fails *open* — a missing field or parse problem is allowed —
so it never wedges a session. Genuinely **relative** paths are always
allowed, since they resolve against the worktree cwd and so cannot be a
stray base edit.

**A `~`-spelled path is not one of those**, and used to be treated as
one. A tilde fails `os.path.isabs`, so it fell into the relative-path
allowance — while the harness itself expands `~` and performs the edit,
making a tilde-spelled base-repo path both accepted by `Edit` and waved
through by the guard, i.e. exactly the slip this exists to stop. Paths
are now expanded before the absoluteness test.

Like the compound guard, the **script** is committed with a built-in
self-test —
`python3 .claude/hooks/worktree_edit_guard.py --self-test` — but its
`PreToolUse` **wiring** is not committed. To turn it on, add to your
`.claude/settings.json`:

<!-- markdownlint-disable MD013 -->

```json
{
  "hooks": {
    "PreToolUse": [
      {
        "matcher": "Edit|Write|MultiEdit|NotebookEdit|Read",
        "hooks": [
          {
            "type": "command",
            "command": "test -f \"$CLAUDE_PROJECT_DIR/.claude/hooks/worktree_edit_guard.py\" || { echo 'guard script missing: failing open' >&2 ; exit 0 ; } ; python3 \"$CLAUDE_PROJECT_DIR/.claude/hooks/worktree_edit_guard.py\"",
            "statusMessage": "Checking file target",
            "timeout": 10
          }
        ]
      }
    ]
  }
}
```

<!-- markdownlint-enable MD013 -->

The `Read` in the matcher turns on the advisory tier; a wiring without
it keeps the block and simply never advises.

## The cycle-due hook

The scheduler and the curator cycle when `plan_cycle.py check` reads
`due` (the `schedule` skill's "Cycling"). The skills once ran that
check only at an idle point, and a curator that went batch to batch
all day reached none: the check never ran and the harness compacted
the session instead. A compacted session works from a summary, where a
cycled one warm-boots from the Planning document and the board, and
afterwards `check` reads the shrunken prefix, so it cannot even show
the cycle it missed.

The check therefore lives in a hook, which a session that never idles
cannot skip (`.claude/hooks/cycle_due.py`). Prose would have to name
every busy-path point (before each batch ask, after each filing, at
each dispatch) and would still be skipped by a session that is not
reading its skill at that moment. The hook:

- After **every tool call** (`PostToolUse`) and **every arriving
  message** (`UserPromptSubmit`), runs `plan_cycle.nudge` — `check`
  without the whole-transcript session price — and on `due` hands the
  model a `cycle due` line as `additionalContext`, once per crossing:
  again one snooze step past it, re-armed by a snooze, and re-armed
  when the prefix falls back under the threshold (a compaction keeps
  the session id). Every filing and dispatch after the crossing comes
  after the line.
- **Before an ask** (`PreToolUse` on `AskUserQuestion`), withholds
  every ask while the session is due and has recorded no hold of its
  own (`plan_cycle.ask_gate`), the same line its reason. Context alone
  is not enough: the line can be spent on an earlier call, and the
  transcript only shows a crossing once the call that crossed has run,
  so a crossing call that *is* the batch ask would land a call late.
  The hold (`hold` bare when no sender is live) opens the gate for the
  cycle ask, and a snooze ends the due.
- On a **compacted start** (`SessionStart`, `source: compact`), hands
  the model the defect line: a cycling verb that compacted says so to
  the operator in that turn, then cycles. `SessionStart` does not say
  which kind of compaction it was, so `PreCompact` records its
  `trigger` for the start to read: a `manual` one is the operator's
  lever and gets no line, an `auto` one is the defect.
- On a **fresh start** (`startup` / `resume`) with senders held by
  another session — the replacement's first boot — hands the model the
  release line. The hold records the holding session's id, so a resume
  of that session itself (a crash before `cycle`, a refused relaunch)
  gets no release but the line to finish the procedure.

It skips a sub-agent's calls (a payload carrying `agent_id`), so a lens
never spends the main session's crossing. It acts only when
`$DS_DAILY_KIND` is `plan` or `curate`, which the launchers set, so
every other session pays one Python start per call and nothing else;
`analyze` has no cycle loop. It fails open: any error writes nothing.

**The hold.** On `due`, before the cycle ask (and on a typed `cycle`),
the session messages each live sender "Hold your messages. I'm not
ready. I need to cycle. Keep any hand-over and re-send it when my
replacement says ready." and records them with
`plan_cycle.py hold NAME...` (session names only, bare when none is
live; a day-keyed list under
`.claude/session-substrate/` with the holding session's id, which
survives the cycle). The replacement
runs `plan_cycle.py release` at its first start and sends each name it
prints "Ready: re-send what you held."; a "No" to the ask does the same
at once. A sender on a hold keeps the hand-over and re-sends it to the
replacement, never drops it. Senders: for the scheduler, the curator and
every live worker; for the curator, the scheduler, the analyst and any
session that handed it a filing today.

The script carries a self-test
(`python3 .claude/hooks/cycle_due.py --self-test`); its unit tests sit
in `test_plan_cycle.py`. Wire it in `.claude/settings.json`:

<!-- markdownlint-disable MD013 -->

```json
{
  "hooks": {
    "PreToolUse": [
      {
        "matcher": "AskUserQuestion",
        "hooks": [
          {
            "type": "command",
            "command": "test -f \"$CLAUDE_PROJECT_DIR/.claude/hooks/cycle_due.py\" || exit 0 ; python3 \"$CLAUDE_PROJECT_DIR/.claude/hooks/cycle_due.py\"",
            "timeout": 10
          }
        ]
      }
    ],
    "PostToolUse": [
      {
        "hooks": [
          {
            "type": "command",
            "command": "test -f \"$CLAUDE_PROJECT_DIR/.claude/hooks/cycle_due.py\" || exit 0 ; python3 \"$CLAUDE_PROJECT_DIR/.claude/hooks/cycle_due.py\"",
            "timeout": 10
          }
        ]
      }
    ],
    "UserPromptSubmit": [
      {
        "hooks": [
          {
            "type": "command",
            "command": "test -f \"$CLAUDE_PROJECT_DIR/.claude/hooks/cycle_due.py\" || exit 0 ; python3 \"$CLAUDE_PROJECT_DIR/.claude/hooks/cycle_due.py\"",
            "timeout": 10
          }
        ]
      }
    ],
    "PreCompact": [
      {
        "hooks": [
          {
            "type": "command",
            "command": "test -f \"$CLAUDE_PROJECT_DIR/.claude/hooks/cycle_due.py\" || exit 0 ; python3 \"$CLAUDE_PROJECT_DIR/.claude/hooks/cycle_due.py\"",
            "timeout": 10
          }
        ]
      }
    ],
    "SessionStart": [
      {
        "matcher": "startup|resume|compact",
        "hooks": [
          {
            "type": "command",
            "command": "test -f \"$CLAUDE_PROJECT_DIR/.claude/hooks/cycle_due.py\" || exit 0 ; python3 \"$CLAUDE_PROJECT_DIR/.claude/hooks/cycle_due.py\"",
            "timeout": 10
          }
        ]
      }
    ]
  }
}
```

<!-- markdownlint-enable MD013 -->

Until it is wired, `make hook-wiring` names it, and the skill's
fallback is the check by hand before every ask, filing and dispatch.

## The AI-attribution guard hook

The guards above check shell **form**, command **danger**, and edit
**path**. This one checks authored **content**: it blocks a commit
message or PR body that carries AI attribution, which
`docs/conventions/commits-and-prs.md` forbids outright.

**Why a guard for a rule that was never once broken.** Confirmed
fleet-wide on 2026-09-11, a harness-level instruction tells every
session to append a Claude co-author trailer to commit messages and a
generated-with footer to PR descriptions, and says it supersedes earlier
attribution guidance. Four concurrent sessions received it; all four
resolved it correctly against the checked-in convention, and main's
history stayed clean. The protection was therefore *each session
noticing a contradiction* — and the failure it guards is permanent, since
a trailer in merged history cannot be corrected there any more than a
shipped migration's comment can.

Four design properties, each deliberate:

- **No escape marker**, unlike the compound guard's `#compound-ok`. The
  rule admits no exception. A genuine human co-author is a real person
  and passes.
- **It reads the message/body argument VALUES only** — `git commit -m`,
  and any `gh` `create` / `edit` / `comment` call's
  `--body` / `--title` (so `gh issue create` too, not only `gh pr`) —
  never the whole command string. The repo's own agent material quotes
  the forbidden strings in order to forbid them, so a whole-command scan
  would block `search_source.py 'Co-Authored-By'` and every grep of the
  guard's own docstring. That is the false-positive class that gets a
  guard turned off; the destructive guard learned the same lesson
  through its read-only span suppression.
- **Short flags include a CLUSTER.** `git commit -am` and `-Sam` are the
  commonest shorthands, and matching only a token starting `-m` missed
  both — in a repo that mandates `-S`, that was the widest hole the
  guard had. It follows git's own parse-options semantics: within a
  single-dash cluster the flag letter either ends the token (the value
  is the next token) or the value is glued on after it.
- **It fails open.** An unbalanced quote or unparseable payload allows
  the call, like every other guard here.

Two bounds worth knowing, since a guard trusted past its reach is worse
than one that is not trusted:

- It sees a message passed **inline** or as a **file**
  (`git commit -F <file>`, `gh … --body-file`), which it reads and
  scans. A commit written in an editor, or a message on stdin
  (`-F -`), is invisible to it.
- A PR created through the **GitHub MCP** never passes through `Bash`.
  That is why `review-pr` and `pr-title-description` run the guard's
  `--scan` mode over a body before submitting it —
  `python3 .claude/hooks/no_ai_attribution.py --scan <file>`, exit 1 iff
  attribution is present, exit 2 for a usage error so a typo'd path
  cannot read as a clean bill of health. Same patterns, one owner.

### Wiring the AI-attribution guard

The **script** is committed with a self-test
(`python3 .claude/hooks/no_ai_attribution.py --self-test`); the
`PreToolUse` **wiring** is not. It shares the `Bash` matcher with the
compound, git-grep and destructive guards, so add its `command` entry
alongside theirs under the same matcher:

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
            "command": "test -f \"$CLAUDE_PROJECT_DIR/.claude/hooks/no_ai_attribution.py\" || { echo 'guard script missing: failing open' >&2 ; exit 0 ; } ; python3 \"$CLAUDE_PROJECT_DIR/.claude/hooks/no_ai_attribution.py\"",
            "statusMessage": "Checking for AI attribution",
            "timeout": 10
          }
        ]
      }
    ]
  }
}
```

<!-- markdownlint-enable MD013 -->

## The private-key guard hook

The mainnet private keys live in a 1Password vault and sign through the
1Password SSH agent. **No agent session or sub-agent ever touches them,
and an agent shell never runs mainnet operations** — a private key
cannot be rotated once it leaks, because the address it controls *is*
the identity. Two layers enforce that, because they fail differently:

1. **Permission deny rules** in the user-local settings. A deny rule is
   evaluated ahead of every allow, is not consulted by the auto-mode
   classifier, and needs no script to run — so it holds under auto mode.
   A prefix rule sees only the command's leading words, though.
1. **The guard hook** (`.claude/hooks/no_private_key_access.py`). It
   runs before the permission check, so its loud, plain-words message is
   what the agent reads, and it catches the shapes a prefix rule cannot
   express. It has **no escape marker**.

The hook denies five groups. Its docstring is the full statement; in
brief:

1. A Bash command naming the private-keys **vault** (name or id, read
   from `DS_OP_PRIVATE_KEYS_VAULT` in the session environment, comma
   separated for both — export it in the runtime init, since the
   committed script carries no real name), an `op://` reference to a
   **key item** (titles read from `DS_OP_PRIVATE_KEY_ITEMS`, separated
   by commas, semicolons or newlines, each matched on the item's leading
   words so a wallet record's `(SSH)` signing duplicate matches too), or
   the **1Password agent socket**. A reference is read with quotes and
   backslashes removed and percent escapes decoded. The titles match only
   inside an `op://` reference: their words may be ordinary here, and a
   guard that blocks `grep signer` gets turned off.
1. **`op` at any command position** — after `env`, `sudo`, `xargs`,
   `find -exec`, a control operator, inside a `-c` payload, `eval` or a
   command substitution. An agent never types `op`: the make targets
   carry the `op run` the collectors and the keyed frontend need.
1. Any `SSH_AUTH_SOCK`, `OP_SESSION_*` or `OP_SERVICE_ACCOUNT_TOKEN`
   assignment, `ssh-add`, `ssh-keygen -Y sign`, and `--session`.
1. The **mainnet cockpit** — the TUI pointed at mainnet, which signs
   through the 1Password SSH agent, every prompt approved by the
   operator with biometrics — and the key-handling commands the hook
   groups with it: `make tui-mainnet`; `make teardown` (or
   `dropset-teardown`) with a non-localnet `--rpc-url`, `ARGS` given as
   a make argument or set in the environment; `dropset-tui` or any
   `cargo run` with `--cluster mainnet` or `--keys-file`.
   `make mainnet-demo` (watch-only, ephemeral key) is allowed by the
   hook; the cockpit binary itself refuses a mainnet run when
   `CLAUDECODE` is non-empty.
1. Mutation of the four **reference files** — `tui/private-keys.env`,
   `infra/localnet/secrets.local.env`, `frontend/.env.local` and
   `~/.config/1Password/ssh/agent.toml` — through `Edit` / `Write` /
   `MultiEdit`, a Bash redirection, or a mutating command (`rm`, `mv`,
   `cp`, `ln`, `tee`, `sed -i`, …, a directory destination included).
   Paths match by suffix after `~` / `$HOME` expansion and resolution
   against the checkout, the edit-path guard's approach, so the base
   copy, every worktree's copy and a `../../../` spelling all match.
   Reading them is allowed: the env files hold `op://` references and
   `agent.toml` names which keys the agent offers; none holds key
   material.

The hook tokenizes the whole command once with the
[shared tokenizer](#the-guards-shared-shell-tokenizer), so a quoted
string spanning lines — a commit message describing this guard — stays
one word rather than reading as commands, and glued operators
(`ls;(op …)`) split into their parts. A backtick or `$(` inside single
quotes is literal text; inside double quotes it is scanned, as the
shell would run it. A line whose quotes do not balance is scanned word
by word rather than skipped.

**What neither layer can stop**: a script whose contents a prefix rule
and the hook's tokenizer never see (a make recipe, `python3 x.py`),
variable indirection (`P=op; $P read`), a symlinked spelling of a
reference file, a recursive delete of a parent directory, an MCP tool
that shells out, and a session or sub-agent without the wiring. The
hook's shell parse is also a best-effort model of bash, not bash itself:
four adversarial review rounds each found a quoting shape it misread,
so treat it as the loud first layer, never the last one. There
the layer that holds is the **1Password SSH agent's own per-key
prompt**: a signing request from any process names the key and the
requesting process, and the operator refuses it. The literal
inline-code spellings (`python3 -c`, `sh -c` and the like) have a
separate, partial backstop, "The inline-code deny rules" below.

### Wiring the private-key guard

The **script** is committed with a self-test
(`python3 .claude/hooks/no_private_key_access.py --self-test`), and
`.claude/tools/tests/test_no_private_key_access.py` pins it under
`make tools-tests`. Neither layer's **wiring** is committed. Wiring it
takes three things.

First, export the vault and its key items in the runtime init the
session helpers source, so every session's hook process inherits them
(a plain assignment never reaches it):

```zsh
export DS_OP_PRIVATE_KEYS_VAULT='<vault-name>,<vault-id>'
export DS_OP_PRIVATE_KEY_ITEMS='<key-item-title>,<key-item-title>'
```

The vault variable takes the name, the id, or both comma separated.
Unset, the hook's vault-name check is off; the other four groups still
hold. The items variable takes the key items' titles, comma separated;
update it whenever an item is renamed: a title missing from the list
is a key the item check cannot see, while an extra or superseded title
only over-blocks, so keep an old spelling until the rename is
verified. Unset, the item check is off; a reference into the vault is
still caught by name when the vault variable is set, and dereferencing
any reference still needs `op` (group 2). `make hook-wiring` prints a
`guard-env` line naming each variable with the number of entries it
parses to in that session — never a value — and `UNSET` for one that
parses to nothing; it is informational, not a gap.

Second, the hook entry. Unlike the other guards, this one's matcher
names the edit tools **and** `Bash`, so it takes its own entry rather
than joining the shared `Bash` one. Filed under `Bash` alone, or
copied from the edit-path guard's block, half of it never fires —
`make hook-wiring` reports that as `MISMATCHED`, naming the tools no
matcher selects:

<!-- markdownlint-disable MD013 -->

```json
{
  "hooks": {
    "PreToolUse": [
      {
        "matcher": "Bash|Edit|Write|MultiEdit",
        "hooks": [
          {
            "type": "command",
            "command": "test -f \"$CLAUDE_PROJECT_DIR/.claude/hooks/no_private_key_access.py\" || { echo 'guard script missing: failing open' >&2 ; exit 0 ; } ; python3 \"$CLAUDE_PROJECT_DIR/.claude/hooks/no_private_key_access.py\"",
            "statusMessage": "Checking for private-key access",
            "timeout": 10
          }
        ]
      }
    ]
  }
}
```

Third, the deny rules, in the same file, in three groups — every direct
`op`, the mainnet cockpit target, and edits to the four reference
files:

```json
{
  "permissions": {
    "deny": [
      "Bash(op:*)",
      "Bash(make tui-mainnet:*)",
      "Edit(//**/tui/private-keys.env)",
      "Edit(//**/infra/localnet/secrets.local.env)",
      "Edit(//**/frontend/.env.local)",
      "Edit(~/.config/1Password/ssh/agent.toml)"
    ]
  }
}
```

<!-- markdownlint-enable MD013 -->

Two path-rule facts shape the file rules (Claude Code's permissions
docs, "Read and Edit" and "How path patterns match"). An `Edit(...)`
rule covers **every** built-in file-editing tool, `Write` and
`MultiEdit` included, while a `Write(...)` rule parses but never
matches — so there is no `Write` twin to add. And `**/x` matches only
under the session's cwd, which from a worktree misses the base
checkout's copy; the `//` prefix anchors at the filesystem root, so
`//**/x` matches every checkout's copy.

The prefix rules' reach is narrower than it looks: a `Bash(op:*)` deny
sees each subcommand after `&&`, `;` or `|`, but not `env op …`, an
absolute `/…/op`, or a `sh -c 'op …'` payload. Those are the shapes the
hook covers.

`make hook-wiring` reports a missing deny rule as `DENY-MISSING`, the
way it reports an unwired guard, and the upkeep pass records it as its
own `deny-rules` line, so the daily upkeep sees either gap. The two
guard variables live in the shell, not a settings file, so it reports
them only as the informational `guard-env` line, never as a gap.
Its rule table (`REQUIRED_DENY_RULES` in `.claude/tools/hook_wiring.py`)
and the block above are pinned equal by `test_hook_wiring.py`; change
both together. A rule in any of the three settings scopes counts, and
the `Bash(x *)` spelling of a prefix rule is accepted for `Bash(x:*)`.

## The inline-code deny rules

A blanket interpreter allow rule (`Bash(python3 *)`) can reach a
settings file through the harness's own "don't ask again" prompt, which
no repo tool sees at write time. A deny rule is evaluated ahead of
every allow and holds in auto mode, so six of them refuse the literal
inline-code spellings even while such an allow rule exists. They go in
the user-level settings, beside the private-key block:

```json
{
  "permissions": {
    "deny": [
      "Bash(python3 -c:*)",
      "Bash(python -c:*)",
      "Bash(bash -c:*)",
      "Bash(sh -c:*)",
      "Bash(zsh -c:*)",
      "Bash(node -e:*)"
    ]
  }
}
```

They are a **backstop, not a boundary**: a prefix rule matches only
the literal leading words, so it does not see `python3 -I -c`,
combined flags (`bash -lc`), a wrapper or path spelling
(`env python3 -c`, `/usr/bin/python3 -c`, `python3.12 -c`), another
eval flag (`node -p`, `node --eval`), stdin (`python3 -`,
`bash -s`), a here-string, or code in a script file. No skill, tool
or hook authors one of the six shapes as a Bash-tool command; a
Makefile recipe `make` runs is not a Bash-tool command and is
unaffected.

`make hook-wiring` reports a missing one as `DENY-MISSING` under its
own `inline-deny` summary line, and exits 1; the upkeep pass records
it as its own `inline-deny` line beside `deny-rules`. Its rule table
(`REQUIRED_INLINE_DENY_RULES` in `.claude/tools/hook_wiring.py`) and
the block above are pinned equal by `test_hook_wiring.py`; change both
together. As with the private-key rules, a rule in any settings scope
counts.

The allow side is watched too: the daily upkeep pass runs
`allowlist.py cruft` over the user-level settings file as well as the
shared project-local one, and lists every `over-broad` rule by its
text, exempt from the per-list cap (the report's overall length cap
still applies, and these lines sit after every deny line), under
`allowlist` and `allowlist-user`, so a returned wildcard reaches the
analyst's one ask, which removes an approved rule from the file its
line names. A user-level file that is missing, not a file,
unreadable, or not a settings-shaped JSON object is a failed
`allowlist-user` line naming that state, never a clean one.

## iTerm2 tab-color integration

A set of shell scripts under `.claude/scripts/` drive the color of the
iTerm2 tab (and, optionally, the window background) from Claude Code
hooks, so a glance at the tab strip tells you which session needs you.

### What the tab signals

- **Green** — Claude wants a reply: it is done (a `Stop`), or it is
  asking you a question (the `AskUserQuestion` tool). Go respond.
- **Yellow** — Claude needs an approval to keep going: a harness
  permission prompt, or it is about to edit a file. Go approve.
- **No tint** — working, or you acknowledged it with the attend
  shortcut.
- **Green at the left edge** — a parked session (a park, or a
  finished chore): it waits on exactly one operator action, its
  close (`docs/conventions/fleet-winddown.md`). The mark outlives the
  client the park ends: the SessionEnd hook re-asserts it rather than
  clearing it, and the attend shortcut drops the parked status, so it
  stays cleared.

`AskUserQuestion` (a tool, so green) and a permission prompt (a
harness-native dialog, so yellow) are *different mechanisms*, which is
why they get different colors — see "How the color is chosen" below.

iTerm mutes the color of a non-selected tab and there is no setting to
stop it, so the tints are picked bright enough to stay legible when the
tab isn't focused.

### The scripts

All live in `.claude/scripts/` and are dependency-free bash:

- `iterm-colors.sh` — shared palette and the SetColors emit helpers,
  sourced by the rest. The five states and the `PAINT_WINDOW_BG` toggle
  (off by default: only the tab is tinted) live here; edit this file to
  recolor everything. Two things propagate differently:
  `iterm-monitor.sh` re-reads the palette on each state change, so a
  running session picks up an edit immediately, while
  `iterm-reorder.py` reads it **once at startup** and needs restarting.
  (The reorderer used to carry its own hardcoded copies of three state
  hexes instead, and classifies any unrecognized hex as "neutral" — so
  recoloring the palette exactly as invited here left the colors correct
  and silently killed FIFO attention ordering. It reads the palette now;
  if it cannot find the file it falls back to built-in hexes and says so
  on stderr rather than degrading quietly.)
- `iterm-paint.sh` — the hook painter. Every hook calls this one script;
  it reads the hook event on stdin and picks the color itself (see
  below).
- `iterm-monitor.sh` — a per-TTY daemon that applies the state color and
  continuously suppresses iTerm's own attention/badge requests. It
  re-reads the palette on each state change, so edits to
  `iterm-colors.sh` apply to a running session without a restart.
- `iterm-start.sh` / `iterm-stop.sh` — SessionStart / SessionEnd:
  start/stop the monitor and set the initial / cleared state. On a tty
  with a parked sentinel the stop hook instead writes and emits the
  green mark again, so a parked tab stays green after its client exits;
  the start hook removes the sentinel with the others it reseeds (not on
  `compact`). (The painter also restarts a missing monitor on any hook;
  see "Deploying to `~/.claude`".)
- `iterm-attend.sh` — the "attend" toggle (bound to a keyboard
  shortcut): flips the tab between the green mark and neutral, like
  mark-as-unread. Two optional flags let a caller mark a tab it does
  **not** live in: `--tty <path>` targets another session, and `--mark`
  sets green outright instead of toggling. The fleet-resume launcher
  uses both — a coprocess bound to a key can only reach its own session,
  and a launcher wants green rather than "the other one". A third,
  `--parked`, valid only with `--mark`, also writes the parked sentinel;
  only `iterm_api.signal_parked` passes it. Any run without it removes
  the sentinel, so the shortcut on a parked tab drops its parked status
  and it stays cleared.
- `iterm-restart-monitors.sh` / `iterm-reset-windows.sh` — recovery
  sweeps (see "Recovery" below).
- `iterm-reorder.py` — the FIFO tab-reorderer (see "FIFO attention
  ordering" below). Python, not bash, because reordering is only possible
  through iTerm2's Python API.

Per-TTY state and pid files live under `/tmp/iterm-color-<tty>` and
`/tmp/iterm-monitor-<tty>.pid`; the shell-registered session→tty map
lives under `/tmp/iterm-session-tty-<uuid>`. Those prefixes are defined
once in `iterm-colors.sh`. Beside each state file sit its per-tty
sentinels: `.askq` (a selector's sticky green), `.permwait` and
`.permpending` (the permission yellow's heal and debounce), and
`.parked` (a park's mark, holding the parked tab's iTerm session UUID,
empty when `ITERM_SESSION_ID` was unset). Closing a parked tab runs
nothing, so its state file and `.parked` stay in `/tmp` while macOS
hands the freed tty to the next tab; the reorderer deletes both when
the sentinel names a different session than the tab now on that tty,
and reads the tab as neutral (an empty sentinel is skipped).
`iterm-reset-windows.sh` removes every one of them.

### How the color is chosen

The painter is the single decision point, and this is deliberate.
**Matching `PreToolUse` hooks run in parallel with no ordering
guarantee**, so the earlier design — one hook painting neutral on `*`
alongside a second painting green on `AskUserQuestion` — was a race, and
the tab color was non-deterministic. Collapsing every event to *one*
hook that calls `iterm-paint.sh`, which then derives the color from the
event on stdin, makes the color a deterministic function of the event:

- `PreToolUse` with `tool_name` `AskUserQuestion` → green; anything else
  → neutral (edit tools included, see "The yellow trigger" below).
- `PermissionRequest` → yellow, except for `AskUserQuestion`, which
  leaves its green standing.
- `Notification` with `notification_type` `permission_prompt` → yellow;
  any other notification leaves the tab unchanged.
- `Stop` → green, **unless** the payload's `background_tasks` or
  `session_crons` is non-empty → slate (see "Self-waiting is quiet"
  below). `PostToolUse` / `UserPromptSubmit` → neutral.

Every yellow above is **debounced**, not painted on the spot. A stray
yellow is a trigger problem, never a window one: the fix is to what
fires it, since a dispatch never steals focus ("Neither caller moves the
operator's view" under the session helpers). A parked tab's green is
not stray: it waits on one operator action, its close.

`AskUserQuestion` **does** fire a companion `Notification`
(`permission_prompt`) — from the harness's side the selector is a block
on user input, which looks like a permission — so the raw event mapping
above would paint the tab yellow right after the tool's green, by
last-write. The `permission_prompt` payload carries nothing that tells
that companion apart from a genuine tool-permission prompt, so the
painter makes the `AskUserQuestion` green **sticky**: painting it drops a
per-tty sentinel (`/tmp/iterm-color-<tty>.askq`), and **every**
`permission_prompt` `Notification` is suppressed while that sentinel is
present. The harness **re-fires** that notification periodically while
the selector waits, so the suppression must last until the selector is
answered (its `PostToolUse`) or any other paint clears the sentinel —
there is deliberately **no time window** (a fixed window let a re-fired
notification repaint yellow mid-wait). The sentinel is cleared on any
other paint, and a stale one from a crashed session is dropped at session
start, so a genuine permission prompt that follows unrelated work still
turns the tab yellow.

**A permission yellow also self-heals, because nothing on the denial path
repaints.** The painter's only neutral-painting events are `PostToolUse`,
`UserPromptSubmit` and a non-permission `PreToolUse` — and a tool that a
`PreToolUse` guard blocks *after* the operator has already approved it
runs none of them. The measured wedge is exactly that: approve, a guard
denies, the tool errors red, and the tab stays yellow over a session that
wants nothing; a dialog the operator denies is the same case. So the
`PermissionRequest` that arms a yellow sets a per-tty `.permwait`
sentinel, every `permission_prompt` refreshes it, and the monitor clears
the tint once that sentinel goes stale.

The heal keys on the same re-fire behavior the sticky-green guard relies
on: the harness re-fires `permission_prompt` while a prompt waits, so a
prompt that still wants an answer keeps refreshing the sentinel and never
goes stale, while a resolved one — approved *or* denied — stops being
re-fired and heals. The threshold
(`ITERM_PERM_WAIT_STALE_SECONDS`, default 120s) is deliberately generous
because the two errors are not symmetric: healing too eagerly drops the
yellow on a prompt that really is waiting, and a missed prompt stalls the
session, which is worse than the lingering tint being fixed. A direct
yellow (`iterm-paint.sh <hex>`, no hook event) carries no sentinel and is
never healed — its lifetime is not governed by permission re-fires.

**The heal is tested, and the threshold is pinned rather than
justified.** `heal_stale_permission` lives in `iterm-colors.sh` rather
than in the monitor so it can be sourced — the monitor ends in an
infinite poll loop, so sourcing *that* to reach the function would hang
— and `.claude/scripts/test_iterm_heal.py` drives the real shell in a
subprocess, covering the heal, the `-ge` boundary, and each of the four
cases that must **not** heal. The predicate deliberately stays shell:
the monitor calls it every ~3s per tab and that file avoids process
spawns at poll cadence on purpose, so having it call a Python helper
would undo a decision made for a measured reason. Python driving shell
also means the coverage lands in `make tools-tests`, which already
discovers `test_*.py` there, instead of needing a shell test runner the
repo does not have.

`ITERM_PERM_WAIT_STALE_SECONDS`'s default is the one behavioral constant
here with **no measurement behind it**: its correctness rests on the
harness re-firing `permission_prompt` more often than the threshold,
which has never been measured. The test pins the value and its override
rather than asserting the value is right; the failure direction is the
argument for it, and measuring the re-fire interval is the follow-up
that would actually close it.

**The yellow trigger is a dialog actually shown, never a guess.** The
rule: the tab turns yellow only while a permission request is waiting on
the operator, never for one the auto-mode classifier or an allow rule
decides, however many arrive. A hook tap across the live fleet (2026-11)
measured what the harness sends:

- An auto-approved call fires **neither** `PermissionRequest` nor
  `permission_prompt` — only its `PreToolUse` and `PostToolUse`, however
  long it runs.
- A dialog that reaches the operator fires `PermissionRequest` about
  0.1s after `PreToolUse`, then `permission_prompt` **6.0s later**, every
  time (tool prompts and `AskUserQuestion` selectors alike).

So `PermissionRequest` is the trigger. The earlier design also armed a
yellow on every edit tool's `PreToolUse`, on the guess that it might
prompt; most edits are auto-approved, and many take 7–18s from
`PreToolUse` to `PostToolUse`, so a session making edits back to back
kept surfacing a yellow nobody was asked for. That was the residual
flicker, and since it came from the trigger, no longer debounce window
could have fixed it.

**The painter must be wired to `PermissionRequest`** (see "Wiring the
hooks" below, in the path form your settings file takes). Without it a
dialog still turns yellow through its `permission_prompt`, six seconds
later than intended.

**A yellow waits a few seconds before it shows.** The painter only
**arms** a yellow (a per-tty `.permpending` sentinel), and the monitor
**promotes** it to the state file once it has outlived the debounce;
any other paint cancels the arm. The reorderer reads the state file,
which is untouched until promotion, so a dialog answered at once — the
operator already in that tab — never moves it. A re-fire neither
restarts the timer nor re-arms a yellow already showing. The arm keeps
its timestamp when the `permission_prompt` adds its message; when that
message lands on a yellow already promoted (the usual case, five seconds
being shorter than six), it is delivered then, once, under a
`.permnotified` marker any other paint clears.

**Tuning the debounce.** Set `DS_ITERM_PERM_DEBOUNCE_SECONDS` in the
runtime config (default 5; a manifest row like every other value). The
session launcher (`_ds_claude`) hands it to the hooks as
`ITERM_PERM_DEBOUNCE_SECONDS`, the name `iterm-colors.sh` reads, and
`runtime_config_check.py --static` holds the script's own fallback to
the row's default through the row's `maps_to`. The value travels in
each session's environment, and the per-tty monitor reads it **once at
start** from the hook that spawned it. So a change reaches only sessions
launched after it, from a shell that has re-read the profile (a new
tab), and only once their tab's monitor is replaced:
`python3 .claude/tools/iterm_deploy.py --restart` stops every monitor,
and each starts again on its session's next hook with that session's
value.
A session launched before the change keeps the old value until it is
relaunched. Too short and a dialog answered at once flickers; too long
and a waiting one surfaces late.

### Self-waiting is quiet

A session that ends its turn on a CI watch, a sub-agent fan-out or its own
scheduled wake-up will resume by itself, and green — "reply wanted" — told
the operator otherwise. The `Stop` payload lists exactly this
(`background_tasks`, `session_crons`), so a `Stop` with either non-empty
paints the **slate** `STATE_WAITING`, which the reorderer sorts with the
neutral tabs. A harness that sends neither field reads as not waiting, which
is the old green: silencing a session that needed a reply would be the worse
error. The gap is a session that has anything long-lived in either list —
a recurring `/loop` cron, a dev server left running in the background —
**and** ends on a plain-text question: every such `Stop` reads slate, and
its `idle_prompt` is dropped, until the job resumes the session. The house
rule that a decision goes through `AskUserQuestion`, which paints its own
green, keeps that gap narrow.

**The OS notification follows the same split, once the harness hands it
over.** A hook cannot suppress Claude Code's own notification, so the only
way to stop a self-waiting session notifying is to switch the harness's
channel off and send it from here, where the two classes can be told apart.
That switch is user-local and one-time: set notifications to disabled in
`/config`, which is the `preferredNotifChannel` value
`notifications_disabled`.

`painter_owns_notifications` looks for that value in `~/.claude.json`, so
through `/config` alone the two never both fire: until it is set the harness
notifies exactly as before and the painter sends nothing. Where `/config`
stores it is **unverified** — if the setting is written elsewhere the
detection reads "not owned" (the safe direction: no double notification, just
the old behavior). Exporting `ITERM_PAINTER_NOTIFY=1` hands it over by hand,
and does so unconditionally, so set it only once the harness channel really is
off or both will fire (`0` forces it back). Once it
is set, the painter sends an iTerm OSC 9 notification for the needs-operator
class only: a permission prompt when its debounce promotes it, an
`AskUserQuestion` selector once (not on every re-fire), an elicitation or
`agent_needs_input`, and `idle_prompt` **unless the tab is slate**. Covered by
`.claude/scripts/test_iterm_attention.py`, which drives the real painter
through an `ITERM_TTY_PATH` override of the tty walk.

### FIFO attention ordering

Beyond coloring, `iterm-reorder.py` keeps each window's tabs sorted into
attention groups so you can park at position 1 and sweep right:

```txt
[ yellow (permission) … ] [ green (reply) … ] [ the rest … ]
                           resting daily roles: [ analyze ] [ curate ] [ plan ]
```

The bracketed names on the second row are `user.ds_role` **values, not
verbs**: `analyze` and `curate` match their verbs, while `plan` is the
scheduler's role, set by `schedule` (the role kept its old name so no
resume broke; see the `schedule` verb below).

**The scheduler tab is always locatable, by position alone** (no color of
its own). While it is resting it sorts last, so `Cmd-9` — which selects
the last tab even with fewer than nine — always lands on it; a resting
curator tab sits just left of it and a resting analyst tab left of
that, so the daily-role tabs sit together at the far right. While one needs
attention it queues in its yellow or green group like any other tab,
so a daily-role ask still surfaces at position 1 in FIFO order, and it
returns to its resting slot once cleared. The reorderer finds them by
the iTerm user variable `user.ds_role` — `plan`, `curate` or `analyze`,
which those launchers set around their sessions and clear on exit —
never by title. `session_dispatch.py` places a new tab by the same
roles: a scheduler tab rightmost, another daily role just left of the
rightmost scheduler tab, a worker left of the daily-role run. Set
`DS_PLAN_TAB_RIGHTMOST=0` in the runtime config to skip the marker for
all three; the daily-role tabs then sort like any other.

Within each attention group the order is **FIFO**: the tab that has
waited longest stays leftmost, and a tab that newly needs attention goes
to the *back* of its group (just before the next group). So position 1 is
always the longest-waiting item — clear it, it drops below all attention
tabs, and the next-oldest slides into position 1.

The reorderer never steals focus: `async_set_tabs` preserves the selected
tab, so a tab you're working in slides to its queue position but stays
focused until *you* navigate away (e.g. `Cmd-1` to jump to the
longest-waiting item).

Reordering a tab is **only possible through iTerm2's Python API**
(`window.async_set_tabs`) — no escape sequence moves a tab — so this half
of the integration is a Python daemon, separate from the per-TTY color
hooks. It reads the same `/tmp/iterm-color-<tty>` state the hooks write,
maps each tab to it via the session's `tty` variable, and tracks the FIFO
sequence itself. The pure ordering (`plan_order`) is unit-tested under
`make tools-tests`; the live reordering can only be exercised against a
running iTerm2.

To run it: enable the API (Prefs → General → Magic → **Enable Python
API**), then run `iterm-reorder.py` as a long-lived script — either drop
it in `~/Library/Application Support/iTerm2/Scripts/AutoLaunch/` (iTerm2
provisions its `iterm2`-package venv and launches it at startup) or run
it by hand in a venv that has the `iterm2` package. It is additive: the
color hooks keep working whether or not the reorderer is running.

### Wiring the hooks

Add to the **project** file, `.claude/settings.json`. Every event routes
to the one painter, except SessionStart / SessionEnd which manage the
monitor:

<!-- markdownlint-disable MD013 -->

```json
{
  "hooks": {
    "SessionStart": [
      { "hooks": [ { "type": "command", "command": "\"$CLAUDE_PROJECT_DIR/.claude/scripts/iterm-start.sh\"" } ] }
    ],
    "PreToolUse": [
      { "matcher": "*", "hooks": [ { "type": "command", "command": "\"$CLAUDE_PROJECT_DIR/.claude/scripts/iterm-paint.sh\"" } ] }
    ],
    "PostToolUse": [
      { "matcher": "*", "hooks": [ { "type": "command", "command": "\"$CLAUDE_PROJECT_DIR/.claude/scripts/iterm-paint.sh\"" } ] }
    ],
    "UserPromptSubmit": [
      { "hooks": [ { "type": "command", "command": "\"$CLAUDE_PROJECT_DIR/.claude/scripts/iterm-paint.sh\"" } ] }
    ],
    "Notification": [
      { "matcher": "*", "hooks": [ { "type": "command", "command": "\"$CLAUDE_PROJECT_DIR/.claude/scripts/iterm-paint.sh\"" } ] }
    ],
    "PermissionRequest": [
      { "matcher": "*", "hooks": [ { "type": "command", "command": "\"$CLAUDE_PROJECT_DIR/.claude/scripts/iterm-paint.sh\"" } ] }
    ],
    "Stop": [
      { "hooks": [ { "type": "command", "command": "\"$CLAUDE_PROJECT_DIR/.claude/scripts/iterm-paint.sh\"" } ] }
    ],
    "SessionEnd": [
      { "hooks": [ { "type": "command", "command": "\"$CLAUDE_PROJECT_DIR/.claude/scripts/iterm-stop.sh\"" } ] }
    ]
  }
}
```

<!-- markdownlint-enable MD013 -->

**The file and the path form have to agree**, and this block used to get
it wrong — it named `~/.claude/settings.json` while pasting
`$CLAUDE_PROJECT_DIR` paths, which resolve to the active checkout. In
the user file that means every tool call in every *other* repo runs a
hook pointing at a path that does not exist there. So: the project file
takes `$CLAUDE_PROJECT_DIR` (above), and the user file takes absolute
`~/.claude/scripts/…` paths after a global deploy (see "Deploying to
`~/.claude`" below). Pick one target per block; don't mix.

Hook changes only take effect in a **new session** — edit the file, then
start a fresh Claude Code session to pick them up.

### iTerm2 manual setup (can't be committed)

Some of this lives only in iTerm2's own preferences:

- **The attend shortcut.** Prefs → Keys → Key Bindings → add a binding whose
  action is **Run Coprocess…**, pointing at the **absolute path** of
  `iterm-attend.sh` in your deployed scripts dir (e.g.
  `~/.claude/scripts/iterm-attend.sh`). (A coprocess inherits
  `$ITERM_SESSION_ID`, which is why the attend script can resolve its tty from
  the registration in "Shell setup" below.) **This binding is a stored absolute
  path, so renaming or moving the script silently breaks it** — a coprocess
  aimed at a missing file throws an error on the keypress. If you migrated from
  an earlier script family (see "Deploying to `~/.claude`" below), **repoint
  this binding** to the new `iterm-attend.sh`; it is not updated by copying the
  new scripts in.
- **Drop the job-name title suffix.** Profiles → General → Title →
  uncheck **Job Name**, so the tab title stops showing the `(python)`
  suffix of the running process.
- **iTerm2 only.** The integration uses iTerm2's proprietary `SetColors`
  and `RequestAttention` escape sequences; they silently no-op in other
  terminals, so the coloring simply does nothing elsewhere (it doesn't
  break anything).
- **Bright tints are intentional.** iTerm mutes the color of an inactive
  tab and offers no setting to disable that, so the palette is picked
  bright enough to read while muted.

### Deploying to `~/.claude` (and migrating the script family)

The wiring above uses `$CLAUDE_PROJECT_DIR`, which resolves to the active
checkout — convenient, but it only colors sessions *inside a checkout
that has these scripts*. To get the coloring in **every** Claude Code
session regardless of directory, deploy the integration **globally**:
wire the hooks in `~/.claude/settings.json` using **absolute**
`~/.claude/scripts/…` paths instead of `$CLAUDE_PROJECT_DIR`, and make
those paths **symlinks into the base checkout**, never copies:

```sh
python3 .claude/tools/iterm_deploy.py          # report; exit 1 if not linked
python3 .claude/tools/iterm_deploy.py --apply  # link, then restart monitors
```

**The deploy is a pointer, the same shape as `init.zsh`.** The local
config holds only a link and the code is whatever the base checkout's
`main` has, so a fast-forward (which the upkeep pass does) *is* the deploy.
This used to say "copy", and a copy is the measured failure: a deploy
made once by hand ran three months and several merged fixes behind
`main`, so the operator kept seeing flicker a merged fix had already
removed. `--apply` moves each copy into a timestamped
`.pre-symlink-<stamp>/` backup beside it rather than deleting it. It
links `iterm-reorder.py` into iTerm2's `AutoLaunch/` folder too, where
that folder exists (the reorderer needs iTerm2's **Python Runtime** —
Scripts → Manage → Install Python Runtime — and the API enabled; it
finds the palette through the link, since it resolves its own path).
The reorderer runs **through the link** whether started from Scripts →
AutoLaunch (verified 2026-10-14) or auto-launched by iTerm2 at startup
(verified 2026-11-24: after an iTerm restart the reorderer started one
second after iTerm2 itself, from the AutoLaunch path, which resolves into
the checkout). So no launcher stub is needed, and a restart brings it
back unattended. Never fall back to a copy — that is the drift
`make hook-wiring` reports.
Where the deploy directory is itself a link into the checkout, every
target reads `is-source` and is left untouched, since it already runs the
committed code.

Two long-lived processes keep running the code they started with, which
is why a link alone is not the whole deploy. `--apply` stops the per-tty
**monitors**. That is safe because the painter restarts a missing monitor on
its session's next hook (`ensure_monitor`), and it has to, since only a
monitor promotes a debounced yellow. It also stops the **reorderer**, which
iTerm does not relaunch, so start it again from Scripts → AutoLaunch. A
later fast-forward that changes either one needs the same restart, which
`iterm_deploy.py --restart` does without relinking anything; the hooks
themselves re-read the scripts on every event. `iterm-start.sh` skips its
reseed on a `compact` SessionStart, which is the same session carrying on.

Migrating from an **older, differently-named** script family (a rename,
e.g. an `iterm-bg-*` set) has four gotchas, none of which a plain
file-copy handles:

1. **Remove the old scripts** — a leftover family just confuses.
1. **Rewire `settings.json`** to the current single-painter shape (one
   `PreToolUse` `matcher: "*"` → `iterm-paint.sh`), not the old
   multi-matcher wiring — the painter derives the color from the event,
   so parallel matchers are a race (see "How the color is chosen").
1. **Hook changes load only in a new session** — the running session
   keeps the old wiring until you start a fresh one.
1. **Repoint the attend key binding.** The Cmd-Shift-A "Run Coprocess"
   binding stores an **absolute script path** in iTerm2's prefs; a
   rename leaves it aimed at the deleted script, so the keypress throws
   a coprocess error until you repoint it (see "The attend shortcut"
   above). Copying the new scripts does **not** fix it.

### Recovery

The monitor is long-lived and used to cache the palette; it now re-reads
`iterm-colors.sh` on each state change, so drift is rare. When it still
happens:

- `iterm-restart-monitors.sh` — stop every running monitor and drop its
  pid file. Each session's next hook starts a fresh one and repaints.
- `iterm-reset-windows.sh` — clear our coloring back to the profile
  default on every TTY with a leftover state file (e.g. a session that
  exited without its SessionEnd hook firing).

### Why bash, not Python

Skill *helpers* are Python under `.claude/tools/` (see
[skill-tooling](skill-tooling.md)). These scripts are **not** skill
helpers — they are user shell-integration glue that runs from shell
hooks and an iTerm coprocess, where bash is the natural fit. So bash is
the deliberate call here, kept consistent by `shfmt` (format) and
`shellcheck` (lint), both wired into `cfg/pre-commit-lint.yml` scoped to
`.claude/scripts/`.

The one exception is `iterm-reorder.py`: tab reordering is only exposed
through iTerm2's **Python** API, so that file has to be Python. It is
linted by `ruff` like the rest of the repo's Python, and its ordering
logic is unit-tested under `make tools-tests` (the `.claude/scripts/`
discovery root).

## Shell setup (`~/.zshrc`)

The attend toggle needs a stable session→tty map, and the Linear
automation needs its ids in the environment. Put all of it in one place:

- **Linear MCP ids** — `LINEAR_TEAM_ID`, `LINEAR_PROJECT_ID`, and
  `LINEAR_ASSIGNEE_ID` (see
  [linear-automation](linear-automation.md) for what reads them).
  These are plain identifiers, so they sit in the file directly.
  `LINEAR_API_KEY` is a secret and is resolved separately — see
  "Session secrets" below.

- **Session→tty registration**, keyed by the *stable* session UUID:

  ```sh
  if [ -n "$ITERM_SESSION_ID" ]; then
    tty > "/tmp/iterm-session-tty-${ITERM_SESSION_ID##*:}"
  fi
  ```

  Key by the UUID only (`${ITERM_SESSION_ID##*:}`), **not** the whole
  `$ITERM_SESSION_ID`: its leading `wNtNpN` window/tab/pane prefix drifts
  when a pane is moved or split, so a coprocess launched later would look
  under a different key than the shell registered. Keep this rationale
  so the line isn't "simplified" back to the full id.

- **`DISABLE_AUTO_TITLE=true`** — stops the shell from re-titling the
  tab out from under the integration.

## Session secrets

**Prerequisite: the 1Password CLI.** This whole mechanism is `op read`
under the hood, so on a new machine it needs, in order:

1. the `op` CLI installed (`brew install 1password-cli`);
1. the account whose domain goes in `DS_OP_ACCOUNT` added to it
   (`op account add --address <account>.1password.com`);
1. either the desktop app's **CLI integration** enabled (1Password →
   Settings → Developer → "Integrate with 1Password CLI") or a
   `op signin` session, so a read can actually authorize.

Verify with a real read before blaming anything else — **writing the
value to `/dev/null`, never to your terminal**:

```sh
op read "$DS_OP_LINEAR_REF" --account "$DS_OP_ACCOUNT" --out-file /dev/null
```

Exit 0 means the reference resolved; a non-zero exit names the failing
reference. `--out-file` rather than a shell redirect keeps this a single
bare command, so it needs no compound.

**Never `op read` a credential into the transcript.** This used to be
written here without the `--out-file`, which is the whole hazard: a
credential echoed into a transcript is in the session log, in any
transcript-mining pass, and in whatever the operator keeps — and
**rotation is the only remedy**. To check that a reference resolves,
discard the output as above, or let `op run` fail, which names the
failing reference without printing the value. To *use* a credential,
wrap the consumer in `op run --env-file`, so the value exists only in
the child process's environment.

Same principle as keeping real `op://` item names out of committed docs,
applied to a different surface: there the risk is the repo, here it is
the transcript.

This is worth stating first because the failure used to be quiet and
land far away: the helper calls `op read`, and a read that resolved
nothing printed one warning and launched anyway, so the first symptom
was an opaque MCP error mid-session. The launch now refuses instead
(the secrets gate, below), so **a refusal naming a service is the
signal**: fix the credential and re-run, and do not read a later MCP
error as the primary fault.

`LINEAR_API_KEY` and `GITHUB_MCP_PAT` are secrets, so unlike the ids
above they are never written into a config file. A `_ds_secrets` helper
resolves them from 1Password, and every session-*starting* helper calls
it before launching Claude Code (`cdds` does not — it only changes
directory).

**The function is committed; its coordinates are not.** `_ds_secrets`
lives in `.claude/shell/init.zsh` with the rest of the family, and reads
the account, vault, and item names from three shell variables:

```sh
DS_OP_ACCOUNT='<account>.1password.com'
DS_OP_LINEAR_REF='op://<vault>/<linear-item>/credential'
DS_OP_GITHUB_REF='op://<vault>/<github-item>/credential'
```

**Define those in the untracked runtime config** (`~/.zshrc`), alongside
the `LINEAR_*` ids that already live there. **One personal config file,
not two** — that is the operator decision, and the reasoning is that the
separate coordinates file existed to keep *scripts* out of the profile,
so with the function bodies now committed there is nothing left for it
to keep out.

That same file carries the non-secret launch knobs too — the
`DS_MODEL_*` tier table (the substrate section), `DS_AWS_PROFILE`
(the AWS login gate) and `DS_CARGO_POOL` / `DS_CARGO_LANES` /
`CARGO_BUILD_JOBS` (the cargo pool) — each
documented where its consumer is rather than listed twice here. They are
untracked for different reasons: these `DS_OP_*` refs because they are
credential coordinates, those because they name one machine's setup.

**Export every variable a hook, the dispatcher, the machine-load probe
or any Python tool reads** (`export NAME=value`, never a bare
`NAME=value`). A plain profile assignment satisfies the shell's own
check and reads as unset to every subprocess. A plain assignment is
right only for a variable the shell helpers alone read, such as the
three 1Password refs above and the model tiers; the private-key
guard's two `DS_OP_*` variables are read by a hook, so they are
exported.

**The config's shape is committed; its values are not.**
`.claude/shell/runtime-config.manifest.json` has one row per variable
the shell init or a tool reads: kind, required or optional, repo
default, the verbs that need it, and the anchor documenting it.
`.claude/shell/runtime-config.example.zsh` is a copy of the config
holding placeholders only. `runtime_config_check.py --static` (a lint
hook, so CI enforces it) fails on an undocumented read, a stale row, a
knob default that disagrees with the code, a row the example omits, or
an example line assigning a tool-read row without `export`.
`--live` reads an environment: each required row set or missing, each
optional knob at its default or `pinned: NAME=value (default d)`, and
any `DS_*` / `LINEAR_*` name the manifest does not know. The cargo pair
is optional there while `DS_CARGO_POOL=0`, as at launch. It prints a model id,
secret reference or Linear id only as `set`. The morning upkeep pass
runs it as its `config` step, and `_ds_upkeep` exports the shell's
manifest variables to that pass alone, since a Python child sees only
exported ones. It names the ones it had to export in
`DS_CONFIG_UNEXPORTED`, and a tool-read row among them reports
`UNEXPORTED` and counts as missing, required or not. Run by hand,
`--live` sees only what is exported. The
check exists because three knobs were pinned in the profile on
2026-10-28 and the repo had no record of it.

**The names are mid-migration from `DS_` to `DROPSET_`.** Each live
`DS_` row carries a `successor`, the same suffix under the new prefix,
which the check knows but nothing reads yet; the four retired names get
none, and `LINEAR_*` and `CARGO_*` stay as they are. Until the rename
lands, the profile sets both names to the same value, and the example
shows the new line above the old one. `--live` is the way to see what is
left: it lists each new name still lacking where its old one is set,
each pair whose values differ (by name, never by value), and each new
name set while its old one is not, which does nothing yet. Launcher-set
rows are left out, and it prints one summary line when nothing is left.
`--static` fails on a successor read early, so no code reads a new name
before the rename task moves it, and on a live `DS_` row with no
successor, so a row added mid-migration carries its new name too.

**The fleet's size is a budget the machine sets, not a session count.**
`.claude/tools/machine_load.py` reads the pool lock's build queue,
memory, pressure and load, and answers how many more sessions of a
class fit: `building` or `free`, classed per verb as the dispatcher
does ("Session helpers" → `session_dispatch.py`). Every class spends
one ceiling on live top-level `claude` clients (a sub-agent runs inside
its parent's process), the scheduler, curator, analyst and
advisor sessions included; a builder is further refused on the
pool-lock wait. Swap is
reported, never a refusal — macOS leaves a stale residue paged out long
after the pressure behind it has gone. Every launch, and every
resume that knows its session id (all but the bare tag picker), appends
its reading, under the class its `<key>.class` record carries,
to `sessions/<id>.load` and its sample line to `fleet-load.log`, both
beside the substrate markers, and the daily digest's `## Wait` section
reads them back. The probe's knobs sit in the same file. The first two
are **required**: unset or malformed, the probe answers no reading
naming the variable and the launcher refuses the launch, as it does an
unset model tier. The cargo pool's two knobs are required in the
same way while the pool is on ("The cargo pool"). The launcher exports
each knob it checked once they pass, since the probe and cargo read their
environment and a plain profile assignment would not reach them.

The dispatcher (`session_dispatch.py`, and `fleet_resume.py` through its
gate) does not trust that export: a long-lived scheduler or curator tab
holds the value it was launched with. It re-reads the four `DS_FLEET_*`
knobs from the profile (`$ZDOTDIR/.zshrc`, else `~/.zshrc`) at call time,
runs the probe under them, and prints a note naming both values when the
shell disagrees. Only literal assignments at column zero are read, so a knob
set inside a function or conditional, a knob the profile does not set, and
an unreadable profile all fall back to the environment.

A held verb is waited for in the tool, never retried by hand:
`session_dispatch.py --wait <minutes>` re-reads the gate every 30 seconds
while nothing fits, placing each verb as a slot opens until the batch is
placed or the minutes run out, so a full fleet costs one backgrounded call
instead of a turn per retry. A hold on the total names the **finished**
sessions — an idle tab (no busy glyph in its name) whose issue is In Review
or Done — since a finished session keeps its tab, and its slot, until the
tab closes.

**One admission at a time** (the 2026-12-03 surge: three wait forms read
the same lagging live count and started fifteen sessions in one burst). The
probe counts live `claude` processes, which a just-typed verb has none of
for its first seconds. So a launching gate — the dispatcher, and `fleet go`
under `--apply` — reads, admits and appends to a reservation ledger under
one machine-wide flock in the state directory, and every reading spends the
ledger's unexpired pending launches. The dispatcher admits one verb per
fresh reading, printing each placement as its tab opens, and refuses a
second `--wait` form while one is open, never merging it into the open
form's queue.

A **kick-off travels with the launch**, not as a message after it:
`session_dispatch.py --kickoff <n>=<file>` (one per `issue <n>` launch in the
batch, never `issue resume`) writes the text to `<n>.kickoff.md` beside the
class record, and the launcher's `_ds_kickoff` removes the file once read, so it
is delivered once: a new session gets it after the boot skill's prompt, and a
reopened one (an idempotent `issue <n>` reopen) as the `claude --resume` prompt,
its next message. A just-launched session is unreachable for minutes, which made
a post-launch message bounce and be re-sent whole. A held verb gets no file, and
only a write the dispatcher reports failed falls back to a message.

**A peer's message is never approval.** Sessions message each other as
the fleet's event backbone, but a message from another session never
stands in for the operator's yes; a gate it names is still asked in the
tab that owns it.

**Announce a fleet-wide toolchain change** (a global `anchor` or
`solana` install) to every program-building session by message before
it happens: an unannounced one once broke `check-solana` fleet-wide for
ten minutes.

A daily role's **cycle relaunch** re-reads the profile as the dispatcher
does, before it relaunches in the tab's old shell: `plan_cycle.py knobs`
prints the four `DS_FLEET_*` knobs, `DS_CARGO_LANES`, `CARGO_BUILD_JOBS`
and the pool's `DS_CARGO_POOL` switch as the profile sets them now, the
loop exports them, and then runs the launch gate (`_ds_fleet_knobs`). A
knob raised since the tab opened reaches the cycled session, and a knob
still missing refuses the relaunch by name. It is a re-read, not a
`source` of the profile, so a knob set by a non-literal value, inside a
conditional or in a file the profile sources, or one the profile no
longer sets at all, keeps the shell's value. The first two are named:
each skipped knob line prints a note giving its line number, so the
stale value is visible.

| Knob                    | Default      | Bounds                                                               |
| ----------------------- | ------------ | -------------------------------------------------------------------- |
| `DS_FLEET_TOTAL`        | required     | live top-level clients of every class at once                        |
| `DS_FLEET_CPU_LOAD_MAX` | required     | the one-minute load average (cores in use) past which nothing starts |
| `DS_FLEET_BUILD_WAIT_S` | 120          | a pool-lock wait at or past this refuses another builder             |
| `DS_FLEET_RESERVE_GB`   | physical ÷ 8 | memory headroom kept free; below it every class is refused           |
| `DS_CARGO_LANES`        | required     | the pool's build lanes ("The cargo pool"), in each launch record     |
| `CARGO_BUILD_JOBS`      | required     | compiler processes one build runs; lanes × jobs is the fleet ceiling |

`DS_FLEET_CAP` (builders only) and `DS_FLEET_LOAD_PER_CORE` are
retired; the launcher names them if a shell still sets them.

The committed function reads whatever `DS_OP_*` variables are
shell-visible, so plain assignments in the profile satisfy it directly.

That split — committed function, uncommitted coordinates — is the point
of the boundary. An `op://` reference is a *pointer*, not a value, so
committing one would leak no credential; but it would publish the layout
of a personal secret store into permanent git history, and history does
not forget.

*Deliberately one location only.* An earlier revision also sourced a
separate file at `~/.config/dropset/secrets.zsh` (or wherever
`DROPSET_SECRETS_FILE` pointed). That path was removed rather than left
dormant: two supported homes for the same three variables is somewhere
for them to disagree, and the failure is silent — the stale copy wins
and the wrong credential resolves. The profile is the one home.

With no coordinates set at all the helper resolves nothing and warns; an
already-exported `LINEAR_API_KEY` / `GITHUB_MCP_PAT` still wins, so
pinning a key by hand remains the escape hatch.

**Migrating off an in-profile copy — a one-time operator step.** Before
the helper family was committed, `~/.zshrc` defined its **own**
`_ds_secrets` function. Sourcing `.claude/shell/init.zsh` does **not**
remove that older definition, and whichever is defined last wins — so a
profile still carrying its own copy silently overrides the committed
version, which is the real hazard here. Two checks say whether the
migration is done, and note that **neither is a count of `op://`
references**: under the shape above the profile legitimately carries the
two coordinate refs.

- **No personal `_ds_secrets` function definition remains** in the
  profile — only the single guarded line that sources `init.zsh`.
- **No direct exports of `LINEAR_API_KEY` or `GITHUB_MCP_PAT`.** A
  *secret* assigned in a config file is the thing this boundary exists
  to prevent; a `DS_OP_*` *pointer* is not.

Nothing in the repo can do this step — `~/.zshrc` is untracked and
machine-local by design — which is exactly why it is written down here
rather than automated.

Four things about that shape are load-bearing:

- **Resolution is lazy — at session launch, not at shell init.**
  `op read` costs a round trip and can raise a Touch ID prompt, and
  every plain terminal tab would otherwise pay both for secrets it will
  never use. Only the session helpers call `_ds_secrets`, so opening an
  ordinary tab stays instant.

- **The empty-value guard makes it at most one fetch per shell.** A
  second call in the same shell is a no-op, so helpers that chain into
  one another don't re-prompt. It also lets an already-exported value
  win, which is the override path when a key has to be pinned by hand.

- **`--account` is explicit** because the laptop is signed into more
  than one 1Password account, and a bare `op read` cannot disambiguate
  between them.

- **An unresolved (empty) secret warns in `_ds_secrets`; the launch
  refuses it one step later.** The warning alone was not enough
  (below). A read that times out refuses at once instead (below).

**Every launch proves its secrets work, and refuses otherwise.**
`_ds_claude` runs `_ds_secrets_gate` before `claude` starts, and the
bare `issue resume` picker, the one launch that bypasses `_ds_claude`,
runs it too, so no verb can start a keyless session. The gate runs
`.claude/tools/secrets_probe.py`, which makes one cheap authenticated
call per service — Linear's GraphQL `viewer { id }` with the key bare,
GitHub's `GET /user` with the PAT as `Bearer` — and prints one line per
service, `pass` or `FAIL — <reason>`; the reasons, listed in the tool's
docstring, include `LINEAR_API_KEY unset`, `rejected (HTTP 401)`,
another HTTP status and `unreachable (<error class>)`. **No line
carries a value**, and the probe runs in the launching shell, before
the session exists, so nothing reaches its history. On any failure the
gate prints those lines and
`a session secret did not verify — refusing to launch` in the
launching tab, and the remedy is to unlock 1Password and re-run the
same command. `DS_SECRETS_VERIFY=0` skips the probe; the test suites
set it, so no launch test reaches the network.

**Every launch-time read is bounded, and a read past its bound refuses at
once.** A read still waiting on its approval prompt never reaches the gate, and
with nobody at the machine it used to wait forever. So each `op read` in
`_ds_secrets` (the Linear key and the GitHub PAT) and in `_ds_bedrock_env` (the
Bedrock bearer token) goes through `_ds_op_read`, which runs it under
`.claude/tools/run_bounded.py`: the child keeps this shell's standard streams,
session and terminal (so it keeps the tty 1Password authorizes), its stdout goes
straight into the shell's variable without passing through the wrapper, and past
the bound the child is killed and the wrapper exits `124`. The bound is
`DS_OP_READ_TIMEOUT` seconds, an optional runtime-config knob, default 60. A
read that times out signs the CLI out, prints that the 1Password read of
`<NAME>` timed out after `<N>s` because its approval prompt was not answered,
then `NOT launching`, and returns non-zero, so the launch stops there, before
the secrets gate and before any later read waits out its own bound. That wording
is deliberately apart from an **empty** read's `_ds_secrets: <NAME> unresolved`
warning, which still goes on to the gate's refusal. The gate's one re-read of a
rejected value is bounded the same way. The upkeep pass, best-effort throughout,
words it `skipping the upkeep pass` instead and the pre-launch goes on (its
tabs' own reads are bounded in turn). The sign-in gate's own probe read ("The
1Password sign-in gate") runs under the same wrapper and bound, and refuses in
the same words, so no `op read` in the shell init is unbounded.

**The operator's hand check, owed once:** no agent may run `op`, so the
suites prove the bound against a stub `op` that never returns, and one
real launch through the wrapper must be checked by hand: it prompts
once and resolves. If the wrapper ever changes which terminal
1Password authorizes (a prompt on every read, or a read that never
sees the approval), the fallback is a job-and-kill bound in zsh.

The measured case, 2026-11-30: two task sessions and an architect, dispatched in
one batch about two hours after the fleet launch, came up with `LINEAR_API_KEY`
unset (a Linear 401) or never started; one dispatched 15 minutes later was fine.
The cause was the dispatched tab's own read: `session_dispatch.py` typed the
verb into a fresh tab, so every dispatched launch then ran `op read` (before the
hand-off below), and two hours after the last approval the desktop-app
authorization had long idled out (ten minutes), so each read raised an approval
prompt with the operator away. An unanswered prompt fails the read, which
returns nothing; `_ds_secrets` printed its warning into a tab nobody watched and
launched anyway. The verb that never started was most likely still waiting on
its prompt (nobody saw that tab). A race with another tab's `op signout` is not
needed to explain it: past the idle window, every read prompts regardless.

**A rejected value that is set is re-read once.** The empty-value guard keeps an
exported key for the tab's life, so a tab that read a token before a rotation
still holds the old one — the GitHub MCP rejection after the 2026-11-30 token
rotation. When the probe's reason for a value that is *set* is `rejected (…)`
and that secret's own `DS_OP_*` reference is configured, the gate clears it,
runs `_ds_secrets` again (a fresh read, so the usual signout follows) and
re-probes; on a pass it notes `re-read <service> from 1Password` and launches.
Nothing else is re-read: an **empty** value's read already failed this launch,
and a second prompt would only wait out its bound; an **unreachable** service or
another HTTP status says nothing about the value, so an outage refuses the
launch without dropping a working key.

**Rotating a session secret**, either one:

1. Create the new token, and write it into the **same** 1Password item
   the `DS_OP_*` reference names, replacing the old value in place. A
   new item needs its reference updated in the runtime config, which
   reaches only shells opened after the edit.
1. Revoke the old token.
1. Nothing else. Each MCP server's registration expands the variable
   (`${GITHUB_MCP_PAT}`, `${LINEAR_API_KEY}`) when a session starts, so
   the next launch from any tab picks up the new value: a fresh tab
   reads it, and a tab still holding the old value has it rejected by
   the gate and re-read. A session already running keeps the value it
   started with; relaunch it.

**The launcher signs the CLI out after its own reads.** The CLI's desktop-app
authorization is "confined to a terminal session but extends to sub-shell
processes in that window" on macOS, so per tty, not per window; it "expires
after 10 minutes of inactivity" with "a hard limit of 12 hours" (1Password's app
integration security page, `www.1password.dev/cli/app-integration-security`,
read 2026-12-02, which names no setting to lengthen either), and every agent
shell under the tab would inherit it. So once the launch's reads are done — the
Bedrock bearer token included — `_ds_claude` runs `op signout --account` once,
before `claude` starts (`fleet` and the bare `issue resume` picker do the same).
It runs only when a read did, so a key pinned by hand costs no signout. A
refusal inside `_ds_claude`, the secrets gate's included, signs out first; a
launch that refuses before reaching it (a verb or argument check, or the
`schedule` pre-launch's AWS gate) or never reaches it (the pre-launch itself,
whose tabs open elsewhere) leaves the tab warm until the next launch signs out
or the terminal session idles out, and no agent starts on that path. A failed
signout warns and does not stop the launch. Agents keep using 1Password exactly
as before, through the make targets that wrap their consumer in `op run`; the
first such run in a session prompts the operator again — the frontend dev server
and the collectors' start included, inside the session, by the operator's
ruling. Commit signing is untouched: it goes through the 1Password SSH agent,
not the CLI sign-in.

**A day-long sign-in was rejected.** Signing the CLI in once each
morning for the whole day would authorize every process in the login
session against the whole account, agent shells included, and the
launch's own sign-out could not survive it: the first launch to sign
out would end it for every tab after.

**A dispatched tab is handed its dispatcher's secrets instead.** Because
1Password authorizes one tty at a time, every tab a dispatcher opened used to
raise its own approval prompt, and an unattended launch waited out its bound and
refused. The two givers, `session_dispatch.py` and `fleet_resume.py`, hand each
tab they open whichever of the two sent secrets (the Linear key and the GitHub
PAT) their own process holds, so after the operator's morning approval a
dispatched tab needs no prompt for either. A Bedrock-substrate tab still reads
its own bearer token from 1Password at launch until that token's travel lands,
so it is not yet unattended. The mechanism lives in
`.claude/tools/secrets_handoff.py` (the giver) and `_ds_handoff_take` in the
shell init (the taker):

- **One named pipe per launch**, `handoff/<key>.fifo` under the
  session-substrate directory beside the kick-off files, in a directory only the
  user can enter (0700, owned by the user, never a symlink; the pipe itself
  0600). The key is the kick-off file's: the issue number, or a daily verb's
  name. `issue resume` (the picker) gets none. The giver makes the pipe before
  it types the verb. A writer thread waits for the launcher to open it, writes
  once and removes it. A few seconds after its verb is typed
  (`WRITE_TIMEOUT_S`), a pipe nobody opened is removed. Nothing is ever at
  rest.
- **The fixed list** is `LINEAR_API_KEY`, `GITHUB_MCP_PAT` and
  `AWS_BEARER_TOKEN_BEDROCK`, in code on both sides. Adding a name is a design
  change, not a patch. Only the first two are sent today; the Bedrock token's
  name is accepted but left unexported, because its travel across substrates is
  a separate change.
- **The taker runs first.** `issue`, `schedule`, `curate` and `analyze` set
  `_ds_launch_key` and take their pipe before anything else, and `_ds_secrets`
  calls it again (a no-op once taken). The read is bounded by
  `DS_HANDOFF_READ_TIMEOUT` seconds (an optional knob, default 5), with shell
  tracing off. A payload over 16 KiB, or one with any line that is not
  `NAME=<printable token>` for a listed name, is discarded whole. A carried
  value fills only an empty variable, so a key pinned by hand still wins.
  Anything still empty falls back to the bounded 1Password read above, and a
  launch that needs no other read (an anthropic-substrate one handed both)
  makes none and so no sign-out.
- **The gate's re-read is unchanged.** A handed value rotated since the morning
  is rejected and re-read once, like any held value; the one addition is its
  notice, which names the secret and says the dispatcher holds a stale value,
  so the operator can close and relaunch the dispatcher's session. Unattended,
  that re-read times out and the launch refuses, naming the secret.
- **A typed verb is unchanged**: it finds no pipe and reads 1Password itself.
  The hand-off is keyed on the launch, never on the verb's name. A pipe with no
  writer (its giver died) times out, is removed and falls back. So does a pipe
  another process read first (the giver removes it after its one write, or the
  launcher's read comes back empty). A pipe that vanishes under the giver drops
  that launch alone. The two sides tolerate each other's absence. A
  giver without the change opens a tab that finds no pipe. A launcher without
  it ignores the pipe, which the giver removes at its timeout.

**No value is ever shown.** A value moves only from the giver's environment to
the pipe to the receiving shell's environment. It is never an argument, a typed
line, a tool call's input or output, or a file's content. Neither giver prints
one on any stream, dry run included (the dry run names the secrets it would
hand over). Every error names the key or the secret, and an exception in the
writer is reported by its class alone. The launcher prints nothing it read.
`test_secrets_handoff.py` and the shell launcher suite search every output
stream for the stub values over the success, timeout, dry-run and
forced-exception paths.

**A 1Password SSH prompt naming a private key, raised by any process
but the cockpit (the mainnet cockpit TUI, whose prompts the operator
approves with biometrics; defined under "The private-key guard hook"
above), is refused** — the commit-signing key's prompt from git
excepted.

The coordinates above are placeholders. The real account domain, vault
name, and item titles appear only in the untracked runtime config —
never in a symlink into a tracked config repo — so substitute your own.
Naming the real ones here would buy a reader nothing (they have to
substitute regardless).

**Editing the profile does not reach a running session.** An agent's
Bash shells initialize from a **snapshot** captured when the session
started (under the shell-snapshots directory in the Claude home), not
from a live read of `~/.zshrc` or `~/.zshenv`. So adding or changing a
`DS_OP_*` coordinate — or any environment variable an agent needs —
takes effect only in a session launched **after** the edit; a
mid-session edit reaches the running session not at all. This is stated
here because this section is exactly where someone looks when a
variable fails to appear, and it once cost a wrong instruction to the
operator ("re-source your profile and retry", which cannot work).

### The frontend's server-side API keys

The frontend's route handlers read two server-only keys,
`DFLOW_API_KEY` and `JUPITER_API_KEY`, which lift the per-IP limits a
crowd behind one venue Wi-Fi would otherwise share (DFlow's only under
the endpoint selector below). They follow the
same boundary by a different mechanism: the consumer is a dev server,
not a session, so `_ds_secrets` does not resolve them. Instead the
git-ignored `frontend/.env.local` holds each as an `op://` reference
under the consumer's own name, and whenever that file carries an
uncommented `op://` line, `make frontend` (and
`make frontend-localnet`) run the dev server under
`op run --env-file`, so the value exists only in that process's
environment. The app refuses an `op://`-prefixed value at startup, and
each handler answers a 500 per request: that is what a bare `pnpm dev`
over that file hands them. Under `make demo` the frontend runs in the
background with its output in a log, so an `op` that cannot authorize
shows up only there, as a frontend that never comes up. Unset, both
keys are simply absent and the browser calls the public endpoints
directly, so a checkout with no 1Password access loses nothing. The
browser uses the DFlow key only under `DFLOW_ENDPOINT=production`, the
explicit endpoint selector a mainnet production build must set; the
key alone no longer selects DFlow's production endpoint, and the DFlow
routes answer a 500 without it rather than falling back to the
developer endpoint. The keyed RPC provider follows the same mechanism:
`RPC_PROVIDER_URL` and `RPC_PROVIDER_WS_URL` hold its URLs whole (the
key rides the query string), with `RPC_PROVIDER_ORIGIN` beside them,
behind the app's own `POST /api/rpc`, and
`make frontend-keyed-check` is the operator's keyed run that confirms
none of it reaches a browser. No agent session holds that key. The
placeholders, the selector's rules and the Vercel variables live in
`frontend/.env.example`.

### The cockpit's mainnet RPC URL

A paid provider's mainnet endpoint carries its API key in the URL, so
it is never typed: a typed export puts the key in shell history,
scrollback and the environment of every later process in that tab.
Instead `DROPSET_MAINNET_RPC_URL` holds a **pointer**, an
`op://<vault>/<item>/<field>` reference exported once in the profile.
A reference is not a secret, so it may sit in a config file and in
every shell's environment. The item holds the whole URL in one
concealed field and lives with the other API keys, not in the
private-keys vault: an RPC URL can be rotated and is not a key.

The cockpit binary dereferences the pointer itself, in mainnet mode
only, after its agent-shell refusal (so an agent shell can never raise
a 1Password prompt). It runs `op read <reference>` as a direct
subprocess, with fixed arguments, no shell and a timeout, adding
`--account` from `DROPSET_OP_ACCOUNT` when that is set;
`make tui-mainnet` passes the make variable of that name, from the
collectors' enclave file, into the cockpit's environment. The result
is held in memory and handed to the RPC client, never placed in the
process environment, written to a file or printed. Then it runs
`op signout` for the same account, before the typed confirmation and
the first frame; a failed signout is one warning line, and the CLI's
authorization idles out on its own.

The variable's value is treated four ways:

- **An `op://` reference** is dereferenced as above.
- **A loopback URL** (`http(s)://127.0.0.1` or `localhost`) is
  admitted untouched for the dress rehearsal; 1Password is not
  touched, and the rehearsal's own checks apply unchanged.
- **The keyless public endpoint**, `https://api.mainnet-beta.solana.com`
  exactly, is admitted only in a session that can spend nothing: the
  ephemeral wallet with no leader, quote or program key. That is the
  case `make mainnet-demo` launches, and that target always passes the
  public endpoint, so the watch-only demo never dereferences the
  exported pointer.
- **Anything else**, a literal `https://` URL included, is refused
  with a message saying a mainnet endpoint is never typed and pointing
  here. The value is not echoed.

A failed or timed-out `op read` refuses the launch: `op`'s own error
is shown, then one line naming the variable. An empty result, or one
that is not an `https://` URL, is refused without being printed.

**One endpoint.** The cockpit takes exactly one endpoint from exactly
one reference: no secondary variable, no fallback reference, and no
public-endpoint default when a read fails. Everything downstream (the
genesis-hash check, the typed confirmation, the client) receives the
resolved URL exactly as it would a typed one, and every sink that
renders text (the log pane and its file, the vault view, the launch's
error exit) reduces the endpoint to its host, since an HTTP client
error commonly prints the request URL.

The read's prompt is the 1Password CLI's **authorization prompt**, not
an SSH key prompt, so the rule refusing any private-key prompt from
anything but the cockpit does not apply to it. An `op` planted earlier
on `PATH` is **not** defended against: a process that can plant one
already runs as the operator.

## The cargo pool

`.claude/shell/init.zsh` exports four variables (`_ds_cargo_pool`) whenever
the shell is inside a dropset checkout, so every cargo there pools its
compile load with no Makefile or CI in the loop. Cargo reads them from the
environment, and every session verb `cd`s into the repo before launching,
so the session — and every Bash command its agent runs — inherits the pool
(the launcher re-points it at the session's worktree first; see below).

- **`CARGO_TARGET_DIR`** is the checkout's **lane** (see "Lanes" below):
  `$CARGO_HOME/target/dropset` for lane 0 and `…/dropset-<lane>` for the
  others (Cargo home defaults to `~/.cargo`), beside the registry. A few
  build directories for every worktree, so dependencies compile once per
  lane instead of per worktree (20–30 GB each). Dependency artifacts from
  different branches coexist, because
  cargo keys each by its exact version and features; the final binaries it
  copies to the top of `debug/` or `release/` are last-build-wins (see the
  carve-outs below). Cargo locks the directory for
  each compile's length, so two worktrees building at once in one lane
  take turns at full width. The only visible change is cargo's one-line
  `Blocking waiting for file lock on …` message. **The lock covers
  compilation only**: `cargo test` releases it before running its
  doctests (measured), so a doctest compiles (rustdoc) against the
  lane's artifacts while a sibling builds. Distinct per-checkout slots
  keep a sibling's build out of them, but a slot deleted under a
  doctest fails it: a sibling's `cargo clean -p` gives
  `extern location … does not exist` (measured). The `E0463` form
  appears in session logs, on a transitive crate or on rustdoc's
  compile of the crate itself with the rlib untouched, and was not
  reproduced. Its one known site, rustdoc compiling `dropset_indexer`
  under `Doc-tests dropset_indexer`, is off the plain `cargo test` that
  `make test` runs: that crate holds no doctest, so its manifest sets
  `doctest = false` (a doctest added there needs the pass back on). An
  explicit `cargo test --doc` overrides the flag and still compiles it
  (measured). The writer is still not found, so another library crate
  depending on the SDK can fail the same way. `E0463` stays the only
  form `verify_head.py` retries, by re-running `cargo test --doc` less
  every crate whose lib sets `doctest = false` (read from
  `cargo metadata`; unreadable metadata skips none), and its verdict
  line then records the lane, the key and each missing crate
  (`race=lane:…,key:…,crate:…`), the evidence for a reproduction
  spike. A key naming another checkout points at a shared key; one
  naming its own checkout means the writer is not yet found.
- **`CARGO_BUILD_JOBS`** comes from the runtime config, **required**
  like the lane count (see "Lanes" below): the hook no longer derives
  it. Exported, it also bounds any cargo outside the lock.
- **`RUSTC_WORKSPACE_WRAPPER`** and **`CLIPPY_CONF_DIR`** are the
  per-checkout keys: the checkout's own
  `.claude/shell/rustc-workspace-wrapper` (a passthrough) and the
  checkout's root. Without them a workspace crate is **not** keyed by its
  inputs. Cargo hashes its path relative to the workspace root, the same in
  every worktree, so all worktrees share one artifact slot per crate. Cargo
  then judges that slot fresh by this checkout's source mtimes against the
  last build, whichever worktree ran it. An edit older than a sibling's
  build is silently skipped: a false `no method named …` on code just
  written, or a pass on code never compiled. Check, build and test are all
  affected, not only clippy. The wrapper's path re-keys the workspace
  crates alone, so dependencies stay shared. Clippy swaps that wrapper for
  its own driver but tracks `CLIPPY_CONF_DIR`, so the second key makes it
  rebuild instead. Clippy thus still has one slot per crate, and two
  worktrees alternating `cargo clippy` re-lint each other's crates. No
  `clippy.toml` exists, so the second key changes no lint configuration (a
  future one belongs at the root). These two and the lane follow a
  `cd` into another checkout. A child shell inherits them without the
  hook's record of what it exported, so the hook treats any value shaped
  like one of its own (a lane directory, a checkout's key) as its own; a
  hand pin is any other value. A
  branch that predates the wrapper gets neither, and so keeps the old
  sharing until it rebases. Cargo's own content-hash freshness
  (`-Zchecksum-freshness`) would retire both keys, but it is nightly-only.

**Scoped to dropset checkouts, never machine-wide.** A `chpwd` hook
re-evaluates on every directory change: inside the base repo or any
worktree under it all four are exported, and leaving unsets the ones the hook
set while they still hold its value (a value pinned by hand survives). In
another Anchor repo the pool
would be actively harmful: Anchor reads the program keypair from the
target directory's `deploy/` and creates a random one when it is missing,
so `anchor keys sync` would re-key that repo.

**A launched session gets its worktree's values, not the base's.** Every
verb launches from the base checkout and `claude -w` enters the worktree
inside the CLI, where no `chpwd` fires, so on its own the hook would hand
every session lane 0 and the base checkout's keys — the shared slot the
keys exist to prevent. Every launch therefore goes through
`_ds_claude_pooled`, which evaluates the pool for the worktree it is
about to start (`_ds_cargo_pool <dir>`, when that directory exists) and
re-evaluates for the tab's own directory once the session exits, however
it exits. A fresh `task` once bypassed it and launched on the base keys.
A worded tag's worktree would be created by the CLI itself, after that
point, and its session would keep the base keys — one reason `issue` and
every role's start refuse a word at launch (see "Architect sessions:
temporary worktree, no PR").

### Lanes

One pool serializes every build through cargo's lock, and one build
cannot fill the machine: its tail is serial (the last large crate, the
link step; rustdoc runs one thread per crate). Measured with one lane, the
machine sat about half idle at load 12–17 on 18 cores with 9–11 cargo
invocations waiting. Before the pool, six per-worktree target
directories ran six builds at once (load 160). Lanes are the middle:
**`DS_CARGO_LANES`** directories, a worktree on lane
*its issue number modulo the count* (a directory named `<n>`, or a
pre-rename `eng-<n>` / `ceo-<n>`), the base repo and any other name on
lane 0. Lane 0 is the original `dropset` directory, so
`DS_CARGO_LANES=1` is the single pool exactly, and adopting lanes strands
no existing build.

**Both knobs are required, with no repo default.** The lane locks bound
how many builds run at once and `CARGO_BUILD_JOBS` bounds each build,
so the fleet's compiler ceiling is **lanes × jobs**. That budget belongs
to one machine, so the runtime config sets both. While the pool is on,
a launch with either unset or not a whole number of at least 1
refuses and names the variable (`_ds_fleet_knobs`), as an unset model
tier does. A bare shell with no lane count falls back to the single
pool, as it does for a malformed one. The values carried over are 2 and 8.

*Why the defaults were retired (measured 2026-10-28).* The hook used
to set jobs to the cores minus two: 16 on an 18-core machine (6
performance, 12 efficiency). With the old default of two lanes, one
task's start beside a sibling's build ran up to 32 `rustc` processes,
on top of Docker and the frontend. The machine froze on each task start
while the load probe still read green. The operator pinned
`CARGO_BUILD_JOBS=8` in the profile, and the repo had no record of it.
A committed `.cargo/config.toml` jobs bound was rejected because it
would bind CI runners and every other machine. A `nice` wrapper around
cargo was cut outright.

What a lane changes for a session: a worktree waits only on builds in
its own lane, so a full-tree lint or test in an odd-numbered worktree
no longer queues an even-numbered worktree's build behind it. Within a
lane, waiting is unchanged.

The knob lives in the untracked runtime config, beside `DS_CARGO_POOL`.
Its costs:

- **Disk**: one dependency set per lane — the single pool measured 46 GB,
  so two lanes are about 92 GB once each has rebuilt after the daily
  wipe. Between wipes a lane grows (see "Where a lane lives" below).
- **Cold builds**: each lane builds the dependency set once, the first
  time a session lands in it.
- **Memory**: each concurrent build carries its own spike (4–8 GiB) on a
  machine that already runs at 39–43 GiB of 48. The load probe's memory
  check is the red that stops the next dispatch.
- **Dedup**: the per-checkout keys already rebuild workspace crates per
  worktree, so lanes lose only shared dependency artifacts.
- **Imbalance**: issue numbers modulo the count can put the busy sessions
  on one lane. Assignment stays this simple until the wait line shows the
  imbalance costs more than it saves.

**Calibrating it.** The digest's pool-lock wait line (measured per
waiting cargo, so it sees an imbalanced lane) says when to add a lane,
and the probe's memory-refusal count says when to drop one. A memory
refusal every day means one lane fewer: one config line, read by shells
opened after the edit (an open tab keeps its old count until it re-sources
the config).

**The off switch** is `DS_CARGO_POOL=0` in the runtime config, set
**before** the line that sources the init (set later, it takes effect at
the next `cd`). All four then stay unset
and everything behaves as before. A value of any of them that is
already exported wins over the default (for the lane and the two keys, a
value not shaped like the hook's own; see above). CI never sources the
init, so its builds are unchanged.

**Two carve-outs: the Anchor build and the TUI's bots.** Anchor reads the
program keypair from `<target dir>/deploy/` and no flag overrides that path, and
by default it also writes the `.so` and IDL there. A lane's `deploy/` has
no per-branch fingerprint. So `make program-keypair` (and the TUI's deploy
action) stages `keys/AAAA.json` in the current lane's `deploy/` as well as
the worktree's. That key is the same localnet file for every worktree, so
sharing it is harmless, and each lane gets it on its first stage. Every
`anchor build` the Makefile or the TUI runs also writes its outputs back
into the worktree's own `target/` (the `.so` via `cargo build-sbf`'s
`SBF_OUT_PATH`, the IDL via `--idl` / `--idl-ts`), where the litesvm tests
and the TUI read them. `make tui-prebuild` likewise copies the maker and
taker bots from the lane's `debug/`, which every build in that lane
overwrites, into the worktree's `target/debug/`, where the TUI execs them.
One narrow window remains in both: cargo releases the lock when the build
exits, just before the copy, so a second worktree in the lane relinking
the same artifact in that instant can hand this one its build. It is rare,
since the other build must finish its own compile first; a rebuild clears
it. **A hand-typed `anchor build` gets none of this.** Go through
`make program`, or run it as `env -u CARGO_TARGET_DIR anchor build`.

**Cleaning.** `make clean` removes the worktree's own `target/` (plus its
`node_modules` and `.next`), never the pool; `close_session.py` runs it
before removing a worktree. Under the pool that `target/`
holds the Anchor outputs, the copied bots and, until the editor joins,
rust-analyzer's checks. **Never `cargo clean` the pool from a
worktree.** A bare `cargo clean` wipes the current lane, the build of
every worktree on it, and `cargo clean -p <crate>` is no narrower than it
looks: it removes that crate's slots for **every** checkout on the lane,
under their running builds (a likely cause of the "test binaries
vanished" failure). The worktree pruner frees no build artifacts, so the
lanes are where disk accumulates, and the daily wipe below is what bounds
them.

### Where a lane lives, why it grows, and the daily wipe

A lane is a plain directory under the cargo home's `target/`:
`$CARGO_HOME/target/dropset` for lane 0, `…/dropset-<i>` for lane `i`.
Nothing creates it ahead of time. The directory-change hook exports
`CARGO_TARGET_DIR` to the checkout's lane (its issue number modulo
`DS_CARGO_LANES`, the base checkout on lane 0), and cargo creates the
directory on the first build into it. A lane is **serial** because cargo
locks its target directory for a build's length.

A lane **grows without bound**. The workspace wrapper keys every
workspace crate's artifacts by the checkout's path, so each worktree that
ever built on the lane leaves its own slots behind after its worktree is
gone. And a dependency bump leaves the old version's artifacts beside the
new, since cargo never removes what it no longer needs. Measured
2026-10-28: lane 0 at 101 GiB, lane 1 at 42 GiB.

**The bound is a daily wipe.** The upkeep pass's `lanes` step
(`.claude/tools/cargo_lanes.py`) lists each lane and every non-lane entry
under the target root, with its size and whether a cargo build is running
on it right now. The build-queue read is the load probe's own, each
cargo root attributed to the entry its `CARGO_TARGET_DIR` names. It
removes every lane with no build running, and every non-lane entry but a
private target directory (below): the stale two-hex-character
directories of an older layout, a lane above the current count, a
`.wipe-` tombstone left by an interrupted wipe. A lane
with a build running is skipped and the line says so. A session that
opened before the pre-launch and started a build is the usual cause, and
that lane waits for the close-out wipe that evening, or the next
morning's when there is none. **The wipe applies whether or not upkeep
is armed** (operator direction, 2026-10-30): it is a cache clean,
not a destructive item, so
`DS_UPKEEP_ARMED` gates only the worktree prune. A build the process
table missed fails and reruns; the lane is a cache.
The `schedule` pre-launch runs upkeep, so a bare `schedule` triggers the wipe
each morning. The first build on each lane that day pays a cold
dependency build of about five minutes, and every later build is
incremental. The localnet program keypair in the lane's `deploy/` is
re-staged from the committed file by `make program-keypair`, which
`make program`, `make idl`, `make tui-prebuild` and the other program
targets run first.

**There are two wipes; the morning one is the backstop.** The
scheduler's close-out runs the same tool with `--apply` as the last
step of the fleet wind-down, after the roll-call and before the day
report (`fleet-winddown.md` → "The lane wipe"), the one moment every
lane is known idle. The morning wipe still covers a day with no
close-out, a lane the wind-down held, and anything built by hand
overnight.

**A private target directory is the one exception to either wipe.** A
session's private directory (`dropset-<n>` for its issue number; see "A
false error" below) is held while its issue lives or its status cannot
be read, so the close-out wipe, which passes no issue status
(`--closed-issues`), holds every one. An **orphan**, whose issue's status
type is completed or canceled (the worktree rule, never PR-merged), goes
at the morning wipe only when upkeep is armed. Disarmed, it is a
`would remove` row. The closing session's own goes first, at
`close_session.py`'s Done or Canceled close, which removes it before the
worktree and reports the bytes freed. The prune is the backstop for a
session that never closed through the tool.

**By hand, the tool is safe any time.** The target root holds only the
lanes, the private directories and the debris listed above, all of it
build cache, so the tool with `--apply` can be run at any time; it holds
every private directory and costs one cold build per lane. Removing the
target root itself while no cargo runs also clears it, but deletes live
sessions' private directories too, so prefer the tool.
`rm -rf "$CARGO_TARGET_DIR"` while no build runs still clears just the
current lane.

**Adopting it, once.** A session launched before the init change does not
see the variables (see the shell-snapshot note under "Session secrets"), so
the pool fills as sessions relaunch. The first build into an empty lane is
a full cold build. Each existing worktree's own `target/` is dead weight
once its session runs pooled; delete it with `make clean` in that worktree.

**A false error on code you just wrote** (a `no method named …`, an
E0432 / E0609 on a field or item another branch renames, or test binaries
vanishing mid-run) is a session whose keys are not its own. A launch keys
its session through `_ds_claude_pooled`; before that existed, a fresh
`task` handed its session the **base** checkout's keys, so every such
session shared one slot set and a sibling's in-flight rename failed
builds in all of them. Check with `printenv RUSTC_WORKSPACE_WRAPPER`: it
must name this worktree's `.claude/shell/rustc-workspace-wrapper`. When it
names the base checkout, or is unset (a branch that predates the wrapper),
the remedy is a **rebuild under the right key**, never a clean: prefix the
session's cargo and make commands with `RUSTC_WORKSPACE_WRAPPER=<w>` and
`CLIPPY_CONF_DIR=<worktree>`, `<w>` being the worktree's wrapper path
above, which compiles into this checkout's own slots. Failing that, give the
session a private `CARGO_TARGET_DIR` (or `env -u CARGO_TARGET_DIR`, the
worktree's own `target/`): one cold build, no sibling can reach it. Name it
`$CARGO_HOME/target/dropset-<n>` for the issue number, the name the close
and the upkeep prune know. Never delete it by hand: the close does it. Its
existence is itself the signal that the pool misbehaved, so the session
digest flags a session whose Bash commands set it (`CARGO_TARGET_DIR=`
or `--target-dir`), and that flag outlives the directory. Set it that
way, not through an inherited environment, so the digest sees it.

**The editor is not in the pool yet.** VS Code launched from the Dock does
not inherit shell exports, so its rust-analyzer still checks into each
worktree's `target/` with an unbounded job count. A follow-up task hands it
the same values and bounds its checks. Until that lands, the pool is not
complete.

## Session helpers (`.claude/shell/init.zsh`)

The function family that starts and resumes Claude Code sessions is
**committed**, at `.claude/shell/init.zsh`. The shell profile's whole
share of it is one guarded line:

```sh
[[ -r ~/repos/dropset/.claude/shell/init.zsh ]] &&
  source ~/repos/dropset/.claude/shell/init.zsh
```

Source the **base checkout's** copy, mirroring how `settings.local.json`
resolves: exactly one live version exists and worktree copies are inert.
The script says so itself — it derives the repo root from its own
sourced location and warns if that lands inside `.claude/worktrees/`,
because a worktree copy would otherwise make every helper treat that
worktree as the base repo, quietly and plausibly. Guard the line so a
moved checkout costs a no-op rather than a broken shell.

**This replaces hand-copying.** These functions previously existed only
as reference implementations in this doc, which the operator copied into
an untracked `~/.zshrc` — the same failure class as a guard hook with no
wiring: documented, executable nowhere, and drifting with nobody able to
see the drift. It was not hypothetical; the `paps` block published here
never worked (below). Committing the functions makes this doc describe
something that actually runs.

**And the drift ran the other way too — check parity when committing a
personal helper.** (This paragraph and the one above name the verbs by
their **pre-rename** spellings — `aps`, `naps`, `paps` — because that is
what they were called when this happened. The table below maps them to
the verbs that exist now.) The committed family was written from this
doc rather than from the profile, and the profile had moved on: the
operator's own `aps` passed `acceptEdits`, a display name, and
`/init-pr`, its `naps` passed a permission mode, and its base-`cd` did a
`git pull` — none of which the committed copies did. The gap went
unnoticed for a while because every helper still *worked*; it was only
the launch *shape* that differed, and the `acceptEdits` one meant
sessions started via the committed `aps` prompted on every edit. Worse,
the migration that
revealed this found the profile had **never sourced** the committed
script at all — it still carried full personal copies of every helper,
so nothing committed here had ever run.

The lesson generalizes past this one file: when moving an operative
personal script under version control, diff the **behavior**, not just
the shape, and decide each difference deliberately rather than
inheriting it.

**And check that a deliberate decision was the operator's to make.**
The `cdds` pull is the cautionary case: the migration decided *against*
adopting it, recorded the reasoning here, and was later reversed by
operator direction — the pull is now in `_ds_pull` and every verb
inherits it. The reasoning was sound in isolation (a navigation command
making a network call is a real cost) and still wrong, because it traded
away a property the operator was relying on: entering the repo means
having current code. A behavior the operator's own copy had is evidence
of intent, not merely a difference to adjudicate — so the burden runs
the other way, and dropping one wants an explicit ask rather than a
recorded rationale.

**What cannot ride this file:** the guard hooks' `settings.json` wiring.
That is JSON read by the harness, not shell read by zsh, so sourcing
this changes nothing about it — `make hook-wiring` remains the answer
there.

### The verb table

Every verb says the job. This replaced an
`aps`/`raps`/`naps`/`rnaps`/`paps`/`haps`/`caps`/`faps` family in a
clean cut with **no aliases** — the family is small and every launcher
is the operator's own muscle memory, so a half-migration leaving both
names alive was the outcome to avoid.

| Verb                   | Job                                             | Substrate             | Tier      | Sub-agents          | Issue token               |
| ---------------------- | ----------------------------------------------- | --------------------- | --------- | ------------------- | ------------------------- |
| `issue <n>`, task      | worktree session on Linear task n               | the token's, recorded | executor  | the session's       | `[Task/<Substrate>]`      |
| `issue <n>`, chore     | minor non-repo job, base checkout, no PR        | the token's, recorded | helper    | executor if Bedrock | `[Chore/<Substrate>]`     |
| `issue <n>`, architect | design, survey or audit; read-only, temp        | the token's, recorded | advisor   | executor if Bedrock | `[Architect/<Substrate>]` |
| `issue resume`         | the resume picker                               | as picked             | —         | —                   | —                         |
| `schedule [a]`         | fresh day: pass + role tabs; else the scheduler | Bedrock, or `[a]`     | advisor   | executor if Bedrock | — (no issue)              |
| `curate [a]`           | the curator: Backlog→Todo review, no PR         | Bedrock, or `[a]`     | advisor   | executor if Bedrock | — (no issue)              |
| `analyze [a]`          | the morning analyst, base checkout, no PR       | Bedrock, or `[a]`     | executor  | the session's       | — (no issue)              |
| `fleet [go]`           | batch resume                                    | per-window            | re-pinned | per-window          | —                         |
| `models [check]`       | print the tier table; `check` it for free       | —                     | —         | —                   | —                         |
| `cdds [n]`             | not a session verb — navigation                 | —                     | —         | —                   | —                         |

**`issue <n>` is the one issue verb.** It types no role and no
substrate word: the title's issue token names both
(`linear-automation.md` → "The issue token"), and **every launchable
title carries one**, a task's included. `task`, `chore` and
`architect` were removed as typed verbs outright — no alias, no
deprecation line, no refusal stub — and a reload of the helpers in an
open shell drops them there too. Idempotent — a launch already recorded
for the number (its substrate marker exists and its session is found)
reopens on its recorded tier and substrate with no title read, so a
title edited since is ignored, a marker another role wrote reopens that
session rather than starting a second role, and **an unreachable Linear
never blocks a reopen**. A chore or an architect is found by the
transcript under its computed session id, worktree or none, and reopens
by that id, so a pruned architect worktree still reopens; a task is
found by the session resolver. A stale marker (no session found) falls
through to a new launch, never to a picker; a resolver that gives no
answer refuses. Nothing recorded: the title is read
(`verb_check.py <n>`), and a title with no token, `[Operator]`, a
malformed bracket or an unreadable title **refuses the new session**,
naming the fix. Before it starts, it prints the line it resolved
(`2491: architect on anthropic`, or `… (reopen)`), then calls the
role's start internal (`_ds_task_start`, `_ds_chore_start`,
`_ds_architect_start`, each taking the number and the substrate), so
tier, worktree, initial prompt, session-id seed and admission class
follow the role. There is no substrate word, `resume <n>` or `fresh`:
a session keeps its substrate for life, and the credit-pinch override
is an edit to the token before the first launch. `issue resume` is the
picker, secrets gate and subscription guard included, and still
reaches a session whose worktree was pruned.

`[a]` is `anthropic` alone, a daily verb's web-research escape.
**The title guard** (`.claude/tools/verb_check.py`) is the title read:
given a number, it prints `<role> <substrate>` from the token and
refuses everything else, with no elision and no fall-open — an
unreachable Linear or a missing key refuses a new session, since its
boot skill could not read the issue anyway. The dispatcher imports the
same guard (`verb_check.resolve`) to class an `issue <n>` before it
admits it. Every Bedrock launch pins its sub-agents to tiers (see
"Model tiers" below); on the subscription a sub-agent naming no model
inherits the session's, and a named alias runs Claude Code's own
table. A launch into an existing session or worktree keeps the
substrate its marker records — a switch means a fresh worktree. The
table names verbs and tiers only, never a model class or id. **The tier
table itself is in "Model tiers" below.**

**`explore` is retired into `architect`**, the one read-only advisor
verb: the issue body sets its shape (design, survey or audit; the
`architect` skill → "Work shapes"), and the token's substrate covers
the web-research need. `schedule` remains a **base-repo** verb — it
touches the board, not a branch.

**`housekeeping` is retired — deleted, not aliased.** Its upkeep is
`upkeep.py`, which the `schedule` pre-launch runs before the session starts,
and its approvals ride the analyst's one ask. An alias would keep a
name whose meaning changed from a session with a closing gate to a
script. The 30-minute `/loop` cadence went with it and has no
replacement; the daily pass and `upkeep.py prune --apply` by hand
cover upkeep, and audits are hand-filed board work.

### Architect sessions: temporary worktree, no PR

**Every architect session (`issue <n>` on an `[Architect/…]` title) — surveys
and audits included — runs in its own worktree, but that worktree is TEMPORARY
WORKING STATE and the session is READ-ONLY toward the repo: no commits, no PR.**
Durable state is captured in **Linear**; a spec file is **optional** but the
operator's ratification is not — nothing is filed before the operator's yes to
the filing ask; the tasks are then filed **Backlog** plus the
**`Session pending`** milestone and reviewed in the tab through `ratify-staged`,
one checkbox per task, until every one is ticked and uncommented and the whole
set moves to **Todo** in one batch on that answer — never on the session's own
judgment — and anything repo-bound lands later via a **follow-up worker task**.
This is the canonical statement of the mechanism; the `architect` and `schedule`
skills state their own duties and point here rather than redescribing it, and so
does `audit-scope`, which every audit runs through.

Operator ruling, **2026-09-14**, superseding the 09-11 shape
recorded on ENG-1367.

**What names the worktree — the bare issue number.** Every
issue-keyed session, its tab and its worktree directory are named
by the number alone (operator rulings 2026-09-16 and 2026-10-05:
the prefix is dead screen estate, and the number is what the
operator looks up in Linear). `issue` takes the governing
issue as its **only** argument — there is no topic form, so a
design thread with no issue files or names one first.

**One scheme for every session kind** (operator ruling,
2026-10-20): every session is linked to a Linear issue, so its
worktree, branch and purge read the same whatever the verb. This
table is the canonical statement; the `architect` section points
here.

| Launch                  | Worktree    | Branch     | Tier     | Pruned when, and how                                   |
| ----------------------- | ----------- | ---------- | -------- | ------------------------------------------------------ |
| `issue 1196`, task      | `1196`      | `eng-1196` | executor | issue Done/canceled, no open PR; clean and pushed only |
| `issue 1572`, architect | `1572`      | `eng-1572` | advisor  | issue Done/canceled; spec file discarded               |
| `issue 1843`, chore     | none (base) | none       | helper   | nothing to prune                                       |

**A worktree is named for its issue, never a word** (operator
ruling, 2026-10-30): `issue` refuses a worded tag at launch, as
every role's start internal does, and the dispatcher's grammar refuses
one too. A retired free-form launch once made an `exp-<name>` worktree;
nothing needed it, and a worded worktree only
came into existence inside the CLI, after `_ds_claude_pooled` had
keyed the cargo pool, so its session built on the base checkout's
slots.

The session name is the worktree column (`1843` for a chore).
The named exceptions: the daily roles `schedule-<day>` (`schedule`),
`curate-<day>` and `analyze-<day>` keep their day-keyed names (they
have no issue).
**Git branches keep the `eng-` prefix**, because
Linear's GitHub integration links branches and PRs on that form;
`claude -w` cannot choose a branch name (it would say
`worktree-<n>`), so `_ds_worktree_ensure` pre-creates the worktree
on `eng-<n>` (from `origin/main`, untracked) and `-w` reuses it.
Should that fail, the CLI's `worktree-<n>` arrives, `init-pr`
renames it for a task, and the pruner resolves it either way. A
chore runs in the base checkout and must never create a worktree,
`EnterWorktree` included. Two
mirrored normalizers agree on the rule: `_ds_tag_of` in the shell
and `normalize_tag` in `resolve_session.py` both map `1196`,
`eng-1196`, `ceo-1196` and `exp-1196` to `1196`.

**Pre-rename worktrees are grandfathered, not moved.** A live
transcript stamps its cwd into the old path, so renaming an
`eng-<n>` / `ceo-<n>` / `exp-<n>` directory would orphan its
conversation. `cdds`, `issue` and `issue resume` (and so `fleet`) and
`resolve_session.py` look for the bare directory first and then
each old spelling, which is the compatibility seam; a substrate
marker written under `eng-<n>` is still read. Before this, `fleet`
typed `task resume 1572` for an In Review architect thread, the
resolver looked only for `eng-1572`, and the `ceo-1572` worktree
the thread lived in was never reached.

**Pruning is one rule for every session kind.** A worktree or
local branch survives iff it is tied to an **open PR**, or to an
issue whose **status type** is neither completed nor canceled;
everything else is cleanup-eligible (`upkeep.py`, daily, or its
`prune --apply` by hand). It decides
**by the issue, never by the prefix**: `eng-<n>` and every older
spelling (`worktree-<n>`, `worktree-eng-<n>`, `worktree-ceo-<n>`,
`worktree-exp-<n>`) resolve to issue `<n>`. So every issue-keyed worktree is
**protected while its issue is In Progress or In Review and
eligible once it is Done or canceled**. Upkeep passes the eligible
names to `prune_worktrees.py` as **`--closed`**: the issue's work
is settled, so uncommitted changes, unpushed commits and a missing
upstream no longer hold the name — they held a stray branch
forever — and the tree goes with one `--force`. **Only a live
session's lock holds it.** The CLI can leave its lock
(`claude session <n> (pid … start …)`) behind at exit — measured
on a headless run — so a Claude Code lock whose pid is no longer
running is **stale** and lifted; a reused pid, a bare `locked` or
a hand-written reason reads as live, which only skips the tree.
The report names each name's commits ahead of `origin/main` and
its tip: `git branch -D` drops the branch's reflog, so the tip is
the restore handle (`git branch <name> <tip>`) — use it promptly,
since `git gc`'s expiry counts from the object file's or pack's
age, not the deletion, so an old
stray's commits can go at the next gc. A dirty tree's uncommitted
files are discarded for good.

A name passed as **`--merged`** instead — `prune_worktrees.py`
called directly; upkeep's daily pass and its `prune --apply` both
pass `--closed` — keeps the per-**tier** gate, read from the launch's
substrate marker (`tier_of`), never from the branch name. An
**executor** worktree — or one with no marker — keeps the full
refusal: uncommitted changes, unpushed commits, or no upstream with
a commit beyond `origin/main` all hold it. An **advisor** worktree
(`architect`) is removed with one `--force`, discarding
its untracked spec file, which the read-only rule makes expendable
once the issue is Done. A live lock holds it (a stale one is
lifted as above), and so does a commit of its own beyond
`origin/main`, since a read-only session never makes one. The table's
tier column is each verb's own; the gate follows the marker
actually on disk, so a pre-marker worktree of the retired explore
verb, a number whose marker a task launch wrote first, a tree some
other launch made before the architect start reached it (it records no tier
on a tree it did not create), and a
pre-rename-named directory all get the executor gate under
`--merged`. A worded worktree left from before the refusal
(`ceo-<topic>`, `exp-<name>`) matches no issue: it is reported as
unresolvable, never removed. A
canceled issue whose PR is still open is always flagged, never
pruned.

**Two costs of sharing the number across roles, both worth
knowing before relying on the inheritance:**

- **`fleet` reaches such a session through `issue <n>`**, which
  re-pins the tier its marker records as well as the substrate: an
  `advisor` `.tier` reopens the architect session, a `helper` one
  the chore (which has no worktree to resolve), and none the task.
  A worktree with no marker is no recorded launch, so `issue <n>`
  reads its title and starts the token's role there. (This closed
  the first part of ENG-1402.)
- **An architect session writes its marker only on a worktree it creates** (or
  one whose `.tier` already says advisor) and leaves any other tree's marker
  untouched. Its substrate is its own: on a reopen the advisor substrate it
  recorded, else its title token's on a fresh session — never a task marker's.
  The marker keys on the **worktree tag alone**, which a task launch also writes
  — so an unconditional write by an anthropic architect start on 1196 would flip
  a `bedrock` marker and make the next `issue 1196` resume the *implementation*
  session on the subscription, silently. Writing one at all (its substrate,
  advisor `.tier`) is what lets a reopen keep its provider, the pruner lift the
  executor gate, and the fleet cost tool meter the session rather than leave it
  unattributed.

Both are the same root: `<n>` is not a single-owner namespace. It
names a worktree several session kinds can claim, with different
substrates and different pins.

**A chore is the cheap member of the family** — a minor job
whose deliverable lands outside the repo (a key file, a local
deploy, a one-off probe), on the **helper** tier, on the substrate
its `[Chore/<Substrate>]` title token names (`[Chore/Anthropic]` is
the web-research escape). It shares this section's read-only posture
but **not the worktree**: it never produces a PR, so it launches in
the **base checkout** with no worktree, branch or `init-pr`, and its
only prompt is `/chore <n>` — the `chore` skill bootstraps from the
issue, which is the whole brief, and closes by moving it to In Review
and then asking once in the tab to mark it Done, each a
`board_batch.py state` write (`close_session.py` refuses the base
checkout). **A Bedrock launch, resumes included, probes the model
first** — one `maxTokens: 1` Converse call with the agent key — and
refuses with the error on anything but an answer (an alias, which
Bedrock cannot resolve, is skipped with a note): the first chore's tab
403'd on every turn (the agent identity lacked the Marketplace
actions that enable the helper model) and only looked alive.
`models check` cannot catch that, since a control-plane read passes
for a model the account may not invoke. When the refused body names
Marketplace actions, the refusal adds one line naming the fix: the
account has not yet accepted the model agreement (Bedrock subscribes on
a first call, which needs Marketplace actions the agent key deliberately
lacks), so it is accepted once from the admin SSO login. That is not a
credential failure, and widening the agent's policy is not the fix. The
launch writes a substrate
marker with a `helper` `.tier` beside it, so
`issue <n>` — and so `fleet` — reopens the chore by its computed id
on the recorded substrate. A chore
and a task are
separate Linear issues (operator ruling, 2026-10-14), so they should
never share a number; since that is discipline rather than a
guarantee, `issue <n>` reopens whichever role the number's marker
records rather than starting a second one. Like every `issue <n>`
launch it is idempotent, so there is no `resume` word.

There is **no PR to open** — the worktree arrives on its `eng-<n>` branch (see
the table above), as any git worktree must carry one; these sessions simply
never commit to or push it. A spec file, when one is warranted at all, sits
**untracked** in the worktree at the **worktree root**, never under a
repo-shaped path (the `architect` skill → "The deliverable: Linear tasks, and
optionally a spec file"), as `<issue-number>-<topic>.md` — a bare number;
the literal token `ENG-` is not part of the filename. `close_session.py` admits
it in every mode (park, In Review, Done / Canceled) once the issue says where
the spec lives in Linear: `docs/conventions/fleet-winddown.md` → "The stand-down
act".

**Why a worktree at all, if nothing is committed from it.** So
the operator can iterate a spec or plan file **in a real editor**
between turns, which is the whole point of the on-disk
deliverable: they edit faster than they answer serialized
questions. The worktree is where that file lives while it is
being worked; it is not a staging area for the repo.

**Two superseded framings, named so neither gets resurrected.**
Both verbs originally ran in the **base repo**, where a spec
left untracked was protected by nothing: the first one sat
awaiting operator feedback with **its issue already marked Done
while the read-back loop was still open**, and no part of the
cleanup machinery recognized any of it as live work. The 09-11
fix was a worktree **plus an open PR**, reasoning that
the pruner will not remove a worktree holding unpushed work.
That is **superseded rather than unsolved** — and the
distinction matters, because the PR argument is otherwise
tempting enough to reinvent. The failure was the spec file being
the **only copy of live work**. What prevents it is **durable
state living in Linear**, which makes the worktree's contents
expendable by construction and removes any need for a PR to
protect them.

**The protection is a PAIR, and the second half is the one that
actually carries it:**

1. **The state machine keeps the board honest.** **In Progress** while the spec
   is drafted, **In Review** from the filing ask for a session with tasks to
   file (otherwise when the deliverable is handed off), **Done only on the
   operator's ratification** — never self-marked (`architect` → `closeout.md`).
   (This also gates pruning, as it does for an *implementation* worktree: per
   the table above, the worktree is protected while the issue is In Progress or
   In Review and eligible once it is Done or canceled.)
1. **Durable state reaches Linear BEFORE the handoff**, so the
   worktree's contents are expendable *by construction* at any
   moment the state could lie. This is the half that actually
   carries the protection: a worktree removed at any time — by
   hand, by accident, by a future sweep — loses nothing that
   matters.

**Do not read this as "the worktree must not be pruned while the
session is live."** That is the weaker framing and it makes the
worktree sound precious, which inverts the ruling: the worktree
is **expendable**, and that is the property being relied on. The
1313-class failure was the **file being the only copy** — that
is what the ruling forbids, and it is both stronger and more
useful than "keep the issue honest," because it holds even when
the issue state is wrong.

For an audit the pair is already satisfied by design: findings
land as staged issues under `Session pending`, which is durable
from the moment they are filed, so the worktree holds nothing
irreplaceable at any point.

**Two exits, and only one involves a fold:**

- **A spec** is handed to the curator, the body's one reviser, which
  copies it into the implementing issue's body; delete the file.
- **Audit findings** are already durable as staged Linear
  issues, so there is nothing to fold — the session runs
  `ratify-staged`, closes, and the worktree is simply expendable.

**The read-back protocol** — stage 1 writes the design (a file or the issue
body) ending in its task list, names where it is in plain text, lets the
operator edit it in place and reads it back **once** per round; stage 2 is
`ratify-staged`, whose filed tasks sit under `Session pending` — every architect
session's, audit findings included — until the operator's review clears them —
plus the `NEEDS-CONFIRM` / `NEEDS-FEEDBACK` markers and the top-of-file index of
open items, is specified in the `architect` skill and applies to the survey
shape's findings record unchanged — `python3 .claude/tools/spec_markers.py`
included, run on the spec or findings file before any draft is announced (it
checks the markers and the 80-column wrap, which a design written into an issue
body escapes: Linear reflows it), and, for a spec file, its `snapshot` / `diff`
pair for each round's read-back. Naming the path out loud is a **hard
requirement**: the operator works the file through an editor, and cannot edit a
path they were never told.

Two survey-shape rules, both stated in the `architect` skill →
"Work shapes":

- **The spec file is the medium from the first draft.** A survey of
  more than a few findings drafts straight into
  `<worktree>/<n>-<slug>.md` with the markers and index, never the
  scratchpad first. Three survey sessions on 2026-11-25 drafted in
  the scratchpad and then rewrote the whole draft as a spec file when
  the operator asked for one.
- **A survey fan-out returns bounded summaries.** Each sub-agent puts its full
  findings in an appendix file and ends on a summary of at most ~300 words,
  deduped against the sibling lenses its brief names. The summary has a fixed
  shape: one line per finding giving a slug, its severity, a one-line claim and
  the appendix section heading that holds the detail. The main loop builds from
  the summaries and slices an appendix only by that section. Whole appendix
  reads cost those same sessions 30–90k each, replayed for the rest of the
  session.

**What did not change:** `schedule` is still a base-repo verb — the
worktree home moved where these sessions run, not which provider
they run against (`schedule`'s own move to Bedrock is the substrate
section's, below).

`schedule` additionally **gates its launch on a usable
AWS session** — see "The AWS login gate" below. No other verb does.

### The AWS login gate

**`schedule` refuses to launch without a usable AWS session** — the only
AWS-gated verb, since the retired `housekeeping` verb took its gate with it.
It reads cost and account data — the upkeep pass it runs first reports
spend and runs the monthly permission refresh, and the planning
bootstrap reports that spend —
and the login is **interactive**, so a session that discovers an
expired token mid-conversation cannot self-heal. Measured: a scheduler
session's Cost Explorer read failed on an expired session and the spend
report had to be deferred a day. Launch time is the one moment
interactivity is free, because the operator is at the keyboard typing
the verb anyway.

The gate is `_ds_aws_login` in the committed
`.claude/shell/init.zsh`, and its shape is three steps:

1. **Probe** with `aws sts get-caller-identity`. A live session stops
   here, so a valid launch never stops for a login.
1. **Log in** with `aws sso login --use-device-code --no-browser` only
   if the probe failed.
1. **Re-probe**, and refuse the launch if *that* fails.

**The login is the device-code flow, with the browser left to the
operator.** The plain flow opens the default browser, which silently
signs in as whichever identity that browser already holds: an admin
login can complete as the PowerUser and then fails at role-credential
fetch with no access. `--use-device-code` prints a URL and an
eight-character code to type on the AWS page, and `--no-browser` keeps
the CLI from opening the URL itself, so the operator picks the browser
(incognito if need be) and with it the identity. It replaced
`aws login --remote` on operator direction (2026-10): that flow takes a
long authorization code back by paste, and the device code is short
and typed on the AWS side. A login you run by hand takes the same
flags.

**The profile must be an SSO profile.** `aws sso login` refreshes only
a profile carrying `sso_session` (or the legacy inline
`sso_start_url`); a `login_session` profile written by `aws login`
fails with `Missing the following required SSO configuration values`.
Once the probe has failed, the gate checks that shape with
`aws configure get` — a local read, safe on the hot path — and on a
non-SSO profile **refuses** with the `aws configure sso` instruction
rather than falling back to `aws login --remote`, so there is one login
path and no guessing which ran. To convert a profile, run
`aws configure sso` (reusing the existing SSO session name) and name
the result after the profile the gate probes, or add `sso_session`,
`sso_account_id` and `sso_role_name` to its stanza by hand.

**Step 3 is the load-bearing one.** A login can exit 0 having left a
profile that still cannot call STS, so the gate trusts the probe rather
than the login's exit status: the invariant defended is "this session's
credentials **resolve**", never "a login ran".

**Two bounds on that invariant, because the stronger phrasing is wrong.**
`sts:GetCallerIdentity` is authorization-free — it succeeds for any
signature that verifies — so a green gate does **not** prove Cost
Explorer is readable, and on this account cost access is separately
gated (a root-only billing toggle, and `PowerUserAccess` does not cover
everything). And the probe checks validity *now*, not remaining
lifetime: a token with a minute left passes, while SSO tokens are
hours-scoped and a scheduler session is long-lived and resumable. So the
gate **narrows** the mid-conversation failure rather than closing it.
Reading the SSO cache's `expiresAt` and re-logging below a threshold
would close more of it; that is deliberately not built.

Measured on `aws-cli/2.38.4`: `aws sso login help` lists both
`--use-device-code` and `--no-browser`. An expired SSO profile fails the
probe with `Token has expired and refresh failed`.

**The profile is untracked runtime config.** Set `DS_AWS_PROFILE` in the
runtime config alongside the `DS_OP_*` coordinates to pin one; left
unset, the CLI resolves its own default, which is the common case. It is
not a committed constant because this account's profile names carry the
account id.

Three deliberate bounds on the gate:

- **An absent `aws` CLI warns and launches anyway.** The gate exists to
  catch an *expired token*, which is the measured failure. A machine
  with no `aws` has nothing to log into, and blocking there would make
  the committed verb unusable on a checkout without AWS. A *failed or
  dismissed* login is a different condition and does stop the launch.

- **An `aws` too OLD for `sso login --use-device-code` takes that same
  branch.** It is the same "AWS is not set up here" shape, so it warns
  and launches — on an SSO profile only, since a non-SSO profile is
  refused first by the shape check above, old CLI or not. Without this
  it would be strictly worse than having no CLI at all: the login fails
  on the unknown option, the re-probe fails, and the verb refuses to
  start — while a machine with no `aws` starts fine.

  **The gate detects this AFTER the failed re-probe, not before the
  login**, by looking for `--use-device-code` in
  `AWS_PAGER= aws sso login help`. That ordering is a safety
  property, not an accident: `help` renders through groff and a pager,
  the one part of the CLI that can fail for reasons unrelated to whether
  a flag exists. Deciding the *hot* path on it would mean a broken
  pager on a **current** CLI silently warn-and-launching every expired
  session — the exact failure the gate exists to catch. Placed after the
  re-probe it can only widen an outcome that is already a refusal. The
  price is one stray unknown-option error from the attempted login on a
  genuinely old CLI, which the warning tells the operator to ignore.

- **`architect` is not gated.** It argues design rather than reading
  cost data, and an interactive login is a poor thing to stand between the
  operator and a design thought. Add it only if an architect session is
  actually found wanting one.

**One consequence worth knowing: the login blocks on the operator.** That
is exactly right for a verb the operator types — which `schedule` is,
being the verb that opens the day. It would be
wrong for a verb typed into a tab by automation, so note that
`session_dispatch.py` dispatches `issue <n>` verbs, which run on Bedrock and
are deliberately **not** gated. Keep it that way: gating a dispatched
verb would hang a tab nobody is watching, waiting on a device code.

It runs **after** `_ds_subscription_guard`, which matters: the guard clears an
`AWS_REGION` inherited from a previous `task` in the same tab, and the
AWS CLI reads that variable, so probing first would probe under the
Bedrock launcher's environment rather than the operator's own.

### The 1Password sign-in gate

**`schedule`, `curate` and `analyze` refuse to launch when the 1Password
CLI cannot read**, before any marker, session id or transcript of the
launch exists. Measured 2026-11-29: a macOS update reset the CLI's
desktop-app integration, the Bedrock token read failed with
`You are not currently signed in` part-way through a launch, and what
that launch left behind made every later `schedule` read the day as warm,
skipping the pre-launch until the operator moved a transcript by hand.

The gate is `_ds_op_gate` in `.claude/shell/init.zsh`: one `op read`
of a configured `DS_OP_*` reference with the value discarded, so it
prints no secret. `op account list` would not do, since it lists
configured accounts whether or not they are signed in. On a failed
read (other than a timed-out one, below) the verb prints one line
naming the recoveries — unlock the 1Password app, check Settings →
Developer → "Integrate with 1Password CLI", run `op signin`, or, where
it helps, launch `<verb> anthropic` — and stops. The probe is bounded
by `DS_OP_READ_TIMEOUT` like every
other launch-time read ("Every launch-time read is bounded", above): one
whose approval prompt goes unanswered signs the CLI out and refuses
with the timed-out wording.

- **It probes only when a read is pending**: coordinates set and a
  value they resolve still empty in the shell, so a tab already holding
  its keys is not prompted again. The Bedrock token counts unless the
  typed word is `anthropic`. The pre-launch probes **always**, since the
  curator's and analyst's tabs it opens are new shells.
- **It runs first in the pre-launch**, before the AWS login gate, so a
  signed-out CLI stops the morning before the interactive login and the
  minutes-long upkeep pass.
- **A launch that fails after the gate leaves the day fresh.** Once a
  daily-role client exits, a transcript recording no successful
  assistant reply is renamed `<sid>.jsonl.stray` beside itself (never
  deleted; a successful reply anywhere keeps it), so it neither makes
  the day read warm nor gets resumed. And the day's
  `plan-prelaunch-<day>` marker makes the day warm only once the
  morning **left a session** — a curator or analyst transcript of that
  day, or one still starting — so a pre-launch whose tabs all failed
  reads as fresh, whatever the upkeep pass stamped, and the next `schedule`
  is a pre-launch again. "Still starting" is the
  `<kind>-starting-<day>` mark a `curate` or `analyze` launch holds,
  with its shell's pid, from the verb typed until it returns
  (`_ds_morning_run`): without it, a `schedule` typed while those tabs wait
  on their 1Password prompts would start a second morning. A mark
  whose pid no longer runs (a tab closed outright) is ignored. Of
  `.claude/session-substrate`, only those files and the
  `plan-cycle-<day>` counter bear on freshness; the rest of the
  directory is resume state, and nothing here deletes from it.
- **`<verb> anthropic` is offered in the refusal only where it is a way
  round**: a daily role whose shell already holds the session keys, so
  the Bedrock token is the one read left. The pre-launch's new tabs
  read every key afresh, so it never offers it there.
- **It is a shell gate in the operator's own terminal, never an agent
  step**: the private-key guard keeps `op` out of agent sessions, and
  nothing read is written to a file or exported beyond what the launch
  already resolves.

#### "AWS changes take a while to get picked up" — the two mechanisms

The observation is real, but it names **two** different things. It is
worth asking which of the two has a number worth designing around;
neither does:

- **SSO session expiry** is a *local* credential cache.
  `aws sso login` refreshes it and the result is usable immediately; there is no
  propagation involved. This is the failure the gate above handles, and
  it is the one that actually bit a scheduler session.
- **IAM policy propagation** is genuine eventual consistency. AWS
  documents IAM as a distributed, *eventually consistent* service whose
  caching "can add time", with changes not visible "until the previously
  cached data times out" — and publishes **no bound**. Its own guidance
  is to "verify that the changes have been propagated before production
  workflows depend on them" rather than to wait a fixed interval
  ([IAM troubleshooting][iam-consistency]).

So the honest conclusion is that there is **no latency figure to design
around** — AWS declines to give one, and an invented one would be worse
than none. Verify a permission change by retrying the actual call.

**Not measured here:** the wall-clock for a policy change to take effect
on this account specifically. The experiment, if it is ever worth
running, is to attach a trivially-checkable grant and poll the
corresponding call until it succeeds, recording the elapsed time — one
data point, and an unbounded mechanism does not become bounded by
sampling it once, which is precisely why this stayed unmeasured rather
than being turned into a constant.

### Substrate: which provider a session runs against

**The rule is capability, not attendance.** A session runs on Bedrock
unless it needs something Bedrock lacks — web search or deep research
(web fetch works there; see below). An `architect` takes **its title
token's substrate**: `[Architect/Anthropic]` for that need,
`[Architect/Bedrock]` otherwise.
Sub-agents are *not* a differentiator:
Opus-spawning-Opus sub-agents are verified working on Bedrock.
Survey and audit work left the subscription once an audit's sub-agent
fan-out (ten at 1.0M–2.3M input each) spent the session window and
most of the weekly one. `schedule`
left it so a scheduler session is priced: on the subscription it has no dollar
figure. `schedule anthropic` is its way back.

**What Bedrock actually lacks**, measured 2026-10-23 from a Bedrock
`task` session's tool listing (the harness's tool set follows the
provider, not the verb): **`WebSearch` is absent**; `WebFetch` is
listed and answered a live fetch, and no deep-research tool is
listed. So the capability reason to leave
Bedrock is web **search**; a known URL fetches fine.

An earlier framing split on **attendance** (unattended work goes to
Bedrock) and was superseded. Who is watching says nothing about which
tools a session needs, and the verbs that actually broke on Bedrock
broke on capability.

**The 5-hour subscription window has no verb opening it by default.** It was the
retired `housekeeping` verb's one non-capability reason to stay on the
subscription, then `schedule`'s; with `schedule` on Bedrock, the day's first
anthropic-substrate session opens it — an `architect`, or any verb's `anthropic`
escape.

**What a Bedrock launch exports:** `CLAUDE_CODE_USE_BEDROCK=1`,
`AWS_REGION`, `ENABLE_PROMPT_CACHING_1H=1`, and
`AWS_BEARER_TOKEN_BEDROCK` resolved from 1Password at launch. Every
Bedrock launch also binds the sub-agent slots to tiers — the `haiku`
one only when the background tier is set — scoped to the one `claude`
command (see "Model tiers").
An anthropic launch exports none of them —
**the absence of `CLAUDE_CODE_USE_BEDROCK` IS the subscription pin**, which is
why an anthropic launch *clears* those variables rather than merely
warning about them (see below). **Neither exports the model**: every
verb hands its tier's model to `claude` as an `ANTHROPIC_MODEL`
assignment scoped to that one command, the same on both substrates, so
no pin outlives the session into the tab.

**Two classes, and conflating them gets it wrong in both directions.**
The five Claude variables are *owned* — nothing else sets them, so they
are cleared outright. `AWS_REGION` and `AWS_BEARER_TOKEN_BEDROCK` are
*shared* with the operator's own environment: an `AWS_REGION` from the
shell profile, or a bearer token exported by hand (which the `${VAR:-…}`
form exists to honor, so running with no 1Password coordinates at all is
supported). Clearing those outright destroys values the launcher never
owned, and destroying the token in particular makes the *next* `task` in
that tab fail against config the operator chose not to set.

So a subscription verb **undoes a launch** rather than clearing: the launcher
records what each shared variable held beforehand and what it installed,
and restores the former only where the current value is still the
latter. That is what makes three otherwise-broken cases come out right —
a subscription verb in a tab that never launched (leave them alone), a second
`task` in one tab (the first launch's record wins), and a value the
operator swapped by hand afterwards (recognized as theirs, kept).

### Model tiers: the role → model table

**Models are named by the capability a role needs, never by model
family and never by substrate**, because the models get renamed out
from under us. A family name (`opus`, `haiku`) drifts the first time a
role changes family, and Claude Code owns those as its own alias slots.
A substrate name ("seat") breaks the first time the top model leaves the
subscription. "Frontier" was rejected too: the executor's model can be
newer than the advisor model. **Advisor / executor** follows the
pairing Claude's own docs use for the advisor tool — the advisor
decides, the executor carries the work out — so the nouns describe the
roles and outlive any model. **Helper** is the third role: minor
non-repo jobs that merit neither, on a cheaper (Sonnet-class) model.

| Tier         | Verbs                                                                     | Default substrate                                  | Unset                |
| ------------ | ------------------------------------------------------------------------- | -------------------------------------------------- | -------------------- |
| `ADVISOR`    | `schedule` `curate`, `issue <n>` architect                                | `schedule` `curate` bedrock; architect token's     | refuses to launch    |
| `EXECUTOR`   | `issue <n>` task, `analyze`, Bedrock sub-agents, the Bedrock `opus` alias | task token's; `analyze`, sub-agents, alias bedrock | refuses to launch    |
| `HELPER`     | `issue <n>` chore, the Bedrock `sonnet` alias                             | chore token's; the alias bedrock                   | refuses to launch    |
| `BACKGROUND` | Claude Code's small slot                                                  | follows the session                                | warns (Bedrock only) |

**The model id lives ONLY in the runtime config, never in the repo.**
Models ship every couple of months and the tiers exist to hot-swap
them, so the repo version-controls the variable names and this schema
and pins no model at all — not in the launcher, not in a fallback, not
in this doc. A new model is one edit to the runtime config:

```sh
DS_MODEL_ADVISOR='<model-id>[1m]'
DS_MODEL_ADVISOR_SUBSTRATE=anthropic   # optional; the default; architect only
DS_MODEL_EXECUTOR='<model-id>[1m]'
DS_MODEL_EXECUTOR_SUBSTRATE=bedrock       # optional; the default
DS_MODEL_HELPER='<model-id>[1m]'
DS_MODEL_HELPER_SUBSTRATE=bedrock         # optional; the default
DS_MODEL_BACKGROUND='<model-id>'
```

An unset advisor, executor or helper model refuses to launch and names the
variable, rather than quietly running a committed id that has gone a
generation stale — the slip that motivated the tiers. Three details
are decisions rather than omissions:

- **One id serves both substrates.** Claude Code maps a first-party id
  (`claude-<family>-<version>`) to the `us.anthropic.` cross-region
  profile when it runs on Bedrock (measured from its request log), so
  an override flips the provider without a second spelling. A
  Bedrock-form id still works on Bedrock; it is just not portable.

- **The background tier has no substrate variable.** It is Claude
  Code's small/fast slot, which its docs illustrate only with session
  title generation — a failure there degrades a nicety, never task
  output — and it goes to whichever provider the session is on. It is
  pinned on Bedrock launches only; on the subscription Claude Code's own
  default is right, and per the same docs a Bedrock session with
  `ANTHROPIC_MODEL` set routes background tasks to that model when the
  slot is unpinned, so an unset value only prints a note. Claude Code
  maps a first-party id in this slot to its `us.anthropic.` profile, as
  it does the primary model's (measured from its request log), so a
  first-party id is
  portable and `models check` maps it the same way; a Bedrock-form id
  must be the exact profile id.

- **Every sub-agent lane is bound to a tier** on every Bedrock launch
  (a task, chore, architect or `schedule` launch alike), scoped to
  the one `claude` command as `ANTHROPIC_MODEL` is:

  | Agent `model:` | Slot                             | Tier       |
  | -------------- | -------------------------------- | ---------- |
  | (none)         | `CLAUDE_CODE_SUBAGENT_MODEL`     | executor   |
  | `opus`         | `ANTHROPIC_DEFAULT_OPUS_MODEL`   | executor   |
  | `sonnet`       | `ANTHROPIC_DEFAULT_SONNET_MODEL` | helper     |
  | `haiku`        | `ANTHROPIC_DEFAULT_HAIKU_MODEL`  | background |

  The slot words are Claude Code's, not ours: its Agent tool accepts
  `opus`, `sonnet`, `haiku` or a raw model id, with no `helper` or
  `executor` slot, so a skill wanting a helper lane must spell it
  `sonnet`, and the binding is what makes that word mean the helper
  tier. **Skill prose names the tier with the slot word in
  parentheses** — "the helper tier, spelled `sonnet` in the Agent
  call" — never the family alone. A per-call model and agent
  frontmatter still beat the no-model default (Claude Code's sub-agent
  docs); the `[1m]` suffix is kept, so sub-agents get the 1M window.
  An unset executor or helper refuses a Bedrock launch, since an
  unbound slot would silently run Claude Code's own table. On the
  subscription nothing is bound: a sub-agent naming no model runs the
  session's own tier. If Claude Code ever accepts custom alias names,
  the slot words retire for the tier names.

- **The auto-mode classifier has no tier.** Claude Code chooses its
  model itself and exposes no setting for it.

A Bedrock model without a `[1m]` window suffix **warns and is
still honored**, because Bedrock defaults an unsuffixed id to the 200k
window and reports nothing. The retired `DS_BEDROCK_MODEL` and
`DS_BEDROCK_FAST_MODEL` are named on launch if still set.

**Fail-fast is deterministic, pre-session, and free.** Measured, the
CLI does *not* reject an unknown id at startup — the session starts,
and its first request fails with a `400` naming the model identifier
as invalid. So every managed verb resolves its tier first and
**refuses to launch** when the config does not resolve: an unset model, a model
containing whitespace, or a substrate other than `anthropic` /
`bedrock`. That check is offline. Whether an id names a **real** model
is a network question and is deliberately *not* asked per launch — a
minimal live turn measured about eight cents on Fable, every reopen.
`models check` asks it for free instead, through Bedrock's
`get-inference-profile` control-plane read under the admin login (the
bearer token stripped, or the call silently runs as the agent user and
reads as AccessDenied). Its bound: `ACTIVE` does not prove the account
may *invoke* the model — an un-submitted use-case form still reads
`ACTIVE`. An alias (`fable`) is Claude Code's to resolve and is
reported, not checked.

**Every managed verb pins; a bare `claude` is unmanaged by design** —
the operator checks the model there. That is what retires the
in-skill model guards that used to spend a turn asking which model was
running.

**The substrate override** is the two substrate names and nothing else, as an
optional literal word on a daily verb: `schedule anthropic`, `curate anthropic`,
`analyze anthropic`. An issue-keyed session takes no word: its issue token
names the substrate. `schedule` reads no substrate variable: Bedrock is its
default, `schedule anthropic` the subscription override, and `schedule bedrock`
a no-op spelling. A bare `schedule` reopen lands on the substrate the day's
current session recorded; a word that disagrees warns and is ignored, and a
session with no record reads as anthropic. **Retention:** a Fable-class model on
Bedrock falls under the account's standing AWS human-review opt-in, which is a
condition of Fable access and cannot be narrowed per model (see
`infra/aws/README.md`); a model whose allowed modes include `none` is not
retained under it. The operator accepts that as standing for `schedule`. An
executor onto anthropic is rare and exists for one capability reason — web
search is unavailable on Bedrock (see "What Bedrock actually lacks") — so reach
for it when a task needs live web research, not by habit. An
`[Architect/Anthropic]` token is the same escape for an architect session.

**The Bedrock identity is model-agnostic.** `dropset-bedrock-agent` is
the shared IAM user, invoke policy and API key every role's Bedrock
sessions use; its only model-specific piece was a published default
model id nothing read, now retired. It keeps its name: a rename would be
a stack-replacing migration for no functional gain.

**Substrate stickiness.** A launch records its choice in an untracked
marker under `.claude/session-substrate/`, keyed by worktree tag; the
resume verbs read it and re-export accordingly, **and re-pin the tier's
model**. This exists because the slip is **silent in both directions**
— a Bedrock session resumed onto the subscription quietly eats its 5-hour
window, and a subscription session resumed onto Bedrock quietly spends credits
on attended work. Neither errors. **An absent marker reads as
`anthropic`**, the conservative default, which is also correct for
every session predating markers (the retired `seat` value reads the
same). Every role's start writes a marker, and
a marker's **presence** is the tier record unless a `<key>.tier` file
sits beside it (`advisor` from an architect, `helper` from a chore):
present with no `.tier` reopens the executor tier, which is how
`issue <n>` reads a recorded task. The architect and chore starts write
that `.tier` file, and a task launch removes it; the tier is a separate
file because `session_metrics.py` reads the marker as one bare word.
The bare `issue resume` picker cannot know
which session will be chosen, so it resumes unpinned.

A new `issue <n>` launch also writes `<key>.token` (`Task/Bedrock`),
which a reopen never rewrites and a later new launch does:
`fleet_cost.py local --by verb` keys a session on it before the
bootstrap prompt and prints build, design, board, chore and other
subtotals (its docstring has the rules).

**A per-session record sits beside the tag marker.** Every new session
of every verb — `_ds_session` (`schedule`, `curate`, an architect,
a chore) and a task's own launch, which now passes a fresh
`--session-id` — writes `sessions/<session-id>` holding `bedrock` or
`anthropic`, decided by whether `CLAUDE_CODE_USE_BEDROCK` is set. It
is written on create and never on a resume; a create overwrites, since
it is reached only while no transcript exists, so an earlier record
belongs to an attempt that never started a session. `schedule`'s reopen
reads it, and so do `session_metrics.py` and `fleet_cost.py`, ahead of
the tag marker — the only record a base-repo session has, and the only
one a relaunch on the other substrate cannot overwrite. A task reopen
does not read it.

**Two guards, pointing opposite ways.** A Bedrock launch **hard-gates** on the
environment being present — no bearer token means no launch, because the
alternative is an opaque provider error several turns in, long after work has
started. A subscription verb **warns and clears**: these helpers export into the
*calling* shell (they must — a child process could not set what `claude`
inherits), so a tab that ran a Bedrock `issue <n>` is still a Bedrock tab
afterwards, and the next `schedule` in it would silently run on credits. Warning
alone was the ratified behavior and is not sufficient on its own, since it
announces a slip it then permits; the warning is kept beside the correction
because a silent fix would hide that the tab was in an unexpected state.

The gate does **not** call the provider. A live probe would cost a round
trip on every launch to answer what the session's own first turn answers
for free, so the "provider answering" half is served by making that first
failure legible. `DS_BEDROCK_PROBE=1` buys the pre-flight when
diagnosing a launch.

All of it is covered by `.claude/scripts/test_ds_substrate.py`, which
drives the real zsh functions.

**Before editing a verb, map its states once.** A change to one verb's
launch is half the change: list every verb that writes a marker keyed
the same way, by tag (the task, architect and chore starts), and
every path that re-enters its sessions without running the launch —
an `issue <n>` reopen, `issue resume`, `fleet`, and
`session_dispatch.py`'s grammar. Each
needs the new export or pin too. Search for the verb's tests in
`.claude/scripts/test_ds_substrate.py`, which sits outside the
`.claude/tools/tests` tree a scoped search reaches, and run the full
`make tools-tests` before review. Skipping the map once cost three
review fix cycles, all four lenses finding the same two gaps: the
marker sharers and the re-entry paths.

### The exit estimate

**Every launch prints its session's cost estimate when `claude`
returns**, whether by `/exit`, Ctrl+C or Ctrl+D. That covers
`_ds_session` (`schedule`, `curate`, an architect, a chore),
a task's own
launch and every task reopen. The epilogue, `_ds_exit_estimate`,
runs `session_metrics.py --brief --session-id <sid>` and prints the
one-paragraph figure, priced at Bedrock rates on either substrate (a
subscription session's says not billed). A resumed session prints its
cumulative figure, since the transcript is the whole session.

The verbs that compute their id pass it, and so does a task reopen
that resumed by id. One that reached its session by `--continue`
resolves the id through `resolve_session.py` by tag after exit, when
the newest transcript is the one just used. The tag picker, used when
the worktree is gone, gets no id from that and prints the one warning
line. The bare `issue resume` picker prints nothing. In both cases
nothing names the session that was picked.

**The sidecar.** The same call writes `sessions/<sid>.estimate` beside
the per-session substrate record. It holds JSON with `session_id`,
`substrate`, `cost_usd` (the total across main and sub-agents, null
when an unpriced model withholds it), `turns` and `written_at`. The
daily digest compares its own figure against it, and
`prune_conversations.py` deletes a session's sidecar along with its
transcript.

**Best-effort.** A failure prints one warning line and returns zero.
The launcher still returns `claude`'s own status. A sidecar that cannot
be written is not a failure: the figure is already printed, and the
digest reads a missing sidecar as none recorded.

**Not a `SessionEnd` hook.** A hook's stdout goes to the debug log and
is never shown, its default budget is 1.5 seconds, and whether it fires
on a killed process is undocumented. The one case the epilogue misses,
a terminal closed outright, is covered by the next morning's digest.

### The family, one line each

(A task worktree arrives on its `eng-<n>` branch, which
`_ds_worktree_ensure` pre-creates before `claude -w` reuses it; only a
failed pre-create leaves the CLI's `worktree-<n>`, which `init-pr`
renames — see "Architect sessions" for the naming table.)

- **`_ds_pull`** (internal) — fast-forward the **base** checkout's
  `main`. Everything below inherits it, via `cdds` or via the internal
  `_ds_base`, because the standing direction is that entering the repo —
  or entering a worktree *from* the repo — means having current code.
  Four properties carry the design:

  - **Fast-forward only.** It never merges or rebases local work; a
    divergence is reported and left for the operator.
  - **The base checkout only, never a worktree.** A worktree's checkout
    is a work branch, so pulling inside it would mutate that branch.
    Worktrees share the object store, so fast-forwarding the base is
    exactly what makes fresh `origin` refs reachable from them — the
    benefit at none of the risk. On any branch but `main` it fetches and
    stops.
  - **Quiet on success, loud on trouble, fatal never.** A dead network,
    an expired credential or a diverged `main` warns and returns 0. A
    navigation command must not be able to brick session startup.
  - **Throttled** (60s, stamped in `.git/.ds-last-pull`, claimed
    *before* the pull). Not an optimization: `fleet go` opens many tabs
    at once and a pull takes `index.lock`, so without the throttle they
    race and print git errors over each other.

  **Two things exist because "it didn't pull" was unfalsifiable.** An
  operator ran `cdds`, observed no pull, and the report had three
  candidate causes that looked identical from outside: a stale shell
  still running pre-pull definitions, a throttled skip (silent by
  design), and a silent failure whose one-line warning scrolled past
  above a screen of session output.

  - **The outcome is recorded**, in `_DS_PULL_LAST_OUTCOME`:
    `not-a-repo` / `throttled` / `fetched` / `ok` / `failed`, with
    `_DS_PULL_LAST_ERROR` carrying **git's own last stderr line** rather
    than a generic sentence — the old warning made a divergence, a dirty
    tree, an expired credential and a dead network read alike, telling
    the operator only that something went wrong. `DS_PULL_DEBUG=1 cdds`
    prints the outcome on every path, including the early returns, which
    is how such a report gets answered instead of guessed at.
  - **The helpers self-refresh.** When a pull changes `init.zsh`, it is
    re-sourced in the same shell, so already-open terminals pick up verb
    changes without a new tab. Nothing did that before, which is what
    made "your shell is stale" simultaneously the most likely
    explanation for any reported verb problem and the hardest to
    distinguish from a real bug. Whether the file moved is asked of
    **git** (a commit-range `diff --name-only`), not of the filesystem:
    an mtime comparison was the first attempt and is wrong, because
    `stat` reports whole seconds and a fast-forward finishing inside the
    same second reads as unchanged. A recursion guard keeps a future
    top-level statement in `init.zsh` from re-entering the pull.

  Both are covered by `.claude/scripts/test_ds_pull.py`, which drives
  the real function against a two-repository git fixture — the throttle,
  the ff-only and non-`main` branches, the failure text, the debug flag
  and the self-refresh. It runs inside `make tools-tests`.

- **`cdds`** — `cd` to the base repo checkout. The starting point for
  anything that must not run inside a worktree (a scheduler session).
  **It fast-forwards `main` on the way in**, through
  the shared `_ds_pull` helper described below. With a tag
  (`cdds 1077`), the pull happens in the base repo *before* the `cd`, so
  the worktree gets fresh `origin` refs through the shared object store
  without its work branch being touched.

- **`issue <n>` on a `[Task/…]` title** — start a **worktree** session:
  `claude -w <tag> -n <tag> --permission-mode auto /init-pr`.
  This is what creates the `<n>` worktree, pre-created on its
  `eng-<n>` branch (the naming table under "Architect sessions"). This
  is the implementation-session entry point. `issue 882` and
  `issue eng-882` agree, and a worded tag refuses.

  **`-w <tag>` on a worktree that already exists reuses it** — routine
  now that an architect and a task can target the same tag. Measured
  2026-10-15 with three `-p` launches on one scratch tag: every one
  opened the same `.claude/worktrees/<tag>` on the same
  `worktree-<tag>` branch, an untracked file written by the second
  survived into the third, `git worktree list` gained no second entry,
  and nothing errored. So re-entry needs no guard (two **concurrent**
  sessions on one tag were not measured). Launched from inside another
  worktree, it was still created under the **base** checkout's
  `.claude/worktrees/`, and it stays
  `locked` (`claude session <tag>`) after the process exits.

  **It runs on Bedrock**, per the substrate rule above.
  `-n <tag>` names the session in the prompt box, the `/resume` picker
  and the terminal title, and it is **load-bearing for `fleet`**, whose
  already-open check matches that name (see `fleet` below).
  A task reopen finds the session through `resolve_session.py` — the
  tag's worktree, then the transcript whose cwd stamps point into it —
  never by the name. `/init-pr` runs the bootstrap without being
  asked, the same trick `schedule` uses.

  A `[Task/Anthropic]` token launches it on the **subscription**, for
  work that needs web search or deep research. There is no typed
  substrate word, so a new launch with Linear unreachable refuses.

- **A task reopen** — `issue <n>` on a recorded task resolves the
  number to the `<n>` worktree (or a pre-rename
  `eng-<n>` / `ceo-<n>` / `exp-<n>` one), and resumes that
  session's most recent conversation there, **on the substrate it
  launched with and its tier's model**. The number-to-worktree
  resolution is the whole point — you type `issue 814`, not a
  UUID. **`issue resume`**, with no number, opens
  the picker, which is the one form that still reaches a session whose
  worktree has already been pruned.

  **A live worktree is where a session resumes, whatever slug its
  transcript is filed under.** Some `-w` sessions still file under the
  base checkout's slug (why is unexplained: the 11-23 tasks did, the
  11-24 ones did not, on one client version). Reopened in the base,
  such a session has every relative path in its history, and the
  worktree edit-path guard, pointed at the wrong tree. So both resume
  paths (a task reopen through `resolve_session.py --adopt`, and an
  architect reopen through `--adopt-session`) first
  **hard-link** the transcript under the worktree's slug (its `<id>/`
  sub-agent sidecar symlinked beside it, so cost readers see every
  sub-agent), then resume it by id from inside the worktree. The daily
  digest counts one file per inode. Every later resume takes the
  worktree-slug fast path, so even a client that rewrote the file rather
  than appending to it (unverified either way) would leave the copy that
  is read live. A link that fails **refuses** and prints the instruction
  that works: resume from the base checkout, then ask the session to
  call `EnterWorktree` with the worktree's path. Only a **pruned**
  worktree (with its warning on the architect path) or a
  tag nothing resolves (the picker) still opens in the base.

- **`explore` is RETIRED into the architect role** — its research and
  audit work are the `architect` skill's survey and audit shapes,
  chosen by the issue body, and its web-research escape is the
  `[Architect/Anthropic]` token (see "Architect sessions: temporary
  worktree, no PR" above). A session launched with no initial prompt
  **sits idle until a human types something**, silently (measured on
  the 1196 audit), which is why every issue verb passes its skill as
  the prompt.

- **`issue <n>` on a `[Chore/…]` title** — start **or resume** a chore
  session on issue `n`, on the **helper** tier: the base checkout and
  no worktree, a computed id like an architect's, `/chore <n>` in place
  of `/init-pr`, a model probe before a Bedrock launch, and a `helper`
  substrate marker so a resume keeps both model and provider. A reopen
  keeps the recorded substrate. See "Architect sessions:
  temporary worktree, no PR" above for the shape.

- **`schedule [anthropic|bedrock]`** — start **or resume** the
  **scheduler**'s session. It derives the session name
  `schedule-<day-of-month>` from today's date (run on the 14th →
  `schedule-14`; the daily id seed, the cycle counter and markers and
  the iTerm role stay keyed `plan`, the skill's old name, so no resume
  broke when the verb was renamed), `cd`s to the base repo,
  and launches Claude Code on the advisor tier with `/schedule` as the
  initial prompt, on Bedrock. The optional word is the substrate
  override — `schedule anthropic` for the subscription; a reopen keeps the
  substrate its session recorded. See "Model tiers" for the
  retention line.

  `schedule` is **idempotent by design** — if today's latest `schedule-<day>`
  session (see cycling below) exists it resumes it, otherwise it creates
  it. That collapses
  the new-vs-resume split into one verb, which is the point: a scheduler
  session is opened and reopened many times in a day, and having to
  remember which state it is in is the friction the helper removes. An
  `rpaps` twin was considered and rejected for that reason.

  **It also relaunches a cycled session in place.** When a scheduler session
  cycles (the `schedule` skill's "Cycling"), it holds its senders and
  checkpoints, leaves a `plan-cycle-pending` marker under
  `.claude/session-substrate/` and ends its own client; the relaunch releases
  the senders ("The cycle-due hook"). `schedule` wraps the client in a loop: on
  an exit with the marker present it bumps the day's `plan-cycle-<YYYYMMDD>`
  counter and relaunches in the **same tab** under a fresh id (the daily seed
  plus `-c<N>`) and the **same** display name, so worker addressing never
  changes. It refuses to relaunch while a live session already holds the name —
  or when that check itself fails — since a duplicate name would break that
  addressing. The relaunch carries `DS_PLAN_DATE` (the launch day) and
  `DS_DAILY_KIND` (`plan`) into the client, so the session's own tools still
  compute its id after midnight and `plan_cycle.py` knows which daily role it
  serves. A later bare `schedule` resumes the day's latest cycle — and **refuses
  while a live client already holds it** (`plan_cycle.py live-name`), naming the
  tab to switch to: a resume by id never checked, and a second `schedule` once
  forked the running scheduler into a second client. The same guard covers
  `curate` and `analyze`; a check that cannot answer warns and resumes.

  **On a fresh day it is the pre-launch, not the scheduler.** A day is fresh
  while no scheduler session of that day exists and either no pre-launch has run
  that day (`plan-prelaunch-<YYYYMMDD>` beside the substrate markers) and the
  pass has not stamped it, or the pre-launch that ran left no curator or analyst
  session. Then `schedule` prints `schedule: pre-launch`, clears inherited
  Bedrock exports, runs the 1Password sign-in gate ("The 1Password sign-in
  gate"), the AWS gate and then `.claude/tools/upkeep.py run --if-stale` in the
  typed tab: fast-forward, CLI upgrade, the prune of completed or canceled
  issues' worktrees (a dry run unless the runtime config exports
  `DS_UPKEEP_ARMED=1`), the dismissal of every merged or closed PR's
  notifications (always armed — it destroys nothing), the cargo-lane report and
  wipe (always armed — a cache clean; see "The cargo pool"), the settings checks
  and the purge dry-run. The pass prints a line to stderr as each step starts
  (its name, what it does, the timeout bounding its slowest call) and ends (the
  elapsed seconds, or `crashed`), then a total, so a hung step names itself;
  Ctrl-C there skips the pass rather than the launch. It then writes the day's
  marker — holding the scheduler verb, `schedule` or `schedule anthropic` — and
  opens **two tabs in one `session_dispatch.py curate + analyze` batch**, in
  parallel: the curator bootstraps the day and writes the state of play while
  the analyst folds the levers. The **scheduler opens last**: on the curator's
  `state of play written` the analyst dispatches the verb `DS_ANALYZE_SCHEDULER`
  names, which the `analyze` helper reads from the marker. The pass's report is
  **grouped by what the reader does with a line**: each step records
  `attention`, `changed` or `clean`, and the blocks run NEEDS A LOOK, DONE (the
  parked counts always), COST (an aligned local-day table and one drift line),
  then CLEAN, a roll call of names — the cap cuts from the bottom. Lines from
  other pre-launch checks have one place, `_ds_prelaunch_notes`, and print above
  the first block. On a clean dispatch the dispatch lines fold into two closing
  lines (a hold or a driver failure still prints as the tool wrote it):
  `Opened:` with each tab's tty and the client count, then the wait
  (`Waiting on curate-<day>'s state of play; …`), and the typed tab's prompt
  returns with the log in its scrollback. A tab the machine gate **holds** is
  said out loud and never overridden here. For a tab that neither opened nor was
  held: an analyst runs in the typed tab instead, and an analyst that finds no
  `curate-<day>` live dispatches the curator as its first act. A morning that
  left no curator or analyst session reads as fresh again despite the marker
  ("The 1Password sign-in gate"), so a retry is a pre-launch. The report lands
  under the Planning document's upkeep heading with the same grouping, as
  bullets and one line per cost day, which the curator's bootstrap reads; the
  analyst prunes finished worktrees unasked, and the other destructive items
  (allowlist cruft, permission-refresh additions, judged memories, the purge
  apply) wait for its tab's one `AskUserQuestion`. **Every later `schedule` that
  day is warm** — the one the analyst types into the scheduler's tab first — and
  runs the scheduler in the tab it was typed in, with no pass and no analyst.
  The marker is what stops a pass that failed to stamp from re-running the
  pre-launch on each `schedule`. `DS_SKIP_UPKEEP=1` skips the pass and still
  opens the tabs; a failed pass warns and the pre-launch proceeds.

  **Every `schedule` prints the disk digest first**
  (`.claude/tools/disk_report.py`): after the pass in the pre-launch,
  so a worktree it just pruned is never reported, and before the
  scheduler on a warm `schedule`. It is **advisory** — it prints the
  exact command that clears each bucket and runs none. The default is
  a headline (free space on the data volume, a low-space warning, and
  a line when local Time Machine snapshots pin deleted blocks) and
  the **five** biggest buckets by claimable size; `--all` lists every
  bucket over the 500 MB floor. The pool covers the dev-tool caches,
  Docker (never `--volumes`), `~/Library/Caches` (Sparkle update
  payloads named as a pattern), a small `Application Support`
  allow-list, the rustup toolchains (manual, with a pinned-by and
  removal-candidate sub-list) and worktrees, which print only when
  suspect and untouched for five days. The probes run at once, each
  with a 10 s timeout, under one whole-run budget of 15 s (`--budget`),
  so the digest costs about fifteen seconds at worst; a timed-out probe
  prints `unavailable`, a failed `git worktree list` reports no
  worktree rather than guessing, and a failed digest never stops the
  launch.

  Four things it makes deterministic, each of which used to be a
  manual step the operator could forget:

  - **The model.** Scheduler sessions run the advisor tier
    deliberately — fidelity over tokens — pinned on create and resume
    alike, and refused before launch when the tier does not resolve.
    Skill frontmatter (`model: fable` on the `schedule` skill) covers only
    a mid-session `/schedule`.

  - **The directory.** A scheduler session touches the board, not a
    branch, so it must run in the base repo. `schedule` `cd`s there
    itself rather than trusting the shell's cwd.

  - **The bootstrap.** Passing `/schedule` as the initial prompt means the
    skill's bootstrap read happens without being asked for.

  - **The permission mode.** `--permission-mode auto`, on both the
    create and the resume path. This is a **permission posture**, not a
    convenience, which is why it belongs in an exhaustive list rather
    than being left implicit. Every session verb passes it, so it is
    the family's posture rather than anything specific to the
    scheduler.

    The flag is the only lever available: the shared
    `settings.local.json` sets no default, and
    `permissions.defaultMode` is honored **only** in user-level or
    managed settings — a project file setting it is *silently
    ignored*.

    **Why `auto` and not `acceptEdits`.** The verbs used to pass
    `acceptEdits`, which was worse in both directions at once. `auto`
    is the CLI's own default on this plan tier, so passing
    `acceptEdits` was actively opting out of it, and nobody decided
    to — the flag predates auto mode existing. And `auto` is the more
    supervised of the two: a background classifier reviews each
    action, approving safe operations and **blocking** dangerous ones
    (force pushes, mass deletion, secret exfiltration), where
    `acceptEdits` auto-accepts every edit with no review. It also
    prompts less, so there was nothing to trade off.

    **Do not expect a fully unattended run.** The classifier still
    routes to a prompt: explicit `ask` rules apply, `deny` rules
    apply, and the git and Claude config trees are protected paths
    that always go through it. The six `PreToolUse` guard hooks fire
    regardless of permission mode — the policy layers compose rather
    than substitute, so `auto` is not a way around a guard.

    One interaction worth knowing when firming a rule: entering auto
    mode **drops overly broad allow-rules** (a bare `Bash(*)`, a
    wildcard interpreter) while keeping narrow ones like
    `Bash(python3 .claude/tools/*)`, restoring them on exit. A firmed
    rule that is too broad therefore stops taking effect in the mode
    every session now runs in, which is one more reason
    `allowlist.py add` refuses a bare-verb wildcard on a hazardous
    program.

  This **supersedes** hand-naming a base-repo session `planning-<day>`
  and resuming it by that name. `schedule`, `curate` and `analyze` are the
  daily **base-repo** session verbs; the read-only advisor verb,
  `architect`, runs in its own worktree.

  `date +%-d` gives an unpadded day, so the 5th is `schedule-5`, not
  `schedule-05`.

- **`curate [anthropic|bedrock]`** — start **or resume** the
  **curator**'s daily session: the start-of-day bootstrap that writes
  the state of play, then review between Backlog and Todo — the
  scheduler's companion, opened by the fresh-day `schedule` pre-launch
  beside the analyst. Built from the same parts as `schedule` (one
  shared `_ds_daily_role` body): the advisor tier, Bedrock by default
  whatever `DS_MODEL_ADVISOR_SUBSTRATE` says, `anthropic` by word, a
  reopen keeping the substrate its session recorded; the base repo, no
  worktree, no PR, no issue; display name `curate-<day>`, initial
  prompt `/curate`; the same idempotent create-or-resume and the same
  in-place cycle loop on its own `curate-cycle-<YYYYMMDD>` counter and
  `curate-cycle-pending` marker, carrying `DS_DAILY_KIND=curate`. It
  is a **free** daily-role verb (class stamped `free` through the shared
  resolver; lane 0, as the base checkout always is). It runs the
  1Password sign-in gate ("The 1Password sign-in gate") but **no AWS
  gate** (it reads no cost data) and **no upkeep pass** (that is the
  `schedule` pre-launch's). Its tab carries `ds_role=curate` around the
  loop, cleared on every way out: `iterm-reorder.py` rests it just
  left of the scheduler's tab, which stays outermost, and
  `session_dispatch.py` opens worker tabs left of both. Sourcing the init
  warns once if a `curate` command on `PATH` is shadowed. `fleet` and
  `issue <n>` leave it alone — it names no issue.

- **`analyze [anthropic|bedrock]`** — start **or resume** the day's **analyst**,
  the session the `schedule` pre-launch opens beside the curator's tab to run
  the mechanical morning: the **executor** tier, Bedrock by default, `anthropic`
  by word, a reopen keeping the substrate its session recorded; the base repo,
  no worktree, no PR, no issue; display name `analyze-<day>`, initial prompt
  `/analyze`, a daily id seeded `analyze` with no cycle loop. Its per-session
  substrate record is written on create, so the pricing tools meter it as any
  other session, and `fleet_cost.py` keys it `analyze`, in `board`. A **free**
  daily-role verb, whose reopen refuses while a live client holds it, as
  `schedule`'s does. It runs the 1Password sign-in gate but no AWS gate and no
  upkeep pass (the pre-launch ran both). Its tab carries `ds_role=analyze`:
  `iterm-reorder.py` rests it left of the curator's, and `session_dispatch.py`
  opens worker tabs left of it. What the session does is the `analyze` skill's:
  the day's lever fold in this visible tab (its stamp,
  `.claude/.fold-last-run.json`, written by `upkeep.py fold-stamp` and said by
  the scheduler through `upkeep.py fold-today`), the fold's hand-off to the
  already-running curator, the scheduler's dispatch on the curator's
  `state of play written` message, and the morning's one destructive ask — the
  transcript purge, the upkeep report's other destructive items (allowlist
  cruft, permission-refresh candidates) and the judged memories, each applied
  only where the operator ticks it. Two acts sit outside the ask: the unasked
  prune and the daily memory judge, below. The session ends on a stand-down ask,
  put only once the scheduler's tab is open; a yes signals the tab parked
  (`iterm_api.py --signal-parked`), and "Keep it open" leaves it.

  **Done means prune.** An issue marked Done or Canceled releases
  everything attached to it, and the analyst prunes it without
  asking (operator ruling, 2026-10-29): `upkeep.py prune --apply`,
  its first act once the fold is done or skipped, removes the
  checkout under
  `.claude/worktrees/<n>`, its `.git/worktrees` registration
  (`git worktree prune` after the removal) and the local branch.
  Eligibility is the board rule — status type completed or
  canceled, no open PR for the branch — and only a live session's
  lock holds a tree (a stale one is lifted). Two more holds, each
  reported by name and never retried: **a tree is pruned only after
  the digest has read its session** — one whose transcript was
  written at or after the latest digest window's close (the digest
  directory's `history.jsonl`) is held `not yet digested` and goes
  the next morning — and Linear unreachable prunes nothing. The
  analyst reports each removed name with its tip
  (`git branch <name> <tip>` restores a branch). Uncommitted edits
  in a tree still present on a Done issue are lost; Done is the
  operator's own word.

  **The memory store expires daily** (operator direction,
  2026-10-30). It is a per-machine scratch store the fleet cannot
  read, so nothing in it is kept — `feedback` memories included: a
  how-to-work rule that matters is a skill or convention line, not a
  note no review reads. The mechanical `memory_audit.py` stays in the
  upkeep pass as a pre-filter, and the report's `memory` line says
  the `MEMORY.md` line count. Daily, on its own gate
  (`memory_scan_gate.py judge-check`, a time-only marker beside the
  scan's, the same 20-hour floor), the analyst spawns one read-only
  sub-agent that reads every memory against HEAD and returns one of
  two verdicts and a fact per file: **memorialize** (the fact belongs
  in a committed doc, skill or convention; filed as the one `Claude:`
  docs task each run files) or **drop**. The deletes ride the
  destructive ask with "delete all N" the recommended first option;
  a memorialized memory is deleted only once its fact is queued. A
  memorialize task the curator kills loses the fact, by a judgement
  that it did not matter; a failed judge carries no memory section,
  and the store grows one more day.

- **`issue <n>` on an `[Architect/…]` title** — start **or resume** an
  **architect** session on the design thread governed by issue `<n>`: the CEO
  hat, and the complement to `schedule` rather than a variant of it. Same tier
  and same idempotency, its substrate the token's; the different halves are the
  briefing (`/architect ENG-<n>`), what it may write — **no scheduling writes**:
  it files its own tasks and moves its own governing issue to In Review, but
  places no edge its filing yes did not ratify, re-prioritizes nothing, closes
  nothing beyond its own rejects and edits no other issue, except that a child
  design writes its agreed changes into its parent's (or an ancestor's)
  `# Design spec` section, never that issue's state, title or edges — and
  **where it runs**, its own temporary worktree `<n>` rather than the base repo
  (see "Architect sessions: temporary worktree, no PR").

  It keys on the **issue, not the date**, which is the one substantive
  difference from `schedule`: a design thread outlives a day, so
  `_ds_topic_sid` omits the date from the seed. Putting the date in
  would silently start a fresh conversation each morning and lose the
  thread — the failure the verb exists to prevent. Each issue gets its
  own resumable session, so parallel threads never share context, and a
  thread first launched as `architect 1572` keeps its id, since its
  topic seed is that same string.

  The session, tab and worktree are all the bare number, like every
  issue-keyed session; a topic is refused with a pointer to file or
  name the issue first. The branch exists because a git worktree always
  carries one — `eng-<n>`, per the naming table under "Architect
  sessions"; what these sessions never do is **commit to or
  push** it, which is why the pruner gates them by tier rather than by
  pushed state.

  These verbs share one core, `_ds_session`, which takes
  an already-computed id — `schedule` hands it a daily id,
  an architect a computed one keyed on the issue number. That split is
  deliberate: the operator's stated abstraction is that these launchers
  differ **only in the briefing**.

  `_ds_session` takes the worktree tag as an optional last argument, and
  **the `-w` flag rides the create branch only.** `-w` *creates* a
  worktree, so passing it on resume would ask for a second one every
  time a long-lived thread is reopened. **The existence check is by
  session id, not by slug**: it globs every project directory for
  `<id>.jsonl`, because current Claude Code files a `-w` session under
  the **worktree's** slug while older ones sit under the base repo's.
  A slug-built probe missed the former and re-ran the bootstrap prompt
  on every reopen. A worktree-slug hit resumes from inside the worktree.

  An architect start records its substrate in the marker **and** an
  `advisor` tier beside it (`<n>.tier`), so a Bedrock architect comes
  back on Bedrock and the advisor model through `issue <n>` and `fleet`
  alike. It never overwrites a marker a task session wrote on the same
  number.

- **`fleet down`** — the evening's wind-down listing
  (`.claude/tools/fleet_winddown.py`, read-only): In Review finishes,
  everything else pauses, each live PR's mergeability and queue entry
  beside it, then the two message texts the scheduler sends. The
  protocol is `fleet-winddown.md`.

- **`fleet [go]`** — resume the whole **fleet**: one iTerm tab per
  in-flight Linear issue, each with `issue <n>` typed **and Enter
  pressed**, and each flagged green for attention. The batch counterpart
  to `issue <n>`, for after a machine restart — the loaded window
  becomes a to-attend list with nothing left to type.

  Because each tab types `issue <n>`, which reads that session's own
  substrate marker, a **mixed fleet** of Bedrock and subscription sessions comes
  back on the right provider per session — and `fleet` itself needs no
  substrate knowledge at all.

  A bare `fleet` prints the plan and opens nothing; `fleet go` applies it.
  Read-only by default deliberately: one verb can open many tabs and
  resume many sessions, so seeing the list first is worth a word. Both
  pass the dispatcher's machine gate (below) with each session's class
  read back from its record; what it holds, `fleet go --over-budget`
  admits.

  Three things it gets right, and each is a reason it is a tool rather
  than a shell one-liner:

  - **In-flight means state *type* `started`**, not the state names —
    which covers **In Progress and In Review**, and In Review is
    load-bearing since a merged PR with outstanding follow-up stays
    there (see `linear-automation.md` → "The Linear state tracks the
    SESSION, not the PR"). Matching the type means a workflow rename
    cannot silently drop a session from the fleet. An In Review issue
    whose PR has merged is reopened too, and the roll-call marks it
    `PR merged, tail outstanding` (one GraphQL read of the branches;
    a failed read only drops the note).
  - **It skips an issue whose session is already open**, so it is safe
    to run twice. The signal is the iTerm session *name*, which carries
    the tag because `task` passes `-n <tag>` — so the two are coupled:
    if `task` ever stops setting a display name, this stops recognizing
    live sessions and starts double-resuming. An iTerm it cannot reach
    at all yields an **empty** live set, so `--apply` would open a
    duplicate tab per issue: visible, and cheap to close. The opposite
    default would resume nothing and print a clean summary, which is the
    failure nobody notices.
  - **The attention mark is driven from outside the tab.** A coprocess
    bound to a key can only ever reach its own session, so the launcher
    reads each new tab's `tty` back from the API and calls
    `iterm-attend.sh --tty <path> --mark`. `--mark` *sets* green rather
    than toggling: a toggle's outcome depends on the tab's history, and
    a launcher wants green, not "the other one".

  The deterministic half — the Linear query, the tag derivation, the
  already-live check, the tab driving — is the committed tool
  `.claude/tools/fleet_resume.py`; `fleet` is the thin verb over it, per
  the skill-tooling convention.

  **A scheduler session's dispatch opens a TAB, never a window.**
  `.claude/tools/session_dispatch.py` is the dispatch arm — it types a
  ready task's verb into a new tab, authorized by the operator's yes
  exactly as `fleet go` is. The tab lands in the **dispatching session's
  own window**: the operator drives the fleet from one window, so a
  dispatched session has to appear beside the scheduler that
  started it rather than as another window to find. That is an operator
  ruling of 2026-09-10, made on seeing two resumes arrive as separate
  windows, and it **reverses** an earlier "one iTerm window per session
  is load-bearing" rule that this doc, the `schedule` skill and the tool's
  own docstring all used to state. The reversal retired
  `iterm_api.open_window` outright, since the dispatcher was its only
  caller and the launcher already opened tabs. **A dispatched `fleet`
  opens no tab at all**: the dispatcher runs `fleet_resume.py` in
  process, so its roll-call prints into the scheduler's own session and
  the sessions it resumes open as tabs beside it — the tab driver's
  window-create fallback once put a dispatched `fleet go` in a window of
  its own. The operator's own typed `fleet go` is unchanged.

  Two properties worth keeping when editing it. It takes **several verbs
  in one call**, separated by a bare `+`, for one driver round trip
  instead of one per tab — and it validates every verb before opening
  anything, so a batch with one typo dispatches nothing rather than half
  of itself (a *held* verb is different — see the machine gate below).
  And it still **never types into the current session**: when iTerm
  cannot be driven it prints the verbs for the operator to run by hand.
  That hazard — a launch verb typed into a session already running
  something — is what the failure path guards, and it was never what the
  window-per-session rule bought.

  **The machine gate replaces the session count.** Before any tab opens
  the dispatcher classes each verb, an `issue <n>` by the role its
  marker records or else its title token names — an architect,
  `schedule` and `fleet` **free**, a task **building**, a chore building
  only when its issue body names a build or deploy command in code
  (`make`, `cargo`, `anchor`, `docker`, or a localnet), unreadable
  reading as building, `--class` overriding — and reads
  `machine_load.py` once for the batch.
  It admits what fits and prints each other verb as `held` with the
  number that refused it, plus what would free a slot; unlike a typo, a
  held verb is valid, so a partial batch is correct here. A refusal on
  the pool-lock wait is re-probed once first (the probe is one
  snapshot). Every slot, free or building, spends the same `DS_FLEET_TOTAL`,
  and the roll-call ends with `clients N of T (builders B, free F)`.
  `--over-budget` admits past the machine checks; the total has no
  override but the config, and a probe with no reading (exit 3) leaves
  the total alone binding, said aloud — unless the total is itself
  unset, which holds the batch and names the variable. The class
  is recorded as `<key>.class` beside the substrate marker: the
  dispatcher writes a chore's, and the launcher stamps
  `<class> <claude pid>` from a subshell that then `exec`s `claude`, so
  the probe counts sessions by class and a resume reads the class back.

  **A blocked issue is held before the machine gate.** Just before the
  tabs open, the dispatcher re-reads each issue-keyed verb's blocking
  edges live from Linear and prints `held  <verb>: blocked by <ids>`
  for any with an open blocker, so an edge placed while the dispatch
  was being decided still binds; `--over-budget` never lifts it. The
  edge read is bounded and paged as the board listing's is: an issue
  with more edges than one page has the rest read to the end, never
  judged from the first page. An unreadable read (no `LINEAR_API_KEY`,
  Linear down, a completion that fails) admits the batch with a note,
  never halting the fleet.

  **Neither caller moves the operator's view.** iTerm selects every tab
  it creates, so a dispatch or a fleet resume used to pull the operator
  out of whatever session they were reading. Typing needs no focus —
  `async_send_text` reaches an unselected session — so `open_tabs`
  captures the window's selected tab before creating anything,
  re-selects it after every create (the steal then lasts one round trip,
  not the batch) and once more on the way out, failure path included,
  without raising the window. The selected tab, not the caller's (that
  is only the fallback when no selection is known): the caller is the
  planning tab, and restoring that pulled an operator reading some other
  tab onto it. iTerm's API has no create-unselected
  option, so the one-round-trip flash is the floor. A refused re-select
  is reported as `focus_restored: false` and never fails the batch: the
  commands were typed, and a not-ok answer would put them in the retry
  set and double them. Since both callers go through `open_tabs`, so
  would any future one.

  **New tabs land just left of the daily-role tabs resting at the right
  edge** (the scheduler's outermost, the curator's beside it), by
  creation index (`async_create_tab(index=…)`) rather than a later
  reorder, so the planning tab stays where `Cmd-9` reaches it. iTerm
  has no tab pin or fixed-index facility to use instead. While the
  reorderer runs, a daily-role tab that is not at the edge is in an attention
  group, and the default append is then already the resting order.

  **Every tab either launcher opens gets the green Attend mark**
  (`iterm_api.mark_attention`, the same `iterm-attend.sh --mark` the
  operator's shortcut applies), so a dispatched or resumed session reads
  as waiting until visited. It clears exactly as a hand-set mark does —
  including on the session's own next paint, so a verb launched with a
  kick-off prompt may clear it on its first `UserPromptSubmit`.

  **No AppleScript.** iTerm is driven through its Python API via the
  shared `.claude/tools/iterm_api.py`, the one owner of iTerm automation
  in this repo. This tool and `session_dispatch.py` were the only two
  AppleScript callers, and consolidating them retired the language from
  the toolbox rather than leaving a second copy to drift. The library is
  not stdlib and is not installed: iTerm ships a Python environment
  carrying it, so `iterm_api` stays importable from ordinary `python3`
  and shells out to that interpreter for the calls that need it, one
  JSON request in and one JSON response out.

  **The apply path's effect is still not unit-testable** (asserting it
  would mean opening tabs in a live window and resuming real work
  sessions). This used to be covered indirectly by compiling the emitted
  AppleScript with `osacompile`; there is no analogue for a Python API
  call, and it is **not** replaced by a mock, which would only assert
  that the module's idea of the API is self-consistent. What is asserted
  instead is the positional contract between the two halves — one tty
  per command, in order, gaps preserved — since a short response would
  otherwise shift every tag/tty pairing by one.

### Why `schedule` computes a session id

The idempotency is **forced, not over-engineered**, and the reasoning is
worth recording because the obvious implementation is the one that was
published here and never worked. Verified against `claude --help`:

- There is **no session-listing flag**, in any spelling. The block this
  doc used to carry probed `claude --list-sessions`, and hedged with
  "adjust the existence probe to whichever form your CLI supports" —
  pointing at a dead end, since none does.
- **`-n/--name` sets only a *display* name** (prompt box, `/resume`
  picker, terminal title). Nothing resolves a session *by* it.
- **`-r/--resume` takes a session ID.** A bare string opens an
  interactive picker filtered by that term, so the old block's
  `claude --resume "$name"` was non-deterministic too — both halves
  were wrong, not just the probe.

So the only deterministic handle is an id the helper computes itself: a
**per-day session UUID** seeded from kind + full date, with the on-disk
transcript as the existence check. The seed carries the **full** date so
`schedule-18` in August and `schedule-18` in September cannot collide — the
display name stays day-only by operator choice, and the id is what
disambiguates. The transcript-path slug replaces every `/` and `.` with
`-`, the same rule `.claude/tools/resolve_session.py`'s `slugify`
encodes.

The lesson generalizes past this one block: **a committed code block
that invokes a CLI flag is checkable against that CLI's `--help`**, and
this one would have been caught at filing time rather than at wiring
time.

The split is deliberate and matches the session kinds: **implementation**
sessions (`issue <n>` on a task) run one deterministic spec to completion and
are addressed by their Linear number; the **daily standing** session
(`schedule`) runs in the base repo, recurs daily, and is addressed by the day
they started. `architect` is a third kind and fits neither row — it takes a
worktree and is addressed by its Linear number like the first, and is idempotent
like the second.

## Driving a headless browser — the two paths that are not guessable

Browser verification is a standing need rather than an accident of one PR,
and reaching a browser here costs three failed module resolutions before
the first assertion can run unless you already know these:

- **`puppeteer-core` is a transitive dependency**, so it is *not* at
  `node_modules/puppeteer-core`. It resolves only through the pnpm store
  — under `frontend/node_modules/.pnpm/`, in a directory named
  `puppeteer-core@<version>`, then its own `node_modules/puppeteer-core`.
- **Its ESM entry is `lib/puppeteer/puppeteer-core.js`** — not the
  `lib/esm/…` path the directory layout suggests.
- **There is no browser in `/Applications`.** The only one present is
  Chrome for Testing under the puppeteer cache,
  `~/.cache/puppeteer/chrome/<platform-version>/chrome-mac-arm64/`, and it
  must be passed as `executablePath`.

Both paths are **version-stamped**, so glob for them rather than pinning
a literal. Each wrong guess is a full round trip, and the failure text
names the path rather than the layout, so it does not self-correct.

**Assert on the DOM, not on a screenshot.** Reading a rendered link's
`href` and counting markers settled three verifications exactly for a few
hundred tokens; the alternative is a full-viewport capture, measured
elsewhere at ≈105k for five images. The exception is a pseudo-state style
(`:hover`, `:focus`), where a computed-style read returns the resting
value with no error — see
[context economy](context-economy.md) → "The levers".

**Why this is a recipe and not yet a tool.** A
`.claude/tools/browser_assert.py` that globs both paths and takes a URL
plus an expression would be better, since the paths drift. It is not
built because the provenance is a single session (7 invocations across 3
throwaway scripts), which is below the recurrence bar `/harden` demands —
and that refusal is correct. What argues for building it anyway is the
**hazard class** rather than the token count: the current technique's only
workaround writes untracked scripts into the tree under review. That is a
human's call, so it is recorded here rather than decided.

Note the honest cost label: the dominant cost is **failed round trips and
wall-clock**, not payload. A fold should not score this as a token saving.

[iam-consistency]: https://docs.aws.amazon.com/IAM/latest/UserGuide/troubleshoot.html
