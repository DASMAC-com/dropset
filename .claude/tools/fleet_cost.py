#!/usr/bin/env python3
"""Price the fleet's Bedrock spend from transcripts and reconcile it with the bill.

The fleet cost picture, Bedrock billed and metered, the Claude subscription metered alone.
Four subcommands over **complete UTC days** — AWS reports in UTC, so every
day boundary there is a UTC one, on both sides — and ``local``, the one view
bucketed by the machine's own day:

``meter``
    Walk every transcript under the Claude projects directory, sub-agents
    included, count each message's usage **once per message id** (a streamed
    message is written one line per content block, each repeating the same
    usage — pricing lines instead of messages inflated cost 2.2 to 2.6x when it
    was measured), bucket it by the UTC day of the record and the model it
    recorded, and price it at the dev config's ``models.rates``
    (``session_metrics.rates_for``). Sessions are
    split by substrate, which comes from the launch marker and **never** from
    the transcript's model id (a subscription and a Bedrock session record the same
    name). Every session is also keyed to its Linear issue the same way for
    every substrate — the worktree tag, or for a base-checkout ``chore`` its
    bootstrap prompt, which also keys an issue-less ``schedule`` session by its
    verb: Bedrock issues are priced, subscription ones are priced too but labelled at
    Bedrock rates, not billed (the subscription is those rates subsidized, and
    never enters the Bedrock total), and unattributed ones are listed by
    session count beside them.

``reconcile``
    ``meter`` beside Cost Explorer's billed gross for the same days, per
    Marketplace service, with the drift and a flag past ``--tolerance``, and
    that drift split by usage type into its classifier half (the fresh tiers)
    and the rest (the cache tiers), so a flag names which half moved. Both
    print a **friction** line on a day where some session spanned a UTC day,
    rebased or re-enqueued, or stalled: those session counts, and the
    main-session dollars spent after the friction began, so a day's process
    cost sits beside its bill.

``spend-cap``
    The daily spend cap's CloudWatch metric-math **estimate** beside the same
    billed gross: the four Bedrock token metrics summed over the UTC day and
    priced at the deployed stack's ``TokenRate*`` parameters, exactly as the
    alarms do. Billed above the estimate means the cap is leaking; the estimate
    far above billed is by design, since the rates are a ceiling.

``guard``
    The startup pass's two spend-guard lines. Yesterday's (UTC) Bedrock gross,
    before credits, beside the estimate and the stack's ``SpendCapUsd``; and
    the **rate ceiling** check: the deployed ``TokenRate*`` values against the
    dearest rate, per counter, among the models the dev config names for its
    tiers (``models.<tier>``, read here under the named exception in
    ``dev_config_check``: the pass runs outside any launcher), priced through
    ``session_metrics.rates_for``. A deployed rate below that prints the four
    values to enter and where; a configured model with no rates line is named
    unpriced; no configured model at all is flagged, never a pass. Reads only,
    and writes nothing.

``rates``
    For one day, the per-million rate each Bedrock-edition service billed per
    tier (cost over quantity by usage type), every usage type listed by name so
    a long-context or other tier shows rather than averaging in, and whether
    your configured rate for the model reproduces the bill to the cent. Each
    service names the model id a rates line would carry (``true_up.py`` turns
    it into the line to paste). A provisional day is fine: a rate is a ratio,
    so a partly billed day yields it too.

``local``
    The last seven local days (the machine zone, midnight to midnight), the
    last of them yesterday, then today so far: **billed**, from Cost
    Explorer's hourly buckets over the Bedrock-edition services, each hour on
    the local day it starts in, beside **metered**, the transcript meter at
    Bedrock rates over the same windows, with the subscription listed apart. Hourly
    data needs the payer account's hourly-granularity preference; while it
    is off the billed column reads ``hourly granularity off``. Hourly data
    lags by hours, so the heading names the last hour billed. The meter is
    only as complete as the transcripts on disk, and the purge ages them out,
    so an older day can meter low where its bill does not. The settled
    ``reconcile`` stays UTC; this view is never reconciled. ``--by verb``
    adds a row under each day and one under the seven-day line: spend in
    four groups — build (Task), design (Plan; the retired ``explore``),
    board (``schedule``, ``curate``, ``audit``; the retired
    ``housekeeping``) and chore — each a subtotal, its members on a second
    line when it has two or more, Bedrock and subscription together at
    Bedrock rates. A session is keyed on the issue token its launch recorded
    (``<n>.token``, ``Task/Bedrock``) first — unless its prompt names a role
    in another group — its bootstrap prompt's verb second (a daily role, or a
    session from before the record), ``unattributed`` last; an unknown token
    or ``unattributed`` prints under its own name in an ``other`` group. The
    startup pass does not call it: its Cost block is the day table and the
    stored digests' Sessions table.

``backfill-claude [--dry-run]``
    One-off: writes ``<n>.claude`` for every ``<n>.token`` with none, from
    one Linear title read, which the digest reads as a task's Claude or
    product kind. Never rewrites a flag; a number the read does not return
    stays unflagged. Exit 2 when the read fails, nothing written.

**Substrate classes.** ``bedrock`` and ``subscription`` come from a marker: the
session's own record (``sessions/<id>``, written when the launch creates
it) first, then its worktree's tag marker. A worktree session with **no**
marker (or an unrecognized one) is ``unattributed`` and is never priced into
the Bedrock total — that is the share the bill comparison cannot account for,
reported rather than guessed. The retired ``explore`` verb landed here until
it wrote a marker; an older explore worktree still does. A base-repo session with no record reads
as ``subscription`` — unless its bootstrap prompt names an issue whose tag marker
carries the ``helper`` tier a ``chore`` launch writes, which then decides. A session launched before the
record still classifies the old way.

**The bill is matched per service, not by a fixed list of names.** Cost
Explorer files each model as its own Marketplace service, ``Claude <Family>
<version> (Amazon Bedrock Edition)``, under record type ``Usage``; the bare
``Amazon Bedrock`` service dimension reads zero every day and is a convincing
false negative. Each new model adds a service, so the read takes every service
carrying the edition suffix and maps transcript models onto them by name. A
billed service with no transcript tokens that day is **background** traffic
(harness calls on another model, which no transcript records) and is reported
as its own line, and flagged past ``--tolerance`` of the day's gross — a
background share that large means the meter missed a session model's own spend.
A model that carried tokens but has no rate bills as **unpriced**, not as
background. The auto-mode permission classifier runs on the session's own
model, so it bills inside the matched service, and is allowed for by the
measured :data:`CLASSIFIER_OVERHEAD` before drift is judged.

**D-1 is provisional.** Cost Explorer lands charges hours to a day late, so the
default window is D-2 (settled) and D-1 (marked provisional, and never counted
toward the exit status, since a partly billed day reads as drift). Today's UTC
date is refused.

Stdout is a ranked summary (about ten lines a day); ``--json`` emits the full
breakdown. Exit codes: 0 reported with no settled day flagged; 1 at least one
settled day flagged (for ``rates``: a row that misses its bill, or cannot be
judged because an unrecognized usage type billed, on any day); 2 a usage error,
or an AWS call that failed or returned a shape this tool does not recognize
(``guard`` alone survives a failed estimate or billing read: it reports
``spend_error`` and still checks the ceiling).

Usage::

    python3 .claude/tools/fleet_cost.py meter [--day YYYY-MM-DD]... [--top N]
    python3 .claude/tools/fleet_cost.py reconcile [--day YYYY-MM-DD]...
    python3 .claude/tools/fleet_cost.py spend-cap [--day YYYY-MM-DD]...
    python3 .claude/tools/fleet_cost.py guard [--day YYYY-MM-DD] [--json]
    python3 .claude/tools/fleet_cost.py rates YYYY-MM-DD
    python3 .claude/tools/fleet_cost.py local [--json] [--by verb]
    python3 .claude/tools/fleet_cost.py backfill-claude [--dry-run]

The AWS reads run the CLI under ``aws.profile`` in the dev config
(``dev_config.py``) when it is set, else the CLI's own default; an unreadable
dev config fails the read rather than run under the default. Stdlib only; a
Python skill-tool under ``.claude/tools/`` — deliberately not a Cargo
workspace member. Tests live in ``tests/test_fleet_cost.py``.
"""

from __future__ import annotations

import argparse
import datetime
import json
import os
import re
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

import dev_config
import issue_title
import linear_api
import session_metrics as sm

BEDROCK = "bedrock"
SUBSCRIPTION = "subscription"
UNATTRIBUTED = "unattributed"

EDITION_SUFFIX = " (Amazon Bedrock Edition)"
SPEND_CAP_STACK = "dropset-bedrock-agent"
# The four metrics the spend-cap alarms sum, keyed by the stack parameter that
# prices each. Dimensionless, so every model counts, as in the alarms.
#
# The stack's parameters price every token at one ceiling rate set whatever
# model spent it, so the estimate runs above the bill by design; it leaks past
# the cap only when a configured model is dearer than the ceiling on some
# counter, which `guard` checks. Changing them is an operator deploy decision.
SPEND_CAP_METRICS = {
    "InputTokenCount": "TokenRateInput",
    "OutputTokenCount": "TokenRateOutput",
    "CacheReadInputTokenCount": "TokenRateCacheRead",
    "CacheWriteInputTokenCount": "TokenRateCacheWrite",
}
# Each rate parameter's field on `session_metrics.Rates`.
RATE_FIELD_OF = {
    "TokenRateInput": "input",
    "TokenRateOutput": "output",
    "TokenRateCacheRead": "cache_read",
    "TokenRateCacheWrite": "cache_write_1h",
}
SPEND_CAP_PARAM = "SpendCapUsd"
CEILING_WHERE = (
    f"CloudFormation console, the {SPEND_CAP_STACK} stack, Update, "
    "use the current template"
)
DEFAULT_TOLERANCE = 0.15
# Below this many dollars on both sides of a comparison, a day is reported but
# never judged: a quiet day carrying only cents of harness calls would otherwise
# read as 100 percent background or drift and flag. A fleet day is hundreds.
MIN_JUDGED_DOLLARS = 5.0
# The share of a day's matched bill no transcript records: the auto-mode
# permission classifier, which since the Opus 5.5 swap runs on the session's
# own model and so bills inside the same service rather than as a background
# line of its own. Measured 2026-10-08, 10-09 and 10-13 at 8.3, 8.1 and 8.3
# percent, with the gap mostly fresh input and output (about 85 percent of the
# missing dollars; a stateless call per tool use) while both cache tiers matched
# within about 2 percent. The
# Opus 5.5 rates were verified the same day: billed quantity times
# the then-committed rate table reproduced the bill to the cent. Drift is flagged AFTER this
# is applied, so a metering bug of the same size cannot hide inside it;
# re-measure it when the model or the permission mode changes.
CLASSIFIER_OVERHEAD = 0.082


# --------------------------------------------------------------------------- #
# Classification.
# --------------------------------------------------------------------------- #


def classify(
    cwd: str | None, session_id: str | None = None, issue: str | None = None
) -> str:
    """A session's substrate class, from its launch marker.

    Unlike ``session_metrics.resolve_substrate``, which degrades an unknown to
    subscription because a single-session report must never invent a dollar figure, a
    fleet total needs the third answer: a worktree session with no marker is
    neither priced nor silently waved through as subscription.

    A base-checkout session with no record but an ``issue`` from its bootstrap
    prompt reads that issue's tag marker when its tier is ``helper`` — the
    marker a ``chore`` launch writes — so a Bedrock chore is not metered as
    subscription. The prompt's verb is not checked, and the marker holds only the
    latest chore launch's substrate; both matter only to a record-less
    session. A task's marker on the same number has no tier and is not read.
    """
    recorded = sm.read_substrate_marker(cwd, session_id)
    if recorded is None and sm.base_repo_from_cwd(cwd) is None:
        recorded = _chore_marker(cwd, issue)
    if recorded == sm.SUBSTRATE_BEDROCK:
        return BEDROCK
    if recorded in (sm.RETIRED_SEAT, sm.SUBSTRATE_ANTHROPIC):
        return SUBSCRIPTION
    if recorded is None and sm.base_repo_from_cwd(cwd) is None:
        return SUBSCRIPTION
    return UNATTRIBUTED


# The tier a `chore` launch writes beside its tag marker (`<n>.tier`).
CHORE_TIER = "helper"


def _chore_marker(cwd: str | None, issue: str | None) -> str | None:
    """The substrate a base-checkout ``chore`` recorded under its tag, or
    ``None`` when ``issue`` is not one or its marker is not a chore's."""
    match = re.fullmatch(r"ENG-(\d+)", issue or "")
    if not cwd or not match:
        return None
    marker = Path(cwd) / sm.SUBSTRATE_DIR / match.group(1)
    if sm._read_marker(marker.with_name(f"{marker.name}.tier")) != CHORE_TIER:
        return None
    return sm._read_marker(marker)


def issue_of(cwd: str | None) -> str | None:
    """The Linear issue a worktree session ran for, from its tag.

    Every issue-keyed verb names its worktree the bare number (``1651``); the
    pre-rename ``eng-`` / ``ceo-`` / ``exp-<n>`` spellings name ``ENG-<n>``
    too. A tag that is not an issue number is returned as-is, so it still
    groups.
    """
    tag = sm.tag_from_cwd(cwd)
    if not tag:
        return None
    match = re.fullmatch(r"(?:eng-|ceo-|exp-)?(\d+)", tag, flags=re.IGNORECASE)
    return f"ENG-{int(match.group(1))}" if match else tag


# The bootstrap prompt of an issue-keyed launch with no worktree to name it —
# a chore's `issue <n>` types `/chore <n>` in the base checkout — as the transcript
# records a slash command, or as typed.
PROMPT_ISSUE_RE = re.compile(
    r"<command-name>/(?:chore|plan-session|architect|explore)</command-name>\s*"
    r"<command-args>\s*(?:ENG-)?(\d+)\b"
    r"|^/(?:chore|plan-session|architect|explore)\s+(?:ENG-)?(\d+)\b",
    re.IGNORECASE,
)


def issue_of_prompt(text: str) -> str | None:
    """The issue a base-checkout session ran for, from its first prompt."""
    match = PROMPT_ISSUE_RE.search(text.strip())
    if not match:
        return None
    return f"ENG-{int(match.group(1) or match.group(2))}"


# The bootstrap prompt of a launch with no issue at all: the scheduler's
# `schedule` types `/schedule` in the base checkout, the curator's `curate`
# types `/curate` and the auditor's `audit` types `/audit`, as the
# retired `housekeeping` typed `/housekeeping`, the scheduler's old `plan` verb
# typed `/plan` and the auditor's old `launch` and `analyze` verbs typed
# `/launch` and `/analyze` (`analyze` is REMOVE-ALIAS(ENG-2989)).
PROMPT_VERB_RE = re.compile(
    r"<command-name>/(schedule|plan|curate|audit|analyze|launch|housekeeping)"
    r"</command-name>"
    r"|^/(schedule|plan|curate|audit|analyze|launch|housekeeping)(?:\s|$)",
    re.IGNORECASE,
)

# A renamed verb's old prompt, grouped under the verb it became.
# REMOVE-ALIAS(ENG-2989): the `analyze` entry, with its two regex alternations.
# REMOVE-ALIAS(ENG-2989): the `architect` entry, with its regex alternations.
RENAMED_VERBS = {
    "launch": "audit",
    "analyze": "audit",
    "architect": "plan",
    # The plan role's skill, whose name is not the role's.
    "plan-session": "plan",
}

# The first day `/plan` is no longer the scheduler's old verb: a transcript
# dated on or after it that types `/plan` is the plan session's (the word moves
# to it in a later naming-design task), so it is never read as the scheduler.
PLAN_SCHEDULER_BEFORE = "2026-12-26"


def plan_is_scheduler(day: str | None) -> bool:
    """Whether a `/plan` transcript dated ``day`` (ISO ``YYYY-MM-DD`` or a
    longer timestamp that starts with one) is the scheduler's old verb. An
    undated transcript reads as old."""
    return not day or day[:10] < PLAN_SCHEDULER_BEFORE


def renamed_verb(verb: str, day: str | None = None) -> str:
    """The verb ``verb`` is grouped under: its rename, with `plan` mapped to
    `schedule` only for a transcript dated before :data:`PLAN_SCHEDULER_BEFORE`."""
    if verb == "plan":
        return "schedule" if plan_is_scheduler(day) else "plan"
    return RENAMED_VERBS.get(verb, verb)


def verb_of_prompt(text: str, day: str | None = None) -> str | None:
    """The verb an issue-less base-checkout session ran as, from its first
    prompt — the key it groups under in the per-issue table, so each daily-role
    cycle's cost is a line of its own rather than part of ``(no issue)``."""
    match = PROMPT_VERB_RE.search(text.strip())
    if not match:
        return None
    verb = (match.group(1) or match.group(2)).lower()
    return renamed_verb(verb, day)


# The bootstrap prompt each session verb types (`.claude/shell/init.zsh`):
# `task` passes `/init-pr` and every other verb types its own slash command;
# the auditor's old `/launch` groups under `audit` (`RENAMED_VERBS`) and the
# scheduler's old `/plan` under `schedule` only for a transcript dated before
# `PLAN_SCHEDULER_BEFORE` (`renamed_verb`). The retired `explore` verb wrote
# its prompt out, still matched so its past sessions keep their attribution.
_SESSION_COMMANDS = (
    "init-pr|chore|plan-session|architect|explore|schedule|plan|curate|audit|analyze|launch"
    "|housekeeping"
)
PROMPT_SESSION_VERB_RE = re.compile(
    rf"<command-name>/({_SESSION_COMMANDS})</command-name>"
    rf"|^/({_SESSION_COMMANDS})(?:\s|$)"
    r"|^(Bootstrap this explore task)\b",
    re.IGNORECASE,
)
# A session whose verb its head does not name: resumed past its bootstrap, or
# started by hand.
UNATTRIBUTED_VERB = "unattributed"


def session_verb_of_prompt(text: str, day: str | None = None) -> str | None:
    """The session verb a launch ran as, from its bootstrap prompt — the key
    of `local --by verb`, the breakdown a process change moves."""
    match = PROMPT_SESSION_VERB_RE.search(text.strip())
    if not match:
        return None
    if match.group(3):
        return "explore"
    command = (match.group(1) or match.group(2)).lower()
    return "task" if command == "init-pr" else renamed_verb(command, day)


def recorded_token(cwd: str | None, issue: str | None) -> str | None:
    """The issue token (``Task/Bedrock``) an issue-keyed launch recorded
    beside its substrate marker (``<n>.token``, written by `issue <n>`'s new
    launch and never by a reopen), or ``None``: a daily role, a session from
    before the record, or an unreadable state directory.

    The file is per issue, not per session, so it names the latest new launch
    for that number, and :func:`session_key` keeps a session's prompt verb
    when the two name different roles. A same-role session from before the
    record takes the later launch's token, substrate included."""
    match = re.fullmatch(r"ENG-(\d+)", issue or "")
    if not cwd or not match:
        return None
    root = sm.base_repo_from_cwd(cwd) or Path(cwd)
    token = sm._read_marker(root / sm.SUBSTRATE_DIR / f"{match.group(1)}.token")
    # A marker written under the role's old name, `architect`. REMOVE-ALIAS(ENG-2989)
    return token and re.sub(r"^Architect/", "Plan/", token)


#: The per-number Claude flag beside the token (``<n>.claude``), ``yes`` or
#: ``no``: whether the launch's title was ``Claude:`` work.
CLAUDE_FLAG_SUFFIX = ".claude"


def recorded_claude(cwd: str | None, issue: str | None) -> bool:
    """Did the issue's recorded launch carry the Claude flag (``<n>.claude``
    reading ``yes``, written beside ``<n>.token`` by the same launch, or by
    ``backfill-claude``)? ``False`` when no flag is recorded."""
    match = re.fullmatch(r"ENG-(\d+)", issue or "")
    if not cwd or not match:
        return False
    root = sm.base_repo_from_cwd(cwd) or Path(cwd)
    path = root / sm.SUBSTRATE_DIR / f"{match.group(1)}{CLAUDE_FLAG_SUFFIX}"
    return sm._read_marker(path) == "yes"


def unflagged_numbers(state_dir: Path) -> list[int]:
    """The issue numbers with a ``<n>.token`` and no ``<n>.claude`` yet."""
    if not state_dir.is_dir():
        return []
    return sorted(
        int(p.stem)
        for p in state_dir.glob("*.token")
        if p.stem.isdigit()
        and not (state_dir / f"{p.stem}{CLAUDE_FLAG_SUFFIX}").exists()
    )


def backfill_claude(
    state_dir: Path, titles: dict[int, str], numbers: list[int], write: bool
) -> tuple[int, int, list[int]]:
    """Write ``<n>.claude`` for each of ``numbers`` from its title, over any
    flag there (the caller passes :func:`unflagged_numbers`, so the
    subcommand never rewrites one). ``(yes, no, missing)``: the flags written each way, and
    the numbers the title read did not return (left unflagged)."""
    yes = no = 0
    missing: list[int] = []
    for n in numbers:
        if n not in titles:
            missing.append(n)
            continue
        claude = issue_title.is_claude(titles[n])
        yes, no = yes + claude, no + (not claude)
        if write:
            path = state_dir / f"{n}{CLAUDE_FLAG_SUFFIX}"
            path.write_text("yes\n" if claude else "no\n", encoding="utf-8")
    return yes, no, missing


def backfill_main(dry_run: bool, reader=None, root: Path | None = None) -> int:
    """``backfill-claude``: one Linear title read for every token file with no
    flag, then the flags written (``--dry-run`` counts only)."""
    root = root or sm.base_repo_from_cwd(os.getcwd()) or Path.cwd()
    state_dir = root / sm.SUBSTRATE_DIR
    numbers = unflagged_numbers(state_dir)
    if not numbers:
        print("backfill-claude: every token file already carries its flag")
        return 0
    try:
        if reader is None:
            api_key = linear_api.env_var("DROPSET_LINEAR_API_KEY")
            titles = issue_title.fetch_titles(api_key, linear_api.team_id(), numbers)
        else:
            titles = reader(numbers)
    except linear_api.LinearApiError as exc:
        print(
            f"backfill-claude: title read failed, nothing written — {exc}",
            file=sys.stderr,
        )
        return 2
    yes, no, missing = backfill_claude(state_dir, titles, numbers, not dry_run)
    verb = "would write" if dry_run else "wrote"
    print(f"backfill-claude: {verb} {yes} Claude and {no} other flag(s)")
    if missing:
        print(f"  no title read for {len(missing)}: {', '.join(map(str, missing))}")
    return 0


# The by-verb row's groups, in print order: a token's verb half or a prompt
# verb -> its group. A key in neither prints under its own name in `other`.
VERB_GROUPS = {
    "task": "build",
    "plan": "design",
    "explore": "design",
    "schedule": "board",
    "curate": "board",
    "audit": "board",
    "housekeeping": "board",
    "chore": "chore",
}
GROUP_ORDER = ("build", "design", "board", "chore", "other")
OTHER_GROUP = "other"


def group_of(key: str) -> str:
    """The group a by-verb key prints under: a token by its verb half
    (``Task/Bedrock`` -> ``build``), a prompt verb by name, never guessed."""
    if "/" in key:
        verb, _, substrate = key.partition("/")
        if substrate.lower() not in ("bedrock", "anthropic"):
            return OTHER_GROUP
        group = VERB_GROUPS.get(verb.lower())
        # A token names only a launch role; a board role carries none.
        return group if group in ("build", "design", "chore") else OTHER_GROUP
    return VERB_GROUPS.get(key, OTHER_GROUP)


def session_key(token: str | None, verb: str | None) -> str | None:
    """A session's by-verb key: its recorded token, unless its prompt names a
    role in a different known group — the ``.token`` file is per number, so a
    later launch under another role (a pruned task relaunched as a chore)
    rewrites it, and the prompt still says what this session was. Else the
    prompt verb, ``None`` (``unattributed``) when neither names one."""
    if token is None:
        return verb
    if verb is not None and group_of(token) not in (OTHER_GROUP, group_of(verb)):
        return verb
    return token


def service_for_model(model: str) -> str | None:
    """The Cost Explorer service a transcript model id bills under.

    ``claude-opus-5-5`` -> ``Claude Opus 5.5 (Amazon Bedrock Edition)``. A
    dated suffix (``-20251001``) is dropped, as is the Bedrock spelling a
    sub-agent can record (``us.anthropic.claude-haiku-4-5-20251001-v1:0``).
    ``None`` for an id that is not a Claude model (``<synthetic>``, the
    unrecorded sentinel).
    """
    match = re.fullmatch(
        r"(?:[a-z]+\.)?(?:anthropic\.)?claude-([a-z]+)-(\d+)(?:-(\d{1,2}))?"
        r"(?:-\d{8})?(?:-v\d+:\d+)?",
        model,
    )
    if not match:
        return None
    family, major, minor = match.groups()
    version = f"{major}.{minor}" if minor else major
    return f"Claude {family.capitalize()} {version}{EDITION_SUFFIX}"


def model_of_service(service: str) -> str | None:
    """The bare model id a Cost Explorer service bills, the inverse of
    `service_for_model`: ``Claude Opus 5.5 (Amazon Bedrock Edition)`` ->
    ``claude-opus-5-5``. ``None`` for a service of another shape."""
    match = re.fullmatch(
        r"Claude ([A-Z][a-z]+) (\d+)(?:\.(\d{1,2}))?" + re.escape(EDITION_SUFFIX),
        service,
    )
    if not match:
        return None
    family, major, minor = match.groups()
    return "-".join(["claude", family.lower(), major, *([minor] if minor else [])])


# --------------------------------------------------------------------------- #
# The transcript walk.
# --------------------------------------------------------------------------- #


@dataclass
class Meter:
    """Deduplicated token counts, bucketed per UTC day, substrate and model,
    plus the same per issue — every substrate, keyed one way, so a subscription
    session carries its issue as a Bedrock one does.
    """

    days: set[str]
    by_day: dict[tuple[str, str, str], sm.Tokens] = field(default_factory=dict)
    # (day, substrate, issue, model)
    by_issue: dict[tuple[str, str, str, str], sm.Tokens] = field(default_factory=dict)
    # (day, substrate, issue) -> session ids
    issue_sessions: dict[tuple[str, str, str], set[str]] = field(default_factory=dict)
    sessions: dict[tuple[str, str], set[str]] = field(default_factory=dict)
    # (day, verb, model) over the priced substrates, Bedrock and subscription,
    # and (day, verb) -> session ids: `local --by verb`.
    by_verb: dict[tuple[str, str, str], sm.Tokens] = field(default_factory=dict)
    verb_sessions: dict[tuple[str, str], set[str]] = field(default_factory=dict)
    seen: set[str] = field(default_factory=set)
    parse_errors: int = 0
    # Transcripts that vanished or became unreadable mid-walk (a purge running
    # beside a live fleet), skipped rather than allowed to abort the run.
    unreadable: int = 0
    # Per day: sessions that spanned a UTC day, that rebased or re-enqueued,
    # and that stalled, and the main-session tokens spent after each
    # session's friction began.
    spanned: dict[str, set[str]] = field(default_factory=dict)
    rebased: dict[str, set[str]] = field(default_factory=dict)
    stalled: dict[str, set[str]] = field(default_factory=dict)
    # (day, substrate, model)
    friction_after: dict[tuple[str, str, str], sm.Tokens] = field(default_factory=dict)
    # Message and tool-use ids every transcript's `Friction` has counted, one
    # set across the walk for the reason `seen` is.
    friction_seen: set[str] = field(default_factory=set)
    # A record's timestamp -> the day it buckets under: the UTC date unless
    # `local` swaps in the machine zone's. Friction stays UTC-keyed either way.
    day_of: Callable[[str], str] = lambda stamp: stamp[:10]

    def ingest(
        self,
        line: str,
        substrate: str,
        issue: str | None,
        session: str,
        verb: str | None = None,
    ) -> dict | None:
        """Meter one line; returns the parsed record for any further reader."""
        if not line.strip():
            return None
        try:
            rec = json.loads(line)
        except ValueError:
            self.parse_errors += 1
            return None
        if not isinstance(rec, dict):
            return None
        self._ingest_record(rec, substrate, issue, session, verb)
        return rec

    def add_friction(self, friction: sm.Friction, substrate: str, session: str) -> None:
        """Roll one main transcript's friction into its days."""
        spans = len(friction.days) > 1
        for day in friction.days & self.days:
            if spans:
                self.spanned.setdefault(day, set()).add(session)
        for event in friction.events:
            if event.at and event.at[:10] in self.days:
                self.rebased.setdefault(event.at[:10], set()).add(session)
        if friction.stall_day in self.days:
            self.stalled.setdefault(friction.stall_day, set()).add(session)
        start = friction.start_index()
        if start is None:
            return
        for stamp, model, tokens in friction.timeline[start:]:
            if stamp is None or stamp[:10] not in self.days:
                continue
            acc = self.friction_after.setdefault(
                (stamp[:10], substrate, model), sm.Tokens()
            )
            acc.input += tokens.input
            acc.output += tokens.output
            acc.cache_creation += tokens.cache_creation
            acc.cache_read += tokens.cache_read

    def _ingest_record(
        self,
        rec: dict,
        substrate: str,
        issue: str | None,
        session: str,
        verb: str | None = None,
    ) -> None:
        msg = rec.get("message")
        if not isinstance(msg, dict) or not isinstance(msg.get("usage"), dict):
            return
        day = self.day_of(str(rec.get("timestamp", "")))
        if day not in self.days:
            return
        # One count per message id across the WHOLE walk, not per file: a
        # resumed session can carry its parent's messages forward into a new
        # transcript, and those are the same billed requests.
        msg_id = msg.get("id")
        if isinstance(msg_id, str) and msg_id:
            if msg_id in self.seen:
                return
            self.seen.add(msg_id)
        model = sm._model_of(msg)
        self.by_day.setdefault((day, substrate, model), sm.Tokens()).add(msg["usage"])
        issue = issue or NO_ISSUE
        key = (day, substrate, issue, model)
        self.by_issue.setdefault(key, sm.Tokens()).add(msg["usage"])
        self.issue_sessions.setdefault((day, substrate, issue), set()).add(session)
        self.sessions.setdefault((day, substrate), set()).add(session)
        # An unattributed substrate is never priced, so it joins no verb row.
        if substrate in (BEDROCK, SUBSCRIPTION):
            verb = verb or UNATTRIBUTED_VERB
            self.by_verb.setdefault((day, verb, model), sm.Tokens()).add(msg["usage"])
            self.verb_sessions.setdefault((day, verb), set()).add(session)


NO_ISSUE = "(no issue)"


def _prompt_text(rec: dict) -> str:
    content = (rec.get("message") or {}).get("content")
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(
            str(part.get("text", ""))
            for part in content
            if isinstance(part, dict) and part.get("type") == "text"
        )
    return ""


def _read_head(path: Path) -> tuple[str | None, str | None, str | None]:
    """``(cwd, issue or verb from the bootstrap prompt, session verb)`` — the
    prompt names the issue a base-checkout launch ran for, where no worktree
    tag does, or the verb of one with no issue (``schedule``), and every launch's
    session verb (:func:`session_verb_of_prompt`). The first few user records
    are tried, not only the first: a caveat or hook record can precede the
    command."""
    cwd = None
    issue = verb = None
    users = 0
    for line in sm._read_lines(path):
        try:
            rec = json.loads(line)
        except ValueError:
            continue
        if not isinstance(rec, dict):
            continue
        if cwd is None and isinstance(rec.get("cwd"), str) and rec["cwd"].strip():
            cwd = rec["cwd"].strip()
        if rec.get("type") == "user":
            text = _prompt_text(rec)
            day = (
                rec.get("timestamp") if isinstance(rec.get("timestamp"), str) else None
            )
            issue = issue or issue_of_prompt(text) or verb_of_prompt(text, day)
            verb = verb or session_verb_of_prompt(text, day)
            users += 1
            # The bootstrap prompt carries both, so the verb ends the read.
            if verb or users >= HEAD_USER_RECORDS:
                return cwd, issue, verb
    return cwd, issue, verb


# How many leading user records may hold the bootstrap prompt.
HEAD_USER_RECORDS = 3


def _oldest_first(paths) -> list[Path]:
    """``paths`` by last write, then name; one that vanished is dropped."""
    dated = []
    for path in paths:
        try:
            dated.append((path.stat().st_mtime, path.name, path))
        except OSError:
            continue
    return [path for _, _, path in sorted(dated)]


def walk(
    projects: Path,
    days: list[str],
    day_of: Callable[[str], str] | None = None,
    floor: float | None = None,
) -> Meter:
    """Meter every transcript that could hold a record on ``days``.

    A transcript last written before the first day cannot hold one, so it is
    skipped unread; a sub-agent transcript always finishes before its parent's
    last write, so the parent's mtime gates both. ``day_of`` and ``floor``
    re-bucket the walk (``local``): the day a timestamp falls on, and the
    epoch second the first one starts — UTC midnight of the first day when
    not given.

    A project's transcripts are walked oldest-written first. Every count is
    first-seen-wins across the walk, and a resumed session's parent stops
    being written before its child exists, so the parent's records stay the
    parent's. A parent last written before the window is skipped, and its
    child then carries those records as its own: a session resumed across
    days did span them, and the idle time between is a real stall.
    """
    meter = Meter(days=set(days))
    if day_of is not None:
        meter.day_of = day_of
    if floor is None:
        floor = (
            datetime.datetime.fromisoformat(min(days))
            .replace(tzinfo=datetime.timezone.utc)
            .timestamp()
        )
    if not projects.is_dir():
        return meter
    for project in sorted(projects.iterdir()):
        if not project.is_dir():
            continue
        for transcript in _oldest_first(project.glob("*.jsonl")):
            try:
                if transcript.stat().st_mtime < floor:
                    continue
            except OSError:
                continue
            try:
                cwd, prompted, verb = _read_head(transcript)
            except OSError:
                meter.unreadable += 1
                continue
            session = transcript.stem
            issue = issue_of(cwd) or prompted
            substrate = classify(cwd, session, issue)
            token = recorded_token(cwd, issue)
            verb = session_key(token, verb)
            files = [
                transcript,
                *sorted((project / session / "subagents").glob("*.jsonl")),
            ]
            friction = sm.Friction(meter.friction_seen)
            for path in files:
                try:
                    for line in sm._read_lines(path):
                        rec = meter.ingest(line, substrate, issue, session, verb)
                        if rec is not None and path == transcript:
                            friction.observe(rec)
                except OSError:
                    meter.unreadable += 1
            meter.add_friction(friction, substrate, session)
    return meter


# --------------------------------------------------------------------------- #
# Pricing.
# --------------------------------------------------------------------------- #


def price(tokens: sm.Tokens, model: str) -> float | None:
    """Dollars at ``model``'s Bedrock rate, or ``None`` when it has none."""
    try:
        return sm.Cost.price(tokens, model).total()
    except sm.UnpricedModel:
        return None


def day_summary(meter: Meter, day: str) -> dict:
    """One day's metered figures: per-substrate totals, the Bedrock share per
    service, and any model that carried tokens but has no rate.
    """
    out: dict = {
        "day": day,
        "substrates": {},
        "bedrock_by_service": {},
        "bedrock_tokens": {},
        "unpriced": [],
    }
    for (d, substrate, model), tokens in sorted(meter.by_day.items()):
        if d != day or not tokens.billable():
            continue
        if substrate == BEDROCK:
            out["bedrock_tokens"][model] = vars(tokens)
        dollars = price(tokens, model)
        entry = out["substrates"].setdefault(
            substrate, {"dollars": 0.0, "sessions": 0, "tokens": 0}
        )
        entry["sessions"] = len(meter.sessions.get((day, substrate), ()))
        entry["tokens"] += (
            tokens.input + tokens.output + tokens.cache_creation + tokens.cache_read
        )
        if dollars is None:
            if substrate == BEDROCK:
                out["unpriced"].append(model)
            continue
        entry["dollars"] += dollars
        if substrate == BEDROCK:
            service = service_for_model(model) or model
            out["bedrock_by_service"][service] = (
                out["bedrock_by_service"].get(service, 0.0) + dollars
            )
    friction = friction_summary(meter, day)
    if friction:
        out["friction"] = friction
    return out


def friction_summary(meter: Meter, day: str) -> dict | None:
    """The day's friction rollup, or ``None`` on a day without any: sessions
    that spanned a UTC day, that rebased or re-enqueued, and that stalled, and
    the main-session dollars each substrate spent that day after its
    sessions' friction began (the earliest of those events — see
    ``session_metrics.Friction.start_index``)."""
    spanned = meter.spanned.get(day, set())
    rebased = meter.rebased.get(day, set())
    stalled = meter.stalled.get(day, set())
    after_today = any(d == day for d, _, _ in meter.friction_after)
    if not (spanned or rebased or stalled or after_today):
        return None
    after: dict[str, float] = {}
    for (d, substrate, model), tokens in sorted(meter.friction_after.items()):
        if d == day:
            after[substrate] = after.get(substrate, 0.0) + (price(tokens, model) or 0.0)
    return {
        "spanned_sessions": len(spanned),
        "rebased_sessions": len(rebased),
        "stalled_sessions": len(stalled),
        "dollars_after": after,
    }


def render_friction(friction: dict) -> str:
    after = friction["dollars_after"]
    parts = [f"{money(after.get(BEDROCK, 0.0))} Bedrock"]
    if after.get(SUBSCRIPTION):
        parts.append(f"{money(after[SUBSCRIPTION])} subscription {sm.NOT_BILLED}")
    if after.get(UNATTRIBUTED):
        parts.append(f"{money(after[UNATTRIBUTED])} unattributed")
    return (
        "{} session(s) spanned a day, {} rebased or re-enqueued, "
        "{} stalled; {} after".format(
            friction["spanned_sessions"],
            friction["rebased_sessions"],
            friction["stalled_sessions"],
            ", ".join(parts),
        )
    )


def issue_costs(
    meter: Meter, days: list[str], substrate: str = BEDROCK
) -> list[tuple[str, float]]:
    """Dollars per issue on one substrate over ``days``, costliest first."""
    totals: dict[str, float] = {}
    for (day, sub, issue, model), tokens in meter.by_issue.items():
        if day in days and sub == substrate:
            totals[issue] = totals.get(issue, 0.0) + (price(tokens, model) or 0.0)
    return sorted(totals.items(), key=lambda kv: (-kv[1], kv[0]))


def issue_session_counts(
    meter: Meter, days: list[str], substrate: str
) -> list[tuple[str, int]]:
    """Sessions per issue on one non-Bedrock class over ``days``, most first.
    Listed rather than priced: subscription spend has no bill line to reconcile."""
    by_issue: dict[str, set[str]] = {}
    for (day, sub, issue), sessions in meter.issue_sessions.items():
        if day in days and sub == substrate:
            by_issue.setdefault(issue, set()).update(sessions)
    counts = [(issue, len(s)) for issue, s in by_issue.items()]
    return sorted(counts, key=lambda kv: (-kv[1], kv[0]))


# --------------------------------------------------------------------------- #
# AWS reads, through the CLI.
# --------------------------------------------------------------------------- #


class AwsError(RuntimeError):
    pass


def aws(args: list[str]) -> dict:
    cmd = ["aws", *args, "--output", "json"]
    try:
        profile = str(dev_config.get("aws.profile") or "").strip()
    except dev_config.DevConfigError as exc:
        # Never read under the default identity in place of the configured one.
        raise AwsError(f"aws {args[0]} {args[1]}: {exc}") from None
    if profile:
        cmd += ["--profile", profile]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise AwsError(f"aws {args[0]} {args[1]}: {exc}") from exc
    if proc.returncode != 0:
        tail = proc.stderr.strip().splitlines()[-1:] or ["no stderr"]
        raise AwsError(f"aws {args[0]} {args[1]} exited {proc.returncode}: {tail[0]}")
    try:
        return json.loads(proc.stdout or "{}")
    except ValueError as exc:
        raise AwsError(f"aws {args[0]} {args[1]}: output is not JSON") from exc


# What reading a field off a response of the wrong shape raises: a missing key
# or index, a non-dict body (`AttributeError` on `.get`), a non-numeric amount.
SHAPE_ERRORS = (AttributeError, KeyError, IndexError, TypeError, ValueError)


def _shape_error(what: str, exc: Exception) -> AwsError:
    """A response missing a field this tool reads. Raised as `AwsError` so it
    exits 2 rather than escaping as a traceback, whose status 1 would read as a
    flagged day.
    """
    return AwsError(f"unexpected {what} response: {type(exc).__name__}: {exc}")


def next_day(day: str) -> str:
    return (datetime.date.fromisoformat(day) + datetime.timedelta(days=1)).isoformat()


def parse_billed(response: dict) -> dict[str, dict[str, float]]:
    """Cost Explorer's grouped response -> ``{day: {service: dollars}}``,
    keeping only the Bedrock-edition services.
    """
    out: dict[str, dict[str, float]] = {}
    for period in response.get("ResultsByTime", []):
        day = period["TimePeriod"]["Start"]
        services = out.setdefault(day, {})
        for group in period.get("Groups", []):
            service = group["Keys"][0]
            if service.endswith(EDITION_SUFFIX):
                services[service] = float(group["Metrics"]["UnblendedCost"]["Amount"])
    return out


def fetch_billed(days: list[str]) -> dict[str, dict[str, float]]:
    response = aws(
        [
            "ce",
            "get-cost-and-usage",
            "--time-period",
            f"Start={min(days)},End={next_day(max(days))}",
            "--granularity",
            "DAILY",
            "--metrics",
            "UnblendedCost",
            "--filter",
            json.dumps({"Dimensions": {"Key": "RECORD_TYPE", "Values": ["Usage"]}}),
            "--group-by",
            "Type=DIMENSION,Key=SERVICE",
        ]
    )
    try:
        billed = parse_billed(response)
    except SHAPE_ERRORS as exc:
        raise _shape_error("Cost Explorer", exc) from exc
    return {day: billed.get(day, {}) for day in days}


def parse_usage(response: dict) -> dict[str, dict[str, tuple[float, float]]]:
    """Cost Explorer's response grouped by service and usage type ->
    ``{service: {usage_type: (quantity, dollars)}}``, Bedrock-edition services
    only, summed over every period in the response. A response carrying a
    ``NextPageToken`` is refused rather than read as the whole day.
    """
    if response.get("NextPageToken"):
        raise ValueError("response is paginated; only the first page arrived")
    out: dict[str, dict[str, tuple[float, float]]] = {}
    for period in response.get("ResultsByTime", []):
        for group in period.get("Groups", []):
            service, usage_type = group["Keys"]
            if not service.endswith(EDITION_SUFFIX):
                continue
            metrics = group["Metrics"]
            quantity = float(metrics["UsageQuantity"]["Amount"])
            dollars = float(metrics["UnblendedCost"]["Amount"])
            q, d = out.setdefault(service, {}).get(usage_type, (0.0, 0.0))
            out[service][usage_type] = (q + quantity, d + dollars)
    return out


def fetch_usage(day: str) -> dict[str, dict[str, tuple[float, float]]]:
    response = aws(
        [
            "ce",
            "get-cost-and-usage",
            "--time-period",
            f"Start={day},End={next_day(day)}",
            "--granularity",
            "DAILY",
            "--metrics",
            "UsageQuantity",
            "UnblendedCost",
            "--filter",
            json.dumps({"Dimensions": {"Key": "RECORD_TYPE", "Values": ["Usage"]}}),
            "--group-by",
            "Type=DIMENSION,Key=SERVICE",
            "Type=DIMENSION,Key=USAGE_TYPE",
        ]
    )
    try:
        return parse_usage(response)
    except SHAPE_ERRORS as exc:
        raise _shape_error("Cost Explorer", exc) from exc


# A usage type reads `<region>-MP:<region>_<tier>_tokens_standard-Units` (an
# older model files `InputTokenCount` / `OutputTokenCount` instead), and its
# `UsageQuantity` is in MILLIONS of tokens, so cost over quantity is already
# the per-million rate. Only the standard service tier and the 1h write map to a
# `Rates` field; anything else (a 5-minute write, a long-context or priority
# tier) is reported by name and kept out of every rate.
# Matched WHOLE, region prefix included, so a qualifier on either side of the
# tier (`USW2_batch_input_tokens_standard`) falls through to unrecognized.
USAGE_TIER_RE = re.compile(
    r"[A-Z0-9]+-MP:[A-Z0-9]+_(?:"
    r"(?:(input|output|cache_read)_tokens|(cache_write)_tokens_1h)_standard"
    r"|(Input|Output)TokenCount"
    r")-Units"
)


def tier_of(usage_type: str) -> str | None:
    """The `Rates` field a usage type bills, or ``None`` for one this tool
    does not recognize (a long-context or other tier, reported by name)."""
    match = USAGE_TIER_RE.fullmatch(usage_type)
    if not match:
        return None
    plain, write, legacy = match.groups()
    if write:
        return "cache_write_1h"
    return plain or legacy.lower()


def model_for_service(service: str) -> str | None:
    """The configured-rates model that bills under ``service``, if any."""
    for model in sm.configured_rates():
        if service_for_model(model) == service:
            return model
    return None


def derive_rates(usage: dict[str, tuple[float, float]]) -> dict:
    """One service's usage types -> the per-million rate each tier billed at,
    as cost over quantity, beside every usage type with its own figures.

    Usage types are summed per tier before dividing, so a tier billed under two
    names (say, one per region) still yields one rate; an unrecognized type is
    left out of every rate and listed, never averaged in.
    """
    tiers: dict[str, list[float]] = {}
    types = []
    for usage_type, (quantity, dollars) in sorted(usage.items()):
        tier = tier_of(usage_type)
        rate = dollars / quantity if quantity else None
        types.append(
            {
                "usage_type": usage_type,
                "tier": tier,
                "quantity": quantity,
                "dollars": dollars,
                "rate": rate,
            }
        )
        if tier:
            q, d = tiers.setdefault(tier, [0.0, 0.0])
            tiers[tier] = [q + quantity, d + dollars]
    rates = {tier: (d / q if q else None) for tier, (q, d) in tiers.items()}
    return {"rates": rates, "usage_types": types}


# "To the cent": each billed line is rounded, so a row that is exactly right
# can still differ from the summed bill by a fraction of a cent.
CENT = 0.01


def check_rates(model: str | None, derived: dict) -> dict:
    """Billed quantity per tier priced at the model's configured rate, against
    the bill. ``matches`` is ``None`` when there is no configured rate or an
    unrecognized usage type carried dollars."""
    rates = sm.rates_for(model) if model else None
    unknown = sum(t["dollars"] for t in derived["usage_types"] if t["tier"] is None)
    if rates is None:
        return {"model": model, "priced": None, "billed": None, "matches": None}
    priced = billed = 0.0
    for t in derived["usage_types"]:
        if t["tier"] is None:
            continue
        priced += t["quantity"] * getattr(rates, t["tier"])
        billed += t["dollars"]
    return {
        "model": model,
        "priced": priced,
        "billed": billed,
        "matches": None if unknown else abs(priced - billed) < CENT,
    }


def fetch_stack_params(wanted: list[str]) -> dict[str, float]:
    """The deployed agent stack's ``wanted`` parameters, as numbers."""
    stacks = aws(["cloudformation", "describe-stacks", "--stack-name", SPEND_CAP_STACK])
    try:
        params = {
            p["ParameterKey"]: float(p["ParameterValue"])
            for p in stacks["Stacks"][0]["Parameters"]
            if p["ParameterKey"] in wanted
        }
    except SHAPE_ERRORS as exc:
        raise _shape_error(SPEND_CAP_STACK, exc) from exc
    missing = sorted(set(wanted) - set(params))
    if missing:
        raise AwsError(f"{SPEND_CAP_STACK} carries no {', '.join(missing)}")
    return params


def fetch_estimate(
    days: list[str], params: dict[str, float] | None = None
) -> dict[str, float]:
    """The spend-cap alarms' estimate per UTC day, at the deployed rates."""
    if params is None:
        params = fetch_stack_params(list(SPEND_CAP_METRICS.values()))
    queries = [
        {
            "Id": f"m{i}",
            "MetricStat": {
                "Metric": {"Namespace": "AWS/Bedrock", "MetricName": name},
                "Period": 86400,
                "Stat": "Sum",
            },
        }
        for i, name in enumerate(SPEND_CAP_METRICS)
    ]
    response = aws(
        [
            "cloudwatch",
            "get-metric-data",
            "--start-time",
            f"{min(days)}T00:00:00Z",
            "--end-time",
            f"{next_day(max(days))}T00:00:00Z",
            "--metric-data-queries",
            json.dumps(queries),
        ]
    )
    try:
        return estimate_from(response, params, days)
    except SHAPE_ERRORS as exc:
        raise _shape_error("CloudWatch", exc) from exc


def estimate_from(
    response: dict, params: dict[str, float], days: list[str]
) -> dict[str, float]:
    rates = list(SPEND_CAP_METRICS.values())
    out = {day: 0.0 for day in days}
    for result in response.get("MetricDataResults", []):
        rate = params[rates[int(result["Id"][1:])]]
        for stamp, value in zip(result.get("Timestamps", []), result.get("Values", [])):
            # The CLI renders these in the machine's LOCAL offset
            # (`2026-10-12T17:00:00-07:00` for the 10-13 UTC bucket), so the
            # date prefix is the wrong day west of Greenwich. Normalize first.
            day = (
                datetime.datetime.fromisoformat(stamp.replace("Z", "+00:00"))
                .astimezone(datetime.timezone.utc)
                .date()
                .isoformat()
            )
            if day in out:
                out[day] += value * rate / 1_000_000
    return out


# --------------------------------------------------------------------------- #
# Comparison and rendering.
# --------------------------------------------------------------------------- #


def drift(metered: float, billed: float) -> float | None:
    return None if billed <= 0 else (metered - billed) / billed


def reconcile_day(summary: dict, billed: dict[str, float], tolerance: float) -> dict:
    """Metered against billed for one day. Services the transcripts priced are
    compared; a service whose model carried tokens but has no rate is
    unpriced; any other billed service is background.
    """
    metered_services = summary["bedrock_by_service"]
    unpriced_services = {service_for_model(m) for m in summary["unpriced"]}
    matched = unpriced = background = 0.0
    for service, dollars in billed.items():
        if service in metered_services:
            matched += dollars
        elif service in unpriced_services:
            unpriced += dollars
        else:
            background += dollars
    metered = sum(metered_services.values())
    expected = metered / (1 - CLASSIFIER_OVERHEAD)
    d = drift(expected, matched)
    gross = matched + unpriced + background
    judged = max(gross, metered) >= MIN_JUDGED_DOLLARS
    flagged = judged and (
        (d is not None and abs(d) > tolerance)
        or (matched == 0 and metered > 0)
        or (gross > 0 and background / gross > tolerance)
    )
    return {
        "metered": metered,
        "expected": expected,
        "billed_matched": matched,
        "billed_unpriced": unpriced,
        "billed_background": background,
        "raw_drift": drift(metered, matched),
        "drift": d,
        "tolerance": tolerance,
        "flagged": flagged,
    }


# The tiers the classifier bills on: a stateless call per tool use, so fresh
# input and output, while both cache tiers carry only what the transcripts did.
CLASSIFIER_TIERS = ("input", "output")


def classifier_split(
    summary: dict, usage: dict[str, dict[str, tuple[float, float]]]
) -> dict:
    """Split one day's drift after the classifier allowance into its two halves.

    The **classifier** half is the fresh tiers' gap once the whole
    `CLASSIFIER_OVERHEAD` allowance is charged to them; the **rest** half is the
    cache tiers' gap, plus any unrecognized usage type, which no transcript
    prices, and the whole expected figure of a metered service with no usage
    billed yet. Each is a fraction of the matched bill, signed as `drift` is,
    and the two sum to `reconcile_day`'s drift, so ``moved`` names the half
    that carries more of it. ``overhead`` is the day's measured classifier
    share (the fresh tiers' billed excess over metered, over the matched bill),
    the figure to set beside the constant when re-measuring it.
    """
    metered = {"fresh": 0.0, "cache": 0.0}
    no_usage = 0.0
    for model, tokens in summary["bedrock_tokens"].items():
        service = service_for_model(model)
        # Only a priced model reaches `bedrock_by_service`; an unpriced one is
        # `reconcile_day`'s unpriced line, outside the drift.
        if service not in summary["bedrock_by_service"]:
            continue
        cost = sm.Cost.price(sm.Tokens(**tokens), model)
        if service not in usage:
            no_usage += cost.total()
            continue
        metered["fresh"] += cost.input + cost.output
        metered["cache"] += cost.cache_read + cost.cache_write
    billed = {"fresh": 0.0, "cache": 0.0}
    for service in summary["bedrock_by_service"]:
        for usage_type, (_, dollars) in usage.get(service, {}).items():
            half = "fresh" if tier_of(usage_type) in CLASSIFIER_TIERS else "cache"
            billed[half] += dollars
    matched = billed["fresh"] + billed["cache"]
    if matched <= 0:
        return {"classifier": None, "rest": None, "overhead": None, "moved": None}
    allowance = (metered["fresh"] + metered["cache"]) * (
        CLASSIFIER_OVERHEAD / (1 - CLASSIFIER_OVERHEAD)
    )
    classifier = (metered["fresh"] + allowance - billed["fresh"]) / matched
    rest = (
        metered["cache"] + no_usage / (1 - CLASSIFIER_OVERHEAD) - billed["cache"]
    ) / matched
    return {
        "classifier": classifier,
        "rest": rest,
        "overhead": (billed["fresh"] - metered["fresh"]) / matched,
        "moved": "classifier" if abs(classifier) >= abs(rest) else "rest",
    }


def drift_tripped(rec: dict) -> bool:
    """Whether `reconcile_day` flagged the day for its drift, which it records
    beside the tolerance it judged against."""
    d = rec["drift"]
    return rec["flagged"] and d is not None and abs(d) > rec["tolerance"]


def render_split(split: dict, tripped: bool) -> str:
    """The drift's two halves, naming the one that moved when the drift itself
    tripped the flag — not a background-share or no-bill flag, which the split
    does not explain."""
    overhead = split["overhead"]
    measured = "n/a" if overhead is None else f"{overhead * 100:.1f}%"
    moved = f"  ({split['moved']} moved)" if tripped and split["moved"] else ""
    return (
        f"  split         classifier {pct(split['classifier'])}, "
        f"rest {pct(split['rest'])}; overhead {measured} measured, "
        f"{CLASSIFIER_OVERHEAD * 100:.1f}% allowed{moved}"
    )


def spend_cap_day(estimate: float, gross: float, tolerance: float) -> dict:
    """The cap's estimate against the billed gross for one day. Billed past the
    estimate by more than ``tolerance`` means the cap leaks. The estimate past
    billed by more than it is by design: every token is priced at the ceiling
    rate set, so that reads as such and is never flagged. A judged estimate
    against a zero bill is flagged apart: no ceiling explains it, and a broken
    billed read looks exactly like it (`reconcile_day` flags it too).
    """
    d = drift(estimate, gross)
    judged = max(estimate, gross) >= MIN_JUDGED_DOLLARS
    leaking = judged and gross > estimate * (1 + tolerance)
    no_bill = judged and gross == 0
    above = judged and d is not None and d > tolerance
    verdict = (
        "cap LEAKING"
        if leaking
        else "NO BILL against the estimate"
        if no_bill
        else "ok, estimate priced at the ceiling"
        if above
        else "ok"
    )
    return {
        "estimate": estimate,
        "billed": gross,
        "drift": d,
        "verdict": verdict,
        "flagged": leaking or no_bill,
    }


def bare_model(model: str) -> str:
    """The id a rates line keys: any context-window suffix (``[1m]``) dropped,
    the Bedrock spelling normalized."""
    return sm.normalize_model_id(model.split("[", 1)[0].strip())


def configured_models(
    get: Callable[[str], object] | None = None,
) -> dict[str, str]:
    """``{tier: model}`` for every tier the dev config names a model for.

    The four ``models.*`` rows are pinned (the launcher reads them once); this
    check runs in the startup pass, outside any launcher, so it reads them
    itself, under the named exception in ``dev_config_check``
    (``PINNED_READ_EXCEPTIONS``): read-only, and no other tool gains it. Each
    key is a literal so that check sees the read. ``get`` stands in for the
    dev config's reader; an unreadable config raises ``DevConfigError``.
    """
    get = dev_config.get if get is None else get
    raw = {
        "advisor": get("models.advisor"),
        "executor": get("models.executor"),
        "helper": get("models.helper"),
        "background": get("models.background"),
    }
    return {tier: str(v).strip() for tier, v in raw.items() if v and str(v).strip()}


def ceiling_check(
    deployed: dict[str, float],
    models: dict[str, str],
    lookup: Callable[[str], sm.Rates | None] = sm.rates_for,
) -> dict:
    """The deployed rate set against the dearest configured model per counter.

    ``needed`` is, per rate parameter, the highest rate among the priced
    models; ``enter`` is the value to deploy (the higher of the two), so a
    counter already above the need keeps its value. ``short`` names each
    parameter below its need; ``unpriced`` each model with no rates line.
    """
    priced: dict[str, sm.Rates] = {}
    unpriced = []
    for tier, model in models.items():
        bare = bare_model(model)
        rates = lookup(bare)
        if rates is None:
            unpriced.append(f"{bare} ({tier})")
        else:
            priced[bare] = rates
    needed = {
        param: max((getattr(r, field) for r in priced.values()), default=None)
        for param, field in RATE_FIELD_OF.items()
    }
    short = [p for p, need in needed.items() if need is not None and deployed[p] < need]
    enter = {
        p: deployed[p] if needed[p] is None else max(deployed[p], needed[p])
        for p in RATE_FIELD_OF
    }
    return {
        "deployed": deployed,
        "needed": needed,
        "enter": enter,
        "short": short,
        "unpriced": unpriced,
        "models": sorted(priced),
        # No priced model means the check never ran: a line to look at.
        "flagged": bool(short or unpriced or not priced),
    }


def render_ceiling(check: dict) -> tuple[str, list[str]]:
    """The ceiling check's line and, when a rate is short, its walk-through."""
    unpriced = check["unpriced"]
    tail = f"; unpriced: {', '.join(unpriced)}" if unpriced else ""
    if not check["short"]:
        if not check["models"]:
            return (
                "rate ceiling not checked: no configured model is priced, so the"
                " spend cap's token rates cannot be compared with the models you"
                " run; add a rates line for each model under `models.rates` in the"
                f" dev config (.claude/config/dev.toml){tail}",
                [],
            )
        return (
            f"rate ceiling ok for {len(check['models'])} priced model(s), at or "
            f"under the deployed rates{tail}",
            [],
        )
    line = (
        f"rate ceiling BELOW the dearest configured model on "
        f"{', '.join(check['short'])}{tail}"
    )
    steps = [f"enter these four values: {CEILING_WHERE}"]
    for param, value in check["enter"].items():
        now = check["deployed"][param]
        steps.append(f"{param} {value:g}" + (f" (now {now:g})" if value != now else ""))
    return line, steps


# How far back a rate offer looks for a settled day the model was billed.
RATE_SEARCH_DAYS = 14


def billed_rates(models: list[str], newest: str) -> dict:
    """What the bill offers as a rates line for each unrated model: ``offers``
    maps a model to its billed ``rates`` and the ``day`` read, the newest up to
    ``newest`` that billed it; ``none`` maps a model with no offer to why. Read
    only; an AWS failure is every model's reason, never an exception."""
    start = datetime.date.fromisoformat(newest)
    days = [
        (start - datetime.timedelta(days=n)).isoformat()
        for n in range(RATE_SEARCH_DAYS)
    ]
    offers: dict = {}
    none: dict = {}
    try:
        billed = fetch_billed(days)
        usage: dict = {}
        for model in models:
            service = service_for_model(model)
            if service is None:
                none[model] = "its id names no Bedrock service"
                continue
            day = next((d for d in days if billed[d].get(service, 0) > 0), None)
            if day is None:
                none[model] = f"no billed day in the last {RATE_SEARCH_DAYS}"
                continue
            if day not in usage:
                usage[day] = fetch_usage(day)
            derived = derive_rates(usage[day].get(service, {}))["rates"]
            missing = [f for f in dev_config.RATE_FIELDS if derived.get(f) is None]
            if missing:
                none[model] = f"{day} billed no {', '.join(missing)}"
                continue
            offers[model] = {
                "day": day,
                "rates": {f: round(derived[f], 4) for f in dev_config.RATE_FIELDS},
            }
    except AwsError as exc:
        none = {m: f"the bill was not read: {exc}" for m in models if m not in offers}
    return {"offers": offers, "none": none}


def guard_main(day: str, provisional: bool, as_json: bool) -> int:
    """The startup pass's spend line and rate-ceiling check, for one UTC day."""
    try:
        params = fetch_stack_params([*SPEND_CAP_METRICS.values(), SPEND_CAP_PARAM])
    except AwsError as exc:
        print(f"fleet_cost: {exc}", file=sys.stderr)
        return 2
    # The ceiling needs only the stack's parameters, so a failed estimate or
    # billing read costs the spend line, never the ceiling check.
    spend_error = None
    try:
        estimate = fetch_estimate([day], params)[day]
        gross = sum(fetch_billed([day])[day].values())
    except AwsError as exc:
        spend_error = str(exc) or "the estimate or billing read failed"
    deployed = {p: params[p] for p in RATE_FIELD_OF}
    try:
        models = configured_models()
    except dev_config.DevConfigError as exc:
        print(f"fleet_cost: {exc}", file=sys.stderr)
        return 2
    check = ceiling_check(deployed, models)
    if spend_error:
        spend = f"spend not read: {spend_error}"
    else:
        spend = (
            f"{day[5:]}{' provisional' if provisional else ''} (UTC): "
            f"{money(gross)} Bedrock before credits, estimate {money(estimate)}, "
            f"cap {money(params[SPEND_CAP_PARAM])}"
        )
    line, steps = render_ceiling(check)
    # Unrated models only, so a fully priced config costs no further bill read.
    unrated = sorted(
        {bare_model(m) for m in models.values() if sm.rates_for(bare_model(m)) is None}
    )
    if unrated:
        # D-1 is still settling, so an offer reads from D-2 back.
        settled = day
        if provisional:
            earlier = datetime.date.fromisoformat(day) - datetime.timedelta(days=1)
            settled = earlier.isoformat()
        check.update(billed_rates(unrated, settled))
        line += "".join(
            f"; no rates to offer for {m}: {why}" for m, why in check["none"].items()
        )
    report = {
        "day": day,
        "provisional": provisional,
        "billed": None if spend_error else gross,
        "estimate": None if spend_error else estimate,
        "cap": params[SPEND_CAP_PARAM],
        "spend_error": spend_error,
        "spend_line": spend,
        "ceiling": {**check, "line": line, "steps": steps},
    }
    print(json.dumps(report, indent=2) if as_json else "\n".join([spend, line, *steps]))
    return 1 if check["flagged"] else 0


# --------------------------------------------------------------------------- #
# The AWS credits left.
# --------------------------------------------------------------------------- #

# The API refuses a start date more than a year back; the date bounds the query
# window, and a grant begun before it is still returned while it is live.
CREDITS_WINDOW_DAYS = 360


def _credit_amount(obj: dict) -> float:
    """One ``{currencyAmount, currencyCode}`` object -> dollars; any currency
    but USD is an error naming it."""
    code = obj["currencyCode"]
    if code != "USD":
        raise AwsError(f"credit in {code}, not USD")
    return float(obj["currencyAmount"])


def _credit_moment(value) -> datetime.datetime:
    """A credit's timestamp: epoch seconds (a number or a numeric string) or an
    ISO 8601 text, as the CLI prints either."""
    if isinstance(value, bool):
        raise TypeError("a boolean is no timestamp")
    if isinstance(value, (int, float)) or (
        isinstance(value, str) and value.replace(".", "", 1).isdigit()
    ):
        try:
            return datetime.datetime.fromtimestamp(float(value), datetime.timezone.utc)
        except (OverflowError, OSError) as exc:
            raise ValueError(f"timestamp out of range: {value}") from exc
    moment = datetime.datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=datetime.timezone.utc)
    return moment


def parse_credits(response: dict, now: datetime.datetime) -> dict:
    """``get-credits`` -> the balance of the live credits. A credit is live
    when it is ENABLED, not past its end date and has no exhaust date (an
    expired grant is returned ENABLED with its full balance). ``left`` is the
    estimate, open month included, a credit with no estimate counting at its
    remaining amount; ``closed_left`` is the last closed bill's."""
    live = []
    for credit in response["credits"]:
        if credit["creditStatus"] != "ENABLED" or credit.get("exhaustDate"):
            continue
        end = credit.get("endDate")
        if end and _credit_moment(end) < now:
            continue
        live.append(credit)
    if not live:
        return {"live": 0}
    initial = sum(_credit_amount(c["initialAmount"]) for c in live)
    closed = sum(_credit_amount(c["remainingAmount"]) for c in live)
    left = sum(
        _credit_amount(
            c["estimatedAmount"] if c.get("estimatedAmount") else c["remainingAmount"]
        )
        for c in live
    )
    ends = [_credit_moment(c["endDate"]) for c in live if c.get("endDate")]
    estimated = all(c.get("estimatedAmount") for c in live)
    return {
        "live": len(live),
        "left": left,
        # Spent pairs with the figure the block heads: with any estimate
        # missing that is the closed bill's balance, so left and spent
        # still add up to the initial amount.
        "spent": initial - (left if estimated else closed),
        "initial": initial,
        "closed_left": closed,
        "expires": min(ends).date().isoformat() if ends else None,
        "estimated": estimated,
    }


def fetch_credits(now: datetime.datetime | None = None) -> dict:
    """The live credits' balance. The account id is read at run time and kept
    out of every value this returns, error text included."""
    now = now or datetime.datetime.now(datetime.timezone.utc)
    try:
        account = str(aws(["sts", "get-caller-identity"])["Account"])
    except SHAPE_ERRORS as exc:
        raise _shape_error("caller identity", exc) from exc
    start = (now - datetime.timedelta(days=CREDITS_WINDOW_DAYS)).date().isoformat()
    try:
        response = aws(
            [
                "billing",
                "get-credits",
                "--account-id",
                account,
                "--start-date",
                start,
            ]
        )
    except AwsError as exc:
        raise AwsError(str(exc).replace(account, "<account>")) from None
    try:
        return parse_credits(response, now)
    except AwsError:
        raise
    except SHAPE_ERRORS as exc:
        raise _shape_error("credits", exc) from exc


def render_credits(read: dict, doc: bool) -> list[str]:
    """The CREDITS block of the start-up report, from ``fetch_credits``'s
    result or ``{"error": <why>}``; ``doc`` swaps the aligned rows for bullets,
    where Linear collapses the alignment."""
    lead = "- " if doc else "  "
    if read.get("error"):
        return ["CREDITS", f"{lead}could not be read: {read['error']}"]
    if not read.get("live"):
        return ["CREDITS", f"{lead}no live credit"]

    def whole(dollars: float) -> str:
        return f"${dollars:,.0f}"

    estimated = read["estimated"]
    heading = (
        "CREDITS (estimated by AWS, open month included)"
        if estimated
        else "CREDITS (at the last closed bill)"
    )
    left = whole(read["left"] if estimated else read["closed_left"])
    spent = whole(read["spent"])
    rows = [
        ("left", f"{left} of {whole(read['initial'])}", left),
        ("spent", spent, spent),
    ]
    if read.get("expires"):
        expires = read["expires"]
        if read["live"] > 1:
            expires += f" (first of {read['live']} grants)"
        rows.append(("expires", expires, None))
    width = max(len(left), len(spent))
    lines = [heading]
    for label, text, amount in rows:
        if doc:
            lines.append(f"- {label} {text}")
        elif amount is None:
            lines.append(f"  {label:<7}  {text}")
        else:
            pad = " " * (width - len(amount))
            lines.append(f"  {label:<7}  {pad}{text}")
    if estimated:
        closed = f"at the last closed bill: {whole(read['closed_left'])} left"
        lines.append(f"{lead}{closed}")
    return lines


def credits_main(as_json: bool) -> int:
    try:
        read = fetch_credits()
    except AwsError as exc:
        print(f"fleet_cost: {exc}", file=sys.stderr)
        return 2
    print(
        json.dumps(read, indent=2)
        if as_json
        else "\n".join(render_credits(read, False))
    )
    return 0


def money(dollars: float) -> str:
    return f"${dollars:,.2f}"


def pct(fraction: float | None) -> str:
    return "n/a" if fraction is None else f"{fraction * 100:+.1f}%"


def render_meter(summary: dict, label: str) -> list[str]:
    subs = summary["substrates"]
    lines = [f"{label} (UTC)"]
    for name in (BEDROCK, SUBSCRIPTION, UNATTRIBUTED):
        entry = subs.get(name)
        if not entry:
            continue
        if name == BEDROCK:
            figure = money(entry["dollars"])
        elif name == SUBSCRIPTION:
            figure = f"{money(entry['dollars'])} {sm.NOT_BILLED}"
        else:
            figure = f"{money(entry['dollars'])} at Bedrock rates, NOT in the total"
        lines.append(f"  {name:<13} {entry['sessions']:>3} session(s)  {figure}")
    if summary["unpriced"]:
        lines.append("  unpriced: " + ", ".join(sorted(set(summary["unpriced"]))))
    return lines


def flag_mark(flagged: bool, provisional: bool) -> str:
    if provisional:
        return "  (provisional, not counted)"
    return "  FLAGGED" if flagged else ""


def resolve_days(given: list[str] | None, today: datetime.date) -> list[str]:
    if not given:
        return [(today - datetime.timedelta(days=n)).isoformat() for n in (2, 1)]
    # Canonicalized, because `fromisoformat` also accepts the basic `20261013`
    # form on newer Pythons, which would then match no transcript timestamp.
    dates = sorted({datetime.date.fromisoformat(day) for day in given})
    for date in dates:
        if date >= today:
            raise ValueError(f"{date} is not a complete UTC day yet")
    return [date.isoformat() for date in dates]


def render_rates(service: str, derived: dict, check: dict) -> list[str]:
    def rate(tier: str) -> str:
        value = derived["rates"].get(tier)
        return "-" if value is None else f"{value:.4f}"

    lines = [
        f"{service.removesuffix(EDITION_SUFFIX)}  per 1M: input {rate('input')}  "
        f"output {rate('output')}  cache read {rate('cache_read')}  "
        f"cache write {rate('cache_write_1h')}"
    ]
    for t in derived["usage_types"]:
        lines.append(
            f"  {t['usage_type']:<48} {t['tier'] or 'UNRECOGNIZED':<14} "
            f"{t['quantity']:>12,.4f}M  {money(t['dollars'])}"
        )
    if check["matches"] is not None:
        verdict = "reproduces the bill" if check["matches"] else "DOES NOT match"
        lines.append(
            f"  your configured rate for {check['model']}: "
            f"{money(check['priced'])} priced vs "
            f"{money(check['billed'])} billed, {verdict}"
        )
    elif check["model"] is None:
        lines.append(f"  no model with a {sm.RATES_KEY} entry bills under this service")
    else:
        lines.append(
            f"  your configured rate for {check['model']}: not judged, "
            "an unrecognized type billed"
        )
    return lines


def rates_main(day: str, as_json: bool) -> int:
    """Per-model rates the bill implies for ``day``. Exit 1 when a model's row
    fails to reproduce its bill or cannot be judged because an unrecognized
    usage type billed, 2 on an AWS error, else 0."""
    try:
        usage = fetch_usage(day)
    except AwsError as exc:
        print(f"fleet_cost: {exc}", file=sys.stderr)
        return 2
    report: dict = {"day": day, "services": {}}
    lines = [f"{day} (UTC) rates billed, by Bedrock-edition service"]
    mismatched = False
    for service in sorted(usage):
        derived = derive_rates(usage[service])
        check = check_rates(model_for_service(service), derived)
        cannot_judge = check["model"] is not None and check["matches"] is None
        mismatched |= check["matches"] is False or cannot_judge
        # The id a rates line would name: the configured model, else the one
        # the service's name spells, so an unrated model gets a line to paste.
        model = check["model"] or model_of_service(service)
        report["services"][service] = {**derived, "check": check, "model": model}
        lines += render_rates(service, derived, check)
    if not usage:
        lines.append("  no Bedrock-edition usage billed")
    print(json.dumps(report, indent=2) if as_json else "\n".join(lines))
    return 1 if mismatched else 0


# --------------------------------------------------------------------------- #
# Spend by local day.
# --------------------------------------------------------------------------- #

LOCAL_DAYS = 7
HOURLY_OFF = "hourly granularity off"
HOUR = datetime.timedelta(hours=1)


def local_midnight(date: datetime.date, tz=None) -> datetime.datetime:
    """The aware instant ``date`` starts in ``tz`` (the machine zone when
    None) — computed per day, so a week that crosses a DST change keeps each
    day's own offset."""
    naive = datetime.datetime.combine(date, datetime.time())
    return naive.replace(tzinfo=tz) if tz is not None else naive.astimezone()


def local_windows(
    now: datetime.datetime, tz=None
) -> list[tuple[str, datetime.datetime, datetime.datetime]]:
    """``(day, start, end)`` for the last ``LOCAL_DAYS`` complete local days,
    oldest first, then today from midnight to ``now``."""
    today = now.astimezone(tz).date()
    out = []
    for back in range(LOCAL_DAYS, 0, -1):
        day = today - datetime.timedelta(days=back)
        nxt = day + datetime.timedelta(days=1)
        out.append((day.isoformat(), local_midnight(day, tz), local_midnight(nxt, tz)))
    out.append((today.isoformat(), local_midnight(today, tz), now))
    return out


def local_day_of(tz=None) -> Callable[[str], str]:
    """A transcript timestamp (UTC, ``…Z``) -> its local date. Cached by the
    minute, the finest grain any zone offset has."""
    cache: dict[str, str] = {}

    def day_of(stamp: str) -> str:
        key = stamp[:16]
        if key not in cache:
            try:
                at = datetime.datetime.fromisoformat(f"{key}:00+00:00")
            except ValueError:
                cache[key] = ""
            else:
                cache[key] = at.astimezone(tz).date().isoformat()
        return cache[key]

    return day_of


def _utc(text: str) -> datetime.datetime:
    return datetime.datetime.fromisoformat(text.replace("Z", "+00:00"))


def _ce_hour(at: datetime.datetime) -> str:
    """``at`` on Cost Explorer's hourly grid, rounded down."""
    utc = at.astimezone(datetime.timezone.utc)
    return utc.replace(minute=0, second=0, microsecond=0).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_hourly(response: dict) -> list[tuple[datetime.datetime, float]]:
    """An hourly Cost Explorer page -> ``(hour start, Bedrock-edition
    dollars)`` per period."""
    out = []
    for period in response.get("ResultsByTime", []):
        dollars = sum(
            float(group["Metrics"]["UnblendedCost"]["Amount"])
            for group in period.get("Groups", [])
            if group["Keys"][0].endswith(EDITION_SUFFIX)
        )
        out.append((_utc(period["TimePeriod"]["Start"]), dollars))
    return out


def fetch_hourly(
    start: datetime.datetime, end: datetime.datetime
) -> list[tuple[datetime.datetime, float]]:
    """Every complete hour from ``start`` to ``end``, paged — ``end`` floored,
    so the read never asks for an hour still running, which has no data yet
    anyway. Needs the payer account's hourly-granularity preference; without
    it the read is refused."""
    args = [
        "ce",
        "get-cost-and-usage",
        "--time-period",
        f"Start={_ce_hour(start)},End={_ce_hour(end)}",
        "--granularity",
        "HOURLY",
        "--metrics",
        "UnblendedCost",
        "--filter",
        json.dumps({"Dimensions": {"Key": "RECORD_TYPE", "Values": ["Usage"]}}),
        "--group-by",
        "Type=DIMENSION,Key=SERVICE",
    ]
    hours: list[tuple[datetime.datetime, float]] = []
    token = None
    while True:
        response = aws(args + (["--next-page-token", token] if token else []))
        try:
            hours += parse_hourly(response)
            token = response.get("NextPageToken")
        except SHAPE_ERRORS as exc:
            raise _shape_error("hourly Cost Explorer", exc) from exc
        if not token:
            return hours


def hourly_off(exc: AwsError) -> bool:
    """The refusal Cost Explorer gives while the hourly preference is off:
    ``Hourly data granularity is an opt-in only feature`` (measured
    2026-10-29)."""
    text = str(exc).lower()
    return "hourly" in text and "opt-in" in text


def bucket_hours(
    hours: list[tuple[datetime.datetime, float]], tz=None
) -> tuple[dict[str, float], datetime.datetime | None]:
    """``({local day: dollars}, end of the last hour that billed)``. Each hour
    lands on the local day it starts in; in a zone whose offset is not whole
    hours, an hour straddling midnight goes to the day it starts in."""
    days: dict[str, float] = {}
    through = None
    for start, dollars in hours:
        day = start.astimezone(tz).date().isoformat()
        days[day] = days.get(day, 0.0) + dollars
        if dollars > 0 and (through is None or start + HOUR > through):
            through = start + HOUR
    return days, through


def verb_breakdown(meter: Meter, days: str | list[str]) -> list[dict]:
    """Spend by session key — a recorded token, else the prompt verb — over
    one day or several, Bedrock and subscription at Bedrock rates, costliest
    first, each row naming its :func:`group_of`. A session spanning two of the
    days counts once. Priced as :func:`day_summary` prices a substrate: a
    zero-usage record (``<synthetic>``) is skipped, and a model with no rate
    is named in ``unpriced`` and left out of the dollars."""
    wanted = {days} if isinstance(days, str) else set(days)

    def by_key(index: dict[tuple[str, str], set[str]]) -> dict[str, set[str]]:
        found: dict[str, set[str]] = {}
        for (d, v), ids in index.items():
            if d in wanted:
                found.setdefault(v, set()).update(ids)
        return found

    def priced_sum(index: dict, verb: str, unpriced: list[str]) -> tuple[float, bool]:
        dollars, rated = 0.0, False
        for (d, v, model), tokens in sorted(index.items()):
            if d not in wanted or v != verb or not tokens.billable():
                continue
            priced = price(tokens, model)
            if priced is None:
                if model not in unpriced:
                    unpriced.append(model)
            else:
                dollars += priced
                rated = True
        return dollars, rated

    sessions = by_key(meter.verb_sessions)
    out = []
    for verb in sorted(sessions):
        unpriced: list[str] = []
        dollars, rated = priced_sum(meter.by_verb, verb, unpriced)
        out.append(
            {
                "verb": verb,
                "group": group_of(verb),
                "dollars": dollars,
                "sessions": len(sessions[verb]),
                "unpriced": unpriced,
                "rated": rated,
            }
        )
    out.sort(key=lambda r: (-r["dollars"], r["verb"]))
    return out


def group_verbs(rows: list[dict]) -> list[dict]:
    """:func:`verb_breakdown`'s rows as subtotals in :data:`GROUP_ORDER`, each
    with its members (costliest first); an empty group is left out."""
    groups: dict[str, dict] = {}
    for r in rows:
        g = groups.setdefault(
            r.get("group") or group_of(r["verb"]),
            {
                "dollars": 0.0,
                "sessions": 0,
                "unpriced": [],
                "rated": False,
                "members": [],
            },
        )
        g["dollars"] += r["dollars"]
        g["sessions"] += r["sessions"]
        g["rated"] = g["rated"] or r.get("rated", True)
        g["unpriced"] += [m for m in r.get("unpriced", []) if m not in g["unpriced"]]
        g["members"].append(r)
    return [{"group": name, **groups[name]} for name in GROUP_ORDER if name in groups]


def _verb_cell(name: str, r: dict) -> str:
    """One meter cell: the rated models' dollars, each unrated model named as
    excluded, or the figure withheld when no model in it has a rate — never a
    zero that reads as a price (``session_metrics.excluding`` / ``withheld``)."""
    unpriced = r.get("unpriced") or []
    if unpriced and not r.get("rated", True):
        return f"{name} {sm.withheld(unpriced)} ({r['sessions']})"
    excluded = f", {sm.excluding(unpriced)}" if unpriced else ""
    return f"{name} {money(r['dollars'])} ({r['sessions']}){excluded}"


def _group_cell(g: dict) -> str:
    """A group's subtotal cell. A one-member group names its member, so an
    unknown token keeps its name without a members line."""
    members = g["members"]
    name = g["group"]
    if len(members) == 1 and members[0]["verb"] != name:
        name = f"{name} ({members[0]['verb']})"
    return _verb_cell(name, g)


def render_verbs(rows: list[dict]) -> list[str]:
    """The grouped row, its subtotals first, then one indented line per group
    of two or more members::

        by verb: build $310 (6) · board (schedule) $42 (1)
          build: Task/Bedrock $300 (5) · task $10 (1)
    """
    groups = group_verbs(rows)
    cells, lines = [], []
    for g in groups:
        members = g["members"]
        cells.append(_group_cell(g))
        if len(members) > 1:
            lines.append(
                f"  {g['group']}: "
                + " · ".join(_verb_cell(m["verb"], m) for m in members)
            )
    return ["by verb: " + (" · ".join(cells) or "no session"), *lines]


def local_report(
    meter: Meter,
    windows,
    billed,
    through,
    billed_state: str,
    tz=None,
    by_verb: bool = False,
):
    """The ``local`` subcommand's structured result; ``by_verb`` adds each
    day's :func:`verb_breakdown` as its ``by_verb`` list, and the seven
    complete days' as the week's."""
    today = windows[-1][0]
    rows = []
    for day, _, _ in windows:
        subs = day_summary(meter, day)["substrates"]
        bedrock, subscription = subs.get(BEDROCK) or {}, subs.get(SUBSCRIPTION) or {}
        row = {
            "day": day,
            "label": "today so far"
            if day == today
            else "yesterday"
            if day == windows[-2][0]
            else datetime.date.fromisoformat(day).strftime("%a"),
            "billed": None if billed is None else billed.get(day, 0.0),
            "metered": bedrock.get("dollars", 0.0),
            "sessions": bedrock.get("sessions", 0),
            "subscription": subscription.get("dollars", 0.0),
            "subscription_sessions": subscription.get("sessions", 0),
        }
        if by_verb:
            row["by_verb"] = verb_breakdown(meter, day)
        rows.append(row)
    week = rows[:-1]
    week_row = {
        "billed": None if billed is None else sum(r["billed"] for r in week),
        "metered": sum(r["metered"] for r in week),
        "subscription": sum(r["subscription"] for r in week),
    }
    if by_verb:
        week_row["by_verb"] = verb_breakdown(meter, [r["day"] for r in week])
    return {
        "zone": windows[-1][2].astimezone(tz).tzname(),
        "billed": billed_state,
        "billed_through": None
        if through is None
        else through.astimezone(tz).strftime("%Y-%m-%d %H:%M"),
        "days": rows,
        "week": week_row,
        "unreadable_transcripts": meter.unreadable,
    }


def local_heading(report: dict) -> str:
    """The legend the rows lean on. Shared with startup."""
    state = report["billed"]
    if state == "ok":
        through = report["billed_through"]
        state = f"billed through {through}" if through else "nothing billed yet"
    return (
        f"by local day ({report['zone']}), {state}; metered and subscription at Bedrock "
        "rates (sessions), the subscription not billed"
    )


def local_row(row: dict, state: str) -> str:
    """One day: billed beside metered, the subscription apart. Shared with startup."""
    billed = money(row["billed"]) if row["billed"] is not None else state
    return (
        f"{row['day']} {row['label']}: billed {billed} | metered "
        f"{money(row['metered'])} ({row['sessions']}) | subscription "
        f"{money(row['subscription'])} ({row['subscription_sessions']})"
    )


def local_week(report: dict) -> str:
    week = report["week"]
    billed = money(week["billed"]) if week["billed"] is not None else report["billed"]
    return (
        f"last {LOCAL_DAYS} days: billed {billed} | metered "
        f"{money(week['metered'])} | subscription {money(week['subscription'])}"
    )


def local_main(
    as_json: bool,
    tz=None,
    now: datetime.datetime | None = None,
    by_verb: bool = False,
) -> int:
    """Spend per local day, each day's verb breakdown under its line when
    ``by_verb``. A failed billed read is a column state, not an exit: the
    metered side still prints."""
    now = now or datetime.datetime.now(datetime.timezone.utc)
    windows = local_windows(now, tz)
    meter = walk(
        sm.claude_home() / "projects",
        [day for day, _, _ in windows],
        day_of=local_day_of(tz),
        floor=windows[0][1].timestamp(),
    )
    billed, through, state = None, None, "ok"
    try:
        billed, through = bucket_hours(fetch_hourly(windows[0][1], now), tz)
    except AwsError as exc:
        state = HOURLY_OFF if hourly_off(exc) else f"billed read failed: {exc}"
    report = local_report(meter, windows, billed, through, state, tz, by_verb)
    if as_json:
        print(json.dumps(report, indent=2))
        return 0
    lines = [local_heading(report)]
    for row in report["days"]:
        lines.append(f"  {local_row(row, report['billed'])}")
        if "by_verb" in row:
            lines += [f"    {line}" for line in render_verbs(row["by_verb"])]
    lines.append(f"  {local_week(report)}")
    if "by_verb" in report["week"]:
        lines += [f"    {line}" for line in render_verbs(report["week"]["by_verb"])]
    if meter.unreadable:
        lines.append(f"skipped {meter.unreadable} unreadable transcript(s)")
    print("\n".join(lines))
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n", 1)[0])
    sub = parser.add_subparsers(dest="command", required=True)
    for name in ("meter", "reconcile", "spend-cap"):
        cmd = sub.add_parser(name)
        cmd.add_argument(
            "--day",
            action="append",
            help="a complete UTC day, repeatable (default: D-2 and D-1)",
        )
        cmd.add_argument("--tolerance", type=float, default=DEFAULT_TOLERANCE)
        cmd.add_argument("--top", type=int, default=5, help="issues to list per run")
        cmd.add_argument("--json", action="store_true", help="emit the full breakdown")
    cmd = sub.add_parser("rates")
    cmd.add_argument("day", help="a complete UTC day")
    cmd.add_argument("--json", action="store_true", help="emit the full breakdown")
    cmd = sub.add_parser("guard")
    cmd.add_argument("--day", help="a complete UTC day (default: D-1)")
    cmd.add_argument("--json", action="store_true", help="emit the full breakdown")
    cmd = sub.add_parser("local")
    cmd.add_argument("--json", action="store_true", help="emit the full breakdown")
    cmd.add_argument(
        "--by",
        choices=["verb"],
        help="add one breakdown row per day under its line",
    )
    cmd = sub.add_parser("credits")
    cmd.add_argument("--json", action="store_true", help="emit the balance as JSON")
    cmd = sub.add_parser("backfill-claude")
    cmd.add_argument("--dry-run", action="store_true", help="count, write nothing")
    args = parser.parse_args(argv)
    if args.command == "credits":
        return credits_main(args.json)
    if args.command == "local":
        return local_main(args.json, by_verb=args.by == "verb")
    if args.command == "backfill-claude":
        return backfill_main(args.dry_run)

    today = datetime.datetime.now(datetime.timezone.utc).date()
    yesterday = (today - datetime.timedelta(days=1)).isoformat()
    if args.command == "guard":
        try:
            day = resolve_days([args.day or yesterday], today)[0]
        except ValueError as exc:
            print(f"fleet_cost: {exc}", file=sys.stderr)
            return 2
        return guard_main(day, day == yesterday, args.json)
    try:
        days = resolve_days([args.day] if args.command == "rates" else args.day, today)
    except ValueError as exc:
        print(f"fleet_cost: {exc}", file=sys.stderr)
        return 2
    if args.command == "rates":
        return rates_main(days[0], args.json)
    provisional = (today - datetime.timedelta(days=1)).isoformat()

    def label(day: str) -> str:
        return f"{day}{' provisional' if day == provisional else ''}"

    report: dict = {"days": {}, "tolerance": args.tolerance}
    lines: list[str] = []
    flagged = False
    try:
        if args.command in ("meter", "reconcile"):
            meter = walk(sm.claude_home() / "projects", days)
            billed = fetch_billed(days) if args.command == "reconcile" else {}
            for day in days:
                summary = day_summary(meter, day)
                lines += render_meter(summary, label(day))
                if args.command == "reconcile":
                    rec = reconcile_day(summary, billed[day], args.tolerance)
                    summary["reconcile"] = rec
                    flagged |= rec["flagged"] and day != provisional
                    unpriced = rec["billed_unpriced"]
                    lines.append(
                        "  bill          {} matched, {}{} background; drift {} "
                        "after classifier, {} raw{}".format(
                            money(rec["billed_matched"]),
                            f"{money(unpriced)} unpriced, " if unpriced else "",
                            money(rec["billed_background"]),
                            pct(rec["drift"]),
                            pct(rec["raw_drift"]),
                            flag_mark(rec["flagged"], day == provisional),
                        )
                    )
                    split = classifier_split(summary, fetch_usage(day))
                    rec["split"] = split
                    lines.append(render_split(split, drift_tripped(rec)))
                if "friction" in summary:
                    lines.append(
                        f"  friction      {render_friction(summary['friction'])}"
                    )
                summary["provisional"] = day == provisional
                report["days"][day] = summary
            issues = issue_costs(meter, days)
            report["issues"] = issues
            report["unreadable_transcripts"] = meter.unreadable
            if issues:
                top = ", ".join(f"{i} {money(c)}" for i, c in issues[: args.top])
                lines.append(f"costliest issues: {top}")
            subscription_issues = issue_costs(meter, days, SUBSCRIPTION)
            report["subscription_issue_costs"] = subscription_issues
            if subscription_issues:
                top = ", ".join(
                    f"{i} {money(c)}" for i, c in subscription_issues[: args.top]
                )
                lines.append(f"subscription issues {sm.NOT_BILLED}: {top}")
            for substrate in (SUBSCRIPTION, UNATTRIBUTED):
                counts = issue_session_counts(meter, days, substrate)
                report[f"{substrate}_issues"] = counts
                if counts:
                    top = ", ".join(f"{i} ({n})" for i, n in counts[: args.top])
                    lines.append(f"{substrate} sessions by issue: {top}")
            if meter.unreadable:
                lines.append(f"skipped {meter.unreadable} unreadable transcript(s)")
        else:
            estimate = fetch_estimate(days)
            billed = fetch_billed(days)
            for day in days:
                cap = spend_cap_day(
                    estimate[day], sum(billed[day].values()), args.tolerance
                )
                flagged |= cap["flagged"] and day != provisional
                lines.append(
                    f"{label(day)} (UTC)  estimate {money(cap['estimate'])}  "
                    f"billed {money(cap['billed'])}  {pct(cap['drift'])}  "
                    f"{cap['verdict']}{flag_mark(False, day == provisional)}"
                )
                report["days"][day] = {**cap, "provisional": day == provisional}
    except AwsError as exc:
        print(f"fleet_cost: {exc}", file=sys.stderr)
        return 2

    print(json.dumps(report, indent=2, default=list) if args.json else "\n".join(lines))
    return 1 if flagged else 0


if __name__ == "__main__":
    sys.exit(main())
