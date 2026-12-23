# The session verbs: the session-id scheme

The cold rationale behind the session-id scheme the session-verb table
relies on, kept here so that table stays under its size cap.

## The `_dropset_session` core

These verbs share one core, `_dropset_session`, which takes an already-computed
id — `schedule` hands it a daily id, an architect a computed one keyed on the
issue number. That split is deliberate: the operator's stated abstraction is
that these launchers differ **only in the briefing**.

`_dropset_session` takes the worktree tag as an optional last argument, and
**the `-w` flag rides the create branch only.** `-w` *creates* a
worktree, so passing it on resume would ask for a second one every
time a long-lived thread is reopened. **The existence check is by
session id, not by slug**: it globs every project directory for
`<id>.jsonl`, because current Claude Code files a `-w` session under
the **worktree's** slug while older ones sit under the base repo's;
a slug-built probe would miss the former and re-run the bootstrap
prompt on every reopen. A worktree-slug hit resumes from inside the
worktree.

## Why `schedule` computes a session id

The idempotency is **forced, not over-engineered**: the obvious
implementation (probe for a named session, resume it by name) does not
work. Verified against `claude --help`:

- There is **no session-listing flag**, in any spelling
  (`claude --list-sessions` does not exist).
- **`-n/--name` sets only a *display* name** (prompt box, `/resume`
  picker, terminal title). Nothing resolves a session *by* it.
- **`-r/--resume` takes a session ID.** A bare string opens an
  interactive picker filtered by that term, so
  `claude --resume "$name"` is non-deterministic.

So the only deterministic handle is an id the helper computes itself: a
**per-day session UUID** seeded from kind + full date, with the on-disk
transcript as the existence check. The seed carries the **full** date so
`schedule-18` in August and `schedule-18` in September cannot collide — the
display name stays day-only, and the id is what disambiguates. The
transcript-path slug replaces every `/` and `.` with `-`, the same rule
`.claude/tools/resolve_session.py`'s `slugify` encodes.

The rule generalizes: **a committed code block that invokes a CLI flag
is checkable against that CLI's `--help`** — check it at filing time,
not at wiring time.

The split is deliberate and matches the session kinds: **implementation**
sessions (`issue <n>` on a task) run one deterministic spec to completion and
are addressed by their Linear number; the **daily standing** session
(`schedule`) runs in the base repo, recurs daily, and is addressed by the day
they started. `architect` is a third kind and fits neither row — it takes a
worktree and is addressed by its Linear number like the first, and is idempotent
like the second.
