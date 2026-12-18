"""Tests for node_version_check.py: the rules on fixtures, then real git."""

from __future__ import annotations

import contextlib
import io
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import node_version_check as nvc

BASE, HEAD, STAGED = "b" * 40, "h" * 40, "s" * 40
REGISTRY = "registry+https://github.com/rust-lang/crates.io-index"


def manifest(version: str | None, deps: str = "") -> str:
    line = f'version = "{version}"' if version else "version.workspace = true"
    return f'[package]\nname = "dropset-node"\n{line}\n{deps}'


def deploy(tag: str) -> str:
    return (
        "---\nparameters:\n  DesiredCount: '1'\n"
        f"  ImageTag: '{tag}'\ntemplate-file-path: 'infra/aws/node-service.yml'\n"
    )


def package(name, version, deps=(), source=REGISTRY, checksum=None):
    lines = [f'[[package]]\nname = "{name}"\nversion = "{version}"']
    if source:
        lines.append(f'source = "{source}"')
        lines.append(f'checksum = "{checksum or name + version}"')
    if deps:
        lines.append("dependencies = [" + ", ".join(f'"{d}"' for d in deps) + "]")
    return "\n".join(lines) + "\n"


def lockfile(*packages: str) -> str:
    return "version = 4\n\n" + "\n".join(packages)


#: The node reaches serde (and through it serde_derive), not tokio.
LOCK = lockfile(
    package("dropset-node", "0.1.0", ["serde"], source=None),
    package("serde", "1.0.0", ["serde_derive"]),
    package("serde_derive", "1.0.0"),
    package("tui", "0.1.0", ["tokio"], source=None),
    package("tokio", "1.0.0"),
)

ROOT = '[workspace]\nmembers = ["node", "tui"]\nresolver = "2"\n'


def tree(**overrides: str | None) -> dict[str, str]:
    files = {
        nvc.CRATE_MANIFEST: manifest("0.1.0"),
        nvc.DEPLOY_FILE: deploy("0.1.0"),
        nvc.LOCKFILE: LOCK,
        nvc.ROOT_MANIFEST: ROOT,
        "tui/Cargo.toml": '[package]\nname = "tui"\n',
        "node/src/main.rs": "fn main() {}\n",
        nvc.TOOLCHAIN: '[toolchain]\nchannel = "1.90"\n',
    }
    files.update({path: text for path, text in overrides.items() if text is not None})
    for path, text in overrides.items():
        if text is None:
            files.pop(path, None)
    return files


class Fake:
    """`Show` and `Diff` over a dict of revisions to files."""

    def __init__(self, revs: dict[str, dict[str, str]]):
        self.revs = revs

    def show(self, rev: str, path: str) -> str | None:
        return self.revs.get(rev, {}).get(path)

    def diff(self, a: str, b: str, specs) -> list[str]:
        left, right = self.revs[a], self.revs[b]
        return sorted(
            path
            for path in left.keys() | right.keys()
            if any(path == s or (s.endswith("/") and path.startswith(s)) for s in specs)
            and left.get(path) != right.get(path)
        )

    def change(self, a: str = STAGED, b: str = HEAD) -> str | None:
        return nvc.input_change(a, b, self.show, self.diff)


def run_check(base_version, head_version, tag):
    files = {
        BASE: {nvc.CRATE_MANIFEST: manifest(base_version)},
        HEAD: {
            nvc.CRATE_MANIFEST: manifest(head_version),
            nvc.DEPLOY_FILE: deploy(tag),
        },
    }
    return nvc.check(BASE, HEAD, Fake(files).show)


class Rules(unittest.TestCase):
    def test_an_unchanged_version_passes_and_is_no_release(self):
        verdict = run_check("0.1.0", "0.1.0", "0.1.0")
        self.assertTrue(verdict.ok, verdict.line)
        self.assertFalse(verdict.release)
        self.assertIn("the version is unchanged", verdict.line)

    def test_bump_passes_as_a_release(self):
        verdict = run_check("0.1.0", "0.1.1", "0.1.1")
        self.assertTrue(verdict.ok, verdict.line)
        self.assertTrue(verdict.release)
        self.assertIn("0.1.1 > 0.1.0", verdict.line)

    def test_bump_compares_numerically(self):
        self.assertTrue(run_check("0.9.0", "0.10.0", "0.10.0").ok)

    def test_non_plain_release_fails(self):
        for version in ("0.2.0-rc.1", "0.2.0+build", "0.2", "v0.2.0", "0.02.0"):
            with self.subTest(version=version):
                verdict = run_check("0.1.0", version, version)
                self.assertFalse(verdict.ok)
                self.assertIn("not a plain MAJOR.MINOR.PATCH", verdict.line)

    def test_non_ascii_digits_fail(self):
        # U+0661 and U+0662 are Arabic-Indic digits, which `\d` would take
        # after an ASCII leading digit.
        for version in ("1٢.0.0", "0.1٢.0", "0.1.1١"):
            with self.subTest(version=version):
                verdict = run_check("0.1.0", version, version)
                self.assertFalse(verdict.ok)
                self.assertIn("not a plain MAJOR.MINOR.PATCH", verdict.line)

    def test_lower_version_fails(self):
        verdict = run_check("0.1.0", "0.0.9", "0.0.9")
        self.assertFalse(verdict.ok)
        self.assertIn("not greater than 0.1.0", verdict.line)

    def test_tag_not_equal_to_version_fails(self):
        verdict = run_check("0.1.0", "0.1.0", "0.1.1")
        self.assertFalse(verdict.ok)
        self.assertIn("ImageTag 0.1.1", verdict.line)

    def test_base_inheriting_the_workspace_version_has_none_to_beat(self):
        verdict = run_check(None, "0.1.0", "0.1.0")
        self.assertTrue(verdict.ok, verdict.line)
        self.assertTrue(verdict.release)
        self.assertIn("no node version of its own", verdict.line)

    def test_head_inheriting_the_workspace_version_fails(self):
        self.assertFalse(run_check(None, None, "0.1.0").ok)

    def test_missing_deployment_file_fails(self):
        files = {HEAD: {nvc.CRATE_MANIFEST: manifest("0.1.0")}}
        verdict = nvc.check(BASE, HEAD, Fake(files).show)
        self.assertFalse(verdict.ok)
        self.assertIn("has no ImageTag", verdict.line)

    def test_tag_at_top_level_is_not_the_parameter(self):
        files = {
            HEAD: {
                nvc.CRATE_MANIFEST: manifest("0.1.0"),
                nvc.DEPLOY_FILE: "parameters:\n  DesiredCount: '1'\n\nImageTag: '0.1.0'\n",
            }
        }
        verdict = nvc.check(BASE, HEAD, Fake(files).show)
        self.assertFalse(verdict.ok)
        self.assertIn("has no ImageTag", verdict.line)


class StagingRules(unittest.TestCase):
    def staging_check(self, staging: str | None) -> nvc.Verdict:
        head = {nvc.CRATE_MANIFEST: manifest("0.1.0"), nvc.DEPLOY_FILE: deploy("0.1.0")}
        if staging is not None:
            head[nvc.STAGING_FILE] = deploy(staging)
        return nvc.check(BASE, HEAD, Fake({HEAD: head}).show)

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

    def test_queue_pr_reads_the_branch(self):
        self.assertEqual(nvc.queue_pr(self.REF), 42)
        self.assertIsNone(nvc.queue_pr(""))
        self.assertIsNone(nvc.queue_pr(None))


class Inputs(unittest.TestCase):
    """The node's inputs, compared by content."""

    def test_identical_trees_have_no_change(self):
        self.assertIsNone(Fake({STAGED: tree(), HEAD: tree()}).change())

    def test_a_node_source_change_is_named(self):
        fake = Fake({STAGED: tree(), HEAD: tree(**{"node/src/main.rs": "x\n"})})
        self.assertEqual(fake.change(), "node/src/main.rs")

    def test_each_input_file_counts(self):
        for path in (
            "rust-toolchain.toml",
            "infra/aws/node-service.yml",
            "infra/aws/deploy/node-prod.yml",
        ):
            with self.subTest(path=path):
                fake = Fake({STAGED: tree(), HEAD: tree(**{path: "changed\n"})})
                self.assertEqual(fake.change(), path)

    def test_other_paths_do_not_count(self):
        for path in (nvc.STAGING_FILE, "docs/node/release.md", "tui/src/main.rs"):
            with self.subTest(path=path):
                fake = Fake({STAGED: tree(), HEAD: tree(**{path: "changed\n"})})
                self.assertIsNone(fake.change())

    def test_a_new_member_the_node_does_not_reach_is_no_change(self):
        root = '[workspace]\nmembers = ["node", "tui", "feeds"]\nresolver = "2"\n'
        lock = LOCK + "\n" + package("feeds", "0.1.0", ["tokio"], source=None)
        head = tree(**{nvc.ROOT_MANIFEST: root, nvc.LOCKFILE: lock})
        head["feeds/Cargo.toml"] = '[package]\nname = "feeds"\n'
        self.assertIsNone(Fake({STAGED: tree(), HEAD: head}).change())

    def test_an_unreached_package_bump_is_no_change(self):
        lock = LOCK.replace('"tokio"\nversion = "1.0.0"', '"tokio"\nversion = "1.1.0"')
        self.assertNotEqual(lock, LOCK)
        fake = Fake({STAGED: tree(), HEAD: tree(**{nvc.LOCKFILE: lock})})
        self.assertIsNone(fake.change())

    def test_a_reached_package_version_change_is_named(self):
        lock = lockfile(
            package("dropset-node", "0.1.0", ["serde"], source=None),
            package("serde", "1.0.1", ["serde_derive"]),
            package("serde_derive", "1.0.0"),
        )
        fake = Fake({STAGED: tree(), HEAD: tree(**{nvc.LOCKFILE: lock})})
        self.assertEqual(fake.change(), "Cargo.lock package serde 1.0.0")

    def test_a_transitive_checksum_change_counts(self):
        lock = LOCK.replace('checksum = "serde_derive1.0.0"', 'checksum = "other"')
        self.assertNotEqual(lock, LOCK)
        fake = Fake({STAGED: tree(), HEAD: tree(**{nvc.LOCKFILE: lock})})
        self.assertIn("serde_derive", fake.change())

    def test_a_versioned_dependency_entry_picks_its_version(self):
        lock = lockfile(
            package("dropset-node", "0.1.0", ["serde 1.0.0"], source=None),
            package("serde", "1.0.0"),
            package("serde", "2.0.0"),
        )
        bumped = lock.replace(
            '"serde"\nversion = "2.0.0"', '"serde"\nversion = "2.0.1"'
        )
        self.assertNotEqual(lock, bumped)
        fake = Fake(
            {STAGED: tree(**{nvc.LOCKFILE: lock}), HEAD: tree(**{nvc.LOCKFILE: bumped})}
        )
        self.assertIsNone(fake.change())

    def test_the_root_manifest_counts_outside_members(self):
        root = ROOT + "\n[profile.release]\nlto = true\n"
        fake = Fake({STAGED: tree(), HEAD: tree(**{nvc.ROOT_MANIFEST: root})})
        self.assertEqual(fake.change(), "Cargo.toml (outside its members list)")

    def test_a_workspace_path_dependency_counts_its_directory(self):
        lock = lockfile(
            package("dropset-node", "0.1.0", ["util"], source=None),
            package("util", "0.1.0", source=None),
        )
        root = '[workspace]\nmembers = ["node", "util"]\n'
        common = {
            nvc.LOCKFILE: lock,
            nvc.ROOT_MANIFEST: root,
            "util/Cargo.toml": '[package]\nname = "util"\n',
        }
        fake = Fake(
            {
                STAGED: tree(**common),
                HEAD: tree(**common, **{"util/src/lib.rs": "pub fn x() {}\n"}),
            }
        )
        self.assertEqual(fake.change(), "util/src/lib.rs")

    def test_a_dependency_the_lock_does_not_list_is_unreadable(self):
        lock = lockfile(package("dropset-node", "0.1.0", ["gone"], source=None))
        fake = Fake({STAGED: tree(**{nvc.LOCKFILE: lock}), HEAD: tree()})
        with self.assertRaises(nvc.Unreadable):
            fake.change()

    def test_a_missing_lockfile_is_unreadable(self):
        fake = Fake({STAGED: tree(**{nvc.LOCKFILE: None}), HEAD: tree()})
        with self.assertRaises(nvc.Unreadable):
            fake.change()


class Wall(unittest.TestCase):
    def wall(self, staged: nvc.Staged | None, head: dict | None = None):
        fake = Fake({STAGED: tree(), HEAD: head or tree()})
        return nvc.wall("0.1.0", 9, staged, HEAD, fake.show, fake.diff)

    def test_staged_at_the_same_inputs_passes(self):
        self.assertIsNone(self.wall(nvc.Staged(STAGED, "0.1.0-rc.2")))

    def test_no_record_fails(self):
        verdict = self.wall(None)
        self.assertFalse(verdict.ok)
        self.assertIn("PR #9 has no staging record", verdict.line)

    def test_a_tag_for_another_version_fails(self):
        for tag in ("0.0.9-rc.1", "0.1.0", "0.1.0-rc.0", "0.1.0-rc.1٢", ""):
            with self.subTest(tag=tag):
                verdict = self.wall(nvc.Staged(STAGED, tag))
                self.assertFalse(verdict.ok)
                self.assertIn("not 0.1.0-rc.N", verdict.line)

    def test_an_input_changed_since_staging_fails(self):
        head = tree(**{"node/src/main.rs": "changed\n"})
        verdict = self.wall(nvc.Staged(STAGED, "0.1.0-rc.1"), head)
        self.assertFalse(verdict.ok)
        self.assertIn("node/src/main.rs differs between the staged", verdict.line)

    def test_a_change_outside_the_inputs_passes(self):
        head = tree(**{"docs/node/release.md": "changed\n"})
        self.assertIsNone(self.wall(nvc.Staged(STAGED, "0.1.0-rc.1"), head))


def record(pr, sha="d" * 40, tag="0.1.0-rc.1", id=1):
    return {"id": id, "sha": sha, "payload": {"pr": pr, "tag": tag}}


class Records(unittest.TestCase):
    def test_the_newest_record_for_the_pr_wins(self):
        pages = {1: [record(3), record(9, sha="a" * 40), record(9, sha="c" * 40)]}
        staged = nvc.find_record(pages.get, 9)
        self.assertEqual(staged, nvc.Staged("a" * 40, "0.1.0-rc.1"))

    def test_a_string_payload_is_read(self):
        found = nvc.find_record(
            {1: [{"id": 1, "sha": "e" * 40, "payload": '{"pr": 9, "tag": "t"}'}]}.get, 9
        )
        self.assertEqual(found, nvc.Staged("e" * 40, "t"))

    def test_a_short_page_without_it_is_no_record(self):
        self.assertIsNone(nvc.find_record({1: [record(3)]}.get, 9))

    def test_it_reads_later_pages(self):
        full = [record(3)] * nvc.RECORD_PAGE_SIZE
        pages = {1: full, 2: [record(9)]}
        self.assertIsNotNone(nvc.find_record(pages.get, 9))

    def test_past_the_last_page_is_unreadable(self):
        full = [record(3)] * nvc.RECORD_PAGE_SIZE
        with self.assertRaises(nvc.Unreadable):
            nvc.find_record(lambda page: full, 9)

    def test_a_malformed_record_is_unreadable(self):
        for bad in (
            {"id": 1, "payload": "{"},
            {"id": 1, "payload": {"pr": "x"}},
            record(9, sha="--upload-pack=x"),
            "not a record",
        ):
            with self.subTest(bad=bad), self.assertRaises(nvc.Unreadable):
                nvc.find_record({1: [bad]}.get, 9)

    def test_an_unlisted_reply_is_unreadable(self):
        with self.assertRaises(nvc.Unreadable):
            nvc.find_record(lambda page: None, 9)


class Git(unittest.TestCase):
    """The merge-base resolution, the wall and the queue case, on a real repo."""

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
        for path, text in tree(**{nvc.CRATE_MANIFEST: manifest(version)}).items():
            (self.repo / path).parent.mkdir(parents=True, exist_ok=True)
            (self.repo / path).write_text(text)
        (self.repo / nvc.DEPLOY_FILE).write_text(deploy(version))
        (self.repo / nvc.LOCKFILE).write_text(LOCK.replace("0.1.0", version, 1))
        (self.repo / "node/src/main.rs").write_text(f"// {note}\n")
        self.git("add", "-A")
        self.git("commit", "-q", "-m", note)
        return self.git("rev-parse", "HEAD")

    def run_main(self, base: str, head: str, *extra: str) -> tuple[int, str]:
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = nvc.main(["--base", base, "--head", head, *extra])
        return code, out.getvalue().strip()

    def test_a_node_change_with_no_bump_passes(self):
        (self.repo / "node/src/main.rs").write_text("// a fix\n")
        self.git("commit", "-q", "-am", "a fix")
        code, line = self.run_main(self.main_tip, "HEAD", "--pr", "5")
        self.assertEqual(code, 0, line)
        self.assertIn("the version is unchanged", line)

    def test_pull_request_compares_with_the_merge_base(self):
        pr = self.commit("0.2.0", "pr one")
        self.git("checkout", "-q", "-b", "later", self.main_tip)
        later_main = self.commit("0.1.0", "main moves on")
        code, line = self.run_main(later_main, pr, "--offline")
        self.assertEqual(code, 0, line)
        self.assertIn(f"at the base {self.main_tip[:12]}", line)
        self.assertIn("not checked offline", line)

    def test_a_release_without_a_pr_is_unreadable(self):
        release = self.commit("0.2.0", "release")
        code, line = self.run_main(self.main_tip, release)
        self.assertEqual(code, 2, line)
        self.assertIn("needs --pr", line)

    def test_a_release_fails_until_staged_at_matching_inputs(self):
        staged = self.commit("0.2.0", "release")
        with mock.patch.object(nvc, "read_record", return_value=None):
            code, line = self.run_main(self.main_tip, staged, "--pr", "5")
        self.assertEqual((code, "no staging record" in line), (1, True), line)
        record = nvc.Staged(staged, "0.2.0-rc.1")
        with mock.patch.object(nvc, "read_record", return_value=record):
            code, line = self.run_main(self.main_tip, staged, "--pr", "5")
            self.assertEqual(code, 0, line)
            self.assertIn("with the same inputs", line)
            # A docs commit after staging changes no input.
            (self.repo / "docs/node").mkdir(parents=True)
            (self.repo / "docs/node/release.md").write_text("x\n")
            self.git("add", "-A")
            self.git("commit", "-q", "-m", "docs")
            self.assertEqual(self.run_main(self.main_tip, "HEAD", "--pr", "5")[0], 0)
            # A node change after staging fails the wall.
            (self.repo / "node/src/main.rs").write_text("// later\n")
            self.git("commit", "-q", "-am", "node change")
            code, line = self.run_main(self.main_tip, "HEAD", "--pr", "5")
        self.assertEqual(code, 1, line)
        self.assertIn("node/src/main.rs differs", line)

    def test_a_squash_with_no_input_change_passes_the_wall(self):
        self.commit("0.2.0", "release one")
        (self.repo / "docs").mkdir()
        (self.repo / "docs/a.md").write_text("x\n")
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "docs")
        staged = self.git("rev-parse", "HEAD")
        self.git("reset", "-q", "--soft", self.main_tip)
        self.git("commit", "-q", "-m", "squashed")
        squashed = self.git("rev-parse", "HEAD")
        self.assertNotEqual(staged, squashed)
        record = nvc.Staged(staged, "0.2.0-rc.3")
        with mock.patch.object(nvc, "read_record", return_value=record):
            code, line = self.run_main(self.main_tip, squashed, "--pr", "5")
        self.assertEqual(code, 0, line)

    def test_merge_queue_second_pr_on_one_version_fails(self):
        # Both PRs pick 0.2.0 off the same main; each passes on its own.
        first = self.commit("0.2.0", "pr one")
        self.git("checkout", "-q", "-b", "two", self.main_tip)
        second = self.commit("0.2.0", "pr two")
        self.assertEqual(self.run_main(self.main_tip, first, "--offline")[0], 0)
        self.assertEqual(self.run_main(self.main_tip, second, "--offline")[0], 0)
        # The queue puts the second on top of the first, and the workflow
        # passes the group commit's first parent: the first's entry, which
        # already states 0.2.0. The second's own head raised the version from
        # its fork point, so it is a release there, and not a greater one.
        self.git("checkout", "-q", "-b", "group", first)
        (self.repo / "node/src/main.rs").write_text("// pr two\n")
        self.git("commit", "-q", "-am", "pr two in the queue")
        group_head = self.git("rev-parse", "HEAD")
        ref = "gh-readonly-queue/main/pr-6-" + "a" * 40
        with (
            mock.patch.object(nvc, "read_pr_head", return_value=second),
            mock.patch.object(nvc, "read_lease", return_value=(False, None, False)),
        ):
            code, line = self.run_main(
                f"{group_head}^1", group_head, "--queue-ref", ref
            )
            self.assertEqual(code, 1, line)
            self.assertIn(f"not greater than 0.2.0 at the base {first[:12]}", line)
            # A node fix with no bump, queued behind the release, is none.
            self.git("checkout", "-q", "-b", "fix", self.main_tip)
            (self.repo / "node/src/main.rs").write_text("// fix\n")
            self.git("commit", "-q", "-am", "fix")
            fix = self.git("rev-parse", "HEAD")
            self.git("checkout", "-q", "-b", "group-two", first)
            (self.repo / "node/src/main.rs").write_text("// fix\n")
            self.git("commit", "-q", "-am", "fix in the queue")
            with mock.patch.object(nvc, "read_pr_head", return_value=fix):
                code, line = self.run_main("HEAD^1", "HEAD", "--queue-ref", ref)
        self.assertEqual(code, 0, line)
        self.assertIn("the version is unchanged", line)

    def test_a_node_change_queued_ahead_fails_the_release(self):
        release = self.commit("0.2.0", "release")
        # The queue puts a node change ahead of the release, then the release.
        self.git("checkout", "-q", "-b", "group", self.main_tip)
        (self.repo / "node/src/lib.rs").write_text("// ahead\n")
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "a node change ahead")
        self.git("cherry-pick", release)
        ref = "gh-readonly-queue/main/pr-5-" + "a" * 40
        with (
            mock.patch.object(nvc, "read_pr_head", return_value=release),
            mock.patch.object(nvc, "read_lease", return_value=(False, None, False)),
            mock.patch.object(
                nvc, "read_record", return_value=nvc.Staged(release, "0.2.0-rc.1")
            ) as read,
        ):
            code, line = self.run_main("HEAD^1", "HEAD", "--queue-ref", ref)
        read.assert_called_once_with(5)
        self.assertEqual(code, 1, line)
        self.assertIn("node/src/lib.rs differs between the staged", line)

    def test_an_unreadable_record_exits_2(self):
        release = self.commit("0.2.0", "release")
        failing = mock.patch.object(
            nvc, "read_record", side_effect=nvc.Unreadable("HTTP 500")
        )
        with failing:
            code, line = self.run_main(self.main_tip, release, "--pr", "5")
        self.assertEqual((code, line), (2, "ERROR: HTTP 500"))

    def test_flags_that_do_not_combine_are_refused(self):
        ref = "gh-readonly-queue/main/pr-5-" + "a" * 40
        for extra in (
            ["--offline", "--queue-ref", ref],
            ["--inputs-changed", "--pr", "5"],
            ["--pr", "x"],
        ):
            with (
                self.subTest(extra=extra),
                self.assertRaises(SystemExit) as stop,
                contextlib.redirect_stderr(io.StringIO()),
            ):
                self.run_main(self.main_tip, "HEAD", *extra)
            self.assertEqual(stop.exception.code, 2)

    def test_inputs_changed_mode(self):
        (self.repo / "docs").mkdir()
        (self.repo / "docs/a.md").write_text("x\n")
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "docs")
        code, line = self.run_main(self.main_tip, "HEAD", "--inputs-changed")
        self.assertEqual(code, 1, line)
        self.assertTrue(line.startswith("no:"), line)
        (self.repo / "node/src a.rs").write_text("x\n")
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "a spaced node path")
        code, line = self.run_main(self.main_tip, "HEAD", "--inputs-changed")
        self.assertEqual(code, 0, line)
        self.assertEqual(line, f"yes: node/src a.rs changed since {self.main_tip[:12]}")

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

    def test_a_staged_commit_that_cannot_be_fetched_is_unreadable(self):
        with self.assertRaises(nvc.Unreadable):
            nvc.ensure_commit("0" * 40)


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
    """node-image.yml builds on exactly the node code paths."""

    def test_trigger_paths_match_the_node_code_paths(self):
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
