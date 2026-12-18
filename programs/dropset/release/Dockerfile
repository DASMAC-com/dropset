# syntax=docker/dockerfile:1
# The mainnet publication build's image: the tools at exact versions, never
# source. `make program-image` builds it; `make program-mainnet` runs a clean
# export of one named commit in it (docs/program-build.md § The mainnet
# artifact). Every other program build stays native.
#
# Always Linux x86-64 (`--platform linux/amd64` at build and run), so an Apple
# silicon machine runs it under emulation and every machine runs one compiler.
# The context is the repo root, cut to `rust-toolchain.toml` alone by the
# `Dockerfile.dockerignore` beside this file.
#
# The base is pinned by the digest of its multi-arch index, as in
# node/Dockerfile; its major-only tag is the rustup bootstrap, since
# `rust-toolchain.toml` is the one compiler pin
# (`.claude/tools/dockerfile_stages.py` refuses a second).

FROM rust:1-bookworm@sha256:e8e9a26557403bec5a37ba8b0c3f57ec0992f984ade7dee820071ab418a86b85 AS tools
WORKDIR /toolchain
COPY rust-toolchain.toml ./
RUN rustup toolchain install

# Both builders from crates.io at exact versions, each with its own published
# Cargo.lock (`--locked`). The anchor-cli install's LTO override matches
# `make install-anchor`.
RUN CARGO_PROFILE_RELEASE_LTO=off cargo install anchor-cli \
        --version 1.2.2 --locked \
    && cargo install cargo-build-sbf --version 4.6.0 --locked \
    && rm -rf /usr/local/cargo/registry

# platform-tools (PT) v1.57, the release anchor-cli 1.2.2 passes on every
# build, downloaded once and checked against the sha256 written here (the
# stock installer checks none; the value matches GitHub's published asset
# digest). Unpacked where cargo-build-sbf looks, so its own download never
# runs.
ARG PT_URL=https://github.com/anza-xyz/platform-tools/releases/download/v1.57
ARG PT_SHA256=b0f7af104adf726fff2a6a09ea2eb2f2d2965c92295f4d7388c08d140e0c2b00
ARG PT_DIR=/root/.cache/solana/v1.57/platform-tools
SHELL ["/bin/bash", "-o", "pipefail", "-c"]
RUN curl -sSfL -o /tmp/pt.tar.bz2 \
        "$PT_URL/platform-tools-linux-x86_64.tar.bz2" \
    && echo "$PT_SHA256  /tmp/pt.tar.bz2" | sha256sum -c - \
    && mkdir -p "$PT_DIR" \
    && tar -xjf /tmp/pt.tar.bz2 -C "$PT_DIR" \
    && rm /tmp/pt.tar.bz2

# python3 runs the build-log scan and the artifact recorder; neither touches
# the program's bytes, so its version floats with the base's apt sources.
# hadolint ignore=DL3008
RUN apt-get update \
    && apt-get install -y --no-install-recommends python3 \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /build
