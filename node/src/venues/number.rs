//! The one parser from a venue's number text to an integer at a stated
//! count of decimals. No float is ever made.

use std::fmt;

/// Why a number text was refused. The text itself is never carried: it is
/// a venue's bytes, and the error may be logged.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum NumberError {
    /// Empty, or a character other than a digit and one point, or a point
    /// with no digit beside it.
    Malformed,
    /// More decimals than stated, and one of the extra digits is not zero.
    TooPrecise,
    /// The value, at the stated decimals, does not fit.
    TooLarge,
}

impl fmt::Display for NumberError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.write_str(match self {
            Self::Malformed => "number malformed",
            Self::TooPrecise => "number has more decimals than stated",
            Self::TooLarge => "number too large",
        })
    }
}

impl std::error::Error for NumberError {}

/// `text` as a count of units at `decimals` decimals: `"1.5"` at 2 is 150.
/// Accepts digits with at most one point, and at least one digit on some
/// side of it (`.5` and `5.` are numbers); no sign, no exponent, no
/// spaces. Fewer decimals than stated are padded with zeros; more are
/// accepted only when every extra digit is zero.
pub fn parse_units(text: &str, decimals: u8) -> Result<u128, NumberError> {
    let (whole, fraction) = match text.split_once('.') {
        Some((whole, fraction)) => (whole, fraction),
        None => (text, ""),
    };
    let digits = |part: &str| part.bytes().all(|byte| byte.is_ascii_digit());
    if (whole.is_empty() && fraction.is_empty()) || !digits(whole) || !digits(fraction) {
        return Err(NumberError::Malformed);
    }
    let stated = usize::from(decimals);
    let (kept, extra) = fraction.split_at(fraction.len().min(stated));
    if extra.bytes().any(|byte| byte != b'0') {
        return Err(NumberError::TooPrecise);
    }
    let padding = stated - kept.len();
    let mut units: u128 = 0;
    let shifted = whole.bytes().chain(kept.bytes());
    for digit in shifted.chain(std::iter::repeat_n(b'0', padding)) {
        units = units
            .checked_mul(10)
            .and_then(|units| units.checked_add(u128::from(digit - b'0')))
            .ok_or(NumberError::TooLarge)?;
    }
    Ok(units)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn the_accepted_and_refused_texts() {
        use NumberError::{Malformed, TooLarge, TooPrecise};
        let forty = "1".repeat(40);
        let cases: [(&str, u8, Result<u128, NumberError>); 22] = [
            ("1.0000", 4, Ok(10_000)),
            ("1.0000", 2, Ok(100)),
            ("0.00000000", 8, Ok(0)),
            ("0", 0, Ok(0)),
            ("0", 6, Ok(0)),
            (".5", 1, Ok(5)),
            ("5.", 2, Ok(500)),
            ("1.5", 2, Ok(150)),
            ("123.45600", 3, Ok(123_456)),
            ("007.10", 2, Ok(710)),
            ("1.25", 1, Err(TooPrecise)),
            ("1.0001", 3, Err(TooPrecise)),
            ("1e3", 0, Err(Malformed)),
            ("-1", 0, Err(Malformed)),
            ("+1", 0, Err(Malformed)),
            ("", 2, Err(Malformed)),
            (".", 2, Err(Malformed)),
            ("1.2.3", 2, Err(Malformed)),
            (" 1", 0, Err(Malformed)),
            ("1 ", 0, Err(Malformed)),
            (&forty, 0, Err(TooLarge)),
            ("340282366920938463463374607431768211455", 0, Ok(u128::MAX)),
        ];
        for (text, decimals, expected) in cases {
            assert_eq!(
                parse_units(text, decimals),
                expected,
                "{text:?} at {decimals}"
            );
        }
    }

    #[test]
    fn padding_past_the_largest_is_refused_not_wrapped() {
        assert_eq!(parse_units("1", 39), Err(NumberError::TooLarge));
        assert_eq!(parse_units("1", 38), Ok(10u128.pow(38)));
        assert_eq!(
            parse_units("340282366920938463463374607431768211456", 0),
            Err(NumberError::TooLarge)
        );
    }
}
