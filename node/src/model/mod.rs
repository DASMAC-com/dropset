//! The types every other part of the node counts in: an amount of a
//! token's smallest unit and its two rounding functions, a fee rate, a
//! time and a side (`docs/node.md`, "The model").
//!
//! Nothing in this module may panic or lose a value quietly. So beyond the
//! crate's own settings it refuses plain integer arithmetic that could
//! overflow and every `as` conversion (each sum is a checked call, each
//! conversion a `try_from`), and it forbids float arithmetic outright, so
//! no line here can allow it again. The panicking shortcuts are denied for
//! the same reason; a test may allow them, since a test panics to fail.

#![forbid(clippy::float_arithmetic)]
#![deny(
    clippy::arithmetic_side_effects,
    clippy::as_conversions,
    clippy::expect_used,
    clippy::indexing_slicing,
    clippy::panic,
    clippy::todo,
    clippy::unimplemented,
    clippy::unreachable,
    clippy::unwrap_used
)]

mod amount;
mod fee;
mod side;
mod time;

pub use amount::Amount;
#[expect(unused_imports, reason = "used by the manifest and the book")]
pub use fee::FeeRate;
#[expect(unused_imports, reason = "used by the book and the quote")]
pub use side::Side;
#[expect(unused_imports, reason = "used by the market state")]
pub use time::UnixMicros;
