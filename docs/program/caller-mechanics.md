# Caller mechanics

Every instruction that targets a specific vault — leader-callable,
outside-depositor-callable, and admin — takes a `vault_idx: u32`
argument naming the target sector by its index into the market's
slab tail, avoiding any list walk. Before touching the vault, the
program performs three checks. The first two are the same for every
caller; the third is the per-ix authority gate.

1. **Bounds.** `vault_idx` is resolved through the bounds-checked
   `VaultAccess` accessor
   ([`state/market/access.rs`](/programs/dropset/src/state/market/access.rs)):
   `read_vault` / `mutate_vault` index the slab via
   `.get(vault_idx as usize)` and reject an out-of-range index with
   `InvalidSectorIndex`. Because the slab is a `[Vault]` indexed by
   element, a valid index always lands on a real vault boundary, so
   no separate pointer-alignment check is needed.
1. **Occupancy.** `vault.is_occupied()` — the `leader` field doubles
   as the free-list emptiness marker (`Address::default()` means "on
   the free list / unassigned"), so an operation against a reclaimed
   sector is rejected with `VaultEmpty` before any authority compare.
1. **Authority.** Differs by instruction:
   - **Quote-mutating** (`SetReferencePrice`, `SetLiquidityProfile`):
     `vault.quote_authority == signer` — a single compare, and the
     *only* domain check either path makes. No branching for the unset
     case (`quote_authority` is always populated; see
     `SetQuoteAuthority`), and neither path re-reads `frozen` or
     occupancy: the freeze is enforced at match time, and a write to a
     free-listed sector is **inert** (see below). Both skip the
     bounds/occupancy accessor above too — they work the market bytes
     directly and bounds-check the sector inline against
     `min(len, capacity)`, returning the same `InvalidSectorIndex`.

     Note the compare does **not** reject a free-listed sector.
     `reclaim_sector` zeroes only `leader` — the emptiness marker
     `is_occupied()` reads — so a freed sector keeps its former
     `quote_authority` until `allocate_sector` re-zeroes the whole struct
     on reuse, and that ex-authority's compare still passes. What makes it
     harmless is the blast radius: a quote write touches only
     `market.nonce`, the sector's `reference_price`, and its `profile` —
     never the `next` / `prev` links that thread the free list — and
     matching walks the active DLL only, so a free sector never enters the
     book. Advancing the nonce is not an attack either: it only pushes the
     *next* quote to a later (worse) time priority, and never reorders
     quotes already stamped.

   - **Leader-only** (`SetQuoteAuthority`, `SetLeader`,
     `SetAllowOutsideDepositors`, `SetPerfFeeRate`, `CloseVault`):
     `vault.leader == signer`. `SetLeader` also requires the incoming
     leader's signature.

   - **Deposit**: leader path requires `vault.leader == signer`;
     otherwise outside path requires both
     `vault.allow_outside_depositors == 1` (leader opt-in) and
     `vault.outside_deposits_approved == 1` (admin approval).

   - **Withdraw**: leader path requires `vault.leader == signer`;
     otherwise outside path requires a `VaultDepositor` PDA seeded by
     `(market, sector_idx, signer)` with `shares >= shares_in` (the seeds
     bind the account to the signer, proving ownership). See
     **Vault → Frozen and tombstoned vaults** for the wind-down
     behavior on non-active vaults.

   - **Permissionless.** There is no permissionless vault-targeting
     *instruction*: perf-fee accrual (`realize_in_place`) is an
     internal step the `Deposit` / `Withdraw` handlers invoke, not a
     standalone entrypoint with its own discriminant (see
     **Vault → Realize**).

   - **Admin-only** (`FreezeVault`, `OverrideVaultName`,
     `SetOutsideDepositsApproved`, `SetMinLeaderShare`,
     `SetMarketFeeConfig`): `signer ∈ registry.admins`.
     All but `SetMarketFeeConfig`, which addresses no vault, also pin
     `expected_seq` to the sector's `Vault.seq` (`VaultSeqMismatch`),
     since an admin, unlike a leader, is not bound to one vault by the
     signer check alone.

No discriminant tag is needed: the slab tail is homogeneous, so a
bounds-checked index (1) unambiguously identifies a `Vault`, the
occupancy check (2) rejects a free-list sector, and the per-ix
authority gate (3) then runs against a known-live vault.

**Addressing: slab index, not raw pointer.** An earlier design
addressed the target vault by a raw pointer into the market
account's input-buffer region. That scheme would have required the
leader's signer account to carry **zero account data** — any
variable-size payload on it would shift downstream offsets and break
the static addressing the pointer math assumed — plus explicit
in-bounds and alignment checks on every call. It was **dropped** in
favor of the `vault_idx: u32` slab index above: indexing a `[Vault]`
is bounds-checked by the slice accessor, lands on a vault boundary
by construction (no alignment check), and needs no zero-data
precondition on the leader account.

**Zero-data signer on the two quote writes.** The one exception, and
only in the `asm-entrypoint` build: `SetReferencePrice` and
`SetLiquidityProfile` require their signer to carry `data_len == 0`,
rejecting otherwise with a structural `DropsetError::QuoteWrite*` code
(the fast path's four layout guards each have a variant, so their codes
sit in the program's 6000+ range, never in anchor's reserved 100–5999,
and the generated clients decode them). Nothing about
the *addressing* needs it — `vault_idx` still indexes the slab — but
pinning the signer's size keeps the **market's account record** at a
static input-buffer offset, so the assembly's market offsets are
assemble-time constants rather than arithmetic off a runtime `data_len`.
A keypair wallet carries no data, so every ordinary caller satisfies it;
what it does exclude is a data-carrying PDA delegated as
`quote_authority` and signing via CPI, which the reference build would
accept. That asymmetry is why the structural guards are deliberately
outside the Rust↔ASM parity contract (see **SetReferencePrice → ASM
fast path**) — they are mapped, not equated. No other instruction and no
other account has a zero-data requirement.

## Admin authority

The protocol has two authorization tiers; everything in this spec
that is not a permissionless instruction falls under one of them.

1. **Upgrade authority.** The pubkey set as the BPF Upgradeable
   Loader's upgrade authority on the program's `ProgramData`
   account. Gates `init` only — used once at program genesis to
   create the Registry, after which the upgrade authority is no
   longer consulted by any instruction.
1. **Registry admin set.** The `admins` field on the Registry,
   mutated by `add_admin` / `remove_admin`. Gates every
   instruction with a `signer ∈ registry.admins` check, listed
   here so the full set is visible in one place:
   - Steady-state: `add_admin`, `remove_admin`, `create_market`
     (see **Registry → Admin gating of market creation**),
     `FreezeVault`, `OverrideVaultName`, `SetOutsideDepositsApproved`,
     `SetMinLeaderShare`, `SetMarketFeeConfig`, `SetTakerFee`,
     `SetMaxPlatformFee`, `SetRegistryDefaults`, `SetDefaultFeeConfig`,
     `SetMaxVaultsPerMarket`, `SweepResidual`, and a waived
     `CreateVault` fee path.
   - Feature-gated under `admin-teardown` (see **Account
     lifecycle and rent reclamation**): `force_withdraw_depositor`,
     `force_withdraw_leader`, `close_market_treasury`,
     `close_market`, `close_registry_fee_vault`, `close_registry`.

The upgrade authority's in-program role is intentionally narrow — it
gates exactly one instruction — so that post-init the admin set is
the sole in-program governance surface; short of a program upgrade,
which the same key retains, the only way to grow or shrink that
surface is `add_admin` / `remove_admin` signed by an existing admin.

## Error surface

The behavior-defining preconditions above each map to a named
`DropsetError` variant ([`errors.rs`](/programs/dropset/src/errors.rs)).
The variants are part of the stable, IDL-surfaced ABI — clients
match on them — so the load-bearing ones are listed here against the
precondition they enforce. This is not the full enum (arithmetic and
internal-consistency codes such as `MathOverflow` and
`CorruptVaultList` are omitted); `errors.rs` and the IDL are
authoritative.

| Precondition that fails                                     | `DropsetError`                 |
| ----------------------------------------------------------- | ------------------------------ |
| `vault_idx` past the slab tail                              | `InvalidSectorIndex`           |
| Target sector is on the free list (`leader == default`)     | `VaultEmpty`                   |
| Deposit / SetVaultName / SetLeader against a frozen vault   | `VaultFrozen`                  |
| `CloseVault` against an already-tombstoned vault            | `VaultAlreadyTombstoned`       |
| Operation disallowed against a tombstoned vault             | `VaultTombstoned`              |
| Signer is not the vault's `quote_authority` / `leader`      | `Unauthorized`                 |
| Zero `quote_authority` / `new_authority` / `new_leader` arg | `ZeroAddress`                  |
| `force_withdraw_leader` payout account is not the leader    | `LeaderAccountMismatch`        |
| First (seeding) deposit not signed by the leader            | `SeedingRequiresLeader`        |
| Seeding deposit missing the base or quote leg               | `SeedingRequiresBothLegs`      |
| Non-seeding deposit not sizing exactly one leg              | `SingleLegRequired`            |
| Derived basket exceeds the caller's slippage bounds         | `BasketSlippage`               |
| Operation would breach the vault's `min_leader_share` floor | `MinLeaderShareViolated`       |
| Outside deposit, leader opt-in off                          | `OutsideDepositorsNotAllowed`  |
| Outside deposit, admin approval off                         | `OutsideDepositorsNotApproved` |
| Outside deposit, vault's high-water mark saturated          | `HighWaterMarkSaturated`       |
| Withdraw of more shares than the caller holds               | `InsufficientShares`           |
| `VaultDepositor` PDA ≠ `(market, sector, owner)` seeds      | `VaultDepositorMismatch`       |
| Leader would lead a second open vault on the market         | `LeaderAlreadyLeadsVault`      |
| `SetLeader` names the vault's current leader                | `SameLeader`                   |
| `SetLeader` names a depositor on the same vault             | `NewLeaderIsDepositor`         |
| Vault name not ≤ 32 bytes of printable ASCII                | `InvalidVaultName`             |
| Vault name taken on the market (case-insensitive)           | `VaultNameTaken`               |
| `SetVaultName` on an admin-locked name                      | `VaultNameLocked`              |
| `SetQuoteAuthority` names the current quote authority       | `SameQuoteAuthority`           |
| `CreateVault` / `SetPerfFeeRate` rate above 1,000,000 ppm   | `InvalidPerfFeeRate`           |
| `SetPerfFeeRate` names the current rate                     | `SamePerfFeeRate`              |
| Admin vault setter seq ≠ the sector's `Vault.seq`           | `VaultSeqMismatch`             |
| Reference price unset where a basis read needs it           | `ReferencePriceNotSet`         |
| Swap `limit_price` bits not a well-formed `Price`           | `InvalidPrice`                 |
| Swap `amount_in == 0`                                       | `InvalidAmountIn`              |
| Swap `side` neither Buy nor Sell                            | `InvalidSwapSide`              |
| Swap `limit_price` sentinel wrong for the side              | `InvalidLimitPrice`            |
| `SwapExactIn` leaves any of `amount_in` unspent             | `ExactInShortFill`             |
| Close / sweep mint is not a market base/quote leg           | `NotAMarketTreasury`           |
| Treasury received ≠ amount booked on an inbound leg         | `TransferShortfall`            |
| Teardown ix invoked with the `admin-teardown` feature off   | `TeardownDisabled`             |
