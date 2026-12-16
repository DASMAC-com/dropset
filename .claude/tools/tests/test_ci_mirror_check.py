"""Stdlib ``unittest`` tests for ``ci_mirror_check.py``.

One embedded fixture tree (two queue workflows, a pull-request-only one, a
manifest, a Makefile and a ruleset mirror) that is in sync, then one mutation
per failure kind, each asserting the finding names what drifted. The last
test runs the check over the committed tree. Run via ``make tools-tests``.
"""

from __future__ import annotations

import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path

import ci_mirror_check as cmc

ROOT = Path(__file__).resolve().parents[3]

LINT_YML = """\
---
jobs:
  lint:
    name: 'Lint'
    steps:
    - uses: 'actions/checkout@v6'
    # A comment naming `make decks-build` is not a run.
    - name: 'Tools tests'
      run: 'make tools-tests'
  lint-rust:
    name: 'Lint (${{ matrix.hook }})'
    steps:
    - run: 'pre-commit run clippy'
name: 'Lint'
'on':
  merge_group: null
  pull_request: null
"""

TEST_YML = """\
---
jobs:
  test:
    name: 'Tests'
    steps:
    - run: 'make program-keypair'
    - name: 'Verify IDL'
      run: |
        make idl
        git diff --exit-code
    - run: 'cargo build -p dropset
            --features wasm'
name: 'Tests'
'on':
  merge_group: null
  pull_request: null
"""

AUDIT_YML = """\
---
jobs:
  audit:
    name: 'Audit'
    steps:
    - run: 'make icon-audit'
name: 'Audit'
'on':
  pull_request: null
"""

MAKEFILE = """\
VAR := value
.PHONY: lint
lint:
\t@echo lint
tools-tests:
\t@echo tools
program-keypair:
\t@echo key
idl test: program-keypair
\t@echo idl
icon-audit:
\t@echo audit
"""

DOC = """\
# GitHub via MCP

## Required status checks

These contexts gate `main`, via a ruleset:

`Lint`, `Lint (clippy)`,
`Tests`.

`Lint (clippy)` is a matrix leg.

## Next
"""


def row(context, workflow, ci=(), local=(), reach=None):
    return {
        "context": context,
        "workflow": workflow,
        "ci": list(ci),
        "local": list(local),
        "reach": {t: ["always"] for t in local} if reach is None else reach,
    }


def manifest(*rows):
    return json.dumps({"contexts": list(rows)})


ROWS = [
    row("Lint", "lint.yml", ["tools-tests"], ["lint", "tools-tests"]),
    row("Lint (clippy)", "lint.yml", [], ["lint"]),
    row("Tests", "test.yml", ["program-keypair", "idl"], ["test"]),
]


def run(workflows=None, rows=None, makefile=MAKEFILE, doc=DOC):
    if workflows is None:
        workflows = {"lint.yml": LINT_YML, "test.yml": TEST_YML, "audit.yml": AUDIT_YML}
    return cmc.check(
        workflows, manifest(*(ROWS if rows is None else rows)), makefile, doc
    )


class ParseTest(unittest.TestCase):
    def test_workflow_walk(self):
        wf = cmc.parse_workflow(TEST_YML)
        self.assertTrue(wf.gates_queue)
        self.assertEqual(wf.jobs["test"].name, "Tests")
        self.assertEqual(wf.jobs["test"].targets, ["program-keypair", "idl"])
        self.assertFalse(cmc.parse_workflow(AUDIT_YML).gates_queue)
        self.assertEqual(
            cmc.parse_workflow(LINT_YML).jobs["lint"].targets, ["tools-tests"]
        )

    def test_make_targets(self):
        for command, targets in (
            ("make -j4 a b && make c", ["a", "b", "c"]),
            ("make X=1 a; cmake b", ["a"]),
            ("# make a", []),
            ("if [ x ]; then make a; fi", ["a"]),
            ("FOO=1 make a", ["a"]),
            ("timeout 600 make a", ["a"]),
            ("make -C dir a", ["a"]),
            ("make -j 4 a", ["a"]),
            ("make a  # make b", ["a"]),
            ('echo "step #1" && make a', ["a"]),
        ):
            with self.subTest(command=command):
                self.assertEqual(cmc.make_targets(command), (targets, []))

    def test_unreadable_make_arguments(self):
        for command, arg in (
            ('make "$T"', '"$T"'),
            ("make ${{ matrix.t }}", "${{"),
            ("make \\", "\\"),
            ("make", "(no target)"),
        ):
            with self.subTest(command=command):
                self.assertEqual(cmc.make_targets(command), ([], [arg]))

    def test_trailing_comments_hide_nothing(self):
        wf = cmc.parse_workflow(
            "jobs:\n"
            "  a:  # first job\n"
            "    name: 'A'  # its context\n"
            "    steps:\n"
            "    - run: 'make tools-tests'  # mirrors make lint\n"
            "    - run: 'test ''a'' = a && make sdk'\n"
            '    - run: "test \\"a\\" = a && make wasm"  # escaped\n'
            "'on':\n"
            "  merge_group: null\n"
        )
        self.assertEqual(wf.jobs["a"].name, "A")
        self.assertEqual(wf.jobs["a"].targets, ["tools-tests", "sdk", "wasm"])

    def test_makefile_targets(self):
        self.assertEqual(
            cmc.makefile_targets(MAKEFILE),
            {"lint", "tools-tests", "program-keypair", "idl", "test", "icon-audit"},
        )

    def test_included_targets_count(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "sub").mkdir()
            (root / "Makefile").write_text("lint:\n\ttrue\ninclude sub/p.mk\n")
            (root / "sub/p.mk").write_text("program:\n\ttrue\n")
            text = cmc.makefile_with_includes(root)
        self.assertEqual(cmc.makefile_targets(text), {"lint", "program"})

    def test_required_contexts(self):
        self.assertEqual(cmc.required_contexts(DOC), ["Lint", "Lint (clippy)", "Tests"])
        self.assertIsNone(cmc.required_contexts("# no such heading\n"))


class CheckTest(unittest.TestCase):
    def assertOneFinding(self, problems, *needles):
        self.assertEqual(len(problems), 1, problems)
        for needle in needles:
            self.assertIn(needle, problems[0])

    def test_in_sync_fixture_is_clean(self):
        # audit.yml runs `make icon-audit` with no row: it never gates the queue.
        self.assertEqual(run(), [])

    def test_a_ci_target_with_no_row(self):
        rows = [
            ROWS[0],
            ROWS[1],
            row("Tests", "test.yml", ["program-keypair"], ["test"]),
        ]
        self.assertOneFinding(run(rows=rows), "test.yml", "'Tests'", "`make idl`")

    def test_an_unreadable_make_argument(self):
        workflows = {
            "lint.yml": LINT_YML.replace(
                "run: 'make tools-tests'", "run: 'make tools-tests; make \"$T\"'"
            ),
            "test.yml": TEST_YML,
        }
        self.assertOneFinding(run(workflows=workflows), "'Lint'", '"$T"', "cannot read")

    def test_a_row_ci_target_the_workflow_no_longer_runs(self):
        rows = [
            row("Lint", "lint.yml", ["tools-tests", "decks-build"], ["lint"]),
            *ROWS[1:],
        ]
        makefile = MAKEFILE + "decks-build:\n\t@echo decks\n"
        self.assertOneFinding(
            run(rows=rows, makefile=makefile),
            "'Lint'",
            "`decks-build`",
            "no longer runs",
        )

    def test_a_deleted_row_is_named(self):
        # The row's context goes unmirrored, and its job's targets unlisted.
        problems = run(rows=ROWS[:2])
        self.assertIn(
            "required context 'Tests' (docs/conventions/github-actions.md) has no "
            "cfg/ci-mirror.json row",
            problems,
        )
        self.assertEqual(len(problems), 3, problems)

    def test_a_row_for_an_unlisted_context(self):
        rows = [*ROWS, row("Extra", "lint.yml")]
        self.assertOneFinding(run(rows=rows), "'Extra'", "not a required context")

    def test_a_row_naming_a_non_queue_workflow(self):
        rows = [*ROWS[:2], row("Tests", "audit.yml", [], ["test"])]
        problems = run(rows=rows)
        self.assertTrue(
            any("audit.yml" in p and "merge_group" in p for p in problems), problems
        )

    def test_a_target_the_makefile_lacks(self):
        rows = [
            *ROWS[:2],
            row("Tests", "test.yml", ["program-keypair", "idl"], ["test-gone"]),
        ]
        self.assertOneFinding(
            run(rows=rows), "'Tests'", "`local`", "`test-gone`", "Makefile"
        )

    def test_a_missing_context_list(self):
        self.assertOneFinding(run(doc="# nothing here\n"), "no code-span context list")

    def test_a_malformed_manifest(self):
        problems = cmc.check({}, "not json", MAKEFILE, DOC)
        self.assertOneFinding(problems, "ci-mirror.json")

    def test_a_row_with_no_class_or_an_unknown_class(self):
        no_class = {**ROWS[1]}
        del no_class["reach"]
        for bad, says in (
            (no_class, "`reach`"),
            (row("Lint (clippy)", "lint.yml", [], ["lint"], {"lint": ["web"]}), "web"),
        ):
            with self.subTest(says=says):
                self.assertOneFinding(
                    run(rows=[ROWS[0], bad, ROWS[2]]), "ci-mirror.json", says
                )

    def test_a_hook_gated_on_always_is_a_finding(self):
        text = json.dumps({"contexts": ROWS, "hooks": {"clippy": "always"}})
        problems = cmc.check(
            {"lint.yml": LINT_YML, "test.yml": TEST_YML}, text, MAKEFILE, DOC
        )
        self.assertOneFinding(problems, "ci-mirror.json", "`clippy`")


REACH_ACTION = """\
---
name: 'Reach'
outputs:
  hit:
    description: >-
      'true' when the job's heavy steps must run
    value: >-
      ${{ (contains(format(' {0} ', inputs.classes), ' decks ')
      && steps.decks.outputs.decks != 'false')
      || (!contains(format(' {0} ', inputs.classes), ' decks ')
      && (steps.claimed.outputs.every != 'false'
      || steps.unclaimed.outputs.unclaimed != 'false'
      || (contains(format(' {0} ', inputs.classes), ' rust ')
      && steps.claimed.outputs.rust != 'false')
      || (contains(format(' {0} ', inputs.classes), ' tools ')
      && steps.claimed.outputs.tools != 'false'))) }}
runs:
  steps:
  - continue-on-error: true
    id: 'claimed'
    if: |
      github.event_name == 'pull_request'
    uses: 'example/paths-filter@x'
    with:
      filters: |
        every:
        - 'tool.py'
        rust:
        - '**/*.rs'
        tools:
        - '.claude/**'
  - continue-on-error: true
    id: 'unclaimed'
    if: |
      github.event_name == 'pull_request'
    uses: 'example/paths-filter@x'
    with:
      filters: |
        unclaimed:
        - '**'
        - '!tool.py'
        - '!**/*.rs'
        - '!.claude/**'
      predicate-quantifier: 'every'
  - continue-on-error: true
    id: 'decks'
    if: |
      contains(format(' {0} ', inputs.classes), ' decks ')
      && (github.event_name == 'pull_request'
      || github.event_name == 'merge_group')
    uses: 'example/paths-filter@x'
    with:
      base: '${{ github.event.merge_group.base_ref }}'
      filters: |
        decks:
        - 'decks/**'
      ref: '${{ github.event.merge_group.head_sha }}'
  using: 'composite'
"""

REACH_YML = """\
---
jobs:
  clippy:
    name: 'Lint (clippy)'
    steps:
    - uses: 'actions/checkout@v6'
    - id: 'reach'
      uses: './.github/actions/reach'
      with:
        classes: 'rust'
    - if: |
        steps.reach.outputs.hit == 'true'
      run: 'cargo build'
    # A comment naming steps.reach.outputs.hit gates nothing.
    - if: |
        steps.reach.outputs.hit == 'true'
      run: 'cargo clippy'
  plain:
    name: 'Plain'
    steps:
    - run: 'true'
name: 'Lint'
"""

CLASSES = {"every": ("tool.py",), "rust": ("**/*.rs",), "tools": (".claude/**",)}
QUEUE = {"decks": ("decks/**",)}
REACH = {"lint.yml:clippy": ("rust",)}


def reach(
    workflow=REACH_YML,
    action=REACH_ACTION,
    classes=None,
    table=None,
    partial=frozenset(),
    every_closure=None,
    queue=None,
    local_tools=(".claude/**", "tool.py"),
):
    return cmc.check_reach(
        {"lint.yml": workflow},
        action,
        CLASSES if classes is None else classes,
        REACH if table is None else table,
        partial,
        every_closure,
        QUEUE if queue is None else queue,
        local_tools,
    )


class ReachTest(unittest.TestCase):
    def assertOne(self, problems, *needles):
        self.assertEqual(len(problems), 1, problems)
        for needle in needles:
            self.assertIn(needle, problems[0])

    def test_parse_reach_action(self):
        filters, quantifier = cmc.parse_reach_action(REACH_ACTION)
        self.assertEqual(filters["rust"], ["**/*.rs"])
        self.assertEqual(filters["unclaimed"][0], "**")
        self.assertEqual(quantifier["tools"], "some")
        self.assertEqual(quantifier["unclaimed"], "every")

    def test_reach_jobs(self):
        jobs = cmc.reach_jobs(REACH_YML)
        self.assertEqual(list(jobs), ["clippy"])
        self.assertEqual(jobs["clippy"].steps[0].classes, ("rust",))
        self.assertEqual(jobs["clippy"].steps[0].id, "reach")
        self.assertEqual(jobs["clippy"].after, ["ok", "ok"])

    def test_in_sync_fixture_is_clean(self):
        self.assertEqual(reach(), [])

    def test_a_local_tools_reach_narrower_than_the_remote_class(self):
        self.assertOne(
            reach(local_tools=(".claude/tools/**", "tool.py")),
            "TOOLS_TESTS_REACH lacks",
            "'.claude/**'",
        )

    def test_a_local_tools_reach_missing_an_every_path(self):
        self.assertOne(
            reach(local_tools=(".claude/**",)), "TOOLS_TESTS_REACH lacks", "tool.py"
        )

    def test_a_wider_local_tools_reach_is_clean(self):
        self.assertEqual(reach(local_tools=(".claude/**", "**/*.py")), [])

    def test_the_real_local_reach_holds_the_remote_tools_and_every_classes(self):
        local = cmc.review_diff.TOOLS_TESTS_REACH
        self.assertLessEqual(set(cmc.REMOTE_CLASSES["tools"]), set(local))
        for path in cmc.REMOTE_CLASSES["every"]:
            self.assertTrue(cmc.review_diff.matches_any(path, local), path)

    def test_a_class_with_no_filter(self):
        classes = {**CLASSES, "frontend": ("frontend/**",)}
        problems = reach(classes=classes)
        self.assertTrue(any("no `frontend` filter" in p for p in problems), problems)

    def test_a_class_filter_with_a_quantifier(self):
        action = REACH_ACTION.replace(
            "        - '.claude/**'\n",
            "        - '.claude/**'\n      predicate-quantifier: 'every'\n",
            1,
        )
        problems = reach(action=action)
        self.assertTrue(
            any("default predicate-quantifier" in p for p in problems), problems
        )

    def test_a_filter_not_in_the_table(self):
        classes = {k: v for k, v in CLASSES.items() if k != "tools"}
        problems = reach(classes=classes, table={"lint.yml:clippy": ("rust",)})
        self.assertTrue(
            any("`tools` is not in REMOTE_CLASSES" in p for p in problems), problems
        )

    def test_a_table_naming_an_unknown_class(self):
        problems = reach(table={"lint.yml:clippy": ("rust", "every")})
        self.assertTrue(any("unknown class(es) ['every']" in p for p in problems))

    def test_a_reach_step_run_twice(self):
        workflow = REACH_YML.replace(
            "    - uses: 'actions/checkout@v6'\n",
            "    - uses: 'actions/checkout@v6'\n"
            "    - id: 'reach'\n"
            "      uses: './.github/actions/reach'\n"
            "      with:\n"
            "        classes: 'rust'\n",
        )
        self.assertOne(reach(workflow=workflow), "2 times")

    def test_a_reach_step_without_its_id(self):
        workflow = REACH_YML.replace("    - id: 'reach'\n      uses:", "    - uses:")
        self.assertOne(reach(workflow=workflow), "has id None")

    def test_a_gate_compared_to_a_boolean(self):
        workflow = REACH_YML.replace(
            "hit == 'true'\n      run: 'cargo clippy'",
            "hit == true\n      run: 'cargo clippy'",
        )
        problems = reach(workflow=workflow)
        self.assertTrue(any("other than as" in p for p in problems), problems)
        self.assertTrue(any("1 step(s)" in p for p in problems), problems)

    def test_an_ungated_later_step(self):
        workflow = REACH_YML.replace(
            "      run: 'cargo clippy'\n", "      run: 'cargo clippy'\n    - run: 'x'\n"
        )
        self.assertOne(reach(workflow=workflow), "1 step(s)", "ungated")
        self.assertEqual(
            reach(workflow=workflow, partial=frozenset({"lint.yml:clippy"})), []
        )

    def test_a_hit_term_that_reads_empty_as_a_skip(self):
        action = REACH_ACTION.replace(
            "steps.claimed.outputs.every != 'false'",
            "steps.claimed.outputs.every == 'true'",
        )
        self.assertOne(reach(action=action), "== 'true'", "empty output")

    def test_a_class_with_no_hit_term(self):
        action = REACH_ACTION.replace(
            "      || (contains(format(' {0} ', inputs.classes), ' tools ')\n"
            "      && steps.claimed.outputs.tools != 'false'))) }}",
            ")) }}",
        )
        self.assertOne(reach(action=action), "no term for class `tools`")

    def test_a_queue_class_glob_drift(self):
        problems = reach(queue={"decks": ("decks/**", "pnpm-lock.yaml")})
        self.assertOne(problems, "`decks` differs from QUEUE_CLASSES")

    def test_a_queue_filter_not_in_the_table(self):
        # Unlisted, its merge_group guard is also a pull_request-only breach.
        problems = reach(queue={})
        self.assertTrue(any("`decks` is not in REMOTE_CLASSES" in p for p in problems))
        self.assertTrue(any("only on pull_request" in p for p in problems))

    def test_a_second_queue_class(self):
        # Each queue class needs its own guarded term and step, and the rest
        # of `hit` must exclude both; the real action carries two.
        action = REACH_ACTION.replace(
            "      || (!contains(format(' {0} ', inputs.classes), ' decks ')\n",
            "      || (contains(format(' {0} ', inputs.classes), ' pg ')\n"
            "      && steps.pg.outputs.pg != 'false')\n"
            "      || (!contains(format(' {0} ', inputs.classes), ' decks ')\n"
            "      && !contains(format(' {0} ', inputs.classes), ' pg ')\n",
        ).replace(
            "  using: 'composite'\n",
            "  - continue-on-error: true\n"
            "    id: 'pg'\n"
            "    if: |\n"
            "      contains(format(' {0} ', inputs.classes), ' pg ')\n"
            "      && (github.event_name == 'pull_request'\n"
            "      || github.event_name == 'merge_group')\n"
            "    uses: 'example/paths-filter@x'\n"
            "    with:\n"
            "      base: '${{ github.event.merge_group.base_ref }}'\n"
            "      filters: |\n"
            "        pg:\n"
            "        - 'node/migrations/**'\n"
            "      ref: '${{ github.event.merge_group.head_sha }}'\n"
            "  using: 'composite'\n",
        )
        queue = {**QUEUE, "pg": ("node/migrations/**",)}
        self.assertEqual(reach(action=action, queue=queue), [])
        open_rest = action.replace(
            "      && !contains(format(' {0} ', inputs.classes), ' pg ')\n", ""
        )
        self.assertOne(reach(action=open_rest, queue=queue), "queue class `pg`")

    def test_a_queue_class_without_its_hit_term(self):
        action = REACH_ACTION.replace(
            "      || (!contains(format(' {0} ', inputs.classes), ' decks ')\n",
            "      || (\n",
        )
        self.assertOne(reach(action=action), "queue class `decks`")

    def test_a_queue_term_off_its_positive_match(self):
        # Unguarded, the skipped step's empty output is a hit for every job.
        action = REACH_ACTION.replace(
            "${{ (contains(format(' {0} ', inputs.classes), ' decks ')\n"
            "      && steps.decks.outputs.decks != 'false')",
            "${{ (steps.decks.outputs.decks != 'false')",
        )
        self.assertNotEqual(action, REACH_ACTION)
        self.assertOne(reach(action=action), "queue class `decks`")

    def test_a_queue_step_with_a_negated_match(self):
        action = REACH_ACTION.replace(
            "      contains(format(' {0} ', inputs.classes), ' decks ')\n"
            "      && (github",
            "      !contains(format(' {0} ', inputs.classes), ' decks ')\n"
            "      && (github",
        )
        self.assertNotEqual(action, REACH_ACTION)
        self.assertOne(reach(action=action), "only for a job naming `decks`")

    def test_a_queue_step_off_the_pull_request(self):
        action = REACH_ACTION.replace(
            "      && (github.event_name == 'pull_request'\n"
            "      || github.event_name == 'merge_group')\n",
            "      && (github.event_name == 'merge_group')\n",
        )
        self.assertNotEqual(action, REACH_ACTION)
        self.assertOne(reach(action=action), "`decks`", "pull_request and merge_group")

    def test_a_queue_step_off_the_merge_queue(self):
        action = REACH_ACTION.replace(
            "      || github.event_name == 'merge_group')\n", ")\n"
        )
        self.assertOne(reach(action=action), "`decks`", "merge_group")

    def test_a_queue_step_run_for_every_job(self):
        action = REACH_ACTION.replace(
            "      contains(format(' {0} ', inputs.classes), ' decks ')\n"
            "      && (github",
            "      (github",
        )
        self.assertOne(reach(action=action), "only for a job naming `decks`")

    def test_a_queue_step_without_the_entry_diff(self):
        action = REACH_ACTION.replace(
            "      ref: '${{ github.event.merge_group.head_sha }}'\n", ""
        )
        self.assertOne(reach(action=action), "`ref: github.event.merge_group")

    def test_a_queue_step_diffing_from_the_group_parent(self):
        # base_sha is the entry ahead's group commit, hiding its changes.
        action = REACH_ACTION.replace("merge_group.base_ref", "merge_group.base_sha")
        self.assertNotEqual(action, REACH_ACTION)
        self.assertOne(
            reach(action=action), "`base: github.event.merge_group.base_ref`"
        )

    def test_a_pull_request_step_run_in_the_queue(self):
        action = REACH_ACTION.replace(
            "    id: 'unclaimed'\n    if: |\n      github.event_name == "
            "'pull_request'\n",
            "    id: 'unclaimed'\n    if: |\n      github.event_name == "
            "'pull_request' || github.event_name == 'merge_group'\n",
        )
        self.assertOne(reach(action=action), "`unclaimed`", "only on pull_request")

    def test_a_queue_class_named_beside_another(self):
        workflow = REACH_YML.replace("classes: 'rust'", "classes: 'decks rust'")
        problems = reach(
            workflow=workflow, table={"lint.yml:clippy": ("decks", "rust")}
        )
        self.assertOne(problems, "named alone")

    def test_a_filter_step_off_the_pull_request_guard(self):
        action = REACH_ACTION.replace(
            "    id: 'unclaimed'\n    if: |\n      github.event_name == "
            "'pull_request'\n",
            "    id: 'unclaimed'\n",
        )
        self.assertOne(reach(action=action), "`unclaimed`", "only on pull_request")

    def test_a_filter_step_that_can_fail(self):
        action = REACH_ACTION.replace(
            "  - continue-on-error: true\n    id: 'claimed'",
            "  - continue-on-error: false\n    id: 'claimed'",
        )
        self.assertOne(reach(action=action), "`claimed`", "continue-on-error")

    def test_every_must_match_the_import_closure(self):
        self.assertEqual(reach(every_closure=["tool.py"]), [])
        self.assertOne(reach(every_closure=["other.py", "tool.py"]), "closure")

    def test_import_closure(self):
        with tempfile.TemporaryDirectory() as tmp:
            tools = Path(tmp)
            (tools / "entry.py").write_text("import os\nimport a\n")
            (tools / "a.py").write_text("from b import x\ndef f():\n    import c\n")
            (tools / "b.py").write_text("")
            (tools / "c.py").write_text("import entry\n")
            (tools / "unused.py").write_text("")
            self.assertEqual(
                cmc.import_closure(tools, "entry"),
                [f".claude/tools/{n}.py" for n in ("a", "b", "c", "entry")],
            )

    def test_a_class_glob_drift(self):
        classes = {**CLASSES, "rust": ("**/*.rs", "Cargo.lock")}
        problems = reach(classes=classes)
        self.assertTrue(any("`rust` differs" in p for p in problems), problems)
        self.assertTrue(any("`unclaimed`" in p for p in problems), problems)

    def test_an_unclaimed_filter_missing_a_negation(self):
        action = REACH_ACTION.replace("        - '!.claude/**'\n", "")
        problems = reach(action=action)
        self.assertEqual(len(problems), 1, problems)
        self.assertIn("`unclaimed`", problems[0])

    def test_an_unclaimed_filter_without_every(self):
        action = REACH_ACTION.replace("      predicate-quantifier: 'every'\n", "")
        problems = reach(action=action)
        self.assertEqual(len(problems), 1, problems)
        self.assertIn("'every'", problems[0])

    def test_a_job_naming_another_class(self):
        workflow = REACH_YML.replace("classes: 'rust'", "classes: 'tools'")
        problems = reach(workflow=workflow)
        self.assertEqual(len(problems), 1, problems)
        self.assertIn("lint.yml:clippy", problems[0])
        self.assertIn("['tools']", problems[0])

    def test_a_reach_step_gating_nothing(self):
        workflow = REACH_YML.replace("steps.reach.outputs.hit", "env.X")
        problems = reach(workflow=workflow)
        self.assertEqual(len(problems), 1, problems)
        self.assertIn("gates no step", problems[0])

    def test_a_table_job_without_the_step(self):
        problems = reach(table={**REACH, "lint.yml:plain": ("tools",)})
        self.assertEqual(
            problems, ["lint.yml:plain runs no ./.github/actions/reach step"]
        )

    def test_an_unlisted_job_running_the_step(self):
        problems = reach(table={})
        self.assertEqual(len(problems), 1, problems)
        self.assertIn("does not list it", problems[0])


class CommittedTreeTest(unittest.TestCase):
    def test_the_committed_rust_class_matches_the_action(self):
        # The rust class is `review_diff.RUST_REACHABLE`, so this also
        # catches an edit there the action did not follow.
        action = (ROOT / cmc.REACH_ACTION).read_text()
        filters, _ = cmc.parse_reach_action(action)
        self.assertEqual(sorted(filters["rust"]), sorted(cmc.REMOTE_CLASSES["rust"]))

    def test_a_tool_cfg_file_alone_reaches_the_tools_class_only(self):
        # The `unclaimed` filter's `every` quantifier: a file matches only when
        # no negated glob excludes it. The hook list stays unclaimed.
        action = (ROOT / cmc.REACH_ACTION).read_text()
        filters, _ = cmc.parse_reach_action(action)
        denied = [g[1:] for g in filters["unclaimed"] if g.startswith("!")]
        matches = cmc.review_diff.matches_any
        for path in cmc.review_diff.TOOL_CFG_FILES:
            with self.subTest(path=path):
                self.assertTrue(matches(path, denied))
                self.assertTrue(matches(path, filters["tools"]))
                for name in ("every", "frontend", "rust"):
                    self.assertFalse(matches(path, filters[name]), name)
        self.assertFalse(matches("cfg/pre-commit-lint.yml", denied))

    def test_the_committed_manifest_is_in_sync(self):
        problems, summary = cmc.check_tree(ROOT)
        self.assertEqual(problems, [])
        self.assertIn("13 rows", summary)

    def test_main_exits_zero_on_the_committed_tree(self):
        with contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(cmc.main(["--root", str(ROOT)]), 0)
        self.assertTrue(out.getvalue().startswith("ci-mirror-check: 13 rows"))


if __name__ == "__main__":
    unittest.main()
