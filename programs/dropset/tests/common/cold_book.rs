//! The ten-vault cold book and the max-CU sender: the fixture `flip.rs`
//! measures the leg cap on and `swap_exact_in_cpi.rs` takes it under a
//! calling program, so both read the same book.

#![allow(dead_code)]

use anchor_v2_testing::{Keypair, Message, Signer, VersionedMessage, VersionedTransaction};
use dropset::{Price, N_LEVELS};
use litesvm::types::TransactionMetadata;
use solana_instruction::Instruction;
use solana_pubkey::Pubkey;

use super::fixture::{flip_profile, Fixture};

const COMPUTE_BUDGET_ID: Pubkey =
    Pubkey::from_str_const("ComputeBudget111111111111111111111111111111");
/// The per-transaction ceiling a `SetComputeUnitLimit` can request.
pub const MAX_TX_CU: u32 = 1_400_000;
/// The compute-budget program's `SetComputeUnitLimit` discriminant.
const SET_COMPUTE_UNIT_LIMIT: u8 = 2;
/// The vaults on [`ten_vault_book`].
pub const VAULTS: u32 = 10;
/// Each vault's seed deposit.
const SEED_BASE: u64 = 1_000_000;
const SEED_QUOTE: u64 = 1_085_000;

/// Send `ix` behind a `SetComputeUnitLimit` at the transaction ceiling,
/// so the measurement reports what the take costs rather than where the
/// 200k default cuts it off. `Err` carries the runtime error and the log
/// line that names it.
pub fn send_at_max_cu(
    f: &mut Fixture,
    payer: &Keypair,
    ix: Instruction,
) -> Result<TransactionMetadata, String> {
    let mut data = vec![SET_COMPUTE_UNIT_LIMIT];
    data.extend_from_slice(&MAX_TX_CU.to_le_bytes());
    let limit = Instruction::new_with_bytes(COMPUTE_BUDGET_ID, &data, vec![]);
    let blockhash = f.svm.latest_blockhash();
    let msg = Message::new_with_blockhash(&[limit, ix], Some(&payer.pubkey()), &blockhash);
    let txn = VersionedTransaction::try_new(VersionedMessage::Legacy(msg), &[payer]).unwrap();
    f.svm.send_transaction(txn).map_err(|e| {
        let last = e.meta.logs.last().cloned().unwrap_or_default();
        format!("{:?}: {last}", e.err)
    })
}

/// Ten vaults on one market, every level of every vault quoting a spread
/// at 12% of each leg a level, plus a taker funded to sweep it. Cold:
/// nothing has touched the book since the profiles were set. The mints and
/// the taker are ground to first-bump ATAs, so the CU a take reads here is
/// the same on every run and can be pinned against a fixed ceiling.
pub fn ten_vault_book() -> (Fixture, Keypair) {
    let ladder: Vec<(u32, u16, u32)> = (0..N_LEVELS as u32)
        .map(|i| ((i + 1) * 1_000, 1_200, u32::MAX))
        .collect();
    let profile = flip_profile(&ladder, &ladder, 500);
    let mut f = Fixture::bootstrap_first_bump();
    let auth = f.authority.insecure_clone();
    let reference = Price::encode(10_850_000, 0).unwrap().as_u32();
    for i in 0..VAULTS {
        let leader = f.funded_keypair(10 * super::SIGNER_FUNDING_LAMPORTS);
        f.create_vault(0, auth.pubkey(), false, leader.pubkey())
            .expect("vault");
        f.set_reference_price(&auth, i, reference, 0).expect("ref");
        f.set_liquidity_profile(&auth, i, profile).expect("profile");
        f.deposit_leader_as(&leader, i, SEED_BASE, SEED_QUOTE, SEED_BASE, SEED_QUOTE)
            .expect("seed");
        f.svm.expire_blockhash();
    }
    let taker = f.first_bump_depositor(20_000_000, 50_000_000);
    (f, taker)
}
