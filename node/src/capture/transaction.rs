//! The unsigned transaction a simulation runs: one swap, under a compute
//! limit high enough for a swap that crosses many ticks.

use orca_whirlpools_client::{SwapV2, SwapV2InstructionArgs};
use solana_pubkey::Pubkey;

const COMPUTE_BUDGET: Pubkey =
    Pubkey::from_str_const("ComputeBudget111111111111111111111111111111");

/// `SetComputeUnitLimit` at 1,400,000, the most one transaction may ask.
const COMPUTE_LIMIT: [u8; 5] = [2, 0xc0, 0x5c, 0x15, 0];

/// The swap's place in the transaction, after the compute limit.
pub const SWAP_PLACE: u64 = 1;

/// One account an instruction names.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct Named {
    pub key: Pubkey,
    pub signer: bool,
    pub writable: bool,
}

/// One instruction, by address.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Instruction {
    pub program: Pubkey,
    pub accounts: Vec<Named>,
    pub data: Vec<u8>,
}

/// The `swap_v2` over `accounts`, run by `program`. No price limit and no
/// amount threshold: the chain fills the size or refuses it.
pub fn swap(
    program: Pubkey,
    accounts: &SwapV2,
    a_to_b: bool,
    exact_in: bool,
    amount: u64,
) -> Instruction {
    let built = accounts.instruction(SwapV2InstructionArgs {
        amount,
        other_amount_threshold: if exact_in { 0 } else { u64::MAX },
        sqrt_price_limit: 0,
        amount_specified_is_input: exact_in,
        a_to_b,
        remaining_accounts_info: None,
    });
    Instruction {
        program,
        accounts: built
            .accounts
            .iter()
            .map(|meta| Named {
                key: meta.pubkey,
                signer: meta.is_signer,
                writable: meta.is_writable,
            })
            .collect(),
        data: built.data,
    }
}

/// A transaction ready to simulate, and its account list in order, which
/// the simulation's balances point into.
#[derive(Debug)]
pub struct Unsigned {
    pub keys: Vec<Pubkey>,
    pub bytes: Vec<u8>,
}

/// The legacy transaction running `swap`, its fee paid by `payer`, with
/// every signature and the blockhash left zero: the simulation skips the
/// first and replaces the second. `None` when a list is too long.
pub fn unsigned(payer: Pubkey, swap: &Instruction) -> Option<Unsigned> {
    let limit = Instruction {
        program: COMPUTE_BUDGET,
        accounts: Vec::new(),
        data: COMPUTE_LIMIT.to_vec(),
    };
    let instructions = [&limit, swap];

    // Each address once, its uses merged, the payer first.
    let mut merged = vec![Named {
        key: payer,
        signer: true,
        writable: true,
    }];
    let programs = instructions.iter().map(|instruction| Named {
        key: instruction.program,
        signer: false,
        writable: false,
    });
    for named in programs.chain(swap.accounts.iter().copied()) {
        match merged.iter_mut().find(|held| held.key == named.key) {
            Some(held) => {
                held.signer |= named.signer;
                held.writable |= named.writable;
            }
            None => merged.push(named),
        }
    }
    // Signers first, writable before read-only in each half. The sort is
    // stable, so the payer keeps its place at the front.
    merged.sort_by_key(|named| (!named.signer, !named.writable));
    let count = |signer: bool, writable: Option<bool>| {
        let matching = merged.iter().filter(|named| {
            named.signer == signer && writable.is_none_or(|writable| named.writable == writable)
        });
        u8::try_from(matching.count()).ok()
    };
    let signers = count(true, None)?;
    let keys: Vec<Pubkey> = merged.iter().map(|named| named.key).collect();
    let place = |key: &Pubkey| {
        let place = keys.iter().position(|held| held == key)?;
        u8::try_from(place).ok()
    };

    let mut bytes = vec![short(signers.into())?];
    bytes.resize(1 + 64 * usize::from(signers), 0);
    bytes.extend([
        signers,
        count(true, Some(false))?,
        count(false, Some(false))?,
    ]);
    bytes.push(short(keys.len())?);
    keys.iter().for_each(|key| bytes.extend(key.as_ref()));
    bytes.extend([0; 32]);
    bytes.push(short(instructions.len())?);
    for instruction in instructions {
        bytes.push(place(&instruction.program)?);
        bytes.push(short(instruction.accounts.len())?);
        for named in &instruction.accounts {
            bytes.push(place(&named.key)?);
        }
        bytes.push(short(instruction.data.len())?);
        bytes.extend(&instruction.data);
    }
    Some(Unsigned { keys, bytes })
}

/// A length in the transaction's compact encoding, which is one byte below
/// 128; nothing here is longer.
fn short(length: usize) -> Option<u8> {
    u8::try_from(length).ok().filter(|length| *length < 0x80)
}

#[cfg(test)]
mod tests {
    use super::*;

    fn key(n: u8) -> Pubkey {
        Pubkey::new_from_array([n; 32])
    }

    fn named(n: u8, signer: bool, writable: bool) -> Named {
        Named {
            key: key(n),
            signer,
            writable,
        }
    }

    #[test]
    fn the_transaction_lays_out_each_address_once_by_its_rights() {
        let swap = Instruction {
            program: key(7),
            accounts: vec![
                named(3, false, false),
                named(4, false, true),
                named(2, true, false),
                named(3, false, true),
            ],
            data: vec![9, 9],
        };
        let built = unsigned(key(1), &swap).unwrap();
        // The payer, the read-only signer, the two writable accounts, then
        // the two programs.
        assert_eq!(
            built.keys,
            [key(1), key(2), key(3), key(4), COMPUTE_BUDGET, key(7)]
        );
        let mut expected = vec![2];
        expected.extend([0; 128]);
        expected.extend([2, 1, 2, 6]);
        built
            .keys
            .iter()
            .for_each(|key| expected.extend(key.as_ref()));
        expected.extend([0; 32]);
        expected.push(2);
        expected.extend([4, 0, 5, 2, 0xc0, 0x5c, 0x15, 0]);
        expected.extend([5, 4, 2, 3, 1, 2, 2, 9, 9]);
        assert_eq!(built.bytes, expected);
    }

    #[test]
    fn the_compute_limit_is_1_400_000() {
        let limit: [u8; 4] = COMPUTE_LIMIT[1..].try_into().unwrap();
        assert_eq!(u32::from_le_bytes(limit), 1_400_000);
    }
}
