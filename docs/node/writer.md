# The writer and the stop

## The storage signal

`node/src/writer/signal.rs` holds whether storage is up: `Up`, or
`Down` with `since`, when it went down. The supervisor makes it once, at
start, and it outlives every run of the writer task.

- It starts `Down`, `since` the run's start.
- It goes `Up` when a sink accepts a batch. Only the writer sets `Up`.
- It goes `Down` at the first unavailable or timed-out write after it
  was up, `since` that failure. Later failures of the same outage leave
  `since` where it is. A rejected batch changes nothing.
- When the writer task fails (not when it is stopped), the supervisor
  marks it `Down`, `since` the failure, unless it is down already.
- With the `record` module off there is no writer, and it stays `Down` for the
  whole run. With it on, it stays `Down` until the writer stores its first
  batch: the sampler's first samples, one interval after a book goes live, or
  with no live book the stop's `Node Stopped`.

It is a topic ("Topics and commands"): every task reads it through
`topics.storage()`, whose reader returns the state now or waits for the
next change, a slow reader seeing only the latest. The
writing side is a separate handle the supervisor lends to the writer:
one call marks an accepted batch, the other a failed write with its
error text. The runtime only publishes the signal, logs its changes and
reports it on the heartbeat; nothing in it stops or slows on it.

`storage down` is written each time it goes down, and at the first
failed write of a run never up, with the failure's text as `error` and
`since` in the form of `ts`: at worst one per outage. `storage up` is
written each time it goes up, the first time in a run included, with
`down_secs`, the whole seconds it was down.

## The sinks

`node/src/writer/sink/` holds the `Sink` trait the writer sends batches
through, with one call, `write`, taking a batch of `Stamped` records and
answering `Ok` or a `SinkError`. There is no `flush`. The writer is
generic over `Sink`, so nothing boxes it; `write` returns a `Send` future,
so the writer can run on a spawned task.

- **`Ok`** means every record of the batch is stored, and would survive the
  node dying, before `write` returns.
- **`Unavailable`** means the store could not be reached, timed out or
  refused the login, and the batch may or may not have been stored: the
  writer sends the same batch again. A sink that cannot tell answers this.
- **`Rejected`** means the store refused the batch's content and stored none
  of it: sending it again cannot help.
- The error's text is for the log only.
- Building a sink cannot fail and reaches for nothing: it connects inside
  `write`, fetches its own credentials each time it opens a connection, and
  closes what it holds when dropped.

The rest of the contract, what the writer promises a sink and what a sink
owes in return, is stated once, on the trait's doc comments.

`PostgresSink` (`postgres.rs`) is the sink the writer runs with. It stores
records in the four `record_` tables, the two raw tables, the task-state table
and the sample table ("The database").

- **Building it** takes the opener, the venue-kind lookup the writer's parts
  carry and a clone of the record sender. It reaches for nothing.
- **One connection at most**, opened inside `write` through the opener, each
  opening fetching its own credentials, and kept from one write to the next.
  There is no pool. A write that does not finish, cancelled or failed, throws
  the connection away, and the next write opens a new one.
- **One transaction per batch**, with `synchronous_commit` left on, and `Ok`
  only after the commit. Inside it there is one `INSERT` per kind present,
  its rows sent as one array per column. Every insert ends
  `ON CONFLICT DO NOTHING` on its table's key, `(run, seq)` or, for the
  exchange raw table, `(received, run, seq)`, so a record already stored is
  success.
- **`Rejected`** only when PostgreSQL refuses the data itself, SQLSTATE class
  22 or 23, or for a whole number past `BIGINT`, which no store could take.
  Everything else is `Unavailable`: no connection, a timeout, a refused login,
  a missing table or column. The exceptions: when a batch refused as
  `Rejected` holds exchange raw messages, the database is asked whether each
  of their UTC days has a partition, since a row for a day not made is refused
  the same way. A missing day from today on is `Unavailable`, so the writer
  tries again until the retention job makes it ("The database"). An earlier
  day is never made again, so the batch is stored again without that day's
  raw rows, which are noted as raw drops; the rest of the batch is kept and
  not retried. With no day missing, the refusal stays `Rejected`.
- **A raw message** goes to `record_raw_exchange` when the manifest gives its
  venue as an exchange, and to `record_raw_chain` otherwise: a chain venue's,
  and one from a venue the manifest does not list, kept for good, as the drop
  count counts it kept. Its bytes are stored untouched.
- **Each field.** A time is sent as whole microseconds and made a
  `TIMESTAMPTZ` exactly in SQL; `run` and `seq` go as `BIGINT`. An amount goes
  as its string of digits, its decimals beside it. Every word comes from one
  function per type, which a test lists: `started` or `stopped`; `syncing`,
  `live` or `excluded`, with the reason's name exactly when excluded, and
  likewise `previous` and `previous_reason`, both empty on a market's first
  status; `sell_base` or `buy_base`. A print's `version_mark` is
  `sequence:<n>`, `checksum:<n>`, `slot:<n>` or
  `block:<number>:<hash in lower-case hex>:<log index>`, beside the label's
  generation and count, all three empty with no label. A gap's `from` and `to`
  are stored as `dropped_from` and `dropped_to`.
- **A sample** goes to `record_sample`, its body as JSON text cast to `JSONB`. A
  book's has the shape word `book`, no kind, and in its body `format` 1,
  `price_decimals`, and `bids` and `asks` as pairs of price and size, each a
  string of digits. A pool's has the shape word `pool`, its kind's word
  (`whirlpool`) and that kind's body (`records.md`, "The database"). A sample's
  version is stored as a print's is. Its insert ends
  `ON CONFLICT (at, run, seq) DO NOTHING`. A sample whose UTC day has no
  partition is answered as an exchange raw message's is: from today on the batch
  is unavailable, and before today the rest of the batch is stored and the
  sample noted as a drop.
- **A task state** goes to `record_task_state`, its kind, states and failure
  as words (the kind's word is its task ids' first part, the failure's the
  `error_kind` its log line shows) and its error and location as kept. Before
  the insert the sink checks the pairings the table cannot: a failure exactly
  on a running task's change to backoff or parked, a location only with a
  `panicked` failure, and an error only with a failure. A record breaking one
  makes its batch `Rejected`.
- **A record the sink has no insert for**, today a fee rate alone, is not stored
  and does not fail its batch. A new kind, shape or pool kind does not compile
  until it is given an insert or left out here. Once the rest is committed, each
  one is noted as a drop, as a kept record, so it shows in `records dropped` and
  the next gap record. Its bytes come off the queue's count with the accepted
  batch's, and the writer's totals count it as written. So a gap's `first_seq`
  to `last_seq` can span stored records, its counts saying how many were
  dropped, and each batch carrying one opens a run of drops. No task sends a raw
  message yet.

`CountingSink`, compiled for tests only, accepts every batch, stores nothing
and cannot fail. It counts batches and records, read through a `SinkCounts`
handle taken before the sink is given away. A scripted sink, also compiled for
tests only, answers each call from a script (accept, unavailable, rejected, or
wait and then answer) and records every batch it was handed.

## The writer

`node/src/writer/run.rs` is the writer task: one task, registered with a
`PostgresSink` when the `record` module is on, never otherwise. Each run
borrows the queue's receiving end, which the supervisor lends under a lock, and
writes batch after batch, and a gap record after each run of drops, until the
queue is closed and empty.

- **Batching.** A batch opens with the first record taken off the queue and
  closes at the first of three limits, each a constant: 1,000 records; 4 MB,
  summed from the sizes that travel with each entry, never measured again; or
  250 ms since its first record was taken. A record that would take it past 4
  MB closes it and opens the next; one larger than 4 MB is a batch of one. A
  closed batch goes to the sink at once, and the next opens as soon as the
  sink answers. While it holds a batch the writer takes nothing more.
- **`Unavailable`**, or a `write` with no answer in 10 seconds, which is
  cancelled by dropping its future: the same batch goes again, the same records
  in the same order, after a wait of 1 s doubling to 30 s and then 30 s for as
  long as it takes, with no random part. The wait starts over at 1 s after a
  batch is accepted or rejected. The writer never drops a record by giving up.
  Each failure calls the storage signal's failed-write mark with the sink's
  text, or `the write timed out after 10 s`.
- **`Rejected`**: the batch is discarded whole, with no wait. Its records join
  the drop state by their own kind, size and `seq`, and its bytes come off the
  queue's count at the same moment ("The records"). Neither storage mark is
  called. The first rejection since the drop state was last cleared writes
  `batch rejected` beside `records dropped`; later ones write nothing.
- **`Ok`**: the batch's bytes come off the queue's count, and the accepted
  mark is called.
- **The in-hand note.** Before each call the writer puts the batch it holds
  where the supervisor can read it, and with it the note: record count, bytes,
  first and last `seq`. It stays through every retry and is cleared at the
  accept, with nothing that can fail between it and the bytes coming off, or
  just before a rejected batch joins the drop state, whose bytes come off
  first. A record carried to the next batch is kept in the same place until it
  opens that batch.
- **A failed run.** The writer's task spec gives the supervisor a call for each
  failure: the batch in hand, if any, is a lost batch (`batch_lost`, "The
  records"), joining the drop state and so the next gap record, its bytes off
  the queue's count. Repeated failures never leave the count too high. A batch
  the sink stored but never answered, failing first, is counted as dropped
  too, an overstatement accepted. A failure in the sink loses nothing else:
  the queue and what is on it are untouched, and the next run, under the
  supervisor's usual wait, takes the lock, then any carried record first. The
  writer never parks and owns no markets. After a stop there is no such call,
  and the count at exit counts the batch in hand instead.
- **The gap record.** The writer looks at the drop state after each batch the
  sink accepts or rejects, and once a second while it has nothing to write. A
  run that has ended ("The records") gets one gap record, taken under the
  sender's lock with the next `seq` and handed to the sink alone, as a batch of
  one, apart from the batch path: it never goes through the queue, adds nothing
  to the byte count and has no note. It never changes, so every try sends the
  same record. `Unavailable` is retried with the batch's waits and failed-write
  marks. Accepted, it clears what it carried and writes `records gap closed`;
  drops that came after it was made stay, to form the next gap. Rejected, it is
  discarded, the drop state keeps everything, `batch rejected` follows its rule,
  and the next gap, under a new `seq` and covering everything outstanding, is
  made no sooner than 30 seconds later.
- **The stop** is the closed queue; the stop handle is not read, nor the stage's
  deadline. The writer keeps taking and writing until the queue is closed and
  empty. A batch then closes as soon as the queue has nothing more to give,
  never waiting out its 250 ms, and the wait between tries is 1 second flat.
  Its last act is a gap for any drops outstanding, the second not waited out,
  tried like any batch; it may carry a higher `seq` than `Node Stopped`. Then
  it returns `Ok` and its sink is dropped, unless the stage aborts it first.
- **Totals**, never reset: every `write` is timed from the call to its answer,
  a cancelled one counting its 10 seconds, into a histogram the heartbeat reads
  without zeroing; batches and records accepted; and each venue's carried bytes
  in accepted batches, a raw message counting to its venue and a status or
  print to its market's, the node record and a gap to none. The heartbeat
  prints `batches`, `records_written` and `write_ms_p99` from them.

## Signals, the stop and the exit codes

The node handles exactly SIGTERM, SIGINT and SIGHUP, all three installed before
the settings are read. SIGTERM or SIGINT starts the stop, on one clock started
when the signal is received: the supervisor's begin-stop call ends the heartbeat
and every restart, `stopping` is written with the signal's name, and the three
stop stages run, the whole stop inside 25 seconds of the signal.

| Stage | Stops                                     | Deadline                       |
| ----- | ----------------------------------------- | ------------------------------ |
| 1     | execute and quote (no task kind yet)      | 15 seconds                     |
| 2     | ingest, the refreshers and the sampler    | 2 seconds                      |
| 3     | the writer, only with the `record` module | what is left of the 25 seconds |

Each stage stops its kinds together through the supervisor's stage call, and
with nothing to stop takes no time and writes no line. A stage past its deadline
aborts what is still running, writes one `shutdown stage overran` line naming
the stage, the tasks and the deadline, and the next stage starts; an abort lands
only at the task's next await, and the exit ends a task that never reaches one.
Before waiting for the writer, stage 3 sends the `Node Stopped` record and
closes the record queue's sending side, which is the writer's stop ("The
writer"); a record sent after that is a drop. The 15, 2 and 25 seconds are
constants, not settings, sized to a host that waits 30 seconds before it kills
the node. Then the pid file is removed, `shutting down` is written with
`records_unwritten`, and the node exits 0. The supervisor counts
`records_unwritten` once the writer has ended, waiting up to a second for an
aborted one to let go of the queue: the entries still on the queue plus every
record the writer took off it and had not had answered, counted as each was
taken (the batch in hand, one being built, one carried to the next). A batch
in hand at an abort is counted though the store may have taken it.

During the stop the signals are still read. Every further SIGTERM or SIGINT is
ignored, and the first such repeat writes one `stop already in progress` line
with the stage running and the milliseconds left of the 25 seconds; SIGHUP is
caught and can never kill the node, reloads the manifest while it runs
(`docs/node/manifest.md`, "The reload"; `dropset-node reload` sends it), and
during the stop is ignored with no line. A stop signal during a reload's load
drops the reload with no line and the stop begins at once; one after its plan is
applied waits for nothing. If the signal stream itself ends, the stages still
run and the node exits 1, its last line `fatal` and its pid file left in place.
If the thread reading the signals panics, the hook writes its `fatal` line, the
stages still run, and the node exits 101 with no further line and the pid file
in place, a stop on a signal included.

A stop already waiting once setup is over abandons the start: no `started`, no
heartbeat and no task, so the stages have nothing to stop. A stop signal then
writes `stopping` and `shutting down` (after `pid file failed`, if the file
could not be written) and exits 0; a stream already ended writes `fatal` and
exits 1, and a panic of the signal thread exits 101. A waiting SIGHUP is no
stop: the start goes on, and reloads just after it, since the start's load may
have begun before a change was committed.

Every exit status the binary writes, the running node's and every command's, is
a variant of one enum, `Exit` in `node/src/exit.rs`, whose test holds each to
its number:

| Exit  | Variant   | Meaning                                                                                                                                         |
| ----- | --------- | ----------------------------------------------------------------------------------------------------------------------------------------------- |
| `0`   | `Done`    | a command did what it was asked, or a stop signal was received and the stages ran, even if one overran                                          |
| `1`   | `Failed`  | the database could not be reached or a statement failed; an unhealthy `health` answer; fatal: the signal stream ended or the loop ended         |
| `2`   | `Setting` | a setting is missing or wrong (no `fatal` line), or setup failed: the signal handlers, the runtime, the migration, or the manifest load         |
| `3`   | `Usage`   | a command line it does not know: its usage line or lines, before setup, no node started                                                         |
| `4`   | `Version` | the database is behind or ahead of the binary: `db status`, and every `manifest` command but `help`; the deploy tool keys on it for `db status` |
| `5`   | `Signal`  | `reload` could not signal the running node                                                                                                      |
| `6`   | `Refused` | validation refused the manifest: `manifest check` ("The manifest commands")                                                                     |
| `101` | `Panic`   | a panic outside every task: the panic hook's `fatal` line; on the signal thread, the stages run first                                           |

Setup is everything before `started`: the panic hook first, then the signal
handlers, the settings, the `tokio` multi-thread runtime, built with the
worker-thread setting and its socket driver, the one database opener and the
migration ("The database"), the pid file, the manifest's load through that
opener ("The manifest in memory"), then the run's effects with the state store
built over the loaded manifest's markets ("The state store"), the supervisor
and the writer's task, whose sink connects through the same opener. A stop
signal sent during the migration or the load waits on the stream and is acted
on when it ends; a failed migration exits 2 before the pid file is written, and
a failed load exits 2 with the pid file left in place.
