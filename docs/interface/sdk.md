# The SDK

## 6. SDK

Two independent codegen spines:

**(A) IDL → clients.** `anchor-cli` emits the IDL → **Codama** generates the
TypeScript (`@solana/kit`) and Rust clients (instruction builders, account /
event codecs, PDA helpers). CI discipline:

- **How the program is built** — the one canonical statement, which the Makefile
  and CI point at rather than restate. The **program crate** depends on
  `anchor-lang` 2.0 from the `anchor-next` branch, pinned by the lockfile. The
  **tooling** is the stable crates.io `anchor-cli`, pinned to an **exact**
  version (the Makefile's `ANCHOR_CLI_VERSION`, mirrored by the Tests workflow's
  `ANCHOR_VERSION`), which by default builds the **sBPF v3** ELF the program
  ships as, driven through the crates.io `cargo-build-sbf` rather than the Agave
  bundle's copy (the Makefile's `check-sbf` floor, the Tests workflow's exact
  `SBF_VERSION`). The exact CLI pin rather than latest stable is deliberate: the
  CLI generates the IDL, so its version is part of the IDL-diff baseline below.
  The crate pin and the CLI pin move independently: a crate bump is its own
  decision, never a side effect of a CLI bump. The measured toolchain facts and
  the probe recipe behind this bullet are in
  [program-build.md](../program-build.md).
- **Gate CI on a diff of the full regenerated IDL.** `metadata.spec` is the
  Anchor **IDL-spec toolchain** version (constant once the CLI is pinned) and
  `metadata.version` is the program crate version — so an equality check on a
  single metadata string catches **neither** field/type/discriminator changes;
  diff the whole document.

**(B) Consensus math + book math → WASM.** Two solana-free crates, split by
audit severity. **`dropset-math-core`** holds the consensus-critical
arithmetic that **runs on-chain** — the `Price` codec, the pure matcher math,
and the share/NAV/PnL kernels (the seeding `isqrt`, single-leg deposit
sizing, the pro-rata withdrawal slice, and the perf-fee + realized-PnL
formulas). The on-chain program depends on it directly (the `Price` codec via
the `idl` feature; the matcher + share kernels through thin `&mut Vault`
wrappers), so a bug here is an on-chain bug — keeping the crate small focuses
the must-audit surface. **`dropset-interface`** holds the off-chain-only
half — the account-layout mirror and the just-in-time book reconstruction
(`simulate_swap`) that decode raw account bytes for routers, the `/orderbook`
depth endpoint, and the WASM client. It **depends one-way on
`dropset-math-core`** (no cycle) and never runs on-chain, so a bug there
mis-predicts a quote rather than corrupting state — lower audit priority,
parity-pinned by the conformance vectors rather than by the engine running
the code.

**Both clocks are inputs to book reconstruction.** Level expiry is
dual-domain (program/set-reference-price.md → **Expiry — the dual gate**): every
level carries a slot deadline and a wall-clock deadline and rests only while it
is inside both. So `simulate_swap` / `resting_levels` — and every mirror of
them, the pure-TS market view, the TUI, and the frontend book viz — take
`(now_slot, now_unix)`, the second in unix seconds. Passing one where the other
belongs is a **silent** wrong answer: the book renders depth the engine will not
fill, or hides depth it would. Off-chain consumers on a trusted, NTP-synced host
(the maker, the TUI) read `now_unix` from that host's clock rather than the
chain — the sysvar is itself a stake-weighted median accurate only to a few
seconds, so such a host is well inside the noise and the maker's re-quote path
pays no RPC for it. The browser frontend cannot trust the visitor's clock, so it
checks the device clock against `getBlockTime` and corrects it past a tolerance
(`frontend/lib/eclob/chainClock.ts`); removing that correction would let a
skewed device show levels the engine has already dropped. `now_slot` comes from
the chain, since nothing off-chain can derive it. The
`simulate_swap_vectors.json` fixture covers each domain independently
(slot-dead/wall-live, wall-dead/slot-live, and the boundary in each), so a
mirror that drops a conjunct fails rather than merely drifting.

Both compile to **WASM** for any TypeScript consumer that must run the exact
arithmetic. (The on-chain crates cannot target `wasm32`; a hand-mirrored port
is rejected.) `make wasm` builds one package over `dropset-interface` whose
`wasm` feature turns on math-core's, so it exports both the `simulate_swap`
binding and the `Price` codec bindings. Correctness is enforced by **shared
conformance vectors run in both Rust and TS CI**, generated from the engine's
reference traces; the vectors pin **both** the numeric outputs **and** the
chosen wire encoding (open: f) — or scope the first freeze to math and defer
wire-encoding conformance until (f) lands.

Three vector sets are checked in and replayed by both forks:
`price_vectors.json` (the `Price` codec), `quoting_vectors.json` (the
native↔relative book translation), and `share_vectors.json` (all six
share/NAV/PnL kernels above, so the frontend's deposit and withdraw sizing
in `frontend/lib/eclob/vaultTx.ts` runs the engine kernels through WASM;
its display-only PnL breakdown in `frontend/lib/data/pnl.ts` is a float
re-derivation that no vector pins). The `Price` vectors also pin the
**reject contract** via an `encode_reject` set: both forks reject non-finite
and negative inputs (Rust `from_value` → `None`, TS `encodePrice` →
`RangeError`), and also any finite value so large that `value * 1e7`
overflows `u64` (e.g. `1e300`, `1e13`). The latter used to diverge — Rust's
saturating `f64`→`u64` cast normalized huge values to a bogus finite
`Price` while TS threw — but `from_value` now rejects at that boundary so
the two forks agree; the `share_vectors.json` `merge_entry_basis` set
likewise pins the `weighted_average` blend for structurally-valid prices
above the FX band (exact-bigint precision and `u128` saturation).

A fourth fixture, `simulate_swap_vectors.json`, is scoped narrower than the
three above: it pins the book simulator rather than exercising the shared
math-core kernels. It carries three parts: `market_data`, the primary
market's account bytes; `markets`, a map of additional named buffers
(a `far_out` book resting an unaffordable level behind an honest one on each
side, and a `flush` book whose vault materializes its levels from a relative
profile instead of from `remaining`); and `books`, five expected resting
books — one at a live clock for each of the three markets, plus the primary
book at each expiry domain's deadline, where both sides come back empty.
Each case names the buffer it quotes against — `"primary"` means
`market_data`, anything else is a key in `markets`.

It has three readers, spanning four matchers:

- `sdk/interface/tests/wasm_conformance.rs`, gated to the `wasm32` target
  and run under `wasm-pack test --node`, drives the **compiled binding** —
  proving its decode, `side: u8` dispatch, and `Quote` marshalling.
- `sdk/interface/tests/native_conformance.rs` replays the same cases
  through the **native matcher** on the host, so a plain `cargo test`
  covers them. Six of the cases pin the dual expiry gate, and before this
  existed the entire Rust workspace was blind to them — dropping a
  conjunct from the native filter left `cargo test` green and surfaced
  only in the TS or wasm job.
- the TS suite drives the **pure-TS mirror**, and additionally replays the
  `books` block through the **committed** `.wasm` binary — the only
  behavioral gate on that artifact, since CI's byte-diff deliberately skips
  it (`wasm-opt` is not byte-reproducible across platforms).

Together with `programs/dropset/tests/sdk_conformance.rs` pinning the
native matcher to the engine in litesvm, that closes the chain
wasm-binding == native == TS mirror == engine.

One property sits outside that chain and needs its own oracle: the
equal-price **nonce** tie-break. A `Quote` cannot observe it — two levels at
one price fill to identical totals in either order — so no case replay and
no engine differential can see it, and comparing the emitted `books` only
catches a change once the binary is rebuilt. `native_conformance.rs`
therefore derives the expected order from the vaults' own nonces rather than
from the fixture, and the primary market deliberately gives sector 0 the
*newer* quote so that nonce order, sector order and DLL walk order disagree.

`sdk/interface` (`dropset-interface`) is an **off-chain** layout and simulator
crate: the account layouts and `simulate_swap`, with no instruction builders
and no CPI. **No on-chain CPI crate is built**; a program that takes on-chain
calls `swap_exact_in` (§ 4) through its own CPI.
