//! Compute readings outside the take path: one per program instruction,
//! each pinned under a ceiling, and the cold paths that scan the market's
//! slab measured as the slab grows. The take path's own worst cases live in
//! `tests/flip.rs`.
//!
//! Every reading is the same on every run: the fixture's keys are fixed by
//! the test's name ([`common::test_keypair`]), so no handler's canonical
//! bump search moves between runs.

mod common;

use anchor_lang::{programs::System, Discriminator, Id, InstructionData};
use anchor_v2_testing::{Keypair, Signer};
use common::fixture::{registry_pda, simple_profile, Fixture};
use common::{PROGRAM_ID, SPL_TOKEN_PROGRAM_ID};
use dropset::{instruction as ix, Price};
use solana_instruction::{AccountMeta, Instruction};

const SEED_BASE: u64 = 1_000_000;
const SEED_QUOTE: u64 = 1_085_000;
const BUY: u8 = 0;
const SELL: u8 = 1;

/// Each instruction's ceiling, over what it measured on the lifecycle in
/// [`every_instruction_fits_its_compute_ceiling`] (the costliest reading
/// where it runs more than once). Each sits about a tenth over its reading,
/// rounded up to the next thousand, so a regression of that size fails
/// here and a re-measured improvement lowers the ceiling by hand.
const CEILINGS: &[(&str, &[u8], u64)] = &[
    ("init", ix::Init::DISCRIMINATOR, 32_000),
    ("add_admin", ix::AddAdmin::DISCRIMINATOR, 3_000),
    ("remove_admin", ix::RemoveAdmin::DISCRIMINATOR, 2_000),
    ("create_market", ix::CreateMarket::DISCRIMINATOR, 57_000),
    ("create_vault", ix::CreateVault::DISCRIMINATOR, 15_000),
    (
        "set_reference_price",
        ix::SetReferencePrice::DISCRIMINATOR,
        1_000,
    ),
    (
        "set_liquidity_profile",
        ix::SetLiquidityProfile::DISCRIMINATOR,
        1_000,
    ),
    ("deposit_leader", ix::DepositLeader::DISCRIMINATOR, 41_000),
    (
        "set_allow_outside_depositors",
        ix::SetAllowOutsideDepositors::DISCRIMINATOR,
        1_000,
    ),
    (
        "set_outside_deposits_approved",
        ix::SetOutsideDepositsApproved::DISCRIMINATOR,
        1_000,
    ),
    ("deposit", ix::Deposit::DISCRIMINATOR, 56_000),
    ("swap", ix::Swap::DISCRIMINATOR, 42_000),
    ("swap_exact_in", ix::SwapExactIn::DISCRIMINATOR, 32_000),
    ("withdraw", ix::Withdraw::DISCRIMINATOR, 51_000),
    ("withdraw_leader", ix::WithdrawLeader::DISCRIMINATOR, 41_000),
    (
        "set_perf_fee_rate",
        ix::SetPerfFeeRate::DISCRIMINATOR,
        11_000,
    ),
    (
        "set_quote_authority",
        ix::SetQuoteAuthority::DISCRIMINATOR,
        7_000,
    ),
    ("set_vault_name", ix::SetVaultName::DISCRIMINATOR, 8_000),
    (
        "override_vault_name",
        ix::OverrideVaultName::DISCRIMINATOR,
        10_000,
    ),
    (
        "set_min_leader_share",
        ix::SetMinLeaderShare::DISCRIMINATOR,
        7_000,
    ),
    ("set_leader", ix::SetLeader::DISCRIMINATOR, 8_000),
    ("set_taker_fee", ix::SetTakerFee::DISCRIMINATOR, 7_000),
    (
        "set_max_platform_fee",
        ix::SetMaxPlatformFee::DISCRIMINATOR,
        7_000,
    ),
    (
        "set_market_fee_config",
        ix::SetMarketFeeConfig::DISCRIMINATOR,
        13_000,
    ),
    (
        "set_registry_defaults",
        ix::SetRegistryDefaults::DISCRIMINATOR,
        7_000,
    ),
    (
        "set_max_vaults_per_market",
        ix::SetMaxVaultsPerMarket::DISCRIMINATOR,
        7_000,
    ),
    (
        "set_default_fee_config",
        ix::SetDefaultFeeConfig::DISCRIMINATOR,
        11_000,
    ),
    ("sweep_residual", ix::SweepResidual::DISCRIMINATOR, 18_000),
    ("close_vault", ix::CloseVault::DISCRIMINATOR, 8_000),
    ("freeze_vault", ix::FreezeVault::DISCRIMINATOR, 8_000),
    (
        "force_withdraw_depositor",
        ix::ForceWithdrawDepositor::DISCRIMINATOR,
        47_000,
    ),
    (
        "force_withdraw_leader",
        ix::ForceWithdrawLeader::DISCRIMINATOR,
        86_000,
    ),
    (
        "close_market_treasury",
        ix::CloseMarketTreasury::DISCRIMINATOR,
        25_000,
    ),
    ("close_market", ix::CloseMarket::DISCRIMINATOR, 2_000),
    (
        "close_registry_fee_vault",
        ix::CloseRegistryFeeVault::DISCRIMINATOR,
        18_000,
    ),
    ("close_registry", ix::CloseRegistry::DISCRIMINATOR, 1_000),
];

/// Seed one vault through its leader: reference price, a one-level
/// profile and the seeding deposit.
fn bring_live(f: &mut Fixture, leader: &Keypair, sector: u32) {
    let px = Price::encode(10_850_000, 0).unwrap().as_u32();
    f.set_reference_price(leader, sector, px, 0).expect("ref");
    f.set_liquidity_profile(leader, sector, simple_profile(5_000, 10_000, u32::MAX))
        .expect("profile");
    f.deposit_leader_as(leader, sector, SEED_BASE, SEED_QUOTE, SEED_BASE, SEED_QUOTE)
        .expect("seed");
}

/// Every instruction in the program, landed once or more on one market's
/// whole life from `init` to `close_registry`, then read off the senders'
/// log: each must have a reading, and its costliest must sit under its
/// ceiling.
#[test]
fn every_instruction_fits_its_compute_ceiling() {
    let mut f = Fixture::bootstrap();
    let admin = f.authority.insecure_clone();
    let leader = f.funded_keypair(10 * common::SIGNER_FUNDING_LAMPORTS);
    f.create_vault(0, leader.pubkey(), false, leader.pubkey())
        .expect("create_vault");
    bring_live(&mut f, &leader, 0);
    f.set_allow_outside_depositors(&leader, 0, true)
        .expect("allow outside");
    f.set_outside_deposits_approved(&admin, 0, true)
        .expect("approve");
    let alice = f.funded_depositor(200_000, 200_000);
    f.deposit(&alice, 0, 50_000, 0, 200_000, 200_000)
        .expect("outside deposit");

    let taker = f.funded_depositor(200_000, 200_000);
    f.swap_meta(&taker, BUY, 100_000, Price::INFINITY.as_u32(), 1)
        .expect("swap");
    f.swap_exact_in_meta(&taker, SELL, 50_000, Price::ZERO.as_u32())
        .expect("swap_exact_in");

    let alice_shares = f.vault_depositor(0, &alice.pubkey()).unwrap().shares.get();
    f.withdraw(&alice, 0, alice_shares / 2, 0, 0)
        .expect("withdraw");
    let leader_shares = f.vault(0).leader_shares.get();
    f.withdraw_leader_as(&leader, 0, leader_shares / 10, 0, 0)
        .expect("withdraw_leader");

    f.set_perf_fee_rate(&leader, 0, 50_000).expect("perf fee");
    f.set_quote_authority(&leader, 0, alice.pubkey())
        .expect("quote authority");
    f.set_vault_name_meta(&leader, 0, "alpha").expect("rename");
    f.override_vault_name_meta(&admin, 0, "beta", false)
        .expect("override name");
    f.set_min_leader_share(&admin, 0, 60_000)
        .expect("min leader share");
    let next = f.funded_keypair(10 * common::SIGNER_FUNDING_LAMPORTS);
    f.set_leader(&leader, &next, 0).expect("set_leader");

    let fee_mint = f.fee_mint;
    f.set_taker_fee(&admin, 7).expect("taker fee");
    f.set_max_platform_fee(&admin, 100)
        .expect("max platform fee");
    f.set_market_fee_config(&admin, &fee_mint, &SPL_TOKEN_PROGRAM_ID, 42_000)
        .expect("market fee config");
    f.set_registry_defaults(&admin, Some(5), None, None)
        .expect("registry defaults");
    f.set_max_vaults_per_market(&admin, 10)
        .expect("max vaults per market");
    f.set_default_fee_config(&admin, &fee_mint, &SPL_TOKEN_PROGRAM_ID, 99_000)
        .expect("default fee config");
    let second_admin = common::test_keypair().pubkey();
    let add = Instruction::new_with_bytes(
        PROGRAM_ID,
        &ix::AddAdmin {
            new_admin: second_admin,
        }
        .data(),
        vec![
            AccountMeta::new(admin.pubkey(), true),
            AccountMeta::new(registry_pda(), false),
            AccountMeta::new_readonly(System::id(), false),
        ],
    );
    f.send_ix(&admin, add).expect("add_admin");
    let remove = Instruction::new_with_bytes(
        PROGRAM_ID,
        &ix::RemoveAdmin {
            target: second_admin,
        }
        .data(),
        vec![
            AccountMeta::new(admin.pubkey(), true),
            AccountMeta::new(registry_pda(), false),
        ],
    );
    f.send_ix(&admin, remove).expect("remove_admin");
    let (admin_base, _) = f.create_atas(&admin.pubkey());
    let (base_mint, base_treasury) = (f.base_mint, f.base_treasury);
    f.sweep_residual(&admin, &base_mint, &base_treasury, &admin_base)
        .expect("sweep");

    // A second vault to tombstone and drain, since the first is wound down
    // by the admin path below.
    let closer = f.funded_keypair(10 * common::SIGNER_FUNDING_LAMPORTS);
    f.create_vault(0, closer.pubkey(), false, closer.pubkey())
        .expect("second vault");
    bring_live(&mut f, &closer, 1);
    f.close_vault(&closer, 1).expect("close_vault");
    let closer_shares = f.vault(1).leader_shares.get();
    f.withdraw_leader_as(&closer, 1, closer_shares, 0, 0)
        .expect("drain the tombstone");

    f.freeze_vault(&admin, 0).expect("freeze");
    f.force_withdraw_depositor(&admin, 0, &alice.pubkey())
        .expect("force depositor");
    f.force_withdraw_leader(&admin, 0, &next.pubkey())
        .expect("force leader");
    let rr = f.funded_keypair(common::SIGNER_FUNDING_LAMPORTS).pubkey();
    let quote_mint = f.quote_mint;
    let quote_treasury = f.quote_treasury;
    f.close_market_treasury(&admin, &base_mint, &base_treasury, &rr)
        .expect("close base treasury");
    f.close_market_treasury(&admin, &quote_mint, &quote_treasury, &rr)
        .expect("close quote treasury");
    f.close_market(&admin, &rr).expect("close market");
    f.close_registry_fee_vault(&admin, &rr)
        .expect("close fee vault");
    f.close_registry(&admin, &rr).expect("close registry");

    let log = common::take_cu_log();
    let mut over = Vec::new();
    println!("instruction                     CU  ceiling");
    for &(name, discriminator, ceiling) in CEILINGS {
        let cu = log
            .iter()
            .filter(|(d, _)| d.starts_with(discriminator))
            .map(|&(_, cu)| cu)
            .max()
            .unwrap_or_else(|| panic!("{name} never ran"));
        println!("{name:<30}{cu:>7}{ceiling:>9}");
        if cu > ceiling {
            over.push(format!("{name}: {cu} CU over its {ceiling} ceiling"));
        }
    }
    let unlisted = log
        .iter()
        .filter(|(d, _)| !CEILINGS.iter().any(|(_, c, _)| d.starts_with(c)))
        .count();
    assert_eq!(
        unlisted, 0,
        "an instruction ran that the table does not list"
    );
    // The table names every instruction the IDL does, so a new instruction
    // fails here until it is added to the lifecycle and given a ceiling.
    let idl: serde_json::Value = serde_json::from_str(
        &std::fs::read_to_string(concat!(
            env!("CARGO_MANIFEST_DIR"),
            "/../../sdk/idl/dropset.json"
        ))
        .expect("the committed IDL"),
    )
    .expect("IDL JSON");
    let mut in_idl: Vec<&str> = idl["instructions"]
        .as_array()
        .expect("an instructions array")
        .iter()
        .map(|i| i["name"].as_str().expect("an instruction name"))
        .collect();
    let mut in_table: Vec<&str> = CEILINGS.iter().map(|&(name, _, _)| name).collect();
    in_idl.sort_unstable();
    in_table.sort_unstable();
    assert_eq!(
        in_table, in_idl,
        "the table and the IDL list different instructions"
    );
    // The log is matched by discriminator prefix, so no discriminator may
    // be a prefix of another's, or one reading could land on two rows.
    for (a, da, _) in CEILINGS {
        for (b, db, _) in CEILINGS {
            assert!(
                a == b || !db.starts_with(da),
                "{a}'s discriminator prefixes {b}'s"
            );
        }
    }
    assert!(over.is_empty(), "{over:#?}");
}

/// One live vault's slab-scanning paths, read at one slab length.
#[derive(Clone, Copy, Debug)]
struct GrownReadings {
    /// Tombstoned sectors on the slab when the live vault opened.
    tombstones: u32,
    /// The market account's data length while the live vault ran.
    market_bytes: usize,
    create: u64,
    rename: u64,
    set_leader: u64,
    swap: u64,
    /// The last draining withdraw: the one that takes the closed live
    /// vault's final shares and reclaims its sector.
    drain: u64,
}

/// The incoming leader every reading rotates to: one key whose
/// `VaultDepositor` PDA sits on the first bump in every sector the walk
/// opens its live vault at, so `SetLeader`'s canonical search rejects
/// nothing and the reading moves with the slab alone. Its ATAs exist up
/// front, so no draining withdraw is the one that creates them.
fn first_bump_successor(f: &mut Fixture) -> Keypair {
    let kp = loop {
        let kp = common::test_keypair();
        if GROWN.iter().all(|&sector| {
            common::fixture::vault_depositor_pda(&f.market, sector, &kp.pubkey()).1 == u8::MAX
        }) {
            break kp;
        }
    };
    f.svm
        .airdrop(&kp.pubkey(), 10 * common::SIGNER_FUNDING_LAMPORTS)
        .unwrap();
    f.create_atas(&kp.pubkey());
    kp
}

/// Open a live vault at the slab's end under `leader`, read each path on
/// it, then close and drain it through `next`, which frees its sector for
/// the next tombstone to reuse and leaves both keys free to lead again.
fn read_live_vault(
    f: &mut Fixture,
    (leader, next, taker): (&Keypair, &Keypair, &Keypair),
    tombstones: u32,
) -> GrownReadings {
    let sector = tombstones;
    f.svm.expire_blockhash();
    let create = f
        .create_vault_meta(0, leader.pubkey(), false, leader.pubkey())
        .expect("live vault")
        .compute_units_consumed;
    bring_live(f, leader, sector);
    let rename = f
        .set_vault_name_meta(leader, sector, &format!("live {tombstones}"))
        .expect("rename")
        .compute_units_consumed;
    let set_leader = f
        .set_leader_meta(leader, next, sector)
        .expect("set_leader")
        .compute_units_consumed;
    f.svm.expire_blockhash();
    let swap = f
        .swap_meta(taker, BUY, 100_000, Price::INFINITY.as_u32(), 1)
        .expect("swap")
        .compute_units_consumed;
    let market_bytes = f.market_data().len();
    f.close_vault(next, sector).expect("close the live vault");
    let shares = f.vault(sector).leader_shares.get();
    let drain = f
        .withdraw_leader_as_meta(next, sector, shares, 0, 0)
        .expect("drain")
        .compute_units_consumed;
    GrownReadings {
        tombstones,
        market_bytes,
        create,
        rename,
        set_leader,
        swap,
        drain,
    }
}

/// The tombstone counts the grown-market walk reads at.
const GROWN: [u32; 3] = [0, 16, 64];

/// How each slab-scanning cold path, a take and a draining withdraw scale
/// with slab length, all read on one market, so the treasuries' and the
/// taker's bumps are the same at every length. The slab grows by
/// tombstones: vaults closed with their leader's shares still in them, so
/// none is reclaimed.
#[test]
fn slab_scans_scale_with_the_grown_slab() {
    let mut f = Fixture::bootstrap();
    let admin = f.authority.insecure_clone();
    let taker = f.funded_depositor(0, 1_000_000);
    let leader = f.funded_keypair(10 * common::SIGNER_FUNDING_LAMPORTS);
    let next = first_bump_successor(&mut f);
    let mut readings = Vec::new();
    let mut tombstones = 0;
    for target in GROWN {
        while tombstones < target {
            f.svm.expire_blockhash();
            f.create_vault(0, admin.pubkey(), false, admin.pubkey())
                .expect("tombstone vault");
            bring_live(&mut f, &admin, tombstones);
            f.close_vault(&admin, tombstones).expect("tombstone");
            tombstones += 1;
        }
        readings.push(read_live_vault(
            &mut f,
            (&leader, &next, &taker),
            tombstones,
        ));
    }
    for r in &readings {
        println!("{r:?}");
    }
    let (lo, hi) = (readings[0], readings[readings.len() - 1]);
    let sectors = u64::from(hi.tombstones - lo.tombstones);
    let growth = |pick: fn(&GrownReadings) -> u64| pick(&hi).saturating_sub(pick(&lo));
    let scans = [
        ("create_vault", growth(|r| r.create)),
        ("set_vault_name", growth(|r| r.rename)),
        ("set_leader", growth(|r| r.set_leader)),
    ];
    // The runtime's charge for serializing the market account into one
    // CPI: its whole data length at `CPI_BYTES_PER_UNIT`.
    let grown_bytes = (hi.market_bytes - lo.market_bytes) as u64;
    let transfer_charge = grown_bytes / CPI_BYTES_PER_UNIT;
    println!(
        "per tombstoned sector ({} bytes each): {:?}, swap {}, draining withdraw {} CU; \
         one market-signed transfer is charged {transfer_charge} CU for the {grown_bytes} \
         bytes",
        grown_bytes / sectors,
        scans.map(|(name, cu)| (name, cu / sectors)),
        growth(|r| r.swap) / sectors,
        growth(|r| r.drain) / sectors,
    );
    for (name, cu) in scans {
        assert!(
            cu / sectors <= SCAN_CU_PER_SECTOR,
            "{name} grew {} CU a sector, over {SCAN_CU_PER_SECTOR}",
            cu / sectors
        );
    }
    // A take walks only the active list and a draining withdraw unlinks in
    // constant time, so all either grows by is the market account's length
    // on each token transfer the market signs: the swap's one output leg,
    // the withdraw's two legs.
    for (name, cu, transfers) in [
        ("swap", growth(|r| r.swap), 1),
        ("draining withdraw", growth(|r| r.drain), 2),
    ] {
        assert!(
            cu.abs_diff(transfers * transfer_charge) <= CPI_CHARGE_SLACK_CU,
            "{name} grew {cu} CU over {sectors} sectors, not the {} its {transfers} \
             market-signed transfer(s) are charged",
            transfers * transfer_charge
        );
    }
}

/// The runtime's `cpi_bytes_per_unit`: a CPI is charged one unit for each
/// this many bytes of every account it serializes.
const CPI_BYTES_PER_UNIT: u64 = 250;

/// What a slab-scanning cold path may grow a tombstoned sector. They
/// measure 17 (`create_vault`), 28 (`set_vault_name`) and 13
/// (`set_leader`) CU.
const SCAN_CU_PER_SECTOR: u64 = 40;

/// How far a take's or a draining withdraw's growth may sit from the
/// transfer charge alone: rounding and the fixed per-transfer work. They
/// measure 279 and 575 CU against charges of 278 and 556.
const CPI_CHARGE_SLACK_CU: u64 = 32;
