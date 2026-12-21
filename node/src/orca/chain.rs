//! The accounts every pool on the chain shares: the clock, and each
//! token's mint.

use solana_pubkey::Pubkey;
use spl_token_2022_interface::extension::transfer_fee::{TransferFee, TransferFeeConfig};
use spl_token_2022_interface::extension::{
    BaseStateWithExtensions, ExtensionType, StateWithExtensions,
};
use spl_token_2022_interface::state::Mint;

use super::{AccountKind, DecodeError, DecodeReason};

/// The length of the clock sysvar's data: five 8-byte fields.
const CLOCK_LEN: usize = 40;

/// The length of a mint's base state, the whole of a classic SPL mint.
const MINT_LEN: usize = 82;

/// What the node reads from the clock sysvar.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct ChainClock {
    /// The slot the clock was written in.
    pub slot: u64,
    /// The epoch the slot is in, which picks a mint's transfer fee.
    pub epoch: u64,
    /// The chain's time, in seconds since the Unix epoch.
    pub unix_timestamp: i64,
}

/// Decodes the clock sysvar: slot, epoch start time, epoch, leader schedule
/// epoch and Unix time, each eight bytes little-endian. Any other length is
/// refused; every 40 bytes is some clock, so nothing else can be checked.
pub fn clock(bytes: &[u8]) -> Result<ChainClock, DecodeError> {
    match bytes.as_chunks::<8>() {
        (&[slot, _, epoch, _, time], []) => Ok(ChainClock {
            slot: u64::from_le_bytes(slot),
            epoch: u64::from_le_bytes(epoch),
            unix_timestamp: i64::from_le_bytes(time),
        }),
        _ => {
            let message = format!("{} bytes, not {CLOCK_LEN}", bytes.len());
            Err(DecodeError::new(
                AccountKind::Clock,
                DecodeReason::Layout(message),
            ))
        }
    }
}

/// The token program that owns a mint.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum TokenProgram {
    /// The classic SPL token program.
    Token,
    /// Token-2022, whose mints may carry extensions.
    Token2022,
}

/// One of a mint's two transfer-fee settings.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct FeeStep {
    /// The first epoch the setting applies in.
    pub epoch: u64,
    /// The rate, in basis points of the amount sent.
    pub rate_bps: u16,
    /// The most one transfer is charged, in the token's base units.
    pub cap: u64,
}

/// A mint's transfer-fee setting: the older fee, and the newer one that
/// replaces it from its epoch on.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct MintFees {
    /// Applies before the newer fee's epoch.
    pub older: FeeStep,
    /// Applies from its own epoch on.
    pub newer: FeeStep,
}

/// What the node reads from a mint.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct MintAccount {
    /// The token's decimals.
    pub decimals: u8,
    /// The program that owns the mint.
    pub program: TokenProgram,
    /// Its transfer-fee setting, when it has one; only a Token-2022 mint can.
    pub transfer_fee: Option<MintFees>,
}

/// The interface crate's refusal, as a mint's `Layout` reason.
fn refused(error: impl std::fmt::Display) -> DecodeError {
    DecodeError::new(AccountKind::Mint, DecodeReason::Layout(error.to_string()))
}

fn step(fee: &TransferFee) -> FeeStep {
    FeeStep {
        epoch: u64::from(fee.epoch),
        rate_bps: u16::from(fee.transfer_fee_basis_points),
        cap: u64::from(fee.maximum_fee),
    }
}

/// Decodes a mint owned by `owner`, read with the Token-2022 interface
/// crate, whose base state is the classic mint's layout. A classic mint is
/// exactly the base state; a Token-2022 mint may carry extensions, of
/// which only the transfer fee is read.
pub fn mint(owner: &Pubkey, bytes: &[u8]) -> Result<MintAccount, DecodeError> {
    let kind = AccountKind::Mint;
    let program = if *owner == spl_token_2022_interface::inline_spl_token::id() {
        TokenProgram::Token
    } else if *owner == spl_token_2022_interface::id() {
        TokenProgram::Token2022
    } else {
        return Err(DecodeError::new(kind, DecodeReason::Owner));
    };
    if bytes.len() < MINT_LEN {
        return Err(DecodeError::new(kind, DecodeReason::Short));
    }
    if program == TokenProgram::Token && bytes.len() != MINT_LEN {
        let message = format!("a classic mint of {} bytes, not {MINT_LEN}", bytes.len());
        return Err(DecodeError::new(kind, DecodeReason::Layout(message)));
    }
    let state = StateWithExtensions::<Mint>::unpack(bytes).map_err(refused)?;
    let types = state.get_extension_types().map_err(refused)?;
    let transfer_fee = if types.contains(&ExtensionType::TransferFeeConfig) {
        let config = state
            .get_extension::<TransferFeeConfig>()
            .map_err(refused)?;
        Some(MintFees {
            older: step(&config.older_transfer_fee),
            newer: step(&config.newer_transfer_fee),
        })
    } else {
        None
    };
    Ok(MintAccount {
        decimals: state.base.decimals,
        program,
        transfer_fee,
    })
}

#[cfg(test)]
#[expect(
    clippy::indexing_slicing,
    clippy::unwrap_used,
    reason = "a test panics to fail"
)]
mod tests {
    use rand::prelude::{Rng, SeedableRng, StdRng};

    use super::super::gave_value_or;

    use super::*;

    fn token() -> Pubkey {
        spl_token_2022_interface::inline_spl_token::id()
    }

    fn token_2022() -> Pubkey {
        spl_token_2022_interface::id()
    }

    /// Where a Token-2022 mint's account-type byte sits: past the base
    /// state, padded to a token account's 165 bytes.
    const ACCOUNT_TYPE_AT: usize = 165;

    fn clock_bytes(slot: u64, epoch: u64, time: i64) -> Vec<u8> {
        let mut out = Vec::new();
        out.extend(slot.to_le_bytes());
        out.extend(1_600_000_000i64.to_le_bytes());
        out.extend(epoch.to_le_bytes());
        out.extend(epoch.saturating_add(1).to_le_bytes());
        out.extend(time.to_le_bytes());
        out
    }

    /// A mint's base state: no mint authority, a supply, the decimals, the
    /// initialized flag and no freeze authority.
    fn base_mint(decimals: u8) -> Vec<u8> {
        let mut out = vec![0; 4 + 32];
        out.extend(1_000_000u64.to_le_bytes());
        out.push(decimals);
        out.push(1);
        out.extend([0; 4 + 32]);
        assert_eq!(out.len(), MINT_LEN);
        out
    }

    /// A Token-2022 mint carrying a transfer fee: the base state padded to
    /// an account's length, the mint's account-type byte, then one TLV
    /// entry. The fee's type is 1 and its value 108 bytes: two
    /// authorities, the withheld amount, then the older and newer fees,
    /// each epoch, cap and rate.
    fn fee_mint(decimals: u8, older: FeeStep, newer: FeeStep) -> Vec<u8> {
        let mut out = base_mint(decimals);
        out.resize(ACCOUNT_TYPE_AT, 0);
        out.push(1);
        out.extend(1u16.to_le_bytes());
        out.extend(108u16.to_le_bytes());
        out.extend([0; 32 + 32 + 8]);
        for fee in [older, newer] {
            out.extend(fee.epoch.to_le_bytes());
            out.extend(fee.cap.to_le_bytes());
            out.extend(fee.rate_bps.to_le_bytes());
        }
        out
    }

    fn fees() -> (FeeStep, FeeStep) {
        let older = FeeStep {
            epoch: 0,
            rate_bps: 50,
            cap: 5_000,
        };
        let newer = FeeStep {
            epoch: 800,
            rate_bps: 100,
            cap: 9_000,
        };
        (older, newer)
    }

    #[test]
    fn the_clock_decodes() {
        let read = clock(&clock_bytes(350_000_000, 810, 1_797_000_000)).unwrap();
        assert_eq!(
            read,
            ChainClock {
                slot: 350_000_000,
                epoch: 810,
                unix_timestamp: 1_797_000_000,
            }
        );
    }

    #[test]
    fn a_classic_mint_has_no_fee() {
        let read = mint(&token(), &base_mint(6)).unwrap();
        assert_eq!(
            read,
            MintAccount {
                decimals: 6,
                program: TokenProgram::Token,
                transfer_fee: None,
            }
        );
    }

    #[test]
    fn a_token_2022_mint_with_no_extension_has_no_fee() {
        let read = mint(&token_2022(), &base_mint(9)).unwrap();
        assert_eq!(read.program, TokenProgram::Token2022);
        assert_eq!(read.transfer_fee, None);
    }

    #[test]
    fn a_token_2022_mint_gives_both_fees() {
        let (older, newer) = fees();
        let read = mint(&token_2022(), &fee_mint(6, older, newer)).unwrap();
        assert_eq!(read.decimals, 6);
        assert_eq!(read.transfer_fee, Some(MintFees { older, newer }));
    }

    #[test]
    fn a_mint_owned_by_another_program_is_refused() {
        let other = Pubkey::new_from_array([8; 32]);
        assert_eq!(
            mint(&other, &base_mint(6)).unwrap_err().reason,
            DecodeReason::Owner
        );
    }

    #[test]
    fn a_mint_short_of_its_base_state_is_refused_as_short() {
        for owner in [token(), token_2022()] {
            let short = &base_mint(6)[..MINT_LEN - 1];
            assert_eq!(mint(&owner, short).unwrap_err().reason, DecodeReason::Short);
        }
    }

    #[test]
    fn a_classic_mint_with_extensions_is_refused() {
        let (older, newer) = fees();
        assert!(mint(&token(), &fee_mint(6, older, newer)).is_err());
    }

    #[test]
    fn every_cut_is_an_error() {
        let whole = clock_bytes(1, 2, 3);
        for len in 0..whole.len() {
            assert!(clock(&whole[..len]).is_err(), "clock cut to {len}");
        }
        assert!(clock(&[whole.clone(), vec![0]].concat()).is_err());

        let (older, newer) = fees();
        let whole = fee_mint(6, older, newer);
        // The fee entry's value starts after the base state's padding, the
        // account-type byte and the entry's four-byte header.
        let value_start = ACCOUNT_TYPE_AT + 1 + 4;
        for len in 0..whole.len() {
            let read = mint(&token_2022(), &whole[..len]);
            if len < value_start {
                // Short of the fee's value, a cut may read as a mint with no
                // extension, as the interface crate reads it; never a fee.
                assert!(
                    read.map_or(true, |m| m.transfer_fee.is_none()),
                    "mint cut to {len}"
                );
            } else {
                assert!(read.is_err(), "mint cut to {len}");
            }
        }
    }

    #[test]
    fn random_bytes_never_panic() {
        // Random bytes of every length up to past a fee mint, as each owner
        // and behind a valid base state, so the extension reader is reached.
        // Each must give a value or refuse as its own kind.
        let mint_as = |owner: &Pubkey, data: &[u8]| {
            assert!(gave_value_or(&mint(owner, data), AccountKind::Mint));
        };
        let mut rng = StdRng::seed_from_u64(3194);
        let (older, newer) = fees();
        let longest = fee_mint(6, older, newer).len() + 64;
        for _ in 0..8 {
            for len in 0..longest {
                let mut data: Vec<u8> = (0..len).map(|_| rng.gen()).collect();
                assert!(gave_value_or(&clock(&data), AccountKind::Clock));
                mint_as(&token(), &data);
                mint_as(&token_2022(), &data);
                if len >= MINT_LEN {
                    data[..MINT_LEN].copy_from_slice(&base_mint(6));
                    mint_as(&token_2022(), &data);
                    if len > ACCOUNT_TYPE_AT {
                        // The mint's account type, so the extension reader
                        // runs on the random entries behind it.
                        data[ACCOUNT_TYPE_AT] = 1;
                        mint_as(&token_2022(), &data);
                    }
                }
            }
        }
    }
}
