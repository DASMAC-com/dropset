# Local integrations

This doc covers the **user-local Claude Code configuration** the repo
*documents but does not commit*: the compound-shell guard hook, the
git-grep guard hook, the worktree edit-path guard hook, the
destructive-command guard hook, the AI-attribution guard hook, the
private-key guard hook and its permission deny rules, the
pointer-branch guard hook, the iTerm2 tab-color integration, the shell
setup they lean on, the session secrets, the cargo pool, and driving a
headless browser — each in its own file, listed below. None of it is
enforced on a checkout.

**One exception, and it is new:** the **session helpers** (their own
files: the verb table, plan sessions, the login gates,
substrate, the model tiers and the rest of the verb family) are
*committed*, at `.claude/shell/init.zsh` — the shell profile keeps only
a one-line `source` of them. Their runtime config (model ids,
1Password coordinates, Linear ids, fleet knobs) is the base
checkout's untracked `.claude/config/dev.toml`, read at each point of
use through `.claude/tools/dev_config.py` and never exported (its
manifest, `dev.manifest.json`, types each key). See
`session-helpers.md` → "Why committed" for why that half moved into the
repo while everything else here stayed out of it.

This file is an index; no rule lives here. Each file below holds one
topic:

- [`guard-hooks.md`](guard-hooks.md) → "A committed guard is inert
  until it is wired" — why the settings are opt-in, `make hook-wiring`
  and why wiring fails open, how settings files resolve across
  worktrees, the shared shell tokenizer, and the compound-shell,
  git-grep and destructive-command guards, a section each.
- [`guard-hooks-edit-attribution-keys.md`](guard-hooks-edit-attribution-keys.md)
  → "The worktree edit-path guard hook" — the worktree edit-path,
  AI-attribution and private-key guards, the private-key
  `permissions.deny` rules and the inline-code deny rules.
- [`node-staging.md`](node-staging.md) → "The pointer-branch guard" —
  the guard keeping sessions off `prod` and `staging`, and its wiring.
- [`iterm-integration.md`](iterm-integration.md) → "What the tab
  signals" — the iTerm2 tab-color integration: the signals, the
  scripts, the color rules, the hook wiring and recovery; its manual
  setup and global deploy are [`iterm-setup.md`](iterm-setup.md).
- [`session-secrets.md`](session-secrets.md) → "Shell setup
  (`~/.zshrc`)" — the shell setup, then the session secrets resolved
  from 1Password, a section each from the resolver to the SSH-prompt
  rules.
- [`fleet-budget.md`](fleet-budget.md) → "The fleet budget and
  dispatch" — the machine-set session budget, the dispatcher's gate,
  kick-offs and the fleet knobs.
- [`frontend-and-cockpit-keys.md`](frontend-and-cockpit-keys.md) — the
  frontend's server-side API keys and the cockpit's mainnet RPC URL.
- [`fleet-and-cargo-pool.md`](fleet-and-cargo-pool.md) →
  "`CARGO_BUILD_BUILD_DIR`" — the cargo pool (the lane is cargo's build
  dir; final artifacts stay in each checkout's `target/`), its variables
  first, then its lanes, then the fleet verbs (`fleet-and-cargo-pool.md` →
  "`fleet down`" on).
- [`session-helpers.md`](session-helpers.md) → "Why committed" — the
  committed session helpers (`.claude/shell/init.zsh`), then the verb
  table, substrate and the model tiers, a section each.
- [`session-exit-estimate.md`](session-exit-estimate.md) →
  "The exit estimate" — the cost estimate every launch prints when
  `claude` returns, and its sidecar.
- [`plan-sessions-and-gates.md`](plan-sessions-and-gates.md)
  → "Plan sessions: temporary worktree, no PR" — plan
  sessions, worktree naming and pruning, chore sessions, and the AWS
  and 1Password launch gates, a section each.
- [`session-verbs.md`](session-verbs.md) → "`_dropset_pull`" — the session
  verb family from its first entry, one line each (all but the fleet
  verbs), then why `schedule` computes a session id
  (`session-verbs-ids.md` → "Why `schedule` computes a session id").
- [`headless-browser.md`](headless-browser.md) — driving a headless
  browser.

## Who writes the dev config

A dev config value is written only through
`python3 .claude/tools/dev_config.py set KEY VALUE`. The auditor's start-up
ask writes a suggested value on its tick, and only then. A value the operator
states first-hand, on any day, is run through the same `set` by the
base-checkout role whose tab it was said in (the auditor, the scheduler or the
curator). A worktree session never runs `set`: it messages the scheduler.

## The headroom hook (advisory, opt-in)

`.claude/hooks/skill_size_headroom.py` is a `PostToolUse` hook, not a guard:
after an `Edit`, `Write` or `MultiEdit` of a markdown file it hands the model
`skill_size.py --path <file>`'s line (bytes, limit, room, a warning past 95%)
and, for a cited doc, its pointer-budget room, so a capped file's room is known
before lint. Wire it under `"matcher": "Edit|Write|MultiEdit"` in `PostToolUse`;
it never blocks and fails open. `make hook-wiring` names it until wired.
