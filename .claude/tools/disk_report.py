#!/usr/bin/env python3
# cspell:word Wispr
# cspell:word KMGT
"""Disk-usage digest by hand, and the startup pass's disk step (``--json``).

Run by hand, it shows where repo-related space has piled up and the exact
command that clears each bucket; the launch tab no longer prints it. It READS
and PRINTS; it never deletes. A pass item's tick is what clears a bucket,
through ``startup_fixes.py disk``.

Default output: one headline line (free space on the data volume, a low-space
warning, a Time Machine snapshot note listing its two commands when local
snapshots pin deleted blocks), then the FIVE biggest buckets of 5 GB or more
ranked by claimable size, each with its command alone on the line under it,
then only the notes the printed buckets call for (Docker, Solana, quit-first,
the rustup sub-list), then one line counting the buckets left out. A bucket
under 5 GB or whose probe failed is one of those, as are the uv cache and the
suspect worktrees. ``--all`` prints every bucket over the floor, the
unavailable ones and the suspect worktrees. Lines wrap at 100 columns
(``line_width``), only at spaces: a command continues with ``\\`` and a path
is never cut.

Every probe has its own timeout (``--timeout``, 10 s), they all run at once,
and the whole run has a budget (``--budget``, the timeout plus 5 s) past which
nothing is waited on, so the report never blocks the launch: a timed-out probe
prints ``unavailable`` under ``--all``, a tool that is not installed or a Docker daemon that is
not running is a skipped row, a failed `git worktree list` skips the orphan
tests, and a bucket under the floor (500 MB) or absent is omitted even under
``--all``, never printed as zero.

The candidate pool:

* Dev-tool caches: the shared cargo target, pre-commit, pnpm, the Solana
  platform-tools cache, uv, puppeteer, npm, Homebrew (its own dry run), and
  Docker (its own reclaimable figures; never `--volumes`, the database lives
  in a volume). The cargo registry is report-only.
* `~/Library/Caches/<bundle>`, scanned generically; any
  `org.sparkle-project.Sparkle/PersistentDownloads` is update payloads, and
  Spotify's row targets only its `Data` audio cache.
* A small `Application Support` allow-list: the Claude app's `Cache` and
  `Code Cache`; the Cowork VM and a few unverified apps are report-only.
* rustup toolchains: "manual"; the sub-list names each toolchain's pinning
  checkouts (from `rust-toolchain.toml` under the repos directory), the
  unpinned non-default ones as removal candidates, and linked toolchains
  with their target (flagging a dangling one).
* Worktrees: silent unless suspect — a directory or entry orphan, a finished
  issue (completed / canceled, through `startup.linear_lookup`), or a leftover
  own `target/` — and untouched for five days.

Never a candidate: installed software (`~/.local/share/solana/install`, the
active Solana release; `~/.nvm/versions`; `~/.vscode/extensions`).

``--json`` is the startup pass's disk step (``startup.step_disk``): instead of
the digest, one object with the headline and ``items``, one per bucket of
5 GB or more ranked as ``--all`` ranks them. A bucket with a command is a
``fix`` item carrying ``fixes``, ``[name, arg]`` pairs naming entries of the
fixed table ``FIXES`` (``arg`` a path or toolchain this tool computed, else
null); a compound is several pairs, run in order. A bucket with no runnable
command (report-only, or a skill) and the Time Machine snapshots are
``operator`` items, their text the exact step. ``expand`` turns pairs back into argument lists, refusing a name
outside the table or an argument that fails its check, so the item runner
(``startup_fixes.py disk``) only ever runs what the table holds.

Usage:
    python3 .claude/tools/disk_report.py --repo <base checkout> [--all | --json]
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

import line_width
import prune_worktrees

GB = 1024**3
MB = 1024**2
# `--all`'s floor; the default print shows only buckets at or over SHOW_FLOOR.
FLOOR = 500 * MB
SHOW_FLOOR = 5 * GB
# The agent's share of the temp roots is named only past this; report only,
# since the reboot clears those directories.
TEMP_FLOOR = GB
AGENT_TEMP_PREFIX = "claude"
TOP = 5
BUCKET_COL = 44  # the bucket column's widest; a longer name sits on its own line
# A command's indent under its row or list entry: a line led by it is wrapped as
# a command (` \` continuations), never as prose.
COMMAND_LEAD = "    "
# The command of a row whose commands are per entry in the list under it;
# printed as prose, never on the command line.
BELOW = "per entry, in the list below"
# The operator item's step for a bucket no command clears: an app owns it.
REPORT_ONLY_STEP = (
    "no command clears it; reclaim it from inside the app that owns it"
    " (or delete the path by hand if you know it is unused)"
)
# Dev-tool buckets printed only under `--all` (the suspect-worktree rows are too).
ALL_ONLY_TOOLS = frozenset({"uv cache"})
LOW_FREE = 100 * GB
LOW_PCT = 90
STALE_DAYS = 5
# The whole run's budget past one probe timeout: the suspect-worktree sizes
# are measured once the classification is in, and they get only this slack.
BUDGET_SLACK = 5.0
# Probes beyond this queue; the deadline, not the pool, bounds the run, so a
# queued probe past it reads `unavailable` rather than holding the launch.
POOL_WORKERS = 16
TIMED_OUT = -2  # a probe that ran out of time: its row prints `unavailable`
NOT_RUN = -1  # a probe whose tool is not installed: its row is skipped
UNAVAILABLE = "unavailable"
SPARKLE = "org.sparkle-project.Sparkle/PersistentDownloads"
# The note key of a row whose app must quit before its cache is cleared.
QUIT = "quit"
# `~/Library/Caches` children another row already covers, or a tool owns.
TOOL_CACHES = {
    "Homebrew": None,  # the brew row's own dry run
    "go-build": "go clean -cache",
    "pip": "pip cache purge",
    "pnpm": "pnpm store prune",
    # The purge-conversations skill owns this cache, under its age rule.
    "claude-cli-nodejs": "/purge-conversations (in a Claude session)",
}
# The shared target's step, from the base checkout: it wipes the idle lanes
# under it. Never `cargo clean`, which cleans whichever lane the environment
# names (`CARGO_BUILD_BUILD_DIR`), not the bucket.
LANES_STEP = "python3 .claude/tools/cargo_lanes.py --apply"
# (bucket, path under home, claimable word, command; "" = report-only, note)
DEV_TOOLS = (
    (
        "Shared cargo target",
        ".cargo/target",
        "all but the next build's warm set",
        LANES_STEP,
        "",
    ),
    ("pre-commit cache", ".cache/pre-commit", "all", "pre-commit clean", ""),
    ("pnpm store", "Library/pnpm/store", "all", "pnpm store prune", ""),
    ("Solana cache", ".cache/solana", "all", "rm -rf ~/.cache/solana", "solana"),
    ("uv cache", ".cache/uv", "all", "uv cache clean", ""),
    ("puppeteer browsers", ".cache/puppeteer", "all", "rm -rf ~/.cache/puppeteer", ""),
    ("npm cache", ".npm", "all", "npm cache clean --force", ""),
    (
        "cargo registry",
        ".cargo/registry",
        "re-downloadable; subfolder unverified",
        "",
        "",
    ),
)
APP_SUPPORT = "Library/Application Support"
CLAUDE_CACHES = ("Cache", "Code Cache")
REPORT_ONLY_APPS = ("iTerm2", "Code", "Wispr Flow", "Linear", "Slack", "Notion")
NOTES = {
    "docker": (
        "Docker: image SIZE double-counts shared layers; `docker system prune -a"
        " --force` spares volumes (the database lives in one — never add"
        " `--volumes`); Docker Desktop's disk image shrinks only once Docker"
        " trims it, which may need a restart; pruning the build cache drops the"
        " BuildKit cargo mounts, so the next localnet build is cold."
    ),
    "solana": (
        "Solana: clearing the cache leaves the linked sbpf rustup toolchain"
        " dangling until the next `cargo build-sbf` re-fetches and re-links it."
    ),
    QUIT: "Quit an app before clearing its cache.",
}
DOCKER_TYPES = {
    "Images": ("Docker images", "docker image prune -a"),
    "Build Cache": ("Docker build cache", "docker builder prune"),
}
# The fixed table every `fix` item's commands come from: a name to its argument
# lists, run in order. `ARG` stands for the item's computed argument, checked
# by `ARG_CHECKS` before it is placed. A prompt would hang the runner, so a
# command that asks first carries its `--force`.
ARG = "{arg}"
# No fix for the shared target: its lanes are the startup lanes step's, which
# already runs `LANES_STEP`, so that bucket is an `operator` item.
FIXES: dict[str, tuple[tuple[str, ...], ...]] = {
    "pre-commit-clean": (("pre-commit", "clean"),),
    "pnpm-prune": (("pnpm", "store", "prune"),),
    "uv-clean": (("uv", "cache", "clean"),),
    "npm-clean": (("npm", "cache", "clean", "--force"),),
    "go-clean": (("go", "clean", "-cache"),),
    "pip-purge": (("pip", "cache", "purge"),),
    "docker-images": (("docker", "image", "prune", "-a", "--force"),),
    "docker-builder": (("docker", "builder", "prune", "--force"),),
    "brew-cleanup": (("brew", "cleanup", "-s"), ("brew", "autoremove")),
    "rustup-uninstall": (("rustup", "toolchain", "uninstall", ARG),),
    "remove": (("rm", "-rf", ARG),),
    "tm-snapshot": (("tmutil", "deletelocalsnapshots", ARG),),
    "worktree-prune": (("git", "worktree", "prune"),),
    "startup-prune": (("python3", ".claude/tools/startup.py", "prune", "--apply"),),
}
TOOLCHAIN_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")
SNAPSHOT_DATE_RE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}-[0-9]{6}")


def remove_roots(home: Path, repo: Path | None) -> tuple[list[Path], list[Path]]:
    """``(roots, exact)``: what a pass removal may name — a path strictly
    under a root (the cache trees the pool scans, the checkout's worktrees),
    or one of the exact Claude app caches. Nothing else under home: not a
    dotfile folder, a key, a checkout."""
    roots = [home / ".cache", home / "Library" / "Caches"]
    if repo is not None:
        roots.append(repo / ".claude" / "worktrees")
    exact = [home / APP_SUPPORT / "Claude" / c for c in CLAUDE_CACHES]
    return roots, exact


def _removable(arg: str, home: Path, repo: Path | None = None) -> bool:
    """An absolute path with no `..`, inside ``remove_roots``, both as
    written and with its symlinks resolved, so a linked folder cannot carry
    the removal anywhere else."""
    p = Path(arg)
    if not p.is_absolute() or ".." in p.parts:
        return False
    roots, exact = remove_roots(home, repo)
    real = Path(os.path.realpath(p))

    def resolved(root: Path) -> Path:
        # Only the base (the checkout, else home) is resolved; the root's own
        # tail is kept literal, so a root that is itself a link (a linked
        # `~/Library/Caches`) resolves somewhere the real path never matches.
        for base in (repo, home):
            if base is None:
                continue
            try:
                return Path(os.path.realpath(base)) / root.relative_to(base)
            except ValueError:
                continue
        return root

    def inside(path: Path, root: Path) -> bool:
        try:
            return len(path.relative_to(root).parts) >= 1
        except ValueError:
            return False

    if any(p == e and real == resolved(e) for e in exact):
        return True
    return any(inside(p, r) and inside(real, resolved(r)) for r in roots)


ARG_CHECKS: dict[str, Callable[[str, Path, Path | None], bool]] = {
    "rustup-uninstall": lambda arg, home, repo: bool(TOOLCHAIN_RE.fullmatch(arg)),
    "remove": _removable,
    # `tmutil listlocalsnapshots` prints `2026-12-02-091510` dates.
    "tm-snapshot": lambda arg, home, repo: bool(SNAPSHOT_DATE_RE.fullmatch(arg)),
}
# A printed command with no computed argument, as its table entries.
STATIC_FIXES = {
    "pre-commit clean": ("pre-commit-clean",),
    "pnpm store prune": ("pnpm-prune",),
    "uv cache clean": ("uv-clean",),
    "npm cache clean --force": ("npm-clean",),
    "go clean -cache": ("go-clean",),
    "pip cache purge": ("pip-purge",),
    "docker image prune -a": ("docker-images",),
    "docker builder prune": ("docker-builder",),
    "brew cleanup -s && brew autoremove": ("brew-cleanup",),
    "git worktree prune": ("worktree-prune",),
    "python3 .claude/tools/startup.py prune --apply": ("startup-prune",),
}


class FixRefused(ValueError):
    """A `[name, arg]` pair the fixed table does not hold."""


def expand(
    fixes: list, home: Path | None = None, repo: Path | None = None
) -> list[list[str]]:
    """The argument lists ``fixes`` names, in order. Raises ``FixRefused`` on
    a name outside ``FIXES``, an argument where none is taken (or none where
    one is), or an argument its check rejects; ``repo`` is the checkout whose
    worktrees a removal may name (none without it)."""
    home = Path.home() if home is None else home
    out: list[list[str]] = []
    for pair in fixes:
        if not (isinstance(pair, (list, tuple)) and len(pair) == 2):
            raise FixRefused(f"not a [name, arg] pair: {pair!r}")
        name, arg = pair
        if name not in FIXES:
            raise FixRefused(f"not in the fixed table: {name!r}")
        takes = name in ARG_CHECKS
        if takes != (arg is not None):
            raise FixRefused(f"{name}: argument {arg!r} where it takes {takes}")
        if takes and not (isinstance(arg, str) and ARG_CHECKS[name](arg, home, repo)):
            raise FixRefused(f"{name}: argument refused: {arg!r}")
        for template in FIXES[name]:
            out.append([arg if t == ARG else t for t in template])
    return out


def static_fixes(command: str) -> tuple[tuple[str, None], ...]:
    return tuple((name, None) for name in STATIC_FIXES.get(command, ()))


UNITS = {"B": 1, "kB": 1000, "KB": 1000, "MB": 1000**2, "GB": 1000**3, "TB": 1000**4}
CHANNEL_RE = re.compile(r'^\s*channel\s*=\s*"([^"]+)"', re.MULTILINE)
DEFAULT_RE = re.compile(r'^\s*default_toolchain\s*=\s*"([^"]+)"', re.MULTILINE)
OVERRIDE_RE = re.compile(r'^"([^"]+)"\s*=\s*"([^"]+)"$')
BREW_RE = re.compile(r"free approximately ([\d.]+\s*[kKMGT]?B)")
SKIP_WALK = {".git", "target", "node_modules"}


@dataclass
class Row:
    bucket: str
    size: int | None  # bytes; None = the probe failed or timed out
    claimable: int  # bytes, the ranking key
    claimable_text: str
    command: str  # "" = report-only, no command printed
    note: str = ""  # a NOTES key, printed once when any row naming it prints
    all_only: bool = False  # printed only under `--all`
    # The `[name, arg]` pairs of `FIXES` its pass item runs; () = none runs.
    # A command with no computed argument maps through `STATIC_FIXES`.
    fixes: tuple = ()

    def __post_init__(self) -> None:
        if not self.fixes:
            self.fixes = static_fixes(self.command)


# --- probes ------------------------------------------------------------------

Runner = Callable[[list[str], float], "tuple[int, str]"]


def real_run(cmd: list[str], timeout: float) -> tuple[int, str]:
    """``(rc, stdout)``. A probe that ran out of time is ``TIMED_OUT`` (its row
    prints ``unavailable``); one that could not start, the tool not installed,
    is ``NOT_RUN`` (its row is skipped, as for a Docker daemon that is down)."""
    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            check=False,
        )
    except subprocess.TimeoutExpired:
        return TIMED_OUT, ""
    except OSError:
        return NOT_RUN, ""
    return proc.returncode, proc.stdout


def du_lines(out: str) -> dict[str, int]:
    """``du -sk`` / ``du -k -d 1`` output as ``{path: bytes}``."""
    sizes: dict[str, int] = {}
    for line in out.splitlines():
        kb, _, path = line.partition("\t")
        if kb.strip().isdigit() and path:
            sizes[path] = int(kb) * 1024
    return sizes


def du(run: Runner, path: Path, timeout: float) -> int | None:
    """Allocated bytes under ``path`` (sparse files count as allocated, not
    logical); None when the probe fails or times out. A non-zero exit with a
    total printed is a permission-denied subfolder, so the total stands."""
    _, out = run(["du", "-sk", str(path)], timeout)
    return du_lines(out).get(str(path))


def parse_size(text: str) -> int:
    """A Docker / brew human size (``18.2GB``, ``1.3kB``, ``0B``) as bytes."""
    m = re.match(r"\s*([\d.]+)\s*([kKMGT]?B)", text)
    if not m:
        return 0
    return int(float(m.group(1)) * UNITS.get(m.group(2), UNITS["B"]))


def docker_rows(out: str) -> list[Row]:
    """Rows from ``docker system df --format '{{json .}}'``."""
    rows = []
    for line in out.splitlines():
        try:
            item = json.loads(line)
        except ValueError:
            continue
        if not isinstance(item, dict):
            continue
        known = DOCKER_TYPES.get(item.get("Type"))
        if not known:
            continue
        reclaim = parse_size(item.get("Reclaimable", ""))
        rows.append(
            Row(
                known[0],
                parse_size(item.get("Size", "")),
                reclaim,
                human(reclaim) + " reclaimable",
                known[1],
                "docker",
            )
        )
    return rows


def brew_row(rc: int, out: str) -> Row | None:
    if rc == TIMED_OUT:
        return Row("Homebrew", None, 0, "dry run timed out", "brew cleanup -s")
    if rc != 0:
        return None
    m = BREW_RE.search(out)
    size = parse_size(m.group(1)) if m else 0
    return Row(
        "Homebrew",
        size,
        size,
        "what the dry run frees",
        "brew cleanup -s && brew autoremove",
    )


def cache_rows(sizes: dict[str, int], caches: Path, extra: dict[str, int]) -> list[Row]:
    """The generic ``~/Library/Caches`` rows. ``extra`` carries the sub-path
    sizes probed separately (a Sparkle folder, Spotify's ``Data``)."""
    rows = []
    for path, size in sorted(sizes.items()):
        p = Path(path)
        if p.parent != caches:
            continue
        name = p.name
        if name in TOOL_CACHES:
            cmd = TOOL_CACHES[name]
            if cmd:
                rows.append(Row(f"{name} cache", size, size, "all", cmd))
            continue
        sparkle = p / SPARKLE
        if str(sparkle) in extra:
            got = extra[str(sparkle)]
            rows.append(
                removal(f"{name} updater downloads (Sparkle)", got, got, "all", sparkle)
            )
            continue
        if name == "com.spotify.client" and str(p / "Data") in extra:
            got = extra[str(p / "Data")]
            rows.append(
                removal(
                    f"Spotify audio cache ({name})",
                    size,
                    got,
                    human(got) + " in Data",
                    p / "Data",
                )
            )
            continue
        rows.append(removal(f"App cache {name}", size, size, "all", p))
    return rows


def removal(
    bucket: str, size: int | None, claim: int, word: str, path: Path, note: str = QUIT
) -> Row:
    """A row cleared by deleting ``path``: the printed `rm -rf` and its pass
    fix, the one table entry that takes the path."""
    return Row(
        bucket,
        size,
        claim,
        word,
        f"rm -rf {quote(path)}",
        note,
        fixes=(("remove", str(path)),),
    )


def quote(path: Path) -> str:
    text = str(path)
    home = str(Path.home())
    if text.startswith(home + "/"):
        text = "~/" + text[len(home) + 1 :]
        return text if " " not in text else '~/"' + text[2:] + '"'
    return f'"{text}"' if " " in text else text


# --- rustup ------------------------------------------------------------------


def pinned_channels(repos: Path, max_depth: int = 4) -> dict[str, list[str]]:
    """``{channel: [checkout, ...]}`` from every `rust-toolchain(.toml)` under
    ``repos``, pruning `.git`, `target`, `node_modules` and `.claude` (a
    worktree pins what its base checkout pins, so listing each is noise)."""
    pins: dict[str, list[str]] = {}
    base = len(repos.parts)
    skip = SKIP_WALK | {".claude"}
    for root, dirs, files in os.walk(repos):
        depth = len(Path(root).parts) - base
        dirs[:] = [] if depth >= max_depth else [d for d in dirs if d not in skip]
        for name in ("rust-toolchain.toml", "rust-toolchain"):
            if name in files:
                try:
                    text = (Path(root) / name).read_text(errors="replace")
                except OSError:
                    continue
                # The TOML form names a channel; the legacy file is the bare name.
                m = CHANNEL_RE.search(text)
                channel = m.group(1) if m else (text.strip().splitlines() or [""])[0]
                if channel:
                    pins.setdefault(channel, []).append(
                        str(Path(root).relative_to(repos)) or "."
                    )
    return pins


def rustup_report(
    toolchains: Path,
    sizes: dict[str, int | None],
    pins: dict[str, list[str]],
    default: str | None,
) -> tuple[Row | None, list[str]]:
    """The rustup row (claimable = the unpinned, non-default ones) and its
    sub-list lines."""
    if not toolchains.is_dir():
        return None, []
    lines, total, claim = [], 0, 0
    unpinned: list[str] = []
    installed = sorted(p.name for p in toolchains.iterdir())
    for name in installed:
        path = toolchains / name
        size = sizes.get(name)
        total += size or 0
        by = sorted({c for ch, cs in pins.items() if matches(name, ch) for c in cs})
        is_default = default is not None and matches(name, default)
        if path.is_symlink():
            target = os.readlink(path)
            state = "DANGLING" if not path.exists() else "linked"
            lines.append(f"  {name}: {state} -> {target}")
            continue
        if by:
            lines.append(f"  {name}: {human(size)}, pinned by {', '.join(by)}")
        elif is_default:
            lines.append(f"  {name}: {human(size)}, the default")
        else:
            claim += size or 0
            unpinned.append(name)
            # The command on its own line (COMMAND_LEAD), wrapped as a command.
            lines += [
                f"  {name}: {human(size)}, unpinned",
                f"{COMMAND_LEAD}rustup toolchain uninstall {name}",
            ]
    for channel in sorted(pins):
        if not any(matches(n, channel) for n in installed):
            lines.append(
                f"  {channel}: pinned by {', '.join(sorted(pins[channel]))},"
                " not installed — will auto-install"
            )
    row = Row(
        "rustup toolchains",
        total,
        claim,
        human(claim) + " unpinned",
        BELOW,
        fixes=tuple(("rustup-uninstall", n) for n in unpinned),
    )
    return row, lines


def matches(installed: str, channel: str) -> bool:
    """Is ``installed`` (a toolchain directory) the install of ``channel``?
    Its name is the channel plus the host triple, so a dated toolchain
    (``nightly-2025-02-16-…``) is never the install of a bare ``nightly``."""
    if installed == channel:
        return True
    rest = installed[len(channel) + 1 :]
    return installed.startswith(channel + "-") and not rest[:1].isdigit()


# --- worktrees ---------------------------------------------------------------


def newest_mtime(path: Path) -> float:
    newest = 0.0
    for root, dirs, files in os.walk(path):
        dirs[:] = [d for d in dirs if d not in SKIP_WALK]
        for name in files + [root]:
            try:
                newest = max(newest, os.lstat(os.path.join(root, name)).st_mtime)
            except OSError:
                pass
    return newest


def suspect_worktrees(
    dirs: list[Path],
    entries: list[str] | None,
    status: dict[int, str] | None,
    mtime: Callable[[Path], float],
    now: float,
    resolved: tuple[str, ...] = (),
) -> list[tuple[Path, str, str]]:
    """``(path, reason, command)`` per suspect worktree. ``entries`` is None
    when `git worktree list` failed, which skips both orphan tests (an empty
    list would call every directory an orphan and print `rm -rf` for a live
    one); ``status`` is None when the board read failed, which skips only the
    finished-issue test. Paths compare by realpath on both sides."""
    out = []
    known = {} if entries is None else {os.path.realpath(e): e for e in entries}
    for d in dirs:
        if now - mtime(d) < STALE_DAYS * 86400:
            continue
        if entries is not None and os.path.realpath(d) not in known:
            out.append(
                (d, "directory orphan (no git worktree entry)", f"rm -rf {quote(d)}")
            )
            continue
        m = prune_worktrees.ISSUE_DIR_RE.fullmatch(d.name)
        state = status.get(int(m.group(1))) if (m and status is not None) else None
        if state in resolved:
            out.append(
                (
                    d,
                    f"issue {state}; prune from the base checkout",
                    "python3 .claude/tools/startup.py prune --apply",
                )
            )
        elif (d / "target").is_dir():
            out.append(
                (
                    d / "target",
                    "own target/ left from before the shared target",
                    f"rm -rf {quote(d / 'target')}",
                )
            )
    for e in sorted(known.values()):
        if not Path(e).exists():
            out.append((Path(e), "entry orphan (directory gone)", "git worktree prune"))
    return out


def board_status(numbers: list[int]) -> tuple[dict[int, str] | None, tuple[str, ...]]:
    """``(status by number, the resolved status types)`` through startup's
    board read. Any failure, an import one included, is ``(None, ())``: the
    finished-issue test is skipped, never a traceback in the digest or the
    pass's disk step."""
    try:
        import startup  # lazy: its imports are many, and only this test needs it

        return startup.linear_lookup(numbers), tuple(startup.RESOLVED_TYPES)
    except Exception:  # noqa: BLE001 — any board failure degrades to "unknown"
        return None, ()


# --- headline ----------------------------------------------------------------


def headline(volume: str, snapshots: int, statvfs=os.statvfs) -> list[str]:
    try:
        st = statvfs(volume)
    except OSError:
        return [f"Disk: free space {UNAVAILABLE}"]
    free = st.f_bavail * st.f_frsize
    total = st.f_blocks * st.f_frsize
    pct = round(100 * (total - free) / total) if total else 0
    line = f"Disk: {human(free)} free on {volume} ({pct}% used)"
    if free < LOW_FREE or pct >= LOW_PCT:
        line += " — LOW"
    lines = [line]
    if snapshots:
        lines += [
            f"  {snapshots} local Time Machine snapshot(s) pin deleted blocks"
            " (freed space may not show); either of:",
            "    - tmutil thinlocalsnapshots / <bytes> 4",
            "    - tmutil deletelocalsnapshots <date>",
        ]
    return lines


def snapshot_count(out: str) -> int:
    return sum(1 for line in out.splitlines() if "com.apple.TimeMachine" in line)


# --- render ------------------------------------------------------------------


def human(size: int | None) -> str:
    if size is None:
        return UNAVAILABLE
    if size >= GB:
        return f"{size / GB:.1f} GB"
    return f"{size / MB:.0f} MB"


def select(rows: list[Row], show_all: bool) -> list[Row]:
    """Under ``show_all``, every row over the floor ranked by claimable size,
    the unavailable ones after it. By default, the top five of those at or
    over ``SHOW_FLOOR``, with no unavailable row and no ``all_only`` one."""
    floor = FLOOR if show_all else SHOW_FLOOR
    known = [
        r
        for r in rows
        if r.size is not None and r.size >= floor and (show_all or not r.all_only)
    ]
    known.sort(key=lambda r: (-r.claimable, -(r.size or 0), r.bucket))
    if show_all:
        return known + [r for r in rows if r.size is None]
    return known[:TOP]


def omitted(rows: list[Row], shown: list[Row]) -> int:
    """The buckets the default print leaves out that ``--all`` would show:
    over the floor or unavailable, and not shown."""
    every = select(rows, show_all=True)
    return sum(1 for r in every if r not in shown)


def render(
    head: list[str],
    rows: list[Row],
    rustup: list[str],
    worktrees: list[tuple[Path, str, str]],
    sizes: dict[str, int | None],
    show_all: bool,
) -> str:
    """The digest: the headline, then a bucket / size / claimable table with
    each bucket's command alone on the line under it, then only the notes
    its printed buckets call for. Lines wrap at ``line_width.WIDTH``."""
    shown = select(rows, show_all)
    table = [("Bucket", "Size", "Claimable")] + [
        (r.bucket, human(r.size), r.claimable_text) for r in shown
    ]
    # A bucket named past BUCKET_COL (a path) takes a line of its own, so one
    # long name never widens every row.
    widths = [
        min(BUCKET_COL, max(len(t[0]) for t in table)),
        max(len(t[1]) for t in table),
    ]

    def cells(t: tuple[str, str, str]) -> list[str]:
        name = t[0] if len(t[0]) <= widths[0] else ""
        rest = f"{name:<{widths[0]}}  {t[1]:<{widths[1]}}  {t[2]}"
        return [rest] if name or not t[0] else [t[0], rest]

    # Prose goes through the backstop wrap; a command through its own, which
    # continues with ` \` so the lines still paste as one command.
    out = line_width.fit_all(list(head) + [""] + cells(table[0]))

    def command(text: str) -> None:
        out.extend(line_width.fit(f"{COMMAND_LEAD}{text}", command=True))

    for r, t in zip(shown, table[1:]):
        out.extend(line_width.fit_all(cells(t)))
        if r.command == BELOW:
            out.append(f"{COMMAND_LEAD}({BELOW})")
        elif r.command:
            command(r.command)
        else:
            out.append(f"{COMMAND_LEAD}report only")
    notes = {r.note for r in shown if r.note}
    for key in ("docker", "solana", QUIT):
        if key in notes:
            out.extend(line_width.fit(f"  {NOTES[key]}"))
    if rustup and (show_all or any(r.bucket == "rustup toolchains" for r in shown)):
        out.append("rustup toolchains:")
        for line in rustup:
            if line.startswith(COMMAND_LEAD):
                command(line.removeprefix(COMMAND_LEAD))
            else:
                out.extend(line_width.fit(line))
    # Suspect worktrees are `--all`'s, beside their bucket row.
    if worktrees and show_all:
        out.append("Suspect worktrees:")
        for path, reason, cmd in worktrees:
            size = human(sizes.get(str(path))) if path.exists() else "gone"
            out.extend(line_width.fit(f"  {quote(path)} ({size}): {reason}"))
            command(cmd)
    left = omitted(rows, shown)
    if not show_all and left:
        out.extend(
            line_width.fit(
                f"({left} bucket(s) omitted: under 5 GB, past the top five,"
                " unavailable or --all only; --all for every bucket)"
            )
        )
    return "\n".join(out)


# --- the pass's items --------------------------------------------------------

# A bucket is a pass item at or over the default print's floor, so the ask
# offers what the launch tab used to show, not every 500 MB app cache.
ITEM_FLOOR = SHOW_FLOOR
SNAPSHOT_RE = re.compile(r"com\.apple\.TimeMachine\.(\S+?)\.local\b")


def snapshot_dates(out: str) -> list[str]:
    """Each local snapshot's date, the argument `tmutil deletelocalsnapshots`
    takes."""
    return SNAPSHOT_RE.findall(out)


def suspect_fixes(suspects: list[tuple[Path, str, str]]) -> tuple:
    """The worktree row's pairs: each suspect's removal, and a shared prune
    once however many suspects call for it."""
    out: list[tuple[str, str | None]] = []
    for path, _, cmd in suspects:
        pairs = (
            (("remove", str(path)),) if cmd.startswith("rm -rf ") else static_fixes(cmd)
        )
        out += [p for p in pairs if p not in out]
    return tuple(out)


def agent_temp_dirs(roots: tuple[Path, ...]) -> list[Path]:
    """The agent's directories directly under each temp root: the client's
    per-user directory, the tool log directories and the ad hoc role
    directories all lead with ``claude``. A symlink is never followed, and a
    root two names reach (``/tmp`` on macOS) counts once."""
    seen: set[str] = set()
    out: list[Path] = []
    for root in roots:
        real = os.path.realpath(root)
        if real in seen or not os.path.isdir(real):
            continue
        seen.add(real)
        try:
            entries = sorted(os.scandir(real), key=lambda e: e.name)
        except OSError:
            continue
        out += [
            Path(e.path)
            for e in entries
            if e.name.startswith(AGENT_TEMP_PREFIX) and e.is_dir(follow_symlinks=False)
        ]
    return out


def temp_items(sizes: dict[str, int | None], dirs: list[Path]) -> list[dict]:
    """One `operator` item naming the agent's share of the temp roots, only
    past ``TEMP_FLOOR``; a directory whose probe failed counts for nothing."""
    total = sum(sizes.get(str(d)) or 0 for d in dirs)
    if total <= TEMP_FLOOR:
        return []
    return [
        {
            "kind": "operator",
            "bucket": "Agent temp files",
            "text": f"Agent temp files: {human(total)} across {len(dirs)}"
            " temp directories the agent's tools left behind; nothing to run,"
            " they are left to the reboot, so restart the machine to free them",
        }
    ]


def pass_items(rows: list[Row], dates: list[str]) -> list[dict]:
    """The disk step's items, ranked as ``--all`` ranks the buckets: a `fix`
    per bucket claiming ``ITEM_FLOOR`` or more with table pairs, an `operator`
    per one that size with no runnable command (its text the printed step),
    and one `fix` deleting the Time Machine snapshots."""
    items: list[dict] = []
    if dates:
        items.append(
            {
                "kind": "fix",
                "bucket": "Time Machine snapshots",
                "text": f"Time Machine: delete {len(dates)} local snapshot(s) that pin"
                " deleted blocks; the space Disk Utility calls reclaimable may not"
                " all free, and the line says if none did",
                "fixes": [["tm-snapshot", d] for d in dates],
            }
        )
    for r in select(rows, show_all=True):
        if r.size is None:
            continue
        text = f"{r.bucket}: {human(r.size)}, {r.claimable_text}"
        if r.fixes and r.claimable >= ITEM_FLOOR:
            items.append(
                {
                    "kind": "fix",
                    "bucket": r.bucket,
                    "text": text,
                    "fixes": [list(p) for p in r.fixes],
                }
            )
        # A per-entry list with nothing to remove (every toolchain pinned) is
        # no item at all.
        elif (
            r.command != BELOW
            and not r.fixes
            and max(r.claimable, r.size) >= ITEM_FLOOR
        ):
            how = (
                f"run: {r.command}"
                if r.command and r.command != BELOW
                else REPORT_ONLY_STEP
            )
            items.append(
                {"kind": "operator", "bucket": r.bucket, "text": f"{text}; {how}"}
            )
    return items


# --- gather ------------------------------------------------------------------


def gather(
    repo: Path,
    home: Path,
    repos: Path,
    run: Runner,
    timeout: float,
    show_all: bool,
    budget: float | None = None,
    board: Callable[[list[int]], tuple] = board_status,
    volume: str | None = None,
    as_json: bool = False,
    temp_roots: tuple[Path, ...] = (),
) -> str:
    """Run every probe at once and render the digest (``as_json``: the pass's
    headline and items instead, ``show_all`` unread). ``budget`` (default
    ``timeout + BUDGET_SLACK``) bounds the WHOLE run: each wait takes only
    what is left of it, a probe still running at the deadline reads as
    timed out, and the pool is abandoned rather than joined, so neither a
    queued probe, a directory walk nor a hung board read can hold the launch."""
    caches = home / "Library" / "Caches"
    support = home / APP_SUPPORT
    toolchains = home / ".rustup" / "toolchains"
    wt_root = repo / ".claude" / "worktrees"
    deadline = time.monotonic() + (timeout + BUDGET_SLACK if budget is None else budget)

    def get(future, default):
        try:
            return future.result(timeout=max(0.0, deadline - time.monotonic()))
        except Exception:  # noqa: BLE001 — past the deadline, or a probe bug
            return default

    pool = ThreadPoolExecutor(max_workers=POOL_WORKERS)
    try:
        # Commands with their own reports.
        f_docker = pool.submit(
            run, ["docker", "system", "df", "--format", "{{json .}}"], timeout
        )
        f_brew = pool.submit(run, ["brew", "cleanup", "-n"], timeout)
        f_tm = pool.submit(run, ["tmutil", "listlocalsnapshots", "/"], timeout)
        f_wt = pool.submit(
            run, ["git", "-C", str(repo), "worktree", "list", "--porcelain"], timeout
        )
        f_caches = pool.submit(run, ["du", "-k", "-d", "1", str(caches)], timeout)
        # Plain du probes.
        paths: list[Path] = [home / t[1] for t in DEV_TOOLS]
        paths += [support / "Claude" / c for c in CLAUDE_CACHES]
        paths += [support / "Claude" / "vm_bundles"]
        paths += [support / a for a in REPORT_ONLY_APPS]
        paths += list(caches.glob(f"*/{SPARKLE}"))
        paths += [caches / "com.spotify.client" / "Data"]
        names = (
            sorted(p.name for p in toolchains.iterdir()) if toolchains.is_dir() else []
        )
        paths += [toolchains / n for n in names]
        wt_dirs = (
            sorted(p for p in wt_root.iterdir() if p.is_dir())
            if wt_root.is_dir()
            else []
        )
        paths += [d / "target" for d in wt_dirs]
        temp_dirs = agent_temp_dirs(temp_roots)
        paths += temp_dirs
        paths = [p for p in paths if p.exists() or p.is_symlink()]
        f_du = {str(p): pool.submit(du, run, p, timeout) for p in paths}
        numbers = sorted(
            {
                int(m.group(1))
                for d in wt_dirs
                if (m := prune_worktrees.ISSUE_DIR_RE.fullmatch(d.name))
            }
        )
        f_status = pool.submit(board, numbers) if numbers else None
        f_pins = pool.submit(pinned_channels, repos)
        f_mtime = {str(d): pool.submit(newest_mtime, d) for d in wt_dirs}

        sizes: dict[str, int | None] = {k: get(f, None) for k, f in f_du.items()}
        rows: list[Row] = []
        for bucket, rel, word, cmd, note in DEV_TOOLS:
            p = str(home / rel)
            if p in sizes:
                size = sizes[p]
                rows.append(
                    Row(
                        f"{bucket} ({quote(home / rel)})",
                        size,
                        (size or 0) if cmd else 0,
                        word,
                        cmd,
                        note,
                        all_only=bucket in ALL_ONLY_TOOLS,
                        # Its printed `rm -rf ~/…` is the home path removed.
                        fixes=((("remove", p),) if cmd.startswith("rm -rf ") else ()),
                    )
                )
        for c in CLAUDE_CACHES:
            p = support / "Claude" / c
            if str(p) in sizes:
                size = sizes[str(p)]
                rows.append(removal(f"Claude app {c}", size, size or 0, "all", p))
        vm = support / "Claude" / "vm_bundles"
        if str(vm) in sizes:
            rows.append(
                Row(
                    "Cowork VM (no command resets it; the app owns it)",
                    sizes[str(vm)],
                    0,
                    "no command",
                    "",
                )
            )
        for a in REPORT_ONLY_APPS:
            if str(support / a) in sizes:
                rows.append(
                    Row(f"{a} app data", sizes[str(support / a)], 0, "unverified", "")
                )
        rc, out = get(f_caches, (TIMED_OUT, ""))
        if rc == TIMED_OUT:
            rows.append(
                Row(f"App caches ({quote(caches)})", None, 0, "probe timed out", "")
            )
        rows += cache_rows(
            du_lines(out), caches, {k: v for k, v in sizes.items() if v is not None}
        )
        rc, out = get(f_docker, (TIMED_OUT, ""))
        if rc == 0:
            rows += docker_rows(out)
        elif rc == TIMED_OUT:
            # A daemon that is down answers at once; only a hang reads here.
            rows.append(Row("Docker", None, 0, "docker system df timed out", ""))
        if (brew := brew_row(*get(f_brew, (TIMED_OUT, "")))) is not None:
            rows.append(brew)
        pins = get(f_pins, {})
        settings = home / ".rustup" / "settings.toml"
        for channel, where in read_overrides(settings).items():
            pins.setdefault(channel, []).extend(where)
        default = read_default(settings)
        rustup, rustup_lines = rustup_report(
            toolchains,
            {n: sizes.get(str(toolchains / n)) for n in names},
            pins,
            default,
        )
        if rustup is not None:
            rows.append(rustup)

        rc, porcelain = get(f_wt, (TIMED_OUT, ""))
        root = os.path.realpath(wt_root)
        entries = (
            [
                t["path"]
                for t in prune_worktrees.parse_worktrees(porcelain)
                if os.path.dirname(os.path.realpath(t["path"])) == root
            ]
            if rc == 0
            else None
        )
        status, resolved = (
            get(f_status, (None, ())) if f_status is not None else (None, ())
        )
        # A walk still running at the deadline reads as "just touched", so it
        # is never reported: silence is the safe side of a suspect list.
        mtimes = {k: get(f, time.time()) for k, f in f_mtime.items()}
        suspects = suspect_worktrees(
            wt_dirs,
            entries,
            status,
            lambda d: mtimes.get(str(d), time.time()),
            time.time(),
            resolved,
        )
        if suspects:
            f_more = {
                str(p): pool.submit(du, run, p, timeout)
                for p, _, _ in suspects
                if str(p) not in sizes and p.exists()
            }
            sizes.update({k: get(f, None) for k, f in f_more.items()})
            total = sum(sizes.get(str(p)) or 0 for p, _, _ in suspects)
            rows.append(
                Row(
                    "Worktrees",
                    total,
                    total,
                    "the suspect ones",
                    BELOW,
                    all_only=True,
                    fixes=suspect_fixes(suspects),
                )
            )
        rc, out = get(f_tm, (TIMED_OUT, ""))
        snaps = snapshot_count(out) if rc == 0 else 0
        dates = snapshot_dates(out) if rc == 0 else []
    finally:
        pool.shutdown(wait=False, cancel_futures=True)
    volume = data_volume(home) if volume is None else volume
    if as_json:
        # The first headline line only: the snapshot lines are their own item.
        head = headline(volume, 0)
        # A probe that ran out of time is no item, so it is counted instead: a
        # report whose probes all timed out must not read as a clean disk.
        # (`rc` is still the snapshot probe's.)
        unavailable = sum(1 for r in rows if r.size is None) + (rc == TIMED_OUT)
        return json.dumps(
            {
                "headline": head[0],
                "items": pass_items(rows, dates) + temp_items(sizes, temp_dirs),
                "unavailable": unavailable,
            }
        )
    return render(
        headline(volume, snaps), rows, rustup_lines, suspects, sizes, show_all
    )


def data_volume(home: Path) -> str:
    """The volume whose free space the headline reads: the data volume on a
    macOS system volume layout, else the one holding home."""
    data = "/System/Volumes/Data"
    return data if os.path.isdir(data) else str(home)


def read_default(settings: Path) -> str | None:
    try:
        m = DEFAULT_RE.search(settings.read_text(errors="replace"))
    except OSError:
        return None
    return m.group(1) if m else None


def read_overrides(settings: Path) -> dict[str, list[str]]:
    """``{toolchain: ["override <dir>", ...]}`` from the ``[overrides]`` table
    of rustup's `settings.toml` (``rustup override set``), so a toolchain used
    only through a directory override is never a removal candidate."""
    try:
        text = settings.read_text(errors="replace")
    except OSError:
        return {}
    out: dict[str, list[str]] = {}
    section = None
    for line in text.splitlines():
        line = line.strip()
        if line.startswith("["):
            section = line
            continue
        m = OVERRIDE_RE.match(line)
        if section == "[overrides]" and m:
            out.setdefault(m.group(2), []).append(f"override {quote(Path(m.group(1)))}")
    return out


def run_cli(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--repo", default=".", help="the base checkout")
    ap.add_argument(
        "--repos-dir",
        help="where checkouts live (default: the"
        " repo's parent), scanned for rust-toolchain pins",
    )
    ap.add_argument(
        "--timeout", type=float, default=10.0, help="seconds per probe (default 10)"
    )
    ap.add_argument(
        "--budget",
        type=float,
        help=f"seconds for the whole run (default: --timeout + {BUDGET_SLACK:g})",
    )
    shape = ap.add_mutually_exclusive_group()
    shape.add_argument("--all", action="store_true", help="every bucket over the floor")
    shape.add_argument(
        "--json", action="store_true", help="the startup pass's headline and items"
    )
    args = ap.parse_args(argv)
    repo = Path(args.repo).resolve()
    repos = Path(args.repos_dir).resolve() if args.repos_dir else repo.parent
    print(
        gather(
            repo,
            Path.home(),
            repos,
            real_run,
            args.timeout,
            args.all,
            budget=args.budget,
            as_json=args.json,
            temp_roots=(Path(tempfile.gettempdir()), Path("/tmp")),
        )
    )
    return 0


def main() -> int:
    rc = run_cli(sys.argv[1:])
    # An abandoned probe thread (a walk or board read past the deadline) would
    # otherwise be joined at interpreter exit and hold the launch after all.
    sys.stdout.flush()
    sys.stderr.flush()
    os._exit(rc)


if __name__ == "__main__":
    sys.exit(main())
