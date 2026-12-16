# Leader operations — configuration and admin

## SetQuoteAuthority

Leader-only. Writes `Vault.quote_authority = new`, where `new` may be
any pubkey including the leader's own (effectively revoking
delegation). Useful for rotating a hot wallet, delegating to a
third-party MM firm, or moving quoting authority while keeping
custody of inventory.

Emits `SetQuoteAuthorityEvent` (`market`, `sector_idx`, `vault_seq`,
`leader`, `old_authority`, `new_authority`). The write is a one-field
diff, but end-of-slot diffs coalesce a rotate-and-rotate-back within
one slot into no change at all, so the event — not the account state —
is how a maker learns its delegation moved.

The new authority must be:

- non-zero (`ZeroAddress`) — the zero address has no private key, so
  stamping it would brick the quoting hot path;
- different from the current quote authority (`SameQuoteAuthority`),
  so no event claims a rotation that never happened — the same rule
  `SetLeader`'s `SameLeader` gate applies.

## SetPerfFeeRate

Leader-only. Writes `Vault.perf_fee_rate = rate_ppm`, after first
running `Realize` at the **old** rate. The high-water mark is
value-per-share and independent of the rate; the rate enters only the
mint `m`. Without realize-first, an excess accrued under the old rate
would be minted at the new one. With it, the mark sits at
`max(hwm, VPS)` when the new rate lands, so the new rate applies only to
gains above that point, in either direction of change. The leader can
already pin the mark at any moment with a dust leader `Deposit`, so the
realizing setter grants no new power.

The rate must be:

- at most 1,000,000 ppm (`InvalidPerfFeeRate`), the `CreateVault`
  bound;
- different from the current rate (`SamePerfFeeRate`), so no event
  claims a change that never happened.

Allowed on frozen and tombstoned vaults, where the realize is a no-op
(the mark is pinned there anyway) and only the rate is written. Emits a
`RealizeEvent` first when the realize mints, then
`SetPerfFeeRateEvent` (`market`, `sector_idx`, `vault_seq`, `leader`,
`old_rate`, `new_rate`).

There is no time lock and no maximum step: the cost of a raise is
reputational, and depositors may `Withdraw` at any time at no cost.

## SetLeader

Leader-only, and **co-signed by the incoming leader**. Writes
`Vault.leader = new_leader` and nothing else. The co-signature proves
the destination key is live at the moment of rotation; a two-step
pending / accept would buy the same proof with stored pending state, a
second instruction, cleanup on close and reclaim, and a guard re-run at
accept time.

The new leader must be:

- non-zero (`ZeroAddress`) — the zero address is the free-list
  emptiness marker, so a zero leader would put a funded vault on the
  free list. Defensive only: no key signs for it, so the co-signature
  already excludes it;
- different from the current leader (`SameLeader`), so no event claims
  a hand-off that never happened;
- not already the leader of an open (live or frozen) vault on the
  market (`LeaderAlreadyLeadsVault`, the same scan `CreateVault` runs);
- not a depositor on this vault (`NewLeaderIsDepositor`): the
  instruction takes the new leader's `VaultDepositor` PDA and requires
  it not to be program-owned. The test is ownership, not lamports,
  because anyone can send lamports to the PDA address. See **Depositor
  positions and cost basis → Leader-and-depositor invariant**.

`quote_authority` does **not** follow the leader: custody and quoting
rotate independently, and can rotate together when a caller bundles a
`SetQuoteAuthority` in the same transaction. `leader_shares`, the HWM,
the fee rate, the flags, `seq`, the `name` and its `name_locked` lock are
unchanged — the same vault under a new key.

Allowed on unfrozen tombstoned vaults: moving custody of a winding-down
vault is exactly what a leaked-key rotation needs. Rejected on frozen
vaults (`VaultFrozen`): a frozen vault blocks its leader key from
`CreateVault` on the market, and rotating it onto a second key the
leader controls would lift that block for the first key. The cost is
accepted: matching skips a frozen vault, but a leaked leader key on one
can still `Withdraw` the leader stake (the `min_leader_share` floor is
bypassed once frozen), and the owner can no longer rotate the key away
first. The block is per key, not per operator. There is
deliberately no admin path, since an admin rotation would be a
custody-seizure lever and admins already hold `FreezeVault`. Emits
`SetLeaderEvent` (`market`, `sector_idx`, `vault_seq`, `old_leader`,
`new_leader`, `quote_authority`).

## SetAllowOutsideDepositors

Leader-only. Writes `Vault.allow_outside_depositors = flag`. Flipping
to `false` blocks **new** outside `Deposit` ix but does not affect
existing outside depositors, who can continue to `Withdraw` normally.

This is only the leader's half of the outside-deposit gate: an
outside `Deposit` also requires admin approval
(`Vault.outside_deposits_approved == 1`, set via
`SetOutsideDepositsApproved`). Setting this flag to `true` on a
vault an admin has not approved has no effect on outside flow until
that approval lands.

## CloseVault

Leader-only. Moves the vault from the active DLL to the tombstone
DLL: matching stops, depositor flows stay open until the vault
drains. This is the intended leader-initiated lifecycle exit ("done
quoting this market"). A never-seeded vault (`total_shares == 0`)
is reclaimed to the free DLL instead, since nothing could ever drain
its tombstone. See **Vault → Frozen and tombstoned vaults** for full
state semantics and the comparison with `FreezeVault`.

The close also blanks `Vault.name` and clears `name_locked`, releasing
the name for the market. Emits `CloseVaultEvent` (`market`,
`sector_idx`, `vault_seq`, `leader`, `active_count_after`, and the
`name` it blanked).

## FreezeVault

Admin-only. Sets `Vault.frozen = 1`. This is the protocol's
revocation lever against a misbehaving leader: the vault stays on
the active DLL (so Reclaim can still unlink it), but the matcher
skips it from the first take after the freeze lands; quote writes
still land but are inert. There is no "unfreeze", and the
leader cannot re-enter the market until the frozen vault drains and
is reclaimed. See **Vault → Frozen and tombstoned vaults** for
full state semantics and the comparison with `CloseVault`.

The freeze also blanks `Vault.name` and sets `name_locked`, releasing
the name for the market and refusing a leader rename. Emits
`FreezeVaultEvent` (`market`, `sector_idx`, `vault_seq`, `leader`, and
the `name` it blanked).

The ix carries `expected_seq` beside `vault_idx` and reverts with
`VaultSeqMismatch` unless the sector's `Vault.seq` equals it. A sector
index can be reused once its vault closes, so without the pin a freeze
read against one vault could land on whichever vault reopened in that
sector. `OverrideVaultName`, `SetOutsideDepositsApproved` and
`SetMinLeaderShare` carry the same pin.

## SetVaultName

Leader-only. Writes `Vault.name` from a `name: String` argument under
the name rules (see **Vault**): an invalid name rejects with
`InvalidVaultName`, one another occupied sector on the market already
carries (case-insensitively) with `VaultNameTaken`. The vault itself is
excluded from that walk, so a leader may re-case its own name; the
empty string blanks it. Refused on a frozen vault (`VaultFrozen`), on
a tombstoned vault (`VaultTombstoned`, so `CloseVault`'s release of the
name and the lock is final), and on an admin-locked name
(`VaultNameLocked`). Emits `SetVaultNameEvent`
(`market`, `sector_idx`, `vault_seq`, `leader`, `old_name`,
`new_name`).

## OverrideVaultName

Admin-only, in the `FreezeVault` account shape and with its
`expected_seq` pin. Takes `name: String` and `lock: bool`: writes the
name (blank allowed) under the same validity and uniqueness rules as
`SetVaultName`, and sets
`Vault.name_locked = lock`. A locked name refuses the leader's
`SetVaultName` until an admin unlocks it. Not refused on a frozen
vault, so the admin path reaches where the leader's does not. Emits
`OverrideVaultNameEvent` (`market`, `sector_idx`, `vault_seq`,
`admin`, `lock`, `old_name`, `new_name`).

## SetOutsideDepositsApproved

Admin-only. Writes `Vault.outside_deposits_approved = flag`. This is
the admin's half of the two-key gate on outside deposits: a vault
takes outside baskets only when an admin has approved it
(`outside_deposits_approved == 1`) **and** the leader has opted in
(`allow_outside_depositors == 1`). New vaults start unapproved
(`outside_deposits_approved == 0` at `CreateVault`), so an admin must
explicitly sign off before any outside depositor can join.

The ix carries `expected_seq` beside `vault_idx` and reverts with
`VaultSeqMismatch` unless the sector's `Vault.seq` equals it. A sector
index can be reused once its vault closes, so without the pin an approval
read against one vault could land on whichever vault reopened in that
sector. The leader-side setter needs no such pin: its leader-signer
check already refuses a different leader.

Setting the flag back to `false` **revokes** approval: it blocks
**new** outside `Deposit` ix but, like the leader's
`SetAllowOutsideDepositors`, does not affect existing outside
depositors, who can continue to `Withdraw` normally. Approval is
independent of `frozen` — freezing a vault already rejects all
deposits (see **FreezeVault**), so revoking approval is the lighter
lever for gating only the outside-deposit path while leaving the
leader free to keep quoting and managing inventory.

## SetMinLeaderShare

Admin-only, with the `FreezeVault` `expected_seq` pin. Writes
`Vault.min_leader_share = value` (ppm), overriding
the floor stamped from `MarketHeader.default_min_leader_share` at
`CreateVault`. This is the per-vault skin-in-the-game lever: lowering it
lets a vault run with a smaller leader stake — e.g. seating an
issuer-funded vault where a stablecoin issuer supplies most of the
basket as an outside depositor and the leader holds only a thin
slice — while leaving every other vault on the market at the default.
Pairs naturally with `SetOutsideDepositsApproved`: the same admin sign-off
that opens a vault to outside baskets can also relax its floor.

The new value takes effect on the next `Deposit` or leader
`Withdraw`; it does not retroactively force an out-of-floor vault
back into compliance. Raising the floor above the current ratio
simply blocks further outside deposits (and floor-violating leader
withdrawals) until the leader tops up, exactly as the standing check
in **Vault → Skin-in-the-game floor** describes.

## SetMarketFeeConfig

Admin-only. Overwrites `MarketHeader.fee_config` (the per-`CreateVault`
fee: `mint` and `atoms`), seeded at market creation from
`Registry.default_fee_config`. Use it to retune the create-vault fee on
a single market — raise or lower the amount, or switch the fee to a
different mint — while every other market stays at its own value.

The admin passes the new mint **and its owning token program**, which
the instruction validates as `token_program == mint.owner` so the
stored pair is always a mint backed by its real, classifiable token
program (classic SPL Token or Token-2022). Both are written into
`fee_config`, and `CreateVault` pins its `fee_token_program` account to
the stored `token_program` — so this check keeps the stored pair
self-consistent, rejecting a mint/program mismatch at configuration
time. Admins should configure only mints **without** the
Token-2022 transfer-fee extension, since that extension would deliver
less than `atoms` into the registry fee ATA.

Changing the mint routes future fees to a fresh registry ATA
(`get_associated_token_address_with_program_id` over
`(registry_pda, mint, token_program)`). `CreateVault` charges into that
ATA but does **not** create it, so the instruction creates it here
eagerly — `init_if_needed`, admin as rent payer — meaning the fee
destination provably exists the moment the config is set; without it the
next `CreateVault` on the market would fail to load the missing account.
The ATA program's `InitializeAccount3` CPI also rejects a non-mint /
wrong-program payload outright, a stronger backstop than the
`mint::token_program` constraint. Fees already collected stay in the
prior ATA and admins sweep both. Takes effect on the next `CreateVault`;
vaults already open are unaffected (the fee is charged only at open
time).

## SetTakerFee

Admin-only. Writes `MarketHeader.taker_fee_ppm = value` (ppm, `Ppm16`),
overriding the rate stamped from `Registry.default_taker_fee` at
`create_market`. The taker fee is read on the swap hot path, so this is
the lever that retunes a live market's taker schedule after launch. It
is a market-wide knob — not per-vault — so it takes no `vault_idx`.
`Ppm16` is a `u16`, so the ~6.55% cap is the type's own maximum: no
value can exceed it and the instruction performs no range check. Takes
effect on the next swap; in-flight quotes are unaffected.

## SetMaxPlatformFee

Admin-only. Writes `MarketHeader.max_platform_fee_bps = value` (bps,
`Bps16`), overriding the ceiling stamped from
`Registry.default_max_platform_fee` at `create_market`. This is the
ceiling on the caller-declared `platform_fee_bps` (see **Order matching
→ Platform fee**), read on the swap hot path, and — since the fee is
permissionless — the only thing bounding how much of a taker's output
any router may skim. Market-wide, so no `vault_idx`.

Unlike `SetTakerFee` this **does** range-check: `Bps16` is a `u16`,
which reaches 65_535 — over 6× `BPS` — so the type is no bound at all.
`value <= 10_000` is enforced, with exactly `BPS` allowed (an admin
declining to place any ceiling below 100%) and `0` allowed (platform
fees turned off on this market, every non-zero declaration rejected).
Takes effect on the next swap.

## SetRegistryDefaults

Admin-only. Retunes the registry-wide scalar defaults stamped onto
**future** markets — `default_taker_fee` (`Ppm16`),
`default_max_platform_fee` (`Bps16`), and `default_min_leader_share`
(`Ppm32`) — each passed as an `Option`, so an admin can move one default
without restating the others (`None` leaves a field untouched). Like
`SetMarketFeeConfig`, the write is **non-retroactive**: it changes only
what the next `create_market` stamps, never the values live markets were
created with. Retune those per market via `SetTakerFee` /
`SetMaxPlatformFee` / `SetMinLeaderShare`. `default_min_leader_share` is
range-checked (`<= 1_000_000` ppm, exactly `PPM` allowed for a
leader-only book), mirroring `SetMinLeaderShare`;
`default_max_platform_fee` is range-checked (`<= 10_000` bps) for the
`Bps16` reason above, so an over-range ceiling can't be stamped onto
every market created afterwards; `default_taker_fee` needs no check for
the `Ppm16` reason above.

The registry's third default, `default_fee_config`, is **not** covered
here: mutating a fee config must eagerly create the registry fee ATA for
a new mint (see `SetMarketFeeConfig`), so it lives in its own ATA-bearing
instruction — `SetDefaultFeeConfig`, below — rather than as an `Option`
field on this pure-header writer.

## SetMaxVaultsPerMarket

Admin-only. Writes the registry header's existing `max_vaults_per_market`
byte, with no account layout change. Unlike the defaults above, the cap
is not stamped onto markets: `CreateVault` reads it from the registry on
every call, so a write applies to every market at once.

The value must lie in `1..=MAX_VAULTS_PER_MARKET_BOUND`, else
`InvalidMaxVaultsPerMarket`. Zero would refuse every `CreateVault`. The bound is
the heap's: on the default 32 KiB heap the fee-bearing take at the leg cap fits
ten active vaults and faults at eleven (see **Order matching** →
**Implementation notes — heap and capacity**), and not every client sends a
heap-frame request (the taker bot and the TUI's swap probe do, the frontend and
a routed swap do not), so `MAX_VAULTS_PER_MARKET_BOUND` is 10, the default.
Today the instruction can lower the cap or restore it, not raise it past ten.
The bound rises once every take path requests a larger heap frame and the
compute ceilings are re-measured.

Lowering the cap below a market's current `active_count` is allowed. No
vault closes; that market's `CreateVault` refuses with `VaultCapExceeded`
(its `active_count < max_vaults_per_market` check) until closes bring the
count below the cap. Emits `SetMaxVaultsPerMarketEvent` with the old and
new cap.

## SetDefaultFeeConfig

Admin-only. Overwrites `Registry.default_fee_config` (the create-vault
fee future markets inherit: `mint`, owning `token_program`, and `atoms`),
seeded once at `init`. It is the registry-level mirror of the per-market
`SetMarketFeeConfig`: same `(mint, token_program)` validation
(`token_program == mint.owner`, via the `mint::token_program` constraint),
same eager `init_if_needed` of the registry fee ATA for the new mint
(admin pays rent). The eager ATA is load-bearing: `create_market` loads
the registry fee ATA for `default_fee_config.mint` but does **not** create
it, so re-pointing the default to a fresh mint without its ATA would brick
the next `create_market` — the same hazard `SetMarketFeeConfig` guards at
the market level. As with the other registry-default levers the write is
**non-retroactive**: it changes only what the next `create_market` stamps,
never the `fee_config` of markets already created (retune those via
`SetMarketFeeConfig`). Admins should configure only mints **without** the
Token-2022 transfer-fee extension, for the reason given under
`SetMarketFeeConfig`.

## SweepResidual

Admin-only, always on (**not** teardown-gated: exact-in fill residue and
unsolicited transfers both strand atoms on a live market). Takes no
arguments; the accounts are the admin, the registry, the market, one leg's
`mint` + owning token program, that leg's treasury ATA, and a
`token_recipient` token account — named to match the two draining
`close_*` instructions, which pay out to a recipient of exactly this kind.
It transfers out
`treasury.amount − Σ vault.<leg>_atoms − accrued_<leg>_fee_atoms`, saturating at
zero, and emits `SweepResidualEvent` with all three terms even when it
sweeps nothing.

Semantics, bounds, and why the residual is routine collection rather than
only a bug alarm: **MarketHeader → Fee model → Residual sweep**. It is
deliberately **not** a fee harvest — the accrued counters are subtracted,
never touched.
