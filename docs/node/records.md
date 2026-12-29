# The records and the database

## The records

`node/src/records/` holds what the node sends to storage and the queue it goes
down. Setup builds the queue and the writer takes from it ("The writer"); the
sampler sends its samples, and the stop its `Node Stopped`.

- **The stamp** wraps each record as a `Stamped`. The sender sets `run` to the
  run's start, the same on every record of a run, and `seq` from 1 in each run,
  one higher per send. `(run, seq)` is a stored record's unique key. Setup
  reads the clock once for `run`, and the storage signal starts at that same
  moment.
- **The kinds** are `Node` (started or stopped, with the crate's version and the
  build commit, both filled from the binary by `Record::node`); `Status` (a
  market's new status and the one before it, `None` on its first in a run);
  `Raw` (one message exactly as the venue sent it, with no field saying whether
  the venue is an exchange or a chain); `Sample` (a copy of one live market
  taken by the sampler: `at` when it took it, the copy's own `received` and
  `venue_time`, its label and the two tokens' decimals, and a `body` of one of
  two shapes, `Book` with the price decimals and the snapshot's bid and ask
  lists, or `Pool` with the live pool snapshot, which carries its kind; the
  level lists and the pool are shared and not copied, and two pool bodies are
  equal only when they share one copy); `Print` (one trade, `side` the taker's,
  with no fee field); `Gap` (one per run of drops: exchange raw messages lost,
  every other record lost, the bytes, and the first and last `seq` and times);
  `TaskState` (below); and `FeeRate` (below). The market and venue ids, the
  level type, the fee rate and the pool snapshot are the model's.
- **A new kind goes live in order**: its table, then the sink's insert, then its
  sender. No kind's sender is wired into the node's start before its table and
  the insert exist. The change that makes the insert live wires the sender too,
  as the task-state record's did. A design that adds a kind states the order in
  which its producer, table and insert go live.
- **A task-state record** is built by the sender `QueueTaskState`
  (`node_log.rs`) from the supervisor's loop's hand-off, once for every row of
  its state table, the first `running` included, and kept for good. Setup wires
  it into the supervisor's effects. It carries the task's id and kind, the state
  before (`None` for a task just added) and after, the failures in a row after
  the change, and `at`, one read of the wall clock at the change. `failure` is
  set exactly when a running task goes to backoff or parked: `config`, `auth`,
  `failed` or `returned`, the supervisor's error kinds, or `panicked`. `error`
  is a returned error's text, scrubbed then cut to 300 characters, or a panic's
  message as the hook kept it, and is `None` when nothing is kept (every time
  while the scrubber is a stub). `location` is where a task panicked,
  `file:line:column`, not scrubbed, cut to 500 characters as its column holds.
  Both texts are rid of any NUL character, which a PostgreSQL `TEXT` refuses. An
  ending after a stop is `stopped` with none of the three. The sender scrubs
  before it builds the record, so no raw text enters the queue, and the loop's
  hand-off never prints that text. A full queue drops it as `dropped_kept`. Once
  the stop has closed the queue (stage 3, before the writer stops), the sender
  lets it go with no `seq`, no drop and no line
  (`RecordSender::send_while_open`): the writer's own stop record, which nothing
  could store, would otherwise write `records dropped` on every stop, after a
  `fatal` line too. That rule is provisional, until the records design settles
  the case. The Postgres sink stores it in `record_task_state` ("The database").
- **A fee rate record** is the taker fee rate an exchange says it charges on a
  market, never a fee paid: the `market`, the `rate` as the exchange reported
  it, and `at`, the node's clock when the answer arrived. It is never a hand-set
  fee, so it has no source field, and it carries no fee token or rounding, which
  the code fixes per exchange. It has no table, insert or sender yet.
- **The size** (`Record::size`) is the size of `Stamped` plus the length of
  everything the record holds on the heap: the raw bytes, each level list (its
  length times the size of `Level`), a pool sample's snapshot (its size, then
  its market text, boxed pool account, held-array list and each present array),
  each string and each id's text. It counts lengths, not what the allocator set
  aside, and counts a shared part in full. It is a `match` with no wildcard arm,
  so a new kind does not compile without a size.
- **The queue** is one unbounded channel for every kind, plus one count of the
  bytes in it, which is the bound: `DROPSET_NODE_QUEUE_MB`, in bytes as `size`
  counts them. Each entry carries its size, so the number added to the count is
  the number later taken off. Bytes leave the count when the sink has accepted
  the batch holding the record, not when the writer takes it off the queue.
  The count is read with no lock. Setup holds the receiving end for the run.
- **The sender** (`RecordSender::send`) never waits and returns nothing. It
  measures the size, then, under one standard mutex, takes the next `seq`,
  tests the count, and either adds the size and pushes the record or drops it.
  The queue's order is therefore `seq` order, and a drop still uses up a
  `seq`. A sender is built for one task with that task's venue kind. An
  exchange's raw message is accepted only while the count plus its size is at
  most 90 percent of the bound. Every other record, a chain's raw events
  included, is accepted up to 100 percent. A send that finds the receiving end
  gone is a drop. The sender never prints a record, and a queued entry's
  `Debug` shows its `seq` and size, never the record.
- **A drop** is noted in the open run of drops, under the same lock. It counts
  the drop in `dropped_raw` (an exchange raw message) or `dropped_kept`
  (anything else) and adds its bytes; the run's `first_seq` and `last_seq` are
  the lowest and highest `seq` dropped, `from` the earliest drop time and `to`
  the last drop's, so a wall clock stepped back delays no gap. Two totals beside
  the run, records dropped and those of them kept for good, are never reset and
  are read by the heartbeat with no lock. The record's sender is told nothing.
  The first drop of a run writes one `records dropped` line, once the lock is
  let go; a later drop of the same run writes none.
- **A lost batch** (`RecordSender::batch_lost`) is the call, made through the
  writer's failure call the supervisor runs, for a batch the writer had in
  hand when it failed: its bytes come off the count and each record is noted
  as a drop by its own kind, size and `seq`, joining the same run. A raw
  message counts as `dropped_raw` only when the manifest's venue kind, which
  the writer's call passes, is an exchange. A gap record in the batch is
  passed over: it was never counted, and its run stays open for the next
  take.
- **A rejected batch** (`RecordSender::batch_rejected`) is the writer's call
  for a batch the sink refused, with the same accounting. The first since the
  last clear also writes `batch rejected`, after any `records dropped` it
  opened; a clear lets the next rejection write it again.
- **The gap** closes a run. A run has ended once it holds drops and none has
  been added for one second; `take_gap` then returns a stamped `Gap` record,
  and `take_gap_at_stop` returns it without waiting out the second, for the
  writer's last act at the stop. A gap takes the next `seq` under the lock,
  carries the run's `run`, and adds nothing to the byte count. Taking clears
  nothing: a gap never accepted leaves the run open, later drops join it, and
  the next take covers them all, so a long outage is one gap. Once the sink
  has accepted the gap, `gap_stored` clears what it carried and writes
  `records gap closed`; a drop noted after the take opens the next run, with
  its own `records dropped` line. Records between a gap's `first_seq` and
  `last_seq` may have been stored; its counts say how many were not.
- **A stored amount** goes to storage as a string of decimal digits
  (`amount_digits`), never a number, with the decimals it is read with on the
  same record, so the largest 128-bit amount survives.

## The database

`node/src/db/` opens the node's PostgreSQL database and migrates it. At start,
before the writer is registered and the pid file written, the node makes its
one opener and migrates, with no retry; a failure writes `migration refused`
and `fatal` and exits 2 before `started`. The same opener serves the manifest's
load ("The manifest in memory") and every connect of the writer's sink.

- **Opening.** The connect options are built field by field from the database
  settings; no connection URL is ever assembled. With a password set, the node
  logs in with it and uses TLS if the server offers it, without demanding it,
  since a local container offers none. With no password (always, on AWS) it logs
  in with a fresh IAM token per connection, from the AWS RDS crate's token
  generator, and TLS is required. The AWS config the token is signed with is
  loaded once, when the opener is made, so a reconnect does not reload it. The
  opener also holds the credentials it last fetched and signs each token with
  them until five minutes before they expire, so on AWS a connect calls the
  credential endpoint only when they near expiry; a failed fetch is not held. A
  refused connect keeps them, so credentials revoked early fail connects until
  that margin. The server's certificate is not verified and no certificate file
  is carried, so an attacker already inside the private network could pose as
  the database and capture a token, which works as a password for 15 minutes.
  The connect, token included, has 10 seconds; each statement has 10 seconds.
  The connection names itself `dropset-node`.
- **Secrets.** The token comes back as a secret and prints as
  redacted. Nothing in the module logs a token, a password or an AWS
  credential, and no database error's text names one; a test proves it
  for every error.
- **Migrations.** Each migration is a pair under `node/migrations/`,
  `NNNN_name.up.sql` and `NNNN_name.down.sql`, compiled into the
  binary. Migrating applies what is missing over one connection, each
  migration in its own transaction, with 60 seconds per statement. Two
  nodes migrating at once take turns on a lock: the second waits up to
  10 minutes, then finds nothing to do. A file whose first line is
  `-- no-transaction` runs outside that transaction, for a step that must
  commit before the next, such as a check added unvalidated and then validated
  without holding the table's exclusive lock. It is recorded only at its end,
  so it must be safe to run again from the top.
- **Refusals.** Migrating refuses, applying nothing, when the database is dirty,
  when an applied migration's file has changed, or when the database holds a
  migration the binary does not know. Every applied migration is checked before
  anything runs. The last names both versions and the line to run: "the
  database is at 7, this binary knows up to 6; run
  `dropset-node db revert --to 6` from the newer image". That line prints the
  plan; adding `--apply` runs it.
- **`dropset-node db revert --to <version>`** prints the plan and changes
  nothing: each applied migration above that version, newest first, with the
  full text of its down file, then a line saying nothing was changed. It does
  not even create the bookkeeping table. **`--apply`** after it runs those down
  files, newest first, each in its own transaction, prints one line per file it
  ran and the version the database now rests at, and exits. A down file that
  fails rolls back alone, so the database rests at that file's version, which
  the error names with the versions already reverted. A down file deletes
  whatever its up file added: reverting migration 1 drops the manifest.
- **The marked line.** A down file whose first line is the comment
  `-- revert: rows not restored` cannot give back the rows its up file removed;
  the plan prints a warning line for each one, and the seeded test compares
  only its schema, saying rows were not compared.
- **Seeds.** Every migration after the first ships a seed,
  `node/migrations/seeds/NNNN_name.seed.sql`: inserts valid for the schema
  just before that migration. They sit one directory down because SQLx reads
  every `.sql` file in `node/migrations/` as a migration. The seeded test
  migrates to the version before each one, loads its seed, records every
  table's columns, constraints, indexes, triggers and rows, goes up, comes down
  and compares, failing on any difference and naming the table. A column's type
  is compared with its length or precision, so a column widened from 32
  characters to 64 and never narrowed back fails. Functions, types and
  sequences outside a table are not compared. A missing seed fails naming the
  file to add; a seed that names no migration after the first, or inserts no
  row, fails naming itself.
- **`dropset-node db status`** prints one line: the database's highest applied
  version (0 for none), the highest this binary knows, and `match`,
  `database-behind` or `database-ahead`. It takes no lock and applies nothing.
  The deploy tool's revert keys on its exit status.
- **The `db` commands** never start the node and write no pid file. They read
  only the database variables, and `db revert` refuses like migrating does.
  Exit status: 0 on success (for `db status`, a match), 4 when `db status`
  finds the versions differ, 2 for bad settings, 3 for a command line they do
  not know, 1 for a database failure (`docs/node/writer.md`, "Signals, the stop
  and the exit codes"). The `manifest` commands load the same settings and read
  through the same opener ("The manifest commands", in `docs/node/manifest.md`).

Migration 1 creates the eight `manifest_` tables and their checks. All of the
manifest's SQL is in `node/src/manifest/store.rs`: the read, an insert and an
update for each of the seven tables, a delete for a fee or retention row, and
the change record, each taking the transaction its caller opened. A row's update
sets every column but its key and `created_at`; a fee's insert, and an update
that changes its `taker_ppb`, set its `created_at` to the time it was set. Each
change writes one `manifest_change` row:

- **`batch`**: one UUID per run, which the database makes.
- **`at`**: when the run's transaction began, the same for every record of a
  run.
- **`command`**: the subcommand as typed, such as `add-market`, `set-active` or
  `import`.
- **`tbl`** and **`row_key`**: the table's name without `manifest_`, and the
  row's key as validation spells it ("The manifest commands", in
  `docs/node/manifest.md`).
- **`before`** and **`after`**: the whole row as a JSON object keyed by column
  name, `created_at` left out, as `manifest list --json` prints it. An add has
  no `before`, a clear no `after`, a change both.
- **`build`**: the binary's build string, as the `started` line prints it.
- **`note`**: the caller's note, or unset.

A change that leaves a row as it was writes no record, so a run that changes
nothing leaves the revision, the highest `manifest_change.id`, where it was.

Migration 2 creates the four `record_` tables, which keep records for good; the
writer's `PostgresSink` fills them ("The sinks"):

- **`record_node`**: one row per start and stop of the node, with its event
  word, time, version and build.
- **`record_gap`**: one row per run of drops, with the raw, kept and byte
  counts dropped, the first and last sequence and the span of time.
- **`record_status`**: one row per change of a market's status, with its
  reason and the status and reason before it. Indexed on market and time,
  newest first.
- **`record_print`**: one row per trade at a venue, with the market's version
  (its three columns set together or not at all), the venue's time and the
  time received, the side, both amounts, their decimals and the venue's trade
  id. Indexed on market and time received, newest first. A trade id is not
  unique, since a venue can resend a trade.

Migration 3 creates the two raw tables, each holding one message per row
exactly as its venue sent it, with its venue, its market when it has one, the
time received and the bytes, compressed with `lz4`. They exist for looking
back and for replay; analysis reads the tables above, so these carry little
built for querying:

- **`record_raw_exchange`**: an exchange's messages, kept as long as the
  retention rules say. Partitioned by `received`, one partition per UTC day,
  `record_raw_exchange_YYYYMMDD`. Keyed by
  `(received, run, seq)`, since PostgreSQL needs the partition column in the
  key; a batch written twice carries the same `received`, so it still stores
  once. A block-range index on `received` is the one index beyond the key.
  There is no default partition, so a row for a day with no partition is
  refused; the sink answers it as not yet available for a day from today on.
  An earlier day the job never makes again, so the sink stores the rest of the
  batch without that day's raw rows and notes them as raw drops ("The sinks").
- **`record_raw_chain`**: a chain venue's events, kept for good, keyed by
  `(run, seq)` and indexed on market and time received.

Migration 4 creates **`record_task_state`**, kept for good: one row per
task-state record ("The records"), so a failing or parked task can be seen and
charted outside the log. A row holds the task's id and kind, the state before
(unset for a task just added) and after, the failure, error text and location
(each unset when the record has none), the failures in a row and `at`. An error
text is never empty. It is indexed on task and time, newest first, which serves
one task's history newest first and a task's state at a given time (its latest
row at or before it). The Postgres sink fills it (`writer.md`, "The sinks").

Migration 5 creates **`record_sample`**, kept for good: one row per sample, the
whole book or pool the node held for one market at one instant ("The records").
Once the exchange raw rows are let go, the samples are the only stored picture
of each book. A row holds the market, the version's three columns (always set),
`at`, `venue_time` (unset when the venue gives none), `received`, the base and
quote decimals, and:

- **`shape`**, a word naming the sample's shape: `book`, or `pool`, which
  migration 6 admits.
- **`kind`**, a word, unset on a book and the pool's kind on a pool; the one
  kind admitted is `whirlpool`, by migration 6. One check holds the two
  together: a book has no kind, and every other shape has one.
- **`body`**, one `JSONB` value under a check per shape. A book's is `format`
  (the number 1), `price_decimals` and the lists `bids` and `asks`, best first,
  each level a pair of price and size, both strings of digits: a price is 64
  bits unsigned, more than `BIGINT` holds, and a JSON number past 2^53 is
  misread by many readers. The check holds that both lists are arrays and the
  other two numbers. A pool's is an object carrying `format`, a whole number
  from 1, and what its kind adds, below.

**A Whirlpool's body**, format 1, holds what a quote reads of the copy
(`model.md`, "The model"), so a stored sample quotes again as the live one did.
`orca/snapshot/body.rs` holds the encoder and the decoder side by side. Every
whole number in it is a string of digits, but for `format` and the chain time
pair, which are JSON numbers:

- **`pool`**: `sqrt_price`, `tick_current_index`, `liquidity`, `tick_spacing`,
  `fee_tier_index_seed` (its two bytes as a little-endian number), `fee_rate`
  and `protocol_fee_rate`, and nothing else of the account. The decoder fills
  the rest with zeros, and a test proves the quote reads none of it.
- **`arrays`**: at most six, in the order held, each its `start` and a `state`,
  `present`, `absent` or `pending`. A present one lists its initialized ticks
  in `ticks`, each a pair of tick index and net liquidity, signed.
- **`oracle`**: null on a pool with no adaptive fee, else every field of the
  decoded oracle under its own name.
- **`transfer_fee_a`** and **`transfer_fee_b`**: null, or `fee_bps` and
  `max_fee` as chosen for `epoch` when the copy was built; the decoder does not
  choose again.
- **`epoch`**, **`base_is_a`** (a boolean), **`chain_time`** in whole seconds as
  the chain gave it, and **`chain_time_read`**, the node's clock in microseconds
  when it was read.

The check `whirlpool_body` holds the top-level keys and their JSON types, at
most six arrays, a known state on each and at most 88 ticks in a present one;
what lies inside them is left to the decoder. `format` rises when the encoding
changes, so old rows stay readable beside new ones, and a body of each format is
kept in the repo for a test to decode. The decoder refuses a kind or a format it
does not know by name, that row alone. Only tests call it until a reader exists.

Reverting migration 6 deletes the pool samples and keeps the books'.

The table refuses a shape or a kind it has no check for. Admitting one is a
later migration that adds its body check and replaces the named `shape_known`
and `kind_known` checks, rewriting no row. It is partitioned by `at`, one
partition per UTC day, `record_sample_YYYYMMDD`, keyed by `(at, run, seq)` and
with no default partition, as the exchange raw table is: a sample whose day has
no partition is answered as not yet available from today on and dropped before
it ("The sinks"). Two indexes go beyond the key: a block-range index on `at`
and an ordinary one on `(market, at)`, for a market's samples between two
times. Nothing more is built for readers: the read-only role reads it as it
reads every table.

The migrations make no day. The **retention job**, a supervised task
registered with the `record` module, runs at start and then once an hour, each
run on a connection of its own, closed after:

- **Days ahead.** It makes the exchange raw table's and the sample table's
  partitions for today and the next seven UTC days where no table of the day's
  name exists. Only the exchange raw table's day is logged, as
  `retention day made`.
- **The rules.** It reads `manifest_retention` itself each run and, for each
  exchange venue the manifest lists, works out the age at which its raw
  messages go, by the manifest's rules: a venue's own rows if it has any,
  otherwise the rows with no venue, never a mix. The rows with no venue also
  govern any venue the manifest does not list. Data of an age is governed by
  the row with the largest `after_days` not above it, age counted in UTC days
  from `received`; under `all` nothing goes, under `cuts` or `none` raw goes.
  With no row, nothing is deleted. A set of rules with a row the manifest's
  checks refuse (a hand edit) deletes nothing, and the job logs
  `retention refused`. A rule naming a chain venue, or a venue the manifest
  does not list, is always refused and holds no day back, since that venue has
  no exchange rows.
- **A day every venue has let go of** is dropped whole. It is first detached
  without blocking inserts (`DETACH PARTITION … CONCURRENTLY`), then dropped,
  each step waiting at most two seconds for a lock. A long read holds a drop
  back, but inserts never queue behind it. PostgreSQL starts no detach while
  another is pending, so a run finishes a pending detach first, and once a
  detach gives up, it starts no other.
- **A day only some venues have let go of** keeps its partition, and those
  venues' rows are deleted from it, once per set of venues: with no index on
  `venue` a delete reads the whole day, so a finished delete marks the day's
  table with its set, in the table's comment, and a run whose set matches the
  mark leaves the day unread. Any attached day not marked with its current set
  is owed a delete, so a run missed, a node down or a delete that gave up is
  caught up by the next run, and a rule change that changes the set deletes
  again once. Yesterday is deleted every run and never marked, since a late
  row may still reach it. Days from today on are only made.
- **A step that gives up**, on its lock wait or on the statement limit of five
  minutes (past the node's ordinary 10 seconds, since a delete reads a whole
  day), leaves its day as it stands, and `retention deferred` says so. The next
  run finishes a detach left pending and drops a day left detached. A pending
  detach the rules no longer ask for is finished, and the day left detached
  with its rows, never dropped and never attached again.
- **A run that fails** otherwise is the task's failure: the supervisor's
  ordinary backoff restarts it, and the node runs on.
- **Samples** are kept for good: no sample day is dropped, and `cuts_every_secs`
  is read and not acted on, so samples are not thinned.

Every record table is keyed by `(run, seq)`, the exchange raw table with
`received` before them and the sample table with `at`: `run` is the run's start
in microseconds, a name for the run rather than a time to read, and `seq` the
record's place in it. A row written twice meets its own key, so an insert with
`ON CONFLICT DO NOTHING` stores it once; a plain insert is refused. Each carries
`stored_at`, the time of the insert. An amount is digits only, `0` or up to 39
digits with no leading zero, with its decimals beside it, 0 to 36. No record
table refers to the manifest: a market is stored as its id. A word list that
grows with the code (event, status and task-state words) is checked in code; the
SQL checks only each word's shape.

The SQL lint covers `node/migrations/` with one rule off there only: a
keyword used as a column name (`name`, `quote`, `at` and the like),
which PostgreSQL accepts unquoted. The database tests (`node/src/db/tests/`)
run on PostgreSQL 18 in a Docker container under `make test-postgres`
(`docs/ci/local-versus-ci.md`, "Tests (Postgres)"). The runner takes its
migration set as an argument there, so two sets stand in for two binaries: the
newer set migrates, the older refuses, the plan writes nothing, the apply
reverts, and the older set then matches and starts. Those proofs build every set
on migration 1 alone, so a later migration changes none of their versions.

The node is a binary-only crate, so its unit tests run as
`make node-test F='name_a name_b'`: it runs `cargo test -p dropset-node --bins`
(`--lib` fails here) through the quiet runner and hands every name in `F` to
the test harness, which keeps a test matching any of them. With `F` empty it
runs them all.

The applied migrations 0001 and 0002 cite this document in their
comments by its old single-file path, from before the node document was
split by subject; a shipped migration is never edited, so this section
is where that text now lives.
