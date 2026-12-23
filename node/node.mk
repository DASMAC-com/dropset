# The node's targets, pulled into the root Makefile with `include` (never
# `-include`, so a missing file fails the run); every target here runs from the
# repo root as `make <target>`. A file of its own so the node's line of work
# does not edit the root Makefile; unlike the agent targets it stays
# code-relevant to the test workflow. Named `.mk`, not Makefile, so a make run
# in node/ never picks it up and builds against the wrong directory.

# The `Dropset node version` check for the current branch against main's tip:
# the required context's local run (cfg/ci-mirror.json). `--offline` skips the
# staging wall, which reads the PR's staging record over the API; CI holds it
# (docs/ci/node-and-releases.md, "10. The node version check").
.PHONY: node-version-check
node-version-check:
	python3 .github/scripts/node_version_check.py \
		--base origin/main --head HEAD --offline

# The node's own tests, filtered: `make node-test F='name_a name_b'`.
# `dropset-node` is binary-only, so `--lib` fails and `cargo test` takes one
# filter before `--`; this target runs `--bins` and hands every name in `F` to
# the test harness, which keeps a test matching any of them. A green run
# prints one line and a red one its failures, through `run_quiet.py`
# (`VERBOSE=1` or `CI` prints the runner's own output).
.PHONY: node-test
node-test:
	$(if $(VERBOSE)$(CI),,@python3 .claude/tools/run_quiet.py \
		--label 'node-test$(if $(F), $(F))' --) \
		cargo test -p dropset-node --bins -- $(F)

# The node's full load run: 8 venues over 40 markets at 500 updates a second
# for a minute, then 5,000 a second for 10 seconds, through the real
# supervisor, store, queue and writer into a counting sink (docs/node/
# manifest.md, "The load counters"). Ignored by plain `cargo test`, which
# runs only its 2-second pass, and left out of `make test-postgres`'s
# `--run-ignored all`; built in release, for a quiet machine.
.PHONY: node-load-test
node-load-test:
	cargo test -p dropset-node --release --bin dropset-node load_test:: \
		-- --ignored --nocapture
