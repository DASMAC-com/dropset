#!/usr/bin/env python3
"""PostToolUse hook: report a size-capped file's headroom right after an edit.

A session that grows a capped file (a skill entry file, `CLAUDE.md`, a bounded
convention doc) otherwise learns of the cap from a lint failure, a held push
and a re-rebase. After an `Edit` / `Write` / `MultiEdit` this hook asks
`skill_size.py --path <file>` for the file's line (bytes, limit, room, a warning
past the watch mark; a pointer-budget line for a cited doc) and hands it back to the model as additional
context. A file no cap measures prints nothing.

It reads the PostToolUse payload as JSON on stdin and never blocks: it fails
*open* on an unparseable payload, a missing file or any internal error, since
this is advice, not a gate.
"""

import json
import os
import subprocess
import sys

EDIT_TOOLS = {"Edit", "Write", "MultiEdit"}


def _checkout_of(path):
    """The checkout holding ``path`` (the nearest ancestor with the size tool),
    so a worktree edit is measured by its own tree even when the hook is wired
    by the base checkout's path. ``None`` when no ancestor has it."""
    here = os.path.dirname(os.path.abspath(path))
    while True:
        if os.path.isfile(os.path.join(here, ".claude", "tools", "skill_size.py")):
            return here
        parent = os.path.dirname(here)
        if parent == here:
            return None
        here = parent


def headroom(payload):
    """The one-line headroom for the edited file, or ``""`` when none applies."""
    if not isinstance(payload, dict) or payload.get("tool_name") not in EDIT_TOOLS:
        return ""
    if payload.get("hook_event_name", "PostToolUse") != "PostToolUse":
        # Before the edit the size is stale; a leftover wiring stays silent.
        return ""
    tool_input = payload.get("tool_input") or {}
    path = tool_input.get("file_path") if isinstance(tool_input, dict) else None
    if not isinstance(path, str) or not path.endswith(".md"):
        # Every capped subject is a markdown file; skip the subprocess otherwise.
        return ""
    root = _checkout_of(path)
    if root is None:
        return ""
    try:
        result = subprocess.run(
            [
                sys.executable,
                os.path.join(root, ".claude", "tools", "skill_size.py"),
                "--root",
                root,
                "--path=" + path,
            ],
            capture_output=True,
            text=True,
            timeout=20,
            check=False,
        )
    except Exception:
        return ""
    return result.stdout.strip() if result.returncode == 0 else ""


def _self_test():
    failures = []
    for payload in (
        {"tool_name": "Bash", "tool_input": {"command": "ls"}},
        {"tool_name": "Edit", "tool_input": {"file_path": "/x/y.rs"}},
        {"tool_name": "Edit", "tool_input": {}},
        ["not", "a", "dict"],
    ):
        if headroom(payload):
            failures.append("  unexpected output for %r" % (payload,))
    if failures:
        sys.stderr.write("self-test FAILED:\n" + "\n".join(failures) + "\n")
        return 1
    sys.stdout.write("self-test OK (4 cases)\n")
    return 0


def main(argv):
    if "--self-test" in argv:
        return _self_test()
    try:
        payload = json.loads(sys.stdin.read())
        line = headroom(payload)
    except Exception:
        return 0
    if line:
        sys.stdout.write(
            json.dumps(
                {
                    "hookSpecificOutput": {
                        "hookEventName": "PostToolUse",
                        "additionalContext": line,
                    }
                }
            )
            + "\n"
        )
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
