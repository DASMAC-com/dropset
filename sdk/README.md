# Dropset SDK

Off-chain clients for the Dropset eCLOB program, plus the shared book math.
Implements the SDK section of
[`docs/interface/sdk.md`](../docs/interface/sdk.md).

## Layout

```text
sdk/
  idl/dropset.json     Checked-in Anchor IDL (regenerate: `make idl`)
  codama/              Codegen: IDL -> TS + Rust clients (`make sdk`)
  ts/                  @dropset/sdk — @solana/kit client + Price/quoting
  rs/                  dropset-sdk — Rust client + router adapters
  math-core/           dropset-math-core — consensus math: Price codec,
                       matcher arithmetic, share/NAV/PnL kernels;
                       solana-free, runs on-chain (+ WASM)
  interface/           dropset-interface — off-chain account-layout mirror
                       + book simulator; depends on math-core (+ WASM)
  conformance/         Cross-language vectors (Rust + TS both verify)
```

## Two spines

**A. IDL → clients (Codama).** `anchor idl build` emits the IDL; Codama
generates the TypeScript (`@solana/kit`) and Rust clients — instruction
builders, account/event codecs, PDA helpers. Regenerate with
`make idl && make sdk`. Two codegen fix-ups live in `codama/generate.mjs`:
`Price` is remapped to its real `u32` wire form (the on-chain type isn't
`IdlType`, so it surfaces as a fieldless struct), and
`set_liquidity_profile`'s `profile_bytes` is restored to `[u8; 288]`
(anchor-next can't const-eval `PROFILE_BYTES`). That width is asserted on
chain as `PROFILE_SIZE` and derived — not hard-coded — in
`codama/generate.mjs`; it has moved twice already (160 → 224, when per-level
expiry gained its second domain; 224 → 288, when each level gained its flip
spread), so treat any literal restatement of it,
this sentence included, as something to re-check against the on-chain assert.

**B. Book math (`math-core` + `interface`).** The consensus arithmetic —
the `Price` codec, the pure matcher math, and the share/NAV/PnL kernels —
lives once in the solana-free `dropset-math-core` crate and **runs
on-chain**; the program depends on it directly so the engine and every
off-chain consumer share one audited copy. The off-chain account-layout
mirror + just-in-time book reconstruction, which can't be derived from the
IDL (the `Vault` slab is opaque to it), live in `dropset-interface`, which
depends one-way on math-core. The Rust SDK re-exports both. The TS client
currently ships a thin hand-written mirror of the `Price` codec +
native-quoting math, kept in exact integer lockstep with the Rust engine by
the conformance vectors below. `make wasm` compiles `dropset-interface`
(which turns on math-core's `wasm` feature) to one WASM package exporting
both binding sets. That package **is wired into `@dropset/sdk`**: the
market reader reads the resting book through the WASM binding rather than
through a TypeScript re-implementation of the slab layout. That covers the
slab and the book only — the hand-written `Price` codec and native-quoting
mirror named above are a separate surface and are still live.

## Conformance

Four checked-in vector sets under `sdk/conformance/`, each generated from
its Rust reference (`make conformance-vectors`) and replayed in **both**
languages — Rust and TS:

- `price_vectors.json` — the `Price` codec + ratio math (`quote_for_base` /
  `base_for_quote`), via `gen_conformance`; verified by
  `math-core/tests/conformance.rs`, `ts/src/conformance.test.ts`, and
  `programs/dropset/tests/price_conformance.rs` — the last being the
  strongest pin of the three, since it replays the vectors against the
  on-chain reader itself.
- `quoting_vectors.json` — the native↔relative book translation, via
  `gen_quoting`; verified by `rs/tests/quoting_conformance.rs` and
  `ts/src/quoting.conformance.test.ts`.
- `share_vectors.json` — the share/NAV/PnL kernels, via `gen_share`;
  verified by `math-core/tests/share_conformance.rs` and
  `ts/src/share.conformance.test.ts`.
- `simulate_swap_vectors.json` — the swap simulator, via
  `gen_simulate_swap`; verified by `interface/tests/native_conformance.rs` and
  `interface/tests/wasm_conformance.rs` in Rust, and by
  `ts/src/simulate.conformance.test.ts` and `ts/src/wasm.conformance.test.ts`
  in TS.

Run all SDK tests with `make sdk-test`. The Rust `simulate_swap` is
additionally pinned to the engine by
`programs/dropset/tests/sdk_conformance.rs` (litesvm — see Verification
below), and the TS/WASM `simulate_swap` conformance work has landed: both
`simulate.conformance.test.ts` and `wasm.conformance.test.ts` are wired into
the package test script and CI.

## Quoting: native vs relative

The program quotes *relatively* (a reference price + ppm offsets / bps
sizes). Both SDKs add the **native CLOB** direction — specify a full
absolute-price book and translate it to the on-chain `LiquidityProfile`:
`quoting::NativeBook::to_profile` (Rust) / `nativeBookToProfileBytes` (TS).

## Router adapters (`rs/src/adapters`)

A router-agnostic core (`adapters::amm::DropsetAmm`: load → quote via
`simulate_swap` → `swap_exact_in` instruction, **no network calls**) with
thin per-router mappings. `swap_exact_in` reverts unless the whole input is
consumed, so the quote reports an input it cannot fully fill as
`AmmError::CannotFill`; `plain_swap_instruction` keeps the plain `swap` for
direct callers. Both token programs are accepted through the token interface.

- **jupiter** / **dflow** — the `Amm` trait. Drop-in upstream impls are
  blocked on each router forking our SDK + adding a Dropset variant to their
  closed `Swap` enum, and on solana-crate version skew (boundary byte
  conversion).
- **titan** — the `TradingVenue` trait, plus an on-chain adapter module on
  Titan's side; its quote must allocate nothing, average under a
  microsecond, and match the on-chain output exactly.

There is no beethoven handler: beethoven is a library a calling program
links and brings no aggregator flow. `dropset-interface` is an off-chain
layout and simulator crate, and no on-chain CPI crate is built
(interface/sdk.md §6).

## Verification

The generated clients build instruction data that matches the program by
construction (the IDL is generated from it). The hand-written book math is
verified two ways: cross-language conformance vectors (above), and
`programs/dropset/tests/sdk_conformance.rs`, which runs the **real** `swap`
in litesvm and asserts the SDK's `MarketView` decode + `simulate_swap`
prediction equal the on-chain realized amounts (it caught the sector
alignment in `VAULT_ALIGN`). That test runs under `make test`.
