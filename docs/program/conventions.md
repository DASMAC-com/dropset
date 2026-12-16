# Conventions

**Ppm (parts per million)** is the unit for all sub-basis-point rates
in this spec: 1 ppm = 10⁻⁶ = 0.0001 bps; 1 bps = 100 ppm;
1% = 10,000 ppm; 100% = 1,000,000 ppm.
Two integer widths appear:

- `Ppm16` — `u16`, max 65,535 ppm ≈ 6.55%. Used where a tight cap is
  intentional (e.g. taker fee rate).
- `Ppm32` — `u32`, max ~4.29 billion ppm ≈ 4,294%. Used where a wider
  range is needed (e.g. price offsets).

**Basis points (bps)** apply to coarser rates where ppm granularity
is overkill: `size_bps` (per-level fraction of inventory).
Convention: 10000 = 100%.

**Layout by concern, one reserve, and the carve rule.** Every account
header and the byte-exact `FillEvent` lay their fields out by concern:
identity, then price or configuration, then ledger and counters, then
every byte-wide field together (the flags, then the PDA bump), then one
`_reserved` block, then any slab tail. There are no padding fields.
Every field is an alignment-1 `Pod*` wrapper except `Price`, the one
deliberate native `u32` at alignment 4 — so every struct that embeds a
`Price` has a stride that is a multiple of 4 and every `Price` sits at
a 4-aligned offset. Accounts are cast in place, and off-chain readers
cast at arbitrary byte offsets; alignment-1 wrappers keep that portable.
Each reserve is sized to its struct's list of **nameable carves** (the
fields that could plausibly arrive later), roughly doubled. A carve:

- takes bytes from the **front** of the reserve, moves no other field,
  and changes no size;
- is an alignment-1 wrapper, since the reserve's front need not be
  4-aligned (a carved price is stored as `PodU32` bits);
- states its **zero as the pre-carve meaning**, so an account written
  before the carve reads correctly after it — which is why the program
  tests assert, after every successful transaction, that each
  account-header reserve it touched is all-zero, and that every emitted
  `FillEvent`'s reserve is;
- adds an offset assert beside the struct.

There is no version byte. If a size change is ever unavoidable, the data
length is the version. Each section below records its struct's carve
list as **options, not commitments**.
