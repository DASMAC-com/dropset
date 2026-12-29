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
