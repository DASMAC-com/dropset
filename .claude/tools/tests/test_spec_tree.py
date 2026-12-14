#!/usr/bin/env python3
"""Unit tests for spec_tree.py.

The property carried hardest is that an open design anywhere beneath a spec
holds it — a held spec read as frozen would release a fold onto an unsettled
tree — and that a failure exits 2, never 0 (frozen) or 1 (open). Tasks never
hold a freeze.

Nothing here touches the network: ``_post`` is answered from an embedded
fixture board keyed by identifier.
"""

from __future__ import annotations

import io
import os
import sys
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import spec_tree as st  # noqa: E402

ENV = {"DROPSET_LINEAR_API_KEY": "k"}

DONE = ("Done", "completed")
CANCELED = ("Canceled", "canceled")
TODO = ("Todo", "unstarted")
STARTED = ("In Progress", "started")


def _design(title: str) -> str:
    return f"[Architect/Bedrock] {title}"


def _board(spec: dict) -> dict:
    """Build a fixture board from ``{ident: (title, state, parent)}``."""
    children: dict[str, list[str]] = {i: [] for i in spec}
    for ident, (_, _, parent) in spec.items():
        if parent:
            children[parent].append(ident)
    board = {}
    for ident, (title, (name, kind), parent) in spec.items():
        board[ident] = {
            "identifier": ident,
            "number": int(ident.split("-")[1]),
            "title": title,
            "state": {"name": name, "type": kind},
            "parent": {"identifier": parent} if parent else None,
            "children": {
                "nodes": [{"identifier": c} for c in children[ident]],
                "pageInfo": {"hasNextPage": False},
            },
        }
    return board


def _run(argv: list[str], board: dict) -> tuple[int, str, str]:
    def answer(_key, _query, variables):
        return {"issue": board.get(variables["id"])}

    out, err = io.StringIO(), io.StringIO()
    with (
        mock.patch.dict(os.environ, ENV, clear=True),
        mock.patch.object(st, "_post", side_effect=answer),
        redirect_stdout(out),
        redirect_stderr(err),
    ):
        code = st.run(argv)
    return code, out.getvalue(), err.getvalue()


# A three-level tree: root design ENG-10, child designs ENG-11 and ENG-12, a
# task ENG-13 under the root, and a grandchild design ENG-14 under ENG-11.
def _tree(child=DONE, grandchild=DONE, task=STARTED, sibling=DONE) -> dict:
    return _board(
        {
            "ENG-10": (_design("Root"), DONE, None),
            "ENG-11": (_design("Child"), child, "ENG-10"),
            "ENG-12": (_design("Sibling"), sibling, "ENG-10"),
            "ENG-13": ("Claude: A task", task, "ENG-10"),
            "ENG-14": (_design("Grandchild"), grandchild, "ENG-11"),
        }
    )


class StatusTest(unittest.TestCase):
    def test_a_resolved_tree_is_frozen(self):
        code, out, _ = _run(["status", "ENG-10"], _tree())
        self.assertEqual(code, 0)
        self.assertEqual(out, "FROZEN ENG-10 depth=2\n")

    def test_an_open_child_design_holds_the_parent(self):
        code, out, _ = _run(["status", "ENG-10"], _tree(sibling=TODO))
        self.assertEqual(code, st.EXIT_OPEN)
        self.assertEqual(out, "OPEN ENG-10 depth=2 held-by=ENG-12\n")

    def test_an_open_grandchild_holds_parent_and_grandparent(self):
        board = _tree(grandchild=STARTED)
        code, out, _ = _run(["status", "ENG-10"], board)
        self.assertEqual((code, out), (1, "OPEN ENG-10 depth=2 held-by=ENG-14\n"))
        code, out, _ = _run(["status", "ENG-11"], board)
        self.assertEqual((code, out), (1, "OPEN ENG-11 depth=1 held-by=ENG-14\n"))

    def test_a_canceled_child_design_does_not_hold(self):
        code, out, _ = _run(["status", "ENG-10"], _tree(child=CANCELED))
        self.assertEqual((code, out), (0, "FROZEN ENG-10 depth=2\n"))

    def test_an_open_task_never_holds(self):
        code, _, _ = _run(["status", "ENG-10"], _tree(task=TODO))
        self.assertEqual(code, 0)

    def test_an_open_design_beneath_a_task_still_holds(self):
        board = _board(
            {
                "ENG-10": (_design("Root"), DONE, None),
                "ENG-13": ("Claude: A task", DONE, "ENG-10"),
                "ENG-15": (_design("Under a task"), TODO, "ENG-13"),
            }
        )
        code, out, _ = _run(["status", "ENG-10"], board)
        self.assertEqual((code, out), (1, "OPEN ENG-10 depth=2 held-by=ENG-15\n"))

    def test_the_start_node_itself_never_holds(self):
        board = _tree()
        board["ENG-10"]["state"] = {"name": "In Progress", "type": "started"}
        code, out, _ = _run(["status", "ENG-10"], board)
        self.assertEqual((code, out), (0, "FROZEN ENG-10 depth=2\n"))

    def test_a_leaf_is_frozen_at_depth_zero(self):
        code, out, _ = _run(["status", "ENG-14"], _tree(grandchild=STARTED))
        self.assertEqual((code, out), (0, "FROZEN ENG-14 depth=0\n"))

    def test_root_starts_from_the_top_ancestor(self):
        code, out, _ = _run(["status", "ENG-14", "--root"], _tree(sibling=TODO))
        self.assertEqual((code, out), (1, "OPEN ENG-10 depth=2 held-by=ENG-12\n"))

    def test_tree_prints_every_node_with_kind_and_state(self):
        code, out, _ = _run(["status", "ENG-10", "--tree"], _tree())
        self.assertEqual(code, 0)
        self.assertEqual(
            out.splitlines(),
            [
                "FROZEN ENG-10 depth=2",
                "ENG-10 design state=Done",
                "  ENG-11 design state=Done",
                "    ENG-14 design state=Done",
                "  ENG-12 design state=Done",
                "  ENG-13 task state=In Progress",
            ],
        )


class DesignTokenTest(unittest.TestCase):
    def _node(self, title: str) -> st.Node:
        return st.Node("ENG-1", 1, title, "Todo", "unstarted")

    def test_both_substrates_are_designs(self):
        self.assertTrue(self._node("[Architect/Anthropic] X").is_design)
        self.assertTrue(self._node("[Architect/Bedrock] Claude: X").is_design)

    def test_other_tokens_and_a_bare_architect_are_tasks(self):
        for title in ("[Task/Bedrock] X", "[Architect] X", "X [Architect/Bedrock]"):
            self.assertFalse(self._node(title).is_design, title)


class FailureTest(unittest.TestCase):
    def test_an_unknown_issue_exits_2(self):
        code, out, err = _run(["status", "ENG-99"], _tree())
        self.assertEqual((code, out), (st.EXIT_ERROR, ""))
        self.assertIn("ENG-99 did not resolve", err)

    def test_a_truncated_child_page_exits_2(self):
        board = _tree()
        board["ENG-11"]["children"]["pageInfo"]["hasNextPage"] = True
        code, out, err = _run(["status", "ENG-10"], board)
        self.assertEqual((code, out), (st.EXIT_ERROR, ""))
        self.assertIn("partial tree", err)

    def test_a_missing_child_list_exits_2_never_reads_as_a_leaf(self):
        for broken in (None, {}, {"nodes": None}, {"nodes": [{}]}):
            board = _tree(grandchild=STARTED)
            board["ENG-11"]["children"] = broken
            code, out, err = _run(["status", "ENG-10"], board)
            self.assertEqual((code, out), (st.EXIT_ERROR, ""), broken)
            self.assertIn("malformed children", err)

    def test_a_sub_issue_cycle_exits_2(self):
        board = _tree()
        board["ENG-14"]["children"]["nodes"] = [{"identifier": "ENG-10"}]
        code, out, err = _run(["status", "ENG-10"], board)
        self.assertEqual((code, out), (st.EXIT_ERROR, ""))
        self.assertIn("sub-issue cycle at ENG-10", err)

    def test_a_parent_cycle_exits_2(self):
        board = _tree()
        board["ENG-10"]["parent"] = {"identifier": "ENG-14"}
        code, out, err = _run(["status", "ENG-14", "--root"], board)
        self.assertEqual((code, out), (st.EXIT_ERROR, ""))
        self.assertIn("parent cycle", err)

    def test_a_missing_key_exits_2(self):
        out, err = io.StringIO(), io.StringIO()
        with (
            mock.patch.dict(os.environ, {}, clear=True),
            redirect_stdout(out),
            redirect_stderr(err),
        ):
            code = st.run(["status", "ENG-10"])
        self.assertEqual(code, st.EXIT_ERROR)

    def test_an_unexpected_exception_exits_2_with_its_type_only(self):
        with mock.patch.object(st, "_post", side_effect=KeyError("secret")):
            out, err = io.StringIO(), io.StringIO()
            with (
                mock.patch.dict(os.environ, ENV, clear=True),
                redirect_stdout(out),
                redirect_stderr(err),
            ):
                code = st.run(["status", "ENG-10"])
        self.assertEqual(code, st.EXIT_ERROR)
        self.assertNotIn("secret", err.getvalue())


if __name__ == "__main__":
    unittest.main()
