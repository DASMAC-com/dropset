#!/usr/bin/env python3
"""Whether a design's spec is frozen — computed from its sub-issue tree.

A **design** is a sub-issue whose title leads with the architect issue token
(``[Architect/Bedrock]`` / ``[Architect/Anthropic]``); every other sub-issue is
a **task**. A design is **open** while its issue is neither Done nor Canceled
(Linear's ``completed`` / ``canceled`` state types). A spec is **frozen** when
no design anywhere beneath it is open — the rule is recursive, so an open
grandchild design keeps both its parent and its grandparent unfrozen. A task
never holds a freeze itself; a design filed beneath a task still does.

Frozen is **computed, never written**: no state, label or mark records it, and
Done is not frozen (Done means the session closed; frozen means the tree is
resolved). The rules are ``docs/conventions/linear-filing.md``'s.

Subcommand
----------

``status ENG-###``  one line: ``FROZEN`` or ``OPEN``, the tree's depth (levels
                    below the start node) and the open designs holding it, by
                    number. Exits **1** when not frozen.

  ``--tree``  also print the whole sub-issue tree, one line per node, with its
              kind (design / task) and state.
  ``--root``  start from the top ancestor of the issue given.

It writes nothing. Any failure (transport, GraphQL, a missing variable, a
truncated child page) exits **2**, so it can never read as frozen.

Stdlib only, and deliberately **not** a Cargo workspace member — see
``docs/conventions/skill-tooling.md``. Tests live in
``tests/test_spec_tree.py``, run via ``make tools-tests``.
"""

from __future__ import annotations

import argparse
import re
import sys
from dataclasses import dataclass, field

import linear_api

EXIT_OPEN = 1
EXIT_ERROR = 2

# Linear's resolved state types: Done is ``completed``; Canceled and
# Duplicate are ``canceled``.
RESOLVED_TYPES = ("completed", "canceled")

# The architect launch token, the closed form ``linear-automation.md``'s
# verb/substrate grammar defines. A bare ``[Architect]`` is refused by the
# launcher, so it is not a design either.
_DESIGN_RE = re.compile(r"\[Architect/(?:Bedrock|Anthropic)\]")

# Linear's page ceiling. A tree node with more children than this is refused
# rather than judged on a partial set, which could read a held spec as frozen.
_CHILD_PAGE = 250

_NODE_QUERY = """
query SpecTreeNode($id: String!, $first: Int!) {
  issue(id: $id) {
    identifier
    number
    title
    state { name type }
    parent { identifier }
    # Archived children too: an archived design that is still open must
    # hold the spec, never vanish from the tree and let it read frozen.
    children(first: $first, includeArchived: true) {
      nodes { identifier }
      pageInfo { hasNextPage }
    }
  }
}
"""


class SpecTreeError(Exception):
    """A user-facing failure: surfaced to stderr, exits ``EXIT_ERROR``."""


@dataclass
class Node:
    identifier: str
    number: int
    title: str
    state: str
    state_type: str
    children: list[Node] = field(default_factory=list)

    @property
    def is_design(self) -> bool:
        return bool(_DESIGN_RE.match(self.title))

    @property
    def is_open(self) -> bool:
        return self.state_type not in RESOLVED_TYPES


def _post(api_key: str, query: str, variables: dict) -> dict:
    return linear_api.post(api_key, query, variables, error=SpecTreeError)


def fetch_issue(api_key: str, identifier: str) -> dict:
    """One issue's node fields, validated; a hard error on anything partial."""
    issue = _post(api_key, _NODE_QUERY, {"id": identifier, "first": _CHILD_PAGE}).get(
        "issue"
    )
    if not isinstance(issue, dict) or not issue.get("identifier"):
        raise SpecTreeError(
            f"{identifier} did not resolve — it may be archived, deleted, or misspelled"
        )
    state = issue.get("state") or {}
    if not state.get("type"):
        raise SpecTreeError(f"{issue['identifier']} came back with no state")
    # A missing or malformed child list is refused, never read as a leaf: a
    # leaf has no holders, so a partial reply would read a held spec frozen.
    children = issue.get("children")
    nodes = children.get("nodes") if isinstance(children, dict) else None
    if not isinstance(nodes, list) or not all(
        isinstance(n, dict) and n.get("identifier") for n in nodes
    ):
        raise SpecTreeError(f"{issue['identifier']} came back with malformed children")
    if (children.get("pageInfo") or {}).get("hasNextPage"):
        raise SpecTreeError(
            f"{issue['identifier']} has more than {_CHILD_PAGE} sub-issues; "
            "refusing a judgment on a partial tree"
        )
    return issue


def find_root(api_key: str, identifier: str) -> str:
    """The top ancestor of ``identifier`` (itself when it has no parent)."""
    seen: set[str] = set()
    current = identifier
    while True:
        issue = fetch_issue(api_key, current)
        ident = issue["identifier"]
        if ident in seen:
            raise SpecTreeError(f"parent cycle at {ident}")
        seen.add(ident)
        parent = (issue.get("parent") or {}).get("identifier")
        if not parent:
            return ident
        current = parent


def build_tree(api_key: str, identifier: str) -> Node:
    """The sub-issue tree under ``identifier``, one read per node."""
    seen: set[str] = set()

    def walk(ident: str) -> Node:
        issue = fetch_issue(api_key, ident)
        key = issue["identifier"]
        if key in seen:
            raise SpecTreeError(f"sub-issue cycle at {key}")
        seen.add(key)
        state = issue["state"]
        node = Node(
            identifier=key,
            number=int(issue.get("number") or 0),
            title=issue.get("title") or "",
            state=state.get("name") or state["type"],
            state_type=state["type"],
        )
        for kid in issue["children"]["nodes"]:
            node.children.append(walk(kid["identifier"]))
        node.children.sort(key=lambda n: n.number)
        return node

    return walk(identifier)


def depth(node: Node) -> int:
    """Levels below ``node``: a childless node is depth 0."""
    return 1 + max((depth(c) for c in node.children), default=-1)


def holders(node: Node) -> list[Node]:
    """Every open design anywhere beneath ``node`` (``node`` itself excluded),
    in tree order. Empty means frozen."""
    found: list[Node] = []
    for child in node.children:
        if child.is_design and child.is_open:
            found.append(child)
        found.extend(holders(child))
    return found


def status_line(node: Node) -> str:
    held = holders(node)
    verdict = "OPEN" if held else "FROZEN"
    line = f"{verdict} {node.identifier} depth={depth(node)}"
    if held:
        line += " held-by=" + ",".join(h.identifier for h in held)
    return line


def tree_lines(node: Node, level: int = 0) -> list[str]:
    """One line per node, indented by level; the state goes last because a
    state name may contain a space."""
    kind = "design" if node.is_design else "task"
    lines = [f"{'  ' * level}{node.identifier} {kind} state={node.state}"]
    for child in node.children:
        lines.extend(tree_lines(child, level + 1))
    return lines


def cmd_status(api_key: str, identifier: str, *, root: bool, tree: bool):
    start = find_root(api_key, identifier) if root else identifier
    node = build_tree(api_key, start)
    lines = [status_line(node)]
    if tree:
        lines.extend(tree_lines(node))
    return lines, not holders(node)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Whether a design's spec is frozen, from its sub-issue tree.",
    )
    sub = parser.add_subparsers(dest="command", required=True)
    status = sub.add_parser(
        "status", help="print frozen or open; exit 1 when an open design holds it"
    )
    status.add_argument("identifier", metavar="ENG-###")
    status.add_argument(
        "--tree", action="store_true", help="also print the whole sub-issue tree"
    )
    status.add_argument(
        "--root", action="store_true", help="start from the top ancestor"
    )
    return parser


def run(argv: list[str]) -> int:
    args = build_parser().parse_args(argv)
    try:
        api_key = linear_api.env_var("DROPSET_LINEAR_API_KEY", error=SpecTreeError)
        lines, frozen = cmd_status(
            api_key, args.identifier, root=args.root, tree=args.tree
        )
        # Printed inside the guard, so a closed pipe exits 2, not 1 ("open").
        for line in lines:
            print(line)
    except SpecTreeError as exc:
        print(f"spec-tree: {exc}", file=sys.stderr)
        return EXIT_ERROR
    except Exception as exc:  # noqa: BLE001
        # An uncaught exception exits 1, which reads as "open". Anything
        # unforeseen is an error, exit 2; the type alone is printed, since an
        # unchecked message could quote a header value.
        print(f"spec-tree: unexpected {type(exc).__name__}", file=sys.stderr)
        return EXIT_ERROR
    return 0 if frozen else EXIT_OPEN


if __name__ == "__main__":
    sys.exit(run(sys.argv[1:]))
