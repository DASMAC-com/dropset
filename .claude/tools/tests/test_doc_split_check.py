#!/usr/bin/env python3
"""Unit tests for doc_split_check.py, over embedded docs."""

from __future__ import annotations

import io
import subprocess
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

import doc_split_check as dsc

ORIGINAL = """# Title

intro

## Kept

stays here

## Moved

```sh
one

two
```

moves away
"""

KEPT = "# Title\n\nintro\n\n## Kept\n\nstays here\n"
MOVED = "# New\n\n## Moved\n\n```sh\none\n\ntwo\n```\n\nmoves away\n"


def check(kept: str = KEPT, moved: str = MOVED) -> dict:
    findings, _ = dsc.reassembly(ORIGINAL, {"a.md": kept, "b.md": moved})
    return {kind: found for kind, found in findings.items() if found}


class ReassemblyTest(unittest.TestCase):
    def test_a_clean_split_passes_and_counts_the_new_title(self):
        self.assertEqual(check(), {})
        self.assertEqual(dsc.reassembly(ORIGINAL, {"a": KEPT, "b": MOVED})[1], 1)

    def test_a_changed_byte_is_missing(self):
        found = check(moved=MOVED.replace("moves away", "moves  away"))
        self.assertEqual(list(found), ["missing"])

    def test_a_blank_line_dropped_inside_a_fence_is_missing(self):
        found = check(moved=MOVED.replace("one\n\ntwo", "one\ntwo"))
        self.assertEqual(list(found), ["missing"])

    def test_a_block_left_behind_in_both_is_duplicated(self):
        found = check(kept=KEPT + "\nmoves away\n")
        self.assertEqual(list(found), ["duplicated"])

    def test_a_shorter_fence_inside_a_longer_one_does_not_close_it(self):
        text = "````md\n```\n\nx\n````\n"
        self.assertEqual(len(dsc.blocks(text)), 1)

    def test_swapped_blocks_are_reordered(self):
        found = check(kept="# Title\n\n## Kept\n\nintro\n\nstays here\n")
        self.assertEqual(list(found), ["reordered"])


class MainTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.repo = Path(tmp.name)
        self._git("init", "-q")
        (self.repo / "a.md").write_text(ORIGINAL)
        self._git("add", "a.md")
        self._git(
            "-c",
            "user.name=t",
            "-c",
            "user.email=t@example.com",
            "-c",
            "commit.gpgsign=false",
            "commit",
            "-qm",
            "x",
        )
        (self.repo / "a.md").write_text(KEPT)
        (self.repo / "b.md").write_text(MOVED)

    def _git(self, *args):
        subprocess.run(["git", *args], cwd=self.repo, check=True)

    def _main(self, dangling=(), ref="HEAD"):
        argv = ["--original", "a.md", "--ref", ref, "--repo", str(self.repo)]
        scan = {"dangling": list(dangling)}
        with (
            mock.patch.object(dsc.cr, "scan", return_value=scan),
            redirect_stdout(io.StringIO()) as out,
            redirect_stderr(io.StringIO()),
        ):
            code = dsc.main([*argv, "a.md", "b.md"])
        return code, out.getvalue()

    def test_a_clean_split_exits_zero(self):
        self.assertEqual(self._main()[0], 0)

    def test_a_stranded_anchor_fails_and_an_unrelated_one_does_not(self):
        entry = {"citer": "c.md", "anchor": "Moved", "kind": "missing-anchor"}
        code, out = self._main([{**entry, "target": "a.md"}])
        self.assertEqual(code, 1)
        self.assertIn("c.md → a.md", out)
        self.assertEqual(self._main([{**entry, "target": "z.md"}])[0], 0)

    def test_a_dotted_or_absolute_path_still_matches_its_citations(self):
        entry = {"citer": "c.md", "anchor": "Moved", "kind": "missing-anchor"}
        scan = {"dangling": [{**entry, "target": "a.md"}]}
        argv = ["--original", "./a.md", "--ref", "HEAD", "--repo", str(self.repo)]
        with (
            mock.patch.object(dsc.cr, "scan", return_value=scan),
            redirect_stdout(io.StringIO()),
        ):
            code = dsc.main([*argv, str(self.repo / "a.md"), "b.md"])
        self.assertEqual(code, 1)

    def test_a_citation_of_a_removed_file_by_bare_name_fails(self):
        entry = {"citer": "c.md", "anchor": "Moved", "kind": "missing-file"}
        self.assertEqual(self._main([{**entry, "target": "old/a.md"}])[0], 1)

    def test_an_unreadable_ref_exits_two(self):
        self.assertEqual(self._main(ref="no-such-ref")[0], 2)


if __name__ == "__main__":
    unittest.main()
