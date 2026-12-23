"""Tests for unittest_shard.py."""

import argparse
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import unittest_shard as us

TOOL = Path(__file__).resolve().parent.parent / "unittest_shard.py"
AGENT_MK = Path(__file__).resolve().parents[2] / "make" / "agent.mk"

PASSING = """\
import unittest


class T(unittest.TestCase):
    def test_ok(self):
        pass
"""

FAILING = """\
import unittest


class T(unittest.TestCase):
    def test_bad(self):
        self.fail("boom")
"""


def run(tree: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, str(TOOL), "-s", str(tree), "-p", "sample_*.py", *args],
        capture_output=True,
        text=True,
        check=False,
    )


class ParseShardTest(unittest.TestCase):
    def test_valid(self):
        self.assertEqual(us.parse_shard("0/1"), (0, 1))
        self.assertEqual(us.parse_shard("3/4"), (3, 4))

    def test_invalid(self):
        for spec in ("4/4", "-1/2", "1", "a/b", "0/0", "1/"):
            with self.subTest(spec=spec), self.assertRaises(argparse.ArgumentTypeError):
                us.parse_shard(spec)


class ShardRunTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.tree = Path(self.tmp.name)
        for name in ("a", "b", "c", "d", "e"):
            (self.tree / f"sample_{name}.py").write_text(PASSING)

    def tearDown(self):
        self.tmp.cleanup()

    def listed(self, spec: str) -> list[str]:
        proc = run(self.tree, "--shard", spec, "--list")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        return proc.stdout.split()

    def test_shards_partition_the_tree(self):
        shards = [self.listed(f"{k}/3") for k in range(3)]
        self.assertEqual(shards[0], ["sample_a.T", "sample_d.T"])
        self.assertEqual(shards[1], ["sample_b.T", "sample_e.T"])
        self.assertEqual(shards[2], ["sample_c.T"])
        merged = sorted(m for s in shards for m in s)
        self.assertEqual(merged, [f"sample_{n}.T" for n in "abcde"])

    def test_the_unit_is_the_class(self):
        (self.tree / "sample_a.py").write_text(
            PASSING
            + "\n\nclass U(unittest.TestCase):\n    def test_ok(self):\n        pass\n"
        )
        self.assertEqual(self.listed("0/2"), ["sample_a.T", "sample_b.T", "sample_d.T"])
        self.assertEqual(self.listed("1/2"), ["sample_a.U", "sample_c.T", "sample_e.T"])

    def test_a_module_without_tests_takes_no_slot(self):
        (self.tree / "sample_0.py").write_text("X = 1\n")
        self.assertEqual(self.listed("0/5"), ["sample_a.T"])

    def test_runs_only_its_shard(self):
        (self.tree / "sample_b.py").write_text(FAILING)
        self.assertEqual(run(self.tree, "--shard", "0/2").returncode, 0)
        failed = run(self.tree, "--shard", "1/2")
        self.assertEqual(failed.returncode, 1)
        self.assertIn("boom", failed.stderr)

    def test_import_error_fails_its_shard(self):
        (self.tree / "sample_c.py").write_text("import no_such_module_here\n")
        self.assertEqual(run(self.tree, "--shard", "0/2").returncode, 1)
        self.assertEqual(run(self.tree, "--shard", "1/2").returncode, 0)

    def test_empty_shard_passes(self):
        proc = run(self.tree, "--shard", "6/7")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("Ran 0 tests", proc.stderr)

    def test_empty_tree_fails(self):
        with tempfile.TemporaryDirectory() as empty:
            proc = run(Path(empty), "--shard", "0/1")
        self.assertEqual(proc.returncode, 1)
        self.assertIn("no tests under", proc.stderr)


class AgentMkShardsTest(unittest.TestCase):
    """The literal shard targets in agent.mk cover each tree exactly: a
    dropped or mis-numbered one would skip 1/N of its classes, green."""

    SHARD_RULE = re.compile(
        r"^(tools-tests-[a-z]+)-(\d+):\n\t\$\(TOOLS_SHARD_[A-Z]+\) (\d+)/(\d+)$",
        re.MULTILINE,
    )

    def test_every_tree_runs_shards_zero_to_n(self):
        text = AGENT_MK.read_text(encoding="utf-8").replace("\\\n", " ")
        trees: dict[str, list[tuple[int, int, int]]] = {}
        for base, index, k, n in self.SHARD_RULE.findall(text):
            trees.setdefault(base, []).append((int(index), int(k), int(n)))
        self.assertEqual(set(trees), {"tools-tests-tools", "tools-tests-scripts"})
        for base, rules in trees.items():
            with self.subTest(tree=base):
                (n,) = {n for _, _, n in rules}
                self.assertEqual(sorted(k for _, k, _ in rules), list(range(n)))
                self.assertTrue(all(i == k for i, k, _ in rules), rules)
                deps = re.search(rf"^{base}:(.*)$", text, re.MULTILINE)
                self.assertIsNotNone(deps)
                self.assertEqual(
                    deps.group(1).split(), [f"{base}-{k}" for k in range(n)]
                )


if __name__ == "__main__":
    unittest.main()
