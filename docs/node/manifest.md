# The manifest

## The manifest in memory

The manifest lasts in the database; the running node holds a checked copy
in memory (`node/src/manifest/`), built once at start and again at each
reload, never changed in place and never written back. It is shared as
`Arc<Manifest>`, and every type in it has public fields, so a test builds
any manifest by hand from `Manifest::for_test()`, an empty one at revision
0, with no rows and no database. The same lints as the model's hold there.

- **`Manifest`**: its `revision`; the `chains` and `venues` a switched-on
  market leads to, and nothing more; the hand `fees` and the `retention`
  rules, sorted by venue, then by market or by age; and `left_out`, the
  fee and retention rows dropped because their venue's exchange is one
  this binary does not know.
- **`ChainSpec`**: the chain's kind (EVM or Solana), its chain id, its
  confirmations and undo depth, its poll interval (unset stays unset: the
  default is the EVM client's), its data fee (none, or OP Stack's) and its
  gas asset.
- **`VenueSpec`**: everything one adapter is given, defaults already
  applied: its exchange, its chain, its named contracts, its depth and
  reconcile interval, and its `markets`, those that are on, in id order,
  never empty.
- **`MarketSpec`**: the market's id and its base and quote tokens. On an
  exchange the two decimals are the market row's; on a pool they are the
  token rows', and `pool` holds the pool's address and its two tokens'.
  A `uniswap-v4` pool, and no other, also carries its key's fee and tick
  spacing; that fee is the pool's identity and stays a plain number, not
  a `FeeRate`.

Two questions are asked of it. A market's **hand fee** is its own fee row
if it has one, else its venue's, else none, and the fee is then read from
the exchange; a `HandFee` keeps its row's `created_at`, when it was set. A
venue **records raw** messages unless a retention rule
that applies to it, at 0 days, keeps less than everything; the rules that
apply are the venue's own if it has any, else those with no venue.

**Addresses** are parsed once, there, and no adapter parses address text. An
address is an EVM address (`0x` and 40 lower-case hex digits), an EVM word such
as a Uniswap v4 pool id (`0x` and 64), or a Solana address (base58 text of
exactly 32 bytes). Any other text is refused, never a panic, and each prints as
the spelling it was parsed from. A Uniswap v4 pool's id is the Keccak-256 hash
of its key's five 32-byte words: the two token addresses, the numerically lower
first, the fee, the tick spacing and a zero hook address. Native ETH is the zero
address, valid there, and sorts first.

**The lines.** `Manifest::log_lines` returns what a load prints, in order:
a `manifest row left out` line per entry of `left_out`, at warn; a
`market` line per market that is on, in id order, a pool market's with
its `address`; then `manifest loaded`, with the revision and the counts,
at warn when no market is on. It prints nothing itself; the start prints them.

**The load** (`node/src/manifest/store.rs`) connects and reads inside 10
seconds, then validates, which does no I/O. `read` takes the seven tables and
the revision in one read-only transaction at repeatable read, so a change
committed meanwhile is seen whole or not at all; the revision is the highest
`manifest_change.id`, 0 with none. The load never migrates: a database without
the manifest tables is a failed load like any other. It fails as `Database`,
with the database error's own text (which names no secret) or
`timed out after 10 seconds`, or as `Refused`, with the revision read and one
line per violation.

**At start** the node loads during setup, with no retry. A failed load writes
`manifest refused` at error, with `rev` (left out when the database was not
read) and `errors` (cut to 50), then `fatal` with
`the manifest could not be loaded`, and exits 2. A good load is handed on: the
cost board's `set_manifest`, then a publish on the `manifest` topic ("Topics"),
whose one owner is the loader and from which the writer reads a venue's kind.
After `started` and the `setting` lines it prints `setting unused` for each RPC
variable that names no chain in the manifest, then the lines above, then
`ingest task not built` for each ingest task with no adapter, or a Solana
chain's with no Geyser list, with the `ingest` module on (none is built with it
off). Two tasks that would take one id refuse the start as a failed load does,
`errors` naming the clash. The hand-on and the printing are one function each,
which the reload runs again ("The reload").

**The comparison.** A reload restarts only the ingest tasks whose input changed,
so `manifest::diff` compares two manifests task by task
(`node/src/manifest/diff.rs`, pure code). `ingest_inputs` names each task's
input, its chain's `ChainSpec` if it has one and its `VenueSpec`s in id order: a
venue with no chain (an exchange) is its own task, `ingest:<venue id>`; so is a
venue on a Solana chain, with its chain's specification; the venues on one EVM
chain share one task, `ingest:<chain name>`. A Solana chain with a venue has one
task more under that name, its input the chain alone, so a venue added or
changed leaves the chain's stream up. Two tasks that would take one id,
a chain named like a venue with its own task, are an error naming the id;
the caller's line is `two tasks would be named <id>`. `diff` lists, each in id
order, the tasks to `stop` (only in the old), to `start` (only in the new) and
to `restart` (in both, input different); a task in both with equal input is
untouched. `fees` and `retention` say whether those lists differ. The revision
and `left_out` are part of no input, so a change only to them restarts nothing.

## The reload

SIGHUP reloads the manifest (`node/src/runtime/reload.rs`), beside the
supervisor's loop where the node waits for its stop signal, one reload at a
time. A SIGHUP during a reload is one more reload after it, however many
arrive; one that arrived during setup reloads just after the start, since the
start's load may have begun before a command's commit.

**A reload that loads**, in order: the load, as at start; `diff` against the
running manifest; the hand-on (the cost board, then the `manifest` topic), from
which the new manifest is the running one; the plan's task specifications and
the supervisor's `apply` ("The supervisor"); the load's lines, as at start; and
`manifest reloaded`, at info, with `rev`, `from_rev`, then `started`,
`stopped`, `restarted` and `retried` (the four lists `apply` answered,
`restarted` its `replaced`, each cut to 50), then `fees` and `retention`, true
when those rows changed. A reload with nothing to do writes the same line, `rev`
equal to `from_rev` and the four lists empty; there is no `manifest unchanged`.
A task to restart that no adapter builds is stopped.

**A reload that does not load**, a `LoadError` or two tasks with one id,
changes nothing: no task moves, nothing is handed on and no parked task is
retried. It writes `manifest reload refused`, at error, with `running_rev`;
`rev`, the database's, left out when it was not read; and `errors`, cut to 50:
the violation lines, the database error's one line, or
`two tasks would be named <id>`.

**A stop signal wins.** One received during the load drops the reload where it
stands, with no line, and the stop begins at once. One received after the plan
is applied needs nothing more, since `apply` does nothing once the node is
stopping. SIGHUP during the stop is ignored with no line.

**From an input to a task.** `ingest_spec` in `node/src/ingest.rs` builds every
ingest task: a venue's own task through `venues::factory`, the one place that
knows which exchange has an adapter; a Solana chain's own task from the chain's
Geyser client, when it has a Geyser list; and an EVM chain's task never yet
(`docs/node/supervisor.md`, "The ingest tasks"). It returns no task for every
exchange today, and each adapter's build adds its own. At start and at each
reload, a task it builds none for is not started and writes
`ingest task not built`, at warn, with `task`, once per load. With the `ingest`
module off, `build_tasks` asks it for no task, and no such line is written
(`settings.md`, "Settings").

**What a reload changes in the running node.** The hand-on is, in order, the
cost board's `set_manifest`, the state store's `set_manifest`, the heartbeat's
venues, and the `manifest` topic. The store's setter makes its markets those the
new manifest turns on: a market it drops is published as excluded, removed, and
leaves the store; one it adds starts syncing, as at start
(`docs/node/supervisor.md`, "The state store"). Each venue keeps one set of load
counters for the run, so a venue's markets, and the venue added back after a
reload removed it, count into the set the heartbeat reads. The reading side of
each venue new to the store goes to the heartbeat with the new manifest's venue
order, which it takes at its next beat: from then a new venue has its
`heartbeat venue` line and a removed one has none, its counts kept for a return
(`docs/node/running.md`, "The venue lines and falling behind"). Setup builds the
store through the same setter, and the start's hand-on changes nothing in it. A
refused reload hands nothing on, so neither moves.

The heartbeat carries `manifest_rev`, the running revision, and
`manifest_refused_secs` while a refusal stands (`docs/node/running.md`, "The
heartbeat").

## The manifest rows

One function, `validate`, decides whether a manifest is valid; the start's load
and each reload call it, and every command and the import will. It is handed
**`ManifestRows`** (`node/src/manifest/rows.rs`): the revision, passed through
and judged by no rule, and one list per table, whose order means nothing. A row
holds every column of its table under the column's name, as stored: text is a
`String`, a column that may be unset an `Option`, the numbers stay signed
(`i16`, `i32`, `i64`) and a yes-or-no is a `bool`, so a negative value is
reported by its rule rather than refused by a type. No row holds an id type. A
venue's `contracts` is a map of name to address text; the read turns an entry
whose value is not text into its JSON type, a space and its JSON (`number 7`),
which no address spelling has, so `V2` refuses it. Of the `created_at` columns
only the fee row's is kept, for the hand fee's time.

**The violation.** What is wrong is a list of `Violation`s, each a `Rule`
(the design's ids: `V1`, `V2`, `V5`, `V7` to `V16`, `V24`, `V25`), a table,
a key naming the row and a text, printed as one line:

```text
error: V12: market aerodrome-base:0x…: a pool market states decimals
```

The key is an asset's symbol, a chain's or a venue's name, a token as
`EURC@base`, a market's id, a fee row's market (or its venue when it has none),
and a retention row as `kraken/7` (`*/7` with no venue). Every violation is
returned, sorted by table (asset, chain, token, venue, market, fee, retention),
then key, then rule number. One mistake gives one line: a row failing a rule
about its own shape is not judged by the rules that build on it, and a row
naming a row that is not sound (an asset or chain of the wrong shape, a venue
whose name is not derived, a market whose id is not) is reported for the
reference alone. The text may quote the row; the manifest holds no secret and no
URL.

**The every-row pass** (`node/src/manifest/validate.rs`) is the first of
two, the rules that hold for every row, switched on or not. It reads no
database, network, environment or clock, and logs nothing.

- **`V1`**: every check migration 1 states, repeated in code with one text
  per check (`contracts_is_object` excepted: a row's contracts is
  already a map). A venue's name is its exchange, or its exchange, a hyphen
  and its chain (`name_is_derived`), and a market's id names its own venue
  (`id_is_derived`).
- **`V2`**: an address is spelled as its chain's kind requires, for a token,
  a market and a contract entry: on `evm`, `0x` and 40 lower-case hex digits,
  or 64 for a `uniswap-v4` market; on `solana`, base58 of exactly 32 bytes.
  It is skipped where the chain's kind, or a market's exchange, is one this
  binary does not know.
- **`V5`**: a fee row's venue has no chain; a pool's fee is read from the
  pool.
- **`V7`**: a retention row's venue has no chain, its `keep` is `all`,
  `cuts` or `none`, and `cuts_every_secs` is set only with `cuts`.
- **`V8`**: retention never keeps more of older data. One venue's rows,
  and apart from them the rows with no venue, in order of `after_days`,
  each keep the same as the one before or less: `all`, then `cuts` with no
  interval, then `cuts` at an interval, smaller first, then `none`. The
  later row is reported.

Whether an exchange, a chain kind or a data-fee word is known is not judged
here, so an older binary starts beside a row it never loads; those rules are
the second pass's. The pass's tests and a container test share one table of
cases, so each `V1` line is held both to its text and to the migration
refusing the same rows by the check's name.

**`validate`** (`validate(rows, rpc_chains)`, the one function) runs the
every-row pass, then the switched-on pass (`node/src/manifest/validate/on.rs`),
and returns every violation of both, sorted as above, or with none the
`Manifest`. An empty list of violations means rows that broke no rule still did
not convert, a fault in the binary. `rpc_chains`, the chains that have an RPC
variable, is the one fact about its surroundings it is told. A row the every-row
pass reported is not judged again, nor is a rule that builds on it: a market is
judged only on a venue whose exchange, chain and chain kind are known and fit,
and a pool id only from token rows and an address that are sound.

**What is judged.** A market is **on** when it and its venue are active. A
market is judged when it is on, and a venue or a chain when a market that is on
leads to it; a token row is read then, for `V12` and `V13`. An active venue with
no market on counts as off. All else is the every-row pass's alone, so a venue
that is off may name an exchange this binary does not know, and a chain nothing
uses may have an unknown kind.

- **`V9`**: a venue's exchange is one this binary knows.
- **`V10`**: a chain's kind is `evm` or `solana`; `chain_id` is set on `evm`
  and unset on `solana`.
- **`V24`**: `data_fee` is `none` or `op_stack`, and `none` on `solana`.
- **`V25`**: `poll_secs` is unset on `solana`.
- **`V11`**: the exchange fits the chain: `orca` on `solana`; `uniswap-v3`,
  `uniswap-v4` and `aerodrome` on `evm`; `kraken` and `coinbase` on none.
- **`V12`**: on a venue with a chain, a market has an address, no decimals and
  a token row on that chain for its base and its quote; on one with none, no
  address and both decimals.
- **`V13`**: a `uniswap-v4` market has both key columns, `key_fee` at most
  1,000,000 and `key_tick_spacing` at most 32,767 (v4-core's limits), and its
  address is the pool id of its tokens' addresses and its key. The limits are
  judged first, and a key past one gets no pool id line. A key on any other
  exchange is refused. The lower bounds are `V1`'s.
- **`V14`**: a venue's `contracts` holds exactly the names its exchange needs,
  one table in the module (`contract_names`): `orca` `program`, the Whirlpool
  program its pools are owned by (Orca runs two on mainnet, so it is a
  manifest value); `uniswap-v3` `factory`, `quoter`, `tick_lens`; `uniswap-v4`
  `pool_manager`, `state_view`, `quoter`; `aerodrome` `factory`, `quoter`; the
  rest none.
- **`V15`**: `depth` is set only on `kraken`, at 10, 25, 100, 500 or 1000;
  `reconcile_secs` is unset on `kraken` and `coinbase`.
- **`V16`**: a chain in use has an RPC variable.

There is no `V17`: two active markets with one pair on one venue have one id,
which `V1` refuses. No rule needs the network; those checks are each adapter's,
when it starts a market.

**The build.** `chains` and `venues` hold only what a market that is on leads
to, a venue's markets in id order. Defaults are applied there: Kraken's `depth`
is 100; `reconcile_secs` is 60 on `orca` and 300 on an EVM venue. A pool
market's decimals and token addresses are its token rows', and its `v4_key` is
set on `uniswap-v4` alone. `fees` and `retention` keep every row whose venue's
exchange is known, on or off, and the retention rows with no venue. A fee or
retention row whose venue's exchange is unknown is named in `left_out` instead,
not refused.

## The manifest commands

`dropset-node manifest <command>` reads and changes the manifest tables from a
shell, with no `psql`. `node/src/manifest/command/` holds the commands;
`manifest help` prints every command's usage line on standard output and exits
0, and `manifest` alone or with a command it does not know prints the same lines
on standard error and exits 3.

- **The command line.** A flag is `--name value`, two words: no `=` form, no
  short flags, no abbreviations. Flags come in any order, each at most once
  unless its command says it repeats. A whole number is ASCII digits only.
  Anything else prints the command's one usage line on standard error and
  exits 3.
- **Settings.** `list` and `log` read only the database variables, as the `db`
  commands do ("The database"). `check` also takes the chain names of the
  `DROPSET_NODE_RPC_<CHAIN>` variables that are set and not empty; their values
  are not parsed, checked or printed. A bad database variable prints the
  settings' error lines and exits 2, before any connection.
- **The version check.** Every command but `help` first compares the database's
  version with the binary's, as `db status` does. When they differ it prints
  `dropset-node manifest <command>: database <n>, binary <m>, <verdict>` on
  standard error and exits 4. No command migrates.
- **Nothing outside the database.** No command prints a secret or an RPC URL, or
  contacts a venue or a chain. A database failure is one line on standard error
  and exit 1.

The commands:

- **`manifest list [--active] [--table <name>] [--json]`** prints
  `revision <n>`, then for each table, in validation's order,
  `<table> (<count>)` and one line per row in key order. A row's line is its
  key, then `column=value` for every column that is set, and a last word `off`
  on a venue or market that is switched off. `--active` leaves out a venue that
  is off, and a market that is off or whose venue is off; it does not validate.
  `--table` takes the table's name without `manifest_`, the name every command
  prints. A key is spelled as validation spells it: `EURC@base` for a token, a
  fee row's market or its venue, `kraken/7` or `*/7` for a retention row. A fee
  row's `created_at` is not printed.
- **`manifest check [--json]`** reads and validates the database as it stands
  with this shell's chain names. Good, it prints
  `ok: revision <n>, <m> markets on <v> venues`, then a
  `row left out: <table> <key>` line for each fee or retention row whose
  venue's exchange this binary does not know, exit 0. Refused: every
  violation, one per line, as validation writes them, then
  `refused: the node would not load this manifest`, on standard error, exit 6.
- **`manifest log [--limit <n>] [--json]`** prints one line per change record,
  newest first: its id, its time in UTC, the command, the table, the key, one of
  `added`, `changed` or `cleared`, and the note if there is one. The limit is 20
  by default and 1,000 at most.

With `--json` a command that reaches its read prints one JSON object on standard
output in place of its text, holding `command`, `revision` and `errors` (the
violation lines). For `list` it also holds `tables`, each table's rows as
objects keyed by column name with an unset column as `null`; for a good `check`,
`markets`, `venues` and `left_out`; for `log`, `changes`, each record's `id`,
`at`, `command`, `table`, `key`, `change` and `note`. A refused `check` holds
only `command`, `revision` and its violations in `errors`, and still exits 6.
A failure before the read (a usage error, a bad setting, a version mismatch or
a database failure) prints its text line on standard error and nothing on
standard output, whatever `--json` says.

### The changing commands

The commands that add, change or import rows share one order,
`node/src/manifest/command/change.rs`: connect; begin; take one fixed
transaction-level advisory lock; read all seven tables and the revision inside
the transaction; apply the change to the rows in memory; validate the result
with the chain names of the `DROPSET_NODE_RPC_<CHAIN>` variables that are set
and not empty; write the rows and a change record for each; commit; signal the
node as `reload` does. A row whose columns are unchanged is not written. A run
that changes no row still commits and signals the node, and prints only the
revision and the signal line, save an add whose row is already there ("The
adding commands").

- **The lock.** A second command waits for the lock up to the connection's
  10-second statement limit, or a shorter `lock_timeout` the server or role
  sets, then prints
  `dropset-node manifest <command>: another manifest command is running` on
  standard error and exits 1. Nothing was written.
- **Only a fee or a retention row is cleared.** A change that clears any other
  row prints `<table> <key>: only a fee or a retention row is cleared` after the
  `dropset-node manifest <command>:` prefix, on standard error, and exits 1,
  before any write.
- **`--dry-run`** runs everything up to the commit, then rolls back and sends
  no signal. The output is the same, without the signal line, and ends with
  `dry run: nothing was written`. Its revision is the one its change records
  took before the rollback; the ids are not reused, so the real run's revision
  may be higher.
- **`--no-reload`** sends no signal; the signal line reads
  `not signalled (--no-reload)`.
- **`--note <text>`** is stored on each change record of the run: at most 200
  characters, not blank, with no line break or other control character. Any
  other note prints the command's usage line on standard error and exits 3.
- **The lines**, on standard output: one per row, `added <table> <key>`, with an
  added token's `address <a>` or venue's `contract <name> <a>` as stored on
  indented lines under it, `changed <table> <key>: <column> <before> -> <after>`
  (one line per column, text bare and any other value as JSON), or
  `cleared <table> <key>`; then `revision <n>`; then the signal line, in the
  words of `reload`: `signalled the node, pid <n>`, or
  `no running node; the manifest is read at the next start`, exit 0. A refused
  signal prints `could not signal the node, pid <n>: <the system's text>`, or
  `could not signal the node: <the system's text>` when the pid file could not
  be read, on standard error and exits 5; the change is written all the same.
- **A refusal.** When validation refuses the result, every violation is printed,
  one per line, as validation writes them, then `refused: nothing was written`,
  on standard error, exit 6. The list is not cut.
- **`--json`** prints one object on standard output in place of the text:
  `command`, `revision` and `errors` (the violation lines), plus `dry_run`,
  `changes` (each `table`, `key`, `before` and `after`, a row's columns as
  `list --json` prints them, `null` for an add's `before` or a clear's `after`)
  and `signal` (`sent`, `no_node`, `refused` or `skipped`). A refused signal
  still prints its line on standard error and exits 5.
- **Settings.** Beside the database variables and the chain names, they read
  `DROPSET_NODE_RUN_DIR`, as `reload` does. A bad one exits 2 before any
  connection.

### The adding commands

Each adds one row, in the order and with the four common flags above. A flag in
square brackets may be left out and then takes its column's default.

```text
manifest add-asset --symbol <S>
manifest add-chain --name <n> --kind <evm|solana> --gas-asset <S>
    --undo-depth <n> [--chain-id <n>] [--confirmations <n>]
    [--poll-secs <n>] [--data-fee <none|op_stack>]
manifest add-token --asset <S> --chain <n> --address <a> --decimals <n>
manifest add-venue --exchange <e> [--chain <n>]
    [--contract <name>=<address>]... [--depth <n>]
    [--reconcile-secs <n>] [--inactive]
manifest add-market --venue <name> --base <S> --quote <S> [--address <a>]
    [--base-decimals <n> --quote-decimals <n>]
    [--key-fee <n> --key-tick-spacing <n>] [--inactive]
```

- **`add-asset`** stores the symbol as typed.
- **`add-chain`** takes only the listed kinds and data fees; another word is a
  usage error.
- **`add-venue`** derives the name: the exchange, or `<exchange>-<chain>`.
  `--contract` may repeat, once per name, and is split at its first `=`.
- **`add-market`** derives the id: `<venue>:<address>`, or
  `<venue>:<base>-<quote>` with no address. Each bracketed pair comes together
  or not at all, else a usage error.

An address starting `0x` is stored in lower case, any other as typed.
`--inactive` adds the row switched off.

**A row already there.** When the same row exists the command prints
`already there: <table> <key>` alone and exits 0: no change record, no signal,
the revision unmoved. When a row with its key differs, each column that does is
an `error: <table> <key>: already there with <column> <stored>, not <given>`
line, then `refused: nothing was written`, on standard error, exit 6. With
`--json` both print the common object with `changes` empty, `signal` `skipped`
and the `error:` lines, if any, in `errors`.

`node/src/manifest/command/new_row.rs` builds a row from its values, apart from
the flags they came from.

## The cost board

`node/src/cost/` holds the one `CostBoard`, the node's current fees and
chain costs. `current()` hands out the current `Arc<CostState>`. Each fee
or chain writer replaces one part and publishes a new state that shares the
other part's `Arc`, and `set_manifest` rebuilds both, so a reader never
sees a half-written state and a state already handed out never changes. One
standard-library mutex guards the inputs and the current state together;
it is never held across an await, and a poisoned lock is recovered.

There are four writers: `set_manifest(manifest)`, which the manifest loader
calls at the start's load and at each reload that loads; and, with no caller
yet, `set_venue_fees(readings)`, for a fee task after a good read;
`set_stored_fees(readings)`, for the stored read; and
`set_chain_costs(entries)`, for a chain task. A fee writer hands in a
`FeeReading` (a rate and when it was read) per market. The last three replace
the entries they name and leave every other market's alone. The board holds
listed markets only: `set_manifest` drops every entry and kept reading of a
market no longer listed, and a write naming a market that is not listed, or of
the wrong kind, is dropped and counted (`dropped_writes`), not an error. So the
stored read must follow the first `set_manifest`, and a market a later reload
newly lists has no stored reading until the stored read runs again. A chain
writer hands in a market's `Costs` only once every part that applies is known.

After each fee write the board works the table out again, in one function with
no clock and no I/O. An exchange market's fee is the first of: its hand fee (the
market's own row, else its venue's), with `source` `Setting` and `observed` the
fee row's `created_at`, so the board reads no clock; the exchange's last reading
in this run, however old; and the stored reading. A reading from this run beats
a stored one whatever their times, and a reading under a setting is kept, so
removing the setting at a reload shows it at once. A market with none of the
three has no entry. `paid_in` and `rounds` come from the exchange's `fee_terms`.

## The load counters

`node/src/load/` holds how busy and how late each venue is. The state store
records into it inside `publish`, so no adapter carries telemetry code, and
the heartbeat reads it ("The venue lines and falling behind").

- **The histogram** counts durations in microseconds in 105 fixed buckets,
  from 1 microsecond to 60 seconds, four to each doubling. A value under
  1 microsecond lands in the first bucket and one over 60 seconds in the
  last. Each bucket is one atomic number, so recording takes no lock. A
  take reads each bucket and zeroes it, one after another, so a value
  recorded meanwhile lands in this take or the next, never both. From a
  take, the 99th percentile is the top of the first bucket at or under
  which 99 in 100 of the values fall, at most about a fifth above the true
  value up to 60 seconds; a value over 60 seconds reads as 60 seconds. It
  is `None` when the take holds nothing. It reads in microseconds, or in
  whole milliseconds rounded up, so a lag under 1 ms is 1.
- **The per-venue counters** are one set per venue instance, shared by every
  market of the venue: a total of updates, a total of resyncs, and histograms of
  update lag and venue lag. `venue_load()` returns the store's side,
  `VenueLoad`, which is cloned to each market and only records, and the
  heartbeat's side, `VenueLoadReader`, which is not `Clone` and takes with
  `&mut`, so only its one holder takes. The totals are `Total`s, which can only
  be added to and read; the heartbeat subtracts the total it last printed.
- **A live copy** (`record_live`) adds an update, an update lag of the
  publish's clock reading less the copy's `received`, and, when the copy
  has a venue time, a venue lag of `received` less that time. Both are
  wall-clock microseconds through `UnixMicros::since`, so a negative lag
  counts as zero. A change into syncing (`record_resync`) adds a resync.
- **The status counts** are three gauges, live, syncing and excluded. The
  store counts each market's first state as syncing when it adds the
  market, at build or at a reload, and each change of status inside
  `publish` (`record_status`), adding the new status before taking off
  the old. A market a reload removes is published as excluded, then taken
  off the counts (`record_removed`); a writer outliving the reload records
  no load through the removed entry.

**The load test** (`node/tests/load/`) drives a synthetic load through the real
parts: a synthetic adapter per venue instance, 8 of them over 40 markets, run by
the real supervisor, publishing through the real store, with every copy's raw
message going through the real queue and writer into the counting sink. It is
compiled into the binary's own test build, never into the binary, and needs no
database. The CI pass, 500 updates a second for 2 seconds, asserts counts only:
no record dropped, each venue's `updates` over its `heartbeat venue` lines equal
to the copies it published, one status record per change, and the sink's count
equal to every record sent. The full run, `make node-load-test` on a quiet
machine, holds 500 a second for 60 seconds and then 5,000 a second for 10,
asserts the same counts and an update lag under 1 ms at the 99th percentile over
the sustained minute, read in microseconds from a never-taken copy of the
histogram that exists in the test build only. It prints the burst's percentile;
the peak memory is read, printed and asserted under 1 GB on Linux only, from
`/proc/self/status`. No CI job runs it: `make test-postgres`, which runs every
ignored node test, leaves it out through `POSTGRES_TEST_FILTER`. On staging
there is no synthetic load: the node's own `heartbeat venue` and
`falling behind` lines are the measure.
