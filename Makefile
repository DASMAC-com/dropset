# cspell:word SIGTTIN
# cspell:word nocapture

# Every target in this file is phony. Each `.PHONY:` declaration sits with its
# own rule rather than in one central sorted block: a single sorted list makes
# two branches that each add a target collide at the same line by
# construction — a merge conflict with no semantic content. Keep a new
# declaration adjacent to the rule it names.

.PHONY: all
all: lint test

# Nuke this worktree's heavy build artifacts to reclaim disk: the Rust
# target/ tree, every pnpm node_modules, and the Next.js .next build caches
# (all cheaply rebuilt). Leaves the committed generated trees (sdk/idl,
# sdk/ts, sdk/conformance) alone. Run by close_session.py just before it
# removes a worktree, so the disk frees even when the removal then fails.
# `rm -rf target`, not `cargo clean`: under the shared cargo pool, `cargo
# clean` would wipe the POOL (every worktree's build), not this one's outputs,
# and `cargo clean -p <crate>` removes that crate for every checkout on the
# lane. Never clean the pool from a worktree; see
# docs/conventions/fleet-and-cargo-pool.md → "Cleaning".
.PHONY: clean
clean:
	rm -rf target
	rm -rf node_modules frontend/node_modules decks/node_modules \
		sdk/ts/node_modules sdk/codama/node_modules
	rm -rf frontend/.next decks/.next sdk/ts/dist

# Local dev-server port allocation (the "reservation table"). There is no
# runtime enforcement — the OS fails-loud when a port is taken — so this
# comment is the single source of truth; pin each server to its slot and
# add a row when a new one lands.
#
# Every row below was re-checked against the compose file's published ports
# rather than inherited from the previous edit. Three had drifted: the
# explorer had moved off 3000 (so the collision warning it carried was
# describing a conflict that no longer exists), and both 3100 and 3200 read
# "(free)" while the explorer and Grafana were bound to them. Two services
# were missing outright. A table claiming a bound port is free is worse than
# no table at all, which is the argument for re-deriving it rather than
# patching the one row that prompted the look.
#   3000  frontend (make frontend, make frontend-localnet, make demo)
#   3100  explorer (make explorer) — serves 3000 in-container
#   3200  Grafana (make grafana, make collectors-up, make demo)
#   3300  decks (make decks)
#   5432  Postgres (make indexer-up, make collectors-up, make demo)
#   8080  indexer /v1 API (make indexer-up)
#   8899  solana-test-validator RPC (validator, not a web port)
#   8900  solana-test-validator WS (what frontend-localnet subscribes to)

# === Toolchain & prerequisite checks ===

# The exact anchor-cli the program is built and its IDL generated with —
# interface.md § SDK, CI discipline, which is the canonical statement of how
# the program is built. The Tests workflow's ANCHOR_VERSION mirrors it, and a
# drift fails check-anchor there. Bump that workflow's PLATFORM_TOOLS_VERSION
# with it, to the new CLI's default platform-tools release.
ANCHOR_CLI_VERSION := 1.2.2

# Required toolchain: anchor-cli at ANCHOR_CLI_VERSION, cargo-build-sbf 4.6
# or later (the crates.io build, not the Agave bundle's), and a solana-cli /
# solana-test-validator at Agave 4.4 or later — the later of the two lines
# SIMD-0500 is listed for on mainnet (4.3 or 4.4), above the 4.3 the TUI's
# Alpenglow localnet first needed.
# A minimum, not an exact match: the SDK's solana-client 3.1 talks to it over
# JSON-RPC, which is the contract, so the crates need not track the binary
# (see sdk/rs/Cargo.toml). One prerequisite per tool keeps each recipe body
# small enough to wrap under the Makefile linter's length cap.
.PHONY: check-toolchain
check-toolchain: check-anchor check-sbf check-solana

.PHONY: check-anchor
check-anchor:
	@anchor --version | grep -qxF "anchor-cli $(ANCHOR_CLI_VERSION)" \
		|| { echo "anchor-cli $(ANCHOR_CLI_VERSION) required"; exit 1; }

# Matches `cargo-build-sbf MAJOR.MINOR` at 4.6 or later. It resolves the
# builder from PATH as `cargo build-sbf` does whenever ~/.cargo/bin is on PATH,
# so an Agave-bundled copy shadowing the crates.io one fails here rather than
# building with the wrong builder.
SBF_MIN_VERSION_RE := ^cargo-build-sbf\
	(4\.([6-9]|[1-9][0-9])|[5-9]\.|[1-9][0-9]+\.)

.PHONY: check-sbf
check-sbf:
	@cargo-build-sbf --version | grep -qE "$(SBF_MIN_VERSION_RE)" \
		|| { echo "cargo-build-sbf 4.6 or later required (from crates.io)"; \
			echo "  (install line: docs/program-build.md § The toolchain)"; \
			exit 1; }

# Matches a ` MAJOR.MINOR` version prefix of 4.4 or later.
SOLANA_MIN_VERSION_RE := ( 4\.([4-9]|[1-9][0-9])| [5-9]\.| [1-9][0-9]+\.)

.PHONY: check-solana
check-solana:
	@solana --version | grep -qE "$(SOLANA_MIN_VERSION_RE)" \
		|| { echo "solana-cli 4.4 or later required"; exit 1; }
	@solana-test-validator --version | grep -qE "$(SOLANA_MIN_VERSION_RE)" \
		|| { echo "solana-test-validator 4.4 or later required"; exit 1; }

# Tooling for the non-on-chain subsystems, gated per-consumer (not folded
# into check-toolchain, which stays the on-chain build path) so a target only
# demands what it uses: the WASM binding build needs wasm-pack; the localnet
# Docker stack (explorer / indexer / bots) needs Docker with the compose v2
# plugin; the SDK and web dev servers need pnpm.
.PHONY: check-wasm
check-wasm:
	@command -v wasm-pack >/dev/null \
		|| { echo "wasm-pack not found (cargo install wasm-pack)"; \
			exit 1; }

.PHONY: check-docker
check-docker:
	@command -v docker >/dev/null \
		|| { echo "docker not found (install Docker)"; exit 1; }
	@docker compose version >/dev/null 2>&1 \
		|| { echo "docker compose v2 plugin required"; exit 1; }

.PHONY: check-pnpm
check-pnpm:
	@command -v pnpm >/dev/null \
		|| { echo "pnpm not found (run corepack enable)"; exit 1; }

# The frontend toolchain preflight `demo` runs in the FOREGROUND, before
# anything starts. `check-pnpm` alone is not enough there: it runs inside the
# backgrounded `frontend-localnet`, so its failure lands in $(FRONTEND_LOG)
# and localhost:3000 just refuses — and it never looked at versions, while
# frontend/package.json pins node (`engines`) and pnpm (`packageManager`).
#
# Each check prints what is wrong and the one-line fix, and installs nothing:
# switching node or installing pnpm is the operator's act, not the Makefile's.
# The fix names `corepack enable` because it is node-manager-neutral and
# serves exactly the `packageManager` pin. The pins are read with tolerant
# patterns (any non-digit prefix on the node range: `24.x`, `^24`, `>=24`),
# and a pin that cannot be read names its field rather than passing.
# `pnpm --version` runs inside frontend/, where it reports the pnpm that will
# actually run there.
FRONTEND_PKG = frontend/package.json
NODE_PIN = sed -n 's/.*"node": *"[^0-9"]*\([0-9][0-9]*\).*/\1/p' \
	$(FRONTEND_PKG)
PNPM_PIN = sed -n \
	's/.*"packageManager": *"pnpm@\([0-9][0-9.]*[0-9]\).*/\1/p' \
	$(FRONTEND_PKG)
NODE_CHECK = want="$$($(NODE_PIN))"; \
	if [ -z "$$want" ]; then \
	echo "cannot read a node major from engines.node in $(FRONTEND_PKG)"; \
	exit 1; fi; \
	if ! command -v node >/dev/null; then \
	echo "node not found: $(FRONTEND_PKG) pins node $$want (engines.node)"; \
	echo "fix: install node $$want, then run corepack enable"; exit 1; fi; \
	have="$$(node -p 'process.versions.node.split(".")[0]')"; \
	if [ "$$have" != "$$want" ]; then \
	echo "node $$have is active; $(FRONTEND_PKG) pins node $$want"; \
	echo "fix: switch to node $$want, then run corepack enable"; exit 1; fi
PNPM_CHECK = want="$$($(PNPM_PIN))"; node="$$($(NODE_PIN))"; \
	if [ -z "$$want" ]; then \
	echo "cannot read a pnpm pin from packageManager in $(FRONTEND_PKG)"; \
	exit 1; fi; \
	if ! command -v pnpm >/dev/null; then \
	echo "pnpm not found: $(FRONTEND_PKG) pins pnpm $$want (packageManager)"; \
	echo "fix: run corepack enable under node $$node"; exit 1; fi; \
	have="$$(cd frontend && pnpm --version)"; \
	if [ "$$have" != "$$want" ]; then \
	echo "pnpm $$have is active; $(FRONTEND_PKG) pins pnpm $$want"; \
	echo "fix: run corepack enable under node $$node"; exit 1; fi
.PHONY: check-frontend
check-frontend:
	@$(NODE_CHECK)
	@$(PNPM_CHECK)

# `test-parity` and `test-postgres` run under nextest to match their CI jobs
# exactly (see those targets). Every other test target uses plain `cargo
# test`, so these are the two places the runner is a hard prerequisite —
# name it rather than letting it surface as `no such command: nextest`.
.PHONY: check-nextest
check-nextest:
	@command -v cargo-nextest >/dev/null \
		|| { echo "cargo-nextest not found (cargo install cargo-nextest)"; \
			exit 1; }

# === On-chain program: build & keypair ===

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
CARGO_TARGET := $(abspath $(or $(CARGO_TARGET_DIR),$(CURDIR)/target))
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

# Keys each localnet image's BuildKit target cache to this checkout. The
# compose file passes it as the CHECKOUT build arg; the Dockerfiles say why a
# target shared across worktrees is unsafe. `:=`, not `?=`, so a value
# inherited from the shell can never point this checkout at a sibling's.
export DS_CHECKOUT := $(CURDIR)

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

.PHONY: debugger
debugger: program
	anchor debugger

# === Program tests ===

.PHONY: test
test: program
	cargo test

# The iteration form of `make test`: `cargo test` over the crates this branch's
# files touch plus every workspace crate depending on them, with the workspace's
# features (`.claude/tools/cargo_scope.py test`). It builds the program only
# when the program crate is in that set, and runs nothing for a branch neither
# a Rust build nor a Rust test's fixture read can reach. `make test` above and
# CI stay the full suite and the source of truth (`docs/ci.md` -> "Local tests
# versus CI").
.PHONY: test-abridged
test-abridged:
	python3 .claude/tools/cargo_scope.py test --changed

# Feature-off coverage: build the program WITHOUT `admin-teardown` and
# assert every teardown instruction returns `TeardownDisabled` — only the
# feature-off-gated test target is run.
#
# It then rebuilds the default-feature program, pass or fail, keeping the
# test run's exit status. Left behind, the feature-off `dropset.so` fails the
# admin-teardown tests of any later bare `cargo test` with `Custom(6043)`,
# which reads exactly like a regression. CI runs the cargo command directly,
# so the rebuild costs local runs only. The line holds `$(MAKE)`, so even
# `make -n test-no-teardown` really runs it.
.PHONY: test-no-teardown
test-no-teardown: program-no-teardown
	cargo test --no-default-features --test teardown_disabled; \
		status=$$?; $(MAKE) program || exit 1; exit $$status

# Rust↔ASM parity: deploy both artifacts and assert the assembly fast path
# (the default `dropset.so`) matches the reference kernel — identical stamp
# bytes and domain error codes.
#
# Mirrors the required `Tests (asm parity)` CI job in both respects that
# can hide a false green. The runner is `nextest`, the one CI uses, so a
# local pass and a CI pass mean the same thing. And
# `DROPSET_REQUIRE_PARITY_ORACLE` makes the suite refuse to *skip*: the
# `program-parity` prerequisite just built the oracle, so if the tests
# still cannot find it, that is a real failure and this target is where it
# should surface. A bare `cargo test --test asm_parity` leaves the
# variable unset and still skips, which is what makes an asm-only local
# run cheap.
.PHONY: test-parity
test-parity: check-nextest program-parity
	DROPSET_REQUIRE_PARITY_ORACLE=1 cargo nextest run --test asm_parity

# The crates whose suites need a running Postgres, `#[ignore]`d because they
# start one in a Docker container. The required `Tests (Postgres)` CI job runs
# exactly this target, so a local run selects what CI's does, and
# `postgres_ci_wiring.py` (a lint hook) fails when a crate gains a Docker-gated
# test without being named in POSTGRES_TEST_CRATES.
#
# An empty list runs nothing and succeeds, rather than calling nextest, which
# exits non-zero when given no test to run. A crate added here runs under
# nextest, in one invocation so the shared dependency graph compiles once; the
# CI job then needs its toolchain steps back too. `--run-ignored all` also runs
# every #[ignore]d test the crate has, so a crate whose ignored tests need a
# network or a credential (market-data's `oanda_direction`, feeds'
# `tls_distrust`) needs a `-E 'not binary_id(...)'` filter for them, and feeds
# needs its transport features named, since `-p` enables none (docs/ci.md,
# "Tests (Postgres)").
POSTGRES_TEST_CRATES := dropset-node

.PHONY: test-postgres
test-postgres: $(if $(strip $(POSTGRES_TEST_CRATES)),check-nextest)
ifeq ($(strip $(POSTGRES_TEST_CRATES)),)
	@echo 'test-postgres: POSTGRES_TEST_CRATES is empty; nothing to run'
else
	cargo nextest run --run-ignored all \
		$(addprefix -p ,$(POSTGRES_TEST_CRATES))
endif

# Prove the Rust TLS stack refuses the distrusted eMudhra intermediates: the
# feeds HTTP client (rustls, compiled-in roots, the same lock every binary and
# image builds from) must fail both advisory probe hosts with a certificate
# error. Needs the network, so it is `#[ignore]`d and operator-run; the deploy
# ceremony runs it as a pre-check.
.PHONY: tls-distrust-check
tls-distrust-check:
	cargo test -p dropset-feeds --features http --test tls_distrust -- --ignored

# === SDK & codegen ===

# Regenerate the checked-in IDL from the program, with the exactly pinned
# anchor-cli (ANCHOR_CLI_VERSION) that is part of the IDL-diff baseline —
# interface.md § SDK, CI discipline.
# Depend on program-keypair (like program: does) so the canonical
# keys/AAAA.json is staged before the build — otherwise anchor syncs
# declare_id! and the IDL `address` to a throwaway build keypair.
.PHONY: idl
idl: check-toolchain program-keypair
	anchor idl build -o sdk/idl/dropset.json

# Regenerate the TS + Rust clients from the checked-in IDL via Codama,
# then normalize the Rust output with `cargo fmt` so it lands in canonical
# form (clean under the rustfmt hook, reproducible by the SDK CI gate).
.PHONY: sdk
sdk: check-pnpm
	cd sdk/codama && pnpm install && pnpm generate
	cargo fmt -p dropset-sdk

# Build the WASM package for the TS client (requires wasm-pack:
# `cargo install wasm-pack`). Built over `dropset-interface`, whose `wasm`
# feature turns on `dropset-math-core`'s, so the one package exports both the
# `simulate_swap` binding and the `Price` codec bindings. Emits the glue
# straight into the TS SDK (sdk/ts/src/wasm) so `@dropset/sdk` can import it
# and the SDK CI type-checks against it; the `simulate` module wraps it.
.PHONY: wasm
wasm: check-wasm
	cd sdk/interface && wasm-pack build --target web \
		--out-dir ../ts/src/wasm --features wasm
	rm -f sdk/ts/src/wasm/.gitignore sdk/ts/src/wasm/package.json \
		sdk/ts/src/wasm/README.md sdk/ts/src/wasm/LICENSE

# Regenerate the checked-in conformance vectors from their generators.
# The `--write` flag makes each example write its canonical JSON straight
# to sdk/conformance/*.json (instead of stdout, avoiding a shell redirect),
# so the generators stay the single source of truth.
#
# One build over the SDK test crates, then the binaries run directly (each
# bakes its output path in at compile time). A `cargo run -p` per crate
# resolved features for that crate alone, so syn, serde and bytemuck were
# rebuilt per crate and again by the SDK job's `cargo test`, which now
# reuses this build. The binaries are copied out first, so a later build
# in this checkout (or under a set CARGO_TARGET_DIR) cannot relink one under
# the run.
SDK_TEST_CRATES := dropset-math-core dropset-interface dropset-sdk
CONFORMANCE_GENERATORS := gen_conformance gen_quoting gen_share \
	gen_simulate_swap
# The copies are removed first so each lands on a fresh inode: a binary
# rewritten in place keeps macOS's cached code signature and is killed.
CONFORMANCE_GEN_DIR := target/conformance-gen
CARGO_EXAMPLES := $(CARGO_TARGET)/debug/examples
CONFORMANCE_GEN_BINS := \
	$(addprefix $(CARGO_EXAMPLES)/,$(CONFORMANCE_GENERATORS))
.PHONY: conformance-generators
conformance-generators:
	cargo build $(addprefix -p ,$(SDK_TEST_CRATES)) \
		$(CONFORMANCE_GENERATORS:%=--example %)
	rm -rf $(CONFORMANCE_GEN_DIR)
	mkdir -p $(CONFORMANCE_GEN_DIR)
	cp $(CONFORMANCE_GEN_BINS) $(CONFORMANCE_GEN_DIR)/

.PHONY: conformance-vectors
conformance-vectors: conformance-generators
	$(CONFORMANCE_GEN_DIR)/gen_conformance --write
	$(CONFORMANCE_GEN_DIR)/gen_quoting --write
	$(CONFORMANCE_GEN_DIR)/gen_share --write
	$(CONFORMANCE_GEN_DIR)/gen_simulate_swap --write

# Freshness gate (CI): regenerate the vectors, then stage + diff against
# HEAD so a hand-edited or stale vector — and an added or removed one —
# all fail the gate, not just in-place edits (mirrors the IDL/clients gate
# in .github/workflows/sdk.yml). A generator / `Price` math change not
# followed by `make conformance-vectors` is exactly what this catches.
.PHONY: check-conformance-vectors
check-conformance-vectors: conformance-vectors
	git add -A -- sdk/conformance/
	git diff --cached --exit-code -- sdk/conformance/

# Run the SDK test suites: Rust (math-core + interface + dropset-sdk, incl.
# the conformance vectors) and the TS conformance check.
.PHONY: sdk-test
sdk-test: check-pnpm
	cargo test $(addprefix -p ,$(SDK_TEST_CRATES))
	cd sdk/ts && pnpm test

# === Dev servers & control plane ===

# Build everything the running TUI shells out to, up front, so no in-TUI
# action stalls the demo with a compile mid-log: the on-chain program `.so`
# (the "Deploy" / "Bootstrap all" action publishes it — building it here with
# the same `anchor build --no-idl` deploy uses means that publish is a fast
# no-op) and the maker/taker bot binaries (the TUI spawns them as children —
# building them here means the spawned bot is always current with the just-
# built program's account layout, closing the stale-binary hazard where an
# old bot decodes a current market against a superseded `MarketHeader` size
# and dies with `SectorOverflow`). The `tui-prebuild-explorer` prerequisite
# warms the explorer's Docker image too, so after `make clean && make tui`
# every in-TUI command runs without building.
#
# The bots land in the target dir's debug/, normally this worktree's own
# target/debug/, where the TUI execs them; under a set CARGO_TARGET_DIR (see
# `program-keypair`) they are copied there.
TUI_BOTS := dropset-maker-bot dropset-taker-bot
.PHONY: tui-prebuild
tui-prebuild: check-toolchain program-keypair tui-prebuild-explorer
	anchor keys sync && $(SBF_BUILD) anchor build --no-idl
	cargo build $(TUI_BOTS:%=-p %)
	$(if $(filter-out $(CURDIR)/target,$(CARGO_TARGET)), \
		mkdir -p target/debug && \
		cp $(TUI_BOTS:%=$(CARGO_TARGET)/debug/%) target/debug/)

# Warm the local explorer's Docker image so the `docker compose up` the TUI
# runs in the background at launch is instant. `create` resolves the image the
# same way `up` will — pull the CI-published tag, or build from source as a
# fallback — but without starting it, and it is a no-op when the image is
# already cached (so it never fails offline on a warm cache). Guarded on a
# `docker` CLI so a no-Docker host (which falls back to the hosted explorer) is
# unaffected. A `tui-prebuild` prerequisite, so `make tui` warms it too.
# `--quiet-pull` drops the per-layer download progress cascade, keeping only the
# final per-image line (per docs/conventions/context-economy-commands.md —
# that cascade is a top token sink when an agent runs this).
.PHONY: tui-prebuild-explorer
tui-prebuild-explorer:
	@if command -v docker >/dev/null 2>&1; then \
		docker compose -f infra/localnet/docker-compose.yml \
			create --quiet-pull explorer; \
	else echo "docker not found — skipping explorer image prebuild"; fi

# Localnet control-plane TUI. Spawns its own
# solana-test-validator (ledger in a temp dir), so it needs no running
# validator first — `tui-prebuild` handles the toolchain gate and warms every
# build the panel will need. Named `tui` (not `localnet`) because the same
# panel will later drive mainnet too. Passes `--bootstrap` by default so the
# panel auto-runs "Bootstrap all" once the localnet is up; override with
# `make tui TUI_ARGS=` for the step-by-step manual control plane.
#
# This, `tui-mainnet` and `mainnet-demo` point the passive form's chooser at the
# local estimator through the dashboards' read-only role (0002), the same
# default `demo-check` reads: the operator runs the estimator locally on
# either cluster. An exported `DROPSET_TUI_DATABASE_URL` wins.
TUI_ARGS ?= --bootstrap
LOCAL_READER_URL := postgres://dropset_ro:dropset_ro@127.0.0.1:5432/dropset
TUI_DATABASE_URL := $(or $(DROPSET_TUI_DATABASE_URL),$(LOCAL_READER_URL))
.PHONY: tui
tui: tui-prebuild
	DROPSET_TUI_DATABASE_URL='$(TUI_DATABASE_URL)' \
		cargo run -p dropset-tui -- $(TUI_ARGS)

# Assert a required environment variable is set, naming it and why:
# `$(call require-env,VAR,reason)`. Keep the reason free of commas — make
# splits `call` arguments on them.
#
# Factored out rather than inlined because the mainnet entry points must fail
# the same way: this panel and the maker bot's mainnet mode both refuse to
# start on an unset endpoint, and one shared recipe is what keeps the two
# messages from drifting apart.
#
# Two things for whoever adopts this next. The test is `-z`, i.e. empty OR
# unset, and that is deliberate: measured, a bare `export FOO` with no
# assignment publishes FOO to every recipe as an EMPTY STRING rather than
# leaving it absent, so anything distinguishing the two on presence alone
# reads unset as configured. Check for a VALUE, never for presence — the
# cockpit's own `Cluster::rpc_url` requires a non-empty value after trimming.
# And no `export` of the variable is needed here: make already exports what
# it takes from the command line or inherits from the environment, which are
# the only two ways this gets set.
define require-env
@if [ -z "$${$(1)}" ]; then \
	echo "$(1) is not set — $(2)"; \
	exit 1; \
fi
endef

# Mainnet cockpit — the same panel as `make tui`, pointed at a chain it does
# not own. Deliberately shares nothing with the localnet targets above:
#
#   * No `tui-prebuild` prerequisite. That runs `anchor build` and builds the
#     bots, all of which serve deploying to and quoting on a throwaway ledger.
#     The cockpit's "Publish / upgrade program" step publishes the artifact
#     already in target/deploy/ — build it with `make program` at the commit
#     you mean to record, so nothing is compiled mid-ceremony.
#   * No validator is spawned and no explorer image is warmed (the local
#     explorer indexes the localnet; mainnet links go to the hosted one).
#   * No `--bootstrap`. Auto-bootstrap is refused by the binary in mainnet
#     mode, so passing it would be an error rather than a no-op.
#   * Run `make tls-distrust-check` first, from the commit you build: the
#     ceremony signs against RPC reads verified with the same compiled-in
#     roots. Never clear a failure by disabling certificate verification.
#
# DROPSET_MAINNET_RPC_URL holds a 1Password reference (op://<vault>/<item>/
# <field>), exported once in the profile — never the URL, which carries the
# provider's key. The binary reads it itself with `op read`, then `op
# signout`, and refuses a literal URL without echoing it (excepted: a loopback
# one for the rehearsal, and the public endpoint for a watch-only session —
# see `mainnet-demo`); DROPSET_OP_ACCOUNT, from the collectors' enclave file
# below, is passed through when set so `op` knows which account to read.
# See docs/conventions/frontend-and-cockpit-keys.md, "The cockpit's mainnet
# RPC URL".
# The variable has no default on purpose: a wrong-but-present endpoint fails
# silently, while an absent one fails here with a message. The binary then
# verifies the endpoint's genesis hash really is mainnet-beta's and requires a
# typed confirmation before drawing a frame.
#
# Never from an agent's shell: Claude Code sets CLAUDECODE in every shell it
# opens, and the target refuses before `cargo run` so the rule is stated even
# when the binary is not built. The text mirrors the binary's own refusal
# (`dropset_tui::agent_shell::REFUSAL`); keep the two in step.
#
# Keys are Solana addresses, read by the TUI itself from its git-ignored keys
# file — one address per role (wallet, leader, quote, program key); copy
# tui/private-keys.env.example to start one. The SSH agent serving each
# address signs for it, prompting once per signature, and the TUI refuses to
# start when an address is not served. TUI_MAINNET_ARGS carries `--agent-sock`
# to name the agent's socket, or a one-off override of a keys-file line; see
# `cargo run -p dropset-tui -- --help`.
#
# `make demo` and `make tui` are otherwise untouched; the fair-price reader
# default is shared (see `tui`).
TUI_KEYS_FILE ?= tui/private-keys.env
TUI_MAINNET_ARGS ?=
MAINNET_RPC_HINT := export it in your profile as a 1Password reference \
	(op://<vault>/<item>/<field>) and never as the URL; see \
	docs/conventions/frontend-and-cockpit-keys.md
AGENT_SHELL_REFUSAL := Refused: CLAUDECODE is set, which marks this as an \
	agent's shell (Claude Code sets it in every shell it opens). An agent \
	shell, sub-agents included, never runs mainnet operations. Do not run \
	this from a sub-agent or an agent session: the operator runs the cockpit \
	in their own terminal.
define refuse-agent-shell
@if [ -n "$${CLAUDECODE}" ]; then \
	echo "$(AGENT_SHELL_REFUSAL)"; \
	exit 1; \
fi
endef
# The account's environment assignment, empty when no account is named.
TUI_OP_ACCOUNT_ENV = $(if $(DROPSET_OP_ACCOUNT), \
	DROPSET_OP_ACCOUNT='$(DROPSET_OP_ACCOUNT)')
.PHONY: tui-mainnet
tui-mainnet:
	$(refuse-agent-shell)
	$(call require-env,DROPSET_MAINNET_RPC_URL,$(MAINNET_RPC_HINT))
	$(TUI_OP_ACCOUNT_ENV) DROPSET_TUI_DATABASE_URL='$(TUI_DATABASE_URL)' \
		cargo run -p dropset-tui -- --cluster mainnet --keys-file '$(TUI_KEYS_FILE)' \
		$(TUI_MAINNET_ARGS)

# Film-the-startup variant of `tui-mainnet`: the same cockpit, with the two
# things it insists on filled in so it launches with no arguments. The RPC
# is always the public mainnet-beta endpoint (enough for the genesis check),
# overriding any exported DROPSET_MAINNET_RPC_URL: that export is the
# 1Password reference to the keyed URL, and the watch-only demo must never
# dereference it. `--wallet ephemeral` is a fresh keypair generated in memory
# and never written anywhere. That wallet is unfunded and there is no
# `--leader`, quote or program key, so nothing in the session can spend — the
# one case where the binary admits the public endpoint as a literal. It
# exists to show the real-funds banner and the panel coming up, not to run
# the ceremony. Its ceremony record goes to a scratch path rather than the
# operator's real one.
PUBLIC_MAINNET_RPC := https://api.mainnet-beta.solana.com
.PHONY: mainnet-demo
mainnet-demo:
	DROPSET_MAINNET_RPC_URL='$(PUBLIC_MAINNET_RPC)' \
		DROPSET_TUI_DATABASE_URL='$(TUI_DATABASE_URL)' \
		cargo run -p dropset-tui -- --cluster mainnet --wallet ephemeral \
		--ceremony-log "$${TMPDIR:-/tmp}/dropset-mainnet-demo.log"

# The publish ceremony end to end on a throwaway validator: publish, buffer
# recovery, init, create-market, create-vault and the seed deposit, through
# the same functions the mainnet menu runs, with the ceremony log attached.
# Ignored by plain `cargo test` because it needs the validator and the
# artifact; needs port 8899 free (stop any `make tui` first).
.PHONY: tui-ceremony-e2e
tui-ceremony-e2e: program
	cargo test -p dropset-tui e2e:: -- --ignored --nocapture

# Every dropset-admin command end to end on a local validator of its own
# (ports picked per process, so it runs beside `make tui`), signed through a
# throwaway ssh-agent holding generated test keys. Ignored by plain
# `cargo test` because it needs the validator, ssh-agent and the artifact.
.PHONY: admin-localnet-test
admin-localnet-test: program
	cargo test -p dropset-admin --test localnet -- --ignored --nocapture

# The registry, market and vault creates each fund their account to exactly
# the RPC's rent minimum on a real local validator, whose per-byte rate the
# test asserts first. Ignored by plain `cargo test` because it needs the
# validator, ssh-agent and the artifact.
.PHONY: admin-rent-test
admin-rent-test: program
	cargo test -p dropset-admin --test rent -- --ignored --nocapture

# Headless rent reclamation — the same teardown the TUI's "Teardown & reclaim"
# action runs, with no UI. Defaults to localnet; pass WALLET to override the
# admin keypair and ARGS for the rest (e.g. a real cluster, which prompts for
# confirmation — add --yes to skip that prompt in automation):
# `make teardown WALLET=~/admin.json ARGS="--rpc-url <url> --yes"`.
.PHONY: teardown
teardown:
	cargo run -p dropset-tui --bin dropset-teardown -- \
		$(if $(WALLET),--wallet $(WALLET)) $(ARGS)

# Open the default browser on a localhost port once it accepts connections, as
# a silenced background job: `$(call open-browser,<port>)`. Shared by the dev
# server targets so the wait-then-open block lives in one place.
define open-browser
@( until nc -z localhost $(1) 2>/dev/null; do sleep 0.2; done; \
	opener=$$(command -v open || command -v xdg-open) \
		&& $$opener http://localhost:$(1) ) >/dev/null 2>&1 &
endef

# The frontend's server-side API keys (DFLOW_API_KEY, JUPITER_API_KEY) sit in
# the git-ignored frontend/.env.local as `op://` references, never values. When
# that file carries one, the dev server runs under `op run`, which resolves the
# references into the child's environment only; a process env var wins over
# .env files in Next, so the resolved value is what the route handlers read.
# With no reference there is no `op` dependency at all, and the keys stay
# unset (the keyless default). A bare `pnpm dev` over a referencing file hands
# the route handlers the literal reference, which they refuse.
FRONTEND_OP_REF = $(shell grep -qs '^[^\#]*op://' frontend/.env.local && echo 1)
FRONTEND_OP = \
	$(if $(FRONTEND_OP_REF),op run $(OP_ACCT) --env-file=.env.local --,)

# Run next dev and open the browser once it's accepting connections.
.PHONY: frontend
frontend: check-pnpm
	cd frontend && pnpm install
	$(call open-browser,3000)
	cd frontend && $(FRONTEND_OP) pnpm dev

# Run the frontend against a local validator and open the browser once it's up:
# the localnet cluster + local RPC/WS, overriding the mainnet endpoints in
# .env.local (a process env var wins over .env files in Next). Assumes a
# validator is up with the markets seeded, which the `tui` control plane does;
# run `make tui` alongside this, or use `make demo` to launch both. The
# overrides are set by `env` inside any `op run` (FRONTEND_OP), since op run
# also exports the file's own NEXT_PUBLIC_ lines into its child.
.PHONY: frontend-localnet
frontend-localnet: check-pnpm
	cd frontend && pnpm install
	$(call open-browser,3000)
	cd frontend && $(FRONTEND_OP) env NEXT_PUBLIC_CLUSTER=localnet \
		NEXT_PUBLIC_RPC_URL=http://127.0.0.1:8899 \
		NEXT_PUBLIC_WS_URL=ws://127.0.0.1:8900 pnpm dev

# The keyed RPC route's local check (frontend/scripts/keyed-check.mjs): builds
# and starts the frontend with the proxy on (port 3100), drives the swap page
# in a headless Chromium for a minute, and fails unless the browser sent
# nothing to the provider's host, the client bundle holds neither that host
# nor `api-key`, the route settles at its steady rate with nothing refused,
# and the provider accepts a call carrying RPC_PROVIDER_ORIGIN and refuses
# one without. The keyed run is the operator's: the provider's references sit
# in .env.local and resolve under `op run` (FRONTEND_OP). Prints counts and
# host names, never a URL. BROWSER overrides the Chromium it finds.
.PHONY: frontend-keyed-check
frontend-keyed-check: check-pnpm
	cd frontend && pnpm install
	cd frontend && $(FRONTEND_OP) node scripts/keyed-check.mjs

# Count the JSON-RPC requests one swap tab sends to the public mainnet endpoint
# over a minute, failing above the market feed's budget. Needs no secret: it
# serves the frontend against PublicNode itself and drives a local
# Chromium-family browser headless. RPC_RATE_MODE=poll checks the poll
# fallback's budget instead of the push one.
RPC_RATE_MODE ?= push
.PHONY: frontend-rpc-rate
frontend-rpc-rate: check-pnpm
	cd frontend && node scripts/rpc-rate-check.mjs --mode $(RPC_RATE_MODE)

# Run the decks deck dev server (port 3300, set in the dev script) and
# open the browser once it's accepting connections.
.PHONY: decks
decks: check-pnpm
	cd decks && pnpm install
	$(call open-browser,3300)
	cd decks && pnpm dev

# Production-build the decks (what CI gates on). The `prebuild` hook sources
# the brand assets and mirrors the remote ones, so a deck that references a
# missing image fails here rather than on a projector.
#
# The `.next` wipe is load-bearing: a warm cache from an earlier build or dev
# server intermittently fails this app-router-only package with "Cannot find
# module for page: /_document", after compiling and type-checking cleanly. CI
# always starts cold, so clearing first is also what makes a local run mean the
# same thing as the gate.
.PHONY: decks-build
decks-build: check-pnpm
	cd decks && pnpm install
	rm -rf decks/.next
	cd decks && pnpm build

# The whole localnet demo in one command (`make tui` already runs the
# control-plane TUI on its own localnet; this adds the web frontend): the TUI
# in the foreground (it spawns the validator and seeds the markets) plus the
# localnet frontend in the background, pointed at that validator. Quitting the
# TUI stops the frontend too; the frontend retries until the validator is up,
# so start order doesn't matter. The browser auto-opens because
# `frontend-localnet` opens it by default.
#
# Cleanup kills the background half's whole process group, not a `pkill -f
# "next dev"` pattern — the sub-make spawns `pnpm dev` which spawns
# `next dev`, so killing the job alone would orphan the grandchildren, but
# pattern-matching the command line also killed any *unrelated* next dev on
# the machine (another worktree's frontend, a separate project). `set -m`
# turns on job control so the background job becomes its own process-group
# leader, which makes `$!` a group id the trap can signal to reach every
# descendant and nothing outside this invocation. Job control goes back off
# (`set +m`) once that id is captured, so the foreground TUI keeps the
# terminal and signal handling it would have had without it.
#
# Job control is also why the background job's stdin is closed
# (`</dev/null`): it is no longer in the terminal's foreground process group,
# so any tty read would raise SIGTTIN and *stop* it — silently, since its
# output already goes to the log. A background dev server wants no stdin
# anyway; neither `pnpm` nor `next dev` needs it.
#
# The TUI runs on the alternate screen, so the background frontend's stdout
# would paint over it — `next dev`'s output is redirected to a log file, and
# the browser-opener job is silenced, so only the TUI draws to the terminal.
# The frontend log is written to $(FRONTEND_LOG) while the demo runs.
#
# Both halves are turnkey by default: `frontend-localnet` opens the browser and
# `tui` passes `--bootstrap`, so the TUI auto-runs "Bootstrap all" once the
# localnet is up. Wiping or tearing down does not re-bootstrap on its own —
# re-run it from the menu.
#
# The market-data collectors and Grafana come up too, on the same reasoning
# that already puts Grafana behind `collectors-up`: a demo that shows the book
# but not the prices feeding it is showing half the system. Grafana opens on
# http://localhost:3200 alongside the frontend's own tab.
#
# That is every collector, keyed venues included — `collectors-up` gates the
# keyed half on the secrets enclave itself, so this target needs no FX step of
# its own and no credential handling.
#
# `collectors-up` runs FIRST and synchronously, before the TUI takes the
# alternate screen — it is the slow, chatty step (it builds the Rust images on
# a cold tree) and the one that fails when Docker is not running, so both its
# progress and its errors belong on a plain terminal rather than under a TUI.
# It is also why this target now needs `check-docker`. `check-frontend` runs
# ahead of it for the same reason: a wrong node or pnpm would otherwise fail
# only inside the backgrounded frontend, out of sight in $(FRONTEND_LOG).
#
# On exit the trap stops the background frontend, then takes the compose
# stack down. Everything the TUI owns tears itself down when the TUI quits:
# `Drop for Validator` kills the validator child and its temp ledger,
# `Drop for BotManager` kills and reaps every maker/taker child, and
# `Drop for App` stops the explorer container. That holds for Ctrl-C as well
# as `q` — the TUI runs in raw mode, so crossterm delivers Ctrl-C as a key
# event rather than a signal, and it routes to the same clean quit that runs
# those destructors instead of bypassing them.
#
# What is left after the TUI is the stack `collectors-up` started — every
# collector, or the keyless six if the enclave gate declined, plus the
# estimator, Grafana and Postgres — and `DEMO_DOWN` removes it, so a quit
# leaves no localnet container running. It is a `down` without `-v`: the
# named postgres volume survives, so the recorded history carries into the
# next run with no container kept up to hold it. The price is a gap in that
# history while no demo runs; `make collectors-up` after the demo keeps
# recording instead.
#
# It takes the whole compose project down rather than only what the demo
# started. It has no way to tell — `collectors-up` is idempotent, so a demo
# cannot distinguish the collectors it launched from ones already running —
# and the project name is shared across worktrees, so a sibling worktree's
# localnet containers (its indexer, say) go too. All three profiles are named
# so every profiled service is in scope, however a given Compose version treats
# a profile left off the command line. Nothing it removes holds validator or
# key state: the validator's ledger is the TUI's own temp directory and `keys/`
# is a read-only bind mount.
#
# `DEMO_CLEANUP` still disarms the trap (`trap -`) as its first act. INT and
# EXIT are both trapped and the shell runs the EXIT handler after the INT one,
# so without it the handler runs twice on Ctrl-C. That is harmless for a bare
# `kill` and it is correct hygiene regardless.
FRONTEND_LOG ?= /tmp/dropset-frontend.log
# The background half and its cleanup, hoisted into variables the way `FX_UP`
# is: the Makefile linter caps a recipe body at 5 lines and counts
# continuation lines toward it, and the body already sat exactly on that cap
# before these additions.
DEMO_FRONTEND = $(MAKE) --no-print-directory frontend-localnet \
	>$(FRONTEND_LOG) 2>&1 </dev/null
DEMO_DOWN = docker compose -f infra/localnet/docker-compose.yml \
	--profile taker --profile fx --profile pyth down --remove-orphans
# Make runs a `$(MAKE)` line even under `-n`, so `make -n demo` arms this trap
# for real; the guard keeps a dry run from taking the live stack down. It reads
# `MFLAGS`, which carries flags but never variable assignments, minus the long
# options; a 3.81 sub-make puts those before `-n`, so no first-word test works.
DEMO_DRY_RUN = $(findstring n,$(filter-out --%,$(MFLAGS)))
DEMO_CLEANUP = trap - INT TERM EXIT; kill -TERM -$$group 2>/dev/null; \
	$(if $(DEMO_DRY_RUN),,$(DEMO_DOWN))
.PHONY: demo
demo: check-docker check-frontend
	@echo "frontend logs → $(FRONTEND_LOG) (kept off the TUI screen)"
	$(MAKE) --no-print-directory collectors-up KEYED_PAUSE=1
	$(call open-browser,3200)
	@set -m; $(DEMO_FRONTEND) & group=$$!; set +m; \
	trap '$(DEMO_CLEANUP)' INT TERM EXIT; $(MAKE) --no-print-directory tui

# The pre-demo smoke check, run from a second terminal against a `make demo`
# stack already up: one pass / fail / expected line per surface — collectors,
# estimator, validator, each roster market against its posture, a tGBP-USDC
# quote, the frontend and Grafana — exiting non-zero on any fail. Reads only.
# Keyless mode and the FX weekend are named expected states, not fails. What
# each line means: docs/demo.md. ARGS passes `--rpc-url` / `--database-url`.
.PHONY: demo-check
demo-check:
	cargo run -q -p dropset-tui --bin dropset-demo-check -- $(ARGS)

# === Localnet Docker stacks ===

# Localnet Docker stack: the local Solana Explorer (infra/localnet). The
# dropset-tui control plane manages this automatically; these targets drive it
# by hand. `up` pulls the CI-published image (or builds from source as a
# fallback, or reuses a cached one) per the compose `pull_policy`; later runs
# reuse the cache. Pin or bump the version via the `image:` tag in
# docker-compose.yml (with EXPLORER_REF in explorer.Dockerfile). Every `up`
# target here passes `--quiet-pull` to drop the per-layer progress cascade
# (per docs/conventions/context-economy-commands.md).
#
# Every `up` here that can build appends `|| $(BUILD_HINT)`: one advisory
# line on a non-zero exit, then the original status. The one exception is
# the keyed bring-up (`FX_UP`), whose failure already routes to the
# `KEYED_WARN` banner. Compose reports a failed build with its own exit
# code, so the hint cannot key on the 137 a killed build step shows, and it
# fires on any failed bring-up; it is worded as conditional on that 137. A
# cold source build of many services at once was measured to exhaust an
# 8 GB Docker Desktop allocation (the measuring host's default; the default
# scales with host RAM), the explorer's type-check killed, and to pass at
# 20 GB. Capping `COMPOSE_PARALLEL_LIMIT` is the next lever if this advisory
# proves insufficient. Cargo builds on the host share a two-lane pool keyed
# per worktree, but a compose build runs inside Docker's own memory, which
# is the budget named here.
BUILD_HINT = { s=$$?; echo "advisory: if a build step above was killed" \
	"(exit code 137), that is usually Docker's memory: raise it under" \
	"Docker Desktop, Settings," \
	"Resources. The explorer is normally pulled prebuilt (make explorer)," \
	"a source build the fallback; every Rust service builds locally."; \
	exit $$s; }
.PHONY: explorer
explorer: check-docker
	docker compose -f infra/localnet/docker-compose.yml \
		up -d --quiet-pull explorer || $(BUILD_HINT)
.PHONY: explorer-down
explorer-down: check-docker
	docker compose -f infra/localnet/docker-compose.yml \
		rm -sf explorer

# Nuke the localnet Docker state for a cold start, KEEPING the recorded market
# data: stop and remove every stack container (explorer, migrate, indexer,
# collectors, grafana, bots, postgres — both the `taker` and `fx` profiles
# included), drop any orphans, remove the untagged images compose built
# locally (migrate + indexer + collectors + bots), and prune the build cache.
# The named postgres volume survives; `clean-docker-volume` below is the only
# target that destroys it.
#
# **Preserving the volume is the default because a reflexive clean must never
# cost history.** A CEX backfill window is finite — Kraken's keyless OHLC
# reaches ~720 candles per interval — and the spot tick stream cannot be
# backfilled at any depth, so a dropped volume is unrecoverable data rather
# than a rebuild. This target used to pass `-v` and take the volume with it;
# the split exists so the destructive half has to be named on purpose.
#
# Both profiles are named explicitly, and that is a fix rather than a
# flourish: `down` only reaches services in the profiles it is given, so the
# previous lone `--profile taker` left the three keyed FX collectors running
# behind what called itself a full reset.
#
# The container removal takes each container's logs with it. `--rmi local`
# removes only untagged local builds, so the tagged explorer image
# (dasmac/dropset-localnet-explorer, pulled or built) and pulled base images
# (e.g. postgres) survive it — `tui-prebuild` then reuses the cached explorer;
# `docker rmi` it by name (or `docker system prune`) for a fully cold explorer.
# Note the `docker builder prune -f` is host-wide — it clears every project's
# build cache on this machine, not only this stack's. It is also what reclaims
# a transferred build context, which is why it stays on the volume-preserving
# path rather than moving to the destructive one.
#
# To stop one app's own services and leave the rest up, use the per-service
# targets (`indexer-down` / `collectors-down` / `explorer-down`) — each is
# scoped precisely because `postgres` is shared.
CLEAN_DOWN = docker compose -f infra/localnet/docker-compose.yml \
	--profile taker --profile fx down --rmi local --remove-orphans
.PHONY: clean-docker
clean-docker: check-docker
	$(CLEAN_DOWN)
	docker builder prune -f

# `clean-docker` plus the named postgres volume — every recorded candle and
# spot tick on this machine. Deliberately unreachable from any other target:
# what it drops cannot be re-fetched (see above), so destroying it is its own
# decision, never the tail of a cleanup. Reach for it when starting the schema
# over is the actual goal.
.PHONY: clean-docker-volume
clean-docker-volume: check-docker
	$(CLEAN_DOWN) -v
	docker builder prune -f

# Localnet indexer stack: the shared Postgres + the one-shot schema migration
# + the event indexer worker + the /v1 API (infra/localnet, docs/indexer.md
# §8). Needs a running validator (the tui or a host-run
# solana-test-validator) as the live event source. First run builds the Rust
# images (slow); later runs reuse the cargo-chef dependency cache. The /v1
# surface comes up on http://localhost:8080.
#
# `migrate` is named explicitly even though compose would pull it in as a
# dependency, so `up` reports its result rather than hiding a failed schema
# step behind a service that then cannot start.
#
# `indexer-down` stops only the indexer's own services and leaves `postgres`
# running. Postgres is now shared infrastructure — the collectors use the same
# container (and `coinbase` is `restart: unless-stopped`, so it would
# error-loop against a removed database), so no per-app `down` target may take
# it away. `clean-docker` is what stops the whole data plane, and
# `clean-docker-volume` is the only thing that discards the volume;
# `docker compose ... stop postgres` covers the ad-hoc case.
#
# One first-contact snag: `up` builds only when an image is ABSENT, so a
# worktree holding a pre-consolidation indexer image reuses it, and that image
# still runs its own migrator against what is now the shared database —
# failing with a sqlx checksum mismatch rather than the fence's actionable
# text. Run `make clean-docker` once, or `up --build`, after picking this up.
.PHONY: indexer-up
indexer-up: check-docker
	docker compose -f infra/localnet/docker-compose.yml \
		up -d --quiet-pull postgres migrate indexer indexer-api \
		|| $(BUILD_HINT)
.PHONY: indexer-down
indexer-down: check-docker
	docker compose -f infra/localnet/docker-compose.yml \
		rm -sf indexer indexer-api

# Market-data collectors: the shared Postgres + the schema migration + every
# **keyless** feed (docs/data-feeds.md §5, §8), plus the fair-value estimator.
# Independent of the validator — these poll public REST APIs — so they run
# with or without a localnet up, and they share the one `dropset` database
# with the indexer. Stopping them leaves the recorded history on the volume.
#
# The **estimator** is in this bring-up but is not a feed: it polls nothing, and
# instead reads `cex_prices` and `spot_ticks` and publishes `fair_price` on its
# own tick. It comes up here because it is keyless and because a running feed
# with nothing composing off it is only half the price path — the dashboards
# read the composed series, not the raw legs. Starting it before the collectors
# have written anything is safe but not silent: a market with no live leg
# publishes its static fallback — a real price, at a degraded regime anchored
# `static` — rather than a paused row. Expect EURC at its 1.14 constant
# until the feeds answer. See the compose service comment for why `paused`
# is unreachable for the current roster.
#
# Five keyless **feeds** across both tiers, plus the estimator. Candles into
# `cex_prices`: the Coinbase reference price. Spot ticks into `spot_ticks`:
# the Coinbase ticker
# (the prints between candle closes), Kraken (batched peg truth — a real
# market print of `USDC/USD`), er-api (the widest keyless table, one
# daily snapshot priced across the whole roster, and the only source of
# several thin-roster currencies), and Frankfurter (the ECB reference fix,
# also daily, and the one source that is deliberately never a live-quote
# lead). The two daily tiers overlap everywhere except NGN, which the ECB
# set does not carry — so er-api remains its only keyless source.
# er-api took the slot Pyth vacated, and Frankfurter is the fifth added
# on top; the paragraph below is about that earlier fourth, not either
# of them.
#
# Pyth Hermes used to be the fourth and is no longer started here. It went
# from keyless to keyed on 2026-08-26 and Pyth sells no usable free API tier,
# so on any machine running this stack it would start, find no credential,
# exit, and restart forever. It keeps its compose service behind a `pyth`
# profile; start it deliberately once a key exists. Dropping it costs the only
# FX confidence half-width we collect — the pricing and the open
# self-host-or-degrade decision are in docs/data-feeds.md §9.
#
# The three credentialed venues (`KEYED_UP` below) come up in the same breath,
# behind a gate on the secrets enclave existing. There is deliberately no
# separate target for them: every service here is a market-data collector, and
# which ones happen to need an API key is a property of the vendor rather than
# a distinction worth spending a target name on — the old `fx-` prefix said
# "foreign exchange" while actually meaning "needs credentials", and would have
# aged badly the first time a keyed venue published something other than FX.
#
# The gate is what keeps this target working on a machine with no credentials
# at all: the keyless six come up regardless, and a keyed half that cannot
# start warns loudly without failing the run (see `KEYED_WARN` below for why
# it is loud and why it is non-fatal). A machine holding its keys as plain
# exported environment variables rather than in the enclave has no target
# for them any more — it runs the `--profile fx` compose invocation by
# hand. The gate deliberately does not guess.
#
# Grafana comes up with them, because a collector you cannot see is a
# collector you cannot verify: the point of starting a feed is watching what
# it writes. `collectors-down` stops it too — it has nothing to show once the
# feeds are gone — while `make grafana` runs it against the history already
# on the volume with no collector at all.
#
# `--build` is not optional, and the failure it prevents is genuinely
# confusing. A bare `up -d` builds only when an image is MISSING, so it
# silently reuses whatever image already carries the service's name — and
# since the compose project name is shared across worktrees, that is whichever
# branch last built it. A code change then appears to do nothing. Worse, it
# applies to `migrate` too: a stale migrate image embeds another branch's
# migration set, finds the database already at its own high-water mark, and
# exits 0 having applied nothing — so a collector starts against a schema
# nobody in this tree wrote. `cargo chef` caches the dependency graph, so on an
# unchanged tree this costs a cache check rather than a build.
.PHONY: collectors-up
collectors-up: check-docker
	docker compose -f infra/localnet/docker-compose.yml \
		up -d --build --quiet-pull postgres migrate $(KEYLESS_SERVICES) grafana \
		|| $(BUILD_HINT)
	@$(KEYED_UP)

# Both profiles, because a profiled service is only addressable under a
# profile that is enabled: the keyed three live in `fx` (`FX_COMPOSE` carries
# it) and `pyth` lives in its own. Naming pyth under `fx` alone silently
# skipped it while removing every other collector in this list — measured,
# compose exits 0 and says nothing for a service behind a disabled profile,
# while erroring `no such service` for a name it does not know at all.
# Every service group here is a variable — grafana aside — rather than a
# second copy of the list: a teardown that loses a name fails quietly,
# leaving the container up for the next bring-up to reuse. Grafana stays
# spelled twice because it is not a collector, it has its own `grafana` /
# `grafana-down` targets naming it anyway, and folding it into
# `KEYLESS_SERVICES` would make that variable's name lie.
.PHONY: collectors-down
collectors-down: check-docker
	$(FX_COMPOSE) --profile pyth rm -sf $(KEYLESS_SERVICES) grafana \
		$(PYTH_SERVICES) $(KEYED_SERVICES)

# Grafana alone, on http://localhost:3200, serving the provisioned
# dashboards (market-data/grafana/, docs/data-feeds.md
# §8). Useful without any collector running: the dashboards read whatever
# history is on the volume, so this is also how you look at yesterday's
# candles. Add `?kiosk` to the URL for a chrome-free screenshare.
#
# The dashboard JSON and the provisioning tree are bind-mounted, so editing
# a committed dashboard shows up in the browser within the provider's refresh
# interval — no restart, no rebuild. `grafana-down` leaves `postgres` alone,
# like every other per-app target here.
.PHONY: grafana
grafana: check-docker
	docker compose -f infra/localnet/docker-compose.yml \
		up -d --quiet-pull postgres migrate grafana || $(BUILD_HINT)
.PHONY: grafana-down
grafana-down: check-docker
	docker compose -f infra/localnet/docker-compose.yml \
		rm -sf grafana

# The credentialed half of `collectors-up` — the free-tier FX venues
# (docs/data-feeds.md §9, "The free-tier FX roster"). No target of its own:
# `collectors-up` runs `KEYED_UP` behind the enclave gate, and
# `collectors-down` removes these three alongside the keyless six. Each
# service reads its credential from the environment and refuses to start
# without one, naming the variable it wanted.
#
# Each takes a **roster** (`FX_PRODUCT_IDS`), so one service per venue covers
# every pair rather than one service per pair. The two metered venues widen
# their own poll interval to keep the roster inside their daily quota and log
# the effective cadence — adding a pair cannot silently push the account over
# its limit.
#
# Credentials come from the local secrets enclave (docs/data-feeds.md §12):
# `op run` resolves the `op://` references in the git-ignored
# infra/localnet/secrets.local.env and exports the values into the compose
# invocation's environment. The containers themselves have no `op` and no
# vault access — they are handed resolved values, which is exactly the shape
# the hosted deploy has with Secrets Manager.
#
# The enclave is optional, hence the gate rather than a hard dependency: a
# checkout without 1Password access still gets the keyless six. (No CI
# workflow runs any collector target, so CI is not a consumer of that
# path — it is there for a fresh checkout.) `op run` resolves eagerly, so a
# bad reference stops the stack here instead of starting a collector that
# 401s a minute later.
#
# The enclave file is `include`d as well as passed to `op run`, because the
# two need different things from it. `op run` injects it into the *child*
# process, so a `DROPSET_OP_ACCOUNT` line inside it never reaches `op` itself
# — and on a machine signed in to more than one 1Password account, `op` fails
# at client init before it reads any reference. Including the file makes that
# value a make variable, so it can be passed as the `--account` flag it has to
# be. The flag is conditional: a single-account machine deletes the line, and
# an empty `--account` would swallow the next argument.
#
# Set FX_PRODUCT_IDS to collect pairs other than the default roster. It is a
# comma-separated list of canonical BASE-QUOTE ids; each venue's own spelling is
# derived from them. It replaces the singular FX_PRODUCT_ID, which the compose
# file no longer reads — a roster of one is just a list with one entry.
#
# **OANDA does not read FX_PRODUCT_IDS**, though the other two do. Its v20
# instrument list is direction-fixed — one instrument per pair, in market
# convention — so a canonical id OANDA lists the other way round (`CAD-USD`;
# measured 2026-09-08, `CAD_USD` 400s and only `USD_CAD` exists) has to be
# fetched as its reciprocal and inverted. The adapter does that at intake, so
# the store holds canonical-direction values only, and `CAD-USD` is on
# OANDA's roster via `USD_CAD`. But which pairs are reversed is a measured
# table in the code (OANDA_REVERSED_PAIRS, market-data/src/fx.rs), so a pair
# OANDA quotes BACKWARDS and absent from that table would 400 on every poll —
# a canonically-quoted pair absent from it is the normal case and works fine.
# OANDA therefore keeps OANDA_PRODUCT_IDS alone: widen the shared roster
# freely; widen OANDA's deliberately. The fuller reason it stays unchained is
# about how a 400ing pair RENDERS on the coverage panel — see the `oanda`
# service comment in infra/localnet/docker-compose.yml.
#
# **A pinned spelling (`CANONICAL=VENUE`) must go in a per-venue variable**, not
# in the shared one: OANDA_PRODUCT_IDS, TWELVEDATA_PRODUCT_IDS, or
# ALPHAVANTAGE_PRODUCT_IDS — the latter two falling back to FX_PRODUCT_IDS
# when unset. Note a pin is not how the OANDA case above is handled, and the
# roster refuses one for a reversed pair rather than honouring it: a pin fixes
# a *spelling*,
# and the reciprocal direction is a different *value*. A
# pin is inherently venue-specific — the three vendors spell one pair three
# ways — so putting one in the shared variable would hand a spelling meant for
# one venue to all three. Alpha Vantage derives no single symbol at all (it
# takes the two legs separately) and refuses a pin outright rather than ignoring
# it, so a pin in the shared variable would stop that service at startup over a
# setting aimed at a different venue.
FX_ENV = infra/localnet/secrets.local.env
-include $(FX_ENV)
OP_ACCT = $(if $(DROPSET_OP_ACCOUNT),--account '$(DROPSET_OP_ACCOUNT)',)
# The three keyed services, named once. `FX_UP` starts exactly these and
# `KEYED_PROBE` inspects exactly these: a probe that checked a service the
# bring-up never started, or missed one it did, would report the opposite of
# the truth. `FX_COMPOSE` is shared for the same reason — `ps -q` resolves a
# service only under the same compose file and profile that started it.
KEYED_SERVICES = oanda twelvedata alphavantage
# The keyless market-data services, named once: `collectors-up` starts them and
# `collectors-down` removes them, and a teardown that quietly loses a name
# leaves the container up for the next bring-up to reuse. The bring-up also
# starts `postgres`, `migrate` and `grafana`, which stay out of this variable
# deliberately — the first two are shared infrastructure the teardown never
# removes, and grafana is not a market-data service — so the two service lists
# are not symmetric and one start-and-stop variable would be wrong. Keep this
# list profile-free: the bring-up enables no profile, so a profiled service
# added here would be silently skipped there while the teardown still removed
# it.
#
# Six keyless **feeds** plus the **estimator**, which is a publisher rather
# than a feed: it polls no venue, reads both store tables and writes
# `fair_price`. It belongs in this variable anyway, and the reason is what the
# variable is for rather than what its members have in common — it is keyless,
# and both the bring-up and the teardown have to name it or its container
# survives into the next bring-up. Splitting it into a second variable would buy
# an accurate name and reintroduce exactly the lose-a-name failure the single
# list prevents.
#
# `orca` is keyless in the sense that matters here — it starts and records on
# the public RPC endpoint with no credential — but it also takes an optional
# keyed endpoint from the enclave, so `FX_UP` below names it as well.
KEYLESS_SERVICES = coinbase coinbase-ticker kraken erapi frankfurter orca \
	estimator
# Pyth is removal-only, and the asymmetry is the point: no target here starts
# it (it went keyed and is started deliberately once a key exists — see the
# `collectors-up` comment above), but `collectors-down` still removes it so a
# hand-started container is not left for the next bring-up to reuse. A single
# home for that profile's list, not a discovery mechanism: compose cannot
# enumerate a profile's members, so a service added to `pyth` still has to be
# added here.
PYTH_SERVICES = pyth
FX_COMPOSE = docker compose -f infra/localnet/docker-compose.yml --profile fx
# `--build` for the same reason as `collectors-up` above: without it these
# services keep whichever image another worktree last built.
#
# `orca` rides along without joining `KEYED_SERVICES`: re-upping it inside
# `op run` is what hands it `HELIUS_RPC_URL`, and compose recreates it only
# when that value changes its config. It stays out of the probe and the banner
# because a keyed failure costs it nothing — it is already recording on the
# public endpoint from the keyless bring-up.
FX_UP = $(FX_COMPOSE) up -d --build --quiet-pull postgres migrate \
	$(KEYED_SERVICES) orca
# A keyed bring-up that does not happen is LOUD, and it does not abort the
# run. Loud because the failure is otherwise invisible in exactly the way that
# matters: the keyless feeds are up, Grafana is green, and the three keyed
# venues quietly record nothing — the same no-data-reads-as-healthy trap the
# dashboards have. A one-line notice scrolls past under a compose build; a
# banner does not.
#
# Non-fatal because this is now the default bring-up and sits on the `demo`
# path: a 1Password hiccup should cost the keyed venues, not the whole stack.
# The keyless six are unaffected by anything that goes wrong here, so the
# useful thing to do is start them, say plainly what is missing, and continue.
# The alternative — exit non-zero on a bad `op://` reference, treating it as
# the config bug it usually is — was the road not taken; it would have made
# `make demo` fail on a credential problem that has nothing to do with the
# demo.
#
# Two failure modes route through the banner: no enclave file at all, and a
# keyed bring-up that exits non-zero — `op` missing or signed out, a bad
# reference, a wrong account, or the compose build itself failing. `op run`
# exits with its CHILD's status, so the reason names the symptom rather than
# diagnosing a cause it cannot actually distinguish; the underlying error
# prints immediately above the banner.
#
# A third mode routes through it as well, and it is the one that needed a
# probe rather than a return code. `docker compose up -d` returns as soon as
# the containers START, and the compose file passes each credential as
# `${VAR:-}` rather than the required form — so an enclave that resolves
# while MISSING one of the three references satisfies `op run`, starts that
# collector, and the collector names the variable it wanted and dies. The
# bring-up exits 0, the other two record normally, and Grafana stays green.
# `KEYED_PROBE` below is what sees it.
#
# That `${VAR:-}` is not an unforced choice: the explorer-image workflow runs
# `docker compose config` over this file with no environment at all, and the
# required form fails that parse for every service (docker-compose.yml, the
# alphavantage comment). So the fix is not to tighten it — it is to look at
# the containers again once they have had a moment to fall over.
#
# `KEYED_PROBE` is now a SECOND reason that form cannot change: its `ps -q`
# calls run outside `op run`, so they parse this file with none of the enclave
# values set. The required form would fail there too, on every bring-up.
#
# `--wait` was the other candidate and is still not adopted, because it
# answers a weaker question. It was measured to exit 0 here despite the
# one-shot `migrate`, which `depends_on: service_completed_successfully`
# covers, so the obstacle is not that one: no collector here declares a
# healthcheck, so `--wait` returns the moment each service is *running* —
# which is exactly the state a container about to die of a missing credential
# is already in — and `restart: unless-stopped` then keeps a crash-looping
# container reading as running for as long as it loops. An unbounded `--wait`
# would also hang `make demo` rather than warn it. Adopting it would still
# want a `--wait-timeout`, a restart-count check, and its own verification —
# which is `KEYED_PROBE` plus a flag, so the flag buys nothing.
#
# `KEYED_WARN` is not self-contained: it reads a `reason` and an `affected`
# shell variable that its caller must set in the same shell. `KEYED_UP` below
# is that caller. The two are set differently, and the asymmetry is
# deliberate: `reason` is set by each branch that warns, because each has its
# own; `affected` is defaulted once to all three venues and overridden only on
# the probe branch, which is the only one that can narrow it.
# `demo` passes `KEYED_PAUSE=1`, which holds the terminal after the banner
# until the operator acknowledges it. That target is the whole reason the
# banner has to be loud and the only place it is not: `demo` opens a Grafana
# tab on the next line — taking window focus — and the TUI takes the
# alternate screen on the line after, so the warning is behind the Grafana
# tab within a second of printing and does not resurface until quit.
# Every other caller prints and carries on.
#
# Gated on stdin being a tty as well, so a script, a CI job or a backgrounded
# run never blocks on a prompt nobody is there to answer.
KEYED_PAUSE =
KEYED_WARN = printf '\n%s\n%s\n%s\n%s\n%s\n\n' \
	'=====================================================================' \
	'  WARNING — keyed recording is INCOMPLETE.' \
	"  Reason: $$reason" \
	"  Recording nothing: $$affected" \
	'====================================================================='; \
	if [ -n '$(KEYED_PAUSE)' ] && [ -t 0 ]; then \
	printf '  press enter to continue… '; read -r _; printf '\n'; fi
# The bounded liveness probe, run after a bring-up that exited 0. It sets
# `dead` to a space-separated list of the services that did not stay up across
# the window, and leaves it empty when all three did — so it is not
# self-contained either, and `KEYED_UP` below reads that variable in the same
# shell.
#
# Note what that does and does not say. The probe reads liveness, not
# recording: a collector holding a WRONG credential rather than a missing one
# starts, stays up, 401s every poll, and reads clean here. The banner it feeds
# is honest about the same distance (see the enclave example file) — this
# closes the started-then-died hole, not the records-nothing-while-up one,
# which is what the dashboards' staleness bounds are for.
#
# It samples the restart counts, waits, then looks again, and a service fails
# on either of two conditions: its status is not `running` (dead, or inside a
# restart backoff), or its restart count MOVED during the window. It has to
# be the delta rather than the count itself, and this is the subtle part: a
# `restart: unless-stopped` collector that died once weeks ago and recovered
# carries a non-zero count for the rest of the container's life, and
# `collectors-up` is idempotent, so a re-run that changes nothing leaves that
# container — and its count — exactly as it found it. Reading the count as
# an absolute would warn about a healthy venue on every bring-up from then
# on, and a banner that cries wolf on the demo path is worse than no banner.
#
# The status is read only from the SECOND sample, deliberately. Reading it
# from the first would race the start: `up -d` can return with a container
# still `created` for a few milliseconds, which is indistinguishable from a
# start that failed.
#
# The restart count is immune to that race, but only because both samples
# resolve the container with `ps -aq` rather than `ps -q`. Plain `ps -q`
# lists RUNNING containers only, so it would hand the first sample an empty
# id for a container still `created` — the count would come back empty, fail
# to match the `svc:0` the second sample reads, and flag a perfectly healthy
# service. The `-a` is what makes the two samples comparable; it is not
# tidiness.
#
# It waits before looking rather than polling, because the question is
# whether the services are STILL up, and that has no early answer: a pass has
# to spend the whole window. There is no early exit on failure either, and
# deliberately — the window is short enough that another round trip through
# `docker` would cost more than it saves.
#
# Keep the window short. It sits on the `demo` path, where a few seconds are
# noise beside the `--build` cache check, and lengthening it buys little: a
# collector that cannot resolve its credential dies within a second of
# starting and Docker restarts it after 100ms, doubling — so several restarts
# land inside a 5s window, while the failure this is aimed at needs only one.
# What the window does NOT cover is a collector that runs for a minute and
# then dies; that is a live-monitoring question, and the dashboards' staleness
# bounds are what answer it (docs/dashboards.md).
#
# A service with no container at all reads as failed too, via the status
# check — `docker inspect` on an empty id says nothing and is silenced,
# because compose has already printed whatever went wrong.
KEYED_PROBE_SECONDS = 5
KEYED_PROBE = dead=''; before=''; \
	for svc in $(KEYED_SERVICES); do \
	cid="$$($(FX_COMPOSE) ps -aq "$$svc")"; \
	before="$$before $$svc:$$(docker inspect -f '{{.RestartCount}}' \
	"$$cid" 2>/dev/null)"; \
	done; \
	sleep $(KEYED_PROBE_SECONDS); \
	for svc in $(KEYED_SERVICES); do \
	cid="$$($(FX_COMPOSE) ps -aq "$$svc")"; \
	status="$$(docker inspect -f '{{.State.Status}}' "$$cid" 2>/dev/null)"; \
	restarts="$$(docker inspect -f '{{.RestartCount}}' "$$cid" 2>/dev/null)"; \
	unchanged=''; \
	case " $$before " in *" $$svc:$$restarts "*) unchanged=y;; esac; \
	if [ "$$status" != 'running' ] || [ -z "$$unchanged" ]; then \
	if [ -z "$$dead" ]; then dead="$$svc"; else dead="$$dead $$svc"; fi; fi; \
	done
KEYED_UP = affected='OANDA, Twelve Data and Alpha Vantage'; \
	if [ ! -f "$(FX_ENV)" ]; then \
	reason='no $(FX_ENV) (cp its .example)'; $(KEYED_WARN); \
	elif ! op run $(OP_ACCT) --env-file=$(FX_ENV) -- $(FX_UP); then \
	reason='the keyed bring-up failed (see the error above)'; $(KEYED_WARN); \
	else $(KEYED_PROBE); \
	if [ -n "$$dead" ]; then affected="$$dead"; \
	reason="started, then stopped or restarted — try: \
	$(FX_COMPOSE) logs $$dead"; \
	$(KEYED_WARN); fi; fi

# Localnet bot stack: the maker bot (infra/localnet). It signs with the repo
# keys/ keypairs and reaches the host-run validator at
# host.docker.internal:8899. Needs a running validator with the market
# bootstrapped and seeded (the tui control plane). First run builds the Rust
# image (slow); later runs reuse the cargo-chef dependency cache. The taker is
# opt-in (`taker-up`), never started here — the demo market stays quiet until
# an operator asks for organic flow.
.PHONY: bots-up
bots-up: check-docker
	docker compose -f infra/localnet/docker-compose.yml \
		up -d --quiet-pull maker-bot || $(BUILD_HINT)
.PHONY: bots-down
bots-down: check-docker
	docker compose -f infra/localnet/docker-compose.yml \
		rm -sf maker-bot taker-bot

# Opt-in localnet flow: start / stop the benign stochastic taker so the seeded
# books move and the maker takes fills. Off by default (gated behind the compose
# `taker` profile); flip it on for a walkthrough, off to leave the market quiet.
.PHONY: taker-up
taker-up: check-docker
	docker compose -f infra/localnet/docker-compose.yml \
		--profile taker up -d --quiet-pull taker-bot || $(BUILD_HINT)
.PHONY: taker-down
taker-down: check-docker
	docker compose -f infra/localnet/docker-compose.yml \
		rm -sf taker-bot

# === Repo tooling ===

# Run the lint hook set over every file in the working tree. Note this is NOT
# `pre-commit run --all-files`: that enumerates files with `git ls-files`, so a
# new file that has never been `git add`ed is invisible to every hook and the
# run passes without opening it — while CI, whose checkout has the file
# committed and therefore tracked, fails on it. The tool builds the file list as
# tracked + untracked-but-not-ignored, making the local set a superset of CI's.
# The rationale in full (including why the chunked cspell batches in the output
# are not the culprit) is in the tool's module docstring — read it before
# swapping this back to `--all-files`. Pass a single hook after `--`, e.g.
# `python3 .claude/tools/lint_paths.py -- cspell`.
.PHONY: lint
lint:
	python3 .claude/tools/lint_paths.py

# The iteration form: the same hooks over this branch's changed files only (the
# merge-base diff with origin/main, plus untracked), with clippy and rustdoc
# scoped to the crates those files belong to (`.claude/tools/cargo_scope.py`).
# `make lint` above and CI stay the full sweep and the source of truth: a public
# API change that breaks a dependent crate is not seen here, and the merge
# queue's full run catches it (`docs/ci.md` -> "Local lint versus CI").
.PHONY: lint-abridged
lint-abridged:
	python3 .claude/tools/lint_paths.py --changed

# Check the root .dockerignore still bounds the Docker build context. Every
# Rust service in infra/localnet/docker-compose.yml builds with `context:
# '../..'` and `COPY . .`, so without that file each build ships the whole
# checkout to the daemon. Both figures below are the base checkout: 90.9 GB
# across 868,258 files without this file, 7.0 MB across 630 with it. (A
# worktree measures a few files more or fewer — it carries different
# untracked paths — so pin a quoted count to one checkout before comparing.)
# Run by the `docker-context` pre-commit
# hook too, so `make lint` covers it; this target is for looking at the number
# directly. `ARGS=--measure` reports the size and which trees were pruned.
.PHONY: docker-context
docker-context:
	python3 .claude/tools/docker_context.py $(ARGS)

# Check every Rust image still resolves the pinned toolchain in a layer keyed
# only on rust-toolchain.toml, ahead of any source COPY, with every Rust stage
# descending from it. Run by the `dockerfile-stages` pre-commit hook too, so
# `make lint` covers it; this target is for looking at the graph directly.
# `ARGS=--show` prints each stage, which of them build Rust, and where each one
# inherits the pin from.
.PHONY: dockerfile-stages
dockerfile-stages:
	python3 .claude/tools/dockerfile_stages.py $(ARGS)

# Hard byte caps on what every session carries: skill entry files, skill
# descriptions and CLAUDE.md, with no exceptions, and the bounded docs read by
# pointer, frozen over the cap only in the closed cfg/doc-size-baseline.json.
# Run by the `skill-size` pre-commit hook too, so `make lint` (and CI) covers
# it. `ARGS=--report` ranks the skills, siblings included, then the bounded
# files; `ARGS=--utilization` lists every subject's percent of its cap;
# `ARGS=--write` ratchets the doc baseline down.
.PHONY: skill-size
skill-size:
	python3 .claude/tools/skill_size.py $(ARGS)

# Report committed guard hooks that no settings file wires. A script under
# .claude/hooks/ does nothing until a PreToolUse entry points at it, and the
# wiring is deliberately uncommitted (both settings files are git-ignored), so
# a guard can sit committed and inert indefinitely — as two of three did until
# 2026-08-14. CI cannot check this: it has no settings to inspect, which is why
# it is a make target run by hand from the base repo instead (the upkeep pass
# calls the same tool daily). Reports
# only; wiring a guard is the operator's call. Exits 0 clean / 1 unwired /
# 2 if the scan itself could not run.
.PHONY: hook-wiring
hook-wiring:
	python3 .claude/tools/hook_wiring.py $(ARGS)

# The model-free development-session upkeep pass, from the base repo root:
# fast-forward, CLI upgrade, board-gated worktree/branch/notification cleanup,
# the settings and memory checks, and the purge dry-run. Destructive steps
# only dry-run; the report replaces one heading of the Planning document.
# ARGS=--no-doc skips that write, ARGS=--json prints the structured result.
.PHONY: upkeep
upkeep:
	python3 .claude/tools/upkeep.py run $(ARGS)

# Check that every rendered region in a skill file still matches its single
# source under .claude/shared/. Changing a shared convention otherwise means
# editing every skill that restates it and remembering to look — a hand-sync
# tax paid on every meta batch, and one batch updated the same rule in three
# separate files. Unlike `hook-wiring` this IS checkable in CI: it reads only
# committed files. Exits 0 in sync / 1 stale (run `render-skills` and commit) /
# 2 on a malformed or dangling marker.
.PHONY: render-check
render-check:
	python3 .claude/tools/render_skills.py --check

# Check the dev config manifest against the getter calls and the committed
# template (also a lint hook, so CI enforces it). Exits 0 in sync / 1 drift /
# 2 on a malformed manifest. `check --live` instead reads the base checkout's
# dev.toml and the shell profile.
.PHONY: dev-config-check
dev-config-check:
	python3 .claude/tools/dev_config.py check

# Refill every rendered region from its source, in place.
.PHONY: render-skills
render-skills:
	python3 .claude/tools/render_skills.py --write

# Mirror every Grafana dashboard query into market-data/grafana/sql/, so a
# change to a panel's SQL shows up as a one-line diff instead of a
# one-character edit inside a 1,500-character JSON string. The JSON stays the
# source of truth; this only reads it. Regenerate and commit the result
# alongside any dashboard change.
.PHONY: dashboard-sql
dashboard-sql:
	python3 .claude/tools/dashboard_sql.py extract

# Fail if the mirror has drifted from the dashboards. Reads only committed
# files, so it runs in CI (like `render-check`, and unlike `hook-wiring`).
# Also enforces two guards that Grafana itself fails silently on: a nested
# paren inside a macro argument (Grafana truncates it at the first closing
# paren and the query never interpolates), and a `:regex`-formatted template
# variable inside a single-quoted SQL literal (the regex formatter does not
# escape quotes).
.PHONY: dashboard-sql-check
dashboard-sql-check:
	python3 .claude/tools/dashboard_sql.py check

# Lint the extracted SQL as Postgres, after substituting the Grafana macros and
# template variables for typed stand-ins. Deliberately narrow — see
# cfg/sqlfluff-dashboards.cfg for why the full rule set is wrong (and unsafe)
# for SQL whose column names Grafana dictates. Needs sqlfluff IMPORTABLE by the
# invoking interpreter (the tool runs `sys.executable -m sqlfluff`), not merely
# an executable on PATH — without it the run fails with "No module named
# sqlfluff", which reads like a lint finding. The pre-commit hook installs it
# into its own env, so prefer `make lint` locally.
.PHONY: dashboard-sql-lint
dashboard-sql-lint:
	python3 .claude/tools/dashboard_sql.py lint

# Account for where a session's tokens went (the deterministic core of the
# session-metrics skill). A stdlib-only Python skill-tool under .claude/tools/
# (not a Cargo workspace member — see CLAUDE.md "Skill tooling"). Resolves the
# transcript itself from the Claude home (CLAUDE_CONFIG_DIR or ~/.claude) and
# the working-directory project slug, reads it in its own process, and prints
# a compact ranked-sink summary. Pass the session id:
# `make session-metrics SESSION=<uuid>` (add ARGS=--json for JSON).
.PHONY: session-metrics
session-metrics:
	python3 .claude/tools/session_metrics.py --session-id $(SESSION) $(ARGS)

# Measure the merge-queue critical path, per-job durations and failed entries
# from GitHub Actions run data (see docs/ci.md § 4). Reads through an
# authenticated `gh`. Pass flags via ARGS,
# e.g. `make ci-metrics ARGS='--days 14 --cache /tmp/ci.json --steps Tests'`.
.PHONY: ci-metrics
ci-metrics:
	python3 .claude/tools/ci_metrics.py $(ARGS)

# The interpreter the tools suites run under. The tools are stdlib-only, but
# `test_dashboard_sql` cross-checks its stdlib YAML reader against PyYAML;
# without it the check fails under `CI` and skips elsewhere. Where `uv` is
# installed it supplies PyYAML to the same `python3` in a cached ephemeral
# environment, so a Homebrew Python (externally managed, no PyYAML) still runs
# the check; CI has no `uv`, and its `python3` gets PyYAML with `pre-commit`,
# so CI takes the plain fallback.
TOOLS_PY_UV := uv run --quiet --no-project --with pyyaml \
	--python $(shell command -v python3) python
TOOLS_PY := $(if $(shell command -v uv),$(TOOLS_PY_UV),python3)

# Dependency advisories: `cargo audit` (built at a pinned version on first use;
# the unattended upkeep pass never installs), `pnpm audit --prod` and GitHub's
# advisory database over the pinned actions, ranked by severity with the top
# five shown; `ARGS=--full` lists every one. Standing exceptions live in
# cfg/audit.toml, cfg/pnpm-audit.toml and cfg/actions-audit.toml, one reason
# and expiry per id. Deliberately no CI gate:
# the Solana crate graph carries standing unfixable RustSec warnings. The daily
# upkeep pass prints its one-line summary with the delta since the last run.
.PHONY: deps-audit
deps-audit:
	python3 .claude/tools/deps_audit.py --install $(ARGS)

# Run every Python skill-tool's unit tests (stdlib `unittest`; PyYAML for one
# cross-check, above). Covers the `.claude/tools/` skill helpers (tests under
# `.claude/tools/tests/`), the Python under `.claude/scripts/` (the iTerm
# tab-ordering logic), the `keys/` vanity-key grinder, the
# `programs/dropset/release/` artifact recorder and the workflow scripts under
# `.github/scripts/` (the `prod` move and target, the node version check). The
# tools tests import their modules bare (`import firm_core`), so discovery
# runs with the tests dir as start and the tool home as top-level (`-t`) to
# keep those imports resolving. Run in CI's lint job.
#
# `.claude/hooks` is deliberately NOT a discovery root — the guards are hook
# entry points, not unittest modules. Their in-file case tables (150+ cases
# across four parsers) reach this target through
# `.claude/tools/tests/test_hook_self_tests.py`, which shells each guard's
# `--self-test`. Before that they ran only when a human typed the flag by hand,
# which left the most security-sensitive files here the least covered.
#
# One sub-target per tree, run under `-k`: a single recipe stops at the first
# failing discover, so a red tools tree hid whether the later trees passed at
# all, and they reached CI never having run locally. The target still exits
# non-zero when any tree fails. `-j1` keeps the trees sequential under a
# caller's `-j`: concurrent suites interleave their output and add the load
# the timing-sensitive cases are bounded against.
#
# Each unittest run goes through `run_quiet.py` (`TOOLS_QUIET`): a green tree
# prints one line, a red one its failing tests and the log's tail, with the
# exit status kept. Sessions ran these bare, and every red run put its raw
# tracebacks into context. `VERBOSE=1` prints the runner's own output instead,
# and so does CI (`CI` set): a CI run's temp log is never uploaded, so a quiet
# failure there would lose its tracebacks.
# The leading `@` keeps make from echoing the recipe, which would cost three
# more lines than the result itself.
TOOLS_QUIET = $(if $(VERBOSE)$(CI),,@python3 .claude/tools/run_quiet.py \
	--label '$@$(if $(T), $(T))' --)
# A bare run takes one of the machine-wide gate slots (`gate_slots.py`), so it
# waits asleep while `gate.slots` heavy runs are in progress; one nested
# in the merge gate inherits the gate's slot, and CI takes none.
GATE_SLOT = $(if $(CI),,python3 .claude/tools/gate_slots.py run --)
.PHONY: tools-tests
tools-tests:
	$(if $(VERBOSE)$(CI),,@)$(GATE_SLOT) $(MAKE) --no-print-directory -j1 -k \
		tools-tests-tools tools-tests-scripts \
		tools-tests-keys tools-tests-release tools-tests-github

.PHONY: tools-tests-tools
tools-tests-tools:
	$(TOOLS_QUIET) $(TOOLS_PY) -m unittest discover \
		-s .claude/tools/tests -t .claude/tools -p 'test_*.py'

.PHONY: tools-tests-scripts
tools-tests-scripts:
	$(TOOLS_QUIET) $(TOOLS_PY) -m unittest discover \
		-s .claude/scripts -p 'test_*.py'

.PHONY: tools-tests-keys
tools-tests-keys:
	$(TOOLS_QUIET) $(TOOLS_PY) -m unittest discover -s keys -p 'test_*.py'

.PHONY: tools-tests-release
tools-tests-release:
	$(TOOLS_QUIET) $(TOOLS_PY) -m unittest discover \
		-s programs/dropset/release -p 'test_*.py'

.PHONY: tools-tests-github
tools-tests-github:
	$(TOOLS_QUIET) $(TOOLS_PY) -m unittest discover \
		-s .github/scripts -p 'test_*.py'

# The `Dropset node version` check for the current branch against main's tip:
# the required context's local run (cfg/ci-mirror.json). `--offline` skips the
# staging wall, which reads the PR's staging record over the API; CI holds it
# (docs/ci.md, "10. The node version check").
.PHONY: node-version-check
node-version-check:
	python3 .github/scripts/node_version_check.py \
		--base origin/main --head HEAD --offline

# Run ONE test module from any of the tools-tests trees — the inner-loop form
# after an edit; `make tools-tests` stays the checkpoint run. `T` is the
# module (`T=test_session_metrics`, `.py` optional); a directory prefix
# (`T=keys/test_x`) pins the tree, else the first tree holding it wins.
# `K` optionally narrows to matching test names (`unittest -k`); quiet like
# `tools-tests`, `VERBOSE=1` for the raw output. Resolves the
# module's tree and its `-s` / `-t` pair, the part a hand-typed
# `python3 -m unittest <path>` gets wrong ("Empty module name", "No module
# named tests").
TOOLS_TEST_DIRS := .claude/tools/tests .claude/scripts keys \
	programs/dropset/release .github/scripts
TOOLS_TEST_NAME = $(basename $(notdir $(T))).py
TOOLS_TEST_PIN = $(patsubst %/,%,$(filter-out ./,$(dir $(patsubst ./%,%,$(T)))))
TOOLS_TEST_FILE = $(firstword $(wildcard $(addsuffix /$(TOOLS_TEST_NAME), \
	$(or $(TOOLS_TEST_PIN),$(TOOLS_TEST_DIRS)))))
TOOLS_TEST_DIR = $(patsubst %/,%,$(dir $(TOOLS_TEST_FILE)))
.PHONY: tools-test
tools-test:
	$(if $(T),,$(error usage: make tools-test T=test_<module> [K=<filter>]))
	$(if $(TOOLS_TEST_FILE),,$(error no $(TOOLS_TEST_NAME) in a tools tree))
	$(TOOLS_QUIET) $(TOOLS_PY) -m unittest discover -s $(TOOLS_TEST_DIR) \
		$(if $(filter .claude/tools/tests,$(TOOLS_TEST_DIR)),-t .claude/tools) \
		-p $(TOOLS_TEST_NAME) $(if $(K),-k '$(K)')

# The stable crates.io anchor-cli, at the exact ANCHOR_CLI_VERSION. How it
# relates to the program crate's anchor-lang pin: interface.md § SDK, CI
# discipline.
.PHONY: install-anchor
install-anchor:
	CARGO_PROFILE_RELEASE_LTO=off cargo install anchor-cli \
		--version $(ANCHOR_CLI_VERSION) --locked --force
