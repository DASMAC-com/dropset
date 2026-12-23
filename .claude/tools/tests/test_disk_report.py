# cspell:word keepcoder
"""Tests for disk_report.py — the by-hand digest and the pass's disk items."""

from __future__ import annotations

import json
import os
import tempfile
import threading
import time
import unittest
from pathlib import Path

import disk_report
import line_width
from disk_report import GB, MB, Row

RESOLVED = ("completed", "canceled")  # startup.RESOLVED_TYPES, held fixed here

# Embedded fixtures: the probes' own output, as captured on the operator's
# machine (2026-12-02), trimmed.
DOCKER_DF = "\n".join(
    [
        '{"Active":"3","Reclaimable":"2.9GB (12%)","Size":"23.7GB","TotalCount":"9",'
        '"Type":"Images"}',
        '{"Active":"2","Reclaimable":"0B (0%)","Size":"1.2MB","TotalCount":"2",'
        '"Type":"Containers"}',
        '{"Active":"1","Reclaimable":"1.3GB (65%)","Size":"2GB","TotalCount":"4",'
        '"Type":"Local Volumes"}',
        '{"Active":"0","Reclaimable":"19.8GB","Size":"22.3GB","TotalCount":"310",'
        '"Type":"Build Cache"}',
    ]
)
BREW = (
    "Would remove: /Users/x/Library/Caches/Homebrew/foo--1.0.tar.gz (12.3MB)\n"
    "==> This operation would free approximately 1.2GB of disk space.\n"
)
SNAPSHOTS = (
    "Snapshots for disk /:\n"
    "com.apple.TimeMachine.2026-12-02-091510.local\n"
    "com.apple.TimeMachine.2026-12-02-101512.local\n"
)
CACHES = Path("/h/Library/Caches")
DU_CACHES = "\n".join(
    [
        f"{21 * 1024 * 1024}\t{CACHES}/ru.keepcoder.Telegram",
        f"{6 * 1024 * 1024}\t{CACHES}/com.spotify.client",
        f"{2 * 1024 * 1024}\t{CACHES}/BraveSoftware",
        f"{1024 * 1024}\t{CACHES}/Homebrew",
        f"{700 * 1024}\t{CACHES}/go-build",
        f"{30 * 1024 * 1024}\t{CACHES}",
    ]
)


class ParseTest(unittest.TestCase):
    def test_sizes(self):
        self.assertEqual(disk_report.parse_size("18.2GB"), int(18.2 * 1000**3))
        self.assertEqual(disk_report.parse_size("1.3kB"), 1300)
        self.assertEqual(disk_report.parse_size("0B (0%)"), 0)
        self.assertEqual(disk_report.parse_size("garbage"), 0)

    def test_du_lines_skip_junk(self):
        got = disk_report.du_lines("12\t/a\ndu: /b: Permission denied\n4\t/c\n")
        self.assertEqual(got, {"/a": 12 * 1024, "/c": 4 * 1024})

    def test_du_keeps_a_total_despite_a_denied_subfolder(self):
        def run(cmd, timeout):
            return 1, f"8\t{cmd[-1]}\n"

        self.assertEqual(disk_report.du(run, Path("/x"), 1), 8 * 1024)
        self.assertIsNone(disk_report.du(lambda c, t: (-1, ""), Path("/x"), 1))

    def test_docker_rows_never_offer_volumes(self):
        rows = disk_report.docker_rows(DOCKER_DF)
        self.assertEqual(
            [r.bucket for r in rows], ["Docker images", "Docker build cache"]
        )
        self.assertEqual(rows[1].claimable, int(19.8 * 1000**3))
        self.assertTrue(all("--volumes" not in r.command for r in rows))

    def test_brew_dry_run(self):
        row = disk_report.brew_row(0, BREW)
        self.assertEqual(row.size, int(1.2 * 1000**3))
        self.assertIsNone(disk_report.brew_row(1, BREW))

    def test_snapshot_count(self):
        self.assertEqual(disk_report.snapshot_count(SNAPSHOTS), 2)


class CacheRowsTest(unittest.TestCase):
    def test_patterns(self):
        sparkle = CACHES / "ru.keepcoder.Telegram" / disk_report.SPARKLE
        data = CACHES / "com.spotify.client" / "Data"
        rows = disk_report.cache_rows(
            disk_report.du_lines(DU_CACHES),
            CACHES,
            {str(sparkle): 20 * GB, str(data): 4 * GB},
        )
        by = {r.bucket: r for r in rows}
        tg = by["ru.keepcoder.Telegram updater downloads (Sparkle)"]
        self.assertEqual(tg.claimable, 20 * GB)
        # The command alone; the quit-first caveat is the row's note.
        self.assertTrue(tg.command.startswith("rm -rf "))
        self.assertEqual(tg.note, disk_report.QUIT)
        spotify = next(r for b, r in by.items() if b.startswith("Spotify"))
        self.assertEqual(spotify.claimable, 4 * GB)
        self.assertTrue(spotify.command.endswith("com.spotify.client/Data"))
        self.assertEqual(by["go-build cache"].command, "go clean -cache")
        # Homebrew is the brew row's; the Caches total itself is no bucket.
        self.assertFalse(any("Homebrew" in b for b in by))
        self.assertNotIn("App cache Caches", by)


class SelectRenderTest(unittest.TestCase):
    def rows(self):
        return [
            Row(f"b{i}", (i + 1) * GB, (i + 1) * GB, "all", f"clear {i}")
            for i in range(7)
        ] + [
            Row("tiny", 100 * MB, 100 * MB, "all", "x"),
            Row("slow", None, 0, "all", "y"),
            Row("vm", 12 * GB, 0, "unverified", ""),
        ]

    def test_top_five_floor_and_unavailable(self):
        # By default only 5 GB and up, never an unavailable row.
        shown = disk_report.select(self.rows(), show_all=False)
        self.assertEqual([r.bucket for r in shown], ["b6", "b5", "b4", "vm"])
        every = [r.bucket for r in disk_report.select(self.rows(), show_all=True)]
        self.assertNotIn("tiny", every)
        self.assertIn("vm", every)
        self.assertEqual(every[-1], "slow")
        # b3..b0 and slow; tiny is under even `--all`'s floor.
        self.assertEqual(disk_report.omitted(self.rows(), shown), 5)
        out = disk_report.render(["Disk: head"], self.rows(), [], [], {}, False)
        self.assertIn("(5 bucket(s) omitted: under 5 GB,", out)
        self.assertNotIn("slow", out)
        self.assertNotIn("b3", out)
        # Nothing left out: no count line at all.
        big = [Row("big", 9 * GB, 9 * GB, "all", "clear it")]
        out = disk_report.render(["Disk: head"], big, [], [], {}, False)
        self.assertNotIn("omitted", out)

    def test_all_only_rows_and_suspect_worktrees(self):
        rows = [
            Row(
                "uv cache (~/.cache/uv)",
                9 * GB,
                9 * GB,
                "all",
                "uv cache clean",
                all_only=True,
            ),
            Row(
                "Worktrees",
                8 * GB,
                8 * GB,
                "the suspect ones",
                "per entry, below",
                all_only=True,
            ),
        ]
        wts = [(Path("/nowhere/wt/12"), "issue completed", "git worktree prune")]
        default = disk_report.render(["Disk: head"], rows, [], wts, {}, False)
        self.assertNotIn("uv cache", default)
        self.assertNotIn("Worktrees", default)
        self.assertNotIn("Suspect worktrees", default)
        self.assertIn("(2 bucket(s) omitted", default)
        every = disk_report.render(["Disk: head"], rows, [], wts, {}, True)
        self.assertIn("uv cache clean", every)
        self.assertIn("Suspect worktrees:", every)
        self.assertIn(
            "  /nowhere/wt/12 (gone): issue completed\n    git worktree prune", every
        )

    def test_no_line_passes_the_column_cap(self):
        """Long bucket names, paths and notes all fit 100 columns."""
        deep = "/Users/someone/Library/Caches/" + "com.example.a-very-long-bundle" * 4
        rows = [
            Row(
                f"App cache {deep}",
                40 * GB,
                40 * GB,
                "all",
                f"rm -rf {deep}",
                disk_report.QUIT,
            ),
            Row(
                "Docker build cache",
                22 * GB,
                19 * GB,
                "19.0 GB reclaimable",
                "docker builder prune",
                "docker",
            ),
            Row(
                "Solana cache (~/.cache/solana)",
                6 * GB,
                6 * GB,
                "all",
                "rm -rf ~/.cache/solana",
                "solana",
            ),
            Row(
                "rustup toolchains",
                12 * GB,
                7 * GB,
                "7.0 GB unpinned",
                disk_report.BELOW,
            ),
        ]
        chain = "nightly-2025-02-16-aarch64-apple-darwin-" + "z" * 40
        rustup = [
            f"  {chain}: 1.2 GB, unpinned, a note long enough to need a wrap here",
            f"    rustup toolchain uninstall {chain}",
        ]
        wts = [
            (
                Path(deep),
                "own target/ left from before the shared target",
                f"rm -rf {deep}/target",
            )
        ]
        # The fixture's values run past the cap unwrapped, so the test bites.
        self.assertGreater(len(rustup[0]), 100)
        self.assertGreater(len(disk_report.NOTES["docker"]), 100)
        head = disk_report.headline("/", 4)
        for show_all in (False, True):
            out = disk_report.render(head, rows, rustup, wts, {}, show_all)
            # Past the cap only as one unbroken word (a path).
            wide = [line for line in out.splitlines() if line_width.over(line)]
            self.assertEqual(wide, [], out)
            self.assertIn("Docker: image SIZE double-counts", out)
            self.assertIn("    - tmutil thinlocalsnapshots / <bytes> 4", out)
            # A command too long for the line continues with ` \` and its
            # path is never cut, so it still pastes as one command.
            self.assertIn(f"    rm -rf \\\n      {deep}\n", out)
            # The rustup sub-list's command wraps as a command too.
            self.assertIn(f"    rustup toolchain uninstall \\\n      {chain}", out)
            # A row whose commands are per entry says so as prose.
            self.assertIn(f"    ({disk_report.BELOW})", out)
        self.assertIn(f"    rm -rf \\\n      {deep}/target", out)

    def test_render_notes_and_report_only(self):
        rows = [
            Row(
                "Docker build cache",
                22 * GB,
                19 * GB,
                "19 GB",
                "docker builder prune",
                "docker",
            ),
            Row("vm", 12 * GB, 0, "unverified", ""),
        ]
        out = disk_report.render(["Disk: head"], rows, [], [], {}, show_all=True)
        self.assertIn("never add `--volumes`", out)
        self.assertIn("\n    report only", out)
        self.assertIn("\n    docker builder prune", out)
        self.assertNotIn("Quit an app", out)
        self.assertNotIn("Solana:", out)
        self.assertNotIn("rustup toolchains:", out)
        self.assertNotIn("Suspect worktrees", out)

    def test_headline_snapshot_line(self):
        lines = disk_report.headline("/", 3)
        self.assertTrue(lines[0].startswith("Disk: "))
        self.assertIn("snapshot(s) pin deleted blocks", lines[1])
        # The two commands as a list, one per line.
        self.assertEqual(
            lines[2:],
            [
                "    - tmutil thinlocalsnapshots / <bytes> 4",
                "    - tmutil deletelocalsnapshots <date>",
            ],
        )
        self.assertEqual(len(disk_report.headline("/", 0)), 1)

    def test_quote_spaces(self):
        home = Path.home()
        self.assertEqual(disk_report.quote(home / ".npm"), "~/.npm")
        self.assertEqual(
            disk_report.quote(home / "Library/Application Support/C"),
            '~/"Library/Application Support/C"',
        )


class RustupTest(unittest.TestCase):
    def test_pins_candidates_and_links(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repos = root / "repos"
            (repos / "a").mkdir(parents=True)
            (repos / "a" / "rust-toolchain.toml").write_text(
                '[toolchain]\nchannel = "1.98.0"\n'
            )
            (repos / "b").mkdir()
            (repos / "b" / "rust-toolchain").write_text("1.66.1\n")
            wt = repos / "a" / ".claude" / "worktrees" / "9"
            wt.mkdir(parents=True)
            (wt / "rust-toolchain.toml").write_text('channel = "1.50.0"\n')
            pins = disk_report.pinned_channels(repos)
            self.assertEqual(pins, {"1.98.0": ["a"], "1.66.1": ["b"]})

            tc = root / "toolchains"
            tc.mkdir()
            for name in (
                "1.98.0-aarch64-apple-darwin",
                "1.80.0-aarch64-apple-darwin",
                "stable-aarch64-apple-darwin",
            ):
                (tc / name).mkdir()
            os.symlink(root / "gone", tc / "1.95.0-sbpf-solana-v1.57")
            sizes = {
                "1.98.0-aarch64-apple-darwin": GB,
                "1.80.0-aarch64-apple-darwin": 2 * GB,
                "stable-aarch64-apple-darwin": GB,
            }
            row, lines = disk_report.rustup_report(tc, sizes, pins, "stable")
        self.assertEqual(row.claimable, 2 * GB)
        text = "\n".join(lines)
        self.assertIn("rustup toolchain uninstall 1.80.0-aarch64-apple-darwin", text)
        self.assertIn("1.98.0-aarch64-apple-darwin: 1.0 GB, pinned by a", text)
        self.assertIn("stable-aarch64-apple-darwin: 1.0 GB, the default", text)
        self.assertIn("1.95.0-sbpf-solana-v1.57: DANGLING", text)
        self.assertIn("1.66.1: pinned by b, not installed — will auto-install", text)


class WorktreeTest(unittest.TestCase):
    def test_silent_unless_suspect(self):
        now = time.time()
        old, fresh = now - 6 * 86400, now - 86400
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            dirs = {n: root / n for n in ("10", "11", "12", "13", "14")}
            for d in dirs.values():
                d.mkdir()
            (dirs["13"] / "target").mkdir()
            entries = [str(dirs[n]) for n in ("11", "12", "13", "14")]
            entries.append(str(root / "15"))  # an entry whose directory is gone
            mt = {"10": old, "11": old, "12": old, "13": old, "14": fresh}
            status = {11: "completed", 12: "started", 13: "started", 14: "canceled"}
            got = disk_report.suspect_worktrees(
                sorted(dirs.values()),
                entries,
                status,
                lambda d: mt[d.name],
                now,
                RESOLVED,
            )
            reasons = {p.name: (why, cmd) for p, why, cmd in got}
        self.assertIn("directory orphan", reasons["10"][0])
        self.assertEqual(
            reasons["11"][0], "issue completed; prune from the base checkout"
        )
        self.assertNotIn("12", reasons)  # live and stale: nothing to say
        self.assertIn("own target/", reasons["target"][0])
        self.assertNotIn("14", reasons)  # canceled but touched recently
        self.assertEqual(reasons["15"][1], "git worktree prune")

    def test_board_failure_skips_only_the_issue_test(self):
        now = time.time()
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp) / "11"
            d.mkdir()
            got = disk_report.suspect_worktrees(
                [d], [str(d)], None, lambda _: now - 9 * 86400, now, RESOLVED
            )
        self.assertEqual(got, [])

    def test_failed_git_probe_never_calls_a_live_worktree_an_orphan(self):
        now = time.time()
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp) / "12"
            d.mkdir()
            got = disk_report.suspect_worktrees(
                [d], None, {12: "started"}, lambda _: now - 9 * 86400, now, RESOLVED
            )
        self.assertEqual(got, [])

    def test_symlinked_entry_path_matches_its_directory(self):
        now = time.time()
        with tempfile.TemporaryDirectory() as tmp:
            real = Path(tmp) / "real"
            (real / "12").mkdir(parents=True)
            os.symlink(real, Path(tmp) / "link")
            got = disk_report.suspect_worktrees(
                [real / "12"],
                [str(Path(tmp) / "link" / "12")],
                {12: "started"},
                lambda _: now - 9 * 86400,
                now,
                RESOLVED,
            )
        self.assertEqual(got, [])


class FakeRunner:
    """A ``Runner`` answering from a table keyed by the command's first two
    words; ``du -sk`` answers from ``sizes`` (bytes) or as timed out."""

    def __init__(self, replies, sizes, slow=()):
        self.replies, self.sizes, self.slow = replies, sizes, set(slow)

    def __call__(self, cmd, timeout):
        if cmd[:2] == ["du", "-sk"]:
            if cmd[2] in self.slow:
                return disk_report.TIMED_OUT, ""
            size = self.sizes.get(cmd[2], 0)
            return 0, f"{size // 1024}\t{cmd[2]}\n"
        return self.replies.get(tuple(cmd[:2]), (disk_report.NOT_RUN, ""))


class GatherTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        # The checkout under home, as the operator's is: a removal's path
        # must sit under home for the fixed table to take it.
        self.home = root / "home"
        self.repo = self.home / "repos" / "dropset"
        for rel in (".cache/pre-commit", ".cargo/registry", ".local/share/solana"):
            (self.home / rel).mkdir(parents=True)
        claude = self.home / disk_report.APP_SUPPORT / "Claude"
        for rel in ("Cache", "vm_bundles"):
            (claude / rel).mkdir(parents=True)
        wt = self.repo / ".claude" / "worktrees" / "12"
        wt.mkdir(parents=True)
        old = time.time() - 9 * 86400  # stale, so only the guards keep it quiet
        os.utime(wt, (old, old))
        self.sizes = {
            str(self.home / ".cache/pre-commit"): 3 * GB,
            str(self.home / ".cargo/registry"): 9 * GB,
            str(claude / "Cache"): GB,
            str(claude / "vm_bundles"): 12 * GB,
        }

    def tearDown(self):
        self.tmp.cleanup()

    def gather(
        self, replies, slow=(), budget=None, show_all=True, board=None, as_json=False
    ):
        def no_board(numbers):
            return None, ()

        return disk_report.gather(
            self.repo,
            self.home,
            self.repo.parent,
            FakeRunner(replies, self.sizes, slow),
            1.0,
            show_all,
            budget=budget,
            board=board or no_board,
            volume="/",
            as_json=as_json,
        )

    def test_the_pass_shape_is_items_from_the_table(self):
        """The gather wiring of ``--json``: a Claude cache and the worktree's
        leftover target become removals of their own paths, the snapshots and
        a big report-only bucket `operator` items, a small bucket nothing."""
        claude = self.home / disk_report.APP_SUPPORT / "Claude"
        self.sizes[str(claude / "Cache")] = 6 * GB
        wt = self.repo / ".claude" / "worktrees" / "12"
        (wt / "target").mkdir()
        old = time.time() - 9 * 86400
        os.utime(wt, (old, old))
        self.sizes[str(wt / "target")] = 7 * GB
        porcelain = f"worktree {wt}\nHEAD 0\nbranch refs/heads/eng-12\n"
        got = json.loads(
            self.gather(
                {
                    ("git", "-C"): (0, porcelain),
                    ("tmutil", "listlocalsnapshots"): (0, SNAPSHOTS),
                },
                as_json=True,
            )
        )
        self.assertTrue(got["headline"].startswith("Disk: "))
        by = {i["bucket"]: i for i in got["items"]}
        self.assertEqual(by["Worktrees"]["fixes"], [["remove", str(wt / "target")]])
        self.assertEqual(
            by["Claude app Cache"]["fixes"], [["remove", str(claude / "Cache")]]
        )
        self.assertEqual(by["Time Machine snapshots"]["kind"], "fix")
        self.assertEqual(
            by["Time Machine snapshots"]["fixes"],
            [
                ["tm-snapshot", "2026-12-02-091510"],
                ["tm-snapshot", "2026-12-02-101512"],
            ],
        )
        vm = by["Cowork VM (no command resets it; the app owns it)"]
        self.assertEqual((vm["kind"], "fixes" in vm), ("operator", False))
        self.assertEqual(
            by[next(b for b in by if b.startswith("cargo registry"))]["kind"],
            "operator",
        )
        # 3 GB claimable: under the item floor, so no item.
        self.assertFalse(any(b.startswith("pre-commit cache") for b in by))
        # Every fix expands through the table against this home.
        for item in got["items"]:
            if item["kind"] == "fix":
                disk_report.expand(item["fixes"], self.home, self.repo)
        # Without the checkout, its worktrees are no removal root.
        with self.assertRaises(disk_report.FixRefused):
            disk_report.expand(by["Worktrees"]["fixes"], self.home)

    def test_uv_cache_and_suspect_worktrees_print_only_under_all(self):
        """The gather wiring: the uv row and the Worktrees row are built
        `all_only`, so a big one still stays out of the default print."""
        (self.home / ".cache/uv").mkdir(parents=True)
        wt = self.repo / ".claude" / "worktrees" / "12"
        (wt / "target").mkdir()
        old = time.time() - 9 * 86400
        os.utime(wt, (old, old))
        self.sizes[str(self.home / ".cache/uv")] = 6 * GB
        self.sizes[str(wt / "target")] = 7 * GB
        porcelain = f"worktree {wt}\nHEAD 0\nbranch refs/heads/eng-12\n"
        replies = {("git", "-C"): (0, porcelain)}
        default = self.gather(replies, show_all=False)
        self.assertNotIn("uv cache", default)
        self.assertNotIn("Worktrees", default)
        self.assertNotIn("Suspect worktrees", default)
        every = self.gather(replies, show_all=True)
        self.assertIn("uv cache clean", every)
        self.assertIn("Suspect worktrees:", every)
        # Whitespace-normalized: where the reason wraps depends on the temp
        # path's length, which differs by machine.
        self.assertIn(
            "own target/ left from before the shared target", " ".join(every.split())
        )

    def test_pool_rows_and_failure_shapes(self):
        out = self.gather(
            {
                ("docker", "system"): (disk_report.TIMED_OUT, ""),
                ("brew", "cleanup"): (1, ""),  # brew failed: skipped, not unavailable
                ("git", "-C"): (128, ""),  # failed worktree probe
            },
            slow=[str(self.home / ".cache/pre-commit")],
        )
        self.assertIn("Claude app Cache", out)
        self.assertIn("Quit an app before clearing its cache.", out)
        self.assertIn("Cowork VM (no command resets it; the app owns it)", out)
        self.assertIn("cargo registry", out)
        # A bucket named past the column takes its own line, the size under it.
        # (`\s+`: the long temp path may wrap under the name.)
        self.assertRegex(out, r"\npre-commit cache\s+\S+\n +unavailable  all\n")
        self.assertRegex(out, r"Docker +unavailable")
        self.assertNotIn("Homebrew", out)
        self.assertNotIn("solana/install", out)  # installed software, never probed
        self.assertNotIn("Suspect worktrees", out)  # the git probe failed
        self.assertNotIn("rm -rf ~/.cargo/registry", out)  # report-only

    def test_top_five_and_footer(self):
        out = self.gather({}, show_all=False)
        self.assertIn("bucket(s) omitted: under 5 GB, past the top five", out)
        # Nothing in the fixture reaches 5 GB but the report-only ones.
        self.assertNotIn("pre-commit cache", out)
        self.assertNotIn("--all for every bucket", self.gather({}, show_all=True))

    def test_budget_bounds_a_hung_board_read(self):
        wt = self.repo / ".claude" / "worktrees" / "12"
        porcelain = f"worktree {wt}\nHEAD 0\nbranch refs/heads/eng-12\n"
        release = threading.Event()

        def hung(numbers):
            release.wait(30)
            return {12: "completed"}, RESOLVED

        start = time.monotonic()
        try:
            out = self.gather({("git", "-C"): (0, porcelain)}, budget=0.5, board=hung)
        finally:
            release.set()
        self.assertLess(time.monotonic() - start, 5)
        # Whitespace-normalized: the reason may wrap, by the temp path's length.
        self.assertNotIn("issue completed", " ".join(out.split()))
        # The same board answering in time does name it, so the test can bite.
        out = self.gather(
            {("git", "-C"): (0, porcelain)},
            board=lambda n: ({12: "completed"}, RESOLVED),
        )
        self.assertIn("issue completed", " ".join(out.split()))

    def test_headline_low_space(self):
        class St:
            f_bavail, f_frsize, f_blocks = 10, GB, 1000

        line = disk_report.headline("/", 0, statvfs=lambda _: St)[0]
        self.assertIn("— LOW", line)
        self.assertIn("99% used", line)


class MatchAndOverrideTest(unittest.TestCase):
    def test_bare_channel_is_not_a_dated_toolchain(self):
        self.assertTrue(disk_report.matches("nightly-aarch64-apple-darwin", "nightly"))
        self.assertFalse(
            disk_report.matches("nightly-2025-02-16-aarch64-apple-darwin", "nightly")
        )
        self.assertTrue(
            disk_report.matches(
                "nightly-2025-02-16-aarch64-apple-darwin", "nightly-2025-02-16"
            )
        )
        self.assertFalse(disk_report.matches("1.86.0-aarch64-apple-darwin", "1.86"))

    def test_overrides_count_as_pins(self):
        with tempfile.TemporaryDirectory() as tmp:
            settings = Path(tmp) / "settings.toml"
            settings.write_text(
                'default_toolchain = "stable"\n\n[overrides]\n'
                '"/w/x" = "1.80.0-aarch64-apple-darwin"\n'
            )
            got = disk_report.read_overrides(settings)
        self.assertEqual(got, {"1.80.0-aarch64-apple-darwin": ["override /w/x"]})


HOME = Path("/h")


class FixTableTest(unittest.TestCase):
    def test_every_static_command_names_table_entries(self):
        for command, names in disk_report.STATIC_FIXES.items():
            with self.subTest(command):
                self.assertTrue(names)
                self.assertTrue(set(names) <= set(disk_report.FIXES))
                self.assertFalse(set(names) & set(disk_report.ARG_CHECKS))

    def test_every_printed_command_is_a_table_fix_or_a_known_operator_step(self):
        """The lookup is by exact string, so a printed command edited on one
        side alone would quietly turn its bucket from a fix to an operator."""
        # Deliberately no fix: the shared target's lanes are the startup lanes
        # step's, and the CLI cache is the purge's.
        operator = {
            disk_report.LANES_STEP,
            disk_report.TOOL_CACHES["claude-cli-nodejs"],
        }
        printed = [t[3] for t in disk_report.DEV_TOOLS]
        printed += [c for c in disk_report.TOOL_CACHES.values() if c]
        printed += [cmd for _, cmd in disk_report.DOCKER_TYPES.values()]
        printed.append(disk_report.brew_row(0, BREW).command)
        for command in printed:
            with self.subTest(command):
                if (
                    command == ""
                    or command.startswith("rm -rf ")
                    or command in operator
                ):
                    continue
                self.assertIn(command, disk_report.STATIC_FIXES)

    def test_the_shared_cargo_target_is_an_operator_item(self):
        (row,) = [t for t in disk_report.DEV_TOOLS if t[1] == ".cargo/target"]
        step = row[3]
        # `cargo clean` from the base checkout cleans a lane, not this bucket.
        self.assertNotIn("cargo clean", step)
        self.assertIn("cargo_lanes.py --apply", step)
        rows = [Row("Shared cargo target", 40 * GB, 40 * GB, "warm set", step)]
        (item,) = disk_report.pass_items(rows, [])
        self.assertEqual(item["kind"], "operator")
        self.assertTrue(item["text"].endswith(step))

    def test_a_removal_a_symlink_carries_outside_home_is_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            home, outside = Path(tmp) / "home", Path(tmp) / "outside"
            (home / "Library").mkdir(parents=True)
            (outside / "x").mkdir(parents=True)
            os.symlink(outside, home / "Library" / "Caches")
            with self.assertRaises(disk_report.FixRefused):
                disk_report.expand([["remove", str(home / "Library/Caches/x")]], home)
            (home / ".cache" / "x").mkdir(parents=True)
            disk_report.expand([["remove", str(home / ".cache/x")]], home)

    def test_a_compound_is_a_sequence_and_an_arg_is_placed(self):
        got = disk_report.expand(
            [
                ["brew-cleanup", None],
                ["remove", "/h/Library/Caches/x y"],
                ["rustup-uninstall", "1.80.0-aarch64-apple-darwin"],
            ],
            HOME,
        )
        self.assertEqual(
            got,
            [
                ["brew", "cleanup", "-s"],
                ["brew", "autoremove"],
                ["rm", "-rf", "/h/Library/Caches/x y"],
                ["rustup", "toolchain", "uninstall", "1.80.0-aarch64-apple-darwin"],
            ],
        )

    def test_a_prompting_command_runs_forced(self):
        for name in ("docker-images", "docker-builder", "npm-clean"):
            self.assertIn("--force", disk_report.FIXES[name][0])

    def test_refusals(self):
        bad = [
            [["sh", None]],  # not in the table
            [["brew-cleanup", "/h/x/y"]],  # an argument where none is taken
            [["remove", None]],  # none where one is
            [["remove", "/h"]],  # home itself
            [["remove", "/h/.cache"]],  # a removal root itself
            [["remove", "/h/.cache/../../etc"]],
            [["remove", "h/.cache/b"]],  # relative
            [["remove", "/elsewhere/a/b"]],
            # Under home but outside every removal root.
            [["remove", "/h/.ssh/id_ed25519"]],
            [["remove", "/h/.config/solana"]],
            [["remove", "/h/repos/dropset"]],
            [["remove", "/h/Library/Application Support/Claude/vm_bundles"]],
            # The worktrees root only with the checkout named.
            [["remove", "/h/repos/dropset/.claude/worktrees/12"]],
            [["rustup-uninstall", "--all"]],
            [["rustup-uninstall", "a b"]],
            ["remove"],  # not a pair
        ]
        for fixes in bad:
            with self.subTest(fixes):
                with self.assertRaises(disk_report.FixRefused):
                    disk_report.expand(fixes, HOME)

    def test_each_removal_root_takes_the_paths_the_pool_produces(self):
        repo = HOME / "repos" / "dropset"
        for path in (
            "/h/.cache/solana",
            "/h/Library/Caches/com.spotify.client/Data",
            "/h/Library/Application Support/Claude/Code Cache",
            "/h/repos/dropset/.claude/worktrees/12/target",
        ):
            with self.subTest(path):
                (argv,) = disk_report.expand([["remove", path]], HOME, repo)
                self.assertEqual(argv, ["rm", "-rf", path])


class PassItemsTest(unittest.TestCase):
    # An embedded fixture: one row of each shape the pass sees.
    ROWS = [
        Row(
            "Homebrew",
            8 * GB,
            8 * GB,
            "what the dry run frees",
            "brew cleanup -s && brew autoremove",
        ),
        disk_report.removal(
            "App cache big", 9 * GB, 9 * GB, "all", HOME / "Library/Caches/big"
        ),
        Row("Cowork VM", 12 * GB, 0, "unverified", ""),
        Row(
            "claude-cli-nodejs cache",
            6 * GB,
            6 * GB,
            "all",
            disk_report.TOOL_CACHES["claude-cli-nodejs"],
        ),
        Row("rustup toolchains", 20 * GB, 0, "0 MB unpinned", disk_report.BELOW),
        Row("pnpm store", 2 * GB, 2 * GB, "all", "pnpm store prune"),
        Row("slow", None, 0, "unavailable", disk_report.LANES_STEP),
    ]

    def test_each_bucket_maps_to_its_kind(self):
        items = disk_report.pass_items(self.ROWS, ["2026-12-02-091510"])
        got = [(i["bucket"], i["kind"]) for i in items]
        self.assertEqual(
            got,
            [
                ("Time Machine snapshots", "fix"),
                ("App cache big", "fix"),
                ("Homebrew", "fix"),
                ("claude-cli-nodejs cache", "operator"),
                ("Cowork VM", "operator"),
            ],
        )
        by = {i["bucket"]: i for i in items}
        self.assertEqual(by["Homebrew"]["fixes"], [["brew-cleanup", None]])
        self.assertIn("/purge-conversations", by["claude-cli-nodejs cache"]["text"])
        self.assertTrue(by["Cowork VM"]["text"].endswith(disk_report.REPORT_ONLY_STEP))
        self.assertIn(
            "; run: /purge-conversations", by["claude-cli-nodejs cache"]["text"]
        )

    def test_no_snapshots_no_item(self):
        items = disk_report.pass_items(self.ROWS, [])
        self.assertNotIn("Time Machine snapshots", [i["bucket"] for i in items])

    def test_snapshot_dates(self):
        self.assertEqual(
            disk_report.snapshot_dates(SNAPSHOTS),
            ["2026-12-02-091510", "2026-12-02-101512"],
        )

    def test_unpinned_toolchains_are_one_sequence(self):
        with tempfile.TemporaryDirectory() as tmp:
            tc = Path(tmp)
            for name in ("old-a", "old-b", "stable-x"):
                (tc / name).mkdir()
            sizes = {"old-a": 4 * GB, "old-b": 3 * GB, "stable-x": GB}
            row, _ = disk_report.rustup_report(tc, sizes, {}, "stable")
        self.assertEqual(
            row.fixes, (("rustup-uninstall", "old-a"), ("rustup-uninstall", "old-b"))
        )

    def test_suspects_share_one_prune(self):
        got = disk_report.suspect_fixes(
            [
                (Path("/h/r/wt/1"), "orphan", "rm -rf ~/r/wt/1"),
                (
                    Path("/h/r/wt/2"),
                    "done",
                    "python3 .claude/tools/startup.py prune --apply",
                ),
                (
                    Path("/h/r/wt/3"),
                    "done",
                    "python3 .claude/tools/startup.py prune --apply",
                ),
                (Path("/h/r/wt/4"), "entry orphan", "git worktree prune"),
            ]
        )
        self.assertEqual(
            got,
            (
                ("remove", "/h/r/wt/1"),
                ("startup-prune", None),
                ("worktree-prune", None),
            ),
        )


if __name__ == "__main__":
    unittest.main()
