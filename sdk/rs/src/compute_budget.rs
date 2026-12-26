//! The compute budget a client sets on a single-instruction `swap`
//! transaction: a compute-unit limit and a heap frame.
//!
//! With no `SetComputeUnitLimit`, the runtime grants 200k CU per non-builtin
//! instruction, shared across the transaction, so a bare `swap` gets 200k. A
//! take's cost is the entries it visits: the legs it fills, at most
//! `MAX_LEGS_PER_SWAP` (13), plus the entries it skips. It ends its walk once
//! its own remaining input is dust, but an entry whose level or vault cap
//! prices to zero input is still skipped, so a book quoted with dust-sized
//! levels makes a take pay for entries it never fills.
//!
//! Measured in `programs/dropset/tests/flip.rs` on a ten-vault book, the
//! default vault cap, each figure the same on every run because the test
//! fixture's keys are fixed per test:
//!
//! - eight hostile vaults' one-atom dust ahead of two honest vaults, 128
//!   entries skipped before 13 filled legs with the platform fee: 489,384
//!   CU, and 490,766 behind the [`SWAP_HEAP_FRAME_BYTES`] frame clients send;
//! - nine hostile vaults ahead of one honest one, 144 skipped before 13
//!   legs: 521,259 CU, and 522,641 behind the frame;
//! - both shapes behind the frame with Token-2022 legs (quote, base or
//!   both): 497,453 to 539,575 CU, on keys not ground to first-bump ATAs,
//!   so each reading carries its keys' rejected bumps at 1,500 CU each;
//! - the nine-hostile take on a quote leg with an active 1% transfer fee,
//!   which a Sell pays on its quote payouts and still settles: 546,055 CU,
//!   the costliest take measured;
//! - nine vaults quoting one-atom bids ahead of one honest vault, taken by a
//!   Sell on a cold book: 350,800 CU;
//! - the fee-bearing take at the leg cap on a fully flipped book: 234,005 CU,
//!   243,438 on a Token-2022 quote leg;
//! - a cold take fits eleven legs in the 200k a bare `swap` gets, the
//!   twelfth crossing it, so no take at the leg cap fits it.
//!
//! [`SWAP_COMPUTE_UNIT_LIMIT`] was sized as the framed eight-hostile take
//! plus a 56,396 CU margin when the cap was 19. The cap is now sized to the
//! limit instead (see `MAX_LEGS_PER_SWAP`): the limit clears the costliest
//! measured take by 3,945 CU (under 1%) on its keys, about two rejected
//! bumps, so not for every key draw. Buy-side dust takes, including the mirror on a
//! fee-bearing base leg, are not measured. No transfer hook runs inside a
//! take, whenever its program is set: the leg CPIs pass `transfer_checked`
//! no hook accounts, so Token-2022 refuses a hooked transfer (see
//! `programs/dropset/tests/token_2022_extensions.rs`). One static limit,
//! not one sized per take from simulation, is the ruled design. A priority
//! fee is charged on the requested limit, not the units consumed, so the
//! gap between the limit and an ordinary take is paid on every swap, and
//! the limit is no higher than the 56,396 CU margin needs. Raising the
//! vault cap scales the flush and the walk, by up to sixteen entries a
//! vault, so a cap change re-measures those tests and this limit first.
//!
//! The limit does **not** lift the leg cap: a take fills at most
//! `MAX_LEGS_PER_SWAP` legs whatever its compute budget, and keeps the budget
//! it could not spend past them, so a client sweeping deeper sends another
//! swap rather than assuming one transaction clears the book.
//!
//! Beside the limit, a client sends a `RequestHeapFrame` of
//! [`SWAP_HEAP_FRAME_BYTES`]. The program's allocator ends at the 256 KiB
//! maximum frame, so the request makes those bytes usable and raises the
//! heap bound. The fee-bearing take at the leg cap fits the 32 KiB default
//! heap on every flipped book the tests build; a deeper book's reservation,
//! about 640 B a vault, outgrows it (sixty vaults fault without the frame
//! and complete behind it). The frame costs 8 CU per 32 KiB past the
//! first, 56 CU, on every program invocation in the transaction, CPIs
//! included: 1,382 CU on the eight-hostile take.
//!
//! Both bind the taker bot and the TUI's swap probe, which each send a bare
//! `swap`. Two paths set neither on purpose. The frontend's direct swap sets
//! no limit and relies on the default budget of its three instructions (two
//! ATA creates beside the swap, 600k less what the creates use), because a
//! preset limit would suppress the wallet's priority fee. A routed swap is an
//! aggregator's: the [`crate::adapters`] hand it one swap instruction inside
//! a transaction it composes and budgets.

/// The `SetComputeUnitLimit` a client sends ahead of a bare `swap`, 20,060
/// CU over the costliest measured take behind the client heap frame
/// (529,940 CU, on its test keys). See the module docs for the
/// measurements and which clients it binds.
pub const SWAP_COMPUTE_UNIT_LIMIT: u32 = 550_000;

/// The `RequestHeapFrame` a client sends ahead of a bare `swap`: 256 KiB, the
/// runtime's maximum, which the program's allocator uses in full. See the
/// module docs.
pub const SWAP_HEAP_FRAME_BYTES: u32 = 256 * 1024;
