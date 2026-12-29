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
ten vaults allows should fit (a Buy that pays a platform fee may not, below) the
one static limit the taker bot and the TUI's swap probe send ahead of a bare
`swap`. Tests in `programs/dropset/tests/flip.rs` pin each case under a ceiling,
so raising the cap means re-measuring there first — including the leg cap, which
is sized to that limit (see **Order matching** → **Implementation notes — heap
and capacity**).

The measured figures, each the same on every run because the test
fixture's keys are fixed per test: the fee-bearing take at the leg cap on
a fully flipped ten-vault book costs 231.8k CU, 241.2k on a Token-2022
quote leg. The dust takes skip one-atom entries (guard 1f) on a book
already flushed (a flush resets flipped entries), then fill with the
platform fee. Each has a ceiling in `tests/flip.rs`:

| Dust take                                        | Sell             | Buy                  |
| ------------------------------------------------ | ---------------- | -------------------- |
| Eight hostile vaults, 128 skips, 13 legs         | 487.1k           | 516.7k               |
| The same behind the client heap frame            | 488.5k           | 519.5k               |
| The same, framed, on Token-2022 legs             | 495.2k to 510.6k | 529.6k to 538.0k     |
| Nine hostile vaults, 144 skips, 13 legs          | 519.0k           | **561.4k**           |
| The same behind the client heap frame            | 520.4k           | **559.8k**           |
| The same, framed, on Token-2022 legs             | 536.1k to 537.3k | **561.7k to 574.0k** |
| The same, framed, 1% fee on the output leg       | 543.8k           | **577.2k**           |
| Nine hostile vaults, cold book, 72 skips, 8 legs | 348.6k           | 366.0k               |
| One-atom take, cold book, nothing filled         | 86.4k            | 86.6k                |
| One-atom take, flipped book, nothing filled      | 69.4k            | 69.6k                |

Every filling take here pays the platform fee, into an account the take creates.
The bold readings are over the 550,000 CU limit clients send. With no platform
fee, as the taker bot and the TUI send it, the framed nine-hostile Buy costs
524.0k on SPL legs and 527.4k to 533.4k on Token-2022 legs, and fits. The Buy
figures take hostile asks below price 1, where one base atom costs no whole
quote atom, the mirror of a Sell's hostile bids above it. The eight-hostile
Token-2022 range includes the fee-bearing leg.

The compute budget Rust clients send ahead of a bare `swap` (the taker bot and
the TUI's swap probe) is two constants in the Rust SDK's `compute_budget`
module. `SWAP_HEAP_FRAME_BYTES` is a 256 KiB `RequestHeapFrame`, which raises
the program's heap bound (see **Order matching** → **Implementation notes — heap
and capacity**). Its heap cost, 56 CU, is charged on every program invocation in
the transaction, CPIs included. The Token-2022 rows cover the quote leg, the
base leg, or both. With an active 1% transfer fee on its output leg (quote on a
Sell, base on a Buy) a take still settles, since it pays an SPL leg in, and its
payouts and platform fee pay the fee; that is the costliest shape on each side
on the pinned keys (another draw read 578.9k on a Buy with both legs
Token-2022). These Token-2022 keys are not ground to first-bump ATAs, so each
reading carries the rejected bumps its keys draw, at 1,500 CU each (before rc.4
one take read 513.8k and 500.3k on two draws), and part of a gap between two
shapes may be bumps, on the SPL Buy rows too. `SWAP_COMPUTE_UNIT_LIMIT` is
550,000 CU, first sized from the framed eight-hostile take plus a 56,396 CU
margin at a leg cap of 19; the cap is now sized to it instead, on Sells: it
clears the costliest Sell by 6,186 CU on these keys, about four rejected bumps,
so it is not a bound for every key draw. It does not cover every Buy, which
costs more per skipped entry: one that pays a platform fee into an account it
creates, skips nine vaults' 144 entries on a flipped book and fills to the leg
cap overruns it, the costliest pinned one by 27,200 CU, and fails for compute
when sent with it. Paying into an existing account saves about 9k: over four key
draws, which no test pins, that Buy read 546.0k to 547.5k on SPL legs, which
fits, and 549.5k to 566.4k on Token-2022 legs, where all but one reading
overran. The costliest eight-hostile Buy fits by 12,029 CU, and with no platform
fee the costliest nine-hostile one by 16,603, about eleven bumps (one unlucky
draw read 550.3k). The ten-vault maximum is 147 skips before 13 legs; the tests
stop at 144. `create_market` admits a transfer-hook mint, but no hook runs
inside a take, whenever its program is set: the leg CPIs pass `transfer_checked`
no hook accounts, so Token-2022 refuses a hooked transfer
(`tests/token_2022_extensions.rs`). It is one static limit, re-sized from these
measurements; sizing it per take from simulation is rejected. A priority fee is
charged on the requested limit, so the limit was set no higher than its first
margin needed. The frontend's direct swap sets no limit and no frame: it relies
on the default budget of its three instructions, two ATA creates beside the
swap, 600k CU less what the creates use, so that the wallet keeps its priority
fee. It can charge a platform fee, and the costliest Buy would leave the two
creates 22,800 CU, which is not measured to be enough. A routed swap is budgeted
by the aggregator that composes it.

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
