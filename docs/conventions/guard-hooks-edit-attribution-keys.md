# Guard hooks: edit path, AI attribution, private keys and deny rules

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

A `Read` of a base path is wasteful, not corrupting, so it gets an **advisory**
tier, never a block: when the worktree holds the same file, the guard lets the
read run and hands the model a one-line "read the worktree copy" note
(`additionalContext`). A deliberate read of the base copy is sometimes the
point. The slip costs both copies: a session that read the base path re-reads
the same regions at the worktree path once its Edit is refused, and the base
copy may have diverged from the file it edits. A sibling worktree, a base-only
file and the base settings files get no note.

Two carve-outs pass through: the base `.claude/settings.json` /
`settings.local.json` files (which `allowlist.py add` writes on
purpose), and the env escape `ALLOW_BASE_REPO_EDITS` for a rare
deliberate base edit. The escape needs an **explicit affirmative** —
`1`, `true`, `yes` or `on` — so `0`, `false` and `no`, the spellings
someone reaches for believing they are turning the escape *off*, leave
the guard on.

The guard fails *open* — a missing field or parse problem is allowed —
so it never wedges a session. A **relative** path is joined to the
worktree root first, then classified: allowed when it stays inside the
worktree, blocked when it resolves into the base checkout
(`../../../CLAUDE.md`), like its absolute spelling.

**A `~`-spelled path is expanded before that join.** A tilde is not
absolute, but the harness itself expands `~` and performs the edit, so a
tilde-spelled base-repo path is blocked like any other.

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

## The AI-attribution guard hook

The shell guards (`guard-hooks.md` → "The compound-shell guard hook" on)
and the worktree guard above check shell **form**, command **danger**, and
edit **path**. This one checks authored **content**: it blocks a
commit message or PR body that carries AI attribution, which
`commits-and-prs.md` → "Never add AI attribution" forbids outright.

**Why a guard.** A harness-level instruction tells every session to
append a Claude co-author trailer to commit messages and a
generated-with footer to PR descriptions, and says it supersedes earlier
attribution guidance. Without the guard the only protection is *each
session noticing the contradiction* with the checked-in convention — and
the failure is permanent, since a trailer in merged history cannot be
corrected there any more than a shipped migration's comment can.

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
  guard turned off.
- **Short flags include a CLUSTER.** `git commit -am` and `-Sam` are the
  commonest shorthands (`-Sam` especially, in a repo that mandates `-S`), and a
  match on a token starting `-m` misses both. It follows git's own parse-options
  semantics: within a single-dash cluster the flag letter either ends the token
  (the value is the next token) or the value is glued on after it.
- **It fails open.** An unbalanced quote or unparseable payload allows
  the call, like every other guard here.

Two bounds worth knowing, since a guard trusted past its reach is worse
than one that is not trusted:

- It sees a message passed **inline** or as a **file**
  (`git commit -F <file>`, `gh … --body-file`), which it reads and
  scans. A commit written in an editor, or a message on stdin
  (`-F -`), is invisible to it.
- A PR body passed by `--body-file` is not on the `Bash` command line.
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

1. A Bash command naming the private-keys **vault** (each name or id in
   `mainnet_key_guard.vault_names` in the dev config, since the
   committed script carries no real name), an `op://` reference to a
   **key item** (each title in `mainnet_key_guard.item_names`, matched
   on the item's leading words so a wallet record's `(SSH)` signing
   duplicate matches too), or the **1Password agent socket**. It fails
   closed on that read (below). A reference is read with quotes and
   backslashes removed and percent escapes decoded. The titles match only
   inside an `op://` reference: their words may be ordinary here, and a
   guard that blocks `grep signer` gets turned off.
1. **`op` at any command position** — after `env`, `sudo`, `xargs`,
   `find -exec`, a control operator, inside a `-c` payload, `eval` or a
   command substitution. An agent never types `op`: the make targets
   carry the `op run` the collectors and the keyed frontend need, and run
   keyless in an agent shell ("The agent-shell marker" below).
1. Any `SSH_AUTH_SOCK`, `OP_SESSION_*` or `OP_SERVICE_ACCOUNT_TOKEN`
   assignment, `ssh-add`, `ssh-keygen -Y sign`, and `--session`; and the
   agent-shell marker, `unset CLAUDECODE`, `env -u CLAUDECODE` and any word
   beginning `CLAUDECODE=` ("The agent-shell marker" below), with no escape
   marker.
1. The **mainnet signers**, which sign through the 1Password SSH agent:
   `make tui-mainnet`; `make teardown` (or `dropset-teardown`) with a
   non-localnet `--rpc-url`, in `ARGS` or the environment; `dropset-tui`
   or any `cargo run` with `--cluster mainnet` or `--keys-file`;
   `dropset-admin` with `--config` (its cluster is in the file) and any
   `cargo run` of it. `make mainnet-demo` (watch-only) is allowed; each
   binary also refuses an agent shell itself (`CLAUDECODE` non-empty).
1. Mutation of the four **reference files** — `tui/private-keys.env`,
   `infra/localnet/secrets.local.env`, `frontend/.env.local` and
   `~/.config/1Password/ssh/agent.toml` — or of `.claude/config/dev.toml` (group
   1's deny-list; the retired writer `dev_config.py import-env`, still in an
   older checkout's reader, is denied too) through `Edit` / `Write` /
   `MultiEdit`, a Bash redirection, or a mutating command (`rm`, `mv`, `cp`,
   `ln`, `tee`, `sed -i`, …, a directory destination included). Paths match by
   suffix after `~` / `$HOME` expansion and resolution against the checkout, the
   edit-path guard's approach, so the base copy, every worktree's copy and a
   `../../../` spelling all match. Reading them is allowed: the env files hold
   `op://` references and `agent.toml` names which keys the agent offers; none
   holds key material.

The hook tokenizes the whole command once with the shared tokenizer
(`guard-hooks.md` → "The guards' shared shell tokenizer"), so a quoted string
spanning lines — a commit message describing this guard — stays one word rather
than reading as commands, and glued operators (`ls;(op …)`) split into their
parts. A backtick or `$(` inside single quotes is literal text; inside double
quotes it is scanned, as the shell would run it. A line whose quotes do not
balance is scanned word by word rather than skipped.

**What neither layer can stop**: a script whose contents a prefix rule
and the hook's tokenizer never see (a make recipe, `python3 x.py`),
variable indirection (`P=op; $P read`), a committed Python tool that opens
the dev config itself (`dev_config.py drop` and `dev_config.py set`, the two
committed writers of that file, each proving its edit by re-parse before a
rename), a symlinked spelling of a
reference file, a recursive delete of a parent directory, an MCP tool
that shells out, and a session or sub-agent without the wiring. The
hook's shell parse is also a best-effort model of bash, not bash itself,
with quoting shapes it misreads, so treat it as the loud first layer,
never the last one. There
the layer that holds is the **1Password SSH agent's own per-key
prompt**: a signing request from any process names the key and the
requesting process, and the operator refuses it. The literal
inline-code spellings (`python3 -c`, `sh -c` and the like) have a
separate, partial backstop, "The inline-code deny rules" below.

### The agent-shell marker

A make recipe is the one place the guards cannot see inside, so the recipes
that call `op run` read the marker themselves: the root `Makefile`'s
`AGENT_SHELL` is non-empty when `CLAUDECODE` is. In an agent shell `frontend`
and `frontend-localnet` run a bare `pnpm dev` and say so, `collectors-up` (and
so `demo`) brings up the keyless services, skips `op run` and prints the keyed
banner with an agent-shell reason, and `frontend-keyed-check` refuses with a
nonzero exit. Every recipe that calls `op run` carries this gate; no lint
enforces it on a future one. The variable is Claude Code's to set, so the hook
denies clearing or setting it, `make CLAUDECODE= …` included, which overrides
the environment inside make and would defeat `refuse-agent-shell` too. A test
that needs it set does so in-process. The gate needs no wiring, so a session
without the hook still has it.

Known limits, stated and not fixed: an agent's shell that carries no
`CLAUDECODE` (an MCP tool that shells out, another harness, a shell an agent
starts with `tmux new`, `screen` or `open -a Terminal`), `env -i` and `exec -c`,
which clear the whole environment, a clearing shape the tokenizer misreads, a
script that clears it, and a make override of a recipe variable (`FRONTEND_OP=`,
`KEYED_UP=`, `-f`); there the operator's refusal of the 1Password prompt holds.
`AGENT_SHELL` itself is an `override` that reads the marker's origin too, so a
command-line or `MAKEFLAGS` value, even an empty one, still counts as an agent
shell, and `make -e` does not beat it. A target run through a `!` command in a
session is an agent shell and runs keyless.

## Wiring the private-key guard

The **script** is committed with a self-test
(`python3 .claude/hooks/no_private_key_access.py --self-test`), and
`.claude/tools/tests/test_no_private_key_access.py` pins it under
`make tools-tests`. Neither layer's **wiring** is committed. Wiring it
takes three things.

First, set the deny-list in the dev config, `.claude/config/dev.toml`
in the base checkout, which the hook reads on every Bash call:

```toml
[mainnet_key_guard]
item_names = ["<key-item-title>", "<key-item-title>"]
vault_names = ["<vault-name>", "<vault-id>"]
```

`vault_names` takes the name, the id, or both. Update `item_names`
whenever an item is renamed: a title missing from the list is a key
the item check cannot see, while an extra or superseded title only
over-blocks, so keep an old spelling until the rename is verified.
The hook **fails closed**: with the file absent or malformed (a typo
in any key fails the whole read), `DROPSET_DEV_CONFIG` set (refused
outright), or either key missing or empty, it denies every `op`
command and every `op://` reference, naming the key or the failure,
never a value. `make hook-wiring` prints a `guard-config` line with
each key's entry count, `UNSET` for none, and the read problem.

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

Third, the deny rules, in the same file: every direct `op`, the mainnet
signers, and edits to the four reference files:

```json
{
  "permissions": {
    "deny": [
      "Bash(op:*)",
      "Bash(make tui-mainnet:*)",
      "Bash(dropset-admin:*)",
      "Bash(cargo run -p dropset-admin:*)",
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
way it reports an unwired guard, and the startup pass records it as its
own `deny-rules` line, so the daily startup sees either gap. The
guard's deny-list lives in the dev config, not a settings file, so it
reports it only as the informational `guard-config` line, never a gap.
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
own `inline-deny` summary line, and exits 1; the startup pass records
it as its own `inline-deny` line beside `deny-rules`. Its rule table
(`REQUIRED_INLINE_DENY_RULES` in `.claude/tools/hook_wiring.py`) and
the block above are pinned equal by `test_hook_wiring.py`; change both
together. As with the private-key rules, a rule in any settings scope
counts. The startup pass and `make hook-wiring` stay report-only; the
auditor's one ask offers each missing inline-code rule, and each guard
that cannot fire, as an item, and applies a ticked one through
`.claude/tools/startup_fixes.py` (`deny` into the user-level file,
`wire` into the file the report names), then re-scans. Nothing goes
in unticked: the files are the operator's local configuration.

The allow side is watched too: the daily startup pass runs
`allowlist.py cruft` over the user-level settings file as well as the
shared project-local one, and lists every `over-broad` rule by its
text, exempt from the per-list cap (the report's overall length cap
still applies, and these lines sit after every deny line), under
`allowlist` and `allowlist-user`, so a returned wildcard reaches the
auditor's one ask, which removes an approved rule from the file its
line names. An interpreter rule is offered for removal only once a
narrow rule covers the calls it served in the week's replay
(`startup_fixes.py plan`'s order guard); until then the item is the
narrow rules' add. A user-level file that is missing, not a file,
unreadable, or not a settings-shaped JSON object is a failed
`allowlist-user` line naming that state, never a clean one.
