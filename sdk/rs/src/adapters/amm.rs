//! Router-agnostic AMM core.
//!
//! The Jupiter / DFlow / Titan integration traits all want the same four
//! things from a venue: build from an account, list accounts to refresh,
//! quote off-chain, and emit a swap instruction. [`DropsetAmm`] provides
//! exactly that against the Dropset SDK's own types — book state via
//! [`crate::layout`], quotes via [`crate::matching::simulate_swap`], and
//! the swap instruction via the generated [`crate::instructions`] builder.
//!
//! The router path builds **`swap_exact_in`**, never `swap`: a router hands
//! the venue an input amount and reads the output as a balance difference,
//! with no step that refunds unspent input, and `swap_exact_in` reverts
//! unless the whole input is consumed. The quote agrees with it — an input
//! the walk would not fully consume is [`AmmError::CannotFill`], never a
//! partial amount. [`DropsetAmm::plain_swap_instruction`] keeps the `swap`
//! builder for direct callers.
//!
//! Each router module ([`super::dflow`], [`super::jupiter`],
//! [`super::titan`]) maps its trait onto this core and documents the
//! per-router boundary (solana-sdk version skew, closed `Swap` enums).
//!
//! **No network calls.** Every method operates on the cached account bytes
//! passed to [`DropsetAmm::from_account`] / [`DropsetAmm::update`] — Jupiter
//! batches and caches the accounts from `get_accounts_to_update` and may
//! call `quote` many times against one cache, so its integration contract
//! forbids any I/O in the implementation. This core satisfies that.

use solana_instruction::Instruction;
use solana_pubkey::Pubkey;

use crate::clock::{SlotTime, WallTime};
use crate::cluster::{event_authority, Deployment};
use crate::generated::instructions::{
    Swap as SwapAccounts, SwapExactIn as SwapExactInAccounts, SwapExactInInstructionArgs,
    SwapInstructionArgs,
};
use crate::layout::{LayoutError, MarketView};
use crate::matching::{simulate_swap, SwapSide};
use crate::price::Price;

/// The clock sysvar — read by both takes for the current slot (expiry
/// checks).
pub const CLOCK_SYSVAR: Pubkey =
    solana_pubkey::pubkey!("SysvarC1ock11111111111111111111111111111111");

/// The SPL Associated Token Account program — the plain `swap` carries it to
/// create an integrator's fee ATA on first use. Required even on a no-fee
/// `swap`, where it is inert; `swap_exact_in` takes no such account.
pub const ASSOCIATED_TOKEN_PROGRAM_ID: Pubkey =
    solana_pubkey::pubkey!("ATokenGPvbdGVxr1b2hvZbsiqW5xWH25efTNsLJA8knL");

/// The System program — funds that fee ATA's rent. Same story: present and
/// inert on a no-fee `swap`, absent from `swap_exact_in`.
pub const SYSTEM_PROGRAM_ID: Pubkey = solana_pubkey::pubkey!("11111111111111111111111111111111");

/// Human-readable venue label (`Amm::label` / `TradingVenue` name).
pub const LABEL: &str = "Dropset";

/// Account count of the `swap_exact_in` instruction the router path builds —
/// the routers' `get_accounts_len`.
///
/// Constant **per fill**: the whole book is one market account, so a take never
/// grows its account list with the number of levels or vaults it crosses
/// (interface/venues-and-integrators.md § 4, "not account-hungry"). That is the
/// property routers depend on. It is *not* a promise the number never changes:
/// it counts whichever take the router path builds and has changed with it, so
/// a router pinning a literal rather than reading this constant would break.
pub const SWAP_ACCOUNTS_LEN: usize = 13;

/// Account count of the plain `swap` [`DropsetAmm::plain_swap_instruction`]
/// builds. Anchor encodes an absent optional account as the program id in
/// its slot rather than by shortening the list, so a no-fee swap passes
/// exactly this many metas too.
pub const PLAIN_SWAP_ACCOUNTS_LEN: usize = 17;

/// A Dropset market presented through a router's quoting + swap surface.
#[derive(Clone)]
pub struct DropsetAmm {
    /// The cluster the market lives on, which fixes the program id.
    deployment: Deployment,
    market_key: Pubkey,
    /// Cached market account data (including the 8-byte discriminator).
    data: Vec<u8>,
    base_mint: Pubkey,
    quote_mint: Pubkey,
    base_treasury: Pubkey,
    quote_treasury: Pubkey,
}

/// A quote request (atoms in `amount`). Mirrors the routers' quote-params
/// structs (Jupiter/DFlow `QuoteParams`, Titan `QuoteRequest`).
#[derive(Clone, Copy, Debug)]
pub struct DropsetQuoteParams {
    pub input_mint: Pubkey,
    pub output_mint: Pubkey,
    pub amount: u64,
    /// Current slot, for the slot half of per-level expiry filtering.
    pub now_slot: SlotTime,
    /// Current wall-clock time in unix **seconds**, for the wall half.
    ///
    /// Expiry is dual-domain — a level rests only inside both of its
    /// deadlines — so a router must supply both from its clock cache
    /// (e.g. Jupiter's `AmmContext.clock_ref` carries `slot` and
    /// `unix_timestamp` together). Supplying one for the other used to
    /// silently mis-filter the book; both are domain-typed now, so it is
    /// a compile error instead. Wrap at the clock read:
    /// `SlotTime::new(clock.slot)`, `WallTime::new(clock.unix_timestamp)`.
    pub now_unix: WallTime,
}

/// A quote result. The router traits return `{ in_amount, out_amount }`;
/// `fee_amount` is exposed too for fee-aware routing.
#[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
pub struct DropsetQuote {
    pub in_amount: u64,
    pub out_amount: u64,
    pub fee_amount: u64,
}

/// Accounts + args for a swap. Mirrors the routers' swap-params structs.
#[derive(Clone, Copy, Debug)]
pub struct DropsetSwapParams {
    /// The authority the router names for the token transfers — the signer
    /// that owns both taker token accounts. Often the router's own program
    /// authority, not the end user; nothing here assumes either.
    pub taker: Pubkey,
    pub source_mint: Pubkey,
    pub destination_mint: Pubkey,
    /// The taker's base token account. `swap_exact_in` checks only its mint
    /// and token owner, so it need not be the associated account.
    pub taker_base_account: Pubkey,
    /// The taker's quote token account, on the same terms.
    pub taker_quote_account: Pubkey,
    pub base_token_program: Pubkey,
    pub quote_token_program: Pubkey,
    pub amount_in: u64,
    /// Worst acceptable fill (raw `Price` bits). Use `Price::INFINITY` for
    /// a buy / `Price::ZERO` for a sell to disable the bound.
    pub limit_price_bits: u32,
}

/// Token metadata for a leg — Titan's `TokenInfo` / Jupiter's reserve
/// mints. Decimals live on the mint accounts, which the router fetches
/// separately; this carries the mint + its token program.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct LegInfo {
    pub mint: Pubkey,
    /// The treasury (pooled custody) ATA for this leg.
    pub treasury: Pubkey,
}

/// Errors building or quoting a [`DropsetAmm`].
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum AmmError {
    Layout(LayoutError),
    /// The `(input_mint, output_mint)` pair doesn't match this market's legs.
    MintMismatch,
    /// The market account is not owned by the deployment's program, so its
    /// bytes are not a Dropset book on that cluster: a lookalike (for one,
    /// a market owned by a program at the localnet id, whose secret is
    /// committed, offered on mainnet) would quote from data anyone controls.
    WrongOwner {
        expected: Pubkey,
        found: Pubkey,
    },
    /// The book cannot fully consume the requested input, so the
    /// `swap_exact_in` this adapter builds would revert (`ExactInShortFill`).
    /// Covers every early stop of the walk: thin or expired depth, the
    /// `MAX_LEGS_PER_SWAP` leg cap, and a remainder too small to buy one
    /// whole output atom at the next level. `fillable` is the input the
    /// simulated walk consumed before it stopped. It is not an upper bound:
    /// whether an input fills whole is not monotone in its size, since a
    /// sub-atom gap can sit at a level boundary (100 fills, 101 cannot, 102
    /// fills), so a
    /// larger input can still fill whole.
    CannotFill {
        requested: u64,
        fillable: u64,
    },
}

impl From<LayoutError> for AmmError {
    fn from(e: LayoutError) -> Self {
        AmmError::Layout(e)
    }
}

impl DropsetAmm {
    /// Build from a market account's key, owner + data (`from_keyed_account`
    /// / `from_account`) on `deployment`'s cluster. The router traits carry
    /// no cluster, so the integration names it; there is deliberately no
    /// default. An `owner` other than the deployment's program id is
    /// refused with [`AmmError::WrongOwner`] before the data is read.
    pub fn from_account(
        deployment: Deployment,
        market_key: Pubkey,
        owner: Pubkey,
        data: &[u8],
    ) -> Result<Self, AmmError> {
        let expected = deployment.program_id();
        if owner != expected {
            return Err(AmmError::WrongOwner {
                expected,
                found: owner,
            });
        }
        let view = MarketView::load(data)?;
        let h = view.header;
        Ok(Self {
            deployment,
            market_key,
            data: data.to_vec(),
            base_mint: Pubkey::from(h.base_mint),
            quote_mint: Pubkey::from(h.quote_mint),
            base_treasury: Pubkey::from(h.base_treasury),
            quote_treasury: Pubkey::from(h.quote_treasury),
        })
    }

    /// The Dropset program id (`program_id`).
    pub fn program_id(&self) -> Pubkey {
        self.deployment.program_id()
    }

    /// The market account address (`key`).
    pub fn key(&self) -> Pubkey {
        self.market_key
    }

    pub fn base_mint(&self) -> Pubkey {
        self.base_mint
    }

    pub fn quote_mint(&self) -> Pubkey {
        self.quote_mint
    }

    /// Reserve mints `[base, quote]` (`get_reserve_mints`).
    pub fn reserve_mints(&self) -> Vec<Pubkey> {
        vec![self.base_mint, self.quote_mint]
    }

    /// Per-leg info `[base, quote]` (Titan `get_token_info`).
    pub fn leg_info(&self) -> [LegInfo; 2] {
        [
            LegInfo {
                mint: self.base_mint,
                treasury: self.base_treasury,
            },
            LegInfo {
                mint: self.quote_mint,
                treasury: self.quote_treasury,
            },
        ]
    }

    /// Accounts to refresh before quoting (`get_accounts_to_update` /
    /// `update_state`). The whole book lives in the single market account, so
    /// quoting only needs that one refreshed
    /// (interface/venues-and-integrators.md § 4: the take is "not
    /// account-hungry").
    pub fn accounts_to_update(&self) -> Vec<Pubkey> {
        vec![self.market_key]
    }

    /// Venue label (`Amm::label`).
    pub fn label(&self) -> &'static str {
        LABEL
    }

    /// Swap-instruction account count (`Amm::get_accounts_len`).
    pub fn accounts_len(&self) -> usize {
        SWAP_ACCOUNTS_LEN
    }

    /// The program quotes exact-in only; ExactOut is unsupported
    /// (`Amm::supports_exact_out`).
    pub fn supports_exact_out(&self) -> bool {
        false
    }

    /// The book trades both directions (`Amm::unidirectional` -> false).
    pub fn unidirectional(&self) -> bool {
        false
    }

    /// Whether the market can currently trade (`Amm::is_active`): at least
    /// one active vault with a valid, non-sentinel reference price that
    /// isn't frozen — the same gate the matcher applies.
    pub fn is_active(&self) -> bool {
        let Ok(view) = MarketView::load(&self.data) else {
            return false;
        };
        view.active_vaults()
            .any(|(_, v)| v.frozen == 0 && v.reference_price.price().is_matchable())
    }

    /// The cached market account data, discriminator included.
    pub(crate) fn data(&self) -> &[u8] {
        &self.data
    }

    /// Refresh the cached market account data (`update`).
    pub fn update(&mut self, data: &[u8]) -> Result<(), AmmError> {
        // Validate it decodes before swapping the cache in.
        MarketView::load(data)?;
        self.data = data.to_vec();
        Ok(())
    }

    /// Quote a take against the current book (`quote`). Zero-input-safe
    /// (Titan requires this): `amount == 0` yields an empty quote.
    ///
    /// Exact-in, as `swap_exact_in` is: an `amount` the simulated walk does
    /// not consume whole is [`AmmError::CannotFill`], never a partial quote.
    /// The simulator mirrors the engine's walk, leg cap and sub-atom
    /// remainder included, so a quote that returns `Ok` names an input the
    /// instruction will not short-fill on against the same book at the same
    /// clock with no tighter limit. It can still revert on what the quote
    /// does not model: a router `limit_price_bits` tighter than the quote's
    /// no-bound sentinel, a level that expires before execution, a nonce
    /// overflow, or a transfer-fee input mint.
    pub fn quote(&self, p: &DropsetQuoteParams) -> Result<DropsetQuote, AmmError> {
        let side = self.side_for(p.input_mint, p.output_mint)?;
        let view = MarketView::load(&self.data)?;
        // No slippage bound at quote time — the no-bound sentinel per side.
        let limit = match side {
            SwapSide::Buy => Price::INFINITY,
            SwapSide::Sell => Price::ZERO,
        };
        // No platform fee on the router path. This adapter is the
        // *venue-side* plugin an aggregator calls to price and build a fill
        // against our book; whatever integrator fee that aggregator charges
        // it applies in its own program, on top of what we quote here.
        // Declaring one as well would double-charge the taker and quote a
        // fee no one on this side is owed. A caller wanting the eCLOB's own
        // platform fee builds the `swap` instruction directly (see the
        // frontend's eCLOB route). `swap_exact_in` takes no fee anyway.
        let q = simulate_swap(&view, side, p.amount, limit, p.now_slot, p.now_unix, 0);
        // `in_amount` already counts the sub-atom change a taker-bound last
        // leg absorbs, so `== amount` is exactly the engine's
        // `taker_unfilled_in == 0`. `legs == 0` is the empty-quote case,
        // where `in_amount` is zero too.
        if p.amount > 0 && (q.legs == 0 || q.in_amount != p.amount) {
            return Err(AmmError::CannotFill {
                requested: p.amount,
                fillable: q.in_amount,
            });
        }
        Ok(DropsetQuote {
            in_amount: q.in_amount,
            out_amount: q.out_amount,
            fee_amount: q.fee_amount,
        })
    }

    /// Build the `swap_exact_in` instruction (`get_swap_and_account_metas` /
    /// `generate_swap_instruction`), [`SWAP_ACCOUNTS_LEN`] accounts. Returns
    /// the ready-to-submit `solana_instruction::Instruction`; `.accounts` are
    /// the metas. The taker is `p.taker`, the transfer authority the router
    /// names, as given.
    pub fn swap_instruction(&self, p: &DropsetSwapParams) -> Result<Instruction, AmmError> {
        let side = self.side_for(p.source_mint, p.destination_mint)?;
        let program = self.program_id();
        let accounts = SwapExactInAccounts {
            taker: p.taker,
            market: self.market_key,
            base_mint: self.base_mint,
            quote_mint: self.quote_mint,
            base_token_program: p.base_token_program,
            quote_token_program: p.quote_token_program,
            taker_base_account: p.taker_base_account,
            taker_quote_account: p.taker_quote_account,
            market_base_treasury: self.base_treasury,
            market_quote_treasury: self.quote_treasury,
            clock: CLOCK_SYSVAR,
            event_authority: event_authority(&program),
            program,
        };
        Ok(accounts.instruction(
            self.deployment,
            SwapExactInInstructionArgs {
                side: side as u8,
                amount_in: p.amount_in,
                limit_price_bits: p.limit_price_bits,
            },
        ))
    }

    /// Build the plain `swap` instruction, [`PLAIN_SWAP_ACCOUNTS_LEN`]
    /// accounts, for a direct caller that wants `swap`'s soft revert and
    /// partial fills bounded by `min_out`. No platform fee (see `quote`).
    /// `swap` requires the taker's token accounts to be its associated ones,
    /// so pass those in `p`.
    pub fn plain_swap_instruction(
        &self,
        p: &DropsetSwapParams,
        min_out: u64,
    ) -> Result<Instruction, AmmError> {
        let side = self.side_for(p.source_mint, p.destination_mint)?;
        let program = self.program_id();
        let accounts = SwapAccounts {
            taker: p.taker,
            market: self.market_key,
            base_mint: self.base_mint,
            quote_mint: self.quote_mint,
            base_token_program: p.base_token_program,
            quote_token_program: p.quote_token_program,
            taker_base_ata: p.taker_base_account,
            taker_quote_ata: p.taker_quote_account,
            market_base_treasury: self.base_treasury,
            market_quote_treasury: self.quote_treasury,
            clock: CLOCK_SYSVAR,
            platform_fee_authority: None,
            platform_fee_ata: None,
            associated_token_program: ASSOCIATED_TOKEN_PROGRAM_ID,
            system_program: SYSTEM_PROGRAM_ID,
            event_authority: event_authority(&program),
            program,
        };
        Ok(accounts.instruction(
            self.deployment,
            SwapInstructionArgs {
                side: side as u8,
                amount_in: p.amount_in,
                limit_price_bits: p.limit_price_bits,
                min_out,
                platform_fee_bps: 0,
            },
        ))
    }

    /// Resolve taker side from the `(input, output)` mint pair.
    pub fn side_for(&self, input_mint: Pubkey, output_mint: Pubkey) -> Result<SwapSide, AmmError> {
        if input_mint == self.quote_mint && output_mint == self.base_mint {
            Ok(SwapSide::Buy) // pay quote, receive base
        } else if input_mint == self.base_mint && output_mint == self.quote_mint {
            Ok(SwapSide::Sell) // pay base, receive quote
        } else {
            Err(AmmError::MintMismatch)
        }
    }
}

#[cfg(test)]
pub(crate) mod tests {
    use super::*;
    use crate::layout::{MarketHeader, Vault, NULL_SECTOR, VAULT_ALIGN};
    use crate::{DROPSET_ID, DROPSET_MAINNET_ID};
    use bytemuck::Zeroable;

    /// The market account address every test builds from.
    const MARKET: Pubkey = Pubkey::new_from_array([7u8; 32]);

    /// Assemble a market account buffer (8-byte discriminator + header +
    /// slab len + aligned vault sectors) from layout structs, mirroring
    /// the on-chain slab layout (first sector aligned to VAULT_ALIGN).
    pub(crate) fn build_market(header: MarketHeader, vaults: &[Vault]) -> Vec<u8> {
        let mut buf = vec![0u8; 8]; // discriminator (value unchecked by load)
        buf.extend_from_slice(bytemuck::bytes_of(&header));
        buf.extend_from_slice(&(vaults.len() as u32).to_le_bytes());
        while !buf.len().is_multiple_of(VAULT_ALIGN) {
            buf.push(0); // align the first sector, as the on-chain slab does
        }
        for v in vaults {
            buf.extend_from_slice(bytemuck::bytes_of(v));
        }
        buf
    }

    /// A market whose vaults rest the given asks, one `&[(mantissa, size)]`
    /// per vault on one DLL in order, each price `Price::encode(mantissa,
    /// 0)` (`10_000_000` is 1.0) and each size in base atoms. base / quote
    /// mints are `[1;32]` / `[2;32]`.
    pub(crate) fn ask_market(vaults: &[&[(u32, u64)]]) -> Vec<u8> {
        let priced: Vec<Vec<(Price, u64)>> = vaults
            .iter()
            .map(|asks| {
                asks.iter()
                    .map(|&(m, size)| (Price::encode(m, 0).unwrap(), size))
                    .collect()
            })
            .collect();
        let refs: Vec<&[(Price, u64)]> = priced.iter().map(Vec::as_slice).collect();
        book_market(&refs, false)
    }

    /// A market whose vaults rest the given bids, one `&[(price, size)]` per
    /// vault on one DLL in order, each size in **quote** atoms (a bid's
    /// leg). Mints as `ask_market`.
    pub(crate) fn bid_market(vaults: &[&[(Price, u64)]]) -> Vec<u8> {
        book_market(vaults, true)
    }

    /// The price `significand × 10^exponent / 10^7`: `px(10_000_000, 0)` is
    /// 1.0, `px(50_000_000, -1)` is 0.5.
    fn px(significand: u32, exponent: i8) -> Price {
        Price::encode(significand, exponent).unwrap()
    }

    /// The shared builder behind `ask_market` and `bid_market`: the
    /// levels rest on `remaining.bids` when `bids`, else `remaining.asks`.
    fn book_market(vaults: &[&[(Price, u64)]], bids: bool) -> Vec<u8> {
        let n = vaults.len() as u32;
        let mut header = MarketHeader::zeroed();
        header.head = 0u32.into();
        header.tombstone_head = NULL_SECTOR.into();
        header.free_head = NULL_SECTOR.into();
        header.active_count = n.into();
        header.base_mint = [1u8; 32];
        header.quote_mint = [2u8; 32];
        // Non-zero, so a treasury is never mistaken for the System program
        // (the all-zero key).
        header.base_treasury = [3u8; 32];
        header.quote_treasury = [4u8; 32];

        let built: Vec<Vault> = vaults
            .iter()
            .enumerate()
            .map(|(s, levels)| {
                let s = s as u32;
                let mut v = Vault::zeroed();
                v.next = if s + 1 == n { NULL_SECTOR } else { s + 1 }.into();
                v.prev = if s == 0 { NULL_SECTOR } else { s - 1 }.into();
                v.leader = [9u8; 32]; // non-zero => active (not on the free list)
                v.reference_price.price = Price::encode(10_000_000, 0).unwrap().as_u32().into();
                v.reference_price.stamp = u64::from(s + 1).into(); // FLUSH_BIT clear
                v.base_atoms = 10_000_000u64.into();
                v.quote_atoms = 10_000_000u64.into();
                let side = if bids {
                    &mut v.remaining.bids
                } else {
                    &mut v.remaining.asks
                };
                for (slot, &(price, size)) in side.iter_mut().zip(levels.iter()) {
                    slot.price = price.as_u32().into();
                    slot.size = size.into();
                    // Both deadlines comfortably past the `(now_slot,
                    // now_unix)` the quote tests pass — a level rests only
                    // inside both.
                    slot.expires_at_unix = 1_700_001_000u32.into();
                    slot.expires_at_slot = 1_000u32.into();
                }
                v
            })
            .collect();
        build_market(header, &built)
    }

    /// A one-vault market with a single live ask at price 1.0 and
    /// `ask_size` base available.
    pub(crate) fn one_ask_market(ask_size: u64) -> Vec<u8> {
        ask_market(&[&[(10_000_000, ask_size)]])
    }

    /// A buy (quote in, base out) quote request for `amount`.
    fn buy(amount: u64) -> DropsetQuoteParams {
        DropsetQuoteParams {
            input_mint: Pubkey::from([2u8; 32]),
            output_mint: Pubkey::from([1u8; 32]),
            amount,
            now_slot: SlotTime::new(10),
            now_unix: WallTime::new(1_700_000_010),
        }
    }

    fn localnet(data: &[u8]) -> DropsetAmm {
        DropsetAmm::from_account(Deployment::Localnet, MARKET, DROPSET_ID, data).unwrap()
    }

    #[test]
    fn quote_buy_against_one_ask_level() {
        let amm = localnet(&one_ask_market(500_000));

        assert_eq!(amm.reserve_mints().len(), 2);
        assert_eq!(amm.accounts_to_update(), vec![amm.key()]);

        let q = amm.quote(&buy(500_000)).unwrap();
        assert_eq!(q.out_amount, 500_000, "fills the whole ask level");
        assert_eq!(q.in_amount, 500_000, "the whole input is consumed @1.0");
        assert_eq!(q.fee_amount, 0);
    }

    /// An input past the book's depth is not quoted as the partial it
    /// would fill: `swap_exact_in` would revert on it.
    #[test]
    fn an_input_past_the_depth_cannot_fill() {
        let amm = localnet(&one_ask_market(500_000));
        assert_eq!(
            amm.quote(&buy(1_000_000)),
            Err(AmmError::CannotFill {
                requested: 1_000_000,
                fillable: 500_000,
            }),
        );
        // An empty book fills nothing at all.
        let amm = localnet(&ask_market(&[&[]]));
        assert_eq!(
            amm.quote(&buy(1)),
            Err(AmmError::CannotFill {
                requested: 1,
                fillable: 0,
            }),
        );
    }

    /// Three vaults resting eight asks each at 1.0, 1_000 base apiece: 24
    /// legs of depth, more than `MAX_LEGS_PER_SWAP`. The book holds 24_000
    /// quote of asks, but the walk stops at the cap, so only the cap's worth
    /// is fillable exact-in.
    #[test]
    fn a_book_deeper_than_the_leg_cap_cannot_fill_past_the_cap() {
        let asks = [(10_000_000u32, 1_000u64); 8];
        let amm = localnet(&ask_market(&[&asks, &asks, &asks]));
        let cap = u64::from(crate::matching::MAX_LEGS_PER_SWAP);
        assert_eq!(cap, 19, "the leg cap the program enforces");

        let q = amm.quote(&buy(cap * 1_000)).unwrap();
        assert_eq!(q.in_amount, cap * 1_000, "exactly the cap fills whole");
        assert_eq!(
            amm.quote(&buy(20_000)),
            Err(AmmError::CannotFill {
                requested: 20_000,
                fillable: cap * 1_000,
            }),
            "depth beyond the cap is unreachable in one take",
        );
    }

    /// A level-capped leg that leaves a remainder too small to buy one base
    /// atom at the next level strands that remainder, so the take reverts.
    #[test]
    fn a_sub_atom_remainder_cannot_fill() {
        // 100 base at 1.0, then 100 base at 2.0.
        let amm = localnet(&ask_market(&[&[(10_000_000, 100), (20_000_000, 100)]]));
        assert_eq!(amm.quote(&buy(100)).unwrap().in_amount, 100);
        assert_eq!(
            amm.quote(&buy(101)),
            Err(AmmError::CannotFill {
                requested: 101,
                fillable: 100,
            }),
            "1 quote atom buys no base at 2.0",
        );
        assert_eq!(
            amm.quote(&buy(102)).unwrap().out_amount,
            101,
            "2 quote atoms buy one base atom at 2.0",
        );
    }

    /// A sell (base in, quote out) quote request for `amount`: the mint pair
    /// `side_for` resolves to `SwapSide::Sell`.
    fn sell(amount: u64) -> DropsetQuoteParams {
        DropsetQuoteParams {
            input_mint: Pubkey::from([1u8; 32]),
            output_mint: Pubkey::from([2u8; 32]),
            ..buy(amount)
        }
    }

    /// A one-vault market with a single live bid at price 1.0 and
    /// `bid_size` quote available.
    fn one_bid_market(bid_size: u64) -> Vec<u8> {
        bid_market(&[&[(px(10_000_000, 0), bid_size)]])
    }

    /// A sell that the bids absorb whole quotes the full fill. It reaches
    /// both the sell side `side_for` resolves and the `Price::ZERO`
    /// no-bound sentinel: the simulator refuses a sell bounded by the buy
    /// sentinel, so a wrong sentinel would make this a cannot-fill.
    #[test]
    fn quote_sell_against_bid_levels() {
        let amm = localnet(&one_bid_market(500_000));
        let q = amm.quote(&sell(500_000)).unwrap();
        assert_eq!(q.in_amount, 500_000, "the whole input is consumed @1.0");
        assert_eq!(q.out_amount, 500_000, "fills the whole bid level");
        assert_eq!(q.fee_amount, 0);

        // A bid at 2.0 pays two quote atoms per base atom sold.
        let amm = localnet(&bid_market(&[&[(px(20_000_000, 0), 1_000_000)]]));
        let q = amm.quote(&sell(500_000)).unwrap();
        assert_eq!(q.in_amount, 500_000);
        assert_eq!(q.out_amount, 1_000_000, "the bid's whole quote @2.0");
    }

    /// Each side walks only its own book: a buy against bids alone, or a
    /// sell against asks alone, fills nothing.
    #[test]
    fn each_side_walks_only_its_own_book() {
        assert_eq!(
            localnet(&one_bid_market(500_000)).quote(&buy(1)),
            Err(AmmError::CannotFill {
                requested: 1,
                fillable: 0,
            }),
            "a buy does not take bids",
        );
        assert_eq!(
            localnet(&one_ask_market(500_000)).quote(&sell(1)),
            Err(AmmError::CannotFill {
                requested: 1,
                fillable: 0,
            }),
            "a sell does not take asks",
        );
    }

    /// The sell mirror of `an_input_past_the_depth_cannot_fill`: base past
    /// the bids' depth is not quoted as the partial it would fill.
    #[test]
    fn a_sell_past_the_depth_cannot_fill() {
        let amm = localnet(&one_bid_market(500_000));
        assert_eq!(
            amm.quote(&sell(1_000_000)),
            Err(AmmError::CannotFill {
                requested: 1_000_000,
                fillable: 500_000,
            }),
        );
        let amm = localnet(&bid_market(&[&[]]));
        assert_eq!(
            amm.quote(&sell(1)),
            Err(AmmError::CannotFill {
                requested: 1,
                fillable: 0,
            }),
        );
    }

    /// Three vaults resting eight bids each at 1.0, 1_000 quote apiece: 24
    /// legs of depth, past `MAX_LEGS_PER_SWAP`, so a sell fills exact-in
    /// only up to the cap's worth.
    #[test]
    fn a_sell_deeper_than_the_leg_cap_cannot_fill_past_the_cap() {
        let bids = [(px(10_000_000, 0), 1_000u64); 8];
        let amm = localnet(&bid_market(&[&bids, &bids, &bids]));
        let cap = u64::from(crate::matching::MAX_LEGS_PER_SWAP);

        let q = amm.quote(&sell(cap * 1_000)).unwrap();
        assert_eq!(q.in_amount, cap * 1_000, "exactly the cap fills whole");
        assert_eq!(q.out_amount, cap * 1_000);
        assert_eq!(
            amm.quote(&sell(20_000)),
            Err(AmmError::CannotFill {
                requested: 20_000,
                fillable: cap * 1_000,
            }),
            "depth beyond the cap is unreachable in one take",
        );
    }

    /// A level-capped sell leg that leaves a base remainder too small to
    /// earn one quote atom at the next bid strands it, so the take reverts.
    #[test]
    fn a_sell_sub_atom_remainder_cannot_fill() {
        // 100 quote at 1.0, then 100 quote at 0.5.
        let amm = localnet(&bid_market(&[&[
            (px(10_000_000, 0), 100),
            (px(50_000_000, -1), 100),
        ]]));
        assert_eq!(amm.quote(&sell(100)).unwrap().in_amount, 100);
        assert_eq!(
            amm.quote(&sell(101)),
            Err(AmmError::CannotFill {
                requested: 101,
                fillable: 100,
            }),
            "1 base atom earns no quote at 0.5",
        );
        assert_eq!(
            amm.quote(&sell(102)).unwrap().out_amount,
            101,
            "2 base atoms earn one quote atom at 0.5",
        );
    }

    #[test]
    fn zero_input_is_safe() {
        let data = one_ask_market(500_000);
        let amm =
            DropsetAmm::from_account(Deployment::Localnet, MARKET, DROPSET_ID, &data).unwrap();
        let q = amm
            .quote(&DropsetQuoteParams {
                input_mint: Pubkey::from([2u8; 32]),
                output_mint: Pubkey::from([1u8; 32]),
                amount: 0,
                now_slot: SlotTime::new(10),
                now_unix: WallTime::new(1_700_000_010),
            })
            .unwrap();
        assert_eq!(q, DropsetQuote::default());
    }

    fn swap_params() -> DropsetSwapParams {
        DropsetSwapParams {
            taker: Pubkey::from([8u8; 32]),
            source_mint: Pubkey::from([2u8; 32]),
            destination_mint: Pubkey::from([1u8; 32]),
            taker_base_account: Pubkey::from([10u8; 32]),
            taker_quote_account: Pubkey::from([11u8; 32]),
            base_token_program: Pubkey::from([12u8; 32]),
            quote_token_program: Pubkey::from([13u8; 32]),
            amount_in: 1_000_000,
            limit_price_bits: Price::INFINITY.as_u32(),
        }
    }

    /// The router path's `swap_exact_in`: 13 accounts in the program's
    /// order, the router-named authority as a read-only signer, and no fee,
    /// associated-token or system program.
    #[test]
    fn swap_instruction_is_swap_exact_in() {
        let data = one_ask_market(500_000);
        let amm = DropsetAmm::from_account(Deployment::Mainnet, MARKET, DROPSET_MAINNET_ID, &data)
            .unwrap();
        let p = swap_params();
        let ix = amm.swap_instruction(&p).unwrap();
        assert_eq!(ix.program_id, DROPSET_MAINNET_ID);
        assert_eq!(ix.accounts.len(), SWAP_ACCOUNTS_LEN);
        assert_eq!(SWAP_ACCOUNTS_LEN, 13);
        assert_eq!(amm.accounts_len(), SWAP_ACCOUNTS_LEN);

        let keys: Vec<Pubkey> = ix.accounts.iter().map(|m| m.pubkey).collect();
        assert_eq!(
            keys,
            vec![
                p.taker,
                MARKET,
                Pubkey::from([1u8; 32]),
                Pubkey::from([2u8; 32]),
                p.base_token_program,
                p.quote_token_program,
                p.taker_base_account,
                p.taker_quote_account,
                amm.leg_info()[0].treasury,
                amm.leg_info()[1].treasury,
                CLOCK_SYSVAR,
                event_authority(&DROPSET_MAINNET_ID),
                DROPSET_MAINNET_ID,
            ],
        );
        // The taker signs the input transfer and pays nothing: read-only.
        assert!(ix.accounts[0].is_signer && !ix.accounts[0].is_writable);
        let writable: Vec<usize> = (0..ix.accounts.len())
            .filter(|&i| ix.accounts[i].is_writable)
            .collect();
        assert_eq!(
            writable,
            vec![1, 6, 7, 8, 9],
            "market, taker accounts, treasuries"
        );
        assert!(
            !keys.contains(&ASSOCIATED_TOKEN_PROGRAM_ID) && !keys.contains(&SYSTEM_PROGRAM_ID),
            "no account-creating programs on the exact-in take",
        );
        // Args: discriminator, side, amount_in, limit_price_bits — no
        // `min_out`, no platform fee.
        let disc = crate::generated::instructions::SWAP_EXACT_IN_DISCRIMINATOR;
        assert_eq!(ix.data[..disc.len()], disc[..]);
        assert_eq!(ix.data.len(), disc.len() + 1 + 8 + 4);
        let args = &ix.data[disc.len()..];
        assert_eq!(args[0], SwapSide::Buy as u8, "quote in, base out is a buy");
        assert_eq!(args[1..9], p.amount_in.to_le_bytes());
        assert_eq!(args[9..13], p.limit_price_bits.to_le_bytes());
    }

    #[test]
    fn plain_swap_instruction_shape() {
        let data = one_ask_market(500_000);
        let amm = DropsetAmm::from_account(Deployment::Mainnet, MARKET, DROPSET_MAINNET_ID, &data)
            .unwrap();
        let min_out = 123_456_789u64;
        let ix = amm.plain_swap_instruction(&swap_params(), min_out).unwrap();
        // Args after the 1-byte discriminator: side u8, amount_in u64,
        // limit_price_bits u32, min_out u64, platform_fee_bps u16.
        assert_eq!(ix.data.len(), 1 + 1 + 8 + 4 + 8 + 2);
        assert_eq!(
            ix.data[14..22],
            min_out.to_le_bytes(),
            "min_out is passed through"
        );
        assert_eq!(ix.program_id, DROPSET_MAINNET_ID);
        assert_eq!(amm.program_id(), DROPSET_MAINNET_ID);
        assert!(
            ix.accounts.iter().all(|m| m.pubkey != DROPSET_ID),
            "a mainnet swap never names the localnet id"
        );
        assert_eq!(ix.accounts[15].pubkey, event_authority(&DROPSET_MAINNET_ID));
        assert_eq!(ix.data[0], 9, "swap discriminator");
        // The optional platform-fee group still occupies its two slots on this
        // no-fee path — Anchor encodes an absent optional account as the
        // program id rather than by shortening the list.
        assert_eq!(ix.accounts.len(), PLAIN_SWAP_ACCOUNTS_LEN);
        assert_eq!(
            ix.accounts[11].pubkey, DROPSET_MAINNET_ID,
            "absent platform_fee_authority is the program-id sentinel"
        );
        assert_eq!(
            ix.accounts[12].pubkey, DROPSET_MAINNET_ID,
            "absent platform_fee_ata is the program-id sentinel"
        );
        assert_eq!(ix.accounts[13].pubkey, ASSOCIATED_TOKEN_PROGRAM_ID);
        assert_eq!(ix.accounts[14].pubkey, SYSTEM_PROGRAM_ID);
        // The router path never declares a fee: `platform_fee_bps` is the
        // trailing `u16` of the arg struct.
        let bps = u16::from_le_bytes([ix.data[ix.data.len() - 2], ix.data[ix.data.len() - 1]]);
        assert_eq!(bps, 0, "the router path declares no platform fee");
    }

    #[test]
    fn is_active_reflects_matchable_vaults() {
        use crate::layout::MarketHeader;
        use bytemuck::Zeroable;

        // One live ask -> active.
        let live = one_ask_market(500_000);
        let amm =
            DropsetAmm::from_account(Deployment::Localnet, MARKET, DROPSET_ID, &live).unwrap();
        assert!(amm.is_active());
        assert_eq!(amm.label(), "Dropset");
        assert!(!amm.supports_exact_out());

        // No vaults -> inactive.
        let empty = build_market(MarketHeader::zeroed(), &[]);
        let amm =
            DropsetAmm::from_account(Deployment::Localnet, MARKET, DROPSET_ID, &empty).unwrap();
        assert!(!amm.is_active());
    }

    /// A well-formed book owned by any program but the deployment's is
    /// refused: on mainnet, a lookalike owned by the localnet-id program
    /// (whose secret is committed) must never be quoted from.
    #[test]
    fn a_lookalike_owner_is_refused() {
        let data = one_ask_market(500_000);
        for owner in [DROPSET_ID, Pubkey::new_unique()] {
            assert_eq!(
                DropsetAmm::from_account(Deployment::Mainnet, MARKET, owner, &data).err(),
                Some(AmmError::WrongOwner {
                    expected: DROPSET_MAINNET_ID,
                    found: owner,
                }),
            );
        }
        assert_eq!(
            DropsetAmm::from_account(Deployment::Localnet, MARKET, DROPSET_MAINNET_ID, &data).err(),
            Some(AmmError::WrongOwner {
                expected: DROPSET_ID,
                found: DROPSET_MAINNET_ID,
            }),
        );
        // The owner is checked before the bytes are read: junk under a wrong
        // owner reports the owner, not a layout error.
        assert!(matches!(
            DropsetAmm::from_account(Deployment::Mainnet, MARKET, DROPSET_ID, &[0u8; 3]).err(),
            Some(AmmError::WrongOwner { .. }),
        ));
    }

    #[test]
    fn quote_rejects_foreign_mints() {
        let data = one_ask_market(500_000);
        let amm =
            DropsetAmm::from_account(Deployment::Localnet, MARKET, DROPSET_ID, &data).unwrap();
        let err = amm.quote(&DropsetQuoteParams {
            input_mint: Pubkey::from([3u8; 32]),
            output_mint: Pubkey::from([1u8; 32]),
            amount: 1,
            now_slot: SlotTime::new(0),
            now_unix: WallTime::new(0),
        });
        assert_eq!(err, Err(AmmError::MintMismatch));
    }
}
