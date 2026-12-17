# The node's targets, pulled into the root Makefile with `include` (never
# `-include`, so a missing file fails the run); every target here runs from the
# repo root as `make <target>`. A file of its own so the node's line of work
# does not edit the root Makefile; unlike the agent targets it stays
# code-relevant to the test workflow. Named `.mk`, not Makefile, so a make run
# in node/ never picks it up and builds against the wrong directory.

# The `Dropset node version` check for the current branch against main's tip:
# the required context's local run (cfg/ci-mirror.json). `--offline` skips the
# staging wall, which reads the PR's staging record over the API; CI holds it
# (docs/ci.md, "10. The node version check").
.PHONY: node-version-check
node-version-check:
	python3 .github/scripts/node_version_check.py \
		--base origin/main --head HEAD --offline
