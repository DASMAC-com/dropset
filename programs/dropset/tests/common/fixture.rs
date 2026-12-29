//! Shared market-bootstrap fixture and per-instruction ix-builders.
//!
//! Every integration test that needs a live market repeated the same
//! `init → create_market → create_vault → set_reference_price →
//! set_liquidity_profile → seed` plumbing (150-300 lines apiece). This
//! module collapses that to a handful of calls on a [`Fixture`] that
//! owns the `LiteSVM` and every derived handle, plus thin ix-builders
//! so a test reads as intent ("deposit, then withdraw half") rather
//! than `AccountMeta` lists.
//!
//! The `poke_*` helpers rewrite a single field directly on the account
//! and reinstall it, reaching states no honest instruction can produce
//! — a cyclic `next` pointer, a `u64::MAX` nonce, an HWM lagging NAV.
//! Fields that have a real admin lever are driven through it instead, so
//! their pokes are gone: `min_leader_share` →
//! [`Fixture::set_min_leader_share`], `taker_fee_ppm` →
//! [`Fixture::set_taker_fee`], `frozen` → [`Fixture::freeze_vault`]. The
//! remaining pokes exist only for the out-of-band states no instruction
//! can reach.

#![allow(dead_code)]

use super::{
    associated_token_address, create_associated_token_account, create_mock_usdc_mint,
    create_spl_mint, create_spl_mint_at, deploy_with_authority, deploy_with_authority_from,
    mint_to, mint_to_under, send_ixn, send_ixn_meta, send_ixn_signed_meta, test_keypair,
    ATA_PROGRAM_ID, CREATE_MARKET_FEE_ATOMS, PROGRAM_ID, REF_PROGRAM_SO_PATH,
    SIGNER_FUNDING_LAMPORTS, SPL_TOKEN_PROGRAM_ID,
};
use anchor_lang::{bytemuck, programs::System, Id, InstructionData};
use anchor_v2_testing::{Keypair, Signer};
use dropset::{
    instruction::{
        CloseMarket as CloseMarketIx, CloseMarketTreasury as CloseMarketTreasuryIx,
        CloseRegistry as CloseRegistryIx, CloseRegistryFeeVault as CloseRegistryFeeVaultIx,
        CloseVault as CloseVaultIx, CreateMarket as CreateMarketIx, CreateVault as CreateVaultIx,
        Deposit as DepositIx, DepositLeader as DepositLeaderIx,
        ForceWithdrawDepositor as ForceWithdrawDepositorIx,
        ForceWithdrawLeader as ForceWithdrawLeaderIx, FreezeVault as FreezeVaultIx, Init as InitIx,
        OverrideVaultName as OverrideVaultNameIx,
        SetAllowOutsideDepositors as SetAllowOutsideDepositorsIx,
        SetDefaultFeeConfig as SetDefaultFeeConfigIx, SetLeader as SetLeaderIx,
        SetLiquidityProfile as SetLiquidityProfileIx, SetMarketFeeConfig as SetMarketFeeConfigIx,
        SetMaxPlatformFee as SetMaxPlatformFeeIx, SetMaxVaultsPerMarket as SetMaxVaultsPerMarketIx,
        SetMinLeaderShare as SetMinLeaderShareIx,
        SetOutsideDepositsApproved as SetOutsideDepositsApprovedIx,
        SetPerfFeeRate as SetPerfFeeRateIx, SetQuoteAuthority as SetQuoteAuthorityIx,
        SetReferencePrice as SetReferencePriceIx, SetRegistryDefaults as SetRegistryDefaultsIx,
        SetTakerFee as SetTakerFeeIx, SetVaultName as SetVaultNameIx, Swap as SwapIx,
        SwapExactIn as SwapExactInIx, SweepResidual as SweepResidualIx, Withdraw as WithdrawIx,
        WithdrawLeader as WithdrawLeaderIx,
    },
    Level, LiquidityProfile, MarketHeader, Price, RegistryHeader, Vault, VaultDepositorHeader,
};
use litesvm::types::TransactionMetadata;
use litesvm::LiteSVM;
use solana_instruction::{AccountMeta, Instruction};
// The *sysvar-serializable* `Clock`, which is what litesvm's `get_sysvar`
// / `set_sysvar` are bounded on — distinct from
// `anchor_lang::prelude::Clock`, the account-wrapper type the program's
// own `Sysvar<Clock>` field uses.
use dropset_sdk::clock::{SlotSpan, SlotTime, WallTime};
use solana_clock::Clock;
use solana_loader_v3_interface::get_program_data_address;
use solana_pubkey::Pubkey;

pub const SYSVAR_CLOCK_ID: Pubkey =
    Pubkey::from_str_const("SysvarC1ock11111111111111111111111111111111");

/// On-wire size of a serialized [`LiquidityProfile`] (alignment-1 Pod).
///
/// Derived from the type rather than written as `2 * N_LEVELS * <width>`,
/// so widening a `Level` field moves it in step instead of failing as a
/// mismatched array length at every call site.
pub const PROFILE_BYTES: usize = core::mem::size_of::<LiquidityProfile>();

/// The canonical 1.0850 reference price every seeded fixture anchors at,
/// as the raw `u32` bits `set_reference_price` takes.
pub fn ref_price() -> u32 {
    Price::encode(10_850_000, 0).unwrap().as_u32()
}

// ── PDA derivations ──────────────────────────────────────────────────

pub fn registry_pda() -> Pubkey {
    Pubkey::find_program_address(&[b"registry"], &PROGRAM_ID).0
}
pub fn market_pda(base: &Pubkey, quote: &Pubkey) -> Pubkey {
    market_pda_and_bump(base, quote).0
}
pub fn market_pda_and_bump(base: &Pubkey, quote: &Pubkey) -> (Pubkey, u8) {
    Pubkey::find_program_address(&[base.as_ref(), quote.as_ref()], &PROGRAM_ID)
}
/// Whether `wallet`'s SPL-token ATA for `mint` sits on the first bump, so
/// the canonical search for it rejects nothing.
fn first_bump_ata(wallet: &Pubkey, mint: &Pubkey) -> bool {
    let seeds = [
        wallet.as_ref(),
        SPL_TOKEN_PROGRAM_ID.as_ref(),
        mint.as_ref(),
    ];
    Pubkey::find_program_address(&seeds, &ATA_PROGRAM_ID).1 == u8::MAX
}
pub fn event_authority() -> Pubkey {
    Pubkey::find_program_address(&[b"__event_authority"], &PROGRAM_ID).0
}
pub fn vault_depositor_pda(market: &Pubkey, vault_idx: u32, owner: &Pubkey) -> (Pubkey, u8) {
    Pubkey::find_program_address(
        &[
            b"vault_depositor",
            market.as_ref(),
            &vault_idx.to_le_bytes(),
            owner.as_ref(),
        ],
        &PROGRAM_ID,
    )
}

// ── Raw account readers ──────────────────────────────────────────────
//
// Free functions over a bare `LiteSVM`, for tests that must run before a
// `Fixture`'s market exists (`create_market.rs`). The `Fixture` methods
// of the same shape delegate here.

/// SPL token account `amount` (bytes 64..72, little-endian).
pub fn read_token_balance(svm: &LiteSVM, ata: &Pubkey) -> u64 {
    let acct = svm.get_account(ata).expect("token account exists");
    u64::from_le_bytes(acct.data[64..72].try_into().unwrap())
}

/// SPL token account `owner` (bytes 32..64).
pub fn read_token_account_owner(svm: &LiteSVM, ata: &Pubkey) -> Pubkey {
    let acct = svm.get_account(ata).expect("token account exists");
    Pubkey::new_from_array(acct.data[32..64].try_into().unwrap())
}

/// The [`MarketHeader`] after the market account's 8-byte discriminator.
pub fn read_market_header(svm: &LiteSVM, market: &Pubkey) -> MarketHeader {
    let acct = svm.get_account(market).expect("market");
    bytemuck::pod_read_unaligned::<MarketHeader>(
        &acct.data[8..8 + core::mem::size_of::<MarketHeader>()],
    )
}

// ── Account-data layout helpers ──────────────────────────────────────

/// Byte offset of the first [`Vault`] sector inside a market account
/// (`8-byte disc + MarketHeader + 4-byte slab len`, then aligned to
/// `Vault`'s alignment — 1 for our alignment-1 layout).
fn vault_items_start() -> usize {
    let after_len = 8 + core::mem::size_of::<MarketHeader>() + 4;
    let align = core::mem::align_of::<Vault>();
    (after_len + align - 1) & !(align - 1)
}

/// Byte offset of sector `sector_idx` within the market account's data.
/// `pub` so the Rust↔ASM parity tests can bound which bytes a write is
/// allowed to touch.
pub fn vault_byte_offset(sector_idx: u32) -> usize {
    vault_items_start() + sector_idx as usize * core::mem::size_of::<Vault>()
}

/// Build a one-bid/one-ask profile: symmetric `offset_ppm` spread,
/// `size_bps` of each leg, and `expiry_secs` of wall life. The default
/// ladder seeded vaults quote with.
///
/// Left **slot-unbounded**, so the level's life is governed purely by the
/// wall bound — the shape most matcher tests want. Tests exercising the
/// slot conjunct use [`dual_profile`].
pub fn simple_profile(offset_ppm: u32, size_bps: u16, expiry_secs: u32) -> [u8; PROFILE_BYTES] {
    dual_profile(offset_ppm, size_bps, expiry_secs, SlotSpan::UNBOUNDED.get())
}

/// [`simple_profile`] with both expiry domains set explicitly — for the
/// dual-gate scenarios (one bound live while the other has passed).
pub fn dual_profile(
    offset_ppm: u32,
    size_bps: u16,
    expiry_secs: u32,
    expiry_slots: u32,
) -> [u8; PROFILE_BYTES] {
    let mut profile: LiquidityProfile = bytemuck::Zeroable::zeroed();
    for side in [&mut profile.bids, &mut profile.asks] {
        side[0].price_offset_ppm = offset_ppm.into();
        side[0].size_bps = size_bps.into();
        side[0].expiry_offset_secs = expiry_secs.into();
        side[0].expiry_offset_slots = expiry_slots.into();
    }
    let mut bytes = [0u8; PROFILE_BYTES];
    bytes.copy_from_slice(bytemuck::bytes_of(&profile));
    bytes
}

/// Build a multi-level profile from explicit per-level
/// `(offset_ppm, size_bps, expiry_secs)` tuples — asks and bids fill from
/// level 0, unused slots stay zeroed. The ladder generalization of
/// [`simple_profile`], for matcher scenarios that need more than one live
/// level a side. Slot-unbounded, as [`simple_profile`] is — a scenario that
/// needs a finite slot bound wants [`dual_expiry_profile`].
pub fn ladder_profile(asks: &[(u32, u16, u32)], bids: &[(u32, u16, u32)]) -> [u8; PROFILE_BYTES] {
    let open = SlotSpan::UNBOUNDED.get();
    let widen = |levels: &[(u32, u16, u32)]| -> Vec<(u32, u16, u32, u32)> {
        levels
            .iter()
            .map(|&(offset_ppm, size_bps, expiry_secs)| (offset_ppm, size_bps, expiry_secs, open))
            .collect()
    };
    dual_expiry_profile(&widen(asks), &widen(bids))
}

/// [`ladder_profile`] with every listed level quoting `spread_ppm` as its
/// flip spread, so a fill rests its proceeds on the opposite side.
pub fn flip_profile(
    asks: &[(u32, u16, u32)],
    bids: &[(u32, u16, u32)],
    spread_ppm: u32,
) -> [u8; PROFILE_BYTES] {
    let mut profile: LiquidityProfile = bytemuck::pod_read_unaligned(&ladder_profile(asks, bids));
    for level in profile.asks.iter_mut().take(asks.len()) {
        level.flip_spread_ppm = spread_ppm.into();
    }
    for level in profile.bids.iter_mut().take(bids.len()) {
        level.flip_spread_ppm = spread_ppm.into();
    }
    let mut bytes = [0u8; PROFILE_BYTES];
    bytes.copy_from_slice(bytemuck::bytes_of(&profile));
    bytes
}

/// Build a multi-level profile from explicit per-level
/// `(offset_ppm, size_bps, expiry_secs, expiry_slots)` tuples — the
/// dual-domain generalization of [`ladder_profile`], whose slot bound is
/// pinned open.
///
/// Expiry is the min of two independent bounds, so a scenario that means to
/// age a level out in the *slot* domain — or to pin the two domains against
/// each other — cannot be written with a slot-unbounded builder at all.
/// Pair it with [`Fixture::warp_slots`] / [`Fixture::warp_unix`], which move
/// one clock without touching the other, so the test can say which conjunct
/// did the killing.
pub fn dual_expiry_profile(
    asks: &[(u32, u16, u32, u32)],
    bids: &[(u32, u16, u32, u32)],
) -> [u8; PROFILE_BYTES] {
    let mut profile: LiquidityProfile = bytemuck::Zeroable::zeroed();
    for (i, &(offset_ppm, size_bps, expiry_secs, expiry_slots)) in asks.iter().enumerate() {
        profile.asks[i].price_offset_ppm = offset_ppm.into();
        profile.asks[i].size_bps = size_bps.into();
        profile.asks[i].expiry_offset_secs = expiry_secs.into();
        profile.asks[i].expiry_offset_slots = expiry_slots.into();
    }
    for (i, &(offset_ppm, size_bps, expiry_secs, expiry_slots)) in bids.iter().enumerate() {
        profile.bids[i].price_offset_ppm = offset_ppm.into();
        profile.bids[i].size_bps = size_bps.into();
        profile.bids[i].expiry_offset_secs = expiry_secs.into();
        profile.bids[i].expiry_offset_slots = expiry_slots.into();
    }
    let mut bytes = [0u8; PROFILE_BYTES];
    bytes.copy_from_slice(bytemuck::bytes_of(&profile));
    bytes
}

// ── Init ix-builder ──────────────────────────────────────────────────

/// Build an `Init` instruction with every account and argument explicit
/// — the single source of the `Init` account-meta order, so a layout
/// change is a one-line edit here rather than across every test that
/// inits a registry. Negative tests drive a malformed `program_data` or
/// `token_program` through these params — directly, or via
/// [`canonical_init_ixn`], which fills the canonical happy-path
/// `program_data` and is what every successful `init` uses.
pub fn init_ixn(
    payer: Pubkey,
    genesis_admin: Pubkey,
    fee_mint: Pubkey,
    fee_atoms: u64,
    program_data: Pubkey,
    token_program: Pubkey,
) -> Instruction {
    let registry = registry_pda();
    let fee_vault = associated_token_address(&registry, &fee_mint, &token_program);
    Instruction::new_with_bytes(
        PROGRAM_ID,
        &InitIx {
            genesis_admin,
            fee_atoms,
        }
        .data(),
        vec![
            AccountMeta::new(payer, true),
            AccountMeta::new(registry, false),
            AccountMeta::new_readonly(program_data, false),
            AccountMeta::new_readonly(fee_mint, false),
            AccountMeta::new(fee_vault, false),
            AccountMeta::new_readonly(token_program, false),
            AccountMeta::new_readonly(ATA_PROGRAM_ID, false),
            AccountMeta::new_readonly(System::id(), false),
        ],
    )
}

/// [`init_ixn`] with the canonical program-data PDA filled in — the
/// happy-path builder every successful `init` (and
/// [`Fixture::bootstrap`]) uses.
pub fn canonical_init_ixn(
    payer: Pubkey,
    genesis_admin: Pubkey,
    fee_mint: Pubkey,
    fee_atoms: u64,
    token_program: Pubkey,
) -> Instruction {
    init_ixn(
        payer,
        genesis_admin,
        fee_mint,
        fee_atoms,
        get_program_data_address(&PROGRAM_ID),
        token_program,
    )
}

// ── Fixture ──────────────────────────────────────────────────────────

/// A live market on a `LiteSVM`. `authority` is the genesis admin, the
/// default vault leader, and the default quote authority — most tests
/// only need this one key. Spin up extra signers with
/// [`Fixture::funded_keypair`] / [`Fixture::funded_depositor`].
pub struct Fixture {
    pub svm: LiteSVM,
    pub authority: Keypair,
    pub registry: Pubkey,
    pub fee_mint: Pubkey,
    pub registry_fee_treasury: Pubkey,
    /// Stand-in `payer_fee_source` for the admin register paths (the
    /// fee transfer is skipped for admins, so it is never read).
    pub dummy: Keypair,
    pub base_mint: Pubkey,
    pub quote_mint: Pubkey,
    /// Token program owning each leg's mint — SPL Token unless the fixture
    /// came from [`Fixture::bootstrap_with_quote`] or
    /// [`Fixture::bootstrap_with_base`]. Every leg ATA,
    /// treasury and instruction meta the fixture builds derives from it.
    pub base_token_program: Pubkey,
    pub quote_token_program: Pubkey,
    pub market: Pubkey,
    pub base_treasury: Pubkey,
    pub quote_treasury: Pubkey,
}

impl Fixture {
    /// `init` the registry and `create_market` a fresh
    /// base/quote pair. No vault yet — call [`Self::create_vault`].
    pub fn bootstrap() -> Self {
        let authority = test_keypair();
        let svm = deploy_with_authority(&authority);
        Self::bootstrap_on(svm, authority)
    }

    /// Like [`Self::bootstrap`] but on the reference (feature-off) build —
    /// the parity oracle (`make program-parity`, `dropset_ref.so`). The
    /// default `bootstrap` now deploys the asm build, so the parity tests
    /// compare the two.
    pub fn bootstrap_ref() -> Self {
        Self::bootstrap_from(REF_PROGRAM_SO_PATH)
    }

    /// Like [`Self::bootstrap`] but on the build at `so_path`.
    pub fn bootstrap_from(so_path: &str) -> Self {
        let authority = test_keypair();
        let svm = deploy_with_authority_from(&authority, so_path);
        Self::bootstrap_on(svm, authority)
    }

    /// Like [`Self::bootstrap`] but with a caller-built quote leg: `make_quote`
    /// creates the quote mint (mint authority `authority`) under
    /// `quote_token_program` — e.g. a Token-2022 mint carrying extensions.
    /// The base leg stays a plain SPL mint.
    pub fn bootstrap_with_quote(
        quote_token_program: Pubkey,
        make_quote: impl FnOnce(&mut LiteSVM, &Keypair) -> Pubkey,
    ) -> Self {
        let authority = test_keypair();
        let mut svm = deploy_with_authority(&authority);
        let base_mint = create_spl_mint(&mut svm, &authority);
        let quote_mint = make_quote(&mut svm, &authority);
        Self::bootstrap_with_legs(
            svm,
            authority,
            (base_mint, SPL_TOKEN_PROGRAM_ID),
            (quote_mint, quote_token_program),
        )
    }

    /// The base-leg mirror of [`Self::bootstrap_with_quote`]: `make_base`
    /// builds the base mint under `base_token_program`; the quote leg stays
    /// a plain SPL mint.
    pub fn bootstrap_with_base(
        base_token_program: Pubkey,
        make_base: impl FnOnce(&mut LiteSVM, &Keypair) -> Pubkey,
    ) -> Self {
        let authority = test_keypair();
        let mut svm = deploy_with_authority(&authority);
        let base_mint = make_base(&mut svm, &authority);
        let quote_mint = create_spl_mint(&mut svm, &authority);
        Self::bootstrap_with_legs(
            svm,
            authority,
            (base_mint, base_token_program),
            (quote_mint, SPL_TOKEN_PROGRAM_ID),
        )
    }

    /// Like [`Self::bootstrap`] but with both mints ground until each
    /// market treasury lands on its first ATA bump. A `swap` re-derives
    /// both treasuries (and the taker's two ATAs) by canonical search, and
    /// every rejected bump costs 1,500 CU. Fixture keys are fixed per test
    /// ([`super::test_keypair`]), so any reading is the same on every run;
    /// a test that pins a take against a ceiling bootstraps here and takes
    /// with a [`Self::first_bump_depositor`] as well, so its reading is the
    /// least those searches can cost rather than whatever its keys draw.
    pub fn bootstrap_first_bump() -> Self {
        let authority = test_keypair();
        let mut svm = deploy_with_authority(&authority);
        let (base, quote) = loop {
            let (base, quote) = (test_keypair(), test_keypair());
            let market = market_pda(&base.pubkey(), &quote.pubkey());
            if first_bump_ata(&market, &base.pubkey()) && first_bump_ata(&market, &quote.pubkey()) {
                break (base, quote);
            }
        };
        let base_mint = create_spl_mint_at(&mut svm, &authority, &base);
        let quote_mint = create_spl_mint_at(&mut svm, &authority, &quote);
        Self::bootstrap_with_legs(
            svm,
            authority,
            (base_mint, SPL_TOKEN_PROGRAM_ID),
            (quote_mint, SPL_TOKEN_PROGRAM_ID),
        )
    }

    fn bootstrap_on(mut svm: LiteSVM, authority: Keypair) -> Self {
        let base_mint = create_spl_mint(&mut svm, &authority);
        let quote_mint = create_spl_mint(&mut svm, &authority);
        Self::bootstrap_with_legs(
            svm,
            authority,
            (base_mint, SPL_TOKEN_PROGRAM_ID),
            (quote_mint, SPL_TOKEN_PROGRAM_ID),
        )
    }

    /// Bootstrap a market on caller-built legs, each a `(mint, token
    /// program)` pair: the general form of [`Self::bootstrap_with_quote`]
    /// and [`Self::bootstrap_with_base`], e.g. both legs on Token-2022.
    pub fn bootstrap_with_legs(
        mut svm: LiteSVM,
        authority: Keypair,
        (base_mint, base_token_program): (Pubkey, Pubkey),
        (quote_mint, quote_token_program): (Pubkey, Pubkey),
    ) -> Self {
        let fee_mint = create_mock_usdc_mint(&mut svm, &authority);
        let registry = registry_pda();
        let market = market_pda(&base_mint, &quote_mint);
        let dummy = test_keypair();
        svm.airdrop(&dummy.pubkey(), SIGNER_FUNDING_LAMPORTS)
            .unwrap();

        // Every address here is a pure function of its seeds, so they are
        // known before the accounts exist — which is what lets
        // `init_and_create_market` be re-run later against the same
        // addresses.
        let mut f = Fixture {
            svm,
            authority,
            registry,
            fee_mint,
            registry_fee_treasury: associated_token_address(
                &registry,
                &fee_mint,
                &SPL_TOKEN_PROGRAM_ID,
            ),
            dummy,
            base_mint,
            quote_mint,
            base_token_program,
            quote_token_program,
            market,
            base_treasury: associated_token_address(&market, &base_mint, &base_token_program),
            quote_treasury: associated_token_address(&market, &quote_mint, &quote_token_program),
        };
        f.init_and_create_market();
        f
    }

    /// Send `init` then `create_market` for this fixture's already-created
    /// mints, bringing the registry, its fee vault, the market and both
    /// treasuries into existence at their canonical addresses.
    ///
    /// Split out of [`Self::bootstrap_on`] so the teardown suite can run it
    /// a **second** time on the same deployed program after a full
    /// teardown — the redeploy-at-the-same-program-id rehearsal. Since
    /// every address is derived from seeds the program already knows, the
    /// rebuilt accounts land exactly where the closed ones were.
    ///
    /// The blockhash bump makes the re-run's transactions distinct from the
    /// first run's, which are otherwise byte-identical (same signer, same
    /// mints, same arguments) and would be rejected as `AlreadyProcessed`
    /// before the program ran.
    pub fn init_and_create_market(&mut self) {
        self.svm.expire_blockhash();
        let authority = self.authority.insecure_clone();

        let init_ix = canonical_init_ixn(
            authority.pubkey(),
            authority.pubkey(),
            self.fee_mint,
            CREATE_MARKET_FEE_ATOMS,
            SPL_TOKEN_PROGRAM_ID,
        );
        send_ixn(&mut self.svm, &authority, init_ix).expect("init");
        self.send_create_market().expect("create_market");
    }

    /// Send just `create_market` for this fixture's mints, returning the
    /// program's rejection instead of panicking on it. Split out of
    /// [`Self::init_and_create_market`], which expects success, so a test
    /// whose subject *is* a `create_market` rejection can assert on the
    /// error rather than unwinding on it.
    pub fn send_create_market(&mut self) -> Result<(), String> {
        let authority = self.authority.insecure_clone();
        let ix = Instruction::new_with_bytes(
            PROGRAM_ID,
            &CreateMarketIx {}.data(),
            vec![
                AccountMeta::new(authority.pubkey(), true),
                AccountMeta::new(self.registry, false),
                AccountMeta::new_readonly(self.base_mint, false),
                AccountMeta::new_readonly(self.quote_mint, false),
                AccountMeta::new_readonly(self.base_token_program, false),
                AccountMeta::new_readonly(self.quote_token_program, false),
                AccountMeta::new(self.market, false),
                AccountMeta::new(self.base_treasury, false),
                AccountMeta::new(self.quote_treasury, false),
                AccountMeta::new_readonly(self.fee_mint, false),
                AccountMeta::new_readonly(SPL_TOKEN_PROGRAM_ID, false),
                AccountMeta::new(self.dummy.pubkey(), false),
                AccountMeta::new(self.registry_fee_treasury, false),
                AccountMeta::new_readonly(System::id(), false),
                AccountMeta::new_readonly(ATA_PROGRAM_ID, false),
            ],
        );
        send_ixn(&mut self.svm, &authority, ix)
    }

    /// The `owner` field of an SPL token account (bytes 32..64) — for
    /// asserting a re-created treasury ATA is still owned by the PDA it
    /// belongs to, not merely present at the right address.
    pub fn token_account_owner(&self, ata: &Pubkey) -> Pubkey {
        read_token_account_owner(&self.svm, ata)
    }

    /// Bootstrap + one admin vault (sector 0) with `authority` as both
    /// leader and quote authority. No reference price, profile or seed
    /// yet; both outside-deposit flags start `false`.
    pub fn with_vault() -> Self {
        let mut f = Self::bootstrap();
        f.create_vault(0, f.authority.pubkey(), false, Pubkey::default())
            .expect("create_vault");
        f
    }

    /// [`Self::seeded`] with both outside-deposit flags enabled on sector
    /// 0, so a test can open a depositor position on it.
    pub fn seeded_open(base: u64, quote: u64) -> Self {
        let mut f = Self::seeded(base, quote);
        let authority = f.authority.insecure_clone();
        f.set_outside_deposits_approved(&authority, 0, true)
            .unwrap();
        f.set_allow_outside_depositors(&authority, 0, true).unwrap();
        f
    }

    /// Bootstrap + open one admin vault (sector 0) + set a 1.0850
    /// reference price + a full-inventory ±5_000 ppm ladder + seed it
    /// with `(base, quote)` via `deposit_leader`. The state every swap
    /// / withdraw test starts from. `quote_authority` and `leader` are
    /// both `authority`.
    pub fn seeded(base: u64, quote: u64) -> Self {
        Self::seeded_with(base, quote, simple_profile(5_000, 10_000, u32::MAX))
    }

    /// Like [`Self::seeded`] but with a caller-supplied liquidity profile —
    /// for matcher scenarios that need a multi-level ladder (see
    /// [`ladder_profile`]). Same 1.0850 reference anchor and `quote_slot` 0;
    /// seeds `(base, quote)` via `deposit_leader`.
    pub fn seeded_with(base: u64, quote: u64, profile: [u8; PROFILE_BYTES]) -> Self {
        let mut f = Self::bootstrap();
        f.seed_vault(base, quote, profile)
            .expect("seed deposit_leader");
        f
    }

    /// The vault half of [`Self::seeded_with`], on an already-bootstrapped
    /// fixture (e.g. one from [`Self::bootstrap_with_quote`]): open admin
    /// vault 0, anchor it at 1.0850, set `profile`, then seed `(base,
    /// quote)` via `deposit_leader`. Returns the seed's result so a test
    /// whose subject is the seed itself can assert on a rejection.
    pub fn seed_vault(
        &mut self,
        base: u64,
        quote: u64,
        profile: [u8; PROFILE_BYTES],
    ) -> Result<(), String> {
        let auth = self.authority.insecure_clone();
        self.create_vault(0, auth.pubkey(), false, Pubkey::default())
            .expect("create_vault");
        self.set_reference_price(&auth, 0, ref_price(), 0)
            .expect("set_reference_price");
        self.set_liquidity_profile(&auth, 0, profile)
            .expect("set_liquidity_profile");
        self.deposit_leader(0, base, quote, base, quote)
    }

    /// Bootstrap → open one outside-deposit-enabled vault (sector 0) led
    /// by a **distinct** keypair (not the admin) → seed it → satisfy the
    /// two-key gate → take one outside deposit from a fresh `alice`.
    /// Returns `(leader, alice)`.
    ///
    /// The shape the teardown depositor paths need: a live
    /// `VaultDepositor` PDA (so `force_withdraw_depositor`'s accounts
    /// resolve) plus a leader that never aliases the admin, the real
    /// shape of a teardown. Mirrors the build-up in `teardown.rs`'s
    /// headline test.
    pub fn with_outside_depositor(&mut self) -> (Keypair, Keypair) {
        let admin = self.authority.insecure_clone();
        let leader = self.funded_keypair(10 * SIGNER_FUNDING_LAMPORTS);
        self.create_vault(0, leader.pubkey(), true, leader.pubkey())
            .expect("admin opens leader's vault");
        self.set_reference_price(&leader, 0, ref_price(), 0)
            .expect("leader sets reference price");
        self.set_liquidity_profile(&leader, 0, simple_profile(5_000, 10_000, u32::MAX))
            .expect("leader sets ladder");
        self.deposit_leader_as(&leader, 0, 1_000_000, 1_085_000, 1_000_000, 1_085_000)
            .expect("leader seeds the vault");
        self.set_outside_deposits_approved(&admin, 0, true)
            .expect("admin approves");
        let alice = self.outside_deposit();
        (leader, alice)
    }

    /// Fund a fresh depositor with 200_000 base / 200_000 quote and take
    /// the canonical 50_000-base outside deposit into sector 0 from it.
    /// The vault must already accept outside deposits.
    pub fn outside_deposit(&mut self) -> Keypair {
        let alice = self.funded_depositor(200_000, 200_000);
        self.deposit(&alice, 0, 50_000, 0, 200_000, 200_000)
            .expect("outside deposit");
        alice
    }

    /// Bootstrap → two admin vaults (sectors 0 then 1), each seeded with
    /// 1_000_000 base / 1_085_000 quote and a full-inventory ±0.5%
    /// ladder, anchored at `ref0_bits` / `ref1_bits`. Sector 0 is set up
    /// first, so its `reference_price.stamp` nonce is strictly older than
    /// sector 1's — the price-time tiebreaker when prices are equal.
    pub fn seeded_two_vaults(ref0_bits: u32, ref1_bits: u32) -> Self {
        let mut f = Self::bootstrap();
        let auth = f.authority.insecure_clone();

        // Sector 0.
        f.create_vault(0, f.authority.pubkey(), false, Pubkey::default())
            .expect("register vault 0");
        f.set_reference_price(&auth, 0, ref0_bits, 0)
            .expect("ref 0");
        f.set_liquidity_profile(&auth, 0, simple_profile(5_000, 10_000, u32::MAX))
            .expect("profile 0");
        f.deposit_leader(0, 1_000_000, 1_085_000, 1_000_000, 1_085_000)
            .expect("seed 0");

        // Advance the blockhash so sector 1's seed mint (same amount, same
        // ATA as sector 0's) isn't a byte-identical, already-processed txn.
        f.svm.expire_blockhash();

        // Sector 1. A leader leads at most one live vault per market, so
        // the admin seats a second leader via the override; `authority`
        // stays its quote authority, so the price / profile stamps mirror
        // sector 0's. The blockhash bump above keeps those mirrored
        // transactions from colliding as already-processed duplicates.
        let leader1 = f.funded_keypair(10 * SIGNER_FUNDING_LAMPORTS);
        f.create_vault(1, f.authority.pubkey(), false, leader1.pubkey())
            .expect("register vault 1");
        f.set_reference_price(&auth, 1, ref1_bits, 0)
            .expect("ref 1");
        f.set_liquidity_profile(&auth, 1, simple_profile(5_000, 10_000, u32::MAX))
            .expect("profile 1");
        f.deposit_leader_as(&leader1, 1, 1_000_000, 1_085_000, 1_000_000, 1_085_000)
            .expect("seed 1");
        f
    }

    /// Bootstrap → one admin vault (sector 0) seeded with 1_000_000 base
    /// / 1_085_000 quote at the 1.0850 reference, quoting two 5_000-bps
    /// ask levels. The two levels each materialize to 500_000 base, so a
    /// Buy large enough to cross both fills exactly two legs — one
    /// `market.nonce` bump per leg.
    pub fn seeded_two_ask_levels() -> Self {
        let mut f = Self::bootstrap();
        let auth = f.authority.insecure_clone();
        f.create_vault(0, f.authority.pubkey(), false, Pubkey::default())
            .expect("register");
        f.set_reference_price(&auth, 0, ref_price(), 0)
            .expect("ref");
        f.set_liquidity_profile(
            &auth,
            0,
            ladder_profile(&[(5_000, 5_000, u32::MAX), (10_000, 5_000, u32::MAX)], &[]),
        )
        .expect("two-level profile");
        f.deposit_leader(0, 1_000_000, 1_085_000, 1_000_000, 1_085_000)
            .expect("seed");
        f
    }

    // ── signer / ATA helpers ─────────────────────────────────────────

    pub fn funded_keypair(&mut self, lamports: u64) -> Keypair {
        let kp = test_keypair();
        self.svm.airdrop(&kp.pubkey(), lamports).unwrap();
        kp
    }

    /// A new keypair with funded ATAs holding `base` / `quote` atoms.
    pub fn funded_depositor(&mut self, base: u64, quote: u64) -> Keypair {
        self.fund_depositor(test_keypair(), base, quote)
    }

    /// [`Self::funded_depositor`] with the key ground until both its ATAs
    /// land on their first bump — the taker half of
    /// [`Self::bootstrap_first_bump`]. The grind assumes SPL-token legs.
    pub fn first_bump_depositor(&mut self, base: u64, quote: u64) -> Keypair {
        let kp = loop {
            let kp = test_keypair();
            if first_bump_ata(&kp.pubkey(), &self.base_mint)
                && first_bump_ata(&kp.pubkey(), &self.quote_mint)
            {
                break kp;
            }
        };
        self.fund_depositor(kp, base, quote)
    }

    fn fund_depositor(&mut self, kp: Keypair, base: u64, quote: u64) -> Keypair {
        self.svm
            .airdrop(&kp.pubkey(), 10 * SIGNER_FUNDING_LAMPORTS)
            .unwrap();
        let (b_ata, q_ata) = self.create_atas(&kp.pubkey());
        if base > 0 {
            self.mint_leg(true, &b_ata, base);
        }
        if quote > 0 {
            self.mint_leg(false, &q_ata, quote);
        }
        kp
    }

    /// Create (idempotently) the base+quote ATAs for `owner`, paid by
    /// `authority`. Returns `(base_ata, quote_ata)`. Safe to call
    /// repeatedly — the underlying ATA `Create` is not idempotent, so
    /// we skip a leg that already exists (e.g. a leader topping up
    /// after a seed).
    pub fn create_atas(&mut self, owner: &Pubkey) -> (Pubkey, Pubkey) {
        let auth = self.authority.insecure_clone();
        let b = self.base_ata(owner);
        let q = self.quote_ata(owner);
        if self.svm.get_account(&b).is_none() {
            create_associated_token_account(
                &mut self.svm,
                &auth,
                owner,
                &self.base_mint,
                &self.base_token_program,
            );
        }
        if self.svm.get_account(&q).is_none() {
            create_associated_token_account(
                &mut self.svm,
                &auth,
                owner,
                &self.quote_mint,
                &self.quote_token_program,
            );
        }
        (b, q)
    }

    pub fn base_ata(&self, owner: &Pubkey) -> Pubkey {
        associated_token_address(owner, &self.base_mint, &self.base_token_program)
    }
    pub fn quote_ata(&self, owner: &Pubkey) -> Pubkey {
        associated_token_address(owner, &self.quote_mint, &self.quote_token_program)
    }

    /// Mint `amount` of one leg to `ata`, under that leg's token program.
    pub fn mint_leg(&mut self, is_base: bool, ata: &Pubkey, amount: u64) {
        let auth = self.authority.insecure_clone();
        let (mint, program) = if is_base {
            (self.base_mint, self.base_token_program)
        } else {
            (self.quote_mint, self.quote_token_program)
        };
        mint_to_under(&mut self.svm, &auth, &mint, ata, amount, &program);
    }

    /// Create (idempotently) `owner`'s ATA for an arbitrary `mint` under
    /// `token_program`, paid by `authority`, and return its address. The
    /// any-mint sibling of [`Self::create_atas`], which is fixed to the
    /// market's two legs — used where a recipient token account is needed
    /// for a mint the fixture doesn't track, such as a teardown drain
    /// recipient.
    ///
    /// `token_program` is a parameter rather than a hard-coded
    /// `SPL_TOKEN_PROGRAM_ID` because an ATA's address is derived from it:
    /// a registry fee mint may be Token-2022 (`init` supports one), and
    /// deriving that vault's recipient against classic SPL Token yields a
    /// *different, non-existent* address — which the caller then passes to
    /// a close instruction that fails on an account nobody created.
    pub fn create_ata_for(
        &mut self,
        owner: &Pubkey,
        mint: &Pubkey,
        token_program: &Pubkey,
    ) -> Pubkey {
        let auth = self.authority.insecure_clone();
        let ata = associated_token_address(owner, mint, token_program);
        if self.svm.get_account(&ata).is_none() {
            create_associated_token_account(&mut self.svm, &auth, owner, mint, token_program);
        }
        ata
    }

    // ── instruction senders ──────────────────────────────────────────

    /// `create_vault` via the admin path (payer = `authority`, fee
    /// waived). Returns `Err(debug-string)` on program rejection.
    pub fn create_vault(
        &mut self,
        perf_fee_rate: u32,
        quote_authority: Pubkey,
        allow_outside_depositors: bool,
        leader_override: Pubkey,
    ) -> Result<(), String> {
        self.create_vault_meta(
            perf_fee_rate,
            quote_authority,
            allow_outside_depositors,
            leader_override,
        )
        .map(|_| ())
    }

    /// Like [`Self::create_vault`] but yields the transaction metadata
    /// so a test can decode the emitted `CreateVaultEvent`.
    pub fn create_vault_meta(
        &mut self,
        perf_fee_rate: u32,
        quote_authority: Pubkey,
        allow_outside_depositors: bool,
        leader_override: Pubkey,
    ) -> Result<TransactionMetadata, String> {
        self.create_vault_named_meta(
            perf_fee_rate,
            quote_authority,
            allow_outside_depositors,
            leader_override,
            "",
        )
    }

    /// Like [`Self::create_vault_meta`] but stamps `name`. The other
    /// senders pass the empty (unset) name, which never collides, so a
    /// test opening several vaults on one market needs no name plan.
    pub fn create_vault_named_meta(
        &mut self,
        perf_fee_rate: u32,
        quote_authority: Pubkey,
        allow_outside_depositors: bool,
        leader_override: Pubkey,
        name: &str,
    ) -> Result<TransactionMetadata, String> {
        let ix = Instruction::new_with_bytes(
            PROGRAM_ID,
            &CreateVaultIx {
                perf_fee_rate,
                quote_authority,
                allow_outside_depositors,
                leader_override,
                name: name.to_owned(),
            }
            .data(),
            vec![
                AccountMeta::new(self.authority.pubkey(), true),
                AccountMeta::new(self.registry, false),
                AccountMeta::new(self.market, false),
                AccountMeta::new_readonly(self.fee_mint, false),
                AccountMeta::new_readonly(SPL_TOKEN_PROGRAM_ID, false),
                AccountMeta::new(self.dummy.pubkey(), false),
                AccountMeta::new(self.registry_fee_treasury, false),
                AccountMeta::new_readonly(System::id(), false),
                AccountMeta::new_readonly(event_authority(), false),
                AccountMeta::new_readonly(PROGRAM_ID, false),
            ],
        );
        let auth = self.authority.insecure_clone();
        send_ixn_meta(&mut self.svm, &auth, ix)
    }

    /// `create_vault` via the admin path, but charging against an
    /// explicit `(fee_mint, fee_token_program)` rather than the bootstrap
    /// default — for asserting that after `set_market_fee_config` points a
    /// market at a fresh mint, the matching registry fee ATA already
    /// exists and `create_vault` loads it. The fee is waived (admin), so
    /// `payer_fee_source` is the never-read `dummy`.
    pub fn create_vault_with_fee(
        &mut self,
        perf_fee_rate: u32,
        quote_authority: Pubkey,
        allow_outside_depositors: bool,
        leader_override: Pubkey,
        fee_mint: &Pubkey,
        fee_token_program: &Pubkey,
    ) -> Result<(), String> {
        let registry_fee_treasury =
            associated_token_address(&self.registry, fee_mint, fee_token_program);
        let ix = Instruction::new_with_bytes(
            PROGRAM_ID,
            &CreateVaultIx {
                perf_fee_rate,
                quote_authority,
                allow_outside_depositors,
                leader_override,
                name: String::new(),
            }
            .data(),
            vec![
                AccountMeta::new(self.authority.pubkey(), true),
                AccountMeta::new(self.registry, false),
                AccountMeta::new(self.market, false),
                AccountMeta::new_readonly(*fee_mint, false),
                AccountMeta::new_readonly(*fee_token_program, false),
                AccountMeta::new(self.dummy.pubkey(), false),
                AccountMeta::new(registry_fee_treasury, false),
                AccountMeta::new_readonly(System::id(), false),
                AccountMeta::new_readonly(event_authority(), false),
                AccountMeta::new_readonly(PROGRAM_ID, false),
            ],
        );
        let auth = self.authority.insecure_clone();
        send_ixn(&mut self.svm, &auth, ix)
    }

    /// `create_vault` via the **non-admin** fee path: `payer` signs
    /// and pays the per-market create-vault fee out of its fee-mint ATA
    /// (funded here with exactly the fee amount). Returns
    /// `Err(debug-string)` on program rejection.
    pub fn create_vault_as(
        &mut self,
        payer: &Keypair,
        perf_fee_rate: u32,
        quote_authority: Pubkey,
        allow_outside_depositors: bool,
        leader_override: Pubkey,
    ) -> Result<(), String> {
        let ix = self.create_vault_as_ix(
            payer,
            perf_fee_rate,
            quote_authority,
            allow_outside_depositors,
            leader_override,
        );
        send_ixn(&mut self.svm, payer, ix)
    }

    /// The instruction [`Self::create_vault_as`] sends, its payer's fee ATA
    /// funded, for a test that perturbs a meta.
    pub fn create_vault_as_ix(
        &mut self,
        payer: &Keypair,
        perf_fee_rate: u32,
        quote_authority: Pubkey,
        allow_outside_depositors: bool,
        leader_override: Pubkey,
    ) -> Instruction {
        let auth = self.authority.insecure_clone();
        let fee_src = self.fee_ata(&payer.pubkey());
        if self.svm.get_account(&fee_src).is_none() {
            create_associated_token_account(
                &mut self.svm,
                &auth,
                &payer.pubkey(),
                &self.fee_mint,
                &SPL_TOKEN_PROGRAM_ID,
            );
        }
        mint_to(
            &mut self.svm,
            &auth,
            &self.fee_mint,
            &fee_src,
            CREATE_MARKET_FEE_ATOMS,
        );
        Instruction::new_with_bytes(
            PROGRAM_ID,
            &CreateVaultIx {
                perf_fee_rate,
                quote_authority,
                allow_outside_depositors,
                leader_override,
                name: String::new(),
            }
            .data(),
            vec![
                AccountMeta::new(payer.pubkey(), true),
                AccountMeta::new(self.registry, false),
                AccountMeta::new(self.market, false),
                AccountMeta::new_readonly(self.fee_mint, false),
                AccountMeta::new_readonly(SPL_TOKEN_PROGRAM_ID, false),
                AccountMeta::new(fee_src, false),
                AccountMeta::new(self.registry_fee_treasury, false),
                AccountMeta::new_readonly(System::id(), false),
                AccountMeta::new_readonly(event_authority(), false),
                AccountMeta::new_readonly(PROGRAM_ID, false),
            ],
        )
    }

    /// ATA holding the create-vault fee mint for `owner`.
    pub fn fee_ata(&self, owner: &Pubkey) -> Pubkey {
        associated_token_address(owner, &self.fee_mint, &SPL_TOKEN_PROGRAM_ID)
    }

    /// The bank's current wall-clock time, in the `u32` unix seconds the
    /// `quote_unix` datum and `Position.expires_at_unix` are denominated in.
    ///
    /// Domain-typed, like the sysvar read in `swap.rs` it stands in for:
    /// a test that hands this to the slot half of the dual gate no longer
    /// compiles. Call `.get()` for the raw `u32` a wire-level assertion
    /// needs.
    pub fn now_unix(&self) -> WallTime {
        WallTime::new(
            self.svm
                .get_sysvar::<Clock>()
                .unix_timestamp
                .clamp(0, u32::MAX as i64) as u32,
        )
    }

    /// The bank's current slot, narrowed to the `u32` the expiry fields
    /// are denominated in.
    pub fn now_slot(&self) -> SlotTime {
        SlotTime::new(self.svm.get_sysvar::<Clock>().slot.min(u32::MAX as u64) as u32)
    }

    /// Advance the bank's slot by `slots` without touching the wall clock.
    ///
    /// The dual counterpart of [`Self::warp_unix`]: expiry is the min of a
    /// slot bound and a wall bound, so a test that means to age a level out
    /// in one domain must leave the other where it is, or it cannot tell
    /// which conjunct did the killing.
    pub fn warp_slots(&mut self, slots: u64) {
        let mut clock = self.svm.get_sysvar::<Clock>();
        clock.slot += slots;
        self.svm.set_sysvar::<Clock>(&clock);
    }

    /// Advance the bank's wall clock by `secs` without touching the slot.
    ///
    /// Level expiry is wall-denominated, so this — not `warp_to_slot` —
    /// is what ages a quote out. Keeping the two independent is also what
    /// lets a test model the halt case the wall-clock datum exists for: a
    /// cluster restart resumes near the pre-halt *slot* while wall time
    /// has moved hours.
    pub fn warp_unix(&mut self, secs: i64) {
        let mut clock = self.svm.get_sysvar::<Clock>();
        clock.unix_timestamp += secs;
        self.svm.set_sysvar::<Clock>(&clock);
    }

    /// Stamp a **fresh** quote: `quote_unix` is the bank's current time,
    /// so every level is live for its own `expiry_offset_secs`. This
    /// is what a healthy leader does on every tick; tests that need to
    /// control the datum itself use [`Self::set_reference_price_at`].
    pub fn set_reference_price(
        &mut self,
        signer: &Keypair,
        vault_idx: u32,
        price_bits: u32,
        quote_slot: u32,
    ) -> Result<(), String> {
        let quote_unix = self.now_unix().get();
        self.set_reference_price_at(signer, vault_idx, price_bits, quote_slot, quote_unix)
    }

    /// [`Self::set_reference_price`] with an explicit wall-clock datum —
    /// for staleness scenarios (a pre-halt quote, a zero datum, a
    /// far-future one).
    ///
    /// The two datums stay raw `u32` here, deliberately: this helper is
    /// the *wire* shape — it serializes straight into the instruction,
    /// whose arguments the IDL and the generated client both carry as
    /// `u32`. The clock-domain newtypes guard the matcher surfaces; this
    /// boundary is covered by the distinguished-fixture convention
    /// instead (`quote_slot` in the single digits against a `quote_unix`
    /// near 1.7e9, so a transposition is visible in any assertion).
    pub fn set_reference_price_at(
        &mut self,
        signer: &Keypair,
        vault_idx: u32,
        price_bits: u32,
        quote_slot: u32,
        quote_unix: u32,
    ) -> Result<(), String> {
        self.set_reference_price_meta(signer, vault_idx, price_bits, quote_slot, quote_unix)
            .map(|_| ())
    }

    /// Like [`Self::set_reference_price_at`] but yields the
    /// [`TransactionMetadata`], whose `compute_units_consumed` the CU
    /// report reads to compare the asm fast path against the reference.
    pub fn set_reference_price_meta(
        &mut self,
        signer: &Keypair,
        vault_idx: u32,
        price_bits: u32,
        quote_slot: u32,
        quote_unix: u32,
    ) -> Result<TransactionMetadata, String> {
        let ix = Instruction::new_with_bytes(
            PROGRAM_ID,
            &SetReferencePriceIx {
                vault_idx,
                price_bits,
                quote_slot,
                quote_unix,
            }
            .data(),
            // Just [signer, market]: the clock sysvar was dropped with the
            // write-time slot validation.
            vec![
                AccountMeta::new_readonly(signer.pubkey(), true),
                AccountMeta::new(self.market, false),
            ],
        );
        send_ixn_meta(&mut self.svm, signer, ix)
    }

    pub fn set_liquidity_profile(
        &mut self,
        signer: &Keypair,
        vault_idx: u32,
        profile_bytes: [u8; PROFILE_BYTES],
    ) -> Result<(), String> {
        self.set_liquidity_profile_meta(signer, vault_idx, profile_bytes)
            .map(|_| ())
    }

    /// Like [`Self::set_liquidity_profile`] but yields the
    /// [`TransactionMetadata`], whose `compute_units_consumed` the CU
    /// report reads to compare the asm fast path against the reference.
    pub fn set_liquidity_profile_meta(
        &mut self,
        signer: &Keypair,
        vault_idx: u32,
        profile_bytes: [u8; PROFILE_BYTES],
    ) -> Result<TransactionMetadata, String> {
        let ix = Instruction::new_with_bytes(
            PROGRAM_ID,
            &SetLiquidityProfileIx {
                vault_idx,
                profile_bytes,
            }
            .data(),
            vec![
                AccountMeta::new_readonly(signer.pubkey(), true),
                AccountMeta::new(self.market, false),
            ],
        );
        send_ixn_meta(&mut self.svm, signer, ix)
    }

    pub fn set_allow_outside_depositors(
        &mut self,
        signer: &Keypair,
        vault_idx: u32,
        flag: bool,
    ) -> Result<(), String> {
        let ix = Instruction::new_with_bytes(
            PROGRAM_ID,
            &SetAllowOutsideDepositorsIx { vault_idx, flag }.data(),
            vec![
                AccountMeta::new_readonly(signer.pubkey(), true),
                AccountMeta::new(self.market, false),
            ],
        );
        send_ixn(&mut self.svm, signer, ix)
    }

    /// `set_outside_deposits_approved` pinned to the sector's current
    /// `Vault::seq` ([`Self::sector_seq`]) — the shape every honest caller
    /// sends.
    pub fn set_outside_deposits_approved(
        &mut self,
        admin: &Keypair,
        vault_idx: u32,
        flag: bool,
    ) -> Result<(), String> {
        let expected_seq = self.sector_seq(vault_idx);
        self.set_outside_deposits_approved_with_seq(admin, vault_idx, expected_seq, flag)
    }

    /// `set_outside_deposits_approved` with a caller-chosen `expected_seq`,
    /// for the stale-seq refusal tests.
    pub fn set_outside_deposits_approved_with_seq(
        &mut self,
        admin: &Keypair,
        vault_idx: u32,
        expected_seq: u64,
        flag: bool,
    ) -> Result<(), String> {
        let ix = Instruction::new_with_bytes(
            PROGRAM_ID,
            &SetOutsideDepositsApprovedIx {
                vault_idx,
                expected_seq,
                flag,
            }
            .data(),
            vec![
                AccountMeta::new_readonly(admin.pubkey(), true),
                AccountMeta::new_readonly(self.registry, false),
                AccountMeta::new(self.market, false),
            ],
        );
        send_ixn(&mut self.svm, admin, ix)
    }

    /// `set_perf_fee_rate` — leader retunes a vault's performance fee,
    /// realizing at the old rate first. Leader-only (signer + market + the
    /// event-CPI pair, no registry).
    pub fn set_perf_fee_rate(
        &mut self,
        signer: &Keypair,
        vault_idx: u32,
        rate_ppm: u32,
    ) -> Result<(), String> {
        self.set_perf_fee_rate_meta(signer, vault_idx, rate_ppm)
            .map(|_| ())
    }

    /// Like [`Self::set_perf_fee_rate`] but yields the transaction metadata
    /// so a test can decode the emitted `RealizeEvent` / `SetPerfFeeRateEvent`.
    pub fn set_perf_fee_rate_meta(
        &mut self,
        signer: &Keypair,
        vault_idx: u32,
        rate_ppm: u32,
    ) -> Result<TransactionMetadata, String> {
        let ix = Instruction::new_with_bytes(
            PROGRAM_ID,
            &SetPerfFeeRateIx {
                vault_idx,
                rate_ppm,
            }
            .data(),
            vec![
                AccountMeta::new_readonly(signer.pubkey(), true),
                AccountMeta::new(self.market, false),
                AccountMeta::new_readonly(event_authority(), false),
                AccountMeta::new_readonly(PROGRAM_ID, false),
            ],
        );
        send_ixn_meta(&mut self.svm, signer, ix)
    }

    /// `set_quote_authority` — leader rotates a vault's quoting delegate.
    /// Leader-only (signer + market + the event-CPI pair, no registry).
    pub fn set_quote_authority(
        &mut self,
        signer: &Keypair,
        vault_idx: u32,
        new_authority: Pubkey,
    ) -> Result<(), String> {
        self.set_quote_authority_meta(signer, vault_idx, new_authority)
            .map(|_| ())
    }

    /// Like [`Self::set_quote_authority`] but yields the transaction
    /// metadata so a test can decode the emitted `SetQuoteAuthorityEvent`.
    pub fn set_quote_authority_meta(
        &mut self,
        signer: &Keypair,
        vault_idx: u32,
        new_authority: Pubkey,
    ) -> Result<TransactionMetadata, String> {
        let ix = Instruction::new_with_bytes(
            PROGRAM_ID,
            &SetQuoteAuthorityIx {
                vault_idx,
                new_authority,
            }
            .data(),
            vec![
                AccountMeta::new_readonly(signer.pubkey(), true),
                AccountMeta::new(self.market, false),
                AccountMeta::new_readonly(event_authority(), false),
                AccountMeta::new_readonly(PROGRAM_ID, false),
            ],
        );
        send_ixn_meta(&mut self.svm, signer, ix)
    }

    /// `set_leader` — `leader` hands the vault to `new_leader`, which
    /// co-signs. `leader` pays the fee. Returns `Err(debug-string)` on
    /// program rejection.
    pub fn set_leader(
        &mut self,
        leader: &Keypair,
        new_leader: &Keypair,
        vault_idx: u32,
    ) -> Result<(), String> {
        self.set_leader_meta(leader, new_leader, vault_idx)
            .map(|_| ())
    }

    /// Like [`Self::set_leader`] but yields the transaction metadata so a
    /// test can decode the emitted `SetLeaderEvent`.
    pub fn set_leader_meta(
        &mut self,
        leader: &Keypair,
        new_leader: &Keypair,
        vault_idx: u32,
    ) -> Result<TransactionMetadata, String> {
        let (new_leader_depositor, _) =
            vault_depositor_pda(&self.market, vault_idx, &new_leader.pubkey());
        let ix = self.set_leader_ix(
            &leader.pubkey(),
            &new_leader.pubkey(),
            &new_leader_depositor,
            true,
            vault_idx,
        );
        // A same-key rotation signs once: a transaction cannot carry one
        // keypair twice.
        if leader.pubkey() == new_leader.pubkey() {
            send_ixn_signed_meta(&mut self.svm, &[leader], ix)
        } else {
            send_ixn_signed_meta(&mut self.svm, &[leader, new_leader], ix)
        }
    }

    /// Build a `set_leader` instruction (not sent) with every meta
    /// caller-chosen — lets a test drop the co-signature or pass the
    /// wrong depositor PDA.
    pub fn set_leader_ix(
        &self,
        leader: &Pubkey,
        new_leader: &Pubkey,
        new_leader_depositor: &Pubkey,
        new_leader_signs: bool,
        vault_idx: u32,
    ) -> Instruction {
        Instruction::new_with_bytes(
            PROGRAM_ID,
            &SetLeaderIx { vault_idx }.data(),
            vec![
                AccountMeta::new_readonly(*leader, true),
                AccountMeta::new_readonly(*new_leader, new_leader_signs),
                AccountMeta::new(self.market, false),
                AccountMeta::new_readonly(*new_leader_depositor, false),
                AccountMeta::new_readonly(event_authority(), false),
                AccountMeta::new_readonly(PROGRAM_ID, false),
            ],
        )
    }

    /// `set_min_leader_share` — admin retunes a vault's skin-in-the-game
    /// floor (ppm). Returns `Err(debug-string)` on program rejection.
    pub fn set_min_leader_share(
        &mut self,
        admin: &Keypair,
        vault_idx: u32,
        min_leader_share: u32,
    ) -> Result<(), String> {
        self.set_min_leader_share_meta(admin, vault_idx, min_leader_share)
            .map(|_| ())
    }

    /// Like [`Self::set_min_leader_share`] but yields the transaction
    /// metadata so a test can decode the emitted `SetMinLeaderShareEvent`.
    pub fn set_min_leader_share_meta(
        &mut self,
        admin: &Keypair,
        vault_idx: u32,
        min_leader_share: u32,
    ) -> Result<TransactionMetadata, String> {
        let expected_seq = self.sector_seq(vault_idx);
        self.set_min_leader_share_with_seq(admin, vault_idx, expected_seq, min_leader_share)
    }

    /// `set_min_leader_share` with a caller-chosen `expected_seq`, for the
    /// stale-seq refusal tests.
    pub fn set_min_leader_share_with_seq(
        &mut self,
        admin: &Keypair,
        vault_idx: u32,
        expected_seq: u64,
        min_leader_share: u32,
    ) -> Result<TransactionMetadata, String> {
        let ix = Instruction::new_with_bytes(
            PROGRAM_ID,
            &SetMinLeaderShareIx {
                vault_idx,
                expected_seq,
                min_leader_share,
            }
            .data(),
            vec![
                AccountMeta::new_readonly(admin.pubkey(), true),
                AccountMeta::new_readonly(self.registry, false),
                AccountMeta::new(self.market, false),
                AccountMeta::new_readonly(event_authority(), false),
                AccountMeta::new_readonly(PROGRAM_ID, false),
            ],
        );
        send_ixn_meta(&mut self.svm, admin, ix)
    }

    /// `set_market_fee_config` — admin retunes the market's per-`CreateVault`
    /// fee. `fee_mint` / `fee_token_program` are passed explicitly so a
    /// negative test can drive the `mint::token_program` mismatch.
    pub fn set_market_fee_config(
        &mut self,
        admin: &Keypair,
        fee_mint: &Pubkey,
        fee_token_program: &Pubkey,
        atoms: u64,
    ) -> Result<(), String> {
        self.set_market_fee_config_meta(admin, fee_mint, fee_token_program, atoms)
            .map(|_| ())
    }

    /// Like [`Self::set_market_fee_config`] but yields the transaction
    /// metadata so a test can decode the emitted `SetMarketFeeConfigEvent`.
    pub fn set_market_fee_config_meta(
        &mut self,
        admin: &Keypair,
        fee_mint: &Pubkey,
        fee_token_program: &Pubkey,
        atoms: u64,
    ) -> Result<TransactionMetadata, String> {
        // Registry fee ATA for the new mint — the instruction creates it
        // (`init_if_needed`) so the fee destination exists before the next
        // `create_vault` charges into it.
        let registry_fee_treasury =
            associated_token_address(&self.registry, fee_mint, fee_token_program);
        let ix = Instruction::new_with_bytes(
            PROGRAM_ID,
            &SetMarketFeeConfigIx { atoms }.data(),
            vec![
                AccountMeta::new(admin.pubkey(), true),
                AccountMeta::new_readonly(self.registry, false),
                AccountMeta::new(self.market, false),
                AccountMeta::new_readonly(*fee_mint, false),
                AccountMeta::new_readonly(*fee_token_program, false),
                AccountMeta::new(registry_fee_treasury, false),
                AccountMeta::new_readonly(ATA_PROGRAM_ID, false),
                AccountMeta::new_readonly(System::id(), false),
                AccountMeta::new_readonly(event_authority(), false),
                AccountMeta::new_readonly(PROGRAM_ID, false),
            ],
        );
        send_ixn_meta(&mut self.svm, admin, ix)
    }

    /// `set_taker_fee` — admin retunes the market's taker fee (ppm,
    /// `Ppm16`). The real instruction that replaces the old
    /// `poke_taker_fee` out-of-band write.
    pub fn set_taker_fee(&mut self, admin: &Keypair, taker_fee: u16) -> Result<(), String> {
        self.set_taker_fee_meta(admin, taker_fee).map(|_| ())
    }

    /// Like [`Self::set_taker_fee`] but yields the transaction metadata so
    /// a test can decode the emitted `SetTakerFeeEvent`.
    pub fn set_taker_fee_meta(
        &mut self,
        admin: &Keypair,
        taker_fee: u16,
    ) -> Result<TransactionMetadata, String> {
        let ix = Instruction::new_with_bytes(
            PROGRAM_ID,
            &SetTakerFeeIx { taker_fee }.data(),
            vec![
                AccountMeta::new_readonly(admin.pubkey(), true),
                AccountMeta::new_readonly(self.registry, false),
                AccountMeta::new(self.market, false),
                AccountMeta::new_readonly(event_authority(), false),
                AccountMeta::new_readonly(PROGRAM_ID, false),
            ],
        );
        send_ixn_meta(&mut self.svm, admin, ix)
    }

    /// `sweep_residual` — admin sweeps one leg's treasury residual
    /// (`treasury.amount − Σ vault.<leg>_atoms − accrued_<leg>_fee_atoms`) into
    /// `token_recipient`. `mint` selects the leg; `treasury` is that leg's
    /// treasury ATA.
    pub fn sweep_residual(
        &mut self,
        admin: &Keypair,
        mint: &Pubkey,
        treasury: &Pubkey,
        token_recipient: &Pubkey,
    ) -> Result<(), String> {
        self.sweep_residual_meta(admin, mint, treasury, token_recipient)
            .map(|_| ())
    }

    /// Like [`Self::sweep_residual`] but yields the transaction metadata so
    /// a test can decode the emitted `SweepResidualEvent` — the read-out of
    /// the custody invariant's three terms.
    pub fn sweep_residual_meta(
        &mut self,
        admin: &Keypair,
        mint: &Pubkey,
        treasury: &Pubkey,
        token_recipient: &Pubkey,
    ) -> Result<TransactionMetadata, String> {
        let ix = Instruction::new_with_bytes(
            PROGRAM_ID,
            &SweepResidualIx {}.data(),
            vec![
                AccountMeta::new_readonly(admin.pubkey(), true),
                AccountMeta::new_readonly(self.registry, false),
                AccountMeta::new_readonly(self.market, false),
                AccountMeta::new_readonly(*mint, false),
                AccountMeta::new_readonly(SPL_TOKEN_PROGRAM_ID, false),
                AccountMeta::new(*treasury, false),
                AccountMeta::new(*token_recipient, false),
                AccountMeta::new_readonly(event_authority(), false),
                AccountMeta::new_readonly(PROGRAM_ID, false),
            ],
        );
        send_ixn_meta(&mut self.svm, admin, ix)
    }

    /// `set_max_platform_fee` — admin retunes the market's ceiling (bps,
    /// `Bps16`) on the caller-declared platform fee. Markets start at the
    /// registry default, so a test wanting a fee-bearing swap raises the
    /// ceiling through this lever rather than poking the header.
    pub fn set_max_platform_fee(
        &mut self,
        admin: &Keypair,
        max_platform_fee: u16,
    ) -> Result<(), String> {
        self.set_max_platform_fee_meta(admin, max_platform_fee)
            .map(|_| ())
    }

    /// Like [`Self::set_max_platform_fee`] but yields the transaction
    /// metadata so a test can decode the emitted `SetMaxPlatformFeeEvent`.
    pub fn set_max_platform_fee_meta(
        &mut self,
        admin: &Keypair,
        max_platform_fee: u16,
    ) -> Result<TransactionMetadata, String> {
        let ix = Instruction::new_with_bytes(
            PROGRAM_ID,
            &SetMaxPlatformFeeIx { max_platform_fee }.data(),
            vec![
                AccountMeta::new_readonly(admin.pubkey(), true),
                AccountMeta::new_readonly(self.registry, false),
                AccountMeta::new(self.market, false),
                AccountMeta::new_readonly(event_authority(), false),
                AccountMeta::new_readonly(PROGRAM_ID, false),
            ],
        );
        send_ixn_meta(&mut self.svm, admin, ix)
    }

    /// Mint `amount` of `mint` straight into `ata`, bypassing every
    /// instruction. Against a treasury ATA this is the unsolicited transfer
    /// nothing on chain accounts for — the residual `sweep_residual`
    /// recovers.
    pub fn donate(&mut self, mint: &Pubkey, ata: &Pubkey, amount: u64) {
        let authority = self.authority.insecure_clone();
        mint_to(&mut self.svm, &authority, mint, ata, amount);
    }

    /// `set_registry_defaults` — admin retunes the registry-wide scalar
    /// defaults future markets inherit. `None` leaves a field untouched.
    pub fn set_registry_defaults(
        &mut self,
        admin: &Keypair,
        taker_fee: Option<u16>,
        max_platform_fee: Option<u16>,
        min_leader_share: Option<u32>,
    ) -> Result<(), String> {
        self.set_registry_defaults_meta(admin, taker_fee, max_platform_fee, min_leader_share)
            .map(|_| ())
    }

    /// Like [`Self::set_registry_defaults`] but yields the transaction
    /// metadata so a test can decode the emitted `SetRegistryDefaultsEvent`.
    pub fn set_registry_defaults_meta(
        &mut self,
        admin: &Keypair,
        taker_fee: Option<u16>,
        max_platform_fee: Option<u16>,
        min_leader_share: Option<u32>,
    ) -> Result<TransactionMetadata, String> {
        let ix = Instruction::new_with_bytes(
            PROGRAM_ID,
            &SetRegistryDefaultsIx {
                taker_fee,
                max_platform_fee,
                min_leader_share,
            }
            .data(),
            vec![
                AccountMeta::new_readonly(admin.pubkey(), true),
                AccountMeta::new(self.registry, false),
                AccountMeta::new_readonly(event_authority(), false),
                AccountMeta::new_readonly(PROGRAM_ID, false),
            ],
        );
        send_ixn_meta(&mut self.svm, admin, ix)
    }

    /// `set_max_vaults_per_market` — admin retunes the registry's
    /// per-market vault cap, which every `create_vault` reads live.
    pub fn set_max_vaults_per_market(
        &mut self,
        admin: &Keypair,
        max_vaults_per_market: u8,
    ) -> Result<(), String> {
        self.set_max_vaults_per_market_meta(admin, max_vaults_per_market)
            .map(|_| ())
    }

    /// Like [`Self::set_max_vaults_per_market`] but yields the transaction
    /// metadata so a test can decode the emitted `SetMaxVaultsPerMarketEvent`.
    pub fn set_max_vaults_per_market_meta(
        &mut self,
        admin: &Keypair,
        max_vaults_per_market: u8,
    ) -> Result<TransactionMetadata, String> {
        let ix = Instruction::new_with_bytes(
            PROGRAM_ID,
            &SetMaxVaultsPerMarketIx {
                max_vaults_per_market,
            }
            .data(),
            vec![
                AccountMeta::new_readonly(admin.pubkey(), true),
                AccountMeta::new(self.registry, false),
                AccountMeta::new_readonly(event_authority(), false),
                AccountMeta::new_readonly(PROGRAM_ID, false),
            ],
        );
        send_ixn_meta(&mut self.svm, admin, ix)
    }

    /// `set_default_fee_config` — admin retunes the registry's
    /// `default_fee_config` (the create-vault fee future markets inherit).
    /// `fee_mint` / `fee_token_program` are passed explicitly so a negative
    /// test can drive the `mint::token_program` mismatch.
    pub fn set_default_fee_config(
        &mut self,
        admin: &Keypair,
        fee_mint: &Pubkey,
        fee_token_program: &Pubkey,
        atoms: u64,
    ) -> Result<(), String> {
        self.set_default_fee_config_meta(admin, fee_mint, fee_token_program, atoms)
            .map(|_| ())
    }

    /// Like [`Self::set_default_fee_config`] but yields the transaction
    /// metadata so a test can decode the emitted `SetDefaultFeeConfigEvent`.
    pub fn set_default_fee_config_meta(
        &mut self,
        admin: &Keypair,
        fee_mint: &Pubkey,
        fee_token_program: &Pubkey,
        atoms: u64,
    ) -> Result<TransactionMetadata, String> {
        // Registry fee ATA for the new mint — the instruction creates it
        // (`init_if_needed`) so the fee destination exists before the next
        // `create_market` charges into it.
        let registry_fee_treasury =
            associated_token_address(&self.registry, fee_mint, fee_token_program);
        let ix = Instruction::new_with_bytes(
            PROGRAM_ID,
            &SetDefaultFeeConfigIx { atoms }.data(),
            vec![
                AccountMeta::new(admin.pubkey(), true),
                AccountMeta::new(self.registry, false),
                AccountMeta::new_readonly(*fee_mint, false),
                AccountMeta::new_readonly(*fee_token_program, false),
                AccountMeta::new(registry_fee_treasury, false),
                AccountMeta::new_readonly(ATA_PROGRAM_ID, false),
                AccountMeta::new_readonly(System::id(), false),
                AccountMeta::new_readonly(event_authority(), false),
                AccountMeta::new_readonly(PROGRAM_ID, false),
            ],
        );
        send_ixn_meta(&mut self.svm, admin, ix)
    }

    /// `create_market` for a **fresh** base/quote pair charged against the
    /// registry's *current* `default_fee_config` mint — for asserting that
    /// after `set_default_fee_config` re-points the default at a new mint,
    /// the matching registry fee ATA already exists and `create_market`
    /// loads it (the registry-level regression). The fee is waived
    /// (admin payer), so `payer_fee_source` is the never-read `dummy`.
    /// Returns the new market PDA.
    pub fn create_market_with_default_fee(
        &mut self,
        fee_mint: &Pubkey,
        fee_token_program: &Pubkey,
    ) -> Result<Pubkey, String> {
        let admin = self.authority.insecure_clone();
        let base_mint = create_spl_mint(&mut self.svm, &admin);
        let quote_mint = create_spl_mint(&mut self.svm, &admin);
        let market = market_pda(&base_mint, &quote_mint);
        let base_treasury = associated_token_address(&market, &base_mint, &SPL_TOKEN_PROGRAM_ID);
        let quote_treasury = associated_token_address(&market, &quote_mint, &SPL_TOKEN_PROGRAM_ID);
        let registry_fee_treasury =
            associated_token_address(&self.registry, fee_mint, fee_token_program);
        let ix = Instruction::new_with_bytes(
            PROGRAM_ID,
            &CreateMarketIx {}.data(),
            vec![
                AccountMeta::new(admin.pubkey(), true),
                AccountMeta::new(self.registry, false),
                AccountMeta::new_readonly(base_mint, false),
                AccountMeta::new_readonly(quote_mint, false),
                // Fresh SPL mints, not the fixture's legs.
                AccountMeta::new_readonly(SPL_TOKEN_PROGRAM_ID, false),
                AccountMeta::new_readonly(SPL_TOKEN_PROGRAM_ID, false),
                AccountMeta::new(market, false),
                AccountMeta::new(base_treasury, false),
                AccountMeta::new(quote_treasury, false),
                AccountMeta::new_readonly(*fee_mint, false),
                AccountMeta::new_readonly(*fee_token_program, false),
                AccountMeta::new(self.dummy.pubkey(), false),
                AccountMeta::new(registry_fee_treasury, false),
                AccountMeta::new_readonly(System::id(), false),
                AccountMeta::new_readonly(ATA_PROGRAM_ID, false),
            ],
        );
        send_ixn(&mut self.svm, &admin, ix).map(|_| market)
    }

    /// Leader seed / top-up. Creates + funds the leader's ATAs for the
    /// requested legs first, then sends `deposit_leader` as `authority`.
    pub fn deposit_leader(
        &mut self,
        vault_idx: u32,
        base_in: u64,
        quote_in: u64,
        max_base_in: u64,
        max_quote_in: u64,
    ) -> Result<(), String> {
        let auth = self.authority.insecure_clone();
        self.deposit_leader_as(
            &auth,
            vault_idx,
            base_in,
            quote_in,
            max_base_in,
            max_quote_in,
        )
    }

    /// Like [`Self::deposit_leader`] but signed by an arbitrary
    /// `signer` — for the `signer != vault.leader` rejection path.
    pub fn deposit_leader_as(
        &mut self,
        signer: &Keypair,
        vault_idx: u32,
        base_in: u64,
        quote_in: u64,
        max_base_in: u64,
        max_quote_in: u64,
    ) -> Result<(), String> {
        self.deposit_leader_as_meta(
            signer,
            vault_idx,
            base_in,
            quote_in,
            max_base_in,
            max_quote_in,
        )
        .map(|_| ())
    }

    /// Like [`Self::deposit_leader_as`] but yields the transaction
    /// metadata so a test can decode the emitted `DepositEvent` (and any
    /// `RealizeEvent`).
    pub fn deposit_leader_as_meta(
        &mut self,
        signer: &Keypair,
        vault_idx: u32,
        base_in: u64,
        quote_in: u64,
        max_base_in: u64,
        max_quote_in: u64,
    ) -> Result<TransactionMetadata, String> {
        let leader = signer.pubkey();
        let (leader_base, leader_quote) = self.create_atas(&leader);
        // Fund up to the slippage caps, not just the sized leg: a
        // single-leg-sized top-up still pulls the proportional *other*
        // leg as part of the basket, and the basket is bounded above by
        // `max_*_in`. Minting the caps guarantees the leader can cover
        // whatever basket the handler derives.
        if max_base_in > 0 {
            self.mint_leg(true, &leader_base, max_base_in);
        }
        if max_quote_in > 0 {
            self.mint_leg(false, &leader_quote, max_quote_in);
        }
        let ix = Instruction::new_with_bytes(
            PROGRAM_ID,
            &DepositLeaderIx {
                vault_idx,
                base_in,
                quote_in,
                max_base_in,
                max_quote_in,
            }
            .data(),
            vec![
                AccountMeta::new(leader, true),
                AccountMeta::new(self.market, false),
                AccountMeta::new_readonly(self.base_mint, false),
                AccountMeta::new_readonly(self.quote_mint, false),
                AccountMeta::new_readonly(self.base_token_program, false),
                AccountMeta::new_readonly(self.quote_token_program, false),
                AccountMeta::new(leader_base, false),
                AccountMeta::new(leader_quote, false),
                AccountMeta::new(self.base_treasury, false),
                AccountMeta::new(self.quote_treasury, false),
                AccountMeta::new_readonly(System::id(), false),
                AccountMeta::new_readonly(ATA_PROGRAM_ID, false),
                AccountMeta::new_readonly(event_authority(), false),
                AccountMeta::new_readonly(PROGRAM_ID, false),
            ],
        );
        send_ixn_meta(&mut self.svm, signer, ix)
    }

    pub fn withdraw_leader(
        &mut self,
        vault_idx: u32,
        shares_in: u64,
        min_base_out: u64,
        min_quote_out: u64,
    ) -> Result<(), String> {
        let auth = self.authority.insecure_clone();
        self.withdraw_leader_as(&auth, vault_idx, shares_in, min_base_out, min_quote_out)
    }

    /// Like [`Self::withdraw_leader`] but signed by an arbitrary
    /// `signer` — for the `signer != vault.leader` rejection path.
    pub fn withdraw_leader_as(
        &mut self,
        signer: &Keypair,
        vault_idx: u32,
        shares_in: u64,
        min_base_out: u64,
        min_quote_out: u64,
    ) -> Result<(), String> {
        self.withdraw_leader_as_meta(signer, vault_idx, shares_in, min_base_out, min_quote_out)
            .map(|_| ())
    }

    /// Like [`Self::withdraw_leader_as`] but yields the transaction
    /// metadata so a test can decode the emitted `WithdrawEvent`.
    pub fn withdraw_leader_as_meta(
        &mut self,
        signer: &Keypair,
        vault_idx: u32,
        shares_in: u64,
        min_base_out: u64,
        min_quote_out: u64,
    ) -> Result<TransactionMetadata, String> {
        let leader = signer.pubkey();
        let (leader_base, leader_quote) = self.create_atas(&leader);
        let ix = Instruction::new_with_bytes(
            PROGRAM_ID,
            &WithdrawLeaderIx {
                vault_idx,
                shares_in,
                min_base_out,
                min_quote_out,
            }
            .data(),
            vec![
                AccountMeta::new(leader, true),
                AccountMeta::new(self.market, false),
                AccountMeta::new_readonly(self.base_mint, false),
                AccountMeta::new_readonly(self.quote_mint, false),
                AccountMeta::new_readonly(self.base_token_program, false),
                AccountMeta::new_readonly(self.quote_token_program, false),
                AccountMeta::new(leader_base, false),
                AccountMeta::new(leader_quote, false),
                AccountMeta::new(self.base_treasury, false),
                AccountMeta::new(self.quote_treasury, false),
                AccountMeta::new_readonly(ATA_PROGRAM_ID, false),
                AccountMeta::new_readonly(System::id(), false),
                AccountMeta::new_readonly(event_authority(), false),
                AccountMeta::new_readonly(PROGRAM_ID, false),
            ],
        );
        send_ixn_meta(&mut self.svm, signer, ix)
    }

    /// Outside-depositor deposit. `depositor` signs and pays; its ATAs
    /// must already hold the legs (use [`Self::funded_depositor`]).
    pub fn deposit(
        &mut self,
        depositor: &Keypair,
        vault_idx: u32,
        base_in: u64,
        quote_in: u64,
        max_base_in: u64,
        max_quote_in: u64,
    ) -> Result<(), String> {
        self.deposit_meta(
            depositor,
            vault_idx,
            base_in,
            quote_in,
            max_base_in,
            max_quote_in,
        )
        .map(|_| ())
    }

    /// Like [`Self::deposit`] but yields the transaction metadata so a
    /// test can decode the emitted `DepositEvent` (and any `RealizeEvent`).
    pub fn deposit_meta(
        &mut self,
        depositor: &Keypair,
        vault_idx: u32,
        base_in: u64,
        quote_in: u64,
        max_base_in: u64,
        max_quote_in: u64,
    ) -> Result<TransactionMetadata, String> {
        let ix = self.deposit_ix(
            &depositor.pubkey(),
            vault_idx,
            base_in,
            quote_in,
            max_base_in,
            max_quote_in,
        );
        send_ixn_meta(&mut self.svm, depositor, ix)
    }

    /// The instruction [`Self::deposit_meta`] sends, for a test that
    /// perturbs a meta.
    pub fn deposit_ix(
        &self,
        depositor: &Pubkey,
        vault_idx: u32,
        base_in: u64,
        quote_in: u64,
        max_base_in: u64,
        max_quote_in: u64,
    ) -> Instruction {
        let (vd, _) = vault_depositor_pda(&self.market, vault_idx, depositor);
        let b_ata = self.base_ata(depositor);
        let q_ata = self.quote_ata(depositor);
        Instruction::new_with_bytes(
            PROGRAM_ID,
            &DepositIx {
                vault_idx,
                base_in,
                quote_in,
                max_base_in,
                max_quote_in,
            }
            .data(),
            vec![
                AccountMeta::new(*depositor, true),
                AccountMeta::new(self.market, false),
                AccountMeta::new(vd, false),
                AccountMeta::new_readonly(self.base_mint, false),
                AccountMeta::new_readonly(self.quote_mint, false),
                AccountMeta::new_readonly(self.base_token_program, false),
                AccountMeta::new_readonly(self.quote_token_program, false),
                AccountMeta::new(b_ata, false),
                AccountMeta::new(q_ata, false),
                AccountMeta::new(self.base_treasury, false),
                AccountMeta::new(self.quote_treasury, false),
                AccountMeta::new_readonly(SYSVAR_CLOCK_ID, false),
                AccountMeta::new_readonly(System::id(), false),
                AccountMeta::new_readonly(ATA_PROGRAM_ID, false),
                AccountMeta::new_readonly(event_authority(), false),
                AccountMeta::new_readonly(PROGRAM_ID, false),
            ],
        )
    }

    /// Outside-depositor withdraw.
    pub fn withdraw(
        &mut self,
        depositor: &Keypair,
        vault_idx: u32,
        shares_in: u64,
        min_base_out: u64,
        min_quote_out: u64,
    ) -> Result<(), String> {
        self.withdraw_meta(depositor, vault_idx, shares_in, min_base_out, min_quote_out)
            .map(|_| ())
    }

    /// Like [`Self::withdraw`] but yields the transaction metadata so a
    /// test can decode the emitted `WithdrawEvent` (and any `RealizeEvent`).
    pub fn withdraw_meta(
        &mut self,
        depositor: &Keypair,
        vault_idx: u32,
        shares_in: u64,
        min_base_out: u64,
        min_quote_out: u64,
    ) -> Result<TransactionMetadata, String> {
        let ix = self.withdraw_ix(
            &depositor.pubkey(),
            vault_idx,
            shares_in,
            min_base_out,
            min_quote_out,
        );
        send_ixn_meta(&mut self.svm, depositor, ix)
    }

    /// The instruction [`Self::withdraw_meta`] sends, for a test that
    /// perturbs a meta.
    pub fn withdraw_ix(
        &self,
        depositor: &Pubkey,
        vault_idx: u32,
        shares_in: u64,
        min_base_out: u64,
        min_quote_out: u64,
    ) -> Instruction {
        let (vd, _) = vault_depositor_pda(&self.market, vault_idx, depositor);
        let b_ata = self.base_ata(depositor);
        let q_ata = self.quote_ata(depositor);
        Instruction::new_with_bytes(
            PROGRAM_ID,
            &WithdrawIx {
                vault_idx,
                shares_in,
                min_base_out,
                min_quote_out,
            }
            .data(),
            vec![
                AccountMeta::new(*depositor, true),
                AccountMeta::new(self.market, false),
                AccountMeta::new(vd, false),
                AccountMeta::new_readonly(self.base_mint, false),
                AccountMeta::new_readonly(self.quote_mint, false),
                AccountMeta::new_readonly(self.base_token_program, false),
                AccountMeta::new_readonly(self.quote_token_program, false),
                AccountMeta::new(b_ata, false),
                AccountMeta::new(q_ata, false),
                AccountMeta::new(self.base_treasury, false),
                AccountMeta::new(self.quote_treasury, false),
                AccountMeta::new_readonly(ATA_PROGRAM_ID, false),
                AccountMeta::new_readonly(System::id(), false),
                AccountMeta::new_readonly(event_authority(), false),
                AccountMeta::new_readonly(PROGRAM_ID, false),
            ],
        )
    }

    /// Send a hand-built instruction signed by `signer`. The escape hatch
    /// for tests that need to perturb a meta or an arg the typed senders
    /// don't expose — e.g. aiming a platform fee at a non-canonical
    /// destination to prove the ATA program rejects it.
    pub fn send_ix(&mut self, signer: &Keypair, ix: Instruction) -> Result<(), String> {
        send_ixn(&mut self.svm, signer, ix)
    }

    /// The token account a platform fee on `side` would be paid into: the
    /// integrator's ATA for the swap's **output** mint (base on a Buy,
    /// quote on a Sell). Mirrors the leg the engine selects, so a test that
    /// derives the destination the wrong way round gets the ATA-program
    /// rejection a real caller would.
    pub fn platform_fee_ata(&self, fee_authority: &Pubkey, side: u8) -> Pubkey {
        if side == 0 {
            self.base_ata(fee_authority)
        } else {
            self.quote_ata(fee_authority)
        }
    }

    /// Build a `swap` instruction (not sent) — lets a test bundle it or
    /// assert on the raw error. `taker` must own the funded ATAs. No
    /// integrator: see [`Self::swap_ix_with_fee`] for the fee-bearing form.
    pub fn swap_ix(
        &self,
        taker: &Pubkey,
        side: u8,
        amount_in: u64,
        limit_price_bits: u32,
        min_out: u64,
    ) -> Instruction {
        self.swap_ix_with_fee(taker, side, amount_in, limit_price_bits, min_out, None, 0)
    }

    /// [`Self::swap_ix`] with a caller-declared platform fee.
    ///
    /// `fee_authority` is the integrator being paid; `None` omits the whole
    /// optional group, which Anchor encodes as the **program id** in each
    /// slot rather than by shortening the account list — so both forms pass
    /// the same number of metas and the no-fee path stays byte-identical to
    /// what it was before the fee existed.
    ///
    /// The fee ATA is derived, not created: the engine's own
    /// `create_idempotent` CPI creates it on first use, which is exactly the
    /// behavior a test wants to exercise.
    #[allow(clippy::too_many_arguments)]
    pub fn swap_ix_with_fee(
        &self,
        taker: &Pubkey,
        side: u8,
        amount_in: u64,
        limit_price_bits: u32,
        min_out: u64,
        fee_authority: Option<&Pubkey>,
        platform_fee_bps: u16,
    ) -> Instruction {
        // Anchor's `None` sentinel for an optional account.
        let (fee_authority_meta, fee_ata_meta) = match fee_authority {
            Some(auth) => (
                AccountMeta::new_readonly(*auth, false),
                AccountMeta::new(self.platform_fee_ata(auth, side), false),
            ),
            None => (
                AccountMeta::new_readonly(PROGRAM_ID, false),
                AccountMeta::new_readonly(PROGRAM_ID, false),
            ),
        };
        Instruction::new_with_bytes(
            PROGRAM_ID,
            &SwapIx {
                side,
                amount_in,
                limit_price_bits,
                min_out,
                platform_fee_bps,
            }
            .data(),
            vec![
                AccountMeta::new(*taker, true),
                AccountMeta::new(self.market, false),
                AccountMeta::new_readonly(self.base_mint, false),
                AccountMeta::new_readonly(self.quote_mint, false),
                AccountMeta::new_readonly(self.base_token_program, false),
                AccountMeta::new_readonly(self.quote_token_program, false),
                AccountMeta::new(self.base_ata(taker), false),
                AccountMeta::new(self.quote_ata(taker), false),
                AccountMeta::new(self.base_treasury, false),
                AccountMeta::new(self.quote_treasury, false),
                AccountMeta::new_readonly(SYSVAR_CLOCK_ID, false),
                fee_authority_meta,
                fee_ata_meta,
                AccountMeta::new_readonly(ATA_PROGRAM_ID, false),
                AccountMeta::new_readonly(System::id(), false),
                AccountMeta::new_readonly(event_authority(), false),
                AccountMeta::new_readonly(PROGRAM_ID, false),
            ],
        )
    }

    pub fn swap(
        &mut self,
        taker: &Keypair,
        side: u8,
        amount_in: u64,
        limit_price_bits: u32,
        min_out: u64,
    ) -> Result<(), String> {
        self.swap_meta(taker, side, amount_in, limit_price_bits, min_out)
            .map(|_| ())
    }

    /// Like [`Self::swap`] but yields the transaction metadata so a test
    /// can decode the per-leg `FillEvent`s.
    pub fn swap_meta(
        &mut self,
        taker: &Keypair,
        side: u8,
        amount_in: u64,
        limit_price_bits: u32,
        min_out: u64,
    ) -> Result<TransactionMetadata, String> {
        let ix = self.swap_ix(&taker.pubkey(), side, amount_in, limit_price_bits, min_out);
        send_ixn_meta(&mut self.svm, taker, ix)
    }

    /// [`Self::swap_meta`] with a caller-declared platform fee paid to
    /// `fee_authority`.
    #[allow(clippy::too_many_arguments)]
    pub fn swap_with_fee_meta(
        &mut self,
        taker: &Keypair,
        side: u8,
        amount_in: u64,
        limit_price_bits: u32,
        min_out: u64,
        fee_authority: &Pubkey,
        platform_fee_bps: u16,
    ) -> Result<TransactionMetadata, String> {
        let ix = self.swap_ix_with_fee(
            &taker.pubkey(),
            side,
            amount_in,
            limit_price_bits,
            min_out,
            Some(fee_authority),
            platform_fee_bps,
        );
        send_ixn_meta(&mut self.svm, taker, ix)
    }

    /// Build a `swap_exact_in` instruction (not sent) against explicit
    /// taker token accounts, which need not be the taker's ATAs. Its 13
    /// accounts are `swap`'s minus the fee group, the ATA program and the
    /// system program, and the taker is a read-only signer.
    pub fn swap_exact_in_ix_with(
        &self,
        taker: &Pubkey,
        taker_base: &Pubkey,
        taker_quote: &Pubkey,
        side: u8,
        amount_in: u64,
        limit_price_bits: u32,
    ) -> Instruction {
        Instruction::new_with_bytes(
            PROGRAM_ID,
            &SwapExactInIx {
                side,
                amount_in,
                limit_price_bits,
            }
            .data(),
            vec![
                AccountMeta::new_readonly(*taker, true),
                AccountMeta::new(self.market, false),
                AccountMeta::new_readonly(self.base_mint, false),
                AccountMeta::new_readonly(self.quote_mint, false),
                AccountMeta::new_readonly(self.base_token_program, false),
                AccountMeta::new_readonly(self.quote_token_program, false),
                AccountMeta::new(*taker_base, false),
                AccountMeta::new(*taker_quote, false),
                AccountMeta::new(self.base_treasury, false),
                AccountMeta::new(self.quote_treasury, false),
                AccountMeta::new_readonly(SYSVAR_CLOCK_ID, false),
                AccountMeta::new_readonly(event_authority(), false),
                AccountMeta::new_readonly(PROGRAM_ID, false),
            ],
        )
    }

    /// [`Self::swap_exact_in_ix_with`] over the taker's own ATAs.
    pub fn swap_exact_in_ix(
        &self,
        taker: &Pubkey,
        side: u8,
        amount_in: u64,
        limit_price_bits: u32,
    ) -> Instruction {
        self.swap_exact_in_ix_with(
            taker,
            &self.base_ata(taker),
            &self.quote_ata(taker),
            side,
            amount_in,
            limit_price_bits,
        )
    }

    /// Send a `swap_exact_in` over the taker's ATAs, yielding the metadata
    /// so a test can decode the per-leg `FillEvent`s.
    pub fn swap_exact_in_meta(
        &mut self,
        taker: &Keypair,
        side: u8,
        amount_in: u64,
        limit_price_bits: u32,
    ) -> Result<TransactionMetadata, String> {
        let ix = self.swap_exact_in_ix(&taker.pubkey(), side, amount_in, limit_price_bits);
        send_ixn_meta(&mut self.svm, taker, ix)
    }

    // ── lifecycle / teardown senders ─────────────────────────────────

    /// `close_vault` — leader moves their vault to the tombstone DLL.
    pub fn close_vault(&mut self, signer: &Keypair, vault_idx: u32) -> Result<(), String> {
        self.close_vault_meta(signer, vault_idx).map(|_| ())
    }

    /// Like [`Self::close_vault`] but yields the transaction metadata so
    /// a test can decode the emitted `CloseVaultEvent`.
    pub fn close_vault_meta(
        &mut self,
        signer: &Keypair,
        vault_idx: u32,
    ) -> Result<TransactionMetadata, String> {
        let ix = Instruction::new_with_bytes(
            PROGRAM_ID,
            &CloseVaultIx { vault_idx }.data(),
            vec![
                AccountMeta::new_readonly(signer.pubkey(), true),
                AccountMeta::new(self.market, false),
                AccountMeta::new_readonly(event_authority(), false),
                AccountMeta::new_readonly(PROGRAM_ID, false),
            ],
        );
        send_ixn_meta(&mut self.svm, signer, ix)
    }

    /// The sector-reuse race the seq-pinned admin setters close: closes the
    /// vault on sector 0, drains it so the sector is reclaimed, and opens a
    /// new vault there. Returns the first vault's `seq` — the pin an admin
    /// who read before the reuse would still send. Needs a seeded fixture
    /// ([`Self::seeded`]) whose authority leads sector 0.
    pub fn close_and_reuse_sector_0(&mut self) -> u64 {
        let leader = self.authority.insecure_clone();
        let read_seq = self.vault(0).seq.get();
        self.close_vault(&leader, 0).expect("tombstone");
        let shares = self.vault(0).leader_shares.get();
        self.withdraw_leader(0, shares, 0, 0)
            .expect("full exit reclaims");
        self.create_vault(1, self.authority.pubkey(), false, Pubkey::default())
            .expect("re-create on the freed sector");
        assert_ne!(
            self.vault(0).seq.get(),
            read_seq,
            "reuse stamps a new identity"
        );
        read_seq
    }

    /// `freeze_vault` — admin freezes a vault in place.
    pub fn freeze_vault(&mut self, admin: &Keypair, vault_idx: u32) -> Result<(), String> {
        self.freeze_vault_meta(admin, vault_idx).map(|_| ())
    }

    /// Like [`Self::freeze_vault`] but yields the transaction metadata so
    /// a test can decode the emitted `FreezeVaultEvent`.
    pub fn freeze_vault_meta(
        &mut self,
        admin: &Keypair,
        vault_idx: u32,
    ) -> Result<TransactionMetadata, String> {
        let expected_seq = self.sector_seq(vault_idx);
        self.freeze_vault_with_seq(admin, vault_idx, expected_seq)
    }

    /// `freeze_vault` with a caller-chosen `expected_seq`, for the
    /// stale-seq refusal tests.
    pub fn freeze_vault_with_seq(
        &mut self,
        admin: &Keypair,
        vault_idx: u32,
        expected_seq: u64,
    ) -> Result<TransactionMetadata, String> {
        let ix = Instruction::new_with_bytes(
            PROGRAM_ID,
            &FreezeVaultIx {
                vault_idx,
                expected_seq,
            }
            .data(),
            vec![
                AccountMeta::new_readonly(admin.pubkey(), true),
                AccountMeta::new_readonly(self.registry, false),
                AccountMeta::new(self.market, false),
                AccountMeta::new_readonly(event_authority(), false),
                AccountMeta::new_readonly(PROGRAM_ID, false),
            ],
        );
        send_ixn_meta(&mut self.svm, admin, ix)
    }

    /// `set_vault_name` — the leader renames their vault. Yields the
    /// transaction metadata so a test can decode `SetVaultNameEvent`.
    pub fn set_vault_name_meta(
        &mut self,
        signer: &Keypair,
        vault_idx: u32,
        name: &str,
    ) -> Result<TransactionMetadata, String> {
        let ix = Instruction::new_with_bytes(
            PROGRAM_ID,
            &SetVaultNameIx {
                vault_idx,
                name: name.to_owned(),
            }
            .data(),
            vec![
                AccountMeta::new_readonly(signer.pubkey(), true),
                AccountMeta::new(self.market, false),
                AccountMeta::new_readonly(event_authority(), false),
                AccountMeta::new_readonly(PROGRAM_ID, false),
            ],
        );
        send_ixn_meta(&mut self.svm, signer, ix)
    }

    /// `override_vault_name` — an admin rewrites a vault's name and sets
    /// its lock. Yields the metadata for `OverrideVaultNameEvent`.
    pub fn override_vault_name_meta(
        &mut self,
        admin: &Keypair,
        vault_idx: u32,
        name: &str,
        lock: bool,
    ) -> Result<TransactionMetadata, String> {
        let expected_seq = self.sector_seq(vault_idx);
        self.override_vault_name_with_seq(admin, vault_idx, expected_seq, name, lock)
    }

    /// `override_vault_name` with a caller-chosen `expected_seq`, for the
    /// stale-seq refusal tests.
    pub fn override_vault_name_with_seq(
        &mut self,
        admin: &Keypair,
        vault_idx: u32,
        expected_seq: u64,
        name: &str,
        lock: bool,
    ) -> Result<TransactionMetadata, String> {
        let ix = Instruction::new_with_bytes(
            PROGRAM_ID,
            &OverrideVaultNameIx {
                vault_idx,
                expected_seq,
                name: name.to_owned(),
                lock,
            }
            .data(),
            vec![
                AccountMeta::new_readonly(admin.pubkey(), true),
                AccountMeta::new_readonly(self.registry, false),
                AccountMeta::new(self.market, false),
                AccountMeta::new_readonly(event_authority(), false),
                AccountMeta::new_readonly(PROGRAM_ID, false),
            ],
        );
        send_ixn_meta(&mut self.svm, admin, ix)
    }

    /// `force_withdraw_depositor` — admin drains `owner`'s full position
    /// and closes their PDA, refunding its rent to `owner`. The admin
    /// pays for the owner's payout ATAs if `init_if_needed` allocates
    /// them — here they already exist (the depositor was funded).
    pub fn force_withdraw_depositor(
        &mut self,
        admin: &Keypair,
        vault_idx: u32,
        owner: &Pubkey,
    ) -> Result<(), String> {
        self.force_withdraw_depositor_meta(admin, vault_idx, owner)
            .map(|_| ())
    }

    /// Like [`Self::force_withdraw_depositor`] but yields the transaction
    /// metadata so a test can decode the emitted events.
    pub fn force_withdraw_depositor_meta(
        &mut self,
        admin: &Keypair,
        vault_idx: u32,
        owner: &Pubkey,
    ) -> Result<TransactionMetadata, String> {
        let (vd, _) = vault_depositor_pda(&self.market, vault_idx, owner);
        let ix = Instruction::new_with_bytes(
            PROGRAM_ID,
            &ForceWithdrawDepositorIx { vault_idx }.data(),
            vec![
                AccountMeta::new(admin.pubkey(), true),
                AccountMeta::new_readonly(self.registry, false),
                AccountMeta::new(self.market, false),
                AccountMeta::new(*owner, false),
                AccountMeta::new(vd, false),
                AccountMeta::new_readonly(self.base_mint, false),
                AccountMeta::new_readonly(self.quote_mint, false),
                AccountMeta::new_readonly(self.base_token_program, false),
                AccountMeta::new_readonly(self.quote_token_program, false),
                AccountMeta::new(self.base_ata(owner), false),
                AccountMeta::new(self.quote_ata(owner), false),
                AccountMeta::new(self.base_treasury, false),
                AccountMeta::new(self.quote_treasury, false),
                AccountMeta::new_readonly(ATA_PROGRAM_ID, false),
                AccountMeta::new_readonly(System::id(), false),
                AccountMeta::new_readonly(event_authority(), false),
                AccountMeta::new_readonly(PROGRAM_ID, false),
            ],
        );
        send_ixn_meta(&mut self.svm, admin, ix)
    }

    /// `force_withdraw_leader` — admin drains the vault's leader stake to
    /// the leader's ATAs. On full drain the sector reclaims to the free
    /// DLL.
    pub fn force_withdraw_leader(
        &mut self,
        admin: &Keypair,
        vault_idx: u32,
        leader: &Pubkey,
    ) -> Result<(), String> {
        self.force_withdraw_leader_meta(admin, vault_idx, leader)
            .map(|_| ())
    }

    /// Like [`Self::force_withdraw_leader`] but yields the transaction
    /// metadata so a test can decode the emitted events.
    pub fn force_withdraw_leader_meta(
        &mut self,
        admin: &Keypair,
        vault_idx: u32,
        leader: &Pubkey,
    ) -> Result<TransactionMetadata, String> {
        let ix = Instruction::new_with_bytes(
            PROGRAM_ID,
            &ForceWithdrawLeaderIx { vault_idx }.data(),
            vec![
                AccountMeta::new(admin.pubkey(), true),
                AccountMeta::new_readonly(self.registry, false),
                AccountMeta::new(self.market, false),
                AccountMeta::new_readonly(*leader, false),
                AccountMeta::new_readonly(self.base_mint, false),
                AccountMeta::new_readonly(self.quote_mint, false),
                AccountMeta::new_readonly(self.base_token_program, false),
                AccountMeta::new_readonly(self.quote_token_program, false),
                AccountMeta::new(self.base_ata(leader), false),
                AccountMeta::new(self.quote_ata(leader), false),
                AccountMeta::new(self.base_treasury, false),
                AccountMeta::new(self.quote_treasury, false),
                AccountMeta::new_readonly(ATA_PROGRAM_ID, false),
                AccountMeta::new_readonly(System::id(), false),
                AccountMeta::new_readonly(event_authority(), false),
                AccountMeta::new_readonly(PROGRAM_ID, false),
            ],
        );
        send_ixn_meta(&mut self.svm, admin, ix)
    }

    /// `close_market_treasury` — close one market treasury ATA, draining
    /// any remaining tokens to the **admin's own ATA** for `mint` (created
    /// on demand) and sending the rent to `rent_recipient`. `mint` selects
    /// the leg; `treasury` is that leg's treasury ATA.
    ///
    /// The implicit recipient keeps the zero-balance teardown cases —
    /// the majority — free of a recipient they don't care about. Use
    /// [`Self::close_market_treasury_to`] where the drain itself is what's
    /// under test.
    pub fn close_market_treasury(
        &mut self,
        admin: &Keypair,
        mint: &Pubkey,
        treasury: &Pubkey,
        rent_recipient: &Pubkey,
    ) -> Result<(), String> {
        let token_recipient = self.create_ata_for(&admin.pubkey(), mint, &SPL_TOKEN_PROGRAM_ID);
        self.close_market_treasury_to(admin, mint, treasury, &token_recipient, rent_recipient)
    }

    /// Like [`Self::close_market_treasury`] but with an explicit
    /// `token_recipient` — the token account the treasury's remaining
    /// balance (accrued taker fee, unsolicited transfers) is drained to
    /// immediately before the close.
    pub fn close_market_treasury_to(
        &mut self,
        admin: &Keypair,
        mint: &Pubkey,
        treasury: &Pubkey,
        token_recipient: &Pubkey,
        rent_recipient: &Pubkey,
    ) -> Result<(), String> {
        self.close_market_treasury_meta(admin, mint, treasury, token_recipient, rent_recipient)
            .map(|_| ())
    }

    /// Like [`Self::close_market_treasury_to`] but yields the transaction
    /// metadata so a test can decode the emitted `CloseMarketTreasuryEvent`
    /// — the only on-chain record of where the leg's accrued taker fee went,
    /// since the market account is destroyed moments later.
    pub fn close_market_treasury_meta(
        &mut self,
        admin: &Keypair,
        mint: &Pubkey,
        treasury: &Pubkey,
        token_recipient: &Pubkey,
        rent_recipient: &Pubkey,
    ) -> Result<TransactionMetadata, String> {
        let ix = Instruction::new_with_bytes(
            PROGRAM_ID,
            &CloseMarketTreasuryIx {}.data(),
            vec![
                AccountMeta::new_readonly(admin.pubkey(), true),
                AccountMeta::new_readonly(self.registry, false),
                AccountMeta::new(self.market, false),
                AccountMeta::new_readonly(*mint, false),
                AccountMeta::new_readonly(SPL_TOKEN_PROGRAM_ID, false),
                AccountMeta::new(*treasury, false),
                AccountMeta::new(*token_recipient, false),
                AccountMeta::new(*rent_recipient, false),
                AccountMeta::new_readonly(event_authority(), false),
                AccountMeta::new_readonly(PROGRAM_ID, false),
            ],
        );
        send_ixn_meta(&mut self.svm, admin, ix)
    }

    /// `close_market` — close the market PDA + vault slab, refunding rent
    /// to `rent_recipient` and decrementing `registry.market_count`.
    pub fn close_market(&mut self, admin: &Keypair, rent_recipient: &Pubkey) -> Result<(), String> {
        let ix = Instruction::new_with_bytes(
            PROGRAM_ID,
            &CloseMarketIx {}.data(),
            vec![
                AccountMeta::new_readonly(admin.pubkey(), true),
                AccountMeta::new(self.registry, false),
                AccountMeta::new(self.market, false),
                AccountMeta::new_readonly(self.base_treasury, false),
                AccountMeta::new_readonly(self.quote_treasury, false),
                AccountMeta::new(*rent_recipient, false),
            ],
        );
        send_ixn(&mut self.svm, admin, ix)
    }

    /// `close_registry_fee_vault` — close the bootstrap default registry
    /// fee ATA, refunding rent to `rent_recipient`.
    pub fn close_registry_fee_vault(
        &mut self,
        admin: &Keypair,
        rent_recipient: &Pubkey,
    ) -> Result<(), String> {
        let fee_mint = self.fee_mint;
        self.close_registry_fee_vault_for(admin, &fee_mint, &SPL_TOKEN_PROGRAM_ID, rent_recipient)
    }

    /// Like [`Self::close_registry_fee_vault`] but closes the fee ATA for
    /// an explicit `(fee_mint, fee_token_program)` — the teardown sweep
    /// case, where a market re-pointed via `set_market_fee_config` leaves
    /// a second registry fee ATA to reclaim beyond the bootstrap default.
    pub fn close_registry_fee_vault_for(
        &mut self,
        admin: &Keypair,
        fee_mint: &Pubkey,
        fee_token_program: &Pubkey,
        rent_recipient: &Pubkey,
    ) -> Result<(), String> {
        // Derive the recipient under the vault's own token program: a
        // Token-2022 fee mint's ATA sits at a different address than the
        // classic-SPL derivation, and the close would fail on an account
        // that was never created.
        let token_recipient = self.create_ata_for(&admin.pubkey(), fee_mint, fee_token_program);
        self.close_registry_fee_vault_to(
            admin,
            fee_mint,
            fee_token_program,
            &token_recipient,
            rent_recipient,
        )
    }

    /// Like [`Self::close_registry_fee_vault_for`] but with an explicit
    /// `token_recipient` — the token account the vault's collected
    /// market-creation fees are drained to immediately before the close.
    pub fn close_registry_fee_vault_to(
        &mut self,
        admin: &Keypair,
        fee_mint: &Pubkey,
        fee_token_program: &Pubkey,
        token_recipient: &Pubkey,
        rent_recipient: &Pubkey,
    ) -> Result<(), String> {
        self.close_registry_fee_vault_meta(
            admin,
            fee_mint,
            fee_token_program,
            token_recipient,
            rent_recipient,
        )
        .map(|_| ())
    }

    /// Like [`Self::close_registry_fee_vault_to`] but yields the
    /// transaction metadata so a test can decode the emitted
    /// `CloseRegistryFeeVaultEvent` — the only on-chain record of where the
    /// vault's collected market-creation fees went.
    pub fn close_registry_fee_vault_meta(
        &mut self,
        admin: &Keypair,
        fee_mint: &Pubkey,
        fee_token_program: &Pubkey,
        token_recipient: &Pubkey,
        rent_recipient: &Pubkey,
    ) -> Result<TransactionMetadata, String> {
        let fee_vault = associated_token_address(&self.registry, fee_mint, fee_token_program);
        let ix = Instruction::new_with_bytes(
            PROGRAM_ID,
            &CloseRegistryFeeVaultIx {}.data(),
            vec![
                AccountMeta::new_readonly(admin.pubkey(), true),
                AccountMeta::new_readonly(self.registry, false),
                AccountMeta::new_readonly(*fee_mint, false),
                AccountMeta::new_readonly(*fee_token_program, false),
                AccountMeta::new(fee_vault, false),
                AccountMeta::new(*token_recipient, false),
                AccountMeta::new(*rent_recipient, false),
                AccountMeta::new_readonly(event_authority(), false),
                AccountMeta::new_readonly(PROGRAM_ID, false),
            ],
        );
        send_ixn_meta(&mut self.svm, admin, ix)
    }

    /// `close_registry` — close the registry PDA, refunding rent to
    /// `rent_recipient`.
    pub fn close_registry(
        &mut self,
        admin: &Keypair,
        rent_recipient: &Pubkey,
    ) -> Result<(), String> {
        let ix = Instruction::new_with_bytes(
            PROGRAM_ID,
            &CloseRegistryIx {}.data(),
            vec![
                AccountMeta::new_readonly(admin.pubkey(), true),
                AccountMeta::new(self.registry, false),
                AccountMeta::new(*rent_recipient, false),
            ],
        );
        send_ixn(&mut self.svm, admin, ix)
    }

    // ── account-data readers ─────────────────────────────────────────

    pub fn token_balance(&self, ata: &Pubkey) -> u64 {
        read_token_balance(&self.svm, ata)
    }

    /// `Some(balance)` when the token account is initialized, `None` when it
    /// does not exist yet. Unlike [`Self::token_balance`] this never panics,
    /// which is the point: a platform-fee destination legitimately does not
    /// exist before the first fee-bearing swap creates it, so a test needs to
    /// distinguish "absent" from "present and zero".
    pub fn maybe_token_balance(&self, ata: &Pubkey) -> Option<u64> {
        let acct = self.svm.get_account(ata)?;
        // A `get_account` on a never-created address can come back as an
        // empty system-owned stub rather than `None`, so treat anything too
        // short to hold the SPL amount field as absent.
        if acct.data.len() < 72 {
            return None;
        }
        Some(u64::from_le_bytes(acct.data[64..72].try_into().unwrap()))
    }

    /// The **unattributed residual** each treasury holds, per leg:
    /// `treasury.amount − Σ vault.<leg>_atoms − accrued_<leg>_fee_atoms`,
    /// i.e. exactly what `sweep_residual` would pay out. Panics if either
    /// leg is *under*-funded, which is the solvency bug the custody
    /// invariant exists to catch.
    ///
    /// The accrued term is what makes this worth a helper rather than an
    /// inline subtraction. A test that checks only `treasury − Σ vault`
    /// reads zero on a market with no taker fee and reads the protocol
    /// revenue the moment one is set, which looks like a residual in
    /// whatever the test was actually exercising.
    ///
    /// Sums every sector in the slab, active and tombstoned alike, since
    /// custody spans both.
    pub fn treasury_residual(&self) -> (u64, u64) {
        let acct = self.svm.get_account(&self.market).expect("market");
        let header = bytemuck::pod_read_unaligned::<MarketHeader>(
            &acct.data[8..8 + core::mem::size_of::<MarketHeader>()],
        );
        // The slab's `u32` length sits immediately after the header.
        let len_at = 8 + core::mem::size_of::<MarketHeader>();
        let sectors = u32::from_le_bytes(acct.data[len_at..len_at + 4].try_into().unwrap());
        let (mut base_sum, mut quote_sum) = (0u64, 0u64);
        for i in 0..sectors {
            let v = self.vault(i);
            base_sum += v.base_atoms.get();
            quote_sum += v.quote_atoms.get();
        }
        let base_claimed = base_sum + header.accrued_base_fee_atoms.get();
        let quote_claimed = quote_sum + header.accrued_quote_fee_atoms.get();
        let base_held = self.token_balance(&self.base_treasury);
        let quote_held = self.token_balance(&self.quote_treasury);
        assert!(
            base_held >= base_claimed,
            "base treasury {base_held} < Σ vault.base_atoms + accrued_base_fee_atoms \
             {base_claimed} — treasury cannot cover its claims"
        );
        assert!(
            quote_held >= quote_claimed,
            "quote treasury {quote_held} < Σ vault.quote_atoms + accrued_quote_fee_atoms \
             {quote_claimed} — treasury cannot cover its claims"
        );
        (base_held - base_claimed, quote_held - quote_claimed)
    }

    /// Assert the treasury custody invariant on **both** legs:
    /// `treasury.amount >= Σ vault.<leg>_atoms + accrued_<leg>_fee_atoms`,
    /// with the slack equal to `(base, quote)`.
    ///
    /// The invariant is an inequality rather than an equality because the
    /// treasury is an ordinary token account anyone may transfer into, and
    /// because an exact-in take deliberately leaves the input the levels
    /// could not price there as unattributed residual. Both land in the
    /// same bucket, which is the one `sweep_residual` collects — so a test
    /// that knows what its swaps should have left over pins it here rather
    /// than tolerating any gap at all.
    pub fn assert_treasury_residual(&self, base: u64, quote: u64) {
        assert_eq!(
            self.treasury_residual(),
            (base, quote),
            "unattributed treasury residual (base, quote) not as expected"
        );
    }

    /// The common case of [`Self::assert_treasury_residual`]: every atom in
    /// both treasuries is claimed by a vault or an accrued-fee counter.
    pub fn assert_treasury_invariant(&self) {
        self.assert_treasury_residual(0, 0);
    }

    /// `registry.market_count` — the live-market witness `close_registry`
    /// gates on.
    pub fn registry_market_count(&self) -> u32 {
        let acct = self.svm.get_account(&self.registry).expect("registry");
        bytemuck::pod_read_unaligned::<RegistryHeader>(
            &acct.data[8..8 + core::mem::size_of::<RegistryHeader>()],
        )
        .market_count
        .get()
    }

    /// Full [`RegistryHeader`] — for asserting the stamped defaults
    /// (`default_taker_fee`, `default_min_leader_share`) after a
    /// `set_registry_defaults` call.
    pub fn registry_header(&self) -> RegistryHeader {
        let acct = self.svm.get_account(&self.registry).expect("registry");
        bytemuck::pod_read_unaligned::<RegistryHeader>(
            &acct.data[8..8 + core::mem::size_of::<RegistryHeader>()],
        )
    }

    pub fn market_header(&self) -> MarketHeader {
        read_market_header(&self.svm, &self.market)
    }

    /// The sector's current `Vault::seq` — the pin every honest
    /// seq-pinned admin setter sends. An out-of-range sector reads `0`,
    /// leaving the program's own bounds check to refuse it.
    pub fn sector_seq(&self, sector_idx: u32) -> u64 {
        let acct = self.svm.get_account(&self.market).expect("market");
        let off = vault_byte_offset(sector_idx);
        acct.data
            .get(off..off + core::mem::size_of::<Vault>())
            .map_or(0, |b| bytemuck::pod_read_unaligned::<Vault>(b).seq.get())
    }

    pub fn vault(&self, sector_idx: u32) -> Vault {
        let acct = self.svm.get_account(&self.market).expect("market");
        let off = vault_byte_offset(sector_idx);
        let v = bytemuck::pod_read_unaligned::<Vault>(
            &acct.data[off..off + core::mem::size_of::<Vault>()],
        );
        // The reserve is always zero: no handler writes it, so a nonzero
        // byte means a write overran its field. Checked on every read so
        // each test that inspects a vault pins the invariant for free.
        assert!(
            v._reserved.iter().all(|&b| b == 0),
            "vault {sector_idx} reserve is nonzero"
        );
        v
    }

    /// The market account's whole data region. Field accessors above cover
    /// the usual assertions; this is for the Rust↔ASM parity tests, which
    /// compare *everything* the two builds wrote — so a stray byte outside
    /// the field under test can't slip through.
    pub fn market_data(&self) -> Vec<u8> {
        self.svm
            .get_account(&self.market)
            .expect("market")
            .data
            .clone()
    }

    /// `Some(header)` if the outside-depositor PDA exists (i.e. was
    /// init'd and not yet closed), else `None`.
    pub fn vault_depositor(&self, vault_idx: u32, owner: &Pubkey) -> Option<VaultDepositorHeader> {
        let (vd, _) = vault_depositor_pda(&self.market, vault_idx, owner);
        let acct = self.svm.get_account(&vd)?;
        if acct.data.len() < 8 + core::mem::size_of::<VaultDepositorHeader>() {
            return None;
        }
        Some(bytemuck::pod_read_unaligned::<VaultDepositorHeader>(
            &acct.data[8..8 + core::mem::size_of::<VaultDepositorHeader>()],
        ))
    }

    // ── state pokes (no admin ix exists yet) ─────────────────────────

    /// Overwrite raw bytes inside vault `sector_idx` at
    /// `offset_of!(Vault, <field>)` and reinstall the account.
    fn poke_vault_bytes(&mut self, sector_idx: u32, field_offset: usize, bytes: &[u8]) {
        let mut acct = self.svm.get_account(&self.market).expect("market");
        let off = vault_byte_offset(sector_idx) + field_offset;
        acct.data[off..off + bytes.len()].copy_from_slice(bytes);
        self.svm.set_account(self.market, acct).expect("set market");
    }

    /// Overwrite `Vault.profile.{asks,bids}[level].size_bps` for vault
    /// `sector_idx` (`is_ask` selects the side) to drive the matcher's
    /// match-time per-side skip: at flush the engine throws out a side whose
    /// `Σ size_bps > BPS` (zeroing its `remaining`) rather than aborting the
    /// take, and the simulator mirrors that by skipping the vault's side.
    /// `set_liquidity_profile` stores an over-cap ladder too (the write-time
    /// reject is gone), but this poke sets one level without rebuilding the
    /// whole ladder — and without the nonce bump and re-armed `FLUSH_BIT` a
    /// real quote-write would bring.
    pub fn poke_level_size_bps(
        &mut self,
        sector_idx: u32,
        is_ask: bool,
        level: usize,
        size_bps: u16,
    ) {
        let side_off = if is_ask {
            core::mem::offset_of!(LiquidityProfile, asks)
        } else {
            core::mem::offset_of!(LiquidityProfile, bids)
        };
        let field_offset = core::mem::offset_of!(Vault, profile)
            + side_off
            + level * core::mem::size_of::<Level>()
            + core::mem::offset_of!(Level, size_bps);
        self.poke_vault_bytes(sector_idx, field_offset, &size_bps.to_le_bytes());
    }

    /// Overwrite `Vault.next` (the active-DLL forward pointer) for vault
    /// `sector_idx`. The list ops keep `next` acyclic and in-bounds, so a
    /// cyclic (e.g. self-referential) or out-of-range pointer is only
    /// reachable by poking corrupt bytes — the way to drive the matcher's
    /// `CorruptVaultList` walk guard and the simulator's empty-quote
    /// mirror.
    pub fn poke_vault_next(&mut self, sector_idx: u32, next: u32) {
        self.poke_vault_bytes(
            sector_idx,
            core::mem::offset_of!(Vault, next),
            &next.to_le_bytes(),
        );
    }

    /// Zero a vault's `leader` (the free-list emptiness marker) so a
    /// live, in-range sector reads as empty — how a test reaches the
    /// `VaultEmpty` rejection branch. The honest way to a
    /// `leader == default` sector is `CloseVault` → full drain →
    /// `reclaim_sector` (which zeroes `leader` and returns the sector to
    /// the free DLL); no single instruction leaves a live-indexed sector
    /// reading empty. That close + drain + reclaim plumbing is heavier
    /// than a rejection test needs, so this poke is a deliberate shortcut.
    pub fn poke_leader_empty(&mut self, sector_idx: u32) {
        self.poke_vault_bytes(sector_idx, core::mem::offset_of!(Vault, leader), &[0u8; 32]);
    }

    /// Set `Vault.hwm` (value-per-share high-water mark, Q32.32) directly.
    /// Dropping it below the live value-per-share is how a test arms a
    /// `Realize` perf-fee accrual without plumbing a profitable swap —
    /// HWM lagging behind NAV is exactly the condition `realize_in_place`
    /// accrues on.
    pub fn poke_hwm(&mut self, sector_idx: u32, hwm: u64) {
        self.poke_vault_bytes(
            sector_idx,
            core::mem::offset_of!(Vault, hwm),
            &hwm.to_le_bytes(),
        );
    }

    /// Set `Vault.base_atoms` (pooled base inventory) directly.
    ///
    /// The honest way to a non-zero balance is a deposit, with its mints,
    /// ATAs and token CPI. The Rust↔ASM parity footprint tests need only
    /// that the field is **not zero** before they snapshot, and nothing on
    /// the quote-write path reads it, so the poked value does not have to
    /// be consistent with the vault's share accounting.
    ///
    /// Why they need it: `base_atoms` begins at exactly the upper bound of
    /// the fused `quote_slot`/`quote_unix` store, so it is the first field
    /// a widened or overlapping store would run into. A byte diff can only
    /// see a change *away* from the stored value, so on a fresh vault —
    /// where this field is zero — a clobber to zero moves no byte and the
    /// diff proves nothing. Seeding it non-zero is what gives that
    /// assertion teeth.
    pub fn poke_base_atoms(&mut self, sector_idx: u32, base_atoms: u64) {
        self.poke_vault_bytes(
            sector_idx,
            core::mem::offset_of!(Vault, base_atoms),
            &base_atoms.to_le_bytes(),
        );
    }

    /// Raise vault `sector_idx`'s inventory to `atoms` on each leg, minting
    /// the difference into the treasuries so later payouts stay backed.
    /// Share counts and the mark do not move, so this is a gain in value per
    /// share of any size, without the trades that would earn it.
    pub fn raise_inventory(&mut self, sector_idx: u32, atoms: u64) {
        let v = self.vault(sector_idx);
        let base_gain = atoms - v.base_atoms.get();
        let quote_gain = atoms - v.quote_atoms.get();
        let (base_treasury, quote_treasury) = (self.base_treasury, self.quote_treasury);
        self.mint_leg(true, &base_treasury, base_gain);
        self.mint_leg(false, &quote_treasury, quote_gain);
        self.poke_base_atoms(sector_idx, atoms);
        self.poke_vault_bytes(
            sector_idx,
            core::mem::offset_of!(Vault, quote_atoms),
            &atoms.to_le_bytes(),
        );
    }

    /// Set `MarketHeader.nonce` directly. The nonce only advances one
    /// per quote/fill through normal instructions, so it can't reach
    /// `u64::MAX` in a test the honest way — poke it to drive the
    /// per-leg `checked_add(1)` overflow branch in `swap`.
    pub fn poke_nonce(&mut self, nonce: u64) {
        let mut acct = self.svm.get_account(&self.market).expect("market");
        let off = 8 + core::mem::offset_of!(MarketHeader, nonce);
        acct.data[off..off + 8].copy_from_slice(&nonce.to_le_bytes());
        self.svm.set_account(self.market, acct).expect("set market");
    }

    /// Set `RegistryHeader.max_vaults_per_market`. `init` stamps the
    /// default of ten and no instruction retunes it, so a measurement of
    /// a book past ten active vaults (the heap headroom pins in
    /// `tests/flip.rs`) raises it here.
    pub fn poke_max_vaults_per_market(&mut self, cap: u8) {
        let mut acct = self.svm.get_account(&self.registry).expect("registry");
        acct.data[8 + core::mem::offset_of!(RegistryHeader, max_vaults_per_market)] = cap;
        self.svm
            .set_account(self.registry, acct)
            .expect("set registry");
    }
}
