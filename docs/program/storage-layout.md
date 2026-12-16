# Storage layout

Physically, the market account is a single contiguous slab grown by
`realloc`: the `MarketHeader` followed by a fixed-size sector array,
with three threaded lists tracking active, tombstoned, and free
sectors.

```txt
+----------------+----------+----------+----------+----------+-----+
| MarketHeader   | Sector 0 | Sector 1 | Sector 2 | Sector 3 | ... |
+----------------+----------+----------+----------+----------+-----+
```

Byte for byte, the data region is the 8-byte discriminator, the 396-byte
header, the slab's `u32` length, then the sectors. `Vault` is 4-aligned
(it embeds `Price`), so the first sector starts at
`align_up(8 + 396 + 4, 4)` = **408** — already aligned, so there is no
pad before sector 0. The assembly entrypoint reads the nonce at data
offset 232, the slab length at 404 and sector 0 at 408 as literals,
tied to the Rust types in `asm_offsets.rs`.

Each `Vault` carries two pointer fields (`next`, `prev`; see **Vault**) —
they thread whichever list the vault is currently on (active,
tombstone, or free). `MarketHeader`
separately stores three list heads (`head`, `tombstone_head`,
`free_head`). These are stored as offsets into the sector region
(durable across transactions); each instruction resolves them to
current-tx pointers against the account's input-buffer base.

Example state after opening Vaults 0–4, calling `CloseVault` on
Vault 2 (which still has outstanding shares), and fully draining
Vault 1 (`total_shares` reached 0):

```txt
  MarketHeader
  +------------------+
  | head           --+---> Vault 4 <-> Vault 3 <-> Vault 0 -> null
  | tombstone_head -+---> Vault 2 -> null
  | free_head      --+---> Vault 1 -> null
  +------------------+
```

New vaults are prepended at `head` (so the most recent open sits at
the front). `tombstone_head` points at vaults that have been
`CloseVault`'d but still hold outstanding shares — depositors can
continue to `Withdraw`, but the matching engine does not iterate
this list. `free_head` points at fully reclaimed sectors; the free
list is singly linked via `next` and ignores `prev`. All three
lists are mutated only on vault open / close / reclaim — the hot
path (`SetReferencePrice`) never touches list pointers.

`Set<Vault>` operations map onto this layout as follows:

- **Iterate active vaults** (taker hot path) → walk the DLL from
  `head`. Tombstones are not visited.
- **Insert (`CreateVault`)** → pop the free list if non-empty, else
  `realloc` by `size_of::<Vault>()`; stamp a fresh `seq` from
  `next_vault_seq`; prepend at `head`.
- **Tombstone (`CloseVault`)** → unlink from active DLL, prepend
  at `tombstone_head`. The vault keeps its data; only the list
  membership changes. A vault closed with `total_shares == 0` (never
  seeded) skips the tombstone and is reclaimed at once: no withdraw
  could ever drain it, and deposits refuse a tombstone.
- **Reclaim (`Withdraw` that drives `total_shares` to 0 on any
  non-free vault)** → unlink from whichever DLL the vault is on
  (active for a drained frozen vault, tombstone for a closed
  vault), zero `vault.leader` so the emptiness marker holds, push onto
  free list. Every other field — `quote_authority` and `seq` included —
  is left stale; nothing reads it, since every handler gates on
  occupancy first, and `CreateVault` re-zeroes the whole sector on
  reuse.

Market creation only pays rent for the header.
