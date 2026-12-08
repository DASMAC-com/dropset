//! An amount of a token, and the module's only two divisions.

use std::fmt;

use ruint::Uint;

/// The product's width: two 128-bit numbers multiplied always fit.
type U256 = Uint<256, 4>;

/// A count of a token's smallest units, as one market counts them.
///
/// The unit belongs to the market, not the asset: the same asset is
/// counted to different decimals on different venues, so an amount means
/// something only beside its market and side. It implements no `+`, `-`,
/// `*` or `/` and no `From` a smaller integer; it is made by writing
/// `Amount(n)`, and every operation is a checked call.
#[derive(Clone, Copy, PartialEq, Eq, PartialOrd, Ord, Hash, Debug)]
pub struct Amount(pub u128);

impl Amount {
    /// No units.
    pub const ZERO: Amount = Amount(0);

    /// Whether this is no units.
    pub const fn is_zero(self) -> bool {
        self.0 == 0
    }

    /// The sum, or `None` when it does not fit.
    pub const fn checked_add(self, other: Amount) -> Option<Amount> {
        match self.0.checked_add(other.0) {
            Some(sum) => Some(Amount(sum)),
            None => None,
        }
    }

    /// The difference, or `None` when `other` is the larger.
    pub const fn checked_sub(self, other: Amount) -> Option<Amount> {
        match self.0.checked_sub(other.0) {
            Some(difference) => Some(Amount(difference)),
            None => None,
        }
    }

    /// `self × mul ÷ div`, rounded down. The product is held in 256 bits,
    /// so it cannot overflow part-way. `None` when `div` is zero or the
    /// result does not fit 128 bits.
    pub fn mul_div_down(self, mul: u128, div: u128) -> Option<Amount> {
        let (quotient, _) = mul_div(self.0, mul, div)?;
        Some(Amount(quotient))
    }

    /// `self × mul ÷ div`, rounded up: the rounded-down result plus one
    /// when there is a remainder. `None` when `div` is zero, or the result
    /// or that plus one does not fit 128 bits.
    pub fn mul_div_up(self, mul: u128, div: u128) -> Option<Amount> {
        let (quotient, remainder) = mul_div(self.0, mul, div)?;
        if remainder {
            quotient.checked_add(1).map(Amount)
        } else {
            Some(Amount(quotient))
        }
    }
}

impl fmt::Display for Amount {
    /// The bare integer.
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        write!(f, "{}", self.0)
    }
}

/// The rounded-down quotient of `value × mul ÷ div` and whether a
/// remainder was left; `None` on a zero `div` or a quotient past 128 bits.
fn mul_div(value: u128, mul: u128, div: u128) -> Option<(u128, bool)> {
    let product = U256::try_from(value)
        .ok()?
        .checked_mul(U256::try_from(mul).ok()?)?;
    let divisor = U256::try_from(div).ok()?;
    let quotient = product.checked_div(divisor)?;
    let remainder = product.checked_rem(divisor)?;
    Some((u128::try_from(quotient).ok()?, !remainder.is_zero()))
}

#[cfg(test)]
#[allow(
    clippy::arithmetic_side_effects,
    clippy::indexing_slicing,
    clippy::unwrap_used,
    reason = "a test's arithmetic is the reference, and a test panics to fail"
)]
mod tests {
    use super::*;

    /// The slow reference: `a × b` as its (high, low) 128-bit halves,
    /// multiplied by hand on 64-bit pieces, sharing no code with `mul_div`.
    fn reference_product(a: u128, b: u128) -> (u128, u128) {
        let mask = u128::from(u64::MAX);
        let (a_hi, a_lo) = (a >> 64, a & mask);
        let (b_hi, b_lo) = (b >> 64, b & mask);
        let low = a_lo * b_lo;
        let (middle, carry_one) = (a_lo * b_hi).overflowing_add(a_hi * b_lo);
        let (middle, carry_two) = middle.overflowing_add(low >> 64);
        let carries = u128::from(carry_one) + u128::from(carry_two);
        let high = a_hi * b_hi + (middle >> 64) + (carries << 64);
        (high, (middle << 64) | (low & mask))
    }

    /// The slow reference's division: a 256-bit number over `div`, one bit
    /// at a time. Returns the quotient's halves and the remainder.
    fn reference_divide(high: u128, low: u128, div: u128) -> (u128, u128, u128) {
        let (mut q_high, mut q_low, mut rest) = (0u128, 0u128, 0u128);
        for bit in (0..256).rev() {
            let incoming = if bit >= 128 {
                (high >> (bit - 128)) & 1
            } else {
                (low >> bit) & 1
            };
            let overflowed = rest >> 127 == 1;
            rest = (rest << 1) | incoming;
            q_high = (q_high << 1) | (q_low >> 127);
            q_low <<= 1;
            if overflowed || rest >= div {
                rest = rest.wrapping_sub(div);
                q_low |= 1;
            }
        }
        (q_high, q_low, rest)
    }

    /// What `mul_div_down` and `mul_div_up` must give, by the reference.
    fn reference(value: u128, mul: u128, div: u128) -> (Option<u128>, Option<u128>) {
        if div == 0 {
            return (None, None);
        }
        let (high, low) = reference_product(value, mul);
        let (q_high, q_low, rest) = reference_divide(high, low, div);
        if q_high != 0 {
            return (None, None);
        }
        let up = if rest == 0 {
            Some(q_low)
        } else {
            q_low.checked_add(1)
        };
        (Some(q_low), up)
    }

    fn check(value: u128, mul: u128, div: u128) {
        let (down, up) = reference(value, mul, div);
        let amount = Amount(value);
        assert_eq!(
            amount.mul_div_down(mul, div).map(|a| a.0),
            down,
            "{value} × {mul} ÷ {div} down"
        );
        assert_eq!(
            amount.mul_div_up(mul, div).map(|a| a.0),
            up,
            "{value} × {mul} ÷ {div} up"
        );
    }

    #[test]
    fn the_reference_is_right_where_u128_can_check_it() {
        for (a, b, d) in [
            (7u128, 3, 2),
            (10, 10, 4),
            (0, 5, 3),
            (u128::from(u64::MAX), 3, 7),
        ] {
            let (down, up) = reference(a, b, d);
            assert_eq!(down, Some(a * b / d));
            assert_eq!(up, Some((a * b).div_ceil(d)));
        }
        assert_eq!(reference_product(u128::MAX, u128::MAX), (u128::MAX - 1, 1));
    }

    #[test]
    fn a_zero_divisor_is_none() {
        assert_eq!(Amount(5).mul_div_down(3, 0), None);
        assert_eq!(Amount(5).mul_div_up(3, 0), None);
        assert_eq!(Amount::ZERO.mul_div_up(0, 0), None);
        check(5, 3, 0);
    }

    #[test]
    fn a_result_past_128_bits_is_none() {
        assert_eq!(Amount(u128::MAX).mul_div_down(2, 1), None);
        assert_eq!(Amount(u128::MAX).mul_div_up(u128::MAX, 2), None);
        check(u128::MAX, 2, 1);
        check(u128::MAX, u128::MAX, u128::MAX - 1);
    }

    #[test]
    fn the_product_does_not_overflow_part_way() {
        assert_eq!(
            Amount(u128::MAX).mul_div_down(u128::MAX, u128::MAX),
            Some(Amount(u128::MAX))
        );
        check(u128::MAX, u128::MAX, u128::MAX);
        check(u128::MAX, 3, 3);
    }

    #[test]
    fn rounding_up_at_the_top_of_the_range() {
        // 2^129 − 1 is divisible by 7, so k × 7 ÷ 2 is u128::MAX with a
        // remainder of one: the rounded-down result fits, plus one does not.
        let k = 2 * (u128::MAX / 7) + 1;
        assert_eq!(Amount(k).mul_div_down(7, 2), Some(Amount(u128::MAX)));
        assert_eq!(Amount(k).mul_div_up(7, 2), None);
        check(k, 7, 2);
        // k × 7 ÷ 3 leaves a remainder well below the top, so up is down
        // plus one there.
        let down = Amount(k).mul_div_down(7, 3).unwrap();
        assert_eq!(Amount(k).mul_div_up(7, 3), Some(Amount(down.0 + 1)));
        check(k, 7, 3);
        check(u128::MAX, 2, 3);
    }

    #[test]
    fn rounding_agrees_with_the_reference_across_the_range() {
        // A fixed shift-and-xor sequence, each draw cut to a random width so
        // small, middling and near-top values all appear.
        let mut state = 0x9E37_79B9_7F4A_7C15_F39C_C060_5CED_C834_u128;
        let mut draw = || {
            state ^= state << 13;
            state ^= state >> 7;
            state ^= state << 17;
            state >> (state % 128)
        };
        for _ in 0..4_000 {
            let (value, mul, div) = (draw(), draw(), draw());
            check(value, mul, div);
            check(value, mul, div | 1);
        }
    }

    #[test]
    fn the_checked_calls_say_no_answer_rather_than_wrap() {
        assert_eq!(Amount(2).checked_add(Amount(3)), Some(Amount(5)));
        assert_eq!(Amount(u128::MAX).checked_add(Amount(1)), None);
        assert_eq!(Amount(5).checked_sub(Amount(3)), Some(Amount(2)));
        assert_eq!(Amount(3).checked_sub(Amount(5)), None);
        assert!(Amount::ZERO.is_zero());
        assert!(!Amount(1).is_zero());
    }

    #[test]
    fn display_is_the_bare_integer() {
        assert_eq!(Amount(u128::MAX).to_string(), u128::MAX.to_string());
        assert_eq!(Amount::ZERO.to_string(), "0");
    }
}
