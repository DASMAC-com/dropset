//! Router / aggregator integration adapters.
//!
//! All off-chain router traits (Jupiter `Amm`, DFlow `Amm`, Titan
//! `TradingVenue`) want the same shape — build from an account, list
//! accounts to refresh, quote off-chain, emit a swap instruction — so the
//! router-agnostic core lives in [`amm`] ([`amm::DropsetAmm`]) and each
//! router module is a thin trait-mapping over it (book state via
//! [`crate::layout`], quotes via [`crate::matching`], swap ix via the
//! generated [`crate::instructions`] builder). See
//! interface/venues-and-integrators.md § 4 / interface/sdk.md § 6.
//!
//! - [`jupiter`] / [`dflow`] — the `Amm` trait. Drop-in upstream impls are
//!   gated on solana-crate version skew + each router's closed `Swap` enum.
//! - [`titan`] — the `TradingVenue` trait, plus an on-chain adapter module
//!   on Titan's side. Its quote must allocate nothing, average under a
//!   microsecond, and match the on-chain output exactly.
//!
//! The core builds `swap_exact_in` for every router. It reverts unless the
//! whole input is consumed, so the core's quote reports an input it cannot
//! fully fill as
//! [`amm::AmmError::CannotFill`]. The swap path accepts both token programs
//! through the token interface (classic SPL Token and Token-2022).
//!
//! No beethoven handler exists: beethoven is a library a calling program
//! links and brings no aggregator flow. `dropset-interface` is an off-chain
//! layout and simulator crate, and no on-chain CPI crate is built
//! (interface/sdk.md § 6).

pub mod amm;
pub mod dflow;
pub mod jupiter;
pub mod titan;

pub use amm::DropsetAmm;
