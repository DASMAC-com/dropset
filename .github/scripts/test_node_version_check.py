"""Tests for node_version_check.py: the rules on fixtures, then real git."""

from __future__ import annotations

import contextlib
import io
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

import node_version_check as nvc

BASE, HEAD = "b" * 40, "h" * 40


def manifest(version: str | None) -> str:
    line = f'version = "{version}"' if version else "version.workspace = true"
    return f'[package]\nname = "dropset-node"\n{line}\n'


def deploy(tag: str) -> str:
    return (
        "---\nparameters:\n  DesiredCount: '1'\n"
        f"  ImageTag: '{tag}'\ntemplate-file-path: 'infra/aws/node-service.yml'\n"
    )


def show_from(files: dict[str, dict[str, str]]) -> nvc.Show:
    return lambda rev, path: files.get(rev, {}).get(path)


def run_check(base_version, head_version, tag, changed):
    files = {
        BASE: {nvc.CRATE_MANIFEST: manifest(base_version)},
        HEAD: {
            nvc.CRATE_MANIFEST: manifest(head_version),
            nvc.DEPLOY_FILE: deploy(tag),
        },
    }
    return nvc.check(BASE, HEAD, changed, show_from(files))


class Rules(unittest.TestCase):
    def test_no_node_path_passes_without_a_bump(self):
        verdict = run_check("0.1.0", "0.1.0", "0.1.0", ["docs/node.md"])
        self.assertTrue(verdict.ok, verdict.line)
        self.assertIn("no node code path touched", verdict.line)

    def test_deployment_paths_are_not_node_code(self):
        changed = ["infra/aws/node-service.yml", "infra/aws/deploy/node-prod.yml"]
        self.assertTrue(run_check("0.1.0", "0.1.0", "0.1.0", changed).ok)

    def test_node_path_without_a_bump_fails(self):
        verdict = run_check("0.1.0", "0.1.0", "0.1.0", ["node/src/main.rs"])
        self.assertFalse(verdict.ok)
        self.assertIn("not greater than 0.1.0", verdict.line)

    def test_each_workspace_file_counts_as_node_code(self):
        for path in ("Cargo.lock", "Cargo.toml", "rust-toolchain.toml"):
            with self.subTest(path=path):
                self.assertFalse(run_check("0.1.0", "0.1.0", "0.1.0", [path]).ok)

    def test_nested_manifest_is_not_the_root_one(self):
        self.assertTrue(run_check("0.1.0", "0.1.0", "0.1.0", ["tui/Cargo.toml"]).ok)

    def test_bump_passes(self):
        verdict = run_check("0.1.0", "0.1.1", "0.1.1", ["node/src/main.rs"])
        self.assertTrue(verdict.ok, verdict.line)
        self.assertIn("0.1.1 > 0.1.0", verdict.line)

    def test_bump_compares_numerically(self):
        self.assertTrue(run_check("0.9.0", "0.10.0", "0.10.0", ["node/x"]).ok)

    def test_non_plain_release_fails(self):
        for version in ("0.2.0-rc.1", "0.2.0+build", "0.2", "v0.2.0", "0.02.0"):
            with self.subTest(version=version):
                verdict = run_check("0.1.0", version, version, ["node/x"])
                self.assertFalse(verdict.ok)
                self.assertIn("not a plain MAJOR.MINOR.PATCH", verdict.line)

    def test_lower_or_equal_version_fails(self):
        for version in ("0.1.0", "0.0.9"):
            with self.subTest(version=version):
                self.assertFalse(run_check("0.1.0", version, version, ["node/x"]).ok)

    def test_tag_not_equal_to_version_fails_even_untouched(self):
        verdict = run_check("0.1.0", "0.1.0", "0.1.1", ["docs/node.md"])
        self.assertFalse(verdict.ok)
        self.assertIn("ImageTag 0.1.1", verdict.line)

    def test_base_inheriting_the_workspace_version_has_none_to_beat(self):
        verdict = run_check(None, "0.1.0", "0.1.0", ["node/Cargo.toml"])
        self.assertTrue(verdict.ok, verdict.line)
        self.assertIn("no node version of its own", verdict.line)

    def test_head_inheriting_the_workspace_version_fails(self):
        self.assertFalse(run_check(None, None, "0.1.0", []).ok)

    def test_missing_deployment_file_fails(self):
        files = {HEAD: {nvc.CRATE_MANIFEST: manifest("0.1.0")}}
        verdict = nvc.check(BASE, HEAD, [], show_from(files))
        self.assertFalse(verdict.ok)
        self.assertIn("has no ImageTag", verdict.line)


class StagingRules(unittest.TestCase):
    def staging_check(self, staging: str | None) -> nvc.Verdict:
        head = {nvc.CRATE_MANIFEST: manifest("0.1.0"), nvc.DEPLOY_FILE: deploy("0.1.0")}
        if staging is not None:
            head[nvc.STAGING_FILE] = deploy(staging)
        return nvc.check(BASE, HEAD, [], show_from({HEAD: head}))

    def test_a_candidate_tag_in_the_staging_file_fails(self):
        verdict = self.staging_check("0.1.0-rc.1")
        self.assertFalse(verdict.ok)
        self.assertIn("node-staging.yml is not empty", verdict.line)

    def test_an_empty_or_absent_staging_tag_passes(self):
        for staging in ("", None):
            with self.subTest(staging=staging):
                self.assertTrue(self.staging_check(staging).ok)

    REF = "refs/heads/gh-readonly-queue/main/pr-42-" + "f" * 40

    def test_free_staging_passes_whatever_the_ref(self):
        self.assertIsNone(nvc.queue_check("odd-ref", held=False, holder=None))

    def test_the_holder_in_the_queue_fails(self):
        verdict = nvc.queue_check(self.REF, held=True, holder=42)
        self.assertFalse(verdict.ok)
        self.assertIn("PR #42 still holds staging", verdict.line)

    def test_held_with_no_record_fails(self):
        verdict = nvc.queue_check(self.REF, held=True, holder=None)
        self.assertFalse(verdict.ok)
        self.assertIn("no active holder record", verdict.line)

    def test_a_holder_earlier_in_the_group_fails(self):
        verdict = nvc.queue_check(self.REF, held=True, holder=7, tip_in_head=True)
        self.assertFalse(verdict.ok)
        self.assertIn("in this merge group", verdict.line)

    def test_another_pr_in_the_queue_passes(self):
        self.assertIsNone(nvc.queue_check(self.REF, held=True, holder=7))

    def test_an_unparseable_ref_fails_while_held(self):
        verdict = nvc.queue_check("refs/heads/odd", held=True, holder=7)
        self.assertFalse(verdict.ok)
        self.assertIn("names no PR number", verdict.line)


class Git(unittest.TestCase):
    """The merge-base resolution and the merge-queue case, on a real repo."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.repo = Path(self.tmp.name)
        cwd = os.getcwd()
        os.chdir(self.repo)
        self.addCleanup(os.chdir, cwd)
        self.git("init", "-q", "-b", "main")
        self.git("config", "user.email", "t@example.invalid")
        self.git("config", "user.name", "t")
        self.git("config", "commit.gpgsign", "false")
        self.main_tip = self.commit("0.1.0", "base")

    def git(self, *args: str) -> str:
        return subprocess.run(
            ["git", *args], check=True, capture_output=True, text=True
        ).stdout.strip()

    def commit(self, version: str, note: str) -> str:
        (self.repo / "node/src").mkdir(parents=True, exist_ok=True)
        (self.repo / "infra/aws/deploy").mkdir(parents=True, exist_ok=True)
        (self.repo / nvc.CRATE_MANIFEST).write_text(manifest(version))
        (self.repo / nvc.DEPLOY_FILE).write_text(deploy(version))
        (self.repo / "node/src/main.rs").write_text(f"// {note}\n")
        self.git("add", "-A")
        self.git("commit", "-q", "-m", note)
        return self.git("rev-parse", "HEAD")

    def run_main(self, base: str, head: str) -> tuple[int, str]:
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = nvc.main(["--base", base, "--head", head])
        return code, out.getvalue().strip()

    def test_pull_request_compares_with_the_merge_base(self):
        pr = self.commit("0.2.0", "pr one")
        self.git("checkout", "-q", "-b", "later", self.main_tip)
        later_main = self.commit("0.1.0", "main moves on")
        code, line = self.run_main(later_main, pr)
        self.assertEqual(code, 0, line)
        self.assertIn(f"at the base {self.main_tip[:12]}", line)

    def test_merge_queue_second_pr_on_one_version_fails(self):
        # Both PRs pick 0.2.0 off the same main; each passes on its own.
        first = self.commit("0.2.0", "pr one")
        self.git("checkout", "-q", "-b", "two", self.main_tip)
        second = self.commit("0.2.0", "pr two")
        self.assertEqual(self.run_main(self.main_tip, first)[0], 0)
        self.assertEqual(self.run_main(self.main_tip, second)[0], 0)
        # The queue puts the second on top of the first, and the workflow
        # passes the group commit's first parent: the first's entry, which
        # already states 0.2.0.
        self.git("checkout", "-q", "-b", "group", first)
        (self.repo / "node/src/main.rs").write_text("// pr two\n")
        self.git("commit", "-q", "-am", "pr two in the queue")
        group_head = self.git("rev-parse", "HEAD")
        code, line = self.run_main(f"{group_head}^1", group_head)
        self.assertEqual(code, 1, line)
        self.assertIn(f"not greater than 0.2.0 at the base {first[:12]}", line)

    def test_tag_at_top_level_is_not_the_parameter(self):
        files = {
            HEAD: {
                nvc.CRATE_MANIFEST: manifest("0.1.0"),
                nvc.DEPLOY_FILE: "parameters:\n  DesiredCount: '1'\n\nImageTag: '0.1.0'\n",
            }
        }
        verdict = nvc.check(BASE, HEAD, [], show_from(files))
        self.assertFalse(verdict.ok)
        self.assertIn("has no ImageTag", verdict.line)

    def test_path_with_a_space_is_one_path(self):
        (self.repo / "docs a").mkdir()
        (self.repo / "docs a/node").mkdir()
        (self.repo / "docs a/node/b.md").write_text("x\n")
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "a spaced path")
        _, head, changed = nvc.resolve(self.main_tip, "HEAD")
        self.assertEqual(changed, ["docs a/node/b.md"])
        self.assertEqual(self.run_main(self.main_tip, head)[0], 0)

    def test_unparseable_manifest_is_unreadable(self):
        (self.repo / nvc.CRATE_MANIFEST).write_text("[package\n")
        self.git("commit", "-q", "-am", "broken manifest")
        code, line = self.run_main(self.main_tip, "HEAD")
        self.assertEqual(code, 2)
        self.assertIn("does not parse", line)

    def test_control_characters_are_escaped(self):
        line = nvc.printable("FAIL: version 0.1.0\n::error::x")
        self.assertNotIn("\n", line)
        self.assertIn("\\n::error::x", line)

    def test_unknown_revision_is_unreadable(self):
        code, line = self.run_main("no-such-rev", "HEAD")
        self.assertEqual(code, 2)
        self.assertTrue(line.startswith("ERROR:"), line)


IMAGE_WORKFLOW = Path(__file__).resolve().parent.parent / "workflows" / "node-image.yml"


def push_paths(text: str) -> set[str]:
    """The `on.push.paths` entries of a workflow, read line by line."""
    paths, inside = set(), False
    for line in text.splitlines():
        if line.strip() == "paths:":
            inside = True
            continue
        if inside:
            if not line.lstrip().startswith("- "):
                break
            paths.add(line.split("- ", 1)[1].strip().strip("'\""))
    return paths


class ImageTrigger(unittest.TestCase):
    """node-image.yml builds on exactly the paths the version check governs."""

    def test_trigger_paths_match_the_version_check(self):
        expected = set(nvc.NODE_CODE_FILES)
        expected |= {f"{prefix}**" for prefix in nvc.NODE_CODE_PREFIXES}
        expected |= {"infra/aws/node-service.yml", "infra/aws/deploy/**"}
        expected |= {
            ".github/workflows/node-image-build.yml",
            ".github/workflows/node-image.yml",
        }
        self.assertTrue(nvc.DEPLOY_FILE.startswith("infra/aws/deploy/"))
        self.assertEqual(push_paths(IMAGE_WORKFLOW.read_text()), expected)

    def test_push_paths_reads_only_the_list(self):
        text = "on:\n  push:\n    paths:\n    - 'a/**'\n    - \"b\"\nname: x\n"
        self.assertEqual(push_paths(text), {"a/**", "b"})


if __name__ == "__main__":
    unittest.main()
