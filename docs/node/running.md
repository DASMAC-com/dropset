# Running the node

## What it prints

The node logs to standard output, one JSON object per line, and writes no log
line to a file; its two files are the pid file ("The pid file") and the health
file ("The health check"). Standard error carries only the settings errors of a
bad environment, before any log line, with exit status 2, and the usage line
refusing a command line it does not know, with exit status 3. The `db revert`,
`db status` and `health` commands are not the running node: each prints plain
text, `db revert` and `db status` writing their usage and database errors to
standard error ("The database"), `health` its one line to standard output ("The
health check").

- The fields come in a fixed order: `ts`, the time of the event (UTC,
  RFC 3339, six decimal places, `Z`, so lines sort as text); `level`
  (`info`, `warn` or `error`); `msg`, the line's name in lower-case
  words; then the line's own fields as tabled below. A field added later
  goes last, and a field with nothing to say is left out, never `null`.
- Field names are lower-case with underscores, a number carrying its
  unit in its name (`_ms`, `_secs`, `_bytes`). Values are strings, whole
  numbers, booleans, lists of strings, or one flat object of whole
  numbers. Free text is cut to 1,000 characters and a list to 50
  entries, ending in `…` when cut.
- A line is written whole, in one write, so two never mix. A failed
  write loses that line and the node runs on; the next line starts on a
  line of its own, after any fragment the failed one left. A line asked
  for from inside a write on the same thread (the panic hook's, for a
  panic in the logger itself) is dropped, so it can neither deadlock nor
  report as fatal a panic the logger catches.

| Line                         | Level | Fields, in order                                             | When                                                            |
| ---------------------------- | ----- | ------------------------------------------------------------ | --------------------------------------------------------------- |
| `started`                    | info  | `version`, `build`, `pid`, `workers`                         | once setup is over                                              |
| `setting`                    | info  | `name`, `value`, `hosts`, `from`                             | after `started`, one per setting, in name order                 |
| `setting unused`             | warn  | `name`                                                       | at a manifest load, one per RPC list it does not name           |
| `heartbeat`                  | info  | the fields below                                             | from beat 0, at each heartbeat interval                         |
| `stopping`                   | info  | `signal`                                                     | on the first SIGTERM or SIGINT                                  |
| `shutdown stage overran`     | warn  | `stage`, `tasks`, `deadline_ms`                              | a stop stage passed its deadline                                |
| `pid file failed`            | warn  | `path`, `error`                                              | just after `started`, if the pid file was not written           |
| `pid file removal failed`    | warn  | `path`, `error`                                              | just before `shutting down`, if it could not be removed         |
| `shutting down`              | info  | `records_unwritten`                                          | the last line of a clean stop                                   |
| `fatal`                      | error | `error`, `location`, `exit_code`                             | the last line of a failed run                                   |
| `stop already in progress`   | info  | `stage`, `remaining_ms`                                      | a second stop signal during the stop                            |
| `health file failed`         | warn  | `path`, `error`                                              | a write failed, at the first or after one that worked           |
| `storage down`               | error | `error`, `since`                                             | storage goes down ("The storage signal")                        |
| `storage up`                 | info  | `down_secs`                                                  | storage goes up ("The storage signal")                          |
| `records dropped`            | error | `dropped_raw`, `dropped_kept`, `first_seq`                   | once per run of drops ("The records")                           |
| `batch rejected`             | error | `records`, `first_seq`, `last_seq`, `error`                  | the first rejected batch since a clear ("The writer")           |
| `records gap closed`         | warn  | the gap's seven fields                                       | a stored gap record is cleared ("The records")                  |
| `manifest row left out`      | warn  | `table`, `key`                                               | at a manifest load ("The manifest in memory")                   |
| `market`                     | info  | `id`, `base_decimals`, `quote_decimals`, `address` on a pool | at a manifest load, one per market that is on                   |
| `manifest loaded`            | info  | `rev`, `chains`, `venues`, `markets`; warn at 0 markets      | at a manifest load, after the `market` lines                    |
| `manifest refused`           | error | `rev` when the database was read, `errors`                   | a load gave no manifest ("The manifest in memory")              |
| `market status`              | info  | the fields below; warn when the new status is excluded       | a market's status changes ("The state store")                   |
| `task stop overran`          | warn  | `task`, `deadline_ms`                                        | a task a plan stopped was aborted ("The supervisor")            |
| `task failed`                | error | `task`, `error_kind`, `error`, `failures`, `restart_in_ms`   | a task failed and will be restarted                             |
| `task panicked`              | error | `task`, `location`, `message`, `failures`, `restart_in_ms`   | a task ended in a panic, even one told to stop                  |
| `task restarted`             | info  | `task`, `failures`                                           | a failed or panicked task is started again                      |
| `task parked`                | error | `task`, `error_kind`, `error`, `failures`                    | a `config` or `auth` error parks a running task                 |
| `task finished`              | info  | `task`                                                       | a run-once task ended without an error                          |
| `heartbeat venue`            | info  | the fields in "The venue lines and falling behind"           | each beat, one per venue, after `heartbeat`                     |
| `falling behind`             | warn  | `cause`, then `venue` and `lag_ms_p99`, or `queue_bytes`     | a venue or the queue starts running late ("The heartbeat")      |
| `caught up`                  | info  | as `falling behind`; `lag_ms_p99` left out with no update    | the first beat where that has ended ("The heartbeat")           |
| `migration refused`          | error | `error`                                                      | setup's migration failed, just before `fatal`                   |
| `retention day made`         | info  | `day`                                                        | a retention run made a day's partition ("The database")         |
| `retention day dropped`      | info  | `day`                                                        | a retention run dropped a day every venue let go of             |
| `retention rows deleted`     | info  | `day`, `rows`                                                | a retention run deleted the rows of a day's released venues     |
| `retention deferred`         | warn  | `day`, `error`                                               | a day's drop or delete gave up; the next run tries again        |
| `retention refused`          | warn  | `rules`, `error`                                             | a retention run found a refused rule, deleting nothing under it |
| `manifest reloaded`          | info  | `rev`, `from_rev`, four task lists, `fees`, `retention`      | a reload loaded ("The reload")                                  |
| `manifest reload refused`    | error | `running_rev`, `rev` when the database was read, `errors`    | a reload gave no manifest ("The reload")                        |
| `ingest task not built`      | warn  | `task`                                                       | at a manifest load, one per task with no adapter or Geyser list |
| `chain stream connected`     | info  | `chain`, `host`                                              | a chain's Geyser stream delivered its first slot                |
| `chain stream lost`          | warn  | `chain`, `host`, `cause`                                     | a connected stream ended                                        |
| `chain stream stalled`       | warn  | `chain`, `host`, `stall_ms`                                  | a connected stream ended for want of a slot                     |
| `chain failover`             | warn  | `chain`, `detail`, `error`                                   | the Geyser cursor moved                                         |
| `chain subscription changed` | info  | `chain`, `subscribers`, `accounts`, `mentions`               | the request was sent again                                      |
| `chain subscription ended`   | warn  | `chain`, `subscriber`, `cause`, `error`                      | one subscription ended alone                                    |
| `chain subscription refused` | error | `chain`, `host`, then the counts above                       | the provider refused the request                                |
| `chain update unrouted`      | warn  | `chain`, `host`                                              | an update named no subscriber                                   |
| `chain backup checked`       | info  | `chain`, `host`, `backup`, `slots`, `median_us`, `p99_us`    | a check of the second entry                                     |
| `chain backup check failed`  | warn  | `chain`, `backup`, `error`                                   | that check failed                                               |
| `heartbeat chain`            | info  | the fields in `solana.md`                                    | each beat, one per chain stream                                 |

- `version` is the crate version; `build` is the full git commit SHA the
  binary was built from, baked in at compile time from the
  `DROPSET_NODE_BUILD` environment variable, or `unknown` when that is
  absent or empty; `pid` is the process id; `workers` is the async
  runtime's worker threads, `DROPSET_NODE_WORKER_THREADS`.
- `setting`'s `name` is the variable's full name, and `from` is `default` or
  `set`, a secret's `set` or `unset`. `value` is the value as text, left out for
  a secret and an RPC list; `hosts` is only an RPC list's, each entry's HTTP
  host in order, with its port when not the default, and no scheme, path or key.
  `AWS_REGION` gets a line only when the IAM login is chosen. `setting unused`
  names an RPC list whose chain the manifest does not have, likely a mistyped
  name.
- `stopping`'s `signal` is `SIGTERM` or `SIGINT`. `shutting down` is
  written once the stop stages have run, and the process then exits
  with success. Any other exit is a failure, without `shutting down`.
- `fatal` is the last line of a failed run, which exits with its
  `exit_code`. Its `error` is the node's own wording naming the step
  that failed, never a library's or the system's text. `location`
  (`file:line:column`) is only on the panic hook's line, for a panic
  outside every task.
- `migration refused` carries the database error's text as `error`, which
  names the host and user and never a secret ("The database"); the
  `fatal` after it exits 2.
- The retention lines' `day` is a UTC date, `2026-12-17`. `rows` is the count
  deleted from that day. `retention deferred` carries the database's text for
  the lock wait or statement limit that ran out. `retention refused` names the
  rules it found refused as their venue, or `*` for the rules with no venue,
  and carries the first refusal as `error`, as `manifest refused` prints one.
- The two pid file lines and `health file failed` carry the file's
  `path` and the system's text for the failure as `error`, which names
  no secret ("The pid file", "The health check").
- `market status` carries `market`, `venue`, `status` (`syncing`, `live` or
  `excluded`), `reason` (the reason's name, only when excluded), `previous`
  (the status before, without its reason, so a change of reason alone reads
  `excluded` again) and `previous_secs` (how long the status before lasted, in
  whole seconds). A market's first state writes none.
- The supervisor's five lines after `task stop overran` name the task
  as `task` (`<kind>:<name>`, `ingest:kraken`). `error_kind` is
  `config`, `auth`, `failed` or `returned` (a task that ended with no
  error and without being told to stop); `error` is the error's own
  text, scrubbed, left out for `returned`; `failures` is the failures in
  a row, this one included, the same count on the `task restarted` line
  after it; `restart_in_ms` is the wait before the restart, left out on
  a `task panicked` line while the node stops. `location` is the panic's
  `file:line:column` and `message` its text, scrubbed and cut to 300
  characters with no `…`. Until the log scrubber exists, the scrub keeps
  nothing, so `error` and `message` are left out of every line.
- A line whose event does not exist yet is listed, with its fixture, and first
  written by the build that creates the event. The writer's loop writes the two
  storage lines, `batch rejected` and `records gap closed`, though the one
  record sent yet is stage 3's `Node Stopped` ("Signals, the stop and the exit
  codes"). `records dropped` carries the run's two counts and its first `seq`
  as the line is written, `batch rejected` the batch's record count, its first
  and last `seq` and the sink's text, and `records gap closed` the closed gap's
  `dropped_raw`, `dropped_kept`, `dropped_bytes`, `first_seq`, `last_seq`,
  `from` and `to`, the two times written like `ts`. The node already writes
  `shutdown stage overran` and `stop already in progress`, but each needs a task
  that holds the stop up, and the one registered task, the writer, does so only
  while the store is down.

The table is held to the node's list of lines by a test. Every line also
has a fixture under `node/src/logger/fixtures/`.

## The pid file

The node writes its process id to `dropset-node.pid` in its run
directory (`DROPSET_NODE_RUN_DIR`, `/tmp` by default), so a command can
signal the running node without assuming it is process 1. The file
holds the id in decimal and a newline, nothing else, so
`kill -TERM "$(cat …)"` reaches it.

- It is written once, after the signal handlers are installed and before
  `started`, to a temporary file beside it that is renamed over, so a
  reader never sees half a number. A file already there is overwritten
  whatever it holds; the node never refuses to start because of it.
- The node holds an exclusive lock on the file for its life, the standard
  library's file lock, taken on the temporary file before its text and
  carried through the rename. The system drops it however the node dies,
  so a file nobody holds the lock on names no live node, though its
  process id may since be a stranger's. The file is made new with mode
  `0600`, so no other user can open it to take that lock.
- A failure to write it or to take the lock is one `pid file failed` line
  just after `started`, and a failure to remove it one
  `pid file removal failed` line; neither changes anything else, and a
  node that could not write the file runs on without one.
- A clean stop removes it just before `shutting down`, and only if it
  still holds this node's id: a second node started in the same
  directory will have overwritten it, and the first leaves that file
  alone. The check and the removal are two steps, so a second node
  writing in the instant between them loses its file.
- A fatal exit, a panic, or a signal the node does not catch (`SIGKILL`)
  leaves it in place, stale until the next start overwrites it.
- No other command writes or removes it; `dropset-node reload` and the changing
  `manifest` commands read it.
- The host must give a run directory that exists, is writable by the
  node's user (uid 10001 in the image) and is not shared with another
  container: two containerized nodes are each process 1, so they would
  take each other's file for their own.

`dropset-node reload` asks the running node to reload its manifest. It reads
`DROPSET_NODE_RUN_DIR` and nothing else, as `health` does: no database and no
other setting, and a bad value prints the settings error on standard error and
exits 2. It opens the pid file without following a link, tries the node's lock,
shared so two reloads at once never take each other for the node, and sends
SIGHUP only when the node holds it, so a stale file is not signalled, nor a link
or anything but a regular file. In a shared run directory such as the `/tmp`
default another user could plant and lock a file, so a held file's owner must
match: a caller other than root signals only through a file of its own, and
root, which an exec into the container may run as, signals only a process owned
by the file's owner (read from `/proc`) or through a file root owns. The one gap
left is a node exiting and its id reused in the instant between the check and
the signal. It never waits for the reload; what the node does on SIGHUP is in
"Signals, the stop and the exit codes".

| Exit | Stream          | Printed line                                                                   | When                                                                                                    |
| ---- | --------------- | ------------------------------------------------------------------------------ | ------------------------------------------------------------------------------------------------------- |
| `0`  | standard output | `dropset-node reload: signalled the node, pid <n>`                             | the node held the lock and the signal was sent                                                          |
| `0`  | standard output | `dropset-node reload: no running node; the manifest is read at the next start` | no file, a link or not a regular file, not a process id, a file nobody holds, or the process gone since |
| `5`  | standard error  | `dropset-node reload: could not signal the node, pid <n>: <reason>`            | nothing sent: the held file's owner does not match, the lock could not be tried, or the signal refused  |
| `5`  | standard error  | `dropset-node reload: could not signal the node: <reason>`                     | the file is there but could not be opened, such as one this user may not read                           |

Run it locally with the two required database variables and a password
set; Ctrl-C stops it:

```sh
DROPSET_NODE_DB_HOST=localhost DROPSET_NODE_DB_NAME=dropset \
  DROPSET_NODE_DB_PASSWORD=x cargo run -p dropset-node
```

Or with no database, which runs no migration, the empty manifest and no
`record` module (`settings.md`, "Settings"):

```sh
DROPSET_NODE_DB_MODE=none cargo run -p dropset-node
```

## The health check

A container host cannot read the heartbeat line; it can only run a
command and read its exit code. So the supervisor's loop rewrites
`dropset-node.alive` in the run directory every 10 seconds, and
`dropset-node health` reads it.

The file is one JSON object on one line, for example
`{"ts":1796288400,"n":42,"max_age_secs":30}`: `ts` is when it was
written (Unix time, whole seconds, wall clock), `n` the number of the
last heartbeat logged, and `max_age_secs` how old it may be and still
count as healthy, always 30.

- It is written on its own timer, in the loop's timer arm beside the
  heartbeat's, never by a task or another thread. The first write
  follows beat 0's line; each next one comes 10 seconds after the
  previous, with no catch-up after a late one. When a beat and a write
  fall due together, the beat is written first.
  `DROPSET_NODE_HEARTBEAT_SECS` does not move it; 10 and 30 seconds are
  constants, not settings.
- It is replaced whole: written to `dropset-node.alive.tmp` beside it
  and renamed over. A `.tmp` left by a killed node is overwritten.
  Nothing is forced to disk.
- It is not rewritten once `stopping` is logged, and is left in place at
  exit: only the pid file is removed.
- A failed write is one `health file failed` warning, at the first write
  or after one that worked, never repeated while writes keep failing,
  with no line when they work again. The node tries again every 10
  seconds and never stops itself over it.

`dropset-node health` reads the file, prints one line on standard output
and exits. It loads none of the node's settings, starts no async
runtime and opens no connection: it reads `DROPSET_NODE_RUN_DIR` (`/tmp`
by default) and nothing else, so it answers with every required setting
unset. With no argument the node runs; with exactly `health` the check
runs; anything else that is not a `db revert` or `db status` line ("The
database") is one usage line on standard error, exit 3, and no node
starts.

| Exit | Printed line                                              | When                                                        |
| ---- | --------------------------------------------------------- | ----------------------------------------------------------- |
| `0`  | `healthy: beat 42, 12s ago`                               | present, valid, its age (`now − ts`) at most `max_age_secs` |
| `1`  | `unhealthy: stale: beat 42, 200s ago, allowed 30s`        | older than `max_age_secs`                                   |
| `1`  | `unhealthy: missing: /tmp/dropset-node.alive`             | no file                                                     |
| `1`  | `unhealthy: unreadable: /tmp/dropset-node.alive: <error>` | it cannot be opened or read                                 |
| `1`  | `unhealthy: invalid: /tmp/dropset-node.alive`             | not as below                                                |
| `1`  | `unhealthy: setting: <error>`                             | `DROPSET_NODE_RUN_DIR` is set but empty or not UTF-8        |

A `ts` in the future counts as age 0. The check reads at most 4 KB, and
a larger file is invalid; so is anything but one JSON object, a field
missing or not a whole number of zero or more, or a `max_age_secs` of 0.
Extra fields are ignored. The check itself exits only 0 or 1.

What a healthy answer proves: within the last 30 seconds the
supervisor's loop turned and wrote the file, and the loop is not stuck
writing a heartbeat line. The worker threads are what make the loop's
timers fire, so with all of them blocked no write is made. It does not
prove that any venue is connected, any market is live, any one task is
not stuck, or storage is up.

The check acts only where the node runs as a service (on AWS, a service
of one node on Fargate), which replaces a node that fails it; plain
Docker and compose only mark the node unhealthy. With the host checking
every 60 seconds and 3 failures in a row, a stuck node is replaced in
roughly 3 to 4 minutes. If the run directory cannot be written, a
working node is restarted every few minutes; the `health file failed`
line is how to find the cause.

## The heartbeat

The supervisor's own loop writes the heartbeat, in its timer arm;
it is not a task. Beat 0 is the loop's first act, right after the start
lines, and each next one comes `DROPSET_NODE_HEARTBEAT_SECS` after the
previous was written: a late beat is never followed by a short one, and
the timer never fires twice to catch up, so `n` rises by exactly one. A
node stopped before `started` writes no beat, and none is written after
`stopping`. Gathering the numbers reads counters and never waits, but
for the venue lines' byte totals ("The venue lines and falling
behind"). The
worker threads are what make the loop's timer fire, so with all of them
blocked no beat is written.

| Field                        | Meaning                                                        |
| ---------------------------- | -------------------------------------------------------------- |
| `n`                          | the beat's number, from 0                                      |
| `uptime_secs`                | whole seconds since `started`, rounded down                    |
| `interval_ms`                | milliseconds since the previous beat, or `started`             |
| `tasks`                      | `running`, `backoff` and `parked`, always all three            |
| `restarts`                   | restarts made since the previous beat                          |
| `restarts_total`             | restarts made since start                                      |
| `storage`                    | `up` or `down`, the storage signal now                         |
| `storage_down_secs`          | whole seconds since storage went down; left out when up        |
| `queue_bytes`                | the record queue's byte count now: everything not yet stored   |
| `records_dropped`            | records dropped since the previous beat, every kind and source |
| `records_dropped_total`      | records dropped since start                                    |
| `records_dropped_kept`       | of those, the kept-for-good kinds, since the previous beat     |
| `records_dropped_kept_total` | the kept-for-good kinds dropped since start                    |
| `batches`                    | batches the sink accepted since the previous beat              |
| `records_written`            | records in those batches                                       |
| `write_ms_p99`               | the p99 time of writes since the previous beat; none: left out |
| `manifest_rev`               | the running manifest's revision                                |
| `manifest_refused_secs`      | whole seconds a reload refusal has stood; left out with none   |

The record figures are read off the queue with no lock: its byte count
and the two drop totals, which are never reset ("The records"). A
reading never has the kept total above the whole one, but with no lock
a drop can fall between the two reads, so for one beat
`records_dropped_kept` can exceed `records_dropped`; the next beat
evens it out. A
kept-for-good record is any but an exchange's raw message. There is no
capacity field; the bound is the `DROPSET_NODE_QUEUE_MB` setting's line.

The counting rule every later field follows: a count with no ending
covers the time since the previous beat, and one ending `_total` the
time since start; a count of 0 is printed. A figure over the interval
(`_p99`, `_max`) with nothing to measure is left out, never 0. Each part
of the node keeps only a running total that is never reset, and the
heartbeat prints the difference from what it last printed. Values are
whole numbers, one flat object of them, or a string from a short fixed
set; the line never carries a list, free text or anything that grows
with venues, markets or tasks. `uptime_secs` and `interval_ms` come from
a clock that never steps; `storage_down_secs` comes from the wall clock,
a step back reading as 0. A task told to stop counts as running. The
reload writes `manifest_rev` and the start of `manifest_refused_secs`
("The reload") to atomics the beat reads with no lock; a refusal
standing is left out once a reload has loaded, and the seconds come from
the clock that never steps.

### The venue lines and falling behind

Straight after each `heartbeat` line comes one `heartbeat venue` line per venue
instance, in the manifest's order, read from the load counters ("The load
counters") by `node/src/load/beat.rs`, the one taker of each venue's histograms.
Its fields follow the counting rule above: a venue with no update still gets its
line, with zero counts. Beat 0's lines carry zero counts and no percentile
whatever was recorded before them, though beat 0 still takes the histograms and
keeps the totals, so beat 1 covers only the time since beat 0. The node watches
every venue the running manifest holds, whose counters the state store keeps.
After a reload that loads, the next beat follows its venues
(`docs/node/manifest.md`, "The reload"): a new venue has its line from that
beat, its counts since the reload; a removed one has none, and when added back
carries on from what it last printed. No adapter publishes yet, so every market
stays `syncing`, as the store first records it, and each line has no updates,
resyncs or percentiles.

| Field              | Meaning                                                        |
| ------------------ | -------------------------------------------------------------- |
| `n`                | the beat's number, the `heartbeat` line's                      |
| `venue`            | the venue instance's id                                        |
| `live`             | the venue's markets live now                                   |
| `syncing`          | the venue's markets syncing now                                |
| `excluded`         | the venue's markets excluded now                               |
| `updates`          | live copies published since the previous beat                  |
| `lag_ms_p99`       | the update lag's p99, whole ms rounded up; no update: left out |
| `venue_lag_ms_p99` | the venue lag's p99, likewise; nothing measured: left out      |
| `resyncs`          | changes into syncing since the previous beat                   |
| `bytes_recorded`   | bytes of its records the sink accepted since the previous beat |

The three status counts are read one by one, so a market changing
status meanwhile can be counted twice or not at all for that beat.
`bytes_recorded` comes from the writer's per-venue totals, copied out
from behind the lock the writer takes once per accepted batch; with no
venue watched it is not read.

After the venue lines, the loop judges two conditions, never on beat 0.
A venue is **falling behind** while its line's `lag_ms_p99` is over 250,
a fixed number and not a setting; a beat with no update ends it. The
**queue** is falling behind while `queue_bytes` is over half of the
`DROPSET_NODE_QUEUE_MB` bound. Each start is one `falling behind` line
(warn) and each end one `caught up` (info), the venues' in their order
and then the queue's; nothing is written while a condition continues,
and nothing sheds load. A dropped record is not falling behind. Their
`cause` is `lag` or `queue`; `venue` and `lag_ms_p99`, the figure the
venue line of the same beat carries, come only with `lag`, and
`queue_bytes` only with `queue`. A venue that stops publishing reads as
caught up: its stall shows as `updates` 0 beside `live` above 0.
