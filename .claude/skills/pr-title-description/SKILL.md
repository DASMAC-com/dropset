---
name: pr-title-description
description: Write or update a PR title and description for the current branch, using this skill's standard format.
user-invocable: true
---

# `pr-title-description`

**Deferred tools, loaded in one `ToolSearch` `select:` at entry:**
`mcp__github__list_pull_requests`, `mcp__github__update_pull_request`.

Write (or update) the title and description
for the pull request on the current branch.

This skill only writes metadata. It does **not**
mark the PR as ready — that is handled by
`/review-pr` after lint and adversarial review
pass.

All GitHub reads and writes go through the **GitHub
MCP**. This repo is `DASMAC-com/dropset`, so every call
takes `owner: "DASMAC-com"`, `repo: "dropset"`.

<!-- render:begin task-scratch -->

**Working files go in `<scratch>`, which a tool hands out** — never
choose a path yourself. `python3 .claude/tools/scratch_path.py dir`
prints it, creating it: a worktree's `.claude/scratch/`, or in the
base checkout `.claude/scratch/<session>/`, keyed by
`$CLAUDE_SESSION_ID`, so two base sessions never share a file and a
reopened one gets its own back. Every `<scratch>/…` path below means
that directory: a spilled body, an ops, pairs or commit-message file,
a body directory, a sub-agent brief, a helper script. It is
git-ignored and survives an overnight resume. Never write a working
file to a temp root, the client's scratchpad, the top level of the
checkout's `.claude/` or a fixed shared name. A worktree's scratch
goes with the worktree; a base session's is due for the purge 7 days
after its last write (the upkeep purge's `scratch` bucket, removed at
the analyst's purge ask).

<!-- render:end task-scratch -->

## Steps

1. Identify the current branch
   (`git branch --show-current`) and its PR, if one
   exists, with `mcp__github__list_pull_requests` —
   the `head` filter is `owner:branch`:

   ```txt
   mcp__github__list_pull_requests(
     owner: "DASMAC-com",
     repo: "dropset",
     head: "DASMAC-com:<branch>",
     state: "open",
   )
   ```

1. Get the branch's own diff, against the **remote** ref with
   the **three-dot** merge-base form:

   ```sh
   git fetch origin main
   ```

   ```sh
   git diff origin/main...HEAD
   ```

   ```sh
   git log origin/main...HEAD --oneline
   ```

   **Not `main..HEAD`.** A worktree's local `main` is stale in
   the normal case — worktrees rarely fast-forward it — so the
   two-dot form against it gives both a **wrong** diff and a
   fat payload. Measured live on PR #385: it reported **40
   changed files** where the true branch delta was **3**, and
   the whole overstated diff transited context. The cost is not
   only tokens: describing 37 files the PR does not change is
   how a title and body come out wrong.

   The three-dot form is what makes this robust — it diffs from
   the **merge base**, so it reports only the branch's own
   changes however far the base has moved.

   Don't look up recent merged PRs for their style — the
   title and description formats are **standardized below**
   (steps 3–4), so a style lookup adds nothing but a payload
   that's replayed every later turn (per `CLAUDE.md` →
   "Context economy"). House style drifts run-to-run anyway;
   the standard format below *is* the style. Follow steps
   3–4 verbatim rather than mirroring whatever the last few
   PRs happened to do.

### The title format

1. Write the PR title using the **Semantic PR /
   Conventional Commits** format:

   ```txt
   <type>(<scope>): <short summary>
   ```

   - **type**: one of `feat`, `fix`, `refactor`,
     `test`, `docs`, `ci`, `chore`, `perf`,
     `build`, or `style`.
   - **scope**: the ticket ID extracted from the
     branch name (e.g. `ENG-254`). If the branch
     has no ticket ID, use the most relevant
     module or area instead.
   - **short summary**: imperative voice (as if
     telling the repo what to do), capitalize the
     first word, no trailing period.

   Examples:

   - `feat(ENG-123): Add frame offset scaffolding and asm config sourcing`
   - `fix(ENG-456): Correct off-by-one in order matching`
   - `docs(ENG-789): Add algorithm index page`

   **Never carry a `Claude:` prefix into the title.** The
   `Claude:` meta-work prefix (per `CLAUDE.md` → "Claude:
   meta-work prefix") is a **Linear issue-title** signal
   only; the PR title keeps the plain
   `type(ENG-###): Subject` form even when the linked issue
   title starts with `Claude:`. Drop the token — don't
   copy it from the issue title into the PR title.

### The description format

1. Write a concise PR description in the **standard
   format**: a `# Changes` section with a numbered list
   of what the PR does, one entry per logical change, in
   imperative-ish summary form. Add a `# Background`
   section **only** if the changes need non-obvious
   context; omit it otherwise. Keep it tight — the diff
   is the detail, the description is the map.

   **Keep Linear tags out of the body** (per
   `CLAUDE.md` → "Keep Linear tags out of PR bodies
   and comments"). Don't write `ENG-###` anywhere in
   the description — Linear auto-links any tag it finds
   in a PR body and can wrongly pull a merely-mentioned
   issue into this PR's lifecycle. Refer to other work
   by **title** or a **plain GitHub link**, never its
   Linear tag. The `ENG-###` scope in the **title**
   (step 3) is the one exception — that's required by
   `semantic-pr` and stays.

1. **Scan the body for AI attribution before submitting
   it.** Write the title and description to
   `<scratch>/body.md` and run the guard over it:

   ```sh
   python3 .claude/hooks/no_ai_attribution.py --scan <scratch>/body.md
   ```

   Exit 0 is clean; **exit 1 means attribution or a
   skip string is present** — strip it and re-scan.
   (Exit 2 is a usage error, e.g. a path that does not
   exist, so a typo cannot read as a clean bill of
   health.)

   **The same scan rejects GitHub's five bracketed skip
   strings and the `skip-checks: true` trailer form.** The
   squash message is the PR title and body, so a skip string
   written literally there, even inside backticks,
   would skip main's `push` runs. Describe skipping in
   prose; never quote the strings themselves.

   This step exists because the `PreToolUse` guard that
   enforces the rule inspects **Bash** commands, and the
   write below goes through the **GitHub MCP** — so the
   body never passes the guard. The rule itself is
   absolute (`CLAUDE.md` → "Commits and PRs"): no
   `Co-Authored-By:` trailer naming Claude or Anthropic,
   no "Generated with Claude Code" footer. A
   harness-level instruction dictating both was confirmed
   live fleet-wide on 2026-09-11, so treat this as an
   active conflict to resolve in the convention's favour,
   not a formality. Calling the guard rather than
   eyeballing it keeps one owner of the patterns.

1. If a PR already exists for the branch, update it with
   `mcp__github__update_pull_request`. The title and body
   are **structured tool arguments**, so the whole
   description — backticks, code fences, braces and all —
   passes straight through; there is no shell quoting to
   trip and no `/tmp` body-file workaround:

   ```txt
   mcp__github__update_pull_request(
     owner: "DASMAC-com",
     repo: "dropset",
     pullNumber: <number>,
     title: "<conventional title>",
     body: "<full markdown description>",
   )
   ```

   One caveat, learned the hard way: the MCP write path
   **strips raw angle-bracket sequences** from the body —
   a literal `<!-- … -->` HTML comment or an unknown
   `<tag>` (e.g. a `<path>` placeholder), **even inside
   backticks**, vanishes from the stored body. So don't
   put literal `<…>` in the description: write placeholders
   without angle brackets (`PATH`, `N`) and describe HTML
   comments in prose rather than pasting a literal
   `<!-- … -->`.

   If no PR exists, report the title and description so
   the user can create one.

1. Show the user the PR URL when done.
