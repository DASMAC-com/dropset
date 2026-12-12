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
#: The closed launch-line set (``[Task|Chore|Architect/Bedrock|Anthropic]``
#: or ``[Operator]``), for a writer that must leave a product bracket such
#: as ``[SDK]`` in the subject.
LAUNCH_TOKEN = re.compile(
    r"(\[(?:Task|Chore|Architect)/(?:Bedrock|Anthropic)\]|\[Operator\]) +"
)
CLAUDE_MARK = "Claude:"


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
