//! `swap_exact_in` — the all-or-nothing take a router calls.
//!
//! A router (Titan, Jupiter) hands a venue only an input amount and reads
//! the output as a balance difference; it has no step that refunds unspent
//! input. `swap` cannot serve it: on a zero fill or a missed `min_out` it
//! soft-reverts and returns success, and on a book that runs out it fills
//! what it can and leaves the rest with the taker. Under a router, that
//! unspent input would be stranded in the router's own account.
//!
//! So this instruction runs the **same** matching walk as `swap`
//! (`swap::BookWalk::walk`) and then requires the whole `amount_in` to be
//! consumed:
//! a zero fill, a book that runs out, a limit price that stops the walk
//! early, levels that have all expired and the leg cap all end in
//! [`DropsetError::ExactInShortFill`], which reverts the transaction. The
//! output floor is the router's own concern, so there is no `min_out`, and
//! there is no platform fee — a router takes its cut on its own side.
//!
//! The accounts are `swap`'s minus the platform-fee group, the associated
//! token program and the system program, with one deliberate loosening:
//! the taker's token accounts are checked for mint and token owner only,
//! not for the associated-account derivation, so a router can pass a
//! program-derived account holding its own intermediate balance. The taker
//! is a read-only signer: it authorizes the input transfer and pays no
//! lamports, since no account is created.

extern crate alloc;

use anchor_lang::prelude::*;
// `token` is the namespace the `token::*` account constraints resolve in.
use anchor_spl::{
    token,
    token_2022::{transfer_checked, TransferChecked},
    token_interface::{Mint, TokenAccount, TokenInterface},
};

use super::{
    swap::{clock_now, fill_event, take_args, BookWalk, FilledLeg},
    transfer_in_leg,
};
use crate::{errors::DropsetError, events::FillEvent, state::Market};
use dropset_math_core::matching_math::SwapSide;

#[event_cpi]
#[derive(Accounts)]
pub struct SwapExactIn {
    /// Taker. Signs the input transfer; pays no lamports, so read-only.
    pub taker: Signer,
    /// Market the book lives on.
    #[account(mut)]
    pub market: Market,
    #[account(address = market.base_mint)]
    pub base_mint: InterfaceAccount<Mint>,
    #[account(address = market.quote_mint)]
    pub quote_mint: InterfaceAccount<Mint>,
    pub base_token_program: Interface<TokenInterface>,
    pub quote_token_program: Interface<TokenInterface>,
    /// The taker's base token account: any account on the base mint whose
    /// token owner is `taker`, not only its associated one.
    #[account(
        mut,
        token::mint = base_mint,
        token::authority = taker,
        token::token_program = base_token_program,
    )]
    pub taker_base_account: InterfaceAccount<TokenAccount>,
    /// The taker's quote token account, on the same terms.
    #[account(
        mut,
        token::mint = quote_mint,
        token::authority = taker,
        token::token_program = quote_token_program,
    )]
    pub taker_quote_account: InterfaceAccount<TokenAccount>,
    #[account(
        mut,
        associated_token::mint = base_mint,
        associated_token::authority = market,
        associated_token::token_program = base_token_program,
    )]
    pub market_base_treasury: InterfaceAccount<TokenAccount>,
    #[account(
        mut,
        associated_token::mint = quote_mint,
        associated_token::authority = market,
        associated_token::token_program = quote_token_program,
    )]
    pub market_quote_treasury: InterfaceAccount<TokenAccount>,
    pub clock: Sysvar<Clock>,
}

impl SwapExactIn {
    /// Returns the filled legs for `lib.rs` to emit, each widened by
    /// [`SwapExactIn::fill_event`], exactly as `swap` does.
    pub fn swap_exact_in(
        &mut self,
        side_u8: u8,
        amount_in: u64,
        limit_price_bits: u32,
    ) -> Result<alloc::vec::Vec<FilledLeg>> {
        let (side, limit_price) = take_args(side_u8, amount_in, limit_price_bits)?;
        let (mint_seeds, bump_arr) = self.market.signer_seed_parts();
        let (now_unix, now_slot) = clock_now(self.clock.unix_timestamp, self.clock.slot);
        let BookWalk {
            filled,
            taker_unfilled_in,
            total_out,
            total_fee,
            nonce_overflow,
            ..
        } = BookWalk::walk(
            &mut self.market,
            side,
            amount_in,
            limit_price,
            now_unix,
            now_slot,
        )?;

        // Every early stop is an error, which reverts the transaction and
        // with it every mutation the walk made, so nothing needs undoing
        // here. A nonce overflow keeps `swap`'s error; everything else that
        // leaves input unspent — no level filled, the book ran out, the
        // limit price or an expiry stopped the walk, or the leg cap did —
        // is a short fill. `taker_unfilled_in == 0` counts the exact-in
        // residue a taker-bound last leg absorbs, so a taker whose own
        // budget was the binding cap is a full fill.
        require!(!nonce_overflow, DropsetError::MathOverflow);
        require!(
            !filled.is_empty() && taker_unfilled_in == 0,
            DropsetError::ExactInShortFill
        );

        let signer_seeds_inner: [&[u8]; 3] =
            [mint_seeds[0].as_ref(), mint_seeds[1].as_ref(), &bump_arr];
        let signer_seeds: [&[&[u8]]; 1] = [&signer_seeds_inner];
        // The taker fee is already booked to the accumulators by the walk;
        // the taker receives the output net of it, as on `swap`.
        let net_out = total_out.saturating_sub(total_fee).min(u64::MAX as u128) as u64;

        // Input leg: the whole `amount_in`, through the shared inbound
        // helper and its received-amount check. Output leg: the net output,
        // signed by the market PDA. Both arms MUST stay mirror images, as on
        // `swap`.
        match side {
            SwapSide::Buy => {
                transfer_in_leg(
                    self.quote_token_program.address(),
                    self.taker_quote_account.cpi_handle_mut(),
                    self.quote_mint.cpi_handle(),
                    &mut self.market_quote_treasury,
                    self.taker.cpi_handle(),
                    amount_in,
                    self.quote_mint.decimals(),
                )?;
                if net_out > 0 {
                    let cpi = CpiContext::<_, 4>::new_with_signer(
                        self.base_token_program.address(),
                        TransferChecked {
                            from: self.market_base_treasury.cpi_handle_mut(),
                            mint: self.base_mint.cpi_handle(),
                            to: self.taker_base_account.cpi_handle_mut(),
                            authority: self.market.cpi_handle(),
                        },
                        &signer_seeds,
                    );
                    transfer_checked(cpi, net_out, self.base_mint.decimals())?;
                }
            }
            SwapSide::Sell => {
                transfer_in_leg(
                    self.base_token_program.address(),
                    self.taker_base_account.cpi_handle_mut(),
                    self.base_mint.cpi_handle(),
                    &mut self.market_base_treasury,
                    self.taker.cpi_handle(),
                    amount_in,
                    self.base_mint.decimals(),
                )?;
                if net_out > 0 {
                    let cpi = CpiContext::<_, 4>::new_with_signer(
                        self.quote_token_program.address(),
                        TransferChecked {
                            from: self.market_quote_treasury.cpi_handle_mut(),
                            mint: self.quote_mint.cpi_handle(),
                            to: self.taker_quote_account.cpi_handle_mut(),
                            authority: self.market.cpi_handle(),
                        },
                        &signer_seeds,
                    );
                    transfer_checked(cpi, net_out, self.quote_mint.decimals())?;
                }
            }
        }
        Ok(filled)
    }

    /// Widen one [`FilledLeg`] into its `FillEvent`, the same event `swap`
    /// emits for a leg.
    pub fn fill_event(&self, leg: &FilledLeg, side: u8) -> Result<FillEvent> {
        fill_event(&self.market, self.taker.address(), leg, side)
    }
}
