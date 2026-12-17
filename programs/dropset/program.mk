# The on-chain program's build recipes, pulled into the root Makefile with
# `include` (never `-include`, so a missing file fails the run); every target
# here runs from the repo root as `make <target>`. A file of its own so the
# CI program cache key (.github/scripts/program_cache_key.py) can hash these
# recipes without the root Makefile, whose other edits cannot change the
# binary. Named `.mk`, not Makefile, so no make run in this directory picks
# it up. `CARGO_TARGET` stays in the root Makefile, which other targets share.

# Materialize the program keypair into the (git-ignored) build dir from
# its canonical home, keys/AAAA.json, so anchor's build-time program-ID
# check — and the litesvm tests in programs/dropset/tests/common/mod.rs
# that read the file — see keypair == declare_id!. keys/AAAA.json is the
# single committed source; target/deploy/ is a pure build artifact.
#
# Anchor looks for the keypair in the target dir's deploy/, a path no flag
# overrides. The cargo pool shares only the build dir
# (docs/conventions/fleet-and-cargo-pool.md → "the Anchor build and the
# TUI's bots"), so both paths are normally one; a set CARGO_TARGET_DIR (a
# hand pin, or a session launched before the build-dir split, whose lane it
# names) gets the key too.
.PHONY: program-keypair
program-keypair:
	mkdir -p target/deploy $(CARGO_TARGET)/deploy
	cp keys/AAAA.json target/deploy/dropset-keypair.json
	cp keys/AAAA.json $(CARGO_TARGET)/deploy/dropset-keypair.json

# Every `anchor build` writes its OUTPUTS into this worktree's target/,
# whatever the target dir: the `.so` (cargo build-sbf reads SBF_OUT_PATH),
# the IDL and its TS types. The litesvm tests and the TUI read them from
# here, so a target dir set elsewhere must not take them. The `.so`
# path is an env var, not a trailing `-- --sbf-out-dir`, because anchor
# forwards trailing args to the IDL build's `cargo test` too, which rejects
# it. Absolute, because anchor runs the build from the program's directory.
export SBF_OUT_PATH := $(CURDIR)/target/deploy

ANCHOR_OUT := --idl $(CURDIR)/target/idl --idl-ts $(CURDIR)/target/types

# Every program build runs through this wrapper. Under sBPF v3 an oversized
# stack frame is an `Error: Function … overflows …` line in the build log,
# not a rustc diagnostic, and the build exits 0; the wrapper fails it on
# that line (docs/program-build.md § Stack frames).
SBF_BUILD := python3 $(CURDIR)/programs/dropset/release/sbf_build.py --

# Build the default (asm) program .so. First deletes the parity oracle
# `dropset_ref.so` (see `program-parity`): it was built from whatever
# tree was checked out then, and a rebase since turns it into a false
# asm_parity regression. Absent, the parity tests skip instead;
# `make test-parity` rebuilds the pair. Builds the test-only calling
# program first (`program-cpi-caller`), which the litesvm suite also loads.
.PHONY: program
program: check-toolchain program-keypair program-cpi-caller
	rm -f target/deploy/dropset_ref.so
	anchor keys sync && $(SBF_BUILD) anchor build $(ANCHOR_OUT)

# Build the test-only calling program `cpi_caller.so` (programs/cpi-caller),
# which `tests/swap_exact_in_cpi.rs` loads to take on dropset by CPI. A plain
# `cargo build-sbf`, not an Anchor workspace member: it has no IDL and no
# keypair, so nothing can deploy it. Its `.so` lands beside `dropset.so` via
# SBF_OUT_PATH.
.PHONY: program-cpi-caller
program-cpi-caller: check-toolchain
	$(SBF_BUILD) cargo build-sbf --manifest-path programs/cpi-caller/Cargo.toml

# Build the program .so WITHOUT either default feature (`admin-teardown` off,
# Rust entrypoint rather than `asm-entrypoint`): the feature-off dispatcher
# coverage for `test-no-teardown`, not the deploy shape, which is the asm
# build. `anchor build`'s trailing args are forwarded to `cargo build-sbf`,
# so this rebuilds `dropset.so` feature-off. Split out from
# `test-no-teardown` so CI can cache this .so and skip the rebuild on a cache
# hit (see .github/workflows/test.yml).
.PHONY: program-no-teardown
program-no-teardown: check-toolchain program-keypair
	$(SBF_BUILD) anchor build $(ANCHOR_OUT) -- --no-default-features

# Build BOTH artifacts the Rust↔ASM parity tests need: the reference
# (feature-off) build stashed as `dropset_ref.so`, then the default asm
# build left in `dropset.so`. The reference build runs first because
# `anchor build` always writes `dropset.so`; the trailing default build
# restores the asm artifact every other test deploys.
.PHONY: program-parity
program-parity: check-toolchain program-keypair
	$(SBF_BUILD) anchor build $(ANCHOR_OUT) -- --no-default-features \
		--features admin-teardown
	cp target/deploy/dropset.so target/deploy/dropset_ref.so
	$(SBF_BUILD) anchor build $(ANCHOR_OUT)

# Build the mainnet program: the `mainnet` feature selects the mainnet
# declare_id! (keys/dropset-mainnet.pubkey), everything else as `program`,
# so `admin-teardown` stays on (an early-mainnet build, per its Cargo.toml
# comment; the final immutable deploy drops it).
# The artifact is MOVED to dropset_mainnet.so so no localnet test or deploy
# can pick it up as dropset.so; run `make program` again for localnet. No
# secret is read here: the mainnet keypair lives only in 1Password and is
# used by the publish step, never by the build (anchor's id check still
# compares the first, localnet declare_id! against keys/AAAA.json).
# The last step fails unless the ELF's e_flags is 0x3 (sBPF v3), then
# records its sha256 beside it (dropset_mainnet.so.sha256, sha256sum
# format) with a provenance record naming the commit it was built at
# (dropset_mainnet.so.provenance.json) — the hash the deploy ceremony
# compares the on-chain bytes against. Nothing here holds an expected
# hash, so an upgrade changes nothing in this target.
.PHONY: program-mainnet
program-mainnet: check-toolchain program-keypair
	$(SBF_BUILD) anchor build --no-idl -- --features mainnet
	mv target/deploy/dropset.so target/deploy/dropset_mainnet.so
	python3 programs/dropset/release/record_artifact.py \
		target/deploy/dropset_mainnet.so
