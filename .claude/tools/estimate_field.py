#!/usr/bin/env python3
"""The ``**Estimate**: ~<n> changed lines`` field, parsed and summed.

``linear-filing.md`` → "The Estimate field": one line on every filed task, its
expected size. A body assembled from several parts (a trim batch, a merge)
carries one line, the sum of its parts', as ``grows_field`` does for
``**Grows**:``. The stored form escapes the tilde (``\\~``), which Linear
writes on a round trip; both forms parse, and the line is rendered escaped.
"""

from __future__ import annotations

import re

_FENCE_RE = re.compile(r"^\s*(`{3,}|~{3,})")
_LINE_RE = re.compile(r"^\*\*Estimate\*\*: \\?~([\d,]+) changed lines\s*$")


def extract(body: str) -> tuple[str, int | None, list[str]]:
    """Split ``body`` into (body without its Estimate lines, their summed
    lines or ``None`` when it had none, the raw lines as stored).

    Fenced lines stay, and so does a malformed line (the filing check owns
    refusing it): neither is summed.
    """
    kept: list[str] = []
    raw: list[str] = []
    total: int | None = None
    fence: str | None = None
    for line in body.splitlines():
        match = _FENCE_RE.match(line)
        if match:
            marker = match.group(1)[0]
            if fence is None:
                fence = marker
            elif marker == fence:
                fence = None
        elif fence is None:
            hit = _LINE_RE.match(line)
            if hit:
                total = (total or 0) + int(hit.group(1).replace(",", ""))
                raw.append(line)
                continue
        kept.append(line)
    return "\n".join(kept).rstrip(), total, raw


def render(total: int | None) -> str:
    """The one line for ``total``; empty for ``None``."""
    if total is None:
        return ""
    return f"**Estimate**: \\~{total} changed lines"
