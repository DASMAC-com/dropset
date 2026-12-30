<!-- cspell:word driftsort -->

<!-- cspell:word objdump -->

<!-- cspell:word rodata -->

<!-- cspell:word sbpfv -->

# Program build: toolchain facts

How the program is built, and which pins move together, is stated once in
[interface/sdk.md § SDK](interface/sdk.md#6-sdk) ("How the program is built").
This page records the measured toolchain facts behind that statement and the
probe recipe that produced them, so nobody has to re-measure them.

## The toolchain

- **anchor-cli 1.2.2** (crates.io, an exact pin: `make check-anchor`)
  defaults to **platform-tools v1.57** and **arch v3**, overridable with
  `--arch` (or the `ANCHOR_BUILD_SBF_ARCH` environment variable) and
  `--tools-version`. It passes both to the builder on every `anchor build`, so
  the builder's own default (v1.58 for 4.6.0) never applies there. The one make
  recipe that runs `cargo build-sbf` directly, the test-only calling program's,
  names the same release
  ([Local hazard](#local-hazard-one-sbpf-toolchain-at-a-time)). The CLI builds
  the program on Anchor 2.0.0-rc.4:
  `anchor-lang` / `anchor-spl` pinned exactly (`=2.0.0-rc.4`) from
  crates.io, and the three crates upstream does not publish
  (`anchor-v2-testing`, `anchor-asm-v2`, `anchor-asm-v2-runtime`) from git
  at the rc.4 tag's commit `2cdb58ba`, never a branch. The 2.0 CLI of the
  same release candidate is not used.
- **cargo-build-sbf 4.6 or later** (`make check-sbf`), installed from
  crates.io as Anza directs, not the copy in the Agave bundle. CI pins it
  exactly (`SBF_VERSION` in the Tests workflow). Install it locally with
  `cargo install cargo-build-sbf --version 4.6.0 --locked --force`. The
  install refuses to build while a bundle's copy (cargo-build-sbf 4.5.0 in
  Agave 4.4.2; the 4.5.0 bundle ships none) sits earlier on `PATH`, since
  that copy would shadow it: put `~/.cargo/bin` before the Solana
  `active_release/bin`, or move the bundled binary out of that directory
  (every 4.4.2 `agave-install` restores it, after which `make check-sbf`
  fails until it is moved again). Its
  `--install-only` resolves the platform-tools release through the
  unauthenticated GitHub REST API, so a rate-limited host fails it with
  `Failed to parse Github response`; an ordinary build installs through a
  plain release download instead, which is how CI pre-installs (a probe crate
  under the install-toolchain action).
- **Agave 4.4 or later** for `solana-cli` and `solana-test-validator`
  (`make check-solana`; CI runs v4.5.0). Anza publishes v4.5.0 for Linux
  x86_64 only, so Apple-silicon macOS stays on 4.4.2, the latest stable
  prebuilt there, until a stable macOS 4.5 build is published. Until then
  the admin tool's validator tests, its rent test among them, run at 4.5
  only in CI, on Linux (`.github/workflows/admin-localnet.yml`); a local
  macOS run of the same make targets is a run at 4.4.2.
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
  releases are the ones to use, v2 programs included, and 1.2.2 builds the
  program, its IDL and its frame scan clean against the rc.4 crates.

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
the target when it carries that line. The check reruns on every build, an
unchanged no-op rebuild included, so a failed target stays failed. Its unit test
pins the captured text against the scan's pattern, but it cannot see the
toolchain reword the line: re-capture it from a scratch build on every toolchain
bump. The TUI's in-app deploy runs `anchor build` directly; `make tui-prebuild`
builds through the wrapper first, so that build is normally a no-op, but an
in-app rebuild after a source edit is not scanned (localnet only).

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

The publication build is the one program build that runs in a container;
every other one (tests, localnet, the demo) stays native. The host needs git,
Docker and a `python3` of 3.12 or newer for the driver, however installed (the
`/usr/bin/python3` of macOS's command-line tools is older, 3.9), and no
Solana toolchain:

```sh
make program-mainnet   # build the release the release file names
```

**The image** (`programs/dropset/release/Dockerfile`) holds tools and never
source: a base pinned by digest, the Rust toolchain `rust-toolchain.toml`
pins, anchor-cli 1.2.2 and cargo-build-sbf 4.6.0 installed `--locked`, and
platform-tools v1.57 downloaded once and checked against a sha256 written in
the Dockerfile (cargo-build-sbf's own installer checks none). It is always
built and run as Linux x86-64, so an Apple silicon machine runs it under
emulation. Installing cargo-build-sbf 4.6.0 inside it avoids the host
hazard in [The toolchain](#the-toolchain): on a host the install refuses
while the Agave bundle's own copy is earlier on `PATH`. CI builds and pushes
it (below); `make program-image` builds it locally as
`dropset-program-build:local` (`PROGRAM_IMAGE_TAG`) to try a Dockerfile
change, which a release cannot name.

**`make program-mainnet`** (`programs/dropset/release/release_build.py`, then
`container_build.py`):

1. reads [the release file](#the-release-file), refusing one of any other
   shape, and pulls its image by digest, so no other image can build a
   release;
1. refuses a commit not in the local repository or not on `origin/main`'s
   history, and refuses, never building natively, when Docker or the image is
   missing;
1. exports the commit with `git archive` into a fresh directory at one fixed
   path (`dropset-mainnet-export` under the system temp directory). When that
   path is occupied it refuses and names it, deleting nothing it did not
   create. The working tree is never read, so a dirty tree neither enters the
   build nor blocks it, and the host's line-ending settings are pinned off for
   the export;
1. runs the image by its id with the export mounted at `/build`. No
   environment variable is passed in, and the build runs under `env -i` with
   a fixed `PATH` and homes, so a shell variable (the cargo pool's
   `RUSTC_WORKSPACE_WRAPPER`, which changes the bytes when set, among them)
   cannot reach it. No repo credential enters the container;
1. copies the artifact and its two records to `target/deploy/`, refusing any
   that is a symlink, then stops the container if it is still running and
   deletes the export, warning when it cannot;
1. fails when the artifact's sha256 is not the release file's, leaving the
   artifact and its records in place for the comparison.

Inside, `programs/dropset/release/Makefile` runs the recipe. It fetches with
the lockfile enforced (`cargo fetch --locked`), then builds offline through
`sbf_build.py` into a target directory that starts empty:

```sh
anchor build --no-idl -- --features mainnet
```

The `mainnet` feature selects the mainnet `declare_id!`
(`keys/dropset-mainnet.pubkey`); `admin-teardown` stays on. Every target is
phony, so every run is a full build. Then
`programs/dropset/release/record_artifact.py`:

- **fails the target** unless the ELF's `e_flags` is `0x3`. It reads the
  field from the header bytes (the `Flags` line above), so no platform-tools
  binary needs to be on `PATH`.
- **writes `dropset_mainnet.so.sha256`** beside the artifact in `sha256sum`
  format, so `shasum -a 256 -c` run from `target/deploy/` re-checks it.
- **writes `dropset_mainnet.so.provenance.json`**, holding the hash,
  `e_flags`, byte size, the exported commit, the image's local id (Docker's
  `{{.Id}}`, which names the image only on the machine that built it), the
  anchor-cli, cargo-build-sbf, platform-tools, host rustc and SBF rustc
  versions as the image reports them, and the sha256 of `Cargo.lock`. A
  failed check deletes the previous run's two files, so a stale hash never
  sits beside a newer artifact.

rustup's auto-install is off inside the build, so a commit whose
`rust-toolchain.toml` names a channel the image lacks refuses rather than
downloading one mid-build: build a new image for it.

The expected hash lives only in the release file, so a program upgrade
changes nothing in the target. The deploy ceremony compares the on-chain
bytes against that hash, which reproduces from the commit under the same image.

## The release file

`programs/dropset/release/release.toml` names what is built, with what, and
what must come out. If it is absent, `make program-mainnet` refuses, naming
the missing file. It holds exactly four keys:

```toml
version = "<major>.<minor>.<patch>"     # the artifact image's tag
commit = "<40-hex commit on main>"      # never the commit this file is in
image = "dasmac/dropset-program-build@sha256:<digest>"
sha256 = "<the hash that build must produce>"
```

`image` is `dasmac/dropset-program-build` pinned by digest with no tag (any
other repository is refused), the digest the `Program build image` job
printed when it pushed
([The release jobs](#the-release-jobs)). The image is rebuilt and pushed
when its Dockerfile or the toolchain pin changes on main; a release moves to
a new image only by a bump.

**A release bump** is a PR that changes only this file. It points `commit` at
a commit already on main and records the sha256 its author got from
`make program-mainnet` locally (an Apple silicon machine builds under
emulation). The PR's `Tests (no teardown)` job rebuilds the same commit in
the same image natively on Linux and fails when its sha256 is not the
file's, so a bump merges only when two machines agree. If they disagree,
stop and compare the two artifacts' ELF sections (the run keeps CI's
artifact and its records). Never adjust the build to make them agree: a build
that is not deterministic run to run is a finding for the operator.

**The artifact image** packs a bump's artifact and its two records into the
tiny public image `dasmac/dropset-program:<version>`
(`programs/dropset/release/artifact.Dockerfile`, `FROM scratch`), built by
`make program-artifact-image` after `make program-mainnet` has checked the
hash. It pushes only with `PUSH=1`; a bare run is the dry run. The upgrade
ceremony decides when it runs for real.

### The release jobs

Neither `program-image.yml` job is a required check. The rebuild is steps
inside the required `Tests (no teardown)`, adding no context, so a bump whose
hash disagrees cannot merge. Only a PR touching the build image's inputs or
the release file runs any of them; an ordinary program PR runs none.

- **`Program build image`** (`program-image.yml`) builds the Dockerfile as
  Linux x86-64. On a push to main that changes the Dockerfile, its
  `.dockerignore`, `rust-toolchain.toml` or the workflow, and on a manual run
  from main, it pushes the image public as `dasmac/dropset-program-build` and
  prints the pushed digest in its log and summary. A PR touching those paths,
  or a manual run from another branch, builds it without pushing or
  credentials, so a fork's run passes too. Only its login step reads the
  `DOCKERHUB_USERNAME` variable and the `DOCKERHUB_TOKEN` secret. The
  main-only push guards against a mistaken run, not a writer: the token is a
  repository secret.
- **The bump-time rebuild** is three steps at the end of
  `Tests (no teardown)`, never `Tests`, which sets the merge queue's path, so
  no ruleset was edited. They run only when the PR changes `release.toml`
  (`Detect changes`' `release` output: its own paths filter, which reads a
  failed filter as a change but is never true on `merge_group` or `push`),
  or on a manual run of the `Tests` workflow, and only when the file exists.
  They delete the suite's `target/` (the job once ran out of disk), fetch
  main whole (the build refuses a commit off main's history), run
  `make program-mainnet`, which pulls the image with no secret, and upload
  the artifact and its two records, a mismatch's included.
- **`Program artifact image`** (`program-image.yml`, by hand with `artifact`
  set) runs `make program-mainnet`, then `make program-artifact-image`,
  pushing only with `push` set and from main.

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
replacing whichever is linked. The link is machine-wide, so a concurrent build
in any worktree that needs a different platform-tools release unlinks yours
mid-build. The failure reads
`override toolchain '…-sbpf-solana-v1.57' is not installed`, followed by
proc-macro panics in `borsh`. Retrying fixes it. CI jobs are isolated and
never see it.

Every make target builds on the one release anchor-cli defaults to. The calling
program's direct `cargo build-sbf` passes it as `--tools-version`, from the
Makefile's `PLATFORM_TOOLS_VERSION`, which `make check-anchor` holds to the
CLI's default. What still swaps the link is a build on any other release: for
example, a `cargo build-sbf` typed by hand without that flag, which takes the
builder's own v1.58 default, or a `make program` in a checkout from before the
flag was added.
