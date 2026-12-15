//! The leader key's vault commands: `close-vault`, `leader-deposit` and
//! `leader-withdraw`, each one transaction the leader signs and pays.
//!
//! The sizing is copied from the existing cockpit's leader module and the
//! close and withdraw-all plans from its emergency module, without the roster.
//! A deposit is a single-leg top-up of the quote leg, the program deriving the
//! base leg; a withdraw is a percentage of the leader's shares, 100 being the
//! old drain. Every bound is the program's own share math on the plan's read,
//! loosened by [`SLIPPAGE_BPS`], and the bounds are part of the state the
//! re-read after the `yes` must match, so what is sent is exactly what was
//! printed.

use crate::builders::{close_vault_ix, deposit_leader_ix, leader_ata_creates, withdraw_leader_ix};
use crate::chain::Chain;
use crate::config::Config;
use crate::market::{token_balance, vault_state, MarketRead};
use crate::shell::{Operation, Plan, PlanError, PlannedTx};
use crate::vault_admin::percent as ppm_percent;
use anyhow::anyhow;
use dropset_math_core::share::{
    compute_pro_rata_slice, min_leader_share_ok, realize_perf_fee, single_leg_basket, BasketError,
};
use dropset_sdk::layout::Vault;
use solana_pubkey::Pubkey;

/// The tolerance on every bound, in bps of the planned amount: the base cap
/// on a deposit sits this far above the derived leg, and the floors on a
/// withdraw this far below the slice. It absorbs the performance-fee realize
/// the program runs first and swaps landing between the re-read after the
/// `yes` and the send; a swap before the re-read changes the bounds, which
/// refuses the run instead.
pub const SLIPPAGE_BPS: u64 = 100;

const BPS: u128 = 10_000;

/// The help text `close-vault` prints.
pub const CLOSE_VAULT_HELP: &str = "close-vault --vault <n>: close vault #n, signed and paid by \
     the leader key. PERMANENT: matching never visits it again; its depositors can still \
     withdraw, and leader-withdraw --percent 100 then drains the leader's stake.";

/// The help text `leader-deposit` prints.
pub const LEADER_DEPOSIT_HELP: &str = "leader-deposit --vault <n> --quote-atoms <atoms>: top up \
     the leader's stake in vault #n with that many quote atoms, the program deriving the base \
     leg; signed and paid by the leader key, from its own token accounts. A fill between the \
     plan and the `yes` refuses it: cancel-quote first on a quoted vault. After an unknown \
     outcome, check the logged signature before running it again: a re-run deposits again. \
     Reversible: leader-withdraw takes it back out.";

/// The help text `leader-withdraw` prints.
pub const LEADER_WITHDRAW_HELP: &str = "leader-withdraw --vault <n> --percent <1-100>: \
     withdraw that share of the leader's shares as read in vault #n into its token accounts, \
     signed and paid by the leader key; 100 takes them all (fee shares minted at send stay \
     behind on an open vault). A fill between the plan and the `yes` refuses it: cancel-quote \
     first on a quoted vault. After an unknown outcome, check the logged signature before \
     running it again: a re-run withdraws again. Reversible on an open vault (leader-deposit \
     tops it up), unless the leader is its sole holder and withdraws all: that frees the vault.";

pub struct CloseVault {
    pub vault: u64,
}

impl Operation for CloseVault {
    fn name(&self) -> &'static str {
        "close-vault"
    }

    fn roles(&self, config: &Config) -> Vec<(&'static str, Pubkey)> {
        vec![("leader", config.leader)]
    }

    fn plan(&self, config: &Config, chain: &dyn Chain) -> Result<Plan, PlanError> {
        let market = MarketRead::read(config, chain)?;
        let (idx, vault) = market.led_vault(self.vault, &config.leader)?;
        if vault.tombstoned != 0 {
            return Err(PlanError::Refused(anyhow!(
                "vault #{} is already closed — nothing to send",
                self.vault
            )));
        }
        Ok(Plan {
            lines: vec![
                format!("market {}", market.address),
                format!(
                    "vault #{} (sector {idx}), leader {}, {} of {} shares the leader's",
                    self.vault,
                    config.leader,
                    vault.leader_shares.get(),
                    vault.total_shares.get()
                ),
                "matching never visits it again; depositor withdrawals stay open".to_string(),
                "leader-withdraw --percent 100 drains the leader's stake afterwards".to_string(),
            ],
            permanent: true,
            txs: vec![PlannedTx {
                label: "close_vault".into(),
                signers: vec![("leader", config.leader)],
                instructions: vec![close_vault_ix(
                    config.cluster,
                    &config.leader,
                    &market.address,
                    idx,
                )],
            }],
            state: vault_state(idx, &vault),
            log_fields: vec![("vault", self.vault.to_string())],
        })
    }
}

/// A vault's share ledger and inventory at one read.
#[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
pub struct Stake {
    pub total_shares: u64,
    pub leader_shares: u64,
    pub base_atoms: u64,
    pub quote_atoms: u64,
    /// The floor, in ppm of the vault's shares, a leader withdraw must keep.
    pub min_leader_share: u32,
    /// Frozen or closed: the program waives the floor and skips the realize.
    pub winding_down: bool,
    pub hwm: u64,
    pub perf_fee_rate: u32,
}

impl Stake {
    pub fn of(v: &Vault) -> Self {
        Self {
            total_shares: v.total_shares.get(),
            leader_shares: v.leader_shares.get(),
            base_atoms: v.base_atoms.get(),
            quote_atoms: v.quote_atoms.get(),
            min_leader_share: v.min_leader_share.get(),
            winding_down: v.frozen != 0 || v.tombstoned != 0,
            hwm: v.hwm.get(),
            perf_fee_rate: v.perf_fee_rate.get(),
        }
    }

    /// This stake after the performance-fee realize a leader deposit or
    /// withdraw runs first, through the program's own kernel. A no-op on a
    /// winding-down vault, as on chain.
    pub fn realized(&self) -> Self {
        if self.winding_down {
            return *self;
        }
        let r = realize_perf_fee(
            self.base_atoms,
            self.quote_atoms,
            self.total_shares,
            self.leader_shares,
            self.hwm,
            self.perf_fee_rate,
        );
        Self {
            total_shares: r.total_shares_after,
            leader_shares: r.leader_shares_after,
            hwm: r.hwm_after,
            ..*self
        }
    }
}

/// A sized top-up: what is sent, and the read's estimate of what it buys.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct DepositSize {
    pub quote_in: u64,
    /// The base leg the program derives, as of the read.
    pub base_in: u64,
    /// The cap sent as `max_base_in`: `base_in` plus the tolerance.
    pub max_base_in: u64,
    pub shares_out: u64,
}

/// A sized withdraw: the shares burnt, the slice, and the floors sent.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct WithdrawSize {
    pub shares_in: u64,
    pub base_out: u64,
    pub quote_out: u64,
    pub min_base_out: u64,
    pub min_quote_out: u64,
}

fn less_tolerance(x: u64) -> u64 {
    (u128::from(x) * (BPS - u128::from(SLIPPAGE_BPS)) / BPS) as u64
}

fn plus_tolerance(x: u64) -> u64 {
    let bump = (u128::from(x) * u128::from(SLIPPAGE_BPS)).div_ceil(BPS);
    (u128::from(x) + bump).min(u128::from(u64::MAX)) as u64
}

/// Size a quote-leg top-up of `quote_in` atoms against `stake`, after the
/// realize the program runs first.
pub fn size_deposit(stake: &Stake, quote_in: u64) -> Result<DepositSize, String> {
    if stake.total_shares == 0 {
        return Err("unseeded — its first deposit is the two-leg seed, not a top-up".into());
    }
    if quote_in == 0 {
        return Err("deposit at least one quote atom".into());
    }
    let stake = stake.realized();
    let (shares_out, base_in, quote_final) = single_leg_basket(
        stake.total_shares,
        stake.base_atoms,
        stake.quote_atoms,
        0,
        quote_in,
        u64::MAX,
        quote_in,
    )
    .map_err(|e| match e {
        BasketError::ZeroShares => "the amount is too small to buy one share".to_string(),
        BasketError::EmptyLeg => "the vault holds no quote to price this against".to_string(),
        other => format!("the deposit does not size: {other:?}"),
    })?;
    Ok(DepositSize {
        quote_in: quote_final,
        base_in,
        max_base_in: plus_tolerance(base_in),
        shares_out,
    })
}

/// Size a withdraw of `percent` (1 to 100) of the leader's shares as read;
/// the slice and the floor are judged after the realize the program runs
/// first, which mints fee shares to the leader.
pub fn size_withdraw(stake: &Stake, percent: u64) -> Result<WithdrawSize, String> {
    if !(1..=100).contains(&percent) {
        return Err("withdraw between 1 and 100 percent of the stake".into());
    }
    if stake.leader_shares == 0 || stake.total_shares == 0 {
        return Err("the leader holds no shares in it — nothing to send".into());
    }
    let shares_in = shares_for(stake, percent);
    if shares_in == 0 {
        return Err(format!("{percent}% of the stake rounds to zero shares"));
    }
    let realized = stake.realized();
    if !leaves_floor(&realized, shares_in) {
        let floor = ppm_percent(stake.min_leader_share);
        return Err(match max_withdraw_percent(stake, &realized) {
            Some(max) => format!("{percent}% leaves the leader under the {floor} floor — at most {max}%, or close it first"),
            None => format!("the leader is at the {floor} floor — no withdraw fits; close it first"),
        });
    }
    let (base_out, quote_out) = compute_pro_rata_slice(
        shares_in,
        realized.total_shares,
        realized.base_atoms,
        realized.quote_atoms,
    );
    Ok(WithdrawSize {
        shares_in,
        base_out,
        quote_out,
        min_base_out: less_tolerance(base_out),
        min_quote_out: less_tolerance(quote_out),
    })
}

fn shares_for(stake: &Stake, percent: u64) -> u64 {
    (u128::from(stake.leader_shares) * u128::from(percent) / 100) as u64
}

/// Whether burning `shares_in` keeps the program's floor: waived on a
/// winding-down vault, and for a draw that empties the vault.
fn leaves_floor(stake: &Stake, shares_in: u64) -> bool {
    let new_total = stake.total_shares.saturating_sub(shares_in);
    stake.winding_down
        || new_total == 0
        || min_leader_share_ok(
            stake.leader_shares.saturating_sub(shares_in),
            new_total,
            stake.min_leader_share,
        )
}

fn max_withdraw_percent(stake: &Stake, realized: &Stake) -> Option<u64> {
    (1..=100).rev().find(|&p| {
        let shares = shares_for(stake, p);
        shares > 0 && leaves_floor(realized, shares)
    })
}

pub struct LeaderDeposit {
    pub vault: u64,
    pub quote_atoms: u64,
}

impl Operation for LeaderDeposit {
    fn name(&self) -> &'static str {
        "leader-deposit"
    }

    fn roles(&self, config: &Config) -> Vec<(&'static str, Pubkey)> {
        vec![("leader", config.leader)]
    }

    fn plan(&self, config: &Config, chain: &dyn Chain) -> Result<Plan, PlanError> {
        let refuse = |why: String| PlanError::Refused(anyhow!("vault #{}: {why}", self.vault));
        let market = MarketRead::read(config, chain)?;
        let (idx, vault) = market.led_vault(self.vault, &config.leader)?;
        if vault.frozen != 0 || vault.tombstoned != 0 {
            return Err(refuse("frozen or closed — it takes no deposit".into()));
        }
        let size = size_deposit(&Stake::of(&vault), self.quote_atoms).map_err(refuse)?;
        let legs = market.legs(chain)?;
        let (base_ata, quote_ata) = legs.atas(&config.leader);
        for (ata, need, leg) in [
            (base_ata, size.max_base_in, "base"),
            (quote_ata, size.quote_in, "quote"),
        ] {
            let held = token_balance(chain, &ata)?.unwrap_or(0);
            if held < need {
                return Err(refuse(format!(
                    "the leader's {leg} token account {ata} holds {held} atoms, short of the \
                     {need} the deposit may take — fund it first"
                )));
            }
        }
        let mut state = vault_state(idx, &vault);
        for n in [size.quote_in, size.max_base_in] {
            state.extend(n.to_le_bytes());
        }
        Ok(Plan {
            lines: vec![
                format!("market {}", market.address),
                format!(
                    "vault #{} (sector {idx}), leader {}: {} of {} shares, {} base and {} quote \
                     atoms",
                    self.vault,
                    config.leader,
                    vault.leader_shares.get(),
                    vault.total_shares.get(),
                    vault.base_atoms.get(),
                    vault.quote_atoms.get()
                ),
                format!("in: exactly {} quote atoms", size.quote_in),
                format!(
                    "in: {} base atoms as read, at most {} (max_base_in, {SLIPPAGE_BPS} bps over)",
                    size.base_in, size.max_base_in
                ),
                format!(
                    "shares: about +{} (an estimate, not a bound)",
                    size.shares_out
                ),
            ],
            permanent: false,
            txs: vec![PlannedTx {
                label: "deposit_leader".into(),
                signers: vec![("leader", config.leader)],
                instructions: vec![deposit_leader_ix(
                    config.cluster,
                    &config.leader,
                    &market.address,
                    &legs,
                    idx,
                    size.quote_in,
                    size.max_base_in,
                )],
            }],
            state,
            log_fields: vec![
                ("vault", self.vault.to_string()),
                ("quote_in", size.quote_in.to_string()),
                ("max_base_in", size.max_base_in.to_string()),
            ],
        })
    }
}

pub struct LeaderWithdraw {
    pub vault: u64,
    pub percent: u64,
}

impl Operation for LeaderWithdraw {
    fn name(&self) -> &'static str {
        "leader-withdraw"
    }

    fn roles(&self, config: &Config) -> Vec<(&'static str, Pubkey)> {
        vec![("leader", config.leader)]
    }

    fn plan(&self, config: &Config, chain: &dyn Chain) -> Result<Plan, PlanError> {
        let refuse = |why: String| PlanError::Refused(anyhow!("vault #{}: {why}", self.vault));
        let market = MarketRead::read(config, chain)?;
        let (idx, vault) = market.led_vault(self.vault, &config.leader)?;
        let stake = Stake::of(&vault);
        let size = size_withdraw(&stake, self.percent).map_err(refuse)?;
        let legs = market.legs(chain)?;
        let (base_ata, quote_ata) = legs.atas(&config.leader);
        let mut lines = vec![
            format!("market {}", market.address),
            format!(
                "vault #{} (sector {idx}), leader {}{}",
                self.vault,
                config.leader,
                if stake.winding_down {
                    ", frozen or closed: the floor is waived"
                } else {
                    ""
                }
            ),
            format!(
                "shares: -{} of the leader's {} ({}%)",
                size.shares_in, stake.leader_shares, self.percent
            ),
            format!(
                "out: {} base atoms as read, at least {} (min_base_out)",
                size.base_out, size.min_base_out
            ),
            format!(
                "out: {} quote atoms as read, at least {} (min_quote_out)",
                size.quote_out, size.min_quote_out
            ),
        ];
        if self.percent == 100 && !stake.winding_down {
            lines.push("fee shares minted by the realize at send stay behind".to_string());
        }
        // The program creates neither token account, so the idempotent
        // creates ride in front; one absent costs the leader its rent.
        for (ata, leg) in [(base_ata, "base"), (quote_ata, "quote")] {
            if token_balance(chain, &ata)?.is_none() {
                lines.push(format!(
                    "creates the leader's {leg} token account {ata}, the leader paying its rent"
                ));
            }
        }
        let mut state = vault_state(idx, &vault);
        for n in [size.shares_in, size.min_base_out, size.min_quote_out] {
            state.extend(n.to_le_bytes());
        }
        let mut instructions = leader_ata_creates(&config.leader, &legs);
        instructions.push(withdraw_leader_ix(
            config.cluster,
            &config.leader,
            &market.address,
            &legs,
            idx,
            size.shares_in,
            (size.min_base_out, size.min_quote_out),
        ));
        Ok(Plan {
            lines,
            permanent: false,
            txs: vec![PlannedTx {
                label: "withdraw_leader".into(),
                signers: vec![("leader", config.leader)],
                instructions,
            }],
            state,
            log_fields: vec![
                ("vault", self.vault.to_string()),
                ("shares_in", size.shares_in.to_string()),
            ],
        })
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn stake(total: u64, leader: u64, base: u64, quote: u64) -> Stake {
        Stake {
            total_shares: total,
            leader_shares: leader,
            base_atoms: base,
            quote_atoms: quote,
            ..Stake::default()
        }
    }

    #[test]
    fn a_deposit_caps_the_derived_base_leg_100_bps_over() {
        let size = size_deposit(&stake(1_000, 1_000, 2_000_000, 1_000_000), 10_000).unwrap();
        assert_eq!(size.quote_in, 10_000);
        assert_eq!(size.base_in, 20_000);
        assert_eq!(size.max_base_in, 20_200);
        assert_eq!(size.shares_out, 10);
        assert!(size_deposit(&stake(0, 0, 0, 0), 10)
            .unwrap_err()
            .contains("unseeded"));
        assert!(size_deposit(&stake(1_000, 1_000, 1, 1_000_000), 1)
            .unwrap_err()
            .contains("one share"));
    }

    #[test]
    fn a_withdraw_floors_the_slice_100_bps_under_and_keeps_the_floor() {
        let size = size_withdraw(&stake(1_000, 1_000, 2_000_000, 1_000_000), 50).unwrap();
        assert_eq!(
            (size.shares_in, size.base_out, size.quote_out),
            (500, 1_000_000, 500_000)
        );
        assert_eq!((size.min_base_out, size.min_quote_out), (990_000, 495_000));
        // 100% of a leader-only vault empties it, which the floor allows.
        assert_eq!(
            size_withdraw(&stake(1_000, 1_000, 10, 10), 100)
                .unwrap()
                .shares_in,
            1_000
        );

        // Half the shares are the leader's, against a 40% floor.
        let shared = Stake {
            min_leader_share: 400_000,
            ..stake(1_000, 500, 1_000, 1_000)
        };
        let refusal = size_withdraw(&shared, 50).unwrap_err();
        assert!(refusal.contains("at most 33%"), "{refusal}");
        // Closed, the floor is waived: the old drain.
        let closed = Stake {
            winding_down: true,
            ..shared
        };
        assert_eq!(size_withdraw(&closed, 100).unwrap().shares_in, 500);
        assert!(size_withdraw(&stake(1_000, 0, 1, 1), 10)
            .unwrap_err()
            .contains("no shares"));
        assert!(size_withdraw(&closed, 101)
            .unwrap_err()
            .contains("between 1 and 100"));
    }
}
