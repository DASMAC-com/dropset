//! The compute budget a client sets on a single-instruction `swap`
//! transaction: a compute-unit limit and a heap frame.
//!
//! With no `SetComputeUnitLimit`, the runtime grants 200k CU per non-builtin
//! instruction, shared across the transaction, so a bare `swap` gets 200k. A
//! take's cost is the entries it visits: the legs it fills, at most
//! `MAX_LEGS_PER_SWAP` (19), plus the entries it skips. It ends its walk once
//! its own remaining input is dust, but an entry whose level or vault cap
//! prices to zero input is still skipped, so a book quoted with dust-sized
//! levels makes a take pay for entries it never fills.
//!
//! Measured in `programs/dropset/tests/flip.rs` on a ten-vault book, the
//! default vault cap, each figure the same on every run because the test
//! fixture's keys are fixed per test:
//!
//! - **the worst take**, 491,887 CU: 128 one-atom dust entries skipped before
//!   19 filled legs, with the platform fee, on a book already flushed;
//! - nine vaults quoting one-atom bids ahead of one honest vault, taken by a
//!   Sell on a cold book: 329,017 CU;
//! - the fee-bearing take at the leg cap on a fully flipped book: 236,485 CU,
//!   245,887 on a Token-2022 quote leg.
//!
//! The ordinary fully flipped take is over the 200k a bare `swap` gets, so
//! every Rust client sends [`SWAP_COMPUTE_UNIT_LIMIT`]: the worst take plus a
//! margin of 58,113 CU (about 12%). The margin covers a program-address bump
//! search that costs another 1,500 CU step on different keys, and the budget
//! instructions' own small charge. One static limit, not one sized per take
//! from simulation, is the ruled design. A priority fee is charged on the
//! requested limit, not the units consumed, so the gap between the limit and
//! an ordinary take is paid on every swap, and the limit is no higher than
//! the worst take needs. Raising the vault cap scales the flush and the walk,
//! by up to sixteen entries a vault, so a cap change re-measures those tests
//! and this limit first.
//!
//! The limit does **not** lift the leg cap: a take fills at most
//! `MAX_LEGS_PER_SWAP` legs whatever its compute budget, and keeps the budget
//! it could not spend past them, so a client sweeping deeper sends another
//! swap rather than assuming one transaction clears the book.
//!
//! Beside the limit, every Rust client sends a `RequestHeapFrame` of
//! [`SWAP_HEAP_FRAME_BYTES`]. The program's allocator reads the real frame
//! size, so the request raises the heap bound: the fee-bearing take at the leg
//! cap fits ten vaults in the 32 KiB default heap and faults at eleven, and
//! completes on eleven to seventeen behind a 256 KiB frame. The frame costs 8
//! CU per 32 KiB past the first, 56 CU at the maximum, inside the margin.
//!
//! Both bind the taker bot and the TUI's swap probe, which each send a bare
//! `swap`. Two paths set neither on purpose. The frontend's direct swap sets
//! no limit and relies on the default budget of its three instructions (two
//! ATA creates beside the swap, 600k less what the creates use), because a
//! preset limit would suppress the wallet's priority fee. A routed swap is an
//! aggregator's: the [`crate::adapters`] hand it one swap instruction inside
//! a transaction it composes and budgets.

/// The `SetComputeUnitLimit` a client sends ahead of a bare `swap`: the
/// measured worst take, 491,887 CU, plus a 58,113 CU margin. See the module
/// docs for the measurements and which clients it binds.
pub const SWAP_COMPUTE_UNIT_LIMIT: u32 = 550_000;

/// The `RequestHeapFrame` a client sends ahead of a bare `swap`: 256 KiB, the
/// runtime's maximum, which the program's allocator uses in full. See the
/// module docs.
pub const SWAP_HEAP_FRAME_BYTES: u32 = 256 * 1024;
