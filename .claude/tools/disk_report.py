#!/usr/bin/env python3
# cspell:word Cowork
# cspell:word Wispr
# cspell:word KMGT
# cspell:word autoremove
# cspell:word statvfs
# cspell:word bavail
# cspell:word frsize
# cspell:word tmutil
# cspell:word thinlocalsnapshots
# cspell:word deletelocalsnapshots
# cspell:word listlocalsnapshots
"""Advisory disk-usage digest printed before a planning session launches.

The `plan` launcher in `.claude/shell/init.zsh` runs this so the operator sees
where repo-related space has piled up and the exact command that clears each
bucket. It READS and PRINTS; it never deletes, and every command it prints is
for the operator to copy.

Default output: one headline line (free space on the data volume, a low-space
warning, a Time Machine snapshot line when local snapshots pin deleted blocks),
then the FIVE biggest buckets ranked by claimable size, then only the notes
that apply today (Docker, Solana, the rustup sub-list, suspect worktrees).
``--all`` prints every bucket over the floor.

Every probe has its own timeout (``--timeout``) and they run in parallel, so
the report never blocks the launch: a failed or timed-out probe prints
``unavailable``, a Docker daemon that is not running is a skipped row, and a
bucket under the floor (500 MB) or absent is omitted, never printed as zero.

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
  issue (completed / canceled, through `upkeep.linear_lookup`), or a leftover
  own `target/` — and untouched for five days.

Never a candidate: installed software (`~/.local/share/solana/install`, the
active Solana release; `~/.nvm/versions`; `~/.vscode/extensions`).

Usage:
    python3 .claude/tools/disk_report.py --repo <base checkout> [--all]
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

import prune_worktrees

GB = 1024**3
MB = 1024**2
FLOOR = 500 * MB
TOP = 5
LOW_FREE = 100 * GB
LOW_PCT = 90
STALE_DAYS = 5
UNAVAILABLE = "unavailable"
SPARKLE = "org.sparkle-project.Sparkle/PersistentDownloads"
QUIT = "quit the app, then "
# `~/Library/Caches` children another row already covers, or a tool owns.
TOOL_CACHES = {
    "Homebrew": None,  # the brew row's own dry run
    "go-build": "go clean -cache",
    "pip": "pip cache purge",
    "pnpm": "pnpm store prune",
}
# (bucket, path under home, claimable word, command; "" = report-only, note)
DEV_TOOLS = (
    (
        "Shared cargo target",
        ".cargo/target",
        "all but the next build's warm set",
        "cargo clean, or delete only debug/incremental",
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
}
DOCKER_TYPES = {
    "Images": ("Docker images", "docker image prune -a"),
    "Build Cache": ("Docker build cache", "docker builder prune"),
}
UNITS = {"B": 1, "kB": 1000, "KB": 1000, "MB": 1000**2, "GB": 1000**3, "TB": 1000**4}
CHANNEL_RE = re.compile(r'^\s*channel\s*=\s*"([^"]+)"', re.MULTILINE)
DEFAULT_RE = re.compile(r'^\s*default_toolchain\s*=\s*"([^"]+)"', re.MULTILINE)
BREW_RE = re.compile(r"free approximately ([\d.]+\s*[kKMGT]?B)")
SKIP_WALK = {".git", "target", "node_modules"}


@dataclass
class Row:
    bucket: str
    size: int | None  # bytes; None = the probe failed or timed out
    claimable: int  # bytes, the ranking key
    claimable_text: str
    command: str  # "" = report-only, no command printed
    note: str = ""


# --- probes ------------------------------------------------------------------

Runner = Callable[[list[str], float], "tuple[int, str]"]


def real_run(cmd: list[str], timeout: float) -> tuple[int, str]:
    try:
        proc = subprocess.run(
            cmd, capture_output=True, text=True, timeout=timeout, check=False
        )
    except (OSError, subprocess.TimeoutExpired):
        return -1, ""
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
    if rc != 0:
        return None
    m = BREW_RE.search(out)
    size = parse_size(m.group(1)) if m else 0
    return Row(
        "Homebrew",
        size,
        size,
        "what the dry run frees",
        "brew cleanup -s, then brew autoremove",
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
                Row(
                    f"{name} updater downloads (Sparkle)",
                    got,
                    got,
                    "all",
                    f"{QUIT}rm -rf {quote(sparkle)}",
                )
            )
            continue
        if name == "com.spotify.client" and str(p / "Data") in extra:
            got = extra[str(p / "Data")]
            rows.append(
                Row(
                    f"Spotify audio cache ({name})",
                    size,
                    got,
                    human(got) + " in Data",
                    f"{QUIT}rm -rf {quote(p / 'Data')}",
                )
            )
            continue
        rows.append(
            Row(f"App cache {name}", size, size, "all", f"{QUIT}rm -rf {quote(p)}")
        )
    return rows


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
                    text = (Path(root) / name).read_text()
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
            lines.append(
                f"  {name}: {human(size)}, unpinned — rustup toolchain uninstall {name}"
            )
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
        "manual, see the rustup list",
    )
    return row, lines


def matches(installed: str, channel: str) -> bool:
    return installed == channel or installed.startswith(channel + "-")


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
    entries: list[str],
    status: dict[int, str] | None,
    mtime: Callable[[Path], float],
    now: float,
) -> list[tuple[Path, str, str]]:
    """``(path, reason, command)`` per suspect worktree. ``status`` is None
    when the board read failed, which skips only the finished-issue test."""
    import upkeep  # lazy: its imports are many, and only this test needs it

    out = []
    known = {str(Path(e)) for e in entries}
    for d in dirs:
        if now - mtime(d) < STALE_DAYS * 86400:
            continue
        if str(d) not in known:
            out.append(
                (d, "directory orphan (no git worktree entry)", f"rm -rf {quote(d)}")
            )
            continue
        m = prune_worktrees.ISSUE_DIR_RE.fullmatch(d.name)
        state = status.get(int(m.group(1))) if (m and status is not None) else None
        if state in upkeep.RESOLVED_TYPES:
            out.append(
                (d, f"issue {state}", "python3 .claude/tools/upkeep.py prune --apply")
            )
        elif (d / "target").is_dir():
            out.append(
                (
                    d / "target",
                    "own target/ left from before the shared target",
                    f"rm -rf {quote(d / 'target')}",
                )
            )
    for e in sorted(known):
        if not Path(e).exists():
            out.append((Path(e), "entry orphan (directory gone)", "git worktree prune"))
    return out


def board_status(numbers: list[int]) -> dict[int, str] | None:
    try:
        import upkeep

        return upkeep.linear_lookup(numbers)
    except Exception:  # noqa: BLE001 — any board failure degrades to "unknown"
        return None


# --- headline ----------------------------------------------------------------


def headline(volume: str, snapshots: int) -> list[str]:
    try:
        st = os.statvfs(volume)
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
        lines.append(
            f"  {snapshots} local Time Machine snapshot(s) pin deleted blocks, so"
            " freed space may not show as free: `tmutil thinlocalsnapshots /"
            " <bytes> 4`, or `tmutil deletelocalsnapshots <date>`"
        )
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
    """Rows over the floor, ranked by claimable size; the top five unless
    ``show_all``. Unavailable rows follow, never taking a top-five slot."""
    known = [r for r in rows if r.size is not None and r.size >= FLOOR]
    known.sort(key=lambda r: (-r.claimable, -(r.size or 0), r.bucket))
    if not show_all:
        known = known[:TOP]
    return known + [r for r in rows if r.size is None]


def render(
    head: list[str],
    rows: list[Row],
    rustup: list[str],
    worktrees: list[tuple[Path, str, str]],
    sizes: dict[str, int | None],
    show_all: bool,
) -> str:
    shown = select(rows, show_all)
    table = [("Bucket", "Size", "Claimable", "Clear with")] + [
        (
            r.bucket,
            human(r.size),
            r.claimable_text,
            r.command or "report only, no command",
        )
        for r in shown
    ]
    widths = [max(len(t[i]) for t in table) for i in range(3)]
    out = list(head) + [""]
    for t in table:
        out.append(
            "  ".join(c.ljust(widths[i]) for i, c in enumerate(t[:3])) + "  " + t[3]
        )
    notes = {r.note for r in shown if r.note}
    for key in ("docker", "solana"):
        if key in notes:
            out.append(f"  {NOTES[key]}")
    if rustup and (show_all or any(r.bucket == "rustup toolchains" for r in shown)):
        out.append("rustup toolchains:")
        out.extend(rustup)
    if worktrees:
        out.append("Suspect worktrees:")
        for path, reason, cmd in worktrees:
            out.append(
                f"  {quote(path)} ({human(sizes.get(str(path)))}): {reason} — {cmd}"
            )
    if not show_all:
        out.append("(top five by claimable size; --all for every bucket)")
    return "\n".join(out)


# --- gather ------------------------------------------------------------------


def gather(
    repo: Path, home: Path, repos: Path, run: Runner, timeout: float, show_all: bool
) -> str:
    caches = home / "Library" / "Caches"
    support = home / APP_SUPPORT
    toolchains = home / ".rustup" / "toolchains"
    wt_root = repo / ".claude" / "worktrees"
    with ThreadPoolExecutor(max_workers=16) as pool:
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
        paths = [p for p in paths if p.exists() or p.is_symlink()]
        f_du = {str(p): pool.submit(du, run, p, timeout) for p in paths}
        numbers = sorted(
            {
                int(m.group(1))
                for d in wt_dirs
                if (m := prune_worktrees.ISSUE_DIR_RE.fullmatch(d.name))
            }
        )
        f_status = pool.submit(board_status, numbers) if numbers else None
        f_pins = pool.submit(pinned_channels, repos)
        f_mtime = {str(d): pool.submit(newest_mtime, d) for d in wt_dirs}

        sizes: dict[str, int | None] = {k: f.result() for k, f in f_du.items()}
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
                    )
                )
        for c in CLAUDE_CACHES:
            p = support / "Claude" / c
            if str(p) in sizes:
                size = sizes[str(p)]
                rows.append(
                    Row(
                        f"Claude app {c}",
                        size,
                        size or 0,
                        "all",
                        f"quit the Claude app, then rm -rf {quote(p)}",
                    )
                )
        vm = support / "Claude" / "vm_bundles"
        if str(vm) in sizes:
            rows.append(
                Row(
                    "Cowork VM (reset it through the app)",
                    sizes[str(vm)],
                    0,
                    "unverified",
                    "",
                )
            )
        for a in REPORT_ONLY_APPS:
            if str(support / a) in sizes:
                rows.append(
                    Row(f"{a} app data", sizes[str(support / a)], 0, "unverified", "")
                )
        _, out = f_caches.result()
        rows += cache_rows(
            du_lines(out), caches, {k: v for k, v in sizes.items() if v is not None}
        )
        rc, out = f_docker.result()
        if rc == 0:
            rows += docker_rows(out)
        if (brew := brew_row(*f_brew.result())) is not None:
            rows.append(brew)
        pins = f_pins.result()
        default = read_default(home / ".rustup" / "settings.toml")
        rustup, rustup_lines = rustup_report(
            toolchains,
            {n: sizes.get(str(toolchains / n)) for n in names},
            pins,
            default,
        )
        if rustup is not None:
            rows.append(rustup)

        rc, porcelain = f_wt.result()
        entries = (
            [
                t["path"]
                for t in prune_worktrees.parse_worktrees(porcelain)
                if str(Path(t["path"]).parent) == str(wt_root)
            ]
            if rc == 0
            else []
        )
        status = None
        if f_status is not None:
            try:
                status = f_status.result(timeout=timeout)
            except Exception:  # noqa: BLE001 — a slow board read is "unknown"
                status = None
        mtimes = {k: f.result() for k, f in f_mtime.items()}
        suspects = suspect_worktrees(
            wt_dirs, entries, status, lambda d: mtimes.get(str(d), 0.0), time.time()
        )
        if suspects:
            for path, _, _ in suspects:
                if str(path) not in sizes and path.exists():
                    sizes[str(path)] = du(run, path, timeout)
            total = sum(sizes.get(str(p)) or 0 for p, _, _ in suspects)
            rows.append(
                Row("Worktrees", total, total, "the suspect ones", "per entry, below")
            )
    snaps = snapshot_count(f_tm.result()[1]) if f_tm.result()[0] == 0 else 0
    volume = (
        "/System/Volumes/Data" if os.path.isdir("/System/Volumes/Data") else str(home)
    )
    return render(
        headline(volume, snaps), rows, rustup_lines, suspects, sizes, show_all
    )


def read_default(settings: Path) -> str | None:
    try:
        m = DEFAULT_RE.search(settings.read_text())
    except OSError:
        return None
    return m.group(1) if m else None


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
    ap.add_argument("--all", action="store_true", help="every bucket over the floor")
    args = ap.parse_args(argv)
    repo = Path(args.repo).resolve()
    repos = Path(args.repos_dir).resolve() if args.repos_dir else repo.parent
    print(gather(repo, Path.home(), repos, real_run, args.timeout, args.all))
    return 0


def main() -> int:
    return run_cli(sys.argv[1:])


if __name__ == "__main__":
    sys.exit(main())
