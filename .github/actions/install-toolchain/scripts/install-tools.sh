#!/bin/sh
set -e

SOLANA_VERSION="$1"
ANCHOR_VERSION="$2"
PLATFORM_TOOLS_VERSION="$3"
SBF_VERSION="$4"

# Install Solana toolchain (solana-cli and solana-test-validator).
sh -c "$(curl -sSfL "https://release.anza.xyz/${SOLANA_VERSION}/install")"

# Install the SBF builder from crates.io at its exact pin, as Anza directs,
# rather than relying on any copy in the Agave bundle (4.4.2 ships one, 4.5.0
# none). It lands in ~/.cargo/bin, which set-path-vars.sh puts ahead of the
# bundle's bin dir, so it shadows a bundled copy; `make check-sbf` proves
# which one wins.
cargo install cargo-build-sbf --version "$SBF_VERSION" --locked --force

# Install the platform-tools release the pinned anchor-cli builds with, which
# need not be this cargo-build-sbf's own default. Installed here, before the
# cache save, so the entry carries it; otherwise every `anchor build` would
# download it afresh. Not `--install-only`: at 4.6.0 that always resolves the
# release through the unauthenticated GitHub REST API, which a shared runner's
# rate limit fails ("Failed to parse Github response"). Building the probe
# crate installs it through the build path's plain release download instead.
: "${SBF_PROBE_MANIFEST:?set by the action's Install tools step}"
CARGO_TARGET_DIR="${RUNNER_TEMP}/sbf-toolchain-probe" cargo-build-sbf \
	--manifest-path "$SBF_PROBE_MANIFEST" \
	--tools-version "$PLATFORM_TOOLS_VERSION" \
	--sbf-out-dir "${RUNNER_TEMP}/sbf-toolchain-probe/deploy"

# Install the stable crates.io anchor-cli at its exact pin.
CARGO_PROFILE_RELEASE_LTO=off cargo install anchor-cli \
	--version "$ANCHOR_VERSION" --locked --force
