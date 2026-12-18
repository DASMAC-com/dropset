//! The one way a venue's text becomes a whole number: `parse_decimal`
//! reads a decimal string at a stated number of decimals, exactly or not
//! at all, and `format_decimal` writes one back (`docs/node/model.md`, "The
//! model").
//!
//! The parser reads bytes, never a float. An exponent is never turned into
//! a power of ten: the parser works out how many places the digits move,
//! and a move too far is refused at once, so the work is bounded by the
//! text's 80 bytes whatever the exponent says.

use std::fmt;

use super::Amount;

/// The longest text the parser reads, in bytes. Anything longer is
/// refused before a byte of it is looked at.
const MAX_LEN: usize = 80;

/// The most digits a `u128` holds (`u128::MAX` has 39).
const U128_DIGITS: i32 = 39;

/// Where an exponent's magnitude stops being counted. Past it every
/// nonzero number is too large or too precise anyway, since the text has
/// at most 80 digits and `decimals` is at most 255.
const EXPONENT_CAP: i32 = 10_000;

/// Why a text is not a number at the asked decimals. It carries none of
/// the input, so a venue's bytes cannot reach a log through it.
#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub enum DecimalError {
    /// No characters.
    Empty,
    /// More than 80 bytes.
    TooLong,
    /// A minus sign before an otherwise well-formed number, `-0` included.
    Negative,
    /// Not a plain decimal: anything else, such as a leading plus, a space,
    /// a comma, an underscore, a second point, no digit, an exponent with
    /// no digit, `NaN`, `0x10`, or a digit outside the ten plain ones.
    Malformed,
    /// More decimals than asked for, and the extra digits are not all
    /// zeros. Nothing is rounded.
    TooPrecise,
    /// The value does not fit.
    TooLarge,
}

impl fmt::Display for DecimalError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.write_str(match self {
            DecimalError::Empty => "decimal text is empty",
            DecimalError::TooLong => "decimal text is longer than 80 bytes",
            DecimalError::Negative => "decimal text is negative",
            DecimalError::Malformed => "decimal text is malformed",
            DecimalError::TooPrecise => "decimal text has more decimals than allowed",
            DecimalError::TooLarge => "decimal value does not fit",
        })
    }
}

impl std::error::Error for DecimalError {}

/// The shape of a well-formed text: its digits before the point, its
/// digits after it, and the exponent, its magnitude capped at
/// `EXPONENT_CAP`.
struct Shape<'a> {
    integer: &'a [u8],
    fraction: &'a [u8],
    exponent: i32,
}

/// Reads `text` as a whole number of `10^-decimals` units: `"1.25"` at 2
/// decimals is 125. Accepts digits with an optional point (`12`, `.5`,
/// `5.`, `007`), then optionally `e` or `E`, an optional sign and at
/// least one digit (`1e-7`, `2.5E3`). Any `decimals` from 0 to 255 is
/// defined.
pub fn parse_decimal(text: &str, decimals: u8) -> Result<u128, DecimalError> {
    if text.len() > MAX_LEN {
        return Err(DecimalError::TooLong);
    }
    let bytes = text.as_bytes();
    if bytes.is_empty() {
        return Err(DecimalError::Empty);
    }
    if let Some(rest) = bytes.strip_prefix(b"-") {
        // A minus sign on a number is `Negative`; on anything else the
        // text is simply not a number.
        return Err(match read_shape(rest) {
            Some(_) => DecimalError::Negative,
            None => DecimalError::Malformed,
        });
    }
    let shape = read_shape(bytes).ok_or(DecimalError::Malformed)?;
    value_of(&shape, decimals)
}

/// `parse_decimal`, as an amount of smallest units.
pub fn parse_amount(text: &str, decimals: u8) -> Result<Amount, DecimalError> {
    parse_decimal(text, decimals).map(Amount)
}

/// `parse_decimal` for a price, which is `TooLarge` above 64 bits.
pub fn parse_price(text: &str, decimals: u8) -> Result<u64, DecimalError> {
    let value = parse_decimal(text, decimals)?;
    u64::try_from(value).map_err(|_| DecimalError::TooLarge)
}

/// Writes `value` units of `10^-decimals` exactly: always all the
/// decimals, at least one digit before the point, and no point at zero
/// decimals (`0.50000000`, `125`). Up to 78 decimals `parse_decimal`
/// reads it back to the same value; from 79 the text is always over 80
/// bytes, so it reads back as `TooLong`.
pub fn format_decimal(value: u128, decimals: u8) -> String {
    let digits = value.to_string();
    let places = usize::from(decimals);
    if places == 0 {
        return digits;
    }
    // Pad with zeros so at least one digit stands before the point.
    let padding = places.saturating_add(1).saturating_sub(digits.len());
    let mut padded = "0".repeat(padding);
    padded.push_str(&digits);
    let point = padded.len().saturating_sub(places);
    let (whole, fraction) = padded
        .split_at_checked(point)
        .unwrap_or((padded.as_str(), ""));
    let mut out = String::with_capacity(padded.len().saturating_add(1));
    out.push_str(whole);
    out.push('.');
    out.push_str(fraction);
    out
}

/// Splits a text into its shape, or `None` when it is not a plain
/// decimal. Only the ASCII digits count.
fn read_shape(bytes: &[u8]) -> Option<Shape<'_>> {
    let (integer, rest) = split_digits(bytes);
    let (fraction, rest) = match rest.strip_prefix(b".") {
        Some(after_point) => split_digits(after_point),
        None => (&[][..], rest),
    };
    if integer.is_empty() && fraction.is_empty() {
        return None;
    }
    let exponent = match rest.split_first() {
        None => 0,
        Some((b'e' | b'E', after_e)) => read_exponent(after_e)?,
        Some(_) => return None,
    };
    Some(Shape {
        integer,
        fraction,
        exponent,
    })
}

/// The exponent after the `e`: an optional sign, then at least one digit
/// and nothing else. Its magnitude stops at `EXPONENT_CAP`, so the work is
/// one step per digit whatever its value.
fn read_exponent(bytes: &[u8]) -> Option<i32> {
    let (negative, unsigned) = match bytes.split_first() {
        Some((b'-', rest)) => (true, rest),
        Some((b'+', rest)) => (false, rest),
        _ => (false, bytes),
    };
    let (digits, rest) = split_digits(unsigned);
    if digits.is_empty() || !rest.is_empty() {
        return None;
    }
    let magnitude = digits.iter().fold(0_i32, |acc, &digit| {
        acc.saturating_mul(10)
            .saturating_add(i32::from(digit.saturating_sub(b'0')))
            .min(EXPONENT_CAP)
    });
    Some(if negative {
        magnitude.saturating_neg()
    } else {
        magnitude
    })
}

/// The value of a shape at `decimals`, refusing anything inexact or too
/// large.
fn value_of(shape: &Shape<'_>, decimals: u8) -> Result<u128, DecimalError> {
    // The digits, point removed, with leading zeros dropped (they change
    // nothing) and trailing zeros dropped (each one is a place of shift).
    let all = || shape.integer.iter().chain(shape.fraction).copied();
    let leading = all().take_while(|&digit| digit == b'0').count();
    let total = shape.integer.len().saturating_add(shape.fraction.len());
    if leading == total {
        // Zero, with any exponent and at any decimals.
        return Ok(0);
    }
    let trailing = all().rev().take_while(|&digit| digit == b'0').count();
    let significant = total.saturating_sub(leading).saturating_sub(trailing);

    // How many places the significant digits move left once scaled to
    // whole units: the exponent, plus the trailing zeros, plus the
    // decimals, minus the digits that sat after the point. Every term is
    // at most 10,000 in size, so none of the sums can overflow an `i32`.
    let trailing = i32::try_from(trailing).map_err(|_| DecimalError::TooLarge)?;
    let after_point = i32::try_from(shape.fraction.len()).map_err(|_| DecimalError::TooLarge)?;
    let shift = shape
        .exponent
        .saturating_add(trailing)
        .saturating_add(i32::from(decimals))
        .saturating_sub(after_point);

    if shift < 0 {
        // The last significant digit is not zero and falls below one unit.
        return Err(DecimalError::TooPrecise);
    }
    let width = i32::try_from(significant)
        .ok()
        .and_then(|digits| digits.checked_add(shift))
        .ok_or(DecimalError::TooLarge)?;
    if width > U128_DIGITS {
        return Err(DecimalError::TooLarge);
    }

    // At most 39 steps: the significant digits, then `shift` zeros.
    let zeros = usize::try_from(shift).map_err(|_| DecimalError::TooLarge)?;
    all()
        .skip(leading)
        .take(significant)
        .chain(std::iter::repeat_n(b'0', zeros))
        .try_fold(0_u128, |acc, digit| {
            acc.checked_mul(10)?
                .checked_add(u128::from(digit.checked_sub(b'0')?))
        })
        .ok_or(DecimalError::TooLarge)
}

/// Splits off the leading run of ASCII digits.
fn split_digits(bytes: &[u8]) -> (&[u8], &[u8]) {
    let count = bytes
        .iter()
        .take_while(|byte| byte.is_ascii_digit())
        .count();
    bytes.split_at_checked(count).unwrap_or((bytes, &[]))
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

    use DecimalError::{Empty, Malformed, Negative, TooLarge, TooLong, TooPrecise};

    /// The worked examples (`P8`), each exactly as the design states it.
    #[test]
    fn worked_examples() {
        let rows: [(&str, u8, Result<u128, DecimalError>); 18] = [
            ("0.50000000", 8, Ok(50_000_000)),
            ("1", 8, Ok(100_000_000)),
            ("1e-7", 8, Ok(10)),
            ("2.5E3", 2, Ok(250_000)),
            ("1.250", 2, Ok(125)),
            ("1.255", 2, Err(TooPrecise)),
            ("0.000000001", 8, Err(TooPrecise)),
            ("0.0040", 9, Ok(4_000_000)),
            ("0e999999", 2, Ok(0)),
            ("1e999999", 2, Err(TooLarge)),
            ("1e-999999", 2, Err(TooPrecise)),
            ("-1", 8, Err(Negative)),
            ("1,5", 8, Err(Malformed)),
            ("+1", 8, Err(Malformed)),
            (" 1", 8, Err(Malformed)),
            (".", 8, Err(Malformed)),
            ("", 8, Err(Empty)),
            ("340282366920938463463374607431768211456", 0, Err(TooLarge)),
        ];
        for (text, decimals, expected) in rows {
            assert_eq!(
                parse_decimal(text, decimals),
                expected,
                "{text:?} at {decimals}"
            );
        }
    }

    #[test]
    fn accepts_every_plain_form() {
        let rows: [(&str, u8, u128); 12] = [
            ("12", 0, 12),
            ("12.5", 1, 125),
            (".5", 1, 5),
            ("5.", 0, 5),
            ("007", 0, 7),
            ("1E+2", 0, 100),
            ("1e+0", 3, 1_000),
            ("1.5e-1", 2, 15),
            ("120e-1", 0, 12),
            ("0.0", 0, 0),
            ("000.000e-5", 0, 0),
            ("340282366920938463463374607431768211455", 0, u128::MAX),
        ];
        for (text, decimals, expected) in rows {
            assert_eq!(parse_decimal(text, decimals), Ok(expected), "{text:?}");
        }
    }

    #[test]
    fn refuses_each_malformed_form() {
        for text in [
            "+1",
            " 1",
            "1 ",
            "1,5",
            "1_000",
            "1..5",
            "1.5.0",
            ".",
            "e5",
            ".e5",
            "1e",
            "1e+",
            "1e-",
            "1e5.0",
            "1e5e5",
            "NaN",
            "nan",
            "inf",
            "0x10",
            "0b1",
            "1x",
            "--1",
            "-+1",
            "-",
            "-.",
            "\u{0661}",
            "1\u{0662}",
            "\u{ff11}",
            "\u{0967}0",
            "1\u{00a0}",
            "1 5",
            "1\t",
            "\n1",
            "1.\u{0661}",
            "1e\u{0661}",
        ] {
            assert_eq!(parse_decimal(text, 2), Err(Malformed), "{text:?}");
        }
    }

    #[test]
    fn a_minus_sign_is_negative_zero_included() {
        for text in ["-1", "-0", "-0.0", "-.5", "-1e999999", "-0e5"] {
            assert_eq!(parse_decimal(text, 8), Err(Negative), "{text:?}");
        }
    }

    #[test]
    fn extra_decimals_must_be_zeros_and_nothing_rounds() {
        assert_eq!(parse_decimal("1.2500000000", 2), Ok(125));
        assert_eq!(parse_decimal("1.2500000001", 2), Err(TooPrecise));
        assert_eq!(parse_decimal("0.999", 2), Err(TooPrecise));
        assert_eq!(parse_decimal("0.001", 2), Err(TooPrecise));
        assert_eq!(parse_decimal("15e-1", 0), Err(TooPrecise));
        assert_eq!(parse_decimal("10e-1", 0), Ok(1));
    }

    #[test]
    fn the_length_check_comes_first() {
        let longest = "0".repeat(MAX_LEN);
        assert_eq!(parse_decimal(&longest, 0), Ok(0));
        let over = "0".repeat(MAX_LEN + 1);
        assert_eq!(parse_decimal(&over, 0), Err(TooLong));
        // Even text that is malformed or negative from its first byte.
        assert_eq!(parse_decimal(&"x".repeat(MAX_LEN + 1), 0), Err(TooLong));
        assert_eq!(parse_decimal(&format!("-{over}"), 0), Err(TooLong));
    }

    #[test]
    fn every_decimals_value_is_defined() {
        for decimals in 0..=u8::MAX {
            assert_eq!(parse_decimal("0", decimals), Ok(0));
            let one = parse_decimal("1", decimals);
            if decimals <= 38 {
                assert_eq!(one, Ok(10_u128.pow(u32::from(decimals))));
            } else {
                assert_eq!(one, Err(TooLarge), "{decimals}");
            }
            let tiny = format!("1e-{decimals}");
            assert_eq!(parse_decimal(&tiny, decimals), Ok(1), "{decimals}");
        }
    }

    /// Exponents of many digits, which a loop on their value or a power of
    /// ten built from them could not finish.
    #[test]
    fn huge_exponents_are_refused_at_once() {
        let nines = "9".repeat(70);
        assert_eq!(parse_decimal(&format!("1e{nines}"), 0), Err(TooLarge));
        assert_eq!(parse_decimal(&format!("1e-{nines}"), 255), Err(TooPrecise));
        assert_eq!(parse_decimal(&format!("1e+{nines}"), 0), Err(TooLarge));
        assert_eq!(parse_decimal(&format!("0e{nines}"), 0), Ok(0));
        assert_eq!(parse_decimal(&format!("0.0e-{nines}"), 255), Ok(0));
        // An exponent written with many leading zeros is still small.
        let zeros = "0".repeat(70);
        assert_eq!(parse_decimal(&format!("5e{zeros}2"), 0), Ok(500));
        assert_eq!(parse_decimal(&format!("5e-{zeros}1"), 1), Ok(5));
    }

    #[test]
    fn the_largest_value_and_one_past_it() {
        assert_eq!(
            parse_decimal("3.40282366920938463463374607431768211455e38", 0),
            Ok(u128::MAX)
        );
        assert_eq!(
            parse_decimal("3.40282366920938463463374607431768211456e38", 0),
            Err(TooLarge)
        );
        assert_eq!(
            parse_decimal("34028236692093846346337460743176821145.5", 1),
            Ok(u128::MAX)
        );
        assert_eq!(parse_decimal("1e39", 0), Err(TooLarge));
        assert_eq!(parse_decimal("9e38", 0), Err(TooLarge));
        assert_eq!(parse_decimal("1e38", 0), Ok(10_u128.pow(38)));
    }

    #[test]
    fn amount_and_price_wrap_the_parser() {
        assert_eq!(parse_amount("1.5", 8), Ok(Amount(150_000_000)));
        assert_eq!(parse_amount("1.5", 0), Err(TooPrecise));
        assert_eq!(parse_price("18446744073709551615", 0), Ok(u64::MAX));
        assert_eq!(parse_price("18446744073709551616", 0), Err(TooLarge));
        assert_eq!(parse_price("1.8446744073709551616", 19), Err(TooLarge));
        assert_eq!(parse_price("-1", 0), Err(Negative));
    }

    #[test]
    fn format_writes_every_decimal() {
        let rows: [(u128, u8, &str); 8] = [
            (50_000_000, 8, "0.50000000"),
            (125, 0, "125"),
            (125, 2, "1.25"),
            (125, 3, "0.125"),
            (125, 5, "0.00125"),
            (0, 0, "0"),
            (0, 3, "0.000"),
            (u128::MAX, 38, "3.40282366920938463463374607431768211455"),
        ];
        for (value, decimals, expected) in rows {
            assert_eq!(format_decimal(value, decimals), expected);
        }
        let wide = format_decimal(1, u8::MAX);
        assert_eq!(wide.len(), 257);
        assert!(wide.starts_with("0.0") && wide.ends_with('1'));
    }

    /// A small deterministic generator, so the sweeps need no dependency.
    struct SplitMix(u64);

    impl SplitMix {
        fn next(&mut self) -> u64 {
            self.0 = self.0.wrapping_add(0x9e37_79b9_7f4a_7c15);
            let mut z = self.0;
            z = (z ^ (z >> 30)).wrapping_mul(0xbf58_476d_1ce4_e5b9);
            z = (z ^ (z >> 27)).wrapping_mul(0x94d0_49bb_1331_11eb);
            z ^ (z >> 31)
        }

        fn below(&mut self, bound: u64) -> u64 {
            self.next() % bound
        }
    }

    #[test]
    fn format_then_parse_gives_the_value_back() {
        let mut rng = SplitMix(1);
        let mut values = vec![0, 1, 9, 10, u128::from(u64::MAX), u128::MAX, u128::MAX - 1];
        for bits in 0..128 {
            values.push(1_u128 << bits);
            values.push((1_u128 << bits) - 1);
        }
        for _ in 0..2_000 {
            let value = (u128::from(rng.next()) << 64) | u128::from(rng.next());
            values.push(value >> rng.below(128));
        }
        for value in values {
            for decimals in 0..=78 {
                let text = format_decimal(value, decimals);
                assert_eq!(
                    parse_decimal(&text, decimals),
                    Ok(value),
                    "{text} at {decimals}"
                );
            }
        }
        // From 79 decimals the output passes 80 bytes, zero included.
        assert_eq!(parse_decimal(&format_decimal(0, 79), 79), Err(TooLong));
    }

    /// Random texts up to 80 bytes, drawn mostly from the characters a
    /// number is made of, never panic.
    #[test]
    fn no_short_input_panics() {
        const ALPHABET: &[u8] = b"0123456789.eE+-xX_, aN9000";
        let mut rng = SplitMix(7);
        for _ in 0..50_000 {
            let len = usize::try_from(rng.below(81)).unwrap();
            let text: String = (0..len)
                .map(|_| char::from(ALPHABET[usize::try_from(rng.below(26)).unwrap()]))
                .collect();
            let decimals = u8::try_from(rng.below(256)).unwrap();
            // Whatever parses is a value that formats and parses back.
            if let Ok(value) = parse_decimal(&text, decimals) {
                let again = format_decimal(value, decimals);
                if again.len() <= MAX_LEN {
                    assert_eq!(parse_decimal(&again, decimals), Ok(value), "{text:?}");
                }
            }
        }
    }

    #[test]
    fn the_error_text_carries_no_input() {
        let secret = "-12345.6789e-42secret";
        let error = parse_decimal(secret, 2).unwrap_err();
        let shown = format!("{error} {error:?}");
        for part in ["12345", "6789", "42", "secret"] {
            assert!(!shown.contains(part), "{shown}");
        }
        for error in [Empty, TooLong, Negative, Malformed, TooPrecise, TooLarge] {
            assert!(!error.to_string().is_empty());
        }
    }
}
