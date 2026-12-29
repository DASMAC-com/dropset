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
evidence that it does.

Because the wiring is git-ignored, **CI cannot check this** — a PR
cannot install wiring and a CI runner has none to inspect. The check
therefore runs where the settings actually resolve, on the operator's
machine:

```sh
make hook-wiring
```

It names every committed **guard** hook that cannot fire, and **writes
nothing** — wiring a hook grants it the right to block tool calls,
which stays the operator's decision. The startup pass (`startup.py`, run
by the `schedule` launcher) runs it daily so the gap cannot re-open silently,
and the auditor's one ask offers each such guard as an item, wiring a ticked
one through `.claude/tools/startup_fixes.py wire`.

Its scope is the **guard** hooks — every `.py` under `.claude/hooks/`. The
iTerm2 tab-color scripts live in `.claude/scripts/` and their *wiring* is
outside it by design. What it does check for them is **pointer drift**: every
deployed `iterm-*` file (in `~/.claude/scripts/` and iTerm2's `AutoLaunch/`)
must be a link to its committed script in the base checkout, so it reports a
copy, a wrong or dangling link, a committed script never linked, and an
`iterm-*` file with no committed counterpart — each as a `DRIFT` line, exit 1.
With no `iterm-*` file in either folder the integration is "not deployed", not
drift; once either holds one, every target the deploy tool would link is
checked. The fix is `iterm_deploy.py --apply` (see `iterm-setup.md` →
"Deploying to `~/.claude`"); the check, like the rest, writes nothing.

**Wired is not the same as able to fire**, and the report separates
three ways a committed guard stays inert:

- `MISMATCHED` — wired under a `matcher` that never selects the tools
  the guard inspects, so it can never fire. This is the likeliest slip,
  because each guard's paste block below invites copying the compound
  guard's `Bash` block and swapping the script path — and
  `worktree_edit_guard.py` under `"matcher": "Bash"` is inert. The
  private-key guard spans `Bash` and the edit tools, and the
  pointer-branch guard `Bash` and the GitHub MCP, so each is
  `MISMATCHED` until its matchers select **all** of them. The discussion
  hook is wired by event instead, and is `MISMATCHED` until both its events
  carry it.
- `MISDIRECTED` — the command's script path resolves to nothing.
- `UNWIRED` — nothing points at it. A script merely *mentioned* in an
  argument is not wiring, so a guard disabled by commenting it into an
  `echo` reports `UNWIRED` rather than reading as protected.

The path *spelling* stays loose on purpose (absolute, relative, or through a
variable are all valid), so a path this check cannot resolve is given the
benefit of the doubt — the narrowing is only where the answer is knowable.

A further line, `DENY-MISSING`, is about no guard script: it names a
private-key or inline-code `permissions.deny` rule that is in no
settings file (see `guard-hooks-edit-attribution-keys.md` → "Wiring the
private-key guard" and "The inline-code deny rules"), and exits 1
the same way.

## Wiring fails open

A guard that **can** fire must also be able to **stop** firing when its script
is gone. `python3 <missing path>` exits **2**, the very code a `PreToolUse` hook
blocks with, so a bare `python3 "$CLAUDE_PROJECT_DIR/.claude/hooks/…"` wiring
blocks **every** call the moment `$CLAUDE_PROJECT_DIR` names a removed worktree
— Bash (a bare `printenv` included), `Write` and `Edit`, memory saves with them
— leaving the session only Read and MCP. The script layer catches slips (see
"The destructive-command guard hook" below) and the private-key guard's boundary
is its deny rules, so a missing script must not brick a session. Every paste
block therefore probes the path first: those below, those in
`guard-hooks-edit-attribution-keys.md` → "The worktree edit-path guard hook"
on, and the one in `node-staging.md` → "Wiring the pointer-branch guard":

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
close question says so), since an operator's wiring may lack the probe.

The startup pass calls `hook_wiring.py` directly rather than this `make`
target, since it is a Python tool composing other tools. The `make`
target is the operator-facing spelling. Both
run the same check — don't collapse them into one.

## The compound-shell guard hook

The shell-commands conventions ([shell-commands](shell-commands.md) →
"every Bash invocation should reduce") are enforced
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

**A marked bypass is visible in the transcript, and that is all.** The
marker records the bypasses that *use* it, and a scan that finds nothing
leaves no trace at all. Read the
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
  sessions** — a worktree with no settings file of its own has a
  compound blocked by `no_compound_bash.py` wired only in the base repo.

**Both repo-scoped files resolve this way**, not just the local one:
`.claude/settings.json` is repo-scoped by the same documented mechanism,
and `hook_wiring.py` reads both from the base checkout on that basis.

`permissions.md`'s line about settings keys loading from the cwd's
`.claude` with "no parent-directory fallback" describes **directory
nesting** — it does not override worktree-to-main-checkout resolution,
which is a distinct, explicitly documented mechanism.

There is nothing to propagate to a worktree, because there is only one
file. Two consequences follow:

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

Reach is not the problem — **wiring** is. The guard scripts are
committed under `.claude/hooks/` (the inventory is in
`local-integrations.md`), but a script only runs if a `PreToolUse` entry
points at it, and a committed-but-unwired guard is a documented
protection that does not exist. Wire the ones you want using the blocks
in each guard's section below and in
`guard-hooks-edit-attribution-keys.md` → "The worktree edit-path guard
hook" and the wiring sections after it.

**This doc states no per-guard wiring status, deliberately.** Wiring
lives in a git-ignored file and changes the moment someone edits it, so
any status written here would be stale on arrival. The single statement
of current state is the check itself:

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
**A new guard imports it** rather than re-deriving bash quoting under
review. The leading underscore keeps it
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

The shell-commands rule "never `git grep`" is also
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
zero prompts), so — unlike the compound guard — the `git grep` check has
**no escape hatch**.

The hook has a second check: it denies `git show <ref>:<path>` carrying
neither `--stat` nor `--name-only`, since that prints a whole blob into
context, and its refusal names `show_at_ref.py`. That check alone has an
escape marker, `#blob-ok`, a plain substring anywhere in the command.

The `git grep` ban is deliberate, not an oversight, but it does cost one
real capability: **revision-scoped** content search, which the Grep tool
structurally cannot do. The full adjudication — why a rev-vs-pathspec
carve-out can't be made guard-safe, the indirect workarounds
(`git log -S` / `-G`, `show_at_ref.py`, a throwaway
`git worktree add --detach` plus the Grep tool), and the pre-registered
trigger for building a tool instead of a carve-out — is in
[shell-commands](shell-commands.md) → "Why the `git grep` ban stays
absolute".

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
(`guard-hooks-edit-attribution-keys.md` → "The worktree edit-path guard
hook") checks edit **path**. None checks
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
  is rotating each. The message
  points to one bare `printenv <NAME>` per variable. Parsed with the
  shared tokenizer, so a dump behind a wrapper, in a pipeline
  (`env | grep X`), with an fd redirect (`2>&1`), in a `-c` or `env -S`
  payload, a shell-fed heredoc or a command substitution is still one;
  `env FOO=1 <cmd>`, a named `printenv NAME` (a session secret
  excepted, below) and a prose heredoc body (a commit message line
  reading `env`) pass. The same deny covers the printers not named for
  it, since a guard keyed on the builtins alone misses them: `make -p` /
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
  `DROPSET_LINEAR_API_KEY` or `AWS_BEARER_TOKEN_BEDROCK` (or the retired
  `DROPSET_GITHUB_MCP_PAT`, `LINEAR_API_KEY` / `GITHUB_MCP_PAT`, which a shell
  from before the removal or the rename still holds), or a
  `$NAME` / `${NAME…}` word of one handed to `echo`, `printf` or `print`,
  through the same wrappers, pipelines and payloads. A named read prints the
  secret into the transcript as surely as a dump. The message points to
  `test -n "$NAME"` for a presence check; `printenv` on every other name passes,
  since the filing skills read the Linear ids that way. Quotes are stripped
  before the match, so a single-quoted literal
  (`echo '$DROPSET_LINEAR_API_KEY'`) is refused too; a script, a here-string or
  a name reached through another variable is not inspected.
- **DENY, the GitHub CLI's token** — `gh auth token`, `gh auth git-credential`,
  and `gh auth status` with `--show-token` or its short flag `-t` (alone or in a
  cluster of short flags), typed by an agent or in a wrapper, pipeline or
  payload as above, with no escape marker. `gh` keeps its login in the system
  keychain, and these print it. Other `gh auth` forms (`status`, `login`) pass.
  Not covered, by decision: `git credential fill` and a direct keychain read
  (`security find-generic-password`), the same limit as any script or alias.

Every git rule matches through git's global options, so
`git -C <path> push --force origin main` is the same deny as the bare
spelling.

**Two places the coverage is deliberately narrow, so it is not
over-read:**

- **Destructive SQL is recognized only when a SQL client is named on
  the same line** (`psql`, `mysql`, `sqlite3`, `sqlx`, `pg_dump`,
  `cockroach`, `clickhouse`). Un-gated, the patterns match ordinary
  English in commit messages, and a guard that blocks `git commit` is a
  guard that gets turned off, the worse security outcome. The cost is
  that a heredoc or a piped `echo … | psql` puts the keyword on a
  different line from the client and is not seen; two of those three
  shapes are already barred by the compound guard.

- **`git clean` is exempted only by a real dry-run flag** — a short
  cluster containing `n`, or `--dry-run`. A looser test (any flag
  containing an `n`) would let `--exclude=node_modules` make a real
  `git clean -fdx` look like a dry run. This is the failure mode to watch
  for across this whole file: **a false-positive fix opening a real
  hole.**

- **A quoted argument is treated as data only for a small allowlist of
  read-only search programs** (`grep`, `rg`, `search_source.py` and
  friends), so a search whose quoted *pattern* contains `rm -f` is not
  read as a recursive force-delete.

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
  whose zsh `-v` evaluates a subscript — so a commit message that merely
  quotes a push to `main` does not hit the deny tier. Quotes are tracked
  over the whole command, so a multi-line message's body lines are
  covered too. The gate is an allowlist of prose **subcommands**, not
  a test of whether `git` sits at command position. A position test
  would have to enumerate every executor that runs its unquoted argv
  (`ssh`, `timeout`, `xargs`, `find -exec`) and fails open on a missed
  one, while a missed prose command only fails closed.

  **Both carve-outs trust quote tracking only on PLAIN quoting**, and
  that test is a character allowlist too (`plain_quoting`). Outside the
  quotes a command may use only letters, digits, whitespace and
  `./:=@%+,-`. Inside double quotes the only `$` allowed is a plain
  `$NAME` / `${NAME}`, with no backtick or backslash. Every quote must
  close. Anything else, and nothing is suppressed. It is an allowlist,
  not a denylist of dangerous constructs, because substitutions, quotes
  nested in an expansion, an escaped brace, zsh's `=(…)` and glob
  qualifiers, a heredoc, and `$'…'` each can run a quoted string or make
  a wrongly paired quote hide a real push on a later line; a construct
  nobody has thought of yet fails closed. `eval`, `xargs`, `source` and
  `sh` / `bash` / `zsh` outside the quotes disable suppression.

Implementation notes:

- **The tier is decided before the marker is read.** Reading the
  escape hatch first would hand the deny tier an override. The
  self-test pins this.
- **The command is classified with its trailing comment removed.** A
  shell comment is inert, so this is faithful — and since the deny
  patterns anchor the target path at end-of-command, it stops
  `rm -rf / #destructive-ok` falling through to a liftable ask.
- **Lines are classified one at a time, but a trailing backslash is
  collapsed first.** Newline is a command separator, so a multi-line
  payload is several commands and must not be matched as one blob —
  except after a `\`, where the newline is *not* a separator; splitting
  there would cut `rm -rf \` from its `/` target, dropping a deny to a
  liftable ask.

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
