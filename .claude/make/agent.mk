# The agent-tooling targets: the size, wiring, render and config checks, the
# startup and metrics runs, and the Python tools suites. Pulled into the root
# Makefile with `include` (never `-include`, so a missing file fails the run);
# every target here runs from the repo root as `make <target>`. A file under
# .claude/ so an edit here is not code-relevant to the test workflow's Detect
# changes filter, which excludes that tree: no Rust test can see these
# recipes. `agent_mk_check.py` (a lint hook) keeps that true, failing a line
# here that names cargo, anchor or nextest, or any name the root Makefile or
# another included file also defines: this file is included last, so its
# definition would win. Every variable this file assigns starts with `TOOLS_`
# or `tools_`, and nothing here runs at parse time but a `command -v` probe.
# Named `.mk`, not Makefile, so no make run in this directory picks it up.

# Hard byte caps on what every session carries: skill entry files, skill
# descriptions and CLAUDE.md, and the bounded docs read by pointer, with no
# exceptions. Run by the `skill-size` pre-commit hook too, so `make lint` (and
# CI) covers it. `ARGS=--report` ranks the skills, siblings included, then the
# bounded files; `ARGS=--utilization` lists every subject's percent of its cap.
.PHONY: skill-size
skill-size:
	python3 .claude/tools/skill_size.py $(ARGS)

# Report committed guard hooks that no settings file wires. A script under
# .claude/hooks/ does nothing until a PreToolUse entry points at it, and the
# wiring is deliberately uncommitted (both settings files are git-ignored), so
# a guard can sit committed and inert indefinitely — as two of three did until
# 2026-08-14. CI cannot check this: it has no settings to inspect, which is why
# it is a make target run by hand from the base repo instead (the startup pass
# calls the same tool daily). Reports
# only; wiring a guard is the operator's call. Exits 0 clean / 1 unwired /
# 2 if the scan itself could not run.
.PHONY: hook-wiring
hook-wiring:
	python3 .claude/tools/hook_wiring.py $(ARGS)

# The model-free development-session startup pass, from the base repo root:
# fast-forward, CLI upgrade, board-gated worktree/branch/notification cleanup,
# the settings and memory checks, and the purge dry-run. Destructive steps
# only dry-run; the report replaces one heading of the Planning document.
# ARGS=--no-doc skips that write, ARGS=--json prints the structured result.
.PHONY: startup
startup:
	python3 .claude/tools/startup.py run $(ARGS)

# REMOVE-ALIAS(ENG-2989): the pre-rename target name, kept until no session
# launched before the rename is live.
.PHONY: upkeep
upkeep: startup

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
# 2 on a malformed manifest. `compare` instead reads the base checkout's
# dev.toml and the shell profile.
.PHONY: dev-config-check
dev-config-check:
	python3 .claude/tools/dev_config.py check

# Refill every rendered region from its source, in place.
.PHONY: render-skills
render-skills:
	python3 .claude/tools/render_skills.py --write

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
# from GitHub Actions run data (see docs/ci/toolchain-and-caches.md § 4). Reads
# through an authenticated `gh`. Pass flags via ARGS, e.g.
# `make ci-metrics ARGS='--days 14 --cache /tmp/ci.json --steps Tests'`.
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

# Run every Python tool's unit tests (stdlib `unittest`; PyYAML for one
# cross-check, above). Covers the `.claude/tools/` skill helpers (tests under
# `.claude/tools/tests/`), the Python under `.claude/scripts/` (the iTerm
# tab-ordering logic), the `keys/` vanity-key grinder, the
# `programs/dropset/release/` artifact recorder, the workflow scripts under
# `.github/scripts/` (the `prod` move and target, the node version check), the
# database render script under `infra/aws/sql/` and the Grafana dashboard SQL
# check under `market-data/grafana/tools/`, both product checks. The tools
# tests import their modules bare (`import firm_core`), so discovery runs with
# the tests dir as start and the tool home as top-level (`-t`) to keep those
# imports resolving. Run in CI's lint job.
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
# non-zero when any tree fails. The two slow trees (`.claude/tools/tests` and
# `.claude/scripts`, about 95% of the time) split into shards, every N-th test
# class each (`unittest_shard.py`). `TOOLS_JOBS` (default 1) is the `-j`:
# locally the shards run one after another, as the trees did, since
# concurrent suites add the load the timing-sensitive cases are bounded
# against and GNU make 3.81 (the macOS one) has no `--output-sync`. CI's
# `Lint (tools-tests)` step sets `TOOLS_JOBS=4` (the runner's vCPUs) and
# `MAKEFLAGS=--output-sync=target`, so each shard's output prints whole, and
# the one job, so the one required check, stays (`github-actions.md` →
# "Required status checks").
#
# Each unittest run goes through `run_quiet.py` (`TOOLS_QUIET`): a green run (a
# tree or a shard) prints one line, a red one its failing tests and the log's
# tail, with the exit status kept. Sessions ran these bare, and every red run
# put its raw tracebacks into context. `VERBOSE=1` prints the runner's own
# output instead, and so does CI (`CI` set): a CI run's temp log is never
# uploaded, so a quiet failure there would lose its tracebacks. The leading `@`
# keeps make from echoing the recipe, which would cost three more lines than the
# result itself.
TOOLS_QUIET = $(if $(VERBOSE)$(CI),,@python3 .claude/tools/run_quiet.py \
	--label '$@$(if $(T), $(T))' --)
# A bare run takes one of the machine-wide gate slots (`gate_slots.py`), so it
# waits asleep while `gate.slots` heavy runs are in progress; one nested
# in the merge gate inherits the gate's slot, and CI takes none.
TOOLS_GATE_SLOT = $(if $(CI),,python3 .claude/tools/gate_slots.py run \
	--label tools-tests --)
TOOLS_JOBS ?= 1
.PHONY: tools-tests
tools-tests:
	$(if $(VERBOSE)$(CI),,@)$(TOOLS_GATE_SLOT) $(MAKE) \
		--no-print-directory -j$(TOOLS_JOBS) -k tools-tests-scripts \
		tools-tests-tools tools-tests-keys tools-tests-release \
		tools-tests-github tools-tests-infra tools-tests-grafana

TOOLS_SHARD = $(TOOLS_QUIET) $(TOOLS_PY) .claude/tools/unittest_shard.py
TOOLS_SHARD_TOOLS = $(TOOLS_SHARD) -s .claude/tools/tests -t .claude/tools \
	-p 'test_*.py' --shard
TOOLS_SHARD_SCRIPTS = $(TOOLS_SHARD) -s .claude/scripts -p 'test_*.py' --shard

.PHONY: tools-tests-tools
tools-tests-tools: tools-tests-tools-0 tools-tests-tools-1 \
	tools-tests-tools-2 tools-tests-tools-3

.PHONY: tools-tests-tools-0
tools-tests-tools-0:
	$(TOOLS_SHARD_TOOLS) 0/4

.PHONY: tools-tests-tools-1
tools-tests-tools-1:
	$(TOOLS_SHARD_TOOLS) 1/4

.PHONY: tools-tests-tools-2
tools-tests-tools-2:
	$(TOOLS_SHARD_TOOLS) 2/4

.PHONY: tools-tests-tools-3
tools-tests-tools-3:
	$(TOOLS_SHARD_TOOLS) 3/4

.PHONY: tools-tests-scripts
tools-tests-scripts: tools-tests-scripts-0 tools-tests-scripts-1 \
	tools-tests-scripts-2

.PHONY: tools-tests-scripts-0
tools-tests-scripts-0:
	$(TOOLS_SHARD_SCRIPTS) 0/3

.PHONY: tools-tests-scripts-1
tools-tests-scripts-1:
	$(TOOLS_SHARD_SCRIPTS) 1/3

.PHONY: tools-tests-scripts-2
tools-tests-scripts-2:
	$(TOOLS_SHARD_SCRIPTS) 2/3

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

.PHONY: tools-tests-infra
tools-tests-infra:
	$(TOOLS_QUIET) $(TOOLS_PY) -m unittest discover \
		-s infra/aws/sql -p 'test_*.py'

.PHONY: tools-tests-grafana
tools-tests-grafana:
	$(TOOLS_QUIET) $(TOOLS_PY) -m unittest discover \
		-s market-data/grafana/tools -p 'test_*.py'

# Run test modules from one of the tools-tests trees — the inner-loop form
# after an edit; `make tools-tests` stays the checkpoint run. `T` is the
# module (`T=test_session_metrics`, `.py` optional) or a space- or
# comma-separated list of them (`T=test_a,test_b`, one discover run, one
# tree); a directory prefix (`T=keys/test_x`) pins the tree, else the first
# tree holding it wins.
# `K` optionally narrows to matching test names (`unittest -k`; one module
# only); quiet like
# `tools-tests`, `VERBOSE=1` for the raw output. Resolves the
# module's tree and its `-s` / `-t` pair, the part a hand-typed
# `python3 -m unittest <path>` gets wrong ("Empty module name", "No module
# named tests").
TOOLS_TEST_DIRS := .claude/tools/tests .claude/scripts keys \
	programs/dropset/release .github/scripts market-data/grafana/tools
TOOLS_TEST_COMMA := ,
TOOLS_TEST_LIST = $(subst $(TOOLS_TEST_COMMA), ,$(T))
tools_test_name = $(basename $(notdir $(1))).py
tools_test_pin = $(patsubst %/,%,$(filter-out ./,$(dir $(patsubst ./%,%,$(1)))))
tools_test_file = $(firstword $(wildcard \
	$(addsuffix /$(call tools_test_name,$(1)), \
	$(or $(call tools_test_pin,$(1)),$(TOOLS_TEST_DIRS)))))
TOOLS_TEST_FILES = $(foreach m,$(TOOLS_TEST_LIST),$(call tools_test_file,$(m)))
TOOLS_TEST_TREES = $(sort $(patsubst %/,%,$(dir $(TOOLS_TEST_FILES))))
TOOLS_TEST_DIR = $(firstword $(TOOLS_TEST_TREES))
TOOLS_TEST_MULTI = $(word 2,$(TOOLS_TEST_LIST))
TOOLS_TEST_ERR = $(strip \
	$(if $(T),,usage: make tools-test T=test_<module>[,test_<more>] [K=<f>]) \
	$(if $(T),$(if $(filter $(words $(TOOLS_TEST_LIST)), \
		$(words $(TOOLS_TEST_FILES))),,a module in T=$(T) is not in a tree)) \
	$(if $(word 2,$(TOOLS_TEST_TREES)),T=$(T) spans trees: one tree per run) \
	$(if $(and $(TOOLS_TEST_MULTI),$(K)),K narrows one module: drop it))
TOOLS_TEST_ARGS = $(if $(TOOLS_TEST_MULTI),-p 'test*.py' \
	$(foreach m,$(TOOLS_TEST_LIST),-k '$(basename $(notdir $(m))).'), \
	-p $(call tools_test_name,$(T)) $(if $(K),-k '$(K)'))
.PHONY: tools-test
tools-test:
	$(if $(TOOLS_TEST_ERR),$(error $(TOOLS_TEST_ERR)))
	$(TOOLS_QUIET) $(TOOLS_PY) -m unittest discover -s $(TOOLS_TEST_DIR) \
		$(if $(filter .claude/tools/tests,$(TOOLS_TEST_DIR)),-t .claude/tools) \
		$(TOOLS_TEST_ARGS)
