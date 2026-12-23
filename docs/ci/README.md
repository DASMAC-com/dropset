# CI build hygiene

How the Rust toolchain is pinned, how it gets bumped, and what the build
caches are expected to do. The companion to `rust-toolchain.toml` and the
three Rust-touching workflows (`lint.yml`, `sdk.yml`, `test.yml`).

The document is one file per subject, in this order:

- [`toolchain-and-caches.md`](toolchain-and-caches.md): §1, the toolchain
  pin, §2, the bump cadence, §3, the caches, and §4, re-measuring the merge
  queue.
- [`local-versus-ci.md`](local-versus-ci.md): §5, local lint, §6, local tests,
  and §7, racing local runs against CI, the merge gate included.
- [`remote-runs-and-gates.md`](remote-runs-and-gates.md): §8, local-first
  remote runs, and §9, the step-level change gates.
- [`node-and-releases.md`](node-and-releases.md): §10, the node version check,
  §11, the node image, §12, node staging, §13, the program release jobs, and
  §14, action pins.
