// cspell:word replacen

//! A contract, pool or token address, parsed once, here: no adapter
//! parses address text (`docs/node/manifest.md`, "The manifest in memory").

use std::fmt;

use sha3::{Digest, Keccak256};

/// The most base58 digits 32 bytes take: 256 bits at about 5.86 bits a
/// digit, and each leading zero byte one `1`, which never adds a digit.
const SOLANA_MAX_DIGITS: usize = 44;

/// An address in one of its three forms. Each prints as the spelling it
/// was parsed from, so parsing what it prints gives the same value.
#[derive(Clone, Copy, Debug, Eq, Hash, Ord, PartialEq, PartialOrd)]
pub enum Address {
    /// An EVM account or contract: `0x` and 40 lower-case hex digits.
    Evm([u8; 20]),
    /// An EVM 32-byte word, a Uniswap v4 pool id: `0x` and 64 lower-case
    /// hex digits.
    EvmWord([u8; 32]),
    /// A Solana account: base58 text of exactly 32 bytes.
    Solana([u8; 32]),
}

impl Address {
    /// An EVM address; `None` for anything but `0x` and 40 lower-case hex
    /// digits.
    pub fn parse_evm(text: &str) -> Option<Address> {
        hex(text).map(Address::Evm)
    }

    /// An EVM word; `None` for anything but `0x` and 64 lower-case hex
    /// digits.
    pub fn parse_evm_word(text: &str) -> Option<Address> {
        hex(text).map(Address::EvmWord)
    }

    /// A Solana address; `None` for text that is not base58 or does not
    /// decode to exactly 32 bytes.
    pub fn parse_solana(text: &str) -> Option<Address> {
        // Decoding costs the square of the text's length, so longer text
        // is refused first; no 32 bytes need more than 44 digits.
        if text.len() > SOLANA_MAX_DIGITS {
            return None;
        }
        let bytes = bs58::decode(text).into_vec().ok()?;
        bytes.try_into().ok().map(Address::Solana)
    }

    /// The id of the Uniswap v4 pool with no hook that trades `token_a`
    /// against `token_b` at `fee` (millionths, the pool's own number) and
    /// `tick_spacing`: the Keccak-256 hash of the pool key's five 32-byte
    /// words, the lower token address first, then the higher, the fee, the
    /// tick spacing and the zero hook address. The order of the two tokens
    /// given does not matter. Native ETH is the zero address, which is
    /// valid here and sorts first.
    pub fn v4_pool_id(
        token_a: [u8; 20],
        token_b: [u8; 20],
        fee: u32,
        tick_spacing: i32,
    ) -> Address {
        let (low, high) = if token_a <= token_b {
            (token_a, token_b)
        } else {
            (token_b, token_a)
        };
        let mut hash = Keccak256::new();
        hash.update(word(&low, false));
        hash.update(word(&high, false));
        hash.update(word(&fee.to_be_bytes(), false));
        hash.update(word(&tick_spacing.to_be_bytes(), tick_spacing < 0));
        hash.update([0; 32]);
        Address::EvmWord(hash.finalize().into())
    }
}

/// `bytes` right-aligned in a 32-byte word, the rest zero, or all ones
/// when `negative` (a signed number's extension). Bytes past 32 are never
/// given; any would be dropped.
fn word(bytes: &[u8], negative: bool) -> [u8; 32] {
    let mut word = [if negative { 0xff } else { 0 }; 32];
    for (slot, byte) in word.iter_mut().rev().zip(bytes.iter().rev()) {
        *slot = *byte;
    }
    word
}

/// `N` bytes from `0x` and `2 × N` lower-case hex digits, or `None`.
fn hex<const N: usize>(text: &str) -> Option<[u8; N]> {
    let digits = text.strip_prefix("0x")?;
    if !digits
        .bytes()
        .all(|b| matches!(b, b'0'..=b'9' | b'a'..=b'f'))
    {
        return None;
    }
    let (pairs, rest) = digits.as_bytes().as_chunks::<2>();
    if !rest.is_empty() || pairs.len() != N {
        return None;
    }
    let mut out = [0; N];
    for (slot, pair) in out.iter_mut().zip(pairs) {
        // Every byte is an ASCII hex digit, so both conversions succeed.
        *slot = u8::from_str_radix(std::str::from_utf8(pair).ok()?, 16).ok()?;
    }
    Some(out)
}

impl fmt::Display for Address {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        let hex = |f: &mut fmt::Formatter<'_>, bytes: &[u8]| {
            f.write_str("0x")?;
            bytes.iter().try_for_each(|byte| write!(f, "{byte:02x}"))
        };
        match self {
            Address::Evm(bytes) => hex(f, bytes),
            Address::EvmWord(bytes) => hex(f, bytes),
            Address::Solana(bytes) => f.write_str(&bs58::encode(bytes).into_string()),
        }
    }
}

#[cfg(test)]
#[allow(
    clippy::arithmetic_side_effects,
    clippy::indexing_slicing,
    clippy::panic,
    clippy::unwrap_used,
    reason = "a test cuts its own fixed text, and panics to fail"
)]
mod tests {
    use super::*;

    const EVM: &str = "0xa0b86991c6218b36c1d19d4a2e9eb0ce3606eb48";
    const WORD: &str = "0x21c67e77068de97969ba93d4aab21826d33ca12bb9f565d8496e8fda8a82ca27";
    /// The USDC mint on Solana.
    const SOLANA: &str = "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v";

    type Parse = fn(&str) -> Option<Address>;

    #[test]
    fn each_form_parses_and_prints_back() {
        let forms: [(&str, Parse); 3] = [
            (EVM, Address::parse_evm),
            (WORD, Address::parse_evm_word),
            (SOLANA, Address::parse_solana),
        ];
        for (text, parse) in forms {
            let address = parse(text).unwrap();
            assert_eq!(address.to_string(), text);
            assert_eq!(parse(&address.to_string()), Some(address));
        }
        // Leading zero bytes are leading `1`s in base58, and print back.
        let zeros = Address::Solana([0; 32]);
        assert_eq!(Address::parse_solana(&zeros.to_string()), Some(zeros));
        assert_eq!(zeros.to_string(), "1".repeat(32));
    }

    #[test]
    fn hex_forms_refuse_every_other_shape() {
        let forms: [(&str, Parse); 2] =
            [(EVM, Address::parse_evm), (WORD, Address::parse_evm_word)];
        for (good, parse) in forms {
            let short = &good[..good.len() - 1];
            let long = format!("{good}0");
            let capital = good.replacen('a', "A", 1);
            let bare = &good[2..];
            let odd = format!("{short}g");
            for text in [short, &long, &capital, bare, &odd, "0x", "", "0X"] {
                assert_eq!(parse(text), None, "{text:?}");
            }
        }
        // Each form refuses the other's length.
        assert_eq!(Address::parse_evm(WORD), None);
        assert_eq!(Address::parse_evm_word(EVM), None);
        // A multi-byte character never splits a pair or panics.
        assert_eq!(Address::parse_evm(&format!("0x{}", "é".repeat(20))), None);
    }

    #[test]
    fn solana_refuses_other_lengths_and_non_base58() {
        let encode = |n: usize| bs58::encode(vec![7u8; n]).into_string();
        assert!(Address::parse_solana(&encode(32)).is_some());
        assert_eq!(Address::parse_solana(&encode(31)), None);
        assert_eq!(Address::parse_solana(&encode(33)), None);
        // `0`, `O`, `I` and `l` are not base58 digits: each one in place
        // of the good address's first digit is refused.
        for digit in ['0', 'O', 'I', 'l'] {
            let text = format!("{digit}{}", &SOLANA[1..]);
            assert_eq!(Address::parse_solana(&text), None, "{text:?}");
        }
        for text in ["not base58!", ""] {
            assert_eq!(Address::parse_solana(text), None, "{text:?}");
        }
        assert_eq!(Address::parse_solana(EVM), None);
        // Longer than any 32 bytes, refused before it is decoded; the
        // longest 32-byte value fits the limit.
        assert_eq!(Address::parse_solana(&"z".repeat(10_000)), None);
        let longest = Address::Solana([0xff; 32]).to_string();
        assert_eq!(longest.len(), SOLANA_MAX_DIGITS);
        assert!(Address::parse_solana(&longest).is_some());
    }

    #[test]
    fn a_real_v4_pool_id() {
        // The Uniswap v4 ETH/USDC pool on Ethereum mainnet at a 0.05% fee
        // (500 millionths) and the tick spacing of 10 that fee is given,
        // with no hook. Its id is the chain's, as GeckoTerminal lists the
        // pool, read 2026-12-10:
        // https://www.geckoterminal.com/eth/pools/0x21c67e77068de97969ba93d4aab21826d33ca12bb9f565d8496e8fda8a82ca27
        let Some(Address::Evm(usdc)) = Address::parse_evm(EVM) else {
            panic!("USDC's address parses");
        };
        let eth = [0; 20];
        let id = Address::parse_evm_word(WORD).unwrap();
        assert_eq!(Address::v4_pool_id(eth, usdc, 500, 10), id);
        assert_eq!(Address::v4_pool_id(usdc, eth, 500, 10), id);
        assert_ne!(Address::v4_pool_id(eth, usdc, 3_000, 60), id);
    }

    #[test]
    fn a_negative_number_fills_its_word_with_ones() {
        let mut minus_one = [0xff; 32];
        assert_eq!(word(&(-1i32).to_be_bytes(), true), minus_one);
        minus_one = [0; 32];
        minus_one[31] = 10;
        assert_eq!(word(&10i32.to_be_bytes(), false), minus_one);
    }
}
