#!/usr/bin/env python3
"""``session_metrics.py digest`` — the daily telemetry check-in.

One deterministic digest over every transcript the fleet produced since the
last one, every verb and substrate, written by the startup pass in its own
process; no model reads a transcript to make it. It enumerates every
transcript under the base checkout's and its worktrees' project slugs modified
since the window opened (see :func:`window_start`), runs the per-session
aggregation of ``session_metrics.py`` on each, and writes one untracked
Markdown file, ``<base>/.claude/session-metrics/digest-<YYYY-MM-DD>.md``, with
a JSON twin beside it that the allowlist-refresh mining reads.

**The day header leads with rate calibration** — how the configured rates
(``models.rates``) matched the bill on the last settled day, from the
reconcile and ``rates`` reads startup already makes and hands in as
``--calibration``, one line per configured rate, a rate past
:data:`RATE_TOLERANCE` flagged. The true-up record (``true_up.py``) adds the
drift range over its last seven settled days (a flag held on consecutive days
flagged), each configured model's standing, and the rates line to paste for a
model unrated or missed; an absent record reads "no record". Then the
window's figures — sessions, dollars per substrate and per model, the
sub-agent share, the cost of re-warming caches across days — each beside its
rolling :data:`MEDIAN_WINDOW`-digest median, so a day that ballooned is a
flagged line. The medians come from ``history.jsonl`` beside the digests,
which the purge's age rule does not touch.

**One block per session**: verb and issue (the worktree tag, or a base-repo
verb's bootstrap prompt, as ``fleet_cost.py`` attributes), substrate, the
window's per-UTC-day slices beside the cumulative figure, the exit-time
estimate beside it when the launcher left one, the per-model rollup with each
sub-agent's model on its own line, the top sinks and largest results,
resident-prose share, hardening candidates with their cost kind, the private
cargo target directory the session pointed cargo at (``dropset-<issue>``, a
flagged line too: the directory exists only because the pool misbehaved, so
each one is evidence for its race, kept here after ``close_session.py``
deletes the directory), the session's own ``Session account`` block lifted
verbatim (or "no account"), and a ``live`` flag on a session still running —
it is digested again next day.

**A session spanning days** appears in each day's digest with that window's
slice: only records stamped in the window ``[since, until)`` are sliced, and
each window opens where the last digest's closed, so two digests never count
one message twice. The first request of each later UTC day
re-writes the whole cached prefix, and that cache-write cost is its own line.

**Claude subscription sessions are priced at Bedrock rates**, labelled "at
Bedrock rates, not billed" (``session_metrics.NOT_BILLED``); the subscription
is those rates subsidized, so the figure says what the work would have cost.

**The CI section** (``--ci``, which startup passes) is the merge queue over
the same window, from ``ci_metrics.py``'s day mode: critical paths against the
prior week's median, per-job growth, the entries not all-green, and waiting
apart from running. When GitHub cannot be read the section says so and the
digest still writes; a flagged CI line joins the header's flagged list.

**The wait section** follows it (``wait_ledger.py``): the day's ranked wait
dimensions in hours, fleet build wait by target, CI wait, the fleet log's
queue profile by hour, and the launch records' figures (``sessions/<id>.load``)
— then the ranked causes written for the fold auditor, each with its hours,
its median per session and a ``wait:<dimension>:<cause>`` fingerprint.

**The flows section** follows (``flow_shapes.py``): the day's sessions ranked
together for repeated runs of judgment-free turns, by the prefix replay one
tool run would save, each with a ``flow:<first>-to-<last>-<n>-<hash>``
fingerprint —
the fold auditor's answer to which turns could have been eliminated. The top
few by default, every shape with ``--flows-full``.

**The permission-denials section** follows (``permission_denials.py``): one
line per UTC day counting the permission-mode denials by denied tool, naming
an owed attended probe (a flagged line too) when a review tool was denied;
the per-session rows with ``--denials-full``.

**The operator-asks section** follows (``operator_asks.py``): the review
run's integrity asks, their shapes ranked over the window and the last
digests (the asks ride ``history.jsonl``), a lever marked past the dev
config's ``asks.*`` knobs; a hit run with no matched ask is a flagged line.

Stdout is one JSON line — sessions, dollars, flagged lines, digest path — the
line startup's ``digest`` step reports. Stdlib only; a Python skill-tool under
``.claude/tools/``, deliberately not a Cargo workspace member. Tests live in
``tests/test_session_digest.py``.
"""

from __future__ import annotations

import argparse
import datetime
import json
import re
import statistics
import subprocess
import sys
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

import cargo_lanes
import ci_metrics
import ci_verdicts
import dev_config
import digest_cycling
import digest_boot
import digest_questions
import digest_tables
import fleet_cost
import flow_shapes
import gate_tuning
import instruction_load
import machine_load
import operator_asks
import permission_denials
import session_metrics as sm
import time_by_cause
import true_up
import wait_ledger

# Relative to the base checkout, git-ignored with the rest of `.claude/`
# machine state. The purge prunes `digest-*` files here on the transcripts' age
# rule; `history.jsonl` is not one, so the medians outlive the files.
DIGEST_DIR = Path(".claude") / "session-metrics"
HISTORY_NAME = "history.jsonl"
DIGEST_GLOB = "digest-*.json"
# The CI section's per-run job cache (`ci_metrics.py --cache-dir`), so each
# digest's baseline re-reads only the runs since the last digest.
CI_CACHE_NAME = "ci-cache"
# How long the CI job reads may run, inside startup's TIMEOUT_DIGEST (600s)
# with the transcript walk's minute to spare. A cold cache past it is one
# "unavailable" digest; the reads it made stay cached for the next.
CI_BUDGET_SECONDS = 300
# Where the launcher epilogue leaves a session's exit-time estimate
# (`session_metrics.py --estimate-out`): one `<session-id>.estimate` beside the
# session's substrate record, a JSON object whose `cost_usd` is the figure, or
# null when the session could not be priced.
ESTIMATE_DIR = sm.SUBSTRATE_DIR / "sessions"
ESTIMATE_SUFFIX = ".estimate"

# How many earlier digests a header figure's median spans, how many it needs
# before a figure can be judged, and how far above the median flags it.
MEDIAN_WINDOW = 7
MEDIAN_MIN_POINTS = 3
BALLOON_FACTOR = 2.0
HISTORY_KEEP = 30

# A configured rate whose priced-against-billed drift on the settled day exceeds this
# is flagged. A verified row reproduces its bill to the cent, so one percent is
# already a row that needs re-seeding, not rounding.
RATE_TOLERANCE = 0.01

# A transcript written this recently is a session still running.
LIVE_SECONDS = 3600
# How far before now a window closes. Transcripts are appended a record at a
# time while the fleet runs, so the newest minutes are left to the next digest.
UNTIL_MARGIN = datetime.timedelta(minutes=5)
DEFAULT_SINCE_HOURS = 24
# Rows per ranked list in a session block. The digest is read every development session,
# so a block stays a few lines; the full tables are `session_metrics.py`'s.
BLOCK_TOP_N = 3

# A finished session with no account and fewer turns than this is one row of
# the closing `## Trivial sessions` table, its block kept behind
# `--digest-full`: most such blocks read "no account" and nothing else.
TRIVIAL_TURNS = 5

# The slug segment `claude --worktree` checkouts add after the base's slug.
WORKTREE_SLUG = "--claude-worktrees-"

# The block the shared session tail writes: a heading line naming it, through
# the next heading or the end of that message's text.
ACCOUNT_HEADING_RE = re.compile(r"^\s*(?:#{1,6}\s*|\*\*)Session account\b")
NEXT_HEADING_RE = re.compile(r"^\s*#{1,6}\s")
ACCOUNT_MAX_LINES = 40

COMMAND_RE = re.compile(r"<command-name>/([\w:-]+)</command-name>|^/([\w:-]+)\b")
# The launch verbs, by the first command their bootstrap types. Only these
# name a verb: a local command (`/model`, `/clear`) or a prompt opening with an
# absolute path is not a launch. A task session's first command is the
# bootstrap skill, not the verb's name.
VERB_OF_COMMAND = {
    "init-pr": "task",
    "chore": "chore",
    "schedule": "schedule",
    "plan": "plan",
    # REMOVE-ALIAS(ENG-2989): the plan verb before its rename.
    "architect": "plan",
    "curate": "curate",
    "audit": "audit",
    # REMOVE-ALIAS(ENG-2989): the auditor's verb before its rename, so a session
    # opened before it groups with the newer ones.
    "analyze": "audit",
}
# The roles a session record names (the verbs above, bootstrap skill aside).
ROLES = frozenset(VERB_OF_COMMAND.values())
# The roles launched on an issue, which carry a kind in their record.
ISSUE_ROLES = frozenset({"task", "plan", "chore"})
# An issue session is Claude work or product work by its launch's recorded flag
# (`<n>.claude`, beside the substrate marker); a launch with no flag has no kind.
KIND_CLAUDE = "claude"
KIND_PRODUCT = "product"
# The manifest kinds whose value the digest records once a day, so a change
# shows as two days' values differing.
KNOB_KINDS = (dev_config.KNOB, dev_config.TOGGLE)
# Records the harness writes around a local command; never the bootstrap.
LOCAL_COMMAND_MARKERS = ("<local-command-stdout>", "<local-command-caveat>")


# --------------------------------------------------------------------------- #
# Discovery and the per-transcript scan.
# --------------------------------------------------------------------------- #


def discover(projects: Path, base: Path, since_ts: float) -> list[Path]:
    """Transcripts of the base checkout and its worktrees written since
    ``since_ts``, oldest first. Slugs are matched exactly or by the worktree
    segment, never by bare prefix, which would catch a sibling repo
    (``dropset-beta``).

    One file per inode: ``resolve_session.adopt_session`` hard-links a
    base-filed transcript under its worktree's slug, so one session can sit
    under two names, and digesting both would double its row and its dollars.
    The worktree-slug name is the one kept, the one later resumes read."""
    slug = sm.slugify(base)
    found: dict[tuple[int, int], tuple[float, Path]] = {}
    if not projects.is_dir():
        return []
    for project in projects.iterdir():
        name = project.name
        if not project.is_dir() or not (
            name == slug or name.startswith(slug + WORKTREE_SLUG)
        ):
            continue
        for transcript in project.glob("*.jsonl"):
            try:
                st = transcript.stat()
            except OSError:
                continue
            if st.st_mtime < since_ts:
                continue
            key = (st.st_dev, st.st_ino)
            if key not in found or name != slug:
                found[key] = (st.st_mtime, transcript)
    return [p for _, p in sorted(found.values())]


@dataclass
class Head:
    """What a transcript says about itself beyond its tokens."""

    cwd: str | None = None
    verb: str | None = None
    issue: str | None = None
    account: list[str] | None = None
    # The private cargo target directory (`dropset-<issue>`) the session's
    # shell pointed cargo at, if any.
    private_target: str | None = None


# A shell command pointing cargo at a directory: the variable (exported or
# prefixed) or the flag, the path quoted or bare. Each must start a shell word,
# so a quoted mention (a search pattern, a message) is not a build.
TARGET_DIR_RE = re.compile(
    r"""(?:^|[\s;&|])(?:CARGO_BUILD_BUILD_DIR=|CARGO_TARGET_DIR=|"""
    r"""--target-dir[=\s]+)["']?([^\s"';&|]+)"""
)
# A command that builds: one of these as a word of its own.
BUILDER_RE = re.compile(r"(?:^|[\s;&|/])(?:cargo|make|anchor)(?:\s|$)")


def private_target_of(command: str) -> str | None:
    """The private target directory (``cargo_lanes.private_number``'s name) a
    shell command builds into, or None for a lane, a worktree's own
    ``target/``, no target directory at all, or a command that runs no
    ``cargo`` / ``make`` / ``anchor`` (one that only names the path)."""
    if not BUILDER_RE.search(command):
        return None
    for match in TARGET_DIR_RE.finditer(command):
        name = Path(match.group(1).rstrip("/")).name
        if cargo_lanes.private_number(name) is not None:
            return name
    return None


def _bash_commands(rec: dict):
    content = (rec.get("message") or {}).get("content")
    for part in content if isinstance(content, list) else []:
        if (
            isinstance(part, dict)
            and part.get("type") == "tool_use"
            and part.get("name") == "Bash"
            and isinstance((part.get("input") or {}).get("command"), str)
        ):
            yield part["input"]["command"]


def account_block(text: str) -> list[str] | None:
    """The ``Session account`` block in one message's text, verbatim."""
    lines = text.splitlines()
    for i, line in enumerate(lines):
        if not ACCOUNT_HEADING_RE.match(line):
            continue
        block = [line]
        for following in lines[i + 1 :]:
            if NEXT_HEADING_RE.match(following):
                break
            block.append(following)
        while block and not block[-1].strip():
            block.pop()
        return block[:ACCOUNT_MAX_LINES]
    return None


def _assistant_text(rec: dict) -> str:
    content = (rec.get("message") or {}).get("content")
    if isinstance(content, str):
        return content
    if not isinstance(content, list):
        return ""
    return "\n".join(
        part["text"]
        for part in content
        if isinstance(part, dict)
        and part.get("type") == "text"
        and isinstance(part.get("text"), str)
    )


def scan_head(path: Path) -> Head:
    """The working directory, the launch verb and issue from the first user
    records, and the LAST session account the transcript carries."""
    head = Head()
    users = 0
    for line in sm._read_lines(path):
        try:
            rec = json.loads(line)
        except ValueError:
            continue
        if not isinstance(rec, dict):
            continue
        if head.cwd is None and isinstance(rec.get("cwd"), str) and rec["cwd"].strip():
            head.cwd = rec["cwd"].strip()
        kind = rec.get("type")
        if kind == "user" and users < fleet_cost.HEAD_USER_RECORDS:
            text = fleet_cost._prompt_text(rec).strip()
            # A meta, caveat or local-command record is harness chrome: it
            # neither names the launch nor spends the head budget, so a resumed
            # session opening with `/model` still reaches its bootstrap.
            if (
                not text
                or rec.get("isMeta")
                or any(m in text for m in LOCAL_COMMAND_MARKERS)
            ):
                continue
            match = COMMAND_RE.search(text)
            command = (match.group(1) or match.group(2)) if match else None
            # The scheduler's verb before its rename (`/plan`) groups with the
            # newer ones only for a transcript dated before the cut-off.
            stamp = rec.get("timestamp")
            old_plan = command == "plan" and fleet_cost.plan_is_scheduler(
                stamp if isinstance(stamp, str) else None
            )
            if (
                command
                and command not in VERB_OF_COMMAND
                and not old_plan
                and match.group(1)
            ):
                continue
            users += 1
            head.issue = head.issue or fleet_cost.issue_of_prompt(text)
            if head.verb is None and old_plan:
                head.verb = "schedule"
            elif head.verb is None and command in VERB_OF_COMMAND:
                head.verb = VERB_OF_COMMAND[command]
        elif kind == "assistant":
            if head.private_target is None:
                for command in _bash_commands(rec):
                    head.private_target = private_target_of(command)
                    if head.private_target:
                        break
            text = _assistant_text(rec)
            if "Session account" in text:
                block = account_block(text)
                if block:
                    head.account = block
    return head


def is_live(path: Path, cwd: str | None, base: Path, now_ts: float) -> bool:
    """Written in the last hour, or its worktree is locked."""
    try:
        if now_ts - path.stat().st_mtime < LIVE_SECONDS:
            return True
    except OSError:
        return False
    tag = sm.tag_from_cwd(cwd)
    return bool(tag) and (base / ".git" / "worktrees" / tag / "locked").exists()


def read_estimate(base: Path, session_id: str) -> float | None:
    try:
        path = base / ESTIMATE_DIR / f"{session_id}{ESTIMATE_SUFFIX}"
        return float(json.loads(path.read_text(encoding="utf-8"))["cost_usd"])
    except (OSError, ValueError, KeyError, TypeError):
        return None


def _marker_line(path: Path) -> str | None:
    """A marker file's first line, or None when absent, unreadable or empty."""
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except (OSError, ValueError):
        return None
    return lines[0].strip() or None if lines else None


def read_launch(base: Path, issue: str | None) -> dict:
    """What the launch recorded for an issue beside its substrate marker, all
    from the launcher's own records (no board read): the Claude flag as a
    ``kind``, the launch ``tier`` (``<n>.task-tier``, else the chore or
    plan ``<n>.tier``) and the filed ``estimate`` in changed lines
    (``<n>.estimate``, from the verb check's print). Each is ``None`` when the
    launch predates its record."""
    match = re.fullmatch(r"ENG-(\d+)", issue or "")
    launch: dict = {"kind": None, "tier": None, "estimate": None}
    if not match:
        return launch
    root = base / sm.SUBSTRATE_DIR
    number = match.group(1)
    flag = _marker_line(root / f"{number}.claude")
    launch["kind"] = {"yes": KIND_CLAUDE, "no": KIND_PRODUCT}.get(flag or "")
    launch["tier"] = _marker_line(root / f"{number}.task-tier") or _marker_line(
        root / f"{number}.tier"
    )
    estimate = _marker_line(root / f"{number}.estimate")
    launch["estimate"] = int(estimate) if estimate and estimate.isdigit() else None
    return launch


def knob_keys(manifest: Path | None = None) -> tuple[str, ...]:
    """Every manifest row of a kind in :data:`KNOB_KINDS`, read from the
    manifest and never from a second list; empty when it cannot be read."""
    try:
        rows = dev_config.load_manifest(manifest or dev_config.default_manifest())
    except dev_config.DevConfigError:
        return ()
    return tuple(key for key, row in rows.items() if row.kind in KNOB_KINDS)


def knob_values(read=None, keys: tuple[str, ...] | None = None) -> dict:
    """The value in force of each knob or toggle manifest key (:func:`knob_keys`
    unless ``keys`` is given), a missing key as its manifest default; ``None``
    for a key the manifest does not (yet) know or a config that cannot be
    read."""
    values: dict = {}
    for key in knob_keys() if keys is None else keys:
        try:
            values[key] = (read or dev_config.get)(key)
        except (dev_config.DevConfigError, KeyError, ValueError):
            values[key] = None
    return values


# --------------------------------------------------------------------------- #
# Pricing and the per-session record.
# --------------------------------------------------------------------------- #


def price(by_model: dict[str, sm.Tokens]) -> float | None:
    """Dollars at each model's Bedrock rate, or ``None`` when one is unpriced."""
    try:
        return sm.Cost.price_by_model(by_model).total()
    except sm.UnpricedModel:
        return None


def _add(total: float | None, part: float | None) -> float | None:
    return None if total is None or part is None else total + part


def price_parts(by_model: dict[str, sm.Tokens], unpriced: set[str]) -> float:
    """The priced models' dollars, each unpriced billable model added to
    ``unpriced`` instead. Summing parts, rather than refusing the whole share
    the way :func:`price` does, keeps every header total equal to the sum of
    the per-model lines; the unpriced remainder is named on its own line."""
    dollars = 0.0
    for model, tokens in by_model.items():
        if not tokens.billable():
            continue
        priced = price({model: tokens})
        if priced is None:
            unpriced.add(model)
        else:
            dollars += priced
    return dollars


@dataclass
class SessionDigest:
    session_id: str
    head: Head
    substrate: str
    live: bool
    report: dict
    estimate: float | None
    # day -> {"dollars", "subagents", "rewarm", "turns"}, the window only,
    # priced models only (see `price_parts`).
    days: dict[str, dict] = field(default_factory=dict)
    # model -> dollars over the window, main and sub-agents together.
    window_models: dict[str, float] = field(default_factory=dict)
    unpriced: set[str] = field(default_factory=set)
    # The window's permission-mode denials (`permission_denials.py`).
    denials: list = field(default_factory=list)
    # The window's integrity asks and unmatched hit runs (`operator_asks.py`).
    asks: list = field(default_factory=list)
    unmatched_asks: list = field(default_factory=list)
    # The branch's changed lines (`sm.recorded_changed_lines`: live, else the
    # record a brief left before the worktree went), or `None` without either.
    changed: int | None = None
    # `read_launch`: the launch's recorded kind, tier and filed estimate.
    launch: dict = field(default_factory=dict)

    @property
    def window_dollars(self) -> float:
        return sum(day["dollars"] for day in self.days.values())

    @property
    def cumulative(self) -> float | None:
        cost = self.report["total_cost"]
        return None if cost is None else cost.total()


def digest_session(
    path: Path, base: Path, since: str, now_ts: float, until: str | None = None
) -> SessionDigest | None:
    """One session's digest record, or ``None`` when nothing it did falls in
    the window ``[since, until)`` and it is not running."""
    session_id = path.stem
    head = scan_head(path)
    report = sm.aggregate(path, session_id, None, since, until)
    live = is_live(path, head.cwd, base, now_ts)
    if not report["days"] and not live:
        return None
    asked = operator_asks.scan(
        path, since, until, fleet_cost.issue_of(head.cwd) or head.issue or ""
    )
    out = SessionDigest(
        asks=asked.asks,
        unmatched_asks=asked.unmatched,
        session_id=session_id,
        head=head,
        substrate=report["substrate"],
        live=live,
        report=report,
        estimate=read_estimate(base, session_id),
        denials=permission_denials.scan(path, since, until),
        changed=sm.recorded_changed_lines(report.get("cwd"), session_id),
        launch=read_launch(base, fleet_cost.issue_of(head.cwd) or head.issue),
    )
    for day, day_slice in report["days"].items():
        main = price_parts(day_slice.main, out.unpriced)
        sub = price_parts(day_slice.subagents, out.unpriced)
        out.days[day] = {
            "dollars": main + sub,
            "subagents": sub,
            "rewarm": price_parts(day_slice.rewarm, out.unpriced),
            "turns": day_slice.turns,
        }
        for by_model in (day_slice.main, day_slice.subagents):
            for model, tokens in by_model.items():
                dollars = price({model: tokens}) if tokens.billable() else None
                if dollars is not None:
                    out.window_models[model] = (
                        out.window_models.get(model, 0.0) + dollars
                    )
    return out


# --------------------------------------------------------------------------- #
# The day header: figures, medians, calibration.
# --------------------------------------------------------------------------- #


def header_figures(sessions: list[SessionDigest]) -> dict:
    """The window's figures, the numbers the history records."""
    # A live session with nothing in the window is listed, not counted.
    figures: dict = {
        "sessions": sum(1 for s in sessions if s.days),
        "bedrock": 0.0,
        "subscription": 0.0,
    }
    sub = rewarm = 0.0
    rewarm_sessions = 0
    models: dict[str, float] = {}
    for s in sessions:
        key = "bedrock" if s.substrate == sm.SUBSTRATE_BEDROCK else "subscription"
        figures[key] += s.window_dollars
        sub += sum(d["subagents"] for d in s.days.values())
        spent = sum(d["rewarm"] for d in s.days.values())
        if spent:
            rewarm += spent
            rewarm_sessions += 1
        for model, dollars in s.window_models.items():
            models[model] = models.get(model, 0.0) + dollars
    figures["total"] = figures["bedrock"] + figures["subscription"]
    figures["subagent_share"] = sub / figures["total"] if figures["total"] else 0.0
    figures["rewarm"] = rewarm
    figures["rewarm_sessions"] = rewarm_sessions
    figures["models"] = dict(sorted(models.items(), key=lambda kv: -kv[1]))
    # The window's ask records: the history keeps them for the multi-digest view.
    figures["asks"] = [a.record() for s in sessions for a in s.asks]
    figures[instruction_load.HISTORY_KEY] = instruction_load.verb_medians(
        [(verb, load) for verb, _, load in load_rows(sessions)]
    )
    return figures


def load_rows(sessions: list[SessionDigest]) -> list[tuple[str, str, dict]]:
    """``(verb, short id, instruction-load dict)`` per session counted in the
    window. The figure is whole-session, so a session spanning two windows is
    counted, with its figure so far, in each."""
    rows = []
    for s in sessions:
        load = s.report.get("instruction_load")
        if s.days and load is not None:
            rows.append(
                (
                    s.head.verb or instruction_load.NO_VERB,
                    sm.short_id(s.session_id),
                    load.to_dict(),
                )
            )
    return rows


def _history_entries(directory: Path) -> list[dict]:
    try:
        lines = (directory / HISTORY_NAME).read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    entries = []
    for line in lines:
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        if isinstance(entry, dict):
            entries.append(entry)
    return entries


def read_history(directory: Path, date: str) -> list[dict]:
    """Earlier digests' figures, oldest first; a same-day rerun's own entry
    is left out so it never becomes its own baseline."""
    return [e for e in _history_entries(directory) if e.get("date") != date]


def window_start(directory: Path, date: str, given: datetime.datetime):
    """Where this digest's window opens.

    The history, not startup's stamp, is the record of what was already
    counted: the stamp stays put when a pass fails to reach the Planning
    document, and a window opened from it would re-slice the last digest's
    records. So the window opens where the last earlier digest's closed, and
    ``given`` (``--since``) only seeds the first. A rerun on a date already
    digested re-opens that date's own window, replacing it whole, so the
    earlier run's hours are never dropped. An entry whose bound does not parse
    is skipped, never the whole history: falling back to ``given`` would
    re-open the window at a stamp that can sit before the last close.
    """
    entries = _history_entries(directory)
    for same_day, key in ((True, "since"), (False, "until")):
        for entry in reversed(entries):
            if (entry.get("date") == date) != same_day:
                continue
            try:
                return _instant(entry[key])
            except (KeyError, AttributeError, TypeError, ValueError):
                continue
    return given


def last_close(directory: Path) -> datetime.datetime | None:
    """The latest digest window's close: the newest parseable ``until`` the
    history records, or ``None`` when no digest has run. A transcript written
    before it has every record digested, since windows abut; one written at or
    after it has a record no digest has read yet — the worktree prune's hold."""
    closes = []
    for entry in _history_entries(directory):
        try:
            closes.append(_instant(entry["until"]))
        except (KeyError, AttributeError, TypeError, ValueError):
            continue
    return max(closes, default=None)


def write_history(
    directory: Path, date: str, figures: dict, since: str, until: str
) -> None:
    entries = read_history(directory, date)
    entries.append({"date": date, "since": since, "until": until, **figures})
    text = "".join(json.dumps(e) + "\n" for e in entries[-HISTORY_KEEP:])
    (directory / HISTORY_NAME).write_text(text, encoding="utf-8")


def _figure(
    label: str,
    value: float,
    points: list[float],
    fmt,
    flags: list[str],
) -> str:
    """One header figure beside its rolling median, flagged past
    :data:`BALLOON_FACTOR` of it."""
    points = points[-MEDIAN_WINDOW:]
    if len(points) < MEDIAN_MIN_POINTS:
        return f"{label} {fmt(value)} (median n/a, {len(points)} earlier digest(s))"
    median = statistics.median(points)
    text = f"{label} {fmt(value)} ({len(points)}-digest median {fmt(median)})"
    if median > 0 and value > BALLOON_FACTOR * median:
        text += " FLAGGED"
        flags.append(f"{label} {fmt(value)} is over {BALLOON_FACTOR:g}x its median")
    return text


def _pct(fraction: float | None) -> str:
    return "n/a" if fraction is None else f"{fraction * 100:+.1f}%"


# `calibration_lines`' default record: not read, so no record lines at all —
# distinct from `None`, a record file that is absent.
RECORD_NOT_READ: list = []


def calibration_lines(
    calibration: dict | None,
    flags: list[str],
    record: list[dict] | None = RECORD_NOT_READ,
    through: str | None = None,
) -> list[str]:
    """The rate-calibration block: the settled day's reading, then, when the
    true-up ``record`` was read, its seven-day drift line ending at
    ``through`` (the latest settled day), each configured model's standing,
    and the rates line to paste for a model unrated or missed."""
    lines = _reading_lines(calibration, flags)
    if record is RECORD_NOT_READ:
        return lines
    text, held = true_up.drift_summary(record, through)
    if held:
        text += " FLAGGED"
        flags.append(f"true-up {text}")
    lines.append(f"- {text}")
    if record is not None:
        standings = [
            f"`{model}` {true_up.standing(record, model)}"
            for model in sm.configured_rates()
        ]
        if standings:
            lines.append(f"- rate standing: {'; '.join(standings)}")
    reading = calibration or {}
    if isinstance(reading.get("rates"), dict) and isinstance(
        reading.get("reconcile"), dict
    ):
        row = true_up.build_row(
            reading.get("day", "?"), reading["reconcile"], reading["rates"]
        )
        lines += [f"- {line}" for line in true_up.paste_lines(row)]
    return lines


def _reading_lines(calibration: dict | None, flags: list[str]) -> list[str]:
    """The rate-calibration line and one row per rate-table model."""
    if not calibration or calibration.get("error"):
        why = (calibration or {}).get("error") or "no calibration supplied"
        return [f"**Rate calibration**: no reading — {why}."]
    day = calibration.get("day", "?")
    rec = calibration.get("reconcile")
    if not isinstance(rec, dict) or rec.get("billed_matched") is None:
        return [
            f"**Rate calibration**: no reading — {day} carried no reconcile figure."
        ]
    tolerance = calibration.get("tolerance") or fleet_cost.DEFAULT_TOLERANCE
    line = (
        f"**Rate calibration** ({day}, the last settled day): "
        f"{sm.money(rec.get('metered') or 0.0)} metered, "
        f"{sm.money(rec.get('expected') or 0.0)} with the classifier, vs "
        f"{sm.money(rec['billed_matched'])} billed — drift "
        f"{_pct(rec.get('drift'))} (tolerance {tolerance:.0%})"
    )
    if rec.get("flagged"):
        line += " FLAGGED"
        flags.append(f"{day} Bedrock drift {_pct(rec.get('drift'))}")
    lines = [line]
    # The day's friction moved here from the startup reconcile line: the fold
    # is what acts on it.
    if calibration.get("friction"):
        lines.append(
            f"- friction: {fleet_cost.render_friction(calibration['friction'])}"
        )
    if calibration.get("rates_error"):
        lines.append(f"- configured rates not read — {calibration['rates_error']}")
        return lines
    checks: dict[str, dict] = {}
    unrated: list[str] = []
    rates_report = calibration.get("rates")
    services = rates_report.get("services") if isinstance(rates_report, dict) else None
    for service, entry in (services or {}).items():
        check = (entry or {}).get("check") or {}
        if check.get("model"):
            checks[check["model"]] = check
        else:
            # A billed service no configured rate bills under: exactly the
            # line-needs-adding case, so it is a flagged line, not a gap.
            unrated.append(service.removesuffix(fleet_cost.EDITION_SUFFIX))
    for model in sm.configured_rates():
        check = checks.get(model)
        if check is None:
            lines.append(f"- `{model}`: not billed on {day}")
            continue
        priced, billed = check.get("priced") or 0.0, check.get("billed") or 0.0
        row_drift = (priced - billed) / billed if billed else None
        text = (
            f"- `{model}`: priced {sm.money(priced)} vs "
            f"{sm.money(billed)} billed, drift {_pct(row_drift)}"
        )
        if check.get("matches") is None:
            text += " — not judged, an unrecognized usage type billed; FLAGGED"
            flags.append(f"configured rate {model} could not be judged on {day}")
        elif check.get("matches") is False and (
            row_drift is None or abs(row_drift) > RATE_TOLERANCE
        ):
            text += " FLAGGED"
            flags.append(f"configured rate {model} drift {_pct(row_drift)} on {day}")
        lines.append(text)
    for service in sorted(unrated):
        lines.append(f"- {service}: billed on {day} with no configured rate — FLAGGED")
        flags.append(f"{service} billed on {day} with no configured rate")
    return lines


# --------------------------------------------------------------------------- #
# Rendering.
# --------------------------------------------------------------------------- #


def _dollars(value: float | None, subscription: bool) -> str:
    if value is None:
        return "unpriced"
    return sm.money(value) + (f" ({sm.NOT_BILLED})" if subscription else "")


def session_block(s: SessionDigest) -> list[str]:
    subscription = s.substrate != sm.SUBSTRATE_BEDROCK
    report = s.report
    totals: sm.Totals = report["totals"]
    issue = fleet_cost.issue_of(s.head.cwd) or s.head.issue or fleet_cost.NO_ISSUE
    title = f"### {issue} · {s.head.verb or 'no verb'} · {s.substrate} · `{sm.short_id(s.session_id)}`"
    if s.live:
        title += " · live"
    lines = [title, ""]
    # With no rated model the session's figures are withheld by name, never a
    # rated-only zero; a partial session's exclusion is named on Cumulative.
    unrated = report["unpriced_models"]
    none_rated = s.cumulative is None and bool(unrated)
    for day, d in s.days.items():
        figure = (
            sm.withheld(unrated) if none_rated else _dollars(d["dollars"], subscription)
        )
        text = f"- {day}: {figure}, {d['turns']} turn(s)"
        if d["rewarm"] and not none_rated:
            text += f"; cache re-warm {sm.money(d['rewarm'])}"
        lines.append(text)
    if none_rated:
        cumulative = sm.withheld(unrated)
    else:
        cumulative = _dollars(s.cumulative, subscription)
        if unrated:
            cumulative += f", {sm.excluding(unrated)}"
    lines.append(
        f"- **Cumulative**: {cumulative}, {totals.turns} turn(s), "
        f"peak prefix {sm.human(totals.prefix_max)}"
    )
    # The brief's fifth line, then its third, so the fold can test cost
    # against rebases and changed lines across sessions.
    lines.append(
        f"- **Final prefix**: {sm.kilo(totals.prefix_last)} · "
        f"**Output**: {sm.kilo(totals.output)}"
    )
    build = sm.build_line(sm.rebase_count(report), s.changed)
    if build:
        lines.append(f"- **Build**: {build}")
    if s.estimate is None:
        lines.append("- **Exit estimate**: none recorded")
    else:
        drift = (
            None
            if s.cumulative is None or not s.cumulative
            else (s.estimate - s.cumulative) / s.cumulative
        )
        lines.append(
            f"- **Exit estimate**: {sm.money(s.estimate)} vs "
            f"{_dollars(s.cumulative, False)} here, drift {_pct(drift)}"
        )
    models = [
        f"  - main `{model}` {_dollars(price({model: tokens}), False)}"
        for model, tokens in sorted(totals.by_model.items())
        if tokens.billable()
    ]
    # Sub-agents grouped by the model each billed on, its own line per model:
    # a fan-out of fourteen lanes is one line, and a lane left on a stale model
    # still stands out as a line of its own.
    lanes: dict[str, list[sm.Tokens]] = {}
    agents: dict[str, set[str]] = {}
    for agent in report["subagents"]:
        for model, tokens in agent.by_model.items():
            if tokens.billable():
                lanes.setdefault(model, []).append(tokens)
                agents.setdefault(model, set()).add(agent.agent)
    for model in sorted(lanes):
        dollars: float | None = 0.0
        for tokens in lanes[model]:
            dollars = _add(dollars, price({model: tokens}))
        models.append(
            f"  - sub-agents `{model}` ×{len(agents[model])} {_dollars(dollars, False)}"
        )
    if models:
        lines.append("- **Models** (whole session):")
        lines += models
    tools = report["tools"][:BLOCK_TOP_N]
    if tools:
        lines.append(
            "- **Top sinks**: "
            + ", ".join(
                f"{t.name} ≈{sm.human(t.result_bytes // sm.BYTES_PER_TOKEN)} "
                f"({t.calls} call(s))"
                for t in tools
            )
        )
    sinks = report["top_sinks"][:BLOCK_TOP_N]
    if sinks:
        lines.append(
            "- **Largest results**: "
            + ", ".join(
                f"≈{sm.human(r.bytes // sm.BYTES_PER_TOKEN)} {r.name}"
                + (f" `{r.label}`" if r.label else "")
                for r in sinks
            )
        )
    load = report.get("instruction_load")
    if load is not None:
        lines.append(f"- **Instruction load**: {load.summary()}")
    resident: sm.ResidentProse = report["resident_prose"]
    if resident.token_turns:
        lines.append(
            f"- **Resident prose**: {resident.share * 100:.0f}% of all input"
            + (" — a lever" if resident.is_lever() else "")
        )
    candidates = report["hardening_candidates"][:BLOCK_TOP_N]
    if candidates:
        lines.append(
            "- **Hardening**: "
            + ", ".join(
                f"`{c.signature}` ({c.cost_kind()}, {c.count} call(s))"
                for c in candidates
            )
        )
    if s.head.private_target:
        lines.append(
            f"- **Private target dir**: `{s.head.private_target}` — the cargo "
            "pool misbehaved; evidence for its race"
        )
    if s.head.account:
        lines.append("- **Session account**:")
        lines.append("")
        lines.extend(f"> {ln}" if ln.strip() else ">" for ln in s.head.account)
    else:
        lines.append("- **Session account**: no account")
    lines.append("")
    return lines


def is_trivial(s: SessionDigest) -> bool:
    """A finished session under :data:`TRIVIAL_TURNS` turns whose block
    carries nothing the fold reads — no account, hardening candidate or
    resident-prose lever — collapses to one row of the closing table. A
    private target dir is cargo-pool evidence, so that block always stays."""
    return (
        not s.live
        and not s.head.account
        and not s.head.private_target
        and not s.report["hardening_candidates"]
        and not s.report["resident_prose"].is_lever()
        and s.report["totals"].turns < TRIVIAL_TURNS
    )


def trivial_section(sessions: list[SessionDigest]) -> list[str]:
    """The closing ``## Trivial sessions`` table: issue, verb, cost, turns."""
    lines = [
        "## Trivial sessions",
        "",
        f"_Under {TRIVIAL_TURNS} turns, nothing for the fold; "
        "full blocks: `--digest-full`._",
        "",
        "| Issue | Verb | Cost | Turns |",
        "| --- | --- | --- | --- |",
    ]
    for s in sessions:
        unrated = s.report["unpriced_models"]
        if s.cumulative is None and unrated:
            cost = sm.withheld(unrated)
        else:
            # As the block's Cumulative line: a partial rating says so.
            cost = _dollars(s.cumulative, s.substrate != sm.SUBSTRATE_BEDROCK)
            if unrated:
                cost += f", {sm.excluding(unrated)}"
        lines.append(
            f"| {_label(s)} | {s.head.verb or 'no verb'} | {cost} | "
            f"{s.report['totals'].turns} |"
        )
    lines.append("")
    return lines


def render(
    date: str,
    since: str,
    sessions: list[SessionDigest],
    figures: dict,
    history: list[dict],
    calibration: dict | None,
    ci: dict | None = None,
    wait: list[str] | None = None,
    flows: list[str] | None = None,
    denials_full: bool = False,
    record: list[dict] | None = RECORD_NOT_READ,
    digest_full: bool = False,
    gate: list[str] | None = None,
    tables: list[str] | None = None,
    questions: list[str] | None = None,
) -> tuple[str, list[str]]:
    """The digest's Markdown and its flagged lines; ``ci`` is the
    :func:`ci_report` (``None`` when not requested), ``wait`` the
    :func:`wait_ledger.digest_section` lines and ``flows`` the
    :func:`flow_shapes.digest_section` lines; ``denials_full`` adds the
    per-session denial rows; ``record`` is the true-up record's rows;
    ``digest_full`` keeps a full block for every :func:`is_trivial`
    session instead of the closing table; ``gate`` is the
    :func:`gate_tuning.block` lines; ``tables`` the role-and-model day tables
    and the rollup (:mod:`digest_tables`); ``questions`` the daily questions'
    lines (:mod:`digest_questions`)."""
    flags: list[str] = []
    out = [f"# Session digest — {date}", ""]
    defects = compaction_lines(sessions)
    if defects:
        out += [*defects, ""]
        flags += [d.replace("**Defect**: ", "") for d in defects]
    # The latest settled day: a complete UTC day at least two days old.
    settled = (
        datetime.date.fromisoformat(date) - datetime.timedelta(days=2)
    ).isoformat()
    out += calibration_lines(calibration, flags, record, settled)
    out.append("")

    def points(key: str, retired: str | None = None) -> list[float]:
        # A row written before a key's rename carries it under the retired name.
        values = (e.get(key, e.get(retired)) for e in history)
        return [float(v) for v in values if isinstance(v, (int, float))]

    def model_points(model: str) -> list[float]:
        return [
            float((e.get("models") or {}).get(model, 0.0))
            for e in history
            if isinstance(e.get("models"), dict)
        ]

    out.append(
        f"**Window**: since {since}Z (UTC), {figures['sessions']} session(s) "
        f"digested, {sum(s.live for s in sessions)} live"
    )
    out.append(
        "- "
        + _figure("Bedrock", figures["bedrock"], points("bedrock"), sm.money, flags)
    )
    out.append(
        "- "
        + _figure(
            "Subscription",
            figures["subscription"],
            points("subscription", "seat"),
            sm.money,
            flags,
        )
        + f" — {sm.NOT_BILLED}"
    )
    out.append(
        "- "
        + _figure(
            "Sub-agent share",
            figures["subagent_share"],
            points("subagent_share"),
            lambda v: f"{v * 100:.0f}%",
            flags,
        )
    )
    for model, dollars in figures["models"].items():
        out.append(
            "- " + _figure(f"`{model}`", dollars, model_points(model), sm.money, flags)
        )
    out.append(
        "- "
        + _figure(
            "Cache re-warm across days",
            figures["rewarm"],
            points("rewarm"),
            sm.money,
            flags,
        )
        + f" over {figures['rewarm_sessions']} session(s)"
    )
    unpriced = sorted({m for s in sessions for m in s.unpriced})
    if unpriced:
        names = ", ".join(f"`{m}`" for m in unpriced)
        out.append(f"- **Unpriced**: {names} — their tokens are in no figure above")
        flags.append(f"unpriced model(s) {', '.join(unpriced)}")
    for s in sessions:
        if s.head.private_target:
            issue = (
                fleet_cost.issue_of(s.head.cwd) or s.head.issue or fleet_cost.NO_ISSUE
            )
            flags.append(
                f"{issue} (`{sm.short_id(s.session_id)}`) built into a private "
                f"target dir `{s.head.private_target}` — cargo pool race evidence"
            )
    load_lines, load_flags = instruction_load.digest_section(
        load_rows(sessions), history
    )
    flags += load_flags
    labels = {s.session_id: _label(s) for s in sessions}
    denial_lines, denial_flags = permission_denials.digest_section(
        {s.session_id: s.denials for s in sessions},
        lambda sid: labels.get(sid, sid),
        denials_full,
    )
    flags += denial_flags
    ask_lines, ask_flags = operator_asks.digest_section(
        figures.get("asks", []),
        [e.get("asks") or [] for e in history],
        [u for s in sessions for u in s.unmatched_asks],
        operator_asks.thresholds_from_config(),
    )
    flags += ask_flags
    if ci is None:
        ci_lines = ["CI section not requested (`--ci` not passed)."]
    else:
        ci_lines, ci_flags = ci_metrics.day_lines(ci)
        flags += ci_flags
    out.append(f"- **Flagged**: {len(flags)}")
    out += [f"  - {f}" for f in flags]
    out.append("")
    out.append("## CI")
    out.append("")
    out += ci_lines
    out.append("")
    if wait is not None:
        out += ["## Wait", "", *wait, ""]
    if gate is not None:
        out += ["## Gate tuning", "", *gate, ""]
    if tables is not None:
        out += ["## Roles and models", "", *tables, ""]
    if questions is not None:
        out += ["## Daily questions", "", *questions, ""]
    if flows is not None:
        out += ["## Flows", "", *flows, ""]
    out += ["## Permission denials", "", *denial_lines, ""]
    out += ["## Operator asks", "", *ask_lines, ""]
    out += ["## Instruction load", "", *load_lines, ""]
    out.append("## Sessions")
    out.append("")
    trivial = []
    for s in sorted(sessions, key=lambda s: -(s.window_dollars or 0.0)):
        if not digest_full and is_trivial(s):
            trivial.append(s)
        else:
            out += session_block(s)
    if trivial:
        out += trivial_section(trivial)
    return "\n".join(out).rstrip("\n") + "\n", flags


def _label(s: SessionDigest) -> str:
    issue = fleet_cost.issue_of(s.head.cwd) or s.head.issue or fleet_cost.NO_ISSUE
    return f"{issue} ({sm.short_id(s.session_id)})"


def ci_report(
    since: datetime.datetime, until: datetime.datetime, cache_dir: Path
) -> dict:
    """The CI section's data over the digest's own window, or ``{"error":
    …}`` when GitHub cannot be read (no ``gh`` login, a rate limit, a hung
    read, a cold cache past :data:`CI_BUDGET_SECONDS`, a reply of an
    unexpected shape) — the digest still writes, saying so. The catch is
    deliberately whole: the section is optional and the digest is not."""
    try:
        payload = ci_metrics.fetch_day(since, until, cache_dir, CI_BUDGET_SECONDS)
        return ci_metrics.day_report(payload)
    except subprocess.CalledProcessError as exc:
        reason = (exc.stderr or "").strip().splitlines()
        return {"error": f"gh exited {exc.returncode}: {reason[0] if reason else ''}"}
    except subprocess.TimeoutExpired:
        return {"error": f"a gh read timed out after {ci_metrics.GH_TIMEOUT}s"}
    except Exception as exc:
        return {"error": f"{type(exc).__name__}: {exc}"}


def wait_section(
    base: Path,
    sessions: list[SessionDigest],
    since: str,
    until: str,
    ci: dict | None = None,
    full: bool = False,
) -> tuple[list[str], dict]:
    """The wait section over the window: every session's ledger (already
    windowed by the aggregation), the launch records beside the estimates,
    the fleet log's queue profile, and the local-versus-remote verdict pairs.
    A missing log is no samples, and a missing verdict log no pairs."""
    log = base / sm.SUBSTRATE_DIR / machine_load.SAMPLE_LOG
    try:
        log_text = log.read_text("utf-8")
    except OSError:
        log_text = ""
    verdicts = ci_verdicts.read(base / sm.SUBSTRATE_DIR / ci_verdicts.LOG, until)
    return wait_ledger.digest_section(
        [s.report.get("wait", []) for s in sessions],
        wait_ledger.read_load_records(base / ESTIMATE_DIR, since, until),
        wait_ledger.queue_profile(log_text, since, until),
        ci,
        ci_verdicts.pair(verdicts, since),
        full,
        [
            g
            for g in verdicts
            if g.get("tool") == ci_verdicts.GATE and since <= str(g.get("at", ""))
        ],
    )


def episode_records(sessions: list[SessionDigest]) -> list[list[dict]]:
    """Each session's rebase episodes as JSON records, in session order, with
    ``live`` set to the build sessions whose first-to-last stamps span the
    episode's time (itself included). A session with no stamps, or no
    episodes, adds nothing; a report from before the record holds none."""
    windows = []
    for s in sessions:
        span = s.report.get("day_span")
        if sm.tag_from_cwd(s.report.get("cwd")) and span and span.first and span.last:
            windows.append((span.first, span.last))
    out = []
    for s in sessions:
        records = []
        for ep in s.report.get("rebase_episodes") or []:
            ep.live = (
                None
                if ep.at is None
                else sum(1 for first, last in windows if first <= ep.at <= last)
            )
            records.append(ep.to_dict())
        out.append(records)
    return out


def _tokens_record(tokens: sm.Tokens) -> dict:
    return {
        "input": tokens.input,
        "output": tokens.output,
        "cache_creation": tokens.cache_creation,
        "cache_read": tokens.cache_read,
    }


def bootstrap_record(report: dict) -> dict | None:
    """The bootstrap's cost, turns and the prefix after it. ``all`` marks a
    session with no edit, board write or question: all bootstrap, flagged.
    ``None`` for a report from before the record."""
    boot = report.get("bootstrap")
    if not boot:
        return None
    totals = boot["totals"]
    return {
        "ended_by": boot["ended_by"],
        "all": boot["ended_by"] is None and totals.turns > 0,
        "turns": totals.turns,
        "cost": price(totals.by_model),
        "prefix_after": boot["prefix_after"],
        "rows": boot.get("rows"),
    }


def figures_after_bootstrap(report: dict, key: str):
    """One ``boot_figures`` value, or ``None`` unless the bootstrap ended."""
    if not (report.get("bootstrap") or {}).get("ended_by"):
        return None
    return (report.get("boot_figures") or {}).get(key)


def plan_record(report: dict) -> dict | None:
    """A plan session's rounds (turns, cost, questions, ticks and spec
    lines at each fold) and tasks filed; ``None`` with no fold output."""
    found = (report.get("boot_figures") or {}).get("plan")
    if not found:
        return None
    rounds = []
    for r in found["rounds"]:
        by_model: dict[str, sm.Tokens] = {}
        for row in r["rows"]:
            tokens = by_model.setdefault(row["model"], sm.Tokens())
            tokens.input += row["input"]
            tokens.output += row["output"]
            tokens.cache_creation += row["cache_creation"]
            tokens.cache_read += row["cache_read"]
        rounds.append(
            {
                "turns": r["turns"],
                "cost": price(by_model),
                "questions": r["questions"],
                "ticks": r["ticks"],
                "lines": r["lines"],
            }
        )
    return {"rounds": rounds, "tasks": found["tasks"]}


def turn_records(report: dict) -> list[dict]:
    """The turn record: one row per billed turn with its prefix, the four
    token tiers and its dollars (``None`` when its model is unpriced). Stored
    for a cycling daily role only, and never printed."""
    rows = []
    for r in report.get("turn_rows") or []:
        tokens = sm.Tokens(
            r["input"], r["output"], r["cache_creation"], r["cache_read"]
        )
        rows.append(
            {
                "prefix": r["prefix"],
                "input": r["input"],
                "output": r["output"],
                "cache_creation": r["cache_creation"],
                "cache_read": r["cache_read"],
                "cost": price({r["model"]: tokens}),
            }
        )
    return rows


def compaction_lines(sessions: list[SessionDigest]) -> list[str]:
    """A defect line per cycling daily session that auto-compacted, naming
    it; a cycling role cycles, never compacts."""
    return [
        f"**Defect**: {_label(s)} auto-compacted {s.report['compactions']} time(s); "
        "a cycling role cycles instead"
        for s in sessions
        if s.head.verb in digest_cycling.ROLES and s.report.get("compactions")
    ]


def record_kind(role: str | None, launch: dict) -> str | None:
    """The launch's Claude or product kind for a role launched on an issue
    (task, plan, chore); ``None`` for any other role."""
    return launch.get("kind") if role in ISSUE_ROLES else None


def causes_record(s: SessionDigest, tests_s: tuple[float, float]) -> dict | None:
    """The session's time by cause (``time_by_cause.session_causes``)."""
    return time_by_cause.session_causes(
        sm.wall_seconds(s.report),
        [wait_ledger.to_dict(line) for line in s.report.get("wait") or []],
        [{"seconds": e.seconds} for e in s.report.get("rebase_episodes") or []],
        tests_s,
    )


def session_record(s: SessionDigest, tests_s: tuple[float, float] = (0.0, 0.0)) -> dict:
    """What a session was doing and the model it ran on, the two keys every
    cost figure splits on: its role (a task also a Claude or product kind),
    the main loop's heaviest model with each model's tokens, the launch tier
    (kept, never a split key), turns and tokens, the filed estimate beside
    the actual changed lines, and the bootstrap."""
    totals = s.report["totals"]
    models = sm._heaviest_models(totals.by_model)
    role = s.head.verb if s.head.verb in ROLES else None
    launch = s.launch or {}
    return {
        "role": role,
        "kind": record_kind(role, launch),
        "model": models[0] if models else None,
        "models": {m: _tokens_record(totals.by_model[m]) for m in models},
        "tier": launch.get("tier"),
        "turns": totals.turns,
        **_tokens_record(totals),
        "estimate_lines": launch.get("estimate"),
        "rebases_unknown_count": s.report.get("rebases_unknown_count", 0),
        "opening_rebase_unknown": bool(s.report.get("opening_rebase_unknown")),
        "enqueues_unread": s.report.get("enqueues_unread", 0),
        "bootstrap": bootstrap_record(s.report),
        # A session whose bootstrap never ended has no "after" and no
        # bootstrap-only contents, so both stay absent.
        "bootstrap_contents": figures_after_bootstrap(s.report, "contents"),
        "bootstrap_bytes": figures_after_bootstrap(s.report, "bytes"),
        "planning_reads_after": figures_after_bootstrap(s.report, "planning_after"),
        "plan": plan_record(s.report) if role == "plan" else None,
        "turn_rows": turn_records(s.report) if role in digest_cycling.ROLES else None,
        "compactions": s.report.get("compactions", 0),
        "snoozes": s.report.get("snoozes", 0),
        "causes_s": causes_record(s, tests_s),
    }


# What an older twin lacks: the session fields `session_record` adds and the
# day's knob table.
SESSION_RECORD_FIELDS = (
    "role",
    "kind",
    "model",
    "models",
    "tier",
    "turns",
    "input",
    "output",
    "cache_creation",
    "cache_read",
    "estimate_lines",
    "rebases_unknown_count",
    "opening_rebase_unknown",
    "enqueues_unread",
    "bootstrap",
    "bootstrap_contents",
    "bootstrap_bytes",
    "planning_reads_after",
    "plan",
    "turn_rows",
    "compactions",
    "snoozes",
    "causes_s",
)


def load_twin(path: Path) -> dict:
    """A digest's JSON, with the fields a later digest added filled as
    absent (``None``; ``knobs`` empty), so a reader never branches on age.
    The reader for the later tables that consume the record; the existing
    readers use ``.get`` and already tolerate the absence."""
    twin = json.loads(path.read_text(encoding="utf-8"))
    twin.setdefault("knobs", {})
    for session in twin.get("sessions", []):
        # A twin stored before the plan role was renamed. REMOVE-ALIAS(ENG-2989)
        if session.get("role") == "architect":
            session["role"] = "plan"
        if "architect" in session:
            session["plan"] = session.pop("architect")
        for key in SESSION_RECORD_FIELDS:
            session.setdefault(key, None)
    return twin


def to_twin(
    date: str,
    since: str,
    sessions: list[SessionDigest],
    figures: dict,
    flags: list,
    ci: dict | None = None,
    wait: dict | None = None,
    knobs: dict | None = None,
    rollup: dict | None = None,
    questions: list[dict] | None = None,
    tests: dict[str, tuple[float, float]] | None = None,
) -> dict:
    """The JSON twin: what the allowlist-refresh mining and any later
    consumer read instead of re-aggregating transcripts. ``ci`` is the CI
    section's :func:`ci_metrics.day_report` (or its ``error``), the
    evidence for queue timing; ``wait`` the wait section's; ``knobs`` the
    day's dev config values (:func:`knob_values`)."""
    episodes = episode_records(sessions)
    return {
        "date": date,
        "since": since,
        "figures": figures,
        "flags": flags,
        "ci": ci,
        "wait": wait,
        "knobs": knobs if knobs is not None else {},
        "rollup": rollup,
        "questions": questions,
        "sessions": [
            {
                **session_record(s, (tests or {}).get(s.session_id, (0.0, 0.0))),
                "rebase_episodes": episodes[i],
                "session_id": s.session_id,
                "verb": s.head.verb,
                "issue": fleet_cost.issue_of(s.head.cwd) or s.head.issue,
                "substrate": s.substrate,
                "live": s.live,
                "days": s.days,
                "window_dollars": s.window_dollars,
                "cumulative_dollars": s.cumulative,
                "estimate_dollars": s.estimate,
                "private_target": s.head.private_target,
                "denials": dict(Counter(d.tool for d in s.denials)),
                "final_prefix": s.report["totals"].prefix_last,
                "output": s.report["totals"].output,
                "rebases": sm.rebase_count(s.report),
                "changed_lines": s.changed,
                "instruction_load": (
                    None
                    if s.report.get("instruction_load") is None
                    else s.report["instruction_load"].to_dict()
                ),
                "hardening_candidates": [
                    {
                        "signature": c.signature,
                        "count": c.count,
                        "cost_kind": c.cost_kind(),
                    }
                    for c in s.report["hardening_candidates"]
                ],
            }
            for i, s in enumerate(sessions)
        ],
    }


# --------------------------------------------------------------------------- #
# The CLI.
# --------------------------------------------------------------------------- #


def _instant(value: str) -> datetime.datetime:
    parsed = datetime.datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=datetime.timezone.utc)
    return parsed.astimezone(datetime.timezone.utc)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="session_metrics.py digest",
        description="Write the daily session digest; print a one-line summary.",
    )
    parser.add_argument("--base", required=True, help="the base checkout")
    parser.add_argument(
        "--since",
        help=f"ISO instant to digest from (default: {DEFAULT_SINCE_HOURS}h ago)",
    )
    parser.add_argument(
        "--calibration", help="JSON file of the settled day's reconcile and rates"
    )
    parser.add_argument(
        "--ci",
        action="store_true",
        help="add the CI section (reads GitHub through `gh`)",
    )
    parser.add_argument(
        "--cause-series",
        action="store_true",
        help="list each task session's time by cause under the table",
    )
    parser.add_argument(
        "--wait-full",
        action="store_true",
        help="list every wait cause, one-session short ones included",
    )
    parser.add_argument(
        "--flows-full",
        action="store_true",
        help=f"list every flow shape, not the top {flow_shapes.TOP_N}",
    )
    parser.add_argument(
        "--denials-full",
        action="store_true",
        help="add the per-session permission-denial rows",
    )
    parser.add_argument(
        "--digest-full",
        action="store_true",
        help="a full block for every session, trivial ones included",
    )
    parser.add_argument(
        "--tokens",
        action="store_true",
        help="add the token columns to the role-and-model tables",
    )
    parser.add_argument(
        "--rollup-days",
        type=int,
        default=digest_tables.DEFAULT_ROLLUP_DAYS,
        help="days of stored digests the rollup spans "
        f"(default: {digest_tables.DEFAULT_ROLLUP_DAYS})",
    )
    parser.add_argument("--now", help="override the current instant (testing)")
    parser.add_argument(
        "--projects", help="the Claude projects directory (default: the Claude home's)"
    )
    args = parser.parse_args(argv)

    try:
        now = (
            _instant(args.now)
            if args.now
            else datetime.datetime.now(datetime.timezone.utc)
        )
        since = (
            _instant(args.since)
            if args.since
            else now - datetime.timedelta(hours=DEFAULT_SINCE_HOURS)
        )
    except ValueError as exc:
        parser.error(f"not an ISO instant: {exc}")
    calibration = None
    if args.calibration:
        try:
            calibration = json.loads(Path(args.calibration).read_text("utf-8"))
        except (OSError, ValueError) as exc:
            calibration = {"error": f"calibration unreadable: {exc}"}
        if not isinstance(calibration, dict):
            calibration = {"error": "calibration is not a JSON object"}

    base = Path(args.base)
    projects = Path(args.projects) if args.projects else sm.claude_home() / "projects"
    date = now.date().isoformat()
    directory = base / DIGEST_DIR
    directory.mkdir(parents=True, exist_ok=True)
    since = window_start(directory, date, since)
    # Both bounds at whole seconds, as `utc_stamp` compares: a record is in
    # exactly one window, `[since, until)`. The window closes a margin before
    # now, so a live session's record stamped just before the close but
    # flushed after its file was read lands in the next window, not in none.
    since_text = since.strftime("%Y-%m-%dT%H:%M:%S")
    until_text = (now - UNTIL_MARGIN).strftime("%Y-%m-%dT%H:%M:%S")
    sessions = []
    for path in discover(projects, base, since.timestamp()):
        try:
            digest = digest_session(path, base, since_text, now.timestamp(), until_text)
        except OSError:
            continue
        if digest is not None:
            sessions.append(digest)

    figures = header_figures(sessions)
    history = read_history(directory, date)
    ci = None
    if args.ci:
        ci = ci_report(
            since.replace(microsecond=0),
            (now - UNTIL_MARGIN).replace(microsecond=0),
            directory / CI_CACHE_NAME,
        )
    knobs = knob_values()
    timed = time_by_cause.read(base / sm.SUBSTRATE_DIR / time_by_cause.LOG)
    tests = time_by_cause.tests_by_session(timed, since_text, until_text)
    day_twin = to_twin(
        date, since_text, sessions, figures, [], knobs=knobs, tests=tests
    )
    stored = digest_tables.read_digests(directory, date, args.rollup_days)
    # The rollup starts at the first digest holding episodes, today's included.
    if stored or digest_tables.has_episodes(day_twin):
        stored.append(day_twin)
    rollup = digest_tables.rollup_record(stored, args.rollup_days)
    table_lines = digest_tables.day_lines(date, day_twin["sessions"], args.tokens)
    table_lines += ["", *digest_tables.rollup_lines(rollup, args.tokens)]
    verdicts = ci_verdicts.read(base / sm.SUBSTRATE_DIR / ci_verdicts.LOG, until_text)
    trend = time_by_cause.trend_lines(
        now,
        [r for r in verdicts if r.get("tool") == ci_verdicts.GATE],
        timed,
        [
            *digest_tables.read_digests(directory, date, 2 * time_by_cause.WINDOW_DAYS),
            {"ci": ci},
        ],
    )
    table_lines += [
        "",
        *time_by_cause.table_lines(day_twin["sessions"], args.cause_series),
    ]
    if trend:
        table_lines += ["**Against last week** (median per run):", "", *trend, ""]
    table_lines += ["", *digest_boot.lines(stored, args.rollup_days)]
    rollup["boot"] = digest_boot.record(stored)
    verdict_records = ci_verdicts.read(
        base / sm.SUBSTRATE_DIR / ci_verdicts.LOG, until_text
    )
    ctx = digest_questions.context_of(
        stored,
        knobs,
        gate_tuning.window_gates(verdict_records, now),
        digest_questions.physical_gib(),
    )
    for role, key in digest_cycling.KEYS.items():
        table_lines += [
            "",
            *digest_cycling.lines(
                role,
                ctx.sessions,
                args.rollup_days,
                digest_questions._int(knobs.get(key)),
                digest_questions._int(knobs.get(digest_cycling.TURN_KEYS[role])),
            ),
        ]
    found = digest_questions.answers(ctx)
    wait_lines, wait_twin = wait_section(
        base, sessions, since_text, until_text, ci, args.wait_full
    )
    flow_lines = flow_shapes.digest_section(
        [s.report.get("flow_runs", []) for s in sessions],
        None if args.flows_full else flow_shapes.TOP_N,
    )
    text, flags = render(
        date,
        since_text,
        sessions,
        figures,
        history,
        calibration,
        ci,
        wait_lines,
        flow_lines,
        args.denials_full,
        true_up.read(true_up.record_path(base)),
        args.digest_full,
        gate=gate_tuning.block(verdict_records, now),
        tables=table_lines,
        questions=digest_questions.lines(found),
    )
    md_path = directory / f"digest-{date}.md"
    md_path.write_text(text, encoding="utf-8")
    twin = to_twin(
        date,
        since_text,
        sessions,
        figures,
        flags,
        ci,
        wait_twin,
        knobs,
        rollup,
        digest_questions.record(found),
        tests,
    )
    (directory / f"digest-{date}.json").write_text(
        json.dumps(twin, indent=2), encoding="utf-8"
    )
    write_history(directory, date, figures, since_text, until_text)
    print(
        json.dumps(
            {
                "sessions": figures["sessions"],
                "dollars": round(figures["total"], 2),
                "bedrock": round(figures["bedrock"], 2),
                "subscription": round(figures["subscription"], 2),
                "flagged": len(flags),
                "path": str(md_path),
            }
        )
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
