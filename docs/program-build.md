<!-- cspell:word driftsort -->

<!-- cspell:word objdump -->

<!-- cspell:word rodata -->

<!-- cspell:word sbpfv -->

# Program build: toolchain facts

How the program is built, and which pins move together, is stated once in
[interface.md § SDK](interface.md#6-sdk) ("How the program is built"). This
page records the measured toolchain facts behind that statement and the probe
recipe that produced them, so nobody has to re-measure them.

## The toolchain

- **anchor-cli 1.2.2** (crates.io, an exact pin: `make check-anchor`)
  defaults to **platform-tools v1.57** and **arch v3**, overridable with
  `--arch` (or the `ANCHOR_BUILD_SBF_ARCH` environment variable) and
  `--tools-version`. It passes both to the builder on every build, so the
  builder's own default (v1.58 for 4.6.0) never applies and nothing
  overrides the CLI's choice. It builds the program on the `anchor-next`
  crates under their current names (`anchor-lang` / `anchor-spl` 2.0.0-rc.2,
  formerly `anchor-lang-v2` / `anchor-spl-v2`). The 2.0 CLI (2.0.0-rc.4 as
  of 2026-11-29) is a release candidate and is not used.
- **cargo-build-sbf 4.6 or later** (`make check-sbf`), installed from
  crates.io as Anza directs, not the copy in the Agave bundle. CI pins it
  exactly (`SBF_VERSION` in the Tests workflow). Install it locally with
  `cargo install cargo-build-sbf --version 4.6.0 --locked --force`. The
  install refuses to build while the bundle's copy (cargo-build-sbf 4.5.0 in
  Agave 4.4.2) sits earlier on `PATH`, since that copy would shadow it: put
  `~/.cargo/bin` before the Solana `active_release/bin`, or move the bundled
  binary out of that directory (every `agave-install` restores it, after
  which `make check-sbf` fails until it is moved again). Its
  `--install-only` resolves the platform-tools release through the
  unauthenticated GitHub REST API, so a rate-limited host fails it with
  `Failed to parse Github response`; an ordinary build installs through a
  plain release download instead, which is how CI pre-installs (a probe crate
  under the install-toolchain action).
- **Agave 4.4 or later** for `solana-cli` and `solana-test-validator`
  (`make check-solana`; CI runs v4.4.2).
- **The program builds for v3**, the CLI's default; no make target passes
  `--arch`. Loading that ELF needs the Agave 4.x runtime: Agave 3.1's sBPF v3
  (SIMD-0178, -0179, -0189) predates the SIMD-0377 encoding that
  platform-tools v1.57 emits. litesvm 0.11, on Agave 3.1 with every feature
  enabled, rejected the v3 ELF with
  `Failed to parse ELF file: invalid file header`. The tests' litesvm 0.18
  (solana-sbpf 0.23) loads v3 unchanged; it is not bumped with the CLI.
- **The gate v3 satisfies** is SIMD-0500: a validator refuses to deploy,
  upgrade or finalize any ELF older than sBPF v3. It has been active on
  testnet since 2026-11-23 and is listed for mainnet with Agave 4.3 or 4.4. A
  test validator turns it on at genesis, so the localnet deploy runs with it
  active ([`infra/localnet/README.md`](../infra/localnet/README.md)).
- **Before the stable CLI pin**, CI built the CLI from anchor-next at rev
  `2a191379` (June 3). Both anchor-next and the 2.0 branch at rc.2 hard-code
  `--tools-version v1.52` and never pass `--arch`, so they can only build v0.
  The Anchor maintainer confirmed on 2026-10-13 that the stable v1 CLI
  releases are the ones to use, v2 programs included. The program crate is
  unaffected: it stays on the anchor-next crates, which the lockfile pins
  at `253ad753` (wincode 0.6, solana-address 2.7).

### The toolchain floor

A program ELF is acceptable for an upgrade only when all of these hold:

- built by anchor-cli 1.2.2 exactly, at the platform-tools release that CLI
  selects (v1.57), arch v3;
- driven through cargo-build-sbf 4.6 or later from crates.io, with no extra
  linker flags;
- its header flags read `0x3` and it carries no relocations
  ([Reading an ELF](#reading-an-elf));
- every `solana-define-syscall` in the lockfile is 3.0.0 or later;
- its build log carries no stack-overflow line
  ([Stack frames](#stack-frames));
- it is deployed locally on a validator at Agave 4.4 or later.

## Reading an ELF

- **Version:** `llvm-readelf -h target/deploy/dropset.so` and read the `Flags`
  line (the 4-byte `e_flags` at offset `0x30`): `0x0` is v0, `0x3` is v3.
- **Relocations:** `llvm-readelf -r`. A v3 ELF must report none.
- **Encodings:** `llvm-objdump -d`. Opcode `0x85` is `call`. Source field 0
  (`85 00 …`) with a murmur3 hash immediate is a static syscall. Source field
  1 (`85 10 …`) is an internal call with a pc-relative immediate.

## Stack frames

Every function gets a fixed 4 KiB frame. An oversized one is **not** a rustc
diagnostic: the toolchain prints one line per offending function and the
build still exits 0. At cargo-build-sbf 4.6.0 and platform-tools v1.57 the
line reads (captured from a scratch build with an 8 KiB local array):

```text
Error: Function <symbol> overflows the maximum allowed frame space by
accessing an offset 4160 bytes greater than the maximum of 4096. ...
```

(one line in the log, wrapped here). Every program build target runs through
`programs/dropset/release/sbf_build.py`, which streams the build log and fails
the target when it carries that line. It also runs the build without
`__CARGO_DEFAULT_LIB_METADATA`, since its value changes the program's bytes on
the platform tools' cargo: the cargo pool no longer exports it, but a tab opened
before that still carries it, as does one that sets it by hand
(`docs/conventions/fleet-and-cargo-pool.md` → "The cargo pool"). The check
reruns on every build, an unchanged no-op rebuild included, so a failed target
stays failed. Its unit test pins the captured text against the scan's pattern,
but it cannot see the toolchain reword the line: re-capture it from a scratch
build on every toolchain bump. The TUI's in-app deploy runs `anchor build`
directly; `make tui-prebuild` builds through the wrapper first, so that build is
normally a no-op, but an in-app rebuild after a source edit is not scanned
(localnet only). That build drops the same variable too (`tui/src/deploy.rs`),
so a deploy never builds with it set, and from a tab that still carries it the
build still reuses the prebuild.

**Largest frames, measured 2026-11-30** on the default build: the stable sort
`swap` runs over its heap entries (`driftsort_main`) addresses 2,048 bytes of
its frame, `Swap::swap` 1,360, and the `swap`, `deposit` and
`force_withdraw_depositor` handlers 720 to 768 each. The figure is the
highest frame address the code takes, directly or as a pointer derived from
`r10`, read from `llvm-objdump -d` of the unstripped ELF. A buffer at the top
of a frame can extend past it, which is what the build's own check covers.

Two sBPF v3 facts to hold in review:

- **Read-only data sits at VM address 0.** A null pointer dereference that
  reads can succeed silently, returning the first bytes of `.rodata`, rather
  than faulting. A null check cannot be left to the runtime.
- **Stack frames are contiguous, with no guard gap.** An overflow of one
  frame writes into the next one rather than faulting, which is why the
  build-log line above must fail the build.

## The mainnet artifact

`make program-mainnet` builds `target/deploy/dropset_mainnet.so`, then runs
`programs/dropset/release/record_artifact.py` on it, which:

- **fails the target** unless the ELF's `e_flags` is `0x3`. It reads the
  field from the header bytes (the `Flags` line above), so no platform-tools
  binary needs to be on `PATH`.
- **writes `dropset_mainnet.so.sha256`** beside the artifact in `sha256sum`
  format, so `shasum -a 256 -c` run from `target/deploy/` re-checks it.
- **writes `dropset_mainnet.so.provenance.json`**, holding the hash,
  `e_flags`, byte size and the commit the build ran at. Its `dirty` flag is
  set (with a warning) when the checkout had uncommitted changes or
  untracked, non-ignored files, since such a hash does not reproduce from
  the commit alone. A failed check deletes the previous run's two files, so
  a stale hash never sits beside a newer artifact.

The target records the hash of what it built and never carries an expected
one, so a program upgrade changes nothing in it. The deploy ceremony copies
the recorded hash into its release record and compares the on-chain bytes
against it. The hash reproduces from the commit only under the same
platform-tools release, which is pinned transitively by anchor-cli 1.2.2
(see "The toolchain" above), not by a container image.

## The entrypoint's syscall spelling

The hand-written assembly entrypoint calls `sol_memcpy_` by its static id
(`SYS_MEMCPY_`), and how that call is spelled decides what it encodes as:

- **`call sol_memcpy_`** (by symbol) encodes an internal call (source field 1)
  plus a relocation. A v0 loader resolves the relocation to the syscall.
  Under v3 it is left unresolved, at immediate `-1`.
- **`call` on a constant** equal to the name's murmur3 hash (`0x717cc4a3` for
  `sol_memcpy_`) encodes the static form, `85 00 00 00 a3 c4 7c 71`. This is
  what v3 dispatches, and what every Rust-side syscall in the same ELF lowers
  to. It is **not** version-agnostic: a v0 load on Agave 3.1 rejects it with
  `Relative jump out of bounds` at that instruction, so it is correct only
  in the v3 build.
- The constant must be a plain `.equ`: `build.rs` deliberately fails closed
  on `.equiv` and `.set`.

### Probe recipe

To settle a spelling without building the program:

1. Write a five-line `.s` that makes the call both ways.
1. Assemble it with the platform-tools clang:
   `clang -target sbpfv3-solana-solana -c probe.s`.
1. Inspect the result with `llvm-objdump -d -r` and `llvm-readelf -r`.

`clang -S -O2` on a C call through a constant function pointer prints
LLVM's own spelling: `call 1904002211` for `sol_memcpy_`. When a probe runs
`anchor build` in a worktree whose program keypair differs from the canonical
one, pass `--ignore-keys`, or the build syncs and rewrites `declare_id!`.

## Local hazard: one sbpf toolchain at a time

cargo-build-sbf 4.6 links one `*-sbpf-solana-*` rustup toolchain at a time,
replacing whichever is linked. A concurrent build that needs a different
platform-tools release (for example, a direct `cargo build-sbf` at the
builder's own v1.58 default) unlinks yours mid-build. The failure reads
`override toolchain '…-sbpf-solana-v1.57' is not installed`, followed by
proc-macro panics in `borsh`. Retrying fixes it. CI jobs are isolated and
never see it.
