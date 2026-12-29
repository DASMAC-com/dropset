"""One parser for a Linear title's leading token run.

A launchable title leads with brackets (the ``[<Verb>/<Substrate>]`` issue
token, an ``[Operator]`` mark) and then, for meta work, the ``Claude:``
mark: ``[Task/Bedrock] Claude: Give the tool a read``. The grammar is
``docs/conventions/linear-automation.md``'s. Every tool that asks whether a
title is Claude work, or splits its token run, imports it from here, so the
board writer, the filer, the fold, the ratifier, the launcher's title check,
the day report and the cost tool agree on what is Claude work. (The title
check's and the day report's own launch-verb reads stay theirs.) :func:`fetch_titles` is the one batched title read the day
report and the cost tool's flag backfill share.

Library only; no command line.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

import linear_api

#: The leading run: any ``[...]`` brackets, then an optional ``Claude:``.
TOKEN_RUN = re.compile(r"^\s*((?:\[[^\]]*\]\s*)*)(Claude:)?")
_BRACKET = re.compile(r"\[[^\]]*\]")
CLAUDE_MARK = "Claude:"
#: The no-agent mark's spelling; the match is case-insensitive where a caller
#: lowers the text first.
OPERATOR_MARK = "[Operator]"

#: The verb half of a ``[<Verb>/<Substrate>]`` token, lowercased input to
#: canonical spelling. ``Operator`` is the one verb with no substrate half.
TOKEN_VERBS = {
    "task": "Task",
    "chore": "Chore",
    "plan": "Plan",
    "operator": "Operator",
}
#: Retired verb spellings, read as their successor and never written.
TOKEN_ALIASES = {"architect": "plan"}
TOKEN_SUBSTRATES = {"bedrock": "Bedrock", "anthropic": "Anthropic"}
#: The optional third part, the model tier, on the Task verb only.
TOKEN_TIERS = {"helper": "Helper", "executor": "Executor"}
TIER_VERB = "task"


def canon_verb(verb: str) -> str:
    """``verb`` lowercased, a retired spelling read as its successor."""
    lowered = verb.lower()
    return TOKEN_ALIASES.get(lowered, lowered)


def verb_words(verb: str) -> tuple[str, ...]:
    """Every title spelling of ``verb``: its name, then each retired one."""
    retired = (old for old, new in TOKEN_ALIASES.items() if new == verb)
    return (TOKEN_VERBS[verb], *(old.title() for old in retired))


#: The closed launch-line set (``[Task|Chore|Plan/Bedrock|Anthropic]``, a Task's
#: with an optional ``/Helper|Executor``, or ``[Operator]``), for a writer that
#: must leave a product bracket such as ``[SDK]`` in the subject.
LAUNCH_TOKEN = re.compile(
    rf"(\[{TOKEN_VERBS[TIER_VERB]}/(?:{'|'.join(TOKEN_SUBSTRATES.values())})"
    rf"(?:/(?:{'|'.join(TOKEN_TIERS.values())}))?\]"
    rf"|\[(?:{'|'.join(verb_words('chore') + verb_words('plan'))})"
    rf"/(?:{'|'.join(TOKEN_SUBSTRATES.values())})\]"
    rf"|\[{TOKEN_VERBS['operator']}\]) +"
)

#: The first bracket of a title, whole: ``[Word]``, ``[Word/Word]`` or
#: ``[Word/Word/Word]``.
_LEAD = re.compile(r"\A\s*\[([A-Za-z]+)(?:/([A-Za-z]+)(?:/([A-Za-z]+))?)?\]")
#: A bracket opening ``[Chore/``, wherever the run's text goes on from there.
_CHORE_OPEN = re.compile(r"\A\s*\[chore/", re.IGNORECASE)
#: ``[Discussion]`` among the leading brackets, or the bare title
#: ``Discussion`` (the operator's template files the thread so, before the
#: close's rename).
_DISCUSSION = re.compile(
    r"\A(?:\s*discussion\s*\Z|(?:\s*\[[^\]]*\])*?\s*\[discussion\])", re.IGNORECASE
)
_OPERATOR_OPEN = re.compile(r"\[operator\]", re.IGNORECASE)


@dataclass(frozen=True)
class Head:
    """A title's leading run: its brackets in order, whether ``Claude:``
    follows them, the offset where the brackets end, and where the run ends."""

    brackets: tuple[str, ...]
    claude: bool
    brackets_end: int
    end: int

    @property
    def tokens(self) -> tuple[str, ...]:
        """One entry per token, ``Claude:`` last when present."""
        return self.brackets + ((CLAUDE_MARK,) if self.claude else ())


def parse(title: str) -> Head:
    """``title``'s leading run."""
    match = TOKEN_RUN.match(title)
    return Head(
        brackets=tuple(_BRACKET.findall(match.group(1))),
        claude=match.group(2) is not None,
        brackets_end=match.end(1),
        end=match.end(),
    )


def token_run(title: str) -> tuple[str, ...]:
    """The leading tokens of ``title``, whitespace between them ignored."""
    return parse(title).tokens


def is_claude(title: str | None) -> bool:
    """Is ``title`` Claude work — ``Claude:`` after its leading brackets?"""
    return parse(title or "").claude


_TITLES_QUERY = """
query($filter: IssueFilter, $first: Int!) {
  issues(filter: $filter, first: $first) { nodes { number title } }
}
"""
#: Linear's page cap; a larger set is read in chunks of this size.
TITLES_CHUNK = 250


def fetch_titles(
    api_key: str,
    team_id: str,
    numbers: list[int],
    *,
    error: type[Exception] = linear_api.LinearApiError,
) -> dict[int, str]:
    """The titles of the team's issues ``numbers`` — one request per
    :data:`TITLES_CHUNK`, none for an empty set; a number Linear does not
    return is absent. Any failure raises ``error``."""
    wanted = sorted(set(numbers))
    found: dict[int, str] = {}
    for at in range(0, len(wanted), TITLES_CHUNK):
        chunk = wanted[at : at + TITLES_CHUNK]
        data = linear_api.post(
            api_key,
            _TITLES_QUERY,
            {
                "filter": {
                    "team": {"id": {"eq": team_id}},
                    "number": {"in": chunk},
                },
                "first": len(chunk),
            },
            error=error,
        )
        for node in (data.get("issues") or {}).get("nodes") or []:
            if isinstance(node, dict) and node.get("number") is not None:
                found[int(node["number"])] = str(node.get("title") or "")
    return found


def split_launch_token(title: str) -> tuple[str, str]:
    """``(token, rest)``: a leading closed-set launch token and the text after
    its space(s), where ``Claude:`` sits; ``token`` is ``""`` when none."""
    match = LAUNCH_TOKEN.match(title)
    if not match:
        return "", title
    return match.group(1), title[match.end() :]


@dataclass(frozen=True)
class Lead:
    """A title's first bracket: ``verb`` and ``substrate`` lowercased, a
    retired verb read as its successor
    (``substrate`` is ``""`` for a bare ``[Word]``), ``text`` the bracket as
    written, and ``offset`` where it starts (0 when no space leads it)."""

    verb: str
    substrate: str
    text: str
    offset: int
    #: The third part, lowercased; ``""`` when the bracket names none.
    tier: str = ""

    @property
    def tier_ok(self) -> bool:
        """No third part, or ``helper`` / ``executor`` on the Task verb."""
        return not self.tier or (self.verb == TIER_VERB and self.tier in TOKEN_TIERS)

    @property
    def is_launch(self) -> bool:
        """A whole launch token: a launch verb and a substrate (and a valid
        tier part, if any), never ``Operator``, which has no agent."""
        return (
            self.verb in TOKEN_VERBS
            and self.verb != "operator"
            and self.substrate in TOKEN_SUBSTRATES
            and self.tier_ok
        )


def lead(title: str) -> Lead | None:
    """``title``'s first bracket, or ``None`` when it opens with none."""
    match = _LEAD.match(title or "")
    if match is None:
        return None
    text = match.group(0).strip()
    return Lead(
        verb=canon_verb(match.group(1)),
        substrate=(match.group(2) or "").lower(),
        text=text,
        offset=match.end() - len(text),
        tier=(match.group(3) or "").lower(),
    )


def bracket_halves(bracket: str) -> tuple[str, str]:
    """``(verb, substrate)`` of a ``[X/Y]`` bracket, lowercased, split at the
    first slash with no check on either half; ``Y`` is ``""`` with no slash.
    A retoken keeps whichever half is valid, so a half the parser's own
    letters-only read would drop still survives here."""
    verb, _, substrate = bracket[1:-1].lower().partition("/")
    return verb, substrate


#: The task body's rationale line for a tier override: ``**Tier**: helper``
#: and the reason after it.
_TIER_LINE = re.compile(
    r"^\*\*Tier\*\*: (helper|executor)\b(.*)$", re.MULTILINE | re.IGNORECASE
)


def tier_rationale(body: str | None) -> str | None:
    """The body's whole ``**Tier**:`` rationale line, or ``None``."""
    match = _TIER_LINE.search(body or "")
    return match.group(0).strip() if match else None


def tier_line(body: str | None) -> str | None:
    """The tier the body's ``**Tier**:`` rationale line names (lowercased), or
    ``None`` when it carries none; a tier part is written only beside one."""
    match = _TIER_LINE.search(body or "")
    return match.group(1).lower() if match else None


def build_token(
    verb: str, substrate: str | None = None, tier: str | None = None
) -> str:
    """The canonical bracket for ``verb`` (and ``substrate``, ``tier``), by the
    names in :data:`TOKEN_VERBS`, :data:`TOKEN_SUBSTRATES` and
    :data:`TOKEN_TIERS`: ``[Task/Bedrock]``, ``[Task/Bedrock/Helper]``, or
    ``[Operator]`` with no substrate. A tier on any verb but Task, or with no
    substrate, raises ``ValueError``."""
    verb = canon_verb(verb)
    name = TOKEN_VERBS[verb]
    if substrate is None:
        if tier:
            raise ValueError("a tier part needs a substrate")
        return f"[{name}]"
    parts = [name, TOKEN_SUBSTRATES[substrate.lower()]]
    if tier:
        if verb != TIER_VERB:
            raise ValueError(
                f"a tier part is for the {TOKEN_VERBS[TIER_VERB]} verb only"
            )
        parts.append(TOKEN_TIERS[tier.lower()])
    return f"[{'/'.join(parts)}]"


def leads_with_token(title: str) -> bool:
    """Does ``title`` open with a whole launch token, or a no-agent mark
    (``[Operator]``, ``[Discussion]``) a filer keeps verbatim?"""
    found = lead(title)
    if found is None:
        return False
    if found.verb in ("operator", "discussion"):
        return not found.substrate
    return found.is_launch


def is_design(title: str) -> bool:
    """Does ``title`` open, at column 0 and in canonical case, with an
    ``[Plan/<Substrate>]`` token, or its retired spelling?"""
    found = lead(title)
    if found is None or found.offset or found.verb != "plan" or not found.is_launch:
        return False
    substrate = TOKEN_SUBSTRATES[found.substrate]
    return found.text in {f"[{word}/{substrate}]" for word in verb_words("plan")}


def is_chore(title: str) -> bool:
    """Does ``title`` open with a ``[Chore/…`` bracket, case aside?"""
    return _CHORE_OPEN.match(title or "") is not None


def has_chore_token(title: str) -> bool:
    """Does any bracket of ``title``'s leading run open ``[chore/``?"""
    return any(b.lower().startswith("[chore/") for b in parse(title).brackets)


def is_discussion(title: str | None) -> bool:
    """Is ``title`` exactly ``Discussion``, or does it carry the
    ``[Discussion]`` mark among its leading brackets?"""
    return _DISCUSSION.match(title or "") is not None


def has_operator(title: str) -> bool:
    """Does ``[Operator]`` sit among ``title``'s leading brackets, any case?"""
    return any(b.lower() == OPERATOR_MARK.lower() for b in parse(title).brackets)


def mentions_operator(title: str) -> bool:
    """Does ``[Operator]`` appear anywhere in ``title``, any case?"""
    return _OPERATOR_OPEN.search(title or "") is not None


def swap_operator(run: str, token: str) -> str:
    """``run`` with its first ``[Operator]`` (any case) replaced by ``token``;
    ``run`` itself when it holds none."""
    return _OPERATOR_OPEN.sub(token, run, count=1)
