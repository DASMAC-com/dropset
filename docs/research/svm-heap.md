<!-- cspell:word syscalls -->

<!-- markdownlint-disable MD013 -->

# SVM heap + Anchor event-cpi: deep-research synthesis

Source-grounded notes feeding the **Order matching** and **Events and
emission** sections of `docs/program/`. Every load-bearing
claim cites a GitHub permalink to a specific file:line range in
`anza-xyz/agave`, `anza-xyz/sbpf`, `anza-xyz/pinocchio`,
`solana-foundation/anchor`, or a published crate at a pinned tag.

> **Status (reconciled to shipped code).** The matching engine shipped
> as a **flat `Vec` sorted once** (`swap.rs`: `Vec<HeapEntry>` +
> `sort_by_key`), **not** the `BinaryHeap`/`pop_min` design these
> notes originally recommended. At the shipped `N_LEVELS = 8`
> (`state/market.rs`), the whole book is small enough that a single
> sort is simpler and costs no meaningful CU, and the spec's
> price-time priority falls out of one `sort_by_key`. The
> `BinaryHeap` analysis below (§2 idioms, §3 recipe) is kept as a
> **considered-and-rejected** alternative — the heap-mechanics,
> `emit_cpi!`, and runtime-limit research in §1 and §4–§6 stays
> authoritative. The `MAX_LEVELS_PER_SIDE` constant referenced by the
> original capacity math was never added; reads as `N_LEVELS = 8`.
>
> **Status (Anchor 2.0.0-rc.4).** The heap figures for the take at the
> leg cap below (ten vaults fit and eleven fault; eleven to seventeen
> behind a 256 KiB frame; the heap setting the default vault cap) were
> measured on the earlier Anchor commit with a cap of 19 legs. At rc.4
> `emit_cpi!` writes each event on the stack, the take at the cap fits
> the default heap on every flipped book the tests build, and compute,
> not the heap, sizes `MAX_LEGS_PER_SWAP` (now 13). The current figures
> are in `docs/program/order-matching.md` (heap and capacity).

The Anchor `emit_cpi!` mechanics, the bare self-CPI optimization and
the runtime limits (§4–§6) live in
[`anchor-emit-cpi.md`](anchor-emit-cpi.md); the coherence checks and
open questions (§7–§8) span both halves and stay here.

## 1. SVM heap mechanics (what we're actually getting)

**Default and max heap.** Programs get 32 KiB heap by default; the
runtime accepts requests in [32 KiB, 256 KiB] in 1 KiB multiples.

- `pub const HEAP_LENGTH: usize = 32 * 1024;` at
  [`solana-program-entrypoint-3.1.1/src/lib.rs:37-39`](https://github.com/anza-xyz/solana-sdk/blob/program-entrypoint%40v3.1.1/program-entrypoint/src/lib.rs#L37-L39)
- `pub const MAX_HEAP_FRAME_BYTES: u32 = 256 * 1024;` at
  [`agave/program-runtime/src/execution_budget.rs:48`](https://github.com/anza-xyz/agave/blob/1ad187441b53d2ffb8f41a99e06f44ae27fda219/program-runtime/src/execution_budget.rs#L48)
- Sanitization:
  `(MIN_HEAP_FRAME_BYTES..=MAX_HEAP_FRAME_BYTES).contains(&bytes) && bytes.is_multiple_of(1024)`
  at [`agave/compute-budget-instruction/src/compute_budget_instruction_details.rs:192-194`](https://github.com/anza-xyz/agave/blob/1ad187441b53d2ffb8f41a99e06f44ae27fda219/compute-budget-instruction/src/compute_budget_instruction_details.rs#L192-L194)

**CU cost.** 8 CU per extra 32 KiB page. 32 KiB → 0 CU,
64 KiB → 8 CU, 256 KiB → 56 CU. Charged once up front when the VM is
created.

- `pub const DEFAULT_HEAP_COST: u64 = 8;` at
  [`agave/program-runtime/src/execution_budget.rs:41-43`](https://github.com/anza-xyz/agave/blob/1ad187441b53d2ffb8f41a99e06f44ae27fda219/program-runtime/src/execution_budget.rs#L41-L43)
- `calculate_heap_cost` at [`agave/program-runtime/src/vm.rs:34-45`](https://github.com/anza-xyz/agave/blob/1ad187441b53d2ffb8f41a99e06f44ae27fda219/program-runtime/src/vm.rs#L34-L45)
- Charge site: `invoke_context.consume_checked(calculate_heap_cost(...))`
  at [`agave/program-runtime/src/vm.rs:128-133`](https://github.com/anza-xyz/agave/blob/1ad187441b53d2ffb8f41a99e06f44ae27fda219/program-runtime/src/vm.rs#L128-L133)

**VM memory map.** Four 4 GiB virtual regions. The heap is region 3.

```text
MM_BYTECODE_START = 1 << 32   // 0x1_0000_0000  program (RO)
MM_STACK_START    = 2 << 32   // 0x2_0000_0000  stack (RW)
MM_HEAP_START     = 3 << 32   // 0x3_0000_0000  heap  (RW)
MM_INPUT_START    = 4 << 32   // 0x4_0000_0000  accounts (RW)
```

- Constants at [`solana-sbpf-0.16.0/src/ebpf.rs:38-51`](https://github.com/anza-xyz/sbpf/blob/v0.16.0/src/ebpf.rs#L38-L51)
- Heap region wired writable:
  `MemoryRegion::new_writable(heap, MM_HEAP_START)` at
  [`agave/program-runtime/src/vm.rs:105`](https://github.com/anza-xyz/agave/blob/1ad187441b53d2ffb8f41a99e06f44ae27fda219/program-runtime/src/vm.rs#L105)
- OOB heap access labelled `"heap"`: [`memory_region.rs:219-224`](https://github.com/anza-xyz/sbpf/blob/239cb0bb771224bc49ca679c6a93ee7a876e8cbc/src/memory_region.rs#L219-L224)

**Default allocator: bump, no free.** Anchor v2 programs install
Pinocchio's `BumpAllocator` via `#[program]` expansion
([`anchor/lang-v2/derive/src/lib.rs:4656-4660`](https://github.com/solana-foundation/anchor/blob/2a191379020f15c1d384bdadd41f23949734ce98/lang-v2/derive/src/lib.rs#L4656-L4660):
`pinocchio::default_allocator!()`). `dealloc` is a no-op:

```rust
// pinocchio/sdk/src/entrypoint/mod.rs:832-833
unsafe fn dealloc(&self, _: *mut u8, _: Layout) {}
```

The Pinocchio default writes the bump pointer into the first 8 bytes
of the heap region
([`pinocchio/sdk/src/entrypoint/mod.rs:796-806`](https://github.com/anza-xyz/pinocchio/blob/009301423f920fd105bd32a25560d127b6f0bf4f/sdk/src/entrypoint/mod.rs#L796-L806)), so usable heap =
`heap_size - sizeof(usize) - alignment_slack`.

Note: the *solana-program* (non-Pinocchio) default `BumpAllocator` is
hard-coded to `HEAP_LENGTH=32 KiB`
([`solana-program-entrypoint-3.1.1/src/lib.rs:219-230`](https://github.com/anza-xyz/solana-sdk/blob/program-entrypoint%40v3.1.1/program-entrypoint/src/lib.rs#L219-L230)); enlarging via
`RequestHeapFrame` requires a custom `#[global_allocator]` to actually
USE the extra bytes. Pinocchio's `default_allocator!` macro is **also
not parameterized** — it hard-codes `MAX_HEAP_LENGTH = 256 KiB` as the
allocator end
([`pinocchio/sdk/src/entrypoint/mod.rs:610-621`](https://github.com/anza-xyz/pinocchio/blob/009301423f920fd105bd32a25560d127b6f0bf4f/sdk/src/entrypoint/mod.rs#L610-L621)).
The allocator hands out addresses up to 256 KiB regardless of the
runtime-requested frame; allocations above the actually-mapped frame
succeed at the allocator level but fault on access. Within the default
32 KiB frame this is invisible, but Dropset's costliest take sits at its
edge: the fee-bearing take at the leg cap on a fully flipped book fits
ten vaults and faults at eleven, and behind a 256 KiB `RequestHeapFrame`
completes (`programs/dropset/tests/flip.rs`). Above 32 KiB you must call
`RequestHeapFrame` so the VM maps the region.

**Legacy `sol_alloc_free_` is dead** for new deployments
([`agave/syscalls/src/lib.rs:476-481`](https://github.com/anza-xyz/agave/blob/1ad187441b53d2ffb8f41a99e06f44ae27fda219/syscalls/src/lib.rs#L476-L481), gated by
`disable_deploy_of_alloc_free_syscall`). Ignore.

## 2. Stack vs heap for the ephemeral book

**Stack constraints.** Default SBPF frame = 4096 B, max call
depth = 64, total stack = 256 KiB ([`sbpf/src/vm.rs:107-110`](https://github.com/anza-xyz/sbpf/blob/239cb0bb771224bc49ca679c6a93ee7a876e8cbc/src/vm.rs#L107-L110),
[`vm.rs:99-101`](https://github.com/anza-xyz/sbpf/blob/239cb0bb771224bc49ca679c6a93ee7a876e8cbc/src/vm.rs#L99-L101)). Any single allocation > ~3 KiB in a frame risks
overflow; recursion bounded at 64.

→ **The ephemeral book is heap-allocated.** It's a dynamically-sized
`Vec` whose length isn't known until the active-DLL walk finishes, and
at the `u8` ceiling of `max_vaults_per_market` it would reach ~160 KiB
(2 × 255 × `N_LEVELS = 8` × ~40 B) — far past the 4 KiB frame. Even at
the default cap (~6.25 KiB, see below) a stack buffer would have to be
worst-case-sized and would crowd the frame's other locals, so the heap
is the right home regardless.

**Allocation idioms ranked.**

| idiom                          | when                                                                                                                                                    |
| ------------------------------ | ------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `Vec` + `sort_by_key`          | **the shipped matching engine** — collect all live levels, sort once; cheapest when the whole book fits in one buffer                                   |
| `BinaryHeap::with_capacity(N)` | incremental `pop_min` without a full sort; considered for the matcher but not shipped (a single sort is simpler at `N_LEVELS = 8`)                      |
| `Box<[T; N]>`                  | fixed-size slab, no pop-min semantics; you'd reimplement sift-down                                                                                      |
| `Vec::with_capacity(N)`        | how the shipped `Vec` above is sized — one up-front allocation of `2 × N_LEVELS × active_count` entries, so the bump allocator leaks no outgrown buffer |
| `Vec::new()` + push            | starts empty and doubles; each doubling leaks the old buffer on the bump allocator, which the heap-bound take cannot afford                             |

**Capacity math.** The shipped `HeapEntry` (`swap.rs`) carries
`(price_key:u32, price:Price, nonce:u64, sector_idx:u32, level_idx:u32, size:u64)` plus a `flipped: bool` — about **40 B/entry** at 8-byte alignment
(the original research used a tighter
`(key, nonce, size, vault_idx:u16, level_idx:u8)` tuple, ~32 B
under `#[repr(C)]`). The book is **`N_LEVELS = 8`** levels/side
(`state/market.rs`), not the 32/side the original draft assumed, and a
vault rests up to `2 × N_LEVELS` entries, own plus flipped. At
`DEFAULT_MAX_VAULTS_PER_MARKET = 10`
([`programs/dropset/src/state/registry.rs:19`](https://github.com/DASMAC-com/dropset/blob/399148c5025044c88bd3fa7f6f3b5a941e8af4ac/programs/dropset/src/state/registry.rs#L19))
that is 160 entries × ~40 B ≈ **6.25 KiB**, pre-sized in one allocation.
The book alone fits the 32 KiB default heap, but it is not what binds:
the per-leg fill bookkeeping is (`docs/program/order-matching.md` →
**Order matching** → **Implementation notes — heap and capacity**).

**When to `request_heap_frame`.** Measured, not estimated: the
fee-bearing take at the leg cap on a fully flipped book fits ten vaults
in the 32 KiB default and faults at eleven, so the default cap sits at
the heap's edge (`programs/dropset/tests/flip.rs`). Behind a 256 KiB
request the same take completes on up to seventeen vaults, as far as
measured. The request costs 8 CU per extra 32 KiB, 56 CU, on every
program invocation in the transaction, CPIs included: 1,718 CU on the
costliest take the suite builds. The taker bot and the TUI's swap probe
send it (`SWAP_HEAP_FRAME_BYTES` in the Rust SDK).

**v2 import note.** `lang-v2` is `#![no_std]`
([`anchor/lang-v2/src/lib.rs:5-6`](https://github.com/solana-foundation/anchor/blob/2a191379020f15c1d384bdadd41f23949734ce98/lang-v2/src/lib.rs#L5-L6)). The shipped matcher uses
`alloc::vec::Vec`; a heap variant would use
`alloc::collections::BinaryHeap`, not the `std` one.

## 3. The matching engine on the heap (concrete recipe)

**The keyed-entry shape (shipped).** Collect every live level into a
flat `Vec`, translating the price to a `u32` sort key at push time so
a single `sort_by_key` orders both sides without a per-compare
branch:

```rust
extern crate alloc;

#[derive(Copy, Clone)]
struct HeapEntry {
    price_key: u32,  // ask: price.as_u32(); bid: price.bid_key()
    price: Price,    // original price, kept for the fill math
    nonce: u64,      // (stamp & !FLUSH_BIT) — masked at push
    sector_idx: u32,
    level_idx: u32,
    size: u64,
}

let mut heap: alloc::vec::Vec<HeapEntry> = alloc::vec::Vec::new();
// ... walk the active DLL, push one entry per live level ...
heap.sort_by_key(|e| (e.price_key, e.nonce, e.sector_idx, e.level_idx));
```

`Price::bid_key()` already exists at
[`sdk/price-core/src/price.rs:251-257`](https://github.com/DASMAC-com/dropset/blob/fac006594ae37b61f46cd7d5429ea4b4ad07d857/sdk/price-core/src/price.rs#L251-L257) and maps the highest bid
price to the lowest `u32`, so the ascending `sort_by_key` puts the
best price first on both sides; asks use `as_u32()` directly. The
struct keeps the original `Price` alongside the key because the fill
loop needs it for the quote/base conversion — the sort reads
`price_key`, not `price`, so the "key inversion" pitfall below is
sidestepped. `sector_idx` / `level_idx` are appended to the sort key
as a deterministic final tiebreak after `(price_key, nonce)`.

**Sizing.** The shipped code pre-sizes the `Vec` with
`Vec::with_capacity(2 × N_LEVELS × active_count)` (160 entries at the
default cap) for a single up-front allocation, since the bump allocator
never reclaims a doubled-away buffer
([`pinocchio/sdk/src/entrypoint/mod.rs:832-833`](https://github.com/anza-xyz/pinocchio/blob/009301423f920fd105bd32a25560d127b6f0bf4f/sdk/src/entrypoint/mod.rs#L832-L833)).

**Why a sorted `Vec` over a `BinaryHeap` (considered, rejected).** A
min-heap with `pop_min` avoids materializing a fully-sorted order
when the taker consumes only the first few levels. At `N_LEVELS = 8`
the book is tiny, the taker often sweeps most of it, and a flat sort
is simpler to read and free of the `Reverse`/comparator bookkeeping —
so the heap was dropped in favor of one `sort_by_key`. Revisit if
`N_LEVELS` or `max_vaults_per_market` grow by an order of magnitude.

**Tear-down.** The `Vec` is dropped at instruction return when the VM
tears down the entire heap region. No explicit `dealloc` is run
(bump allocator's `dealloc` is a no-op anyway). Zero work; zero CU.

**Pitfalls.**

- **Grow-time realloc leak.** Each `Vec` doubling permanently
  consumes `old + new` bytes for the rest of the instruction; bounded
  but real. Pre-size with `Vec::with_capacity` if the book grows.
- **Key inversion mistake.** Don't sort on `Price` directly and flip
  the comparator — translate to a `u32` key (`as_u32()` / `bid_key()`)
  at push time and sort on the key, as the shipped `HeapEntry` does.
- **FLUSH_BIT masking.** Per **program/order-matching.md → Order matching →
  Book construction**: mask `stamp & !FLUSH_BIT` at push time (when
  the `nonce` key is captured), not at compare time.
- **Stack pressure from event literal.** `emit_cpi!(FillEvent { .. })`
  puts the struct literal on the stack at the macro site
  ([`anchor/lang/attribute/event/src/lib.rs:166-195`](https://github.com/solana-foundation/anchor/blob/2a191379020f15c1d384bdadd41f23949734ce98/lang/attribute/event/src/lib.rs#L166-L195)). Keep
  fill-event structs small (fixed-size primitives only).

## 7. Architecture-spec coherence checks

| Spec claim (program spec section)                                                         | Status                                     | Notes                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                         |
| ----------------------------------------------------------------------------------------- | ------------------------------------------ | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Ephemeral book on SVM program heap (**Order matching**)                                   | **CONFIRMED**                              | Default 32 KiB heap covers the 10-vault × `N_LEVELS = 8` case at the §3 entry layout (~2.5 KiB; wide margin).                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                 |
| Cross-vault price-time priority for bids (**Order matching → Book construction**)         | **CONFIRMED — shipped as a sorted `Vec`**  | Shipped builds a flat `Vec<HeapEntry>` and runs one `sort_by_key((price_key, nonce, sector_idx, level_idx))`, where `price_key` is `price.bid_key()` for bids / `price.as_u32()` for asks ([`sdk/price-core/src/matching.rs:113-127`](https://github.com/DASMAC-com/dropset/blob/fac006594ae37b61f46cd7d5429ea4b4ad07d857/sdk/price-core/src/matching.rs#L113-L127) builds the flat `Vec<Lvl>` and runs the sort; the `sort_key` comparator lives at [`sdk/price-core/src/matching_math.rs:66-72`](https://github.com/DASMAC-com/dropset/blob/fac006594ae37b61f46cd7d5429ea4b4ad07d857/sdk/price-core/src/matching_math.rs#L66-L72)) — **not** the `BinaryHeap`/`pop_min` originally drafted in §2–§3, which is kept there as a rejected alternative. The `bid_key` trick still keeps both sides on one ascending comparator. |
| Inner-ix data not subject to `LOG_MESSAGES_BYTES_LIMIT` (**Events and emission**)         | **CONFIRMED**                              | LogCollector path ([`svm-log-collector/src/lib.rs:5`](https://github.com/anza-xyz/agave/blob/1ad187441b53d2ffb8f41a99e06f44ae27fda219/svm-log-collector/src/lib.rs#L5), [`:26-42`](https://github.com/anza-xyz/agave/blob/1ad187441b53d2ffb8f41a99e06f44ae27fda219/svm-log-collector/src/lib.rs#L26-L42)) is wholly separate from `instruction_trace` ([`transaction_processor.rs:1089-1139`](https://github.com/anza-xyz/agave/blob/1ad187441b53d2ffb8f41a99e06f44ae27fda219/svm/src/transaction_processor.rs#L1089-L1139)).                                                                                                                                                                                                                                                                                                 |
| `emit_cpi!` appends `event_authority` and `program` accounts (**Events and emission**)    | **CONFIRMED — outer Accounts struct only** | [`lang-v2/derive/src/lib.rs:5459-5470`](https://github.com/solana-foundation/anchor/blob/2a191379020f15c1d384bdadd41f23949734ce98/lang-v2/derive/src/lib.rs#L5459-L5470) — order is `event_authority` then `program`. The self-CPI invocation itself takes only `event_authority` as a readonly signer ([`lang-v2/derive/src/lib.rs:5370-5395`](https://github.com/solana-foundation/anchor/blob/2a191379020f15c1d384bdadd41f23949734ce98/lang-v2/derive/src/lib.rs#L5370-L5395)); `program` is on the outer struct so the runtime can supply its `AccountInfo` to the invoke.                                                                                                                                                                                                                                                |
| Bare self-CPI carries event in ix-data, drops `event_authority` (**Events and emission**) | **CONFIRMED**                              | Off-chain origin proof reduces to `programId == self`. Acceptable for indexer-only channel. Must use a non-`EVENT_IX_TAG` prefix to avoid Anchor's dispatcher hijack.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                         |
| No cumulative cap on inner-ix data across a tx (**Events and emission**)                  | **CONFIRMED**                              | Only the per-CPI 10 KiB and the 64-instruction trace count constrain.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                         |
| Single CPI ix-data ~10 KB (**Events and emission**)                                       | **CONFIRMED**                              | Exactly 10,240 B ([`transaction-context/src/lib.rs:18`](https://github.com/anza-xyz/agave/blob/1ad187441b53d2ffb8f41a99e06f44ae27fda219/transaction-context/src/lib.rs#L18)). Effective event-payload budget = 10,224 B after 16 B tag+disc overhead.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                         |

**Add to spec (not currently called out):**

- Per-tx trace length cap of **64** is the binding ceiling on emit
  count, not the per-CPI cap. Budget emits against
  `64 - (top_level + token_cpis)`.
- Each `emit_cpi!` adds `~1000 CU + data_len/250` CU. At ~120 B/event
  ≈ 1000.5 CU/emit. 200 emits ≈ 200 KCU.
- **Event serialization mode.** Use `#[event(bytemuck)]` for the
  fill event — the payload is fixed-size primitives (taker pubkey,
  leader pubkey, quote_authority pubkey, fill amounts, price,
  post-fill inventory), it's emitted per leg on the hot path, and
  bytemuck cuts both the serializer cost and the stack footprint of
  the struct literal at the macro site (Section 3 pitfall). Use the
  default `#[event]` (wincode, borsh-wire-compatible) for cold-path
  events that benefit from `Vec` / `String` / `Option` — `OpenVault`,
  `Realize`, `Deposit`, `Withdraw`.

## 8. Open questions / things to verify before implementing

**To verify before implementing:**

1. **`MAX_LEVELS_PER_SIDE` constant — RESOLVED.** The original
   capacity math in §2 and recipe in §3 referenced
   `MAX_LEVELS_PER_SIDE` (assumed 32). No such constant was ever
   added; the program ships `N_LEVELS = 8` (`state/market.rs`) as the
   per-side level count, and the matcher is a sorted `Vec`, not a
   capacity-sized `BinaryHeap`. The book is ≤
   `2 × max_vaults_per_market × N_LEVELS` entries (160 at the default
   cap of 10), ~6.25 KiB. The heap fit is asserted by test, not at
   build time: `programs/dropset/tests/flip.rs` pins that the
   fee-bearing take at the leg cap fits ten vaults and faults at eleven.
   Use `N_LEVELS` anywhere the old notes say `MAX_LEVELS_PER_SIDE`.
1. **Bare self-CPI under v2's dispatcher.** v2's entrypoint matches
   the full 8-byte `EVENT_IX_TAG` before user dispatch
   ([`lang-v2/derive/src/lib.rs:4510-4546`](https://github.com/solana-foundation/anchor/blob/2a191379020f15c1d384bdadd41f23949734ce98/lang-v2/derive/src/lib.rs#L4510-L4546)). A bare self-CPI must use
   a prefix where the first 8 bytes ≠ `0x1d9acb512ea545e4`.
   **Verify with a unit test** that a chosen bare-tag is routed to
   the fallback handler.
1. **SIMD-0268 / SIMD-0339 activation status.** The doc designs for
   pre-SIMD-0268 numbers (stack depth 5, invoke 1000 CU). Before
   relying on the higher post-SIMD numbers, check the current
   Agave feature-gate set against the cluster you're targeting.

**Where docs lag the code:**

- Solana docs claim a 32 KiB default heap "fits the BumpAllocator"
  but the *solana-program* allocator is hard-pinned to 32 KiB
  regardless of `RequestHeapFrame`
  ([`solana-program-entrypoint-3.1.1/src/lib.rs:219-230`](https://github.com/anza-xyz/solana-sdk/blob/program-entrypoint%40v3.1.1/program-entrypoint/src/lib.rs#L219-L230)). Only
  Pinocchio's allocator (which Anchor v2 installs) reads the actual
  frame size. Don't trust generic Solana guides on heap-sizing for
  v2 programs.
- SIMD-0268 (5 → 9 stack depth) and SIMD-0339 (CPI account-info
  limit + 946 CU base) are activated/in-review and change CU math at
  the margin. Design for pre-SIMD-0268 numbers (5 depth, 1000 CU)
  and treat post-activation as headroom.
