"""Shape checks over the tools tests themselves.

`make tools-tests` discovers with the tools directory as the top level, so
a test file imports a tool directly and never edits the import path. A
path edit plus late imports is the shape the review integrity scan asks
about on every PR that copies it.
"""

from __future__ import annotations

import unittest
from pathlib import Path

TESTS = Path(__file__).resolve().parent
# Spelled in two halves so this file does not contain the shape it bans.
PATH_EDIT = "sys.path" + ".insert"


class NoPathEdits(unittest.TestCase):
    def test_no_tools_test_edits_the_import_path(self):
        offenders = [
            path.name
            for path in sorted(TESTS.glob("*.py"))
            if PATH_EDIT in path.read_text(encoding="utf-8")
        ]
        self.assertEqual(
            offenders,
            [],
            "import the tool directly (discovery puts the tools directory on "
            "the path); a hook loads through tests.hook_modules",
        )


if __name__ == "__main__":
    unittest.main()
