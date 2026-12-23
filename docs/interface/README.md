# Dropset Interface Spec

The **consumer/client contract** for Dropset: the on-chain events an indexer
consumes, their wire representation, the order-book venue mapping, the
integrator surfaces, and the SDK. It is the home for everything an outside
consumer or client touches.

**Doc boundary.** Dependency flows one way: **`interface/` → `program/` → IDL**.
This document references *down* into the protocol spec (`program/`) and the
generated IDL; `program/` is self-contained and cites this document only for
decode strictness (§2). The canonical event schema is the program's Anchor
`#[event]` structs as surfaced in the IDL — the field lists in `events.md`
**mirror** that schema for human readers.

**Status.** The core flows — `create_vault` / `deposit` / `withdraw` / `swap` —
are implemented and emit the events in `events.md`; this spec is the consumer
contract for those events plus the not-yet-built integrator and SDK surfaces
(§4, §6). Items marked **(open: x)** depend on a decision tracked in **§7, Open
decisions affecting this contract**.

The document is one file per subject, in this order:

- [`events.md`](events.md): §1, the event contract, and §2, its wire
  representation and decode strictness.
- [`venues-and-integrators.md`](venues-and-integrators.md): §3, the
  order-book venue mapping and mint qualification, and §4, the integrators
  and consumers.
- [`sdk.md`](sdk.md): §6, the SDK, its two spines and CI discipline.
- [`open-decisions.md`](open-decisions.md): §7, the open decisions affecting
  this contract.
- [`admin-tool.md`](admin-tool.md): §8, the admin tool.
