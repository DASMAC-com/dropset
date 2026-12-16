# The on-chain program specification

One file per subject, in reading order:

- [`overview.md`](overview.md): the eCLOB design and why it exists.
- [`conventions.md`](conventions.md): units, types and notation the spec uses.
- [`registry.md`](registry.md): the registry account and admin-gated market
  creation.
- [`market-header.md`](market-header.md): the market header, the fee model and
  market closure.
- [`storage-layout.md`](storage-layout.md): how the market account is laid out.
- [`vault.md`](vault.md): vaults, price, share accounting, the performance fee
  and the frozen and tombstoned states.
- [`liquidity-profile.md`](liquidity-profile.md): the quote ladder and its
  flush.
- [`shares.md`](shares.md): depositor positions and cost basis.
- [`caller-mechanics.md`](caller-mechanics.md): authority gates, admin
  authority and the error surface.
- [`leader-operations.md`](leader-operations.md): `CreateVault` and
  `SetLiquidityProfile`.
- [`set-reference-price.md`](set-reference-price.md): the hot-path price update
  and its expiry gate.
- [`leader-configuration.md`](leader-configuration.md): the remaining leader
  and admin instructions, `SetQuoteAuthority` through `SweepResidual`.
- [`depositor-operations.md`](depositor-operations.md): `Deposit` and
  `Withdraw`.
- [`order-matching.md`](order-matching.md): book construction, fills, fees and
  `SwapExactIn`.
- [`events-and-emission.md`](events-and-emission.md): what the program emits
  and how.
- [`operating-model.md`](operating-model.md): rebalancing and yield accounting.
- [`account-lifecycle.md`](account-lifecycle.md): rent, teardown order and
  feature gating.
