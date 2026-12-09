//! The ten-vault cold book and the max-CU sender: the fixture `flip.rs`
//! measures the leg cap on and `swap_exact_in_cpi.rs` takes it under a
//! calling program, so both read the same book. [`vault_book`] builds the
//! same book at another vault count or on another fixture, for the heap
//! headroom pins in `flip.rs`.

#![allow(dead_code)]

use anchor_v2_testing::{Keypair, Message, Signer, VersionedMessage, VersionedTransaction};
use dropset::{Price, N_LEVELS};
use litesvm::types::TransactionMetadata;
use solana_instruction::Instruction;
use solana_pubkey::Pubkey;

use super::fixture::{flip_profile, Fixture, PROFILE_BYTES};

const COMPUTE_BUDGET_ID: Pubkey =
    Pubkey::from_str_const("ComputeBudget111111111111111111111111111111");
/// The per-transaction ceiling a `SetComputeUnitLimit` can request.
pub const MAX_TX_CU: u32 = 1_400_000;
/// The compute-budget program's `RequestHeapFrame` discriminant.
const REQUEST_HEAP_FRAME: u8 = 1;
/// The compute-budget program's `SetComputeUnitLimit` discriminant.
const SET_COMPUTE_UNIT_LIMIT: u8 = 2;
/// The largest heap frame a transaction can request.
pub const MAX_HEAP_FRAME_BYTES: u32 = 256 * 1024;
/// The vaults on [`ten_vault_book`].
pub const VAULTS: u32 = 10;
/// Each vault's seed deposit.
pub const SEED_BASE: u64 = 1_000_000;
pub const SEED_QUOTE: u64 = 1_085_000;

/// Send `ix` behind a `SetComputeUnitLimit` at the transaction ceiling,
/// so the measurement reports what the take costs rather than where the
/// 200k default cuts it off. `Err` carries the runtime error and the log
/// line that names it.
pub fn send_at_max_cu(
    f: &mut Fixture,
    payer: &Keypair,
    ix: Instruction,
) -> Result<TransactionMetadata, String> {
    send_with_heap(f, payer, None, ix)
}

/// [`send_at_max_cu`], with a `RequestHeapFrame` for `heap_bytes` ahead
/// of the take when given.
pub fn send_with_heap(
    f: &mut Fixture,
    payer: &Keypair,
    heap_bytes: Option<u32>,
    ix: Instruction,
) -> Result<TransactionMetadata, String> {
    let mut data = vec![SET_COMPUTE_UNIT_LIMIT];
    data.extend_from_slice(&MAX_TX_CU.to_le_bytes());
    let mut ixs = vec![Instruction::new_with_bytes(
        COMPUTE_BUDGET_ID,
        &data,
        vec![],
    )];
    if let Some(bytes) = heap_bytes {
        let mut data = vec![REQUEST_HEAP_FRAME];
        data.extend_from_slice(&bytes.to_le_bytes());
        ixs.push(Instruction::new_with_bytes(
            COMPUTE_BUDGET_ID,
            &data,
            vec![],
        ));
    }
    ixs.push(ix);
    let blockhash = f.svm.latest_blockhash();
    let msg = Message::new_with_blockhash(&ixs, Some(&payer.pubkey()), &blockhash);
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
/// the minimum its derivations can cost, not only the same on every run.
pub fn ten_vault_book() -> (Fixture, Keypair) {
    vault_book(Fixture::bootstrap_first_bump(), VAULTS)
}

/// The eight-level ladder every book here quotes, at 12% of each leg a
/// level, flipping at a 500 ppm spread.
pub fn book_profile() -> [u8; PROFILE_BYTES] {
    let ladder: Vec<(u32, u16, u32)> = (0..N_LEVELS as u32)
        .map(|i| ((i + 1) * 1_000, 1_200, u32::MAX))
        .collect();
    flip_profile(&ladder, &ladder, 500)
}

/// [`ten_vault_book`] on any fixture and at any vault count, raising the
/// registry's vault cap past ten when asked to. The taker is ground to
/// first-bump ATAs only on SPL-token legs, the one case the grind knows.
pub fn vault_book(mut f: Fixture, vaults: u32) -> (Fixture, Keypair) {
    if vaults > VAULTS {
        f.poke_max_vaults_per_market(u8::try_from(vaults).expect("a u8 vault cap"));
    }
    let auth = f.authority.insecure_clone();
    let reference = Price::encode(10_850_000, 0).unwrap().as_u32();
    for i in 0..vaults {
        let leader = f.funded_keypair(10 * super::SIGNER_FUNDING_LAMPORTS);
        f.create_vault(0, auth.pubkey(), false, leader.pubkey())
            .expect("vault");
        f.set_reference_price(&auth, i, reference, 0).expect("ref");
        f.set_liquidity_profile(&auth, i, book_profile())
            .expect("profile");
        f.deposit_leader_as(&leader, i, SEED_BASE, SEED_QUOTE, SEED_BASE, SEED_QUOTE)
            .expect("seed");
        f.svm.expire_blockhash();
    }
    let spl_legs =
        [f.base_token_program, f.quote_token_program] == [super::SPL_TOKEN_PROGRAM_ID; 2];
    let taker = if spl_legs {
        f.first_bump_depositor(20_000_000, 50_000_000)
    } else {
        f.funded_depositor(20_000_000, 50_000_000)
    };
    (f, taker)
}
