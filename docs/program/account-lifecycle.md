# Account lifecycle and rent reclamation

For live mainnet testing the program must support full teardown:
every account it ever created can be closed and its rent reclaimed,
so the program can be upgrade-redeployed against the same program
id between cycles. The teardown instructions described here are
**feature-gated** behind a Cargo feature `admin-teardown`, compiled
into testnet and early-mainnet builds, the first mainnet publish
included. The upgrade authority is retained after that publish,
probably in perpetuity, and no fully immutable deploy is assumed or
scheduled: removing the feature, if it happens, is a later upgrade
under that authority, never a republish (operator ruling,
2026-10-30). Authorization while the feature is
enabled is the existing Registry admin set (see **Caller mechanics →
Admin authority**). The gate is a runtime refusal, not a compile-out:
a build without the feature still wires every teardown instruction,
and its IDL lists them as any other build's does, but each refuses
with `TeardownDisabled` (see **Feature gating** below).

## Rent-holding accounts

This is the canonical inventory of every account dropset can create
that holds rent, and the close path for each. "Holds rent" means
SOL lamports that come back on close — accounts inlined into a
parent (vault sectors inside a market slab) do not hold separate
rent and close with their parent.

| #   | Account                                                                        | Owner program          | Holds rent?                                  | Close path                                                                                                                                                                                                                                                                                                           | Rent recipient                            |
| --- | ------------------------------------------------------------------------------ | ---------------------- | -------------------------------------------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | ----------------------------------------- |
| 1   | **Registry** PDA, seeds `[b"registry"]`                                        | dropset                | yes (variable: 8 + header + admin slab tail) | `close_registry` (admin, feature-gated). Pre-condition: `market_count == 0`, zero admins beyond the caller, fee vault closed.                                                                                                                                                                                        | passed-in `rent_recipient`                |
| 2   | **Registry fee vault** ATA, `ata(registry, fee_mint, tp)`                      | SPL Token / Token-2022 | yes (~165–170 B)                             | `close_registry_fee_vault` (admin, feature-gated). Pre-condition: no live markets (`market_count == 0`). Collected fees are drained to a passed-in `token_recipient` first, then CPI `CloseAccount` signed by Registry PDA.                                                                                          | passed-in `rent_recipient`                |
| 3   | **Market** PDA (`MarketHeader` + vault slab inline)                            | dropset                | yes (large; grows with vault count)          | `close_market` (admin, feature-gated). Pre-conditions: `outstanding_vault_depositors == 0`, both treasuries closed.                                                                                                                                                                                                  | passed-in `rent_recipient`                |
| 4   | **Vault** sectors inside the market slab                                       | n/a (inline)           | **no separate rent** — covered by Market's   | closed implicitly by `close_market`; there is no per-vault close instruction. Reclaim (to the free DLL) does not refund any rent.                                                                                                                                                                                    | n/a                                       |
| 5   | **Base treasury** ATA, derived from market PDA                                 | SPL Token / Token-2022 | yes                                          | `close_market_treasury` (admin, feature-gated). Pre-conditions: no vault claims the leg (`Σ vault.base_atoms == 0`) **and** no vault is live (`active_count == 0`). Remaining balance — accrued fee, unsolicited transfers — drained to a passed-in `token_recipient`, then CPI `CloseAccount` signed by market PDA. | passed-in `rent_recipient`                |
| 6   | **Quote treasury** ATA, derived from market PDA                                | SPL Token / Token-2022 | yes                                          | same instruction, run for the quote leg.                                                                                                                                                                                                                                                                             | passed-in `rent_recipient`                |
| 7   | **VaultDepositor** PDA, seeds `("vault_depositor", market, sector_idx, owner)` | dropset                | yes                                          | (a) existing close-on-empty in `Withdraw` when `shares == 0`; (b) `force_withdraw_depositor` (see **Depositor positions and cost basis → Admin force-withdraw**). Either path decrements `MarketHeader.outstanding_vault_depositors`.                                                                                | depositor `owner` — their PDA, their rent |

Everything outside this table (`system_program`, `token_program`,
`ProgramData`, the program executable itself) is not program state
and is out of scope for teardown.

## Teardown ordering

Teardown follows a dependency order — each step's pre-condition is
satisfied by the prior step. Skipping ahead errors out by the
pre-conditions listed in the table above rather than producing an
inconsistent state.

Per market, in order:

1. **Force-withdraw every `VaultDepositor`.** Admin runs
   `force_withdraw_depositor` against each depositor on each vault
   in the market. Each call pays the depositor, closes their PDA
   (rent to the depositor), and decrements
   `MarketHeader.outstanding_vault_depositors`. The market is
   ready for step 4 only when this counter reads zero.

1. **Force-withdraw every leader.** Admin runs
   `force_withdraw_leader` against each vault. The leader's stake
   lives in `vault.leader_shares` (no separate PDA), so this is the
   only way to drain the vault to zero without leader cooperation.
   Each call pays the leader's slice to the leader's
   `(base_mint, quote_mint)` ATAs and zeros `leader_shares`.
   With outside shares
   already zero from step 1, `total_shares` hits zero and the vault
   sector reclaims to the free DLL — but that is just an in-slab
   pointer move, not a separate rent refund. After this step the
   treasury invariants in **MarketHeader** guarantee
   `base_treasury.amount >= accrued_base_fee_atoms` and
   `quote_treasury.amount >= accrued_quote_fee_atoms` — equal on a
   market that neither charged a taker fee nor accumulated any
   unattributed residual, and above it by whatever residual the
   preceding `SweepResidual` runs did not collect. Step 3's
   drain-on-close carries that surplus out regardless, which is why
   teardown does not require the market to be swept clean first.

1. **Close both treasuries.** `close_market_treasury` for the
   base leg, again for the quote leg. Each call requires **two**
   pre-conditions, transfers whatever the treasury still holds to a
   passed-in `token_recipient`, zeros that leg's
   `accrued_<leg>_fee_atoms`, and then closes the ATA:

   - **No vault claims the leg** (`Σ vault.<leg>_atoms == 0`) — so
     depositor principal can never be routed to `token_recipient`.
   - **No vault is live** (`active_count == 0`) — the witness that the
     market is actually at end of life, which step 2 establishes by
     reclaiming every sector.

   The second is not redundant. A leg's claim reaches zero during
   ordinary trading — a vault bought out of its base entirely sits at
   `Σ base_atoms == 0` while still quoting — so the claim check alone
   would let an admin harvest that leg's accrued fees and destroy the ATA
   under a live market, bricking the leg (nothing re-creates a treasury
   for a market that already exists).

   Draining rather than demanding an empty account is what makes this
   step reachable at all. Two balances legitimately survive steps 1–2 and
   no other instruction can move either: the leg's
   `accrued_<leg>_fee_atoms` (the harvest is deferred, and
   `SweepResidual` subtracts the counter rather than paying it out) and
   any **unsolicited transfer** to the ATA — which, since anyone can send
   one, would otherwise be a teardown griefing vector.

1. **Close the market.** `close_market` reclaims the entire
   `MarketHeader` + vault slab rent in one shot, and decrements
   `registry.market_count` by one.

Repeat 1–4 for every market on the registry. Then, once every
market is gone:

1. **Close fee vault(s).** `close_registry_fee_vault` per fee ATA. Each
   call requires `market_count == 0` — the step ordering above already
   establishes it — then drains the vault's collected market-creation
   fees to a passed-in `token_recipient` and closes it. The drain is the
   same shape as the treasuries', and for the same reason: **no**
   instruction moves tokens out of a registry fee ATA, so a single
   collected fee under an empty-account rule would strand the balance and
   block the close (and with it the redeploy) permanently.

   The market-count gate is what draining costs. It replaces the
   empty-account requirement as the handler's state pre-condition, and it
   is load-bearing in both directions: the balance a live registry holds
   is fee revenue this instruction now pays out, and `create_vault` and
   `create_market` both take the fee ATA as a plain constrained account,
   so destroying it under a live market breaks vault creation outright.

   If a market's `fee_config.mint` or the registry's
   `default_fee_config.mint` changed during the program's life, more than
   one fee ATA may exist; close each. The set of historical fee mints is
   **not enumerated on-chain** — the admin maintains it off-chain from
   `SetMarketFeeConfig` and `SetDefaultFeeConfig` events (both create a
   registry fee ATA for the new mint).

1. **Remove all but one admin.** Existing `remove_admin` enforces
   "never empty" — `close_registry` is the only path that drops
   the last admin.

1. **Close the registry.** `close_registry` requires
   `registry.market_count == 0` (witness that step 4 ran for
   every market), zeros the slab, and refunds the Registry PDA's
   lamports to `rent_recipient`.

After the last step the program has zero on-chain state and the upgrade
authority can redeploy a fresh binary at the same program id.

## Bootstrap tolerates pre-existing treasury ATAs

Three accounts the bootstrap path creates are associated token
accounts: the registry fee vault (`ata(registry, fee_mint, tp)`) and
a market's two treasuries (`ata(market, base_mint, tp)` and the quote
leg). All three are created with `init_if_needed`, not `init`, and
adopting a pre-existing account there is deliberate.

ATAs are **permissionlessly creatable by anyone**, and each of these
addresses is a pure function of seeds the program publishes — the
registry is the fixed `[b"registry"]`, and a market PDA is derived
from `(base_mint, quote_mint)`. So every one of them is computable
*before the account exists*, and a stranger can create it for the
cost of rent. Under a plain `init` constraint that permanently
bricked the instruction: an announced-but-uncreated pair could never
be opened, and after a teardown the re-`init` above became a race a
griefer wins — defeating the redeploy-at-the-same-id workflow this
whole section exists to support.

Adoption is safe because the ATA address itself commits to
`(mint, authority, token_program)`. An account at that address is
either the canonical ATA owned by the expected PDA, or it fails the
derivation check — there is no variant where the program adopts an
account a third party still controls. The single-shot guarantees are
unaffected: they rest on the **Registry** and **Market** PDAs, which
are program-owned and so creatable only by this program signing
their seeds. A second `init` or a duplicate `create_market` is still
rejected.

The one behavioral difference is that an adopted ATA may arrive
holding a balance, since a squatter can pre-fund it. Those atoms are
credited to no vault and to no fee accrual, and the recovery path
differs by leg:

- a **market treasury**'s balance is unclaimed residual, recovered by
  `sweep_residual` while the market is live and by
  `close_market_treasury`'s drain at teardown;
- the **registry fee vault**'s balance is *not* reachable by
  `sweep_residual`, which is market-scoped — it pins
  `associated_token::authority = market` and rejects any mint that is
  not one of that market's legs. It rides along with the collected
  create-vault fees and leaves via `close_registry_fee_vault`, on the
  `admin-teardown` surface, which counts it in the `collected` total
  that close reports.

## Feature gating

Every instruction introduced above (`close_registry`,
`close_registry_fee_vault`, `close_market`, `close_market_treasury`,
`force_withdraw_depositor`, `force_withdraw_leader`) is gated by the
`admin-teardown` Cargo feature, a default feature. The gate is at
runtime: every build wires all six instructions into the dispatcher
and the IDL, and only the instruction's body in `#[program]` is
`#[cfg]`-selected. With the
feature on, the handler checks the Registry admin and runs; with it
off, the body is the refusal alone: any caller whose accounts pass
Anchor's validation gets `TeardownDisabled`, admin or not, and that
build has no admin check to reach. Anchor's `#[program]` macro does not carry
a `#[cfg]` onto its generated dispatch, so a per-instruction
compile-out is not available. The feature is compiled into testnet
and mainnet builds, where redeploy-from-scratch is a live operational
tool. It may be removed by a later upgrade under the
retained upgrade authority (see **Account lifecycle and rent
reclamation**); in a build without it, a market's vaults exit only
through the steady-state leader-driven `CloseVault` / drain path,
and the protocol's custody guarantee returns to "no admin can pull a
depositor's funds."

With the feature removed there is correspondingly no admin path to
close the Registry: `close_registry` and `close_market` are
unreachable, and the Registry, its fee vault, the market accounts and
their treasuries persist unless a further upgrade restores a close
path. The `market_count` and
`outstanding_vault_depositors` counters introduced above are kept in
every build regardless: removing them would create a layout fork
between builds and would buy nothing, since with the close-side
instructions gone they simply read but never gate.

Admin-gated **market creation** (see **Registry → Admin gating of
market creation**) is *not* part of this feature — it is steady-state
behavior and present in every build, and `registry.market_count` is
incremented in every build.
