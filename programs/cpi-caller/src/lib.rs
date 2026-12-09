// cspell:word nostd

//! A test-only calling program that takes on dropset by CPI, the way a
//! router does: the taker is this program's own derived account, which
//! signs the inner `swap_exact_in` with its seeds.
//!
//! Accounts: dropset's program account, then `swap_exact_in`'s 13 accounts
//! in order, the first being the taker. Data: the taker's bump, then
//! `swap_exact_in`'s instruction data verbatim. Every account is forwarded
//! with the flags it arrived with, except that the taker is marked a signer.
//!
//! **Never deploy it.** The callee is whatever program the first account
//! names, unchecked, so the derived taker signs any instruction for anyone.

#![no_std]

use pinocchio::{
    cpi::{invoke_signed, Seed, Signer},
    error::ProgramError,
    instruction::{InstructionAccount, InstructionView},
    no_allocator, nostd_panic_handler, program_entrypoint, AccountView, Address, ProgramResult,
};

/// `swap_exact_in`'s account count.
const SWAP_ACCOUNTS: usize = 13;
/// The taker's seed: the taker is `find_program_address(&[TAKER_SEED], id)`.
const TAKER_SEED: &[u8] = b"taker";

program_entrypoint!(process, { SWAP_ACCOUNTS + 1 });
no_allocator!();
nostd_panic_handler!();

fn process(_program_id: &Address, accounts: &mut [AccountView], data: &[u8]) -> ProgramResult {
    let Some((dropset, forwarded)) = accounts.split_first() else {
        return Err(ProgramError::NotEnoughAccountKeys);
    };
    let forwarded: &[AccountView; SWAP_ACCOUNTS] = forwarded
        .try_into()
        .map_err(|_| ProgramError::NotEnoughAccountKeys)?;
    let Some((&bump, swap_data)) = data.split_first() else {
        return Err(ProgramError::InvalidInstructionData);
    };
    let metas: [InstructionAccount; SWAP_ACCOUNTS] = core::array::from_fn(|i| {
        let account = &forwarded[i];
        InstructionAccount::new(
            account.address(),
            account.is_writable(),
            i == 0 || account.is_signer(),
        )
    });
    let ix = InstructionView {
        program_id: dropset.address(),
        data: swap_data,
        accounts: &metas,
    };
    let bump = [bump];
    let seeds = [Seed::from(TAKER_SEED), Seed::from(&bump)];
    invoke_signed(&ix, forwarded, &[Signer::from(&seeds)])
}
