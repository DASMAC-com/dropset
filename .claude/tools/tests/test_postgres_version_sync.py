"""Stdlib ``unittest`` tests for the Postgres version sync guard.

The load-bearing assertions are the bug class itself — any one of the four
sources bumped alone fails — and the vacuity guard: a source that is missing,
or whose shape no longer matches the reader, fails rather than passing
silently. Run via the repo's ``make tools-tests``.
"""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

import postgres_version_sync as pvs

#: The real template's shape: another parameter's Default before ours, and a
#: resource property named EngineVersion that must not be read.
TEMPLATE = """---
Description: >-
  A stack.
Parameters:
  Alpha:
    Default: '1.0'
    Type: 'String'
  EngineVersion:
    AllowedPattern: '^18\\.[0-9]+$'
    Default: '{version}'
    Description: >-
      Aurora PostgreSQL engine version.
    Type: 'String'
  Omega:
    Default: 4
    Type: 'Number'
Resources:
  Cluster:
    Properties:
      EngineVersion: !Ref 'EngineVersion'
    Type: 'AWS::RDS::DBCluster'
"""

TESTS = """/// Pinned by tag.
const IMAGE: (&str, &str) = ("postgres", "{version}");
"""

#: Another assignment first, whose value must not be read.
MAKEFILE = """POSTGRES_TEST_CRATES := dropset-node
NODE_TEST_POSTGRES := postgres:{version}
"""


def params(version: str) -> str:
    return json.dumps(
        [
            {"ParameterKey": "MinCapacity", "ParameterValue": "0.5"},
            {"ParameterKey": "EngineVersion", "ParameterValue": version},
        ]
    )


class SyncTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.write("18.6", "18.6", "18.6", "18.6")

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def write(self, template: str, param: str, image: str, make: str) -> None:
        files = {
            pvs.TEMPLATE: TEMPLATE.replace("{version}", template),
            pvs.PARAMS: params(param),
            pvs.TESTS: TESTS.replace("{version}", image),
            pvs.MAKEFILE: MAKEFILE.replace("{version}", make),
        }
        for rel, text in files.items():
            path = self.root / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")

    def test_agreeing_sources_pass(self) -> None:
        self.assertEqual(pvs.check(self.root), [])
        versions, problems = pvs.read_versions(self.root)
        self.assertEqual(problems, [])
        self.assertEqual(set(versions.values()), {"18.6"})

    def test_any_one_bumped_alone_fails(self) -> None:
        for bumped in range(4):
            with self.subTest(bumped=bumped):
                versions = ["18.6", "18.6", "18.6", "18.6"]
                versions[bumped] = "18.7"
                self.write(*versions)
                problems = pvs.check(self.root)
                self.assertEqual(len(problems), 1)
                self.assertIn("differ", problems[0])
                self.assertIn("18.7", problems[0])

    def test_all_bumped_together_pass(self) -> None:
        self.write("19.1", "19.1", "19.1", "19.1")
        self.assertEqual(pvs.check(self.root), [])

    def test_missing_source_fails(self) -> None:
        (self.root / pvs.PARAMS).unlink()
        problems = pvs.check(self.root)
        self.assertEqual(len(problems), 1)
        self.assertIn(pvs.PARAMS, problems[0])
        self.assertIn("cannot read", problems[0])

    def test_reshaped_sources_fail_rather_than_pass(self) -> None:
        (self.root / pvs.TESTS).write_text(
            'const IMAGE: &str = "postgres:18.6";\n', encoding="utf-8"
        )
        (self.root / pvs.PARAMS).write_text(
            params("18.6").replace("EngineVersion", "Engine"), encoding="utf-8"
        )
        (self.root / pvs.MAKEFILE).write_text(
            "NODE_TEST_POSTGRES = postgres:18.6\n", encoding="utf-8"
        )
        problems = pvs.check(self.root)
        self.assertEqual(len(problems), 3)
        self.assertTrue(any(pvs.TESTS in p for p in problems))
        self.assertTrue(any(pvs.PARAMS in p for p in problems))
        self.assertTrue(any(pvs.MAKEFILE in p for p in problems))

    def test_template_reads_the_parameter_not_another(self) -> None:
        text = TEMPLATE.replace("{version}", "18.6")
        self.assertEqual(pvs.template_default(text), "18.6")
        no_default = text.replace("    Default: '18.6'\n", "")
        self.assertIsNone(pvs.template_default(no_default))

    def test_template_drops_a_trailing_comment(self) -> None:
        text = TEMPLATE.replace("{version}", "18.6' # keep in sync")
        self.assertEqual(pvs.template_default(text), "18.6")

    def test_template_ignores_a_deeper_default_line(self) -> None:
        text = TEMPLATE.replace("{version}", "18.6").replace(
            "      Aurora PostgreSQL engine version.\n",
            "      Aurora PostgreSQL engine version.\n      Default: '9.9'\n",
        )
        no_default = text.replace("    Default: '18.6'\n", "")
        self.assertEqual(pvs.template_default(text), "18.6")
        self.assertIsNone(pvs.template_default(no_default))

    def test_image_skips_a_commented_out_constant(self) -> None:
        text = '// const IMAGE: (&str, &str) = ("postgres", "18.1");\n' + TESTS.replace(
            "{version}", "18.6"
        )
        self.assertEqual(pvs.image_tag(text), "18.6")

    def test_main_exit_codes(self) -> None:
        self.assertEqual(pvs.main(["--root", str(self.root)]), 0)
        self.write("18.6", "18.6", "18.6", "18.1")
        self.assertEqual(pvs.main(["--root", str(self.root)]), 1)
        self.assertEqual(pvs.main(["--root", str(self.root), "--show"]), 0)

    def test_the_checkout_agrees(self) -> None:
        root = Path(__file__).resolve().parents[3]
        self.assertEqual(pvs.check(root), [])


if __name__ == "__main__":
    unittest.main()
