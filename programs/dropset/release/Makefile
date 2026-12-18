# The mainnet publication build, run INSIDE the build image only (Dockerfile
# beside this file), never on a host. `make program-mainnet` exports one named
# commit, mounts it at /build and runs
#
#   make -f programs/dropset/release/Makefile mainnet COMMIT=<sha> IMAGE=<id>
#
# from there, with an environment it sets itself (container_build.py). The
# recipe is `program-mainnet`'s from before the container: `anchor build
# --no-idl -- --features mainnet` through sbf_build.py, then
# record_artifact.py. Every target is phony and the export carries no target/,
# so every run is a full build into an empty target directory.

COMMIT ?=
IMAGE ?=

export SBF_OUT_PATH := $(CURDIR)/target/deploy

.PHONY: mainnet
mainnet: build
	python3 programs/dropset/release/record_artifact.py \
		--commit '$(COMMIT)' --image '$(IMAGE)' --lockfile Cargo.lock \
		target/deploy/dropset_mainnet.so

# The artifact is MOVED to dropset_mainnet.so, the name the host copies out.
.PHONY: build
build: deps keypair
	CARGO_NET_OFFLINE=true python3 programs/dropset/release/sbf_build.py -- \
		anchor build --no-idl -- --features mainnet
	mv target/deploy/dropset.so target/deploy/dropset_mainnet.so

# Fetch every dependency with the lockfile enforced: `--locked` fails rather
# than rewrite Cargo.lock. The build itself then runs offline, so it can only
# use what the lockfile named.
.PHONY: deps
deps:
	test -z "$$(ls -A target 2>/dev/null)" \
		|| { echo "release build: target/ is not empty"; exit 1; }
	cargo fetch --locked

# Anchor's build-time id check reads the keypair from target/deploy/; as
# `program-keypair` does, from the committed keys/AAAA.json.
.PHONY: keypair
keypair:
	mkdir -p target/deploy
	cp keys/AAAA.json target/deploy/dropset-keypair.json
