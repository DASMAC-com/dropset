<!-- cspell:word inlines -->

<!-- cspell:word reentrancy -->

<!-- markdownlint-disable MD013 -->

# Anchor event-cpi: deep-research synthesis

The event half of the research note whose heap half, preamble,
coherence checks (§7) and open questions (§8) live in
[`svm-heap.md`](svm-heap.md); its section numbers continue that
file's.

> **Status (Anchor 2.0.0-rc.4).** The `emit_cpi!` expansion quoted
> below allocates on the heap; at rc.4 the macro writes the event into
> a stack buffer the event type sizes, or into storage the caller
> passes, and the program uses both forms
> (`docs/program/events-and-emission.md`).

## 4. Anchor `emit_cpi!` mechanics

**Macro expansion (v1; v2 is functionally identical).**

```rust
// anchor/lang/attribute/event/src/lib.rs:159-196
let disc = anchor_lang::event::EVENT_IX_TAG_LE;          // 8 bytes
let inner_data = anchor_lang::Event::data(&event_struct); // [8B event-disc | borsh body]
let ix_data: Vec<u8> = disc.into_iter().map(|b| *b)
                          .chain(inner_data.into_iter())
                          .collect();
let ix = Instruction::new_with_bytes(
    crate::ID,
    &ix_data,
    vec![AccountMeta::new_readonly(*authority_info.key, true)],
);
invoke_signed(&ix, &[authority_info],
              &[&[b"__event_authority", &[crate::EVENT_AUTHORITY_AND_BUMP.1]]])?;
```

v2 expansion at [`anchor/lang-v2/derive/src/lib.rs:5400-5415`](https://github.com/solana-foundation/anchor/blob/2a191379020f15c1d384bdadd41f23949734ce98/lang-v2/derive/src/lib.rs#L5400-L5415) does the
same with `CpiContext::invoke`.

**On-the-wire data layout.**

```text
[ 8 B EVENT_IX_TAG_LE = e4 45 a5 2e 51 cb 9a 1d ]   // u64 0x1d9acb512ea545e4 to_le_bytes;
                                                    // the u64 itself is sha256("anchor:event")[..8] read BE
[ 8 B event-discriminator = sha256("event:<EventName>")[..8] ]
[ event body — wincode (borsh-wire-compatible) by default,    ]
[ or bytemuck::bytes_of(self) under #[event(bytemuck)]        ]
```

- `EVENT_IX_TAG = 0x1d9acb512ea545e4` at [`anchor/lang/src/event.rs:1-3`](https://github.com/solana-foundation/anchor/blob/2a191379020f15c1d384bdadd41f23949734ce98/lang/src/event.rs#L1-L3)
- Event disc generator at
  [`anchor/lang/attribute/event/src/lib.rs:42-44`](https://github.com/solana-foundation/anchor/blob/2a191379020f15c1d384bdadd41f23949734ce98/lang/attribute/event/src/lib.rs#L42-L44) and
  [`lang/syn/src/codegen/program/common.rs:11-16`](https://github.com/solana-foundation/anchor/blob/2a191379020f15c1d384bdadd41f23949734ce98/lang/syn/src/codegen/program/common.rs#L11-L16)
- Per-event `Event::data` preallocates 256 B (was 1024 pre-0.30):
  [`anchor/lang/attribute/event/src/lib.rs:50-56`](https://github.com/solana-foundation/anchor/blob/2a191379020f15c1d384bdadd41f23949734ce98/lang/attribute/event/src/lib.rs#L50-L56)

**Serialization modes (v2-only).** v2 picks the serializer via the
`#[event]` macro argument
([`lang-v2/derive/src/lib.rs:4915`](https://github.com/solana-foundation/anchor/blob/2a191379020f15c1d384bdadd41f23949734ce98/lang-v2/derive/src/lib.rs#L4915)):

| mode                 | serializer / writer                                                  | constraints                                                 | when to pick                                                                             |
| -------------------- | -------------------------------------------------------------------- | ----------------------------------------------------------- | ---------------------------------------------------------------------------------------- |
| `#[event]` (default) | wincode with `BORSH_CONFIG` — wire output is byte-identical to borsh | supports `Vec` / `String` / `Option` / nested enums         | cold-path events that need dynamic shape (`OpenVault`, `Realize`, `Deposit`, `Withdraw`) |
| `#[event(bytemuck)]` | zero-copy `bytemuck::bytes_of(self)` on a `repr(C)` POD struct       | fixed-size primitives only; no fat pointers, no allocations | hot-path fill events — cheapest emit, smallest stack footprint at the macro site         |

- Wincode branch at
  [`lang-v2/derive/src/lib.rs:3206-3214`](https://github.com/solana-foundation/anchor/blob/2a191379020f15c1d384bdadd41f23949734ce98/lang-v2/derive/src/lib.rs#L3206-L3214)
- Bytemuck branch at
  [`lang-v2/derive/src/lib.rs:3185-3196`](https://github.com/solana-foundation/anchor/blob/2a191379020f15c1d384bdadd41f23949734ce98/lang-v2/derive/src/lib.rs#L3185-L3196)
- IDL `TypeKind::Borsh` vs `TypeKind::BytemuckRepr` tagging at
  [`lang-v2/derive/src/lib.rs:4949-4955`](https://github.com/solana-foundation/anchor/blob/2a191379020f15c1d384bdadd41f23949734ce98/lang-v2/derive/src/lib.rs#L4949-L4955)

Because the default-mode wire format is borsh-identical via
`BORSH_CONFIG`, off-chain decoders that already use borsh keep working
unchanged for default events. Bytemuck events are decoded as a
`repr(C)` blob in the IDL (`{serialization:"bytemuck",repr:{kind:"c"}}`)
and require the indexer to read fields by offset.

**`event_authority` PDA.** Seeds `[b"__event_authority"]`;
address+bump baked at compile time as
`crate::EVENT_AUTHORITY_AND_BUMP`.

- Seeds:
  [`anchor/lang/syn/src/parser/accounts/event_cpi.rs:13-18`](https://github.com/solana-foundation/anchor/blob/2a191379020f15c1d384bdadd41f23949734ce98/lang/syn/src/parser/accounts/event_cpi.rs#L13-L18)
- Bake: [`anchor/lang/attribute/account/src/id.rs:43-53`](https://github.com/solana-foundation/anchor/blob/2a191379020f15c1d384bdadd41f23949734ce98/lang/attribute/account/src/id.rs#L43-L53)

**Injected accounts (last two on the Accounts struct).**

```rust
// anchor/lang-v2/derive/src/lib.rs:5459-5470
#[account(seeds = [b"__event_authority"], bump)]
pub event_authority: UncheckedAccount,
pub program: UncheckedAccount,
```

Caller passes them as `(event_authority_pda, is_signer=false, is_writable=false)` and `(program_id, false, false)`. The program
upgrades `event_authority` to a signer via `invoke_signed` (tests:
[`anchor/tests-v2/tests/event_cpi.rs:79-93`](https://github.com/solana-foundation/anchor/blob/2a191379020f15c1d384bdadd41f23949734ce98/tests-v2/tests/event_cpi.rs#L79-L93)).

**Origin proof on dispatch.** v2 inlines the check at the entrypoint:

```rust
// anchor/lang-v2/derive/src/lib.rs:4510-4546
if __ix_data_len >= 8 {
    let __event_disc: u64 = u64::from_le_bytes(...);
    if __event_disc == EVENT_IX_TAG {
        let __event_authority = __cursor.next();
        if !__event_authority.is_signer() { /* ConstraintSigner */ }
        // recompute find_program_address(&[b"__event_authority"], program_id)
        if !address_eq(...) { /* ConstraintSeeds */ }
        return 0;
    }
}
```

Custom 1-byte ix discriminators that overlap `0xe4` are safe — the
full 8-byte tag is matched intact before user dispatch.

**Feature flag.** v1 needs
`anchor-lang = { features = ["event-cpi"] }`. v2 is always on — no
feature gate ([`anchor/lang-v2/Cargo.toml`](https://github.com/solana-foundation/anchor/blob/2a191379020f15c1d384bdadd41f23949734ce98/lang-v2/Cargo.toml) has no `event-cpi` entry;
`pub fn emit_cpi` declared unconditionally at
[`lang-v2/derive/src/lib.rs:5366`](https://github.com/solana-foundation/anchor/blob/2a191379020f15c1d384bdadd41f23949734ce98/lang-v2/derive/src/lib.rs#L5366)).

**`emit!` vs `emit_cpi!`.**

|                | `emit!`                                    | `emit_cpi!`                                      |
| -------------- | ------------------------------------------ | ------------------------------------------------ |
| transport      | `sol_log_data` → `Program data: <b64>` log | self-CPI; data lives in `meta.innerInstructions` |
| RPC truncation | yes (logs)                                 | no (inner-ix preserved)                          |
| budget         | `LOG_MESSAGES_BYTES_LIMIT` (per-tx)        | per-CPI ix-data cap (10 KiB per call)            |
| CU             | ~syscall base                              | ~1000 CU + `data_len/250`                        |
| accounts       | none                                       | event_authority + program                        |

`emit!` impl at [`anchor/lang/attribute/event/src/lib.rs:103-111`](https://github.com/solana-foundation/anchor/blob/2a191379020f15c1d384bdadd41f23949734ce98/lang/attribute/event/src/lib.rs#L103-L111).
`emit_cpi!` documentation comment notes "more reliable because RPCs
are less likely to truncate CPI information than program logs".

## 5. Bare self-CPI optimization

**The optimization.** Skip Anchor's `__event_dispatch` entirely.
Use `invoke` (not `invoke_signed`) self-CPI with a
*non-EVENT_IX_TAG* prefix routed via a fallback handler — drop
`event_authority` from the accounts list.

**Minimum account list.** One — the `program` account stays on the
outer Accounts struct (any self-CPI requires the callee program's
`AccountInfo` to be available). Inner-instruction records land in
`meta.innerInstructions` regardless of signer status; `programId = caller` always.

**Origin auth (off-chain).** Indexer filters
`innerInstructions[*].instructions[*]` by
`programIdIndex → eclob_program_id`. The runtime guarantees this
field reflects the actual invoking program — no other program can
fake an inner-ix whose `programId` is the eCLOB program. There's no
on-chain enforcement beyond program-id matching, which is acceptable
for an indexer-only channel.

**Custom prefix tag.** Pick a tag that is NOT
`0x1d9acb512ea545e4` (else Anchor's dispatcher hijacks it). Route via
Anchor's fallback handler or a plain SBF program if you want to skip
Anchor entirely.

**When to flip.** When the router-account-list budget is tight
(e.g., the taker instruction is itself invoked via CPI from a router
that adds 30+ account metas, leaving little room before
`MAX_ACCOUNTS_PER_INSTRUCTION = 255`). `#[event_cpi]` injects 2
accounts into the outer Accounts struct (`event_authority` +
`program`); bare drops `event_authority`, keeping `program` —
**saves 1 outer-account slot**. Account-meta CU under SIMD-0339 is
`34 B per meta / 250 B/CU ≈ 0.14 CU` — not material for CU, only
for the account-list count.

**CU comparison.** Same `invoke_units` (1000 / 946 CU under
SIMD-0339) + `data_len/250`. Inside the self-CPI itself the
`event_authority` is the only signer meta Anchor pushes — bare
drops it for `1 × 34/250 ≈ 0.14 CU` and one account-info
translation (`80/250` under SIMD-0339). Negligible per-emit;
meaningful only at high emit counts or tight account budgets.

## 6. Runtime limits that govern fidelity

**Per-CPI instruction-data cap: 10,240 bytes.**

```rust
// agave/transaction-context/src/lib.rs:18
pub const MAX_INSTRUCTION_DATA_LEN: usize = 10 * 1024;
```

Enforced at [`agave/program-runtime/src/cpi.rs:147-160`](https://github.com/anza-xyz/agave/blob/1ad187441b53d2ffb8f41a99e06f44ae27fda219/program-runtime/src/cpi.rs#L147-L160) in
`check_instruction_size`. After `EVENT_IX_TAG_LE` (8 B) + event disc
(8 B) = 16 B of overhead, payload budget per emit =
**10,224 bytes**.

**`LOG_MESSAGES_BYTES_LIMIT` does NOT apply to inner-ix.** Verified.

```rust
// agave/svm-log-collector/src/lib.rs:5
const LOG_MESSAGES_BYTES_LIMIT: usize = 10 * 1000;
```

`LogCollector` only touches `messages: Vec<String>`
([`lib.rs:26-42`](https://github.com/anza-xyz/agave/blob/1ad187441b53d2ffb8f41a99e06f44ae27fda219/svm-log-collector/src/lib.rs#L26-L42)). Inner instructions take a separate path:
`TransactionContext.instruction_trace` → `deconstruct_transaction`
([`agave/svm/src/transaction_processor.rs:1089-1139`](https://github.com/anza-xyz/agave/blob/1ad187441b53d2ffb8f41a99e06f44ae27fda219/svm/src/transaction_processor.rs#L1089-L1139)). The log
collector is never consulted.

**Max CPI stack depth: 5 (9 post-SIMD-0268).**

```rust
// agave/program-runtime/src/execution_budget.rs:8-18
pub const MAX_INSTRUCTION_STACK_DEPTH: usize = 5;
pub const MAX_INSTRUCTION_STACK_DEPTH_SIMD_0268: usize = 9;
```

Top-level ix = height 1; each `emit_cpi!` pushes to height 2 then
pops on return. Self-CPI is permitted via the reentrancy guard's
`is_last` check at
[`agave/program-runtime/src/invoke_context.rs:244-263`](https://github.com/anza-xyz/agave/blob/1ad187441b53d2ffb8f41a99e06f44ae27fda219/program-runtime/src/invoke_context.rs#L244-L263). **Design for 5
(pre-SIMD-0268).** Each top-level emission costs 1 level temporarily.

**Per-tx trace length: 64 instructions total.**

```rust
// agave/transaction-context/src/lib.rs:26
pub const MAX_INSTRUCTION_TRACE_LENGTH: usize = 64;
```

This is the hard ceiling on `emit_cpi!` count per transaction. One
top-level eclob ix + N SPL token CPIs leaves `63 - N` emit slots.
**The matching engine MUST aggregate fills into batched event
payloads, not emit one CPI per fill at scale.**

**No cumulative byte cap on inner-ix data.** Confirmed — only the
per-CPI 10 KiB cap and the 64-count cap. Theoretical upper bound
≈ 63 × 10 KiB ≈ 645 KB; real binding constraints are CU budget
(~1000 CU/emit) and the 64 count.

**Why a large sweep splits.** A match that exhausts >10,224 B of
fill data in one `emit_cpi!` MUST be packed across multiple CPIs.
Build the next CPI when adding the next leg would exceed
`10_224 - cursor`. Cap emits to keep
`total_emits + non_event_cpis + 1 ≤ 64`.
