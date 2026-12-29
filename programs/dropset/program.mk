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
# SBF_OUT_PATH. It names anchor's platform-tools release, since the builder's
# own default is another one and would swap the machine-wide toolchain link
# (docs/program-build.md § Local hazard).
.PHONY: program-cpi-caller
program-cpi-caller: check-toolchain
	$(SBF_BUILD) cargo build-sbf --tools-version $(PLATFORM_TOOLS_VERSION) \
		--manifest-path programs/cpi-caller/Cargo.toml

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

# The mainnet publication build, the one program build that runs in a
# container: `make program-mainnet` reads MAINNET_RELEASE (the release file:
# version, commit, image, sha256), pulls the image by its digest, exports the
# commit (on main's history) with `git archive`, builds it in that image as
# Linux x86-64 with none of this shell's environment, and copies
# dropset_mainnet.so, its .sha256 and its .provenance.json to target/deploy/.
# It fails when the built sha256 is not the file's. The working tree is never
# built. It never falls back to a native build. The build itself is
# programs/dropset/release/Makefile (the `mainnet` feature selects
# keys/dropset-mainnet.pubkey's declare_id!; `admin-teardown` stays on, per its
# Cargo.toml comment); the drivers are release_build.py and container_build.py
# beside it. No secret is read: the mainnet keypair lives only in 1Password and
# is used by the publish step (docs/program-build.md § The release file).
MAINNET_RELEASE ?= programs/dropset/release/release.toml

.PHONY: program-mainnet
program-mainnet:
	python3 programs/dropset/release/release_build.py \
		--release '$(MAINNET_RELEASE)' build

# Build the publication image from programs/dropset/release/Dockerfile, tagged
# PROGRAM_IMAGE_TAG, to try a Dockerfile change locally; a release names only
# the image CI pushed (the Program image workflow). Its context is the repo
# root, cut to rust-toolchain.toml by the Dockerfile's own .dockerignore.
PROGRAM_IMAGE_TAG ?= dropset-program-build:local

.PHONY: program-image
program-image:
	docker build --platform linux/amd64 -t '$(PROGRAM_IMAGE_TAG)' \
		-f programs/dropset/release/Dockerfile .

# Pack the artifact `program-mainnet` left in ARTIFACT_DIR and its two records
# into a tiny image (artifact.Dockerfile), tagged with the release file's
# version under ARTIFACT_REPO; it pushes only with PUSH=1, so a bare run is the
# dry run. The Program image workflow's manual artifact job runs it.
ARTIFACT_REPO ?= dasmac/dropset-program
ARTIFACT_DIR ?= target/deploy
PUSH ?=

.PHONY: program-artifact-image
program-artifact-image:
	tag='$(ARTIFACT_REPO)':"$$(python3 programs/dropset/release/release_build.py \
		--release '$(MAINNET_RELEASE)' field version)" \
	&& docker build --platform linux/amd64 -t "$$tag" \
		-f programs/dropset/release/artifact.Dockerfile '$(ARTIFACT_DIR)' \
	&& docker image inspect --format '{{.Id}}' "$$tag" \
	&& if [ '$(PUSH)' = 1 ]; then docker push "$$tag"; \
		else echo "dry run: $$tag built, not pushed (PUSH=1 pushes)"; fi
