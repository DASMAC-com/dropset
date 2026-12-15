<!-- cspell:word toggleable -->

# Leader operations

A leader joins a market by calling `CreateVault` to allocate a vault
sector (paying the market's create-vault fee, `market.fee_config`), then
seeding the vault with their
first `Deposit`, then `SetLiquidityProfile` to lay down their bid/ask
ladder as offsets from a reference price. From there, steady-state
activity is just `SetReferencePrice` on the hot path — sliding the
whole ladder by updating a single anchor price. `SetLiquidityProfile` can
be re-called to reshape the ladder as needed.

Authority gates and pointer validation are uniform across all
instructions in this section; see **Caller mechanics**.

## CreateVault

Called by anyone to allocate a vault sector and become its leader.
The caller transfers `market.fee_config.atoms` of
`market.fee_config.mint` to the Registry's fee ATA
(`get_associated_token_address_with_program_id` over
`(registry_pda, fee_config.mint, token_program)`) — unless the signer
is an admin (fee
waived; admins may also pass a separate `leader: Pubkey` argument to
open a vault on someone else's behalf — that pubkey becomes
`Vault.leader`). The caller passes the fee mint and its owning token
program; the program reads the token program from the **mint's account
`owner`** (validating `token_program == fee_config.mint.owner`) to both
derive the fee ATA above and issue the transfer CPI — classic SPL
Token and Token-2022 derive different ATAs for the same mint, so the
program is never assumed. If `fee_config.mint` carries the Token-2022
transfer-fee extension, the amount landing in the fee ATA is less than
`atoms`; admins should configure only mints without a transfer fee
(see `SetMarketFeeConfig`).

Caller arguments stamped onto the vault:

- `perf_fee_rate: Ppm32` — at most 1,000,000 (100%,
  `InvalidPerfFeeRate`); retunable post-open via `SetPerfFeeRate`.
- `quote_authority: Address` — **must not be `Address::default()`**;
  the zero address is rejected with `ZeroAddress`. Having no private
  key, it would quote-brick the vault, since `SetReferencePrice` /
  `SetLiquidityProfile` gate on `signer == quote_authority`. (The
  free-list emptiness marker is `Vault.leader`, not this field — see
  **Storage layout**.) A caller
  that wants no separate delegation passes the leader's own pubkey
  rather than a `None`/default sentinel. Rotatable post-open via
  `SetQuoteAuthority`.
- `allow_outside_depositors: bool` — toggleable post-open via
  `SetAllowOutsideDepositors`.
- `name: String` — the vault's label, after `leader_override` on the
  wire. Validated under the name rules (see **Vault**) and copied into
  the fixed field before the sector is allocated: an invalid name
  rejects with `InvalidVaultName`, a taken one with `VaultNameTaken`.
  Empty leaves it unset. The leader renames it post-open via
  `SetVaultName`.

**`leader` resolution.** Every `CreateVault` takes a
`leader_override: Address` argument. A non-admin caller must pass
either `Address::default()` (use signer) or their own pubkey —
otherwise the instruction rejects with `LeaderOverrideNotAllowed`.
Admins may pass any pubkey; that pubkey is stamped as
`Vault.leader`. Passing `Address::default()` on the admin path uses
the admin signer as the leader (same as the non-admin path).

**One open vault per leader per market.** After resolving the leader
and before charging the fee, the instruction scans the market's slab
and rejects with `LeaderAlreadyLeadsVault` if any occupied sector that
is frozen, or not tombstoned, already carries that leader. The scan
is O(slab) on a cold path: the active set is capped at
`max_vaults_per_market` (a `u8`), and tombstoned and free sectors add
to the slab beyond it. The guard is unconditional, so it binds on the
admin `leader_override` path too. The maker bot keys the fills it
attributes per market, not per vault, so a second live vault under the
same leader would silently clobber its inventory accounting; the guard
makes that routing invariant true by construction. It is per-market
by design — a global guard would need a per-leader PDA written on
every create, close and reclaim. A frozen vault counts until Reclaim;
an unfrozen tombstone does not (see **Frozen and tombstoned vaults**).
`CreateVault` stays single-signer.

Side effect: the instruction stamps `Vault.min_leader_share` from the
market's `MarketHeader.default_min_leader_share` (the skin-in-the-game
floor this vault will be held to; admin-overridable per vault via
`SetMinLeaderShare`). The vault is otherwise initialized empty
(`base_atoms`, `quote_atoms`, `total_shares`, `leader_shares`, `hwm`,
`frozen`, `outside_deposits_approved` all zero); the leader seeds
inventory with their first `Deposit` (see **Depositor operations**
below). Because `outside_deposits_approved` starts at 0, a new vault
cannot take outside baskets until an admin calls
`SetOutsideDepositsApproved` — see **Leader operations**.

If this market's `fee_config.mint` changes (via `SetMarketFeeConfig`)
after this vault was opened, old fees remain in the prior registry fee
ATA and admins sweep both — the vault itself is unaffected.

The new vault is inserted via the **Insert** operation in **Storage layout**
(O(1); reuses a freed sector when available). Unless
`active_count < registry.max_vaults_per_market`, `CreateVault` fails with
`VaultCapExceeded`, and the caller must wait for closes to bring the count below
the cap: more than one when an admin lowered the cap below the count (see
**SetMaxVaultsPerMarket**).

## SetLiquidityProfile

Setup-and-reshape path. Writes the full `LiquidityProfile` — all levels
expressed in ppm/bps and slot offsets, never absolute. Called after
seeding the vault and any time the leader wants to reshape their
ladder.

**No write-time validation.** The profile bytes are stored raw. The one
domain guard is that the signer equals the target vault's
`quote_authority` — the same single gate `SetReferencePrice` applies,
because the two share one kernel (see **ASM fast path** below).

**Per-side collateral invariant.**

```text
Σ bids[i].size_bps ≤ 10000
Σ asks[i].size_bps ≤ 10000
```

A sum of exactly 10000 commits the full inventory leg across the
ladder; smaller sums leave an unallocated reserve. The invariant is
enforced **at match time only**: a side whose sum exceeds 10000 is
skipped during book construction (its levels don't materialize) rather
than aborting the taker's swap — see **Order matching → Book
construction**. That skip is what makes an over-cap side safe, so the
write path does not re-check it; off-chain, the SDK simulator and the
maker bot's ladder builder mirror the same sum, so an honest leader
never arms a dark side by accident.

**No reference-price pre-condition.** A ladder may be written before the
vault's first `SetReferencePrice`. The profile is purely relative (ppm
offsets from the reference price), but a price-less vault fails
`has_valid_reference_price()` and is skipped whole *before* the flush
block, so the ladder never materializes to garbage absolute prices and
`FLUSH_BIT` simply stays armed until a real price lands. The natural
lifecycle order is still open → seed via `Deposit` →
`SetReferencePrice` → `SetLiquidityProfile`; arming it out of order is
inert self-grief, not a state the protocol has to reject.

Occupancy and `frozen` are likewise not re-read: a write to a free-listed
sector is inert (it cannot touch the free-list links or re-enter the book
— see **Caller mechanics → Authority**), and re-quoting a frozen vault is
a no-op because matching skips it.

The instruction reads and increments `market.nonce`, writes
the old value (OR'd with `FLUSH_BIT`) to `reference_price.stamp`,
and leaves `reference_price.price` and `reference_price.quote_slot`
unchanged. Bumping the nonce on reshape means the new ladder takes
fresh time priority at match time; otherwise a leader could quietly
reshape into a more aggressive ladder while keeping a stale stamp
that beats fresher quotes from other vaults at the same price. The
next taker re-materializes `Vault.remaining` from the new profile
and current inventory.

**ASM fast path.** Like `SetReferencePrice`, this discriminator is
handled in the hand-written sBPF entrypoint (`src/asm/entrypoint.s`) in
the default `asm-entrypoint` build, sharing that file's preamble with
its sibling and diverging only at the payload: one `sol_memcpy_` of the
288-byte profile blob from the instruction data into `Vault.profile`,
metered at `max(10, len / 250)` compute units versus roughly 72 for a
hand-rolled chunked copy. It mirrors the solana-free
`write_liquidity_profile` kernel
(`state/market/liquidity_profile.rs`) byte-for-byte, over the shared
`quote_write` half. On litesvm the fast path costs ~59 CU versus ~324
for the Rust entrypoint — a ~82% saving, and only 12 CU more than the
two-store `SetReferencePrice` path despite writing 288 bytes.
`tests/asm_parity.rs` deploys the reference build beside it and asserts
both write the same bytes to the same offsets — including that the write
moves *nothing* outside `market.nonce`, the target sector's
`reference_price.stamp`, and its `profile`.

The fast path does **not** bound the instruction-data length before the
copy — a settled decision, not an outstanding gap, since these paths
trust the market maker to call them correctly. Surplus bytes are a
non-event: every read is a fixed width at a fixed offset — `vault_idx` at
`+1`, then the 288-byte blob at `+5`, a maximum extent of
`ix_data + 293` — so nothing scans and bytes past that are never read. A
truncated call does diverge from the reference
build (which rejects it at deserialization), but only ever harms its own
caller: under 261 bytes it faults and the caller's own transaction fails;
at 261–292 it copies the trailing program-id bytes — public data — into
the caller's own ladder and succeeds silently. Every SDK builder emits
the full 293 bytes.

Neither case can be turned into an injection. The copy length is a
constant, never payload-derived, and the destination is the fixed
`(vault + 288, 288)` window. The one attacker-controlled input to that
destination — `vault_idx` — cannot select a sector the caller does not
already own: it is bounds-checked twice (the index against the slab
length, then the vault's end against `data_len`), and the resulting
sector's `quote_authority` has been compared against the signer over all
32 bytes. So malformed data cannot touch another vault, the header beyond
the nonce, or any accounting field.

Nor can a garbled ladder brick the market for anyone else. `Level` is
all-`Pod`, so arbitrary bytes are a *valid* `LiquidityProfile` — no
invalid bit patterns, no UB — and every match-time consumer of one is a
total function: `materialize_remaining` zeroes an over-cap side out of
the book rather than aborting the take, `level_fill_atoms` falls back to
`0`, and `flush_level_price` cannot fail (saturating subtraction plus
`Price::ZERO` fallbacks). No panic and no `Err`, so no
taker is ever blocked. The blast radius is exactly one leader garbling
their own quotes, self-healing on their next valid submit — worth less
than the hot-path CU a length check would cost. Like the other
structural asymmetries, it is mapped by the parity tests, not equated.
