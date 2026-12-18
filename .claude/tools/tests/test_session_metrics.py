#!/usr/bin/env python3
"""Unit tests for ``session_metrics.py``.

Stdlib ``unittest`` only — run via the repo's ``make tools-tests`` (no pytest
dependency). These mirror the former Rust ``model.rs`` tests and add coverage
for the hardening-candidate detector.
"""

from __future__ import annotations

import contextlib
import io
import json
import os
import pathlib
import tempfile
import time
import types
import unittest
from unittest import mock

import session_metrics as sm
from tests import rates_fixture


def setUpModule():
    rates_fixture.install()


def tearDownModule():
    rates_fixture.uninstall()


# The model fixtures record unless a test says otherwise, priced at its
# fixture line (`tests/rates_fixture.py`).
MODEL = "claude-opus-5"


def assistant(usage: str, tool_uses: str, model: str = MODEL) -> str:
    """A compact assistant record with one usage block and any tool_use items."""
    return json.dumps(
        {
            "type": "assistant",
            "message": {
                "role": "assistant",
                "model": model,
                "usage": json.loads(usage),
                "content": json.loads(f"[{tool_uses}]") if tool_uses else [],
            },
        }
    )


def assistant_with_id(
    msg_id: str, usage: str, tool_uses: str, model: str = MODEL
) -> str:
    """An assistant record carrying a logical message id, to model the
    one-record-per-content-block split that repeats the same usage.
    """
    return json.dumps(
        {
            "type": "assistant",
            "message": {
                "role": "assistant",
                "id": msg_id,
                "model": model,
                "usage": json.loads(usage),
                "content": json.loads(f"[{tool_uses}]") if tool_uses else [],
            },
        }
    )


def tool_use(tid: str, name: str, input_json: str) -> str:
    return json.dumps(
        {"type": "tool_use", "id": tid, "name": name, "input": json.loads(input_json)}
    )


def tool_result(tid: str, content_json: str) -> str:
    return json.dumps(
        {
            "type": "user",
            "message": {
                "role": "user",
                "content": [
                    {
                        "type": "tool_result",
                        "tool_use_id": tid,
                        "content": json.loads(content_json),
                    }
                ],
            },
        }
    )


class TokenAccounting(unittest.TestCase):
    def test_sums_usage_across_turns(self):
        agg = sm.SessionAggregator()
        agg.ingest_main_line(
            assistant(
                '{"input_tokens":100,"output_tokens":50,'
                '"cache_creation_input_tokens":200,"cache_read_input_tokens":700}',
                "",
            )
        )
        agg.ingest_main_line(
            assistant(
                '{"input_tokens":10,"output_tokens":5,"cache_read_input_tokens":300}',
                "",
            )
        )
        report = agg.finish()
        totals = report["totals"]
        self.assertEqual(totals.input, 110)
        self.assertEqual(totals.output, 55)
        self.assertEqual(totals.cache_creation, 200)
        self.assertEqual(totals.cache_read, 1000)
        self.assertEqual(totals.turns, 2)
        self.assertAlmostEqual(report["cache_hit_rate"], 1000.0 / 1310.0, places=9)

    def test_attributes_results_to_their_tool(self):
        agg = sm.SessionAggregator()
        agg.ingest_main_line(
            assistant(
                '{"output_tokens":1}',
                "{},{}".format(
                    tool_use("t1", "Read", '{"file_path":"/a/b/fixture.rs"}'),
                    tool_use("t2", "Bash", '{"command":"cargo test -p dropset-tui"}'),
                ),
            )
        )
        # 40-byte result for the Read, 4-byte for the Bash.
        agg.ingest_main_line(
            tool_result("t1", '"0123456789012345678901234567890123456789"')
        )
        agg.ingest_main_line(tool_result("t2", '"abcd"'))
        report = agg.finish()

        read = next(t for t in report["tools"] if t.name == "Read")
        self.assertEqual(read.calls, 1)
        self.assertEqual(read.result_bytes, 40)
        self.assertEqual(report["top_sinks"][0].name, "Read")
        self.assertEqual(report["top_sinks"][0].bytes, 40)
        self.assertEqual(report["top_sinks"][0].label, "/a/b/fixture.rs")
        self.assertEqual(report["top_sinks"][1].name, "Bash")
        self.assertEqual(report["top_sinks"][1].label, "cargo test -p dropset-tui")

    def test_usage_counted_once_per_message_id(self):
        agg = sm.SessionAggregator()
        usage = '{"input_tokens":100,"output_tokens":50,"cache_read_input_tokens":700}'
        for _ in range(3):
            agg.ingest_main_line(assistant_with_id("msg_aaa", usage, ""))
        agg.ingest_main_line(assistant_with_id("msg_bbb", '{"output_tokens":5}', ""))
        report = agg.finish()
        totals = report["totals"]
        self.assertEqual(totals.input, 100)  # once, not 3×
        self.assertEqual(totals.output, 55)
        self.assertEqual(totals.cache_read, 700)
        self.assertEqual(totals.turns, 2)  # two logical messages, not four records

    def test_turn_rows_compactions_and_snoozes(self):
        agg = sm.SessionAggregator()
        usage = '{"input_tokens":1,"output_tokens":5,"cache_read_input_tokens":99}'
        agg.ingest_main_line(assistant_with_id("m1", usage, ""))
        agg.ingest_main_line(assistant_with_id("m1", usage, ""))  # same message
        agg.ingest_main_line(assistant_with_id("m2", '{"output_tokens":0}', ""))
        for trigger in ("auto", "manual"):
            agg.ingest_main_line(
                json.dumps(
                    {
                        "type": "system",
                        "subtype": "compact_boundary",
                        "compactMetadata": {"trigger": trigger},
                    }
                )
            )
        agg.ingest_main_line(
            assistant_with_id(
                "m3",
                usage,
                json.dumps(
                    {
                        "type": "tool_use",
                        "id": "t1",
                        "name": "Bash",
                        "input": {
                            "command": "python3 .claude/tools/daily_cycle.py snooze"
                        },
                    }
                ),
            )
        )
        report = agg.finish()
        self.assertEqual(len(report["turn_rows"]), 2)  # the all-zero turn is no row
        self.assertEqual(report["turn_rows"][0]["prefix"], 100)
        self.assertEqual(report["turn_rows"][0]["output"], 5)
        self.assertEqual(report["compactions"], 1)  # the manual one is no defect
        self.assertEqual(report["snoozes"], 1)

    def test_compaction_witnesses_and_snooze_negatives(self):
        agg = sm.SessionAggregator()
        # A boundary naming no trigger counts; a summary record alone does not
        # (a manual compaction leaves one too).
        agg.ingest_main_line(
            json.dumps({"type": "system", "subtype": "compact_boundary"})
        )
        agg.ingest_main_line(json.dumps({"type": "user", "isCompactSummary": True}))
        agg.ingest_main_line(
            assistant_with_id(
                "m1",
                '{"output_tokens":5}',
                json.dumps(
                    {
                        "type": "tool_use",
                        "id": "t1",
                        "name": "Bash",
                        "input": {
                            "command": "python3 .claude/tools/daily_cycle.py check"
                        },
                    }
                ),
            )
        )
        report = agg.finish()
        self.assertEqual(report["compactions"], 1)
        self.assertEqual(report["snoozes"], 0)
        self.assertEqual(report["bootstrap"]["rows"], 1)

    def test_subagent_usage_counted_once_per_message_id(self):
        agg = sm.SessionAggregator()
        usage = '{"input_tokens":5000,"output_tokens":300}'
        for _ in range(4):
            agg.ingest_subagent_line("agent-x", assistant_with_id("msg_sub", usage, ""))
        report = agg.finish()
        self.assertEqual(len(report["subagents"]), 1)
        self.assertEqual(report["subagents"][0].turns, 1)
        self.assertEqual(report["subagents"][0].input, 5000)
        self.assertEqual(report["subagents"][0].output, 300)

    def test_unmatched_result_falls_back_to_unknown(self):
        agg = sm.SessionAggregator()
        agg.ingest_main_line(tool_result("orphan", '"data"'))
        report = agg.finish()
        self.assertEqual(report["tools"][0].name, "unknown")
        self.assertEqual(report["tools"][0].calls, 1)

    def test_array_content_result_is_measured_by_serialization(self):
        agg = sm.SessionAggregator()
        agg.ingest_main_line(
            assistant(
                '{"output_tokens":1}', tool_use("t1", "Grep", '{"pattern":"foo"}')
            )
        )
        agg.ingest_main_line(tool_result("t1", '[{"type":"text","text":"a result"}]'))
        report = agg.finish()
        grep = next(t for t in report["tools"] if t.name == "Grep")
        self.assertGreater(grep.result_bytes, 0)

    def test_subagent_usage_rolls_up_per_agent(self):
        agg = sm.SessionAggregator()
        agg.ingest_subagent_line(
            "agent-explore",
            assistant(
                '{"input_tokens":5000,"output_tokens":300,"cache_read_input_tokens":1000}',
                "",
            ),
        )
        agg.ingest_subagent_line(
            "agent-explore",
            assistant('{"input_tokens":100,"output_tokens":20}', ""),
        )
        report = agg.finish()
        self.assertEqual(len(report["subagents"]), 1)
        a = report["subagents"][0]
        self.assertEqual(a.agent, "agent-explore")
        self.assertEqual(a.turns, 2)
        self.assertEqual(a.input, 5100)
        self.assertEqual(a.output, 320)
        self.assertEqual(a.cache_read, 1000)
        self.assertEqual(report["tools"], [])

    def test_malformed_lines_are_counted_not_fatal(self):
        agg = sm.SessionAggregator()
        agg.ingest_main_line("{not valid json")
        agg.ingest_main_line("")
        agg.ingest_main_line(assistant('{"output_tokens":7}', ""))
        report = agg.finish()
        self.assertEqual(report["parse_errors"], 1)  # blank line skipped, not an error
        self.assertEqual(report["totals"].output, 7)

    def test_non_message_records_are_ignored(self):
        agg = sm.SessionAggregator()
        agg.ingest_main_line('{"type":"summary","summary":"a title"}')
        agg.ingest_main_line(
            '{"type":"attachment","attachment":{"type":"skill_listing"}}'
        )
        report = agg.finish()
        self.assertEqual(report["totals"].turns, 0)
        self.assertEqual(report["parse_errors"], 0)


class BashSignatures(unittest.TestCase):
    def test_signature_keeps_stable_head(self):
        self.assertEqual(
            sm.bash_signature("git worktree list --porcelain"), "git worktree list"
        )
        self.assertEqual(
            sm.bash_signature("git branch -m worktree-eng-1 eng-1"), "git branch"
        )
        self.assertEqual(sm.bash_signature("printenv LINEAR_TEAM_ID"), "printenv")
        self.assertEqual(sm.bash_signature("gh pr checks 183"), "gh pr checks")

    def test_signature_strips_env_assignments(self):
        self.assertEqual(sm.bash_signature("FOO=bar git status --short"), "git status")

    def test_signature_collapses_path_args(self):
        # `-C` flag is skipped; the path arg ends the stable head.
        self.assertEqual(
            sm.bash_signature("git -C /Users/a/repo pull --ff-only"), "git pull"
        )

    def test_signature_unwraps_the_quiet_runner(self):
        """It used to fuse the wrapper with its payload — `python3 make lint` —
        which is unreadable and risks nominating the wrapper as a candidate."""
        self.assertEqual(
            sm.bash_signature("python3 .claude/tools/run_quiet.py -- make lint"),
            "make lint",
        )
        self.assertEqual(
            sm.bash_signature(
                "python3 .claude/tools/run_quiet.py -- pnpm --dir frontend build"
            ),
            "pnpm frontend build",
        )

    def test_unwrapping_survives_a_leading_env_assignment(self):
        self.assertEqual(
            sm.bash_signature(
                "FOO=bar python3 .claude/tools/run_quiet.py -- make test"
            ),
            "make test",
        )

    def test_the_runner_as_a_bare_argument_is_not_unwrapped(self):
        """No `--` separator means it is not a wrapper invocation — staging or
        reading the tool must keep its own shape."""
        self.assertEqual(
            sm.bash_signature("git add .claude/tools/run_quiet.py"), "git add"
        )

    def test_an_unwrapped_command_still_normalizes(self):
        self.assertEqual(sm.bash_signature("make lint"), "make lint")

    def test_a_repo_tool_is_named_by_its_script_not_by_python3(self):
        """Otherwise every repo tool collapses into one `python3` shape, which
        three sessions then reported as their top hardening candidate."""
        self.assertEqual(
            sm.bash_signature("python3 .claude/tools/search_source.py 'pat'"),
            "search_source.py",
        )
        self.assertEqual(
            sm.bash_signature("python3 .claude/tools/init_pr_branch.py --tag eng-1"),
            "init_pr_branch.py",
        )

    def test_distinct_repo_tools_get_distinct_shapes(self):
        a = sm.bash_signature("python3 .claude/tools/allowlist.py cruft")
        b = sm.bash_signature("python3 .claude/tools/board_batch.py list")
        self.assertNotEqual(a, b)

    def test_run_quiet_still_unwraps_rather_than_naming_itself(self):
        """The unwrap must win over the script-naming rule."""
        self.assertEqual(
            sm.bash_signature("python3 .claude/tools/run_quiet.py -- make lint"),
            "make lint",
        )

    def test_a_module_invocation_is_named_by_its_module(self):
        """`-m` used to leave the head a bare `python3`, so every `-m` call
        collapsed into one shape — the same defect the script case fixes."""
        sig = sm.bash_signature("python3 -m unittest discover -s tests")
        self.assertTrue(sig.startswith("unittest discover"), sig)
        self.assertNotIn("python3", sig)
        # Two different modules must not share a shape.
        self.assertNotEqual(sig, sm.bash_signature("python3 -m pytest -q"))

    def test_a_point_release_interpreter_is_recognized(self):
        """An enumerated set silently fell back to collapsing on a new
        release."""
        self.assertEqual(
            sm.bash_signature("python3.13 .claude/tools/board_batch.py list"),
            "board_batch.py list",
        )

    def test_a_non_python_script_is_named_by_its_script_too(self):
        self.assertEqual(
            sm.bash_signature("node decks/scripts/fetch-remote-assets.mjs"),
            "fetch-remote-assets.mjs",
        )

    def test_an_absolute_interpreter_is_named_by_its_script_too(self):
        self.assertEqual(
            sm.bash_signature(
                "/opt/homebrew/bin/python3 .claude/tools/search_source.py 'Foo('"
            ),
            "search_source.py",
        )

    def test_a_bare_interpreter_with_no_script_is_unchanged(self):
        self.assertEqual(sm.bash_signature("python3 foo bar.py"), "python3 foo")


class RepoToolExclusion(unittest.TestCase):
    def test_repo_tool_shapes_are_recognized(self):
        self.assertTrue(sm.is_repo_tool_shape("search_source.py"))
        self.assertFalse(sm.is_repo_tool_shape("make lint"))
        self.assertFalse(sm.is_repo_tool_shape("git worktree list"))
        self.assertFalse(sm.is_repo_tool_shape(""))

    def test_a_non_python_script_is_still_a_hardening_candidate(self):
        """Naming and exclusion are different questions: a build script is
        named by its script, but it is not one of the repo's Python
        skill-tools, so it must stay eligible."""
        self.assertFalse(sm.is_repo_tool_shape("fetch-remote-assets.mjs"))

    def test_a_repo_tool_is_kept_out_of_the_hardening_table(self):
        """It is already the hardened form; nominating it crowds out real
        candidates. A non-tool repeat in the same run still lands."""
        agg = sm.SessionAggregator()
        commands = [
            "python3 .claude/tools/search_source.py 'pat'",
            "python3 .claude/tools/search_source.py 'other'",
            "make lint",
            "make lint",
        ]
        for i, cmd in enumerate(commands):
            agg.ingest_main_line(
                assistant(
                    '{"output_tokens":1}',
                    tool_use(f"b{i}", "Bash", json.dumps({"command": cmd})),
                )
            )
        report = agg.finish()
        sigs = {c.signature for c in report["hardening_candidates"]}
        self.assertNotIn("search_source.py", sigs)
        self.assertIn("make lint", sigs)

    def test_deterministic_classification(self):
        self.assertTrue(sm.is_deterministic_shape("git worktree list"))
        self.assertTrue(sm.is_deterministic_shape("git branch"))
        self.assertTrue(sm.is_deterministic_shape("printenv"))
        self.assertFalse(sm.is_deterministic_shape("git pull"))
        self.assertFalse(sm.is_deterministic_shape("cargo test"))
        self.assertFalse(sm.is_deterministic_shape("make lint"))

    def test_hardening_candidates_surface_repeats(self):
        agg = sm.SessionAggregator()
        # `git worktree list` runs twice (a deterministic repeat); `make lint`
        # runs twice (a repeat, but not deterministic string logic); `git status`
        # runs once (below the recurrence threshold). Each genuine call gets its
        # own tool_use id.
        commands = [
            "git worktree list --porcelain",
            "git worktree list --porcelain",
            "make lint",
            "make lint",
            "git status --short",
        ]
        for i, cmd in enumerate(commands):
            agg.ingest_main_line(
                assistant(
                    '{"output_tokens":1}',
                    tool_use(f"b{i}", "Bash", json.dumps({"command": cmd})),
                )
            )
        report = agg.finish()
        by_signature = {c.signature: c for c in report["hardening_candidates"]}
        self.assertIn("git worktree list", by_signature)
        self.assertEqual(by_signature["git worktree list"].count, 2)
        self.assertTrue(by_signature["git worktree list"].deterministic)
        self.assertIn("make lint", by_signature)
        self.assertFalse(by_signature["make lint"].deterministic)
        self.assertNotIn("git status", by_signature)  # only ran once

    def test_bash_signature_deduped_by_tool_use_id(self):
        # A split assistant message re-walks the same tool_use block across its
        # content-block records; the signature must be counted once per id, not
        # once per record (else a single call inflates the hardening count).
        agg = sm.SessionAggregator()
        line = assistant(
            '{"output_tokens":1}',
            tool_use(
                "b1", "Bash", json.dumps({"command": "git worktree list --porcelain"})
            ),
        )
        agg.ingest_main_line(line)
        agg.ingest_main_line(line)  # same tool_use id seen again (the split)
        report = agg.finish()
        by_signature = {c.signature: c for c in report["hardening_candidates"]}
        # Counted once → below the recurrence threshold → not surfaced.
        self.assertNotIn("git worktree list", by_signature)


class HardeningRanking(unittest.TestCase):
    """The table is ranked by result size and labels which cost each shape is.

    Ranking by call count misled five consecutive sessions: `grep` topped it every
    time while being negligible by size, and hoisting a shape converts many small
    calls into a few large ones — so a count-ranked table flags the fix as the new
    problem.
    """

    def setUp(self):
        """Pin the allowlist so these tests never read machine-local settings.

        `_load_allowlist` reads the operator's shared `settings.local.json`, so
        left live the coverage label would depend on whose machine ran the
        suite — `printenv LINEAR_TEAM_ID` really is covered here, which turned
        two of these assertions red for a reason that has nothing to do with
        the code. Default to "covers nothing"; the tests that care about the
        wiring set it themselves.
        """
        real = sm._load_allowlist
        self.addCleanup(lambda: setattr(sm, "_load_allowlist", real))
        sm._load_allowlist = lambda: []

    def _run(self, calls):
        """Ingest ``[(command, result_text)]`` as real call/result pairs."""
        agg = sm.SessionAggregator()
        for i, (cmd, result) in enumerate(calls):
            agg.ingest_main_line(
                assistant(
                    '{"output_tokens":1}',
                    tool_use(f"b{i}", "Bash", json.dumps({"command": cmd})),
                )
            )
            agg.ingest_main_line(tool_result(f"b{i}", json.dumps(result)))
        return agg.finish()

    def test_ranked_by_result_bytes_not_count(self):
        """Many tiny greps must not outrank one big diff."""
        grep_cmd = "grep -rn needle src"
        diff_cmd = "git diff main"
        calls = [(grep_cmd, "hit\n")] * 20
        calls += [(diff_cmd, "x" * 5000)] * 2
        report = self._run(calls)
        signatures = [c.signature for c in report["hardening_candidates"]]

        grep_sig = sm.bash_signature(grep_cmd)
        diff_sig = sm.bash_signature(diff_cmd)
        # The grep ran 10x as often; the diff returned far more, and wins.
        self.assertEqual(signatures[0], diff_sig)
        self.assertLess(
            signatures.index(diff_sig), signatures.index(grep_sig), signatures
        )
        by_sig = {c.signature: c for c in report["hardening_candidates"]}
        self.assertEqual(by_sig[grep_sig].count, 20)
        self.assertEqual(by_sig[diff_sig].count, 2)

    def test_result_bytes_are_attributed_to_the_shape(self):
        report = self._run([("git diff main", "x" * 100)] * 3)
        candidate = report["hardening_candidates"][0]
        self.assertEqual(candidate.count, 3)
        # json.dumps adds the surrounding quotes, hence >= rather than ==.
        self.assertGreaterEqual(candidate.result_bytes, 300)
        self.assertGreaterEqual(candidate.avg_bytes(), 100)

    def test_a_big_result_is_a_context_cost(self):
        report = self._run([("git diff main", "x" * 5000)] * 2)
        self.assertEqual(report["hardening_candidates"][0].cost_kind(), "context")

    def test_a_quiet_runner_command_is_a_wall_clock_cost(self):
        """`make lint` through run_quiet returns one summary line — the cost is
        time, not tokens, and three sessions had to say so by hand."""
        cmd = "python3 .claude/tools/run_quiet.py -- make lint"
        report = self._run([(cmd, "OK make lint (exit 0, 1392 lines)")] * 6)
        candidate = report["hardening_candidates"][0]
        self.assertTrue(candidate.via_run_quiet)
        self.assertEqual(candidate.cost_kind(), "wall-clock")

    def test_a_quiet_runner_command_with_a_big_tail_names_the_failures(self):
        """A failing run_quiet call prints a real tail, so bytes win over the
        wrapper — but the label has to say *why*, or the reader concludes the
        wrapper is broken. One session filed a defect against `run_quiet.py` on
        exactly that misreading; the classification was right all along."""
        cmd = "python3 .claude/tools/run_quiet.py -- make lint"
        report = self._run([(cmd, "x" * 4000)] * 2)
        candidate = report["hardening_candidates"][0]
        self.assertTrue(candidate.via_run_quiet)
        self.assertEqual(candidate.cost_kind(), "context (failures)")

    def test_an_unwrapped_big_result_stays_plain_context(self):
        """The two must stay distinguishable: unwrapped means the lever is to
        wrap it, wrapped means the lever is to fail less."""
        report = self._run([("make lint", "x" * 4000)] * 2)
        candidate = report["hardening_candidates"][0]
        self.assertFalse(candidate.via_run_quiet)
        self.assertEqual(candidate.cost_kind(), "context")

    def test_a_cheap_fast_repeat_is_prompt_churn(self):
        """`printenv` costs neither tokens nor time — it is worth a tool because
        each variant re-prompts, so mislabeling it wall-clock would be wrong."""
        report = self._run([("printenv LINEAR_TEAM_ID", "abc\n")] * 4)
        candidate = report["hardening_candidates"][0]
        self.assertFalse(candidate.via_run_quiet)
        self.assertEqual(candidate.cost_kind(), "prompt-churn")

    def test_an_allowlisted_cheap_repeat_is_not_called_churn(self):
        """The heuristic cannot see a prompt: many cheap, slightly-varying calls
        look identical whether they re-prompted or not. One filed lever argued
        for a whole new tool on that basis before its own author checked
        coverage and withdrew the reasoning."""
        report = self._run([("printenv LINEAR_TEAM_ID", "abc\n")] * 4)
        candidate = report["hardening_candidates"][0]
        candidate.allowlisted = True
        self.assertEqual(candidate.cost_kind(), "covered (no churn)")

    def test_coverage_never_masks_a_real_token_sink(self):
        """Coverage is checked last, so it can only downgrade a churn claim. A
        covered shape returning large results is still `context`, because the
        cost there is the bytes and has nothing to do with prompting."""
        report = self._run([("make lint", "x" * 4000)] * 2)
        candidate = report["hardening_candidates"][0]
        candidate.allowlisted = True
        self.assertEqual(candidate.cost_kind(), "context")

    def test_an_unresolvable_allowlist_reports_what_it_reported_before(self):
        """The safe direction: no allowlist means no downgrade."""
        report = self._run([("printenv LINEAR_TEAM_ID", "abc\n")] * 4)
        self.assertFalse(report["hardening_candidates"][0].allowlisted)
        self.assertEqual(report["hardening_candidates"][0].cost_kind(), "prompt-churn")

    def test_a_covered_shape_is_marked_from_the_real_allowlist(self):
        """The wiring itself — without this the label ships inert, which is
        exactly what two independent review lenses caught."""
        sm._load_allowlist = lambda: ["Bash(printenv:*)"]
        report = self._run([("printenv LINEAR_TEAM_ID", "abc\n")] * 4)
        candidate = report["hardening_candidates"][0]
        self.assertTrue(candidate.allowlisted)
        self.assertEqual(candidate.cost_kind(), "covered (no churn)")

    def test_an_uncovered_shape_is_still_churn_with_a_live_allowlist(self):
        """A non-empty allowlist must not blanket-mark everything."""
        sm._load_allowlist = lambda: ["Bash(git status:*)"]
        report = self._run([("printenv LINEAR_TEAM_ID", "abc\n")] * 4)
        self.assertEqual(report["hardening_candidates"][0].cost_kind(), "prompt-churn")

    def test_run_quiet_flag_is_sticky_across_a_shape(self):
        """One unwrapped call among wrapped ones is a slip, not a
        re-classification — the bytes check still catches a real payload.

        Unwrapping is what makes this test meaningful: a wrapped and a bare
        invocation of the same command now share one signature, so the sticky
        flag has a shape to be sticky *across*. Before, they grouped under
        `python3 make lint` and `make lint` separately.
        """
        quiet = "python3 .claude/tools/run_quiet.py -- make lint"
        report = self._run([(quiet, "OK\n"), ("make lint", "OK\n")])
        candidate = report["hardening_candidates"][0]
        self.assertEqual(candidate.signature, "make lint")
        self.assertEqual(candidate.count, 2)
        self.assertTrue(candidate.via_run_quiet)

    def test_determinism_is_still_reported(self):
        """It says how *portable* a shape is — a separate question from cost."""
        report = self._run([("git worktree list --porcelain", "ok\n")] * 2)
        self.assertTrue(report["hardening_candidates"][0].deterministic)

    def test_a_shape_with_no_result_still_counts(self):
        """A call whose result never arrived (an interrupted turn) must not vanish
        from the table — it just contributes no bytes."""
        agg = sm.SessionAggregator()
        for i in range(2):
            agg.ingest_main_line(
                assistant(
                    '{"output_tokens":1}',
                    tool_use(f"b{i}", "Bash", json.dumps({"command": "make lint"})),
                )
            )
        report = agg.finish()
        candidate = report["hardening_candidates"][0]
        self.assertEqual(candidate.count, 2)
        self.assertEqual(candidate.result_bytes, 0)
        self.assertEqual(candidate.avg_bytes(), 0)


class Rendering(unittest.TestCase):
    def test_markdown_smoke(self):
        agg = sm.SessionAggregator()
        agg.ingest_main_line(
            assistant(
                '{"input_tokens":10,"output_tokens":5}',
                tool_use("t1", "Read", '{"file_path":"/a.rs"}'),
            )
        )
        agg.ingest_main_line(tool_result("t1", '"some content here"'))
        md = sm.to_markdown(agg.finish(), "abcd1234")
        self.assertIn("## Session metrics — abcd1234", md)
        self.assertIn("Costliest tools", md)

    def test_json_smoke(self):
        agg = sm.SessionAggregator()
        agg.ingest_main_line(assistant('{"output_tokens":7}', ""))
        parsed = json.loads(sm.to_json(agg.finish()))
        self.assertEqual(parsed["totals"]["output"], 7)
        self.assertIn("hardening_candidates", parsed)

    def test_markdown_renders_the_cost_column_and_its_legend(self):
        agg = sm.SessionAggregator()
        cmd = "python3 .claude/tools/run_quiet.py -- make lint"
        for i in range(2):
            agg.ingest_main_line(
                assistant(
                    '{"output_tokens":1}',
                    tool_use(f"b{i}", "Bash", json.dumps({"command": cmd})),
                )
            )
            agg.ingest_main_line(tool_result(f"b{i}", '"OK"'))
        md = sm.to_markdown(agg.finish(), "abcd1234")
        self.assertIn("by result size", md)
        self.assertIn("wall-clock", md)
        # the legend explains the three kinds, so a reader needn't guess
        self.assertIn("hardening it buys latency, not tokens", md)

    def test_json_carries_the_cost_fields(self):
        agg = sm.SessionAggregator()
        for i in range(2):
            agg.ingest_main_line(
                assistant(
                    '{"output_tokens":1}',
                    tool_use(f"b{i}", "Bash", json.dumps({"command": "git diff main"})),
                )
            )
            agg.ingest_main_line(tool_result(f"b{i}", json.dumps("x" * 5000)))
        parsed = json.loads(sm.to_json(agg.finish()))
        candidate = parsed["hardening_candidates"][0]
        self.assertEqual(candidate["cost_kind"], "context")
        self.assertGreater(candidate["result_bytes"], 5000)
        self.assertFalse(candidate["via_run_quiet"])


class PrefixGrowth(unittest.TestCase):
    """The growth curve that makes the quadratic legible."""

    def _agg(self, prefixes: list[tuple[int, int, int]]) -> sm.Totals:
        agg = sm.SessionAggregator()
        for fresh, written, read in prefixes:
            agg.ingest_main_line(
                assistant(
                    json.dumps(
                        {
                            "input_tokens": fresh,
                            "output_tokens": 1,
                            "cache_creation_input_tokens": written,
                            "cache_read_input_tokens": read,
                        }
                    ),
                    "",
                )
            )
        return agg.finish()["totals"]

    def test_tracks_first_last_and_growth(self):
        totals = self._agg([(10, 90, 0), (5, 0, 400), (5, 0, 900)])
        self.assertEqual(totals.prefix_first, 100)
        self.assertEqual(totals.prefix_last, 905)
        self.assertEqual(totals.prefix_growth(), 805)
        self.assertEqual(totals.turns, 3)

    def test_peak_survives_a_later_shrink(self):
        # Compaction can drop the prefix, so the peak is its own number rather
        # than being read off the final turn.
        totals = self._agg([(10, 0, 0), (0, 0, 5000), (0, 0, 60)])
        self.assertEqual(totals.prefix_max, 5000)
        self.assertEqual(totals.prefix_last, 60)
        self.assertEqual(totals.prefix_growth(), 50)

    def test_a_single_turn_has_no_growth(self):
        totals = self._agg([(10, 20, 30)])
        self.assertEqual(totals.prefix_first, 60)
        self.assertEqual(totals.prefix_last, 60)
        self.assertEqual(totals.prefix_growth(), 0)

    def test_an_all_zero_record_moves_neither_prefix_bound(self):
        # An interrupted or errored message can carry an all-zero usage block,
        # and it is wrong at BOTH ends: as `prefix_first` it reports the whole
        # first real prefix as growth, as `prefix_last` it renders a large
        # negative shrink that reads as a plausible compaction.
        totals = self._agg([(0, 0, 0), (10, 0, 990), (0, 0, 0)])
        self.assertEqual(totals.prefix_first, 1000)
        self.assertEqual(totals.prefix_last, 1000)
        self.assertEqual(totals.prefix_growth(), 0)
        # The turn itself still counts, and its (zero) tokens still summed.
        self.assertEqual(totals.turns, 3)

    def test_an_empty_session_reports_zeroes(self):
        totals = self._agg([])
        self.assertEqual(totals.turns, 0)
        self.assertEqual(totals.prefix_first, 0)
        self.assertEqual(totals.prefix_growth(), 0)


class Costing(unittest.TestCase):
    """Dollars computed from the transcript at each message's model's rates."""

    MILLION_EACH = sm.Tokens(
        input=1_000_000,
        output=1_000_000,
        cache_creation=1_000_000,
        cache_read=1_000_000,
    )

    def test_prices_each_tier_at_its_own_rate(self):
        cost = sm.Cost.price(self.MILLION_EACH, "claude-opus-5")
        # A round million of each tier prices to exactly the per-Mtok rate, so a
        # transposed rate cannot hide behind a plausible-looking total.
        self.assertAlmostEqual(cost.input, 5.50, places=6)
        self.assertAlmostEqual(cost.output, 27.50, places=6)
        self.assertAlmostEqual(cost.cache_write, 11.00, places=6)
        self.assertAlmostEqual(cost.cache_read, 0.55, places=6)
        self.assertAlmostEqual(cost.total(), 44.55, places=6)

    def test_cache_reads_dominate_a_long_session(self):
        # The shape the issue is about: a session whose bill is mostly the
        # replayed prefix, not its output.
        totals = sm.Totals(input=1_000, output=30_000, cache_read=5_000_000)
        cost = sm.Cost.price(totals, "claude-opus-5")
        self.assertGreater(cost.cache_read, cost.output)

    def test_opus_5_5_prices_at_its_configured_line(self):
        cost = sm.Cost.price(self.MILLION_EACH, "claude-opus-5-5")
        self.assertAlmostEqual(cost.input, 4.40, places=6)
        self.assertAlmostEqual(cost.output, 22.00, places=6)
        self.assertAlmostEqual(cost.cache_write, 8.80, places=6)
        self.assertAlmostEqual(cost.cache_read, 0.22, places=6)

    def test_a_rate_follows_the_dev_config_not_the_module(self):
        # The rates are read from the dev config at pricing time, so a
        # changed entry prices the same tokens at the new figure.
        with rates_fixture.rates("claude-opus-5-5 1 2 3 4"):
            cost = sm.Cost.price(self.MILLION_EACH, "claude-opus-5-5")
        self.assertAlmostEqual(cost.total(), 10.0, places=6)

    def test_an_unknown_model_refuses_by_name(self):
        with self.assertRaises(sm.UnpricedModel) as caught:
            sm.Cost.price(self.MILLION_EACH, "claude-opus-9")
        self.assertEqual(caught.exception.model, "claude-opus-9")

    def test_each_message_is_priced_at_its_own_model(self):
        # A session that switched models mid-way: one million output tokens on
        # each, so the sum is the two output rates and nothing else.
        agg = sm.SessionAggregator()
        agg.ingest_main_line(
            assistant_with_id("m1", '{"output_tokens":1000000}', "", "claude-opus-5")
        )
        agg.ingest_main_line(
            assistant_with_id("m2", '{"output_tokens":1000000}', "", "claude-opus-5-5")
        )
        report = agg.finish(sm.SUBSTRATE_BEDROCK)
        self.assertAlmostEqual(report["total_cost"].total(), 49.50, places=6)
        self.assertEqual(report["priced_models"], ["claude-opus-5", "claude-opus-5-5"])

    def test_a_sub_agent_is_priced_at_its_own_model(self):
        agg = sm.SessionAggregator()
        agg.ingest_main_line(assistant_with_id("m1", '{"output_tokens":1000000}', ""))
        agg.ingest_subagent_line(
            "lens",
            assistant_with_id(
                "msg_lens", '{"output_tokens":1000000}', "", "claude-opus-5-5"
            ),
        )
        report = agg.finish(sm.SUBSTRATE_BEDROCK)
        self.assertAlmostEqual(report["session_cost"].total(), 27.50, places=6)
        self.assertAlmostEqual(report["subagent_cost"].total(), 22.00, places=6)

    def test_haiku_4_5_prices_whichever_way_its_id_is_spelled(self):
        # One transcript records the bare dated id, the other the Bedrock
        # spelling of the same model; both must reach the one rate row, or a
        # Bedrock Haiku session drops out of the drift check as unrecorded.
        bare = "claude-haiku-4-5-20251001"
        for spelling in (bare, f"us.anthropic.{bare}-v1:0"):
            with self.subTest(spelling=spelling):
                agg = sm.SessionAggregator()
                agg.ingest_main_line(
                    assistant_with_id("m1", '{"output_tokens":1000000}', "", spelling)
                )
                report = agg.finish(sm.SUBSTRATE_BEDROCK)
                self.assertEqual(report["unpriced_models"], [])
                self.assertEqual(report["priced_models"], [bare])
                self.assertAlmostEqual(report["total_cost"].total(), 5.50, places=6)

    def test_normalize_model_id_leaves_a_non_bedrock_id_alone(self):
        for model in ("claude-opus-5-5", "<synthetic>", "claude-x"):
            self.assertEqual(sm.normalize_model_id(model), model)
        self.assertEqual(
            sm.normalize_model_id("global.anthropic.claude-opus-5-5"),
            "claude-opus-5-5",
        )

    def test_an_unrated_model_is_excluded_and_the_rated_ones_still_price(self):
        # The amendment: one unrated sub-agent model no longer hides the
        # session's cost — the rated dollars stand, the unrated model named.
        agg = sm.SessionAggregator()
        agg.ingest_main_line(assistant_with_id("m1", '{"output_tokens":1000000}', ""))
        agg.ingest_subagent_line(
            "lens",
            assistant_with_id("msg_lens", '{"output_tokens":1000}', "", "claude-x"),
        )
        report = agg.finish(sm.SUBSTRATE_BEDROCK)
        self.assertEqual(report["unpriced_models"], ["claude-x"])
        self.assertEqual(report["priced_models"], [MODEL])
        self.assertAlmostEqual(report["session_cost"].total(), 27.50, places=6)
        self.assertAlmostEqual(report["subagent_cost"].total(), 0.0, places=6)
        self.assertAlmostEqual(report["total_cost"].total(), 27.50, places=6)
        self.assertEqual(
            sm.cost_line(report, "2026-12-06").splitlines()[0],
            "**Cost actual**: $28 estimate, excluding claude-x, no rate, 2026-12-06",
        )
        brief = sm.to_brief(report, "a")
        self.assertIn("(excluding claude-x, no rate)", brief)
        md = sm.to_markdown(report, "a")
        self.assertIn("(excluding claude-x, no rate)", md)
        self.assertNotIn("Cost withheld", md)

    def test_no_rated_model_withholds_every_figure(self):
        agg = sm.SessionAggregator()
        agg.ingest_main_line(
            assistant_with_id("m1", '{"output_tokens":1000}', "", "claude-y")
        )
        agg.ingest_subagent_line(
            "lens",
            assistant_with_id("msg_lens", '{"output_tokens":1000}', "", "claude-x"),
        )
        report = agg.finish(sm.SUBSTRATE_BEDROCK)
        self.assertEqual(report["unpriced_models"], ["claude-x", "claude-y"])
        self.assertIsNone(report["session_cost"])
        self.assertIsNone(report["subagent_cost"])
        self.assertIsNone(report["total_cost"])
        self.assertIn(
            "withheld, no rate for claude-x, claude-y", sm.cost_line(report, "d")
        )

    def test_the_variable_unset_withholds_every_figure_without_crashing(self):
        for value in ("", "\n\n"):
            with self.subTest(value=value), rates_fixture.rates(value):
                agg = sm.SessionAggregator()
                agg.ingest_main_line(
                    assistant_with_id("m1", '{"output_tokens":1000}', "")
                )
                report = agg.finish(sm.SUBSTRATE_BEDROCK)
                self.assertIsNone(report["total_cost"])
                self.assertIn(
                    f"withheld, no rate for {MODEL}", sm.cost_line(report, "d")
                )
                self.assertRegex(sm.to_brief(report, "a"), r"Cost +withheld, no rate")
                self.assertIn("**Cost withheld**", sm.to_markdown(report, "a"))
        # A dev config with no table at all, and one that cannot be read.
        for body in ('[linear]\nteam_id = "t"\n', "[models\n"):
            with self.subTest(body=body), rates_fixture.rates(body=body):
                agg = sm.SessionAggregator()
                with contextlib.redirect_stderr(io.StringIO()):
                    agg.ingest_main_line(
                        assistant_with_id("m1", '{"output_tokens":1000}', "")
                    )
                    self.assertIsNone(agg.finish(sm.SUBSTRATE_BEDROCK)["total_cost"])

    def test_a_message_with_no_model_refuses_rather_than_defaulting(self):
        record = json.loads(assistant('{"output_tokens":1000}', ""))
        del record["message"]["model"]
        agg = sm.SessionAggregator()
        agg.ingest_main_line(json.dumps(record))
        report = agg.finish(sm.SUBSTRATE_BEDROCK)
        self.assertEqual(report["unpriced_models"], [sm.UNRECORDED_MODEL])

    def test_a_zero_usage_synthetic_record_does_not_refuse(self):
        # Claude Code records a failed request as model `<synthetic>` with an
        # all-zero usage block; it costs nothing and must not blank the figure.
        agg = sm.SessionAggregator()
        agg.ingest_main_line(assistant_with_id("m1", '{"output_tokens":1000000}', ""))
        agg.ingest_main_line(
            assistant_with_id(
                "m2",
                '{"input_tokens":0,"output_tokens":0}',
                "",
                "<synthetic>",
            )
        )
        report = agg.finish(sm.SUBSTRATE_BEDROCK)
        self.assertEqual(report["unpriced_models"], [])
        self.assertAlmostEqual(report["total_cost"].total(), 27.50, places=6)

    def test_subagent_cost_is_summed_and_split_out(self):
        agg = sm.SessionAggregator()
        agg.ingest_main_line(assistant_with_id("m1", '{"output_tokens":1000000}', ""))
        for agent in ("lens-a", "lens-b"):
            agg.ingest_subagent_line(
                agent,
                assistant_with_id(
                    f"msg_{agent}", '{"cache_read_input_tokens":1000000}', ""
                ),
            )
        report = agg.finish(sm.SUBSTRATE_BEDROCK)
        self.assertAlmostEqual(report["session_cost"].total(), 27.50, places=6)
        # two sub-agents, one million cache-read tokens each
        self.assertAlmostEqual(report["subagent_cost"].total(), 1.10, places=6)
        self.assertAlmostEqual(report["total_cost"].total(), 28.60, places=6)

    def test_each_field_prices_its_own_tier(self):
        # The line's order is input, output, cache read, 1h cache write; a
        # swapped pair would price every session wrong without failing.
        expected = {
            "claude-fable-5-1": (11.00, 55.00, 22.00, 0.275),
            "claude-fable-5-2": (8.80, 44.00, 17.60, 0.22),
            "claude-sonnet-5-5": (2.20, 11.00, 4.40, 0.11),
            "claude-sonnet-5": (2.20, 11.00, 4.40, 0.22),
        }
        for model, (inp, out, write, read) in expected.items():
            cost = sm.Cost.price(self.MILLION_EACH, model)
            self.assertAlmostEqual(cost.input, inp, places=6, msg=model)
            self.assertAlmostEqual(cost.output, out, places=6, msg=model)
            self.assertAlmostEqual(cost.cache_write, write, places=6, msg=model)
            self.assertAlmostEqual(cost.cache_read, read, places=6, msg=model)


class ParseRatesTests(unittest.TestCase):
    """The `DROPSET_MODEL_RATES` loader: each bad line refused by name."""

    def test_a_good_table_parses_every_line(self):
        rates, refusals = sm.parse_rates("\n a-1 1 2 3 4\n\nb-2 0.5 1e1 0 0.25\n")
        self.assertEqual(refusals, [])
        self.assertEqual(rates["a-1"], sm.Rates(1.0, 2.0, 3.0, 4.0))
        self.assertEqual(rates["b-2"], sm.Rates(0.5, 10.0, 0.0, 0.25))

    def test_a_bedrock_spelled_id_keys_under_its_bare_id(self):
        rates, _ = sm.parse_rates("us.anthropic.claude-opus-5-5-v1:0 1 2 3 4")
        self.assertIn("claude-opus-5-5", rates)

    def test_each_malformed_line_is_refused_and_quoted_the_rest_price(self):
        cases = {
            "missing-field 1 2 3": "expected a model id and 4 rates",
            "extra-field 1 2 3 4 5": "expected a model id and 4 rates",
            "not-a-number 1 two 3 4": "a rate is not a number",
            "negative 1 2 -3 4": "a rate is negative or not finite",
            "infinite 1 2 inf 4": "a rate is negative or not finite",
            "nan 1 2 nan 4": "a rate is negative or not finite",
        }
        for line, reason in cases.items():
            with self.subTest(line=line):
                rates, refusals = sm.parse_rates(f"good 1 2 3 4\n{line}\n")
                self.assertEqual(list(rates), ["good"])
                self.assertEqual(len(refusals), 1)
                self.assertIn(reason, refusals[0])
                self.assertIn(repr(line), refusals[0])
                self.assertIn(sm.RATES_ENV, refusals[0])

    def test_a_duplicate_id_is_refused_on_both_lines(self):
        rates, refusals = sm.parse_rates("dup 1 2 3 4\nok 1 1 1 1\ndup 5 6 7 8\n")
        self.assertEqual(list(rates), ["ok"])
        self.assertEqual(len(refusals), 2)
        self.assertTrue(all("duplicate id dup" in r for r in refusals))

    def test_a_duplicate_across_spellings_is_refused(self):
        # The two lines name one model once normalized, so neither is trusted.
        rates, refusals = sm.parse_rates(
            "claude-x 1 2 3 4\nus.anthropic.claude-x-v1:0 5 6 7 8\n"
        )
        self.assertEqual(rates, {})
        self.assertEqual(len(refusals), 2)

    def test_a_refused_entry_never_prices_as_zero(self):
        # The reader refuses a table with a rate that is not a number, so the
        # whole file is unreadable and nothing prices.
        body = (
            '[models.rates]\n"claude-opus-5" = { input = 1, output = 2,'
            ' cache_read = "x", cache_write_1h = 4 }\n'
        )
        with rates_fixture.rates(body=body), contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaises(sm.UnpricedModel):
                sm.Cost.price(sm.Totals(output=1), "claude-opus-5")

    def test_an_unreadable_table_warns_on_stderr_once(self):
        err = io.StringIO()
        with rates_fixture.rates(body="[models\n"), contextlib.redirect_stderr(err):
            sm.rates_for("x")
            sm.rates_for("y")
        self.assertEqual(err.getvalue().count("pricing nothing"), 1)
        self.assertIn(sm.RATES_KEY, err.getvalue())

    def test_the_table_keys_by_bare_id_and_refuses_a_duplicate(self):
        entry = {"input": 1, "output": 2, "cache_read": 3, "cache_write_1h": 4}
        rates, refusals = sm.table_rates({"us.anthropic.claude-x-v1:0": entry})
        self.assertEqual((rates, refusals), ({"claude-x": sm.Rates(1, 2, 3, 4)}, []))
        rates, refusals = sm.table_rates(
            {"claude-x": entry, "us.anthropic.claude-x-v1:0": entry, "ok": entry}
        )
        self.assertEqual(list(rates), ["ok"])
        self.assertEqual(len(refusals), 2)
        self.assertTrue(all("duplicate id claude-x" in r for r in refusals))


class CostingByModel(unittest.TestCase):
    """Costing's per-model rollups, past the loader's own tests."""

    MILLION_EACH = Costing.MILLION_EACH

    def test_rollup_names_each_sub_agent_model_and_prices_it_at_its_row(self):
        # A fan-out's shape: a judgment lane on Fable, a mechanical lane on
        # Sonnet. Unequal output, so swapping the two rows changes the total.
        agg = sm.SessionAggregator()
        agg.ingest_main_line(
            assistant_with_id("m1", '{"output_tokens":1000000}', "", "claude-opus-5-5")
        )
        agg.ingest_subagent_line(
            "lens-security",
            assistant_with_id(
                "msg_sec", '{"output_tokens":1000000}', "", "claude-fable-5-1"
            ),
        )
        agg.ingest_subagent_line(
            "lens-naming",
            assistant_with_id(
                "msg_name", '{"output_tokens":3000000}', "", "claude-sonnet-5-5"
            ),
        )
        report = agg.finish(sm.SUBSTRATE_BEDROCK)
        self.assertEqual(report["unpriced_models"], [])
        # 1M Fable output plus 3M Sonnet; the swapped attribution is 176.00.
        self.assertAlmostEqual(report["subagent_cost"].total(), 55.00 + 33.00)
        self.assertAlmostEqual(report["total_cost"].total(), 22.00 + 55.00 + 33.00)

        by_agent = {a.agent: a.models() for a in report["subagents"]}
        self.assertEqual(
            by_agent,
            {
                "lens-security": ["claude-fable-5-1"],
                "lens-naming": ["claude-sonnet-5-5"],
            },
        )
        md = sm.to_markdown(report, "s")
        self.assertIn("| agent | model | turns |", md)
        self.assertIn("| lens-security | `claude-fable-5-1` | 1 |", md)
        self.assertIn("| lens-naming | `claude-sonnet-5-5` | 1 |", md)
        rows = {
            a["agent"]: a["models"] for a in json.loads(sm.to_json(report))["subagents"]
        }
        self.assertEqual(rows["lens-naming"], ["claude-sonnet-5-5"])

    def test_a_sub_agent_that_switched_models_lists_both_heaviest_first(self):
        line = sm.SubAgentLine(
            agent="lens",
            by_model={
                "claude-sonnet-5-5": sm.Tokens(output=10),
                "claude-fable-5-1": sm.Tokens(output=1_000),
                "<synthetic>": sm.Tokens(),
            },
        )
        # The zero-usage synthetic record bills nothing, so it is not listed.
        self.assertEqual(line.models(), ["claude-fable-5-1", "claude-sonnet-5-5"])

    def test_a_sub_agent_with_no_billed_model_renders_a_dash(self):
        # Only a zero-usage synthetic record: the row stays, the model reads
        # as absent rather than vanishing.
        agg = sm.SessionAggregator()
        agg.ingest_main_line(assistant_with_id("m1", '{"output_tokens":1000}', ""))
        agg.ingest_subagent_line(
            "lens-idle",
            assistant_with_id(
                "msg_idle", '{"input_tokens":0,"output_tokens":0}', "", "<synthetic>"
            ),
        )
        md = sm.to_markdown(agg.finish(sm.SUBSTRATE_BEDROCK), "s")
        self.assertIn("| lens-idle | — | 1 |", md)


class SubstrateDetection(unittest.TestCase):
    """Resolving the billing substrate from the marker a launch writes."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.base = pathlib.Path(self._tmp.name) / "dropset"
        self.markers = self.base / sm.SUBSTRATE_DIR
        self.markers.mkdir(parents=True)
        self.worktree = f"{self.base}{sm.WORKTREE_SEGMENT}eng-1364"

    def tearDown(self):
        self._tmp.cleanup()

    def _write(self, tag: str, value: str) -> None:
        (self.markers / tag).write_text(value, encoding="utf-8")

    def _record(self, cwd: str | None = None) -> str:
        """One assistant record carrying a `cwd`, which is what the substrate
        lookup keys off."""
        return json.dumps(
            {
                "type": "assistant",
                "cwd": self.worktree if cwd is None else cwd,
                "message": {
                    "role": "assistant",
                    "usage": {"output_tokens": 1},
                    "content": [],
                },
            }
        )

    def test_a_dot_dot_tag_is_refused(self):
        # `tag` is interpolated into the marker path, so the two names that
        # would leave the marker directory are rejected outright rather than
        # relying on a read of the parent happening to raise.
        self.assertIsNone(sm.tag_from_cwd(f"{self.base}{sm.WORKTREE_SEGMENT}../x"))
        self.assertIsNone(sm.tag_from_cwd(f"{self.base}{sm.WORKTREE_SEGMENT}."))

    def test_an_empty_head_is_not_read_as_a_relative_path(self):
        # `Path("")` is `.`, which would turn the marker lookup into a relative
        # read against whatever directory the mining process runs from.
        self.assertIsNone(sm.base_repo_from_cwd(f"{sm.WORKTREE_SEGMENT}eng-1"))

    def test_a_path_ending_at_the_segment_is_not_called_a_base_repo_session(self):
        # Base resolves but no tag does: malformed, not a base-repo session.
        substrate, reason = sm.resolve_substrate(f"{self.base}{sm.WORKTREE_SEGMENT}")
        self.assertEqual(substrate, sm.SUBSTRATE_SUBSCRIPTION)
        self.assertIn("no worktree tag", reason)
        self.assertNotIn("base-repo", reason)

    def test_a_malformed_marker_degrades_to_subscription_rather_than_raising(self):
        # A strict UTF-8 read raises `UnicodeDecodeError` (a `ValueError`, not an
        # `OSError`), and nothing up the call chain handles it — so catching only
        # `OSError` let a torn marker write kill the entire report.
        (self.markers / "eng-1364").write_bytes(b"\xff\xfe bedrock")
        substrate, _ = sm.resolve_substrate(self.worktree)
        self.assertEqual(substrate, sm.SUBSTRATE_SUBSCRIPTION)

    def test_an_unrecognized_marker_is_truncated_in_the_reason(self):
        self._write("eng-1364", "x" * 200)
        _, reason = sm.resolve_substrate(self.worktree)
        self.assertIn("unrecognized marker", reason)
        self.assertLess(len(reason), 100)

    def test_derives_the_tag_and_base_from_a_worktree_path(self):
        self.assertEqual(sm.tag_from_cwd(self.worktree), "eng-1364")
        self.assertEqual(sm.base_repo_from_cwd(self.worktree), self.base)

    def test_a_nested_path_inside_the_worktree_still_resolves(self):
        deeper = f"{self.worktree}/frontend/src"
        self.assertEqual(sm.tag_from_cwd(deeper), "eng-1364")
        self.assertEqual(sm.base_repo_from_cwd(deeper), self.base)

    def test_a_base_repo_session_has_no_tag(self):
        self.assertIsNone(sm.tag_from_cwd(str(self.base)))
        self.assertIsNone(sm.base_repo_from_cwd(str(self.base)))

    def test_a_recorded_bedrock_marker_is_read(self):
        self._write("eng-1364", "bedrock\n")
        self.assertEqual(sm.read_substrate_marker(self.worktree), "bedrock")
        substrate, reason = sm.resolve_substrate(self.worktree)
        self.assertEqual(substrate, sm.SUBSTRATE_BEDROCK)
        self.assertIn("launch verb", reason)

    def test_a_retired_subscription_marker_is_read(self):
        self._write("eng-1364", "seat\n")
        substrate, _ = sm.resolve_substrate(self.worktree)
        self.assertEqual(substrate, sm.SUBSTRATE_SUBSCRIPTION)

    def test_a_recorded_anthropic_marker_reads_as_the_subscription_branch(self):
        # The launcher's current spelling for the subscription substrate.
        self._write("eng-1364", "anthropic\n")
        substrate, reason = sm.resolve_substrate(self.worktree)
        self.assertEqual(substrate, sm.SUBSTRATE_SUBSCRIPTION)
        self.assertIn("launch verb", reason)

    def test_an_absent_marker_reads_as_subscription(self):
        # Matches `_dropset_substrate_read` in `.claude/shell/init.zsh`, and fails
        # toward the branch that prints no dollar figure.
        self.assertIsNone(sm.read_substrate_marker(self.worktree))
        substrate, reason = sm.resolve_substrate(self.worktree)
        self.assertEqual(substrate, sm.SUBSTRATE_SUBSCRIPTION)
        self.assertIn("no substrate marker", reason)

    def test_a_base_repo_session_is_a_subscription_verb(self):
        substrate, reason = sm.resolve_substrate(str(self.base))
        self.assertEqual(substrate, sm.SUBSTRATE_SUBSCRIPTION)
        self.assertIn("base-repo", reason)

    def _write_session(self, session_id, text):
        (self.markers / "sessions").mkdir(parents=True, exist_ok=True)
        (self.markers / "sessions" / session_id).write_text(text, encoding="utf-8")

    def test_a_base_repo_session_record_is_read(self):
        # A Bedrock `schedule` is a base-repo session: before the per-session
        # record it had no marker and read as the subscription, unpriced.
        self._write_session("sid-1", "bedrock\n")
        substrate, reason = sm.resolve_substrate(str(self.base), "sid-1")
        self.assertEqual(substrate, sm.SUBSTRATE_BEDROCK)
        self.assertIn("launch verb", reason)
        # Another session in the same checkout is not affected.
        substrate, _ = sm.resolve_substrate(str(self.base), "sid-2")
        self.assertEqual(substrate, sm.SUBSTRATE_SUBSCRIPTION)

    def test_a_session_record_beats_a_relaunched_tag_marker(self):
        # The relaunch blind spot: a later anthropic launch rewrote the tag
        # marker, which must not reclassify the earlier Bedrock session.
        self._write("eng-1364", "anthropic\n")
        self._write_session("sid-1", "bedrock\n")
        self.assertEqual(sm.read_substrate_marker(self.worktree, "sid-1"), "bedrock")
        # No record for this one: the tag marker still answers.
        self.assertEqual(sm.read_substrate_marker(self.worktree, "sid-2"), "anthropic")
        # And the reason names which of the two decided.
        substrate, reason = sm.resolve_substrate(self.worktree, "sid-1")
        self.assertEqual(substrate, sm.SUBSTRATE_BEDROCK)
        self.assertIn(sm.MARKER_SESSION, reason)
        substrate, reason = sm.resolve_substrate(self.worktree, "sid-2")
        self.assertEqual(substrate, sm.SUBSTRATE_SUBSCRIPTION)
        self.assertIn(sm.MARKER_TAG, reason)

    def test_a_base_repo_session_record_prices_on_the_bedrock_branch(self):
        # End to end: a Bedrock `schedule` transcript in the base checkout gets a
        # dollar headline once its session record exists.
        self._write_session("sid-plan", "bedrock\n")
        transcript = self.base / "sid-plan.jsonl"
        transcript.write_text(
            json.dumps(
                {
                    "type": "assistant",
                    "cwd": str(self.base),
                    "message": {
                        "id": "m1",
                        "model": "claude-opus-5-5",
                        "role": "assistant",
                        "usage": {"input_tokens": 1000, "output_tokens": 1000},
                        "content": [],
                    },
                }
            )
            + "\n",
            encoding="utf-8",
        )
        report = sm.aggregate(transcript, "sid-plan")
        self.assertEqual(report["substrate"], sm.SUBSTRATE_BEDROCK)
        self.assertIn(sm.MARKER_SESSION, report["substrate_reason"])
        self.assertIn("at Bedrock rates", sm.to_markdown(report, "sid-plan"))

    def test_an_unrecognized_marker_fails_toward_subscription(self):
        self._write("eng-1364", "vertex")
        substrate, reason = sm.resolve_substrate(self.worktree)
        self.assertEqual(substrate, sm.SUBSTRATE_SUBSCRIPTION)
        self.assertIn("unrecognized", reason)

    def test_a_missing_cwd_is_subscription_rather_than_a_crash(self):
        substrate, _ = sm.resolve_substrate(None)
        self.assertEqual(substrate, sm.SUBSTRATE_SUBSCRIPTION)

    def test_an_explicit_substrate_beats_a_contradicting_marker(self):
        # The whole point of the `--substrate` escape hatch: a worktree that was
        # pruned may have taken its marker with it, and an absent marker reads
        # as the subscription, so an operator must be able to assert bedrock over what the
        # marker says.
        self._write("eng-1364", "bedrock")
        agg = sm.SessionAggregator()
        agg.ingest_main_line(self._record())
        report = agg.finish(sm.SUBSTRATE_SUBSCRIPTION)
        self.assertEqual(report["substrate"], sm.SUBSTRATE_SUBSCRIPTION)
        self.assertEqual(report["substrate_reason"], "given explicitly")

    def test_the_override_reaches_the_report_through_aggregate(self):
        # Covers `aggregate`'s value into `finish`. Asserted as a PAIR, so it
        # fails if the override is ignored *or* if the marker is. The remaining
        # hop — argparse into `aggregate` — is covered by the CLI test below,
        # deliberately separately: calling `aggregate` directly cannot pin it.
        self._write("eng-1364", "bedrock")
        transcript = pathlib.Path(self._tmp.name) / "session.jsonl"
        transcript.write_text(self._record() + "\n", encoding="utf-8")

        overridden = sm.aggregate(transcript, "session", sm.SUBSTRATE_SUBSCRIPTION)
        self.assertEqual(overridden["substrate"], sm.SUBSTRATE_SUBSCRIPTION)

        from_marker = sm.aggregate(transcript, "session")
        self.assertEqual(from_marker["substrate"], sm.SUBSTRATE_BEDROCK)

    def test_the_session_id_reaches_the_lookup_through_aggregate(self):
        # A Bedrock `schedule`: base-repo cwd, so only the session record answers.
        # Drop `session_id` from `aggregate`'s `finish` call and this reads as the subscription.
        self._write_session("plan-sid", "bedrock\n")
        transcript = pathlib.Path(self._tmp.name) / "plan-sid.jsonl"
        transcript.write_text(self._record(str(self.base)) + "\n", encoding="utf-8")
        report = sm.aggregate(transcript, "plan-sid")
        self.assertEqual(report["substrate"], sm.SUBSTRATE_BEDROCK)

    def test_the_cli_flag_reaches_the_report(self):
        # The one hop no direct-call test can reach: argparse's value into
        # `aggregate`. Drop `args.substrate` from that call and every other test
        # in this class still passes, while the documented pruned-worktree
        # recovery silently stops working. Asserted as a pair, as above.
        self._write("eng-1364", "bedrock")
        home = pathlib.Path(self._tmp.name) / "claude"
        project = home / "projects" / "slug"
        project.mkdir(parents=True)
        (project / "mined.jsonl").write_text(self._record() + "\n", encoding="utf-8")

        def run(argv: list[str]) -> dict:
            buf = io.StringIO()
            with mock.patch.dict(os.environ, {"CLAUDE_CONFIG_DIR": str(home)}):
                with contextlib.redirect_stdout(buf):
                    self.assertEqual(sm.main(argv), 0)
            return json.loads(buf.getvalue())

        base = ["--session-id", "mined", "--json"]
        self.assertEqual(run(base)["substrate"], sm.SUBSTRATE_BEDROCK)
        self.assertEqual(
            run([*base, "--substrate", "subscription"])["substrate"],
            sm.SUBSTRATE_SUBSCRIPTION,
        )

    def test_the_cwd_comes_from_the_transcript(self):
        self._write("eng-1364", "bedrock")
        agg = sm.SessionAggregator()
        agg.ingest_main_line(self._record())
        report = agg.finish()
        self.assertEqual(report["cwd"], self.worktree)
        self.assertEqual(report["substrate"], sm.SUBSTRATE_BEDROCK)


class SubstrateRendering(unittest.TestCase):
    """A subscription session must never be handed a worker-rate dollar figure."""

    def _report(self, substrate: str) -> dict:
        agg = sm.SessionAggregator()
        agg.ingest_main_line(
            assistant(
                '{"input_tokens":10,"output_tokens":500000,'
                '"cache_creation_input_tokens":100,"cache_read_input_tokens":900}',
                "",
            )
        )
        return agg.finish(substrate)

    def test_a_bedrock_session_leads_with_dollars(self):
        md = sm.to_markdown(self._report(sm.SUBSTRATE_BEDROCK), "abcd1234")
        self.assertIn("This session cost about $", md)
        self.assertIn("your configured rates for `claude-opus-5`", md)
        self.assertIn("Cost breakdown", md)

    def test_an_unpriced_bedrock_session_names_the_model_and_no_figure(self):
        agg = sm.SessionAggregator()
        agg.ingest_main_line(assistant('{"output_tokens":1000}', "", "claude-x"))
        report = agg.finish(sm.SUBSTRATE_BEDROCK)
        md = sm.to_markdown(report, "abcd1234")
        self.assertIn("**Cost withheld**", md)
        self.assertIn("`claude-x`", md)
        self.assertNotIn("$", md)
        # The token profile survives; only the dollar figure is withheld.
        self.assertIn("**Totals**", md)
        parsed = json.loads(sm.to_json(report))
        self.assertIsNone(parsed["total_cost"])
        self.assertEqual(parsed["unpriced_models"], ["claude-x"])

    def test_a_mixed_session_names_every_priced_model(self):
        agg = sm.SessionAggregator()
        agg.ingest_main_line(assistant('{"output_tokens":1000}', "", "claude-opus-5"))
        agg.ingest_main_line(
            assistant('{"output_tokens":1000}', "", "claude-haiku-5-5")
        )
        md = sm.to_markdown(agg.finish(sm.SUBSTRATE_BEDROCK), "abcd1234")
        self.assertIn(
            "your configured rates for `claude-haiku-5-5`, `claude-opus-5`", md
        )

    def test_a_subscription_session_on_an_unpriced_model_withholds_like_bedrock(self):
        # No Bedrock row means no figure at Bedrock rates either: the subscription
        # branch refuses by name, exactly as the Bedrock one does.
        agg = sm.SessionAggregator()
        agg.ingest_main_line(assistant('{"output_tokens":1000}', "", "claude-x"))
        report = agg.finish(sm.SUBSTRATE_SUBSCRIPTION)
        md = sm.to_markdown(report, "abcd1234")
        self.assertIsNone(report["total_cost"])
        self.assertNotIn("$", md)
        self.assertIn("**Cost withheld**", md)
        self.assertIn("billed to the Claude subscription", md)

    def test_json_carries_the_per_model_split(self):
        agg = sm.SessionAggregator()
        agg.ingest_main_line(assistant('{"output_tokens":7}', "", "claude-opus-5-5"))
        agg.ingest_subagent_line(
            "lens",
            assistant_with_id("msg_lens", '{"cache_read_input_tokens":9}', ""),
        )
        parsed = json.loads(sm.to_json(agg.finish(sm.SUBSTRATE_BEDROCK)))
        self.assertEqual(parsed["totals"]["by_model"]["claude-opus-5-5"]["output"], 7)
        self.assertEqual(
            parsed["subagents"][0]["by_model"]["claude-opus-5"]["cache_read"], 9
        )

    def test_a_subscription_session_is_priced_at_bedrock_rates_and_labelled(self):
        md = sm.to_markdown(self._report(sm.SUBSTRATE_SUBSCRIPTION), "abcd1234")
        # The figure leads, as on Bedrock, but every dollar line says it was
        # never charged, so it cannot be read as a bill line.
        self.assertIn("**This session would have cost about $", md)
        self.assertIn(
            "at Bedrock rates, not billed — your configured rates for `claude-opus-5`",
            md,
        )
        self.assertIn("billed to the Claude subscription", md)
        self.assertNotIn("This session cost about", md)

    def test_both_branches_report_the_totals_and_prefix(self):
        for substrate in (sm.SUBSTRATE_BEDROCK, sm.SUBSTRATE_SUBSCRIPTION):
            md = sm.to_markdown(self._report(substrate), "abcd1234")
            self.assertIn("**Totals**", md)
            self.assertIn("**Prefix**", md)
            self.assertIn("Cache-hit rate", md)

    def test_json_carries_the_substrate_and_the_cost(self):
        parsed = json.loads(sm.to_json(self._report(sm.SUBSTRATE_BEDROCK)))
        self.assertEqual(parsed["substrate"], "bedrock")
        self.assertAlmostEqual(parsed["total_cost"]["output"], 13.75, places=6)
        self.assertEqual(parsed["totals"]["prefix_first"], 1010)
        self.assertIn("substrate_reason", parsed)

    def test_json_still_carries_cost_fields_for_a_subscription_session(self):
        # The numbers are in the JSON on both substrates, for the digest and
        # any other tooling that prices a subscription session.
        parsed = json.loads(sm.to_json(self._report(sm.SUBSTRATE_SUBSCRIPTION)))
        self.assertEqual(parsed["substrate"], "subscription")
        # Assert the VALUES, not merely that the keys exist: the comment above
        # is a claim about the numbers surviving, and a key-existence check
        # stays green if the subscription branch ever zeroes or blanks them.
        self.assertAlmostEqual(parsed["total_cost"]["output"], 13.75, places=6)
        self.assertAlmostEqual(parsed["session_cost"]["output"], 13.75, places=6)
        self.assertIn("subagent_cost", parsed)

    def test_the_rendered_prefix_line_carries_the_peak(self):
        # The peak is only distinguishable from the final prefix on a session
        # that SHRANK, so the single-turn fixture above cannot pin it.
        agg = sm.SessionAggregator()
        for read in (0, 5000, 60):
            agg.ingest_main_line(
                assistant(
                    json.dumps(
                        {
                            "input_tokens": 10,
                            "output_tokens": 1,
                            "cache_read_input_tokens": read,
                        }
                    ),
                    "",
                )
            )
        report = agg.finish(sm.SUBSTRATE_SUBSCRIPTION)
        md = sm.to_markdown(report, "abcd1234")
        self.assertIn("peak 5.0k", md)
        self.assertIn("→ 70 ", md)
        self.assertEqual(json.loads(sm.to_json(report))["totals"]["prefix_max"], 5010)

    def test_a_bedrock_report_names_where_the_substrate_came_from(self):
        # Otherwise an operator-asserted `--substrate bedrock` renders
        # byte-identically to a marker-verified one.
        md = sm.to_markdown(self._report(sm.SUBSTRATE_BEDROCK), "abcd1234")
        self.assertIn("substrate given explicitly", md)

    def test_the_breakdown_says_it_spans_sub_agents(self):
        # The breakdown prices `total_cost` while the Totals line below it counts
        # the main session only; unlabelled, the two invite a wrong ratio.
        md = sm.to_markdown(self._report(sm.SUBSTRATE_BEDROCK), "abcd1234")
        self.assertIn("**Cost breakdown** (all agents)", md)
        self.assertIn("**Totals** (main session)", md)

    def test_the_headline_renders_an_actual_figure(self):
        # The fixture prices to ≈$13.75, so this also pins `money()`'s
        # >= 10.0 branch as it is actually reached through the report.
        md = sm.to_markdown(self._report(sm.SUBSTRATE_BEDROCK), "abcd1234")
        self.assertIn("This session cost about $14", md)


def read_usage(prefix: int, output: int = 0) -> str:
    """A usage block whose whole prefix is a cache read, so the prefix is exact."""
    return json.dumps(
        {
            "input_tokens": 0,
            "output_tokens": output,
            "cache_creation_input_tokens": 0,
            "cache_read_input_tokens": prefix,
        }
    )


def skill_body(name: str, body: str) -> str:
    """The ``isMeta`` user record an invoked skill's entry file arrives as."""
    return json.dumps(
        {
            "type": "user",
            "isMeta": True,
            "message": {
                "role": "user",
                "content": [
                    {
                        "type": "text",
                        "text": f"{sm.SKILL_BODY_PREFIX}/r/.claude/skills/{name}\n\n{body}",
                    }
                ],
            },
        }
    )


def attachment(payload: dict) -> str:
    return json.dumps({"type": "attachment", "attachment": payload})


class ResidentProseLine(unittest.TestCase):
    """Instruction prose is not a tool result, so it needs its own line."""

    def _finish(self, lines: list[str], substrate: str = sm.SUBSTRATE_BEDROCK):
        agg = sm.SessionAggregator()
        for line in lines:
            agg.ingest_main_line(line)
        return agg.finish(substrate)

    def test_each_injection_counts_the_turns_after_it(self):
        report = self._finish(
            [
                attachment(
                    {
                        "type": "instructions",
                        "files": [
                            {
                                "path": "/r/CLAUDE.md",
                                "type": "Project",
                                "content": "a" * 400,
                            },
                            {
                                "path": "/m/MEMORY.md",
                                "type": "AutoMem",
                                "content": "b" * 40,
                            },
                        ],
                    }
                ),
                attachment(
                    {"type": "skill_listing", "content": "c" * 80, "isInitial": True}
                ),
                assistant(read_usage(1000), ""),
                assistant(read_usage(1100), ""),
                skill_body("review-pr", "d" * 4000),
                assistant(read_usage(2100), ""),
                assistant(read_usage(2200), ""),
            ]
        )
        lines = {r.label: r for r in report["resident_prose"].lines}
        self.assertEqual(lines["CLAUDE.md (Project)"].turns, 4)
        self.assertEqual(lines["MEMORY.md (AutoMem)"].turns, 4)
        self.assertEqual(lines["initial"].kind, "skill-listing")
        self.assertEqual(lines["initial"].turns, 4)
        self.assertEqual(lines["review-pr"].kind, "skill")
        self.assertEqual(lines["review-pr"].turns, 2)

    def test_a_dominant_injection_calibrates_the_ratio(self):
        body = skill_body("demo", "x" * 3000)
        size = len(json.loads(body)["message"]["content"][0]["text"].encode())
        # The last request ends at 1000 + 100 output, so 1000 tokens appear.
        report = self._finish(
            [
                assistant(read_usage(1000, output=100), ""),
                body,
                assistant(read_usage(2100), ""),
            ]
        )
        resident = report["resident_prose"]
        self.assertEqual(resident.samples, 1)
        self.assertAlmostEqual(resident.bytes_per_token, size / 1000)

    def test_an_injection_outweighed_by_a_tool_result_is_no_sample(self):
        report = self._finish(
            [
                assistant(
                    read_usage(1000), tool_use("t1", "Read", '{"file_path":"/x"}')
                ),
                tool_result("t1", json.dumps("y" * 5000)),
                skill_body("demo", "small"),
                assistant(read_usage(3000), ""),
            ]
        )
        resident = report["resident_prose"]
        self.assertEqual(resident.samples, 0)
        self.assertEqual(resident.bytes_per_token, sm.BYTES_PER_TOKEN)

    def test_an_injection_before_the_first_request_is_no_sample(self):
        report = self._finish(
            [skill_body("init-pr", "z" * 3000), assistant(read_usage(5000), "")]
        )
        self.assertEqual(report["resident_prose"].samples, 0)

    def _gap(self, tool_bytes: int) -> dict:
        """A gap holding a 2355-byte skill body plus a tool result item of
        53 + ``tool_bytes`` bytes, so the injection's share is set by it.
        """
        return self._finish(
            [
                assistant(
                    read_usage(1000), tool_use("t1", "Read", '{"file_path":"/x"}')
                ),
                tool_result("t1", json.dumps("y" * tool_bytes)),
                skill_body("demo", "x" * 2300),
                assistant(read_usage(2000), ""),
            ]
        )

    def test_the_dominance_threshold_is_the_one_that_decides(self):
        # 78% injection is below the 0.8 bar; 82% clears it.
        self.assertEqual(self._gap(611)["resident_prose"].samples, 0)
        self.assertEqual(self._gap(464)["resident_prose"].samples, 1)

    def _priced(
        self,
        model: str = MODEL,
        substrate: str = sm.SUBSTRATE_BEDROCK,
        prefix: int = 5000,
    ):
        # 4000 bytes over 2 turns at the assumed 4 bytes/token is 2000
        # token-turns; against the default 10000 of input, a 20% share.
        return self._finish(
            [
                attachment(
                    {
                        "type": "instructions",
                        "files": [{"path": "/r/CLAUDE.md", "content": "a" * 4000}],
                    }
                ),
                assistant(read_usage(prefix), "", model=model),
                assistant(read_usage(prefix), "", model=model),
            ],
            substrate,
        )

    def test_a_share_under_the_bar_is_not_a_lever(self):
        # 2000 token-turns against 22222 of input is 9%; against 18182, 11%.
        report = self._priced(prefix=11111)
        self.assertFalse(report["resident_prose"].is_lever())
        md = sm.to_markdown(report, "abcd1234")
        self.assertIn("**Resident instruction prose**", md)
        self.assertNotIn("**Lever**", md)
        self.assertTrue(self._priced(prefix=9091)["resident_prose"].is_lever())

    def test_an_unpriced_bedrock_session_renders_no_resident_figure(self):
        md = sm.to_markdown(self._priced(model="claude-unknown"), "abcd1234")
        self.assertIn("**Resident instruction prose**", md)
        self.assertNotIn("cache-read rate", md)

    def test_token_turns_are_priced_at_the_cache_read_rate(self):
        resident = self._priced()["resident_prose"]
        self.assertEqual(resident.token_turns, 2000)
        self.assertAlmostEqual(resident.share, 0.2)
        self.assertAlmostEqual(
            resident.cost, 2000 / 1_000_000 * rates_fixture.table()[MODEL].cache_read
        )
        self.assertTrue(resident.is_lever())

    def test_an_unpriced_model_withholds_the_figure(self):
        report = self._priced(model="claude-unknown")
        self.assertIsNone(report["resident_prose"].cost)
        self.assertIsNone(json.loads(sm.to_json(report))["resident_prose"]["cost"])

    def test_markdown_renders_the_line_and_the_lever(self):
        md = sm.to_markdown(self._priced(), "abcd1234")
        self.assertIn("**Resident instruction prose**: ≈2.0k token-turns, 20%", md)
        self.assertIn("at the cache-read rate", md)
        self.assertIn("4 bytes/token assumed", md)
        self.assertIn("**Lever**", md)
        self.assertIn("| CLAUDE.md | instructions | 4.0k | 1.0k | 2 | 2.0k |", md)

    def test_a_subscription_sessions_resident_figure_is_labelled_not_billed(self):
        md = sm.to_markdown(
            self._priced(substrate=sm.SUBSTRATE_SUBSCRIPTION), "abcd1234"
        )
        self.assertIn("**Resident instruction prose**", md)
        self.assertIn("at the cache-read rate (at Bedrock rates, not billed)", md)

    def test_a_calibrated_ratio_is_reported_not_judged(self):
        # The skill-size caps are bytes, so a measured ratio says nothing about
        # them: it is reported for the token figures and never flagged.
        report = self._finish(
            [
                assistant(read_usage(1000), ""),
                skill_body("demo", "x" * 2900),
                # About 2.9 bytes per token, the figure first measured on a
                # real `review-pr` injection.
                assistant(read_usage(2000), ""),
            ]
        )
        md = sm.to_markdown(report, "abcd1234")
        self.assertIn("calibrated from 1 skill injection(s)", md)
        self.assertNotIn("**Note**", md)

    def test_json_carries_the_line(self):
        out = json.loads(sm.to_json(self._priced()))["resident_prose"]
        self.assertEqual(out["token_turns"], 2000)
        self.assertEqual(out["by_kind"], {"instructions": 2000})
        self.assertTrue(out["lever"])
        self.assertEqual(out["lines"][0]["byte_turns"], 8000)

    def test_a_session_without_resident_prose_renders_no_line(self):
        md = sm.to_markdown(self._finish([assistant(read_usage(100), "")]), "x")
        self.assertNotIn("Resident instruction prose", md)


def cache_request(at: str, written: int, read: int, msg_id: str) -> str:
    """A billed main-loop request at ``at`` writing ``written`` and reading
    ``read`` prefix tokens from the cache."""
    return json.dumps(
        {
            "type": "assistant",
            "timestamp": at,
            "message": {
                "id": msg_id,
                "role": "assistant",
                "model": MODEL,
                "usage": {
                    "input_tokens": 10,
                    "output_tokens": 100,
                    "cache_creation_input_tokens": written,
                    "cache_read_input_tokens": read,
                },
                "content": [],
            },
        }
    )


class ColdReloadTests(unittest.TestCase):
    """A gap past the TTL then a near-full cache write is one cold reload."""

    def _finish(self, lines: list[str]) -> dict:
        agg = sm.SessionAggregator()
        for line in lines:
            agg.ingest_main_line(line)
        return agg.finish(sm.SUBSTRATE_BEDROCK)

    def test_a_gap_past_the_ttl_then_a_full_write_counts_once(self):
        report = self._finish(
            [
                cache_request("2026-11-20T10:00:00Z", 90_000, 0, "m1"),
                cache_request("2026-11-20T10:02:00Z", 1_000, 90_000, "m2"),
                # Overnight: the cache expired, so the whole prefix re-writes.
                cache_request("2026-11-21T08:00:00Z", 91_000, 0, "m3"),
                cache_request("2026-11-21T08:01:00Z", 500, 91_000, "m4"),
            ]
        )
        cold = report["cold_reloads"]
        self.assertEqual(cold.count, 1)
        self.assertEqual(cold.by_model[MODEL].cache_creation, 91_000)
        write_1h = rates_fixture.table()[MODEL].cache_write_1h
        self.assertAlmostEqual(cold.cost, 91_000 / 1_000_000 * write_1h)
        line = sm.cost_line(report, "2026-11-21")
        self.assertIn(f"- 1 cold reload ({sm.money(cold.cost)})\n", line)
        self.assertIn(
            "**Cold reloads**: 1 (a gap past the 60-minute TTL",
            sm.to_markdown(report, "x"),
        )

    def test_a_gap_inside_the_ttl_is_warm_whatever_it_writes(self):
        report = self._finish(
            [
                cache_request("2026-11-20T10:00:00Z", 90_000, 0, "m1"),
                # 55 minutes: inside the measured hour.
                cache_request("2026-11-20T10:55:00Z", 91_000, 0, "m2"),
            ]
        )
        self.assertEqual(report["cold_reloads"].count, 0)

    def test_a_long_gap_with_a_warm_cache_is_not_cold(self):
        # A context change, not an expiry, re-writes a sliver: below half.
        report = self._finish(
            [
                cache_request("2026-11-20T10:00:00Z", 90_000, 0, "m1"),
                cache_request("2026-11-20T12:00:00Z", 20_000, 90_000, "m2"),
            ]
        )
        self.assertEqual(report["cold_reloads"].count, 0)
        self.assertRegex(sm.to_brief(report, "x"), r"Cold reloads +0\n")
        # First to last record is the wall time, printed before the turns.
        self.assertRegex(sm.to_brief(report, "x"), r"Wall time +2h00m\n +Turns")
        report["day_span"] = sm.DaySpan()
        self.assertNotIn("Wall time", sm.to_brief(report, "x"))

    def test_the_subscription_cost_block_prices_its_cold_reloads(self):
        agg = sm.SessionAggregator()
        agg.ingest_main_line(cache_request("2026-11-20T10:00:00Z", 90_000, 0, "m1"))
        agg.ingest_main_line(cache_request("2026-11-20T14:00:00Z", 90_000, 0, "m2"))
        report = agg.finish(sm.SUBSTRATE_SUBSCRIPTION)
        line = sm.cost_line(report, "d")
        cold = sm.money(report["cold_reloads"].cost)
        self.assertIn(f"- 1 cold reload ({cold})\n", line)
        self.assertIn("- at Bedrock rates, not billed\n", line)

    def test_an_older_stamp_never_winds_the_clock_back(self):
        # A spliced transcript: 10:00, then 12:00, then a stray 09:00, then
        # 12:30 re-writing. Measured from 12:00 the last gap is 30 minutes.
        report = self._finish(
            [
                cache_request("2026-11-20T10:00:00Z", 90_000, 0, "m1"),
                cache_request("2026-11-20T12:00:00Z", 1_000, 90_000, "m2"),
                cache_request("2026-11-20T09:00:00Z", 1_000, 90_000, "m3"),
                cache_request("2026-11-20T12:30:00Z", 91_000, 0, "m4"),
            ]
        )
        # m2 is past the TTL but warm; m4 is inside it from 12:00.
        self.assertEqual(report["cold_reloads"].count, 0)

    def test_json_carries_the_count(self):
        report = self._finish(
            [
                cache_request("2026-11-20T10:00:00Z", 90_000, 0, "m1"),
                cache_request("2026-11-20T14:00:00Z", 90_000, 0, "m2"),
            ]
        )
        self.assertEqual(json.loads(sm.to_json(report))["cold_reloads"]["count"], 1)


class ExitBrief(unittest.TestCase):
    """`--brief` and `--estimate-out`, the shell launcher's exit epilogue."""

    _USAGE = '{"input_tokens":10,"output_tokens":5000,"cache_read_input_tokens":900}'

    def _report(self, substrate: str, model: str = MODEL) -> dict:
        agg = sm.SessionAggregator()
        agg.ingest_main_line(assistant(self._USAGE, "", model))
        return agg.finish(substrate)

    def test_a_session_with_no_branch_prints_a_pure_table(self):
        agg = sm.SessionAggregator()
        agg.ingest_main_line(assistant(self._USAGE, "", MODEL))
        agg.ingest_subagent_line("lens a", assistant(self._USAGE, "", MODEL))
        report = agg.finish(sm.SUBSTRATE_BEDROCK)
        main = sm.money(report["session_cost"].total())
        sub = sm.money(report["subagent_cost"].total())
        self.assertEqual(
            sm.to_brief(report, "abcd1234"),
            "Session abcd1234\n"
            + "".join(
                f"  {label:<16}{value}\n"
                for label, value in (
                    ("Model", MODEL),
                    ("Cost", sm.money(report["total_cost"].total())),
                    ("Main loop", main),
                    ("Sub-agents", sub),
                    ("Turns", "1"),
                    ("Cold reloads", "0"),
                    ("Cache hit", "99%"),
                    ("Final prefix", "910 tokens"),
                    ("Output", "5K tokens"),
                    ("Instructions", "0.0 KB"),
                )
            ),
        )

    def _episode(self, kind, phase, turns, seconds, cost, moved=True):
        return sm.RebaseEpisode(
            kind=kind,
            phase=phase,
            conflicted=False,
            moved=moved,
            at=None,
            index=0,
            seconds=seconds,
            turns=turns,
            cost=cost,
        )

    def _build_report(self):
        report = self._report(sm.SUBSTRATE_BEDROCK)
        report["cwd"] = "/repo/.claude/worktrees/2771"
        report["reached_review"] = True
        report["rebase_episodes"] = [
            self._episode("rebase", "opening", 2, 60, 0.0001),
            self._episode("rebase", "review", 4, 300, 0.0002),
            self._episode("rebase", "queue", 7, 240, 0.0001),
            self._episode("re-enqueue", "queue", 4, 360, 0.0001),
            self._episode("rebase", "review", 1, 5, 0.0, moved=False),
        ]
        return report

    def test_a_build_session_prints_the_build_rows_and_the_episode_table(self):
        report = self._build_report()
        ctx = sm.BriefContext(role="Claude task", target=1000)
        text = sm.to_brief(report, "x", 1348, ctx)
        lines = text.splitlines()
        self.assertEqual(lines[1], "  Role            Claude task")
        self.assertIn("  Changed lines   1,348", lines)
        self.assertIn("  Over PR target  1,000", lines)
        self.assertEqual(lines[-6], "  Opening rebase  yes")
        self.assertEqual(lines[-5], "")
        head, *rows = lines[-4:]
        self.assertEqual(head.split(), ["Count", "Turns", "Time", "Cost", "Share"])
        self.assertEqual(rows[0].split()[2:5], ["1", "2", "1m"])
        self.assertEqual(rows[1].split()[2:5], ["2", "11", "9m"])
        self.assertEqual(rows[2].split()[1:4], ["1", "4", "6m"])

    def test_the_second_table_matches_the_spec_layout(self):
        rows = [
            ("Opening rebase", "1", 2, "1m", 1.09),
            ("Forced rebases", "2", 11, "9m", 2.84),
            ("Re-enqueues", "1", 4, "6m", 1.31),
            ("After close", "", 3, "1m", 1.12),
        ]
        self.assertEqual(
            sm._table(rows, 6.93),
            "                  Count  Turns  Time  Cost   Share\n"
            "  Opening rebase      1      2    1m  $1.09    16%\n"
            "  Forced rebases      2     11    9m  $2.84    41%\n"
            "  Re-enqueues         1      4    6m  $1.31    19%\n"
            "  After close                3    1m  $1.12    16%\n",
        )

    def test_a_placeholder_stands_for_a_missing_time_or_cost(self):
        text = sm._table([("Re-enqueues", "1", 4, sm.duration(None), None)], 6.93)
        self.assertIn("-", text.splitlines()[1].split()[3])
        self.assertEqual(text.splitlines()[1].split()[-2:], ["-", "-"])

    def test_the_aggregator_marks_a_session_that_reached_review(self):
        use = tool_use(
            "g1",
            "Bash",
            json.dumps(
                {"command": "python3 .claude/tools/verify_head.py --gate-out x"}
            ),
        )
        agg = sm.SessionAggregator()
        agg.ingest_main_line(assistant(self._USAGE, use))
        agg.ingest_main_line(
            json.dumps(
                {
                    "type": "user",
                    "message": {
                        "role": "user",
                        "content": [
                            {
                                "type": "tool_result",
                                "tool_use_id": "g1",
                                "content": "ok",
                            }
                        ],
                    },
                }
            )
        )
        self.assertTrue(agg.finish(sm.SUBSTRATE_BEDROCK)["reached_review"])
        self.assertFalse(self._report(sm.SUBSTRATE_BEDROCK)["reached_review"])

    def test_the_context_reads_the_target_and_the_opening_switch(self):
        report = self._report(sm.SUBSTRATE_BEDROCK)
        values = {
            "breakdown.pr_target_lines_product": 500,
            "breakdown.pr_target_lines_claude": 300,
            "review.opening_rebase": False,
        }
        with mock.patch.object(sm, "_config", values.get):
            ctx = sm.brief_context(report, "sid", pathlib.Path("/none"), 9)
        # No recorded launch kind plans as a product task.
        self.assertEqual((ctx.target, ctx.opening_off), (500, True))
        with mock.patch.object(sm, "_config", lambda key: None):
            ctx = sm.brief_context(report, "sid", pathlib.Path("/none"), 9)
        self.assertEqual((ctx.target, ctx.opening_off), (1000, False))

    def test_each_kind_of_task_reads_its_own_target_key(self):
        self.assertEqual(sm.target_key("claude"), "breakdown.pr_target_lines_claude")
        self.assertEqual(sm.target_key("product"), "breakdown.pr_target_lines_product")
        self.assertEqual(sm.target_key(None), "breakdown.pr_target_lines_product")

    def test_no_row_carries_text_after_its_value(self):
        text = sm.to_brief(self._build_report(), "x", 1348, sm.BriefContext())
        first = text.split("\n\n")[0].splitlines()[1:]
        for row in first:
            label, _, value = row.strip().partition("  ")
            self.assertNotIn(" · ", row)
            self.assertNotIn(",  ", row)
            self.assertTrue(value.strip(), row)

    def test_the_target_row_prints_only_past_the_target(self):
        report = self._build_report()
        under = sm.to_brief(report, "x", 800, sm.BriefContext())
        self.assertNotIn("Over PR target", under)
        over = sm.to_brief(report, "x", 801, sm.BriefContext(target=800))
        self.assertIn("Over PR target  800", over)

    def test_the_opening_rebase_row_names_why_it_did_not_run(self):
        report = self._build_report()
        report["rebase_episodes"] = []
        off = sm.to_brief(report, "x", 5, sm.BriefContext(opening_off=True))
        self.assertIn("Opening rebase  no, switched off", off)
        idle = sm.to_brief(report, "x", 5, sm.BriefContext())
        self.assertIn("Opening rebase  no, main had not moved", idle)
        report["reached_review"] = False
        self.assertNotIn("Opening rebase", sm.to_brief(report, "x", 5))

    def test_a_backgrounded_opening_rebase_reads_unknown_not_no(self):
        report = self._build_report()
        report["rebase_episodes"] = []
        report["opening_rebase_unknown"] = True
        text = sm.to_brief(report, "x", 5, sm.BriefContext())
        self.assertIn("Opening rebase  unknown, ran in the background", text)
        report["rebase_episodes"] = [
            sm.RebaseEpisode(
                kind="rebase",
                phase="opening",
                conflicted=False,
                moved=True,
                at=None,
                index=0,
            )
        ]
        text = sm.to_brief(report, "x", 5, sm.BriefContext())
        self.assertIn("Opening rebase  yes", text)
        report["rebase_episodes"] = [
            sm.RebaseEpisode(
                kind="rebase",
                phase="opening",
                conflicted=False,
                moved=False,
                at=None,
                index=0,
            )
        ]
        text = sm.to_brief(report, "x", 5, sm.BriefContext())
        self.assertIn("Opening rebase  unknown, ran in the background", text)

    def test_the_opening_rebase_row_carries_the_tools_own_outcome(self):
        report = self._build_report()
        for lead, said in sm.TOOL_OUTCOMES.items():
            hit = sm._TOOL_OUTCOME_RE.search(f"rebase: {lead}origin/main")
            self.assertIsNotNone(hit, lead)
            self.assertEqual(sm.TOOL_OUTCOMES[hit.group(1)], said)
        report["rebase_episodes"] = [
            sm.RebaseEpisode(
                kind="rebase",
                phase="opening",
                conflicted=False,
                moved=False,
                at=None,
                index=0,
                outcome=sm.TOOL_OUTCOMES["HELD"],
            )
        ]
        text = sm.to_brief(report, "x", 5, sm.BriefContext())
        self.assertIn("Opening rebase  no, held for a predicted conflict", text)

    def test_a_session_with_no_episode_prints_no_second_table(self):
        report = self._build_report()
        report["rebase_episodes"] = []
        self.assertNotIn("\n\n", sm.to_brief(report, "x", 5))

    def test_the_exit_print_adds_only_the_after_close_row(self):
        report = self._build_report()
        in_session = sm.to_brief(report, "x", 5, sm.BriefContext())
        turns = report["totals"].turns
        total = report["total_cost"].total()
        report["day_span"] = sm.DaySpan(last="2026-12-15T10:02:00")
        exit_print = sm.to_brief(
            report,
            "x",
            5,
            sm.BriefContext(in_session=(turns - 3, total / 2, "2026-12-15T10:01:00")),
        )
        self.assertTrue(exit_print.startswith(in_session.split("\n\n")[0]))
        last = exit_print.splitlines()[-1].split()
        self.assertEqual(last[:3], ["After", "close", "3"])
        self.assertEqual(last[3], "1m")
        self.assertEqual(last[-1], "50%")
        # Missing figures leave the row out.
        self.assertEqual(sm.to_brief(report, "x", 5, sm.BriefContext()), in_session)

    def test_a_daily_role_has_no_build_rows_and_adds_its_day(self):
        report = self._build_report()
        ctx = sm.BriefContext(role="Scheduler", daily=(12.5, 3))
        lines = sm.to_brief(report, "x", 1348, ctx).splitlines()
        self.assertEqual(lines[4], f"  Cost today      {sm.money(12.5)}")
        self.assertEqual(lines[5], "  Cycles today    3")
        text = "\n".join(lines)
        for gone in ("Changed lines", "Opening rebase", "Forced rebases"):
            self.assertNotIn(gone, text)

    def test_an_architect_record_adds_its_rows_once_it_exists(self):
        report = self._report(sm.SUBSTRATE_BEDROCK)
        self.assertNotIn("Rounds", sm.to_brief(report, "x"))
        report["architect"] = {
            "rounds": 3,
            "questions": 11,
            "ticks": 7,
            "spec_lines": 240,
            "tasks_filed": 9,
        }
        lines = sm.to_brief(report, "x").splitlines()
        self.assertEqual(
            [ln.split(None, 1)[0] for ln in lines[-5:]],
            ["Rounds", "Questions", "Ticks", "Spec", "Tasks"],
        )
        self.assertIn("  Tasks filed     9", lines)

    def test_the_full_report_opens_with_the_block_and_lists_each_episode(self):
        report = self._build_report()
        block = sm.to_brief(report, "x", 5)
        md = sm.to_markdown(report, "x", block)
        self.assertLess(md.index("Session x"), md.index("**Totals**"))
        self.assertIn("**Episodes**:", md)
        self.assertEqual(md.count("\n- rebase, "), 4)
        self.assertIn("- re-enqueue, queue: 4 turns, 6m", md)

    def test_the_in_session_record_round_trips_for_the_exit_print(self):
        with tempfile.TemporaryDirectory() as tmp:
            report = self._report(sm.SUBSTRATE_BEDROCK)
            report["cwd"] = f"{tmp}/.claude/worktrees/2771"
            report["day_span"] = sm.DaySpan(last="2026-12-15T10:01:00")
            self.assertIsNone(sm.kept_in_session(report["cwd"], "sid-1"))
            sm.keep_in_session(report, "sid-1")
            turns, cost, at = sm.kept_in_session(report["cwd"], "sid-1")
            self.assertEqual(turns, report["totals"].turns)
            self.assertAlmostEqual(cost, report["total_cost"].total())
            self.assertEqual(at, "2026-12-15T10:01:00")

    def test_a_role_is_named_by_its_verb_and_a_tasks_kind(self):
        self.assertEqual(sm.role_name("task", "claude"), "Claude task")
        self.assertEqual(sm.role_name("task", "product"), "Product task")
        self.assertEqual(sm.role_name("schedule", None), "Scheduler")
        self.assertIsNone(sm.role_name(None, None))

    def test_the_build_line_leaves_out_what_does_not_apply(self):
        self.assertEqual(sm.build_line(1, None), "1 rebase")
        self.assertEqual(sm.build_line(None, 12), "12 changed lines")
        self.assertEqual(sm.build_line(0, 12), "0 rebases · 12 changed lines")
        # A worktree session that built no PR (an architect's) prints none.
        self.assertIsNone(sm.build_line(0, 0))
        self.assertIsNone(sm.build_line(None, 0))
        self.assertIsNone(sm.build_line(None, None))

    def _bash_session(self, command: str, result: str) -> dict:
        agg = sm.SessionAggregator()
        use = tool_use("t1", "Bash", json.dumps({"command": command}))
        agg.ingest_main_line(assistant(self._USAGE, use))
        agg.ingest_main_line(
            json.dumps(
                {
                    "type": "user",
                    "message": {
                        "role": "user",
                        "content": [
                            {
                                "type": "tool_result",
                                "tool_use_id": "t1",
                                "content": result,
                            }
                        ],
                    },
                }
            )
        )
        report = agg.finish(sm.SUBSTRATE_BEDROCK)
        report["cwd"] = "/repo/.claude/worktrees/2771"
        return report

    def test_a_committed_rebase_tool_that_moved_the_branch_counts(self):
        moved = (
            "rebase-overlap | base gained 6 commit(s) | rebase: onto origin/main "
            "(signed); 2 overlap file(s) merged complete"
        )
        for command in (
            "python3 .claude/tools/rebase_overlap.py --base main --pr --rebase",
            "python3 .claude/tools/review_diff.py --base main --out x --rebase --verify",
        ):
            with self.subTest(command=command):
                self.assertEqual(sm.rebase_count(self._bash_session(command, moved)), 1)

    def test_a_rebase_tool_result_records_its_outcome_on_the_episode(self):
        cases = (
            ("rebase: HELD, predicted conflict in a.rs; x", False, "HELD"),
            ("rebase: nothing to replay, already on origin/main", False, "onto "),
            ("rebase: onto origin/main (signed)", True, "onto "),
        )
        command = "python3 .claude/tools/rebase_overlap.py --base main --pr --rebase"
        for text, moved, lead in cases:
            with self.subTest(text=text):
                report = self._bash_session(command, f"rebase-overlap | {text}")
                (episode,) = report["rebase_episodes"]
                self.assertEqual(episode.phase, "opening")
                self.assertEqual(episode.moved, moved)
                if "nothing to replay" in text:
                    lead = "nothing to replay"
                self.assertEqual(episode.outcome, sm.TOOL_OUTCOMES[lead])

    def test_a_hand_rebase_has_no_tool_outcome(self):
        report = self._bash_session(
            "git rebase origin/main", "Successfully rebased and updated"
        )
        (episode,) = report["rebase_episodes"]
        self.assertIsNone(episode.outcome)

    def test_a_moved_rebase_overrides_an_earlier_no_verdict_in_the_row(self):
        report = self._build_report()
        stopped_at = dict(kind="rebase", phase="opening", conflicted=False, at=None)
        report["rebase_episodes"] = [
            sm.RebaseEpisode(
                moved=False,
                index=0,
                outcome=sm.TOOL_OUTCOMES["HELD"],
                **stopped_at,
            ),
            sm.RebaseEpisode(moved=True, index=1, **stopped_at),
        ]
        text = sm.to_brief(report, "x", 5, sm.BriefContext())
        self.assertIn("Opening rebase  yes", text)
        self.assertNotIn("held", text)

    def test_the_row_reads_the_latest_tool_verdict(self):
        report = self._build_report()
        base = dict(kind="rebase", phase="opening", conflicted=False, at=None)
        report["rebase_episodes"] = [
            sm.RebaseEpisode(
                moved=False,
                index=0,
                outcome=sm.TOOL_OUTCOMES["HELD"],
                **base,
            ),
            sm.RebaseEpisode(
                moved=False,
                index=1,
                outcome=sm.TOOL_OUTCOMES["SKIPPED"],
                **base,
            ),
        ]
        text = sm.to_brief(report, "x", 5, sm.BriefContext())
        self.assertIn("Opening rebase  no, switched off", text)
        self.assertNotIn("held", text)

    def test_a_rebase_tool_that_moved_nothing_counts_none(self):
        report = self._bash_session(
            "python3 .claude/tools/rebase_overlap.py --base main --pr --rebase",
            'rebase-overlap | base gained 0 commit(s) | {"outcome": "up-to-date"}',
        )
        self.assertEqual(sm.rebase_count(report), 0)
        # The same tool without --rebase never rebases.
        report = self._bash_session(
            "python3 .claude/tools/review_diff.py --base main --out x",
            "rebase: onto origin/main",
        )
        self.assertEqual(sm.rebase_count(report), 0)

    def test_the_bootstrap_counts_only_a_rebase_that_moved(self):
        command = "python3 .claude/tools/init_pr_bootstrap.py --tag 2943"
        step = '{{"step": "rebase", "status": "ok", "detail": "{}"}}'
        noop = step.format("Current branch eng-2943 is up to date.")
        moved = step.format("Successfully rebased and updated refs/heads/eng-2943.")
        self.assertEqual(sm.rebase_count(self._bash_session(command, noop)), 0)
        self.assertEqual(sm.rebase_count(self._bash_session(command, moved)), 1)

    def test_a_backgrounded_rebase_tool_leaves_the_count_out(self):
        report = self._bash_session(
            "python3 .claude/tools/review_diff.py --base main --rebase --verify",
            "Command running in background with ID: b1. Output is being written to: x",
        )
        self.assertIsNone(sm.rebase_count(report))
        self.assertIn("  Changed lines   40", sm.to_brief(report, "x", 40).splitlines())

    def test_a_backgrounded_rebase_tool_marks_the_full_report_incomplete(self):
        report = self._bash_session(
            "python3 .claude/tools/review_diff.py --base main --rebase --verify",
            "Command running in background with ID: b1. Output is being written to: x",
        )
        md = sm.to_markdown(report, "x")
        self.assertIn(
            "**Rebases**: none seen, a backgrounded rebase tool not counted", md
        )
        self.assertNotIn("**Rebases**: none\n", md)

    def test_rebases_are_counted_only_for_a_session_with_a_branch(self):
        report = self._report(sm.SUBSTRATE_BEDROCK)
        report["rebases"] = [types.SimpleNamespace(kind="rebase")]
        report["cwd"] = "/repo"
        self.assertIsNone(sm.rebase_count(report))
        report["cwd"] = "/repo/.claude/worktrees/2771"
        self.assertEqual(sm.rebase_count(report), 1)

    def test_the_brief_labels_no_rate_and_has_no_digest_coda(self):
        for substrate in (sm.SUBSTRATE_BEDROCK, sm.SUBSTRATE_SUBSCRIPTION):
            brief = sm.to_brief(self._report(substrate), "abcd1234")
            self.assertNotIn("Bedrock rates", brief)
            self.assertNotIn("not billed", brief)
            self.assertNotIn("digest", brief)

    def test_kilo_rounds_to_the_thousand(self):
        self.assertEqual(sm.kilo(412_400), "412K")
        self.assertEqual(sm.kilo(58_600), "59K")
        self.assertEqual(sm.kilo(1_240_000), "1.2M")
        self.assertEqual(sm.kilo(999), "999")
        # Rounding up to a thousand thousand is a million, never 1000K.
        self.assertEqual(sm.kilo(999_500), "1.0M")
        self.assertEqual(sm.kilo(999_499), "999K")

    def test_a_withheld_block_names_the_model_and_prints_no_dollars(self):
        report = self._report(sm.SUBSTRATE_BEDROCK, "claude-x")
        lines = sm.to_brief(report, "a").splitlines()
        self.assertEqual(lines[0], "Session a")
        self.assertIn("  Model           claude-x", lines)
        self.assertIn("  Cost            withheld, no rate for claude-x", lines)
        self.assertFalse(any("$" in ln for ln in lines), lines)
        self.assertFalse(any("Main loop" in ln or "Sub-agents" in ln for ln in lines))

    def test_a_partly_rated_top_line_names_the_exclusion_before_the_model(self):
        agg = sm.SessionAggregator()
        agg.ingest_main_line(assistant(self._USAGE, "", MODEL))
        agg.ingest_subagent_line("lens", assistant(self._USAGE, "", "claude-x"))
        report = agg.finish(sm.SUBSTRATE_BEDROCK)
        lines = sm.to_brief(report, "a").splitlines()
        self.assertIn(f"  Model           {MODEL}", lines)
        self.assertIn(
            "  Cost            {} (excluding claude-x, no rate)".format(
                sm.money(report["total_cost"].total())
            ),
            lines,
        )

    def test_the_final_prefix_is_the_last_billed_request(self):
        agg = sm.SessionAggregator()
        agg.ingest_main_line(
            assistant_with_id("m1", '{"input_tokens":1000,"output_tokens":2000}', "")
        )
        agg.ingest_main_line(
            assistant_with_id(
                "m2",
                '{"input_tokens":10,"cache_read_input_tokens":411990,'
                '"output_tokens":56000}',
                "",
            )
        )
        brief = sm.to_brief(agg.finish(sm.SUBSTRATE_BEDROCK), "x")
        self.assertIn("  Final prefix    412K tokens\n", brief)
        self.assertIn("  Output          58K tokens\n", brief)

    def test_sub_agents_are_one_total_with_nothing_after_it(self):
        agg = sm.SessionAggregator()
        agg.ingest_main_line(assistant(self._USAGE, "", MODEL))
        agg.ingest_subagent_line("lens a", assistant(self._USAGE, "", MODEL))
        agg.ingest_subagent_line(
            "survey", assistant(self._USAGE, "", "claude-haiku-5-5")
        )
        report = agg.finish(sm.SUBSTRATE_BEDROCK)
        brief = sm.to_brief(report, "x")
        self.assertIn(
            "  Sub-agents      {}\n".format(sm.money(report["subagent_cost"].total())),
            brief,
        )

    def test_the_bedrock_cost_block_is_a_headline_over_a_list(self):
        bedrock = self._report(sm.SUBSTRATE_BEDROCK)
        self.assertEqual(
            sm.cost_line(bedrock, "2026-10-27", 412),
            "**Cost actual**: {} estimate, 2026-10-27\n\n"
            "- at Bedrock rates\n"
            "- 1 turns, cache-hit 99%\n"
            "- 0 cold reloads\n"
            "- 412 changed lines\n".format(sm.money(bedrock["total_cost"].total())),
        )

    def test_the_subscription_cost_block_is_priced_and_not_billed(self):
        subscription = self._report(sm.SUBSTRATE_SUBSCRIPTION)
        self.assertEqual(
            sm.cost_line(subscription, "2026-10-27"),
            "**Cost actual**: {} estimate, 2026-10-27\n\n"
            "- at Bedrock rates, not billed\n"
            "- 1 turns, cache-hit 99%\n"
            "- 0 cold reloads\n".format(sm.money(subscription["total_cost"].total())),
        )

    def test_the_withheld_cost_block_keeps_the_list(self):
        withheld = sm.cost_line(self._report(sm.SUBSTRATE_BEDROCK, "claude-x"), "d")
        self.assertEqual(
            withheld,
            "**Cost actual**: withheld, no rate for claude-x, d\n\n"
            "- at Bedrock rates\n"
            "- 1 turns, cache-hit 99%\n"
            "- 0 cold reloads\n",
        )

    def test_the_withheld_cost_block_leaves_its_cold_reloads_unpriced(self):
        report = self._report(sm.SUBSTRATE_BEDROCK, "claude-x")
        report["cold_reloads"] = sm.ColdReloads(count=1, cost=4.2)
        line = sm.cost_line(report, "d")
        self.assertIn("- 1 cold reload\n", line)
        self.assertNotIn("$", line)

    def test_no_emphasis_span_wraps_a_newline_in_the_cost_block(self):
        for line in sm.cost_line(self._report(sm.SUBSTRATE_BEDROCK), "d", 9).split(
            "\n"
        ):
            self.assertEqual(line.count("**") % 2, 0, line)

    def test_the_changed_lines_row_is_absent_without_a_branch(self):
        report = self._report(sm.SUBSTRATE_BEDROCK)
        for changed in (None, 0):
            self.assertNotIn("changed lines", sm.cost_line(report, "d", changed))

    def test_changed_lines_is_none_for_a_base_repo_cwd(self):
        with mock.patch.object(sm.subprocess, "run") as run:
            self.assertIsNone(sm.changed_lines("/repo"))
            self.assertIsNone(sm.changed_lines(None))
        run.assert_not_called()

    def test_changed_lines_sums_added_and_deleted_from_the_merge_base(self):
        done = mock.Mock(stdout="10\t2\ta.py\n-\t-\tlogo.png\n3\t0\tb.md\n")
        cwd = "/repo/.claude/worktrees/2771"
        with mock.patch.object(sm.subprocess, "run", return_value=done) as run:
            self.assertEqual(sm.changed_lines(cwd), 15)
        self.assertEqual(
            run.call_args.args[0],
            ["git", "-C", cwd, "diff", "--numstat", "origin/main...HEAD"],
        )

    def test_the_changed_lines_record_outlives_the_worktree(self):
        with tempfile.TemporaryDirectory() as tmp:
            cwd = f"{tmp}/.claude/worktrees/2771"
            with mock.patch.object(sm, "changed_lines", return_value=412):
                self.assertEqual(sm.recorded_changed_lines(cwd, "sid-1"), 412)
            # The close removed the worktree: git cannot answer, the record can.
            with mock.patch.object(sm, "changed_lines", return_value=None):
                self.assertEqual(sm.recorded_changed_lines(cwd, "sid-1"), 412)
                self.assertIsNone(sm.recorded_changed_lines(cwd, "sid-2"))
            # A base-repo session has no branch and leaves no record.
            with mock.patch.object(sm, "changed_lines", return_value=None):
                self.assertIsNone(sm.recorded_changed_lines(tmp, "sid-1"))

    def test_changed_lines_is_none_when_git_fails(self):
        failed = sm.subprocess.CalledProcessError(128, "git")
        with mock.patch.object(sm.subprocess, "run", side_effect=failed):
            self.assertIsNone(sm.changed_lines("/repo/.claude/worktrees/2771"))

    def test_an_unpriced_model_withholds_the_figure(self):
        report = self._report(sm.SUBSTRATE_BEDROCK, "claude-x")
        self.assertIn("withheld, no rate for claude-x", sm.to_brief(report, "a"))
        self.assertIsNone(sm.estimate_record(report, "sid")["cost_usd"])

    def test_main_prints_the_block_under_brief(self):
        # The launcher's argv must reach `to_brief`, which the shell suite
        # (python3 stubbed) cannot see.
        with tempfile.TemporaryDirectory() as tmp:
            home = pathlib.Path(tmp)
            slug = home / "projects" / "some-slug"
            slug.mkdir(parents=True)
            (slug / "sid-1.jsonl").write_text(
                assistant(self._USAGE, "") + "\n", encoding="utf-8"
            )
            stdout = io.StringIO()
            with (
                mock.patch.dict(os.environ, {"CLAUDE_CONFIG_DIR": str(home)}),
                contextlib.redirect_stdout(stdout),
            ):
                rc = sm.main(
                    [
                        "--brief",
                        "--session-id",
                        "sid-1",
                        "--substrate",
                        sm.SUBSTRATE_BEDROCK,
                    ]
                )
        self.assertEqual(rc, 0)
        # Not a terminal, so the markdown form a closing message pastes.
        lines = stdout.getvalue().splitlines()
        self.assertEqual(lines[0], "**Session sid**", lines)
        self.assertEqual(lines[1:3], ["", "```text"], lines)
        self.assertTrue(lines[-2].startswith("  Instructions"), lines)
        self.assertEqual(lines[-1], "```", lines)

    def test_markdown_bolds_the_top_line_and_fences_the_rest_as_text(self):
        block = "Session a: $1.00 · m\n  3 turns\n  Main loop $1.00\n"
        self.assertEqual(
            sm.brief_for_markdown(block),
            "**Session a: $1.00 · m**\n\n```text\n  3 turns\n  Main loop $1.00\n```\n",
        )

    def test_the_close_tools_brief_is_the_markdown_form(self):
        # `close_session.py` carries `session_brief` as its `brief` field,
        # which the chore and post-merge closes paste into a message.
        block = "Session a: $1.00 · m\n  3 turns\n"
        with (
            mock.patch.object(sm, "resolve_transcript", lambda _sid: None),
            mock.patch.object(sm, "aggregate", lambda *_: {"cwd": None}),
            mock.patch.object(sm, "recorded_changed_lines", lambda *_: None),
            mock.patch.object(sm, "to_brief", lambda *_: block),
        ):
            self.assertEqual(sm.session_brief("sid-1"), sm.brief_for_markdown(block))

    def test_a_terminal_bolds_only_the_top_line(self):
        block = "Session a: $1.00 · m\n  3 turns\n"
        with mock.patch.dict(os.environ, {"NO_COLOR": ""}):
            shown = sm.brief_for_terminal(block)
        self.assertEqual(shown, f"{sm.BOLD}Session a: $1.00 · m{sm.RESET}\n  3 turns\n")
        with mock.patch.dict(os.environ, {"NO_COLOR": "1"}):
            self.assertEqual(sm.brief_for_terminal(block), block)

    def test_main_on_a_terminal_prints_no_markdown(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = pathlib.Path(tmp)
            slug = home / "projects" / "some-slug"
            slug.mkdir(parents=True)
            (slug / "sid-1.jsonl").write_text(
                assistant(self._USAGE, "") + "\n", encoding="utf-8"
            )
            stdout = io.StringIO()
            stdout.isatty = lambda: True
            env = {"CLAUDE_CONFIG_DIR": str(home), "NO_COLOR": ""}
            with (
                mock.patch.dict(os.environ, env),
                contextlib.redirect_stdout(stdout),
            ):
                sm.main(["--brief", "--session-id", "sid-1"])
        lines = stdout.getvalue().splitlines()
        self.assertEqual(lines[0], f"{sm.BOLD}{lines[0][4:-4]}{sm.RESET}", lines)
        self.assertNotIn("```", stdout.getvalue())
        self.assertTrue(lines[-1].startswith("  Instructions"), lines)

    def test_main_writes_the_sidecar_and_prints_only_the_brief(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = pathlib.Path(tmp)
            slug = home / "projects" / "some-slug"
            slug.mkdir(parents=True)
            (slug / "sid-1.jsonl").write_text(
                assistant(self._USAGE, "") + "\n", encoding="utf-8"
            )
            out_path = home / "state" / "sessions" / "sid-1.estimate"
            stdout = io.StringIO()
            with (
                mock.patch.dict(os.environ, {"CLAUDE_CONFIG_DIR": str(home)}),
                contextlib.redirect_stdout(stdout),
            ):
                rc = sm.main(
                    [
                        "--brief",
                        "--session-id",
                        "sid-1",
                        "--substrate",
                        sm.SUBSTRATE_BEDROCK,
                        "--estimate-out",
                        str(out_path),
                    ]
                )
            self.assertEqual(rc, 0)
            self.assertTrue(stdout.getvalue().startswith("**Session sid**"))
            self.assertNotIn("## Session metrics", stdout.getvalue())
            record = json.loads(out_path.read_text(encoding="utf-8"))
        report = self._report(sm.SUBSTRATE_BEDROCK)
        self.assertEqual(record["session_id"], "sid-1")
        self.assertEqual(record["substrate"], sm.SUBSTRATE_BEDROCK)
        self.assertEqual(record["cost_usd"], round(report["total_cost"].total(), 6))
        self.assertEqual(record["turns"], 1)
        self.assertIn("written_at", record)


class UnresolvableSession(unittest.TestCase):
    def test_a_missing_transcript_is_one_line_not_a_traceback(self):
        with tempfile.TemporaryDirectory() as tmp:
            (pathlib.Path(tmp) / "projects").mkdir()
            stderr = io.StringIO()
            with (
                mock.patch.dict(os.environ, {"CLAUDE_CONFIG_DIR": tmp}),
                contextlib.redirect_stderr(stderr),
            ):
                rc = sm.main(["--cost-line", "--session-id", "sid-gone"])
        self.assertEqual(rc, 1)
        self.assertTrue(stderr.getvalue().startswith("session-metrics: no estimate"))

    def test_brief_and_cost_line_are_exclusive(self):
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            sm.main(["--brief", "--cost-line", "--session-id", "sid"])


class SessionIdDefault(unittest.TestCase):
    """`--session-id` defaults to `$CLAUDE_SESSION_ID`, so the closing tail
    is one call; with neither, the tool refuses rather than guessing."""

    def setUp(self):
        # A hermetic Claude home, so the newest-transcript fallback never
        # reads the running session's own live transcript.
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = pathlib.Path(tmp.name)
        (self.home / "projects").mkdir()
        patcher = mock.patch.object(sm, "claude_home", lambda: self.home)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.project = self.home / "projects" / sm.slugify(pathlib.Path.cwd())

    def _transcript(self, stem, age_s=0.0):
        self.project.mkdir(parents=True, exist_ok=True)
        path = self.project / f"{stem}.jsonl"
        path.write_text("{}\n", encoding="utf-8")
        when = time.time() - age_s
        os.utime(path, (when, when))
        return path

    def test_resolution_order(self):
        env = {"CLAUDE_SESSION_ID": "sid-env"}
        self.assertEqual(sm.resolve_session_id("sid-flag", env), ("sid-flag", "flag"))
        self.assertEqual(sm.resolve_session_id(None, env), ("sid-env", "env"))
        blank = {"CLAUDE_SESSION_ID": "  "}
        self.assertEqual(sm.resolve_session_id(None, blank), (None, None))
        self.assertEqual(sm.resolve_session_id(None, {}), (None, None))

    def test_a_resume_falls_back_to_the_one_fresh_transcript(self):
        self._transcript("sid-live")
        self._transcript("sid-yesterday", age_s=sm.NEWEST_WINDOW_S + 60)
        # A sub-agent transcript lives a level down and never counts.
        nested = self.project / "sid-live" / "subagents"
        nested.mkdir(parents=True)
        (nested / "agent-1.jsonl").write_text("{}\n", encoding="utf-8")
        self.assertEqual(sm.resolve_session_id(None, {}), ("sid-live", "newest"))
        # A flag or the env still wins over the fallback.
        env = {"CLAUDE_SESSION_ID": "sid-env"}
        self.assertEqual(sm.resolve_session_id(None, env), ("sid-env", "env"))

    def test_two_fresh_transcripts_are_ambiguous_and_refused(self):
        self._transcript("sid-a")
        self._transcript("sid-b", age_s=30)
        self.assertEqual(sm.resolve_session_id(None, {}), (None, "ambiguous"))
        stderr = io.StringIO()
        with (
            mock.patch.dict(os.environ, {"CLAUDE_SESSION_ID": ""}),
            contextlib.redirect_stderr(stderr),
            self.assertRaises(SystemExit) as raised,
        ):
            sm.main(["--brief"])
        self.assertEqual(raised.exception.code, 2)
        self.assertIn("more than one transcript", stderr.getvalue())

    def test_the_fallback_id_is_named_on_stderr(self):
        self._transcript("sid-live")
        stderr = io.StringIO()
        with (
            mock.patch.dict(os.environ, {"CLAUDE_SESSION_ID": ""}),
            contextlib.redirect_stderr(stderr),
            contextlib.redirect_stdout(io.StringIO()),
        ):
            sm.main(["--cost-line"])
        self.assertIn("session id: sid-live (via newest)", stderr.getvalue())

    def test_env_id_is_used_and_named_on_stderr(self):
        with tempfile.TemporaryDirectory() as tmp:
            (pathlib.Path(tmp) / "projects").mkdir()
            stderr = io.StringIO()
            env = {"CLAUDE_CONFIG_DIR": tmp, "CLAUDE_SESSION_ID": "sid-env"}
            with (
                mock.patch.dict(os.environ, env),
                contextlib.redirect_stderr(stderr),
            ):
                rc = sm.main(["--cost-line"])
        # Resolved from the env, then priced (here: no transcript on disk).
        self.assertEqual(rc, 1)
        self.assertIn("session id: sid-env (via env)", stderr.getvalue())
        self.assertIn("sid-env", stderr.getvalue().splitlines()[-1])

    def test_neither_flag_nor_env_refuses(self):
        stderr = io.StringIO()
        with (
            mock.patch.dict(os.environ, {"CLAUDE_SESSION_ID": ""}),
            contextlib.redirect_stderr(stderr),
            self.assertRaises(SystemExit) as raised,
        ):
            sm.main(["--brief"])
        self.assertEqual(raised.exception.code, 2)
        self.assertIn("no session id", stderr.getvalue())


class ExitBriefSidecarFailure(unittest.TestCase):
    """A sidecar that cannot be written keeps the brief and exits 0, so the
    launcher does not print "no session estimate" under a printed figure."""

    def test_an_unwritable_sidecar_is_not_a_failed_estimate(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = pathlib.Path(tmp)
            slug = home / "projects" / "some-slug"
            slug.mkdir(parents=True)
            (slug / "sid-2.jsonl").write_text(
                assistant(ExitBrief._USAGE, "") + "\n", encoding="utf-8"
            )
            blocker = home / "not-a-dir"
            blocker.write_text("", encoding="utf-8")
            stdout, stderr = io.StringIO(), io.StringIO()
            with (
                mock.patch.dict(os.environ, {"CLAUDE_CONFIG_DIR": str(home)}),
                contextlib.redirect_stdout(stdout),
                contextlib.redirect_stderr(stderr),
            ):
                rc = sm.main(
                    [
                        "--brief",
                        "--session-id",
                        "sid-2",
                        "--estimate-out",
                        str(blocker / "sessions" / "sid-2.estimate"),
                    ]
                )
        self.assertEqual(rc, 0)
        self.assertTrue(stdout.getvalue().startswith("**Session sid**"))
        self.assertIn("estimate sidecar not written", stderr.getvalue())


class MoneyFormatting(unittest.TestCase):
    """`money()`'s thresholds are otherwise unpinned, and transposing its format
    specs would render every session's headline wrong with a green suite."""

    def test_each_threshold_picks_its_own_precision(self):
        self.assertEqual(sm.money(0.004), "$0.004")
        self.assertEqual(sm.money(0.5), "$0.500")
        self.assertEqual(sm.money(5.25), "$5.25")
        self.assertEqual(sm.money(12.4), "$12")

    def test_the_boundaries_take_the_coarser_form(self):
        self.assertEqual(sm.money(1.0), "$1.00")
        self.assertEqual(sm.money(10.0), "$10")


def stamped(line: str, timestamp: str) -> str:
    """A fixture record with its record-level timestamp set."""
    rec = json.loads(line)
    rec["timestamp"] = timestamp
    return json.dumps(rec)


class DaySlices(unittest.TestCase):
    """A session spanning UTC days is sliced per day, from its own stamps."""

    def _finish(self, since=None):
        agg = sm.SessionAggregator(since)
        write = '{"cache_creation_input_tokens":1000,"output_tokens":10}'
        read = '{"cache_read_input_tokens":1000,"output_tokens":10}'
        for msg_id, usage, stamp in (
            ("m1", write, "2026-10-22T23:00:00.000Z"),
            ("m2", read, "2026-10-22T23:30:00.000Z"),
            # Resumed the next UTC day: the cache is cold, so this re-writes.
            ("m3", write, "2026-10-23T08:00:00.000Z"),
            ("m4", read, "2026-10-23T08:05:00.000Z"),
        ):
            agg.ingest_main_line(stamped(assistant_with_id(msg_id, usage, ""), stamp))
        agg.ingest_subagent_line(
            "lens",
            stamped(assistant_with_id("s1", read, ""), "2026-10-23T08:01:00.000Z"),
        )
        return agg.finish(sm.SUBSTRATE_BEDROCK)

    def test_each_day_carries_its_own_turns_and_tokens(self):
        days = self._finish()["days"]
        self.assertEqual(list(days), ["2026-10-22", "2026-10-23"])
        self.assertEqual(days["2026-10-22"].turns, 2)
        self.assertEqual(days["2026-10-23"].main[MODEL].cache_creation, 1000)
        self.assertEqual(days["2026-10-23"].subagents[MODEL].cache_read, 1000)

    def test_only_a_later_days_first_request_is_the_rewarm(self):
        days = self._finish()["days"]
        self.assertEqual(days["2026-10-22"].rewarm, {})
        self.assertEqual(days["2026-10-23"].rewarm[MODEL].cache_creation, 1000)

    def test_since_bounds_the_slices_but_not_the_totals(self):
        report = self._finish(since=sm.utc_stamp("2026-10-23T00:00:00+00:00"))
        self.assertEqual(list(report["days"]), ["2026-10-23"])
        # The re-warm is still seen: the earlier day opened it, unsliced.
        self.assertIn(MODEL, report["days"]["2026-10-23"].rewarm)
        self.assertEqual(report["totals"].turns, 4)

    def test_utc_stamp_normalizes_offsets(self):
        self.assertEqual(
            sm.utc_stamp("2026-10-22T17:00:00-07:00"), "2026-10-23T00:00:00"
        )
        self.assertEqual(
            sm.utc_stamp("2026-10-23T08:00:00.123Z"), "2026-10-23T08:00:00"
        )
        self.assertIsNone(sm.utc_stamp("yesterday"))

    def test_json_carries_the_slices(self):
        parsed = json.loads(sm.to_json(self._finish()))
        self.assertEqual(parsed["days"]["2026-10-23"]["turns"], 2)


def bash(tid: str, command: str) -> str:
    return tool_use(tid, "Bash", json.dumps({"command": command}))


def text_result(tid: str, text: str) -> str:
    """A tool result carrying plain ``text``."""
    return tool_result(tid, json.dumps(text))


class FrictionLines(unittest.TestCase):
    """Rebases and the day span, each with the main-session spend after it."""

    USAGE = '{"input_tokens":1000000,"output_tokens":0}'
    ONE = rates_fixture.table()[MODEL].input

    def _finish(self, steps):
        """``steps`` of ``(stamp, line)``; each assistant line is one billed
        message of a million fresh input tokens."""
        agg = sm.SessionAggregator()
        for stamp, line in steps:
            agg.ingest_main_line(stamped(line, stamp))
        return agg.finish(sm.SUBSTRATE_BEDROCK)

    def _turn(self, msg_id, tools=""):
        return assistant_with_id(msg_id, self.USAGE, tools)

    def test_a_backgrounded_rebase_tool_keeps_the_seen_events(self):
        report = self._finish(
            [
                (
                    "2026-10-26T10:00:00Z",
                    self._turn("m1", bash("t1", "git rebase origin/main")),
                ),
                ("2026-10-26T10:00:05Z", tool_result("t1", '"Successfully rebased"')),
                (
                    "2026-10-26T10:01:00Z",
                    self._turn(
                        "m2",
                        bash(
                            "t2",
                            "python3 .claude/tools/review_diff.py --base main"
                            " --rebase --verify",
                        ),
                    ),
                ),
                (
                    "2026-10-26T10:01:05Z",
                    tool_result(
                        "t2",
                        '"Command running in background with ID: b1.'
                        ' Output is being written to: x"',
                    ),
                ),
                ("2026-10-26T10:02:00Z", self._turn("m3")),
            ]
        )
        self.assertTrue(report["rebases_unknown"])
        md = sm.to_markdown(report, "x")
        self.assertIn(
            "**Rebases**: 1 rebase(s) seen, a backgrounded rebase tool not"
            " counted, 0 re-enqueue(s) — rebase at 10:00 UTC",
            md,
        )

    def test_two_rebases_report_two_each_with_its_after_cost(self):
        report = self._finish(
            [
                (
                    "2026-10-26T10:00:00Z",
                    self._turn("m1", bash("t1", "git rebase origin/main")),
                ),
                ("2026-10-26T10:00:05Z", tool_result("t1", '"Successfully rebased"')),
                ("2026-10-26T10:01:00Z", self._turn("m2")),
                (
                    "2026-10-26T10:02:00Z",
                    self._turn("m3", bash("t2", "git pull --rebase origin main")),
                ),
                ("2026-10-26T10:02:05Z", tool_result("t2", '"Successfully rebased"')),
                ("2026-10-26T10:03:00Z", self._turn("m4")),
            ]
        )
        events = report["rebases"]
        self.assertEqual([e.kind for e in events], ["rebase", "rebase"])
        # After the first: m2, m3, m4. After the second: m4 alone.
        self.assertAlmostEqual(events[0].cost, 3 * self.ONE)
        self.assertAlmostEqual(events[1].cost, self.ONE)
        self.assertEqual(events[1].after[MODEL].input, 1_000_000)
        md = sm.to_markdown(report, "x")
        self.assertIn(
            "**Rebases**: 2 rebase(s), 0 re-enqueue(s) — rebase at 10:00 UTC", md
        )
        parsed = json.loads(sm.to_json(report))
        self.assertEqual(len(parsed["rebases"]), 2)
        self.assertEqual(
            set(parsed["rebases"][1]), {"kind", "at", "after", "after_tokens", "cost"}
        )
        self.assertEqual(parsed["rebases"][1]["after_tokens"], 1_000_000)
        self.assertEqual(parsed["rebases"][1]["after"][MODEL]["input"], 1_000_000)

    GATE = "python3 .claude/tools/review_diff.py --base main --gate-only"
    OPENING = "python3 .claude/tools/rebase_overlap.py --base main --pr --rebase"

    def _episode_steps(self):
        """An opening rebase, two turns, a gate pass, a later hand rebase and
        one turn, with no gate or enqueue after it."""
        return [
            ("2026-10-26T10:00:00Z", self._turn("m1", bash("t1", self.OPENING))),
            (
                "2026-10-26T10:00:05Z",
                text_result("t1", "rebase: onto main, 2 replayed"),
            ),
            ("2026-10-26T10:01:00Z", self._turn("m2")),
            ("2026-10-26T10:02:00Z", self._turn("m3", bash("t2", self.GATE))),
            ("2026-10-26T10:02:30Z", text_result("t2", "gate: ready")),
            ("2026-10-26T10:03:00Z", self._turn("m4")),
            (
                "2026-10-26T10:04:00Z",
                self._turn("m5", bash("t3", "git rebase origin/main")),
            ),
            ("2026-10-26T10:04:10Z", text_result("t3", "Successfully rebased")),
            ("2026-10-26T10:05:00Z", self._turn("m6")),
        ]

    def test_an_episode_sums_only_the_turns_between_its_markers(self):
        first, second = self._finish(self._episode_steps())["rebase_episodes"]
        # m2 and m3 (the turn that ran the gate) precede the pass; m4 is after.
        self.assertEqual((first.turns, first.open), (2, False))
        self.assertAlmostEqual(first.cost, 2 * self.ONE)
        self.assertEqual(first.input, 2_000_000)
        self.assertEqual(first.seconds, 145)
        self.assertEqual(first.prefix, 1_000_000)
        self.assertAlmostEqual(first.after_cost, 5 * self.ONE)
        # No gate or enqueue after the second: it runs to the end, open.
        self.assertEqual((second.turns, second.open), (1, True))
        self.assertAlmostEqual(second.cost, self.ONE)
        self.assertEqual(second.seconds, 50)

    def test_episodes_partition_the_session_across_a_stand_down(self):
        steps = [("2026-10-26T10:00:00Z", self._turn("m0", bash("g0", self.GATE)))]
        steps.append(("2026-10-26T10:00:10Z", text_result("g0", "gate: ready")))
        # Four rebases with no gate pass between them, one turn each; a
        # stand-down and resume of 12 hours sits between the second and third.
        days = ["2026-10-26T10", "2026-10-26T11", "2026-10-26T23", "2026-10-27T00"]
        for n, hour in enumerate(days):
            steps.append(
                (
                    f"{hour}:01:00Z",
                    self._turn(f"r{n}", bash(f"t{n}", "git rebase origin/main")),
                )
            )
            steps.append(
                (f"{hour}:01:05Z", text_result(f"t{n}", "Successfully rebased"))
            )
            steps.append((f"{hour}:02:00Z", self._turn(f"w{n}")))
        steps.append(("2026-10-27T00:10:00Z", self._turn("end")))
        report = self._finish(steps)
        forced = [e for e in report["rebase_episodes"] if e.forced()]
        self.assertEqual(len(forced), 4)
        # Each turn belongs to one episode: the rows' turns never exceed the
        # session's: each episode starts after the turn that ran its rebase.
        self.assertLessEqual(sum(e.turns for e in forced), report["totals"].turns)
        self.assertEqual(sum(e.turns for e in forced), 8)
        self.assertAlmostEqual(sum(e.cost for e in forced), 8 * self.ONE)
        # The 12-hour resume gap is no episode's time.
        self.assertLess(sum(e.seconds for e in forced), 3 * 3600)

    def test_the_opening_rebase_and_a_later_one_are_one_of_each_class(self):
        first, second = self._finish(self._episode_steps())["rebase_episodes"]
        self.assertEqual((first.phase, second.phase), ("opening", "review"))
        self.assertFalse(first.forced())
        self.assertTrue(second.forced())

    def test_the_lint_gate_run_is_not_the_merge_gate(self):
        lint = "python3 .claude/tools/verify_head.py --gate-out g.json --base main"
        retry = "python3 .claude/tools/verify_head.py --print-doctest-retry x.log"
        steps = [
            ("2026-10-26T10:00:00Z", self._turn("m1", bash("t1", "git rebase main"))),
            ("2026-10-26T10:00:05Z", text_result("t1", "Successfully rebased")),
            ("2026-10-26T10:01:00Z", self._turn("m2", bash("t2", lint))),
            (
                "2026-10-26T10:01:05Z",
                text_result("t2", "Command running in background with ID: b1."),
            ),
            ("2026-10-26T10:02:00Z", self._turn("m3", bash("t3", retry))),
            ("2026-10-26T10:02:05Z", text_result("t3", "retry: cargo test")),
            ("2026-10-26T10:03:00Z", self._turn("m4", bash("t4", "git rebase main"))),
            ("2026-10-26T10:03:05Z", text_result("t4", "Successfully rebased")),
        ]
        first, second = self._finish(steps)["rebase_episodes"]
        self.assertEqual((first.phase, second.phase), ("opening", "review"))
        # Neither a backgrounded lint nor a retry hint is a gate pass.
        self.assertTrue(first.open)

    def test_a_fresh_gate_probe_is_a_gate_pass_and_no_rebase(self):
        probe = "python3 .claude/tools/review_diff.py --base main --gate-only --rebase --verify"
        steps = self._episode_steps()[:3] + [
            ("2026-10-26T10:02:00Z", self._turn("m3", bash("t2", probe))),
            (
                "2026-10-26T10:02:30Z",
                text_result("t2", "rebase: already on origin/main"),
            ),
            ("2026-10-26T10:03:00Z", self._turn("m4")),
        ]
        [episode] = self._finish(steps)["rebase_episodes"]
        self.assertEqual((episode.open, episode.turns), (False, 2))

    def test_the_gate_and_queue_phases_follow_the_merge_gate_and_the_enqueue(self):
        verify = "python3 .claude/tools/ci_runs.py gate --pr 9 --base main --ready"
        steps = self._episode_steps()[:5] + [
            ("2026-10-26T10:03:00Z", self._turn("m4", bash("t4", verify))),
            ("2026-10-26T10:03:30Z", text_result("t4", "verify: ok")),
            ("2026-10-26T10:04:00Z", self._turn("m5", bash("t5", "git rebase main"))),
            ("2026-10-26T10:04:10Z", text_result("t5", "Successfully rebased")),
            (
                "2026-10-26T10:05:00Z",
                self._turn("m6", bash("t6", "gh pr merge 9 --auto --squash")),
            ),
            ("2026-10-26T10:05:10Z", text_result("t6", "enqueued")),
            ("2026-10-26T10:06:00Z", self._turn("m7", bash("t7", "git rebase main"))),
            ("2026-10-26T10:06:10Z", text_result("t7", "Successfully rebased")),
            ("2026-10-26T10:07:00Z", self._turn("m8")),
        ]
        phases = [e.phase for e in self._finish(steps)["rebase_episodes"]]
        self.assertEqual(phases, ["opening", "gate", "queue"])

    def test_a_rebase_that_moved_nothing_is_recorded_and_counted_nowhere(self):
        report = self._finish(
            [
                (
                    "2026-10-26T10:00:00Z",
                    self._turn("m1", bash("t1", "git rebase origin/main")),
                ),
                (
                    "2026-10-26T10:00:05Z",
                    text_result("t1", "Current branch x is up to date."),
                ),
                ("2026-10-26T10:01:00Z", self._turn("m2")),
            ]
        )
        [episode] = report["rebase_episodes"]
        self.assertFalse(episode.moved)
        self.assertEqual(report["rebases"], [])

    def test_a_stopped_rebase_is_conflicted(self):
        steps = self._episode_steps()
        steps[1] = (
            steps[1][0],
            text_result("t1", '{"outcome": "stopped"} rebase: onto main'),
        )
        first, _ = self._finish(steps)["rebase_episodes"]
        self.assertTrue(first.conflicted)

    def test_a_backgrounded_rebase_tool_leaves_no_episode_and_the_count_unknown(self):
        steps = self._episode_steps()
        steps[1] = (
            steps[1][0],
            text_result("t1", "Command running in background with ID: b1."),
        )
        report = self._finish(steps)
        self.assertTrue(report["rebases_unknown"])
        self.assertEqual([e.phase for e in report["rebase_episodes"]], ["review"])

    def test_an_errored_gate_leaves_the_episode_open(self):
        rec = json.loads(text_result("t2", "gate: not ready"))
        rec["message"]["content"][0]["is_error"] = True
        steps = self._episode_steps()
        steps[4] = (steps[4][0], json.dumps(rec))
        first, _ = self._finish(steps)["rebase_episodes"]
        self.assertTrue(first.open)

    def test_a_re_enqueue_is_a_queue_episode_and_closes_the_one_before(self):
        enqueue = bash("t4", "gh pr merge 9 --auto --squash")
        again = bash("t6", "gh pr merge 9 --auto --squash")
        steps = self._episode_steps()[:5] + [
            ("2026-10-26T10:03:00Z", self._turn("m4", enqueue)),
            ("2026-10-26T10:03:10Z", text_result("t4", "enqueued")),
            ("2026-10-26T10:04:00Z", self._turn("m5", bash("t5", "git rebase main"))),
            ("2026-10-26T10:04:10Z", text_result("t5", "Successfully rebased")),
            ("2026-10-26T10:05:00Z", self._turn("m6", again)),
            ("2026-10-26T10:05:10Z", text_result("t6", "enqueued")),
            ("2026-10-26T10:06:00Z", self._turn("m7")),
        ]
        _, rebase, requeue = self._finish(steps)["rebase_episodes"]
        self.assertEqual((rebase.phase, rebase.open, rebase.turns), ("queue", False, 1))
        self.assertEqual(
            (requeue.kind, requeue.phase, requeue.open), ("re-enqueue", "queue", True)
        )

    def test_a_bootstrap_that_never_reached_its_rebase_records_nothing(self):
        report = self._finish(
            [
                (
                    "2026-10-26T10:00:00Z",
                    self._turn(
                        "m1",
                        bash(
                            "t1", "python3 .claude/tools/init_pr_bootstrap.py --tag 9"
                        ),
                    ),
                ),
                ("2026-10-26T10:00:05Z", text_result("t1", '{"stopped_at": "auth"}')),
            ]
        )
        self.assertEqual(report["rebase_episodes"], [])

    def test_the_json_carries_the_episode_records(self):
        parsed = json.loads(sm.to_json(self._finish(self._episode_steps())))
        record = parsed["rebase_episodes"][0]
        self.assertEqual(
            set(record),
            {
                "kind", "phase", "conflicted", "moved", "at", "seconds", "turns",
                "cost", "input", "output", "cache_creation", "cache_read",
                "prefix", "after_cost", "open", "live",
            },
        )  # fmt: skip

    def test_an_api_request_blob_is_skipped(self):
        # Claude Code writes the blob, unstamped, before the stamped user
        # record carrying the same result.
        result = tool_result("t1", '"Successfully rebased"')
        blob = json.dumps({**json.loads(result), "type": sm.API_REQUEST_BLOB})
        agg = sm.SessionAggregator()
        agg.ingest_main_line(
            stamped(
                self._turn("m1", bash("t1", "git rebase main")), "2026-10-26T10:00:00Z"
            )
        )
        agg.ingest_main_line(blob)
        agg.ingest_main_line(stamped(result, "2026-10-26T10:00:05Z"))
        report = agg.finish(sm.SUBSTRATE_BEDROCK)
        [event] = report["rebases"]
        self.assertEqual(event.at, "2026-10-26T10:00:05")
        [line] = report["tools"]
        self.assertEqual((line.name, line.calls), ("Bash", 1))
        self.assertEqual(line.result_bytes, sm.value_len("Successfully rebased"))

    def test_friction_skips_an_api_request_blob_fed_directly(self):
        # The fleet walk feeds `Friction` itself, past the aggregator's guard.
        result = json.loads(tool_result("t1", '"Successfully rebased"'))
        friction = sm.Friction()
        turn = self._turn("m1", bash("t1", "git rebase main"))
        friction.observe(json.loads(stamped(turn, "2026-10-26T10:00:00Z")))
        friction.observe({**result, "type": sm.API_REQUEST_BLOB})
        friction.observe({**result, "timestamp": "2026-10-26T10:00:05Z"})
        [event] = friction.events
        self.assertEqual(event.at, "2026-10-26T10:00:05")

    def test_a_noop_or_continued_rebase_is_not_an_event(self):
        report = self._finish(
            [
                (
                    "2026-10-26T10:00:00Z",
                    self._turn("m1", bash("t1", "git rebase origin/main")),
                ),
                (
                    "2026-10-26T10:00:05Z",
                    tool_result("t1", '"Current branch eng-1 is up to date."'),
                ),
                (
                    "2026-10-26T10:01:00Z",
                    self._turn("m2", bash("t2", "git rebase --continue")),
                ),
                ("2026-10-26T10:01:05Z", tool_result("t2", '"ok"')),
            ]
        )
        self.assertEqual(report["rebases"], [])
        self.assertIn("**Rebases**: none", sm.to_markdown(report, "x"))

    def test_only_an_enqueue_after_the_first_is_a_re_enqueue(self):
        report = self._finish(
            [
                (
                    "2026-10-26T10:00:00Z",
                    self._turn("m1", bash("t1", "gh pr merge 5 --auto")),
                ),
                ("2026-10-26T10:00:05Z", tool_result("t1", '""')),
                (
                    "2026-10-26T11:00:00Z",
                    self._turn("m2", bash("t2", "gh pr merge 5 --auto")),
                ),
                ("2026-10-26T11:00:05Z", tool_result("t2", '""')),
                ("2026-10-26T11:01:00Z", self._turn("m3")),
            ]
        )
        self.assertEqual([e.kind for e in report["rebases"]], ["re-enqueue"])
        self.assertAlmostEqual(report["rebases"][0].cost, self.ONE)

    def test_a_backgrounded_wait_tool_enqueue_reaches_the_queue_phase(self):
        wait = (
            "python3 .claude/tools/wait_for_checks.py --enqueue 5"
            " --reviewed-fingerprint abc --then-watch"
        )
        bg = '"Command running in background with ID: b1. Output: x"'
        report = self._finish(
            [
                ("2026-10-26T10:00:00Z", self._turn("m1", bash("t1", wait))),
                ("2026-10-26T10:00:05Z", tool_result("t1", bg)),
                (
                    "2026-10-26T10:30:00Z",
                    self._turn("m2", bash("t2", "git rebase origin/main")),
                ),
                ("2026-10-26T10:30:05Z", tool_result("t2", '"Successfully rebased"')),
            ]
        )
        self.assertEqual([e.phase for e in report["rebase_episodes"]], ["queue"])
        self.assertEqual(report["enqueues_unread"], 1)

    def test_a_second_wait_tool_enqueue_counts_a_re_enqueue(self):
        wait = (
            "python3 .claude/tools/wait_for_checks.py --enqueue 5"
            " --reviewed-fingerprint abc --then-watch"
        )
        bg = '"Command running in background with ID: b1. Output: x"'
        report = self._finish(
            [
                ("2026-10-26T10:00:00Z", self._turn("m1", bash("t1", wait))),
                ("2026-10-26T10:00:05Z", tool_result("t1", bg)),
                ("2026-10-26T11:00:00Z", self._turn("m2", bash("t2", wait))),
                ("2026-10-26T11:00:05Z", tool_result("t2", bg)),
                ("2026-10-26T11:01:00Z", self._turn("m3")),
            ]
        )
        self.assertEqual([e.kind for e in report["rebases"]], ["re-enqueue"])
        self.assertEqual(report["enqueues_unread"], 2)

    def test_two_backgrounded_rebase_tools_are_counted(self):
        tool = "python3 .claude/tools/review_diff.py --base main --rebase --verify"
        bg = '"Command running in background with ID: b1. Output: x"'
        report = self._finish(
            [
                ("2026-10-26T10:00:00Z", self._turn("m1", bash("t1", tool))),
                ("2026-10-26T10:00:05Z", tool_result("t1", bg)),
                ("2026-10-26T10:10:00Z", self._turn("m2", bash("t2", tool))),
                ("2026-10-26T10:10:05Z", tool_result("t2", bg)),
                ("2026-10-26T10:11:00Z", self._turn("m3")),
            ]
        )
        self.assertEqual(report["rebases_unknown_count"], 2)
        self.assertTrue(report["opening_rebase_unknown"])
        self.assertIn(
            "2 backgrounded rebase tools not counted", sm.to_markdown(report, "x")
        )

    def test_a_backgrounded_rebase_after_the_first_gate_is_not_opening(self):
        tool = "python3 .claude/tools/review_diff.py --base main --rebase --verify"
        gate = "python3 .claude/tools/ci_runs.py gate --pr 1 --base main --ready"
        bg = '"Command running in background with ID: b1. Output: x"'
        report = self._finish(
            [
                ("2026-10-26T10:00:00Z", self._turn("m1", bash("t1", gate))),
                ("2026-10-26T10:00:05Z", tool_result("t1", '"ok"')),
                ("2026-10-26T10:10:00Z", self._turn("m2", bash("t2", tool))),
                ("2026-10-26T10:10:05Z", tool_result("t2", bg)),
                ("2026-10-26T10:11:00Z", self._turn("m3")),
            ]
        )
        self.assertEqual(report["rebases_unknown_count"], 1)
        self.assertFalse(report["opening_rebase_unknown"])

    def test_a_plain_fallback_or_an_errored_enqueue_is_not_a_re_enqueue(self):
        failed = json.loads(tool_result("t1", '"GraphQL: error"'))
        failed["message"]["content"][0]["is_error"] = True
        report = self._finish(
            [
                (
                    "2026-10-26T10:00:00Z",
                    self._turn("m1", bash("t1", "gh pr merge 5 --auto")),
                ),
                ("2026-10-26T10:00:05Z", json.dumps(failed)),
                (
                    "2026-10-26T10:01:00Z",
                    self._turn("m2", bash("t2", "gh pr merge 5 --auto")),
                ),
                ("2026-10-26T10:01:05Z", tool_result("t2", '""')),
                # `--auto` did not take, so review-pr's fallback enqueues.
                ("2026-10-26T10:20:00Z", self._turn("m3", bash("t3", "gh pr merge 5"))),
                ("2026-10-26T10:20:05Z", tool_result("t3", '""')),
            ]
        )
        self.assertEqual(report["rebases"], [])

    def test_a_noop_pull_rebase_is_not_an_event(self):
        report = self._finish(
            [
                (
                    "2026-10-26T10:00:00Z",
                    self._turn("m1", bash("t1", "git pull --rebase")),
                ),
                ("2026-10-26T10:00:05Z", tool_result("t1", '"Already up to date."')),
                (
                    "2026-10-26T10:01:00Z",
                    self._turn("m2", bash("t2", "git rebase main")),
                ),
                (
                    "2026-10-26T10:01:05Z",
                    tool_result(
                        "t2", '"error: cannot rebase: You have unstaged changes."'
                    ),
                ),
            ]
        )
        self.assertEqual(report["rebases"], [])

    def test_friction_starts_at_the_first_stall_not_the_longest(self):
        friction = sm.Friction()
        for msg_id, stamp in (
            ("m1", "2026-10-26T01:00:00Z"),
            ("m2", "2026-10-26T05:00:00Z"),  # a 4h stall
            ("m3", "2026-10-26T06:00:00Z"),
            ("m4", "2026-10-26T12:00:00Z"),  # a 6h stall, the longest
        ):
            friction.observe(json.loads(stamped(self._turn(msg_id), stamp)))
        self.assertEqual(friction.gap_index, 3)
        self.assertEqual(friction.start_index(), 1)
        self.assertEqual(friction.stall_day, "2026-10-26")

    def test_a_shared_seen_set_drops_a_resumed_transcripts_parent_records(self):
        seen: set[str] = set()
        parent, child = sm.Friction(seen), sm.Friction(seen)
        rebase = [
            ("2026-10-25T23:00:00Z", self._turn("m1", bash("t1", "git rebase main"))),
            ("2026-10-25T23:00:05Z", tool_result("t1", '"Successfully rebased"')),
        ]
        for stamp, line in rebase:
            parent.observe(json.loads(stamped(line, stamp)))
        # The child carries the parent's records forward, then works a day on.
        for stamp, line in [*rebase, ("2026-10-26T09:00:00Z", self._turn("m2"))]:
            child.observe(json.loads(stamped(line, stamp)))
        self.assertEqual(len(parent.events), 1)
        self.assertEqual(child.events, [])
        self.assertEqual(child.days, {"2026-10-26"})
        self.assertEqual(len(child.timeline), 1)

    def test_a_session_spanning_midnight_reports_the_span_and_the_gap(self):
        report = self._finish(
            [
                ("2026-10-25T22:00:00Z", self._turn("m1")),
                ("2026-10-25T22:30:00Z", self._turn("m2")),
                # Picked up four hours later, the next UTC day.
                ("2026-10-26T02:30:00Z", self._turn("m3")),
                ("2026-10-26T02:31:00Z", self._turn("m4")),
            ]
        )
        span = report["day_span"]
        self.assertTrue(span.spans_days())
        self.assertEqual(span.gap_seconds, 4 * 3600)
        self.assertEqual(span.gap_start, "2026-10-25T22:30:00")
        self.assertTrue(span.stalled())
        self.assertAlmostEqual(span.share_tokens, 0.5)
        self.assertAlmostEqual(span.after_cost, 2 * self.ONE)
        self.assertAlmostEqual(span.share_cost, 0.5)
        md = sm.to_markdown(report, "x")
        self.assertIn("(spans UTC days)", md)
        self.assertIn("4.0h from 2026-10-25T22:30 — STALLED", md)
        parsed = json.loads(sm.to_json(report))["day_span"]
        self.assertTrue(parsed["stalled"])
        self.assertTrue(parsed["spans_days"])
        self.assertEqual(parsed["gap_end"], "2026-10-26T02:30:00")
        self.assertAlmostEqual(parsed["share_cost"], 0.5)

    def test_a_short_gap_within_a_day_is_not_a_stall(self):
        span = self._finish(
            [
                ("2026-10-26T10:00:00Z", self._turn("m1")),
                ("2026-10-26T11:00:00Z", self._turn("m2")),
            ]
        )["day_span"]
        self.assertFalse(span.spans_days())
        self.assertFalse(span.stalled())
        self.assertEqual(span.gap_seconds, 3600)

    def test_friction_kind(self):
        cases = {
            "git rebase origin/main": "rebase",
            "git -C /repo rebase --no-gpg-sign origin/main": "rebase",
            "git rebase --abort": None,
            "git pull -r": "rebase",
            "git pull --rebase=false": None,
            "git pull --ff-only": None,
            "python3 .claude/tools/run_quiet.py -- git rebase main": "rebase",
            "gh pr merge 635 --auto #destructive-ok": "enqueue",
            "gh pr merge 635": "enqueue-fallback",
            "python3 .claude/tools/wait_for_checks.py --enqueue 635"
            " --reviewed-fingerprint abc --then-watch": "enqueue",
            "python3 .claude/tools/wait_for_checks.py --pr 635": None,
            "gh pr view 635": None,
            "git log --grep rebase": None,
        }
        for command, kind in cases.items():
            self.assertEqual(sm.friction_kind(command), kind, command)


class SubstrateLiteralsPinned(unittest.TestCase):
    """Pin the Python copies of two shell-owned literals against the shell.

    Every test in :class:`SubstrateDetection` builds its fixture out of these
    same constants, so that class is self-consistent **by construction** and
    cannot notice either literal drifting from the shell writer that actually
    creates the markers: ``SUBSTRATE_DIR`` could read ``.claude/substrate`` and
    all of those tests would pass while the tool found no marker on any real
    machine. The path literal has three independent copies (`init.zsh`, its own
    test, and this module), so this pins the one that can drift silently.
    """

    def _init_zsh(self) -> str:
        path = pathlib.Path(__file__).resolve().parents[2] / "shell" / "init.zsh"
        if not path.is_file():
            self.skipTest(f"{path} is not present")
        return path.read_text(encoding="utf-8")

    def test_marker_dir_matches_the_shell_writer(self):
        self.assertEqual(str(sm.SUBSTRATE_DIR), ".claude/session-substrate")
        self.assertIn(".claude/session-substrate", self._init_zsh())

    def test_worktree_segment_matches_the_shell_layout(self):
        self.assertEqual(sm.WORKTREE_SEGMENT, "/.claude/worktrees/")
        self.assertIn(".claude/worktrees", self._init_zsh())


class WallSeconds(unittest.TestCase):
    def test_first_to_last_stamp(self):
        span = sm.DaySpan(first="2026-12-21T10:00:00", last="2026-12-21T11:05:00")
        self.assertEqual(sm.wall_seconds({"day_span": span}), 3900)

    def test_missing_or_reversed_span_is_none(self):
        self.assertIsNone(sm.wall_seconds({"day_span": sm.DaySpan()}))
        self.assertIsNone(sm.wall_seconds({}))
        span = sm.DaySpan(first="2026-12-21T11:00:00", last="2026-12-21T10:00:00")
        self.assertIsNone(sm.wall_seconds({"day_span": span}))


if __name__ == "__main__":
    unittest.main()
