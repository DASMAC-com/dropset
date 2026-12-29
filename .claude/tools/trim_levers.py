#!/usr/bin/env python3
"""Probe trim-lever fingerprints and compose the fold auditor's batches.

The fold auditor — the ``schedule`` bootstrap's sub-agent running ``trim-context``
— reads the day's session digest, judges which levers deserve a task, and files
small themed ``Claude:`` batches straight into Backlog. This tool serves the two
deterministic acts in that loop:

- ``probe`` — does an issue already carry this ``**Fingerprint**:``, in any
  state? A **canceled** match is a recorded rejection and suppresses the lever
  permanently; an open match is a batch to fold into rather than a sibling to
  file. Titles and urls only — never a body. It takes any number of keys in one
  call, so a dedup probes a whole candidate set at once. It prints
  ``MATCH <fingerprint> <issue> …`` or ``NONE <fingerprint>`` per key, exiting
  1 when any key is ``NONE``. A canceled ``ask:`` match prints ``CANCELED-ASK``
  with ``canceled=<date>`` instead: it is no standing rejection (``match_line``).
- ``compose`` — the batch bodies, from a parts file the auditor writes: one
  ``## <fingerprint> | <title>`` section per part. It numbers the parts, demotes
  their headings under ``# Part N``, carries exactly one ``**Fingerprint**:`` per
  part, and refuses a part assigned to no batch or to two. A part's
  ``**Grows**:`` line is lifted into one summed line per body (``grows_field``).
- ``skill-size`` — the cap-flagged files as lever candidates: every subject
  ``skill_size`` puts above its watch percent (the list startup's watch line
  reads aloud) becomes a ``skill-size:<name>`` fingerprint, appended to the
  probe's keys file with ``--append-to``, so a file near its byte cap is
  folded into the day's batches like any other lever.

Filing goes through ``linear_issue.py create`` (and a fold into an existing
issue through ``linear_issue.py append``), both zero-echo. The parked
``Trim levers`` lane this tool used to write — ``file``, ``append-evidence``,
``list`` — is retired: a session files nothing that is only a trim, and the
digest is the auditor's whole input.

Subcommands::

    python3 .claude/tools/trim_levers.py probe --fingerprint session-metrics:foo

    # Many keys, one paged read: repeat --fingerprint, or one key per line.
    python3 .claude/tools/trim_levers.py probe --fingerprints-file <scratch>/keys.txt

    # N batches in one call, each numbering its parts from 1.
    python3 .claude/tools/trim_levers.py compose --parts-file <scratch>/parts.md \\
        --groups-file <scratch>/groups.json --out-dir <scratch>/tasks

    # One body — e.g. a part folded into an existing batch, continuing at Part 4.
    python3 .claude/tools/trim_levers.py compose --parts-file <scratch>/parts.md \\
        --out <scratch>/fold.md --start 4

    # The cap-flagged files, their keys appended to the probe's keys file.
    python3 .claude/tools/trim_levers.py skill-size --append-to <scratch>/keys.txt

``probe`` reads ``DROPSET_LINEAR_API_KEY`` from the environment and the project id from
the dev config — never a hard-coded UUID, per ``CLAUDE.md`` → "Linear automation";
``compose`` touches no API. It writes no relations, ever. Stdlib only; a Python
skill-tool under ``.claude/tools/`` — deliberately **not** a Cargo workspace
member. Tests live in ``tests/test_trim_levers.py``, run via ``make tools-tests``.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from pathlib import Path

import estimate_field
import grows_field
import linear_api
import skill_size

# A lone part that states no size of its own counts this many changed lines
# toward the summed line (a trim part is a small edit).
DEFAULT_PART_LINES = 40

ENDPOINT = linear_api.ENDPOINT

# Overall per-request timeout, so a hung endpoint can't wedge a run.
REQUEST_TIMEOUT = 30

# One page of a probe read. The read follows the cursor anyway, because the
# sibling board tool shipped a one-page guard and every write on it failed the
# day the project crossed that size.
PAGE_SIZE = 100

# Runaway backstop on a cursor-following read.
MAX_PAGES = 40

# Fingerprints per ``or`` filter in one probe read, so a large batch's keys
# never build one unbounded filter against Linear's query-complexity limit.
PROBE_CHUNK = 25

# A fingerprint is ``<domain-token>:<slug>``. The domain half must be **dotless**:
# Linear linkifies a hostname-valid basename, which silently rewrites the stored
# key and breaks the dedup probe that is this pipeline's only guard against
# refiling. Roughly 40 stored keys were corrupted this way before the rule was
# written down, so it is enforced here rather than trusted to the caller. The
# slug may itself be colon-separated: a wait lever files under
# ``wait:<dimension>:<cause>`` verbatim, so each segment is validated alike.
_SLUG_SEGMENT = r"[a-z0-9][a-z0-9._/-]*"
FINGERPRINT_RE = re.compile(
    rf"^[a-z0-9][a-z0-9-]*:{_SLUG_SEGMENT}(?::{_SLUG_SEGMENT})*$"
)

# A fenced code block, opening or closing. Part bodies quote filing examples, so
# a `**Field**:` line inside a fence is an illustration, not a field — see
# `field_values`. Kept identical in shape to `read_result.py`'s guard.
FENCE_RE = re.compile(r"^\s*(```+|~~~+)")


class TrimLeversError(Exception):
    """A user-facing failure: surfaced to stderr, exits non-zero."""


def env_var(name: str) -> str:
    return linear_api.env_var(name, error=TrimLeversError)


def _post(api_key: str, query: str, variables: dict) -> dict:
    """POST a GraphQL operation and return its ``data``.

    Delegates to the shared transport, which refuses redirects so a 3xx can
    never re-send the ``Authorization`` header to another host. Errors surface
    as :class:`TrimLeversError` so the CLI never emits a traceback (which could
    quote the credential).
    """
    return linear_api.post(
        api_key,
        query,
        variables,
        endpoint=ENDPOINT,
        timeout=REQUEST_TIMEOUT,
        error=TrimLeversError,
    )


# --------------------------------------------------------------------------
# Pure helpers
# --------------------------------------------------------------------------


def validate_fingerprint(key: str) -> str:
    """The fingerprint, normalized, or a hard error naming the rule it broke."""
    key = key.strip()
    if not key:
        raise TrimLeversError("--fingerprint is empty")
    if ":" not in key:
        raise TrimLeversError(
            f"fingerprint {key!r} needs a <domain-token>:<slug> shape"
        )
    domain = key.split(":", 1)[0]
    if "." in domain:
        raise TrimLeversError(
            f"fingerprint domain token {domain!r} contains a dot — Linear "
            "linkifies a hostname-valid basename and corrupts the stored key; "
            "use a dotless domain (e.g. 'feeds-http', not 'http.rs')"
        )
    if not FINGERPRINT_RE.match(key):
        raise TrimLeversError(
            f"fingerprint {key!r} must be lowercase <domain-token>:<slug>"
        )
    return key


def field_line_re(field: str, value: str | None = None) -> re.Pattern:
    """A line-anchored matcher for a ``**Field**: value`` line.

    Anchored, and not a substring test. A substring test gets this wrong in both
    directions: a fingerprint merely *mentioned in prose* reads as the field,
    and a nested slug (``a:foo`` inside ``a:foo-bar``) reads as a match. Both
    break the dedup this pipeline rests on.
    """
    tail = re.escape(value) + r"\s*$" if value is not None else r".*$"
    return re.compile(rf"^\*\*{re.escape(field)}\*\*:\s*{tail}", re.MULTILINE)


def field_values(body: str, field: str) -> list[str]:
    """Every value carried by a ``**Field**: value`` line, **outside a fence**.

    A part *about filing conventions* legitimately quotes a fenced example
    showing ``**Fingerprint**: <domain>:<slug>``, which would otherwise read as
    a second, foreign key. (Its sibling parser in ``read_result.py`` carries the
    same guard; the two must not disagree about what a fence is.)
    """
    pattern = re.compile(rf"^\*\*{re.escape(field)}\*\*:\s*(.*)$")
    out: list[str] = []
    in_fence = False
    for line in body.splitlines():
        if FENCE_RE.match(line):
            in_fence = not in_fence
            continue
        if not in_fence:
            m = pattern.match(line)
            if m:
                out.append(m.group(1))
    return out


# --------------------------------------------------------------------------
# Linear operations
# --------------------------------------------------------------------------

# Selects `description` because the exact line-anchored match in `probe` needs
# it — the server-side `contains` filter is only a pre-filter. The body is read
# in this process and never printed, which is the zero-echo property.
_PROBE_QUERY = """
query LeverProbe($filter: IssueFilter, $first: Int!, $after: String) {
  issues(filter: $filter, first: $first, after: $after, includeArchived: true) {
    pageInfo { hasNextPage endCursor }
    nodes {
      identifier
      url
      title
      description
      state { name type }
      projectMilestone { name }
      canceledAt
      completedAt
    }
  }
}
"""

#: A fingerprint under this domain is an operator-ask lever (`operator_asks.py`).
ASK_DOMAIN = "ask"


def match_line(fingerprint: str, m: dict) -> str:
    """One probe output line for an issue ``m`` carrying ``fingerprint``.

    A canceled-type match is a standing rejection, except for an ``ask:``
    fingerprint: the shape is filed again when it next crosses the threshold on
    asks made after the cancel, so the line is ``CANCELED-ASK`` and carries the
    cancel date the fold compares the asks against.
    """
    state = m.get("state") or {}
    milestone = (m.get("projectMilestone") or {}).get("name") or "-"
    verb = "MATCH"
    tail = ""
    if state.get("type") == "canceled" and fingerprint.startswith(f"{ASK_DOMAIN}:"):
        verb = "CANCELED-ASK"
        tail = f" canceled={(m.get('canceledAt') or 'unknown')[:10]}"
    return (
        f"{verb} {fingerprint} {m.get('identifier')} "
        f"[{state.get('name')}:{state.get('type')}] [{milestone}]{tail} "
        f"{m.get('url')} | {m.get('title')}"
    )


def _paged(api_key: str, issue_filter: dict, query: str = _PROBE_QUERY) -> list[dict]:
    """Every issue matching ``issue_filter``, following the cursor."""
    nodes: list[dict] = []
    after: str | None = None
    for _ in range(MAX_PAGES):
        data = _post(
            api_key,
            query,
            {"filter": issue_filter, "first": PAGE_SIZE, "after": after},
        )
        conn = data.get("issues") or {}
        page = conn.get("nodes") or []
        nodes.extend(page)
        info = conn.get("pageInfo") or {}
        if not info.get("hasNextPage"):
            # A full page with no pageInfo at all is not evidence of a complete
            # read — refuse rather than report a possibly-truncated set as whole.
            if not info and len(page) >= PAGE_SIZE:
                raise TrimLeversError(
                    f"read returned a full page of {PAGE_SIZE} with no pageInfo — "
                    "refusing to treat a possibly-truncated result as complete"
                )
            return nodes
        after = info.get("endCursor")
        if not after:
            raise TrimLeversError("Linear reported another page but returned no cursor")
    raise TrimLeversError(f"read did not terminate within {MAX_PAGES} pages")


def probe(api_key: str, project_id: str, fingerprint: str) -> list[dict]:
    """Issues whose body carries ``fingerprint`` as a field, in **any** state —
    :func:`probe_many` for one key."""
    return probe_many(api_key, project_id, [fingerprint])[fingerprint]


def probe_many(
    api_key: str, project_id: str, fingerprints: list[str]
) -> dict[str, list[dict]]:
    """Per fingerprint, the issues whose body carries it as a field, in **any**
    state.

    Archived and completed issues are included deliberately: a lever that was
    rejected is closed *with its reason*, and dedup-against-resolved is what makes
    that rejection permanent rather than something the next fold re-proposes on
    intuition.

    **The server filter is a substring pre-filter; the exact match happens here.**
    ``description: {contains: …}`` is a substring test, and slugs nest: a probe
    for ``a:search-scope`` matches the issue carrying ``a:search-scope-axis``.
    So the body is fetched for the (few) candidates and matched line-anchored in
    this process.

    A fold dedups every candidate at once, so the keys share one ``or`` filter
    per :data:`PROBE_CHUNK` keys — one paged read, not one per key — and each
    candidate is matched against every key in this process.
    """
    keys = list(dict.fromkeys(fingerprints))
    candidates: dict[str, dict] = {}
    for start in range(0, len(keys), PROBE_CHUNK):
        chunk = keys[start : start + PROBE_CHUNK]
        # The project constraint sits inside every branch, so the read stays
        # project-scoped whatever Linear makes of a sibling `or`.
        project = {"id": {"eq": project_id}}
        for node in _paged(
            api_key,
            {
                "or": [
                    {"project": project, "description": {"contains": key}}
                    for key in chunk
                ]
            },
        ):
            # Keyed by identifier: one issue can match keys in two chunks.
            candidates[node.get("identifier")] = node
    out: dict[str, list[dict]] = {}
    for key in keys:
        matcher = field_line_re("Fingerprint", key)
        out[key] = [
            c for c in candidates.values() if matcher.search(c.get("description") or "")
        ]
    return out


# --------------------------------------------------------------------------
# Compose
# --------------------------------------------------------------------------

_PART_SECTION_RE = re.compile(r"^## (\S+) \| (.*)$")


def demote_headings(body: str) -> str:
    """Push every ATX heading down one level, leaving fenced blocks alone.

    A part body pasted under a ``# Part N`` heading with its own ``#``-level
    headings collides at the same level and the batch loses its structure —
    silent damage: the body is all there and merely reads as one flat document.
    A fenced ``#`` is quoted material, not a heading.
    """
    out: list[str] = []
    in_fence = False
    for line in body.splitlines():
        if FENCE_RE.match(line):
            in_fence = not in_fence
            out.append(line)
            continue
        if not in_fence and line.startswith("#"):
            out.append("#" + line)
        else:
            out.append(line)
    return "\n".join(out)


def split_parts(text: str) -> list[tuple[str, str, str]]:
    """``[(fingerprint, title, body), …]`` from a parts file, validated.

    The section key **is** the part's fingerprint, so a part cannot reach a
    batch without one, and the body's own ``**Fingerprint**:`` line (if the
    auditor wrote one) must agree with it.
    """
    # Scanned line by line with the same fence toggle as `field_values`, so a
    # fenced `## …` example inside a part is quoted material, not a new part.
    # Any other out-of-fence `## ` line is a malformed section heading: merged
    # silently into the part above, it would carry that part's content away.
    sections: list[tuple[re.Match, list[str]]] = []
    preamble: list[str] = []
    malformed: list[str] = []
    in_fence = False
    for line in text.splitlines():
        if FENCE_RE.match(line):
            in_fence = not in_fence
        elif not in_fence and line.startswith("## "):
            match = _PART_SECTION_RE.match(line)
            if match:
                sections.append((match, []))
                continue
            malformed.append(line.strip())
        (sections[-1][1] if sections else preamble).append(line)
    if in_fence:
        raise TrimLeversError(
            "the parts file ends inside an unclosed fence — every section "
            "after its opening line would be swallowed into one part"
        )
    if malformed:
        raise TrimLeversError(
            "these '## ' lines are not '## <fingerprint> | <title>' section "
            f"headings: {'; '.join(malformed)}"
        )
    if not sections:
        raise TrimLeversError(
            "no '## <fingerprint> | <title>' sections found in the parts file"
        )
    if any(line.strip() for line in preamble):
        raise TrimLeversError(
            "the parts file has text before its first section — it would be "
            "dropped; move it into a part or delete it"
        )
    parts: list[tuple[str, str, str]] = []
    seen: set[str] = set()
    repeated: list[str] = []
    foreign: list[str] = []
    empty: list[str] = []
    for match, lines in sections:
        key = validate_fingerprint(match.group(1))
        body = "\n".join(lines).strip("\n")
        if not body.strip():
            empty.append(key)
        # A part owns one key. A body carrying a different field would store
        # two, and a probe for either would then match this batch — the dedup
        # guard failing in the direction hardest to notice.
        values = [v.strip() for v in field_values(body, "Fingerprint")]
        if any(v != key for v in values) or len(values) > 1:
            foreign.append(key)
        if key in seen:
            repeated.append(key)
        seen.add(key)
        part_grows(key, body)  # a malformed line refuses before any compose
        parts.append((key, match.group(2).strip(), body))
    if repeated:
        raise TrimLeversError(
            f"these fingerprints head more than one part: {', '.join(repeated)} — "
            "one part per fingerprint"
        )
    if foreign:
        raise TrimLeversError(
            "these parts carry a **Fingerprint**: line that differs from their "
            f"section key, or more than one: {', '.join(foreign)}"
        )
    if empty:
        raise TrimLeversError(f"these parts have an empty body: {', '.join(empty)}")
    return parts


def part_grows(key: str, body: str) -> tuple[str, dict[str, int]]:
    """A part's body without its ``**Grows**:`` line(s), and their totals."""
    try:
        stripped, totals, _ = grows_field.extract(body)
    except grows_field.GrowsError as err:
        raise TrimLeversError(f"part {key}: {err}") from None
    return stripped, totals


def batch_body(parts: list[tuple[int, str, str, str]]) -> str:
    """The ``(number, key, title, body)`` parts as one body, every part's
    ``**Grows**:`` summed per path into one line at its end — the line the
    curator's review checks, which a per-part line would leave scattered.

    The Estimate line sums the parts' ``**Part estimate**:`` lines, which every
    part of a multi-part batch must carry (a fold, numbered past 1, included)."""
    sections: list[str] = []
    totals: dict[str, int] = {}
    estimate = 0
    multi = len(parts) > 1 or any(number > 1 for number, *_ in parts)
    unsized: list[str] = []
    for number, key, title, raw in parts:
        stripped, grows = part_grows(key, raw)
        stripped, size, _ = estimate_field.extract(stripped)
        stated = estimate_field.part_sizes(stripped)
        if len(stated) == 1:
            estimate += stated[0][0]
        elif multi or stated:
            unsized.append(key)
        else:
            estimate += DEFAULT_PART_LINES if size is None else size
        totals = grows_field.add(totals, grows)
        sections.append(render_part(number, key, title, stripped))
    if unsized:
        raise TrimLeversError(
            "these parts need exactly one `**Part estimate**: ~<n> changed lines, "
            f"~<t> in tests` line: {', '.join(unsized)}"
        )
    body = "\n".join(sections)
    lines = [
        line
        for line in (grows_field.render(totals), estimate_field.render(estimate))
        if line and parts
    ]
    return f"{body}\n" + "\n\n".join(lines) + "\n" if lines else body


def render_part(number: int, key: str, title: str, body: str) -> str:
    """One ``# Part N`` section, carrying its ``**Fingerprint**:`` exactly once."""
    text = demote_headings(body).rstrip()
    # Fence-aware, like `split_parts`: a fenced example carrying the same key
    # is quoted material, so the real field is still appended.
    if not field_values(text, "Fingerprint"):
        # Joined with a blank line: a field abutting prose is how Linear's round
        # trip has re-parsed a paragraph as a setext heading before.
        text = (
            f"{text}\n\n**Fingerprint**: {key}" if text else f"**Fingerprint**: {key}"
        )
    return f"# Part {number} — {title}\n\n{text}\n"


def compose_one(text: str, *, start: int = 1) -> tuple[str, dict]:
    """Every part in the file as one body, numbered from ``start``.

    ``start`` exists for the near-match fold: a part folded into an existing
    batch continues that batch's numbering rather than restarting at 1. Its
    summed ``**Grows**:`` line then sits beside the batch's own: the curator
    reads both, and a later merge sums them (``grows_field.extract``).
    """
    if start < 1:
        raise TrimLeversError("--start must be at least 1")
    parts = split_parts(text)
    body = batch_body(
        [(start + i, key, title, raw) for i, (key, title, raw) in enumerate(parts)]
    )
    return body, {
        "folded": [key for key, _, _ in parts],
        "next_part": start + len(parts),
    }


# The batch size bound: a task is sized to a short session, roughly 4–5 parts.
# Advisory rather than enforced, because the rule is explicitly approximate — a
# hard limit would push callers into splitting a coherent theme to satisfy a tool.
_MAX_GROUP_PARTS = 5

# A body this tool emits, for telling one apart from whatever else a caller keeps
# in the output directory. Matches the `f"{index:02d}-{slug}.md"` shape written
# below, allowing three digits so the hundredth task is still recognized as ours.
_TASK_FILE_RE = re.compile(r"^\d{2,3}-[a-z0-9-]*\.md$")


def _slug(text: str) -> str:
    """A filename-safe slug for a task title."""
    cleaned = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")
    return (cleaned[:48].strip("-")) or "task"


def parse_groups_spec(raw: str) -> list[tuple[str, tuple[str, ...]]]:
    """The ``--groups-file`` spec: one ``{title, parts}`` entry per batch.

    A file rather than repeated flags, matching how ``board_batch.py --updates``
    and ``linear_patch.py --ops`` already take assembled work — it keeps the
    call a single bare command whatever the batch count.
    """
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise TrimLeversError(f"groups file is not valid JSON: {exc}") from exc
    if not isinstance(data, list) or not data:
        raise TrimLeversError(
            "groups file must be a non-empty JSON array of "
            '{"title": ..., "parts": [...]} objects, one per batch'
        )

    groups: list[tuple[str, tuple[str, ...]]] = []
    for index, entry in enumerate(data, start=1):
        if not isinstance(entry, dict):
            raise TrimLeversError(f"group {index} is not a JSON object")
        title = entry.get("title")
        parts = entry.get("parts")
        if not isinstance(title, str) or not title.strip():
            raise TrimLeversError(f'group {index} has no non-empty "title"')
        if not isinstance(parts, list) or not parts:
            raise TrimLeversError(
                f'group {index} ("{title}") has no non-empty "parts" array'
            )
        # A title is echoed verbatim into the pipe-delimited summary a skill
        # reads back, so an interior newline or a literal ` | ` can forge a line
        # of machine-shaped output. Reject it at the boundary.
        if any(ch in title for ch in "\n\r|") or any(
            ord(ch) < 32 or ord(ch) == 127 for ch in title
        ):
            raise TrimLeversError(
                f"group {index} has a title containing a newline, a '|', or a "
                "control character — those forge a line in the summary this "
                "tool prints for a caller to parse"
            )
        names: list[str] = []
        for item in parts:
            if not isinstance(item, str) or not item.strip():
                raise TrimLeversError(
                    f'group {index} ("{title}") has a part entry that is not '
                    "a non-empty string"
                )
            names.append(item.strip())
        groups.append((title.strip(), tuple(names)))
    return groups


def compose_groups(
    text: str, groups: list[tuple[str, tuple[str, ...]]]
) -> tuple[list[dict], dict]:
    """One composed body per group, from a single parts file.

    **Parts number from 1 within each batch.** Assignment is checked in full
    before anything is composed: a part in **no** group is the dangerous case —
    it would be filed nowhere while the run looked complete — and a part in
    **two** would land twice.
    """
    by_key = {key: (key, title, raw) for key, title, raw in split_parts(text)}

    assigned: dict[str, int] = {}
    for index, (_, names) in enumerate(groups, start=1):
        for name in names:
            if name in assigned:
                where = (
                    f"twice in group {index}"
                    if assigned[name] == index
                    else f"in more than one group (groups {assigned[name]} and {index})"
                )
                raise TrimLeversError(
                    f"{name} is listed {where} — a part lands in exactly one batch"
                )
            assigned[name] = index

    unknown = sorted(name for name in assigned if name not in by_key)
    if unknown:
        raise TrimLeversError(
            f"these grouped parts are not in the parts file: {', '.join(unknown)}"
        )
    unassigned = [key for key in by_key if key not in assigned]
    if unassigned:
        raise TrimLeversError(
            "these parts are in the parts file but in no group, so composing "
            f"would silently drop them: {', '.join(unassigned)}"
        )

    tasks: list[dict] = []
    oversized: list[tuple[str, int]] = []
    for title, names in groups:
        body = batch_body(
            [(number, *by_key[name]) for number, name in enumerate(names, start=1)]
        )
        if len(names) > _MAX_GROUP_PARTS:
            oversized.append((title, len(names)))
        tasks.append({"title": title, "body": body, "folded": list(names)})

    return tasks, {
        "tasks": len(tasks),
        "folded": sorted(assigned),
        "oversized": oversized,
    }


# --------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------


def _read_file(path: str, label: str) -> str:
    try:
        with open(path, "r", encoding="utf-8") as fh:
            text = fh.read()
    except OSError as e:
        raise TrimLeversError(f"cannot read {label} {path}: {e}") from e
    except UnicodeDecodeError as e:
        # A UnicodeDecodeError is a ValueError rather than an OSError, so without
        # this it escapes the CLI as a traceback.
        raise TrimLeversError(f"{label} {path} is not valid UTF-8: {e}") from e
    if not text.strip():
        raise TrimLeversError(f"{label} {path} is empty")
    return text


def _write_private(path: str, text: str) -> None:
    """Write ``text`` at mode 0o600, refusing to follow a planted symlink.

    O_NOFOLLOW because the mode protects only content this call creates;
    scratchpads live under a shared /tmp root. The chmod covers re-running over
    an existing looser file, whose mode O_CREAT would leave intact. A missing
    parent directory (a fresh scratchpad) is created rather than failing.
    """
    try:
        os.makedirs(os.path.dirname(path) or ".", mode=0o700, exist_ok=True)
        handle = os.open(
            path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600
        )
        with os.fdopen(handle, "w", encoding="utf-8") as fh:
            fh.write(text)
        os.chmod(path, 0o600)
    except OSError as exc:
        raise TrimLeversError(f"cannot write {path}: {exc}") from exc


# --------------------------------------------------------------------------
# Cap-flagged files as lever candidates
# --------------------------------------------------------------------------

#: The domain token every cap-flagged lever files under.
SKILL_SIZE_DOMAIN = "skill-size"


def skill_size_fingerprint(key: str) -> str:
    """The lever fingerprint for one ``skill_size`` subject key.

    The slug is the subject's name, never its raw path: ``SKILL.md`` and
    ``CLAUDE.md`` are uppercase (refused by :data:`FINGERPRINT_RE`) and
    hostname-valid file names (linkified by Linear, which corrupts the key).
    ``.claude/skills/<name>/SKILL.md`` is ``skill-size:<name>``, its
    description ``skill-size:<name>-description``, and ``CLAUDE.md``
    ``skill-size:claude-md``. A bounded file is a prefix naming its tree, then
    its path below it: ``docs/conventions/aws-infra.md`` is
    ``skill-size:doc-aws-infra``, ``.claude/shared/x.md``
    ``skill-size:shared-x``, a product doc ``docs/node/x.md``
    ``skill-size:product-node-x``, and a skill side file
    ``.claude/skills/<name>/lenses/x.md`` ``skill-size:<name>-lenses-x``."""
    path, _, part = key.partition("#")  # `skill_size.DESCRIPTION_SUFFIX`
    if path == skill_size.PROJECT_FILE:
        slug = "claude-md"
    elif path.startswith(f"{skill_size.CONVENTIONS_DIR}/"):
        slug = "doc-" + path.rsplit("/", 1)[-1].removesuffix(".md")
    elif path.startswith(f"{skill_size.SHARED_DIR}/"):
        slug = "shared-" + path.rsplit("/", 1)[-1].removesuffix(".md")
    elif path.startswith(f"{skill_size.PRODUCT_DOCS_DIR}/"):
        below = path.removeprefix(f"{skill_size.PRODUCT_DOCS_DIR}/")
        slug = "product-" + below.removesuffix(".md").replace("/", "-")
    else:
        rel = path.removeprefix(f"{skill_size.SKILLS_DIR}/")
        name, _, side = rel.partition("/")
        slug = name
        if side != skill_size.ENTRY_NAME:
            slug += "-" + side.removesuffix(".md").replace("/", "-")
    if part:
        slug += f"-{part}"
    # A skill directory may carry `_`, which the slug pattern refuses.
    slug = slug.lower().replace("_", "-")
    return validate_fingerprint(f"{SKILL_SIZE_DOMAIN}:{slug}")


def skill_size_candidates(root) -> list[tuple[str, str]]:
    """``(fingerprint, utilization line)`` for every subject above
    ``skill_size.WATCH_PERCENT`` of its cap — the list startup's skill-size
    watch line reports, measured at HEAD."""
    lines, flagged = skill_size.utilization(skill_size.collect(root))
    # Every candidate is flagged, so its `!` marker says nothing.
    by_key = {line.rsplit(maxsplit=1)[-1]: line.lstrip("! ") for line in lines}
    return [(skill_size_fingerprint(key), by_key[key]) for key in flagged]


def _skill_size(args: argparse.Namespace) -> int:
    candidates = skill_size_candidates(args.root)
    print(
        f"trim-levers: {len(candidates)} cap-flagged subject(s) above "
        f"{skill_size.WATCH_PERCENT}% of their limit"
    )
    for fingerprint, line in candidates:
        print(f"trim-levers: {fingerprint} | {line}")
    if args.append_to and candidates:
        try:
            with open(args.append_to, "a", encoding="utf-8") as fh:
                fh.writelines(f"{fingerprint}\n" for fingerprint, _ in candidates)
        except OSError as exc:
            raise TrimLeversError(f"cannot append to {args.append_to}: {exc}") from exc
        print(f"trim-levers: appended {len(candidates)} key(s) to {args.append_to}")
    return 0


def _parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="trim_levers.py",
        description="Probe lever fingerprints and compose the fold's batches.",
    )
    sub = parser.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("probe", help="find the issues carrying each fingerprint")
    p.add_argument(
        "--fingerprint",
        action="append",
        default=[],
        help="a key to probe; repeatable",
    )
    p.add_argument(
        "--fingerprints-file",
        metavar="FILE",
        help="keys to probe, one per line (blank lines skipped) — a fold's "
        "whole candidate set in one call",
    )

    comp = sub.add_parser("compose", help="batch bodies from a parts file")
    comp.add_argument(
        "--parts-file",
        required=True,
        metavar="FILE",
        help="one '## <fingerprint> | <title>' section per part",
    )
    comp.add_argument(
        "--out",
        metavar="FILE",
        help="single-body mode: every part in the file, as one body",
    )
    comp.add_argument(
        "--start",
        type=int,
        default=None,
        help="single-body mode only: the first `# Part N` number (default 1) — "
        "the existing batch's next part when folding into it",
    )
    comp.add_argument(
        "--groups-file",
        metavar="FILE",
        help='batch mode: a JSON array of {"title", "parts"} objects, one per '
        "batch, each numbering its parts from 1. Requires --out-dir",
    )
    comp.add_argument(
        "--out-dir",
        metavar="DIR",
        help="batch mode: where to write the per-batch bodies (created if absent)",
    )

    size = sub.add_parser(
        "skill-size", help="the cap-flagged files, as lever candidates"
    )
    size.add_argument(
        "--append-to",
        metavar="FILE",
        help="append each candidate's fingerprint to this keys file (the probe's)",
    )
    size.add_argument(
        "--root", type=Path, default=Path(__file__).resolve().parents[2],
        help=argparse.SUPPRESS,
    )  # fmt: skip

    args = parser.parse_args(argv[1:])

    if args.cmd == "probe" and not (args.fingerprint or args.fingerprints_file):
        parser.error("probe needs --fingerprint or --fingerprints-file")
    if args.cmd == "compose":
        if bool(args.out) == bool(args.groups_file):
            parser.error(
                "compose needs exactly one of --out (one body) or "
                "--groups-file (N batches)"
            )
        if args.groups_file and not args.out_dir:
            parser.error("--groups-file requires --out-dir")
        if args.out and args.out_dir:
            parser.error("--out-dir belongs to --groups-file mode, not --out")
        if args.groups_file and args.start is not None:
            parser.error(
                "--start belongs to --out mode; in --groups-file mode each "
                "batch numbers its parts from 1"
            )
    return args


def _compose_batches(args: argparse.Namespace) -> int:
    text = _read_file(args.parts_file, "parts file")
    groups = parse_groups_spec(_read_file(args.groups_file, "groups file"))
    tasks, summary = compose_groups(text, groups)
    try:
        os.makedirs(args.out_dir, exist_ok=True)
    except OSError as exc:
        raise TrimLeversError(f"cannot create {args.out_dir}: {exc}") from exc
    for index, task in enumerate(tasks, start=1):
        path = os.path.join(args.out_dir, f"{index:02d}-{_slug(task['title'])}.md")
        _write_private(path, task["body"])
        task["path"] = path
    print(
        f"trim-levers: composed {summary['tasks']} batch(es) from "
        f"{len(summary['folded'])} part(s) into {args.out_dir}"
    )
    for task in tasks:
        print(
            f"trim-levers: {task['path']} | {len(task['folded'])} part(s) "
            f"| {', '.join(task['folded'])} | {task['title']}"
        )
    # A reused --out-dir keeps bodies this run did not write; filing every file
    # in it would file a phantom batch. Reported, never deleted.
    written = {os.path.basename(task["path"]) for task in tasks}
    stale = sorted(
        name
        for name in os.listdir(args.out_dir)
        if _TASK_FILE_RE.match(name) and name not in written
    )
    if stale:
        print(
            "trim-levers: ADVISORY these files in "
            f"{args.out_dir} are NOT from this run: {', '.join(stale)} — "
            "left by an earlier compose. File only the paths listed above"
        )
    for title, count in summary["oversized"]:
        print(
            f"trim-levers: ADVISORY {count} parts exceeds the {_MAX_GROUP_PARTS}"
            f"-part short-session bound: {title} — split it, or carry it "
            "deliberately"
        )
    return 0


def run(argv: list[str]) -> int:
    args = _parse_args(argv)

    # `compose` and `skill-size` are pure local work, handled before the
    # credential lookup so they run in a shell with no Linear secrets resolved.
    if args.cmd == "skill-size":
        return _skill_size(args)
    if args.cmd == "compose" and args.groups_file:
        return _compose_batches(args)
    if args.cmd == "compose":
        start = 1 if args.start is None else args.start
        body, summary = compose_one(
            _read_file(args.parts_file, "parts file"), start=start
        )
        _write_private(args.out, body)
        print(
            f"trim-levers: composed {len(summary['folded'])} part(s) "
            f"({len(body)} chars) into {args.out}"
        )
        print(f"trim-levers: parts {start}..{summary['next_part'] - 1}")
        return 0

    raw = list(args.fingerprint)
    if args.fingerprints_file:
        raw += [
            line
            for line in _read_file(
                args.fingerprints_file, "fingerprints file"
            ).splitlines()
            if line.strip()
        ]
    # Every key is validated before the first request, so one bad key never
    # leaves a half-probed set.
    fingerprints = list(dict.fromkeys(validate_fingerprint(k) for k in raw))
    if not fingerprints:
        # Zero keys would print nothing and exit 0 — "every key matched" for
        # a keys file written empty by mistake.
        raise TrimLeversError("no fingerprints to probe — the keys file is empty")
    results = probe_many(
        env_var("DROPSET_LINEAR_API_KEY"),
        linear_api.project_id(error=TrimLeversError),
        fingerprints,
    )
    missing = 0
    for fingerprint in fingerprints:
        matches = results[fingerprint]
        if not matches:
            print(f"NONE {fingerprint}")
            missing += 1
        for m in matches:
            # The type beside the name: a rejection is any `canceled`-type state
            # (Canceled, Duplicate), which the name alone does not say.
            print(match_line(fingerprint, m))
    return 1 if missing else 0


def main() -> int:
    try:
        return run(sys.argv)
    except TrimLeversError as e:
        print(f"error: {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
