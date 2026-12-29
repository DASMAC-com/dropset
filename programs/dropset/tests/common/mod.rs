use anchor_lang::{bytemuck, Discriminator};
use anchor_v2_testing::{Keypair, Message, Signer, VersionedMessage, VersionedTransaction};
use litesvm::{types::TransactionMetadata, LiteSVM};
use solana_instruction::{AccountMeta, Instruction};
use solana_loader_v3_interface::{instruction as loader_v3, state::UpgradeableLoaderState};
use solana_native_token::LAMPORTS_PER_SOL;
use solana_pubkey::Pubkey;

pub use dropset::ID as PROGRAM_ID;

/// Shared market bootstrap + per-instruction ix-builders. See
/// [`fixture::Fixture`].
pub mod fixture;

/// Decoders for the `emit_cpi!` event records carried in a
/// transaction's inner instructions. See [`events`].
pub mod events;

/// The ten-vault cold book and the max-CU sender. See [`cold_book`].
pub mod cold_book;

const PROGRAM_SO_PATH: &str = concat!(
    env!("CARGO_MANIFEST_DIR"),
    "/../../target/deploy/dropset.so"
);
/// The reference (feature-off) build — the Rust↔ASM parity oracle,
/// produced by `make program-parity`. `dropset.so` is now the asm build
/// (the default feature set), so this is the *reference* artifact the
/// parity tests compare it against. Absent in a plain `cargo test` run.
pub const REF_PROGRAM_SO_PATH: &str = concat!(
    env!("CARGO_MANIFEST_DIR"),
    "/../../target/deploy/dropset_ref.so"
);
const PROGRAM_KEYPAIR_PATH: &str = concat!(
    env!("CARGO_MANIFEST_DIR"),
    "/../../target/deploy/dropset-keypair.json"
);

/// Fits comfortably under the per-txn size limit.
const WRITE_CHUNK: usize = 900;

/// Buffer rent + fees across `create_buffer` + `Write`s + `deploy`.
pub const PAYER_FUNDING_LAMPORTS: u64 = 100 * LAMPORTS_PER_SOL;
/// Covers txn fees only.
pub const SIGNER_FUNDING_LAMPORTS: u64 = LAMPORTS_PER_SOL;

/// The compute a transaction gets per non-builtin instruction when it sets
/// no `SetComputeUnitLimit` — so all a bare `swap` gets.
#[allow(dead_code)]
pub const DEFAULT_INSTRUCTION_CU: u64 = 200_000;

std::thread_local! {
    static NEXT_KEY: std::cell::Cell<u64> = const { std::cell::Cell::new(0) };
}

/// A keypair fixed by the running test's name and how many keys it has
/// drawn so far, in place of a random `Keypair::new()`.
///
/// Every PDA and ATA a handler re-derives by canonical search pays 1,500
/// CU per rejected bump, so on random keys each compute reading moved in
/// 1,500-unit steps from run to run. The test harness runs each test on a
/// thread named after it, and the counter is per thread, so a test draws
/// the same keys on every run, alone or beside the rest of its binary.
/// Renaming a test, or drawing its keys in another order, moves its
/// readings once.
pub fn test_keypair() -> Keypair {
    let n = NEXT_KEY.with(|next| next.replace(next.get() + 1));
    // FNV-1a over the test name (from its 64-bit offset basis), then the
    // SplitMix64 output mix for each word of the 32 secret bytes.
    let name = std::thread::current().name().unwrap_or_default().to_owned();
    let mut state = name.bytes().fold(14_695_981_039_346_656_037_u64, |h, b| {
        (h ^ u64::from(b)).wrapping_mul(0x0100_0000_01b3)
    }) ^ n.wrapping_mul(0xd605_bbb5_8c8a_bbf1);
    let mut secret = [0u8; 32];
    for word in secret.as_chunks_mut::<8>().0 {
        state = state.wrapping_add(0x9e37_79b9_7f4a_7c15);
        let mut z = state;
        z = (z ^ (z >> 30)).wrapping_mul(0xbf58_476d_1ce4_e5b9);
        z = (z ^ (z >> 27)).wrapping_mul(0x94d0_49bb_1331_11eb);
        *word = (z ^ (z >> 31)).to_le_bytes();
    }
    Keypair::new_from_array(secret)
}

/// Real upgradeable-loader deploy (`create_buffer` → chunked `Write`s →
/// `DeployWithMaxDataLen`) with `authority` as the upgrade authority.
pub fn deploy_with_authority(authority: &Keypair) -> LiteSVM {
    deploy_with_authority_from(authority, PROGRAM_SO_PATH)
}

/// Like [`deploy_with_authority`] but deploys the `.so` at `so_path` — the
/// hook the parity tests use to stand up the reference oracle
/// (`REF_PROGRAM_SO_PATH`) alongside the default asm build.
pub fn deploy_with_authority_from(authority: &Keypair, so_path: &str) -> LiteSVM {
    let mut svm = anchor_v2_testing::svm();
    // litesvm 0.18 opens at a mainnet-scale slot (447_552_000) where 0.11
    // opened at 0. The suites stamp `quote_slot` in the single digits (the
    // distinguished-fixture convention in `fixture.rs`), so restore slot 0
    // before deploying — after it, the loader would see a future
    // deployment slot.
    let mut clock = svm.get_sysvar::<solana_clock::Clock>();
    clock.slot = 0;
    svm.set_sysvar(&clock);
    // The Rent sysvar is left as litesvm sets it from its feature set, so
    // the program funds PDAs at that rate and the suites assert it through
    // `minimum_balance_for_rent_exemption` — a litesvm bump that moves the
    // rate carries through with no edit here.

    let payer = test_keypair();
    svm.airdrop(&payer.pubkey(), PAYER_FUNDING_LAMPORTS)
        .unwrap();
    svm.airdrop(&authority.pubkey(), SIGNER_FUNDING_LAMPORTS)
        .unwrap();

    let program_kp = solana_keypair::read_keypair_file(PROGRAM_KEYPAIR_PATH)
        .expect("program keypair (run `anchor keys sync && anchor build`)");
    assert_eq!(program_kp.pubkey(), PROGRAM_ID);
    let program_so = std::fs::read(so_path).expect("program .so (run `anchor build`)");
    let buffer_kp = write_program_buffer(&mut svm, &payer, authority, &program_so);

    let program_lamports =
        svm.minimum_balance_for_rent_exemption(UpgradeableLoaderState::size_of_program());
    let deploy = loader_v3::deploy_with_max_program_len(
        &payer.pubkey(),
        &PROGRAM_ID,
        &buffer_kp.pubkey(),
        &authority.pubkey(),
        program_lamports,
        program_so.len(),
    )
    .unwrap();
    send_signed(&mut svm, &[&payer, &program_kp, authority], &deploy);

    svm
}

/// Write `program_so` into a fresh loader buffer that `authority` controls.
fn write_program_buffer(
    svm: &mut LiteSVM,
    payer: &Keypair,
    authority: &Keypair,
    program_so: &[u8],
) -> Keypair {
    let buffer_kp = test_keypair();
    let buffer_lamports = svm.minimum_balance_for_rent_exemption(
        UpgradeableLoaderState::size_of_buffer(program_so.len()),
    );
    let create_buffer = loader_v3::create_buffer(
        &payer.pubkey(),
        &buffer_kp.pubkey(),
        &authority.pubkey(),
        buffer_lamports,
        program_so.len(),
    )
    .unwrap();
    send_signed(svm, &[payer, &buffer_kp], &create_buffer);

    for (i, chunk) in program_so.chunks(WRITE_CHUNK).enumerate() {
        let ixn = loader_v3::write(
            &buffer_kp.pubkey(),
            &authority.pubkey(),
            (i * WRITE_CHUNK) as u32,
            chunk.to_vec(),
        );
        send_signed(svm, &[payer, authority], &[ixn]);
    }
    buffer_kp
}

/// Upgrade the deployed program in place to the default build
/// ([`PROGRAM_SO_PATH`]) through the loader's own `Upgrade`, a slot later
/// since the loader refuses one in the slot it deployed in.
#[allow(dead_code)]
pub fn upgrade_to_default_build(svm: &mut LiteSVM, authority: &Keypair) {
    let payer = test_keypair();
    svm.airdrop(&payer.pubkey(), PAYER_FUNDING_LAMPORTS)
        .unwrap();
    let program_so = std::fs::read(PROGRAM_SO_PATH).expect("program .so (run `make program`)");
    let buffer_kp = write_program_buffer(svm, &payer, authority, &program_so);
    let mut clock = svm.get_sysvar::<solana_clock::Clock>();
    clock.slot += 1;
    svm.set_sysvar(&clock);
    let upgrade = loader_v3::upgrade(
        &PROGRAM_ID,
        &buffer_kp.pubkey(),
        &authority.pubkey(),
        &payer.pubkey(),
    );
    send_signed(svm, &[&payer, authority], &[upgrade]);
}

/// Send a single instruction signed by `signer` (also the fee payer).
/// Returns the debug-formatted runtime error on failure.
pub fn send_ixn(svm: &mut LiteSVM, signer: &Keypair, ixn: Instruction) -> Result<(), String> {
    send_ixn_meta(svm, signer, ixn).map(|_| ())
}

/// Like [`send_ixn`] but yields the [`TransactionMetadata`] on success —
/// tests that decode emitted events need the inner instructions it
/// carries (see [`fixture`]'s `*_meta` senders and `common::events`).
pub fn send_ixn_meta(
    svm: &mut LiteSVM,
    signer: &Keypair,
    ixn: Instruction,
) -> Result<TransactionMetadata, String> {
    send_ixn_signed_meta(svm, &[signer], ixn)
}

/// Like [`send_ixn_meta`] for an instruction that needs more than one
/// signature. `signers[0]` is the fee payer.
pub fn send_ixn_signed_meta(
    svm: &mut LiteSVM,
    signers: &[&Keypair],
    ixn: Instruction,
) -> Result<TransactionMetadata, String> {
    let touched: Vec<Pubkey> = ixn.accounts.iter().map(|m| m.pubkey).collect();
    // No discriminator is longer than eight bytes; the log keeps at most
    // that many, and a reader matches its discriminator as a prefix.
    let discriminator =
        (ixn.program_id == PROGRAM_ID).then(|| ixn.data[..ixn.data.len().min(8)].to_vec());
    let blockhash = svm.latest_blockhash();
    let msg = Message::new_with_blockhash(&[ixn], Some(&signers[0].pubkey()), &blockhash);
    let txn = VersionedTransaction::try_new(VersionedMessage::Legacy(msg), signers).unwrap();
    let meta = svm
        .send_transaction(txn)
        .map_err(|e| format!("{:?}", e.err))?;
    assert_reserves_zero(svm, &touched);
    if let Some(discriminator) = discriminator {
        CU_LOG.with(|log| {
            log.borrow_mut()
                .push((discriminator, meta.compute_units_consumed))
        });
    }
    Ok(meta)
}

std::thread_local! {
    static CU_LOG: std::cell::RefCell<Vec<(Vec<u8>, u64)>> = const {
        std::cell::RefCell::new(Vec::new())
    };
}

/// Every program instruction this test has landed through the senders
/// above, as `(data prefix, compute units)` in send order, draining the
/// log. The compute table (`tests/compute_table.rs`) reads one lifecycle's
/// worth of it rather than threading a metadata return through each
/// fixture helper.
#[allow(dead_code)]
pub fn take_cu_log() -> Vec<(Vec<u8>, u64)> {
    CU_LOG.with(|log| std::mem::take(&mut *log.borrow_mut()))
}

/// The carve rule's precondition, checked after every instruction the
/// tests send: each `_reserved` block on every program-owned account the
/// instruction touched is all-zero, so a later carve can read zero as its
/// field's pre-carve meaning. Every header's reserve is its last field,
/// so the span is `offset_of!(H, _reserved)..size_of::<H>()`.
fn assert_reserves_zero(svm: &LiteSVM, touched: &[Pubkey]) {
    use core::mem::{offset_of, size_of};
    use dropset::{MarketHeader, RegistryHeader, VaultDepositorHeader};

    for key in touched {
        let Some(acct) = svm.get_account(key) else {
            continue;
        };
        if acct.owner != PROGRAM_ID || acct.data.len() < 8 {
            continue;
        }
        let (disc, body) = acct.data.split_at(8);
        let (name, reserve) = if disc == RegistryHeader::DISCRIMINATOR {
            let off = offset_of!(RegistryHeader, _reserved);
            ("RegistryHeader", &body[off..size_of::<RegistryHeader>()])
        } else if disc == MarketHeader::DISCRIMINATOR {
            let off = offset_of!(MarketHeader, _reserved);
            ("MarketHeader", &body[off..size_of::<MarketHeader>()])
        } else if disc == VaultDepositorHeader::DISCRIMINATOR {
            let off = offset_of!(VaultDepositorHeader, _reserved);
            (
                "VaultDepositorHeader",
                &body[off..size_of::<VaultDepositorHeader>()],
            )
        } else {
            continue;
        };
        assert!(
            reserve.iter().all(|&b| b == 0),
            "{name}._reserved at {key} is not all-zero after an instruction"
        );
    }
}

/// Decode a `Slab<H, T>` account buffer into `(header, tail items)`.
/// Layout: `[disc:8][H][len:u32 LE][items...]`. Assumes the standard
/// 8-byte `#[account]` discriminator and `align_of::<T>() == 1` (true
/// for our `Address`/`Pod`-byte tails), so items start right after the
/// length prefix with no padding.
#[allow(dead_code)]
pub fn decode_slab<H, T>(data: &[u8]) -> (&H, &[T])
where
    H: bytemuck::Pod,
    T: bytemuck::Pod,
{
    const DISC: usize = 8;
    let header_end = DISC + core::mem::size_of::<H>();
    let header = bytemuck::from_bytes::<H>(&data[DISC..header_end]);
    let len = u32::from_le_bytes(data[header_end..header_end + 4].try_into().unwrap()) as usize;
    let items_start = header_end + 4;
    let items = bytemuck::cast_slice::<u8, T>(
        &data[items_start..items_start + len * core::mem::size_of::<T>()],
    );
    (header, items)
}

/// Assert a `send_ixn` failure string carries the program's custom error
/// code for `code`. Derives the expected `Custom(N)` from the program's
/// own `From<DropsetError>` mapping, so it tracks any change to the error
/// offset or variant order rather than hard-coding a number.
#[allow(dead_code)]
pub fn assert_program_error(err: &str, code: dropset::DropsetError) {
    let expected = format!("{:?}", anchor_lang::Error::from(code));
    assert!(err.contains(&expected), "expected {expected}, got: {err}");
}

/// Assert a `send_ixn` failure carries `variant` of Solana's
/// `InstructionError` — e.g. `"IllegalOwner"`, `"InvalidAccountData"`,
/// `"IncorrectProgramId"`, `"InvalidSeeds"`. Used for negative tests
/// whose rejection comes from the runtime or a CPI rather than from a
/// `DropsetError`.
#[allow(dead_code)]
pub fn assert_instruction_error(err: &str, variant: &str) {
    assert!(
        err.contains(variant),
        "expected InstructionError containing {variant:?}, got: {err}"
    );
}

/// Assert an anchor `#[account]` buffer matches `expected` exactly: owned
/// by the program, prefixed with `T`'s discriminator, body bytes
/// bytemuck-equal to `expected`, total length equal to
/// `disc.len() + size_of::<T>()` (catches any padding / trailing bytes the
/// framework might inject).
#[allow(dead_code)]
pub fn assert_anchor_account_eq<T>(data: &[u8], owner: &Pubkey, expected: &T)
where
    T: Discriminator + bytemuck::Pod,
{
    let disc_len = T::DISCRIMINATOR.len();
    assert_eq!(owner, &PROGRAM_ID, "account not owned by program");
    assert_eq!(
        data.len(),
        disc_len + core::mem::size_of::<T>(),
        "account length != disc + size_of::<T>()"
    );
    let (disc, body) = data.split_at(disc_len);
    assert_eq!(disc, T::DISCRIMINATOR, "discriminator mismatch");
    assert_eq!(body, bytemuck::bytes_of(expected), "body bytes mismatch");
}

/// SPL Token program ID.
pub const SPL_TOKEN_PROGRAM_ID: Pubkey =
    Pubkey::from_str_const("TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA");
/// Token-2022 (Token Extensions) program ID.
pub const TOKEN_2022_PROGRAM_ID: Pubkey =
    Pubkey::from_str_const("TokenzQdBNbLqP5VEhdkAS6EPFLC1PHnBqCXEpPxuEb");
/// Associated Token Account program ID.
pub const ATA_PROGRAM_ID: Pubkey =
    Pubkey::from_str_const("ATokenGPvbdGVxr1b2hvZbsiqW5xWH25efTNsLJA8knL");
const SYSTEM_PROGRAM_ID: Pubkey = Pubkey::from_str_const("11111111111111111111111111111111");

/// Derive the associated-token-account address for `(wallet, mint, token_program)`.
pub fn associated_token_address(wallet: &Pubkey, mint: &Pubkey, token_program: &Pubkey) -> Pubkey {
    Pubkey::find_program_address(
        &[wallet.as_ref(), token_program.as_ref(), mint.as_ref()],
        &ATA_PROGRAM_ID,
    )
    .0
}

/// SPL Token Mint account size (bytes).
const MINT_LEN: usize = 82;
/// SPL Token Account size (bytes).
#[allow(dead_code)]
const TOKEN_ACCOUNT_LEN: usize = 165;

/// Create an SPL Token mint with 6 decimals, owned by `authority`.
/// Returns the mint address.
pub fn create_spl_mint(svm: &mut LiteSVM, authority: &Keypair) -> Pubkey {
    create_spl_mint_at(svm, authority, &test_keypair())
}

/// [`create_spl_mint`] at a caller-chosen address — for a fixture that
/// grinds its mint keys (see `Fixture::bootstrap_first_bump`).
pub fn create_spl_mint_at(svm: &mut LiteSVM, authority: &Keypair, mint_kp: &Keypair) -> Pubkey {
    let lamports = svm.minimum_balance_for_rent_exemption(MINT_LEN);

    // SystemProgram::CreateAccount instruction (index 0).
    let mut create_data = Vec::with_capacity(4 + 8 + 8 + 32);
    create_data.extend_from_slice(&0u32.to_le_bytes()); // instruction index
    create_data.extend_from_slice(&lamports.to_le_bytes());
    create_data.extend_from_slice(&(MINT_LEN as u64).to_le_bytes());
    create_data.extend_from_slice(&SPL_TOKEN_PROGRAM_ID.to_bytes());

    let create = Instruction::new_with_bytes(
        SYSTEM_PROGRAM_ID,
        &create_data,
        vec![
            AccountMeta::new(authority.pubkey(), true),
            AccountMeta::new(mint_kp.pubkey(), true),
        ],
    );

    // InitializeMint2 instruction data: [20u8, decimals, mint_authority(32), 0 (no freeze)]
    let mut mint_data = vec![20u8, 6]; // discriminator + 6 decimals
    mint_data.extend_from_slice(&authority.pubkey().to_bytes()); // mint authority
    mint_data.push(0); // COption::None for freeze authority

    let init_mint = Instruction::new_with_bytes(
        SPL_TOKEN_PROGRAM_ID,
        &mint_data,
        vec![AccountMeta::new(mint_kp.pubkey(), false)],
    );

    send_signed(svm, &[authority, mint_kp], &[create, init_mint]);
    mint_kp.pubkey()
}

/// Create a Token-2022 mint with 6 decimals, owned by `authority`.
/// Returns the mint address.
#[allow(dead_code)]
pub fn create_token2022_mint(svm: &mut LiteSVM, authority: &Keypair) -> Pubkey {
    let mint_kp = test_keypair();
    let lamports = svm.minimum_balance_for_rent_exemption(MINT_LEN);

    let mut create_data = Vec::with_capacity(4 + 8 + 8 + 32);
    create_data.extend_from_slice(&0u32.to_le_bytes());
    create_data.extend_from_slice(&lamports.to_le_bytes());
    create_data.extend_from_slice(&(MINT_LEN as u64).to_le_bytes());
    create_data.extend_from_slice(&TOKEN_2022_PROGRAM_ID.to_bytes());

    let create = Instruction::new_with_bytes(
        SYSTEM_PROGRAM_ID,
        &create_data,
        vec![
            AccountMeta::new(authority.pubkey(), true),
            AccountMeta::new(mint_kp.pubkey(), true),
        ],
    );

    let mut mint_data = vec![20u8, 6];
    mint_data.extend_from_slice(&authority.pubkey().to_bytes());
    mint_data.push(0); // COption::None for freeze authority

    let init_mint = Instruction::new_with_bytes(
        TOKEN_2022_PROGRAM_ID,
        &mint_data,
        vec![AccountMeta::new(mint_kp.pubkey(), false)],
    );

    send_signed(svm, &[authority, &mint_kp], &[create, init_mint]);
    mint_kp.pubkey()
}

/// Create a Token-2022 mint with 6 decimals and mint authority `authority`
/// carrying `extensions`, with `freeze_authority` set when given. The
/// account is sized for the extension set, and `init_extensions(mint,
/// authority)` returns the extensions' initialize instructions, which run
/// ahead of `InitializeMint2` as Token-2022 requires.
#[allow(dead_code)]
pub fn create_token2022_mint_with(
    svm: &mut LiteSVM,
    authority: &Keypair,
    extensions: &[spl_token_2022_interface::extension::ExtensionType],
    freeze_authority: Option<&Pubkey>,
    init_extensions: impl FnOnce(&Pubkey, &Pubkey) -> Vec<Instruction>,
) -> Pubkey {
    use spl_token_2022_interface::{extension::ExtensionType, instruction, state::Mint};

    let mint_kp = test_keypair();
    let mint = mint_kp.pubkey();
    let len = ExtensionType::try_calculate_account_len::<Mint>(extensions).unwrap();
    let lamports = svm.minimum_balance_for_rent_exemption(len);

    let mut create_data = Vec::with_capacity(4 + 8 + 8 + 32);
    create_data.extend_from_slice(&0u32.to_le_bytes());
    create_data.extend_from_slice(&lamports.to_le_bytes());
    create_data.extend_from_slice(&(len as u64).to_le_bytes());
    create_data.extend_from_slice(&TOKEN_2022_PROGRAM_ID.to_bytes());
    let create = Instruction::new_with_bytes(
        SYSTEM_PROGRAM_ID,
        &create_data,
        vec![
            AccountMeta::new(authority.pubkey(), true),
            AccountMeta::new(mint, true),
        ],
    );

    let mut ixs = vec![create];
    ixs.extend(init_extensions(&mint, &authority.pubkey()));
    ixs.push(
        instruction::initialize_mint2(
            &TOKEN_2022_PROGRAM_ID,
            &mint,
            &authority.pubkey(),
            freeze_authority,
            6,
        )
        .unwrap(),
    );
    send_signed(svm, &[authority, &mint_kp], &ixs);
    mint
}

/// A transfer-fee config at `bps`, uncapped, with `auth` as both of its
/// authorities. Pass `0` to seed a book before [`activate_transfer_fee`]
/// makes the fee bite.
#[allow(dead_code)]
pub fn transfer_fee_config_ix(mint: &Pubkey, auth: &Pubkey, bps: u16) -> Instruction {
    spl_token_2022_interface::extension::transfer_fee::instruction::initialize_transfer_fee_config(
        &TOKEN_2022_PROGRAM_ID,
        mint,
        Some(auth),
        Some(auth),
        bps,
        u64::MAX,
    )
    .unwrap()
}

/// Raise `mint`'s transfer fee to `bps`, uncapped, and advance two epochs:
/// Token-2022 schedules a new fee for the epoch after next.
#[allow(dead_code)]
pub fn activate_transfer_fee(svm: &mut LiteSVM, authority: &Keypair, mint: &Pubkey, bps: u16) {
    let ix = spl_token_2022_interface::extension::transfer_fee::instruction::set_transfer_fee(
        &TOKEN_2022_PROGRAM_ID,
        mint,
        &authority.pubkey(),
        &[],
        bps,
        u64::MAX,
    )
    .unwrap();
    send_signed(svm, &[authority], &[ix]);
    let mut clock = svm.get_sysvar::<solana_clock::Clock>();
    clock.epoch += 2;
    svm.set_sysvar::<solana_clock::Clock>(&clock);
}

/// Freeze (`freeze == true`) or thaw a token account under its mint's
/// freeze authority — the issuer lever over a pooled treasury.
#[allow(dead_code)]
pub fn set_token_account_frozen(
    svm: &mut LiteSVM,
    freeze_authority: &Keypair,
    token_program: &Pubkey,
    account: &Pubkey,
    mint: &Pubkey,
    freeze: bool,
) {
    use spl_token_2022_interface::instruction::{freeze_account, thaw_account};

    let build = if freeze { freeze_account } else { thaw_account };
    let ix = build(
        token_program,
        account,
        mint,
        &freeze_authority.pubkey(),
        &[],
    )
    .unwrap();
    send_signed(svm, &[freeze_authority], &[ix]);
}

/// Owner of every [`create_token2022_token_account`] account. Read as a
/// mint, the token account's owner field (bytes 32..64) spans the mint's
/// supply, decimals and `is_initialized` (byte 45, the owner's byte 13).
/// A random owner zeroes that byte one run in 256, and Token-2022's
/// unpack then rejects with `UninitializedAccount` before the
/// extension-layout check (`InvalidAccountData`) a token-account-as-mint
/// test asserts on; a fixed nonzero owner makes the rejection the same
/// every run.
const TOKEN_2022_TOKEN_ACCOUNT_OWNER: Pubkey = Pubkey::new_from_array([0xA5; 32]);

/// Create a Token-2022 token account (165 bytes) for the given mint,
/// owned by [`TOKEN_2022_TOKEN_ACCOUNT_OWNER`] and funded by `authority`.
/// Returns the token account address — useful for testing that the
/// program correctly rejects a token account passed as a mint.
#[allow(dead_code)]
pub fn create_token2022_token_account(
    svm: &mut LiteSVM,
    authority: &Keypair,
    mint: &Pubkey,
) -> Pubkey {
    let acct_kp = test_keypair();
    let lamports = svm.minimum_balance_for_rent_exemption(TOKEN_ACCOUNT_LEN);

    let mut create_data = Vec::with_capacity(4 + 8 + 8 + 32);
    create_data.extend_from_slice(&0u32.to_le_bytes());
    create_data.extend_from_slice(&lamports.to_le_bytes());
    create_data.extend_from_slice(&(TOKEN_ACCOUNT_LEN as u64).to_le_bytes());
    create_data.extend_from_slice(&TOKEN_2022_PROGRAM_ID.to_bytes());

    let create = Instruction::new_with_bytes(
        SYSTEM_PROGRAM_ID,
        &create_data,
        vec![
            AccountMeta::new(authority.pubkey(), true),
            AccountMeta::new(acct_kp.pubkey(), true),
        ],
    );

    // InitializeAccount3: [18u8, owner_pubkey(32)]
    let mut init_data = vec![18u8];
    init_data.extend_from_slice(&TOKEN_2022_TOKEN_ACCOUNT_OWNER.to_bytes());

    let init_acct = Instruction::new_with_bytes(
        TOKEN_2022_PROGRAM_ID,
        &init_data,
        vec![
            AccountMeta::new(acct_kp.pubkey(), false),
            AccountMeta::new_readonly(*mint, false),
        ],
    );

    send_signed(svm, &[authority, &acct_kp], &[create, init_acct]);
    acct_kp.pubkey()
}

/// A token account on `mint` whose token owner is `owner`, at a fresh
/// keypair address — so **not** `owner`'s associated token account.
/// Classic-SPL sized (no extensions), paid for by `payer`.
#[allow(dead_code)]
pub fn create_token_account(
    svm: &mut LiteSVM,
    payer: &Keypair,
    mint: &Pubkey,
    owner: &Pubkey,
    token_program: &Pubkey,
) -> Pubkey {
    let acct_kp = test_keypair();
    let lamports = svm.minimum_balance_for_rent_exemption(TOKEN_ACCOUNT_LEN);
    let mut create_data = Vec::with_capacity(4 + 8 + 8 + 32);
    create_data.extend_from_slice(&0u32.to_le_bytes());
    create_data.extend_from_slice(&lamports.to_le_bytes());
    create_data.extend_from_slice(&(TOKEN_ACCOUNT_LEN as u64).to_le_bytes());
    create_data.extend_from_slice(&token_program.to_bytes());
    let create = Instruction::new_with_bytes(
        SYSTEM_PROGRAM_ID,
        &create_data,
        vec![
            AccountMeta::new(payer.pubkey(), true),
            AccountMeta::new(acct_kp.pubkey(), true),
        ],
    );
    // InitializeAccount3: [18u8, owner_pubkey(32)]
    let mut init_data = vec![18u8];
    init_data.extend_from_slice(&owner.to_bytes());
    let init_acct = Instruction::new_with_bytes(
        *token_program,
        &init_data,
        vec![
            AccountMeta::new(acct_kp.pubkey(), false),
            AccountMeta::new_readonly(*mint, false),
        ],
    );
    send_signed(svm, &[payer, &acct_kp], &[create, init_acct]);
    acct_kp.pubkey()
}

pub fn send_signed(svm: &mut LiteSVM, signers: &[&Keypair], instructions: &[Instruction]) {
    let blockhash = svm.latest_blockhash();
    let msg = Message::new_with_blockhash(instructions, Some(&signers[0].pubkey()), &blockhash);
    let txn = VersionedTransaction::try_new(VersionedMessage::Legacy(msg), signers).unwrap();
    svm.send_transaction(txn)
        .map_err(|e| format!("setup txn failed: {:?}\nlogs: {:?}", e.err, e.meta.logs))
        .unwrap();
}

// ── Mock USDC + ATA helpers used by the `create_market` tests ─────

/// Mock-USDC mint decimals — matches real USDC.
#[allow(dead_code)]
pub const MOCK_USDC_DECIMALS: u8 = 6;

/// $1,000 in mock-USDC atoms (6 decimals): the create-market fee used by
/// the create-market test fixtures.
#[allow(dead_code)]
pub const CREATE_MARKET_FEE_ATOMS: u64 = 1_000 * 1_000_000;

/// Create a USDC-shaped SPL Token mint with [`MOCK_USDC_DECIMALS`].
///
/// Returns the mint address; `authority` becomes the mint authority,
/// which lets tests mint mock-USDC to a payer before charging the
/// create-market fee.
#[allow(dead_code)]
pub fn create_mock_usdc_mint(svm: &mut LiteSVM, authority: &Keypair) -> Pubkey {
    // Real USDC is 6 decimals under the classic SPL Token program; the
    // existing helper already builds that exact shape, so reuse it
    // rather than duplicating the InitializeMint2 plumbing.
    create_spl_mint(svm, authority)
}

/// Mint `amount` atoms of `mint` to `destination_ata` under the SPL
/// Token program. `mint_authority` must be a signer with mint authority
/// on `mint`.
#[allow(dead_code)]
pub fn mint_to(
    svm: &mut LiteSVM,
    mint_authority: &Keypair,
    mint: &Pubkey,
    destination_ata: &Pubkey,
    amount: u64,
) {
    mint_to_under(
        svm,
        mint_authority,
        mint,
        destination_ata,
        amount,
        &SPL_TOKEN_PROGRAM_ID,
    );
}

/// [`mint_to`] against an explicit `token_program`. Token-2022 keeps SPL
/// Token's `MintTo` layout byte-for-byte, so only the program id varies —
/// which is what makes one body serve both and keeps the two paths from
/// drifting apart.
#[allow(dead_code)]
pub fn mint_to_under(
    svm: &mut LiteSVM,
    mint_authority: &Keypair,
    mint: &Pubkey,
    destination_ata: &Pubkey,
    amount: u64,
    token_program: &Pubkey,
) {
    // `MintTo` ix (discriminator 7): [7u8, amount(8 bytes LE)].
    let mut data = vec![7u8];
    data.extend_from_slice(&amount.to_le_bytes());
    let ix = Instruction::new_with_bytes(
        *token_program,
        &data,
        vec![
            AccountMeta::new(*mint, false),
            AccountMeta::new(*destination_ata, false),
            AccountMeta::new_readonly(mint_authority.pubkey(), true),
        ],
    );
    send_signed(svm, &[mint_authority], &[ix]);
}

/// Create the ATA for `(wallet, mint, token_program)` via the ATA
/// program, funded by `payer`. Returns the ATA address. Works for both
/// SPL Token and Token-2022 (the ATA program selects on the supplied
/// program id).
#[allow(dead_code)]
pub fn create_associated_token_account(
    svm: &mut LiteSVM,
    payer: &Keypair,
    wallet: &Pubkey,
    mint: &Pubkey,
    token_program: &Pubkey,
) -> Pubkey {
    let ata = associated_token_address(wallet, mint, token_program);
    // ATA `Create` (discriminator 0) takes no extra data; account list
    // matches the ATA program's documented order.
    let ix = Instruction::new_with_bytes(
        ATA_PROGRAM_ID,
        &[0u8],
        vec![
            AccountMeta::new(payer.pubkey(), true),
            AccountMeta::new(ata, false),
            AccountMeta::new_readonly(*wallet, false),
            AccountMeta::new_readonly(*mint, false),
            AccountMeta::new_readonly(SYSTEM_PROGRAM_ID, false),
            AccountMeta::new_readonly(*token_program, false),
        ],
    );
    send_signed(svm, &[payer], &[ix]);
    ata
}
