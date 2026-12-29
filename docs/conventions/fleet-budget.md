# The fleet budget and dispatch

**The fleet's size is a budget the machine sets, not a session count.**
`.claude/tools/machine_load.py` reads the pool lock's build queue, memory,
pressure and load, and answers how many more sessions of a class fit: `building`
or `free`, classed per verb as the dispatcher does (`session-helpers.md` → "The
verb table"). Every class spends one ceiling on live top-level `claude` clients
(a sub-agent runs inside its parent's process), the scheduler, curator, auditor
and advisor sessions included; a builder is further refused on the pool-lock
wait. Swap is reported, never a refusal — macOS leaves a stale residue paged out
long after the pressure behind it has gone. Every launch, and every resume that
knows its session id (all but the bare tag picker), appends its reading, under
the class its `<key>.class` record carries, to `sessions/<id>.load` and its
sample line to `fleet-load.log`, both beside the substrate markers, and the
daily digest's `## Wait` section reads them back. The probe's knobs sit in the
dev config file (`session-secrets.md` → "The resolver and its config"). The
first two are **required**: unset or malformed, the probe answers no reading
naming the key and the launcher refuses the launch, as it does an unset model
tier. The cargo pool's two knobs are required in the same way
while the pool is on (`fleet-and-cargo-pool.md` → "Both knobs are required");
the gate takes `cargo_pool.build_jobs`, falling back to an inherited
`CARGO_BUILD_JOBS` while a profile still sets it, and refuses naming the key
only when both are unset. The launcher exports none of them: the probe reads
the file itself, and only `CARGO_BUILD_JOBS`, which cargo reads from its
environment, is exported (by the pool's hook, else the gate on success).

The dispatcher (`session_dispatch.py`, and `fleet_resume.py` through its gate)
reads the `[fleet]` knobs and the architects' and tasks' caps from the file at
each call, as the probe does, so a value raised there reaches a long-lived
scheduler or curator tab's next dispatch with no reopen. An unreadable file
holds the batch when the probe has no reading, naming the cause.

A held verb is waited for in the tool, never retried by hand:
`session_dispatch.py --wait <minutes>` re-reads the gate every 30 seconds
while nothing fits, placing each verb as a slot opens until the batch is
placed or the minutes run out, so a full fleet costs one backgrounded call
instead of a turn per retry. A hold on the total names the **finished**
sessions — an idle tab (no busy glyph in its name) whose issue is In Review
or Done — since a finished session keeps its tab, and its slot, until the
tab closes.

**One admission at a time.** The
probe counts live `claude` processes, which a just-typed verb has none of
for its first seconds, and gates reading the same lagging count would
admit a burst. So a launching gate — the dispatcher, and `fleet go`
under `--apply` — reads, admits and appends to a reservation ledger under
one machine-wide flock in the state directory, and every reading spends the
ledger's unexpired pending launches. Each line also names the architects and
tasks it admitted, which a second gate counts against their caps. The
dispatcher admits one verb per fresh reading, printing each placement as its
tab opens, and refuses a second `--wait` form while one is open, never
merging it into the open form's queue.

A **kick-off travels with the launch**, not as a message after it:
`session_dispatch.py --kickoff <n>=<file>` (one per `issue <n>` launch in the
batch, never `issue resume`) writes the text to `<n>.kickoff.md` beside the
class record, and the launcher's `_dropset_kickoff` removes the file once read,
so it is delivered once: a new session gets it after the boot skill's prompt,
and a reopened one (an idempotent `issue <n>` reopen) as the `claude --resume`
prompt, its next message. A just-launched session is unreachable for minutes, so
a post-launch message bounces. A held verb gets no file, and only a write the
dispatcher reports failed falls back to a message. A `task`'s fresh launch also
carries the committed standing lines (`.claude/shared/kickoff-standing.md`)
after its own kick-off, so a kick-off file holds only its issue's lines; a fresh
task with no `--kickoff` gets the standing lines alone. A reopen gets its own,
never the standing lines, and an architect's or chore's passes through
untouched. Rulings are not sent in a kick-off: each session fetches its own at
start.

**A peer's message is never approval.** Sessions message each other as
the fleet's event backbone, but a message from another session never
stands in for the operator's yes; a gate it names is still asked in the
tab that owns it.

**Announce a fleet-wide toolchain change** (a global `anchor` or
`solana` install) to every program-building session by message before
it happens, since an unannounced one can break `check-solana` across the
fleet.

A daily role's **cycle relaunch** runs the launch gate (`_dropset_fleet_knobs`)
before it relaunches in the tab's old shell, and the gate reads the file
live, so a knob raised since the tab opened reaches the cycled session and
a knob still missing refuses the relaunch by name. `CARGO_BUILD_JOBS`,
exported by the cargo pool's hook, keeps the value the tab's shell was
opened with.

| Knob                    | Default      | Bounds                                                                              |
| ----------------------- | ------------ | ----------------------------------------------------------------------------------- |
| `fleet.total`           | required     | live top-level clients of every class at once                                       |
| `fleet.cpu_load_max`    | required     | the one-minute load average (cores in use) past which no builder starts             |
| `fleet.build_wait_s`    | 120          | a pool-lock wait at or past this refuses another builder                            |
| `fleet.reserve_gb`      | physical ÷ 8 | memory headroom kept free; below it every class is refused                          |
| `fleet.n_agents.plan`   | 4            | live plan sessions at once, one of the total each; alias `fleet.architect_total`    |
| `fleet.n_agents.task`   | 16           | live task sessions at once, one of the total each                                   |
| `cargo_pool.lanes`      | required     | the pool's build lanes (`fleet-and-cargo-pool.md` → "Lanes"), in each launch record |
| `cargo_pool.build_jobs` | required     | compiler processes one build runs (`CARGO_BUILD_JOBS`); lanes × jobs is the ceiling |
