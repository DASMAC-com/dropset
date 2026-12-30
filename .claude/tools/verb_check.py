#!/usr/bin/env python3
"""The title guard: read an issue's role and substrate from its title token.

    verb_check.py --plan-word <n>
    verb_check.py --plan-word 2491        # stdout `plan anthropic`

The shell launcher's ``issue <n>`` runs this before ``claude`` starts on a
launch that opens a NEW session (a reopen keeps the session it has and reads
no title). A title's leading ``[<Verb>/<Substrate>]`` issue token names the
role and substrate ``issue <n>`` gives the issue (the grammar is in
``docs/conventions/linear-automation.md`` → "The issue token"), and every
launchable title carries one.

It prints ``<verb> <substrate>``, plus a word ``claude`` when the title is
``Claude:`` work (``issue_title.is_claude``; the launcher records it as the
launch's flag), a word ``tier=<helper|executor>`` when a Task token names its tier
(``[Task/Bedrock/Helper]``; a third part on any other verb, or an unknown
one, refuses), for a task a word ``est=<n>`` when the issue body carries its
``**Estimate**: ~<n> changed lines`` line (the launcher records it beside the
flag, and the session record stores it) and a last ``servers=<name>,<name>``
word when the body carries a ``**Servers**:`` line (the launcher copies it into
the session's record). **A body that cannot be read refuses**: dropping its
servers line would start the session without them. It refuses everything else
too, naming the fix:

==========================================  ====================================
title                                       outcome
==========================================  ====================================
a launch token                              print its ``<verb> <substrate>``
no token                                    refuse: add one (``[Task/Bedrock]``)
``[Operator]`` among the leading brackets   refuse: no agent
``[Discussion]`` among them                 refuse: reply on the issue
a bracket token that is not a launch token  refuse: fix the title
Linear unreachable, or no key               refuse: launch again once it answers
a name rather than a number                 usage error
==========================================  ====================================

**Fail-closed on an unreachable Linear**, on purpose: a new session cannot work
without Linear anyway (its boot skill reads the issue), and the fleet that
matters in an outage is the running one, which reopens from local markers.

The dispatcher (``session_dispatch.py``) imports :func:`resolve` to class an
``issue <n>`` before it admits it, so the shell and the dispatcher read one
guard.

Exit status: 0 launch, 1 refuse (one reason on stderr), 2 usage.
"""

from __future__ import annotations

import re
import sys
from typing import Callable

import issue_title
import linear_api
import mcp_server_set

_TITLE_QUERY = """
query IssueTitle($id: String!) {
  issue(id: $id) { title }
}
"""

_BODY_QUERY = """
query IssueBody($id: String!) {
  issue(id: $id) { description }
}
"""

#: The filed size line, as Linear stores it (the tilde may carry a backslash).
_ESTIMATE = re.compile(
    r"^\*\*Estimate\*\*: \\?~(\d[\d,]*) changed lines\s*$", re.MULTILINE
)

_NO_AGENT = (
    "this item has no agent; see docs/conventions/linear-automation.md"
    ' → "The issue token"'
)
_DISCUSSION = "a discussion has no agent; reply on the issue"


#: A ``[Discussion]`` mark is the operator's thread with the curator, never a
#: launch, whatever token rides beside it (``issue_title.is_discussion``).
is_discussion = issue_title.is_discussion


class VerbCheckError(Exception):
    """Linear could not answer, or the title cannot launch."""


def token(title: str) -> tuple[str, str, str] | str | None:
    """The title's launch token as ``(verb, substrate, text)``.

    ``None`` when the title carries no token, or the one-line reason to
    refuse when it leads with a bracket that is not a launch token or
    carries an ``[Operator]`` or ``[Discussion]`` mark among its leading
    brackets (the discussion's reason winning, wherever the mark sits).
    """
    if is_discussion(title):
        return _DISCUSSION
    if issue_title.has_operator(title):
        return _NO_AGENT
    found = issue_title.lead(title)
    if found is None:
        return None
    if (
        found.tier
        and not found.tier_ok
        and found.substrate in issue_title.TOKEN_SUBSTRATES
    ):
        return (
            f"the title's {found.text} carries a tier part that only a Task "
            "token takes, as `Helper` or `Executor` (`[Task/Bedrock/Helper]`)"
            " — fix the title"
        )
    if not found.is_launch:
        return f"the title leads with {found.text}, not a launch token — fix the title"
    return (found.verb, found.substrate, found.text)


def tier_of(title: str) -> str:
    """The tier part a launch title's token names (``helper`` or
    ``executor``), ``""`` when it names none."""
    found = issue_title.lead(title)
    return found.tier if found is not None and found.is_launch else ""


def issue_line(title: str) -> tuple[str, str] | str:
    """The ``(verb, substrate)`` the token names, or the reason to refuse.

    No elision: ``issue <n>`` types no role, so a title with no token has
    nothing to launch and refuses, naming the fix.
    """
    found = token(title)
    if isinstance(found, str):
        return found
    if found is None:
        return (
            "the title carries no issue token; add one, e.g. `[Task/Bedrock]`, "
            "and launch again"
        )
    return found[:2]


def fetch_title(api_key: str, identifier: str) -> str:
    """The issue's title, one GraphQL request; any failure is ``VerbCheckError``."""
    data = linear_api.post(
        api_key, _TITLE_QUERY, {"id": identifier}, error=VerbCheckError
    )
    issue = data.get("issue")
    title = issue.get("title") if isinstance(issue, dict) else None
    if not isinstance(title, str):
        raise VerbCheckError(f"no issue {identifier}")
    return title


def fetch_description(api_key: str, identifier: str) -> str:
    """The issue's body, one GraphQL request; any failure is ``VerbCheckError``."""
    data = linear_api.post(
        api_key, _BODY_QUERY, {"id": identifier}, error=VerbCheckError
    )
    issue = data.get("issue")
    body = issue.get("description") if isinstance(issue, dict) else None
    return body if isinstance(body, str) else ""


def estimate_of(body: str) -> int | None:
    """The changed-line count a body's ``**Estimate**`` line states, or
    ``None`` when it carries none."""
    match = _ESTIMATE.search(body or "")
    return int(match.group(1).replace(",", "")) if match else None


def _number(target: str) -> str | None:
    """The issue number a target names, unpadded, or ``None`` for a name."""
    number = target.lower().removeprefix("eng-")
    if not number.isascii() or not number.isdigit():
        return None
    return str(int(number))


def _title(number: str, fetch: Callable[[str, str], str]) -> tuple[str | None, str]:
    """The title, or ``None`` and the printable reason Linear did not answer."""
    try:
        api_key = linear_api.env_var("DROPSET_LINEAR_API_KEY", error=VerbCheckError)
        return fetch(api_key, f"ENG-{number}"), ""
    except VerbCheckError as exc:
        # The reason can quote a server's error body, so only printable
        # characters reach the operator's terminal.
        return None, "".join(c for c in str(exc) if c.isprintable())


def resolve_title(
    number: str, fetch: Callable[[str, str], str] = fetch_title
) -> tuple[str, str, str]:
    """``(verb, substrate, title)`` for issue ``number``'s NEW session, read
    live.

    Raises ``VerbCheckError`` with the one-line reason on any refusal — an
    unreadable title included — so a caller cannot launch on a guess.
    """
    title, why = _title(number, fetch)
    if title is None:
        raise VerbCheckError(f"title not read ({why})")
    line = issue_line(title)
    if isinstance(line, str):
        raise VerbCheckError(line)
    return (*line, title)


def resolve(
    number: str, fetch: Callable[[str, str], str] = fetch_title
) -> tuple[str, str]:
    """``(verb, substrate)`` for issue ``number``'s NEW session (see
    :func:`resolve_title`)."""
    return resolve_title(number, fetch)[:2]


def run(
    argv: list[str],
    *,
    fetch: Callable[[str, str], str] = fetch_title,
    fetch_body: Callable[[str, str], str] = fetch_description,
) -> int:
    # A shell opened before the rename matches the retired role word and calls
    # without the flag, so the plan role prints as `architect` unless asked.
    # REMOVE-ALIAS(ENG-2989)
    plan_word = "--plan-word" in argv
    argv = [a for a in argv if a != "--plan-word"]
    number = _number(argv[0]) if len(argv) == 1 else None
    if number is None:
        print("usage: verb_check.py [--plan-word] <n>", file=sys.stderr)
        return 2
    try:
        verb, substrate, title = resolve_title(number, fetch)
        # The body is read only for a launch, and a read that fails refuses:
        # dropping its `**Servers**:` line would start the session without them.
        api_key = linear_api.env_var("DROPSET_LINEAR_API_KEY", error=VerbCheckError)
        body = fetch_body(api_key, f"ENG-{number}")
    except VerbCheckError as exc:
        hint = (
            " — a new session takes its role and substrate from the title; "
            "launch again once Linear answers"
            if str(exc).startswith("title not read")
            else ""
        )
        print(f"issue: refusing ENG-{number} — {exc}{hint}", file=sys.stderr)
        return 1
    words = ["architect" if verb == "plan" and not plan_word else verb, substrate]
    if issue_title.is_claude(title):
        words.append("claude")
    if tier_of(title):
        words.append(f"tier={tier_of(title)}")
    if verb == "task":
        estimate = estimate_of(body)
        if estimate is not None:
            words.append(f"est={estimate}")
    servers = mcp_server_set.body_names(body)
    if servers:
        words.append(f"servers={','.join(servers)}")
    print(" ".join(words))
    return 0


def main() -> int:
    return run(sys.argv[1:])


if __name__ == "__main__":
    sys.exit(main())
