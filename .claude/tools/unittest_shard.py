#!/usr/bin/env python3
"""Run one shard of a ``unittest discover`` tree.

``make tools-tests`` splits its two slow trees into shards so CI can run them
side by side under ``make -j`` inside the one ``Lint (tools-tests)`` job
(``.claude/make/agent.mk``). Discovery is ``unittest``'s own, with the same
``-s`` / ``-t`` / ``-p``; the shard is every ``N``-th test class, in the
sorted order discovery yields, starting at ``K``::

    unittest_shard.py --shard 1/4 -s .claude/tools/tests -t .claude/tools

The unit is the class, not the module: one module (``test_dropset_substrate``)
holds most of the scripts tree's time, and a class keeps its tests together,
in order, with its class fixtures. The shards of one tree are disjoint and
cover it, so running all ``N`` runs every class once; a module that fails to
import lands in one shard and fails there. A tree that discovers no test at
all exits 1 (a wrong ``-s`` must not pass silently); one shard left empty
because the tree has fewer than ``N`` classes exits 0. ``--list`` prints the
shard's ``module.Class`` names instead of running them.

Standard library only; not a Cargo workspace member (``CLAUDE.md`` → "Skill
tooling"). Tests: ``tests/test_unittest_shard.py``, via ``make tools-tests``.
"""

from __future__ import annotations

import argparse
import sys
import unittest


def parse_shard(spec: str) -> tuple[int, int]:
    """``K/N`` to ``(K, N)``, with ``0 <= K < N``."""
    index, sep, count = spec.partition("/")
    try:
        k, n = int(index), int(count)
    except ValueError:
        k, n = -1, 0
    if not sep or n < 1 or not 0 <= k < n:
        raise argparse.ArgumentTypeError(f"--shard wants K/N with 0 <= K < N: {spec}")
    return k, n


def units(suite: unittest.TestSuite) -> list[unittest.TestSuite]:
    """The class-level suites of a discovered tree, in discovery order: each
    suite that holds test cases directly (a failed import's stand-in too)."""
    if any(not isinstance(t, unittest.TestSuite) for t in suite):
        return [suite]
    return [unit for child in suite for unit in units(child)]


def unit_name(unit: unittest.TestSuite) -> str:
    """``module.Class`` of a class-level suite."""
    for test in unit:
        cls = type(test)
        return f"{cls.__module__}.{cls.__qualname__}"
    return ""


def shard(tree: unittest.TestSuite, k: int, n: int) -> list[unittest.TestSuite]:
    """Every ``n``-th class suite of a discovered tree, from the ``k``-th."""
    return units(tree)[k::n]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--shard", type=parse_shard, required=True, metavar="K/N")
    parser.add_argument("-s", "--start-directory", default=".")
    parser.add_argument("-t", "--top-level-directory", default=None)
    parser.add_argument("-p", "--pattern", default="test*.py")
    parser.add_argument("--list", action="store_true")
    args = parser.parse_args(argv)
    k, n = args.shard

    tree = unittest.defaultTestLoader.discover(
        args.start_directory, args.pattern, args.top_level_directory
    )
    if tree.countTestCases() == 0:
        print(f"unittest_shard: no tests under {args.start_directory}", file=sys.stderr)
        return 1
    picked = shard(tree, k, n)
    if args.list:
        for unit in picked:
            print(unit_name(unit))
        return 0
    # `unittest.main`'s default: show warnings unless `-W` chose a filter.
    warnings = None if sys.warnoptions else "default"
    runner = unittest.TextTestRunner(warnings=warnings)
    result = runner.run(unittest.TestSuite(picked))
    return 0 if result.wasSuccessful() else 1


if __name__ == "__main__":
    sys.exit(main())
