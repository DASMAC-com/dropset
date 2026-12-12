//! A fee rate, and the two budget questions asked of it, with the fee
//! rounded up or down: how much fits a budget with its fee, and how much
//! nets a target after it.

use super::Amount;

/// One whole, in parts per billion: a rate of 100%.
const BILLION: u32 = 1_000_000_000;

/// One whole in a pool's fee unit, millionths.
const MILLION: u32 = 1_000_000;

/// Parts per billion in one millionth.
const PPB_PER_MILLIONTH: u32 = 1_000;

/// A fee rate in parts per billion, never above 100%. `of_up` rounds a fee
/// up and `of_down` down; a venue's own rounding is the `FeeRounding` on its
/// `VenueFee`.
#[derive(Clone, Copy, PartialEq, Eq, PartialOrd, Ord, Debug)]
pub struct FeeRate(u32);

impl FeeRate {
    /// No fee.
    pub const ZERO: FeeRate = FeeRate(0);

    /// A rate in parts per billion; `None` above 1,000,000,000 (100%).
    pub const fn from_ppb(ppb: u32) -> Option<FeeRate> {
        if ppb > BILLION {
            None
        } else {
            Some(FeeRate(ppb))
        }
    }

    /// A rate in millionths, a pool's fee unit, exactly; `None` above
    /// 1,000,000 (100%).
    pub const fn from_millionths(millionths: u32) -> Option<FeeRate> {
        if millionths > MILLION {
            return None;
        }
        match millionths.checked_mul(PPB_PER_MILLIONTH) {
            Some(ppb) => Some(FeeRate(ppb)),
            None => None,
        }
    }

    /// The rate in parts per billion.
    pub const fn ppb(self) -> u32 {
        self.0
    }

    /// The fee on `amount`, `amount × ppb ÷ 1,000,000,000` rounded up. The
    /// rate is at most 100%, so the fee is at most `amount` and always fits.
    pub fn of_up(self, amount: Amount) -> Amount {
        // The fallback is never reached: the divisor is not zero and the
        // result is at most `amount`. It is the fee at 100%, the bound.
        amount
            .mul_div_up(u128::from(self.0), u128::from(BILLION))
            .unwrap_or(amount)
    }

    /// The largest value `v` with `v + of_up(v) ≤ budget`: `budget ×
    /// 1,000,000,000 ÷ (1,000,000,000 + ppb)`, rounded down.
    pub fn value_within(self, budget: Amount) -> Amount {
        // The fallback is never reached: the divisor is not zero and the
        // result is at most `budget`. Zero always fits the budget.
        u128::from(BILLION)
            .checked_add(u128::from(self.0))
            .and_then(|divisor| budget.mul_div_down(u128::from(BILLION), divisor))
            .unwrap_or(Amount::ZERO)
    }

    /// The smallest value `v` with `v − of_up(v) ≥ target`: `target ×
    /// 1,000,000,000 ÷ (1,000,000,000 − ppb)`, rounded up. `None` at a rate
    /// of 100%, where nothing is left after the fee, or when it does not fit.
    pub fn value_to_net(self, target: Amount) -> Option<Amount> {
        let divisor = BILLION.checked_sub(self.0)?;
        target.mul_div_up(u128::from(BILLION), u128::from(divisor))
    }

    /// The fee on `amount`, `amount × ppb ÷ 1,000,000,000` rounded down. It
    /// is at most `amount` and always fits.
    pub fn of_down(self, amount: Amount) -> Amount {
        // The fallback is never reached: the divisor is not zero and the
        // result is at most `amount`. It is the fee at 100%, the bound.
        amount
            .mul_div_down(u128::from(self.0), u128::from(BILLION))
            .unwrap_or(amount)
    }

    /// The largest value `v` with `v + of_down(v) ≤ budget`: `⌈(budget + 1) ×
    /// 1,000,000,000 ÷ (1,000,000,000 + ppb)⌉ − 1`.
    pub fn value_within_down(self, budget: Amount) -> Amount {
        // `budget × 1e9 ÷ (1e9 + ppb)`, rounded down, fits with the fee
        // rounded up, so with it rounded down too; the exact answer is at
        // most one more, since the two differ by under one whole step.
        let floor = self.value_within(budget);
        match floor.checked_add(Amount(1)) {
            Some(next) if self.gross_down(next).is_some_and(|gross| gross <= budget) => next,
            _ => floor,
        }
    }

    /// The smallest value `v` with `v − of_down(v) ≥ target`: zero for a
    /// target of zero, else `⌊(target − 1) × 1,000,000,000 ÷ (1,000,000,000 −
    /// ppb)⌋ + 1`. `None` at a rate of 100%, where nothing is left after the
    /// fee, or when it does not fit.
    pub fn value_to_net_down(self, target: Amount) -> Option<Amount> {
        let divisor = BILLION.checked_sub(self.0)?;
        if divisor == 0 {
            return None;
        }
        let Some(below) = target.checked_sub(Amount(1)) else {
            return Some(Amount::ZERO);
        };
        below
            .mul_div_down(u128::from(BILLION), u128::from(divisor))?
            .checked_add(Amount(1))
    }

    /// `v + of_down(v)`, or `None` past 128 bits.
    fn gross_down(self, value: Amount) -> Option<Amount> {
        value.checked_add(self.of_down(value))
    }
}

#[cfg(test)]
#[allow(
    clippy::arithmetic_side_effects,
    clippy::unwrap_used,
    reason = "a test's arithmetic is the reference, and a test panics to fail"
)]
mod tests {
    use super::*;

    /// Rates from none to all, with the awkward ones between.
    fn rates() -> Vec<FeeRate> {
        [
            0,
            1,
            3,
            10_000,
            2_500_000,
            333_333_333,
            999_999_999,
            BILLION,
        ]
        .into_iter()
        .map(|ppb| FeeRate::from_ppb(ppb).unwrap())
        .collect()
    }

    /// Amounts small, middling and at the top of the range.
    fn amounts() -> Vec<Amount> {
        [
            0,
            1,
            2,
            7,
            999,
            1_000_000_007,
            u128::from(u64::MAX),
            u128::MAX / 3,
            u128::MAX,
        ]
        .into_iter()
        .map(Amount)
        .collect()
    }

    /// `v + of_up(v)`, or `None` past the range.
    fn gross(rate: FeeRate, value: u128) -> Option<u128> {
        value.checked_add(rate.of_up(Amount(value)).0)
    }

    /// `v − of_up(v)`.
    fn net(rate: FeeRate, value: u128) -> u128 {
        value - rate.of_up(Amount(value)).0
    }

    #[test]
    fn the_worked_figures() {
        let rate = FeeRate::from_ppb(10_000).unwrap();
        assert_eq!(rate.of_up(Amount(931_970_000)), Amount(9_320));
        assert_eq!(
            rate.value_within(Amount(1_000_000_000)),
            Amount(999_990_000)
        );
        assert_eq!(rate.of_up(Amount(999_990_000)), Amount(10_000));
        assert_eq!(
            rate.value_to_net(Amount(900_000_000)),
            Some(Amount(900_009_001))
        );
        assert_eq!(rate.of_up(Amount(900_009_001)), Amount(9_001));
    }

    #[test]
    fn construction_refuses_above_one_whole() {
        assert_eq!(FeeRate::from_ppb(BILLION).map(FeeRate::ppb), Some(BILLION));
        assert_eq!(FeeRate::from_ppb(BILLION + 1), None);
        assert_eq!(
            FeeRate::from_millionths(3_000).map(FeeRate::ppb),
            Some(3_000_000)
        );
        assert_eq!(
            FeeRate::from_millionths(MILLION).map(FeeRate::ppb),
            Some(BILLION)
        );
        assert_eq!(FeeRate::from_millionths(MILLION + 1), None);
        assert_eq!(FeeRate::from_millionths(u32::MAX), None);
        assert_eq!(FeeRate::ZERO.ppb(), 0);
    }

    #[test]
    fn the_fee_is_rounded_up_and_never_above_the_amount() {
        let rate = FeeRate::from_ppb(10_000).unwrap();
        assert_eq!(rate.of_up(Amount(1)), Amount(1));
        assert_eq!(rate.of_up(Amount(100_000)), Amount(1));
        assert_eq!(rate.of_up(Amount(100_001)), Amount(2));
        assert_eq!(FeeRate::ZERO.of_up(Amount(u128::MAX)), Amount::ZERO);
        for rate in rates() {
            for amount in amounts() {
                assert!(rate.of_up(amount) <= amount);
            }
        }
        let all = FeeRate::from_ppb(BILLION).unwrap();
        assert_eq!(all.of_up(Amount(u128::MAX)), Amount(u128::MAX));
    }

    #[test]
    fn value_within_is_the_largest_value_that_fits_the_budget() {
        for rate in rates() {
            for budget in amounts() {
                let v = rate.value_within(budget).0;
                assert!(
                    gross(rate, v).is_some_and(|g| g <= budget.0),
                    "{rate:?} {budget}"
                );
                if let Some(next) = v.checked_add(1) {
                    assert!(
                        gross(rate, next).is_none_or(|g| g > budget.0),
                        "{rate:?} {budget}"
                    );
                }
            }
        }
    }

    #[test]
    fn value_to_net_is_the_smallest_value_that_reaches_the_target() {
        for rate in rates() {
            for target in amounts() {
                let Some(v) = rate.value_to_net(target) else {
                    // Refused: only at 100%, or where no value fits.
                    assert!(rate.ppb() == BILLION || net(rate, u128::MAX) < target.0);
                    continue;
                };
                assert!(net(rate, v.0) >= target.0, "{rate:?} {target}");
                if let Some(previous) = v.0.checked_sub(1) {
                    assert!(net(rate, previous) < target.0, "{rate:?} {target}");
                }
            }
        }
    }

    /// `v − of_down(v)`.
    fn net_down(rate: FeeRate, value: u128) -> u128 {
        value - rate.of_down(Amount(value)).0
    }

    /// Rates whose fee rounds by a whole unit on small values.
    fn coarse_rates() -> Vec<FeeRate> {
        [
            0,
            1,
            99_999_999,
            250_000_000,
            333_333_333,
            990_000_000,
            BILLION,
        ]
        .into_iter()
        .map(|ppb| FeeRate::from_ppb(ppb).unwrap())
        .collect()
    }

    #[test]
    fn the_fee_rounded_down_is_never_above_the_fee_rounded_up() {
        let rate = FeeRate::from_ppb(10_000).unwrap();
        assert_eq!(rate.of_down(Amount(1)), Amount::ZERO);
        assert_eq!(rate.of_down(Amount(100_000)), Amount(1));
        assert_eq!(rate.of_down(Amount(199_999)), Amount(1));
        for rate in rates() {
            for amount in amounts() {
                let (down, up) = (rate.of_down(amount), rate.of_up(amount));
                assert!(down <= up && up.0 - down.0 <= 1, "{rate:?} {amount}");
            }
        }
        let all = FeeRate::from_ppb(BILLION).unwrap();
        assert_eq!(all.of_down(Amount(u128::MAX)), Amount(u128::MAX));
    }

    #[test]
    fn value_within_down_is_the_largest_value_that_fits_the_budget() {
        for rate in rates() {
            for budget in amounts() {
                let v = rate.value_within_down(budget);
                assert!(
                    rate.gross_down(v).is_some_and(|g| g <= budget),
                    "{rate:?} {budget}"
                );
                if let Some(next) = v.checked_add(Amount(1)) {
                    assert!(
                        rate.gross_down(next).is_none_or(|g| g > budget),
                        "{rate:?} {budget}"
                    );
                }
            }
        }
    }

    #[test]
    fn value_to_net_down_is_the_smallest_value_that_reaches_the_target() {
        for rate in rates() {
            for target in amounts() {
                let Some(v) = rate.value_to_net_down(target) else {
                    assert!(
                        rate.ppb() == BILLION || net_down(rate, u128::MAX) < target.0,
                        "{rate:?} {target}"
                    );
                    continue;
                };
                assert!(net_down(rate, v.0) >= target.0, "{rate:?} {target}");
                if let Some(previous) = v.0.checked_sub(1) {
                    assert!(net_down(rate, previous) < target.0, "{rate:?} {target}");
                }
            }
        }
    }

    #[test]
    fn the_rounded_down_answers_match_a_plain_search() {
        for rate in coarse_rates() {
            for amount in 0..300_u128 {
                let want = amount * u128::from(rate.ppb()) / u128::from(BILLION);
                assert_eq!(rate.of_down(Amount(amount)).0, want, "{rate:?} {amount}");
                let within = (0..=amount)
                    .rev()
                    .find(|v| v + rate.of_down(Amount(*v)).0 <= amount)
                    .unwrap();
                assert_eq!(rate.value_within_down(Amount(amount)).0, within);
                let got = rate.value_to_net_down(Amount(amount)).map(|v| v.0);
                if rate.ppb() == BILLION {
                    assert_eq!(got, None);
                    continue;
                }
                let to_net = (0..=1_000_000_u128).find(|v| net_down(rate, *v) >= amount);
                assert_eq!(got, to_net, "{rate:?} {amount}");
            }
        }
    }

    #[test]
    fn value_to_net_at_one_whole_is_none() {
        let all = FeeRate::from_ppb(BILLION).unwrap();
        assert_eq!(all.value_to_net_down(Amount(1)), None);
        assert_eq!(all.value_to_net_down(Amount::ZERO), None);
        let all = FeeRate::from_ppb(BILLION).unwrap();
        assert_eq!(all.value_to_net(Amount(1)), None);
        assert_eq!(all.value_to_net(Amount::ZERO), None);
        assert_eq!(all.value_within(Amount(u128::MAX)), Amount(u128::MAX / 2));
    }
}
