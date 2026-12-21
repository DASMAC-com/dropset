# Skill tooling

The deterministic helpers behind skills — transcript parsers, branch
checks, doc renderers — are **glue for Claude**, not part of the
on-chain product. Two principles govern where they live and when an
MCP-driven workflow graduates into one.

## Skill tools and hooks are Python under `.claude/tools/`

A skill's deterministic helper parses a transcript, checks a branch
name, rewrites a doc. When it lives as a Cargo **workspace member** it
gets pulled into every `cargo build` / `cargo clippy` / `cargo test`
of the actual on-chain project, slowing the compiles that matter and
coupling skill tooling to the program's toolchain.

- **Every tool or hook invoked by a skill is written in Python**, not
  Rust. Precedent: the compound-shell guard hook
  `.claude/hooks/no_compound_bash.py` is Python, and the repo already
  lints Python with `ruff-check` / `ruff-format` in
  `cfg/pre-commit-lint.yml` — so no new toolchain is needed.

- **They live in `.claude/tools/`**, co-located with `.claude/hooks/`
  and `.claude/skills/` because they exist specifically for Claude, and
  explicitly **outside** the Cargo workspace — **never** a member of
  `Cargo.toml`. The `ruff` pre-commit hook has no `files` filter, so it
  already covers `.claude/tools/**` by default.

- **Stdlib only** where practical (JSON + filesystem), so a tool runs
  with a bare `python3` and needs no install step.

  Where a tool genuinely needs a third-party package, **import it
  lazily, at the use site**, so the module still imports without it
  (`iterm_api.py` imports `iterm2` only in the driver mode it runs
  under iTerm's own interpreter, so it has no install to name). Three
  things follow, and they are what keep the exception from eroding the
  rule: the dependency-free paths (argument parsing, path/ordering logic) keep
  working and stay testable; the tests that *do* need it are guarded
  with `unittest.skipUnless` so `make tools-tests` passes either way;
  and the failure, when it comes, is one clear line naming the install
  rather than an `ImportError` traceback. CI's lint job installs
  `pre-commit` and nothing else, so a hard import would make the whole
  suite un-runnable there.

- **Cover them with stdlib `unittest`** in `.claude/tools/tests/`
  (one `test_<tool>.py` per tool), run via `make tools-tests` (no
  pytest dependency). The tests `import <tool>` bare, so discovery uses
  the tests dir as start and `.claude/tools` as the top-level
  (`-t .claude/tools`) to keep those imports resolving — an empty
  `tests/__init__.py` marks the package.

  For one module after an edit, run
  `make tools-test T=test_<tool>` (optionally `K=<name filter>`, passed
  to `unittest -k`). It finds the module in any of the tools-tests trees
  and supplies the `-s` / `-t` pair. A hand-typed
  `python3 -m unittest <path>` gets that wrong ("Empty module name", "No
  module named tests"). Keep `make tools-tests` whole for checkpoints.

  **PyYAML is the one suite-only dependency.** `test_dashboard_sql`, the Grafana
  SQL check's suite under `market-data/grafana/tools/` (a product check, not a
  skill helper, run by its own `tools-tests` tree), cross-checks the stdlib YAML
  reader against a real parser. Without one it **fails under `CI`**, where a
  quiet skip would let a merge through unchecked, and **skips elsewhere**, so a
  local run's exit status still means something. Both targets run under
  `TOOLS_PY`: where **`uv`** is installed, that is the same `python3` with
  PyYAML added through `uv run --with pyyaml` (cached after the first run), so
  an externally managed Homebrew Python runs the check with nothing installed
  into it. Install `uv` locally (`brew install uv`). CI has no `uv`, and its
  `python3` gets PyYAML with `pre-commit`, so CI exercises the plain `python3`
  fallback.

- A skill drives its tool through a stable interface — usually a
  `make` target (e.g. `make session-metrics`) so the skill's
  allow-rule (`Bash(make session-metrics:*)`) is unchanged if the tool
  is later rewritten.

Today `.claude/tools/` holds `session_metrics.py` (the
`session-metrics` core), `init_pr_bootstrap.py` (the whole `init-pr`
bootstrap in one run, driving the next), `init_pr_branch.py` (the `init-pr`
branch/worktree checks **and**, under `--link-env`, the two
operator-file symlinks `frontend/.env.local` and
`infra/localnet/secrets.local.env` — so it is not purely
read-only),
`run_quiet.py` (a generic quiet runner that captures a noisy command's
output to a log and surfaces only a summary — see
`context-economy-commands.md` → "Route verbose build logs"),
`review_diff.py` (`review-pr`
step 5's diff-and-freshness gate, which also **owns** the three path
lists that decide the review's excludes and which CI-mirroring gates
run), `board_batch.py` (the scheduler's
batched board writes and its compact board read — `list`, `fields`,
`priorities`, `edges`; it exists because every MCP write echoes the
issue's whole body back, and `issueUpdate` selecting `success` alone
does not), `search_source.py` (the one scoped-search
shape, which takes its exclude lists from `review_diff.py`),
`fleet_resume.py` (the fleet-resume launcher behind the `fleet` verb —
resolves the in-flight issues from Linear, skips the ones already open,
and opens and resumes the rest in one driver round trip; read-only
unless `--apply`), `fleet_winddown.py` (the wind-down listing behind
`fleet down` — finish In Review, pause the rest, read-only),
`iterm_api.py` (the one owner of iTerm automation,
over iTerm's Python API — the library is not stdlib and is not
installed, so this stays importable from ordinary `python3` and shells
out to the interpreter iTerm ships, which carries it; consolidating
`fleet_resume.py` and `session_dispatch.py` here retired AppleScript
from the toolbox entirely), `session_dispatch.py` (opens an iTerm tab
per session verb, in the dispatching session's own window, and types
each — the scheduler's dispatch arm, authorized by the
operator's yes, and loud enough on failure to print the verbs it would
have typed),
`migration_collisions.py` (compares this branch's new
migration numbers
against other open PRs' before an enqueue — `--others-from-gh` runs that
open-PR read **inside its own process**, because the earlier
read-then-compare pair left a gap no sanctioned shell form could bridge
and re-emitting the listing put every PR's file list through context;
`--others <file>.json` remains for a caller that already holds the
inventory and keeps the compare network-free),
`convention_refs.py` (reports skill/doc citations whose target file or
anchor no longer resolves, distinguishing the two, and gates each
pointer's target extent and the cold rule as the `pointer-budget` hook;
both the upkeep pass and `review-pr`'s freshness lens call it so the
periodic and PR paths cannot drift),
`planning_doc.py` (a scoped reader for the Planning document — the MCP
`get_document` has no slice accessor and returns a document that only
grows, so one measured read was a session's largest main-loop result at
≈7.9k for four short passages; ask a live scheduler first, use
this when none is live; its `--headings` map prints each section's
bytes and marks one over `planning.section_max_bytes`, so growth
is visible), `check_home_paths.py` (the
committed-agent-material hygiene guard, wired
as a scoped pre-commit hook), and `lens_preamble.py` (composes a lens
brief from the [sub-agent brief](sub-agent-brief.md) → "Prepend this
standing brief" plus a skill's own
committed sections — for `review-pr`, `--lens` appends the standing
half and that lens's file under `lenses/` — so a skill never reads
them to quote them), alongside the `allowlist.py` / `upkeep.py` /
`cspell-audit` glue.
`.claude/tools/` is the single home for skill glue: there is **no**
top-level `tools/` tree.

A `make` target is the usual interface, but not the only one:
`review_diff.py`, `board_batch.py`, and
`init_pr_branch.py` are all driven directly with `python3`. Where a
skill does that, the allow-rule it needs is the **directory-wide**
`Bash(python3 .claude/tools/*)` rather than a per-tool rule, so that
one rule covers every tool however its arguments vary.

Put that rule in the project scope like any other. A worktree needs no
copy of its own: `settings.local.json` is one shared file resolved
through worktrees to the main checkout, so a rule firmed anywhere is
live everywhere (see [guard-hooks](guard-hooks.md) →
"How settings files resolve across worktrees"). The criterion for
promoting a rule to `~/.claude/settings.json` is **cross-*repo*
portability** — you want it in other projects too — and nothing to do
with worktrees.

### Temp output goes in a `claude-<tool-name>/` directory

A skill-tool that writes temp output writes it to a directory named
`claude-<tool-name>/` under the system temp root — `run_quiet.py` to
`claude-run-quiet/`, and so on. The matching **tool-scoped** Read glob
goes into the documented allowlist setup **in the same PR that adds the tool**:

```txt
Read(/var/folders/**/claude-run-quiet/**)
```

Two reasons this is structural rather than a preference.

**The temp root's prefix rotates.** On macOS the per-boot temp root is
`/var/folders/<hash>/T/…` and the hash changes **every boot**, so a
literal firmed path under it can never survive a reboot. The leading
`**` is what absorbs the rotating prefix; a per-tool directory name is
what keeps the glob narrow enough to grant. The broad
`Read(/var/folders/**)` form stays **refused** — an unscoped root over
the whole system temp tree is exactly what the allowlist safety floor
exists to reject.

**Do not rely on something catching it later.** The `firm-perms` skill
that used to sweep approvals into rules is retired, and the ordinary path
is an explicit `allowlist.py add`. There *is* a periodic adder again —
the upkeep pass mines recent transcripts on a roughly **monthly**
gate (`allowlist.py refresh-due`) — but a month is far too slow to help
the PR that adds a tool, and it proposes rather than writes. The prompt
that motivated this was found by hand-probing after it got annoying, not
by tooling. So the allow-rule is part of adding the tool, in the same PR,
or it does not happen.

One related note, so it does not get re-diagnosed:

- **After a reboot, `allowlist.py cruft` flags previously-firmed
  literal `/var/folders/<old-hash>` rules under its
  `machine-path-stale` category.** That is **expected rot**, resolved
  by dropping those rules in favor of the tool-scoped globs above — not
  a fresh diagnosis.

Repo build tooling that is neither a workspace crate nor Claude-skill
glue lives **with what it serves**, not in a tooling tree:

- `brand-assets/copy-brand-assets.mjs` — a shared JS/Node build script
  run from the apps' `predev` / `prebuild` hooks. It copies the
  repo-root `brand-assets/` into each app's `public/` (skipping its own
  file, recursing into subdirectories), and both `frontend` and `decks`
  invoke it as `../brand-assets/…`. It lives among the assets it copies
  rather than in a separate scripts tree. A build script that only one
  app uses stays in that app's own `scripts/` (e.g.
  `frontend/scripts/`).

  `brand-assets/` holds **every** brand asset, not just the ones more
  than one app renders — an asset's home shouldn't depend on its current
  consumer count, or gaining a second consumer means noticing a split
  and moving a file. The whole folder is copied to every app; the set is
  tens of KB, so a per-app subset would buy nothing. Consequently each
  app's `public/` is **generated output and gitignored** — the frontend's
  wholesale, the deck's by entry glob with a carve-out for its committed
  `public/screens/` captures.

- **The linter/formatter configs stay in `cfg/`, not `.claude/`.**
  `cfg/` holds `pre-commit-lint.yml` (the pre-commit config) and the
  per-linter configs it points at — `taplo.toml`, `yamllint.yml`,
  `markdownlint.yml`, `cspell.yml`, `dictionary.txt`, `sqlfluff.cfg`.
  These are consumed by **pre-commit, the `Makefile`, and CI** (the lint
  job passes `--config cfg/pre-commit-lint.yml`), so they run
  independent of any agent — they are not Claude-skill glue. `.claude/`
  is *agent infrastructure* (skills, hooks, tools, settings); moving
  CI-critical lint config there would conflate build tooling with the
  agent directory and couple CI to it (a contributor who never runs
  Claude would still need `.claude/` intact for `make lint` to pass).
  So `cfg/` is the correct tool-agnostic home, by the same "lives with
  what it serves" rule as `brand-assets/`. This is recorded so the
  `cfg/` ↔ `.claude/` split isn't re-litigated: a move would touch a
  broad reference surface (`pre-commit-lint.yml`'s own `--config`
  paths, `Makefile`, both CI workflows, `.claude/tools/cspell_place.py`,
  and the docs) for no structural gain.

### A tool that writes local state adds its store to the manifest

Local agent state lives in two places: the client's stores under the
home directory, and the untracked part of the checkout's agent
directory, the dev config included. Every store there is a row in
`.claude/config/stores.manifest.json`, giving the directories it sits
in, an anchored pattern for its entries, its writer, its reader and its
purge rule. The known outliers (the temp roots, the cargo lanes, the
pull-throttle stamp, the terminal integration's files) are listed there
too, for the record; the walk does not cover them.

**A tool that starts writing a new file or directory there adds its row
in the same PR**, with a purge rule, even one another task implements.
Two checks hold the rule:

- **The `store-writes` lint** fails a tool under `.claude/tools/` whose
  path constants (a `.claude/…` literal, or a `/` chain through
  `".claude"` over literals and module constants) name state no row
  covers. It cannot see a path built from a runtime value, or writes
  under the home directory, and it passes any path under
  `.claude/scratch/` (a worktree's own scratch), since it cannot tell
  which checkout a tool runs in; mark a path that is not state with
  `store-writes: ok`.
- **The morning walk** (`store_check.py`, the upkeep pass's `stores`
  step) lists the untracked entries of the checkout's agent directory
  and the project's transcript directories, and reports each one that
  matches no store, with its path, size and age, as an `operator` item
  in the analyst's ask. It deletes nothing. An unknown entry is either
  a new store that needs a row, or a leak whose writer needs fixing;
  the item names both steps, and its tick means one is done.
  It opens a store's directory one level and no deeper, so a worktree
  is one entry.

### Exercising a Makefile macro — nothing lints or tests one

A Makefile **macro** (a multi-line shell fragment expanded into recipes)
sits in a gap: `shellcheck` reports "no files to check" for a diff that
only touches the `Makefile`, because it does not cover recipe or macro
shell, and the Makefile linter hook passes without analyzing shell
semantics at all. There is no harness either — `.claude/tools/tests/` is
Python-only. So a 16-line POSIX-sh macro can land with **no automated
check having read it**.

The only verification available is to run it, which means adding a
temporary driver target:

```make
.PHONY: macro-check
macro-check:
 @$(THE_MACRO); echo "result=[$$result]"
```

Three things to get right, because the improvised version is repeated and
easy to leave behind:

- **Write the target once and delete it in the same session.** One run
  added an equivalent target three separate times and invoked it eleven
  times; each variant is a fresh permission prompt, since the target name
  is part of the command.
- **Escape `$` as `$$`** in the recipe, or make expands it and the shell
  never sees the variable.
- **The `;` in that recipe is deliberate and is not a shell-rule
  violation.** Make runs each recipe *line* in its own shell, so the
  macro and the `echo` that reads its variable have to share one line;
  splitting them would put `$$result` in a shell that never set it. The
  one-bare-command rule is about what reaches the **Bash tool**, whose
  reusable allow-rule is what it protects — and that command here is
  `make macro-check`, which is bare. Recipe-internal shell is out of its
  reach, and `no_compound_bash.py` never sees it.
- **Say in the PR that the macro was verified this way**, since no gate
  records it — otherwise the diff looks checked when only the Python and
  Rust around it was.

The durable fix, when a macro becomes load-bearing, is the same one this
document argues for everywhere else: move the logic into a Python tool
under `.claude/tools/` where it can be tested, and let the Makefile
target call it.

## MCP first for prototyping and fallback; harden settled workflows

The MCP servers (`mcp__github__*`, `mcp__linear__*`, …) are
the right tool while a workflow is still being figured out, and the
right fallback for one-off or rarely-run operations. But once a
workflow is **established and repeated** — same calls, same shape,
every run — it should move out of per-step MCP calls into a
deterministic Python tool the skill drives.

This is the same rationale as `context-economy.md` → "Request less": a
fat MCP result is replayed as input on every later turn, and a
polled / repeated MCP call is paid per poll *and* per later turn; a
tool that returns only the narrow answer pays once, and a tool that
reads a large file (a transcript) in its own process keeps it out of
context entirely.

This is a guiding rule, not a mandate to rewrite every MCP call at
once. `session_metrics.py` itself nominates candidates, carried to the
daily digest: beyond ranking
token sinks, it flags **repeated, deterministic Bash command shapes**
as "hardening candidates," and **`/harden` is the consumer** — it
takes a candidate, demands the provenance that it actually recurred,
and emits the tested tool plus the skill reference that drives it.
That closes the loop from "workflow we keep running by hand" to "tool
we extracted"; before it existed the candidate list had no consumer
and sat in a report.

### Name a skill's deferred tools in one entry `select:`

A skill that calls a **deferred** tool (`SendMessage`, the Linear MCP tools)
carries one line under its title naming those tools, comma-joined into one
`ToolSearch` `select:<a>,<b>,…` query at entry (listed, since a joined query
outgrows the strict line cap). Without it the session loads each schema at its
first use, one round each, and a keyword search for one tool returns a long list
of unrelated schemas. The line names only the tools the skill **calls**, never
the ones it mentions to forbid, and the Linear names use the local server's
`mcp__linear__*` prefix, the one every session with `linear` in its MCP server
set reaches. A tool a skill delegates through another skill (a follow-up filed
through `linear-task`) stays on that skill's line, and a tool reached only on a
failure fallback loads at that fallback. The lists differ per skill, so the line
has no `.claude/shared/` source.

## Repeated prose gets one source and a freshness gate

The same argument applies to **prose**, not just to commands. Changing
a convention means editing the convention doc *and* every skill that
restates it — a hand-sync tax paid on every meta batch, and enforced
only by an agent remembering to look. One batch updated the same
search-shape rule in three separate files and the same spelling rule
in two.

So a block that is genuinely repeated gets **one source** under
`.claude/shared/`, and each skill marks the region it wants filled:

```markdown
<!-- render:begin some-block verb=plan -->
<!-- render:end some-block -->
```

`make render-skills` fills every region; `make render-check` fails on
any difference, so a hand-edited generated region is caught rather
than silently kept. It also fails on a **dangling** marker — unclosed,
mismatched, or naming a source that does not exist — because a region
that never renders is the same silent failure as a
committed-but-unwired guard hook. Unlike `hook-wiring`, this one reads
only committed files, so it is checkable in CI.

CI is too late for a hand edit, which passes every local check and
fails only at the merge queue's `tools-tests`, a review cycle late, so
the check also runs earlier, twice. `commit_push.py` renders what the
commit holds, each staged skill file's index copy against the index
copies of `.claude/shared/`, and every tracked skill file when a source
is staged, so a source edit with no re-render is caught too; it refuses
the checkpoint on drift, naming the source to edit instead.
`review_diff.py` lists every hunk inside a rendered region under
`rendered_regions`, so the lens briefs say the region is shared.

Substitution is a flat `{{name}}` replace and nothing more: no logic,
no inheritance, no partials. **A block that needs a conditional is not
one block — it is two.** An unresolved placeholder is refused rather
than emitted, since a literal `{{verb}}` reaching a rendered skill
would be read by an agent as instruction text.

**Extract sparingly, and only on verbatim repetition.** The
duplication here is thinner than it looks, which is worth recording so
the next pass does not over-build. The first block extracted — a
model guard shared by `schedule` and `architect` — was **retired** once
the launcher pinned the model and refused an unresolved tier. Two
blocks today: `board-tool-shapes`, the board tools' full call lines,
rendered into `schedule`, `architect`, `curate` and `ratify-staged`, since
sessions that met only a tool's name probed its `--help` or guessed; and
`task-scratch`, the `<scratch>` rule, in every skill that writes a file.
Several "runs in the base repo" mentions each say something different
about why. Extract when the prose is genuinely the same in two or more
places; otherwise leave it written out.
