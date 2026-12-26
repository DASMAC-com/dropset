# The supervisor and its clients

## The state store

`node/src/state/` holds the one current copy of every market. An adapter
publishes a new copy; each reader is woken to read the latest state and never
receives every update. Setup builds the store over the loaded manifest's
markets and the supervisor hands each run its handle, but no adapter publishes
yet. A manifest reload that loads changes the store's markets through its
manifest setter, `set_manifest`, part of the reload's hand-on and run before
the plan is applied, so a task the plan starts finds its markets
(`docs/node/manifest.md`, "The reload").

- **The store**, `StateStore`, shared as `Arc<StateStore>`, is built once in
  setup, once the manifest is loaded and before any task starts: empty, then
  filled through `set_manifest` with the markets it turns on, each with its
  venue's load counters (one set per venue, which the store keeps). No
  `Node Started` record is sent yet; the build that sends it sends it before the
  store, so that one keeps the first `seq`. Each market's entry holds a topic of
  its `MarketState`, its venue, its load counters, and the writer's side (the
  generation, the count, the rebuild check's notes) behind the market's own
  lock, so a publish on one market never waits for one on another; the only
  locks they share are the record queue's and the logger's, taken on a change of
  status. A market's first state is `Syncing`, its `since` one clock reading for
  every market, with one status record (`previous` none) and no line.
- **The handle**, `StateWriter`, is built by the supervisor for each run of a
  task from the markets it owns, and is in the run's context as `state`; it
  reaches them without the store's map. Its `publish`, `next_version` and
  `new_generation` panic, in every build, for a market it does not own, which
  the supervisor's guard turns into a failed task. Once a run has ended,
  however it ended, the supervisor ends its handle and then calls
  `task_ended`, which publishes each market not already excluded as
  `Excluded(Disconnected)`; one already excluded keeps its reason and its
  time. A clone of an ended handle that is still running (a task it spawned)
  publishes nothing, and its labels move no count or generation. Two clones
  publishing one market may publish out of label order; an adapter doing so
  owns the order.
- **A publish** never waits and returns nothing. It reads the clock once; then,
  under the market's lock, compares the statuses (a change of reason is a
  change), stamps `since` on a change and keeps it otherwise, replaces the
  topic's value, and on a change sends the status record (`at` the new
  `since`) and writes `market status`; then counts the load: a live copy adds
  an update and its lags, a change into syncing a resync. The status a market
  already has changes nothing and wakes nobody, but a live copy on a live
  market replaces the copy and keeps `since`. A record the queue refuses is
  its drop: the state still changes and the line is still written.
- **The labels**: a market has no generation until its first `new_generation`
  (generation 0, count 0); each later one returns the next generation, count
  0, and `next_version` the current generation and the next count. A
  `next_version` before any `new_generation` in this run of the node, and a
  generation or count that would run out, panics.
- **The rebuild check**: a change into syncing, or into excluded for any
  reason but `Halted`, and a `task_ended` naming the market, mark it for a
  rebuild, so its next live copy must carry a higher generation than the last
  live copy did; every live copy must carry the current generation. A copy
  breaking either is not published, and the call panics. A halted market goes
  live again in the same generation.
- **Reading**: `subscribe` returns a `MarketReader` on the messaging module's
  generic reader, or `None` for a market the store does not have; `latest`
  copies the state now and marks it seen, and `changed` waits for a newer one,
  returning `MarketGone` once the entry is gone. `get` is a one-off read.
- **The map** of markets sits behind a lock taken by `subscribe`, `get`,
  `markets`, `market_set`, `writer`, `task_ended` and a reload, never by a
  publish.
  `markets` lists the current set, and `watch_markets` returns a
  `MarketsReader`, whose `changed` waits for the next reload that adds or
  removes a market and returns the new set. A reader calls `watch_markets`
  before `markets`, since the other order misses a reload between the two.
- **A reload**: the manifest setter, `set_manifest`, is the store's one call at
  a manifest's hand-on. It gives each venue new to the store its load counters,
  kept for the run, returns their reading sides for the heartbeat, and calls
  `reload` with the markets the manifest adds, each with its venue's counters,
  and those it no longer turns on. That runs before the reload's plan is
  applied, so a task the plan starts finds its markets, and a reader sees the
  whole change at once. A removed market is published as `Excluded(Removed)`
  through the usual publish, record and line included, and its entry then goes:
  `subscribe` and `get` return nothing, and a reader still held gets that last
  state, then `MarketGone` once the task's writer is dropped; a writer outliving
  the change counts no load. An added market starts as at start: `Syncing` since
  the reload, one record and no line, its `previous` none, or
  `Excluded(Removed)` when it was removed earlier in this run. The store keeps a
  removed market's writer side (its generation, last live copy and rebuild mark)
  for the rest of the run, so the next `new_generation` follows it. A market the
  reload does not name is not touched.
- **The sampler**, `state::sampler`, is one task for every venue; no adapter
  samples. Every `DROPSET_NODE_SAMPLE_SECS`, the first tick one interval after
  it starts and a late tick followed by one full interval with no catch-up, it
  reads the clock once, lists the store's `markets` and `get`s each, and sends
  one `Sample` record per live book, moved or not, every sample of a tick
  sharing that `at`; a reload's added and removed markets show from the next
  tick. A missing sample means not live or dropped, never quiet. A live pool is
  skipped: no record is sent before its insert exists, and the task that adds
  the pool sample's insert turns its send on (`sample` already builds a pool's,
  its body the shared pool snapshot). It never touches the database, shares each
  copy's level lists rather than copying them, and leaves a refused send to the
  queue's drop. The supervisor's start registers it only beside the Postgres
  sink, whose sample table stores what it sends, and only with both `ingest` and
  `record` on, so with no database it is not registered; it stops with ingest,
  makes no last sample, and ends `Ok` on its stop.
- **Reading many markets**: `market_set` returns one `MarketSetReader` over
  the markets named, leaving out any the store does not have. Its `changed`
  waits until at least one of them was published since it last returned, then
  lists each such market once, however many times it was published; its
  `latest` copies one market's state now, or nothing for a market not in the
  set or gone. Each market keeps a flag per set reader over it, which a
  publish raises after replacing the value, under the market's own lock,
  waking the reader; nothing waits on the reader (the wake, like the topic's
  own channel, takes only its library's brief internal lock), and a slow
  reader owes at most one flag per market. A publish that changes nothing
  flags nobody, and a dropped reader stops being flagged. A market a reload
  removes is listed once more and marked gone for good, so `latest` returns
  nothing for it even when a writer still holding its old entry publishes
  again. A market a reload adds is in no earlier set: a reader watches
  `watch_markets` and asks for a new set.

## The EVM chain client

`node/src/evm/` holds the listening side of the EVM chain client as plain
values; nothing calls them yet, and the connection that feeds them (the
websocket, `subscribe`, the per-stream queue, the height poll) is built on top.
A pool's logs arrive pushed over a websocket, in order, with no sequence
number; the newest blocks can be replaced (a reorg), and the provider then sends
the replaced block's logs again marked removed. The module keeps the model's
lint rules (no overflow, no `as`, no panic). Its address, hash and byte types
come from `alloy-primitives`, the node's one EVM dependency, with no features;
that crate's 256-bit integer is the model's `ruint`, one copy.

- **The stream types.** A block is named only by a `BlockRef` (number and hash),
  since two rival blocks can share a number. A `ChainLog` carries the log object
  it was parsed from, as received (`raw`). A stream delivers `Log`, `Removed`
  and, always last, `Lost` with a cause (`Disconnected`, `Failover`,
  `OutOfOrder`, `Invalid`, `Stalled`, `Lagged`, `Shutdown`), which every
  consumer treats alike: exclude the market, then resync. A `LogFilter` refuses
  an empty address list.
- **`ChainLog::parse`** reads one log object of a logs notification and its
  `removed` flag. A pending log (no block hash, block number or log index), a
  message that does not parse, one with more than four topics, or one over 4 MB
  is `Invalid`.
- **`StreamOrder`** accepts the first log anywhere, then only a log of the
  filter's addresses that sorts strictly after the last by (block number, log
  index), with the same hash at the same number; else `OutOfOrder`. A removed
  log moves the expected position back to the start of its block (the lowest,
  over a run of them), after which that block is accepted again only with a new
  hash, so a stale repeat of a removed log is `OutOfOrder`. It never moves the
  position forward, since a replaced block without a pool log sends none.
- **`HeightWatch`** takes the chain height the caller polls. A rise is
  `Rising`; a run of `stall_polls` flat polls is `Stalled`, and the caller moves
  to the next endpoint. If that endpoint's first height is no higher, the chain
  itself is `Halted` (and `status()` says since when), until a height above the
  halted one, `Resumed`.
- **`UndoBuffer`** holds a market's state after each block in which it changed,
  `depth` blocks of the chain back (from the chain's settings, no default),
  always keeping one older entry as the floor. A removed log rolls back to the
  newest state before its block: `AlreadyDone` when nothing is at or above it,
  `Mismatch` when the entry there has another hash, `TooDeep` when no state from
  before it is held.

A model test drives random chain histories, with reorgs past the depth and
repeated (stale ones included) and dropped messages, through the order check and
the buffer, and requires the state to match the chain after every message or a
resync to be signalled. After a dropped message a difference can pass unseen, so
a history is checked only up to its first drop.

## The Solana RPC client

`node/src/solana/` is the HTTP half of the Solana chain client: JSON-RPC over
the RPC list's HTTP side (`DROPSET_NODE_RPC_SOLANA`), sent through
`secrets::endpoint::rpc_post` over `reqwest` and rustls, with no Solana client
crate. The list's websocket URL is still required and nothing connects to it.
One `SolanaRpc` is shared by every Solana caller, so they share its failover
cursor and its rate limits. The module keeps the model's lint rules.

- **Failover.** Each read goes to the entry the cursor names and moves it on a
  failure with a cause, as "Failover" in `settings.md` says, until an entry
  answers, the round ends, or the read has failed once per entry (`AllFailed`;
  the next read starts a new round at entry 1). An answered JSON-RPC error never
  moves it, save history not served (below).
- **`read_accounts`** takes at most 100 Solana addresses (more is a caller
  error, never sent) and makes one `getMultipleAccounts` call at `processed`. It
  returns each account present or absent, with its owner, lamports and whole
  data, and the one slot they were all read at.
- **The history reads**, all at `finalized`. `signatures` lists an address's
  signatures newest first, up to 1,000 a page, walked back from a position (a
  slot and signature); each page comes with the position the next continues
  from, `None` once a page comes back short. `block` reads a block by slot, its
  ordered signature list or every transaction. `transaction` reads one by
  signature, in the `ChainTx` shape the stream uses too: the slot, its place in
  the block where known, the signature, whether it failed, the message (every
  account, the lookup tables' included, and the instructions) and the meta (fee,
  logs, inner instructions, SOL and token balance changes). The client
  stores no position; a caller keeps its own.
- **Absent or not served.** A skipped slot (error `-32007` or `-32009`) is a
  real absence, returned as `Skipped`. A block cleaned up or not available,
  history not available, long-term storage unreachable (`-32001`, `-32004`,
  `-32011`, `-32014`, `-32019`) or a null block or transaction is a failure of
  that entry (`not served`) and moves the cursor; it is never an absence. The
  node software also answers `-32007` for a slot missing after a jump to a
  recent snapshot, and `-32009` for one its long-term storage lacks, so the
  skipped codes are taken at the node's word; the probe below is what refuses
  an entry with short history.
- **What a provider sends.** An answer over 128 MiB fails as a server error. A
  provider's own error text is cut at 200 characters and escaped before any
  line carries it. Instruction data longer than any transaction's is refused
  before it is decoded.
- **The rate limit.** Each provider host (host and port) has one limit,
  `DROPSET_NODE_RPC_RPS_<CHAIN>` requests a second, counted in one-second
  windows. A live request (account reads, costs) is served first; a backfill
  (the history reads) takes at most half of a window, and none while a live
  request waits. An HTTP 429 to a backfill is waited out on the same entry (its
  `Retry-After`, at most 60 seconds, else 1 second, up to 60 times, then
  `RateLimited`) and never fails over; to a live request it moves the cursor.

### The history probe

`dropset-node probe <program>` asks each RPC entry alone, in order and with no
failover, for the program's oldest signature, paging back to the end; a page
that does not move back refuses the entry. It then asks each entry for the block
of the oldest signature any entry listed, so an entry whose own listing ends
later (its history pruned) is refused. With one entry, or every entry pruned
alike, there is nothing to compare with. It prints one line per entry by host,
the oldest signature and its slot for an entry that served both:

```text
dropset-node probe: a.example serves history: oldest 5Ve… at slot 301
dropset-node probe: b.org refused for history: block 301: not served: …
```

An entry that cannot serve both (an error, a skipped or missing block, or a
block without the signature) is refused for history. It reads only
`DROPSET_NODE_RPC_SOLANA` (required) and `DROPSET_NODE_RPC_RPS_SOLANA`, and
still refuses an unknown `DROPSET_NODE_` name. It exits 0 when at least one
entry serves the history; 1 when none does, or the client could not start; 2 on
a setting error; and 3 on an address that is not a Solana one.

## The Solana chain types

Beside the RPC client, `node/src/solana/` holds the Geyser stream's pure layer,
as plain values with no network code (`events.rs`, `subscribe.rs`); the client
task that connects the one shared stream is built on top. It names addresses,
never a program's meaning, and keeps the model's lint rules.

- **The surface.** A subscriber names an `Interest`: the accounts whose writes
  it wants and the addresses whose transactions it wants (an address with no
  account yet may be named; another chain's names nothing). It is handed
  `ChainEvent`s: `Write` (an `AccountWrite`: address, slot, write version, the
  writing transaction's signature (absent for a write no transaction made),
  owner, lamports, whole data and receive time), `Tx` (the `ChainTx` above, its
  `received` set), `Slot` or, always last, `Lost`, whose causes are the EVM
  client's, reused.
- **Slots.** A `SlotEvent` carries the slot, its parent, a `SlotPhase` and the
  receive time. `Complete` is sent on the block's meta, which follows every
  write and transaction of its slot, and carries the block's time; `Finalized`
  and `Dead` (a dropped block) come from the slot status. Confirmed and the
  other statuses are not carried.
- **`WriteOrder`** places a write by slot, then write version, and says whether
  a new write is newer than the one held; a write at the same place is not
  newer. The client delivers in arrival order and never reorders.
- **`request`** merges every subscriber, a name and an `Interest` each, into the
  one subscribe request at `processed`: an account filter and a transaction
  filter (no votes) named after each, plus slot status unfiltered by commitment
  and block meta. A filter with no addresses is left out, so it can never be
  read as everything. A subscriber's name must be unique, since routing names
  subscribers by it; the merge does not check it.
- **`route`** turns one update into the event it yields and its recipients: a
  write or transaction to the subscribers whose filter names it carries, a slot
  event to every subscriber, and nothing for a ping, a pong, a slot status
  other than finalized or dead, or a kind never requested. An update that
  cannot be read is `Lost(Invalid)` to the subscribers it names, with what
  failed for the log line.

## The supervisor

`node/src/supervisor/` holds the supervisor's decisions as pure code and the
loop that carries them out on the `tokio` runtime. `main` runs the loop on its
own thread, never spawned, with the writer and the retention job when the
`record` module is on, and every ingest task whose adapter is built ("The ingest
tasks"); beside them it writes the heartbeat and the health file. Each task
(`ingest:<name>`, `refresher:<name>`, `writer`, `sampler`) is in one of four
states:

| State     | Meaning                                                    |
| --------- | ---------------------------------------------------------- |
| `Running` | started and not yet ended, including after a stop is asked |
| `Backoff` | it failed and a restart is scheduled                       |
| `Parked`  | it failed with a `Config` or `Auth` error; no restart      |
| `Stopped` | ended or dropped after a stop, or a run-once task finished |

A task's name is 1 to 40 characters: a lower-case letter, then lower-case
letters and digits with single hyphens between runs (`kraken`,
`uniswap-v3-base`, `base`), the shape of every venue id and chain name.
`TaskId::new` refuses any other non-empty name with `NameMalformed` (an empty
one is `NameMissing`) and lower-cases nothing; a venue id's or chain name's
text fits the shape, so it is never refused. It takes text, not a `VenueId` or
a `ChainName`, which keeps the task id free of the manifest's types. The one
colon in an id is the one after its kind, which the loop's kind check reads.

The state store's `task_ended` is the one path that excludes a task's
markets ("The state store"): the loop calls it once every run has
ended, however it ended, a finish and a stop included, before the state
table's actions. A failure is an `AdapterError` returned, a panic, or a
return from a task meant to run for good. On a failure, after the
exclusion, the task spec's own failure call runs if it has one (the
writer's, "The writer"), then one line is logged, then the restart is
scheduled. Only an ingest task or a refresher returning `Config` or
`Auth` parks; a reload, or a node restart, tries every parked task
again, with its count of failures in a row set back to zero. Once a
stop is asked, however a task ends is `Stopped`, with no failure line
and no restart.

The wait before a restart is 1 second, doubling with each failure in a
row up to 60, plus a random 0 to 25 percent; nothing is taken off. A
run that lasts at least 120 seconds sets the count of failures in a row
back to zero.
There is no limit on restarts, and the node keeps a total of restarts
made that is never reset.

The loop owns every task. It calls a task's `run` inside the spawned
task, so a panic there is caught like any other, and every run sees
its own id as a task-local value. Each task gets a stop handle, a
child of its kind's, which is a child of the node's. A stop asked
while a task waits to restart stops the task at once.

A handle reaches the running loop. Its apply call, which the reload makes
(`docs/node/manifest.md`, "The reload"), carries out a plan of tasks to stop, to
start and to replace in one step of the loop, so a stop of the node lands before
it or after it, never inside it, and answers once the loop has taken it, without
waiting for any task to end. A task waiting to restart or parked stops at once;
a running one is told, and aborted with one `task stop overran` line if it has
not ended within 2 seconds, stage 2's deadline. Once it has ended its markets
are excluded and the loop forgets it, so its id can be started again. A start
adds and starts a task with no failures in a row, leaving out an id already held
or a spec whose kind is not its id's. A replacement starts, with a stop handle
of its own, once the old run has ended, at once for a task waiting or parked;
one of an id not held is a start, and a later plan's stop or replace of a task
still ending drops or swaps the replacement. The plan's stops, starts and
replacements write no line of their own, but each sends its task-state records.
Every apply also starts again each parked task the plan does not name, from zero
failures in a row, and names it in its answer. Once the node's stop is asked the
call does nothing and answers so, and a replacement whose old run ends after it
never starts. Its begin-stop call, the node's first act on a stop, ends the
heartbeat and the health file's timer and counts a stop as asked of every task
without telling any of them: a task waiting to restart or parked is stopped at
once, and a running one is `Stopped` however it later ends, so nothing restarts
from `stopping` on. Its stage call stops every task of the named kinds, waits up
to a deadline, aborts the rest and returns their ids. Its counts of `Running`,
`Backoff` and `Parked` tasks and of restarts are read without a lock. Writing
the `task …` lines and sending one task-state record per transition go through
traits; the lines are written to the node's log ("What it prints"), and the
records are not yet sent. Excluding markets is the store's `task_ended`, above.

A panic unwinds: the node crate fails to compile with `panic = "abort"`, since
an abort would end the whole node where the supervisor restarts one task. The
panic hook (`supervisor/panic_hook.rs`, installed first in `main`) replaces
Rust's own and writes nothing to standard error. Until the log scrubber exists,
it keeps none of a task panic's message. Inside a supervised task it notes the
location (file, line, column) and the message, scrubbed and then cut to 300
characters, and the `task panicked` line carries both beside the failure count
and the wait, each left out when empty ("What it prints"). Anywhere else it
writes one `fatal` line with the location and exit code 101, the code Rust exits
with when `main` panics. A panic inside the hook aborts the node with Rust's own
message on standard error; a second panic while one unwinds reaches the hook
first, then aborts.

## The ingest tasks

`node/src/venues/` holds what every venue's adapter shares, and each venue's own
code goes in a module of its own there. The start and every reload build their
ingest tasks through one function, `ingest::ingest_spec`
(`docs/node/manifest.md`, "The reload"), which builds each one here: a venue's
own task, `ingest:<venue>`, runs for good over that venue's markets. One
function, `venues::factory`, maps an exchange to its adapter's factory; a task
whose exchange has no adapter yet, and a task on an EVM chain, which reads every
venue on the chain, is not built and has one `ingest task not built` line per
load ("What it prints"). No exchange's adapter is built yet, so every task is in
that state. With the `ingest` module off, no ingest task is asked for at all.

Every start of the task builds a new adapter from fresh `AdapterParts`, so
nothing is carried from one run to the next: the venue's manifest entry, the
run's own state handle (the one the supervisor built for the run and ends with
it), the record sender for the venue's kind (the exchange sender on an
exchange, the chain sender on a chain) and whether its raw messages are
recorded (`Manifest::records_raw`, read from the running manifest at that
start). No credentials are in them. When the run ends, for any cause, the
store's `task_ended` sets the venue's markets aside as `Excluded(Disconnected)`
("The supervisor").

A venue's number text becomes an integer through one parser,
`venues::number::parse_units`, at a stated count of decimals. It takes digits
with at most one point (`.5` and `5.` are numbers), and no sign, exponent or
space. Fewer decimals than stated are padded; more are taken only when every
extra digit is zero. Anything else, or a value too large for 128 bits, is an
error, never a panic, and no float is made.

## Topics and commands

`node/src/messaging/` holds how the node's modules message each other:
by design they send messages rather than call each other. There are four
kinds of message:

- A **topic** is a value that changes: one latest value, one owner that
  may publish it, and any task may read it. A reader that falls behind
  skips to the newest and never gets a backlog.
- A **record** is a fact sent down the record queue to storage, never
  read back in the process (see "The records").
- A **command** is one module asking one other to act, through a
  bounded inbox.
- A **reply** is the answer to one command, sent once, to the asker.

### Topics

Every topic is read through one generic reader. Its first read returns
the value now; after that it waits for a value newer than the last one
it saw, so a reader busy through five publishes wakes once, with the
fifth. Publishing never waits, whether or not anyone reads, and no
reader can make it wait. A topic always has a value, and its value is
cheap to copy. The runtime owns each topic and lends its writing end to
each run of the owning task, so a reader outlives the owner's restarts.
Once the topic is gone for good, the reader's wait returns `Closed`.

Every task reaches every topic through one handle, `Topics`, in its
context as `topics`. The supervisor builds it once, before any task
starts. It holds no logic and hands out no writing end: each method
hands back a reader the owner makes or copies, which has seen the value
now, so a run started long after the handle was built still waits for
the next change. The PR that first builds a topic or a command adds its
row here.

| Topic          | Method                              | Owner                                             | Readers                         |
| -------------- | ----------------------------------- | ------------------------------------------------- | ------------------------------- |
| `Storage`      | `storage()`                         | the writer (the supervisor when the writer fails) | any task                        |
| `manifest`     | `manifest()`                        | the manifest loader                               | any task; the writer's kind map |
| a market       | `market(id)`, `market_set(markets)` | the state store                                   | any task                        |
| the market set | `markets()`                         | the state store                                   | any task                        |

A market's topic is its `MarketState`. `market` returns the store's
`MarketReader` for one market, or nothing for one the store does not have;
`market_set` returns one `MarketSetReader` over many, which wakes once when
any of them is published and lists which (see "The state store"). `markets`
returns the store's `MarketsReader`, whose `changed` returns the new list
after a reload that adds or removes a market.

The `manifest` topic's value is the current `Arc<Manifest>`, the empty
manifest until the start's load publishes, which is before any task runs.

### Commands and replies

A command goes in the receiver's **inbox**, a bounded queue with one receiver.
The runtime is to build each inbox once, at start, with a capacity the design
that owns it names (there is no default), and give a sender only to the tasks
named for it. A send never waits: it returns once the inbox holds the command,
or hands the command back as refused, `Full` or `Closed`, and nothing retries it
for the sender. The receiver takes commands in the order they were sent, each
stamped with the time of its send, so it can refuse a stale one. A command is
never called an instruction, so it is not confused with a Solana instruction.

A command that wants an answer carries a `Reply`; one without wants none.
Answering consumes the reply, never waits, and is not an error when the asker
has gone. Every wait for a reply has a deadline, and past it the asker gets
`TimedOut`. A reply dropped unanswered wakes the asker at once with `Dropped`,
so a dead receiver never leaves an asker hanging.

The runtime is to own each inbox and lend it to every run of the receiving task,
one run at a time, so the inbox outlives a run. Once a run's task has finished,
the runtime empties the inbox with one call: each waiting asker gets `Dropped`,
and a restarted receiver never acts on a command from before it failed. An inbox
keeps two totals never reset, commands sent and commands refused, and reports
its depth.

Something that must never be refused is a topic the receiver reads, not an inbox
entry, and its acknowledgement is a second topic the receiver publishes with its
own state.

No inbox exists yet, so the runtime's building, lending and emptying of one is
not yet written. Each inbox is listed here with its receiver, senders, capacity
and command:

| Inbox | Receiver | Senders | Capacity | Command |
| ----- | -------- | ------- | -------- | ------- |
