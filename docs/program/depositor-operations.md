# Depositor operations

`Deposit` and `Withdraw` use the same pointer validation as leader
ix (see **Caller mechanics**), and the same instruction discriminants
for both the leader and outside depositors. The path splits
internally on `signer == vault.leader`: the leader updates
`Vault.leader_shares` directly, while outside depositors update
`shares` on their `VaultDepositor` account (PDA seeded by
`("vault_depositor", market, sector_idx, owner)`; see **Depositor
positions and cost basis**). The `VaultDepositor` account is required on the
outside path — `init_if_needed` on `Deposit`, `close`-on-empty on
`Withdraw` — and **omitted on the leader path**. No SPL share mint or
ATA exists anymore; shares are pure on-vault bookkeeping on both
paths.

Both `Deposit` and `Withdraw` realize the vault first — see
**Vault → Realize**.

## Deposit

Caller sizes the deposit by **one leg** — a base amount *or* a quote
amount — and passes a max basket `(max_base_in, max_quote_in)` for
slippage protection. The args are `vault_idx: u32` (which vault on
the market) plus two scalar legs `base_in: u64, quote_in: u64` (and
`max_base_in: u64, max_quote_in: u64`):
the depositor commits the leg they hold by setting it non-zero and
leaves the other at `0` ("add 1,000 USDC" →
`quote_in = 1_000e6, base_in = 0`), and the matching leg follows from
the vault's current ratio, mirroring the linked inputs in the deposit
UI. Single-leg-ness is a
**runtime** invariant, not a type-level enum: the handler enforces
`require!((base_in > 0) ^ (quote_in > 0), SingleLegRequired)`, so
exactly one leg must be non-zero on a (non-seeding) outside deposit.
The sized leg fixes `shares_out`, and the basket is then derived from
`shares_out` at the current ratio:

```text
shares_out =
  floor(base_in  × total_shares / base_atoms)    // base_in  > 0
  floor(quote_in × total_shares / quote_atoms)   // quote_in > 0

base_in_final  = ceil(shares_out × base_atoms  / total_shares)
quote_in_final = ceil(shares_out × quote_atoms / total_shares)
```

`shares_out` is rounded **down** and the basket **up**, so the
depositor always backs their minted shares with a full pro-rata
basket; any rounding dust stays on the depositor's side (their sized
leg is an upper bound — `base_in_final ≤ base_in` when sizing by base,
and symmetrically for quote), preserving VPS for existing depositors
(invariant I1). The instruction reverts with `BasketSlippage` if
`base_in_final > max_base_in` or `quote_in_final > max_quote_in` — the
ratio moved beyond the caller's tolerance. The basket is transferred
from the depositor to the treasuries, then:

- **Leader path** (`signer == vault.leader`): increment
  `Vault.leader_shares` by `shares_out`. No `VaultDepositor`.
- **Outside path** (`signer != vault.leader`): credit `shares_out`
  to the caller's `VaultDepositor` account (`init_if_needed`), and
  record cost basis on it (see **Depositor positions and cost
  basis** for the field semantics and the top-off merge). A first
  deposit sets `shares`, `entry_vps`, `entry_ref_price`,
  `net_deposits`, `gross_deposited`, and `opened_at`; a top-off into
  an existing account merges them shares-weighted. Requires both
  `Vault.allow_outside_depositors == 1` (leader opt-in) and
  `Vault.outside_deposits_approved == 1` (admin approval); either
  flag unset rejects the deposit. See
  **Leader operations → SetOutsideDepositsApproved**. The outside
  path also requires the vault's `ReferencePrice` to be set —
  `reference_price.price` must not be the unset sentinel (`0` or
  `u32::MAX`), else the deposit reverts with `ReferencePriceNotSet`.
  The depositor's `entry_ref_price` basis is captured from that
  price; entering against an unset reference would silently collapse
  the cost-basis math (`quote_for_base(ZERO, base) == 0`), so it is
  rejected up front. The leader path has no such gate — seeding sets
  the inventory ratio directly without recording a depositor basis.
  Last, the outside path refuses a vault whose high-water mark is
  saturated: if `Vault.hwm == u64::MAX` after the deposit's own
  realize, it reverts with `HighWaterMarkSaturated` before any
  transfer. The mark never falls, so such a vault stays closed to
  outside deposits even if its value per share later drops, and a
  depositor already in it can withdraw but not add. The leader path
  and every withdrawal, forced withdrawal included, carry no such
  check. See **Vault → Realize** for the ceiling.

**Instruction split.** The two paths are wired as separate
instructions in the program: `deposit_leader` / `withdraw_leader`
omit the `VaultDepositor` account entirely (the leader has no PDA),
and `deposit` / `withdraw` carry the PDA + basis tracking + close-
on-empty path for outside depositors. Each handler rejects the
opposite signer (the outside variants reject
`signer == vault.leader`, the leader variants reject any other
signer). The
outside-path PDA is closed back to the depositor on zero-share exit
and `MarketHeader.outstanding_vault_depositors` decremented, so the
spec's `close_market` invariant is reachable.

`Vault.total_shares` is incremented in both paths.

**Skin-in-the-game check.** After update, if the caller is not the
leader and
`leader_shares × 1_000_000 < vault.min_leader_share × total_shares`,
the instruction reverts. The floor is the vault's own
`Vault.min_leader_share`. The check uses on-vault numbers only — no
ATA load needed. See **Vault → Skin-in-the-game floor**.

**Seeding (first deposit).** If `total_shares == 0`, the vault has
never been seeded. There is no ratio yet to derive one leg from, so
single-leg sizing does not apply: the first depositor **must** be the
leader and must supply both legs explicitly,
`base_in > 0 && quote_in > 0` — a zero leg would yield
`total_shares = 0` and re-trigger seeding on the next deposit (and
divide by zero in the pro-rata basket math). The instruction sets
`total_shares := isqrt(base_in × quote_in)`,
`leader_shares := total_shares`, and `hwm := Q32.32(1.0)`. No
`VaultDepositor` is created on seeding (the leader's stake lives on
`Vault.leader_shares`).

Deposits against frozen or tombstoned vaults are rejected.

## Withdraw

Caller specifies `shares_in` to burn alongside slippage bounds
`(min_base_out, min_quote_out)`. The vault delivers a pro-rata
basket:

```text
slice_base  = floor(shares_in × base_atoms  / total_shares)
slice_quote = floor(shares_in × quote_atoms / total_shares)
```

Rounding down keeps any dust in the vault for the benefit of
remaining depositors. The instruction reverts with `BasketSlippage`
if `slice_base < min_base_out` or `slice_quote < min_quote_out` — the
floored basket undershot the caller's tolerance because the vault's
ratio or `total_shares` moved (this mirrors the Deposit
`max_base_in` / `max_quote_in` guard above). Both withdraw variants
(`withdraw` and `withdraw_leader`) enforce the same two bounds.
Then:

- **Leader path** (`signer == vault.leader`): decrement
  `Vault.leader_shares` by `shares_in`. The leader has no
  `VaultDepositor`, so no basis or realized accounting applies.
- **Outside path** (`signer != vault.leader`): decrement `shares` on
  the caller's `VaultDepositor` by `shares_in` (the PDA seeds bind the
  account to `signer`, so authority is gated by ownership and
  `shares_in <= VaultDepositor.shares`). The withdrawn slice's PnL is
  crystallized and the basis reduced, per the accounting below.

On the outside path, before the basis is reduced the withdrawn
slice's PnL is added to the signed `realized_*` accumulators, marked
at the vault's current `reference_price` (`r_now`) — the same source
`entry_ref_price` was captured from, so the realized split's FX and
yield legs share one reference. `slice_base` / `slice_quote` are the
withdrawn basket above; `released_basis` is the floored slice of the
remaining basis, and `net_deposits` is reduced by exactly that:

```text
released_basis  = floor(net_deposits × shares_in / shares)
realized_price += slice_base × (r_now − entry_ref_price)
realized_yield += slice_quote + slice_base × entry_ref_price − released_basis
realized_pnl   += slice_quote + slice_base × r_now − released_basis
net_deposits'   = net_deposits − released_basis
```

`entry_vps`, `entry_ref_price`, and `gross_deposited` are left
unchanged — a proportional reduction preserves the shares-weighted
averages, and `gross_deposited` only ever grows (on deposit). When
`shares` reaches 0, `close` the account and return its rent to the
owner; this discards the accumulators, so all-time PnL spans one
open→full-exit lifetime (see
**Depositor positions and cost basis → All-time PnL**).

`Vault.total_shares` is decremented in both paths; the basket is
transferred from the treasuries to the caller.

If the caller is the leader against an **active** vault, the
post-burn ratio must remain at or above `vault.min_leader_share`.
The floor is **bypassed for frozen and tombstoned vaults** — see
**Vault → Skin-in-the-game floor** and
**Vault → Frozen and tombstoned vaults**.

If `total_shares` reaches 0 on a frozen or tombstoned vault, the
sector returns to the free list via **Reclaim** in **Storage layout**.
