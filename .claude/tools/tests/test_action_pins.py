#!/usr/bin/env python3
"""Unit tests for ``action_pins.py`` (stdlib ``unittest``; no pytest).

Each refusal the rule names (a tag, a branch, a short commit, a missing or
major-only comment, a ``docker://`` reference, an unrecognized shape) gets a
case, beside the two shapes that pass. The commit below is a placeholder of
the right length, not a real one: the tool makes no network call.
"""

from __future__ import annotations

import io
import os
import tempfile
import unittest
from contextlib import redirect_stderr

import action_pins as ap

SHA = "0123456789abcdef0123456789abcdef01234567"
UNPINNED = "not pinned to a full commit"


def reasons(text: str) -> list[str]:
    return [f.reason for f in ap.check_text("wf.yml", text)]


class TestPasses(unittest.TestCase):
    def test_folded_pin_with_full_version(self) -> None:
        text = f"    - uses: >- # v6.1.0\n        actions/checkout@{SHA}\n"
        self.assertEqual(reasons(text), [])

    def test_folded_sub_path_pin(self) -> None:
        text = f"  uses: >- # v5.1.0\n    actions/cache/restore@{SHA}\n  with:\n"
        self.assertEqual(reasons(text), [])

    def test_inline_pin_with_comment(self) -> None:
        text = f"  - uses: 'owner/repo@{SHA}' # v1.2.3\n"
        self.assertEqual(reasons(text), [])

    def test_local_action_and_workflow(self) -> None:
        text = (
            "      uses: './.github/actions/reach'\n"
            "    uses: './.github/workflows/node-image-build.yml'\n"
        )
        self.assertEqual(reasons(text), [])

    def test_comment_and_prose_lines_are_not_uses(self) -> None:
        text = "    # checkout uses: actions/checkout@v6 by tag\n"
        self.assertEqual(ap.read_uses(text), [])


class TestRefusals(unittest.TestCase):
    def assert_refused(self, text: str, fragment: str) -> None:
        got = reasons(text)
        self.assertEqual(len(got), 1, got)
        self.assertIn(fragment, got[0])

    def test_tag(self) -> None:
        self.assert_refused("    - uses: 'actions/checkout@v6'\n", UNPINNED)

    def test_branch(self) -> None:
        self.assert_refused("  uses: >- # v1.0.0\n    owner/repo@main\n", UNPINNED)

    def test_short_commit(self) -> None:
        self.assert_refused(f"  uses: 'owner/repo@{SHA[:7]}' # v1.0.0\n", UNPINNED)

    def test_uppercase_commit(self) -> None:
        self.assert_refused(f"  uses: 'owner/repo@{SHA.upper()}' # v1.0.0\n", UNPINNED)

    def test_quoted_key_is_read(self) -> None:
        self.assert_refused("    - 'uses': 'actions/checkout@v6'\n", UNPINNED)
        self.assert_refused('    - "uses": >-\n        actions/checkout@v6\n', UNPINNED)

    def test_missing_comment(self) -> None:
        self.assert_refused(f"  uses: >-\n    owner/repo@{SHA}\n", "no `# vX.Y.Z`")

    def test_inline_missing_comment(self) -> None:
        self.assert_refused(f"  uses: 'owner/repo@{SHA}'\n", "no `# vX.Y.Z`")

    def test_folded_value_at_dash_column(self) -> None:
        # The key sits at column 6, after `- `; a value at column 6 is not
        # deeper than the key, so it is not the key's block scalar.
        text = f"    - uses: >- # v1.0.0\n      owner/repo@{SHA}\n"
        self.assert_refused(text, "unrecognized")

    def test_major_tag_comment(self) -> None:
        self.assert_refused(f"  uses: >- # v6\n    owner/repo@{SHA}\n", "full release")

    def test_docker_reference(self) -> None:
        self.assert_refused("  uses: 'docker://alpine:3.20'\n", "docker://")

    def test_no_owner(self) -> None:
        self.assert_refused(f"  uses: 'checkout@{SHA}' # v1.0.0\n", "owner/repo")

    def test_literal_block_shape(self) -> None:
        self.assert_refused(f"  uses: |\n    owner/repo@{SHA}\n", "unrecognized")

    def test_plain_continuation_shape(self) -> None:
        self.assert_refused(f"  uses:\n    owner/repo@{SHA}\n", "unrecognized")

    def test_folded_onto_two_lines(self) -> None:
        text = f"  uses: >- # v1.0.0\n    owner/repo\n    @{SHA}\n"
        self.assert_refused(text, "unrecognized")

    def test_folded_value_not_indented(self) -> None:
        self.assert_refused(
            f"  uses: >- # v1.0.0\n  owner/repo@{SHA}\n", "unrecognized"
        )

    def test_folded_at_end_of_file(self) -> None:
        self.assert_refused("  uses: >- # v1.0.0\n", "unrecognized")


class TestReader(unittest.TestCase):
    def test_form_feed_does_not_shift_lines(self) -> None:
        text = "# a\x0cb\n- uses: './x'\r\n"
        self.assertEqual(ap.read_uses(text), [ap.Uses(2, "./x", None)])

    def test_line_numbers_and_fields(self) -> None:
        text = (
            "steps:\n"
            "- uses: 'actions/checkout@v6'\n"
            "- uses: >- # v6.5.0\n"
            f"    actions/setup-node@{SHA}\n"
        )
        self.assertEqual(
            ap.read_uses(text),
            [
                ap.Uses(2, "actions/checkout@v6", None),
                ap.Uses(3, f"actions/setup-node@{SHA}", "v6.5.0"),
            ],
        )


class TestMain(unittest.TestCase):
    def write(self, text: str) -> str:
        handle = tempfile.NamedTemporaryFile(
            "w", suffix=".yml", delete=False, encoding="utf-8"
        )
        handle.write(text)
        handle.close()
        self.addCleanup(os.unlink, handle.name)
        return handle.name

    def test_clean_file_exits_zero(self) -> None:
        path = self.write(f"- uses: >- # v1.0.0\n    owner/repo@{SHA}\n")
        self.assertEqual(ap.main([path]), 0)

    def test_finding_names_the_line(self) -> None:
        path = self.write("jobs:\n  - uses: 'actions/checkout@v6'\n")
        err = io.StringIO()
        with redirect_stderr(err):
            self.assertEqual(ap.main([path]), 1)
        self.assertIn(f"{path}:2:", err.getvalue())


if __name__ == "__main__":
    unittest.main()
