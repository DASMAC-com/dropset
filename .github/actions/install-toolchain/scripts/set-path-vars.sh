#!/bin/sh
set -e

# The toolchain cache key, built here rather than inline in the action so the
# restore and save steps read one definition: an entry saved under a key the
# next run doesn't look up is a silent, permanent cache miss.
PLATFORM="${RUNNER_OS}-${RUNNER_ARCH}"
KEY="toolchain-solana-${SOLANA_VERSION}-anchor-${ANCHOR_VERSION}"
KEY="${KEY}-platform-tools-${PLATFORM_TOOLS_VERSION}-sbf-${SBF_VERSION}"
echo "TOOLCHAIN_CACHE_KEY=${KEY}-${PLATFORM}" >>"$GITHUB_ENV"

# Solana release bin (solana, solana-test-validator; Agave 4.4.2 also bundles
# a cargo-build-sbf the crates.io one must shadow, 4.5.0 none).
SOLANA_RELEASE="$HOME/.local/share/solana/install/active_release/bin"
echo "$SOLANA_RELEASE" >>"$GITHUB_PATH"

# A later GITHUB_PATH entry is searched first, so ~/.cargo/bin's crates.io
# cargo-build-sbf wins over any bundled copy above.
echo "$HOME/.cargo/bin" >>"$GITHUB_PATH"
