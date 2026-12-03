# cspell:word keepcoder
"""Tests for disk_report.py — the advisory pre-launch disk digest."""

from __future__ import annotations

import os
import tempfile
import time
import unittest
from pathlib import Path

import disk_report
from disk_report import GB, MB, Row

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
        self.assertTrue(tg.command.startswith("quit the app, then rm -rf "))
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
        shown = disk_report.select(self.rows(), show_all=False)
        self.assertEqual(
            [r.bucket for r in shown], ["b6", "b5", "b4", "b3", "b2", "slow"]
        )
        every = [r.bucket for r in disk_report.select(self.rows(), show_all=True)]
        self.assertNotIn("tiny", every)
        self.assertIn("vm", every)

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
        self.assertIn("report only, no command", out)
        self.assertNotIn("Solana:", out)
        self.assertNotIn("rustup toolchains:", out)
        self.assertNotIn("Suspect worktrees", out)

    def test_headline_snapshot_line(self):
        lines = disk_report.headline("/", 3)
        self.assertTrue(lines[0].startswith("Disk: "))
        self.assertIn("snapshot(s) pin deleted blocks", lines[1])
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
                sorted(dirs.values()), entries, status, lambda d: mt[d.name], now
            )
            reasons = {p.name: (why, cmd) for p, why, cmd in got}
        self.assertIn("directory orphan", reasons["10"][0])
        self.assertEqual(reasons["11"][0], "issue completed")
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
                [d], [str(d)], None, lambda _: now - 9 * 86400, now
            )
        self.assertEqual(got, [])


if __name__ == "__main__":
    unittest.main()
