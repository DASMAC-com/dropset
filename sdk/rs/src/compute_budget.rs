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
//!   entries skipped before 13 filled legs with the platform fee: a Sell costs
//!   487,143 CU, and 488,525 behind the [`SWAP_HEAP_FRAME_BYTES`] frame clients send;
//! - nine hostile vaults ahead of one honest one, 144 skipped before 13
//!   legs: a Sell costs 519,018 CU, and 520,400 behind the frame;
//! - both shapes, sold behind the frame with Token-2022 legs (quote, base or
//!   both): 495,212 to 537,334 CU, on keys not ground to first-bump ATAs,
//!   so each reading carries its keys' rejected bumps at 1,500 CU each;
//! - the nine-hostile take on a quote leg with an active 1% transfer fee,
//!   which a Sell pays on its quote payouts and still settles: 543,814 CU,
//!   the costliest Sell measured;
//! - the Buy mirrors, behind hostile asks priced below 1: with eight hostile
//!   vaults 516,656 CU, 519,538 behind the frame and 529,645 to 537,971 on
//!   Token-2022 legs; with nine, 561,403 CU, 559,785 behind the frame (on
//!   other keys) and 561,718 to 573,973 on Token-2022 legs;
//! - the nine-hostile Buy on a base leg with an active 1% transfer fee, which
//!   a Buy is paid in: 577,200 CU, the costliest take on the pinned keys;
//! - the framed nine-hostile Buy with no platform fee, as the taker bot and the
//!   TUI send it: 523,963 CU, and 527,396 to 533,397 on Token-2022 legs;
//! - nine vaults quoting one-atom bids ahead of one honest vault, taken by a
//!   Sell on a cold book: 348,569 CU, and 366,015 for the Buy mirror;
//! - the fee-bearing take at the leg cap on a fully flipped book: 231,764 CU,
//!   241,197 on a Token-2022 quote leg;
//! - a cold take fits eleven legs in the 200k a bare `swap` gets, the
//!   twelfth crossing it, so no take at the leg cap fits it.
//!
//! [`SWAP_COMPUTE_UNIT_LIMIT`] was sized as the framed eight-hostile take plus a
//! 56,396 CU margin when the cap was 19. The cap is now sized to the limit instead
//! (see `MAX_LEGS_PER_SWAP`), measured on Sells: it clears the costliest Sell by
//! 6,186 CU on its keys, about four rejected bumps, so not for every key draw.
//!
//! **The limit does not cover every Buy.** A Buy costs more per skipped entry, so one that
//! pays a platform fee into an account it creates, skips nine vaults' 144 entries on a
//! flipped book and fills to the leg cap overruns the limit, the costliest pinned one by
//! 27,200 CU, and fails for compute when sent with it. Paying into an existing account saves
//! about 9k CU, which fits on SPL legs (547,529 at most over four draws, no test pinning it)
//! but on Token-2022 legs mostly does not. A caller that charges a platform fee needs a
//! higher limit to cover it. The eight-hostile Buys fit, the costliest by 12,029 CU, and so
//! do the nine-hostile ones with no platform fee, by 16,603. The tests pin all three. Keys
//! can still beat that last margin: one draw read 550,316 CU.
//!
//! No transfer hook runs inside a take, whenever its program is set: the
//! leg CPIs pass `transfer_checked` no hook accounts, so Token-2022 refuses a
//! hooked transfer (see `programs/dropset/tests/token_2022_extensions.rs`). One
//! static limit, not one sized per take from simulation, is the ruled design. A
//! priority fee is charged on the requested limit, not the units consumed, so the
//! gap between the limit and an ordinary take is paid on every swap, and the limit
//! was set no higher than its first margin needed. Raising the vault cap scales the
//! flush and the walk, by up to sixteen entries a vault, so a cap change
//! re-measures those tests and this limit first.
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
//! ATA creates beside the swap, 600k less what the creates use, which is not
//! measured to cover the costliest Buy), because a
//! preset limit would suppress the wallet's priority fee. A routed swap is an
//! aggregator's: the [`crate::adapters`] hand it one swap instruction inside
//! a transaction it composes and budgets.

/// The `SetComputeUnitLimit` a client sends ahead of a bare `swap`. It clears
/// every Sell measured, but not a Buy that pays a platform fee behind nine
/// dust-quoting vaults. See the
/// module docs for the measurements and which clients it binds.
pub const SWAP_COMPUTE_UNIT_LIMIT: u32 = 550_000;

/// The `RequestHeapFrame` a client sends ahead of a bare `swap`: 256 KiB, the
/// runtime's maximum, which the program's allocator uses in full. See the
/// module docs.
pub const SWAP_HEAP_FRAME_BYTES: u32 = 256 * 1024;
