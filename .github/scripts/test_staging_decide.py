"""Stdlib `unittest` tests for `staging_decide.py`: every outcome of the
decision, in order, each stage check, the force-release and the outputs.
The decision is a pure function of the state, so no test reads the network.
Run via `make tools-tests`.
"""

from __future__ import annotations

import tempfile
import unittest
from dataclasses import replace
from pathlib import Path

import staging_decide
from staging_decide import Pr, Probe, Record, State, decide, force_release

MAIN = "a" * 40
HEAD = "b" * 40
OTHER = "c" * 40
PROD = "d" * 40

THIS = Pr(number=7, open=True, labelled=True, head=HEAD, fork=False)


def probe(exists: bool = False, contains: bool = True) -> Probe:
    return Probe(lambda _tag: exists, lambda: contains)


def record(pr: int = 7, sha: str = HEAD, tag: str = "0.2.0-rc.1") -> Record:
    return Record(id=11, sha=sha, pr=pr, tag=tag, created="2026-12-08T10:00:00Z")


def free(**kw) -> State:
    """Staging free at main, PR #7 labelled with a valid candidate tag."""
    base = State(
        pr=THIS,
        tag="0.2.0-rc.1",
        version="0.2.0",
        staging=MAIN,
        main=MAIN,
        prod=PROD,
        held=False,
        record=None,
    )
    return replace(base, **kw)


def held_by(rec: Record, **kw) -> State:
    return free(**{"staging": rec.sha, "held": True, "record": rec, **kw})


class DecideTests(unittest.TestCase):
    def test_a_fork_is_refused(self):
        got = decide(free(pr=replace(THIS, fork=True)), probe())
        self.assertEqual(got.action, "refuse")
        self.assertIn("another repository", got.line)

    def test_held_with_no_record_is_refused(self):
        got = decide(free(staging=OTHER, held=True), probe())
        self.assertEqual(got.action, "refuse")
        self.assertIn("force-release", got.line)

    def test_a_record_for_another_tip_is_refused(self):
        got = decide(held_by(record(), staging=OTHER), probe())
        self.assertIn("force-release", got.line)

    def test_free_with_an_active_record_is_refused(self):
        got = decide(free(record=record()), probe())
        self.assertIn("force-release", got.line)

    def test_a_dead_holder_is_released_then_this_pr_stages(self):
        dead = replace(THIS, number=3, open=False, head=OTHER)
        got = decide(held_by(record(pr=3, sha=OTHER), holder=dead), probe())
        self.assertEqual((got.action, got.release_first), ("stage", True))

    def test_a_dead_holder_is_released_even_when_this_stage_is_refused(self):
        dead = replace(THIS, number=3, open=False, head=OTHER)
        state = held_by(record(pr=3, sha=OTHER), holder=dead, tag="0.2.0-rc.0")
        got = decide(state, probe())
        self.assertEqual(got.action, "release")
        self.assertIn("positive integer", got.refused)
        out = staging_decide.outputs(got, state)
        self.assertEqual(out["retire"], "11")
        self.assertIn("positive integer", out["refused"])

    def test_a_record_naming_no_pr_is_a_disagreement(self):
        got = decide(held_by(record(pr=0, sha=OTHER)), probe())
        self.assertEqual(got.action, "refuse")
        self.assertIn("force-release", got.line)

    def test_an_unlabelled_holder_is_released_and_nothing_else(self):
        gone = replace(THIS, number=3, labelled=False, head=OTHER)
        state = held_by(record(pr=3, sha=OTHER), holder=gone, tag="")
        got = decide(state, probe())
        self.assertEqual(got.action, "release")

    def test_a_live_holder_refuses_naming_it(self):
        live = replace(THIS, number=3, head=OTHER)
        got = decide(held_by(record(pr=3, sha=OTHER), holder=live), probe())
        self.assertEqual(got.action, "refuse")
        self.assertIn("PR #3 since 2026-12-08T10:00:00Z", got.line)

    def test_this_holder_with_an_empty_tag_releases(self):
        got = decide(held_by(record(), tag=""), probe())
        self.assertEqual(got.action, "release")

    def test_this_holder_unlabelled_releases(self):
        got = decide(held_by(record(), pr=replace(THIS, labelled=False)), probe())
        self.assertEqual(got.action, "release")

    def test_this_holder_closed_releases(self):
        got = decide(held_by(record(), pr=replace(THIS, open=False)), probe())
        self.assertEqual(got.action, "release")

    def test_this_holder_with_a_new_tag_stages(self):
        got = decide(held_by(record(), tag="0.2.0-rc.2"), probe())
        self.assertEqual((got.action, got.release_first), ("stage", False))

    def test_this_holder_with_the_same_tag_does_nothing(self):
        got = decide(held_by(record()), probe())
        self.assertEqual(got.action, "nothing")

    def test_free_and_labelled_with_a_tag_stages(self):
        got = decide(free(), probe())
        self.assertEqual(got.action, "stage")
        self.assertIn("0.2.0-rc.1", got.line)

    def test_free_with_no_tag_does_nothing(self):
        got = decide(free(tag=""), probe())
        self.assertEqual(got.action, "nothing")

    def test_free_and_unlabelled_does_nothing(self):
        got = decide(free(pr=replace(THIS, labelled=False)), probe())
        self.assertEqual(got.action, "nothing")

    def test_an_absent_staging_branch_is_free(self):
        got = decide(free(staging=None), probe())
        self.assertEqual(got.action, "stage")


class StageCheckTests(unittest.TestCase):
    def refused(self, state: State, pr: Probe | None = None) -> str:
        got = decide(state, pr or probe())
        self.assertEqual(got.action, "refuse")
        return got.line

    def test_a_tag_off_the_crate_version_is_refused(self):
        self.assertIn("is not 0.2.0-rc.N", self.refused(free(tag="0.3.0-rc.1")))

    def test_a_zero_rc_is_refused(self):
        self.assertIn("positive integer", self.refused(free(tag="0.2.0-rc.0")))

    def test_a_non_ascii_rc_digit_is_refused(self):
        # U+0662, an Arabic-Indic digit, which `\d` would take after the 1.
        self.assertIn("positive integer", self.refused(free(tag="0.2.0-rc.1٢")))

    def test_a_plain_version_is_refused(self):
        self.assertIn("-rc.N", self.refused(free(tag="0.2.0")))

    def test_a_head_with_no_version_is_refused(self):
        self.assertIn("no version", self.refused(free(version=None)))

    def test_a_published_tag_is_refused(self):
        self.assertIn("Docker Hub", self.refused(free(), probe(exists=True)))

    def test_a_head_without_prod_is_refused(self):
        self.assertIn("merge main", self.refused(free(), probe(contains=False)))

    def test_no_prod_branch_skips_that_check(self):
        got = decide(free(prod=None), probe(contains=False))
        self.assertEqual(got.action, "stage")


class ForceReleaseTests(unittest.TestCase):
    def test_it_names_the_holder(self):
        got = force_release(held_by(record(pr=3, sha=OTHER), pr=None))
        self.assertEqual(got.action, "release")
        self.assertIn("PR #3", got.line)

    def test_it_releases_with_no_record(self):
        got = force_release(free(pr=None, staging=OTHER, held=True))
        self.assertIn("no active record", got.line)


class OutputTests(unittest.TestCase):
    def test_a_release_retires_the_record(self):
        state = held_by(record(), tag="")
        out = staging_decide.outputs(decide(state, probe()), state)
        self.assertEqual(out["retire"], "11")
        self.assertEqual(out["tip"], HEAD)

    def test_a_first_stage_retires_nothing(self):
        state = free()
        out = staging_decide.outputs(decide(state, probe()), state)
        self.assertEqual((out["action"], out["retire"]), ("stage", ""))

    def test_parsers(self):
        self.assertEqual(staging_decide.image_tag("  ImageTag: ''\n"), "")
        self.assertEqual(
            staging_decide.image_tag("  ImageTag: '1.0.0-rc.2'\n"), "1.0.0-rc.2"
        )
        self.assertIsNone(staging_decide.image_tag(None))
        manifest = '[package]\nname = "x"\nversion = "0.2.0"\n'
        self.assertEqual(staging_decide.crate_version(manifest), "0.2.0")


class FakeApi(staging_decide.Api):
    """Answers from a table of path → reply; a missing path is a 404."""

    def __init__(self, replies: dict):
        super().__init__("DASMAC-com/dropset", "t")
        self.replies = replies
        self.posts: list[tuple[str, dict]] = []

    def call(self, method, url, body=None, *, raw=False, auth=True):
        if method == "POST":
            self.posts.append((url, body))
            return {"id": 99}
        return self.replies.get(url)


class MainTests(unittest.TestCase):
    def test_a_refusal_exits_1_and_writes_the_summary(self):
        api = FakeApi(
            {
                "git/ref/heads/main": {"object": {"sha": MAIN}},
                "pulls/7": {
                    "state": "open",
                    "labels": [{"name": "staging"}],
                    "head": {"sha": HEAD, "repo": {"full_name": "someone/fork"}},
                },
            }
        )
        with tempfile.TemporaryDirectory() as tmp:
            summary, output = Path(tmp, "s"), Path(tmp, "o")
            args = ["decide", "--pr", "7", "--summary", str(summary)]
            status = staging_decide.main(args + ["--output", str(output)], api)
            self.assertEqual(status, 1)
            self.assertIn("another repository", summary.read_text())
            self.assertIn("action=refuse", output.read_text())

    def test_record_writes_a_lease_deployment(self):
        api = FakeApi({})
        args = ["record", "--sha", HEAD, "--pr", "7", "--tag", "0.2.0-rc.1"]
        self.assertEqual(staging_decide.main(args, api), 0)
        url, body = api.posts[0]
        self.assertEqual((url, body["task"]), ("deployments", "staging-lease"))
        self.assertTrue(body["transient_environment"])
        self.assertEqual(api.posts[1][1], {"state": "success"})


if __name__ == "__main__":
    unittest.main()
