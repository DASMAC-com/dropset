<!-- cspell:word repoint -->

# iTerm2 integration: manual setup and deploying

The one-time setup of the tab-color integration
([`iterm-integration.md`](iterm-integration.md) → "What the tab signals"):
the iTerm2 preferences no commit can carry, and the global deploy into
`~/.claude`. Its hook wiring is that doc's "Wiring the hooks".

## iTerm2 manual setup (can't be committed)

Some of this lives only in iTerm2's own preferences:

- **The attend shortcut.** Prefs → Keys → Key Bindings → add a binding whose
  action is **Run Coprocess…**, pointing at the **absolute path** of
  `iterm-attend.sh` in your deployed scripts dir (e.g.
  `~/.claude/scripts/iterm-attend.sh`). (A coprocess inherits
  `$ITERM_SESSION_ID`, which is why the attend script can resolve its tty from
  the registration in `session-secrets.md` → "Session→tty registration".) **This
  binding is a stored absolute path, so renaming or moving the script silently
  breaks it** — a coprocess aimed at a missing file throws an error on the
  keypress. If you migrated from an earlier script family (see "Deploying to
  `~/.claude`" below), **repoint this binding** to the new `iterm-attend.sh`; it
  is not updated by copying the new scripts in.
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

## Deploying to `~/.claude` (and migrating the script family)

The project wiring uses `$CLAUDE_PROJECT_DIR`, which resolves to the active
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

**The deploy is a pointer, the same shape as `init.zsh`.** The local config
holds only a link and the code is whatever the base checkout's `main` has, so a
fast-forward (which the startup pass does) *is* the deploy. A copy drifts: it
keeps running behind `main`, so a merged fix never reaches it. `--apply` moves
each copy into a timestamped `.pre-symlink-<stamp>/` backup beside it rather
than deleting it. It links `iterm-reorder.py` into iTerm2's `AutoLaunch/` folder
too, where that folder exists (the reorderer needs iTerm2's **Python Runtime** —
Scripts → Manage → Install Python Runtime — and the API enabled; it finds the
palette through the link, since it resolves its own path). The reorderer runs
**through the link** whether started from Scripts → AutoLaunch or auto-launched
by iTerm2 at startup; either way it starts from the AutoLaunch path, which
resolves into the checkout. So no launcher stub is needed, and a restart brings
it back unattended. Never fall back to a copy — that is the drift
`make hook-wiring` reports. Where the deploy directory is itself a link into the
checkout, every target reads `is-source` and is left untouched, since it already
runs the committed code.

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
   so parallel matchers are a race.
1. **Hook changes load only in a new session** — the running session
   keeps the old wiring until you start a fresh one.
1. **Repoint the attend key binding.** The Cmd-Shift-A "Run Coprocess"
   binding stores an **absolute script path** in iTerm2's prefs; a
   rename leaves it aimed at the deleted script, so the keypress throws
   a coprocess error until you repoint it (see "The attend shortcut"
   above). Copying the new scripts does **not** fix it.
