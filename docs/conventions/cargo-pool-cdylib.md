# The cdylib crates in the cargo pool

Side file of the cargo pool section of the fleet doc: how the three
cdylib crates (`sdk/interface`, `sdk/math-core`, `programs/dropset`) are keyed
in a lane, and the known cost of the Solana platform tools' own cargo.

Cargo names a dylib-type crate's library output without a hash, so before 1.100
each lane held one `deps/` rlib per such crate for every checkout, whatever the
key. A sibling's build rewrote it, and a doctest pass failed `E0463` on a crate
built against the old one. From cargo 1.100 each unit sits in
`build/<package>/<hash>/`, whose hash takes the wrapper key, so the key
separates every workspace crate. `test_shell_cargo_pool.py` turns red if cargo's
layout stops giving each checkout its own directory.

**A known cost:** the Solana platform tools carry their own cargo (1.95 on
2026-12-09), set by the platform-tools version, never `rust-toolchain.toml`,
with the old naming. The program's SBF build is one shared file per lane, so it
rebuilds on each change of builder: time, never correctness, since no doctest
reads an SBF artifact and the `.so` is copied out under the lock. A
platform-tools bump carrying cargo 1.100 or newer gets the new layout by itself.

**The retry.** `verify_head.py` still retries an `E0463`-only doctest red once,
re-running `cargo test --doc` less every crate whose lib sets `doctest = false`
(from `cargo metadata`; unreadable metadata skips none), and its verdict line
records `race=lane:…,key:…,crate:…`. A key naming another checkout is a shared
key; one naming its own is a slot the key cannot reach: a cargo before 1.100, or
a layout change the pool test flags.
