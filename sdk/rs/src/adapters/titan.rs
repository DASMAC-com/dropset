//! Titan router adapter — `Titan-Pathfinder/integration-template`.
//!
//! A Titan venue is two modules from Titan's public template: an off-chain
//! venue module implementing the `TradingVenue` trait, and an on-chain
//! adapter module compiled into Titan's router. Both live in a fork of the
//! template; this module is what the off-chain half calls. The fork never
//! links this crate into the on-chain half, which builds `swap_exact_in`
//! from raw bytes.
//!
//! Titan's quote contract, as the template's suite checks it:
//!
//! - `quote` and `bounds` run under `assert_no_alloc` and average under a
//!   microsecond, so [`TitanBook::quote`] walks a [`TakeLadder`] built at
//!   state update instead of running the allocating simulator.
//! - The quote takes no clock. [`TitanBook::update`] takes the clock the
//!   venue read with the market, and the ladders are a snapshot at it. A
//!   level that expires before the swap lands is skipped on chain, so the
//!   take fills worse or short-fills and reverts; the quote cannot see it.
//! - An input the book cannot fully consume is `Ok` with
//!   [`TitanQuote::not_enough_liquidity`] set, never an error: every
//!   template error carries a `String`, which would allocate inside
//!   `bounds`. `swap_exact_in` reverts on such an input
//!   (`ExactInShortFill`), so Titan must not route it.
//! - Every quote carries a marginal [`TitanQuote::price`] in raw output
//!   atoms per raw input atom: positive on any non-empty book and never
//!   rising with size. A zero input, or one that fills no leg, carries the
//!   spot rate. Titan also checks that the price brackets each chord of
//!   the output curve within two output atoms; a chord crossing a level
//!   boundary can exceed that where one input atom buys many output atoms
//!   (`docs/interface/venues-and-integrators.md`, "The Titan module").
//!
//! | `TradingVenue` method        | Here                                       |
//! | ---------------------------- | ------------------------------------------ |
//! | `from_account`               | [`DropsetAmm::from_account`], [`TitanBook::new`] |
//! | `update_state`               | [`TitanBook::update`]                      |
//! | `get_token_info`             | [`DropsetAmm::leg_info`]                   |
//! | `quote`                      | [`TitanBook::quote`]                       |
//! | `generate_swap_instruction`  | [`DropsetAmm::swap_instruction`]           |
//!
//! Whether an input fills whole is not monotone in its size (a sub-atom gap
//! can sit at a level boundary: 100 fills, 101 cannot, 102 fills), so an
//! input inside the bounds Titan's search finds can still report
//! `not_enough_liquidity`. Both token programs are accepted through the
//! token interface; on a transfer-fee mint the venue rejects the swap when
//! that leg is the input (`TransferShortfall`), and delivers less than the
//! quote when it is the output, net of the fee.
//!
//! ## Wiring to the upstream crate
//!
//! Only the solana-crate versions need pinning to Titan's `Cargo.toml`;
//! `Pubkey` / `Instruction` convert at the boundary via raw bytes if a major
//! differs. The fork converts [`TitanQuote`] to the template's
//! `QuoteResult` field for field.

use solana_pubkey::Pubkey;

pub use super::amm::{
    AmmError, DropsetAmm, DropsetQuote, DropsetQuoteParams, DropsetSwapParams, LegInfo,
    CLOCK_SYSVAR,
};
use crate::layout::MarketView;
use crate::matching::SwapSide;
pub use crate::take_ladder::{LadderQuote, TakeLadder};
use crate::{SlotTime, WallTime};

/// A Titan quote: the template's `QuoteResult` without the mints, which
/// the caller already holds.
#[derive(Clone, Copy, Debug, PartialEq)]
pub struct TitanQuote {
    /// Input atoms consumed: the request on a whole fill, else what the
    /// walk consumed before it stopped.
    pub amount: u64,
    /// Output atoms delivered for `amount`, net of the taker fee.
    pub expected_output: u64,
    /// The book cannot consume the whole request.
    pub not_enough_liquidity: bool,
    /// Marginal rate at `amount`, raw output atoms per raw input atom; the
    /// spot rate when no leg fills, a zero input included. Zero only for an
    /// empty book.
    pub price: f64,
}

/// A Dropset market with both sides' take ladders, for Titan's venue
/// module.
#[derive(Clone)]
pub struct TitanBook {
    amm: DropsetAmm,
    buy: TakeLadder,
    sell: TakeLadder,
}

impl TitanBook {
    /// Wrap `amm` and build both ladders at `(now_slot, now_unix)`.
    pub fn new(amm: DropsetAmm, now_slot: SlotTime, now_unix: WallTime) -> Result<Self, AmmError> {
        let mut book = Self {
            amm,
            buy: TakeLadder::new(SwapSide::Buy),
            sell: TakeLadder::new(SwapSide::Sell),
        };
        book.rebuild(now_slot, now_unix)?;
        Ok(book)
    }

    /// The market this book quotes.
    pub fn amm(&self) -> &DropsetAmm {
        &self.amm
    }

    /// Refresh the market data and rebuild both ladders at the clock the
    /// venue read with it (`update_state`). Allocates; never call it from
    /// a quote.
    pub fn update(
        &mut self,
        data: &[u8],
        now_slot: SlotTime,
        now_unix: WallTime,
    ) -> Result<(), AmmError> {
        self.amm.update(data)?;
        self.rebuild(now_slot, now_unix)
    }

    fn rebuild(&mut self, now_slot: SlotTime, now_unix: WallTime) -> Result<(), AmmError> {
        let view = MarketView::load(self.amm.data())?;
        self.buy.rebuild(&view, now_slot, now_unix);
        self.sell.rebuild(&view, now_slot, now_unix);
        Ok(())
    }

    /// Quote an exact-in take of `amount` atoms of `input_mint`
    /// (`quote`). Allocates nothing. The only error is a mint pair that is
    /// not this market's.
    pub fn quote(
        &self,
        input_mint: Pubkey,
        output_mint: Pubkey,
        amount: u64,
    ) -> Result<TitanQuote, AmmError> {
        let ladder = match self.amm.side_for(input_mint, output_mint)? {
            SwapSide::Buy => &self.buy,
            SwapSide::Sell => &self.sell,
        };
        let q = ladder.quote(amount);
        Ok(TitanQuote {
            amount: if q.filled { amount } else { q.in_amount },
            expected_output: q.out_amount,
            not_enough_liquidity: !q.filled,
            price: q.marginal.map_or(0.0, |level| ladder.rate_at(level)),
        })
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::adapters::amm::tests::one_ask_market;
    use crate::{Deployment, DROPSET_ID};

    const BASE: Pubkey = Pubkey::new_from_array([1u8; 32]);
    const QUOTE: Pubkey = Pubkey::new_from_array([2u8; 32]);
    const SLOT: SlotTime = SlotTime::new(10);
    const UNIX: WallTime = WallTime::new(1_700_000_010);

    /// A book with one ask at 1.0 resting `ask_size` base.
    fn book(ask_size: u64) -> TitanBook {
        let data = one_ask_market(ask_size);
        let key = Pubkey::new_from_array([7u8; 32]);
        let amm = DropsetAmm::from_account(Deployment::Localnet, key, DROPSET_ID, &data).unwrap();
        TitanBook::new(amm, SLOT, UNIX).unwrap()
    }

    /// The Titan quote carries the simulator's figures: a whole fill keeps
    /// the request as its amount, at the level's rate.
    #[test]
    fn whole_fill_quotes_the_request() {
        let book = book(1_000);
        let q = book.quote(QUOTE, BASE, 400).unwrap();
        let sim = book
            .amm()
            .quote(&DropsetQuoteParams {
                input_mint: QUOTE,
                output_mint: BASE,
                amount: 400,
                now_slot: SLOT,
                now_unix: UNIX,
            })
            .unwrap();
        assert_eq!(
            (q.amount, q.expected_output, q.not_enough_liquidity),
            (400, sim.out_amount, false)
        );
        assert_eq!(q.price, 1.0);
    }

    /// Past the book's depth the quote is `Ok` with the flag set and the
    /// amount the walk consumed, never an error.
    #[test]
    fn short_fill_is_flagged_not_an_error() {
        let q = book(1_000).quote(QUOTE, BASE, 5_000).unwrap();
        assert!(q.not_enough_liquidity);
        assert_eq!((q.amount, q.expected_output), (1_000, 1_000));
        assert!(q.price > 0.0);
    }

    /// A zero input quotes nothing and carries a positive spot rate.
    #[test]
    fn zero_input_carries_a_spot_rate() {
        let q = book(1_000).quote(BASE, QUOTE, 0).unwrap();
        assert_eq!((q.amount, q.expected_output), (0, 0));
        assert!(!q.not_enough_liquidity);
        // The one-ask book rests no bids, so the Sell side has no spot.
        assert_eq!(q.price, 0.0);
        let q = book(1_000).quote(QUOTE, BASE, 0).unwrap();
        assert_eq!(q.price, 1.0);
    }

    /// An update rebuilds the ladders from the new data.
    #[test]
    fn update_rebuilds_the_ladders() {
        let mut book = book(1_000);
        book.update(&one_ask_market(10), SLOT, UNIX).unwrap();
        let q = book.quote(QUOTE, BASE, 400).unwrap();
        assert!(q.not_enough_liquidity);
        assert_eq!(q.amount, 10);
    }

    /// A pair that is not the market's is the one error.
    #[test]
    fn foreign_mint_is_an_error() {
        let other = Pubkey::new_from_array([9u8; 32]);
        assert_eq!(
            book(1_000).quote(other, BASE, 1),
            Err(AmmError::MintMismatch)
        );
    }
}
