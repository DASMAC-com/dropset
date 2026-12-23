#!/usr/bin/env python3
"""Keep the CI-mirror manifest honest against the workflows and the Makefile.

``cfg/ci-mirror.json`` (read by ``ci_mirror.py``) is the record of what the
local full suite runs for each required status context, so adding a CI job
never needs a doc edit to say what to run locally. This check keeps it from
drifting. It fails, one line per finding, when:

- a workflow that gates the merge queue (a ``merge_group`` trigger, the only
  workflows a required check can live in) runs a ``make`` target no
  manifest row for that workflow lists in ``ci``, or runs ``make`` with an
  argument the walk cannot read as a target (an expansion, a quoted word);
- a row's ``ci`` target is one its workflow no longer runs;
- a required context in the ruleset mirror (``docs/conventions/github-actions.md``
  → "Required status checks") has no row, or a row names a context the mirror
  does not list;
- a row names a workflow that does not gate the queue;
- a row names a ``ci`` or ``local`` target the Makefile does not define;
- a row carries no reach class for a ``local`` target, or an unknown one,
  or the top-level ``hooks`` object names a class that is unknown or
  ``always`` (``ci_mirror.parse`` refuses both; the finding names why);
- the step-level change gate drifts (:func:`check_reach`): the reach
  action's filters differ from :data:`REMOTE_CLASSES` or
  :data:`QUEUE_CLASSES`, a queue class's step stops gating the queue on
  the entry's head against main, its ``hit`` output
  or filter steps would stop reading an empty output as a hit (the queue
  backstop), the ``every`` class is not the clippy hook entry's import
  closure, or a table job's reach step is missing, repeated, misnamed or
  names other classes than :data:`REMOTE_REACH`, a later step is ungated
  or gated any other way, or a job the table does not list runs it.

Otherwise it exits 0 with one summary line. The YAML walk is line-based and
deliberately minimal: top-level ``on`` / ``jobs`` keys, job ids at indent 2,
and each ``run:`` value (inline, quoted across lines, or a block scalar).

Wired as the ``ci-mirror-check`` hook in ``cfg/pre-commit-lint.yml``, so
``make lint`` and the Lint workflow both run it. Standard library only; not a
Cargo workspace member (``CLAUDE.md`` → "Skill tooling"). Tests:
``tests/test_ci_mirror_check.py``, via ``make tools-tests``.
"""

from __future__ import annotations

import argparse
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path

import ci_mirror
import ci_reach
import review_diff

ROOT = Path(__file__).resolve().parents[2]
WORKFLOWS = Path(".github") / "workflows"
REACH_ACTION = Path(".github") / "actions" / "reach" / "action.yml"
REACH_USES = "./.github/actions/reach"
REACH_GATE = "steps.reach.outputs.hit"
#: The one condition a gated step may use: the output is the string 'true',
#: and a bare `true` compares a string with a boolean and is always false.
REACH_CONDITION = "steps.reach.outputs.hit == 'true'"
#: The tool the clippy and rustdoc hooks run (cfg/pre-commit-lint.yml): the
#: `every` class must be exactly its import closure.
HOOK_ENTRY = "cargo_scope"

#: The remote reach classes: the globs each class claims in the reach
#: action's ``claimed`` filter. ``every`` is the tool sources the clippy and
#: rustdoc hooks run through, which reach every class. A path none of them
#: claims reaches every class, the action's ``unclaimed`` filter. ``frontend``
#: is the local gate's own class (``ci_reach.FRONTEND_PATHS``); ``tools`` is a
#: subset of the local ``review_diff.TOOLS_TESTS_REACH`` (:func:`check_reach`),
#: and ``every`` stays remote-only (docs/ci/remote-runs-and-gates.md, "9. Step-level change gates").
REMOTE_CLASSES: dict[str, tuple[str, ...]] = {
    "every": (
        ".claude/tools/cargo_scope.py",
        ".claude/tools/lint_paths.py",
        ".claude/tools/render_skills.py",
        ".claude/tools/review_diff.py",
        ".claude/tools/review_tier.py",
        ".claude/tools/scratch_path.py",
    ),
    "frontend": tuple(sorted(ci_reach.FRONTEND_PATHS)),
    # A non-Rust file under programs/ or sdk/ stays unclaimed, so it reaches
    # every class: the release tree under programs/ is a tools-test input.
    "rust": review_diff.RUST_REACHABLE,
    "tools": (
        ".claude/**",
        ".github/scripts/**",
        "docs/**",
        "**/*.md",
        "cfg/dictionary.txt",
        *ci_reach.FRONTEND_PIN_FILES,
        *review_diff.TOOL_CFG_FILES,
        # The database render script and the Grafana tree (its check, the
        # dashboards and their SQL mirror): no Rust or frontend job reads them.
        "infra/aws/sql/**",
        "market-data/grafana/**",
    ),
}

#: The queue classes, the decided exceptions to the queue running everything
#: (docs/ci/remote-runs-and-gates.md, "The decks build is gated in the queue too" and "The Postgres
#: tests are gated in the queue too"): each has its own filter step, of its
#: own name, that also runs on ``merge_group``, and neither ``every`` nor
#: ``unclaimed`` widens it. A job names one alone.
QUEUE_CLASSES: dict[str, tuple[str, ...]] = {
    "decks": (
        ".github/actions/reach/action.yml",
        ".github/workflows/lint.yml",
        "brand-assets/**",
        "decks/**",
        # The Node the Lint job sets up, which the build runs on.
        "frontend/.node-version",
        "pnpm-lock.yaml",
        "pnpm-workspace.yaml",
    ),
    # The node's migrations, the database code its container tests run and
    # the process tests on the shared Postgres; a compile break elsewhere
    # already fails `Tests`, which builds them.
    "postgres": (
        ".config/nextest.toml",
        ".github/actions/reach/action.yml",
        ".github/workflows/test.yml",
        "node/Cargo.toml",
        "node/build.rs",
        "node/migrations/**",
        "node/src/db/**",
        "node/tests/**",
        "rust-toolchain.toml",
    ),
}

#: ``<workflow>:<job id>`` to the classes its reach step names: the job's
#: heavy steps run when the diff reaches any of them.
REMOTE_REACH: dict[str, tuple[str, ...]] = {
    # `Frontend`.
    "frontend.yml:frontend": ("frontend",),
    # `Lint`: only its decks build is gated; the hooks always run.
    "lint.yml:lint": ("decks",),
    # `Lint (clippy)` and `Lint (rustdoc)`.
    "lint.yml:lint-rust": ("rust",),
    # `Lint (tools-tests)`.
    "lint.yml:lint-tools": ("tools",),
    # `SDK`: the Rust crates and the TS client both.
    "sdk.yml:sdk": ("frontend", "rust"),
    # `Tests (Postgres)`.
    "test.yml:test-postgres": ("postgres",),
}

#: Table jobs that gate only some later steps; every other table job gates
#: each step after its reach step.
REMOTE_PARTIAL = frozenset({"lint.yml:lint"})
MANIFEST = Path("cfg") / "ci-mirror.json"
MAKEFILE = Path("Makefile")
RULESET_DOC = Path("docs") / "conventions" / "github-actions.md"
RULESET_HEADING = "## Required status checks"

_TOP_KEY_RE = re.compile(r"""^(['"]?)([A-Za-z_][\w-]*)\1:\s*(.*)$""")
_JOB_RE = re.compile(r"^  ([A-Za-z_][\w-]*):\s*(?:#.*)?$")
#: A YAML quoted scalar at the start of a value: ``''`` escapes a single
#: quote, a backslash escapes in a double-quoted one.
_SINGLE_QUOTED_RE = re.compile(r"'((?:[^']|'')*)'")
_DOUBLE_QUOTED_RE = re.compile(r'"((?:[^"\\]|\\.)*)"')
#: ``make`` flags whose value is the next word (``make -C dir x``).
#: ``-j`` / ``-l`` take one only when it is a number, handled inline.
_ARG_FLAGS = frozenset({"-C", "-f", "-I", "-o", "-W", "--directory", "--file"})
_JOB_NAME_RE = re.compile(r"^    name:\s*(.+?)\s*$")
_RUN_RE = re.compile(r"^(\s*(?:-\s+)?)run:\s*(.*)$")
_SHELL_SPLIT_RE = re.compile(r"[;&|()]+")
_TARGET_RE = re.compile(r"^[A-Za-z0-9][\w.-]*$")
_RULE_RE = re.compile(r"^([^\s#:=.][^:=]*?|\.[^\s:=]+)\s*::?(?!=)")
_CONTEXT_LIST_RE = re.compile(r"(?:`[^`]+`[,.]?\s*)+")
_IMPORT_RE = re.compile(r"^\s*(?:import (\w+)|from (\w+) import)", re.MULTILINE)


@dataclass
class Job:
    name: str
    targets: list[str] = field(default_factory=list)
    unreadable: list[str] = field(default_factory=list)


@dataclass
class Workflow:
    gates_queue: bool
    jobs: dict[str, Job]


def _indent(line: str) -> int:
    return len(line) - len(line.lstrip(" "))


def _unquote(value: str) -> str:
    """A YAML scalar's text: the inside of a leading quoted span (any trailing
    `` # comment`` dropped), else the plain value up to a `` #`` comment."""
    value = value.strip()
    single = _SINGLE_QUOTED_RE.match(value)
    if single:
        return single.group(1).replace("''", "'")
    double = _DOUBLE_QUOTED_RE.match(value)
    if double:
        return re.sub(r"\\(.)", r"\1", double.group(1))
    return _strip_comment(value)


def _strip_comment(line: str) -> str:
    """``line`` up to a `` #`` comment that sits outside any shell quotes."""
    quote = None
    for i, ch in enumerate(line):
        if quote:
            if ch == quote:
                quote = None
        elif ch in ("'", '"'):
            quote = ch
        elif ch == "#" and (i == 0 or line[i - 1].isspace()):
            return line[:i].rstrip()
    return line


def make_targets(command: str) -> tuple[list[str], list[str]]:
    """The targets every ``make`` invocation in a shell command names, and the
    arguments of any invocation this walk cannot read as a target.

    A ``make`` word counts wherever it sits in a ``;`` / ``&&`` / ``|``
    segment, so a keyword or wrapper before it (``then make x``,
    ``FOO=1 make x``, ``timeout 600 make x``) cannot hide it. An argument that
    is not a plain target name (``make "$T"``, ``make ${{ matrix.t }}``, a
    trailing ``\\``) is returned as unreadable rather than skipped, so the
    check fails loudly instead of passing falsely.
    """
    targets: list[str] = []
    unreadable: list[str] = []
    for line in command.splitlines():
        if line.lstrip().startswith("#"):
            continue
        line = _strip_comment(line)
        for segment in _SHELL_SPLIT_RE.split(line):
            words = segment.split()
            for at, word in enumerate(words):
                if word != "make":
                    continue
                found = False
                rest = words[at + 1 :]
                skip = False
                for k, token in enumerate(rest):
                    if skip:
                        skip = False
                        continue
                    if token in _ARG_FLAGS or (
                        token in ("-j", "-l")
                        and k + 1 < len(rest)
                        and rest[k + 1].isdigit()
                    ):
                        skip = True
                        continue
                    if token.startswith("-") or "=" in token:
                        continue
                    if not _TARGET_RE.match(token):
                        unreadable.append(token)
                        found = True
                        break
                    targets.append(token)
                    found = True
                if not found:
                    unreadable.append("(no target)")
    return targets, unreadable


def parse_workflow(text: str) -> Workflow:
    """Whether a workflow gates the queue, and each job's ``make`` targets."""
    lines = text.splitlines()
    gates = False
    jobs: dict[str, Job] = {}
    section = None
    job: Job | None = None
    i = 0
    while i < len(lines):
        line = lines[i]
        i += 1
        top = _TOP_KEY_RE.match(line)
        if top:
            section, job = top.group(2), None
            if section == "on" and "merge_group" in top.group(3):
                gates = True
            continue
        if section == "on" and re.match(r"^\s+merge_group\b", line):
            gates = True
        if section != "jobs":
            continue
        job_match = _JOB_RE.match(line)
        if job_match:
            job = jobs.setdefault(job_match.group(1), Job(job_match.group(1)))
            continue
        if job is None:
            continue
        name = _JOB_NAME_RE.match(line)
        if name:
            job.name = _unquote(name.group(1))
            continue
        run = _RUN_RE.match(line)
        if not run:
            continue
        key_col = len(run.group(1))
        value = run.group(2)
        body = [] if value[:1] in ("|", ">") else [value]
        while i < len(lines) and (not lines[i].strip() or _indent(lines[i]) > key_col):
            body.append(lines[i].strip())
            i += 1
        command = "\n".join(body)
        if value[:1] not in ("|", ">"):
            command = _unquote(" ".join(body))
        targets, unreadable = make_targets(command)
        job.targets.extend(targets)
        job.unreadable.extend(unreadable)
    return Workflow(gates, jobs)


_INCLUDE_RE = re.compile(r"^include\s+(\S+)\s*$", re.MULTILINE)


def makefile_with_includes(root: Path) -> str:
    """The root Makefile's text with each file it `include`s appended
    (one level: `programs/dropset/program.mk` holds the program recipes)."""
    text = (root / MAKEFILE).read_text()
    parts = [text]
    for rel in _INCLUDE_RE.findall(text):
        parts.append((root / rel).read_text())
    return "\n".join(parts)


def makefile_targets(text: str) -> set[str]:
    """Every target a rule line of the Makefile defines."""
    out: set[str] = set()
    for line in text.splitlines():
        if line.startswith("\t"):
            continue
        match = _RULE_RE.match(line)
        if match:
            out.update(t for t in match.group(1).split() if not t.startswith("."))
    return out


def required_contexts(doc: str) -> list[str] | None:
    """The ruleset mirror's context list, or ``None`` when it is not found."""
    _, sep, rest = doc.partition(RULESET_HEADING + "\n")
    if not sep:
        return None
    section = re.split(r"^#", rest, maxsplit=1, flags=re.MULTILINE)[0]
    for para in re.split(r"\n\s*\n", section):
        flat = " ".join(para.split())
        if flat and _CONTEXT_LIST_RE.fullmatch(flat):
            return re.findall(r"`([^`]+)`", flat)
    return None


def check(
    workflows: dict[str, str], manifest: str, makefile: str, doc: str
) -> list[str]:
    """Every drift finding, one line each; empty when the manifest is in sync.

    ``workflows`` maps a file name under ``.github/workflows/`` to its text.
    """
    try:
        rows = ci_mirror.parse(manifest)
    except ci_mirror.ManifestError as exc:
        return [f"{MANIFEST}: {exc}"]
    problems: list[str] = []

    parsed = {n: parse_workflow(t) for n, t in sorted(workflows.items())}
    gating = {n: w for n, w in parsed.items() if w.gates_queue}
    for name, wf in gating.items():
        listed = {t for r in rows if r.workflow == name for t in r.ci}
        for job in wf.jobs.values():
            for arg in dict.fromkeys(job.unreadable):
                problems.append(
                    f"{name} job '{job.name}' runs `make` with an argument this "
                    f"check cannot read as a target ({arg}); name the target "
                    f"literally"
                )
            for target in dict.fromkeys(job.targets):
                if target not in listed:
                    problems.append(
                        f"{name} job '{job.name}' runs `make {target}`, which no "
                        f"{MANIFEST} row for {name} lists in `ci`"
                    )

    required = required_contexts(doc)
    if required is None:
        problems.append(
            f"{RULESET_DOC}: no code-span context list under '{RULESET_HEADING}'"
        )
    else:
        have = {r.context for r in rows}
        for context in required:
            if context not in have:
                problems.append(
                    f"required context '{context}' ({RULESET_DOC}) has no "
                    f"{MANIFEST} row"
                )

    defined = makefile_targets(makefile)
    for r in rows:
        if required is not None and r.context not in required:
            problems.append(
                f"{MANIFEST} row '{r.context}' is not a required context in "
                f"{RULESET_DOC}"
            )
        wf = gating.get(r.workflow)
        if wf is None:
            problems.append(
                f"{MANIFEST} row '{r.context}' names workflow {r.workflow}, "
                f"which is not a merge_group workflow under {WORKFLOWS}"
            )
        else:
            run = {t for job in wf.jobs.values() for t in job.targets}
            for target in r.ci:
                if target not in run:
                    problems.append(
                        f"{MANIFEST} row '{r.context}' lists `ci` target "
                        f"`{target}`, which {r.workflow} no longer runs"
                    )
        for key, targets in (("ci", r.ci), ("local", r.local)):
            for target in targets:
                if target not in defined:
                    problems.append(
                        f"{MANIFEST} row '{r.context}' names `{key}` target "
                        f"`{target}`, which the Makefile does not define"
                    )
    return problems


@dataclass
class ReachStep:
    classes: tuple[str, ...] | None = None
    id: str | None = None


@dataclass
class ReachJob:
    steps: list[ReachStep] = field(default_factory=list)
    #: Each step after the first reach step: ``ok`` (its ``if:`` holds
    #: :data:`REACH_CONDITION`), ``bad`` (it reads the output otherwise) or
    #: ``none`` (it does not read it).
    after: list[str] = field(default_factory=list)


def _steps(lines: list[str], indent: int) -> list[list[str]]:
    """``lines`` split into list items at ``indent`` (each item's lines,
    comment lines dropped); lines before the first item are ignored."""
    items: list[list[str]] = []
    marker = " " * indent + "- "
    for line in lines:
        if line.startswith(marker):
            items.append([line])
        elif items and not line.lstrip().startswith("#"):
            items[-1].append(line)
    return items


def _key_text(step: list[str], key: str) -> str | None:
    """A step key's value, continuation lines folded in, or ``None``."""
    for at, line in enumerate(step):
        match = re.match(rf"^(\s*(?:-\s+)?){re.escape(key)}:\s*(.*)$", line)
        if not match:
            continue
        col = len(match.group(1))
        body = [match.group(2)]
        for more in step[at + 1 :]:
            if more.strip() and _indent(more) <= col:
                break
            body.append(more.strip())
        return " ".join(" ".join(body).split())
    return None


def parse_reach_action(text: str) -> tuple[dict[str, list[str]], dict[str, str]]:
    """The reach action's path filters (name to globs, across all its
    steps), and each filter's ``predicate-quantifier`` (``some`` when its
    step sets none)."""
    filters: dict[str, list[str]] = {}
    quantifier: dict[str, str] = {}
    step: list[str] = []
    lines = text.splitlines()
    i = 0
    while i < len(lines):
        line = lines[i]
        i += 1
        if re.match(r"^  - ", line):
            step = []
        quant = re.match(r"^\s+predicate-quantifier:\s*(.+)$", line)
        if quant:
            for name in step:
                quantifier[name] = _unquote(quant.group(1))
            continue
        block = re.match(r"^(\s+)filters:\s*\|", line)
        if not block:
            continue
        col = len(block.group(1))
        current = None
        while i < len(lines) and (not lines[i].strip() or _indent(lines[i]) > col):
            entry = lines[i].strip()
            i += 1
            name = re.match(r"^([\w-]+):$", entry)
            if name:
                current = name.group(1)
                filters[current] = []
                quantifier[current] = "some"
                step.append(current)
            elif entry.startswith("- ") and current is not None:
                filters[current].append(_unquote(entry[2:]))
    return filters, quantifier


def reach_jobs(text: str) -> dict[str, ReachJob]:
    """Each job that runs the reach action: its reach steps (``id`` and
    ``classes``), and how each later step's ``if:`` reads the ``hit``
    output."""
    bodies: dict[str, list[str]] = {}
    section = None
    job = None
    for line in text.splitlines():
        top = _TOP_KEY_RE.match(line)
        if top:
            section, job = top.group(2), None
            continue
        if section != "jobs":
            continue
        job_match = _JOB_RE.match(line)
        if job_match:
            job = job_match.group(1)
            bodies[job] = []
        elif job is not None:
            bodies[job].append(line)
    jobs: dict[str, ReachJob] = {}
    for name, body in bodies.items():
        rj = None
        for step in _steps(body, 4):
            uses = _key_text(step, "uses")
            if uses is not None and _unquote(uses) == REACH_USES:
                rj = jobs.setdefault(name, ReachJob())
                classes = _key_text(step, "classes")
                step_id = _key_text(step, "id")
                rj.steps.append(
                    ReachStep(
                        tuple(sorted(_unquote(classes).split()))
                        if classes is not None
                        else None,
                        _unquote(step_id) if step_id is not None else None,
                    )
                )
                continue
            if rj is None:
                continue
            condition = _key_text(step, "if") or ""
            if REACH_CONDITION in condition:
                rj.after.append("ok")
            elif REACH_GATE in "".join(step):
                rj.after.append("bad")
            else:
                rj.after.append("none")
    return jobs


def action_backstop(
    action: str, classes: set[str], queue: frozenset[str] = frozenset(QUEUE_CLASSES)
) -> list[str]:
    """What the queue backstop rests on in the action, each break named.

    Every output term of ``hit`` must compare ``!= 'false'`` (so an empty
    output, on ``merge_group``, ``push`` or a filter error, reads as a hit),
    each class needs its own term, and every paths-filter step must run only
    on ``pull_request`` and carry ``continue-on-error: true``. A ``queue``
    class's term reads its own step, which must run only for a job naming
    it, on ``pull_request`` and ``merge_group``, diffing the entry's head
    against main (``base_ref``); the other branch of ``hit`` must exclude it.
    """
    problems: list[str] = []
    lines = action.splitlines()
    value = None
    for at, line in enumerate(lines):
        if re.match(r"^  hit:\s*$", line):
            value = _key_text(lines[at + 1 : at + 30], "value")
            break
    if value is None:
        return [f"{REACH_ACTION} declares no `hit` output value"]
    terms = re.findall(r"steps\.(\w+)\.outputs\.(\w+)\s*([!=]=)\s*'([^']*)'", value)
    if not terms:
        problems.append(f"{REACH_ACTION} `hit` reads no step output")
    for step_id, name, op, rhs in terms:
        if (op, rhs) != ("!=", "false"):
            problems.append(
                f"{REACH_ACTION} `hit` compares steps.{step_id}.outputs.{name} "
                f"{op} '{rhs}'; only != 'false' reads an empty output as a hit"
            )
    read = {f"{s}.{n}" for s, n, _, _ in terms}
    for need in ("claimed.every", "unclaimed.unclaimed"):
        if need not in read:
            problems.append(f"{REACH_ACTION} `hit` never reads steps.{need}")
    for name in sorted(classes):
        if f"claimed.{name}" not in read or f"' {name} '" not in value:
            problems.append(
                f"{REACH_ACTION} `hit` has no term for class `{name}` "
                f"(its ' {name} ' input match and steps.claimed.outputs.{name})"
            )
    for name in sorted(queue):
        named = f"contains(format(' {{0}} ', inputs.classes), ' {name} ')"
        # The term itself sits under the positive match: unguarded, an empty
        # output (every job but the one naming it skips its step) would read
        # as a hit for every job.
        term = re.compile(
            rf"(?<!!){re.escape(named)} && steps\.{name}\.outputs\.{name} != 'false'"
        )
        if not term.search(value) or f"!{named}" not in value:
            problems.append(
                f"{REACH_ACTION} `hit` needs a term for queue class `{name}` "
                f"(`{named} && steps.{name}.outputs.{name}`) and `!{named}` "
                f"on the rest"
            )
    runs = lines[next((i for i, x in enumerate(lines) if x == "runs:"), len(lines)) :]
    for step in _steps(runs, 2):
        uses = _key_text(step, "uses") or ""
        if "paths-filter" not in uses:
            continue
        step_id = _unquote(_key_text(step, "id") or "?")
        condition = _key_text(step, "if") or ""
        if step_id in queue:
            named = f"contains(format(' {{0}} ', inputs.classes), ' {step_id} ')"
            if (
                not all(
                    need in condition
                    for need in (
                        named,
                        "github.event_name == 'pull_request'",
                        "github.event_name == 'merge_group'",
                    )
                )
                or f"!{named}" in condition
            ):
                problems.append(
                    f"{REACH_ACTION} step `{step_id}` must run on pull_request "
                    f"and merge_group, only for a job naming `{step_id}`"
                )
            # `base_ref`, never `base_sha`: the group's parent is the entry
            # ahead's group commit, so it would hide the changes ahead.
            for key, sha in (("base", "base_ref"), ("ref", "head_sha")):
                if f"github.event.merge_group.{sha}" not in (
                    _key_text(step, key) or ""
                ):
                    problems.append(
                        f"{REACH_ACTION} step `{step_id}` needs "
                        f"`{key}: github.event.merge_group.{sha}`"
                    )
        elif "github.event_name == 'pull_request'" not in condition or (
            "merge_group" in condition
        ):
            problems.append(
                f"{REACH_ACTION} step `{step_id}` must run only on pull_request"
            )
        if (_key_text(step, "continue-on-error") or "") != "true":
            problems.append(
                f"{REACH_ACTION} step `{step_id}` needs continue-on-error: true"
            )
    return problems


def import_closure(tools: Path, entry: str) -> list[str]:
    """Every module under ``tools`` that ``entry`` imports, transitively,
    lazy imports inside a function included, as repo paths."""
    seen: set[str] = set()
    todo = [entry]
    while todo:
        name = todo.pop()
        if name in seen or not (tools / f"{name}.py").is_file():
            continue
        seen.add(name)
        text = (tools / f"{name}.py").read_text()
        for plain, source in _IMPORT_RE.findall(text):
            todo.append(plain or source)
    return sorted(f".claude/tools/{n}.py" for n in seen)


def check_reach(
    workflows: dict[str, str],
    action: str,
    classes: dict[str, tuple[str, ...]] = REMOTE_CLASSES,
    reach: dict[str, tuple[str, ...]] = REMOTE_REACH,
    partial: frozenset[str] = REMOTE_PARTIAL,
    every_closure: list[str] | None = None,
    queue: dict[str, tuple[str, ...]] = QUEUE_CLASSES,
    local_tools: tuple[str, ...] = review_diff.TOOLS_TESTS_REACH,
) -> list[str]:
    """Every drift between the step-level change gate and its tables.

    The local tools-tests reach (``local_tools``, which the review's target
    list and the merge gate both read) must hold every glob of the remote
    ``tools`` class and cover every ``every`` path; a remotely unclaimed path
    is ``review_diff.reaches_tools_tests``'s own rule. So no diff runs
    ``Lint (tools-tests)`` remotely that skipped it locally.

    The action's ``claimed`` filters must hold exactly each class's globs,
    and its ``unclaimed`` filter must be ``**`` less every claimed glob under
    the ``every`` quantifier; :func:`action_backstop` must find nothing.
    Each table job must run the action once, as ``id: 'reach'`` with its
    classes, and gate each later step on :data:`REACH_CONDITION` (a
    ``partial`` job at least one); no step may read the output any other
    way, and a job the table does not list must not run it. With
    ``every_closure``, the ``every`` class must be exactly those paths. Each
    ``queue`` class's filter must hold exactly its globs (the ``unclaimed``
    comparison, derived from ``classes`` alone, keeps them off the
    deny-list), and a job naming one names nothing else.
    """
    problems: list[str] = action_backstop(
        action, set(classes) - {"every"}, frozenset(queue)
    )
    if every_closure is not None and sorted(classes.get("every", ())) != every_closure:
        problems.append(
            f"REMOTE_CLASSES `every` must be {HOOK_ENTRY}.py's import closure "
            f"{every_closure}"
        )
    narrow = sorted(set(classes.get("tools", ())) - set(local_tools)) + sorted(
        p
        for p in classes.get("every", ())
        if not review_diff.matches_any(p, local_tools)
    )
    if narrow:
        problems.append(
            f"review_diff.TOOLS_TESTS_REACH lacks the remote `tools` / `every` "
            f"path(s) {narrow}: a diff there runs tools-tests in CI but not "
            f"locally"
        )
    filters, quantifier = parse_reach_action(action)
    for name, globs in {**classes, **queue}.items():
        have = filters.get(name)
        if have is None:
            problems.append(f"{REACH_ACTION} has no `{name}` filter")
        elif sorted(have) != sorted(globs):
            missing = sorted(set(globs) - set(have))
            extra = sorted(set(have) - set(globs))
            table = "QUEUE_CLASSES" if name in queue else "REMOTE_CLASSES"
            problems.append(
                f"{REACH_ACTION} filter `{name}` differs from {table} "
                f"(missing {missing}, extra {extra})"
            )
        elif quantifier.get(name) != "some":
            problems.append(
                f"{REACH_ACTION} filter `{name}` must use the default "
                f"predicate-quantifier"
            )
    want = sorted(["**", *(f"!{g}" for globs in classes.values() for g in globs)])
    unclaimed = filters.get("unclaimed")
    if unclaimed is None or sorted(unclaimed) != want:
        problems.append(
            f"{REACH_ACTION} filter `unclaimed` must be '**' less every claimed glob"
        )
    elif quantifier.get("unclaimed") != "every":
        problems.append(
            f"{REACH_ACTION} filter `unclaimed` needs predicate-quantifier 'every'"
        )
    for name in sorted(set(filters) - set(classes) - set(queue) - {"unclaimed"}):
        problems.append(
            f"{REACH_ACTION} filter `{name}` is not in REMOTE_CLASSES or QUEUE_CLASSES"
        )

    gated_classes = (set(classes) - {"every"}) | set(queue)
    for key, want_classes in sorted(reach.items()):
        mixed = sorted(set(want_classes) & set(queue))
        if mixed and len(want_classes) > 1:
            problems.append(
                f"REMOTE_REACH {key} names queue class(es) {mixed} beside "
                f"others; a queue class is named alone"
            )
    found = {
        f"{wf}:{job}": rj
        for wf, text in sorted(workflows.items())
        for job, rj in reach_jobs(text).items()
    }
    for key, want_classes in sorted(reach.items()):
        unknown = sorted(set(want_classes) - gated_classes)
        if unknown:
            problems.append(f"REMOTE_REACH {key} names unknown class(es) {unknown}")
        rj = found.get(key)
        if rj is None:
            problems.append(f"{key} runs no {REACH_USES} step")
            continue
        if len(rj.steps) != 1:
            problems.append(f"{key} runs {REACH_USES} {len(rj.steps)} times")
        for step in rj.steps:
            if step.id != "reach":
                problems.append(
                    f"{key} reach step has id {step.id!r}; the gates read "
                    f"steps.reach, so it must be 'reach'"
                )
            if step.classes != tuple(sorted(want_classes)):
                problems.append(
                    f"{key} reach step names classes {list(step.classes or ())}, "
                    f"REMOTE_REACH gives {sorted(want_classes)}"
                )
        if "bad" in rj.after:
            problems.append(
                f"{key} reads {REACH_GATE} other than as `if: {REACH_CONDITION}`"
            )
        ok = rj.after.count("ok")
        if not ok:
            problems.append(f"{key} gates no step on {REACH_CONDITION}")
        elif key not in partial and ok != len(rj.after):
            problems.append(
                f"{key} leaves {len(rj.after) - ok} step(s) after its reach step "
                f"ungated"
            )
    for key in sorted(set(found) - set(reach)):
        problems.append(f"{key} runs {REACH_USES} but REMOTE_REACH does not list it")
    return problems


def check_tree(root: Path) -> tuple[list[str], str]:
    """The findings over a checkout, and the summary line for a clean run."""
    workflows = {
        p.name: p.read_text()
        for p in sorted((root / WORKFLOWS).iterdir())
        if p.suffix in (".yml", ".yaml")
    }
    manifest = (root / MANIFEST).read_text()
    problems = check(
        workflows,
        manifest,
        makefile_with_includes(root),
        (root / RULESET_DOC).read_text(),
    )
    problems += check_reach(
        workflows,
        (root / REACH_ACTION).read_text(),
        every_closure=import_closure(root / ".claude" / "tools", HOOK_ENTRY),
    )
    gating = sum(parse_workflow(t).gates_queue for t in workflows.values())
    rows = [] if problems else ci_mirror.parse(manifest)
    summary = (
        f"ci-mirror-check: {len(rows)} rows match {gating} merge_group "
        f"workflows, the ruleset mirror and the Makefile"
    )
    return problems, summary


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="ci_mirror_check.py",
        description=(
            f"Fail when {MANIFEST} drifts from the workflows' make targets, "
            "the required contexts, or the Makefile."
        ),
    )
    parser.add_argument(
        "--root", type=Path, default=ROOT, help="checkout root (default: this repo)"
    )
    args = parser.parse_args(argv)
    try:
        problems, summary = check_tree(args.root)
    except OSError as exc:
        print(f"ci-mirror-check: cannot read: {exc}", file=sys.stderr)
        return 2
    for line in problems:
        print(line)
    if problems:
        return 1
    print(summary)
    return 0


if __name__ == "__main__":
    sys.exit(main())
