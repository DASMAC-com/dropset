"""Where a session's bootstrap ends: its first file edit, board write or
question to the operator, whichever comes first.

The session record (`session_metrics.py`, the digest's JSON) stores the
bootstrap's cost, turns and the prefix after it; this module is only the
boundary rule, one call per tool use, with no state. The bootstrap's own
board move (`init_pr_bootstrap.py`'s In Progress write) is a Python tool
run, never one of the markers below, so it does not end it.
"""

from __future__ import annotations

import re

MARK_EDIT = "edit"
MARK_BOARD = "board"
MARK_QUESTION = "question"

EDIT_TOOLS = frozenset({"Edit", "Write", "NotebookEdit", "MultiEdit"})
QUESTION_TOOL = "AskUserQuestion"

# A Linear MCP write, whichever server name carries it (the hosted connector
# and the locally configured one differ).
_MCP_BOARD_WRITE = re.compile(r"^mcp__\S*linear\S*__(?:save|create|delete)_", re.I)
# The committed board writers a Bash call reaches: the zero-echo append, tick
# and create, the batch's writing subcommands (never its `list` / `view` /
# `read`, nor a mere mention of the file), and the patch tool.
_BOARD_COMMAND = re.compile(
    r"(?:^|[\s;&|/])(?:linear_issue\.py\s+(?:append|tick|create)\b"
    r"|board_batch\.py\s+(?:fields|priorities|state|edges|inherit|aged)\b"
    r"|linear_patch\.py\s+patch\b)"
)


def marker(name: str, tool_input) -> str | None:
    """The marker one tool use is, or ``None`` when it is none of the three."""
    if name in EDIT_TOOLS:
        return MARK_EDIT
    if name == QUESTION_TOOL:
        return MARK_QUESTION
    if _MCP_BOARD_WRITE.match(name):
        return MARK_BOARD
    if name == "Bash" and isinstance(tool_input, dict):
        command = tool_input.get("command")
        if isinstance(command, str) and _BOARD_COMMAND.search(command):
            return MARK_BOARD
    return None
