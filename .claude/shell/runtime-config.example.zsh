# The runtime config, as a placeholder copy — the untracked half of the
# session helpers, kept in the shell profile (`~/.zshrc`) ABOVE the line that
# sources `.claude/shell/init.zsh`. Copy the shape, never commit the values:
# model ids and 1Password coordinates are ruled out of the repo, so every such
# value below is a placeholder. The fleet knobs carry one machine's worked
# values (an 18-core, 48 GiB machine, 2026-10-28); set your own.
#
# Every variable here is a row of `runtime-config.manifest.json`, which says
# its kind, whether it is required, and its repo default. Check a profile with
# `python3 .claude/tools/runtime_config_check.py --live` (it reads only
# exported variables; the development-session upkeep pass hands it the rest).
# See docs/conventions/session-secrets.md → "The config's shape is committed;
# its values are not".
#
# EXPORT every variable a hook, the dispatcher, the machine-load probe or any
# Python tool reads: a plain profile assignment satisfies the shell's own check
# and reads as unset to every subprocess. A plain assignment here is read by
# the shell helpers alone. `runtime_config_check.py --static` holds this file
# to that rule.
#
# The names are mid-migration from `DS_` to `DROPSET_`: each line shows its
# new name first, then the old one the code still reads. Set both, to the same
# value, until the rename lands; `--live` lists every new name still lacking,
# every pair whose values differ, and every new name set without its old one
# (which nothing reads yet).

# --- Model tiers (required; no model id is committed) -----------------------
# Exported: the upkeep pass's rate-ceiling check (`fleet_cost.py guard`) reads
# each tier's model.
export DROPSET_MODEL_ADVISOR='<model-id>'
export DS_MODEL_ADVISOR='<model-id>'
export DROPSET_MODEL_EXECUTOR='<model-id>'
export DS_MODEL_EXECUTOR='<model-id>'
export DROPSET_MODEL_HELPER='<model-id>'
export DS_MODEL_HELPER='<model-id>'
# Optional: Bedrock's background slot. Unset, Bedrock routes to the session's.
export DROPSET_MODEL_BACKGROUND='<model-id>'
export DS_MODEL_BACKGROUND='<model-id>'
# Optional advisor substrate override (default anthropic). A task's or chore's
# substrate is its issue token's, so those tiers take none.
# DROPSET_MODEL_ADVISOR_SUBSTRATE='bedrock'
# DS_MODEL_ADVISOR_SUBSTRATE='bedrock'
# Each model's Bedrock rates, dollars per million tokens: one line per model,
# its id then fresh input, output, cache read and 1h cache write. A model with
# no line prices as excluded; unset, every cost figure is withheld.
export DROPSET_MODEL_RATES='
<model-id> <input> <output> <cache-read> <cache-write-1h>
'

# --- 1Password coordinates (pointers, never values) -------------------------
DROPSET_OP_ACCOUNT='<account>.1password.com'
DS_OP_ACCOUNT='<account>.1password.com'
DROPSET_OP_LINEAR_REF='op://<vault>/<item>/<field>'
DS_OP_LINEAR_REF='op://<vault>/<item>/<field>'
DROPSET_OP_GITHUB_REF='op://<vault>/<item>/<field>'
DS_OP_GITHUB_REF='op://<vault>/<item>/<field>'
DROPSET_OP_BEDROCK_REF='op://<vault>/<item>/<field>'
DS_OP_BEDROCK_REF='op://<vault>/<item>/<field>'
# The private-key guard hook reads these two, so they must be exported.
export DROPSET_OP_PRIVATE_KEYS_VAULT='<vault-name>,<vault-id>'
export DS_OP_PRIVATE_KEYS_VAULT='<vault-name>,<vault-id>'
export DROPSET_OP_PRIVATE_KEY_ITEMS='<key-item-title>,<key-item-title>'
export DS_OP_PRIVATE_KEY_ITEMS='<key-item-title>,<key-item-title>'

# --- Linear ids (the filing skills read each with its own printenv) ---------
export LINEAR_TEAM_ID='<team-id>'
export LINEAR_PROJECT_ID='<project-id>'
export LINEAR_ASSIGNEE_ID='<user-id>'
export LINEAR_PLANNING_DOC_ID='<document-id>'

# --- Fleet budget (required; the repo pins none) ----------------------------
# Live top-level `claude` clients of every class at once.
export DROPSET_FLEET_TOTAL=16
export DS_FLEET_TOTAL=16
# The one-minute load average (cores in use) past which no new builder starts.
export DROPSET_FLEET_CPU_LOAD_MAX=16
export DS_FLEET_CPU_LOAD_MAX=16
# Builds running at once across the fleet: the cargo pool's lane count.
export DROPSET_CARGO_LANES=2
export DS_CARGO_LANES=2
# Compiler processes one build may run; cargo reads it from its environment.
# The fleet's compiler ceiling is lanes × jobs: 16 here.
export CARGO_BUILD_JOBS=8

# --- Optional knobs and toggles (each at its repo default when unset) -------
# export DROPSET_AWS_PROFILE='<sso-profile>' # `schedule`'s AWS gate; unset: the default
# export DS_AWS_PROFILE='<sso-profile>' # `schedule`'s AWS gate; unset: the default
# export DROPSET_FLEET_BUILD_WAIT_S=120 # a pool-lock wait refusing another builder
# export DS_FLEET_BUILD_WAIT_S=120 # a pool-lock wait refusing another builder
# export DROPSET_FLEET_RESERVE_GB=6     # memory headroom; default physical ÷ 8
# export DS_FLEET_RESERVE_GB=6     # memory headroom; default physical ÷ 8
# export DROPSET_FLEET_ARCHITECT_TOTAL=4 # live architects; unset: the total alone
# export DROPSET_GATE_SLOTS=4           # heavy check runs at once; `off` for none
# export DROPSET_GATE_START_TOGETHER=1  # gate: trigger, then race; 0 local first
# export DROPSET_GATE_MAX_QUEUED_REMOTE_RUNS=12 # queued-run fallback; 0 never
# DROPSET_OP_READ_TIMEOUT=60            # seconds a launch's 1Password read may wait
# DS_OP_READ_TIMEOUT=60            # seconds a launch's 1Password read may wait
# DROPSET_HANDOFF_READ_TIMEOUT=5        # seconds a dispatched tab waits for its hand-off
# DS_HANDOFF_READ_TIMEOUT=5        # seconds a dispatched tab waits for its hand-off
# export DROPSET_SECRETS_HANDOFF=0      # no secrets hand-off; every launch reads 1Password
# export DS_SECRETS_HANDOFF=0      # no secrets hand-off; every launch reads 1Password
# export DROPSET_PR_POLL_S=20           # seconds between every PR / queue poll
# export DS_PR_POLL_S=20           # seconds between every PR / queue poll
# export DROPSET_CARGO_POOL=0           # turn the cargo pool off
# export DS_CARGO_POOL=0           # turn the cargo pool off
# DROPSET_DAILY_TABS_RIGHTMOST=0        # no role marker on the daily-role tabs
# DROPSET_TAB_PROMOTE_MINUTES=30        # waiting minutes before a tab is promoted
# DROPSET_ITERM_PERM_DEBOUNCE_SECONDS=5 # seconds a permission dialog waits before yellow
# DS_ITERM_PERM_DEBOUNCE_SECONDS=5 # seconds a permission dialog waits before yellow
# export DROPSET_UPKEEP_ARMED=1         # let the upkeep pass prune worktrees
# export DS_UPKEEP_ARMED=1         # let the upkeep pass prune worktrees
# export DROPSET_TODO_AGE_BUMP_DAYS=<days>  # Todo age before the curator's bump
# export DS_TODO_AGE_BUMP_DAYS=<days>  # Todo age before the curator's bump
# export DROPSET_SPEC_MAX_LINES=400     # spec lines before a break-down is due
# export DS_SPEC_MAX_LINES=400     # spec lines before a break-down is due
# export DROPSET_SPEC_MAX_OPEN_ITEMS=8 # inline NEEDS- markers one round may ask
# export DS_SPEC_MAX_OPEN_ITEMS=8 # inline NEEDS- markers one round may ask
# export DROPSET_SPEC_MAX_TICKS=20     # unticked boxes one round may ask
# export DROPSET_PLANNING_SECTION_MAX_BYTES=16000 # Planning section size marked OVER
# export DS_PLANNING_SECTION_MAX_BYTES=16000 # Planning section size marked OVER
# export DROPSET_SPEC_MAX_ROUNDS=8      # read-back rounds with edits before one is due
# export DS_SPEC_MAX_ROUNDS=8      # read-back rounds with edits before one is due
# Per-command toggles, set for one run rather than in the profile:
# DROPSET_SKIP_UPKEEP=1 schedule        # skip the development-session upkeep pass
# DS_SKIP_UPKEEP=1 schedule        # skip the development-session upkeep pass
# DROPSET_BEDROCK_PROBE=1 issue <n>     # pay for the Bedrock pre-flight
# DS_BEDROCK_PROBE=1 issue <n>     # pay for the Bedrock pre-flight
# DROPSET_PULL_DEBUG=1 cdds             # say why a fast-forward did not run
# DS_PULL_DEBUG=1 cdds             # say why a fast-forward did not run
# export DROPSET_ITERM_DISABLED=1       # no iTerm tab driving (tests, headless)
# export DS_ITERM_DISABLED=1       # no iTerm tab driving (tests, headless)
# export DROPSET_SECRETS_VERIFY=0       # no launch secrets probe (tests, offline)
# export DS_SECRETS_VERIFY=0       # no launch secrets probe (tests, offline)
