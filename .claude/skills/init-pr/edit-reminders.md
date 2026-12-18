# Edit-time reminders for the implement phase

Read the bullet whose subject the edit touches; `SKILL.md` points here.

## `replace_all`

**`replace_all` is safe only when search and replacement are disjoint.**
A replacement that contains the search string rewrites sites already
renamed (`MAX_ATTEMPTS` → `REALIZED_FILL_MAX_ATTEMPTS` mangles an
existing import), and surfaces as an error naming the *correct* symbol.

## A Makefile edit

**A Makefile edit is verified by `make -n` on every target that expands
the changed variable or recipe, re-run after each edit.** Lint (the
Makefile linter included), the suites and CI all pass a lazily expanded
`=` variable that fails to parse (before GNU make 4.3, macOS's 3.81
included, a bare `#` inside `$(shell …)` starts a comment); only the
recipes that expand it fail ([`history.md`](history.md) → "Makefile
dry-run").

## A rename or retirement sweep

**Run a rename or retirement sweep as one census, then one context pass
per tree.** Take
`python3 .claude/tools/search_source.py '<term>' --all-text --files-only`
once, then one `--all-text --context 2 --dir <tree>` pass per tree the
census reported, as a repo-root path (`.claude/tools`, `.claude/skills`,
`docs`), and batch the `Edit` calls per file. A re-census or a per-file
context grep buys the same lines again ([`history.md`](history.md) →
"Retirement sweep").

## A session verb

**Map a session verb's marker sharers and re-entry paths before editing
it** in `.claude/shell/init.zsh`: every verb writing the same substrate
marker key, and every path that re-enters its sessions (`issue <n>`,
`fleet`, `session_dispatch.py`'s grammar). Its tests are
`.claude/scripts/test_dropset_substrate.py`, outside the
`.claude/tools/tests` tree a scoped search reaches
(`docs/conventions/session-helpers.md` → "Substrate stickiness";
[`history.md`](history.md) → "Verb edits").
