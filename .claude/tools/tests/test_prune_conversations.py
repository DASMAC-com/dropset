"""Stdlib ``unittest`` tests for prune_conversations' pure decision logic —
the age/open-PR rule, the live-worktree and recent-activity protections,
worktree parsing, the dropset-set derivation, the under-root path guard, the
invocation guards that refuse an unprotected run, and the destructive
``safe_delete`` guard's refusal branches. Run via the repo's ``make
tools-tests``.
"""

import io
import json
import os
import subprocess
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

import prune_conversations as pc

from prune_conversations import (
    PruneError,
    Record,
    base_worktree,
    decide_history,
    decide_slug,
    dropset_slug_sets,
    former_worktree_prefix,
    is_within,
    kept_by_reason,
    parse_worktrees,
    read_active_slugs,
    read_worktrees,
    render_manifest,
    render_summary,
    resolve_dropset_repo,
    safe_delete,
    session_uuids_in,
    slugify,
    worktree_tag,
)

# A fixed "now" so age comparisons are deterministic; cutoff = now - 2 days.
NOW = 1_000_000.0
DAY = 86_400.0
CUTOFF = NOW - 2 * DAY  # entries with mtime < CUTOFF are "aged"
OLD = CUTOFF - 10_000  # comfortably older than the threshold
FRESH = CUTOFF + 10_000  # comfortably within the threshold


class SlugifyTests(unittest.TestCase):
    def test_replaces_slashes_and_dots(self):
        self.assertEqual(slugify(Path("/repos/dropset")), "-repos-dropset")
        self.assertEqual(
            slugify(Path("/a/.claude/worktrees/eng-663")),
            "-a--claude-worktrees-eng-663",
        )


class ParseWorktreesTests(unittest.TestCase):
    def test_parses_paths_and_short_branches(self):
        porcelain = (
            "worktree /repos/dropset\n"
            "HEAD abc\n"
            "branch refs/heads/main\n"
            "\n"
            "worktree /repos/dropset/.claude/worktrees/eng-663\n"
            "HEAD def\n"
            "branch refs/heads/eng-663\n"
        )
        self.assertEqual(
            parse_worktrees(porcelain),
            [
                ("/repos/dropset", "main"),
                ("/repos/dropset/.claude/worktrees/eng-663", "eng-663"),
            ],
        )

    def test_detached_worktree_has_no_branch(self):
        porcelain = "worktree /tmp/wt\nHEAD abc\ndetached\n"
        self.assertEqual(parse_worktrees(porcelain), [("/tmp/wt", None)])


class DropsetSlugSetsTests(unittest.TestCase):
    def test_forward_derivation_and_protection(self):
        worktrees = [
            ("/repos/dropset", "main"),
            ("/repos/dropset/.claude/worktrees/eng-663", "eng-663"),
        ]
        live, protected = dropset_slug_sets(worktrees, {"eng-663"})
        self.assertIn(slugify(Path("/repos/dropset")), live)
        self.assertIn(
            slugify(Path("/repos/dropset/.claude/worktrees/eng-663")),
            live,
        )
        # only the open-PR branch's slug is protected
        self.assertEqual(
            protected,
            {slugify(Path("/repos/dropset/.claude/worktrees/eng-663"))},
        )

    def test_sibling_repo_not_swept_in(self):
        # dropset-beta is a *different* repo; its slug starts with the base
        # repo's slug but must NOT be in the dropset set (forward derivation,
        # not prefix matching). It simply never appears in dropset's worktrees.
        worktrees = [("/repos/dropset", "main")]
        live, _ = dropset_slug_sets(worktrees, set())
        self.assertNotIn(slugify(Path("/repos/dropset-beta")), live)


class DraftPrWorktreeFixtureTests(unittest.TestCase):
    """End-to-end over the real fixture shape: porcelain → slug sets → decision.

    The filed requirement names a worktree list plus a **draft** PR, so this
    walks the whole path rather than calling ``decide_slug`` directly — the
    2026-09-07 loss happened between those stages (an empty worktree list meant
    the protected branch mapped to no slug), which a unit test of the decision
    alone cannot reach.

    Note what "draft" contributes here: nothing at this layer, deliberately.
    The REST ``state`` filter is open/closed only, with ``draft`` a separate
    field, so a draft PR reaches the tool as an ordinary protected branch —
    verified against a live draft PR. The original filing's theory that drafts
    were being excluded was wrong, and the test that would have caught the real
    bug is the second one below: no PR at all, and the slug still survives.
    """

    PORCELAIN = (
        "worktree /repos/dropset\n"
        "HEAD abc\n"
        "branch refs/heads/main\n"
        "\n"
        "worktree /repos/dropset/.claude/worktrees/eng-1192\n"
        "HEAD def\n"
        "branch refs/heads/eng-1192\n"
    )
    SLUG = slugify(Path("/repos/dropset/.claude/worktrees/eng-1192"))

    def _decide(self, protected_branches):
        worktrees = parse_worktrees(self.PORCELAIN)
        live, protected = dropset_slug_sets(worktrees, protected_branches)
        return decide_slug(
            self.SLUG,
            OLD,
            live_slugs=live,
            protected_slugs=protected,
            current_slug=None,
            cutoff_ts=CUTOFF,
            former_prefix=former_worktree_prefix(base_worktree(worktrees)),
        )

    def test_a_branch_with_a_draft_pr_is_kept(self):
        decision = self._decide({"eng-1192"})
        self.assertFalse(decision.delete)
        self.assertEqual(decision.reason, "open PR")

    def test_the_slug_survives_even_when_the_pr_lookup_returns_nothing(self):
        # The actual 2026-09-07 shape: the protection list arrives empty. Under
        # the old rule this deleted; the live worktree now carries it alone.
        decision = self._decide(set())
        self.assertFalse(decision.delete)
        self.assertEqual(decision.reason, "live worktree")


class DecideSlugTests(unittest.TestCase):
    def _decide(self, slug, mtime, live, protected, current):
        return decide_slug(
            slug,
            mtime,
            live_slugs=live,
            protected_slugs=protected,
            current_slug=current,
            cutoff_ts=CUTOFF,
        )

    def test_current_slug_always_kept(self):
        d = self._decide("cur", OLD, {"cur"}, set(), "cur")
        self.assertFalse(d.delete)
        self.assertEqual(d.reason, "current session")

    def test_dropset_open_pr_kept_regardless_of_age(self):
        d = self._decide("d", OLD, {"d"}, {"d"}, None)
        self.assertFalse(d.delete)
        self.assertEqual(d.reason, "open PR")

    def test_a_live_worktree_is_kept_when_aged_with_no_open_pr(self):
        # The regression test for the 2026-09-07 loss. This case used to delete
        # ("dropset-old"): a worktree that exists on disk was age-ruled, and its
        # only protection was an open-PR list supplied over the network. An
        # existing worktree now protects itself, so no lookup failure — and no
        # omitted argument — can reach a live session's transcript.
        d = self._decide("d", OLD, {"d"}, set(), None)
        self.assertFalse(d.delete)
        self.assertEqual(d.reason, "live worktree")

    def test_dropset_fresh_kept(self):
        d = self._decide("d", FRESH, {"d"}, set(), None)
        self.assertFalse(d.delete)

    def test_non_dropset_aged_deleted(self):
        d = self._decide("x", OLD, {"d"}, set(), None)
        self.assertTrue(d.delete)
        self.assertEqual(d.category, "non-dropset")

    def test_non_dropset_fresh_kept(self):
        d = self._decide("x", FRESH, {"d"}, set(), None)
        self.assertFalse(d.delete)

    def test_recent_prompt_activity_keeps_a_slug_with_no_other_protection(self):
        # The guard that survives a total failure of the PR lookup: no live
        # worktree, no protected branch, aged past the cutoff — kept anyway,
        # because the operator was prompting there.
        d = decide_slug(
            "busy",
            OLD,
            live_slugs=set(),
            protected_slugs=set(),
            current_slug=None,
            cutoff_ts=CUTOFF,
            active_slugs={"busy"},
        )
        self.assertFalse(d.delete)
        self.assertEqual(d.reason, "recent session activity")

    def test_recent_activity_beats_a_completed_marking(self):
        # Completion is the caller's set arithmetic; prompts are the operator's
        # own behavior. Believing the human costs disk; believing the
        # arithmetic can cost a transcript.
        d = decide_slug(
            "both",
            OLD,
            live_slugs=set(),
            protected_slugs=set(),
            current_slug=None,
            cutoff_ts=CUTOFF,
            completed_slugs={"both"},
            active_slugs={"both"},
        )
        self.assertFalse(d.delete)
        self.assertEqual(d.reason, "recent session activity")

    def test_a_pruned_away_worktree_is_labelled_dropset_not_non_dropset(self):
        # Same delete decision as before, different label. "non-dropset
        # transcripts" is what a human waves through, and mislabelling is what
        # made the real loss approvable.
        prefix = former_worktree_prefix(Path("/repos/dropset"))
        d = decide_slug(
            prefix + "eng-1192",
            OLD,
            live_slugs=set(),
            protected_slugs=set(),
            current_slug=None,
            cutoff_ts=CUTOFF,
            former_prefix=prefix,
        )
        self.assertTrue(d.delete)
        self.assertEqual(d.category, "dropset-old")

    def test_a_pruned_away_worktree_within_age_is_kept(self):
        prefix = former_worktree_prefix(Path("/repos/dropset"))
        d = decide_slug(
            prefix + "eng-1192",
            FRESH,
            live_slugs=set(),
            protected_slugs=set(),
            current_slug=None,
            cutoff_ts=CUTOFF,
            former_prefix=prefix,
        )
        self.assertFalse(d.delete)
        self.assertEqual(d.reason, "worktree gone, within age")

    def test_completed_work_skips_the_age_grace_period(self):
        # The whole point: a worktree that is gone and a PR that is merged is
        # finished, so a two-day grace period protects nothing.
        d = decide_slug(
            "done",
            FRESH,
            live_slugs=set(),
            protected_slugs=set(),
            current_slug=None,
            cutoff_ts=CUTOFF,
            completed_slugs={"done"},
        )
        self.assertTrue(d.delete)
        self.assertEqual(d.category, "completed")

    def test_an_open_pr_beats_a_completed_marking(self):
        # They are mutually exclusive by construction, so ordering it this way
        # means a bug in the caller's set arithmetic costs disk, not data.
        d = decide_slug(
            "both",
            OLD,
            live_slugs={"both"},
            protected_slugs={"both"},
            current_slug=None,
            cutoff_ts=CUTOFF,
            completed_slugs={"both"},
        )
        self.assertFalse(d.delete)
        self.assertEqual(d.reason, "open PR")

    def test_a_live_worktree_beats_a_completed_marking(self):
        # Reachable in practice: the skill computes "completed" from PR state,
        # which says nothing about whether the checkout is still on disk.
        d = decide_slug(
            "both",
            OLD,
            live_slugs={"both"},
            protected_slugs=set(),
            current_slug=None,
            cutoff_ts=CUTOFF,
            completed_slugs={"both"},
        )
        self.assertFalse(d.delete)
        self.assertEqual(d.reason, "live worktree")

    def test_an_open_pr_protects_a_slug_even_outside_the_live_set(self):
        # The open-PR check sits above the live-worktree branch, so the
        # guarantee is "an open PR is never pruned" rather than "…if we also
        # recognized its worktree".
        #
        # A NO-OP with today's caller, asserted so the ordering is deliberate
        # rather than an accident: `dropset_slug_sets` builds `protected` as a
        # strict subset of `live` from one loop, so this state is unreachable
        # through `run()`. It would matter only if protected slugs ever came
        # from a source other than the worktree list. Do not re-describe this as
        # protecting a pruned-away worktree — such a branch contributes no
        # worktree entry, so it cannot reach `protected` either.
        d = self._decide("x", OLD, set(), {"x"}, None)
        self.assertFalse(d.delete)
        self.assertEqual(d.reason, "open PR")

    def test_the_current_session_beats_a_completed_marking(self):
        d = decide_slug(
            "cur",
            OLD,
            live_slugs=set(),
            protected_slugs=set(),
            current_slug="cur",
            cutoff_ts=CUTOFF,
            completed_slugs={"cur"},
        )
        self.assertFalse(d.delete)

    def test_the_new_optional_sets_default_to_inert(self):
        # active_slugs and former_prefix both default to None, so a caller that
        # passes neither gets the plain live/age behavior.
        d = self._decide("d", FRESH, {"d"}, set(), None)
        self.assertFalse(d.delete)
        self.assertEqual(d.reason, "live worktree")
        d = self._decide("x", OLD, set(), set(), None)
        self.assertTrue(d.delete)
        self.assertEqual(d.category, "non-dropset")


class KeptByReasonTests(unittest.TestCase):
    """One collapsed 'protected' figure read as open-PR protection when only
    four of 41 records actually were — the rest were the blunt age rule."""

    @staticmethod
    def _record(reason, delete=False):
        return Record(Path("/x"), "kept", delete, reason, 0)

    def test_kept_records_are_counted_per_reason(self):
        groups = {
            "kept": [
                self._record("open PR"),
                self._record("open PR"),
                self._record("dropset, within age"),
            ]
        }
        self.assertEqual(
            kept_by_reason(groups),
            {"dropset, within age": 1, "open PR": 2},
        )

    def test_deleted_records_are_not_counted_as_kept(self):
        groups = {"dropset-old": [self._record("older than threshold", delete=True)]}
        self.assertEqual(kept_by_reason(groups), {})


class DecideHistoryTests(unittest.TestCase):
    def test_current_uuid_kept(self):
        d = decide_history("uuid-1", OLD, current_uuid="uuid-1", cutoff_ts=CUTOFF)
        self.assertFalse(d.delete)

    def test_aged_deleted(self):
        d = decide_history("uuid-2", OLD, current_uuid="uuid-1", cutoff_ts=CUTOFF)
        self.assertTrue(d.delete)
        self.assertEqual(d.category, "file-history")

    def test_fresh_kept(self):
        d = decide_history("uuid-2", FRESH, current_uuid="uuid-1", cutoff_ts=CUTOFF)
        self.assertFalse(d.delete)

    def test_a_session_of_a_kept_project_survives_the_age_rule(self):
        # The other half of the 2026-09-07 loss: file-history was age-only, so
        # protecting the transcript alone would still leave the same session
        # half-destroyable.
        d = decide_history(
            "uuid-2",
            OLD,
            current_uuid=None,
            cutoff_ts=CUTOFF,
            protected_uuids={"uuid-2"},
        )
        self.assertFalse(d.delete)
        self.assertEqual(d.reason, "session of a kept project")

    def test_an_unprotected_session_still_ages_out(self):
        d = decide_history(
            "uuid-3",
            OLD,
            current_uuid=None,
            cutoff_ts=CUTOFF,
            protected_uuids={"uuid-2"},
        )
        self.assertTrue(d.delete)


class DecideMarkerTests(unittest.TestCase):
    def _decide(self, name, mtime, **sets):
        return pc.decide_marker(
            name,
            mtime,
            current_uuid=sets.get("current"),
            cutoff_ts=CUTOFF,
            purged_uuids=sets.get("purged", set()),
            kept_uuids=sets.get("kept", set()),
        )

    def test_a_fresh_record_follows_its_purged_transcript(self):
        d = self._decide("u1", FRESH, purged={"u1"})
        self.assertTrue(d.delete)
        self.assertEqual(d.reason, "transcript purged")

    def test_a_kept_transcript_keeps_an_aged_record(self):
        self.assertFalse(self._decide("u1", OLD, kept={"u1"}).delete)

    def test_keep_beats_purge_and_the_current_session_beats_both(self):
        # A set-arithmetic slip costs a few bytes, never a live session's record.
        self.assertFalse(self._decide("u1", OLD, kept={"u1"}, purged={"u1"}).delete)
        self.assertFalse(self._decide("u1", OLD, current="u1", purged={"u1"}).delete)

    def test_an_orphan_is_age_ruled(self):
        self.assertTrue(self._decide("u1", OLD).delete)
        self.assertFalse(self._decide("u1", FRESH).delete)


class IsWithinTests(unittest.TestCase):
    def test_under_root_true_escape_false(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "root"
            (root / "child").mkdir(parents=True)
            self.assertTrue(is_within(root, root / "child"))
            # a sibling outside the root is rejected
            outside = Path(tmp) / "outside"
            outside.mkdir()
            self.assertFalse(is_within(root, outside))
            # the root itself is not "under" the root
            self.assertFalse(is_within(root, root))


class SafeDeleteTests(unittest.TestCase):
    """The one `rmtree` caller: it must delete a real directory under a known
    root and **refuse** anything else (symlink, non-dir, outside every root)."""

    def _record(self, path, size=123):
        return Record(
            path=path, category="dropset-old", delete=True, reason="", size=size
        )

    def test_an_empty_worktree_written_into_since_the_dry_run_stays(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "root"
            victim = root / "9999"
            victim.mkdir(parents=True)
            (victim / "new").write_text("x", encoding="utf-8")
            record = Record(victim, "empty-worktree", True, "", 0)
            self.assertEqual(safe_delete(record, [root]), 0)
            self.assertTrue((victim / "new").exists())
            (victim / "new").unlink()
            safe_delete(record, [root])
            self.assertFalse(victim.exists())

    def test_deletes_real_dir_under_root_and_returns_size(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "root"
            victim = root / "slug"
            victim.mkdir(parents=True)
            (victim / "f").write_text("x", encoding="utf-8")
            freed = safe_delete(self._record(victim, size=999), [root])
            self.assertEqual(freed, 999)
            self.assertFalse(victim.exists())

    def test_refuses_outside_every_root(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "root"
            root.mkdir()
            outside = Path(tmp) / "outside"
            outside.mkdir()
            freed = safe_delete(self._record(outside), [root])
            self.assertEqual(freed, 0)
            self.assertTrue(outside.exists())  # untouched

    def test_refuses_symlink_entry(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "root"
            root.mkdir()
            real = Path(tmp) / "real"
            real.mkdir()
            link = root / "link"
            os.symlink(real, link)
            freed = safe_delete(self._record(link), [root])
            self.assertEqual(freed, 0)
            self.assertTrue(real.exists())  # symlink target never followed/deleted
            self.assertTrue(link.is_symlink())

    def test_refuses_missing_or_non_dir(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "root"
            root.mkdir()
            missing = root / "gone"
            self.assertEqual(safe_delete(self._record(missing), [root]), 0)


class DigestDirTests(unittest.TestCase):
    """The session digests age out with the transcripts they summarize; the
    medians' history file never does."""

    def _dir(self, tmp):
        directory = Path(tmp) / "repo" / pc.DIGEST_SUBDIR
        directory.mkdir(parents=True)
        for name, mtime in (
            ("digest-2026-10-01.md", OLD),
            ("digest-2026-10-01.json", OLD),
            ("digest-2026-10-24.md", FRESH),
            ("history.jsonl", OLD),
        ):
            (directory / name).write_text("x", encoding="utf-8")
            os.utime(directory / name, (mtime, mtime))
        return directory

    def test_aged_digests_are_deleted_and_history_is_left_alone(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory = self._dir(tmp)
            records = pc.scan_digest_dir(directory, CUTOFF)
            doomed = sorted(r.path.name for r in records if r.delete)
            self.assertEqual(doomed, ["digest-2026-10-01.json", "digest-2026-10-01.md"])
            self.assertNotIn("history.jsonl", {r.path.name for r in records})
            for r in records:
                if r.delete:
                    self.assertEqual(r.category, "digests")
                    self.assertEqual(safe_delete(r, [directory]), 1)
            self.assertEqual(
                sorted(p.name for p in directory.iterdir()),
                ["digest-2026-10-24.md", "history.jsonl"],
            )

    def test_a_digest_record_is_deleted_only_as_a_file_under_its_root(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory = self._dir(tmp)
            outside = Path(tmp) / "digest-x.md"
            outside.write_text("x", encoding="utf-8")
            record = Record(outside, "digests", True, "older than threshold", 1)
            self.assertEqual(safe_delete(record, [directory]), 0)
            self.assertTrue(outside.exists())

    def test_the_manifest_names_the_digest_group(self):
        record = Record(
            Path("/r/digest-a.md"), "digests", True, "older than threshold", 0
        )
        out = render_manifest({"digests": [record]}, 0)
        self.assertIn("session digests (aged): 1 file(s)", out)
        self.assertIn("- digest-a.md", out)


class ScratchRootTests(unittest.TestCase):
    """A base-checkout session's scratch goes 7 days after its last write —
    a write anywhere under it, not the directory's own mtime."""

    CUT = NOW - 7 * DAY

    def _session(self, root: Path, name: str, dir_mtime: float, file_mtime: float):
        directory = root / name
        directory.mkdir(parents=True)
        (directory / "ops.json").write_text("[]", encoding="utf-8")
        os.utime(directory / "ops.json", (file_mtime, file_mtime))
        os.utime(directory, (dir_mtime, dir_mtime))

    def test_only_a_session_with_no_recent_write_is_deleted(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "repo" / pc.SCRATCH_SUBDIR
            old = self.CUT - 10_000
            self._session(root, "sid-stale", old, old)
            # An old directory whose file was rewritten in place is live.
            self._session(root, "sid-rewritten", old, self.CUT + 10_000)
            self._session(root, "sid-current", old, old)
            (root / "loose.txt").write_text("x", encoding="utf-8")
            records = pc.scan_scratch_root(
                root, current_uuid="sid-current", cutoff_ts=self.CUT
            )
            doomed = [r.path.name for r in records if r.delete]
            self.assertEqual(doomed, ["sid-stale"])
            self.assertNotIn("loose.txt", {r.path.name for r in records})
            (record,) = [r for r in records if r.delete]
            self.assertEqual(record.category, "scratch")
            self.assertGreater(safe_delete(record, [root]), 0)
            self.assertEqual(
                sorted(p.name for p in root.iterdir()),
                ["loose.txt", "sid-current", "sid-rewritten"],
            )

    def test_a_delete_inside_a_subdirectory_counts_as_a_write(self):
        # Removing stale files from `<scratch>/tasks/` moves only that
        # directory's mtime; the session is still live.
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "repo" / pc.SCRATCH_SUBDIR
            old = self.CUT - 10_000
            self._session(root, "sid-sub", old, old)
            tasks = root / "sid-sub" / "tasks"
            tasks.mkdir()
            fresh = self.CUT + 10_000
            os.utime(tasks, (fresh, fresh))
            os.utime(root / "sid-sub", (old, old))
            records = pc.scan_scratch_root(root, current_uuid=None, cutoff_ts=self.CUT)
            self.assertEqual([r.path.name for r in records if r.delete], [])

    def test_the_manifest_names_the_scratch_group(self):
        record = Record(Path("/r/sid-a"), "scratch", True, "no write in 7 days", 0)
        out = render_manifest({"scratch": [record]}, 0)
        self.assertIn("base-checkout session scratch", out)


class SessionUuidsInTests(unittest.TestCase):
    def test_reads_transcript_stems_and_ignores_other_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            slug = Path(tmp)
            (slug / "aaa-111.jsonl").write_text("{}\n", encoding="utf-8")
            (slug / "bbb-222.jsonl").write_text("{}\n", encoding="utf-8")
            (slug / "notes.txt").write_text("x", encoding="utf-8")
            (slug / "sub").mkdir()
            self.assertEqual(session_uuids_in(slug), {"aaa-111", "bbb-222"})

    def test_a_missing_directory_is_not_an_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(session_uuids_in(Path(tmp) / "nope"), set())


class RunWiringTests(unittest.TestCase):
    """End-to-end over ``run()`` against a synthetic ``~/.claude`` tree.

    Every other test here exercises a pure function in isolation. That is not
    enough for this diff, because the 2026-09-07 loss did not happen inside a
    decision function — it happened in the **wiring**, where an omitted argument
    meant the worktree list never reached the decisions at all. Each helper can
    be individually correct while nothing connects them, and a unit-only suite
    stays green through exactly that.

    So this pins the connections: worktree list -> live/protected slug sets ->
    former-worktree prefix -> per-entry tag -> kept projects -> the session
    UUIDs those projects hold -> file-history protection -> the manifest.
    Reverting any one of those wiring lines fails this test.
    """

    BASE = "/repos/dropset"
    LIVE = "/repos/dropset/.claude/worktrees/eng-1192"
    WORKTREES = [(BASE, "main"), (LIVE, "eng-1192")]
    NOW = 2_000_000.0
    AGED = NOW - 10_000  # older than a zero-day cutoff

    def _tree(self, tmp):
        """Build the three roots, all aged well past any cutoff."""
        home = Path(tmp) / "claude"
        cache = Path(tmp) / "cache"
        projects = home / "projects"
        history = home / "file-history"
        for d in (projects, history, cache):
            d.mkdir(parents=True)

        prefix = pc.former_worktree_prefix(Path(self.BASE))
        made = {
            "live": projects / slugify(Path(self.LIVE)),
            "gone": projects / f"{prefix}eng-999",
            "foreign": projects / "-repos-elsewhere",
            "busy": projects / "-repos-busy",
        }
        for path in made.values():
            path.mkdir()
        # The live worktree's transcript — this is what joins it to file-history.
        (made["live"] / "live-session.jsonl").write_text("{}\n", encoding="utf-8")
        # A pruned worktree's transcript, whose estimate sidecar goes with it.
        (made["gone"] / "gone-session.jsonl").write_text("{}\n", encoding="utf-8")
        (history / "live-session").mkdir()
        (history / "orphan-session").mkdir()

        # A prompt in "busy" newer than the cutoff, so the activity guard fires.
        (home / "history.jsonl").write_text(
            json.dumps({"project": "/repos/busy", "timestamp": self.NOW * 1000}) + "\n",
            encoding="utf-8",
        )

        for path in list(made.values()) + [
            history / "live-session",
            history / "orphan-session",
        ]:
            os.utime(path, (self.AGED, self.AGED))
        return home, cache

    def _run(self, tmp, argv=(), keep_mocks=False):
        home, cache = self._tree(tmp)
        buf = io.StringIO()
        with (
            mock.patch.object(pc, "claude_home", return_value=home),
            mock.patch.object(pc, "cli_cache_root", return_value=cache),
            # Every transcript here counts as digested; the digested rule has
            # its own tests below.
            mock.patch.object(pc, "digest_close_ts", return_value=1e12),
            mock.patch.object(
                pc, "resolve_dropset_repo", return_value=self.BASE
            ) as resolve,
            mock.patch.object(
                pc, "read_worktrees", return_value=self.WORKTREES
            ) as read,
            redirect_stdout(buf),
        ):
            code = pc.run(
                [
                    "prune_conversations.py",
                    "--age-days",
                    "0",
                    "--now",
                    str(self.NOW),
                    *argv,
                ]
            )
        self.assertEqual(code, 0)
        return (buf.getvalue(), resolve, read) if keep_mocks else buf.getvalue()

    def test_the_resolved_repo_is_what_reaches_the_worktree_lookup(self):
        """The one wiring link the rest of this class cannot see.

        Both endpoints are stubbed, so asserting only on the printed manifest
        leaves this link untested — and it is the link the 2026-09-07 loss ran
        through. Reverting ``read_worktrees(repo)`` to
        ``read_worktrees(args.dropset_repo)``, or dropping the
        ``resolve_dropset_repo`` call entirely, reproduces the incident
        invocation exactly while every output assertion here still passes. So
        assert the call arguments, not just the output.
        """
        with tempfile.TemporaryDirectory() as tmp:
            _out, resolve, read = self._run(
                tmp, argv=("--dropset-repo", "/passed/explicitly"), keep_mocks=True
            )
        # The parsed flag reaches the resolver...
        resolve.assert_called_once_with("/passed/explicitly")
        # ...and the RESOLVED value, not the raw flag, reaches the lookup.
        read.assert_called_once_with(self.BASE)

    def test_a_live_worktrees_transcript_and_file_history_both_survive(self):
        # The whole point of the fix, asserted through the wiring rather than
        # through decide_slug/decide_history in isolation.
        with tempfile.TemporaryDirectory() as tmp:
            out = self._run(tmp)
        self.assertIn("live worktree: 1", out)
        self.assertIn("session of a kept project: 1", out)

    def test_the_activity_guard_reaches_the_decision(self):
        # Pins `read_active_slugs(cutoff_ts)` actually being computed and passed
        # through; dropping either leaves this slug aged and deletable.
        with tempfile.TemporaryDirectory() as tmp:
            out = self._run(tmp)
        self.assertIn("recent session activity: 1", out)

    def test_a_pruned_away_worktree_is_named_by_its_tag_in_the_manifest(self):
        # Pins the tag being assigned in scan_slug_root, not merely rendered by
        # render_manifest from a hand-built Record.
        with tempfile.TemporaryDirectory() as tmp:
            out = self._run(tmp)
        self.assertIn("dropset transcripts (worktree gone, aged)", out)
        self.assertIn("- eng-999", out)

    def test_an_untagged_deletion_is_still_named_in_the_manifest(self):
        # The security-lens gap: naming only tagged entries would leave exactly
        # the wrongly-resolved-repo case printing as an anonymous bulk line.
        with tempfile.TemporaryDirectory() as tmp:
            out = self._run(tmp)
        self.assertIn("- -repos-elsewhere", out)

    def test_an_orphan_file_history_dir_still_ages_out(self):
        # The protection must be a join, not a blanket keep: a session UUID with
        # no kept project behind it is still reclaimable.
        with tempfile.TemporaryDirectory() as tmp:
            out = self._run(tmp)
        self.assertIn("- orphan-session", out)

    def _sidecars(self, tmp):
        """Estimate sidecars for the deleted and the kept session. An absolute
        ``ESTIMATE_DIR`` replaces the base-relative one under ``/``."""
        state = Path(tmp) / "state"
        state.mkdir()
        for uuid in ("gone-session", "live-session"):
            (state / f"{uuid}{pc.ESTIMATE_SUFFIX}").write_text("{}\n", encoding="utf-8")
        return state

    def test_a_deleted_sessions_estimate_sidecar_is_named_and_pruned(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = self._sidecars(tmp)
            with mock.patch.object(pc, "ESTIMATE_DIR", state):
                dry = self._run(tmp)
                self.assertTrue((state / "gone-session.estimate").exists())
                applied = self._run(tmp + "/again", argv=("--apply",))
            self.assertFalse((state / "gone-session.estimate").exists())
            self.assertTrue((state / "live-session.estimate").exists())
        self.assertIn(
            "sidecars of those sessions (estimate, changed, load, class): 1 file(s)",
            dry,
        )
        self.assertIn("and 1 session sidecar(s)", applied)

    def test_a_refused_delete_keeps_its_sessions_sidecar(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = self._sidecars(tmp)
            with (
                mock.patch.object(pc, "ESTIMATE_DIR", state),
                mock.patch.object(pc, "safe_delete", return_value=0),
            ):
                applied = self._run(tmp, argv=("--apply",))
            self.assertTrue((state / "gone-session.estimate").exists())
        self.assertIn("and 0 session sidecar(s)", applied)

    def test_a_deleted_sessions_changed_lines_record_goes_with_it(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = self._sidecars(tmp)
            (state / "gone-session.changed").write_text("412\n", encoding="utf-8")
            (state / "live-session.changed").write_text("9\n", encoding="utf-8")
            with mock.patch.object(pc, "ESTIMATE_DIR", state):
                self._run(tmp, argv=("--apply",))
            self.assertFalse((state / "gone-session.changed").exists())
            self.assertTrue((state / "live-session.changed").exists())

    def _run_with_markers(self, tmp, argv=()):
        """The same tree plus a session substrate record per case: one whose
        transcript this run purges, one whose transcript is kept, an aged
        orphan, and a fresh orphan whose transcript is not written yet — and
        the aged orphan's estimate sidecar, which ages out with its record."""
        markers = Path(tmp) / "markers"
        markers.mkdir()
        for name in ("gone-session", "live-session", "aged-orphan", "fresh-orphan"):
            (markers / name).write_text("bedrock\n", encoding="utf-8")
        (markers / f"aged-orphan{pc.ESTIMATE_SUFFIX}").write_text(
            "{}\n", encoding="utf-8"
        )
        for name in (
            "gone-session",
            "live-session",
            "aged-orphan",
            f"aged-orphan{pc.ESTIMATE_SUFFIX}",
        ):
            os.utime(markers / name, (self.AGED, self.AGED))
        real_tree = self._tree

        def tree(tmp_):
            home, cache = real_tree(tmp_)
            gone = (
                home
                / "projects"
                / f"{pc.former_worktree_prefix(Path(self.BASE))}eng-999"
            )
            (gone / "gone-session.jsonl").write_text("{}\n", encoding="utf-8")
            os.utime(gone, (self.AGED, self.AGED))
            return home, cache

        with (
            mock.patch.object(self, "_tree", side_effect=tree),
            mock.patch.object(pc, "substrate_sessions_root", return_value=markers),
        ):
            out = self._run(tmp, argv)
        return out, markers

    def test_a_substrate_record_is_listed_beside_its_purged_transcript(self):
        with tempfile.TemporaryDirectory() as tmp:
            out, markers = self._run_with_markers(tmp)
            self.assertIn("session substrate records (with their transcripts)", out)
            # One line per transcript, not per record.
            self.assertIn("- eng-999: 1 record(s)", out)
            self.assertIn("- aged-orphan", out)
            self.assertIn("no transcript, within age: 1", out)
            # A kept transcript keeps its record; the dry run deletes nothing.
            self.assertNotIn("live-session", out)
            self.assertTrue((markers / "gone-session").exists())

    def test_a_record_stays_when_its_transcript_was_refused(self):
        real = pc.safe_delete

        def refuse_dirs(record, roots):
            if record.category == "substrate-marker":
                return real(record, roots)
            return 0

        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.object(pc, "safe_delete", side_effect=refuse_dirs):
                _out, markers = self._run_with_markers(tmp, argv=("--apply",))
            self.assertEqual(
                sorted(p.name for p in markers.iterdir()),
                ["fresh-orphan", "gone-session", "live-session"],
            )

    def test_apply_deletes_the_records_and_keeps_the_rest(self):
        with tempfile.TemporaryDirectory() as tmp:
            _out, markers = self._run_with_markers(tmp, argv=("--apply",))
            # An orphan's sidecar ages out with its record.
            self.assertEqual(
                sorted(p.name for p in markers.iterdir()),
                ["fresh-orphan", "live-session"],
            )

    def test_an_orphans_sidecars_age_on_the_newest_of_its_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            markers = Path(tmp) / "m"
            markers.mkdir()
            for name in ("resumed", "resumed.load", "resumed.class", "old.load"):
                (markers / name).write_text("x\n", encoding="utf-8")
            (markers / "resumed.notes.txt").write_text("x\n", encoding="utf-8")
            for name in ("resumed", "resumed.class", "old.load", "resumed.notes.txt"):
                os.utime(markers / name, (self.AGED, self.AGED))
            # `resumed.load` was appended at a reopen, after the cutoff.
            records = pc.scan_marker_root(
                markers,
                current_uuid=None,
                cutoff_ts=self.AGED + 1,
                purged={},
                kept_uuids=set(),
            )
        deleted = sorted(r.path.name for r in records if r.delete)
        self.assertEqual(deleted, ["old.load"])
        self.assertIn(("resumed", False), [(r.path.name, r.delete) for r in records])

    def test_a_kept_sessions_load_and_class_go_once_quiet(self):
        now = 100 * 86_400.0
        old = now - (pc.sp.SESSION_RECORD_DAYS + 1) * 86_400
        with tempfile.TemporaryDirectory() as tmp:
            markers = Path(tmp) / "m"
            markers.mkdir()
            names = (
                "quiet.load",
                "quiet.class",
                "quiet.estimate",
                "running.load",
                "running.class",
                "fresh.load",
            )
            for name in names:
                (markers / name).write_text("x\n", encoding="utf-8")
                os.utime(markers / name, (old, old))
            os.utime(markers / "fresh.load", (now, now))
            records = pc.scan_marker_root(
                markers,
                current_uuid=None,
                cutoff_ts=old - 1,
                purged={},
                kept_uuids={"quiet", "running", "fresh"},
                now=now,
                # A running session's transcript is written daily.
                transcript_mtimes={"running": now, "quiet": old},
            )
        self.assertEqual(
            sorted((r.path.name, r.category) for r in records if r.delete),
            [("quiet.class", "session-record"), ("quiet.load", "session-record")],
        )

    def test_a_kept_session_with_no_transcript_mtime_keeps_its_files(self):
        now = 100 * 86_400.0
        old = now - (pc.sp.SESSION_RECORD_DAYS + 1) * 86_400
        with tempfile.TemporaryDirectory() as tmp:
            markers = Path(tmp) / "m"
            markers.mkdir()
            (markers / "unknown.load").write_text("x\n", encoding="utf-8")
            os.utime(markers / "unknown.load", (old, old))
            records = pc.scan_marker_root(
                markers,
                current_uuid=None,
                cutoff_ts=old - 1,
                purged={},
                kept_uuids={"unknown"},
                now=now,
                transcript_mtimes={},
            )
        self.assertEqual(records, [])

    def test_kept_transcript_mtimes_reads_only_kept_slugs(self):
        with tempfile.TemporaryDirectory() as tmp:
            kept = Path(tmp) / "kept"
            gone = Path(tmp) / "gone"
            kept.mkdir()
            gone.mkdir()
            (kept / "a.jsonl").write_text("x\n", encoding="utf-8")
            (kept / "notes.txt").write_text("x\n", encoding="utf-8")
            (gone / "b.jsonl").write_text("x\n", encoding="utf-8")
            os.utime(kept / "a.jsonl", (self.AGED, self.AGED))
            records = [
                pc.Record(kept, "kept", False, "kept", 0),
                pc.Record(gone, "completed", True, "gone", 0),
            ]
            mtimes = pc.kept_transcript_mtimes(records)
        self.assertEqual(mtimes, {"a": self.AGED})

    def test_a_kept_sessions_files_stay_without_a_clock(self):
        with tempfile.TemporaryDirectory() as tmp:
            markers = Path(tmp) / "m"
            markers.mkdir()
            (markers / "kept.load").write_text("x\n", encoding="utf-8")
            os.utime(markers / "kept.load", (self.AGED, self.AGED))
            records = pc.scan_marker_root(
                markers,
                current_uuid=None,
                cutoff_ts=self.AGED + 1,
                purged={},
                kept_uuids={"kept"},
            )
        self.assertEqual(records, [])

    def test_a_purged_sessions_load_and_class_go_with_its_transcript(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = self._sidecars(tmp)
            for name in (
                "gone-session.load",
                "gone-session.class",
                "live-session.load",
            ):
                (state / name).write_text("x\n", encoding="utf-8")
            with mock.patch.object(pc, "ESTIMATE_DIR", state):
                self._run(tmp, argv=("--apply",))
            self.assertEqual(
                sorted(p.name for p in state.iterdir()),
                ["live-session.estimate", "live-session.load"],
            )


class BaseWorktreeTests(unittest.TestCase):
    def test_the_first_entry_is_the_main_worktree(self):
        worktrees = [
            ("/repos/dropset", "main"),
            ("/repos/dropset/.claude/worktrees/eng-663", "eng-663"),
        ]
        self.assertEqual(base_worktree(worktrees), Path("/repos/dropset"))

    def test_an_empty_list_raises_rather_than_guessing(self):
        with self.assertRaises(PruneError):
            base_worktree([])


class WorktreeTagTests(unittest.TestCase):
    def setUp(self):
        self.prefix = former_worktree_prefix(Path("/repos/dropset"))

    def test_the_prefix_reaches_inside_the_repo_so_a_sibling_cannot_match(self):
        # The reason this prefix comparison is safe where a bare base-repo
        # prefix is not: `dropset-beta` shares the base slug but cannot share a
        # directory that lives inside dropset.
        self.assertNotIn(
            slugify(Path("/repos/dropset-beta")),
            self.prefix,
        )
        self.assertFalse(
            slugify(Path("/repos/dropset-beta/.claude/worktrees/eng-1")).startswith(
                self.prefix
            )
        )

    def test_extracts_the_issue_tag(self):
        slug = slugify(Path("/repos/dropset/.claude/worktrees/eng-1192"))
        self.assertEqual(worktree_tag(slug, self.prefix), "eng-1192")

    def test_returns_none_for_a_foreign_slug(self):
        self.assertIsNone(worktree_tag(slugify(Path("/repos/other")), self.prefix))

    def test_returns_none_without_a_prefix(self):
        self.assertIsNone(worktree_tag("anything", None))


class ReadActiveSlugsTests(unittest.TestCase):
    def _write(self, tmp, records):
        path = Path(tmp) / "history.jsonl"
        path.write_text(
            "".join(json.dumps(r) + "\n" for r in records), encoding="utf-8"
        )
        return path

    def test_recent_projects_become_slugs_and_old_ones_do_not(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = self._write(
                tmp,
                [
                    {"project": "/repos/dropset", "timestamp": FRESH * 1000},
                    {"project": "/repos/stale", "timestamp": OLD * 1000},
                ],
            )
            slugs = read_active_slugs(CUTOFF, path)
            self.assertIn(slugify(Path("/repos/dropset")), slugs)
            self.assertNotIn(slugify(Path("/repos/stale")), slugs)

    def test_a_missing_file_is_not_an_error(self):
        # Best-effort by construction: a guard that can abort the run would
        # itself become a reason to skip the guard.
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(read_active_slugs(CUTOFF, Path(tmp) / "nope.jsonl"), set())

    def test_malformed_lines_are_skipped_without_losing_good_ones(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "history.jsonl"
            path.write_text(
                "not json\n"
                "[]\n"
                '{"project": 42, "timestamp": 1}\n'
                '{"timestamp": 1}\n'
                '{"project": "/repos/dropset"}\n'
                '{"project": "/repos/dropset", "timestamp": true}\n'
                + json.dumps({"project": "/repos/good", "timestamp": FRESH * 1000})
                + "\n",
                encoding="utf-8",
            )
            self.assertEqual(
                read_active_slugs(CUTOFF, path),
                {slugify(Path("/repos/good"))},
            )


class InvocationGuardTests(unittest.TestCase):
    """The two guards that close the hole an omitted --dropset-repo opened."""

    def test_an_explicit_repo_is_honored(self):
        # It is still resolved through git (so a worktree normalizes to its own
        # root) and still sanity-checked, but the caller's choice is what is
        # looked up — the default is never substituted for it.
        root = str(pc.repo_root_from_tool())
        self.assertEqual(
            Path(resolve_dropset_repo(root)).resolve(), Path(root).resolve()
        )

    def test_the_default_ignores_the_working_directory_entirely(self):
        # The security-lens finding: defaulting from the cwd meant running from
        # inside ANY other git checkout resolved the wrong repo, silently, and
        # classified every dropset slug as "non-dropset, older than threshold" —
        # the exact label that made the original loss approvable. Deriving the
        # default from the tool's own committed location cannot be wrong about
        # which repo is meant, so the cwd must not affect it.
        expected = str(pc.repo_root_from_tool())
        with tempfile.TemporaryDirectory() as tmp:
            cwd = os.getcwd()
            os.chdir(tmp)
            try:
                from_tempdir = resolve_dropset_repo(None)
            finally:
                os.chdir(cwd)
        from_repo = resolve_dropset_repo(None)
        self.assertEqual(from_tempdir, from_repo)
        self.assertEqual(Path(from_tempdir).resolve(), Path(expected).resolve())

    def test_a_repo_without_a_claude_directory_is_refused(self):
        # The sanity gate behind an explicit --dropset-repo typo: honor the
        # caller's intent, but refuse a path that cannot be the repo this tool
        # protects rather than computing protections that would match nothing.
        with tempfile.TemporaryDirectory() as tmp:
            subprocess.run(["git", "-C", tmp, "init", "-q"], check=True)
            with self.assertRaises(PruneError) as caught:
                resolve_dropset_repo(tmp)
        self.assertIn(".claude", str(caught.exception))

    def test_an_explicit_path_naming_a_different_repo_is_refused(self):
        # The mandated path is the less-guarded one: the skill tells operators
        # to always pass --dropset-repo, so it is where a typo lands, and a
        # .claude check alone accepts any other Claude-using checkout. Compare
        # by --git-common-dir, which every worktree of a repo shares.
        with tempfile.TemporaryDirectory() as tmp:
            other = Path(tmp) / "other"
            (other / ".claude").mkdir(parents=True)
            subprocess.run(["git", "-C", str(other), "init", "-q"], check=True)
            with self.assertRaises(PruneError) as caught:
                resolve_dropset_repo(str(other))
        message = str(caught.exception)
        self.assertIn("different repository", message)
        # The remedy has to be actionable, since a second clone hits this too.
        self.assertIn("run its own copy", message)

    def test_a_worktree_of_this_repo_is_accepted_explicitly(self):
        # The gate must not reject the legitimate case it most resembles: this
        # session runs from a linked worktree, whose common dir is the base
        # repo's, so passing either must work.
        root = str(pc.repo_root_from_tool())
        self.assertTrue(resolve_dropset_repo(root))

    def test_an_explicit_non_repo_path_aborts(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(PruneError) as caught:
                resolve_dropset_repo(tmp)
        message = str(caught.exception)
        self.assertIn("not inside a git worktree", message)
        # The remedy must match the path taken: telling a caller who passed
        # --dropset-repo to pass --dropset-repo reads as a bug in the tool.
        self.assertIn("Check the path you passed", message)
        self.assertNotIn("Pass --dropset-repo", message)

    def test_a_path_that_is_not_a_repo_aborts(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(PruneError):
                read_worktrees(tmp)

    def test_an_empty_worktree_listing_aborts_instead_of_protecting_nothing(self):
        # `git worktree list` always reports at least the main worktree, so an
        # empty result means the lookup did not do what the caller thinks — the
        # exact state that deleted a live session. Reaching that branch needs a
        # stubbed git, because real git cannot produce it; the guard is
        # defense-in-depth behind resolve_dropset_repo, and worth asserting for
        # exactly that reason (nothing else would catch it regressing).
        completed = subprocess.CompletedProcess(args=[], returncode=0, stdout="")
        with mock.patch("prune_conversations.subprocess.run", return_value=completed):
            with self.assertRaises(PruneError) as caught:
                read_worktrees("/repos/dropset")
        self.assertIn("refusing to run", str(caught.exception))


class SummaryTests(unittest.TestCase):
    def test_the_summary_carries_totals_kept_reasons_and_tags_only(self):
        groups = {
            "dropset-old": [
                Record(Path("/p/a"), "dropset-old", True, "aged", 2_000_000, "eng-9"),
                Record(Path("/p/b"), "dropset-old", True, "aged", 1_000_000, "eng-3"),
                Record(Path("/p/k"), "dropset-old", False, "open PR", 0, "eng-5"),
            ]
        }
        out = render_summary(groups)
        self.assertIn("TOTAL to free: 3.0 MB", out)
        self.assertIn("open PR: 1", out)
        self.assertIn("tags: eng-3, eng-9", out)
        self.assertNotIn("    - ", out)

    def test_an_untagged_deletion_keeps_its_directory_name(self):
        groups = {
            "non-dropset": [
                Record(Path("/p/stranded"), "non-dropset", True, "aged", 1_000_000)
            ]
        }
        self.assertIn("    - stranded", render_summary(groups))


class ManifestNamingTests(unittest.TestCase):
    def test_every_tagged_deletion_is_named_in_the_manifest(self):
        groups = {
            "dropset-old": [
                Record(
                    Path("/p/a"), "dropset-old", True, "aged", 2_000_000, "eng-1192"
                ),
                Record(Path("/p/b"), "dropset-old", True, "aged", 1_000_000, "eng-800"),
            ]
        }
        out = render_manifest(groups, 0)
        self.assertIn("eng-1192", out)
        self.assertIn("eng-800", out)

    def test_an_untagged_deletion_is_named_by_its_directory(self):
        groups = {
            "non-dropset": [
                Record(Path("/p/x"), "non-dropset", True, "aged", 1_000_000)
            ]
        }
        out = render_manifest(groups, 0)
        self.assertIn("non-dropset transcripts: 1 dir(s)", out)
        self.assertIn("    - x ", out)

    def test_tagged_entries_sort_ahead_of_untagged_ones(self):
        # So the cap can never hide a dropset session behind foreign slugs.
        groups = {
            "non-dropset": [
                Record(Path("/p/aaa"), "non-dropset", True, "aged", 1, None),
                Record(Path("/p/zzz"), "non-dropset", True, "aged", 1, "eng-1192"),
            ]
        }
        out = render_manifest(groups, 0)
        self.assertLess(out.index("- eng-1192"), out.index("- aaa"))

    def test_tagged_entries_are_never_capped(self):
        # Sorting tagged first is NOT sufficient on its own: a repo accumulates
        # per-issue worktrees, so a group can hold more tagged entries than the
        # cap, and truncating those drops real session names — in arbitrary
        # lexical order — from a hard-delete approval prompt. That is the exact
        # hole naming entries was added to close.
        count = pc.MANIFEST_NAME_CAP + 5
        groups = {
            "dropset-old": [
                Record(Path(f"/p/w{i:03d}"), "dropset-old", True, "aged", 1, f"eng-{i}")
                for i in range(count)
            ]
        }
        out = render_manifest(groups, 0)
        for i in range(count):
            self.assertIn(f"- eng-{i} ", out)
        self.assertNotIn("more", out.split("TOTAL")[0])

    def test_a_long_group_is_capped_with_a_remainder_line(self):
        count = pc.MANIFEST_NAME_CAP + 3
        groups = {
            "non-dropset": [
                Record(Path(f"/p/slug{i:03d}"), "non-dropset", True, "aged", 1)
                for i in range(count)
            ]
        }
        out = render_manifest(groups, 0)
        self.assertIn("… and 3 more", out)
        self.assertIn("- slug000", out)
        self.assertNotIn(f"- slug{count - 1:03d}", out)


class SubstrateStoresRunTests(unittest.TestCase):
    """``run()`` over a fixture base checkout holding every substrate store:
    each rule's delete and keep side, through the manifest and ``--apply``."""

    NOW_S = 1_797_000_000.0  # 2026-12-10
    AGED_S = NOW_S - 20 * DAY
    RECENT_S = NOW_S - 2 * DAY

    def _day(self, back):
        import datetime

        day = datetime.datetime.fromtimestamp(self.NOW_S).date()
        return (day - datetime.timedelta(days=back)).strftime("%Y%m%d")

    def _fixture(self, tmp):
        root = Path(tmp)
        base = root / "base"
        state = base / ".claude" / "session-substrate"
        trees = base / ".claude" / "worktrees"
        projects = root / "claude" / "projects"
        for d in (state, trees, projects, root / "cache"):
            d.mkdir(parents=True)
        names = {
            # Resolved and quiet: every twin goes, the legacy name too.
            "100": self.AGED_S,
            "100.class": self.AGED_S,
            "100.tier": self.AGED_S,
            "100.token": self.AGED_S,
            "100.claude": self.AGED_S,
            "eng-100": self.AGED_S,
            # Resolved, quiet markers, but a transcript two days old.
            "101": self.AGED_S,
            "101.token": self.AGED_S,
            # Open, resolved-but-live, resolved-but-fresh.
            "102": self.AGED_S,
            "103": self.AGED_S,
            "103.tier": self.AGED_S,
            "104": self.RECENT_S,
            f"schedule-cycle-{self._day(20)}": self.NOW_S,
            f"dev-prelaunch-{self._day(15)}": self.NOW_S,
            f"curate-cycle-{self._day(1)}": self.AGED_S,
            "schedule-cycle-snooze": self.AGED_S,
            "200.kickoff.md": self.AGED_S,
            "201.kickoff.md": self.RECENT_S,
            "ratify-ask-ENG-100.json": self.AGED_S,
        }
        for name, ts in names.items():
            (state / name).write_text("x\n", encoding="utf-8")
            os.utime(state / name, (ts, ts))
        (state / "fleet-load.log").write_text(
            "2026-10-01T00:00:00Z builders=1\n2026-12-09T00:00:00Z builders=2\n",
            encoding="utf-8",
        )
        slug = projects / slugify(trees / "101")
        slug.mkdir()
        (slug / "s.jsonl").write_text("{}\n", encoding="utf-8")
        os.utime(slug / "s.jsonl", (self.RECENT_S, self.RECENT_S))
        (trees / "103").mkdir()
        (trees / "103" / ".git").write_text("gitdir\n", encoding="utf-8")
        (trees / "full").mkdir()
        (trees / "full" / "f").write_text("x\n", encoding="utf-8")
        for name, ts in (
            ("empty-old", self.AGED_S),
            ("empty-new", self.RECENT_S),
            ("full", self.AGED_S),
        ):
            (trees / name).mkdir(exist_ok=True)
            os.utime(trees / name, (ts, ts))
        return root, base, state, trees

    def _run(self, tmp, *argv):
        root, base, state, trees = self._fixture(tmp)
        buf = io.StringIO()
        worktrees = [(str(base), "main"), (str(trees / "103"), "eng-103")]
        with (
            mock.patch.object(pc, "claude_home", return_value=root / "claude"),
            mock.patch.object(pc, "cli_cache_root", return_value=root / "cache"),
            mock.patch.object(pc, "resolve_dropset_repo", return_value=str(base)),
            mock.patch.object(pc, "read_worktrees", return_value=worktrees),
            redirect_stdout(buf),
        ):
            code = pc.run(
                [
                    "prune_conversations.py",
                    "--now",
                    str(self.NOW_S),
                    "--resolved-issues=100,101",
                    "--resolved-issues",
                    "103,104,x",
                    *argv,
                ]
            )
        self.assertEqual(code, 0)
        return buf.getvalue(), state, trees

    def test_the_dry_run_lists_each_bucket_and_deletes_nothing(self):
        with tempfile.TemporaryDirectory() as tmp:
            out, state, _trees = self._run(tmp)
            self.assertTrue((state / "100").exists())
        self.assertIn("launch markers (issue resolved, 14 quiet days): 6 file(s)", out)
        self.assertIn("    - 100: 6 file(s)", out)
        self.assertIn("daily counters (older than 14 days): 2 file(s)", out)
        self.assertIn("leftover kick-off files (older than 7 days): 1 file(s)", out)
        self.assertIn("    - 200.kickoff.md", out)
        self.assertIn("empty worktree directories (older than 7 days): 1 dir(s)", out)
        self.assertIn("    - empty-old", out)
        self.assertIn(
            "append-only log rows past their cap (trimmed in place): 1 log(s)", out
        )
        self.assertIn("    - fleet-load.log: 1 row(s)", out)
        self.assertIn("a session within 14 days: 3", out)  # 101's two, 104
        self.assertIn("issue open or status unread: 1", out)
        self.assertIn("worktree still exists: 2", out)

    def test_apply_removes_exactly_the_listed_entries(self):
        with tempfile.TemporaryDirectory() as tmp:
            out, state, trees = self._run(tmp, "--apply")
            left = sorted(p.name for p in state.iterdir())
            self.assertEqual(
                left,
                sorted(
                    [
                        "101",
                        "101.token",
                        "102",
                        "103",
                        "103.tier",
                        "104",
                        f"curate-cycle-{self._day(1)}",
                        "schedule-cycle-snooze",
                        "201.kickoff.md",
                        "ratify-ask-ENG-100.json",
                        "fleet-load.log",
                    ]
                ),
            )
            self.assertEqual(
                (state / "fleet-load.log").read_text(encoding="utf-8"),
                "2026-12-09T00:00:00Z builders=2\n",
            )
            self.assertEqual(
                sorted(p.name for p in trees.iterdir()), ["103", "empty-new", "full"]
            )
        self.assertIn("trimmed 1 log(s)", out)

    def test_with_no_resolved_issue_every_marker_stays(self):
        with tempfile.TemporaryDirectory() as tmp:
            root, base, state, trees = self._fixture(tmp)
            records = pc.scan_substrate_stores(
                base,
                projects=root / "claude" / "projects",
                resolved=set(),
                live_paths={str(base)},
                now=self.NOW_S,
            )
        markers = [r for r in records if r.category == "launch-marker"]
        self.assertTrue(markers)
        self.assertFalse(any(r.delete for r in markers))


class BaseTranscriptTests(unittest.TestCase):
    """The base checkout's project directory, classified per session."""

    NOW = 100 * DAY
    CLOSE = NOW - 8 * DAY  # the latest digest window's close

    def _make(self, tmp, uuid, age_days, *, sub=False, record_age_days=None):
        slug = Path(tmp) / "slug"
        sessions = Path(tmp) / "sessions"
        slug.mkdir(exist_ok=True)
        sessions.mkdir(exist_ok=True)
        path = slug / f"{uuid}.jsonl"
        path.write_text("{}\n", encoding="utf-8")
        os.utime(path, (self.NOW - age_days * DAY,) * 2)
        if sub:
            (slug / uuid).mkdir()
            (slug / uuid / "agent.jsonl").write_text("{}\n", encoding="utf-8")
        if record_age_days is not None:
            record = sessions / f"{uuid}.load"
            record.write_text("x", encoding="utf-8")
            os.utime(record, (self.NOW - record_age_days * DAY,) * 2)
        return slug, sessions

    def _scan(self, slug, sessions, close=CLOSE, current=None):
        return pc.scan_base_transcripts(
            slug,
            sessions=sessions,
            current_uuid=current,
            now=self.NOW,
            close_ts=close,
        )

    def test_an_aged_digested_session_goes_with_its_subagent_dir(self):
        with tempfile.TemporaryDirectory() as tmp:
            slug, sessions = self._make(tmp, "old", 9, sub=True)
            recs = self._scan(slug, sessions)
        self.assertEqual(
            [(r.category, r.delete) for r in recs],
            [("base-transcript", True), ("base-transcript-dir", True)],
        )

    def test_an_undigested_transcript_of_any_age_is_kept(self):
        with tempfile.TemporaryDirectory() as tmp:
            # Older than the window, but written after the digest's close.
            slug, sessions = self._make(tmp, "late", 30)
            recs = self._scan(slug, sessions, close=self.NOW - 40 * DAY)
            self.assertEqual([r.reason for r in recs], ["not yet digested"])

    def test_an_unknown_digest_state_keeps_everything(self):
        with tempfile.TemporaryDirectory() as tmp:
            slug, sessions = self._make(tmp, "old", 30)
            recs = self._scan(slug, sessions, close=None)
        self.assertEqual([r.delete for r in recs], [False])

    def test_a_session_within_seven_days_is_kept(self):
        with tempfile.TemporaryDirectory() as tmp:
            slug, sessions = self._make(tmp, "new", 5)
            recs = self._scan(slug, sessions, close=self.NOW)
        self.assertEqual([r.delete for r in recs], [False])

    def test_the_current_session_is_kept(self):
        with tempfile.TemporaryDirectory() as tmp:
            slug, sessions = self._make(tmp, "me", 30)
            recs = self._scan(slug, sessions, current="me")
        self.assertEqual([r.reason for r in recs], ["current session"])

    def test_a_session_with_a_recent_record_is_live_and_kept(self):
        with tempfile.TemporaryDirectory() as tmp:
            slug, sessions = self._make(tmp, "old", 30, record_age_days=1)
            recs = self._scan(slug, sessions)
        self.assertEqual([r.delete for r in recs], [False])

    def test_an_unreadable_project_keeps_the_directory(self):
        with tempfile.TemporaryDirectory() as tmp:
            slug, sessions = self._make(tmp, "old", 30)
            with mock.patch.object(Path, "iterdir", side_effect=PermissionError):
                recs = self._scan(slug, sessions)
        self.assertEqual([r.delete for r in recs], [False])

    def test_a_dropset_slug_with_an_undigested_transcript_is_held(self):
        with tempfile.TemporaryDirectory() as tmp:
            slug, _ = self._make(tmp, "s", 1)
            record = pc.Record(slug, "completed", True, "gone", 5)
            pc.hold_undigested([record], self.NOW - 40 * DAY)
        self.assertEqual((record.delete, record.reason), (False, "not yet digested"))

    def test_a_digested_dropset_slug_stays_deletable(self):
        with tempfile.TemporaryDirectory() as tmp:
            slug, _ = self._make(tmp, "s", 10)
            record = pc.Record(slug, "dropset-old", True, "gone", 5)
            pc.hold_undigested([record], self.CLOSE)
        self.assertTrue(record.delete)

    def test_a_foreign_slug_is_never_held(self):
        with tempfile.TemporaryDirectory() as tmp:
            slug, _ = self._make(tmp, "s", 1)
            record = pc.Record(slug, "non-dropset", True, "old", 5)
            pc.hold_undigested([record], None)
        self.assertTrue(record.delete)

    def test_the_digest_close_read_falls_back_to_unknown(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            self.assertIsNone(pc.digest_close_ts(base))  # no digest dir
            digests = base / pc.session_digest.DIGEST_DIR
            digests.mkdir(parents=True)
            self.assertIsNone(pc.digest_close_ts(base))  # no history
            with mock.patch.object(
                pc.session_digest, "last_close", side_effect=OSError
            ):
                self.assertIsNone(pc.digest_close_ts(base))

    def test_a_dropset_slug_is_held_when_unreadable_or_the_digest_unknown(self):
        with tempfile.TemporaryDirectory() as tmp:
            slug, _ = self._make(tmp, "s", 30)
            held = pc.Record(slug, "completed", True, "gone", 5)
            pc.hold_undigested([held], None)
            self.assertFalse(held.delete)
            missing = pc.Record(Path(tmp) / "absent", "dropset-old", True, "gone", 5)
            pc.hold_undigested([missing], self.CLOSE)
            self.assertFalse(missing.delete)

    def test_a_transcript_that_cannot_be_stat_ed_is_kept(self):
        with tempfile.TemporaryDirectory() as tmp:
            slug, sessions = self._make(tmp, "old", 30)
            real = Path.stat

            def flaky(self_, *a, **k):
                if self_.suffix == ".jsonl":
                    raise PermissionError
                return real(self_, *a, **k)

            with mock.patch.object(Path, "stat", flaky):
                recs = self._scan(slug, sessions)
        self.assertEqual([r.reason for r in recs], ["base transcript unreadable"])

    def test_run_lists_and_applies_the_base_bucket(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = str(Path(tmp) / "repo")
            home = Path(tmp) / "claude"
            slug = home / "projects" / slugify(Path(base))
            slug.mkdir(parents=True)
            cache = Path(tmp) / "cache"
            cache.mkdir()
            sessions = Path(base) / pc.ESTIMATE_DIR
            sessions.mkdir(parents=True)
            history = home / "file-history"
            history.mkdir()
            for name, age in (("old", 9), ("fresh", 1)):
                (slug / f"{name}.jsonl").write_text("{}\n", encoding="utf-8")
                (slug / name).mkdir()
                (history / name).mkdir()
                (sessions / name).write_text("r", encoding="utf-8")
                for p in (slug / f"{name}.jsonl", history / name, sessions / name):
                    os.utime(p, (self.NOW - age * DAY,) * 2)
            transcript = slug / "old.jsonl"
            argv = ["p.py", "--now", str(self.NOW), "--dropset-repo", base]
            outputs = []
            for extra in ([], ["--apply"]):
                buf = io.StringIO()
                with (
                    mock.patch.object(pc, "claude_home", return_value=home),
                    mock.patch.object(pc, "cli_cache_root", return_value=cache),
                    mock.patch.object(pc, "resolve_dropset_repo", return_value=base),
                    mock.patch.object(
                        pc, "read_worktrees", return_value=[(base, "main")]
                    ),
                    mock.patch.object(pc, "digest_close_ts", return_value=self.CLOSE),
                    redirect_stdout(buf),
                ):
                    self.assertEqual(pc.run(argv + extra), 0)
                outputs.append(buf.getvalue())
                if not extra:  # the dry run deletes nothing
                    self.assertTrue(transcript.exists())
                    self.assertTrue((history / "old").exists())
            old_gone = [
                p
                for p in (transcript, slug / "old", history / "old", sessions / "old")
                if p.exists()
            ]
            fresh_kept = all(
                p.exists()
                for p in (
                    slug / "fresh.jsonl",
                    slug / "fresh",
                    history / "fresh",
                    sessions / "fresh",
                )
            )
        self.assertIn("base checkout transcripts", outputs[0])
        self.assertEqual(old_gone, [])
        self.assertTrue(fresh_kept)

    def _apply_old_base_session(self, tmp, *, twin_in_live_slug=False, refuse=False):
        """One aged, digested base session `old`, applied; returns its paths."""
        base = str(Path(tmp) / "repo")
        live = f"{base}/.claude/worktrees/eng-1"
        home = Path(tmp) / "claude"
        slug = home / "projects" / slugify(Path(base))
        slug.mkdir(parents=True)
        cache = Path(tmp) / "cache"
        cache.mkdir()
        sessions = Path(base) / pc.ESTIMATE_DIR
        sessions.mkdir(parents=True)
        history = home / "file-history"
        (history / "old").mkdir(parents=True)
        (slug / "old.jsonl").write_text("{}\n", encoding="utf-8")
        (slug / "old").mkdir()
        (sessions / "old").write_text("r", encoding="utf-8")
        if twin_in_live_slug:
            twin = home / "projects" / slugify(Path(live))
            twin.mkdir()
            (twin / "old.jsonl").write_text("{}\n", encoding="utf-8")
        for p in (slug / "old.jsonl", history / "old", sessions / "old"):
            os.utime(p, (self.NOW - 9 * DAY,) * 2)
        real_delete = pc.safe_delete

        def delete(record, roots):
            if refuse and record.category == "base-transcript":
                return 0
            return real_delete(record, roots)

        with (
            mock.patch.object(pc, "claude_home", return_value=home),
            mock.patch.object(pc, "cli_cache_root", return_value=cache),
            mock.patch.object(pc, "resolve_dropset_repo", return_value=base),
            mock.patch.object(
                pc, "read_worktrees", return_value=[(base, "main"), (live, "eng-1")]
            ),
            mock.patch.object(pc, "digest_close_ts", return_value=self.CLOSE),
            mock.patch.object(pc, "safe_delete", delete),
            redirect_stdout(io.StringIO()),
        ):
            pc.run(["p.py", "--now", str(self.NOW), "--dropset-repo", base, "--apply"])
        return slug, history, sessions

    def test_a_session_id_held_by_a_kept_slug_keeps_its_history_and_record(self):
        with tempfile.TemporaryDirectory() as tmp:
            slug, history, sessions = self._apply_old_base_session(
                tmp, twin_in_live_slug=True
            )
            self.assertFalse((slug / "old.jsonl").exists())
            self.assertTrue((history / "old").exists())
            self.assertTrue((sessions / "old").exists())

    def test_a_refused_transcript_delete_keeps_its_subagent_dir(self):
        with tempfile.TemporaryDirectory() as tmp:
            slug, _history, _sessions = self._apply_old_base_session(tmp, refuse=True)
            self.assertTrue((slug / "old.jsonl").exists())
            self.assertTrue((slug / "old").exists())


if __name__ == "__main__":
    unittest.main()
