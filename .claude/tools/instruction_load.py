"""The instruction-load meter: how much instruction text one session loaded.

File size is a proxy. What a session pays for is what its verb loads at entry
and what each pointer then leads it to read, so the meter is one number per
session, in bytes, taken from the **main** transcript (sub-agent transcripts
are not counted in this version):

* **resident prose**, the ``ResidentLine`` entries `session_metrics.py`
  already records (the project file, invoked skill entry files, the skills
  listing);
* the result bytes of the first ``Read`` of each **bounded file**: any
  ``docs/conventions/*.md``, any markdown file under ``.claude/skills/*/``
  other than ``SKILL.md``, and any ``.claude/shared/*.md``. A later read of
  the same file adds nothing: the figure is what the session loaded, once;
* the **connected servers' share** (:func:`Tracker.observe_attachment`): each
  server tool's line in the deferred-tools listing and each server's
  instructions block, as the transcript's attachments carry them. The schemas
  of the tools loaded up front are not in the transcript, so they are not
  counted;
* the result bytes of every ``planning_doc.py`` run, and of every ``Read``
  of a file an earlier run spilled the document to with ``--out``. The
  Planning document has no bound, on read or write; its bytes are counted
  only so its growth shows in the trend.

Two side counts ride beside it, each naming the files behind it:

* a **whole read** is a ``Read`` of a bounded file with no offset or limit
  whose result is over :data:`WHOLE_READ_BYTES`;
* a **cold read** is any ``Read`` of a **cold file**, a markdown file no
  session is told to read, declared by a :data:`COLD_MARKER` comment in its
  first :data:`COLD_MARKER_LINES` lines.

The figure is reported and trended, never a gate: `session_digest.py` prints a
per-verb daily row (:func:`digest_section`) and flags a verb whose median
rises more than :data:`TREND_FLAG_RATIO` over its trailing median, and any
nonzero side count; the auditor's daily fold reads the flags as candidates
(`docs/conventions/context-economy-digest.md` → "The instruction-load meter").
"""

from __future__ import annotations

import re
import statistics
from dataclasses import dataclass, field
from pathlib import Path

# A whole read over this many bytes is the side count. Lowered only by a task
# the operator ratifies, with the trend as its evidence.
WHOLE_READ_BYTES = 8_000
# Files whose whole read is the cheapest correct one (every use needs all of
# it), so the side count skips them.
WHOLE_READ_EXEMPT = (".claude/skills/plan-session/closeout.md",)
# A verb's median more than this ratio over its trailing median is flagged.
TREND_FLAG_RATIO = 1.2
# The trailing median spans this many earlier digests, and needs this many
# points before it judges anything (the digest header's own rule).
TREND_WINDOW = 7
TREND_MIN_POINTS = 3
# The history key the per-verb medians are written under.
HISTORY_KEY = "instruction_load"
# A row with no command on record is grouped under this verb.
NO_VERB = "no verb"

COLD_MARKER = "<!-- cold-file -->"
COLD_MARKER_LINES = 5
_COLD_RE = re.compile(r"<!--\s*cold-file\b")
# A `Read` result's line prefix: right-aligned number, then a tab.
_LINE_PREFIX_RE = re.compile(r"^\s*\d+\t")

_BOUNDED_RES = (
    re.compile(r"(?:^|/)docs/conventions/[^/]+\.md$"),
    re.compile(r"(?:^|/)\.claude/skills/[^/]+/(?:.+/)?[^/]+\.md$"),
    re.compile(r"(?:^|/)\.claude/shared/[^/]+\.md$"),
)
_SKILL_ENTRY_RE = re.compile(r"(?:^|/)\.claude/skills/[^/]+/SKILL\.md$")
# A run of `planning_doc.py`: the script as a Python interpreter's argument
# (whatever wraps the interpreter, `run_quiet.py --` included) or as the
# command itself. A command that only names the file — a diff of it, its
# tests, a search for it — is not a read of the document.
_PLANNING_RUN_RE = re.compile(
    r"(?:^|[;&|]\s*|\bpython(?:3(?:\.\d+)?)?(?:\s+-\S+)*\s+)"
    r"(?:\S*/)?planning_doc\.py(?=\s|$)"
)
# `--out <path>` spills the document to a file and prints only its heading
# map; the session then reads the spill, so a `Read` of it is counted as the
# document's bytes too.
_SPILL_RE = re.compile(r"--out(?:=|\s+)(\S+)")


def is_bounded(path: str) -> bool:
    """Whether ``path`` is a bounded file. A skill's entry ``SKILL.md`` is
    resident prose already, measured as the injected entry file, so it is
    excluded; a nested one is not injected, so it is not."""
    if _SKILL_ENTRY_RE.search(path):
        return False
    return any(r.search(path) for r in _BOUNDED_RES)


def is_planning_doc_run(command: str) -> bool:
    """Whether a Bash command runs `planning_doc.py`, not merely names it."""
    return bool(_PLANNING_RUN_RE.search(command))


def _has_cold_marker(lines: list[str]) -> bool:
    return any(_COLD_RE.search(ln) for ln in lines[:COLD_MARKER_LINES])


def is_cold(path: str, result_text: str | None = None) -> bool:
    """Whether ``path`` is a cold file: its marker in the first five lines.

    The file on disk is the authority. When it is gone (a pruned worktree), a
    ``Read`` result that started at line 1 still carries those lines, so it is
    judged from them; any other result cannot tell, and reads as not cold.
    """
    if not path.endswith(".md"):
        return False
    try:
        with open(path, encoding="utf-8", errors="replace") as handle:
            head = [handle.readline() for _ in range(COLD_MARKER_LINES)]
        return _has_cold_marker(head)
    except OSError:
        pass
    if not result_text:
        return False
    lines = result_text.splitlines()[:COLD_MARKER_LINES]
    if not lines or not re.match(r"^\s*1\t", lines[0]):
        return False
    return _has_cold_marker([_LINE_PREFIX_RE.sub("", ln) for ln in lines])


def _short(path: str) -> str:
    """A path as the report names it: from its repo-rooted segment on."""
    for anchor in ("docs/conventions/", ".claude/skills/", ".claude/shared/"):
        at = path.find(anchor)
        if at >= 0:
            return path[at:]
    return Path(path).name


@dataclass
class InstructionLoad:
    """One session's figure and its two side counts."""

    resident_bytes: int = 0
    bounded_read_bytes: int = 0
    planning_doc_bytes: int = 0
    # The connected servers' share, and how many servers it came from.
    server_bytes: int = 0
    servers: int = 0
    whole_reads: list[str] = field(default_factory=list)
    cold_reads: list[str] = field(default_factory=list)

    @property
    def bytes(self) -> int:
        return (
            self.resident_bytes
            + self.bounded_read_bytes
            + self.planning_doc_bytes
            + self.server_bytes
        )

    def to_dict(self) -> dict:
        return {
            "bytes": self.bytes,
            "resident_bytes": self.resident_bytes,
            "bounded_read_bytes": self.bounded_read_bytes,
            "planning_doc_bytes": self.planning_doc_bytes,
            "server_bytes": self.server_bytes,
            "servers": self.servers,
            "whole_reads": len(self.whole_reads),
            "whole_read_files": sorted(set(self.whole_reads)),
            "cold_reads": len(self.cold_reads),
            "cold_read_files": sorted(set(self.cold_reads)),
        }

    def kilobytes(self) -> str:
        """The figure in KB, the unit the brief's instructions line uses."""
        return f"{self.bytes / 1_000:.1f} KB"

    def summary(self) -> str:
        """The figure, then the servers' share and each nonzero side count
        with the files behind it: the digest's per-session row."""
        text = human_bytes(self.bytes)
        sides = []
        if self.servers:
            sides.append(
                f"servers {human_bytes(self.server_bytes)}, {self.servers} connected"
            )
        for label, files in (
            ("whole read", self.whole_reads),
            ("cold read", self.cold_reads),
        ):
            if files:
                names = ", ".join(sorted(set(files)))
                sides.append(f"{len(files)} {label}(s): {names}")
        return text + (f" ({'; '.join(sides)})" if sides else "")


def human_bytes(n: float) -> str:
    if n >= 1_000_000:
        return f"{n / 1_000_000:.1f} MB"
    if n >= 1_000:
        return f"{n / 1_000:.1f} KB"
    return f"{int(n)} B"


@dataclass
class _Pending:
    kind: str  # "read" or "planning"
    path: str = ""
    whole: bool = False


class Tracker:
    """Fed every main-transcript tool call and result, in order."""

    def __init__(self) -> None:
        self._pending: dict[str, _Pending] = {}
        self._seen_results: set[str] = set()
        # The `--out` paths of earlier `planning_doc.py` runs, as typed
        # (relative or absolute).
        self._spills: set[str] = set()
        # The bounded files already counted, by repo-rooted path.
        self._counted: set[str] = set()
        self._servers: set[str] = set()
        self.load = InstructionLoad()

    def observe_attachment(self, attachment: dict) -> None:
        """Add a connected server's share: each server tool's line in a
        deferred-tools delta (a name under ``mcp__<server>__``, plus its
        newline) and each block of an instructions delta. A server counts as
        connected once any of its tools or its instructions arrive."""
        kind = attachment.get("type")
        if kind == "deferred_tools_delta":
            # Each line is judged on its own name, its first word, so a name
            # with no line (a wire-hidden tool) never shifts the rest.
            lines = attachment.get("addedLines")
            for line in lines if isinstance(lines, list) else []:
                if not isinstance(line, str) or not line.strip():
                    continue
                server = _server_of(line.split(None, 1)[0])
                if server:
                    self._servers.add(server)
                    self.load.server_bytes += len(line.encode("utf-8")) + 1
        elif kind == "mcp_instructions_delta":
            names = attachment.get("addedNames")
            for name in names if isinstance(names, list) else []:
                if isinstance(name, str) and name:
                    self._servers.add(name)
            blocks = attachment.get("addedBlocks")
            for block in blocks if isinstance(blocks, list) else []:
                if isinstance(block, str):
                    self.load.server_bytes += len(block.encode("utf-8"))

    def _is_spill(self, path: str) -> bool:
        return any(
            path == spill or path.endswith("/" + spill.lstrip("/"))
            for spill in self._spills
        )

    def observe_tool_use(self, tool_use_id: str, name: str, input_obj) -> None:
        if not isinstance(input_obj, dict) or tool_use_id in self._seen_results:
            return
        if name == "Read":
            path = input_obj.get("file_path")
            if isinstance(path, str) and path:
                whole = (
                    input_obj.get("offset") is None and input_obj.get("limit") is None
                )
                self._pending[tool_use_id] = _Pending("read", path, whole)
        elif name == "Bash":
            command = input_obj.get("command")
            if isinstance(command, str) and is_planning_doc_run(command):
                self._pending[tool_use_id] = _Pending("planning")
                spill = _SPILL_RE.search(command)
                if spill:
                    self._spills.add(spill.group(1).strip("'\"").removeprefix("./"))

    def observe_tool_result(self, tool_use_id: str, byte_len: int, text) -> None:
        call = self._pending.pop(tool_use_id, None)
        if call is None:
            return
        self._seen_results.add(tool_use_id)
        if call.kind == "planning":
            self.load.planning_doc_bytes += byte_len
            return
        if self._is_spill(call.path):
            self.load.planning_doc_bytes += byte_len
            return
        short = _short(call.path)
        if is_bounded(call.path):
            if short not in self._counted:
                self._counted.add(short)
                self.load.bounded_read_bytes += byte_len
            if (
                call.whole
                and byte_len > WHOLE_READ_BYTES
                and not str(call.path).endswith(WHOLE_READ_EXEMPT)
            ):
                self.load.whole_reads.append(short)
        if is_cold(call.path, text if isinstance(text, str) else None):
            self.load.cold_reads.append(short)

    def finish(self, resident_bytes: int) -> InstructionLoad:
        self.load.resident_bytes = resident_bytes
        self.load.servers = len(self._servers)
        return self.load


def _server_of(tool_name: str) -> str | None:
    """The server a ``mcp__<server>__<tool>`` name belongs to, else ``None``."""
    if not tool_name.startswith("mcp__"):
        return None
    server, sep, _ = tool_name[len("mcp__") :].partition("__")
    return server if sep and server else None


def result_text(content) -> str | None:
    """A tool result's text: a string, or the first text block of a list."""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        for item in content:
            if isinstance(item, dict) and isinstance(item.get("text"), str):
                return item["text"]
    return None


# --------------------------------------------------------------------------- #
# The digest's per-verb row.
# --------------------------------------------------------------------------- #


def verb_medians(rows: list[tuple[str, dict]]) -> dict[str, float]:
    """``(verb, load dict)`` pairs → each verb's median figure, the numbers
    the digest writes to its history under :data:`HISTORY_KEY`."""
    by_verb: dict[str, list[int]] = {}
    for verb, load in rows:
        by_verb.setdefault(verb or NO_VERB, []).append(int(load["bytes"]))
    return {v: float(statistics.median(b)) for v, b in sorted(by_verb.items())}


def digest_section(
    rows: list[tuple[str, str, dict]], history: list[dict]
) -> tuple[list[str], list[str]]:
    """The digest's instruction-load lines and their flags.

    ``rows`` holds one ``(verb, session label, load dict)`` per session in the
    window; ``history`` is the earlier digests' entries, oldest first. Each verb
    gets one row: sessions, median, maximum, and the trailing median over the
    last :data:`TREND_WINDOW` digests that recorded that verb. A verb whose
    median is more than :data:`TREND_FLAG_RATIO` over its trailing one is
    flagged, as is every session with a nonzero side count, naming its files;
    a day with no change flags nothing.
    """
    flags: list[str] = []
    if not rows:
        return ["No session in the window."], flags
    by_verb: dict[str, list[int]] = {}
    for verb, _, load in rows:
        by_verb.setdefault(verb or NO_VERB, []).append(int(load["bytes"]))
    lines = [
        "| Verb | Sessions | Median | Max | Trailing median |",
        "| ---- | -------- | ------ | --- | --------------- |",
    ]
    for verb in sorted(by_verb):
        loads = by_verb[verb]
        median = float(statistics.median(loads))
        points = [
            float(e[HISTORY_KEY][verb])
            for e in history
            if isinstance(e.get(HISTORY_KEY), dict)
            and isinstance(e[HISTORY_KEY].get(verb), (int, float))
        ][-TREND_WINDOW:]
        if len(points) < TREND_MIN_POINTS:
            trailing = f"n/a ({len(points)} earlier digest(s))"
        else:
            base = float(statistics.median(points))
            trailing = human_bytes(base)
            if base > 0 and median > TREND_FLAG_RATIO * base:
                trailing += " FLAGGED"
                flags.append(
                    f"instruction load: `{verb}` median {human_bytes(median)} is "
                    f"over {TREND_FLAG_RATIO:g}x its trailing {human_bytes(base)}"
                )
        lines.append(
            f"| `{verb}` | {len(loads)} | {human_bytes(median)} | "
            f"{human_bytes(max(loads))} | {trailing} |"
        )
    for verb, label, load in rows:
        for key, noun in (("whole_read_files", "whole"), ("cold_read_files", "cold")):
            files = load.get(key) or []
            if files:
                flags.append(
                    f"instruction load: `{verb or NO_VERB}` (`{label}`) {noun} "
                    f"read of {', '.join(f'`{f}`' for f in files)}"
                )
    return lines, flags
