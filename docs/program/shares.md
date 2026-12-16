<!-- cspell:word hyperliquid -->

# Shares

Shares are **never SPL tokens** — neither the leader's stake nor an
outside depositor's. The leader's stake is tracked as
`Vault.leader_shares`; every outside depositor's stake is tracked as
`shares` on a per-depositor **`VaultDepositor`** account (see
**Depositor positions and cost basis**). Both are pure on-vault
bookkeeping: nothing lives in an ATA, so the skin-in-the-game floor
cannot be evaded by moving shares to an alt wallet and no token
accounts are loaded at check time.

This makes a vault position **non-transferable and non-composable** —
a depositor exits by `Withdraw`, not by sending shares to someone
else (the Hyperliquid / Drift vault model). The trade is deliberate:
positions are not a tradeable secondary asset, but in exchange the
vault stores each depositor's cost basis authoritatively on-chain,
with no lot-attribution ambiguity and no reliance on transfer-history
reconstruction. CLMM-style fungible/NFT shares were rejected because
Dropset positions are fungible *within* a vault (a pro-rata basket,
no price range), so neither a fungible mint nor a position NFT buys
anything the `VaultDepositor` doesn't.

Invariant: `leader_shares + Σ VaultDepositor.shares == total_shares`.

## Depositor positions and cost basis

Each outside depositor's position in a vault is a `VaultDepositor`
account — one per `(vault, owner)` pair, PDA-seeded by
`("vault_depositor", market, sector_idx, owner)`. The vault is
identified by its `(market, sector_idx)` rather than a single derived
vault address, because vaults are slab sectors inside the market
account, not standalone PDAs; including `sector_idx` in the seeds means
a sector recycled across vault lifetimes derives a fresh
`VaultDepositor` address. It is the authoritative on-chain record of
both the depositor's claim and what they paid for it:

The byte-exact layout is owned by
[`state/vault_depositor.rs`](/programs/dropset/src/state/vault_depositor.rs)
(`VaultDepositorHeader`) and canonicalized in the IDL. It binds
`(market, sector_idx, owner)` — all PDA-seed inputs, so the account is
**non-transferable** (no authority field to reassign) — and carries the
`shares` claim plus the cost-basis fields. The load-bearing invariants:

- **Share claim (I6 term).** `shares` is this depositor's term of the
  vault invariant `leader_shares + Σ VaultDepositor.shares == total_shares`.
- **Two principal measures.** `net_deposits` is the quote-denominated
  basis of the **remaining** position
  (`Σ (quote_in + base_in × entry_ref)` over deposits, reduced by the
  withdrawn slice on `Withdraw`) — the basis the unrealized PnL is measured
  against.
  `gross_deposited` is **monotonic** lifetime contributions, **never
  reduced on withdraw** — the stable denominator for an all-time
  return %.
- **Realized-PnL decomposition.** `realized_pnl` (signed — a withdrawal
  can realize a loss) splits as
  `realized_yield + realized_price == realized_pnl`. Discarded when the account
  closes at zero shares. `realized_price` is the base leg's move against
  the entry reference, named for the asset rather than for FX, since a
  market's pair need not be a currency pair.
- **Layout.** The header is 216 bytes, by concern (see **Conventions**):
  identity (`market`, `sector_idx`, `owner`), then the basis pair
  (`entry_ref_price` at the 4-aligned offset 68, `entry_vps`), then the
  ledger (`shares`, the principal measures, `opened_at`, the three
  realized accumulators), then the bump, then a 79-byte reserve. Each
  position is funded to its rent minimum at the current rate, refunded
  on close. **Carve
  options:** sized for six nameable fields, doubled.

The cost basis is a shares-weighted average over deposits:
`entry_ref_price` (a `Price`, the average reference quote-per-base) and
`entry_vps` (average VPS, `L / total_shares`, Q32.32 like `Vault.hwm`).
Every basis field is captured from **on-chain** state at deposit
time — `entry_vps` from the vault's `L / total_shares`,
`entry_ref_price` from the leader's live `ReferencePrice`. No oracle
is needed to *record* basis; a price feed is only needed at *display*
time, to mark a position's current value (`ref_now`).

**Top-off (deposit into an existing position).** A second deposit
merges the new lot into the running averages, weighted by shares
(`s` = prior `shares`, `Δs` = `shares_out` this deposit; `base_in`,
`quote_in` = this deposit's basket):

```text
shares'          = s + Δs
entry_vps'       = (s · entry_vps       + Δs · VPS_now) / shares'
entry_ref_price' = (s · entry_ref_price + Δs · ref_now) / shares'
net_deposits'    = net_deposits + (quote_in + base_in · ref_now)
gross_deposited' = gross_deposited + (quote_in + base_in · ref_now)
```

**PnL decomposition (display only).** The protocol math stays
oracle-free (it stores basis, not PnL); a UI marks a position to a
display price `ref_now` (the live `ReferencePrice`, or an external FX
feed). Both `entry_ref_price` and `ref_now` are `Price` values,
decoded to a common scale before the arithmetic below (see **Price**).
For a position of `shares` in a vault holding `B` base / `Q`
quote atoms over `S_tot` total shares, the current basket is
`base_out = shares × B / S_tot`, `quote_out = shares × Q / S_tot`,
and:

```text
current_value     = quote_out + base_out × ref_now
value_at_entry_fx = quote_out + base_out × entry_ref_price
yield_pnl         = value_at_entry_fx − net_deposits       # spread, ex-FX
fx_pnl            = base_out × (ref_now − entry_ref_price)  # FX direction
net_pnl           = current_value − net_deposits = yield_pnl + fx_pnl
```

`yield_pnl` is the depositor's share of spread capture vs. adverse
selection, valued at constant FX; `fx_pnl` is the directional move of
the underlying pair on the base they hold. Together they are the
per-depositor form of the **APR (leader skill) × basket price move
(directional)** split in **APR / yield accounting**. Because the
position is soulbound, the basis is always the depositor's own — there
is no transfer or lot-attribution ambiguity to resolve.

Two caveats on these display figures:

- **The yield/FX split is exact in total but approximate per leg.**
  `net_pnl` is always exact (the `entry_ref_price` terms cancel). But
  `fx_pnl` marks the *current* base holding `base_out` against the
  *shares-weighted* `entry_ref_price`, while a lot's real FX exposure
  is base-weighted; across top-offs at different reference prices the
  yield/FX attribution drifts (bounded by `base_out ×` the spread of
  entry prices, worst under large FX moves between top-offs). The two
  legs always sum back to the exact `net_pnl`.
- **"Yield since open %" is a separate, geometric metric.** The
  headline `VPS_now / entry_vps − 1` is the FX-neutral, oracle-free
  VPS growth — the per-depositor APR. It is **not** equal to
  `yield_pnl / net_deposits`: VPS is a geometric measure
  (`L = isqrt(base × quote)`), whereas `yield_pnl` is an arithmetic
  constant-FX quote value, so the two diverge as the inventory ratio
  moves. Show the VPS ratio as the headline % and `yield_pnl` as the
  dollar attribution; don't derive one from the other.

**All-time PnL.** The figures above are **unrealized** — they cover
only the shares still in the vault. Each `Withdraw` crystallizes the
withdrawn slice into the account's `realized_*` accumulators (see
**Withdraw**), so a depositor's lifetime figures add the two:

```text
all_time_yield = realized_yield + yield_pnl
all_time_fx    = realized_price + fx_pnl
all_time_pnl   = realized_pnl   + net_pnl = all_time_yield + all_time_fx
all_time_pct   = all_time_pnl / gross_deposited
```

The percentage uses `gross_deposited`, not `net_deposits`:
`net_deposits` is the basis of the **remaining** position and shrinks
pro-rata on withdraw, so dividing by it would make the headline
percentage jump every time a depositor takes profit. `gross_deposited`
only ever grows, so it is both "total deposited" and a stable
denominator — the same convention a CLMM venue uses when it bases
position PnL% on lifetime deposits. Because the account is closed at
zero shares, these figures span from the first deposit to a full
exit; carrying them across a close-and-reopen needs an external
indexer.

Note the realized accumulators are marked at the vault's **on-chain
`reference_price`** at each withdrawal, whereas the unrealized
`yield_pnl` / `fx_pnl` use the display `ref_now` — which may be an
external feed. So when the display price differs from the on-chain
reference, only the **totals** (`all_time_pnl`) reconcile across the
realized/unrealized boundary; the per-leg yield/FX split does not.

### Leader-and-depositor invariant

A vault's leader never holds a `VaultDepositor` on that same vault. The
leader's stake is `leader_shares`; a second, PDA-held claim beside it
would let one key sit on both sides of every leader-versus-depositor
gate. Each of the three ways a key can end up as both is closed:

- **Deposit** rejects the leader's signer, whose deposits go through
  `DepositLeader` and carry no PDA.
- **CreateVault** cannot collide: a fresh sector has no depositor PDAs,
  and a recycled one has none left. The reclaim runs only once
  `total_shares` reaches zero, which by invariant I6 means every
  depositor's `shares` are zero, and `Withdraw` closes a `VaultDepositor`
  as its shares hit zero.
- **SetLeader** rejects a new leader whose `VaultDepositor` on the
  vault is live (`NewLeaderIsDepositor`).

Overlap **across** vaults stays allowed. Every withdraw gate compares
against the withdrawn vault's own leader, so leading vault A while
depositing on vault B is harmless.

### Admin force-withdraw (feature-gated)

The `force_withdraw_depositor` instruction lives behind the
`admin-teardown` Cargo feature (see **Account lifecycle and rent
reclamation**) and lets an admin pay a depositor out and close
their `VaultDepositor` PDA without the depositor's signature. Its
sole purpose is to make markets fully drainable for the testnet /
early-mainnet redeploy cycle; a later upgrade may remove it.

- **Signer.** `signer ∈ registry.admins`.
- **Vault state.** Active, frozen, or tombstoned. **Reclaimed**
  sectors (on the free DLL, `leader == Pubkey::default()`) carry
  no depositors by invariant — by the prescribed teardown ordering,
  every `VaultDepositor` is closed before the vault is allowed to
  reach Reclaimed, so this case does not arise. The instruction
  rejects Reclaimed sectors as a defense-in-depth check.
- **Effect.** Mechanically identical to outside-depositor
  `Withdraw` (see below) with two differences:
  - the signer check is `signer ∈ registry.admins` instead of
    "signer matches the `VaultDepositor` PDA seeds";
  - the payout target is the depositor's `(base_mint, quote_mint)`
    ATAs, created via `init_if_needed` if absent. The admin is
    never a possible payout target — funds always land with the
    `owner`, not the caller.
- **ATA rent.** If `init_if_needed` allocates a fresh ATA for the
  `owner`, the calling admin pays the ATA's rent (the rent minimum for
  a token account at the current rate). This is
  a deliberate operational cost on the teardown wallet, not on the
  depositor — by symmetry with the rest of the teardown surface,
  the admin running the wind-down bears all the new-account rent.
- **Rent (PDA).** The closed `VaultDepositor` PDA's lamports are
  refunded to its `owner`, the same as the existing close-on-empty
  path. The depositor's PDA rent is always the depositor's, even
  when the admin initiated the close.
- **Counter.** `MarketHeader.outstanding_vault_depositors` is
  decremented by one — the same decrement the close-on-empty path
  performs.

The instruction is the same logic as `Withdraw` for the depositor
slice `shares_in = VaultDepositor.shares` — same basket math, same
realized-PnL accumulator updates, same vault `total_shares` /
`base_atoms` / `quote_atoms` decrements — just with the signer
gate widened. There is no separate accounting path.

A sibling `force_withdraw_leader` covers the leader's stake, which
lives in `vault.leader_shares` rather than on a `VaultDepositor`
PDA and is therefore not reachable via the depositor variant. Same
admin gate, same payout-to-stake-holder rule (funds always land
with `vault.leader`, never with the calling admin; a payout account
other than the leader is rejected with `LeaderAccountMismatch`), and
the same
admin-pays-ATA-rent rule on `init_if_needed`. Vault state: active,
frozen, or tombstoned — Reclaimed sectors are rejected (the
sector's leader pubkey has already been zeroed). Mechanically it
is the same logic as leader-path `Withdraw` for
`shares_in = vault.leader_shares` with the signer check widened to
`signer ∈ registry.admins`. Because the leader has no PDA, there
is no PDA rent to refund — the only state change is the
share/atom decrement and, once `total_shares == 0`, the vault
sector reclaims to the free DLL.
