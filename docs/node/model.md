# The node's model

## The model

`node/src/model/` holds the types the rest of the node counts in, the label,
status and state every market carries, the error every task returns and the
trait every adapter implements. It is not named `core`, since a module of that
name in the crate root hides Rust's own `core` there.

- **`Amount(pub u128)`** is a count of a token's smallest units, as one
  market counts them: the unit belongs to the market, not the asset, so
  an amount means something only beside its market and side. It has no
  `+`, `-`, `*` or `/` and no `From` a smaller integer; it is made by
  writing `Amount(n)`. `checked_add` and `checked_sub` return `None`
  rather than wrap. `Display` prints the bare integer.
- **The two rounding functions**, `mul_div_down(mul, div)` and
  `mul_div_up(mul, div)`, are the only divisions in the model. The
  product is held in 256 bits (`ruint`, which no public type carries),
  so it cannot overflow part-way; a zero divisor or a result past 128
  bits is `None`. Rounding up is the rounded-down result plus one when
  there is a remainder, and `None` if that does not fit.
- **`FeeRate`** is parts per billion, never above 100% (`from_ppb`, or
  `from_millionths` for a pool's fee unit). `of_up(amount)` rounds the fee up
  and is at most `amount`, so it returns an amount, not an optional one; how a
  venue itself rounds is data, the `FeeRounding` on its `VenueFee`.
  `value_within(budget)` is the largest value whose value plus fee fits the
  budget, and `value_to_net(target)` the smallest whose value minus fee reaches
  the target, `None` at 100% or when it does not fit. `of_down`,
  `value_within_down` and `value_to_net_down` are the same three with the fee
  rounded down.
- **`UnixMicros(pub u64)`** is microseconds since 1970. `since` gives the
  gap, zero if the other time is later, so a clock stepping back never
  makes an age huge. `now` is the one read of the wall clock into it; a
  clock before 1970 reads as zero.
- **`Side`** is `SellBase` (base in, quote out, against the bids) or
  `BuyBase` (quote in, base out, against the asks).
- **The ids** (`id.rs`): the four text ids (`AssetId`, `ChainName`,
  `VenueId`, `MarketId`) are cheap-to-clone text, each with a private field,
  `as_str()`, `Display` and `Ord`, so an ordered map can key by them. Each
  `parse(text)` checks the shape and nothing else; whether the name is a real
  row is the manifest's check. **`AssetId`** is a letter, then 1 to 9 letters
  or digits, case kept and compared exactly (`EURC`, `tGBP`). **`ChainName`**
  is a lower-case letter, then 1 to 19 lower-case letters or digits (`base`).
  **`Exchange`** is a closed enum (`kraken`, `coinbase`, `orca`, `uniswap-v3`,
  `uniswap-v4`, `aerodrome`): `from_name` gives `None` for a name it does not
  know, and `Exchange::ALL` lists every variant. No exchange's name is
  another's followed by a hyphen, so **`VenueId`**, an exchange's name
  optionally followed by a hyphen and a chain name (`aerodrome-base`), reads
  one way. **`MarketId`** is a venue id, a colon, then `BASE-QUOTE` or a pool
  address of 32 to 66 letters and digits (`coinbase:EURC-USDC`). **`Token`**
  is an asset and its decimals as one venue counts it, its fields public and
  holding no range. A market has no type beyond its id, and no id is
  serialized.
- **`parse_decimal(text, decimals)`** is the one way a venue's text becomes a
  whole number: `"1.25"` at 2 decimals is 125, exactly or not at all. It takes
  digits (only the ten plain ones) with an optional point (`12`, `.5`, `5.`,
  `007`), then optionally `e` or `E`, an optional sign and one or more digits
  (`1e-7`, `2.5E3`); anything else is refused. More decimals than asked for is
  `TooPrecise` unless the extra digits are all zeros, and nothing is ever
  rounded; a value past 128 bits is `TooLarge`. Text over 80 bytes is `TooLong`
  before any of it is read, and an exponent never becomes a power of ten, so a
  hostile number costs at most 80 bytes of work. Its error has fixed text and
  carries none of the input. `parse_amount` and `parse_price` (64 bits) wrap it,
  and `format_decimal` writes a value back with all its decimals, so parsing its
  output gives the same number up to 78 decimals (past that the text is over 80
  bytes).
- **`StateVersion`** is the label on each copy of a market the node
  keeps: `generation`, the number of the market's rebuild (0 for the
  first copy in a run), `count`, how many labels that generation handed
  out before this one, and `mark`, the venue's own label. A **`Mark`**
  is Coinbase's `Sequence` number, the Kraken `Checksum` the node
  reproduced, the highest Solana `Slot` of any account in the copy, or
  the last EVM log applied (`Block`: number, hash and log index).
  Neither type is ordered: `newer_than` is the only comparison, `None`
  across generations and the higher `count` inside one. The state store
  hands the values out.
- **`Status`** is `Syncing`, `Live` or `Excluded(Reason)`. A
  **`Reason`** carries no text, and `as_str` gives its snake-case name:
  `disconnected` (the connection is down, or the adapter failed or is
  being started again), `gap` (a sequence number was skipped),
  `checksum_mismatch` (the node's book does not reproduce the venue's
  checksum), `reorg` (the chain rolled back further than the node can
  undo, or the undo did not match), `silent` (nothing arrived for longer
  than the venue's limit on a connection that claims to be up), `crossed`
  (best bid at or above best ask), `invalid_message` (a message that
  cannot be read or breaks a rule), `model_error` (a pool model returned
  an error), `reconcile_mismatch` (a full re-read differs from the
  node's copy), `unsupported` (a pool the node refuses), `halted` (the
  venue says the market is not trading) or `removed` (a manifest reload
  took the market away). The adapter raises every reason but `removed`,
  which only the state store raises; the supervisor also raises
  `disconnected` once an adapter has ended. A missing fee excludes no
  market.
- **`AdapterError`** is what every kind of task returns: `Config` (the
  manifest entry cannot be run as written), `Auth` (the venue refused
  the credentials) or `Failed` (anything else the task cannot recover
  from). Its text is the node's own words, never a venue's bytes, and
  `Display` prints it.
- **The quote's data** (`quote.rs`) is what a quote is asked and how it
  fails. A `QuoteRequest` is a side, a `Specified` amount and the
  caller's `now` (the quote reads no clock). `ExactIn` is the most the
  taker gives, which no answer exceeds; `ExactOut` is what the taker
  wants, which a full answer never undershoots.
- **A venue's fee** (`VenueFee`) is a rate, the token it is paid in
  (`FeeToken`: `Base`, `Quote`, `Input` or `Output`, stated per market,
  never assumed), its `FeeRounding` (`Down` only where the venue's rule
  is known exactly, else `Up`), its `FeeSource` (`Setting` from the
  manifest, `Venue` read this run, `Stored` from an earlier run) and
  when it was read. `FeeToken::side_for(side)` gives the `FeeSide`, the
  answer amount that holds it: `Base` is the input when selling base and
  the output when buying, `Quote` the reverse. An answer lists it as a
  `FeeCharge`, already inside that side's amount.
- **The cost types** (`cost.rs`) are what a quote is handed besides a
  market's state. A `FeeTable` maps each exchange market to its `VenueFee`;
  an on-chain market's fee is in its snapshot. `ChainCosts` maps each
  on-chain market to its `Costs`: a `chain_fee` (gas on an EVM chain, the
  base fee plus the priority fee on Solana) and a `tip` to a block builder,
  each `None` where it does not apply, never where it is not yet known;
  `Costs::NONE` is what an exchange market's answer carries. A `Cost` is an
  amount of an asset at its decimals, its `CostSource` (`Chain`, from the
  chain's RPC, or `Relay`, from a block-building service) and when it was
  read. A `CostState` holds the two as `Arc`s: `venue_fee` gives a market's
  fee (`None` is `FeeUnknown`) and `chain_costs` its costs (`None` on an
  on-chain market is `ChainCostUnknown`). `Exchange::fee_terms` is the token
  an exchange's fee is paid in and its rounding, `Input` and up on Kraken,
  `Quote` and up on Coinbase, `None` for every on-chain kind.
- **A partial fill** (`Fill::Partial`) means the held state ran out; its
  `PartialReason` is `BookExhausted` (the whole book was held), `DepthLimit`
  (the side is as long as the subscribed depth, so the real book may be deeper)
  or `TicksExhausted` (a pool's held range). Rounding to a size step is never
  partial.
- **`QuoteError`**, in its declared order, which is also the precedence when
  more than one applies: `ZeroAmount`, `FeeUnknown`, `FeeStale { age_secs }`
  (pools only), `ChainCostUnknown` (pools only), `Unsupported`, `EmptyBook`,
  `BelowMinimum { min, unit }` (`min` is the smallest amount that passes, in the
  `MinUnit`, base or quote), `Overflow` and `Model`.
- **`QuoteAnswer`** is what a quote returns: the `market` and `version`
  quoted, `amount_in` (all that leaves the taker's balance at the venue, the
  fee included when paid in the input token), `amount_out` (all that arrives,
  after the fee when paid in the output token), the `Fill`, the `FeeCharge`,
  the `Costs` (beside the amounts, never inside; both `None` on an exchange)
  and `steps`, the levels or ticks touched. Neither amount is zero; in rounds
  up, out rounds down. A full `ExactIn` answer spends at most the request and
  a full `ExactOut` one delivers at least it, each off by under one size
  step's worth; a partial `ExactIn` answer spends less than the request by
  more than rounding, and a partial `ExactOut` one delivers less. Answers
  compare equal field by field, so a replay can check one.
- **The `Quote` trait** is what every snapshot implements: its `market`, its
  `version`, when the node `received` the last message applied, the venue's
  own `venue_time` on it (`None` where it sends none), and
  `quote(&QuoteRequest, &CostState)`. `quote` is pure (the same snapshot,
  request and cost state give an equal answer; no network, clock or logging),
  never panics, and returns every failure as a `QuoteError`. On a book the
  only cost it reads is `CostState::venue_fee`.
- **The order rules and a level** (`book.rs`): **`OrderRules`** is a
  `size_step` (above zero) and a `min_size` (zero when the exchange states
  none), both in base units, and an optional `min_value` in quote units before
  any fee; the largest order and the price step are left out on purpose. A
  **`Level`** is a `price` in ticks and a `size` in base units.
- **`BookSnapshot`** is one checked copy of an exchange's order book: the
  market, its `StateVersion`, the exchange's own time on the last message
  applied (`venue_time`, optional), when the node received it, the
  `price_decimals` (a price is its ticks over ten to this power, in whole quote
  per whole base), the rules, the decimals this exchange counts sizes and costs
  in for the market, the bids best (highest) first and the asks best (lowest)
  first, either possibly empty, and the `depth_limit` subscribed to (`None`
  where the exchange sends the whole book). Its fields are private, each read
  through a method of its name, so `BookSnapshot::new(BookParts)` is the one way
  to make one. `new` also works out and keeps, privately, the power of ten
  `e = quote − base − price` decimals. `top(n)` lends the best `n` levels of
  each side, all of a shorter side, and copies nothing. **`Snapshot`** is the
  copy of any market's state: `Book`, or `Pool(PoolSnapshot)`, an enum of pool
  kinds whose one kind so far is `Whirlpool`, Orca's (`orca/snapshot.rs`). A
  **`WhirlpoolSnapshot`** holds the decoded pool account whole, its held tick
  arrays (at most six, ascending, each present one behind its own `Arc`), the
  oracle, each mint's transfer fee chosen for the clock's epoch, `base_is_a`,
  the two decimals, and the chain's time with when the node read it;
  `venue_time` is the chain's time. Like a book, it is built only by
  `WhirlpoolSnapshot::new(WhirlpoolParts)`, which refuses, the first found: a
  present array whose account names another pool, arrays not evenly spaced by
  the pool's width (or more than six), an oracle on a pool with no adaptive fee
  or none on one that has it, and a mint pair that is not the pool's; the
  adapter is to turn each into `InvalidMessage`. The one other way to make one
  is from a stored sample's body (`records.md`, "The database"). `fee_in` picks
  a mint's transfer fee for an epoch: the newer once the epoch reaches its
  start, else the older. **Its quote** (`orca/snapshot/quote.rs`) is Orca's own
  core crate, `swap_quote_by_input_token` for an exact input and
  `swap_quote_by_output_token` for an exact output, at zero slippage; the node
  adds no swap math. The crate's stated token is A when the token whose amount
  the request states (the base on a sell with an exact input or a buy with an
  exact output, the quote token otherwise) is A. The arrays handed are the
  program's walk for the direction, an `Absent` one as 88 unused ticks. The time
  handed is `chain_time` plus the whole seconds from `chain_time_read` to the
  request's `now` (`chain_time` for an earlier `now`); `quote_at` takes an
  explicit chain time instead, for a replay. The refusals, in order:
  `ZeroAmount`; `ChainCostUnknown`; `Unsupported` for a chain time out of range,
  a time before the oracle's trade-enable time, or no array to hand over;
  `Overflow` for an amount past 64 bits; then `Unsupported` for a size past the
  held arrays' reach (the crate's broken array sequence, never a partial fill),
  `Model` with the crate's word for any other crate error, `Unsupported` for an
  amount rounded to zero, and `Model` for a fee rate above 100%. An answer is
  always `Full`: its amounts are the crate's input and estimated output, after
  transfer fees; the venue fee is the crate's trade fee, on the input, at its
  highest applied rate, source `Venue`, observed when the copy was received; the
  chain costs are the cost state's; `steps` is 0.
- **`BookError`** is why `new` refuses, the first found in this order:
  `BadRules` (a zero size step), `BadScale` (`e` above 19 or below −38), then
  the bids' levels and then the asks', each side `ZeroPrice`, `ZeroSize` and
  `Unsorted` (not strictly falling bids or rising asks; a repeated price
  counts), and last `Crossed` (both sides hold a level and the best bid is at
  or above the best ask). A size off the step and a side past the depth limit
  are not refused. The book adapter is to turn `Crossed` into
  `Excluded(Crossed)` and any other refusal into `Excluded(InvalidMessage)`.
- **A level's value** is `size × price × 10^e` when `e` is zero or more,
  exact, and `size × price ÷ 10^−e` when it is below, rounded against the
  taker: down when the taker receives quote (a sale into the bids), up when
  the taker pays it (a purchase from the asks). Each level, and the part
  taken of one, is valued on its own; products are held in 256 bits, and a
  value or a sum past 128 bits is `QuoteError::Overflow`.
- **The four walks** (private to `book.rs`) settle a side on an order: a
  whole number of size steps (the step applies to the order's total) never
  above the side's reach, its sizes' sum stepped down. Taking an order
  walks from the best level, each whole until the last, which gives what is
  still missing. Selling a fixed base steps it down and buying one steps it
  up, each capped at the reach. Buying for a quote budget takes the most
  base the asks give for it, stepped down; selling for a quote target the
  least base the bids pay it for, stepped up and capped at the reach. A walk
  gives the order, its value, the levels touched and whether the side ran
  out (the reach was the lesser, the whole side costs less than the budget,
  or the order's value is under the target). It allocates nothing, reads a
  level at most twice and may give an order of zero.
- **`BookSnapshot::quote_with(&QuoteRequest, &VenueFee)`** turns a walk into
  a **`BookQuote`**: `amount_in`, `amount_out`, the `FeeCharge`, the `Fill`
  and the `steps` (levels touched). It is pure and never panics. Selling
  `ExactIn` or buying `ExactOut` fixes base; the other two fix quote. The
  fee sits on `paid_in.side_for(side)` and is worked out once, on that
  side's traded amount, rounded as the fee's `rounds` says (`of_up` or
  `of_down`). A fee on the fixed end moves the walk's input: `ExactIn(x)`
  with the fee on the input walks `value_within(x)`, a budget left room for
  the fee, and `ExactOut(y)` with it on the output walks `value_to_net(y)`,
  a target grown to net it (each `_down` when the fee rounds down;
  `value_to_net` giving no answer is `Overflow`); otherwise the walk is
  given the request. A fee on the input is added to
  `amount_in`, one on the output taken from `amount_out`, so a fee in base
  leaves the base amount off the size step. The minimums apply to the order
  and its value before any fee: an order of zero or under `min_size` is
  `BelowMinimum` in base with `min` the smallest size that passes
  (`min_size` stepped up, at least one step); then a value under
  `min_value` is `BelowMinimum` in quote; then an answer amount of zero is
  `BelowMinimum` of one unit in its token. An empty side is `EmptyBook`
  before any minimum. A side that ran out is `Partial(DepthLimit)` when it
  holds at least `depth_limit` levels, else `Partial(BookExhausted)`. The
  error given is the first found in this order: `ZeroAmount`, `EmptyBook`,
  `BelowMinimum`, `Overflow`, save a sum past 128 bits before a minimum can
  be judged, which is `Overflow`.
- **A book's `Quote`** (`book.rs`) returns the snapshot's own `market`,
  `version`, `received` and `venue_time`. Its `quote` gives `ZeroAmount` for a
  zero request, then `FeeUnknown` when `CostState::venue_fee` has no fee for the
  market, then calls `quote_with` with that fee and returns any error it gives.
  The answer is the snapshot's market and version with the `BookQuote`'s
  amounts, fill, fee and steps, and `Costs::NONE`, since an exchange has no
  chain fee and no tip. It ignores the request's `now`. `Snapshot` and
  `PoolSnapshot` implement `Quote` by passing each call to their variant.
- **`MarketState`** (`state.rs`) is what the node holds for one market:
  `Syncing { since }`, `Live { snapshot, since }` or
  `Excluded { reason, since }`. Only `Live` holds a copy, an
  `Arc<Snapshot>` never changed after it is built, so a live market with no
  copy, or a set-aside one with an old copy, cannot be written. `since` is
  when the market entered its status, not when it last changed: a live
  market on its thousandth copy keeps the `since` of its first, and a change
  of reason is a change of status with a new `since`. The state store
  stamps it. `status()` gives the `Status`, `since()` the time, and
  `snapshot()` the copy, `Some` only when live.
- **`Publish`** is the update an adapter hands the state store: `Syncing`,
  `Live(Arc<Snapshot>)` or `Excluded(Reason)`. It carries no `since`.
- **`Adapter`** (`adapter.rs`) is the trait every venue's adapter
  implements, one method, `run(self, ctx: TaskContext)`, returning a
  sendable future of `Result<(), AdapterError>`. It has no `venue()` or
  `markets()`, since the supervisor has both from the manifest. `run`
  connects, loads, follows the venue and rebuilds a copy it can no longer
  follow; it returns only when told to stop (`Ok(())`) or on an error it
  cannot recover from; once its stop has fired it returns `Ok(())` within
  the deadline the runtime gives; and while it runs it is the only writer
  of its markets' state. Placing orders is not on this trait.

The node keeps no float. Clippy denies float arithmetic for the whole
crate (`node/Cargo.toml`), and a line outside the model may allow it only
with a written reason, which the crate requires of every allow; inside
the model the lint is forbidden, so no line can allow it. Clippy cannot
refuse a float *type* (its `disallowed-types` does not fire on `f64`), so
the `node-no-float-types` lint hook fails on the words `f32` or `f64`, or
a number suffixed with either, in a node source line before any `//`
comment. Neither catches a float that never names its type, such as an
unsuffixed literal handed to a library. The supervisor's random wait is
integer arithmetic for the same reason.

Inside the model a forgotten check fails lint: Clippy refuses integer
arithmetic that could overflow and every `as` conversion, so a sum is a
checked call and a conversion a `try_from`, and refuses `unwrap`,
`expect`, indexing, `panic!`, `todo!`, `unimplemented!` and
`unreachable!`. A test panics to fail, so the root `clippy.toml`
allows `unwrap`, `expect`, indexing and `panic!` in test code; a test
module may allow any of the others with a written reason. No model type is
serialized.
