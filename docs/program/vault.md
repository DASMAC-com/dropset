<!-- cspell:word drawdowns -->

# Vault

A **vault** holds a leader's pooled inventory (their own inventory plus
outside depositor contributions), their `LiquidityProfile` (bids and asks
as offsets from a single reference price), and a `ReferencePrice`
they update on the hot path. Vaults live contiguously inside the
market account's sector array (see **Storage layout**). The leader
(or a delegated `quote_authority`) is the only signer that can mutate
quotes — both the `ReferencePrice` and the `LiquidityProfile`;
both the leader's stake and outside-depositor shares are non-SPL
bookkeeping (see **Shares**) — outside positions live on separate
`VaultDepositor` PDAs, so neither imposes any per-depositor storage
on the vault sector itself.

Leader-supplied prices are **not** validated on write — takers
range-check at match time, so a nonsense reference price just
renders that vault unmatchable.

The byte-exact layout of the vault sector and its inline records
(`ReferencePrice`, `LiquidityProfile`, the materialized `Remaining` /
`Position`) is owned by
[`state/market/layout.rs`](/programs/dropset/src/state/market/layout.rs)
(`Vault`, `ReferencePrice`, `Remaining`, `Position`) and canonicalized
in the IDL. Fields run by concern, with one reserve and no padding: the
identity group (DLL pointers `next` / `prev`, the 32-byte `name`, the
`leader` and `quote_authority`, and its `seq` vault number), the
`reference_price`, the ledger (pooled `base_atoms` / `quote_atoms` and
the share bookkeeping `total_shares`, `leader_shares`, `hwm`,
`perf_fee_rate`, `min_leader_share`), the flags together (`frozen`,
`allow_outside_depositors`, `outside_deposits_approved`, `tombstoned`,
`name_locked`), a 103-byte zero `_reserved`, then the `profile` ladder
and the materialized `remaining` — 1,088 bytes per sector. The DLL
pointers thread it into one of three lists (see **Storage layout**).
The reserve is the vault's single general reserve, sized at roughly
double the nameable post-launch carves (about ten percent of the
struct) and 3 mod 4 so the ladder lands on a 4-byte boundary; carves
take alignment-1 wrappers from its front. The load-bearing invariants
and rationale:

- **Inventory backs the book; treasury holds the atoms.** `base_atoms`
  backs asks, `quote_atoms` backs bids; both are pooled across the
  leader and outside depositors. The physical balance lives in the
  market-wide treasuries under the custody invariant (see
  **MarketHeader**) — the vault field is the per-vault bookkeeping
  share of it.
- **Share-accounting invariant (I6).**
  `leader_shares + Σ VaultDepositor.shares == total_shares`. Both stakes are
  non-SPL protocol bookkeeping (see **Shares**); `leader_shares` increments on
  leader `Deposit` and on `Realize` perf-fee accrual and decrements on
  leader `Withdraw`.
- **HWM monotonicity.** `hwm` is value-per-share (`L / total_shares`)
  as Q32.32 and **never decreases** — the performance fee accrues only
  when VPS exceeds the mark (see **High-water mark and performance
  fee**). `perf_fee_rate` is set at `CreateVault` and leader-retunable
  via `SetPerfFeeRate`, which realizes at the old rate first; the rate
  never enters the mark, so a change can only lift it, through that
  realize, and never lowers it.
- **Skin-in-the-game floor.** `min_leader_share` is the value enforced
  at `Deposit` / leader `Withdraw`; stamped from
  `MarketHeader.default_min_leader_share` at `CreateVault`, admin-
  overridable per vault via `SetMinLeaderShare` (see **Skin-in-the-game
  floor**).
- **Two-key outside-deposit gate.** An outside `Deposit` requires
  **both** `allow_outside_depositors` (leader opt-in,
  `SetAllowOutsideDepositors`) **and** `outside_deposits_approved`
  (admin sign-off, `SetOutsideDepositsApproved`); a fresh vault has the
  latter off, so it cannot take outside baskets until an admin approves
  it. Flipping either flag off still lets pre-existing outside
  depositors `Withdraw`. `frozen` and `tombstoned` are covered in
  **Frozen and tombstoned vaults**.
- **`quote_authority` is always populated.** At `CreateVault` the
  caller may pass one; otherwise the protocol stamps `leader`, so the
  hot-path auth check is a single compare. Rotated via
  `SetQuoteAuthority` (leader-only). `leader` itself rotates via
  `SetLeader`, which leaves `quote_authority` where it is.
- **Vault identity is `(market, seq)`.** `CreateVault` checked-increments
  `MarketHeader.next_vault_seq` and stamps the result, so the first vault
  on a market is `1` and `0` means never stamped. A rotation keeps the
  vault's `seq`; a reclaim-and-reuse of the sector is a **new** vault
  with a new one. `sector_idx` remains the addressing handle every
  instruction takes — no instruction takes `seq` — and user surfaces
  are to render "Vault #N", never the sector index. The counter is a `u64`
  because exhaustion would permanently brick vault creation on the
  market, and a `u32` is reachable at a zero create fee. Re-creating a
  market restarts the sequence; an indexer must fence that by time.
  Within one incarnation of the market, the pair of market and sequence
  number is the vault's UID.
- **The name is a label, not the identity.** `name` is at most 32 bytes
  of printable ASCII (`0x20`–`0x7E`), stored zero-padded; all-zero means
  unset. It is unique per market, case-insensitively, among occupied
  sectors (active, frozen and tombstoned), and an unset name never collides —
  nothing else is checked (no URL grammar, no whitespace rules). The
  leader sets it at `CreateVault` and renames it with `SetVaultName`; an
  admin overrides it with `OverrideVaultName`, which can also set
  `name_locked` to refuse the leader's rename. The create fee and the
  admin override are the bound on abuse. `SetLeader` keeps the name and
  the lock, `FreezeVault` blanks the name and locks it, and `CloseVault`
  blanks it and unlocks it, releasing the name for the market. The
  release is final for the leader: `SetVaultName` refuses a tombstoned
  vault, so closing cannot be used to shed an admin lock.

**`ReferencePrice` — stamp encoding.** `stamp` packs `market.nonce` at
the last `SetReferencePrice` / `SetLiquidityProfile`, OR'd with
`FLUSH_BIT` (`1 << 63`) as the "flush pending" flag. Both quote-mutating
instructions arm the bit; the first taker to match this vault
materializes the ladder + inventory into `remaining` and clears it.
Takers mask off `FLUSH_BIT` before comparing the low 63 bits for
price-time priority (63 bits never wrap over the market's lifetime). The
`price` is range-checked by the taker at match time (leader prices are
**not** validated on write). The two datums are leader-supplied and
stored raw for the same reason: a stale or future datum only shortens or
lengthens the liveness of the leader's *own* levels — self-grief, not an
exploit, with match-time expiry the enforcement point — so neither is
validated on write either.

`quote_slot` and `quote_unix` are the **expiry datums**, one per domain:
the slot the quote was "as of", and the same instant in unix seconds.
Per-level effective expiry is a pair, one deadline off each datum:

```text
quote_slot + level.expiry_offset_slots
quote_unix + level.expiry_offset_secs
```

A level rests only while **both** are in the future. See **Expiry — the
dual gate** below.

**`Remaining` / `Position` — materialized levels.** Per-side arrays of
`N_LEVELS` `Position`s (absolute `price`, atom-sized `size`, one
absolute deadline per expiry domain — `expires_at_unix` in unix seconds,
`expires_at_slot` in slots — and the flip pair: the absolute
`flip_price` a filled level's proceeds rest at and the `flip_size`
allowance they rest with), computed from `profile` + inventory by
the first taker after a flush (see **LiquidityProfile → Flush** for the
formulas); subsequent takers read them directly and decrement `size` on
fills.

## Price

`Price` is a `u32` decimal floating-point key. The high 5 bits hold a
base-10 exponent biased by 16 (unbiased range `-16..=15`); the low 27
bits hold a significand normalized to exactly 8 significant digits
(`10_000_000..=99_999_999`). The significand is a mantissa scaled by
`10^7`, so the value is `(significand / 10^7) × 10^exponent` —
equivalently `significand × 10^(exponent − 7)` — placing the mantissa
in `[1.0000000, 9.9999999]`. The price spans ~`1e-16` to
~`9.9999999e15` at 8 significant figures.

```text
 [ 5-bit biased exponent ][ 27-bit normalized significand ]
   bits 31..27               bits 26..0
```

Two reserved encodings double as taker bounds: `0x0000_0000` is zero
(a market sell with no minimum fill price) and `0xFFFF_FFFF` is
infinity (a market buy with no maximum). Every other bit pattern is a
regular price.

**Integer order is price order.** With the exponent in the high bits
and the significand normalized to a fixed width, an unsigned `u32`
compare of two `Price`s matches comparing the values they encode. The
matching engine leans on this: price-time priority — the
`(price, nonce)` heap keys, including the bid-side `Price::INFINITY − price`
inversion — is a raw integer compare with no decode. Normalization
also makes the encoding canonical (one bit pattern per representable
price), so equality and tie-breaks are unambiguous.

**Built for ordering, not multiplication.** The significand/exponent
form is never multiplied directly. Fills move integer atom counts
(`base_atoms`, `quote_atoms`), and any price arithmetic first decodes
`Price` to a scaled value. Base-10 exponents keep FX prices like
`1.0850` exact — no binary-fraction rounding — which matters for tick
alignment and for the cost-basis math in **Depositor positions and
cost basis**.

The 32-bit width is load-bearing: it keeps `price` adjacent to the two
`u32` expiry datums on the `SetReferencePrice` hot path (three
contiguous stores) and keeps every materialized `Position.price`
compact.

## Value-per-share and the L measure

Vault value is tracked via a dimensionless metric borrowed from
constant-product AMMs:

```text
L = isqrt(base_atoms × quote_atoms)
```

**L is a measure, not a curve constraint.** The matching engine does
not constrain trades to preserve any invariant — leaders quote
freely, and `L` is just a function of the post-trade inventory used
for share accounting and perf-fee calculation.

Three properties make this the right metric for an actively-quoted
two-asset vault:

- **No oracle, no external unit of account.** L lives in units of
  √(base × quote); it is only ever compared against itself at the
  same vault.
- **Deposits and withdrawals at the current ratio leave `L / total_shares`
  invariant.** Both legs scale proportionally, so value-per-share
  (VPS) does not tick on basket flows.
- **L tracks performance against a passive constant-product hold.**
  For a sell of `dx` base at price P, the exact post-trade identity
  is `new L² = old L² + dx·(b·P − q) − dx²·P`. The linear term is
  what reads as "spread captured" vs "adversely selected"; the
  quadratic correction is negligible for `dx ≪ b` and only matters
  near full-leg drain. L grows when the leader sells above the
  AMM-implied price `q/b` and shrinks when they sell below.
  Directional moves of the underlying pair with no fills leave
  inventory and L unchanged — directional exposure flows through to
  depositors via the basket, not through VPS.

Unlike a Uniswap-v2 LP share — where L grows monotonically because
fees stay in the pool — **L in Dropset can shrink**. A leader who
quotes badly is observably losing value-per-share. This is why HWM
does real work in the next section: it prevents perf fee from
accruing on the way back up from drawdowns.

## Share-accounting invariants

Let `b = base_atoms`, `q = quote_atoms`, `s = total_shares`,
`L = isqrt(b · q)`, `VPS = L / s`.

**I1. Basket flows preserve VPS.** `Deposit` and `Withdraw` at the
current ratio scale `b` and `q` by the same factor `(s ± Δs)/s`;
hence `L' = L · (s ± Δs)/s` and `VPS' = L'/(s ± Δs) = L/s = VPS`.
Existing holders are neither diluted nor accreted. ∎

**I2. Fills move L, not s.** A taker fill changes `b` and `q` per
the trade but never mints or burns shares. So `VPS' ≠ VPS` iff
`L' ≠ L`, and the sign follows the slippage condition: `L` grows
iff the trade price `P` satisfies `P > q/(b − dx)` on a sell of
`dx` base (and the symmetric condition on bids). ∎

**I3. `Realize` moves s, not L.** Perf-fee accrual adds `m` shares
to both `leader_shares` and `total_shares` without touching `b` or
`q`; `L` is unchanged. `VPS` drops from `L/s` to `L/(s + m)`, and
`hwm := L/(s + m)`. ∎

**I4. `leader_shares` only grows from below.** Three paths mutate
it: `Deposit` (leader path) and the internal `realize_in_place`
accrual add; `Withdraw` (leader path) subtracts under leader
signature. No path
decreases `leader_shares` as a side-effect of `L` moving —
drawdowns lower VPS but not the share count. ∎

**I5. `hwm` is monotonic.** Initialized to `Q32.32(1.0)` by seeding
(see Deposit's seeding branch); thereafter set only by `Realize`,
and only when `VPS_new > hwm`. Recoveries to a prior VPS do not
earn perf fee. ∎

**I6. Invariant on total shares.**
`total_shares = leader_shares + Σ VaultDepositor.shares` at all
times. Every path that mutates `total_shares` mutates exactly one of
the two terms by the same amount (the outside paths touch a single
`VaultDepositor.shares`):

| Operation                                  | `leader_shares` | `Σ VaultDepositor.shares` |
| ------------------------------------------ | --------------- | ------------------------- |
| `Deposit` (seeding; `s = 0` → leader path) | +Δs             | 0                         |
| `Deposit` (leader path)                    | +Δs             | 0                         |
| `Deposit` (outside path)                   | 0               | +Δs                       |
| `Withdraw` (leader path)                   | −Δs             | 0                         |
| `Withdraw` (outside path)                  | 0               | −Δs                       |
| `Realize`                                  | +m              | 0                         |

## High-water mark and performance fee

Prior losses must be fully recovered — VPS back above `Vault.hwm` —
before the leader earns again.

Performance fee accrues as **newly-minted shares** into `Vault.leader_shares`,
not as token withdrawals: no forced liquidation, auto-compounding, no SPL mint
touched (the leader's stake is non-SPL). On `Realize`, if `VPS_new > hwm` (and
`VPS_new` fits the mark: see **Realize** for its ceiling):

- Existing depositors retain `(1 − f) × (VPS_new − hwm)` per share
  of the excess.
- The leader accrues `m` shares to `leader_shares`, capturing
  `f × (VPS_new − hwm)` per existing share, where:

```text
m = f × s × (L − hwm × s) / ((1 − f) × L + f × hwm × s)
```

`s` is `total_shares` before the mint; `f` is the vault's
`perf_fee_rate` (ppm / 1,000,000); `L` is the vault's current
value. After accrual, `total_shares` and `leader_shares` both grow
by `m`, and `hwm := L / (s + m)`.

## Realize

Applies the formula above: mints `m` new shares into
`Vault.leader_shares` (and `Vault.total_shares`) and updates `hwm`.

**The mark's ceiling ends the fee.** `hwm` is stored as a Q32.32
`u64`, so it holds a VPS up to just under 2^32 atoms per share. A
realize whose VPS exceeds that ceiling mints nothing, at any fee
rate, and stores `hwm` at `u64::MAX`. That holds on the crossing
realize too: a mark below the ceiling earns no fee on the band up to
it, so no realize charges against a value the mark cannot hold. A
vault whose mark reaches the ceiling never earns a performance fee
again, and takes no further outside deposits (see
**Depositor operations → Deposit**).

**Not a standalone instruction — an internal step.** There is no
`realize` discriminant; the program exposes no permissionless
`Realize` entrypoint. Instead `realize_in_place`
([`state/market/accrual.rs`](/programs/dropset/src/state/market/accrual.rs))
runs implicitly at the start of every `Deposit` and `Withdraw`
(including the leader paths and the feature-gated admin
force-withdraw paths) and of `SetPerfFeeRate`, so outside flows
always cross at a post-fee VPS and never transfer leader-owed fee
value to or from the caller.
**Never runs on the taker hot path.** Touches no SPL accounts — perf
fee accrual is purely on-vault bookkeeping.

A standalone permissionless `realize` — callable by an indexer or
keeper to pin HWM at an arbitrary moment between basket flows — is
**not** implemented. The leader and depositors already trigger
accrual on every `Deposit` / `Withdraw`, so HWM is pinned at each
flow without a separate entrypoint.

**No-op on frozen and tombstoned vaults.** Once a vault leaves the
active eCLOB, HWM is pinned and no further perf fee accrues,
regardless of residual VPS movement from late fills. See
**Frozen and tombstoned vaults** for the lifecycle picture.

## Skin-in-the-game floor

Each vault's `Vault.min_leader_share` (ppm) is a hard floor on the
leader's stake in their own vault, enforced at the two natural choke
points. The value cascades: `Registry.default_min_leader_share`
(default 50_000 = 5%) seeds `MarketHeader.default_min_leader_share`
at market creation, which stamps `Vault.min_leader_share` at
`CreateVault`; an admin can override any level downstream — the market
default for future vaults, or a single vault directly via
`SetMinLeaderShare`. The choke points:

- **Deposit.** A `Deposit` is rejected if accepting it would push
  `leader_shares / total_shares` below `min_leader_share`.
- **Leader withdrawal.** A leader `Withdraw` against an active vault
  is rejected if it would push the ratio below `min_leader_share`.

Neither `SetReferencePrice` nor the taker hot path is touched. The
check uses on-vault numbers only (`leader_shares` and `total_shares`)
— no SPL mint or ATA load required, and the leader cannot evade the
floor *within a single vault* by transferring shares to an alt
wallet (their stake is non-SPL by construction). Cross-vault
collusion (the leader of vault A also acting as an outside depositor
on vault B and vice versa) is unconstrained by this check; the floor
only guarantees per-vault skin in the game.

The deposit gate creates a clean implicit cap on outside inventory:
once the vault reaches `leader_shares / min_leader_share`, new outside
deposits fail until the leader tops up. With a 5% floor, that caps
outside inventory at 19× the leader's stake.

The floor is **bypassed for leader withdrawals from frozen or
tombstoned vaults** — those vaults are winding down, and the leader
is treated as any other depositor on exit. See
**Frozen and tombstoned vaults**.

## Frozen and tombstoned vaults

A vault leaves the active eCLOB by either of two lifecycle paths:

| State          | Set by                          | DLL membership                                       | Quote ix                                     | Deposit  | Withdraw                                             | Realize                           | Lifecycle exit                   |
| -------------- | ------------------------------- | ---------------------------------------------------- | -------------------------------------------- | -------- | ---------------------------------------------------- | --------------------------------- | -------------------------------- |
| **Active**     | default                         | active                                               | accepted                                     | accepted | accepted                                             | accrues                           | becomes frozen or tombstoned     |
| **Frozen**     | admin via `FreezeVault`         | stays on active DLL; matcher skips it from next take | accepted but inert (matcher skips the vault) | rejected | accepted; `min_leader_share` bypassed for the leader | no-op (HWM pinned at freeze time) | Reclaim when `total_shares == 0` |
| **Tombstoned** | leader via `CloseVault`         | tombstone DLL; takers do not iterate                 | accepted but inert (vault not visited)       | rejected | accepted; `min_leader_share` bypassed for the leader | no-op (HWM pinned at close time)  | Reclaim when `total_shares == 0` |
| **Reclaimed**  | implicit on draining `Withdraw` | free DLL                                             | n/a                                          | n/a      | n/a                                                  | n/a                               | sector available for reuse       |

Both terminal states are designed so depositors can always exit and
no further fee accrues to the leader after exit. They differ in
*who* initiated and *how* matching is suppressed:

- **Frozen** — protocol revocation lever (admin-initiated). Vault
  stays on the active DLL (so Reclaim can still unlink it), but the
  matcher skips it from the first take after the freeze lands; no
  per-level expiry is involved. Terminal — no "unfreeze".
- **Tombstoned** — leader's intended lifecycle exit. Vault is
  unlinked from active matching immediately.

Either state ends at **Reclaim** (see **Storage layout**): the
final `Withdraw` that drives `total_shares` to 0 unlinks the vault
from its current DLL, zeroes `vault.leader` so the emptiness marker
holds, and pushes the sector onto the free list.

The two states differ on re-entry. `CreateVault`'s
one-vault-per-leader guard counts a frozen vault, tombstoned or not,
until Reclaim: a leader frozen for misbehaving cannot reappear on the
same market for the price of a create fee. Tombstoning a frozen vault
does not lift the block, and `SetLeader` refuses a frozen vault, so
the freeze cannot be laundered through either. A tombstone that was
never frozen does not count, so a leader who closed voluntarily may
`CreateVault` afresh — paying the create-vault fee again — at once.
Counting it would let one stranded depositor, whose draining
`Withdraw` is what triggers Reclaim, lock that leader out of the
market indefinitely. Other markets are unaffected either way: the
guard is per-market, and per key: a fresh keypair is not stopped. In
a build with the `admin-teardown` feature, an admin can unblock a
frozen leader by draining the vault with the force-withdraw paths
below.

When the `admin-teardown` Cargo feature is enabled (see **Account
lifecycle and rent reclamation**), an admin may additionally
`force_withdraw_depositor` against any `VaultDepositor` and
`force_withdraw_leader` against any vault's `leader_shares`,
regardless of the vault's state — active, frozen, or tombstoned.
Together these widen the "only the owner can move their stake"
property held by every build without the feature (outside funds
and leader funds both), in service of being able to drain markets
to zero between testnet / early-mainnet deploy cycles without
requiring leader cooperation. A later upgrade may build without the
feature, and with it absent the original property is restored.
