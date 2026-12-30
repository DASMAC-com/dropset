//! A Whirlpool's quote: Orca's own core crate computes it from the copy, and
//! the node adds no swap math. Pure: no network, no clock, never a panic.
//!
//! The order of the refusals is `QuoteError`'s: a zero amount; no chain
//! cost; a quote time out of range, a trade before the oracle enables
//! trading, or no array to hand over (`Unsupported`); an amount above 64
//! bits (`Overflow`); then the crate's own errors, an answer with a zero
//! amount (`Unsupported`), and a fee rate above 100% (`Model`).

use orca_whirlpools_core::{
    swap_quote_by_input_token, swap_quote_by_output_token, CoreError, WhirlpoolFacade,
    INVALID_TICK_ARRAY_SEQUENCE,
};

use super::super::arrays::handed;
use super::WhirlpoolSnapshot;
use crate::model::{
    Amount, CostState, FeeCharge, FeeRate, FeeSide, FeeSource, Fill, QuoteAnswer, QuoteError,
    QuoteRequest, Side, Specified, UnixMicros,
};

/// Microseconds in one second.
const MICROS_PER_SEC: u64 = 1_000_000;

/// The slippage handed to the crate: none, since the answer carries the
/// estimate and never the slippage bounds.
const NO_SLIPPAGE_BPS: u16 = 0;

/// What the crate answered, in the node's terms: what leaves the wallet,
/// what arrives, the venue's fee on the input and its highest rate.
struct Swapped {
    amount_in: u64,
    amount_out: u64,
    trade_fee: u64,
    fee_rate_max: u32,
}

/// Whether the token whose amount `req` states is the crate's token A: the
/// base on a sell with an exact input or a buy with an exact output, the
/// quote token otherwise, turned by `base_is_a`.
fn specified_token_a(req: &QuoteRequest, base_is_a: bool) -> bool {
    let states_base = matches!(
        (req.side, req.amount),
        (Side::SellBase, Specified::ExactIn(_)) | (Side::BuyBase, Specified::ExactOut(_))
    );
    states_base == base_is_a
}

/// The reason a size past the held arrays' reach is refused with.
pub(in crate::orca) const PAST_REACH: &str = "the size is past the held tick arrays' reach";

/// A crate error as the node reports it: a broken array sequence, which is
/// a size past the held arrays' reach, is `Unsupported`; any other is
/// `Model` with the crate's own word.
fn crate_error(error: CoreError) -> QuoteError {
    if error == INVALID_TICK_ARRAY_SEQUENCE {
        QuoteError::Unsupported(PAST_REACH)
    } else {
        QuoteError::Model(format!("orca core: {error}"))
    }
}

impl WhirlpoolSnapshot {
    /// The chain time a quote asked at `now` hands the crate: `chain_time`
    /// plus the whole seconds from `chain_time_read` to `now`; `chain_time`
    /// itself for a `now` before `chain_time_read`. `None` for a chain time
    /// before the Unix epoch.
    pub fn quote_time(&self, now: UnixMicros) -> Option<u64> {
        let elapsed = now
            .0
            .saturating_sub(self.chain_time_read.0)
            .checked_div(MICROS_PER_SEC)?;
        u64::try_from(self.chain_time).ok()?.checked_add(elapsed)
    }

    /// Quotes `req` at the explicit chain time `chain_time`, in seconds,
    /// rather than the time `quote_time` gives: for the replay comparison
    /// and the tests, which pass the swap's own slot time. The request's
    /// `now` is not read.
    pub fn quote_at(
        &self,
        req: &QuoteRequest,
        costs: &CostState,
        chain_time: u64,
    ) -> Result<QuoteAnswer, QuoteError> {
        self.answer(req, costs, Some(chain_time))
    }

    /// The quote at `time`; `None` is a quote time out of range, refused in
    /// its place in the order.
    fn answer(
        &self,
        req: &QuoteRequest,
        costs: &CostState,
        time: Option<u64>,
    ) -> Result<QuoteAnswer, QuoteError> {
        let (Specified::ExactIn(amount) | Specified::ExactOut(amount)) = req.amount;
        if amount.is_zero() {
            return Err(QuoteError::ZeroAmount);
        }
        let chain_costs = costs
            .chain_costs(&self.market)
            .ok_or(QuoteError::ChainCostUnknown)?
            .clone();
        let time = time.ok_or(QuoteError::Unsupported("the chain's time is out of range"))?;
        if self
            .oracle
            .is_some_and(|oracle| time < oracle.trade_enable_timestamp)
        {
            return Err(QuoteError::Unsupported("the pool does not trade yet"));
        }
        let specified_a = specified_token_a(req, self.base_is_a);
        let exact_in = matches!(req.amount, Specified::ExactIn(_));
        let a_to_b = specified_a == exact_in;
        let arrays = handed(
            &self.arrays,
            self.pool.tick_current_index,
            self.pool.tick_spacing,
            a_to_b,
        )
        .ok_or(QuoteError::Unsupported("no tick array to hand over"))?;
        let amount = u64::try_from(amount.0).map_err(|_| QuoteError::Overflow)?;
        let pool = WhirlpoolFacade::from((*self.pool).clone());
        let swapped = if exact_in {
            swap_quote_by_input_token(
                amount,
                specified_a,
                NO_SLIPPAGE_BPS,
                pool,
                self.oracle,
                arrays,
                time,
                self.transfer_fee_a,
                self.transfer_fee_b,
            )
            .map(|quote| Swapped {
                amount_in: quote.token_in,
                amount_out: quote.token_est_out,
                trade_fee: quote.trade_fee,
                fee_rate_max: quote.trade_fee_rate_max,
            })
        } else {
            swap_quote_by_output_token(
                amount,
                specified_a,
                NO_SLIPPAGE_BPS,
                pool,
                self.oracle,
                arrays,
                time,
                self.transfer_fee_a,
                self.transfer_fee_b,
            )
            .map(|quote| Swapped {
                amount_in: quote.token_est_in,
                amount_out: quote.token_out,
                trade_fee: quote.trade_fee,
                fee_rate_max: quote.trade_fee_rate_max,
            })
        }
        .map_err(crate_error)?;
        if swapped.amount_in == 0 || swapped.amount_out == 0 {
            return Err(QuoteError::Unsupported("the swap rounds to nothing"));
        }
        let rate = FeeRate::from_millionths(swapped.fee_rate_max)
            .ok_or_else(|| QuoteError::Model("orca core: a fee rate above 100%".to_owned()))?;
        Ok(QuoteAnswer {
            market: self.market.clone(),
            version: self.version,
            amount_in: Amount(u128::from(swapped.amount_in)),
            amount_out: Amount(u128::from(swapped.amount_out)),
            fill: Fill::Full,
            venue_fee: FeeCharge {
                amount: Amount(u128::from(swapped.trade_fee)),
                of: FeeSide::Input,
                rate,
                source: FeeSource::Venue,
                observed: self.received,
            },
            costs: chain_costs,
            steps: 0,
        })
    }

    /// The quote at the time `quote_time` gives for the request's `now`.
    pub(super) fn quote_now(
        &self,
        req: &QuoteRequest,
        costs: &CostState,
    ) -> Result<QuoteAnswer, QuoteError> {
        self.answer(req, costs, self.quote_time(req.now))
    }
}

#[cfg(test)]
mod tests;
