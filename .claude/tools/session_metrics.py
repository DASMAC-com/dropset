#!/usr/bin/env python3
"""``session-metrics`` (`.claude/tools/session_metrics.py`) — account for where
a Claude Code session spent its tokens. The ``session-metrics`` skill, every
session's closing tail, prints only ``--brief``; the full report is for mining
a session by hand, and the daily digest carries it to the fold auditor.

Given a ``--session-id`` (default ``$CLAUDE_SESSION_ID``, else the one
transcript the cwd's project wrote in the last few minutes, refused when that
is ambiguous or absent: :func:`resolve_session_id`), the tool resolves the session's on-disk transcript itself, reads it (and its sub-agent transcripts) in its **own** process — so the
multi-megabyte file never enters the model's context — and prints a compact,
ranked summary: what the session cost, session-wide token totals, how far its
replayed prefix grew, how much of that prefix was resident instruction prose (see
:class:`ResidentLine`), a cache-hit rate and cold reloads (see
:class:`ColdReloads`), its rebases and day span with the spend
after each (see :class:`Friction`), its wait ledger (``wait_ledger.py``: the
pool lock, CI, the verify race, the operator, idle and sub-agent wall clock,
largest first), the tools whose results cost the most,
the single largest results, a per-sub-agent rollup, and the repeated command
shapes that are candidates to harden into a tool. Pass ``--json`` for the same
data as JSON. The sub-agent rollup sums per-turn input, which runs roughly an
order of magnitude above the Agent tool's ``subagent_tokens`` for the same
agent, since its context is re-sent every turn; never compare the two.

``--brief`` prints the session metrics block (:func:`to_brief`), one layout
wherever it prints — the closing message and the launcher's exit print alike:
a pure table, one figure per row (``docs/conventions/context-economy.md`` →
"The session metrics block"). A model excluded for want of a
``models.rates`` entry, :data:`RATES_KEY`, is named on the cost row. The
brief labels no rate. Its top line is set off as a bold header and the rest prints plain: on a terminal in ANSI bold
(:func:`brief_for_terminal`), otherwise as markdown, a bold line over a
``text`` fence (:func:`brief_for_markdown`). ``--cost-line``
prints the block a close appends to the issue (:func:`cost_line`): a
``**Cost actual**:`` headline over a list, the last row a worktree branch's
changed lines. ``close_session.py --session-id`` writes it itself. Peak
prefix is the full report's alone: it is right only while the cache is warm.

**Dollars lead, on both substrates.** A Bedrock worker session is metered per
token, so its headline is a dollar figure computed from its own transcript at
the configured rates, with the prefix growth beside it — together they make the
quadratic visible, since every turn replays the whole prefix and a session's
bill is roughly its average prefix times its turn count. A **subscription** session
bills against the Claude subscription, which is in effect Bedrock-rate usage
heavily subsidized, so it is priced at the same rates and labelled **at
Bedrock rates, not billed**: the operator still sees what the session would
have cost, and the label keeps the figure from being read as a bill line.
:func:`resolve_substrate` decides which label applies, from the marker a
launch writes, and fails toward the subscription — the daily reconciliation sums Bedrock
sessions only (``fleet_cost.py``), so a misread substrate can only drop a
figure out of that total, never add a charge the bill never made.

The ``digest`` subcommand (``session_digest.py``) runs this aggregation over
every session since the last startup pass and writes the daily telemetry
digest; see that module.

Per-session cost comes from the transcript rather than from AWS on purpose: Cost
Explorer has no session dimension and lags up to a day, so AWS is the
reconciliation path, not the source.

The hardening table is ranked by **result size, not call count**, and labels each
candidate with which cost it actually represents — ``context``, ``wall-clock``,
or ``prompt-churn``. Both were reporting defects that recurred across many
sessions: count-ranking put ``grep`` on top five times running while it was
negligible by size (and hoisting a shape *converts many small calls into a few
large ones*, so count-ranking flags the fix as the problem), and a command routed
through ``run_quiet.py`` costs wall-clock rather than tokens — which three
sessions had to disclaim by hand so the candidate wasn't mis-filed as a context
sink. See :class:`HardeningCandidate`.

Its complement is the **flow-shape** table (``flow_shapes.py``): repeated runs
of judgment-free turns, ranked by the prefix replay one tool run in their place
would save. The top few print by default and ``--flows-all`` lists them all;
``--flows-across ID …`` ranks this session together with others on disk, and
the digest ranks the day's sessions together under ``## Flows``.

Nothing about the host is hard-coded. The Claude home is read from
``CLAUDE_CONFIG_DIR`` (falling back to ``~/.claude``), and the per-project
transcript directory is derived from the working directory the same way Claude
Code slugs it — with a scan of every project directory as a fallback, so a
worktree whose slug doesn't match still resolves by session id.

Stdlib only — no third-party dependencies. This is a Python skill-tool under
``.claude/tools/``; it is deliberately **not** a Cargo workspace member (see
``CLAUDE.md`` → "Skill tooling").
"""

from __future__ import annotations

import argparse
import datetime
import json
import math
import os
import re
import shlex
import subprocess
import sys
import time
import dataclasses
from dataclasses import dataclass, field
from pathlib import Path

import boot_figures
import bootstrap_marker
import flow_shapes
import instruction_load
import true_up
import wait_ledger

# Rough bytes-per-token divisor for approximating a result's token cost from its
# serialized length. Labelled approximate wherever it surfaces.
BYTES_PER_TOKEN = 4

# How many rows the ranked tables keep. The summary is meant to stay a few
# hundred tokens, so the long tail is dropped (and noted when it is).
TOP_N = 8

# Maximum label width before truncation.
LABEL_WIDTH = 56

# A repeated Bash shape is surfaced as a hardening candidate only once it recurs
# at least this many times within the session — a one-off isn't worth a tool.
HARDENING_MIN_COUNT = 2

# How many hardening candidates the summary lists, longest tail dropped.
HARDENING_TOP_N = 8

# Average result bytes per call, above which a shape's cost is genuinely
# **context** (a payload replayed on every later turn) rather than wall-clock or
# permission churn. A `run_quiet.py` success line is ~100-200 bytes and a
# `printenv` answer is a few dozen, so a few hundred separates "this result is
# information" from "this result is an acknowledgement".
CONTEXT_MIN_AVG_BYTES = 400

# The wrapper that routes a verbose command's output to a log instead of into
# context. A shape that goes through it has already had its context cost removed,
# so whatever remains is wall-clock — and saying so is the point: three sessions
# had to hand-annotate this, because a count-ranked table listed `make lint` ×10
# as if it were a token sink when it cost ~20 tokens.
RUN_QUIET_MARKER = "run_quiet.py"

# How an invoked skill's entry file reaches the transcript: an `isMeta` user
# record whose text opens with this line, naming the skill's directory.
SKILL_BODY_PREFIX = "Base directory for this skill: "

# A skill injection is a calibration sample only when it is at least this share
# of every user-side byte between its two requests, so the prefix delta across
# it is mostly the injection's own tokens rather than a tool result's.
CALIBRATION_MIN_SHARE = 0.8

# The share of all input, in token-turns, that resident instruction prose must
# clear before the report flags it as a trim lever. The 09-15 reference session
# that motivated the line sat near 19%; a tenth is where it stops being noise.
RESIDENT_LEVER_SHARE = 0.10

# A record Claude Code writes ahead of the stamped user record carrying the
# same `tool_result`: a request-body copy with no `timestamp` and no usage.
# Read as a turn, it pops the pending tool call early (a rebase lands with no
# stamp, its real result as tool `unknown`) and counts the result bytes twice,
# so every reader skips it.
API_REQUEST_BLOB = "api-request-blob"


@dataclass(frozen=True)
class Rates:
    """Bedrock per-million-token rates for one model, in US dollars, as one
    entry of :data:`RATES_KEY` gives them.

    One-hour cache writes are the only write tier (this fleet's sessions run
    with the 1h TTL), so there is deliberately no 5-minute rate: adding one
    would invite pricing a write at a tier the session did not use.
    """

    input: float
    output: float
    cache_read: float
    cache_write_1h: float


# The dev config table carrying every model's rates (`dev_config.py`). No price
# is committed to the repo: the operator keeps them in the untracked dev config
# beside the model ids, so pointing a tier at a new model and pricing it are
# both edits to one file. One entry per model — the id a transcript records
# (keyed after `normalize_model_id`), with fresh `input`, `output`,
# `cache_read` and `cache_write_1h`, in dollars per million tokens.
# `fleet_cost.py rates <day>` derives a day's billed rates by usage type, the
# one check an entry can be held to.
#
# A model with no entry REFUSES to price rather than falling back to any
# default: a wrong figure silently corrupts the daily Cost Explorer
# reconciliation while a missing one is a visible gap. A session prices its
# rated models and names each unrated one as excluded; only when no billable
# model has an entry is every figure withheld. An unreadable dev config prices
# nothing, warned about once.
RATES_KEY = "models.rates"

# The old packed form, one whitespace-separated line per model in the order
# of :data:`RATE_FIELDS`: the shape `true_up.py` prints a bill-implied rate in
# and checks a pasted line against (:func:`parse_rates`). No reader takes the
# table from the environment any more.
RATES_ENV = "DROPSET_MODEL_RATES"

# The four rate fields, in the order a line gives them.
RATE_FIELDS = ("input", "output", "cache_read", "cache_write_1h")


def parse_rates(text: str) -> tuple[dict[str, Rates], list[str]]:
    """``(rates, refusals)`` for one :data:`RATES_ENV` value.

    A malformed line — a field missing or extra, a rate that is not a finite
    non-negative number — is refused and quoted in ``refusals`` while the other
    lines still price; a bad line never reads as a zero rate. An id given on
    two lines is refused on both, since either value would be a guess.
    """
    rates: dict[str, Rates] = {}
    refusals: list[str] = []
    lines: dict[str, list[str]] = {}
    for raw in text.splitlines():
        line = raw.strip()
        if not line:
            continue
        fields = line.split()
        problem = None
        values: list[float] = []
        if len(fields) != 1 + len(RATE_FIELDS):
            problem = f"expected a model id and {len(RATE_FIELDS)} rates"
        else:
            try:
                values = [float(f) for f in fields[1:]]
            except ValueError:
                problem = "a rate is not a number"
            else:
                if any(not math.isfinite(v) or v < 0 for v in values):
                    problem = "a rate is negative or not finite"
        if problem:
            refusals.append(f"{RATES_ENV} line refused ({problem}): {line!r}")
            continue
        model = normalize_model_id(fields[0])
        lines.setdefault(model, []).append(line)
        rates[model] = Rates(*values)
    for model, seen in lines.items():
        if len(seen) > 1:
            del rates[model]
            refusals += [
                f"{RATES_ENV} line refused (duplicate id {model}): {line!r}"
                for line in seen
            ]
    return rates, refusals


def table_rates(table: dict) -> tuple[dict[str, Rates], list[str]]:
    """``(rates, refusals)`` for the dev config's :data:`RATES_KEY` table,
    whose four fields the reader has already typed. Each id is keyed by
    :func:`normalize_model_id`; two ids naming one model are refused on
    both, since either value would be a guess."""
    rates: dict[str, Rates] = {}
    seen: dict[str, list[str]] = {}
    for model_id, entry in table.items():
        model = normalize_model_id(model_id)
        seen.setdefault(model, []).append(model_id)
        rates[model] = Rates(*(float(entry[f]) for f in RATE_FIELDS))
    refusals = []
    for model, ids in seen.items():
        if len(ids) > 1:
            del rates[model]
            refusals += [
                f"{RATES_KEY} entry refused (duplicate id {model}): {i!r}" for i in ids
            ]
    return rates, refusals


# The last table read and its rates, so a report prices every message without
# re-reading and warns about a refusal once, not once per message.
_parsed: tuple[object, dict[str, Rates]] | None = None


def configured_rates() -> dict[str, Rates]:
    """Every model :data:`RATES_KEY` prices, read from the dev config now.
    Each refusal, an unreadable file included, is warned about on stderr the
    first time it is seen. The reader is imported here, as ``linear_api``
    does, so an interpreter without ``tomllib`` can still import this
    module."""
    global _parsed
    try:
        import dev_config

        raw: object = dev_config.get("models.rates") or {}
    except Exception as err:  # noqa: BLE001 — the reader or its import
        raw = f"{RATES_KEY} unreadable ({err}); pricing nothing"
    if _parsed is None or _parsed[0] != raw:
        if isinstance(raw, dict):
            rates, refusals = table_rates(raw)
        else:
            rates, refusals = {}, [str(raw)]
        for refusal in refusals:
            print(f"session_metrics: {refusal}", file=sys.stderr)
        _parsed = (raw, rates)
    return _parsed[1]


def rates_for(model: str) -> Rates | None:
    """``model``'s configured rates, or ``None`` when it has no line. The one
    lookup every pricing surface reads through."""
    return configured_rates().get(model)


# The key a message with no recorded model is accumulated under. It is never
# a model id a rates line can name, so billable tokens under it refuse by name.
UNRECORDED_MODEL = "<unrecorded>"

# Where a launch records the substrate it started on, relative to the base repo.
# Written by `_dropset_substrate_write` in `.claude/shell/init.zsh` and read back by
# the resume verbs; git-ignored, so it is per-machine state, not history.
SUBSTRATE_DIR = Path(".claude") / "session-substrate"

# The path segment that separates a worktree checkout from its base repo, as
# `claude --worktree` lays them out: `<base>/.claude/worktrees/<tag>`.
WORKTREE_SEGMENT = "/.claude/worktrees/"

SUBSTRATE_BEDROCK = "bedrock"
SUBSTRATE_SUBSCRIPTION = "subscription"
# A launch writes `anthropic` for the subscription substrate; `seat` is the
# retired spelling still on disk in older markers. Both read as the subscription.
SUBSTRATE_ANTHROPIC = "anthropic"
RETIRED_SEAT = "seat"

# How every surface labels a subscription session's dollar figure (this report, the
# digest, `fleet_cost.py`): priced at the Bedrock rates, never charged.
NOT_BILLED = "at Bedrock rates, not billed"


# --------------------------------------------------------------------------- #
# Token-cost aggregation (mirrors the former Rust `model.rs`).
# --------------------------------------------------------------------------- #


@dataclass
class Tokens:
    """The four billed token tiers of one model's share of a session."""

    input: int = 0
    output: int = 0
    cache_creation: int = 0
    cache_read: int = 0

    def add(self, usage: dict) -> None:
        self.input += int(usage.get("input_tokens", 0) or 0)
        self.output += int(usage.get("output_tokens", 0) or 0)
        self.cache_creation += int(usage.get("cache_creation_input_tokens", 0) or 0)
        self.cache_read += int(usage.get("cache_read_input_tokens", 0) or 0)

    def billable(self) -> bool:
        """Whether any tier is non-zero. A zero-usage message — Claude Code
        records a failed request as a ``<synthetic>`` model with an all-zero
        usage block — costs nothing, so an unknown model there must not refuse.
        """
        return bool(self.input or self.output or self.cache_creation or self.cache_read)


# The Bedrock spelling of a model id: an optional inference-profile region
# (`us.`, `global.`), the `anthropic.` vendor prefix and a `-v<n>:<n>` version
# suffix around the bare id (`us.anthropic.claude-haiku-4-5-20251001-v1:0`).
_BEDROCK_MODEL_ID_RE = re.compile(
    r"(?:[a-z]+\.)?anthropic\.(?P<bare>claude-[a-z0-9-]+?)(?:-v\d+(?::\d+)?)?"
)


def normalize_model_id(model: str) -> str:
    """The bare id a transcript model id prices under in :data:`RATES_KEY`.

    A sub-agent or a Bedrock session can record the Bedrock spelling of the
    same model the first-party id names, so both must reach one row: the
    region and vendor prefix and the version suffix are dropped, the dated
    suffix kept (it is part of the key). Any other id passes through as-is.
    """
    match = _BEDROCK_MODEL_ID_RE.fullmatch(model)
    return match.group("bare") if match else model


def _model_of(msg: dict) -> str:
    model = msg.get("model")
    if not isinstance(model, str) or not model:
        return UNRECORDED_MODEL
    return normalize_model_id(model)


# The command a cycle ask answered no runs (`schedule` → "Cycling").
SNOOZE_RE = re.compile(r"daily_cycle\.py\s+snooze\b")


@dataclass
class Totals:
    """Session-wide token totals, summed across every assistant turn."""

    input: int = 0
    output: int = 0
    cache_creation: int = 0
    cache_read: int = 0
    turns: int = 0
    # The same tokens split by the model each message recorded, which is what
    # gets priced: see `RATES_KEY`.
    by_model: dict[str, Tokens] = field(default_factory=dict)
    # The prefix carried by the first and last billed request. Every turn
    # re-sends the whole conversation, so this pair is the growth curve that
    # makes the quadratic visible: a session's bill is roughly the average
    # prefix times the turn count, which is why a fat early payload is paid many
    # times over and why session length is itself the largest cost lever.
    prefix_first: int = 0
    prefix_last: int = 0
    prefix_max: int = 0

    def add(self, usage: dict, model: str) -> None:
        self.by_model.setdefault(model, Tokens()).add(usage)
        fresh = int(usage.get("input_tokens", 0) or 0)
        written = int(usage.get("cache_creation_input_tokens", 0) or 0)
        read = int(usage.get("cache_read_input_tokens", 0) or 0)
        self.input += fresh
        self.output += int(usage.get("output_tokens", 0) or 0)
        self.cache_creation += written
        self.cache_read += read
        # This request's prefix: everything the model had to process as input,
        # whether it came fresh, from a cache write, or from a cache read.
        prefix = fresh + written + read
        # An all-zero usage block (an interrupted or errored message) moves
        # NEITHER bound. The two ends fail differently and both badly: pinned as
        # `prefix_first` it reports the whole of the first real prefix as growth,
        # and pinned as `prefix_last` it renders a large negative shrink — which,
        # because the growth line has a `−` branch, reads as a plausible
        # compaction rather than as an error. The turn still counts, and its
        # tokens are still summed above; only the prefix bounds skip it.
        if prefix:
            if not self.prefix_first:
                self.prefix_first = prefix
            self.prefix_last = prefix
            self.prefix_max = max(self.prefix_max, prefix)
        self.turns += 1

    def total_input(self) -> int:
        """Total input the model processed: fresh input plus both cache tiers."""
        return self.input + self.cache_creation + self.cache_read

    def prefix_growth(self) -> int:
        """How much the replayed prefix grew from the first request to the last."""
        return self.prefix_last - self.prefix_first


class UnpricedModel(KeyError):
    """A model carried billable tokens and has no :data:`RATES_KEY` entry."""

    def __init__(self, model: str) -> None:
        super().__init__(model)
        self.model = model


@dataclass
class Cost:
    """A dollar breakdown of one token profile, at each model's Bedrock rates.

    Rendered for both substrates: a Bedrock session's figure is its bill, a
    subscription session's is the same tokens **at Bedrock rates, not billed** — the
    subscription is in effect those rates subsidized, so the figure says what
    the session would have cost, and the label says it was not charged. Only
    the reconciliation in ``fleet_cost.py`` keeps subscription figures out, because
    that total is compared against a bill the subscription never appears on.
    """

    input: float = 0.0
    output: float = 0.0
    cache_read: float = 0.0
    cache_write: float = 0.0

    @classmethod
    def price(cls, tokens: Tokens | Totals | SubAgentLine, model: str) -> Cost:
        """Price a token profile at ``model``'s rates. Takes anything carrying
        the four token fields; raises :class:`UnpricedModel` for a model with
        no :data:`RATES_KEY` entry rather than pricing it at some default.
        """
        rates = rates_for(model)
        if rates is None:
            raise UnpricedModel(model)
        per_mtok = 1_000_000.0
        return cls(
            input=tokens.input / per_mtok * rates.input,
            output=tokens.output / per_mtok * rates.output,
            cache_read=tokens.cache_read / per_mtok * rates.cache_read,
            cache_write=tokens.cache_creation / per_mtok * rates.cache_write_1h,
        )

    @classmethod
    def price_by_model(
        cls, by_model: dict[str, Tokens], rated_only: bool = False
    ) -> Cost:
        """Price each model's share at its own rates and sum. A share with no
        billable tokens is skipped, so a zero-usage ``<synthetic>`` record never
        trips the refusal. ``rated_only`` skips an unrated model's share too —
        for a caller that names the exclusion beside the partial sum.
        """
        cost = cls()
        for model, tokens in by_model.items():
            if not tokens.billable():
                continue
            if rated_only and rates_for(model) is None:
                continue
            cost = cost.plus(cls.price(tokens, model))
        return cost

    def total(self) -> float:
        return self.input + self.output + self.cache_read + self.cache_write

    def plus(self, other: Cost) -> Cost:
        return Cost(
            input=self.input + other.input,
            output=self.output + other.output,
            cache_read=self.cache_read + other.cache_read,
            cache_write=self.cache_write + other.cache_write,
        )


@dataclass
class ToolLine:
    """Per-tool rollup: call count and total result bytes contributed."""

    name: str
    calls: int = 0
    result_bytes: int = 0


@dataclass
class SinkLine:
    """A single largest-result entry with a short label drawn from the input."""

    name: str
    label: str
    bytes: int


@dataclass
class SubAgentLine:
    """Per-sub-agent token rollup, summed from that agent's own transcript."""

    agent: str
    turns: int = 0
    input: int = 0
    output: int = 0
    cache_creation: int = 0
    cache_read: int = 0
    # A sub-agent can run on a different model from its parent, so it is priced
    # from its own split, never the parent's.
    by_model: dict[str, Tokens] = field(default_factory=dict)

    def total_input(self) -> int:
        return self.input + self.cache_creation + self.cache_read

    def models(self) -> list[str]:
        """The models this agent billed tokens on, heaviest first, so a lane
        left on a stale alias is visible at close."""

        def weight(t: Tokens) -> int:
            return t.input + t.cache_creation + t.cache_read + t.output

        billed = [(m, t) for m, t in self.by_model.items() if t.billable()]
        billed.sort(key=lambda mt: (-weight(mt[1]), mt[0]))
        return [m for m, _ in billed]


@dataclass
class DaySlice:
    """One UTC day's share of a session, the bucket the digest prints.

    A session resumed across days is one transcript, so its per-day cost is
    only visible by bucketing each message on its own record timestamp — the
    UTC day, as ``fleet_cost.py`` buckets the bill. ``rewarm`` is the cache
    write of the main session's **first request of a day after its first**:
    the cache did not survive the night, so that turn re-writes the whole
    prefix, and it is the price of spanning days.
    """

    main: dict[str, Tokens] = field(default_factory=dict)
    subagents: dict[str, Tokens] = field(default_factory=dict)
    turns: int = 0
    rewarm: dict[str, Tokens] = field(default_factory=dict)


# The prompt-cache TTL, measured rather than assumed: over 30 days of
# transcripts (2026-11-23; 64 Bedrock and 18 subscription sessions), a gap
# between two billed main-loop requests under 55 minutes was followed by a near-full
# cache write twice in 5,405 pairs, and every gap past 65 minutes (32 pairs)
# was. Both substrates hold the one-hour tier, so every write is priced at
# `cache_write_1h` and the cold-reload test below keys on this bound
# (`docs/conventions/context-economy.md` → "The prompt-cache TTL").
CACHE_TTL_SECONDS = 3600
# A request after a gap past the TTL is a **cold reload** when it wrote at
# least this share of its prefix to the cache: the measured edge is sharp, and
# a warm turn after a long tool result writes a small fraction, never half.
COLD_WRITE_SHARE = 0.5


@dataclass
class ColdReloads:
    """The main loop's cold reloads: requests after an idle gap past
    :data:`CACHE_TTL_SECONDS` that re-wrote at least
    :data:`COLD_WRITE_SHARE` of their prefix. ``by_model`` holds those
    requests' cache writes; ``cost`` is the whole re-write at the write rate
    (a warm turn would still have paid the cheaper read on the same prefix),
    or ``None`` when a model has no rate."""

    count: int = 0
    by_model: dict[str, Tokens] = field(default_factory=dict)
    cost: float | None = 0.0
    _last: datetime.datetime | None = None

    def observe(self, timestamp, usage: dict, model: str) -> None:
        """Test one billed main-loop request against the previous one."""
        stamp = utc_stamp(timestamp)
        written = int(usage.get("cache_creation_input_tokens", 0) or 0)
        prefix = (
            written
            + int(usage.get("input_tokens", 0) or 0)
            + int(usage.get("cache_read_input_tokens", 0) or 0)
        )
        # An unstamped or all-zero request answers nothing about the cache.
        if stamp is None or not prefix:
            return
        at = datetime.datetime.fromisoformat(stamp)
        gap = None if self._last is None else (at - self._last).total_seconds()
        # A spliced or resumed transcript can carry an older stamp after a
        # newer one; the clock never runs back, or the next gap would inflate.
        self._last = at if self._last is None else max(self._last, at)
        if gap is not None and gap > CACHE_TTL_SECONDS:
            if written >= COLD_WRITE_SHARE * prefix:
                self.count += 1
                self.by_model.setdefault(model, Tokens()).cache_creation += written


def utc_stamp(value) -> str | None:
    """A record timestamp as ``YYYY-MM-DDTHH:MM:SS`` in UTC, or ``None``.

    Transcripts record ``…Z`` stamps; an offset stamp is converted and a naive
    one read as UTC, so a window bound compares as a plain string.
    """
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is not None:
        parsed = parsed.astimezone(datetime.timezone.utc)
    return parsed.strftime("%Y-%m-%dT%H:%M:%S")


# An idle gap between two consecutive main-transcript records at least this
# long marks the session as stalled: far past the prompt-cache TTL, so the next
# turn re-writes the whole prefix, and longer than any CI or queue wait.
STALL_GAP_HOURS = 3
# `git rebase` flags that drive a rebase already counted rather than start one.
_REBASE_CONTINUATIONS = frozenset(
    {"--abort", "--continue", "--skip", "--quit", "--edit-todo", "--show-current-patch"}
)
# A rebase with nothing to replay changed nothing, so it costs nothing after:
# `git rebase` says the first, a no-op `git pull --rebase` the second, and a
# rebase refused before replaying (unstaged changes) the third. Through
# `run_quiet.py` a pass prints neither, so a quiet no-op still counts.
_REBASE_NOOPS = ("is up to date", "Already up to date", "cannot rebase")
# The committed tools that rebase in their own subprocess: review-pr's
# `rebase_overlap.py` / `review_diff.py` with `--rebase`, and init-pr's
# bootstrap. Each says in its result whether it moved the branch.
_REBASE_TOOLS = ("rebase_overlap.py", "review_diff.py")
_BOOTSTRAP_TOOL = "init_pr_bootstrap.py"
# A rebase tool's result when the branch moved: its summary line, or the
# rebase block's outcome (a stop mid-rebase still replayed commits).
_TOOL_OUTCOME_RE = re.compile(
    r"rebase: (onto |nothing to replay|SKIPPED|HELD|STOPPED|not run|REFUSED)"
)
# What each summary-line lead says, as the metrics block words it.
TOOL_OUTCOMES = {
    "onto ": "yes",
    "nothing to replay": "no, main had not moved",
    "SKIPPED": "no, switched off",
    "HELD": "no, held for a predicted conflict",
    "STOPPED": "yes, stopped on a conflict",
    "not run": "no, not run",
    "REFUSED": "no, refused by git",
}
_TOOL_REBASED_RE = re.compile(r'rebase: onto |"outcome":\s*"(?:rebased|stopped)"')
# The bootstrap's rebase step, when it ran; its no-op detail is a
# :data:`_REBASE_NOOPS` line.
_BOOTSTRAP_REBASED_RE = re.compile(
    r'"step":\s*"rebase",\s*"status":\s*"ok",\s*"detail":\s*"([^"]*)"'
)
# review-pr's enqueue: `wait_for_checks.py --enqueue ... --then-watch`, run
# backgrounded, so it is recognized from the command, never its result.
_WAIT_TOOL = "wait_for_checks.py"
# A backgrounded call's result, which holds none of its output.
_BACKGROUNDED = "running in background"
# A gate run: review-pr's freshness check (`review_diff.py --gate-only` /
# `--gate-out`, with `--rebase` only when it found the tree fresh) and the
# lint's `verify_head.py`. A green one ends the rebase episodes open before it,
# and the first ends the opening phase. The merge gate (`ci_runs.py gate`, whose
# own `verify_head.py` runs in its subprocess) begins the gate phase.
_GATE_TOOL = "review_diff.py"
_VERIFY_TOOL = "verify_head.py"
_MERGE_GATE_TOOL = "ci_runs.py"
# A rebase that stopped on a conflict: the tools' stopped outcome, or git's own.
_CONFLICT_RE = re.compile(
    r'"outcome":\s*"stopped"|CONFLICT|could not apply|Resolve all conflicts'
)
# The phases a rebase record names. Opening is the review's own choice (and
# the bootstrap's, before any gate run); the rest are forced.
PHASES = ("opening", "review", "gate", "queue")


def friction_kind(command: str) -> str | None:
    """``"rebase"`` for a command that starts one (``git rebase``, ``git pull
    --rebase``); ``"rebase-tool"`` / ``"rebase-bootstrap"`` for a committed
    tool that may rebase in its own subprocess (:data:`_REBASE_TOOLS` with
    ``--rebase``, :data:`_BOOTSTRAP_TOOL`), judged by its result;
    ``"enqueue"`` for a merge-queue enqueue (``gh pr merge --auto``, or
    ``wait_for_checks.py --enqueue``, whose backgrounded result is unread)
    and ``"enqueue-fallback"`` for the plain ``gh pr merge`` that
    ``review-pr`` runs when ``--auto`` did not take; else ``None``. A
    ``run_quiet.py --`` wrapper and leading env assignments are looked
    through, as in :func:`bash_signature`."""
    try:
        tokens = shlex.split(command, comments=True)
    except ValueError:
        tokens = command.split()
    while tokens and _ENV_ASSIGN.match(tokens[0]):
        tokens.pop(0)
    tokens = _unwrap_run_quiet(tokens)
    if tokens and _INTERPRETER_RE.match(Path(tokens[0]).name) and len(tokens) > 1:
        script = Path(tokens[1]).name
        gate_flag = any(
            t == "--gate-only" or t.startswith("--gate-out") for t in tokens
        )
        if script in _REBASE_TOOLS and "--rebase" in tokens:
            # review-pr's freshness probe: a fresh tree is a gate pass.
            return (
                "rebase-gate" if script == _GATE_TOOL and gate_flag else "rebase-tool"
            )
        if script == _GATE_TOOL and gate_flag:
            return "gate"
        if script == _VERIFY_TOOL and "--print-doctest-retry" not in tokens:
            return "gate"
        if script == _MERGE_GATE_TOOL and "gate" in tokens[2:3]:
            return "gate-merge"
        if script == _BOOTSTRAP_TOOL:
            return "rebase-bootstrap"
    if tokens[:3] == ["gh", "pr", "merge"]:
        return "enqueue" if "--auto" in tokens else "enqueue-fallback"
    if (
        tokens
        and _INTERPRETER_RE.match(Path(tokens[0]).name)
        and len(tokens) > 1
        and Path(tokens[1]).name == _WAIT_TOOL
        and "--enqueue" in tokens
    ):
        return "enqueue"
    if not tokens or tokens[0] != "git":
        return None
    rest = tokens[1:]
    while rest and rest[0].startswith("-"):
        if rest.pop(0) in ("-C", "-c") and rest:
            rest.pop(0)
    if not rest:
        return None
    verb, args = rest[0], rest[1:]
    if verb == "rebase" and not _REBASE_CONTINUATIONS.intersection(args):
        return "rebase"
    if verb == "pull" and any(
        a in ("-r", "--rebase") or (a.startswith("--rebase=") and a != "--rebase=false")
        for a in args
    ):
        return "rebase"
    return None


def _result_text(content) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(str(i.get("text", "")) for i in content if isinstance(i, dict))
    return ""


def _tier_sum(tokens: Tokens) -> int:
    return tokens.input + tokens.output + tokens.cache_creation + tokens.cache_read


def _sum_by_model(rows) -> dict[str, Tokens]:
    out: dict[str, Tokens] = {}
    for _, model, tokens in rows:
        acc = out.setdefault(model, Tokens())
        acc.input += tokens.input
        acc.output += tokens.output
        acc.cache_creation += tokens.cache_creation
        acc.cache_read += tokens.cache_read
    return out


def price_or_none(by_model: dict[str, Tokens]) -> float | None:
    """Dollars at Bedrock rates, or ``None`` when a billable model has no row."""
    try:
        return Cost.price_by_model(by_model).total()
    except UnpricedModel:
        return None


@dataclass
class FrictionEvent:
    """One rebase, or one re-enqueue (an ``--auto`` enqueue after one that
    took, which only a dequeue makes necessary), and the main-session spend
    after it: the replayed prefix a contended branch paid for."""

    kind: str
    at: str | None
    index: int
    after: dict[str, Tokens] = field(default_factory=dict)
    cost: float | None = None


@dataclass
class RebaseEpisode:
    """One rebase or re-enqueue and the main loop's spend from it to the next
    gate pass or the next enqueue that takes (to the session's end, ``open``,
    with neither). A rebase that moved nothing is recorded too (``moved``
    false) and is in no count: ``Friction.events`` holds only the moved ones.
    ``after_cost`` is the older upper bound, everything after the start.
    ``live`` is the digest's: the build sessions live at ``at``."""

    kind: str
    phase: str
    conflicted: bool
    moved: bool
    at: str | None
    index: int
    end_index: int | None = None
    end_at: str | None = None
    seconds: int | None = None
    turns: int = 0
    cost: float | None = None
    input: int = 0
    output: int = 0
    cache_creation: int = 0
    cache_read: int = 0
    prefix: int = 0
    after_cost: float | None = None
    open: bool = True
    live: int | None = None
    # The rebase tool's own verdict (`TOOL_OUTCOMES` values), read from its
    # summary line; `None` for a hand rebase or a result with no such line.
    outcome: str | None = None

    def forced(self) -> bool:
        return self.moved and self.phase != "opening"

    def to_dict(self) -> dict:
        return {
            "kind": self.kind,
            "phase": self.phase,
            "conflicted": self.conflicted,
            "moved": self.moved,
            "at": self.at,
            "seconds": self.seconds,
            "turns": self.turns,
            "cost": self.cost,
            "input": self.input,
            "output": self.output,
            "cache_creation": self.cache_creation,
            "cache_read": self.cache_read,
            "prefix": self.prefix,
            "after_cost": self.after_cost,
            "open": self.open,
            "live": self.live,
        }


@dataclass
class DaySpan:
    """The session's first and last record stamps and its longest idle gap,
    with the main-session spend after that gap."""

    first: str | None = None
    last: str | None = None
    gap_seconds: int = 0
    gap_start: str | None = None
    gap_end: str | None = None
    after_tokens: int = 0
    share_tokens: float = 0.0
    after_cost: float | None = None
    share_cost: float | None = None

    def spans_days(self) -> bool:
        return bool(self.first and self.last and self.first[:10] != self.last[:10])

    def stalled(self) -> bool:
        return self.gap_seconds >= STALL_GAP_HOURS * 3600


def _parse_stamp(stamp: str) -> datetime.datetime:
    return datetime.datetime.strptime(stamp, "%Y-%m-%dT%H:%M:%S")


class Friction:
    """The process costs of one main transcript: its rebases, re-enqueues and
    day span, each priced by what the main session spent after it.

    Fed parsed records in order, so ``session_metrics`` and the ``fleet_cost``
    walk share one definition of an event. Every billed message lands on a
    timeline; an event is a timeline index, and its after-cost is the sum
    from there on. The span and the gaps are read off the billed messages'
    own stamps.

    ``seen`` holds the message and tool-use ids already counted. The fleet
    walk passes one set to every transcript's tracker, because a resumed
    session carries its parent's records forward into a new transcript, and
    those are the parent's messages, rebases and days, not the child's.
    """

    def __init__(self, seen: set[str] | None = None) -> None:
        self.timeline: list[tuple[str | None, str, Tokens]] = []
        self.events: list[FrictionEvent] = []
        self.days: set[str] = set()
        self.first: str | None = None
        self.last: str | None = None
        self.gap_seconds = 0
        self.gap_start: str | None = None
        self.gap_end: str | None = None
        self.gap_index = 0
        # The first gap past the stall bound, which need not be the longest.
        self.stall_index: int | None = None
        self.stall_day: str | None = None
        # Every idle gap past the stall bound, as (start, end) stamps: a
        # stand-down and resume, whose wait is no episode's time.
        self.stalls: list[tuple[str, str]] = []
        self._seen = set() if seen is None else seen
        self._pending: dict[str, str] = {}
        self._enqueued = False
        # How many rebase tool runs went to the background, each one a rebase
        # the count cannot tell; any makes the count not whole.
        self.rebase_unknown_count = 0
        # A backgrounded rebase tool ran before the first gate: the opening
        # rebase happened or not, unread.
        self.opening_unknown = False
        # Enqueues counted from the command alone: the queue watch's merged or
        # dequeued verdict was not in the result, so a re-enqueue is the second
        # enqueue call, not a confirmed dequeue. A refused enqueue (a stale
        # fingerprint) reads the same as a taken one, so its retry counts as a
        # re-enqueue and the phase turns to queue early: the count is a bound.
        self.enqueue_unread_count = 0
        # Every rebase and re-enqueue, moved or not; `events` keeps the moved.
        self.episodes: list[RebaseEpisode] = []
        self._open: list[RebaseEpisode] = []
        self._gate_seen = False
        self._at_gate = False

    def observe(self, rec: dict) -> None:
        if rec.get("type") == API_REQUEST_BLOB:
            return
        stamp = utc_stamp(rec.get("timestamp"))
        msg = rec.get("message")
        if not isinstance(msg, dict):
            return
        usage = msg.get("usage")
        msg_id = msg.get("id")
        if isinstance(usage, dict) and self._fresh(msg_id):
            if stamp is not None:
                self._observe_stamp(stamp)
            tokens = Tokens()
            tokens.add(usage)
            self.timeline.append((stamp, _model_of(msg), tokens))
        content = msg.get("content")
        for item in content if isinstance(content, list) else []:
            if isinstance(item, dict):
                self._observe_item(item, stamp)

    def _fresh(self, key) -> bool:
        """Whether ``key`` is uncounted, counting it. A message without an id
        cannot be deduplicated, so it always counts."""
        if not isinstance(key, str) or not key:
            return True
        if key in self._seen:
            return False
        self._seen.add(key)
        return True

    def _observe_stamp(self, stamp: str) -> None:
        self.days.add(stamp[:10])
        if self.first is None:
            self.first = stamp
        if self.last is not None and stamp > self.last:
            gap = int((_parse_stamp(stamp) - _parse_stamp(self.last)).total_seconds())
            if gap > self.gap_seconds:
                self.gap_seconds = gap
                self.gap_start, self.gap_end = self.last, stamp
                self.gap_index = len(self.timeline)
            if gap >= STALL_GAP_HOURS * 3600:
                self.stalls.append((self.last, stamp))
                if self.stall_index is None:
                    self.stall_index = len(self.timeline)
                    self.stall_day = stamp[:10]
        if self.last is None or stamp > self.last:
            self.last = stamp

    def _observe_item(self, item: dict, stamp: str | None) -> None:
        kind = item.get("type")
        if kind == "tool_use" and item.get("name") == "Bash":
            tid = item.get("id")
            command = (item.get("input") or {}).get("command")
            if not isinstance(tid, str) or not self._fresh(tid):
                return
            found = friction_kind(command) if isinstance(command, str) else None
            if found is not None:
                self._pending[tid] = found
        elif kind == "tool_result":
            found = self._pending.pop(str(item.get("tool_use_id")), None)
            if found is None:
                return
            text = _result_text(item.get("content"))
            moved = True
            if found in ("gate", "gate-merge"):
                self._gate_seen = True
                self._at_gate = self._at_gate or found == "gate-merge"
                if not item.get("is_error") and _BACKGROUNDED not in text:
                    self._close_episodes(stamp)
                return
            probe = found == "rebase-gate"
            found_tool = found in ("rebase-tool", "rebase-gate")
            outcome = None
            if found in ("rebase-tool", "rebase-gate", "rebase-bootstrap"):
                if _BACKGROUNDED in text:
                    # Its output went to a file this walk never reads, so
                    # whether it rebased cannot be told.
                    self.rebase_unknown_count += 1
                    if self._phase() == "opening":
                        self.opening_unknown = True
                    return
                if found in ("rebase-tool", "rebase-gate"):
                    moved = bool(_TOOL_REBASED_RE.search(text))
                else:
                    step = _BOOTSTRAP_REBASED_RE.search(text)
                    if step is None:
                        # The bootstrap never reached its rebase step.
                        return
                    moved = not any(marker in step.group(1) for marker in _REBASE_NOOPS)
                found = "rebase"
                if found_tool:
                    hit = _TOOL_OUTCOME_RE.search(text)
                    outcome = TOOL_OUTCOMES[hit.group(1)] if hit else None
                if probe and not moved:
                    # A fresh tree: the probe is a gate pass, not a rebase.
                    self._gate_seen = True
                    if not item.get("is_error"):
                        self._close_episodes(stamp)
                    return
            elif found == "rebase":
                moved = not any(marker in text for marker in _REBASE_NOOPS)
            elif item.get("is_error"):
                # An enqueue that errored never took, so the next is not a re-.
                return
            elif found == "enqueue-fallback" or not self._enqueued:
                if _BACKGROUNDED in text:
                    # Recognized from the command; the verdict is unread.
                    self.enqueue_unread_count += 1
                # The first enqueue, or the plain fallback for one whose
                # `--auto` did not take: neither follows a dequeue.
                self._enqueued = True
                self._close_episodes(stamp)
                return
            else:
                if _BACKGROUNDED in text:
                    self.enqueue_unread_count += 1
                found = "re-enqueue"
                self._close_episodes(stamp)
            self._record(
                found,
                moved,
                found == "rebase" and bool(_CONFLICT_RE.search(text)),
                stamp,
                outcome,
            )
            if probe:
                self._gate_seen = True

    def _phase(self) -> str:
        if self._enqueued:
            return "queue"
        if self._at_gate:
            return "gate"
        return "review" if self._gate_seen else "opening"

    def _record(
        self,
        kind: str,
        moved: bool,
        conflicted: bool,
        stamp: str | None,
        outcome: str | None = None,
    ) -> None:
        index = len(self.timeline)
        if moved:
            self.events.append(FrictionEvent(kind=kind, at=stamp, index=index))
        episode = RebaseEpisode(
            kind=kind,
            phase=self._phase(),
            conflicted=conflicted,
            moved=moved,
            at=stamp,
            index=index,
            outcome=outcome,
        )
        self.episodes.append(episode)
        self._open.append(episode)

    def _close_episodes(self, stamp: str | None) -> None:
        """A gate pass or an enqueue that took ends every open episode."""
        for episode in self._open:
            episode.end_index = len(self.timeline)
            episode.end_at = stamp
        self._open = []

    def _idle_seconds(self, start: str, stop: str) -> int:
        """The seconds of ``start``..``stop`` that fall in a stall gap."""
        idle = 0
        for gap_start, gap_end in self.stalls:
            lo, hi = max(start, gap_start), min(stop, gap_end)
            if hi > lo:
                idle += int((_parse_stamp(hi) - _parse_stamp(lo)).total_seconds())
        return idle

    def _price_episodes(self) -> None:
        """Price each episode over a window that ends at its own close or at
        the next episode's start, whichever is first, so the windows are a
        partition of the timeline: no turn, dollar or second is counted twice
        and the rows' sum never passes the session's. The time leaves out any
        stall gap, an overnight stand-down and resume."""
        for n, ep in enumerate(self.episodes):
            end = len(self.timeline) if ep.end_index is None else ep.end_index
            stop = self.last if ep.end_index is None else ep.end_at
            if n + 1 < len(self.episodes):
                nxt = self.episodes[n + 1]
                if nxt.index < end or (nxt.index == end and ep.end_index is None):
                    end, stop = nxt.index, nxt.at or stop
            span = self.timeline[ep.index : end]
            ep.open = ep.end_index is None
            ep.turns = len(span)
            by_model = _sum_by_model(span)
            ep.cost = price_or_none(by_model)
            ep.input = sum(t.input for t in by_model.values())
            ep.output = sum(t.output for t in by_model.values())
            ep.cache_creation = sum(t.cache_creation for t in by_model.values())
            ep.cache_read = sum(t.cache_read for t in by_model.values())
            if ep.index:
                _, _, before = self.timeline[ep.index - 1]
                ep.prefix = before.input + before.cache_creation + before.cache_read
            ep.after_cost = price_or_none(self.after(ep.index))
            if ep.at is not None and stop is not None:
                total = int((_parse_stamp(stop) - _parse_stamp(ep.at)).total_seconds())
                ep.seconds = max(0, total - self._idle_seconds(ep.at, stop))

    def after(self, index: int) -> dict[str, Tokens]:
        return _sum_by_model(self.timeline[index:])

    def start_index(self) -> int | None:
        """Where the session's friction begins — its first rebase or
        re-enqueue, its first message on a later UTC day, or the end of a
        stall gap, whichever is earliest — or ``None`` with none of them."""
        points = [e.index for e in self.events]
        if self.stall_index is not None:
            points.append(self.stall_index)
        if self.first is not None:
            for i, (stamp, _, _) in enumerate(self.timeline):
                if stamp is not None and stamp[:10] != self.first[:10]:
                    points.append(i)
                    break
        return min(points) if points else None

    def finish(self) -> tuple[list[FrictionEvent], DaySpan]:
        self._price_episodes()
        for event in self.events:
            event.after = self.after(event.index)
            event.cost = price_or_none(event.after)
        whole = self.after(0)
        after_gap = self.after(self.gap_index) if self.gap_seconds else {}
        total_tokens = sum(_tier_sum(t) for t in whole.values())
        after_tokens = sum(_tier_sum(t) for t in after_gap.values())
        total_cost = price_or_none(whole)
        after_cost = price_or_none(after_gap) if after_gap else 0.0
        span = DaySpan(
            first=self.first,
            last=self.last,
            gap_seconds=self.gap_seconds,
            gap_start=self.gap_start,
            gap_end=self.gap_end,
            after_tokens=after_tokens,
            share_tokens=after_tokens / total_tokens if total_tokens else 0.0,
            after_cost=after_cost,
            share_cost=(
                after_cost / total_cost
                if total_cost and after_cost is not None
                else None
            ),
        )
        return self.events, span


@dataclass
class ResidentLine:
    """One piece of instruction prose resident in the replayed prefix: an
    invoked skill's entry file, an instructions file, or a skills listing.

    **Instruction prose is not a tool result**, so the tool and sink tables can
    never see it — yet every request after its injection replays it, which is
    exactly the quadratic the prefix line describes. ``turns`` counts every
    turn after the injection to the end of the session, on the same
    ``Totals.turns`` count the totals line reports (an all-zero usage record
    included). A compaction drops the old copy, so across one this is an upper
    bound.
    """

    kind: str
    label: str
    bytes: int
    # Requests already billed when it was injected; `finish` turns it into
    # `turns`.
    injected_after: int = 0
    turns: int = 0

    def byte_turns(self) -> int:
        return self.bytes * self.turns


@dataclass
class ResidentProse:
    """The resident-instruction-prose line: what the prefix carried in skill
    entry files, instructions files and skill listings, times the turns that
    replayed it.

    ``bytes_per_token`` is calibrated from the session's own skill injections
    when any dominated its turn (``samples``), else it is the
    :data:`BYTES_PER_TOKEN` proxy. ``cost`` prices the token-turns at the
    cache-read rate of the main session's dominant model, and is ``None`` when
    any billable model is unpriced, the same refusal the headline makes.
    """

    lines: list[ResidentLine]
    omitted: int
    bytes_per_token: float
    samples: int
    token_turns: int
    by_kind: dict[str, int]
    share: float
    cost: float | None

    def is_lever(self) -> bool:
        return self.share >= RESIDENT_LEVER_SHARE


def _load_allowlist() -> list[str]:
    """The shared allowlist's rules, or ``[]`` when it cannot be read.

    **This makes the report machine-dependent, deliberately.** Two operators
    mining the same transcript can get different `cost_kind` labels, because
    coverage is a fact about *this* machine's `settings.local.json` and churn is
    a fact about what actually prompted here — which is the question the label
    is answering. Worth knowing when comparing two runs' tables, and worth
    pinning in tests: `test_session_metrics.py` replaces this function so the
    suite never reads operator config.

    Best-effort by design. This only ever *downgrades* a churn claim, so an
    unreadable allowlist reports exactly what this table reported before the
    coverage check existed — the safe direction, and the reason no failure here
    is worth surfacing to the caller.
    """
    try:
        import allowlist

        return allowlist.load_allow(allowlist.resolve_settings_path(None))
    except Exception:
        return []


def _is_allowlisted(signature: str, allow: list[str]) -> bool:
    """Whether the shared allowlist already covers this command shape.

    A false negative is harmless — the shape reports `prompt-churn`, which is
    what it reported before — and `allowlist.covers` is known to miss some
    mid-token globs, so this deliberately fails toward the old behavior rather
    than asserting coverage it cannot prove.
    """
    if not allow or not signature:
        return False
    try:
        import allowlist

        return bool(allowlist.covers(f"Bash({signature}:*)", allow).get("covered"))
    except Exception:
        return False


@dataclass
class HardeningCandidate:
    """A repeated Bash command shape worth porting to a tool.

    Carries ``result_bytes`` because **that**, not ``count``, is what the table is
    ranked on. Ranking by count was actively misleading: ``grep`` topped the
    table by count in five consecutive sessions (×26 / 29 / 63 / 54 / 50) while
    being negligible by size — one session's largest grep result was ~516 bytes —
    and, worse, hoisting a shape *converts many small calls into a few larger
    ones*, so a count-ranked table flags the fix as the new problem.
    """

    signature: str
    count: int
    deterministic: bool
    result_bytes: int = 0
    # True when the shape routed through `run_quiet.py`, i.e. its output was
    # deliberately kept out of context.
    via_run_quiet: bool = False
    # True when the shared allowlist already covers this shape, so its repeats
    # did NOT re-prompt. Set by the caller, which is the layer that can read
    # `settings.local.json`. Defaults False, so an unresolved allowlist reports
    # exactly what this table reported before — the safe direction.
    allowlisted: bool = False

    def avg_bytes(self) -> int:
        return 0 if self.count == 0 else self.result_bytes // self.count

    def cost_kind(self) -> str:
        """Which cost this candidate actually represents.

        Three distinct answers, because conflating them is what made the old table
        unreadable:

        * ``context`` — the result is large, so it is a genuine token sink,
          replayed as input on every later turn.
        * ``context (failures)`` — large *and* quiet-runner wrapped, so the bytes
          are failure tails rather than un-wrapped output. Reported apart from
          plain ``context`` because the lever is different: the wrapping is
          already in place and what costs tokens is how often the command
          failed, so the fix is fewer round trips, not more redirection. A
          session that read this as plain ``context`` concluded the wrapper
          wasn't working and filed a defect against it — the classification was
          right and only the label was ambiguous.
        * ``wall-clock`` — routed through the quiet runner and quiet in practice,
          so its output never entered context; what it costs is *time*, and
          hardening it further buys latency, not tokens.
        * ``prompt-churn`` — cheap and fast, but repeated in slightly different
          shapes, so each variant is a fresh permission prompt. A `printenv` is
          the type case: worth a tool, but not because of tokens.
        * ``covered (no churn)`` — the same shape, except the shared allowlist
          already covers it, so the repeats did **not** re-prompt and there is
          no friction to remove.

        That last one exists because the heuristic cannot see a prompt. It
        infers churn from *many cheap, slightly-varying calls*, which is also
        what a fully-covered shape looks like — and one filed lever argued for
        a whole new tool on that basis before its own author checked coverage
        and withdrew the reasoning. Consulting the allowlist is what stops the
        table making that argument again.

        Size is checked before wrapping, so a quiet-runner command that *did*
        return big failure tails is never reported as merely a latency cost.
        """
        if self.avg_bytes() >= CONTEXT_MIN_AVG_BYTES:
            return "context (failures)" if self.via_run_quiet else "context"
        if self.via_run_quiet:
            return "wall-clock"
        # Coverage is checked LAST, so it can only ever downgrade a churn claim
        # — never mask a real token sink. A covered shape that returns large
        # results is still `context`, because the cost there is the bytes and
        # has nothing to do with prompting.
        return "covered (no churn)" if self.allowlisted else "prompt-churn"


@dataclass
class _ToolCall:
    """A pending tool call awaiting its result, keyed by tool_use_id."""

    name: str
    label: str


@dataclass
class _BashShape:
    """Per-signature accumulator: how often, how many bytes, and how it was run."""

    count: int = 0
    result_bytes: int = 0
    via_run_quiet: bool = False


@dataclass
class _SubAgentAcc:
    turns: int = 0
    input: int = 0
    output: int = 0
    cache_creation: int = 0
    cache_read: int = 0
    by_model: dict[str, Tokens] = field(default_factory=dict)


class SessionAggregator:
    """Streaming accumulator: feed it transcript lines one at a time (so the
    process never holds the whole file), then :meth:`finish` into a report dict.
    """

    def __init__(self, since: str | None = None, until: str | None = None) -> None:
        self.totals = Totals()
        # Per-UTC-day slices (see `DaySlice`). Only records stamped in
        # `[since, until)` (`utc_stamp` strings) are sliced, so consecutive
        # digests, each opening where the last closed, never count one message
        # twice; the totals above stay whole-session.
        self.since = since
        self.until = until
        self.days: dict[str, DaySlice] = {}
        self._last_main_day: str | None = None
        self._pending: dict[str, _ToolCall] = {}
        self._by_tool: dict[str, ToolLine] = {}
        self._sinks: list[SinkLine] = []
        self._subagents: dict[str, _SubAgentAcc] = {}
        # Message ids whose usage was already counted, so the
        # one-record-per-content-block split (which repeats usage) is summed
        # once per logical message. Shared across the main and sub-agent
        # transcripts — `msg_…` ids are globally unique.
        self._counted_messages: set[str] = set()
        self._bash_shapes: dict[str, _BashShape] = {}
        # tool_use ids whose Bash signature was already counted. The content
        # array is re-walked on every content-block record of a split message
        # (tool_use items can repeat), so count the signature once per id —
        # otherwise a split message inflates a command's hardening count.
        self._counted_bash_ids: set[str] = set()
        # tool_use id -> signature, so a Bash result's size can be attributed back
        # to the shape that produced it. Result bytes only become known at
        # tool_result time, one or more records after the tool_use.
        self._bash_sig_by_id: dict[str, str] = {}
        # The working directory the session ran in, taken from the first record
        # that carries one. This is what the substrate lookup keys off, and
        # reading it from the transcript rather than from `Path.cwd()` is what
        # lets a session be mined correctly from somewhere else entirely.
        self.cwd: str | None = None
        self.parse_errors = 0
        # Rebases and the day span, whole-session like the totals.
        self.friction = Friction()
        # The wall clock spent waiting, windowed like the day slices.
        self.wait = wait_ledger.WaitLedger(since, until)
        # Runs of judgment-free turns, windowed like the wait ledger.
        self.flows = flow_shapes.FlowTracker(bash_signature, since, until)
        self.cold = ColdReloads()
        self._resident: list[ResidentLine] = []
        # The instruction-load meter, main transcript only (see
        # `instruction_load`).
        self.instruction = instruction_load.Tracker()
        # The bootstrap: the main loop's turns up to its first file edit,
        # board write or question to the operator (`bootstrap_marker`), the
        # marker that ended it, and the prefix of the first request after.
        self.boot = Totals()
        self.boot_ended_by: str | None = None
        self.boot_prefix_after: int | None = None
        self.boot_figs = boot_figures.Tracker()
        # One row per billed main-loop turn, and the auto-compactions the
        # transcript records (a manual one is the operator's lever, no defect).
        self.turn_rows: list[dict] = []
        self.boot_rows = 0
        self.compactions = 0
        self.snoozes = 0
        # Calibration state for the bytes-per-token proxy. Each new request's
        # prefix minus the previous request's prefix and output is what the
        # user-side records between them cost in real tokens; when a skill
        # injection dominates those bytes, the pair is a sample. See
        # `_close_request`.
        self._last_request_end: int | None = None
        self._bytes_since_request = 0
        self._injected_since_request = 0
        self._calibration_bytes = 0
        self._calibration_tokens = 0
        self._calibration_samples = 0

    # -- ingestion -------------------------------------------------------- #

    def ingest_main_line(self, line: str) -> None:
        """Ingest one line of the main session transcript."""
        if not line.strip():
            return
        try:
            rec = json.loads(line)
        except (json.JSONDecodeError, ValueError):
            self.parse_errors += 1
            return
        self._ingest_main_record(rec)

    def ingest_subagent_line(self, agent: str, line: str) -> None:
        """Ingest one line of a sub-agent transcript, attributed to ``agent``."""
        if not line.strip():
            return
        try:
            rec = json.loads(line)
        except (json.JSONDecodeError, ValueError):
            self.parse_errors += 1
            return
        msg = rec.get("message") if isinstance(rec, dict) else None
        if not isinstance(msg, dict):
            return
        usage = msg.get("usage")
        if not isinstance(usage, dict):
            return
        # Count each message's usage once, even though the split repeats it
        # across the message's records.
        if not self._first_usage_sighting(msg.get("id")):
            return
        acc = self._subagents.setdefault(agent, _SubAgentAcc())
        acc.turns += 1
        acc.input += int(usage.get("input_tokens", 0) or 0)
        acc.output += int(usage.get("output_tokens", 0) or 0)
        acc.cache_creation += int(usage.get("cache_creation_input_tokens", 0) or 0)
        acc.cache_read += int(usage.get("cache_read_input_tokens", 0) or 0)
        acc.by_model.setdefault(_model_of(msg), Tokens()).add(usage)
        day_slice = self._day_slice(rec.get("timestamp"))
        if day_slice is not None:
            day_slice.subagents.setdefault(_model_of(msg), Tokens()).add(usage)

    def _day_slice(self, timestamp) -> DaySlice | None:
        """The slice a record stamped ``timestamp`` falls in, or ``None`` when it
        is unstamped or outside the window."""
        stamp = utc_stamp(timestamp)
        if (
            stamp is None
            or (self.since is not None and stamp < self.since)
            or (self.until is not None and stamp >= self.until)
        ):
            return None
        return self.days.setdefault(stamp[:10], DaySlice())

    def _slice_main(self, rec: dict, usage: dict, model: str) -> None:
        """Slice one billed main-session message by its UTC day, marking the
        day's first request after the session's first day as the re-warm."""
        stamp = utc_stamp(rec.get("timestamp"))
        if stamp is None:
            return
        day = stamp[:10]
        rewarm = self._last_main_day is not None and day != self._last_main_day
        prefix = sum(
            int(usage.get(k, 0) or 0)
            for k in (
                "input_tokens",
                "cache_creation_input_tokens",
                "cache_read_input_tokens",
            )
        )
        # An all-zero usage block is not a request the cache answered, so like
        # the prefix bounds it neither opens a day nor re-warms one.
        if prefix:
            self._last_main_day = day
        day_slice = self._day_slice(rec.get("timestamp"))
        if day_slice is None:
            return
        day_slice.main.setdefault(model, Tokens()).add(usage)
        day_slice.turns += 1
        if rewarm and prefix:
            written = int(usage.get("cache_creation_input_tokens", 0) or 0)
            day_slice.rewarm.setdefault(model, Tokens()).cache_creation += written

    def _observe_bootstrap(self, usage: dict, model: str) -> None:
        """Bill the request to the bootstrap until a marker has ended it; the
        first billed request after is the prefix the bootstrap left behind."""
        if self.boot_ended_by is None:
            self.boot.add(usage, model)
            return
        if self.boot_prefix_after is None:
            prefix = sum(
                int(usage.get(k, 0) or 0)
                for k in (
                    "input_tokens",
                    "cache_creation_input_tokens",
                    "cache_read_input_tokens",
                )
            )
            if prefix:
                self.boot_prefix_after = prefix

    def _record_turn(self, usage: dict, model: str) -> None:
        """One row of the turn record: the prefix and the four token tiers.
        An all-zero usage block (a failed request) is no turn."""
        tokens = Tokens()
        tokens.add(usage)
        if not tokens.billable():
            return
        if self.boot_ended_by is None:
            self.boot_rows += 1
        self.turn_rows.append(
            {
                "model": model,
                "prefix": tokens.input + tokens.cache_creation + tokens.cache_read,
                "input": tokens.input,
                "output": tokens.output,
                "cache_creation": tokens.cache_creation,
                "cache_read": tokens.cache_read,
            }
        )

    def _observe_compaction(self, rec: dict) -> None:
        """Count a compaction boundary the harness wrote; only an ``auto`` one
        (or one naming no trigger) is a defect for a cycling role."""
        if rec.get("type") != "system" or rec.get("subtype") != "compact_boundary":
            return
        meta = rec.get("compactMetadata")
        trigger = meta.get("trigger") if isinstance(meta, dict) else None
        if trigger != "manual":
            self.compactions += 1

    def _first_usage_sighting(self, msg_id) -> bool:
        """Whether this message's usage has not yet been counted. A message
        without an id can't be deduped, so it always counts (the common path
        always carries one).
        """
        if not isinstance(msg_id, str) or not msg_id:
            return True
        if msg_id in self._counted_messages:
            return False
        self._counted_messages.add(msg_id)
        return True

    def _ingest_main_record(self, rec) -> None:
        if not isinstance(rec, dict) or rec.get("type") == API_REQUEST_BLOB:
            return
        if self.cwd is None:
            cwd = rec.get("cwd")
            if isinstance(cwd, str) and cwd.strip():
                self.cwd = cwd.strip()
        self._observe_compaction(rec)
        self.friction.observe(rec)
        self.wait.observe(rec, utc_stamp(rec.get("timestamp")))
        self.flows.observe(rec, utc_stamp(rec.get("timestamp")))
        attachment = rec.get("attachment")
        if isinstance(attachment, dict):
            self._ingest_attachment(rec, attachment)
        msg = rec.get("message")
        if not isinstance(msg, dict):
            return
        usage = msg.get("usage")
        if isinstance(usage, dict):
            # Sum usage once per logical message, not once per content-block
            # record (which repeats the same usage).
            if self._first_usage_sighting(msg.get("id")):
                self.totals.add(usage, _model_of(msg))
                self._observe_bootstrap(usage, _model_of(msg))
                self._record_turn(usage, _model_of(msg))
                self.cold.observe(rec.get("timestamp"), usage, _model_of(msg))
                self._slice_main(rec, usage, _model_of(msg))
                self._close_request(usage)
        content = msg.get("content")
        if rec.get("type") == "user" and content is not None:
            self._bytes_since_request += prose_len(content)
            if rec.get("isMeta"):
                self._ingest_skill_body(content)
        # The content array is walked on *every* record (tool_use items are
        # idempotent in `pending`; tool_results live in separate user records),
        # so attribution is unaffected by the per-message split.
        if not isinstance(content, list):
            return
        for item in content:
            if isinstance(item, dict):
                self._ingest_content_item(item)

    def _ingest_attachment(self, rec: dict, attachment: dict) -> None:
        """Record the instruction prose an attachment makes resident: the
        instructions files (the project file and the memory index) and the
        skills listing, initial or a later delta; the connected servers' share
        goes to the instruction-load meter. Every attachment's rendered text
        also counts toward the bytes between two requests.
        """
        rendered_list = rec.get("rendered")
        for rendered in rendered_list if isinstance(rendered_list, list) else []:
            if isinstance(rendered, dict):
                self._bytes_since_request += value_len(rendered.get("content", ""))
        self.instruction.observe_attachment(attachment)
        kind = attachment.get("type")
        files = attachment.get("files")
        if kind == "instructions" and isinstance(files, list):
            for f in files:
                if not isinstance(f, dict) or not isinstance(f.get("content"), str):
                    continue
                path = f.get("path")
                label = Path(path).name if isinstance(path, str) else "instructions"
                if isinstance(f.get("type"), str):
                    label = f"{label} ({f['type']})"
                self._add_resident("instructions", label, value_len(f["content"]))
                if self.boot_ended_by is None:
                    self.boot_figs.add("instructions", value_len(f["content"]))
        elif kind == "skill_listing":
            content = attachment.get("content")
            if isinstance(content, str):
                label = "initial" if attachment.get("isInitial") else "delta"
                self._add_resident("skill-listing", label, value_len(content))
                if self.boot_ended_by is None:
                    self.boot_figs.add("skills", value_len(content))

    def _ingest_skill_body(self, content) -> None:
        """Record an invoked skill's entry file, which arrives as an ``isMeta``
        user record opening with :data:`SKILL_BODY_PREFIX`. The injected text,
        not the file on disk, is what the prefix carried, so it is what's
        measured: it survives the worktree being pruned, and it is exactly
        what the prefix carried, header line and any uncommitted edits
        included.
        """
        if isinstance(content, list):
            texts = [
                i.get("text")
                for i in content
                if isinstance(i, dict) and isinstance(i.get("text"), str)
            ]
            text = texts[0] if texts else ""
        else:
            text = content if isinstance(content, str) else ""
        if not text.startswith(SKILL_BODY_PREFIX):
            return
        skill_dir = text[len(SKILL_BODY_PREFIX) :].split("\n", 1)[0].strip()
        size = value_len(text)
        self._add_resident("skill", Path(skill_dir).name or "skill", size)
        if self.boot_ended_by is None:
            self.boot_figs.add("skills", size)
        self._injected_since_request += size

    def _add_resident(self, kind: str, label: str, size: int) -> None:
        self._resident.append(
            ResidentLine(
                kind=kind, label=label, bytes=size, injected_after=self.totals.turns
            )
        )

    def _close_request(self, usage: dict) -> None:
        """Take a calibration sample if the gap this request closes was
        dominated by a skill injection, then start the next gap.

        The new prefix less the last request's prefix and output is the real
        token cost of every user-side record in between. An all-zero usage
        block carries no prefix, so like the prefix bounds it is skipped.

        Two biases remain, and the dominance test, comparing bytes with bytes,
        sees neither. Attachments recorded without rendered text (mostly
        one-line hook acknowledgements) add tokens but no bytes. And if the
        last request's thinking is not replayed, subtracting all of its output
        understates the delta. Both are small next to a skill body: 93 output
        tokens against 102.7k on the first measured `review-pr` sample.
        """
        prefix = (
            int(usage.get("input_tokens", 0) or 0)
            + int(usage.get("cache_creation_input_tokens", 0) or 0)
            + int(usage.get("cache_read_input_tokens", 0) or 0)
        )
        if not prefix:
            return
        between = self._bytes_since_request
        injected = self._injected_since_request
        if (
            self._last_request_end is not None
            and injected
            and injected >= CALIBRATION_MIN_SHARE * between
        ):
            delta = prefix - self._last_request_end
            # A shrink is a compaction, not a measurement.
            if delta > 0:
                self._calibration_bytes += between
                self._calibration_tokens += delta
                self._calibration_samples += 1
        self._last_request_end = prefix + int(usage.get("output_tokens", 0) or 0)
        self._bytes_since_request = 0
        self._injected_since_request = 0

    def _ingest_content_item(self, item: dict) -> None:
        kind = item.get("type")
        if kind == "tool_use":
            tid = item.get("id")
            name = item.get("name")
            if not isinstance(tid, str) or not isinstance(name, str):
                return
            label = tool_label(name, item.get("input"))
            self._pending[tid] = _ToolCall(name=name, label=label)
            self.instruction.observe_tool_use(tid, name, item.get("input"))
            if self.boot_ended_by is None:
                self.boot_ended_by = bootstrap_marker.marker(name, item.get("input"))
            self.boot_figs.observe_tool_use(
                tid, name, item.get("input"), self.boot_ended_by is None
            )
            if name == "Bash" and tid not in self._counted_bash_ids:
                self._counted_bash_ids.add(tid)
                command = (item.get("input") or {}).get("command")
                # The cycle ask answered no runs the snooze.
                if isinstance(command, str) and SNOOZE_RE.search(command):
                    self.snoozes += 1
                self._record_bash_signature(tid, item.get("input"))
        elif kind == "tool_result":
            tid = item.get("tool_use_id")
            if not isinstance(tid, str):
                return
            content = item.get("content")
            byte_len = value_len(content) if content is not None else 0
            self.instruction.observe_tool_result(
                tid, byte_len, instruction_load.result_text(content)
            )
            self.boot_figs.observe_tool_result(
                tid,
                byte_len,
                instruction_load.result_text(content),
                len(self.turn_rows),
            )
            call = self._pending.pop(tid, None)
            if call is not None:
                name, label = call.name, call.label
            else:
                name, label = "unknown", ""
            entry = self._by_tool.get(name)
            if entry is None:
                entry = ToolLine(name=name)
                self._by_tool[name] = entry
            entry.calls += 1
            entry.result_bytes += byte_len
            self._sinks.append(SinkLine(name=name, label=label, bytes=byte_len))
            # Attribute a Bash result's size back to its command shape, so the
            # hardening table can rank by bytes rather than by call count.
            sig = self._bash_sig_by_id.pop(tid, None)
            if sig is not None:
                self._bash_shapes[sig].result_bytes += byte_len

    def _record_bash_signature(self, tool_use_id: str, input_obj) -> None:
        if not isinstance(input_obj, dict):
            return
        command = input_obj.get("command")
        if not isinstance(command, str):
            return
        sig = bash_signature(command)
        if not sig:
            return
        shape = self._bash_shapes.setdefault(sig, _BashShape())
        shape.count += 1
        # Sticky: once any invocation of a shape went through the quiet runner,
        # the shape is a wall-clock candidate. A single unwrapped call among ten
        # wrapped ones is a slip, not a re-classification — and the large result
        # it produced still shows up through the bytes-based `cost_kind` check.
        if RUN_QUIET_MARKER in command:
            shape.via_run_quiet = True
        self._bash_sig_by_id[tool_use_id] = sig

    # -- finishing -------------------------------------------------------- #

    def finish(
        self, substrate: str | None = None, session_id: str | None = None
    ) -> dict:
        """Rank and truncate into the final report dict.

        ``substrate`` overrides the marker lookup; passing ``None`` (the
        default) resolves it from the session's own record (by
        ``session_id``) or its recorded working directory.
        """
        total_input = self.totals.total_input()
        cache_hit_rate = (
            0.0 if total_input == 0 else self.totals.cache_read / total_input
        )

        tools = sorted(
            self._by_tool.values(),
            key=lambda t: (-t.result_bytes, t.name),
        )
        tools_omitted = max(0, len(tools) - TOP_N)
        tools = tools[:TOP_N]

        sinks = sorted(self._sinks, key=lambda s: (-s.bytes, s.name))
        sinks_omitted = max(0, len(sinks) - TOP_N)
        sinks = sinks[:TOP_N]

        subagents = [
            SubAgentLine(
                agent=agent,
                turns=acc.turns,
                input=acc.input,
                output=acc.output,
                cache_creation=acc.cache_creation,
                cache_read=acc.cache_read,
                by_model=acc.by_model,
            )
            for agent, acc in self._subagents.items()
        ]
        subagents.sort(key=lambda a: (-a.total_input(), a.agent))

        allow = _load_allowlist()
        candidates = [
            HardeningCandidate(
                signature=sig,
                count=shape.count,
                deterministic=is_deterministic_shape(sig),
                result_bytes=shape.result_bytes,
                via_run_quiet=shape.via_run_quiet,
                allowlisted=_is_allowlisted(sig, allow),
            )
            for sig, shape in self._bash_shapes.items()
            if shape.count >= HARDENING_MIN_COUNT
            # The repo's own tools are already the hardened form — see
            # `is_repo_tool_shape`. Their cost shows up in the sinks table.
            and not is_repo_tool_shape(sig)
        ]
        # **By result bytes, not call count.** See `HardeningCandidate` for why
        # count-ranking misled five consecutive sessions. `deterministic` stays a
        # reported column — it says how *portable* a shape is, which is a separate
        # question from how much it cost.
        candidates.sort(key=lambda c: (-c.result_bytes, -c.count, c.signature))
        candidates_omitted = max(0, len(candidates) - HARDENING_TOP_N)
        candidates = candidates[:HARDENING_TOP_N]

        if substrate is None:
            substrate, substrate_reason = resolve_substrate(self.cwd, session_id)
        else:
            substrate_reason = "given explicitly"

        # Sub-agent tokens bill exactly like the main session's, so a fan-out
        # session's cost is mostly theirs — reporting only the main line would
        # understate the very sessions the small-PRs convention targets. They are
        # priced separately as well as summed, so the split stays visible.
        #
        # Every billable model across the main session and its sub-agents is
        # sorted BEFORE anything is priced: the three figures sum the rated
        # models only, and every renderer names each unrated one as excluded,
        # so the partial sum never reads as the whole bill. With no rated
        # billable model at all (the variable unset included), all three are
        # withheld.
        billable: set[str] = set()
        for by_model in [self.totals.by_model, *(s.by_model for s in subagents)]:
            billable.update(m for m, t in by_model.items() if t.billable())
        unpriced_models = sorted(m for m in billable if rates_for(m) is None)
        priced_models = sorted(m for m in billable if rates_for(m) is not None)
        session_cost: Cost | None = None
        subagent_cost: Cost | None = None
        total_cost: Cost | None = None
        if priced_models or not unpriced_models:
            session_cost = Cost.price_by_model(self.totals.by_model, rated_only=True)
            subagent_cost = Cost()
            for line in subagents:
                subagent_cost = subagent_cost.plus(
                    Cost.price_by_model(line.by_model, rated_only=True)
                )
            total_cost = session_cost.plus(subagent_cost)

        resident = self._resident_prose(total_input)
        rebases, day_span = self.friction.finish()
        self.cold.cost = price_or_none(self.cold.by_model)
        flow_runs = self.flows.finish()

        return {
            "totals": self.totals,
            "substrate": substrate,
            "substrate_reason": substrate_reason,
            "cwd": self.cwd,
            "session_cost": session_cost,
            "subagent_cost": subagent_cost,
            "total_cost": total_cost,
            "priced_models": priced_models,
            "unpriced_models": unpriced_models,
            "cache_hit_rate": cache_hit_rate,
            "cold_reloads": self.cold,
            "tools": tools,
            "top_sinks": sinks,
            "subagents": subagents,
            "hardening_candidates": candidates,
            # The raw runs ride along so the digest can rank the day's
            # sessions together; `flow_shapes` is this session's own ranking,
            # whole — the renderers truncate it to `flow_top_n`.
            "flow_runs": flow_runs,
            "flow_shapes": flow_shapes.rank([flow_runs]),
            "flow_top_n": flow_shapes.TOP_N,
            "flow_sessions": 1,
            "resident_prose": resident,
            # Every resident line, not the ranked table's truncated few.
            "instruction_load": self.instruction.finish(
                sum(line.bytes for line in self._resident)
            ),
            # `ended_by` is None when no marker came: the whole session is
            # bootstrap.
            "bootstrap": {
                "ended_by": self.boot_ended_by,
                "totals": self.boot,
                "prefix_after": self.boot_prefix_after,
                "rows": self.boot_rows,
            },
            "boot_figures": self.boot_figs.finish(
                resident.bytes_per_token, self.turn_rows, self.boot_rows
            ),
            "turn_rows": self.turn_rows,
            "compactions": self.compactions,
            "snoozes": self.snoozes,
            "rebases": rebases,
            "rebases_unknown": self.friction.rebase_unknown_count > 0,
            "rebases_unknown_count": self.friction.rebase_unknown_count,
            "opening_rebase_unknown": self.friction.opening_unknown,
            "enqueues_unread": self.friction.enqueue_unread_count,
            "rebase_episodes": self.friction.episodes,
            "reached_review": self.friction._gate_seen,
            "day_span": day_span,
            "wait": self.wait.finish(),
            "days": dict(sorted(self.days.items())),
            "parse_errors": self.parse_errors,
            "tools_omitted": tools_omitted,
            "sinks_omitted": sinks_omitted,
            "candidates_omitted": candidates_omitted,
        }

    def _resident_prose(self, total_input: int) -> ResidentProse:
        if self._calibration_samples:
            ratio = self._calibration_bytes / self._calibration_tokens
        else:
            ratio = float(BYTES_PER_TOKEN)
        lines = []
        for line in self._resident:
            line.turns = max(0, self.totals.turns - line.injected_after)
            lines.append(line)
        by_kind: dict[str, int] = {}
        for line in lines:
            by_kind[line.kind] = by_kind.get(line.kind, 0) + line.byte_turns()
        by_kind = {k: round(v / ratio) for k, v in by_kind.items()}
        token_turns = sum(by_kind.values())
        share = 0.0 if total_input == 0 else token_turns / total_input

        # Resident prose is replayed, never re-written, so the cache-read rate
        # is the one it pays: priced at the model that read the most, and left
        # unpriced when that model has no rate rather than borrowing another's.
        cost: float | None = None
        billable = {m: t for m, t in self.totals.by_model.items() if t.billable()}
        if billable:
            model = max(billable, key=lambda m: (billable[m].cache_read, m))
            rates = rates_for(model)
            if rates is not None:
                cost = token_turns / 1_000_000.0 * rates.cache_read

        lines.sort(key=lambda r: (-r.byte_turns(), r.kind, r.label))
        return ResidentProse(
            lines=lines[:TOP_N],
            omitted=max(0, len(lines) - TOP_N),
            bytes_per_token=ratio,
            samples=self._calibration_samples,
            token_turns=token_turns,
            by_kind=by_kind,
            share=share,
            cost=cost,
        )


# --------------------------------------------------------------------------- #
# Labels and command-shape normalization (mirrors the former Rust helpers).
# --------------------------------------------------------------------------- #


def value_len(v) -> int:
    """Serialized **byte** length of a tool result's ``content`` (UTF-8). A bare
    string is measured directly; any other shape is measured by its JSON
    serialization — an approximation, which is all sink *ranking* needs. Bytes,
    not characters, so the "bytes ÷ 4" token proxy holds for non-ASCII results.
    """
    if isinstance(v, str):
        return len(v.encode("utf-8"))
    try:
        serialized = json.dumps(v, separators=(",", ":"), ensure_ascii=False)
        return len(serialized.encode("utf-8"))
    except (TypeError, ValueError):
        return 0


def prose_len(content) -> int:
    """Byte length of a message's ``content`` as the model reads it: a text
    item by its raw text, anything else by :func:`value_len`. Serializing a
    text item would count each escaped newline twice, which on a prose-heavy
    skill body skews the bytes-per-token calibration it feeds.
    """
    if not isinstance(content, list):
        return value_len(content)
    return sum(
        value_len(item["text"])
        if isinstance(item, dict) and isinstance(item.get("text"), str)
        else value_len(item)
        for item in content
    )


def _pick(input_obj: dict, keys: list[str]):
    for key in keys:
        val = input_obj.get(key)
        if isinstance(val, str):
            return val
    return None


def tool_label(name: str, input_obj) -> str:
    """A short, human-readable label for a tool call, drawn from the field of
    its input that identifies the work: the path for file tools, the command for
    Bash, the method/query for an MCP call. Paths keep their tail (the
    filename); everything else keeps its head (the command verb).
    """
    if not isinstance(input_obj, dict):
        return ""
    if name in ("Read", "Edit", "Write", "NotebookEdit"):
        picked = _pick(input_obj, ["file_path", "notebook_path"])
        return shorten_tail(picked) if picked else ""
    if name == "Bash":
        picked = _pick(input_obj, ["command"])
        return shorten_head(picked) if picked else ""
    if name.startswith("mcp__"):
        # MCP inputs vary; the string-valued fields that best identify the call
        # are the method/query/id. (Numeric fields like `pullNumber` can't be a
        # label.)
        picked = _pick(input_obj, ["method", "query", "id"])
        return shorten_head(picked) if picked else ""
    picked = _pick(
        input_obj,
        ["file_path", "command", "pattern", "query", "url", "description"],
    )
    return shorten_head(picked) if picked else ""


def shorten_head(s: str) -> str:
    """Keep the head of a value, marking truncation with a trailing ellipsis."""
    s = " ".join(s.split())
    if len(s) <= LABEL_WIDTH:
        return s
    return s[: LABEL_WIDTH - 1] + "…"


def shorten_tail(s: str) -> str:
    """Keep the tail of a value (the filename of a path), marking truncation
    with a leading ellipsis.
    """
    if len(s) <= LABEL_WIDTH:
        return s
    return "…" + s[len(s) - (LABEL_WIDTH - 1) :]


# Leading `NAME=value` environment assignments to strip before reading the verb.
_ENV_ASSIGN = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")

# How many stable head tokens (program + subcommands) a signature keeps.
_SIGNATURE_TOKENS = 3

# git subcommands that are deterministic local string/path/metadata logic — the
# kind of step worth hardening into a tool — as opposed to network or build ops.
_GIT_LOCAL_SUBCOMMANDS = {
    "worktree",
    "branch",
    "rev-parse",
    "symbolic-ref",
    "config",
    "ls-files",
    "status",
    "show",
    "log",
    "diff",
    "describe",
}

# Programs whose every invocation is deterministic string/env logic.
_DETERMINISTIC_PROGRAMS = {"printenv", "basename", "dirname"}

# Script interpreters, whose *script* names the shape rather than the
# interpreter — otherwise every repo tool collapses into one shape.
# Matched by regex rather than an enumerated set so a new point release
# (`python3.13`) doesn't silently fall back to the collapsing behavior.
_INTERPRETER_RE = re.compile(r"^(?:python(?:\d+(?:\.\d+)?)?|node|deno|bun)$")

# Script suffixes an interpreter can be given. `node`/`deno`/`bun` were in the
# interpreter set while only `.py` was recognized, so a `node foo.js` call
# collapsed to a bare `node` — the exact bug this naming exists to fix, left
# standing for the non-Python entries.
_SCRIPT_SUFFIXES = (".py", ".js", ".mjs", ".cjs", ".ts")


def is_repo_tool_shape(signature: str) -> bool:
    """Whether a signature names one of the repo's own committed skill-tools.

    These are excluded from the hardening table because they are **already the
    hardened form**: the tooling convention says a settled workflow becomes a
    Python tool under ``.claude/tools/``, and these are the result. Nominating
    them reads as "port this into a tool" about a tool, and it crowded out real
    candidates in three separate sessions. Their *results* can still be a
    genuine token sink — that is what the sinks table is for.
    """
    program = signature.split()[0] if signature.split() else ""
    # `.py` only, deliberately narrower than `_SCRIPT_SUFFIXES`. That set
    # exists so every script is *named* by its script; this exclusion is the
    # different question of whether the script is one of the repo's own
    # `.claude/tools/` Python tools. A `node …/build.mjs` should be named
    # after its script AND still be eligible as a hardening candidate.
    return program.endswith(".py")


def _is_subcommand_word(tok: str) -> bool:
    """A stable subcommand word: lowercase ASCII letters and hyphens only, no
    digits — so ``worktree`` / ``list`` / ``pull`` qualify but a specific arg
    (``worktree-eng-1``, ``LINEAR_TEAM_ID``, ``main..HEAD``) does not.
    """
    stripped = tok.replace("-", "")
    return (
        bool(stripped) and stripped.isascii() and stripped.isalpha() and tok.islower()
    )


def _unwrap_run_quiet(tokens: list[str]) -> list[str]:
    """Drop a ``… run_quiet.py --`` prefix, returning the wrapped command.

    Conservative on purpose: it unwraps only when the marker is followed by an
    explicit ``--`` separator, which is the documented invocation. A
    ``run_quiet.py`` appearing as an *argument* to something else (a `git add`
    of the tool, say) has no such separator and is left alone.
    """
    if not any(RUN_QUIET_MARKER in tok for tok in tokens):
        return tokens
    try:
        marker = next(i for i, tok in enumerate(tokens) if RUN_QUIET_MARKER in tok)
        sep = tokens.index("--", marker)
    except (StopIteration, ValueError):
        return tokens
    return tokens[sep + 1 :]


def bash_signature(command: str) -> str:
    """Normalize a Bash command to a stable shape for grouping repeats.

    Strips leading ``NAME=value`` env assignments, then keeps the program name
    and the leading run of subcommand words, skipping flags and path-like
    tokens (a flag value or a ``-C`` target) and stopping at the first concrete
    argument (an uppercase name, a token with digits, a quoted value). So
    ``git worktree list --porcelain`` → ``git worktree list``,
    ``git -C /repo pull --ff-only`` → ``git pull``,
    ``git branch -m worktree-eng-1 eng-1`` → ``git branch``, and
    ``printenv LINEAR_TEAM_ID`` → ``printenv``. Returns "" for an empty command.

    A ``run_quiet.py --`` wrapper is **unwrapped** first, so the shape is the
    command that actually ran: ``python3 .claude/tools/run_quiet.py -- make
    lint`` → ``make lint``. Without that, the normalizer fused the wrapper with
    its payload and emitted nonsense like ``python3 make lint`` /
    ``python3 pnpm frontend`` — the tool path is skipped as a path token and the
    ``--`` as a flag, leaving ``python3`` glued to the wrapped program. Besides
    being unreadable, it grouped unrelated commands together and risked
    nominating the wrapper itself as a hardening candidate. The wall-clock
    ``cost`` label is unaffected: ``via_run_quiet`` is set from the raw command
    text, not from this signature.

    A **script invocation is named by its script**, for the same reason:
    ``python3 .claude/tools/search_source.py 'pat'`` → ``search_source.py``,
    not a bare ``python3``. The interpreter's argument is a path, so the
    generic path-skipping rule would drop it and collapse *every* repo tool
    into one ``python3`` shape — which three separate sessions then reported
    as their top hardening candidate, at ~5k over 19 calls in one and ~10.4k
    over 11 in another. That reads as "harden this" when these already **are**
    the hardened form and the cost lives entirely in their results.
    """
    tokens = command.split()
    # Drop any leading environment assignments (`FOO=bar cmd …`).
    while tokens and _ENV_ASSIGN.match(tokens[0]):
        tokens.pop(0)
    tokens = _unwrap_run_quiet(tokens)
    if not tokens:
        return ""
    # By basename, so an absolute interpreter (`/opt/homebrew/bin/python3`)
    # names its script too rather than standing as one opaque shape.
    if _INTERPRETER_RE.match(Path(tokens[0]).name):
        module_mode = False
        for i, tok in enumerate(tokens[1:], start=1):
            if tok in ("-m", "--module"):
                module_mode = True
                continue
            if tok.startswith("-"):
                continue  # any other interpreter flag isn't the script
            if module_mode:
                # `python3 -m unittest …` → `unittest`. Without this the head
                # stayed a bare `python3`, so every `-m` invocation collapsed
                # into one shape — the same defect the script case fixes.
                tokens = [tok, *tokens[i + 1 :]]
            elif tok.endswith(_SCRIPT_SUFFIXES):
                tokens = [tok.rsplit("/", 1)[-1], *tokens[i + 1 :]]
            break
    head = [tokens[0]]
    for tok in tokens[1:]:
        if len(head) >= _SIGNATURE_TOKENS:
            break
        if tok.startswith("-"):
            continue  # a flag isn't part of the shape; keep scanning
        if "/" in tok:
            continue  # a path (flag value or target dir); keep scanning
        if _is_subcommand_word(tok):
            head.append(tok)
            continue
        break  # a concrete argument ends the stable head
    return " ".join(head)


def is_deterministic_shape(signature: str) -> bool:
    """Whether a command signature is deterministic string/path/env logic — a
    strong candidate to port into a tool (per ``CLAUDE.md`` → "Skill tooling").
    """
    tokens = signature.split()
    if not tokens:
        return False
    program = tokens[0]
    if program in _DETERMINISTIC_PROGRAMS:
        return True
    if program == "git":
        for tok in tokens[1:]:
            if tok in _GIT_LOCAL_SUBCOMMANDS:
                return True
        return False
    return False


# --------------------------------------------------------------------------- #
# Rendering.
# --------------------------------------------------------------------------- #


def human(n: int) -> str:
    """Format a token count compactly: ``1.2k``, ``3.4M``, or the bare number."""
    if n >= 1_000_000:
        return f"{n / 1_000_000:.1f}M"
    if n >= 1_000:
        return f"{n / 1_000:.1f}k"
    return str(n)


def money(dollars: float) -> str:
    """Format a dollar amount, keeping cents legible for a cheap session."""
    if dollars >= 10.0:
        return f"${dollars:.0f}"
    if dollars >= 1.0:
        return f"${dollars:.2f}"
    return f"${dollars:.3f}"


def excluding(unpriced: list[str]) -> str:
    """``excluding <model>, no rate`` for each unrated model, comma-joined: the
    clause every partial figure carries, so it never reads as the whole bill."""
    return ", ".join(f"excluding {m}, no rate" for m in unpriced)


def withheld(unpriced: list[str]) -> str:
    """The figure when no billable model has a rate."""
    return "withheld, no rate for " + ", ".join(unpriced)


def _resident_headline(resident: ResidentProse, substrate: str) -> str:
    """The resident-prose line, rendered beside prefix growth. Its dollar
    figure follows the headline's rule: never when a model is unpriced, and
    labelled not billed on a subscription session.
    """
    parts = " · ".join(
        f"{kind} {human(tokens)}"
        for kind, tokens in sorted(resident.by_kind.items(), key=lambda kv: -kv[1])
    )
    line = "**Resident instruction prose**: ≈{} token-turns, {:.0f}% of all input ({})".format(
        human(resident.token_turns), resident.share * 100.0, parts
    )
    if resident.cost is not None:
        line += f", about {money(resident.cost)} at the cache-read rate"
        if substrate != SUBSTRATE_BEDROCK:
            line += f" ({NOT_BILLED})"
    if resident.samples:
        ratio = "{:.2f} bytes/token, calibrated from {} skill injection(s)".format(
            resident.bytes_per_token, resident.samples
        )
    else:
        ratio = f"{BYTES_PER_TOKEN} bytes/token assumed, no injection to calibrate on"
    line += f"; {ratio}\n"
    if resident.is_lever():
        line += (
            f"**Lever**: resident prose clears the {RESIDENT_LEVER_SHARE:.0%} "
            "share bar — the fold auditor weighs it from the digest.\n"
        )
    return line


def _after(tokens: int, cost: float | None) -> str:
    priced = "" if cost is None else f"{money(cost)}, "
    return f"{priced}{human(tokens)} tokens"


def _rebase_line(events: list[FrictionEvent], unknown: int = 0) -> str:
    """The rebase count, each event with the main-session spend after it.

    `unknown` (how many rebase tool runs went to the background, their result
    unread) marks the count incomplete rather than printing it as whole, and
    says how many; every event that was seen still renders."""
    if unknown == 1:
        seen = " seen, a backgrounded rebase tool not counted"
    elif unknown:
        seen = f" seen, {unknown} backgrounded rebase tools not counted"
    else:
        seen = ""
    if not events:
        return f"**Rebases**: none{seen}\n"
    parts = [
        "{} at {} — {} after".format(
            e.kind,
            f"{e.at[11:16]} UTC" if e.at else "?",
            _after(sum(_tier_sum(t) for t in e.after.values()), e.cost),
        )
        for e in events
    ]
    rebases = sum(1 for e in events if e.kind == "rebase")
    return (
        f"**Rebases**: {rebases} rebase(s){seen},"
        f" {len(events) - rebases} re-enqueue(s)"
        " — " + "; ".join(parts) + "\n"
    )


def _day_span_line(span: DaySpan) -> str:
    """The first and last stamps, the longest idle gap and the share after it."""
    line = "**Day span**: {} → {} UTC{}".format(
        span.first[:16],
        (span.last or span.first)[:16],
        " (spans UTC days)" if span.spans_days() else "",
    )
    if span.gap_seconds:
        share = f"{span.share_tokens:.0%} of tokens"
        if span.share_cost is not None:
            share += f", {span.share_cost:.0%} of dollars"
        line += "; longest idle gap {:.1f}h from {}{} — {} after it ({})".format(
            span.gap_seconds / 3600,
            (span.gap_start or "")[:16],
            f" — STALLED (≥ {STALL_GAP_HOURS}h)" if span.stalled() else "",
            _after(span.after_tokens, span.after_cost),
            share,
        )
    return line + "\n"


def _episode_listing(report: dict) -> str:
    """Each rebase and re-enqueue episode on its own row, as the full report
    lists them under the brief."""
    rows = []
    for ep in report.get("rebase_episodes") or []:
        cost = "-" if ep.cost is None else money(ep.cost)
        rows.append(
            f"- {ep.kind}, {ep.phase}{', conflicted' if ep.conflicted else ''}"
            f"{'' if ep.moved else ', moved nothing'}: {ep.turns} turns, "
            f"{duration(ep.seconds)}, {cost}\n"
        )
    return "**Episodes**:\n" + "".join(rows) if rows else ""


def to_markdown(report: dict, session_label: str, brief: str | None = None) -> str:
    """Render the compact Markdown summary printed by default. ``brief`` is
    `to_brief`'s block, which the report opens with, the episodes listed on
    their own rows beneath it."""
    totals: Totals = report["totals"]
    out: list[str] = []
    out.append(f"## Session metrics — {session_label}\n\n")
    if brief:
        out.append(brief_for_markdown(brief) + "\n")
        listing = _episode_listing(report)
        if listing:
            out.append(listing + "\n")

    # **Dollars first, on both substrates.** The headline is the number the
    # small-PRs convention is trying to drive down, so it leads; a subscription session
    # is priced at the same rates and says it was not billed.
    subscription = report["substrate"] != SUBSTRATE_BEDROCK
    if subscription:
        out.append(
            "**Substrate**: subscription — billed to the Claude subscription, so any "
            f"figure below is {NOT_BILLED}.\n"
        )
    unpriced = report["unpriced_models"]
    if report["total_cost"] is None:
        out.append(
            "**Cost withheld**: no rate for {} — add an entry to `{}` rather than "
            "pricing at another model's rate; substrate {}.\n".format(
                ", ".join(f"`{m}`" for m in unpriced),
                RATES_KEY,
                report["substrate_reason"],
            )
        )
    else:
        total: Cost = report["total_cost"]
        session: Cost = report["session_cost"]
        sub: Cost = report["subagent_cost"]
        verb = "would have cost" if subscription else "cost"
        out.append(f"**This session {verb} about {money(total.total())}** ")
        if unpriced:
            out.append(f"({excluding(unpriced)}) ")
        if sub.total() > 0.0:
            out.append(
                "(main {} + sub-agents {}) ".format(
                    money(session.total()), money(sub.total())
                )
            )
        # Name where the substrate came from on this branch too. Without it an
        # operator-asserted `--substrate bedrock` renders byte-identically to a
        # marker-verified one — on precisely the figure the daily
        # reconciliation consumes, where that provenance is the point.
        #
        out.append(
            "{} — {}; substrate {}.\n".format(
                NOT_BILLED if subscription else "at Bedrock rates",
                "your configured rates for "
                + ", ".join(f"`{m}`" for m in report["priced_models"])
                if report["priced_models"]
                else "no billable tokens",
                report["substrate_reason"],
            )
        )
        # **(all agents)** is load-bearing: these four figures price
        # `total_cost`, which includes sub-agents, while the `**Totals**` line
        # just below counts the main session only. Unlabelled, the two adjacent
        # lines invite a dollars-per-token ratio that is wrong on any fan-out.
        out.append(
            "**Cost breakdown** (all agents): cache-read {} · cache-write {} · "
            "output {} · input {}\n".format(
                money(total.cache_read),
                money(total.cache_write),
                money(total.output),
                money(total.input),
            )
        )

    out.append(
        "**Totals** (main session): input {} · output {} · cache-write {} · "
        "cache-read {} · {} turns\n".format(
            human(totals.input),
            human(totals.output),
            human(totals.cache_creation),
            human(totals.cache_read),
            totals.turns,
        )
    )
    # The growth curve, which is what makes the quadratic legible: every turn
    # replays the whole prefix, so cost tracks the average prefix times turns.
    out.append(
        "**Prefix**: {} → {} ({}{} across {} turns, peak {})\n".format(
            human(totals.prefix_first),
            human(totals.prefix_last),
            "+" if totals.prefix_growth() >= 0 else "−",
            human(abs(totals.prefix_growth())),
            totals.turns,
            human(totals.prefix_max),
        )
    )
    resident: ResidentProse = report["resident_prose"]
    if resident.token_turns:
        out.append(_resident_headline(resident, report["substrate"]))
    out.append(
        "**Cache-hit rate**: {:.0f}% (cache-read ÷ all input)\n".format(
            report["cache_hit_rate"] * 100.0
        )
    )
    cold: ColdReloads = report["cold_reloads"]
    out.append(
        "**Cold reloads**: {} (a gap past the {}-minute TTL, then a cache "
        "write of at least {:.0%} of the prefix){}\n".format(
            cold.count,
            CACHE_TTL_SECONDS // 60,
            COLD_WRITE_SHARE,
            ""
            if not cold.count
            else ", re-writing {} tokens{}".format(
                human(sum(t.cache_creation for t in cold.by_model.values())),
                "" if cold.cost is None else f" ({money(cold.cost)})",
            ),
        )
    )
    out.append(_rebase_line(report["rebases"], report.get("rebases_unknown_count", 0)))
    if report["day_span"].first is not None:
        out.append(_day_span_line(report["day_span"]))
    out.append("\n" + "\n".join(wait_ledger.ledger_lines(report["wait"])))
    if report["parse_errors"] > 0:
        out.append(
            "**Note**: {} transcript line(s) failed to parse and were skipped.\n".format(
                report["parse_errors"]
            )
        )

    tools: list[ToolLine] = report["tools"]
    if tools:
        out.append("\n### Costliest tools (by result size, ≈tokens = bytes ÷ 4)\n\n")
        out.append("| tool | calls | ≈tokens |\n|---|--:|--:|\n")
        for t in tools:
            out.append(
                f"| {t.name} | {t.calls} | {human(t.result_bytes // BYTES_PER_TOKEN)} |\n"
            )
        if report["tools_omitted"] > 0:
            out.append(f"\n_+{report['tools_omitted']} more tool(s) omitted._\n")

    sinks: list[SinkLine] = report["top_sinks"]
    if sinks:
        out.append("\n### Largest single results (≈tokens)\n\n")
        for i, s in enumerate(sinks):
            label = "" if not s.label else f"  `{s.label}`"
            out.append(
                f"{i + 1}. ≈{human(s.bytes // BYTES_PER_TOKEN)}  {s.name}{label}\n"
            )
        if report["sinks_omitted"] > 0:
            out.append(f"\n_+{report['sinks_omitted']} more result(s) omitted._\n")

    if resident.lines and resident.token_turns:
        out.append("\n### Resident instruction prose (by ≈token-turns)\n\n")
        out.append(
            "| prose | kind | bytes | ≈tokens | turns | ≈token-turns |\n"
            "|---|---|--:|--:|--:|--:|\n"
        )
        for r in resident.lines:
            out.append(
                f"| {r.label} | {r.kind} | {human(r.bytes)} | "
                f"{human(round(r.bytes / resident.bytes_per_token))} | {r.turns} | "
                f"{human(round(r.byte_turns() / resident.bytes_per_token))} |\n"
            )
        if resident.omitted > 0:
            out.append(f"\n_+{resident.omitted} more injection(s) omitted._\n")

    subagents: list[SubAgentLine] = report["subagents"]
    if subagents:
        out.append(f"\n### Sub-agents ({len(subagents)})\n\n")
        out.append(
            "| agent | model | turns | ≈input | output |\n|---|---|--:|--:|--:|\n"
        )
        for a in subagents:
            # Code spans, so `<unrecorded>` is not swallowed as an HTML tag.
            models = ", ".join(f"`{m}`" for m in a.models()) or "—"
            out.append(
                f"| {a.agent} | {models} | {a.turns} | {human(a.total_input())} | "
                f"{human(a.output)} |\n"
            )

    candidates: list[HardeningCandidate] = report["hardening_candidates"]
    if candidates:
        out.append(
            "\n### Hardening candidates (repeated command shapes, by result size)\n\n"
        )
        out.append(
            "| command shape | ≈tokens | calls | cost | deterministic |\n"
            "|---|--:|--:|---|:--:|\n"
        )
        for c in candidates:
            mark = "yes" if c.deterministic else "no"
            out.append(
                f"| `{c.signature}` | {human(c.result_bytes // BYTES_PER_TOKEN)} | "
                f"{c.count} | {c.cost_kind()} | {mark} |\n"
            )
        if report["candidates_omitted"] > 0:
            out.append(f"\n_+{report['candidates_omitted']} more shape(s) omitted._\n")
        out.append(
            "\n_`cost`: **context** = a real token sink; **context (failures)** = "
            "already `run_quiet.py`-wrapped, so the bytes are failure tails — the "
            "lever is fewer failed runs, not more redirection; **wall-clock** = "
            "wrapped and quiet, so hardening it buys latency, not tokens; "
            "**prompt-churn** = cheap and fast, but each variant re-prompts; "
            "**covered (no churn)** = the same shape, but the allowlist "
            "already covers it, so nothing re-prompted and there is no "
            "friction to remove._\n"
        )

    flows: list[flow_shapes.FlowShape] = report.get("flow_shapes") or []
    if flows:
        across = report.get("flow_sessions", 1)
        scope = f", across {across} sessions" if across > 1 else ""
        out.append(
            "\n### Flow shapes (repeated judgment-free turn runs, by the prefix "
            f"replay one tool run would save{scope})\n\n"
        )
        out.append("\n".join(flow_shapes.table(flows, report.get("flow_top_n"))))
        out.append(
            "\n\n_A tool run leaves one turn per run; **turns saved** are the "
            "rest, and **≈replay saved** is the prefix those turns re-paid. "
            "`(loop)` folds consecutive identical turns, and an MCP write "
            "repeated over new arguments._\n"
        )

    return "".join(out)


def to_json(report: dict) -> str:
    """Serialize the report to pretty JSON (mirrors the former ``--json``)."""

    def encode(obj):
        if isinstance(obj, Totals):
            return {
                "input": obj.input,
                "output": obj.output,
                "cache_creation": obj.cache_creation,
                "cache_read": obj.cache_read,
                "turns": obj.turns,
                "prefix_first": obj.prefix_first,
                "prefix_last": obj.prefix_last,
                "prefix_max": obj.prefix_max,
                "prefix_growth": obj.prefix_growth(),
                "by_model": obj.by_model,
            }
        if isinstance(obj, Tokens):
            return {
                "input": obj.input,
                "output": obj.output,
                "cache_creation": obj.cache_creation,
                "cache_read": obj.cache_read,
            }
        if isinstance(obj, Cost):
            return {
                "input": round(obj.input, 6),
                "output": round(obj.output, 6),
                "cache_read": round(obj.cache_read, 6),
                "cache_write": round(obj.cache_write, 6),
                "total": round(obj.total(), 6),
            }
        if isinstance(obj, ToolLine):
            return {
                "name": obj.name,
                "calls": obj.calls,
                "result_bytes": obj.result_bytes,
            }
        if isinstance(obj, SinkLine):
            return {"name": obj.name, "label": obj.label, "bytes": obj.bytes}
        if isinstance(obj, SubAgentLine):
            return {
                "agent": obj.agent,
                "turns": obj.turns,
                "input": obj.input,
                "output": obj.output,
                "cache_creation": obj.cache_creation,
                "cache_read": obj.cache_read,
                "models": obj.models(),
                "by_model": obj.by_model,
            }
        if isinstance(obj, HardeningCandidate):
            return {
                "signature": obj.signature,
                "count": obj.count,
                "deterministic": obj.deterministic,
                "result_bytes": obj.result_bytes,
                "avg_bytes": obj.avg_bytes(),
                "via_run_quiet": obj.via_run_quiet,
                "cost_kind": obj.cost_kind(),
            }
        if isinstance(obj, ResidentLine):
            return {
                "kind": obj.kind,
                "label": obj.label,
                "bytes": obj.bytes,
                "turns": obj.turns,
                "byte_turns": obj.byte_turns(),
            }
        if isinstance(obj, instruction_load.InstructionLoad):
            return obj.to_dict()
        if isinstance(obj, ResidentProse):
            return {
                "lines": obj.lines,
                "omitted": obj.omitted,
                "bytes_per_token": round(obj.bytes_per_token, 3),
                "calibration_samples": obj.samples,
                "token_turns": obj.token_turns,
                "by_kind": obj.by_kind,
                "share": round(obj.share, 4),
                "cost": None if obj.cost is None else round(obj.cost, 6),
                "lever": obj.is_lever(),
            }
        if isinstance(obj, FrictionEvent):
            return {
                "kind": obj.kind,
                "at": obj.at,
                "after": obj.after,
                "after_tokens": sum(_tier_sum(t) for t in obj.after.values()),
                "cost": None if obj.cost is None else round(obj.cost, 6),
            }
        if isinstance(obj, RebaseEpisode):
            return obj.to_dict()
        if isinstance(obj, DaySpan):
            return {
                "first": obj.first,
                "last": obj.last,
                "spans_days": obj.spans_days(),
                "gap_seconds": obj.gap_seconds,
                "gap_start": obj.gap_start,
                "gap_end": obj.gap_end,
                "stalled": obj.stalled(),
                "after_tokens": obj.after_tokens,
                "share_tokens": round(obj.share_tokens, 4),
                "after_cost": None
                if obj.after_cost is None
                else round(obj.after_cost, 6),
                "share_cost": None
                if obj.share_cost is None
                else round(obj.share_cost, 4),
            }
        if isinstance(obj, wait_ledger.DimensionLine):
            return wait_ledger.to_dict(obj)
        if isinstance(obj, flow_shapes.FlowShape):
            return obj.to_dict()
        if isinstance(obj, ColdReloads):
            return {
                "count": obj.count,
                "by_model": obj.by_model,
                "cost": None if obj.cost is None else round(obj.cost, 6),
            }
        if isinstance(obj, DaySlice):
            return {
                "main": obj.main,
                "subagents": obj.subagents,
                "turns": obj.turns,
                "rewarm": obj.rewarm,
            }
        raise TypeError(f"not serializable: {type(obj)!r}")

    # The raw runs are the digest's input, not output; the ranking is cut to
    # its top N like the Markdown, the whole series behind `--flows-all`.
    view = {k: v for k, v in report.items() if k != "flow_runs"}
    flows = report.get("flow_shapes") or []
    top_n = report.get("flow_top_n")
    view["flow_shapes"] = flows if top_n is None else flows[:top_n]
    view["flows_omitted"] = len(flows) - len(view["flow_shapes"])
    return json.dumps(view, default=encode, indent=2, ensure_ascii=False)


# --------------------------------------------------------------------------- #
# Transcript resolution and the CLI.
# --------------------------------------------------------------------------- #


def claude_home() -> Path:
    """The Claude home directory: ``CLAUDE_CONFIG_DIR`` if set, else ``~/.claude``."""
    configured = os.environ.get("CLAUDE_CONFIG_DIR", "").strip()
    if configured:
        return Path(configured)
    home = os.environ.get("HOME")
    if not home:
        raise RuntimeError("neither CLAUDE_CONFIG_DIR nor HOME is set")
    return Path(home) / ".claude"


def tag_from_cwd(cwd: str | None) -> str | None:
    """The worktree tag a session ran in, or ``None`` for a base-repo session.

    Derived purely from the path — `claude --worktree` lays a worktree out at
    ``<base>/.claude/worktrees/<tag>``, so the tag is the segment after that
    marker. A base-repo session (which is what every daily-role verb starts) has no
    such segment and so no tag, which is the correct answer rather than a
    failure: it has no marker either.

    **Deliberately not named ``worktree_tag``**, which
    `prune_conversations.py` already uses for a different input domain: that
    one takes a **slug** (a path with ``/`` and ``.`` collapsed to ``-``) plus a
    prefix, this one takes a real path. Two same-named helpers over different
    domains in sibling tools is the kind of collision a reader resolves
    wrongly, so the names are kept distinct instead.
    """
    if not cwd:
        return None
    _, sep, tail = cwd.partition(WORKTREE_SEGMENT)
    if not sep:
        return None
    tag = tail.split("/", 1)[0].strip()
    # The tag is interpolated into a marker path below, so reject outright the
    # names that would leave the marker directory. `split("/")` already rules
    # out a separator, and a NUL raises from the path layer rather than
    # resolving — but both are stated explicitly here rather than relied on as
    # implicit properties, matching how the `--session-id` guard further down
    # this file defends the same shape.
    if tag in {".", ".."} or "\x00" in tag:
        return None
    return tag or None


def base_repo_from_cwd(cwd: str | None) -> Path | None:
    """The base checkout containing a worktree session's cwd, or ``None``.

    The substrate markers live in the **base** repo — one directory shared by
    every worktree, the same way `settings.local.json` resolves — so a worktree
    session has to walk back out to find its own marker.
    """
    if not cwd:
        return None
    head, sep, _ = cwd.partition(WORKTREE_SEGMENT)
    # An empty head is rejected rather than silently reinterpreted: `Path("")`
    # resolves to `.`, which would turn the marker lookup into a RELATIVE read
    # against whatever directory the mining process happens to be run from.
    if not sep or not head:
        return None
    return Path(head)


def read_substrate_marker(cwd: str | None, session_id: str | None = None) -> str | None:
    """The substrate recorded for this session, or ``None``.

    The per-session record (``sessions/<id>``, written at create, never on a resume, by
    `_dropset_session_mark`) wins: it is the only one a base-repo session has, and
    the only one a later relaunch of the same worktree cannot overwrite. A
    session from before it existed falls back to its worktree's tag marker.

    ``None`` means *no marker was found* — a base-repo session, a marker never
    written, or one cleaned up when the worktree was pruned. It is deliberately
    distinct from a marker that says ``anthropic``, so the report can say which of
    the two it is, even though both land on the same headline.
    """
    return _find_substrate_marker(cwd, session_id)[0]


# Which record decided, as `resolve_substrate` names it in its reason.
MARKER_SESSION = "session record"
MARKER_TAG = "worktree tag marker"


def _find_substrate_marker(
    cwd: str | None, session_id: str | None
) -> tuple[str | None, str | None]:
    """``(recorded word, which record held it)``, both ``None`` when neither
    record exists. The lookup behind :func:`read_substrate_marker`."""
    base = base_repo_from_cwd(cwd)
    if session_id:
        # A base-repo session's cwd IS the base checkout.
        root = base if base is not None else (Path(cwd) if cwd else None)
        if root is not None:
            recorded = _read_marker(root / SUBSTRATE_DIR / "sessions" / session_id)
            if recorded is not None:
                return recorded, MARKER_SESSION
    tag = tag_from_cwd(cwd)
    if base is None or not tag:
        return None, None
    recorded = _read_marker(base / SUBSTRATE_DIR / tag)
    return recorded, (MARKER_TAG if recorded is not None else None)


def _read_marker(marker: Path) -> str | None:
    """One marker file's bare word, or ``None`` when absent or unreadable."""
    try:
        recorded = marker.read_text(encoding="utf-8").strip()
    except (OSError, ValueError):
        # `ValueError` is not redundant with `OSError` here, and catching only
        # the latter made this lookup able to kill the whole report: a strict
        # UTF-8 `read_text` raises `UnicodeDecodeError` (a `ValueError`) on a
        # malformed marker, and nothing up the call chain handles it. The writer
        # in `.claude/shell/init.zsh` is a plain truncating redirect rather than
        # an atomic rename, so a torn write is the realistic producer of one.
        # Degrading to the subscription here is what makes the documented
        # fail-toward-subscription policy true for malformed content as well as for a missing file.
        return None
    return recorded or None


def resolve_substrate(
    cwd: str | None, session_id: str | None = None
) -> tuple[str, str]:
    """Decide a session's billing substrate, returning ``(substrate, reason)``.

    **The transcript cannot answer this, which is why the marker is consulted
    at all.** Measured on a Bedrock worker session (2026-09-14): its transcript
    records ``message.model`` as the plain ``claude-opus-5``, byte-identical to
    what a subscription Opus session records, and no region-prefixed or
    inference-profile form appears in any local transcript. Nor is the model *name* a usable
    proxy, since the advisor verbs (`schedule`, `curate`, `architect`) also run on Opus. The
    only durable signal is the marker a launch writes, which is exactly what the
    resume verbs already steer by.

    **Absent reads as the subscription**, matching `_dropset_substrate_read` in
    `.claude/shell/init.zsh` and for a sharper reason here: a subscription figure is
    labelled not billed and kept out of the Bedrock reconciliation, so an
    unknown substrate degrades to a figure nobody reads as a charge rather than
    to a charge the bill never made.
    """
    recorded, source = _find_substrate_marker(cwd, session_id)
    if recorded == SUBSTRATE_BEDROCK:
        return SUBSTRATE_BEDROCK, f"recorded by the launch verb ({source})"
    if recorded in (RETIRED_SEAT, SUBSTRATE_ANTHROPIC):
        return SUBSTRATE_SUBSCRIPTION, f"recorded by the launch verb ({source})"
    if recorded is None:
        if tag_from_cwd(cwd) is None:
            if base_repo_from_cwd(cwd) is None:
                return SUBSTRATE_SUBSCRIPTION, (
                    "base-repo session with no session record, which reads as the subscription"
                )
            # Inside the worktrees directory but carrying no tag component. That
            # is a malformed path, not a base-repo session, so it does not get
            # the base-repo reason string.
            return (
                SUBSTRATE_SUBSCRIPTION,
                "no worktree tag in the path, which reads as the subscription",
            )
        return (
            SUBSTRATE_SUBSCRIPTION,
            "no substrate marker found, which reads as the subscription",
        )
    # A marker holding something unrecognized: treat it as unknown rather than
    # guessing, and fail toward the branch that prints no dollars. Truncated
    # because this string reaches the report, and an unexpected file at that
    # path should not have its whole body echoed into it.
    return (
        SUBSTRATE_SUBSCRIPTION,
        f"unrecognized marker {recorded[:32]!r}, treated as the subscription",
    )


def slugify(path: Path) -> str:
    """Claude Code names each project's transcript directory after the working
    directory, replacing every ``/`` and ``.`` with ``-``.
    """
    return "".join("-" if c in "/." else c for c in str(path))


def resolve_transcript(session_id: str) -> Path:
    """Resolve a session id to its transcript file. Tries the slug of the
    current working directory first (the common case), then scans every project
    directory for ``<session-id>.jsonl`` — so a worktree whose slug differs from
    the cwd still resolves.
    """
    projects = claude_home() / "projects"
    file_name = f"{session_id}.jsonl"

    cwd = Path.cwd()
    primary = projects / slugify(cwd) / file_name
    if primary.is_file():
        return primary

    if not projects.is_dir():
        raise FileNotFoundError(f"reading projects directory {projects}")
    for entry in projects.iterdir():
        candidate = entry / file_name
        if candidate.is_file():
            return candidate
    raise FileNotFoundError(f"no transcript {file_name} found under {projects}")


def agent_label(jsonl: Path) -> str:
    """A human label for a sub-agent: the ``description`` (else the
    ``agentType``) from the sibling ``<stem>.meta.json``, falling back to the
    file stem when the sidecar is absent or malformed.
    """
    stem = jsonl.stem or "agent"
    meta_path = jsonl.with_name(f"{stem}.meta.json")
    try:
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return stem
    if isinstance(meta, dict):
        for key in ("description", "agentType"):
            val = meta.get(key)
            if isinstance(val, str) and val.strip():
                return val
    return stem


def _read_lines(path: Path):
    """Yield a file's lines, skipping any that can't be decoded (a partial
    trailing write, say) so accounting never aborts on a malformed tail.
    """
    with path.open("r", encoding="utf-8", errors="replace") as handle:
        yield from handle


def aggregate(
    transcript: Path,
    session_id: str,
    substrate: str | None = None,
    since: str | None = None,
    until: str | None = None,
) -> dict:
    """Stream the main transcript and every sub-agent transcript into a report.
    ``since`` and ``until`` bound the day slices only (see
    `SessionAggregator`)."""
    agg = SessionAggregator(since, until)
    for line in _read_lines(transcript):
        agg.ingest_main_line(line)

    # Sub-agent transcripts live in `<transcript-dir>/<session-id>/subagents/`.
    subagents_dir = transcript.parent / session_id / "subagents"
    if subagents_dir.is_dir():
        for entry in subagents_dir.iterdir():
            if entry.suffix != ".jsonl":
                continue
            label = agent_label(entry)
            for line in _read_lines(entry):
                agg.ingest_subagent_line(label, line)

    return agg.finish(substrate, session_id)


SESSION_ID_ENV = "CLAUDE_SESSION_ID"

#: How recently a transcript must have been written to be the running
#: session's. A live session appends to its transcript every turn, and the
#: tool call asking is itself a turn, so its own file is seconds old.
NEWEST_WINDOW_S = 300


def newest_transcript_id(
    cwd: Path | None = None, now: float | None = None
) -> tuple[str | None, str | None]:
    """The running session's id from its transcript, when no id was named.

    The cwd's project directory's top-level ``*.jsonl`` files modified within
    :data:`NEWEST_WINDOW_S`: exactly one is ``(stem, "newest")``; two or more
    is ``(None, "ambiguous")`` (another session in the same directory, so
    picking one would price the wrong session); none is ``(None, None)``.
    """
    directory = claude_home() / "projects" / slugify(cwd or Path.cwd())
    floor = (time.time() if now is None else now) - NEWEST_WINDOW_S
    try:
        recent = [
            p.stem
            for p in directory.glob("*.jsonl")
            if p.is_file() and p.stat().st_mtime >= floor
        ]
    except OSError:
        return None, None
    if len(recent) == 1:
        return recent[0], "newest"
    return None, ("ambiguous" if recent else None)


def resolve_session_id(
    explicit: str | None, environ: dict[str, str] | None = None
) -> tuple[str | None, str | None]:
    """The session id and the path that answered: ``(id, "flag")`` for an
    explicit ``--session-id``, ``(id, "env")`` for a non-empty
    ``$CLAUDE_SESSION_ID`` (every launch verb exports it), else
    :func:`newest_transcript_id` — a ``--continue`` or picker resume names no
    id, so the variable is empty there, and the transcript the session is
    writing answers instead: ``(id, "newest")``, or ``(None, "ambiguous")`` /
    ``(None, None)`` when it cannot. Shared with ``close_session.py``, so the
    close tail needs no ``printenv`` turn and no id dug out by hand.
    """
    if explicit:
        return explicit, "flag"
    env = (os.environ if environ is None else environ).get(SESSION_ID_ENV, "")
    if env.strip():
        return env.strip(), "env"
    return newest_transcript_id()


def short_id(session_id: str) -> str:
    """The first segment of a UUID — enough to identify the session without
    printing the whole id.
    """
    return session_id.split("-", 1)[0] or session_id


def kilo(n: int) -> str:
    """A token count as the brief's fifth line writes it: ``412K``, ``1.2M``,
    or the bare number under a thousand."""
    thousands = round(n / 1_000)
    if thousands >= 1_000:
        return f"{n / 1_000_000:.1f}M"
    if n >= 1_000:
        return f"{thousands}K"
    return str(n)


def rebase_count(report: dict) -> int | None:
    """The rebases a build session ran, from the transcript: its own ``git
    rebase`` / ``git pull --rebase`` calls and the committed tools that
    rebase in a subprocess (review-pr's, init-pr's bootstrap), each judged by
    its result, a no-op excluded. ``None`` for a session with no branch (a
    base-repo cwd), or when the count cannot be taken: a rebase tool ran in
    the background, its result in a file the walk never reads. A hand rebase
    outside the session is not seen."""
    if tag_from_cwd(report.get("cwd")) is None or report.get("rebases_unknown"):
        return None
    return sum(1 for e in report["rebases"] if e.kind == "rebase")


def build_line(rebases: int | None, changed: int | None) -> str | None:
    """``3 rebases · 1,348 changed lines``, each figure left out when it does
    not apply (``None``, or zero changed lines; zero rebases only beside zero
    changed lines, a worktree session that built no PR), and ``None`` when
    neither prints."""
    parts = []
    if rebases is not None and (rebases or changed):
        parts.append(f"{rebases} rebase{'' if rebases == 1 else 's'}")
    if changed:
        parts.append(f"{changed:,} changed lines")
    return " · ".join(parts) or None


def _heaviest_models(by_model: dict[str, Tokens]) -> list[str]:
    """The billable models in a split, heaviest first."""
    return SubAgentLine(agent="", by_model=by_model).models()


DEFAULT_PR_TARGET = 1_000
# The planned PR size is one dev config key per kind of task; a launch with no
# recorded kind plans as a product task.
TARGET_KEYS = {
    "claude": "breakdown.pr_target_lines_claude",
    "product": "breakdown.pr_target_lines_product",
}


def target_key(kind: str | None) -> str:
    """The dev config key holding the planned PR size for a task's kind."""
    return TARGET_KEYS.get(kind or "", TARGET_KEYS["product"])


BRIEF_LABEL_WIDTH = 16
# A daily role's verb as the brief's Role row names it; a task is named by its
# launch kind too, and a verb outside the table prints as its own name.
ROLE_NAMES = {
    "task": "task",
    "chore": "Chore",
    "architect": "Architect",
    "schedule": "Scheduler",
    "curate": "Curator",
    "audit": "Auditor",
    "analyze": "Auditor",  # REMOVE-ALIAS(ENG-2989): the pre-rename verb
}
DAILY_VERBS = frozenset({"schedule", "curate", "audit", "analyze"})
ARCHITECT_ROWS = (
    ("rounds", "Rounds"),
    ("questions", "Questions"),
    ("ticks", "Ticks"),
    ("spec_lines", "Spec lines"),
    ("tasks_filed", "Tasks filed"),
)


@dataclass
class BriefContext:
    """What the brief takes beyond the report: the session's role (the digest's
    verb and launch kind), its changed lines and PR target, the opening
    rebase's verdict, a daily role's day, and the figures the in-session print
    kept (``in_session``: turns and dollars), which make the exit print's
    ``After close`` row. Every field left ``None`` leaves its row out."""

    role: str | None = None
    changed: int | None = None
    target: int = DEFAULT_PR_TARGET
    opening_off: bool = False
    daily: tuple[float, int] | None = None
    in_session: tuple[int, float, str | None] | None = None


def role_name(verb: str | None, kind: str | None) -> str | None:
    """``Claude task`` / ``Product task`` / ``task`` for a task by its launch
    kind, else the verb's name, ``None`` for a session no verb launched."""
    if verb not in ROLE_NAMES:
        return None
    if verb == "task":
        return {"claude": "Claude task", "product": "Product task"}.get(
            kind or "", "Task"
        )
    return ROLE_NAMES[verb]


def duration(seconds: int | None) -> str:
    """``45s``, ``9m`` or ``1h05m``; ``-`` when the stamps gave none."""
    if seconds is None:
        return "-"
    if seconds < 60:
        return f"{seconds}s"
    minutes = seconds // 60
    if minutes < 60:
        return f"{minutes}m"
    return f"{minutes // 60}h{minutes % 60:02d}m"


def _episode_rows(report: dict) -> list[tuple[str, str, int, str, float | None]]:
    """The second table's rows as ``(label, count, turns, time, cost)`` over
    the episode record: the opening rebase (a moved rebase before the first
    gate run), forced rebases (any later one) and re-enqueues."""
    episodes = report.get("rebase_episodes") or []
    groups = (
        (
            "Opening rebase",
            [
                e
                for e in episodes
                if report.get("reached_review")
                and e.kind == "rebase"
                and e.moved
                and e.phase == "opening"
            ],
        ),
        ("Forced rebases", [e for e in episodes if e.kind == "rebase" and e.forced()]),
        ("Re-enqueues", [e for e in episodes if e.kind == "re-enqueue"]),
    )
    rows = []
    for label, group in groups:
        if not group:
            continue
        costs = [e.cost for e in group]
        cost = None if None in costs else sum(costs)
        seconds = [e.seconds for e in group]
        rows.append(
            (
                label,
                str(len(group)),
                sum(e.turns for e in group),
                duration(None if None in seconds else sum(seconds)),
                cost,
            )
        )
    return rows


def _share(cost: float | None, total: float | None) -> str:
    if cost is None or not total:
        return "-"
    return f"{cost / total * 100.0:.0f}%"


def _table(
    rows: list[tuple[str, str, int, str, float | None]], total: float | None
) -> str:
    """The second table: a header over right-aligned columns, the cost header
    left over its figures. A row is ``(label, count, turns, time, cost)``."""
    cells = [
        (
            label,
            count,
            str(turns),
            time,
            "-" if cost is None else money(cost),
            _share(cost, total),
        )
        for label, count, turns, time, cost in rows
    ]
    heads = ("Count", "Turns", "Time", "Cost", "Share")
    widths = [max(len(h), *(len(c[i + 1]) for c in cells)) for i, h in enumerate(heads)]
    head = " " * (2 + BRIEF_LABEL_WIDTH)
    head += "  ".join(
        h.ljust(widths[i]) if h == "Cost" else h.rjust(widths[i])
        for i, h in enumerate(heads)
    )
    lines = [head.rstrip()]
    for cell in cells:
        lines.append(
            "  "
            + cell[0].ljust(BRIEF_LABEL_WIDTH)
            + "  ".join(cell[i + 1].rjust(widths[i]) for i in range(len(heads)))
        )
    return "\n".join(lines) + "\n"


def wall_seconds(report: dict) -> int | None:
    """The session's first record to its last, in seconds; ``None`` when the
    transcript carried fewer than two stamps."""
    span = report.get("day_span")
    first, last = getattr(span, "first", None), getattr(span, "last", None)
    if not first or not last or last < first:
        return None
    return int((_parse_stamp(last) - _parse_stamp(first)).total_seconds())


def to_brief(
    report: dict,
    session_label: str,
    changed: int | None = None,
    ctx: BriefContext | None = None,
) -> str:
    """The session metrics block, one layout wherever it prints — inside the
    closing message (``--brief``, and the close tool's ``brief``) and again in
    the launcher's exit print, after the client has gone, which adds only the
    ``After close`` row. A pure table: one figure per row, a label and a
    value, nothing after the value.

    ```
    Session 461a5a52
      Role            Claude task
      Model           claude-sonnet-5-5
      Cost            $6.93
      Main loop       $5.19
      Sub-agents      $1.74
      Wall time       1h05m
      Turns           101
      Cold reloads    0
      Cache hit       99%
      Final prefix    412K tokens
      Output          58K tokens
      Instructions    171.4 KB
      Changed lines   1,348
      Over PR target  1,000
      Opening rebase  yes

                      Count  Turns  Time  Cost   Share
      Opening rebase      1      2    1m  $0.09     1%
      Forced rebases      2     11    9m  $0.84    12%
      Re-enqueues         1      4    6m  $0.31     4%
      After close                3    1m  $0.12     2%
    ```

    A row whose figure does not apply is left out, and the second table when
    it has no row. ``Over PR target`` prints only past the target, which is its
    value; ``Opening rebase`` in the first table only for a build session that
    reached review (``yes``, ``no, switched off`` or ``no, main had not
    moved``). A daily role has no build rows and adds ``Cost today`` and
    ``Cycles today`` after ``Cost``; an architect's record adds ``Rounds``,
    ``Questions``, ``Ticks``, ``Spec lines`` and ``Tasks filed`` when
    ``report["architect"]`` holds them. The full report opens with this block.

    Every substrate is priced at Bedrock rates, unlabelled. An unrated model
    is named as excluded on the cost row, and the figure is withheld only when
    no billable model has a rate, as in `to_markdown`; a withheld block prints
    no dollar rows.
    """
    ctx = ctx or BriefContext()
    if changed is not None and ctx.changed is None:
        ctx = dataclasses.replace(ctx, changed=changed)
    totals: Totals = report["totals"]
    total: Cost | None = report["total_cost"]
    unpriced = report["unpriced_models"]
    cold: ColdReloads = report["cold_reloads"]
    daily = ctx.daily is not None
    build = tag_from_cwd(report.get("cwd")) is not None and not daily
    rows: list[tuple[str, str]] = []
    if ctx.role:
        rows.append(("Role", ctx.role))
    models = _heaviest_models(totals.by_model)
    if models:
        rows.append(("Model", " and ".join(models)))
    if total is None:
        rows.append(("Cost", withheld(unpriced)))
    else:
        figure = money(total.total())
        if unpriced:
            figure += f" ({excluding(unpriced)})"
        rows.append(("Cost", figure))
        if ctx.daily is not None:
            rows.append(("Cost today", money(ctx.daily[0])))
            rows.append(("Cycles today", str(ctx.daily[1])))
        rows.append(("Main loop", money(report["session_cost"].total())))
        sub: Cost = report["subagent_cost"]
        if sub.total() > 0.0:
            rows.append(("Sub-agents", money(sub.total())))
    wall = wall_seconds(report)
    if wall is not None:
        rows.append(("Wall time", duration(wall)))
    rows += [
        ("Turns", str(totals.turns)),
        ("Cold reloads", str(cold.count)),
        ("Cache hit", f"{report['cache_hit_rate'] * 100.0:.0f}%"),
        ("Final prefix", f"{kilo(totals.prefix_last)} tokens"),
        ("Output", f"{kilo(totals.output)} tokens"),
    ]
    load = report.get("instruction_load")
    if load is not None:
        rows.append(("Instructions", load.kilobytes()))
    if build and ctx.changed:
        rows.append(("Changed lines", f"{ctx.changed:,}"))
        if ctx.changed > ctx.target:
            rows.append(("Over PR target", f"{ctx.target:,}"))
    if build and report.get("reached_review"):
        opened = any(
            e.kind == "rebase" and e.moved and e.phase == "opening"
            for e in report.get("rebase_episodes") or []
        )
        told = next(
            (
                e.outcome
                for e in reversed(report.get("rebase_episodes") or [])
                if e.kind == "rebase" and e.phase == "opening" and e.outcome
            ),
            None,
        )
        # A moved opening rebase beats an earlier tool verdict of "no" (a held
        # rebase the operator then ran by hand, or a tool re-run).
        if opened:
            verdict = told if told and told.startswith("yes") else "yes"
        elif report.get("opening_rebase_unknown"):
            # The backgrounded call's output is never read, so any "no" would
            # lie: it may have moved the branch before a foreground no-op.
            verdict = "unknown, ran in the background"
        elif told:
            verdict = told
        else:
            verdict = (
                "no, switched off" if ctx.opening_off else "no, main had not moved"
            )
        rows.append(("Opening rebase", verdict))
    record = report.get("architect") or {}
    for key, label in ARCHITECT_ROWS:
        if isinstance(record.get(key), int):
            rows.append((label, f"{record[key]:,}"))
    body = "".join(
        f"  {label.ljust(BRIEF_LABEL_WIDTH)}{value}\n" for label, value in rows
    )
    out = f"Session {session_label}\n{body}"

    money_total = None if total is None else total.total()
    table = _episode_rows(report) if build else []
    if ctx.in_session is not None and money_total is not None:
        kept_turns, kept_cost, kept_at = ctx.in_session
        late = totals.turns - kept_turns
        if late > 0:
            span = report["day_span"]
            seconds = None
            if kept_at and span.last and span.last >= kept_at:
                seconds = int(
                    (_parse_stamp(span.last) - _parse_stamp(kept_at)).total_seconds()
                )
            table.append(
                (
                    "After close",
                    "",
                    late,
                    duration(seconds),
                    max(0.0, money_total - kept_cost),
                )
            )
    if table:
        out += "\n" + _table(table, money_total)
    return out


BOLD, RESET = "\033[1m", "\033[0m"


def brief_for_terminal(block: str) -> str:
    """`to_brief`'s block with its top line in bold, the rest plain — the
    launcher's exit print, which lands on a terminal after the client has
    gone. ``NO_COLOR`` set leaves the block as it is."""
    if os.environ.get("NO_COLOR"):
        return block
    head, _, body = block.partition("\n")
    return f"{BOLD}{head}{RESET}\n{body}"


def brief_for_markdown(block: str) -> str:
    """`to_brief`'s block as the closing message prints it: the top line a
    bold header, the rest in a ``text`` fence. A bare fence is
    syntax-highlighted by the client, which colors the rows; a ``text`` one
    prints them plain. The lines and their order are `to_brief`'s."""
    head, _, body = block.partition("\n")
    return f"**{head}**\n\n```text\n{body}```\n"


def rate_standing(report: dict) -> str | None:
    """Each priced model's standing in the true-up record (``true_up.py``):
    the last day its rate reproduced the bill, or ``unchecked`` when the
    record holds no entry for it. A worktree session finds the record in its
    base repo, as it finds the substrate marker. ``None`` with no priced
    model or no cwd."""
    models = report.get("priced_models") or []
    cwd = report.get("cwd")
    if not models or not cwd:
        return None
    base = base_repo_from_cwd(cwd) or Path(cwd)
    rows = true_up.read(true_up.record_path(base))
    return ", ".join(f"{m} {true_up.standing(rows, m)}" for m in models)


def cost_line(
    report: dict, day: str, changed: int | None = None, standing: str | None = None
) -> str:
    """The block a close appends to the session's issue: a ``**Cost actual**:``
    headline, a blank line, then one fact per list row
    (`docs/conventions/context-economy.md` → "Cost at close"). Both substrates
    are priced at Bedrock rates, the subscription's row saying it was not
    billed; each unrated model is named as excluded, and with no rated model
    the figure and the cold reloads' price are withheld. The changed-lines row
    is left off when ``changed`` is falsy, so a session with no branch never
    prints zero. ``standing`` (`rate_standing`) rides the first row."""
    total: Cost | None = report["total_cost"]
    unpriced = report["unpriced_models"]
    if total is None:
        figure = withheld(unpriced)
    else:
        figure = f"{money(total.total())} estimate"
        if unpriced:
            figure += ", " + excluding(unpriced)
    cold: ColdReloads = report["cold_reloads"]
    reloads = f"{cold.count} cold reload{'' if cold.count == 1 else 's'}"
    if total is not None and cold.count and cold.cost is not None:
        reloads += f" ({money(cold.cost)})"
    label = (
        "at Bedrock rates" if report["substrate"] == SUBSTRATE_BEDROCK else NOT_BILLED
    )
    rows = [
        f"{label} ({standing})" if standing else label,
        f"{report['totals'].turns} turns, "
        f"cache-hit {report['cache_hit_rate'] * 100.0:.0f}%",
        reloads,
    ]
    if changed:
        rows.append(f"{changed} changed lines")
    listing = "".join(f"- {row}\n" for row in rows)
    return f"**Cost actual**: {figure}, {day}\n\n{listing}"


def changed_lines(cwd: str | None, base: str = "origin/main") -> int | None:
    """Lines a worktree session's branch changed against ``base``, added plus
    deleted from the merge base, or ``None`` for a session with no branch (a
    base-repo cwd) or when git cannot answer. Binary files count nothing."""
    if not cwd or tag_from_cwd(cwd) is None:
        return None
    try:
        out = subprocess.run(
            ["git", "-C", cwd, "diff", "--numstat", f"{base}...HEAD"],
            capture_output=True,
            text=True,
            check=True,
            timeout=60,
        ).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    total = 0
    for row in out.splitlines():
        fields = row.split("\t", 2)
        if len(fields) == 3 and fields[0].isdigit() and fields[1].isdigit():
            total += int(fields[0]) + int(fields[1])
    return total


CHANGED_SUFFIX = ".changed"


def _changed_record(cwd: str | None, session_id: str) -> Path | None:
    """Where a worktree session's changed lines are recorded: beside the
    estimate sidecar in the base repo, which outlives the worktree."""
    base = base_repo_from_cwd(cwd)
    if base is None or not session_id or "/" in session_id:
        return None
    return base / SUBSTRATE_DIR / "sessions" / f"{session_id}{CHANGED_SUFFIX}"


def recorded_changed_lines(cwd: str | None, session_id: str) -> int | None:
    """`changed_lines`, recorded while the worktree stands and read back once
    the close has removed it, so the exit print and the next day's digest
    still carry the figure. Every brief in the session refreshes the record;
    a failed write or an unreadable record is ``None``, never a guess."""
    record = _changed_record(cwd, session_id)
    live = changed_lines(cwd)
    if live is not None:
        if record is not None:
            try:
                record.parent.mkdir(parents=True, exist_ok=True)
                record.write_text(f"{live}\n", encoding="utf-8")
            except OSError:
                pass
        return live
    if record is None:
        return None
    try:
        return int(record.read_text(encoding="utf-8").strip())
    except (OSError, ValueError):
        return None


CLOSED_SUFFIX = ".closed"


def _closed_record(cwd: str | None, session_id: str) -> Path | None:
    """Where the in-session print keeps its figures, beside the changed-lines
    record, for the exit print's ``After close`` row."""
    base = base_repo_from_cwd(cwd) or (Path(cwd) if cwd else None)
    if base is None or not session_id or "/" in session_id:
        return None
    return base / SUBSTRATE_DIR / "sessions" / f"{session_id}{CLOSED_SUFFIX}"


def keep_in_session(report: dict, session_id: str) -> None:
    """Record the turns, dollars and last stamp of an in-session print. A
    failed write is silent: the exit print then leaves its row out."""
    record = _closed_record(report.get("cwd"), session_id)
    total: Cost | None = report.get("total_cost")
    if record is None or total is None:
        return
    try:
        record.parent.mkdir(parents=True, exist_ok=True)
        record.write_text(
            json.dumps(
                {
                    "turns": report["totals"].turns,
                    "cost": total.total(),
                    "at": report["day_span"].last,
                }
            )
            + "\n",
            encoding="utf-8",
        )
    except OSError:
        pass


def kept_in_session(
    cwd: str | None, session_id: str
) -> tuple[int, float, str | None] | None:
    """What `keep_in_session` recorded, or ``None`` when it never ran or the
    record is unreadable."""
    record = _closed_record(cwd, session_id)
    if record is None:
        return None
    try:
        data = json.loads(record.read_text(encoding="utf-8"))
        return int(data["turns"]), float(data["cost"]), data.get("at")
    except (OSError, ValueError, KeyError, TypeError):
        return None


def _config(key: str):
    try:
        import dev_config

        return dev_config.get(key)
    except Exception:  # noqa: BLE001 — an unreadable config reads as unset
        return None


def _daily_today(report: dict, verb: str) -> tuple[float, int] | None:
    """A daily role's dollars and cycles today: this session's cost plus each
    earlier cycle's, read from its own transcript. ``None`` without a counter."""
    try:
        import resolve_session as rs

        cwd = report.get("cwd")
        base = base_repo_from_cwd(cwd) or (Path(cwd) if cwd else None)
        if base is None or report["total_cost"] is None:
            return None
        date = rs.launch_date()
        last = rs.read_cycle(base, date, verb) if verb in rs.CYCLING_KINDS else 0
        total = report["total_cost"].total()
        for cycle in range(last):
            try:
                sid = rs.daily_session_id(verb, date, cycle)
                other = aggregate(resolve_transcript(sid), sid, None)
            except (FileNotFoundError, OSError, ValueError):
                continue
            if other["total_cost"] is not None:
                total += other["total_cost"].total()
        return total, last + 1
    except Exception:  # noqa: BLE001 — best effort, the rows are left out
        return None


def brief_context(
    report: dict,
    session_id: str,
    transcript: Path,
    changed: int | None,
    in_session: tuple[int, float, str | None] | None = None,
) -> BriefContext:
    """The brief's extra inputs, each best effort: the role from the digest's
    head scan and launch record, the PR target and opening-rebase switch from
    the dev config (1,000 and on when unset), a daily role's day, and the
    in-session figures an exit print compares against."""
    verb = kind = None
    try:
        import session_digest

        head = session_digest.scan_head(transcript)
        verb = head.verb
        cwd = report.get("cwd")
        base = base_repo_from_cwd(cwd) or (Path(cwd) if cwd else None)
        if verb == "task" and base is not None:
            kind = session_digest.read_launch(base, head.issue).get("kind")
    except Exception:  # noqa: BLE001 — no role is a row left out
        pass
    target = _config(target_key(kind))
    off = _config("review.opening_rebase")
    return BriefContext(
        role=role_name(verb, kind),
        changed=changed,
        target=target if isinstance(target, int) and target > 0 else DEFAULT_PR_TARGET,
        opening_off=off is False or str(off).lower() in ("off", "false"),
        daily=_daily_today(report, verb) if verb in DAILY_VERBS else None,
        in_session=in_session,
    )


def session_cost_line(session_id: str, substrate: str | None = None) -> str:
    """`cost_line` for a session id, dated today, with the changed-lines row
    from the transcript's cwd. Raises ``FileNotFoundError`` when the id
    resolves to no transcript; the caller skips the block."""
    report = aggregate(resolve_transcript(session_id), session_id, substrate)
    return cost_line(
        report,
        datetime.date.today().isoformat(),
        changed_lines(report.get("cwd")),
        rate_standing(report),
    )


def session_brief(session_id: str, substrate: str | None = None) -> str:
    """`to_brief` for a session id — the block ``--brief`` prints, which the
    close tool carries so the close needs no separate metrics call, its
    changed lines from the transcript's cwd as the cost line takes them
    (`recorded_changed_lines`). Raises ``FileNotFoundError`` as
    `session_cost_line` does."""
    transcript = resolve_transcript(session_id)
    report = aggregate(transcript, session_id, substrate)
    changed = recorded_changed_lines(report.get("cwd"), session_id)
    ctx = brief_context(report, session_id, transcript, changed)
    keep_in_session(report, session_id)
    return brief_for_markdown(to_brief(report, short_id(session_id), changed, ctx))


def estimate_record(report: dict, session_id: str) -> dict:
    """The sidecar the launcher writes beside the substrate marker, which the
    daily digest compares its own figure against. ``cost_usd`` is the total
    across the main session and its sub-agents, or null when it was withheld.
    """
    total: Cost | None = report["total_cost"]
    return {
        "session_id": session_id,
        "substrate": report["substrate"],
        "cost_usd": None if total is None else round(total.total(), 6),
        "turns": report["totals"].turns,
        "written_at": datetime.datetime.now(datetime.timezone.utc)
        .replace(microsecond=0)
        .isoformat(),
    }


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if argv[:1] == ["digest"]:
        # Imported here: the digest module imports this one.
        import session_digest

        return session_digest.main(argv[1:])
    parser = argparse.ArgumentParser(
        prog="session_metrics.py",
        description=(
            "Summarize where a session's tokens went: totals, cache-hit rate, "
            "the costliest tools, the largest single results, a per-sub-agent "
            "rollup, and repeated command shapes worth hardening into a tool. "
            "Reads the transcript in this process; only the summary is printed."
        ),
    )
    parser.add_argument(
        "--session-id",
        default=None,
        help=f"the session UUID; defaults to ${SESSION_ID_ENV}",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="emit the summary as JSON instead of Markdown",
    )
    parser.add_argument(
        "--substrate",
        choices=(SUBSTRATE_BEDROCK, SUBSTRATE_SUBSCRIPTION),
        default=None,
        help=(
            "override the substrate the launch recorded. The escape hatch for a "
            "session whose marker is gone — pruning a worktree can take its "
            "marker with it, and an absent marker reads as the subscription, so a historical "
            "Bedrock session would otherwise be labelled not billed"
        ),
    )
    parser.add_argument(
        "--brief",
        action="store_true",
        help=(
            "print only the session metrics block, which a session prints in "
            "its closing message, the close tool carries and the shell "
            "launcher prints again after the client exits"
        ),
    )
    parser.add_argument(
        "--cost-line",
        action="store_true",
        help=(
            "print only the issue's cost block (a Cost actual headline over "
            "a list, at Bedrock rates on both substrates), dated today"
        ),
    )
    parser.add_argument(
        "--estimate-out",
        type=Path,
        default=None,
        metavar="PATH",
        help=(
            "also write the estimate sidecar (JSON: session_id, substrate, "
            "cost_usd, turns, written_at) to PATH; parent directories are created"
        ),
    )
    parser.add_argument(
        "--flows-all",
        action="store_true",
        help=(
            "list every flow shape, not the top "
            f"{flow_shapes.TOP_N} (Markdown and JSON alike)"
        ),
    )
    parser.add_argument(
        "--flows-across",
        nargs="+",
        default=None,
        metavar="SESSION_ID",
        help=(
            "rank flow shapes across this session and these others whose "
            "transcripts are on disk; an id that resolves to none is skipped "
            "with a note on stderr"
        ),
    )
    args = parser.parse_args(argv)
    if args.brief and args.cost_line:
        parser.error("--brief and --cost-line each print one form; pass one")

    session_id, source = resolve_session_id(args.session_id)
    if session_id is None:
        why = (
            f"more than one transcript in this directory's project was written "
            f"in the last {NEWEST_WINDOW_S}s"
            if source == "ambiguous"
            else f"{SESSION_ID_ENV} is empty and no transcript in this "
            f"directory's project was written in the last {NEWEST_WINDOW_S}s"
        )
        parser.error(f"no session id: {why}; pass --session-id")
    if source in ("env", "newest"):
        # stderr, so a --json or --cost-line consumer reads stdout unchanged.
        print(f"session id: {session_id} (via {source})", file=sys.stderr)
    # The id is interpolated into a filename, so reject anything that could
    # escape the projects directory (a session id is always a bare UUID).
    if not session_id or "/" in session_id or "\\" in session_id or ".." in session_id:
        parser.error("--session-id must be a bare session id (a UUID), not a path")

    try:
        transcript = resolve_transcript(session_id)
    except FileNotFoundError as e:
        # One line, never a traceback: the tail and the cost line both say
        # the estimate was skipped and why.
        print(f"session-metrics: no estimate, {e}", file=sys.stderr)
        return 1
    report = aggregate(transcript, session_id, args.substrate)
    if args.flows_all:
        report["flow_top_n"] = None
    if args.flows_across:
        sessions = [report["flow_runs"]]
        for other in args.flows_across:
            if not other or "/" in other or "\\" in other or ".." in other:
                parser.error("--flows-across takes bare session ids, not paths")
            if other == session_id:
                continue
            try:
                path = resolve_transcript(other)
            except FileNotFoundError as e:
                print(f"session-metrics: flows skip {other}, {e}", file=sys.stderr)
                continue
            sessions.append(
                flow_shapes.runs_from_lines(
                    _read_lines(path), bash_signature, utc_stamp
                )
            )
        report["flow_shapes"] = flow_shapes.rank(sessions)
        report["flow_sessions"] = len(sessions)

    if args.brief:
        changed = recorded_changed_lines(report.get("cwd"), session_id)
        # A terminal is the launcher's exit print; anything else is a
        # session's tool call, whose output the closing message pastes. The
        # in-session print keeps its figures; the exit print reads them for
        # its `After close` row and never overwrites them.
        exit_print = sys.stdout.isatty()
        ctx = brief_context(
            report,
            session_id,
            transcript,
            changed,
            kept_in_session(report.get("cwd"), session_id) if exit_print else None,
        )
        block = to_brief(report, short_id(session_id), changed, ctx)
        if not exit_print:
            keep_in_session(report, session_id)
        render = brief_for_terminal if exit_print else brief_for_markdown
        sys.stdout.write(render(block))
    elif args.cost_line:
        sys.stdout.write(
            cost_line(
                report,
                datetime.date.today().isoformat(),
                changed_lines(report.get("cwd")),
                rate_standing(report),
            )
        )
    elif args.json:
        print(to_json(report))
    else:
        changed = recorded_changed_lines(report.get("cwd"), session_id)
        ctx = brief_context(report, session_id, transcript, changed)
        block = to_brief(report, short_id(session_id), changed, ctx)
        sys.stdout.write(to_markdown(report, short_id(session_id), block))
    # After the print, so a failed write cannot cost the operator the figure,
    # and through a rename, so the digest never reads half a file. A failed
    # write is not a failed estimate: the figure is already out, and the digest
    # reads a missing sidecar as none recorded.
    if args.estimate_out is not None:
        sys.stdout.flush()
        partial = args.estimate_out.with_name(args.estimate_out.name + ".tmp")
        try:
            args.estimate_out.parent.mkdir(parents=True, exist_ok=True)
            partial.write_text(
                json.dumps(estimate_record(report, session_id)) + "\n",
                encoding="utf-8",
            )
            os.replace(partial, args.estimate_out)
        except OSError as e:
            # `missing_ok` covers only a missing file, not an unwritable parent.
            try:
                partial.unlink(missing_ok=True)
            except OSError:
                pass
            print(f"estimate sidecar not written: {e}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
