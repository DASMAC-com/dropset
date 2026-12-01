#!/bin/sh
set -e

SOLANA_VERSION="$1"
ANCHOR_VERSION="$2"
PLATFORM_TOOLS_VERSION="$3"
SBF_VERSION="$4"

# Install Solana toolchain (solana-cli and solana-test-validator).
sh -c "$(curl -sSfL "https://release.anza.xyz/${SOLANA_VERSION}/install")"

# Install the SBF builder from crates.io at its exact pin, as Anza now
# directs, rather than relying on the copy in the Agave bundle. It lands in
# ~/.cargo/bin, which set-path-vars.sh puts ahead of the bundle's bin dir,
# so its copy shadows the bundle's; `make check-sbf` proves which one wins.
cargo install cargo-build-sbf --version "$SBF_VERSION" --locked --force

# Install the platform-tools release the pinned anchor-cli builds with, which
# need not be this cargo-build-sbf's own default. Installed here, before the
# cache save, so the entry carries it; otherwise every `anchor build` would
# download it afresh.
cargo-build-sbf --install-only --tools-version "$PLATFORM_TOOLS_VERSION"

# Install the stable crates.io anchor-cli at its exact pin.
CARGO_PROFILE_RELEASE_LTO=off cargo install anchor-cli \
	--version "$ANCHOR_VERSION" --locked --force
