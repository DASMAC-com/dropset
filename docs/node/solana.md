# The Solana chain client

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

### The fixture capture

`dropset-node capture-fixture <pool> <directory>` writes one Orca pool's test
fixture into a directory that must not exist yet. It is run by hand, never in
CI, reads the same two settings as the probe, and signs nothing: each swap is a
`simulateTransaction` with signature checks off.

```sh
cargo run -p dropset-node -- capture-fixture \
  ArisQNcbjXPJD7RgPRvysatX3xcfHPTbcTkfD8kDoZ9i \
  node/tests/fixtures/orca/eurc-usdc
```

It takes the pool's address, not a manifest market, since most fixture pools are
never followed; the program is the pool account's owner.

- **The accounts**, read at one slot at `confirmed`: the pool, the six held tick
  arrays, the oracle when the pool has an adaptive fee, the two mints and the
  clock. They are read again after the last swap, and nothing is written if any
  changed, the clock and a mint's supply aside. A busy pool may need several
  runs.
- **The holders.** Each direction swaps from one token account into the other
  token's: the largest found in the pool's 40 newest transactions, its own
  vaults aside. When one holds less than the largest size meant to fill, the
  command says so; `--holder <token account>`, repeatable, names a larger one,
  such as another pool's vault; of two for one mint the larger is used.
- **The swaps**, each way: at least twelve exact-input sizes, spaced from the
  pool's own initialized ticks to cross none, one and several; three from 5% to
  25% past its reach, of which an adaptive fee may let some fill; at least four
  exact-output sizes, and one past the reach. A failure other than the program's
  `6038` (out of tick arrays) says nothing about the quote: it is printed and
  left out.
- **The files.** Each account's bytes, and `capture.json`: the slot, chain time
  and epoch, the program, every address, each array's start and state, and each
  swap with its direction, mode, amount, the wallet's amounts in and out or the
  error code, its slot and chain time, its instruction and its `Traded` event.
  Amounts are strings of digits. A refused swap returns no clock, so its chain
  time is the capture's. A `Traded` event states both amounts before the mints'
  transfer fees, which stand beside them: the wallet receives its output amount
  less its output transfer fee.

The differential test (`node/src/orca/captured.rs`) quotes every swap of every
fixture and requires the chain's exact amounts, and a refusal exactly where the
program ran out of tick arrays.

## The Solana chain types

Beside the RPC client, `node/src/solana/` holds the Geyser stream's pure layer,
as plain values with no network code (`events.rs`, `subscribe.rs`); the client
task below, which holds the one shared stream, is built on top. It names
addresses, never a program's meaning, and keeps the model's lint rules.

- **The surface.** A subscriber names an `Interest`: the accounts whose writes
  it wants and the addresses whose transactions it wants (an address with no
  account yet may be named; another chain's names nothing). It is handed
  `ChainEvent`s: `Write` (an `AccountWrite`: address, slot, write version, the
  writing transaction's signature (absent for a write no transaction made),
  owner, lamports, whole data and receive time), `Tx` (the `ChainTx` above, its
  `received` set), `Slot` or, always last, `Lost`, whose causes are the EVM
  client's, reused (`supervisor.md`, "The EVM chain client").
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

## The client task

`node/src/solana/client.rs` is the live half: one supervised task per Solana
chain, `ingest:<chain>` (`ingest:solana`), holds the chain's one Geyser
connection and the one subscription on it, over the entries of
`DROPSET_NODE_GEYSER_<CHAIN>`. A venue's task or the indexer holds no
connection; it subscribes through the handle. The task is built with the other
ingest tasks (`supervisor.md`, "The ingest tasks") while the manifest holds a
venue on the chain, and owns no market.

- **The handle.** `main` builds one `SolanaClient` per Geyser list and hands
  clones to the tasks that use it; `TaskContext` does not carry it.
  `open(Interest)` returns a `Subscription`, waiting while the stream is down,
  or `Shutdown` once the chain's task is told to stop, whether it is running or
  waiting to restart. A reload that restarts the task can answer `Shutdown` to a
  user that is not itself stopping; it waits before it opens again, since the
  answer comes at once until the task's next run. `set(Interest)` replaces the
  interest whole on the open stream, `next()` yields the next `ChainEvent`, and
  dropping the subscription takes its interest out.
- **One request.** Every subscriber's interest is merged into the one request,
  under a short name the client makes and never uses twice, and the request is
  sent again when any interest changes. The capture against the live provider
  showed that a request sent again disturbs no other filter.
- **The queues.** Each subscription is a queue of 1,024 events. A full one ends
  that subscription alone with `Lost(Lagged)`, after the events already queued;
  the stream and the other subscribers go on. So does an update that cannot be
  read, with `Lost(Invalid)`.
- **Connected** means the stream has delivered a slot: an entry that accepts the
  request and gives none has failed. A connect and its subscribe have 10 seconds
  together, the TLS handshake included.
- **Stall.** No slot status and no block meta for 5 seconds ends every
  subscription with `Lost(Stalled)` and counts against the entry as a timeout.
  The client answers the provider's pings and sends its own every 15 seconds.
- **Failure.** Any failure ends every subscription with `Lost(Disconnected)`,
  moves the Geyser cursor and connects to the next entry at once ("Failover" in
  `settings.md`). When a whole round has failed the task returns an error and
  the supervisor's backoff applies. An entry whose stream drops within 10
  seconds of coming up counts as failed in its round, so entries that drop at
  once reach the backoff too. The error is the auth error, which parks the task,
  only when every entry of the round failed on auth. A request the provider
  refuses as asked (gRPC `InvalidArgument`) is logged with its counts and parks
  the task as a setting error. A user opens a lost subscription again: the
  client keeps no interest from one connection to the next.
- **Stop.** Every subscription ends with `Lost(Shutdown)` and the connection is
  closed, not drained.

Nothing of the stream is in the health file. Its lines are the `chain …` ones of
`running.md`, "What it prints". A host prints as host and port only, and a gRPC
status's own text is never printed, only its name, since nothing says that text
cannot echo the token. `chain stream stalled` stands in place of
`chain stream lost` for a stall, and `chain failover` carries the cursor's own
line as `detail`.

**The heartbeat line.** Each beat writes one `heartbeat chain` line per chain
whose task has started and has not been told to stop, after the venue lines:
`n`; `chain`; `host`, the entry in use or being tried; `up`, and while it is
true `up_secs`, the whole seconds since the stream came up; `reconnects` since
the last beat; `newest_slot`, the stream's highest, once one is seen;
`addresses`, the distinct ones subscribed now; and `bytes_received` since the
last beat, which is what is set against the provider's meter.

**The backup check.** With a second entry set, the task opens the entry a
failure would move to, for slots alone, for 30 seconds every 30 minutes beside
the live stream. It times each slot's first shred on both and writes
`chain backup checked`: `host` and `backup`, the `slots` both saw, and
`median_us` and `p99_us`, the backup's arrival less the live one's in
microseconds, below zero where the backup was first; both are left out with no
slot to compare. A failed check is a `chain backup check failed` line and
nothing else, and a check cut short by the live stream's own end writes none.
With one entry nothing is measured.
