#!/usr/bin/env python3
"""Integrity asks per session, for the daily digest's ``## Operator asks``.

The review skill's integrity scan hands the operator one question per kind of
hit (``review_tier.integrity_ask``). An **ask** is an ``AskUserQuestion`` tool
call :func:`ask_kind` reads as one: the tool-made header
(:data:`review_tier.INTEGRITY_HEADER`) with the kind's tag opening the
question, or a reworded ask that names the integrity check and one kind;
nothing else the operator is asked is read, counted or reported. Only the main
transcript is scanned (the review tools run in the main loop). Asks made before
the header existed are not back-filled, and a wording past both forms drops out
silently, so the header and tag live in ``review_tier`` and the test fixture
pins them; the digest's flagged line reports a hit run with no matched ask.

Each ask is keyed by its tool-use id, so a resumed session's replay counts it
once. The record carries the day, issue, PR, kind, the **shapes** (kind plus
the text the pattern matched, literals blanked, made by :func:`shape_slug`,
never by a model) with their line counts, the files, the option chosen and any
note typed. The hits come from the ``review_diff.py`` verdict that precedes the
ask in the same transcript; the verdict lists a capped number, so the rest are
counted as ``unlisted``.

A shape is a **lever** at or past ``asks.lever_asks`` asks over
``asks.lever_prs`` PRs within the last ``asks.lever_digests`` digests. The
seven-digest figures come from the digest history file; there is no store of
this module's own. Nothing here switches a shape off.

Stdlib only; tests live in ``tests/test_operator_asks.py``.
"""

from __future__ import annotations

import json
import re
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

import review_tier
import session_metrics as sm

REMOVAL_KINDS = ("test-removed", "assertion-removed")
FINGERPRINT_DOMAIN = "ask"
# Normalized answers, in the option order `review_tier.INTEGRITY_OPTIONS` fixes.
ANSWER_KEYS = ("restore", "keep-justified", "keep-other", "leave-open")
OTHER = "other"
MAX_NOTE = 160
MAX_SLUG_WORDS = 2
MAX_FILES = 6

_TAG_RE = review_tier.INTEGRITY_TAG_RE  # the tag's own format, never retyped here
_STRING_RE = re.compile(r'"[^"]*"|\'[^\']*\'|`[^`]*`')
_NUMBER_RE = re.compile(r"\b\d+(?:\.\d+)?\b")
_CHAIN_RE = re.compile(r"[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)*")
_PR_RE = re.compile(r"/pull/(\d+)")
_ANSWER_RE = re.compile(r'"((?:[^"\\]|\\.)*)"="((?:[^"\\]|\\.)*)"')
_NOTES_RE = re.compile(r"user notes:\s*(.*?)(?=\s*(?:\"[^\"]*\"=\"|$))", re.S)


@dataclass(frozen=True)
class Ask:
    stamp: str
    use_id: str
    issue: str
    pr: str
    kind: str
    # (slug, changed-line count) per shape, ranked by count.
    shapes: tuple = ()
    # Hits the verdict counted but did not list.
    unlisted: int = 0
    files: tuple = ()
    answer: str = OTHER
    note: str = ""

    @property
    def day(self) -> str:
        return self.stamp[:10]

    def record(self) -> dict:
        """The JSON form the digest history keeps."""
        return {
            "day": self.day,
            "use_id": self.use_id,
            "issue": self.issue,
            "pr": self.pr,
            "kind": self.kind,
            "shapes": [list(s) for s in self.shapes],
            "unlisted": self.unlisted,
            "files": list(self.files),
            "answer": self.answer,
            "note": self.note,
        }


@dataclass
class Scan:
    asks: list = field(default_factory=list)
    # (stamp, kinds) per verdict with hits and no ask for some kind.
    unmatched: list = field(default_factory=list)


def shape_slug(hit: dict) -> str:
    """The shape of one hit, ``<kind>:<words>``, without a model.

    The words are the first :data:`MAX_SLUG_WORDS` identifiers from where the
    kind's pattern matched, string contents and bare numbers blanked and a
    dotted chain cut to its last segment. A removal kind is ``whole-file`` or
    ``in-place``.
    """
    kind = hit.get("kind") or "unknown"
    if kind in REMOVAL_KINDS:
        return f"{kind}:{'whole-file' if hit.get('whole_file') else 'in-place'}"
    text = review_tier.matched_tail(kind, hit.get("text") or "")
    text = _NUMBER_RE.sub("", _STRING_RE.sub('""', text))
    words = []
    for chain in _CHAIN_RE.findall(text):
        word = re.sub(r"[^a-z0-9]+", "-", chain.rsplit(".", 1)[-1].lower()).strip("-")
        if word:
            words.append(word)
    return f"{kind}:{'-'.join(words[:MAX_SLUG_WORDS]) or 'other'}"


def fingerprint(kind: str, slug: str) -> str:
    """``ask:<kind>:<words>`` for a slug already carrying its kind."""
    return (
        f"{FINGERPRINT_DOMAIN}:{slug}"
        if slug.startswith(f"{kind}:")
        else (f"{FINGERPRINT_DOMAIN}:{kind}:{slug}")
    )


def _result_text(part: dict) -> str:
    content = part.get("content")
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(
            c["text"]
            for c in content
            if isinstance(c, dict) and isinstance(c.get("text"), str)
        )
    return ""


def _verdict(text: str) -> dict | None:
    """The ``integrity`` object of a ``review_diff.py`` verdict in ``text``."""
    if '"by_kind"' not in text:
        return None
    start = text.find("{")
    while start >= 0:
        try:
            obj, _ = json.JSONDecoder().raw_decode(text, start)
        except ValueError:
            start = text.find("{", start + 1)
            continue
        integrity = obj.get("integrity") if isinstance(obj, dict) else None
        if isinstance(integrity, dict) and "by_kind" in integrity:
            return integrity
        start = text.find("{", start + 1)
    return None


def _shapes(kind: str, integrity: dict | None) -> tuple[tuple, int, tuple]:
    """``(shapes, unlisted, files)`` of one kind from the verdict's hits."""
    if not integrity:
        return (), 0, ()
    hits = [h for h in integrity.get("hits") or [] if h.get("kind") == kind]
    counts = Counter(shape_slug(h) for h in hits)
    total = (integrity.get("by_kind") or {}).get(kind, len(hits))
    shapes = tuple(sorted(counts.items(), key=lambda kv: (-kv[1], kv[0])))
    files = tuple(sorted({h["path"] for h in hits if h.get("path")}))[:MAX_FILES]
    return shapes, max(total - len(hits), 0), files


def _answer(question: str, labels: list[str], text: str, structured) -> tuple[str, str]:
    """``(normalized answer, note)`` from a tool result."""
    chosen, note = None, ""
    if isinstance(structured, dict) and isinstance(structured.get("answers"), dict):
        chosen = structured["answers"].get(question)
        notes = (structured.get("annotations") or {}).get(question) or {}
        note = notes.get("notes") or "" if isinstance(notes, dict) else ""
    if chosen is None:
        for q, a in _ANSWER_RE.findall(text):
            if q == question:
                chosen = a
        found = _NOTES_RE.search(text)
        note = found.group(1).split("You can now continue")[0].strip() if found else ""
    if chosen is None:
        return OTHER, ""
    if chosen in labels:
        return ANSWER_KEYS[labels.index(chosen)], " ".join(note.split())[:MAX_NOTE]
    # A typed answer: the text is the note.
    return OTHER, " ".join((note or chosen).split())[:MAX_NOTE]


_INTEGRITY_WORD_RE = re.compile(r"integrity", re.IGNORECASE)


def ask_kind(question: dict) -> str | None:
    """The integrity kind one ``AskUserQuestion`` entry asks about, or ``None``.

    The current wording is the tool-made one: header ``Integrity`` and a
    question opening ``[integrity:<kind>]``. A session sometimes rewrites the
    ask in its own words (no tag, a header of its own), which the tag match
    alone drops from the digest. Such an ask is still one when its header or
    its text names the integrity check and the text names one kind, in the
    kind's own spelling (``test-skipped``) or as its plain word
    (``suppression``). A question naming none, or several, is no ask.
    """
    text = question.get("question") or ""
    header = question.get("header") or ""
    tag = _TAG_RE.match(text)
    if tag and header == review_tier.INTEGRITY_HEADER:
        return tag.group(1) if tag.group(1) in review_tier.INTEGRITY_KINDS else None
    # The stable marker, wherever the reworded ask carries it.
    mark = review_tier.INTEGRITY_MARK_RE.search(text) or (
        review_tier.INTEGRITY_MARK_RE.search(header)
    )
    if mark and mark.group(1) in review_tier.INTEGRITY_KINDS:
        return mark.group(1)
    if not (
        tag or _INTEGRITY_WORD_RE.search(header) or _INTEGRITY_WORD_RE.search(text)
    ):
        return None
    lowered = text.lower()
    found = [
        k
        for k in review_tier.INTEGRITY_KINDS
        if re.search(rf"(?<![\w-]){re.escape(k)}(?![\w-])", lowered)
        or (k == "suppression" and "suppression" in lowered)
    ]
    if len(found) == 1:
        return found[0]
    if tag and tag.group(1) in review_tier.INTEGRITY_KINDS:
        return tag.group(1)
    return None


def scan_records(
    records,
    since: str | None = None,
    until: str | None = None,
    issue: str = "",
) -> Scan:
    """The integrity asks in one transcript's records, asked in
    ``[since, until)``."""
    labels = [label for label, _ in review_tier.INTEGRITY_OPTIONS]
    pending: dict[str, list[dict]] = {}
    seen: set[str] = set()
    out = Scan()
    verdict: dict | None = None
    verdict_stamp = ""
    asked: set[str] = set()
    pr = ""

    def close_verdict() -> None:
        if verdict and verdict_stamp:
            missed = [k for k in verdict.get("by_kind") or {} if k not in asked]
            if (
                missed
                and (not since or verdict_stamp >= since)
                and (not until or verdict_stamp < until)
            ):
                out.unmatched.append((verdict_stamp, tuple(missed)))

    for rec in records:
        if not isinstance(rec, dict):
            continue
        content = (rec.get("message") or {}).get("content")
        if not isinstance(content, list):
            continue
        stamp = sm.utc_stamp(rec.get("timestamp")) or ""
        if rec.get("type") == "assistant":
            for part in content:
                if not (
                    isinstance(part, dict)
                    and part.get("type") == "tool_use"
                    and part.get("name") == "AskUserQuestion"
                    and part.get("id")
                ):
                    continue
                # One call can carry several questions: each is its own ask.
                for n, q in enumerate((part.get("input") or {}).get("questions") or []):
                    kind = ask_kind(q)
                    if not kind:
                        continue
                    pending.setdefault(part["id"], []).append(
                        {
                            "key": part["id"] if n == 0 else f"{part['id']}#{n}",
                            "stamp": stamp,
                            "kind": kind,
                            "question": q["question"],
                            "integrity": verdict,
                            "pr": pr,
                        }
                    )
                    asked.add(kind)
            continue
        if rec.get("type") != "user":
            continue
        for part in content:
            if not (isinstance(part, dict) and part.get("type") == "tool_result"):
                continue
            text = _result_text(part)
            use_id = part.get("tool_use_id")
            entries = pending.pop(use_id, None)
            if entries is not None:
                if use_id in seen or part.get("is_error") is True:
                    # A replay, or a rejected call that was never answered.
                    continue
                seen.add(use_id)
                for ask in entries:
                    if (since and ask["stamp"] < since) or (
                        until and ask["stamp"] >= until
                    ):
                        continue
                    answer, note = _answer(
                        ask["question"], labels, text, rec.get("toolUseResult")
                    )
                    shapes, unlisted, files = _shapes(ask["kind"], ask["integrity"])
                    out.asks.append(
                        Ask(
                            stamp=ask["stamp"],
                            use_id=ask["key"],
                            issue=issue,
                            pr=ask["pr"],
                            kind=ask["kind"],
                            shapes=shapes,
                            unlisted=unlisted,
                            files=files,
                            answer=answer,
                            note=note,
                        )
                    )
                continue
            # A session works one PR: the first one named is its own, so a
            # later result that mentions another does not relabel its asks.
            found = _PR_RE.findall(text)
            if found and not pr:
                pr = found[0]
            integrity = _verdict(text)
            if integrity is not None:
                close_verdict()
                # `asked` carries over: a re-run verdict after the ask was put
                # is no drift.
                verdict, verdict_stamp = integrity, stamp
    close_verdict()
    return out


def scan(
    path: Path,
    since: str | None = None,
    until: str | None = None,
    issue: str = "",
) -> Scan:
    def records():
        for line in sm._read_lines(path):
            try:
                yield json.loads(line)
            except ValueError:
                continue

    return scan_records(records(), since, until, issue)


# --------------------------------------------------------------------------- #
# The digest section.
# --------------------------------------------------------------------------- #


@dataclass(frozen=True)
class Thresholds:
    asks: int = 3
    prs: int = 2
    digests: int = 7


def thresholds_from_config() -> Thresholds:
    """The lever thresholds the dev config's ``[asks]`` table sets; the
    manifest default for any key the reader cannot give."""
    import dev_config

    def read(get) -> int | None:
        try:
            value = get()
        except Exception:  # an unreadable config falls back to the default
            return None
        ok = isinstance(value, int) and not isinstance(value, bool) and value > 0
        return value if ok else None

    # One literal call per key: the manifest check finds a read by its text.
    found = {
        "asks": read(lambda: dev_config.get("asks.lever_asks")),
        "prs": read(lambda: dev_config.get("asks.lever_prs")),
        "digests": read(lambda: dev_config.get("asks.lever_digests")),
    }
    return Thresholds(**{k: v for k, v in found.items() if v is not None})


def _unique(rows: list[dict]) -> list[dict]:
    seen: set[str] = set()
    out = []
    for row in rows:
        key = row.get("use_id") or ""
        if key and key in seen:
            continue
        seen.add(key)
        out.append(row)
    return out


def _by_shape(rows: list[dict]) -> dict[str, list[dict]]:
    grouped: dict[str, list[dict]] = {}
    for row in rows:
        for slug, _ in row.get("shapes") or []:
            grouped.setdefault(slug, []).append(row)
    return grouped


def _is_lever(rows: list[dict], t: Thresholds) -> bool:
    return (
        len(rows) >= t.asks
        and len({r.get("pr") or r.get("issue") for r in rows}) >= t.prs
    )


def _shape_line(slug: str, rows: list[dict], t: Thresholds) -> str:
    prs = sorted({f"#{r['pr']}" for r in rows if r.get("pr")})
    answers = Counter(r.get("answer", OTHER) for r in rows)
    ranked = ", ".join(f"{a} {n}" for a, n in answers.most_common())
    kind = slug.split(":", 1)[0]
    line = (
        f"- `{fingerprint(kind, slug)}` — {len(rows)} ask(s), "
        f"{len(prs)} PR(s) ({', '.join(prs) or 'none recorded'}): {ranked}"
    )
    restored = sorted({f"#{r['pr']}" for r in rows if r.get("answer") == "restore"})
    if restored:
        line += f"; restored in {', '.join(restored)}"
    # The days of its asks: the fold compares them with a cancel date.
    days = Counter(r.get("day") or "?" for r in rows)
    line += "; days " + ", ".join(f"{d}×{n}" for d, n in sorted(days.items()))
    if _is_lever(rows, t):
        line += " — **lever**"
    return line


def _ranked(rows: list[dict]) -> list[tuple[str, list[dict]]]:
    return sorted(
        _by_shape(rows).items(),
        key=lambda kv: (
            -len(kv[1]),
            -len({r.get("pr") for r in kv[1]}),
            kv[0],
        ),
    )


def digest_section(
    window: list[dict],
    history: list[list[dict]],
    unmatched: list[tuple[str, tuple]],
    thresholds: Thresholds = Thresholds(),
) -> tuple[list[str], list[str]]:
    """The ``## Operator asks`` body and its flagged lines.

    ``window`` is the day's ask records, ``history`` the earlier digests' lists
    oldest first, ``unmatched`` the ``(stamp, kinds)`` of hit runs with no ask.
    """
    window = _unique(window)
    flags = [
        f"{stamp}: integrity hits ({', '.join(kinds)}) with no matched ask — "
        "the ask wording may have drifted"
        for stamp, kinds in unmatched
    ]
    if not window and not any(history):
        return [
            f"No integrity ask in the window{'; ' + str(len(flags)) + ' hit run(s) unmatched' if flags else ''}."
        ], flags
    span = _unique(
        [r for day in history[-(thresholds.digests - 1) :] for r in day] + window
        if thresholds.digests > 1
        else window
    )
    kinds = Counter(r["kind"] for r in window)
    lines = [
        f"{len(window)} integrity ask(s) in the window, "
        f"{len(span)} over the last {thresholds.digests} digest(s).",
        "- Per kind (window): "
        + (", ".join(f"`{k}` {n}" for k, n in kinds.most_common()) or "none"),
    ]
    unlisted = sum(r.get("unlisted", 0) for r in window)
    if unlisted:
        lines.append(f"- {unlisted} hit(s) past the verdict's listing are unlisted.")
    for title, rows in (
        ("window", window),
        (f"last {thresholds.digests} digests", span),
    ):
        ranked = _ranked(rows)
        lines += ["", f"Shapes, {title}:"]
        lines += [_shape_line(slug, group, thresholds) for slug, group in ranked] or [
            "- none ranked"
        ]
    return lines, flags
