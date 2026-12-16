# MarketHeader

The `MarketHeader` is a fixed-size record at the front of the market
account. It holds the market-wide counters and the active set of
vaults; the physical sector array sits immediately after the header
(see **Storage layout**).

The byte-exact layout is owned by
[`state/market/layout.rs`](/programs/dropset/src/state/market/layout.rs)
(`MarketHeader`) and canonicalized in the IDL. Conceptually the header
carries the market-wide `nonce`, the three DLL heads + `active_count`
that thread the vault sectors (see **Storage layout**), the
`outstanding_vault_depositors` counter, the `next_vault_seq` vault-number
counter (see **Vault**), the per-market knobs
(`taker_fee_ppm`, `max_platform_fee_bps`, `default_min_leader_share`,
`fee_config`) seeded from the
registry at creation and tunable downstream by admins, the base/quote
mints, the two treasury accounts the market PDA signs for, and that
PDA's bump.

The header is 396 bytes, by concern (see **Conventions**): the mints
and treasuries, then the fee config and rates, then the ledger — the
two accrued-fee counters, `nonce`, `next_vault_seq`, the three DLL
heads, `active_count` and `outstanding_vault_depositors` — then the
bump, then a 135-byte reserve. Three assembly literals follow the
header's shape (the nonce, the slab length and the first sector; see
**Storage layout**), and each is tied to the Rust layout at compile
time. **Carve options:** a per-market pause, per-market caps, a maker-fee
default, an expiry-tier policy, a last-trade band, and per-leg
Token-2022 flags (the program ids themselves are not stored). The
market pause is deliberately a carve here and not a field at launch.

The load-bearing invariants and rationale:

- **Treasury custody invariant.**
  `base_treasury.amount >= Σ vault.base_atoms + accrued_base_fee_atoms`
  and
  `quote_treasury.amount >= Σ vault.quote_atoms + accrued_quote_fee_atoms`,
  summed across **every** vault on the market — active **and**
  tombstoned. Each `Deposit`, `Withdraw`, and fill moves atoms between a
  treasury and the caller's ATA while adjusting the matching vault's
  `base_atoms` / `quote_atoms` by the same delta — the two must stay
  aligned per instruction; a fill additionally books its taker fee to the
  accrued counter for the output leg (see **Fee model**). The treasury is
  the SPL **custody account**; its `.amount` is the market's *reserves*
  quantity. Because it sums active and tombstoned vaults, it is total
  inventory in custody, **not** matchable liquidity — and because it
  includes the accrued fee, it is not all depositor-owned either.

  The invariant is an **inequality**, and always had to be: the treasury
  is an ordinary token account, so anyone may transfer into it and no
  instruction can prevent that. Two things fill the gap — unsolicited
  transfers, and the exact-in fill residue (see **Take → Fill
  semantics**) — and both are the same thing to the protocol: atoms
  nobody has a claim on. `SweepResidual` recovers exactly that
  difference. What must never happen is the other direction: a treasury
  holding **less** than the sum of the claims against it cannot pay them
  all, which is the solvency bug this invariant exists to exclude.

- **Depositor-count witness.** `outstanding_vault_depositors` counts
  live `VaultDepositor` PDAs across every vault (active and tombstoned):
  incremented when an outside `Deposit` opens a fresh one, decremented
  when `Withdraw` (at `shares == 0`) or `force_withdraw_depositor`
  closes one — **not** on top-off. `close_market` requires it to be `0`;
  otherwise a `VaultDepositor` PDA could be orphaned against a closed
  market sector and its on-chain claim would silently zero on any
  subsequent `Withdraw` (see **Account lifecycle and rent
  reclamation**).

- **Per-market fee.** `fee_config` is seeded from
  `Registry.default_fee_config` and tunable via `SetMarketFeeConfig`;
  the fee is paid to the **Registry fee ATA** (not this market's
  treasuries) and waived for admin signers. Changing the mint makes
  `SetMarketFeeConfig` create the fresh registry ATA fees route to —
  admins sweep both.

- **Fee cap / floor seeding.** `taker_fee_ppm` is capped at ~6.55%
  (`Ppm16` max) and admin-mutable per market via `SetTakerFee`.
  `max_platform_fee_bps` bounds the caller-declared platform fee (bps,
  `Bps16`, range-checked `<= BPS` on every write since the type is no
  bound) and is admin-mutable via `SetMaxPlatformFee` — see **Order
  matching → Platform fee**. `default_min_leader_share` is stamped into
  each `Vault.min_leader_share` at `CreateVault`; mutating it affects only
  vaults opened afterward (see **Vault → Skin-in-the-game floor**).

- **Accrued protocol revenue.** `accrued_base_fee_atoms` /
  `accrued_quote_fee_atoms` are the running totals of taker fee charged on
  each leg — the summed `FillEvent.taker_fee_atoms`, hence the `_atoms`
  suffix (`taker_fee_ppm`, by contrast, is a **rate**). They are
  **authoritative**, not derived: nothing infers revenue from the gap
  between the treasury and the vault sum, which is what keeps that gap a
  checkable invariant instead of a tautology (see **Fee model**).

- **Layout changes need the markets recreated.** These two counters grew
  the header by 16 bytes, shifting every sector offset — and the header
  size is hardcoded by the quote-write kernels, the sBPF entrypoint, and
  the SDK mirrors. An account written by an earlier build still carries the
  same (per-type) `#[account]` discriminator, so it would pass every check
  and then be **decoded wrongly, silently**. There is no version byte to
  branch on, so any
  future header-size change means recreating each market rather than
  migrating it; that is free today because no live market exists (the first
  mainnet deploy and fill are both still pending), which is why the
  counters were added now rather than later.

Every quote a vault produces is identified by `MarketHeader.nonce`
at the moment of stamping — a global counter incremented on every
`SetReferencePrice`, `SetLiquidityProfile`, and taker fill. At match time,
levels at the same price are ranked by nonce: lower nonce = earlier
arrival = wins. This is the canonical CLOB **price-time priority**
rule, with the nonce standing in for "time" — slot timestamps would
be too coarse, since multiple events can land in the same slot.

## Fee model

Two distinct fees exist in the model, and they are not
interchangeable:

- **Taker fee** — **protocol revenue**. Per market, admin-set
  (`MarketHeader.taker_fee_ppm`, `SetTakerFee`), charged on every fill,
  accrued in the treasury, harvested later.
- **Platform fee** — **integrator revenue**. Caller-declared per swap and
  program-capped, paid out immediately to the integrator that routed the
  order: `swap` takes `platform_fee_bps`, capped by
  `MarketHeader.max_platform_fee_bps`, and a zero rate skims nothing. See
  **Order matching → Platform fee (caller-declared)**. It touches none
  of the accounting below.

The rest of this section is the taker fee.

**Who bears it.** The taker, out of the **output** leg (base on a `Buy`,
quote on a `Sell`). The matched vault is debited its **full quoted
output** and therefore trades at exactly the price it quoted; the
treasury sends the taker `output − fee` and keeps the difference. LPs
earn from the leader's edge only, never from the protocol's fee.

**Where it lives.** Nowhere new. `market_base_treasury` /
`market_quote_treasury` are ATAs authorized by the market PDA holding
pooled inventory for every vault on the market — the fee atoms are
already physically in the treasury and never move on a fill. What the
accrued counters record is **who has a claim on them**:

```txt
treasury.amount >= Σ vault.<leg>_atoms + accrued_<leg>_fee_atoms
        ^^^^^^^          ^^^^^^^^^^^^^^^^   ^^^^^^^^^^^^^^^^
        custody          depositor claim     protocol claim
```

(The slack is atoms **nobody** claims — an unsolicited transfer or an
exact-in fill residue — which `SweepResidual` collects. See **Treasury
custody invariant** above.)

Booking the fee to the counter rather than leaving it inside the vault
is load-bearing twice over. Left in the vault it would (1) raise
depositor NAV pro-rata, making a protocol fee an LP fee in substance,
and (2) inflate `L = isqrt(base · quote)`, so `Realize` would read a
slice of protocol revenue as leader edge and mint the leader a
performance fee on it (see **Vault → High-water mark and performance
fee**).

**Rounding.** Down — the taker keeps the dust, matching the kernel's
existing `taker_fee_atoms` behavior.

**Rollback.** The `min_out` soft-revert and the nonce-overflow hard
error restore both accumulators to their pre-swap values along with
vault inventory and level sizes (see **Minimum-output guard**). A swap
that does not commit accrues nothing.

**Harvest — deferred, except at teardown.** No instruction moves accrued
fee out of a **live** market. Fees accrue safely and stay fully
recoverable, so nothing is lost by waiting on the destination decision
(an admin-supplied token account versus a fixed protocol PDA; the latter
is only worth the machinery once a token or a defined treasury policy
exists).

The one path that does pay accrued fee out is
`close_market_treasury`, which drains the treasury to a supplied
`token_recipient` immediately before closing it (see **Account lifecycle
and rent reclamation → Teardown ordering**). That is not the steady-state
harvest arriving early — it fires only on a market being destroyed, on a
feature-gated instruction that a later upgrade may remove — it is what
makes teardown *possible*: with no harvest and a `SweepResidual` that
subtracts the accrued counters by design, a market that ever charged a
fee would otherwise hold a treasury balance no instruction could clear,
and an empty-account close requirement would reject it forever.

### Residual sweep

`SweepResidual` (admin-only) pays out the **residual**:

```txt
residual = treasury.amount − Σ vault.<leg>_atoms − accrued_<leg>_fee_atoms
```

A residual is expected, not exceptional: the exact-in fill semantics
(see **Take → Fill semantics**) deliberately leave the input no level
could price here, so the bucket accrues on ordinary taker-bound swaps
rather than only on a stray transfer. What the instruction still cannot
tell you is *which* kind of atom it is holding — routine residue, or a
rounding error, a share-math slip, or a botched rollback that stranded
or leaked atoms. So it remains a weak bug alarm alongside being a
collection path, and the sharper check is the direction: the residual
must never go **negative**, i.e. the treasury must always cover the sum
of the claims against it. Because a call emits its event even when it
sweeps nothing, it doubles as an on-chain read-out of the invariant's
three terms.

*Considered and rejected:* defining the protocol fee **as** the residual
and dropping the counters. That is genuinely the more elegant design —
no counters, nothing to unwind on the soft-revert path, and donations and
dust swept for free — but it converts the checkable invariant into a
tautology: any drift *is* fee by definition. A leak of depositor
principal would be indistinguishable from revenue, harvested away, with
no test able to fail and no on-chain way to notice. The counters keep the
invariant a real check; this sweep preserves the recovery property the
residual idea was after.

That recovery property covers three legitimately non-zero cases. In every
one the atoms are otherwise stranded forever, since no vault has a claim a
`Withdraw` could pay out:

- the **exact-in fill residue** — a take consumes the caller's whole
  `amount_in` and the part no level could price into a whole output atom
  lands here. This is the routine case (see **Take → Fill semantics**);
- an **unsolicited transfer** — anyone can send tokens **directly** to a
  treasury ATA and no instruction can stop them;
- **ATA adoption at market birth** — `Init` and `CreateMarket` adopt a
  pre-existing treasury ATA rather than rejecting one (see **Account
  lifecycle and rent reclamation → Bootstrap tolerates pre-existing
  treasury ATAs**), so a squatter can fund the address before the market
  exists. A market can therefore *open* holding a residual, before it has
  filled anything at all.

Mechanics and bounds:

- Admin-gated (`signer ∈ registry.admins`), one leg per call. The mint
  must be one of the market's two legs (`NotAMarketTreasury` otherwise) —
  a non-leg market-owned ATA has no inventory field and no counter to
  subtract, so its whole balance would read as residual.
- The vault sum runs over the **whole slab**, not just the active DLL: a
  tombstoned vault still holds depositor claims, and a reclaimed sector
  could carry rounding dust. Over-counting only ever *understates* the
  residual, erring toward leaving atoms in custody. At most 255 sectors
  (`max_vaults_per_market` is a `u8`, default 10) on a cold admin path.
- The accrued counters are **subtracted, never touched**. This is not a
  harvest.
- The subtraction **saturates at zero**. Every inbound leg (`deposit`,
  `deposit_leader`, `swap`'s input) rejects a transfer that delivers less
  than it books (`TransferShortfall`), so a transfer-fee mint cannot
  short the treasury; what still can is an issuer lever outside the
  program — a Token-2022 permanent delegate moving treasury atoms. Then
  there is simply nothing to sweep, and the emitted event carries all
  three terms so an operator can see the shortfall.

## Market closure

Closing a market is feature-gated (see **Account lifecycle and rent
reclamation**) and refunds the entire `MarketHeader` + vault-slab
rent — vault sectors are inline storage and carry no separate rent,
so there is intentionally no per-vault close instruction. The slab
itself is closed as one allocation when the market closes.

`close_market` requires `signer ∈ registry.admins` and the following
on-chain pre-conditions:

- `outstanding_vault_depositors == 0` — every `VaultDepositor` PDA
  on this market has been closed (use `force_withdraw_depositor`
  to clear stragglers — see **Depositor positions and cost basis →
  Admin force-withdraw**). Counter enforcement is required because
  the program cannot iterate all `VaultDepositor` PDAs on-chain.
- `base_treasury` and `quote_treasury` are both closed — and
  `close_market_treasury` in turn requires both `vault.base_atoms == 0` /
  `vault.quote_atoms == 0` on every vault on the market **and**
  `active_count == 0`, so every depositor and leader is necessarily paid
  out first and every sector reclaimed. It checks the vaults' claim
  rather than the ATA balance, which is what lets the accrued protocol
  fee through to the drain.

Once those hold, the market's lamports are transferred to a
`rent_recipient` account and the account data is zeroed and
de-assigned from the program. `registry.market_count` is
decremented by one in the same instruction.
