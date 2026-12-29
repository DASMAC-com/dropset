<!-- cspell:word custodying -->

# Registry

The `Registry` is a global singleton account that holds protocol-wide
governance parameters and the admin allowlist.

Vault creation is **permissionless**: any pubkey may call `CreateVault`
by paying the **market's** create-vault fee — `market.fee_config.atoms`
of `market.fee_config.mint` — to the Registry's fee ATA, keyed on
`get_associated_token_address_with_program_id` over
`(registry_pda, fee_config.mint, token_program)`. The token-program
seed is mandatory
(classic SPL Token and Token-2022 derive different ATAs for the same
mint) and is taken from the **fee mint's account `owner`** — the
caller passes the mint and its owning token program, validated
`token_program == fee_config.mint.owner` at `CreateVault`. No storage is
needed on the Registry itself. The fee
is **per market** — each `MarketHeader` carries its own `fee_config`,
seeded from `Registry.default_fee_config` at market creation and
tuned per market by an admin via `SetMarketFeeConfig`. Admins may
call `CreateVault` without paying, including on behalf of others (useful
for protocol-onboarded market makers). If a market's `fee_config.mint`
later changes, `SetMarketFeeConfig` creates the registry ATA for the
new mint going forward and prior fees stay in the old ATA; admins
sweep both.

The per-market cap on vault count (`max_vaults_per_market`) is set by the cost
to reconstruct the ephemeral order book during each take and can be tuned across
the protocol's lifecycle, via `SetMaxVaultsPerMarket`, as CU budgets and runtime
performance evolve; its bound is today's default of ten. A take's cost is the
entries it visits: the legs it fills, at most `MAX_LEGS_PER_SWAP` (13), plus the
entries it skips. It ends its walk once its own remainder is a single unfillable
atom, so a dust taker no longer walks the book, but an entry whose level or
vault cap prices to zero input is still skipped. A bare `swap` gets 200k CU with
no budget instruction: a cold take fits eleven legs in it and the twelfth
crosses it, so no take at the leg cap fits, and every take the default cap of
ten vaults allows must fit the one static limit the taker bot and the TUI's swap
probe send ahead of a bare `swap`. Tests in `programs/dropset/tests/flip.rs` pin
each case under a ceiling, so raising the cap means re-measuring there first —
including the leg cap, which is sized to that limit (see **Order matching** →
**Implementation notes — heap and capacity**).

The measured figures, each the same on every run because the test
fixture's keys are fixed per test: the fee-bearing take at the leg cap on
a fully flipped ten-vault book costs 234.0k CU, 243.4k on a Token-2022
quote leg. The dust takes skip one-atom entries (guard 1f) on a book
already flushed (a flush resets flipped entries), then fill with the
platform fee. Eight hostile vaults ahead of two honest ones: 128 skips and
13 legs, 489.4k. Nine hostile vaults ahead of one honest one: 144 skips and
13 legs, 521.3k. Nine vaults quoting one-atom bids ahead of one honest
vault on a cold book cost a Sell 350.8k. Each has a ceiling in
`tests/flip.rs`.

The compute budget Rust clients send ahead of a bare `swap` (the taker bot and
the TUI's swap probe) is two constants in the Rust SDK's `compute_budget`
module. `SWAP_HEAP_FRAME_BYTES` is a 256 KiB `RequestHeapFrame`, which raises
the program's heap bound (see **Order matching** → **Implementation notes — heap
and capacity**). Its heap cost, 56 CU, is charged on every program invocation in
the transaction, CPIs included, so behind it the eight-hostile take costs 490.8k
and the nine-hostile one 522.6k. With Token-2022 legs behind the frame (the
quote leg, the base leg, or both) the two shapes cost 497.5k to 539.6k. On a
quote leg with an active 1% transfer fee the Sell still settles, since it pays
SPL base in, and its quote payouts and platform fee pay the fee; its
nine-hostile take, at 546.1k, is the costliest measured. These Token-2022 keys
are not ground to first-bump ATAs, so each reading carries the rejected bumps
its keys draw, at 1,500 CU each (before rc.4 one take read 513.8k and 500.3k on
two draws), and part of a gap between two shapes may be bumps. Buy-side dust
takes, including the mirror on a fee-bearing base leg, are not measured.
`SWAP_COMPUTE_UNIT_LIMIT` is 550,000 CU, first sized from the framed
eight-hostile take plus a 56,396 CU margin at a leg cap of 19; the cap is now
sized to it instead, and it clears the costliest by 3,945 CU (under 1%) on these
keys, about two rejected bumps, so it is not a bound for every key draw.
`create_market` admits a transfer-hook mint, but no hook runs inside a take,
whenever its program is set: the leg CPIs pass `transfer_checked` no hook
accounts, so Token-2022 refuses a hooked transfer
(`tests/token_2022_extensions.rs`). It is one static limit, re-sized from these
measurements; sizing it per take from simulation is rejected. A priority fee is
charged on the requested limit, so the limit was set no higher than its first
margin needed. The frontend's direct swap sets no limit and no frame: it relies
on the default budget of its three instructions, two ATA creates beside the
swap, 600k CU less what the creates use, so that the wallet keeps its priority
fee. A routed swap is budgeted by the aggregator that composes it.

Off the take path, `tests/compute_table.rs` pins every instruction under a
ceiling; the costliest is `ForceWithdrawLeader` at 77.3k. The cold paths that
scan the slab grow per tombstoned sector by 17 CU (`CreateVault`), 28
(`SetVaultName`) and 13 (`SetLeader`). A take and a draining withdraw grow only
by the runtime's CPI charge for the market account's length, one CU per 250
bytes on each token transfer the market signs: about 4 CU a 1,088-byte sector
for a take's one, 9 for a withdraw's two.

The byte-exact layout of both records is owned by
[`state/registry.rs`](/programs/dropset/src/state/registry.rs)
(`FeeConfig`, and the `RegistryHeader` + admin-`Set` slab tail that make
up `Registry`) and is canonicalized in the IDL. This section keeps only
the invariants and rationale, not the field-by-field types:

- **`FeeConfig`** pairs the fee `mint` with its owning `token_program`
  and an `atoms` amount. Carrying `token_program` alongside the mint is
  load-bearing: the registry fee ATA is derived by
  `get_associated_token_address_with_program_id` over
  `(registry_pda, fee_config.mint, token_program)`, and classic SPL Token and
  Token-2022 derive different ATAs for the same mint, so the owning
  program cannot be guessed — it is taken from the fee mint's account
  `owner` and validated `token_program == fee_config.mint.owner` at
  `CreateVault`. This fee account is distinct from a market's
  `base_treasury` / `quote_treasury`, which custody pooled trading
  inventory, not protocol fees.
- **`Registry`** holds the protocol-wide defaults stamped onto new markets —
  `default_fee_config`, `default_taker_fee`, `default_max_platform_fee` (default
  `100` bps = 1%; see **Order matching → Platform fee**), and
  `default_min_leader_share` (default `50_000` = 5%; see **Vault →
  Skin-in-the-game floor**) — plus the protocol-wide `max_vaults_per_market`
  (default 10; not stamped but read live at `CreateVault`, so a change applies
  to every market at once; admin-retunable within
  `1..=MAX_VAULTS_PER_MARKET_BOUND` via `SetMaxVaultsPerMarket`), a live
  `market_count` and the admin allowlist (`Set<Pubkey>`). Each default only
  **seeds** the corresponding per-market value at `create_market`; admins tune
  markets and vaults downstream (`SetMarketFeeConfig`, `SetTakerFee`,
  `SetMaxPlatformFee`, `SetMinLeaderShare`, `FreezeVault`,
  `SetOutsideDepositsApproved`) and retune the defaults themselves — for future
  markets — via `SetRegistryDefaults` (the scalars `default_taker_fee` /
  `default_max_platform_fee` / `default_min_leader_share`) and
  `SetDefaultFeeConfig` (the ATA-bearing `default_fee_config`). Admins may also
  open vaults without paying the per-market create-vault fee. **Invariant:**
  `close_registry` requires `market_count == 0` — the only on-chain witness that
  no orphan markets remain, since the program cannot iterate all PDAs to verify
  by enumeration (see **Account lifecycle and rent reclamation**).
- **Layout.** `RegistryHeader` is 226 bytes: the defaults, then
  `market_count`, then the bump, then a 140-byte reserve. The admin tail
  starts at byte 238 of the account data (8-byte discriminator, the
  header, the slab's 4-byte length), so with one admin the account is
  270 bytes, funded to its rent minimum at the current rate. **Carve
  options:**
  registry-level defaults for the per-market caps a market header may
  carve, and a default expiry-tier policy. A registry-level global
  pause was considered and **rejected**: the registry would then sit on
  every take's account list. So was permissionless market creation,
  which stays admin-gated.

Notably absent: there is **no leader allowlist**. Banning a pubkey
would be trivially defeated by registering a fresh wallet, so the
protocol does not maintain one. Admin power is exercised per-vault via
`FreezeVault` (see **Leader operations**), and the non-refundable
per-market create-vault fee (`MarketHeader.fee_config`) acts as the only
material gate on fresh entry: every new wallet pays the fee again, so
spinning up replacements after a freeze has a real, repeated cost
rather than being free.

## Admin gating of market creation

Markets are **not** permissionless. The `create_market` instruction
must verify `signer ∈ registry.admins`
before allocating a `MarketHeader` and its treasuries, and on
success it increments `registry.market_count` by one (the symmetric
decrement happens in `close_market`; see **Account lifecycle and
rent reclamation → Teardown ordering**). This is the steady-state
rule — independent of the `admin-teardown` Cargo feature (which
gates *close*-side instructions); admin-gated *creation* is present
in every build. The check uses the same `AdminSet::admin_contains`
path that `add_admin` and `remove_admin` already use.

Rationale: a market commits the program to custodying two SPL
treasuries and exposing a fresh `(base_mint, quote_mint)` pair to
takers. Mistakes — wrong mint, wrong fee config — cannot be
unilaterally reversed by a leader, only by an admin via the
teardown path. Gating creation on the admin set keeps the set of
live markets bounded and curated. Vault creation inside an existing
market remains permissionless (see `CreateVault`).
