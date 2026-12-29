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
from collections.abc import Iterator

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


_PART_RE = re.compile(
    r"^\*\*Part estimate\*\*: \\?~(\d[\d,]*) changed lines, \\?~(\d[\d,]*) in tests\s*$"
)
_FINGERPRINT_RE = re.compile(r"^\*\*Fingerprint\*\*:")


def _unfenced(body: str) -> Iterator[str]:
    """The body's lines outside every fenced block."""
    fence = None
    for line in body.splitlines():
        match = _FENCE_RE.match(line)
        if match:
            marker = match.group(1)[0]
            if fence is None:
                fence = marker
            elif marker == fence:
                fence = None
        elif fence is None:
            yield line


def part_sizes(body: str) -> list[tuple[int, int]]:
    """``(lines, tests)`` for each ``**Part estimate**:`` line in ``body``."""
    hits = (_PART_RE.match(line) for line in _unfenced(body))
    return [(int(h[1].replace(",", "")), int(h[2].replace(",", ""))) for h in hits if h]


def check_parts(body: str) -> str | None:
    """The refusal text for a multi-part body whose sizes are not per part, or
    ``None``. One ``**Fingerprint**:`` is one part; with two or more, each
    carries ``**Part estimate**: ~<n> changed lines, ~<t> in tests`` (``t`` the
    tests' share of ``n``), and the ``**Estimate**`` line is the sum of the ``n``.
    """
    parts = sum(bool(_FINGERPRINT_RE.match(line)) for line in _unfenced(body))
    sizes = part_sizes(body)
    if parts < 2:
        return None
    if len(sizes) != parts:
        return (
            f"{parts} parts but {len(sizes)} Part estimate line(s): give each part "
            "`**Part estimate**: ~<n> changed lines, ~<t> in tests`"
        )
    if any(tests > size for size, tests in sizes):
        return "a Part estimate's tests share exceeds its own size"
    total = extract(body)[1]
    want = sum(size for size, _ in sizes)
    if total != want:
        return (
            f"the Estimate line is {'missing' if total is None else total} but "
            f"its parts sum to {want}: "
            f"write `{render(want)}`"
        )
    return None


def render(total: int | None) -> str:
    """The one line for ``total``; empty for ``None``."""
    if total is None:
        return ""
    return f"**Estimate**: \\~{total} changed lines"
