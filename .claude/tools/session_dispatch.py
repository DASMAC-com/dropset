#!/usr/bin/env python3
# cspell:word commenters
"""Open a new iTerm tab per session verb and type the verb into it.

A board session's dispatch arm (the scheduler's, or the curator's for an
architect spin-off): it names a task that is ready to start,
offers to start it, and on the operator's yes runs this. The ask-then-yes IS
the authorization, the same class as `fleet go` — for the scheduler that yes is
the start trigger (or, on "this wave only", each later wave's ask) — and the one
gate this tool adds is the machine's (below), never a second ask.

    python3 .claude/tools/session_dispatch.py issue 1234
    python3 .claude/tools/session_dispatch.py issue 1234 + issue 1240 + schedule
    python3 .claude/tools/session_dispatch.py --dry-run schedule

**An issue is dispatched by number** (`issue <n>`), never by role: the title's
issue token names the role and substrate, and the launcher reads it. The
machine gate still needs the role (a task builds, an architect is free, a
chore is as its body says), so each `issue <n>` is resolved before admission —
from its recorded launch for a reopen, else from the title through the title
guard as a library (`verb_check.resolve`). A title that cannot be read, or
carries no launch token, refuses that issue and so the whole batch; a reopen
reads no title, so an unreachable Linear never blocks one.

**A dispatch opens a TAB in the dispatching session's own window**, never a new
window: the operator drives the fleet from one window, so a dispatched session
has to land beside the session that started it rather than as another
window to hunt for. Operator ruling, 2026-09-10, on seeing two resumes arrive as
separate windows. This reverses an earlier "one iTerm window per session is
load-bearing" rationale that used to be stated here, in the `schedule` skill's step
5, and in the local-integrations convention doc.

**A dispatched `fleet` opens no tab at all**: it runs `fleet_resume.py` in
process (`run_fleet`), so the roll-call prints into the dispatching session
and the sessions it resumes open as tabs beside it. The tab driver's
window-create fallback once put a dispatched `fleet go` in a window of its own.
The operator's own typed `fleet go` is the shell verb, unchanged.

A tab still never falls back to typing into the CURRENT session — the failure
path prints the verb instead. Typing a launch verb into a session that is
already running something remains the one outcome worse than not dispatching at
all, and that hazard was never what the window-per-session rule bought.

Several verbs in one invocation are separated by a bare `+`, which keeps the
one-verb form untouched and costs one driver round trip for the whole batch
rather than one per tab. `+` is safe as a separator precisely because the
grammar below refuses it as a verb or an argument.

WHY PURE PYTHON AND NOT APPLESCRIPT. The machine is Apple-only and single-user,
and iTerm's Python API is its supported automation surface; the AppleScript path
this replaces is one more language in the toolbox for no capability gained. Best
effort is the ratified bar — getting it working beats getting it bulletproof —
which is why every failure path below prints the verb it *would* have typed, so
the operator can paste it by hand and lose nothing but the convenience.

**A kick-off travels with the launch.** `--kickoff <n>=<file>` writes the file's
text beside issue n's class record, where the launcher (`_dropset_kickoff`) folds it
into the boot prompt — or, for a session that already exists, the resume's
first message — and removes it. A message sent after the launch bounces while
the new session is still starting, and was re-sent whole on a later wake.

**A task's kick-off carries only its issue's lines.** Every fresh `task` launch
boots with the committed standing lines (`.claude/shared/kickoff-standing.md`)
after its own, then the batch's `--notes <file>` (the day's notices — a sibling
merged); a task with no `--kickoff` gets those two alone, and a reopen its own
and the notes, never the standing lines it booted with. A scheduler once
re-typed the same four or five lines into almost every kick-off, and
hand-edited three of them when a sibling merged. An architect's or chore's
kick-off is passed through untouched.

**So do the session secrets.** Each tab is handed the Linear key
and Bedrock token this process holds (the token from the hand-over variable on
the subscription) over a one-shot pipe made before its verb is typed
(`secrets_handoff`), so a dispatched tab raises no 1Password prompt for them.
`fleet.secrets_handoff = 0` in the dev config turns it off. No mode prints a
value.

The iTerm driving itself lives in `iterm_api`, shared with `fleet_resume.py`;
see there for the interpreter dance that keeps this repo's own Python
stdlib-only while still reaching a library that is not.

**THE MACHINE GATE.** Before any tab opens, every verb is classed — `free`
(no cargo, no Docker, no PR) or `building` — and the machine-load probe
(`machine_load.py`) is read before each placement (see "One admission at a
time" below; `fleet_resume.py` reads it once for its resume list). What fits is
admitted; the rest is printed as `held` with the number that refused it, and a
scheduler session re-dispatches it when a slot opens. `--wait <minutes>` does
that waiting in the tool, re-reading the gate every `WAIT_POLL_S` while nothing
fits until the batch is placed or the time runs out, so a full fleet costs one
call rather than a turn per retry. A hold
on the total also names the **finished** sessions: an idle tab whose issue is
In Review or Done, holding a slot until it closes. Every slot, free or
building, spends one of `fleet.total`, the ceiling on live top-level
clients the probe applies
and nothing here overrides. `--over-budget` admits past every other check, as
the operator's word in their own tab. A probe with no reading (exit 3) never
halts the fleet: the batch is admitted under the total alone, and the dispatch
says why — unless the total itself is unset, or the dev config unreadable,
which holds the whole batch and names the cause. `fleet_resume.py` runs the
same gate over its resume list, which is why the gate is public here rather
than inlined in `run`.

**Architects and tasks have a cap of their own**, `fleet.n_agents.plan`
(default 4; `fleet.architect_total` is its retired alias) and
`fleet.n_agents.task` (default 16), since an architect needs the operator's
attention more than a task does and a task draws on the build and test
resources. Each still spends one of the total. The live ones are counted from
the launch records, not the probe, so the cap holds with no machine reading: a
`<n>.class` whose pid is a live `claude`, keyed on an issue number, beside a
`<n>.tier` reading `advisor` for an architect, and no `<n>.tier` for a task —
a day-keyed scheduler or curator never counts — plus the sessions of the role
this batch already admitted and those any gate reserved inside the TTL (the
ledger's architects and tasks columns, below), deduped by issue. A held one
prints `architects (N of C)` or `tasks (N of C)`, and an architect's remedy
names the idle architects whose issue is handed off. A cap set below the live
count stops nothing live; it holds only the launches past it. A malformed
value, an unreadable dev config or a process table that cannot be read holds
every session of the role and says why; `--over-budget` lifts the caps like the
machine checks. **The `issue resume` picker is exempt**: its role is chosen in
its tab after dispatch, so the gate cannot know it, and holding every picker
would hold task reopens too. The operator picking in that tab is the
attention the cap guards, so a picker that reopens an architect is theirs.

**One admission at a time.** The probe counts live `claude` processes, and a
just-typed verb has none for its first seconds, so a reading lags every launch
just made; three `--wait` forms once each spent the same free slots and
started fifteen sessions in one burst. So a gate that launches what it admits
(`reserve`) reads, admits and appends to a reservation ledger under one
machine-wide flock, and every reading spends the ledger's unexpired pending
launches (`RESERVATION_TTL_S`). Each ledger line also names the architects and
tasks it admitted, so a second process counts them against their caps before
their clients are live. Admission is staggered: one slot per fresh
reading, its tab opened and printed at once, `STAGGER_S` before the next —
never a whole batch on one reading. And a second `--wait` form is refused
while one is open (`WAIT_LOCK`), never merged into its queue.

**THE BOARD GATE comes first.** Each issue-keyed verb's blocking edges are
re-read live (`open_blockers`) just before the machine gate, and a verb with an
open blocker is printed `held  <verb>: blocked by <ids>` and skipped. A
listing read earlier is not enough: an edge placed while its message to the
dispatcher was in flight once launched a blocked issue. `--over-budget` lifts
the machine gate only, never an edge; an unreadable read admits with a note.

**The knobs are read at call time** from the dev config's `[fleet]` table
(`dev_config.py`), never from the calling shell, which holds whatever it was
launched with: a long-lived scheduler tab would otherwise refuse every
dispatch at a total raised since.
"""

from __future__ import annotations

import argparse
import contextlib
import fcntl
import json
import os
import re
import shlex
import subprocess
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path

import board_batch
import dev_config
import iterm_api
import linear_issue
import machine_load
import mcp_server_set
import secrets_handoff
import verb_check

#: The verbs this can dispatch, each mapped to a validator for its arguments.
#:
#: THIS IS INPUT VALIDATION, NOT POLICY. The ratified design says the dispatcher
#: takes the verb and its arguments verbatim and adds no policy of its own; the
#: role and substrate an issue launches on are its title's. What this refuses
#: is not a *choice*
#: but a *shape*: the tool types its argument into an interactive shell, so
#: anything that is not one of these forms would be arbitrary command execution
#: wearing a verb's name. A caller wanting a shell command has a shell.
#: `\Z` and `re.ASCII`, both deliberately, and neither is theoretical.
#: Python's `$` matches just before a trailing newline, so `^\d+$` accepts
#: `"1234\n"` — a different shape than the shell's grammar takes, reaching a
#: line that gets typed into a live shell. And bare `\d` is Unicode-aware, so
#: `eng-١٢٣` would validate as a tag. `shlex.quote` downstream keeps either
#: from being exploitable; the point of this table is to refuse the shape.
_TAG = re.compile(r"\A(?:eng-)?\d+\Z", re.ASCII)

#: The substrate override words, the same on every verb that takes one.
_SUBSTRATES = ("anthropic", "bedrock")

#: The daily-role verbs, each mapped to the iTerm role its tab will carry —
#: which places the tab (`iterm_api.insert_index`): the curator's last,
#: the others just before it. Every other verb's tab is a worker's. `dev`,
#: which starts the development session, opens no role of its own: it runs
#: the startup pass and dispatches the others, or on a started day reopens the
#: scheduler, so its tab rests where the scheduler's does.
DAILY_VERBS = {
    "dev": iterm_api.SCHEDULE_ROLE,
    "schedule": iterm_api.SCHEDULE_ROLE,
    "curate": iterm_api.CURATE_ROLE,
    "audit": iterm_api.AUDIT_ROLE,
    # REMOVE-ALIAS(ENG-2989): the pre-rename verb, typed by a tab opened before it.
    "analyze": iterm_api.AUDIT_ROLE,
}


def configured_server_names() -> list[str]:
    """The MCP server names the launcher would accept, from the user config."""
    try:
        return sorted(
            mcp_server_set.configured_servers(
                mcp_server_set.user_config_path(os.environ)
            )
        )
    except (mcp_server_set.Refusal, ValueError, OSError):
        return []


def validate(argv: list[str], configured: list[str] | None = None) -> list[str]:
    """Return the verb words to type, or raise ``ValueError`` naming the problem.

    Any verb takes trailing server words (`+<name>` / `-<name>`), which the
    shell reads into the session's server record. Each must name a configured
    server (`configured`, the user config's when None), as the launcher
    refuses an unknown one; the dispatcher also refuses a `-<name>` the
    launcher would take for a server since dropped from the config.

    Mirrors the grammar in `.claude/shell/init.zsh`. The two must agree, and the
    failure of disagreement is one-directional and cheap: a form this rejects
    that the shell accepts costs the operator a hand-typed launch, while a form
    this accepts that the shell rejects costs a confused error in a fresh
    window. Neither is silent, which is what makes duplicating the grammar
    acceptable rather than a second source of truth to keep in sync. The
    `issue` forms are pinned on both sides by one case table,
    `tests/issue_grammar.py`, which both sides' tests read; a new form is
    pinned only once it has a row there.
    """
    if not argv:
        raise ValueError("no verb given")

    cut = len(argv)
    while cut > 1 and _SERVER_WORD.fullmatch(argv[cut - 1]):
        cut -= 1
    argv, server_words = argv[:cut], argv[cut:]
    if server_words:
        if argv[:2] == ["issue", "resume"] or argv[0] in ("fleet", "dev"):
            raise ValueError(f"`{' '.join(argv)}` takes no server words")
        known = configured_server_names() if configured is None else configured
        missing = [w[1:] for w in server_words if w[1:] not in known]
        # The launcher refuses a `-<name>` of a role default; an `issue` is
        # judged by the task set, the one role that has defaults.
        role = argv[0] if argv[0] in DAILY_VERBS else "task"
        try:
            defaults = mcp_server_set.role_default(role)
        except mcp_server_set.Refusal:
            defaults = []
        kept = [w for w in server_words if w[0] == "-" and w[1:] in defaults]
        if kept:
            raise ValueError(
                f"{' '.join(kept)}: in the role's default set, not removable"
            )
        if missing:
            raise ValueError(
                f"no configured MCP server named {' '.join(missing)} — configured:"
                f" {' '.join(sorted(known)) or '(none)'}"
            )
    return [*_validate_verb(argv), *server_words]


#: A trailing server word: `+<name>` / `-<name>`, the name dotless.
_SERVER_WORD = re.compile(r"[+-][A-Za-z0-9][A-Za-z0-9_-]*", re.ASCII)


def _validate_verb(argv: list[str]) -> list[str]:
    """`validate`'s grammar for the verb words alone."""
    verb, args = argv[0], argv[1:]

    if verb == "issue":
        # The one issue verb: no role and no substrate word, both of which the
        # title's issue token names. `issue resume` alone is the picker, a
        # legitimate thing to dispatch; `issue resume <n>` is no form, since
        # `issue <n>` already reopens. The shell says the same.
        if args == ["resume"]:
            return ["issue", "resume"]
        if len(args) != 1 or not _TAG.match(args[0]):
            raise ValueError("`issue` takes one eng-### tag or number, or `resume`")
        # `_TAG` admits `0` and `eng-0`; the shell refuses both at launch,
        # since 0 is not a Linear issue number. Mirror that here rather than
        # open a tab whose session LOOKS started and is idle, and keep the
        # all-or-nothing property: one bad verb dispatches none.
        if re.fullmatch(r"(?:eng-)?0+", args[0], re.ASCII):
            raise ValueError("`issue` needs a real issue number; 0 is not one")
        return ["issue", args[0]]

    if verb == "fleet":
        if not args:
            return ["fleet"]
        if args == ["go"]:
            return ["fleet", "go"]
        raise ValueError("`fleet` takes nothing or `go`")

    if verb in DAILY_VERBS:
        # The daily-role verbs: the day names the session, so no number.
        if len(args) > 1 or (args and args[0] not in _SUBSTRATES):
            raise ValueError(f"`{verb}` takes nothing, or anthropic or bedrock")
        return [verb, *args]

    raise ValueError(
        f"unknown verb {verb!r} — the verbs are issue, fleet, " + ", ".join(DAILY_VERBS)
    )


#: Separates one verb from the next in a batch dispatch.
#:
#: A separator rather than inference, deliberately. The verb names are a closed
#: set, so consecutive verbs look as if they could be split apart without one —
#: but a retired verb once took a lowercase name, which could match another
#: verb, so `<verb> <name>` was ambiguous between one verb and two, and any
#: future worded argument would make it so again. On a boundary that types into a
#: live shell, an explicit separator beats a heuristic that is right most of the
#: time. `+` is not a legal verb or argument under the grammar above, so it can
#: never collide with one; `--` was rejected because argparse strips a lone `--`
#: even out of a REMAINDER.
VERB_SEPARATOR = "+"


def split_verbs(words: list[str]) -> list[list[str]]:
    """Split a flat word list into one word list per verb, on `+`.

    Raises ``ValueError`` on an empty group — a doubled, leading, or trailing
    separator. That is a typo rather than a request, and the alternative (quietly
    dropping the empty group) would dispatch a batch of a different size than the
    caller wrote, which is the sort of near-miss this tool must not paper over.
    """
    groups: list[list[str]] = [[]]
    for word in words:
        if word == VERB_SEPARATOR:
            groups.append([])
        else:
            groups[-1].append(word)

    if len(groups) > 1 and any(not group for group in groups):
        raise ValueError(
            f"empty verb around a `{VERB_SEPARATOR}` separator — "
            f"write `verb {VERB_SEPARATOR} verb`, with a verb on each side"
        )
    return groups


def command_line(words: list[str]) -> str:
    """The exact text to type. Quoted defensively even though `validate` has
    already constrained every word to a shell-safe shape — the quoting is a
    property of this function, not of today's caller."""
    return " ".join(shlex.quote(word) for word in words)


FREE, BUILDING = "free", "building"

#: Each verb's class. The daily-role verbs run no cargo and no Docker and
#: open no PR, so only the machine checks can refuse them; `fleet` is free
#: because each session it resumes meets this same gate inside
#: `fleet_resume.py` (and `run` never gates it: it runs in process, no tab).
#: `issue` is absent on purpose — its class is its ROLE's (`ROLE_CLASS`) —
#: and a verb added later is building until this says otherwise, the
#: direction that errs toward refusing.
VERB_CLASS = {
    "curate": FREE,
    "dev": FREE,
    "fleet": FREE,
    "audit": FREE,
    "analyze": FREE,  # REMOVE-ALIAS(ENG-2989): the pre-rename verb
    "schedule": FREE,
}

#: An `issue <n>`'s class by the role it resolves to (`issue_role`): a task
#: builds, an architect is free. `chore` is absent on purpose — its body is
#: inspected (`build_command`) — and `issue resume`, whose role the picker
#: alone knows, is building.
ROLE_CLASS = {"architect": FREE, "task": BUILDING}

#: Where a chore body names a build or deploy command. Searched only inside
#: code spans and fenced blocks, where a body writes a command: in prose "make
#: sure" and "anchor on" are English, and matching them would class every chore
#: as building. The guards either side keep `anchor-v2` and `make_x.py` out
#: (`docker-compose` is named so the guard does not drop it). `localnet` has no
#: prose sense, so it counts anywhere.
_CODE = re.compile(r"```.*?```|~~~.*?~~~|`[^`\n]+`", re.DOTALL)
_BUILD_COMMAND = re.compile(
    r"(?<![\w./-])(make|cargo|anchor|docker-compose|docker)"
    r"(?:[ \t]+([\w:./-]+))?(?![\w-])",
    re.ASCII,
)
_LOCALNET = re.compile(r"\blocalnet\b", re.IGNORECASE)


def build_command(body: str) -> str | None:
    """The first build or deploy command a chore body names, or ``None``."""
    for span in _CODE.findall(body):
        if match := _BUILD_COMMAND.search(span):
            return " ".join(word for word in match.groups() if word)
    match = _LOCALNET.search(body)
    return match.group(0).lower() if match else None


def issue_number(tag: str) -> str:
    """``eng-0123`` → ``123``, the key the launcher's records use."""
    return str(int(tag.rsplit("-", 1)[-1]))


def fetch_body(number: str) -> str | None:
    """An issue's body through the issue tool's fetch, or ``None`` if unreadable.

    Planning's shell holds `DROPSET_LINEAR_API_KEY`; a shell without it, Linear being
    down, or any reply the tool rejects all read as unreadable, which the
    caller classes as building.
    """
    api_key = os.environ.get("DROPSET_LINEAR_API_KEY", "").strip()
    if not api_key:
        return None
    try:
        issue = linear_issue.fetch_issue_body(api_key, f"ENG-{number}")
    except Exception:  # noqa: BLE001 — every failure is "unreadable", by design
        return None
    return issue.get("description") or ""


@dataclass
class Slot:
    """One verb as the gate sees it."""

    command: str
    cls: str
    #: Shown after the command — `(task)`, `(architect, free)`,
    #: `(chore, builds: make demo)` — or empty for `issue resume`.
    label: str = ""
    #: The issue number of a chore, whose class is written for the launcher.
    record: str | None = None
    #: The issue number a kick-off for this verb is keyed on (`kickoff_number`).
    issue: str | None = None
    #: An architect session, held to the architects' cap (`ArchitectCap`).
    architect: bool = False
    #: An `issue <n>`'s role (`issue_role`); a `task` boots with the standing
    #: lines (`compose_kickoffs`).
    role: str | None = None

    @property
    def shown(self) -> str:
        return f"{self.command} {self.label}" if self.label else self.command


#: The role each recorded `.tier` names; a marker with no `.tier` is a task's.
_TIER_ROLE = {"helper": "chore", "advisor": "architect"}


def recorded_role(directory: Path, number: str) -> str | None:
    """The role a launch already recorded for ``number``, else ``None``.

    The launcher's own reading (`_dropset_marker_key`, `_dropset_resume_tier`): the
    substrate marker under the bare number, or a legacy ``eng-`` one, and its
    ``.tier`` beside it. A recorded launch is a reopen, which reads no title,
    so neither does this: an unreachable Linear never blocks one. A stale
    marker whose session is gone makes the launcher read the title after all;
    the class here is then the recorded role's, which differs only for an
    issue whose role changed since, itself a new issue.
    """
    for key in (number, f"eng-{number}"):
        if not (directory / key).is_file():
            continue
        try:
            tier = (directory / f"{key}.tier").read_text().strip()
        except OSError:
            tier = ""
        return _TIER_ROLE.get(tier, "task")
    return None


def issue_role(number: str, directory: Path, resolve=None) -> str:
    """The role ``issue <number>`` will launch: the recorded one for a reopen,
    else the title token's, read live through the title guard.

    Raises ``verb_check.VerbCheckError`` when a new launch's title cannot be
    read or carries no launch token — the launcher would refuse it too.
    """
    role = recorded_role(directory, number)
    if role is not None:
        return role
    try:
        return (resolve or verb_check.resolve)(number)[0]
    except verb_check.VerbCheckError as exc:
        raise verb_check.VerbCheckError(f"ENG-{number}: {exc}") from None


def classify(
    words: list[str],
    override: str | None = None,
    fetch=None,
    *,
    directory: Path | None = None,
    resolve=None,
) -> Slot:
    """Class one validated verb. ``override`` is `--class`, which binds chores.

    An ``issue <n>`` is classed by its role (`issue_role`), which raises
    ``verb_check.VerbCheckError`` for a title the launcher would refuse.
    """
    fetch = fetch or fetch_body
    command = command_line(words)
    issue = kickoff_number(words)
    if words[0] != "issue":
        cls = VERB_CLASS.get(words[0], BUILDING)
        return Slot(command, cls, "(free)" if cls == FREE else "", issue=issue)
    if issue is None:
        # The picker: role unknown until chosen in its tab, so never an
        # architect here — exempt from the architects' cap by design.
        return Slot(command, BUILDING)
    role = issue_role(issue, directory or state_dir(), resolve)
    if role != "chore":
        cls = ROLE_CLASS.get(role, BUILDING)
        label = f"({role}, free)" if cls == FREE else f"({role})"
        return Slot(
            command,
            cls,
            label,
            issue=issue,
            architect=role == "architect",
            role=role,
        )
    if override:
        reason = "--class"
    else:
        body = fetch(issue)
        reason = "body unreadable" if body is None else build_command(body)
        override = BUILDING if reason else FREE
    label = (
        f"(chore, builds: {reason})"
        if override == BUILDING
        else ("(chore, free, --class)" if reason == "--class" else "(chore, free)")
    )
    return Slot(command, override, label, record=issue, issue=issue, role=role)


#: The verbs whose launcher reads a kick-off at boot (`_dropset_kickoff` in
#: `.claude/shell/init.zsh`): each starts or reopens a session keyed on its
#: issue number, whose boot skill takes the kick-off text as its arguments.
KICKOFF_VERBS = ("issue",)


def kickoff_number(words: list[str]) -> str | None:
    """The issue number a validated verb's kick-off is keyed on, else ``None``.

    ``issue resume`` is the picker, which names no issue.
    """
    if words[0] not in KICKOFF_VERBS or words[1:2] == ["resume"]:
        return None
    return issue_number(words[1])


def parse_kickoffs(specs: list[str], groups: list[list[str]]) -> dict[str, str]:
    """Each ``--kickoff <n>=<file>`` as ``{number: text}``, or ``ValueError``.

    Checked before any tab opens, like a malformed verb: a kick-off naming no
    verb in the batch, an unreadable file or an empty one dispatches nothing,
    since a launch that boots without the kick-off it was meant to carry is
    the bounce this flag exists to remove.
    """
    numbers = {kickoff_number(words) for words in groups} - {None}
    kickoffs: dict[str, str] = {}
    for spec in specs:
        tag, sep, path = spec.partition("=")
        if not sep or not path or not _TAG.match(tag):
            raise ValueError(f"--kickoff takes <n>=<file>, not {spec!r}")
        number = issue_number(tag)
        if number not in numbers:
            raise ValueError(f"--kickoff {number}: no issue {number} in the batch")
        if number in kickoffs:
            raise ValueError(f"--kickoff {number} is given twice")
        try:
            text = Path(path).read_text()
        except (OSError, UnicodeDecodeError) as exc:
            raise ValueError(
                f"--kickoff {number}: cannot read {path} ({exc})"
            ) from None
        if not text.strip():
            raise ValueError(f"--kickoff {number}: {path} is empty")
        kickoffs[number] = text.strip() + "\n"
    return kickoffs


#: The committed standing lines every task launch boots with, so a kick-off
#: file carries only its issue's own lines.
STANDING = Path(__file__).resolve().parents[1] / "shared" / "kickoff-standing.md"


def read_notes(path: str | None) -> str:
    """The ``--notes`` file's text — the day's notices for every task launch
    in the batch — or ``ValueError``, checked before any tab like a kick-off."""
    if path is None:
        return ""
    try:
        text = Path(path).read_text()
    except (OSError, UnicodeDecodeError) as exc:
        raise ValueError(f"--notes: cannot read {path} ({exc})") from None
    if not text.strip():
        raise ValueError(f"--notes: {path} is empty")
    return text.strip() + "\n"


def compose_kickoffs(
    slots: list[Slot],
    kickoffs: dict[str, str],
    notes: str = "",
    standing: Path = STANDING,
    directory: Path | None = None,
) -> tuple[dict[str, str], list[str]]:
    """Each kick-off as it boots, and a warning when the standing file is
    unreadable. A ``task``'s fresh launch gets its own lines, then the
    standing lines, then the batch's ``notes`` — one source each, so a
    sibling's merge is one edit to the notes file, never one per kick-off. A
    reopen (a launch already recorded in ``directory``) gets its own lines and
    the notes, which are news to it, but not the standing lines: the kick-off
    is a live session's next message, and those are boot text it already had. Any other role gets its own kick-off untouched:
    an architect's is fixed text, a chore builds nothing."""
    warnings: list[str] = []
    try:
        lines = standing.read_text().strip() + "\n"
    except (OSError, UnicodeDecodeError) as exc:
        lines = ""
        warnings.append(f"standing lines not added: cannot read {standing} ({exc})")
    out = dict(kickoffs)
    for slot in slots:
        if slot.role != "task" or slot.issue is None:
            continue
        reopen = recorded_role(directory or state_dir(), slot.issue) is not None
        parts = [kickoffs.get(slot.issue, ""), "" if reopen else lines, notes]
        out[slot.issue] = "\n".join(p for p in parts if p)
        if not out[slot.issue]:
            del out[slot.issue]
    return out, warnings


def handoff_key(words: list[str]) -> str | None:
    """The key a validated verb's secrets hand-off is keyed on, else ``None``.

    An issue's number, as its kick-off is keyed, or a daily verb's own name, as
    its launcher sets `_dropset_launch_key` (`.claude/shell/init.zsh`). ``issue
    resume`` (the picker) names no launch, so it reads 1Password itself.
    """
    if words[0] in DAILY_VERBS:
        return words[0]
    return kickoff_number(words)


def kickoff_path(directory: Path, number: str) -> Path:
    """Where the launcher's `_dropset_kickoff` looks for issue ``number``'s kick-off."""
    return directory / f"{number}.kickoff.md"


def write_kickoffs(
    slots: list[Slot], kickoffs: dict[str, str], directory: Path
) -> tuple[set[str], list[str]]:
    """Write each admitted slot's kick-off; return the issues written and the
    lines naming a failure.

    Written before the tab opens, so the launcher finds it at boot; the
    launcher removes it once read, so it is delivered once. A held verb gets
    none — re-dispatching it passes the flag again. A failed write never
    stops the dispatch; its line says to send that kick-off as a message.
    """
    written: set[str] = set()
    failed = []
    for slot in slots:
        if slot.issue is None or slot.issue not in kickoffs:
            continue
        path = kickoff_path(directory, slot.issue)
        try:
            directory.mkdir(parents=True, exist_ok=True)
            path.write_text(kickoffs[slot.issue])
        except OSError as exc:
            failed.append(
                f"kick-off for {slot.issue} not written ({exc}) — "
                "message it to the session instead"
            )
        else:
            written.add(slot.issue)
    return written, failed


#: The issue-body heading a dispatched kick-off is recorded under.
KICKOFF_HEADING = "## Kick-off inputs"


def add_kickoff_input(stored: str, text: str, day: str) -> str | None:
    """``stored`` with ``text`` added under the kick-off heading, dated ``day``,
    or ``None`` when the heading already holds it.

    A section already present is extended at its end (before the next heading
    of its level or above), never duplicated; otherwise it is appended.
    """
    text = text.strip()
    if not text:
        return None
    lines = stored.rstrip().split("\n") if stored.strip() else []
    start = next((i for i, ln in enumerate(lines) if ln == KICKOFF_HEADING), None)
    entry = f"**{day}**\n\n{text}"
    if start is None:
        head = "\n".join(lines)
        return (f"{head}\n\n" if head else "") + f"{KICKOFF_HEADING}\n\n{entry}\n"
    # The section ends at the next heading outside a code fence.
    end = len(lines)
    fenced = False
    for i in range(start + 1, len(lines)):
        if lines[i].lstrip().startswith(("```", "~~~")):
            fenced = not fenced
        elif not fenced and re.match(r"#{1,2} ", lines[i]):
            end = i
            break
    # Whole-line match anywhere after the heading, so a heading inside the text
    # cannot hide it. A body Linear rewrote (a mention, a link) may miss and
    # re-add the entry: a duplicate line, never a lost one.
    if f"\n{text}\n" in "\n" + "\n".join(lines[start:]) + "\n":
        return None
    section = "\n".join(lines[:end]).rstrip()
    tail = "\n".join(lines[end:])
    return f"{section}\n\n{entry}\n" + (f"\n{tail}\n" if tail else "")


def record_kickoffs(slots: list[Slot], kickoffs: dict[str, str], day: str) -> list[str]:
    """Append each admitted slot's own kick-off text to its issue body.

    Done before the tab opens, so the brief shows everything the session was
    told. Text already under the heading is not added again, so a re-dispatch
    or a reopen adds nothing twice. A failure only yields a line naming it;
    it never stops the launch.
    """
    failed = []
    for slot in slots:
        if slot.issue is None or slot.issue not in kickoffs:
            continue
        tag = f"ENG-{slot.issue}"
        api_key = os.environ.get("DROPSET_LINEAR_API_KEY", "").strip()
        try:
            if not api_key:
                raise linear_issue.LinearIssueError("no DROPSET_LINEAR_API_KEY")
            issue = linear_issue.fetch_issue_body(api_key, tag)
            body = add_kickoff_input(
                issue.get("description") or "", kickoffs[slot.issue], day
            )
            if body is None:
                continue
            data = linear_issue._post(
                api_key,
                linear_issue._BODY_MUTATION,
                {"id": issue["id"], "description": body},
            )
            if not (data.get("issueUpdate") or {}).get("success"):
                raise linear_issue.LinearIssueError("the body write reported failure")
        except (linear_issue.LinearIssueError, OSError) as exc:
            failed.append(f"kick-off for {slot.issue} not recorded on {tag} ({exc})")
    return failed


def state_dir() -> Path:
    """The base checkout's session-substrate directory, the probe's own."""
    return machine_load.default_state_dir()


def write_records(slots: list[Slot], directory: Path) -> None:
    """Record each admitted chore's class beside its substrate marker.

    The class alone, no pid: the launcher stamps `<class> <pid>` when its
    `claude` starts, reading the class from here, and a resume reads it back
    instead of re-inspecting. A record already holding this class is left
    alone, so re-dispatching a live chore keeps the pid its launcher stamped
    rather than dropping it from the probe's count. Best effort — a lost
    record costs a chore counted as building, never a dispatch.
    """
    for slot in slots:
        if slot.record is None:
            continue
        path = directory / f"{slot.record}.class"
        try:
            if path.read_text().split()[:1] == [slot.cls]:
                continue
        except OSError:
            pass
        try:
            directory.mkdir(parents=True, exist_ok=True)
            path.write_text(f"{slot.cls}\n")
        except OSError:
            continue


def recorded_class(directory: Path, number: str) -> str:
    """The class a session's record holds; building when there is none."""
    for key in (number, f"eng-{number}"):
        try:
            cls = (directory / f"{key}.class").read_text().split()[0]
        except (OSError, IndexError):
            continue
        if cls in (FREE, BUILDING):
            return cls
    return BUILDING


#: The plan agents' own cap and the task agents' own, each a dev config knob
#: with a default (`fleet.architect_total` is the plan knob's retired alias,
#: which the reader resolves). Read at call time, as every fleet knob is.
ARCHITECT_KNOB = "fleet.n_agents.plan"
TASK_KNOB = "fleet.n_agents.task"

#: What a hold on a knob asks for.
KNOB_REMEDY = "the knob set in the dev config"


def role_limit(read) -> tuple[str, str]:
    """``(raw, error)``: one role's cap as text (empty when unset), or the
    reason no cap can be read — an unreadable dev config holds every session
    of the role, as a malformed cap does. `read` is the knob's own
    `dev_config.get` call, so each key is a literal the config check sees."""
    try:
        value = read()
    except dev_config.DevConfigError as exc:
        return "", f"the dev config is unreadable ({exc})"
    return dev_config.scalar_text(value).strip(), ""


def architect_limit() -> tuple[str, str]:
    """`role_limit` for the plan agents' knob."""
    return role_limit(lambda: dev_config.get("fleet.n_agents.plan"))


def task_limit() -> tuple[str, str]:
    """`role_limit` for the task agents' knob."""
    return role_limit(lambda: dev_config.get("fleet.n_agents.task"))


def live_claude_pids(runner=None) -> set[int]:
    """The pids of the live `claude` processes, the probe's own process-table
    read. Raises `machine_load.NoReading` when the table cannot be read."""
    table = machine_load.parse_ps((runner or machine_load.run)(machine_load.PS_TABLE))
    return {proc.pid for proc in table if proc.comm == "claude"}


def live_sessions(directory: Path, pids: set[int], role: str) -> set[str]:
    """The issue numbers of the live sessions of one role: a `<key>.class`
    record whose pid is in `pids`, keyed on an issue number, beside the
    `<key>.tier` that names the role (`_TIER_ROLE`; no `.tier` is a task's).
    A day-keyed scheduler or curator (also advisor tier) is not issue-keyed,
    and a dead record names no live pid."""
    live: set[str] = set()
    if not directory.is_dir():
        return live
    for path in sorted(directory.glob("*.class")):
        key = path.name.removesuffix(".class")
        if not _TAG.fullmatch(key):
            continue
        try:
            _, pid = path.read_text().split()
        except (OSError, ValueError):
            continue
        try:
            tier = (directory / f"{key}.tier").read_text().strip()
        except OSError:
            tier = ""
        if _TIER_ROLE.get(tier, "task") == role and pid.isdigit() and int(pid) in pids:
            live.add(issue_number(key))
    return live


def live_issue_numbers() -> set[str]:
    """The issue numbers holding a live session of any role, by the launch
    records' pids. A record can precede the Linear state move, so a board write
    that must not pull an issue from under a session asks here beside its state
    check. Best effort: a session with no stamped record (one reopened by the
    resume picker, or not yet started) is not seen. Raises
    `machine_load.NoReading` when the process table cannot be read."""
    directory, pids = state_dir(), live_claude_pids()
    roles = {"task", *_TIER_ROLE.values()}
    return set().union(*(live_sessions(directory, pids, role) for role in roles))


def live_architects(directory: Path, pids: set[int]) -> set[str]:
    """`live_sessions` of the architects (`.tier` reading `advisor`)."""
    return live_sessions(directory, pids, "architect")


@dataclass
class ArchitectCap:
    """The plan agents' cap as one gate sees it; `TaskCap` is the task agents'."""

    #: `None` when the knob is unset: the total alone binds.
    limit: int | None = None
    #: The issue numbers of the live sessions, and those admitted since.
    live: set[str] = field(default_factory=set)
    #: Why every session of the role is held instead (a malformed knob, no
    #: count).
    error: str = ""
    remedy: str = "an architect session closing"
    #: The role this cap counts, and its plural in a hold's reason.
    role = "architect"
    plural = "architects"
    #: Whether an unreadable process table holds the role (an architect is,
    #: as before) or leaves the total alone binding with the placed and
    #: reserved sessions counted (a task, whose cap is always set).
    blind_counts = False

    def mine(self, slot: Slot) -> bool:
        return slot.role == self.role or (self.role == "architect" and slot.architect)

    def count(self, admitted: list[Slot]) -> int:
        return len(self.live | {s.issue for s in admitted if self.mine(s)})

    def holds(self, slot: Slot, admitted: list[Slot]) -> bool:
        if not self.mine(slot):
            return False
        if self.error:
            return True
        if self.limit is None or slot.issue in self.live:
            return False
        return self.count(admitted) >= self.limit

    def reason(self, admitted: list[Slot]) -> str:
        return self.error or f"{self.plural} ({self.count(admitted)} of {self.limit})"


@dataclass
class TaskCap(ArchitectCap):
    """The task agents' cap: no task launches at or above `limit` live."""

    remedy: str = "a task session closing"
    role = "task"
    plural = "tasks"
    blind_counts = True


def role_cap(
    cls: type[ArchitectCap],
    knob: str,
    limit,
    directory: Path,
    placed=(),
    processes=None,
    recent=(),
) -> ArchitectCap:
    """One role's cap from the dev config, its live count from the launch
    records.

    `placed` are slots this batch already launched, and `recent` the issue
    numbers any gate reserved inside the TTL (`recent_architects`,
    `recent_tasks`), both counted though their client may not be live yet,
    deduped by issue. `processes` returns the live `claude` pids
    (`live_claude_pids` when `None`). A cap set below the live count stops
    nothing live: it holds only the launches past it."""
    raw, error = limit()
    if error:
        return cls(limit=0, error=error, remedy=KNOB_REMEDY)
    if not raw:
        return cls()
    # ASCII digits only: `isdigit` alone passes `²`, which `int` refuses.
    if not (raw.isascii() and raw.isdigit()):
        return cls(
            limit=0,
            error=f"{knob}={raw!r} is not a non-negative whole number",
            remedy=KNOB_REMEDY,
        )
    try:
        pids = (processes or live_claude_pids)()
    except machine_load.NoReading as exc:
        if cls.blind_counts:
            # Never held on a blind table, as the doc says: the batch's own
            # placements and the ledger's reservations are all it can count.
            probe_cap = cls()
            live = {s.issue for s in placed if probe_cap.mine(s) and s.issue}
            return cls(limit=int(raw), live=live | set(recent))
        return cls(
            limit=int(raw),
            error=f"the live {cls.plural} could not be counted ({exc})",
            remedy="the process table readable",
        )
    live = live_sessions(directory, pids, cls.role)
    probe_cap = cls()
    live |= {s.issue for s in placed if probe_cap.mine(s) and s.issue}
    live |= set(recent)
    return cls(limit=int(raw), live=live)


def architect_cap(
    directory: Path, placed=(), processes=None, recent=()
) -> ArchitectCap:
    """`role_cap` for the plan agents."""
    return role_cap(
        ArchitectCap,
        ARCHITECT_KNOB,
        architect_limit,
        directory,
        placed,
        processes,
        recent,
    )


def task_cap(directory: Path, placed=(), processes=None, recent=()) -> TaskCap:
    """`role_cap` for the task agents."""
    return role_cap(
        TaskCap, TASK_KNOB, task_limit, directory, placed, processes, recent
    )


def probe(slots: list[Slot], directory: Path) -> dict:
    """One machine-load reading as the probe's JSON; the probe reads the
    fleet knobs from the dev config itself.

    Anything that is not a reading — exit 3, a crash, a timeout, output that is
    not the JSON shape — comes back as the probe's own no-reading shape, so the
    caller has one test (`"verdict" in reading`) rather than three.
    """
    building = sum(slot.cls == BUILDING for slot in slots)
    try:
        proc = subprocess.run(
            [
                sys.executable,
                str(Path(__file__).with_name("machine_load.py")),
                "--json",
                "--sessions",
                str(max(1, building)),
                "--state-dir",
                str(directory),
            ],
            capture_output=True,
            text=True,
            timeout=60,
        )
        reading = json.loads(proc.stdout)
        if isinstance(reading, dict) and ("verdict" in reading or "error" in reading):
            return reading
        error = "the probe printed no reading"
    except (OSError, subprocess.SubprocessError, ValueError) as exc:
        error = f"{type(exc).__name__}: {exc}"
    return {"status": "no-reading", "exit": machine_load.NO_READING, "error": error}


def _reason(
    key: str,
    reading: dict,
    total: int,
    arch: ArchitectCap | None = None,
    admitted: list[Slot] = (),
    tasks: TaskCap | None = None,
) -> str:
    """The binding number behind one refusal key."""
    if key == "architects" and arch is not None:
        return arch.reason(list(admitted))
    if key == "tasks" and tasks is not None:
        return tasks.reason(list(admitted))
    knobs = reading.get("knobs") or {}
    sessions = reading.get("sessions") or {}
    duration = machine_load.duration
    gib = machine_load.GIB
    if key == "wait":
        return (
            f"longest build wait {duration(reading['builds']['longest_wait_s'])} "
            f"on the pool lock (limit {duration(knobs['build_wait_s'])})"
        )
    if key == "total":
        return (
            f"{sessions['live']} clients of the total {total}"
            if sessions
            else f"the total {total} (no reading counted the live sessions; "
            "the reserved launches stood in for them)"
        )
    if key == "slots":
        waiting = (reading.get("builds") or {}).get("waiting")
        return (
            f"the reading admits {reading['verdict']['building']['slots']} more "
            "building session(s)"
            + (" (builds are waiting on the pool lock)" if waiting else "")
        )
    if key == "memory":
        memory = reading["memory"]
        return (
            f"memory headroom {memory['headroom'] / gib:.1f} GiB "
            f"(reserve {memory['reserve'] / gib:.1f})"
        )
    if key == "pressure":
        return f"kernel pressure {reading['pressure']}"
    if key == "load":
        return f"load {reading['load']['load1']:.1f} (limit {knobs['cpu_load_max']:g})"
    return key


def _remedy(
    key: str,
    reading: dict,
    arch: ArchitectCap | None = None,
    tasks: TaskCap | None = None,
) -> str:
    if key == "architects" and arch is not None:
        return arch.remedy
    if key == "tasks" and tasks is not None:
        return tasks.remedy
    knobs = reading.get("knobs") or {}
    return {
        "wait": "the longest wait falling under "
        + machine_load.duration(knobs.get("build_wait_s", 0)),
        "total": "any session closing",
        "memory": "memory headroom over the reserve",
        "pressure": "kernel pressure back to normal",
        "load": f"load falling under {knobs.get('cpu_load_max', 0):g}",
    }.get(key, "")


@dataclass
class Gate:
    """What the reading admits: the slots to open, and the held with why."""

    admitted: list[Slot]
    held: list[tuple[Slot, str]]
    remedies: list[str]
    notes: list[str]
    #: Under `--over-budget`, what the reading alone would have held.
    overridden: list[tuple[Slot, str]]
    #: `clients N of T (builders B, free F)` once the admitted are counted, or
    #: empty when no reading counted the live clients; with the architects'
    #: cap set it ends `, architects A of C)`.
    clients: str = ""
    #: No machine reading: the ledger alone stood in for the live clients.
    blind: bool = False
    #: The live architects' issue numbers, which an architect hold names.
    architects: set[str] = field(default_factory=set)


#: The reservation ledger and the lock that serializes every gate that
#: reserves. Both live in the state directory, which every dispatcher and
#: fleet-resume process on this machine shares.
LEDGER = "admission.ledger"
ADMISSION_LOCK = "admission.lock"
WAIT_LOCK = "dispatch-wait.lock"
#: How long a reservation stands. A typed verb has no `claude` process for the
#: first seconds of its launch, so the probe's live count lags every launch
#: just made; the reservation covers that lag. Past it, the client is live or
#: never started, and either way the probe's own count is the truth.
RESERVATION_TTL_S = 120
#: The pause between two staggered launches, so the next reading sees the last
#: launch rather than the machine before it.
STAGGER_S = 5


@contextlib.contextmanager
def admission_lock(directory: Path):
    """Hold the machine-wide admission lock: one reserving gate at a time, so
    two processes can never both spend the same free slot."""
    directory.mkdir(parents=True, exist_ok=True)
    with open(directory / ADMISSION_LOCK, "a") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(handle, fcntl.LOCK_UN)


def _numbers(field: str) -> list[str] | None:
    """One column's issue numbers (`-` is none), or `None` when malformed."""
    numbers = [] if field == "-" else field.split(",")
    ok = all(n.isascii() and n.isdigit() for n in numbers)
    return numbers if ok else None


def _ledger(
    directory: Path, now: float
) -> list[tuple[float, int, int, frozenset[str], frozenset[str]]]:
    """The unexpired reservations, each `(at, expected live clients,
    builders admitted, architect issue numbers admitted, task issue numbers
    admitted)`. A line with no fourth field admitted no architect (the shape
    before the column) and one with no fifth no task; `-` holds an empty
    column open when a later one is set."""
    try:
        text = (directory / LEDGER).read_text()
    except OSError:
        return []
    entries = []
    for line in text.splitlines():
        fields = line.split()
        if len(fields) not in (3, 4, 5):
            continue
        try:
            at, expected, builders = float(fields[0]), int(fields[1]), int(fields[2])
        except ValueError:
            continue
        columns = [_numbers(f) for f in fields[3:]]
        columns += [[]] * (2 - len(columns))
        if any(c is None for c in columns):
            continue
        if now - at < RESERVATION_TTL_S:
            # Normalized as `issue_number` does, so a hand-edited `007` still
            # dedups against the live `7`.
            architects, tasks = (frozenset(str(int(n)) for n in c) for c in columns)
            entries.append((at, expected, builders, architects, tasks))
    return entries


def recent_builders(directory: Path, now: float) -> int:
    """Builders admitted inside the TTL, live or not: a launched builder joins
    the pool-lock queue minutes after its client is live, so while builds
    wait these spend the probe's one building slot."""
    return sum(entry[2] for entry in _ledger(directory, now))


def recent_architects(directory: Path, now: float) -> set[str]:
    """The issue numbers of the architects admitted inside the TTL, by any
    gate on this machine. A just-launched architect has no live `claude` for
    its first seconds, so `live_architects` misses it; these cover that lag
    for a second process, deduped by issue against the live set."""
    return {n for entry in _ledger(directory, now) for n in entry[3]}


def recent_tasks(directory: Path, now: float) -> set[str]:
    """`recent_architects` for the tasks admitted inside the TTL."""
    return {n for entry in _ledger(directory, now) for n in entry[4]}


def pending(directory: Path, live: int, now: float) -> int:
    """Launches reserved but not yet visible as live clients. A reservation
    records the client count its launches should reach, so once they are live
    it costs nothing; a session closing meanwhile over-counts until the TTL,
    an error toward refusing. Its mirror leans the other way: a session started
    outside the gate inside the TTL (a verb typed by hand) cancels a pending
    reservation one for one."""
    return max([0] + [entry[1] - live for entry in _ledger(directory, now)])


def _ledger_line(at: float, expected: int, builders: int, architects, tasks=()) -> str:
    # A column only when it or a later one has numbers, so a line admitting
    # no architect and no task keeps the three-field shape.
    line = f"{at:.0f} {expected} {builders}"
    if not architects and not tasks:
        return line
    line += f" {','.join(sorted(architects, key=int)) or '-'}"
    return f"{line} {','.join(sorted(tasks, key=int))}" if tasks else line


def reserve(
    directory: Path,
    expected: int,
    builders: int,
    now: float,
    architects=(),
    tasks=(),
) -> None:
    """Record that the machine should reach `expected` live clients, `builders`
    of the admitted building, `architects` (issue numbers) the admitted
    architects and `tasks` the admitted tasks, dropping expired lines. Call
    under `admission_lock`. Written to a sibling and renamed over the ledger,
    so a reader outside the lock never sees half a file."""
    lines = [_ledger_line(*entry) for entry in _ledger(directory, now)]
    lines.append(_ledger_line(now, expected, builders, set(architects), set(tasks)))
    scratch = directory / f"{LEDGER}.{os.getpid()}"
    scratch.write_text("\n".join(lines) + "\n")
    os.replace(scratch, directory / LEDGER)


def with_pending(reading: dict, count: int, builders: int = 0) -> dict:
    """The reading with `count` reserved launches spent: counted live (as
    builders, the conservative class) and taken off each class's slots, a
    class left with none held on the total. While builds wait, the
    `builders` admitted inside the TTL also spend the building slots."""
    if "verdict" not in reading:
        return reading
    waiting = bool((reading.get("builds") or {}).get("waiting"))
    if count <= 0 and not (waiting and builders):
        return reading
    sessions = dict(reading["sessions"])
    room = max(0, int(reading["knobs"]["total"]) - sessions["live"] - count)
    sessions["live"] += count
    sessions["building"] += count
    verdict = {}
    for cls, row in reading["verdict"].items():
        slots, reasons = min(row["slots"], room), list(row["reasons"])
        if cls == BUILDING and waiting:
            slots = max(0, slots - builders)
        if slots == 0 and "total" not in reasons and not room:
            reasons.append("total")
        verdict[cls] = {"slots": slots, "reasons": reasons}
    return {**reading, "sessions": sessions, "verdict": verdict}


def _admit(
    slots: list[Slot],
    reading: dict,
    total: int,
    over_budget: bool,
    limit: int | None = None,
    floor: int = 0,
    arch: ArchitectCap | None = None,
    tasks: TaskCap | None = None,
) -> tuple[list[Slot], list[tuple[Slot, list[str]]]]:
    """Admit in order, every slot spending one of the total: free verbs on the
    machine checks, building ones also up to the reading's building slots,
    architects also up to `arch`'s cap and tasks up to `tasks`', those
    admitted here counted. Under
    `over_budget` only the total binds. Past `limit` admitted, the rest
    are neither admitted nor held: they wait for the next reading. `floor` is
    the live count assumed when the reading counted none."""
    verdict = reading.get("verdict")
    if verdict is None or over_budget:
        live = (reading.get("sessions") or {}).get("live", floor)
        room = max(0, total - live)
        b_slots, b_reasons, f_slots, f_reasons = room, [], room, []
        spent = "total"
    else:
        b_slots, b_reasons = (
            verdict["building"]["slots"],
            verdict["building"]["reasons"],
        )
        # The free verdict is the total's room whenever the machine admits.
        f_slots, f_reasons = verdict["free"]["slots"], verdict["free"]["reasons"]
        spent = "slots"
    admitted, held, taken, built = [], [], 0, 0
    for slot in slots:
        if limit is not None and taken >= limit:
            break
        # The total first: a builder it holds is held on the total, not on
        # the building slots, and so is freed by any session closing. A
        # builder's own reasons are a superset of free's (they add the wait).
        if taken >= f_slots:
            why = b_reasons if slot.cls == BUILDING else f_reasons
            held.append((slot, why or ["total"]))
        elif not over_budget and arch is not None and arch.holds(slot, admitted):
            held.append((slot, ["architects"]))
        elif not over_budget and tasks is not None and tasks.holds(slot, admitted):
            held.append((slot, ["tasks"]))
        elif slot.cls == BUILDING and built >= b_slots:
            held.append((slot, b_reasons or [spent]))
        else:
            taken += 1
            built += slot.cls == BUILDING
            admitted.append(slot)
    return admitted, held


def _clients(
    reading: dict,
    total: int,
    admitted: list[Slot],
    arch: ArchitectCap | None = None,
    tasks: TaskCap | None = None,
) -> str:
    sessions = reading.get("sessions")
    if not sessions:
        return ""
    building = sessions["building"] + sum(s.cls == BUILDING for s in admitted)
    free = sessions["free"] + sum(s.cls == FREE for s in admitted)
    tail = "".join(
        f", {cap.plural} {cap.count(admitted)} of {cap.limit}"
        for cap in (arch, tasks)
        if cap is not None and cap.limit is not None and not cap.error
    )
    return (
        f"clients {building + free} of {total} (builders {building}, free {free}{tail})"
    )


def gate(
    slots: list[Slot],
    directory: Path,
    *,
    over_budget: bool = False,
    reader=None,
    reserve: bool = False,
    limit: int | None = None,
    clock=None,
    placed: list[Slot] = (),
    processes=None,
) -> Gate:
    """Read the probe once and admit what fits, at most `limit` slots.

    `placed` are the slots this batch already launched, which the architects'
    cap counts before their clients are live (`architect_cap`, whose
    `processes` this passes through).

    A hold on the pool-lock wait is re-probed once before it stands: the probe
    takes one snapshot, and a build caught between two children reads as a
    waiter. That error leans toward refusing, and a second reading heals it.

    Every reading spends the ledger's pending launches (`with_pending`). Under
    `reserve` — a caller about to launch what it admits — the reading, the
    admission and the reservation run under `admission_lock`, so concurrent
    dispatchers and fleet resumes spend each slot once.

    The fleet knobs are the dev config's, read at call time by the probe and
    the cap alike, so a value raised there reaches a long-lived tab's next
    gate with no reopen.
    """
    extra = {"placed": placed, "processes": processes}
    if reserve:
        with admission_lock(directory):
            return _gate(
                slots, directory, over_budget, reader, True, limit, clock, **extra
            )
    return _gate(slots, directory, over_budget, reader, False, limit, clock, **extra)


def _gate(
    slots,
    directory,
    over_budget,
    reader,
    reserving,
    limit,
    clock,
    placed=(),
    processes=None,
) -> Gate:
    reader = reader or probe
    clock = clock or time.time
    # Read once per gate, whatever the batch holds, so the clients line
    # counts the architects whenever the cap is set. Under `reserving` this
    # runs inside the lock, so the ledger's architects are another gate's
    # admissions, never a race with one.
    recent = recent_architects(directory, clock())
    arch = architect_cap(directory, placed, processes, recent)
    tasks_cap = task_cap(directory, placed, processes, recent_tasks(directory, clock()))

    def read() -> dict:
        got = reader(slots, directory)
        if "verdict" in got:
            now = clock()
            got = with_pending(
                got,
                pending(directory, got["sessions"]["live"], now),
                recent_builders(directory, now),
            )
        return got

    reading = read()
    has_reading = "verdict" in reading
    if has_reading:
        total = int(reading["knobs"]["total"])
        notes = []
    else:
        # The probe's own knob parse, so the total means the same number in
        # both places; `physical` feeds only the memory reserve, unused here.
        try:
            knobs = machine_load.read_knobs(0)
        except machine_load.NoReading as exc:
            # No total to admit under: hold the batch, naming the key.
            return Gate(
                admitted=[],
                held=[(slot, str(exc)) for slot in slots],
                remedies=[KNOB_REMEDY],
                notes=[f"no machine reading ({reading.get('error', 'unknown')})"],
                overridden=[],
            )
        total = knobs.total
        notes = list(knobs.notes)
        notes.append(
            f"no machine reading ({reading.get('error', 'unknown')}); "
            f"admitting under the total {total} alone"
        )
    # With no reading nothing counted the live clients: the ledger's reserved
    # count stands in for them, so a staggered batch still stops at the total.
    floor = 0 if has_reading else pending(directory, 0, clock())
    admitted, held = _admit(
        slots, reading, total, over_budget, limit, floor, arch, tasks_cap
    )
    if has_reading and not over_budget and any("wait" in why for _, why in held):
        # The first reading stands unless the second is one: its holds are
        # rendered from whichever reading produced them.
        second = read()
        if "verdict" in second:
            reading = second
            admitted, held = _admit(
                slots, reading, total, over_budget, limit, arch=arch, tasks=tasks_cap
            )
    if reserving and admitted:
        # The live count this reading saw, its pending included, plus what it
        # admits: the count the machine should reach once they launch.
        seen = reading["sessions"]["live"] if has_reading else floor
        builders = sum(slot.cls == BUILDING for slot in admitted)
        architects = {s.issue for s in admitted if s.architect and s.issue}
        tasks = {s.issue for s in admitted if tasks_cap.mine(s) and s.issue}
        reserve(directory, seen + len(admitted), builders, clock(), architects, tasks)
    overridden: list[tuple[Slot, str]] = []
    if over_budget:
        # Only what this reading admitted was overridden: a slot past `limit`
        # was never weighed, and one the total holds never launched. With no
        # reading only the architects' cap was there to lift.
        would_take, would = _admit(
            slots, reading, total, False, None, floor, arch, tasks_cap
        )
        took = {id(slot) for slot in admitted}
        overridden = [
            (
                slot,
                "; ".join(
                    _reason(k, reading, total, arch, would_take, tasks_cap) for k in why
                ),
            )
            for slot, why in would
            if id(slot) in took
        ]
    remedies: list[str] = []
    for _, why in held:
        for key in why:
            text = _remedy(key, reading, arch, tasks_cap)
            if text and text not in remedies:
                remedies.append(text)
    held_building = any(slot.cls == BUILDING for slot, _ in held)
    if held_building and "any session closing" not in remedies:
        remedies.append("any builder closing")
    return Gate(
        admitted=admitted,
        held=[
            (
                slot,
                "; ".join(
                    _reason(k, reading, total, arch, admitted, tasks_cap) for k in why
                ),
            )
            for slot, why in held
        ],
        remedies=remedies,
        notes=notes,
        overridden=overridden,
        clients=_clients(reading, total, admitted, arch, tasks_cap),
        blind=not has_reading,
        architects=set(arch.live),
    )


def held_lines(result: Gate) -> list[str]:
    """The `held` lines, a repeated reason shortened to `same`, then what would
    free a slot."""
    lines, previous = [], None
    for slot, why in result.held:
        lines.append(f"held  {slot.shown}: {'same' if why == previous else why}")
        previous = why
    if result.held and result.remedies:
        lines.append(f"would free a slot: {'; '.join(result.remedies)}")
    lines += [
        f"over budget, admitted anyway: {slot.shown}: {why}"
        for slot, why in result.overridden
    ]
    return lines


#: An issue-keyed session name — the bare tag after an optional status glyph,
#: as `fleet_resume._TAG_RE` reads it (that module imports this one, so the
#: pattern is restated rather than imported).
_SESSION_TAG = re.compile(
    r"\A(\W*?)\s*(?:(?:eng|ceo|exp)-)?(\d+)\s*\Z", re.I | re.ASCII
)

#: A client mid-turn spins its title glyph (the quarter circles, or a braille
#: spinner); an idle one shows a static mark, or none once its client exits.
_BUSY_GLYPH = re.compile(r"[◐-◓⠀-⣿]")

#: The states in which a session's work is handed off: its tab can close.
HANDED_OFF_STATES = ("In Review", "Done")

#: How often `--wait` re-reads the gate.
WAIT_POLL_S = 30


def idle_tags(names: list[str]) -> list[str]:
    """The tags of issue-keyed sessions whose name shows no busy glyph."""
    tags = []
    for name in names:
        match = _SESSION_TAG.match(str(name).strip())
        if match and not _BUSY_GLYPH.search(match.group(1)):
            tags.append(str(int(match.group(2))))
    return tags


def finished_sessions(
    names=None, api_key: str | None = None, post=None, only: set[str] | None = None
) -> list[str]:
    """``<tag> (<state>)`` for each idle tab whose issue is In Review or Done:
    a finished session holding a slot of the total until its tab closes.
    ``only`` narrows the tabs to those issue numbers (the live architects).

    Best effort, and empty on any failure: it only names what closing would
    free, and never changes what the gate admits."""
    try:
        names = iterm_api.session_names() if names is None else names
        tags = idle_tags(names)
        if only is not None:
            tags = [tag for tag in tags if tag in only]
        if api_key is None:
            api_key = os.environ.get("DROPSET_LINEAR_API_KEY", "")
        if not tags or not api_key:
            return []
        post = post or linear_issue._post
        variables = {f"i{n}": f"ENG-{tag}" for n, tag in enumerate(tags)}
        data = post(api_key, linear_issue._state_query(len(tags)), variables)
        states = [
            ((data.get(f"i{n}") or {}).get("state") or {}).get("name")
            for n in range(len(tags))
        ]
    except (
        AttributeError,
        iterm_api.ItermUnavailable,
        linear_issue.LinearIssueError,
        OSError,
        ValueError,
    ):
        return []
    return [
        f"{tag} ({state})"
        for tag, state in zip(tags, states)
        if state in HANDED_OFF_STATES
    ]


#: Both edge directions, each blocker with its state type, bounded and paged
#: as the board listing selects them, so `board_batch.blockers_of` reads the
#: reply. Unbounded, a many-edged issue took Linear's default page silently and
#: a blocker on the unread page let it dispatch; `id` is what the completion
#: read pages the rest by.
_BLOCKER_FIELDS = "id " + " ".join(
    f"{key}(first: {board_batch.NESTED_RELATIONS_FIRST}) "
    f"{{ pageInfo {{ hasNextPage }} nodes {{ {nodes} }} }}"
    for key, nodes in board_batch._EDGE_NODES.items()
)


def _blocker_query(count: int) -> str:
    """One aliased ``issue(id:)`` edge read per issue, in one round trip."""
    params = ", ".join(f"$i{n}: String!" for n in range(count))
    body = "\n".join(
        f"  i{n}: issue(id: $i{n}) {{ {_BLOCKER_FIELDS} }}" for n in range(count)
    )
    return f"query IssueBlockers({params}) {{\n{body}\n}}"


def _blocker_alias(data: dict, n: int, number: str) -> dict:
    """The ``i{n}`` alias of a blocker read, refusing a null one.

    The alias twin of `board_batch`'s ``_edge_connection``: a null alias (the
    issue unread, or its visibility lost) read as ``{}`` would take the
    absent-key branch, count zero blockers and admit the task as unblocked. It
    is refused as unread, so the caller's catch reports a skipped check.
    """
    node = data.get(f"i{n}")
    if not isinstance(node, dict):
        raise board_batch.BoardBatchError(
            f"ENG-{number} returned no issue on its blocker read — unread, "
            "never reported as unblocked"
        )
    return node


def open_blockers(
    numbers: list[str], api_key: str | None = None, post=None
) -> tuple[dict[str, list[str]], str | None]:
    """``{number: [open blocker ids]}`` read live, plus a note when unread.

    Read just before the tabs open, never from a listing: a blocking edge placed
    seconds earlier (its message to the dispatcher still in flight) once let a
    blocked issue launch, costing a park, an ask and three messages. An
    unreadable read admits the batch with a note — a Linear outage must not
    halt the fleet — so the hold is best effort, like the roll-call.

    An overflowing edge page is read to the end (`board_batch`'s completion),
    not admitted: the many-edged rows are the likeliest to overflow, so a note
    there would skip the hold exactly where it matters. A completion that
    fails, and `blockers_of`'s refusal of a partial read, admit with the note.
    """
    numbers = [n for n in dict.fromkeys(numbers) if n]
    if not numbers:
        return {}, None
    if api_key is None:
        api_key = os.environ.get("DROPSET_LINEAR_API_KEY", "").strip()
    if not api_key:
        return {}, "blocker check skipped: no DROPSET_LINEAR_API_KEY in this shell"
    try:
        post = post or linear_issue._post
        variables = {f"i{n}": f"ENG-{number}" for n, number in enumerate(numbers)}
        data = post(api_key, _blocker_query(len(numbers)), variables)
        issues = board_batch._complete_relations(
            api_key, [_blocker_alias(data, n, numbers[n]) for n in range(len(numbers))]
        )
        found = {
            number: board_batch.blockers_of(issue)
            for number, issue in zip(numbers, issues)
        }
    except (
        AttributeError,
        board_batch.BoardBatchError,
        linear_issue.LinearIssueError,
        OSError,
        ValueError,
    ) as e:
        return {}, f"blocker check skipped, Linear unread: {e}"
    return {number: ids for number, ids in found.items() if ids}, None


def hold_blocked(
    groups: list[list[str]], reader=None
) -> tuple[list[list[str]], list[str]]:
    """``groups`` less every verb whose issue has an open blocker, and the
    ``held`` line for each. ``--over-budget`` never reaches here: it lifts the
    machine gate, not a blocking edge, which is the board's word."""
    reader = reader or open_blockers
    blocked, note = reader([kickoff_number(words) for words in groups])
    if note:
        print(f"session-dispatch: {note}", file=sys.stderr)
    kept, held = [], []
    for words in groups:
        ids = blocked.get(kickoff_number(words) or "")
        if ids:
            held.append(f"held  {command_line(words)}: blocked by {', '.join(ids)}")
        else:
            kept.append(words)
    return kept, held


def _total_binds(result: Gate) -> bool:
    return "any session closing" in result.remedies


def _architects_bind(result: Gate) -> bool:
    return ArchitectCap.remedy in result.remedies


def place(
    slots: list[Slot],
    directory: Path,
    launch,
    *,
    minutes: float = 0,
    over_budget: bool = False,
    gater=None,
    clock=None,
    sleep=None,
) -> tuple[list[Slot], Gate | None, list[tuple[Slot, str]]]:
    """Admit and `launch` one slot per fresh, reserving reading — one launch,
    a fresh reading, then the next — never a whole batch on one reading.

    With `minutes`, a reading that admits nothing is re-read every
    `WAIT_POLL_S` until the batch is placed or the time runs out; the tool
    blocks here, so a full fleet costs one call rather than a turn per retry.
    A hold no session closing can heal (the total unset) returns at once.
    Returns the placed slots, the last gate (its `held` what never fit) and
    what `--over-budget` overrode across every reading."""
    gater = gater or gate
    clock = clock or time.monotonic
    sleep = sleep or time.sleep
    deadline = clock() + minutes * 60
    remaining, placed, overridden = list(slots), [], []
    last, announced = None, False
    while remaining:
        # The slots already placed go with each reading: an architect launched
        # a moment ago spends the architects' cap before its client is live.
        last = gater(
            remaining,
            directory,
            over_budget=over_budget,
            reserve=True,
            limit=1,
            placed=list(placed),
        )
        overridden += last.overridden
        if last.admitted:
            slot = last.admitted[0]
            launch(slot)
            placed.append(slot)
            remaining = [s for s in remaining if s is not slot]
            if remaining:
                sleep(STAGGER_S)
            continue
        knob_only = last.remedies == [KNOB_REMEDY]
        # A blind hold is never waited out: its only count is the ledger,
        # which expires, and a poll past the TTL would admit to the total
        # again over clients nothing counted.
        if not last.remedies or knob_only or last.blind or clock() >= deadline:
            break
        if not announced:
            print(
                f"session-dispatch: waiting up to {minutes:g} min for a slot "
                f"({len(last.held)} held)",
                file=sys.stderr,
                flush=True,
            )
            announced = True
        sleep(max(0.0, min(WAIT_POLL_S, deadline - clock())))
    return placed, last, overridden


@contextlib.contextmanager
def wait_form(directory: Path, verbs: list[str]):
    """Hold the one-wait-form lock for this run, yielding `None`, or yield the
    open form's `pid verbs` line when another wait form holds it — the
    caller refuses rather than stacking a second form on the same slots."""
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / WAIT_LOCK
    with open(path, "a+") as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            handle.seek(0)
            yield handle.read().strip() or "pid unknown"
            return
        try:
            handle.truncate(0)
            handle.write(f"pid {os.getpid()}: {' + '.join(verbs)}\n")
            handle.flush()
            yield None
        finally:
            handle.truncate(0)
            fcntl.flock(handle, fcntl.LOCK_UN)


def run(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(
        prog="session_dispatch.py",
        description=(
            "Open an iTerm2 tab per session verb, in this window, and type each. "
            f"Separate several verbs with a bare `{VERB_SEPARATOR}`."
        ),
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="print the lines that would be typed, and do nothing else",
    )
    parser.add_argument(
        "--class",
        dest="cls",
        choices=(BUILDING, FREE),
        default=None,
        help="class every chore in the batch, instead of inspecting its body",
    )
    parser.add_argument(
        "--over-budget",
        action="store_true",
        help="admit the whole batch past the machine checks (the total still binds)",
    )
    parser.add_argument(
        "--wait",
        type=float,
        default=0,
        metavar="MINUTES",
        help="block up to MINUTES placing the batch one verb per reading, "
        f"re-reading the gate every {WAIT_POLL_S}s while none fits; each "
        "placement prints as it opens, and a second --wait form is refused",
    )
    parser.add_argument(
        "--kickoff",
        action="append",
        default=[],
        metavar="N=FILE",
        help="boot issue N's launch (`issue N`) with FILE's text "
        "as its boot skill's arguments, instead of messaging it after launch; "
        "repeat per verb",
    )
    parser.add_argument(
        "--notes",
        metavar="FILE",
        default=None,
        help="the day's notices (a sibling merged), added after the committed "
        "standing lines to every task launch's kick-off in the batch",
    )
    parser.add_argument("--state-dir", type=Path, default=None, help=argparse.SUPPRESS)
    parser.add_argument(
        "verb",
        nargs=argparse.REMAINDER,
        help=f"the session verb(s), separated by `{VERB_SEPARATOR}`",
    )
    args = parser.parse_args(argv)

    # REMAINDER swallows everything after the first positional, so a trailing
    # `--dry-run` never registers as the flag — `session_dispatch.py schedule
    # --dry-run` would not dry-run. Today `validate` happens to reject the
    # stray word so nothing is typed, but that is luck rather than design, and
    # dry-run is the look-before-you-type affordance on a boundary that types
    # into a live shell. Catch it explicitly and say where the flag goes.
    flags = (
        "--dry-run",
        "-n",
        "--class",
        "--over-budget",
        "--wait",
        "--kickoff",
        "--notes",
        "--state-dir",
    )
    if stray := [word for word in args.verb if word.split("=")[0] in flags]:
        print(
            f"session-dispatch: {stray[0]} must come BEFORE the verb "
            "(argparse REMAINDER swallows anything after it)"
            + (
                "; `fleet go --over-budget` is the operator's to type in their "
                "own tab, and is not dispatched"
                if args.verb[:2] == ["fleet", "go"]
                else ""
            ),
            file=sys.stderr,
        )
        return 2
    if args.wait < 0:
        print(
            "session-dispatch: --wait takes a non-negative number of minutes",
            file=sys.stderr,
        )
        return 2

    # Every verb is validated BEFORE any tab is opened, so a batch with one bad
    # verb dispatches nothing rather than half of itself. A partial batch is the
    # bad outcome here: the caller cannot tell which tabs it got without reading
    # them, and re-running to fix the typo would double the ones that worked.
    try:
        groups = [validate(group) for group in split_verbs(args.verb)]
        kickoffs = parse_kickoffs(args.kickoff, groups)
        notes = read_notes(args.notes)
    except ValueError as exc:
        print(f"session-dispatch: {exc}", file=sys.stderr)
        return 2

    if args.dry_run:
        for words in groups:
            print(command_line(words))
            if (number := kickoff_number(words)) in kickoffs:
                print(
                    f"session-dispatch: {number} would boot with its kick-off "
                    f"({len(kickoffs[number])} bytes)",
                    file=sys.stderr,
                )
        # The role is read live only at dispatch, so the dry run names the
        # rule rather than which verbs are tasks.
        print(
            "session-dispatch: a fresh task launch also boots with the standing "
            f"lines ({STANDING.name})"
            + (f" and --notes ({len(notes)} bytes)" if notes else ""),
            file=sys.stderr,
        )
        # Names only: no mode prints a value.
        _, names = secrets_handoff.payload()
        print(
            "session-dispatch: each tab would be handed "
            + (", ".join(names) if names else "no secret (it reads 1Password)"),
            file=sys.stderr,
        )
        return 0

    # A `fleet` verb runs here, in process, never in a tab: the roll-call
    # belongs in the dispatching session, and the tab driver's window-create
    # fallback is what once opened it in a window of its own. It opens no
    # client, so it spends no slot of the gate below; each session it resumes
    # meets that gate inside `fleet_resume.py`. It runs after the tabs, so its
    # gate sees them.
    fleet = [words for words in groups if words[0] == "fleet"]
    groups = [words for words in groups if words[0] != "fleet"]
    if groups:
        # One `--wait` form at a time: a second is refused, not merged, so
        # two forms can never hold the same free slots in their queues.
        form = (
            wait_form(args.state_dir or state_dir(), [command_line(w) for w in groups])
            if args.wait
            else contextlib.nullcontext()
        )
        with form as open_form:
            if open_form:
                print(
                    "session-dispatch: refusing a second --wait form; one is "
                    f"already open ({open_form}). Let it finish or stop it, "
                    "then dispatch again",
                    file=sys.stderr,
                )
                return 2
            rc = _dispatch_tabs(
                groups,
                args,
                by_hand=[command_line(w) for w in fleet],
                kickoffs=kickoffs,
                notes=notes,
            )
        if rc:
            return rc
    for words in fleet:
        rc = run_fleet(words)
        if rc:
            return rc
    return 0


#: The resume tool the `fleet` shell verb runs; a dispatched `fleet` runs it
#: directly, with the same flags.
FLEET_RESUME = Path(__file__).resolve().parent / "fleet_resume.py"


def run_fleet(words: list[str]) -> int:
    """Run ``fleet_resume.py`` as a subprocess, its output streaming into the
    dispatching session — ``fleet go`` applies, a bare ``fleet`` shows the
    plan. The operator's own typed ``fleet go`` is the shell verb, unchanged."""
    cmd = [sys.executable, str(FLEET_RESUME)]
    if words[1:] == ["go"]:
        cmd.append("--apply")
    sys.stdout.flush()
    try:
        return subprocess.run(cmd, check=False).returncode
    except OSError as exc:
        print(
            f"session-dispatch: fleet resume did not start ({exc}); "
            f"run `{command_line(words)}` by hand",
            file=sys.stderr,
        )
        return 1


def live_curator_name(names: list[str], day: str) -> str | None:
    """The open session named for the day's curator (`curate-<day>`, the day of
    the month without a leading zero), else ``None``. The name is an iTerm
    title, so a leading status glyph (`✳`, a busy spinner) and a trailing suffix
    still count, but `curate-2` never matches `curate-23`."""
    pattern = re.compile(rf"\W*{re.escape(f'curate-{day}')}(?!\d)")
    for name in names:
        if pattern.match(str(name).strip()):
            return name
    return None


def skip_live_curator(
    groups: list[list[str]], day: str | None = None, names=None
) -> tuple[list[list[str]], list[str]]:
    """``groups`` without a `curate` verb whose day's curator is already open,
    and one line per verb dropped. Two paths open the curator (the pre-launch
    and the auditor's fallback dispatch), so the later one must find the
    earlier one by name. Best effort: when the open sessions cannot be listed,
    nothing is dropped."""
    if not any(words[0] == "curate" for words in groups):
        return groups, []
    try:
        open_names = list(names() if names else iterm_api.session_names())
    except iterm_api.ItermUnavailable:
        return groups, []
    live = live_curator_name(open_names, day or time.strftime("%-d"))
    if live is None:
        return groups, []
    kept = [words for words in groups if words[0] != "curate"]
    note = f"present curate: {live} is already open; no second curator tab"
    return kept, [note] * (len(groups) - len(kept))


def _dispatch_tabs(
    groups: list[list[str]],
    args: argparse.Namespace,
    by_hand: list[str],
    kickoffs: dict[str, str] | None = None,
    notes: str = "",
) -> int:
    """Gate, open and confirm the tabs. ``by_hand`` names the in-process verbs
    a driver failure leaves never run, so they join its hand-run list.
    ``kickoffs`` is `parse_kickoffs`' result, composed with the standing lines
    and ``notes`` (`compose_kickoffs`) and written for the admitted verbs."""
    # The machine gate, still before any tab. Unlike a malformed verb, a held
    # one is valid, so a partial batch is correct HERE: the held lines say
    # which, and re-dispatching them later cannot double an admitted one.
    directory = args.state_dir or state_dir()
    # The board's gate first, read live: a verb whose issue gained a blocking
    # edge since the dispatch was decided is held, whatever `--over-budget`.
    groups, blocked = hold_blocked(groups)
    groups, present = skip_live_curator(groups)
    blocked = blocked + present
    if not groups:
        print("\n".join(blocked))
        return 0
    # Each `issue <n>` is classed by its role, read from the title token for a
    # new launch. A title the launcher would refuse — unreadable, or with no
    # launch token — refuses the whole batch, still before any tab opens:
    # all or nothing, like a malformed verb.
    try:
        slots = [classify(words, args.cls, directory=directory) for words in groups]
    except verb_check.VerbCheckError as exc:
        print(f"session-dispatch: refusing the batch — {exc}", file=sys.stderr)
        return 2
    own_kickoffs = kickoffs or {}
    kickoffs, warnings = compose_kickoffs(
        slots, own_kickoffs, notes, directory=directory
    )
    for line in warnings:
        print(f"session-dispatch: {line}", file=sys.stderr)
    sent: list[str] = []
    current: list[Slot] = []
    unmarked: list[str] = []

    def launch(slot: Slot) -> None:
        """Open one admitted slot's tab and print it at once, so a running
        `--wait` form shows each placement as it happens."""
        write_records([slot], directory)
        for line in record_kickoffs([slot], own_kickoffs, time.strftime("%Y-%m-%d")):
            print(f"session-dispatch: {line}", file=sys.stderr)
        written, failed = write_kickoffs([slot], kickoffs or {}, directory)
        for line in failed:
            print(f"session-dispatch: {line}", file=sys.stderr)
        current[:] = [slot]
        role = DAILY_VERBS.get(slot.command.split()[0])
        # The secrets hand-off: the slot's pipe, made before its verb is typed
        # and removed once read or timed out (`secrets_handoff`), so the tab
        # need not raise its own 1Password prompt. `finish` returns as soon as
        # the launcher has read it. Its notes name keys and secrets, never a
        # value.
        key = handoff_key(slot.command.split())
        handoff = secrets_handoff.Handoff(directory, [key] if key else [])
        for line in handoff.open():
            print(f"session-dispatch: {line}", file=sys.stderr)
        try:
            ttys = iterm_api.open_tabs([slot.command], roles=[role])
        except BaseException as exc:
            # The wait stops at once only when the driver says the verb was
            # never typed; a tab typed before the failure may still read its
            # pipe, so it keeps the usual bound.
            typed = isinstance(exc, iterm_api.ItermUnavailable) and not exc.unfinished(
                1
            )
            for line in handoff.finish(abort=not typed):
                print(f"session-dispatch: {line}", file=sys.stderr)
            raise
        for line in handoff.finish():
            print(f"session-dispatch: {line}", file=sys.stderr)
        current.clear()
        sent.append(slot.command)
        tty = ttys[0] if ttys else None
        # `+kick-off` only on a file actually written, so a failed write never
        # reads as delivered; the tty pairs the verb with where it landed.
        shown = slot.shown + (" +kick-off" if slot.issue in written else "")
        print(f"{shown} -> {tty or 'tty unknown'}", flush=True)
        # Every new tab gets the operator's own Attend mark, green until
        # visited (operator, 2026-10-19). Best effort, like the roll-call.
        if not (tty and iterm_api.mark_attention(tty)):
            unmarked.append(slot.command)

    try:
        placed, gated, overridden = place(
            slots,
            directory,
            launch,
            minutes=args.wait,
            over_budget=args.over_budget,
        )
    except iterm_api.ItermUnavailable as exc:
        # Loud, and useful. This is what makes "best effort" an acceptable bar:
        # the operator loses the convenience, never the launch.
        print(f"session-dispatch: {exc}", file=sys.stderr)
        # Only the verbs NOT YET SENT go in the hand-run list: a second copy
        # of a tab already typed into is two agents on one issue. A tab the
        # driver reached but could not type into (`unfinished`) is not sent.
        failing = current[0]
        if not exc.unfinished(1):
            sent.append(failing.command)
        remaining = [failing.command] if failing.command not in sent else []
        remaining += by_hand
        unplaced = [
            s.command for s in slots if s.command not in sent and s is not failing
        ]
        if sent:
            print(
                f"session-dispatch: {len(sent)} tab(s) were already opened and "
                "typed into — do NOT re-run these:",
                file=sys.stderr,
            )
            for command in sent:
                print(f"  {command}", file=sys.stderr)
        if remaining:
            listing = "\n".join(f"  {command}" for command in remaining)
            print(
                f"session-dispatch: run {'these' if len(remaining) > 1 else 'this'} "
                f"by hand instead:\n\n{listing}\n",
                file=sys.stderr,
            )
        if unplaced:
            # Never gated: running them by hand would skip the machine gate.
            print(
                "session-dispatch: not yet admitted, dispatch again once the "
                "driver is back: " + ", ".join(unplaced),
                file=sys.stderr,
            )
        for line in blocked:
            print(line, file=sys.stderr)
        return 1

    gated.overridden = overridden
    for note in gated.notes:
        print(f"session-dispatch: {note}", file=sys.stderr)
    held = blocked + held_lines(gated)
    if gated.held and _total_binds(gated):
        # The total is held by tabs, not clients' work: name the finished
        # sessions whose tabs closing would free a slot.
        finished = finished_sessions()
        held.append(
            "finished (idle tab, issue handed off): "
            + (", ".join(finished) if finished else "none found")
        )
    if gated.held and _architects_bind(gated):
        # The same for the architects' cap, narrowed to the live architects.
        finished = finished_sessions(only=gated.architects)
        held.append(
            "finished architects (idle tab, issue handed off): "
            + (", ".join(finished) if finished else "none found")
        )
    if not placed:
        print("\n".join(held))
        return 0
    for line in held:
        print(line)
    if unmarked:
        print(
            f"session-dispatch: could not mark green: {', '.join(unmarked)}",
            file=sys.stderr,
        )

    # The roll-call, best-effort and deliberately AFTER the per-verb lines. It is
    # the independent check that the tabs really exist — the ttys above come from
    # the call that made them, so they cannot disprove their own success, whereas
    # a fresh listing can. Losing the roll-call must never turn a dispatch that
    # worked into a non-zero exit, so its failure only annotates.
    try:
        print(f"sessions now open: {', '.join(iterm_api.session_names())}")
    except iterm_api.ItermUnavailable as exc:
        print(f"session-dispatch: tabs opened; roll-call unavailable ({exc})")
    if gated.clients:
        print(gated.clients)
    return 0


def main() -> int:
    return run(sys.argv[1:])


if __name__ == "__main__":
    sys.exit(main())
