#!/usr/bin/env python3
"""Run the daily roles' cycle check on the busy path, not only at idle points.

The scheduler and the curator cycle when `plan_cycle.py check` reads `due`, and
the skills ran that check only at an idle point. A curator that went batch to
batch all day reached none, so the check never ran and the harness compacted
the session instead. A hook cannot be skipped by a session that never idles:

* **`PostToolUse`** (every tool) and **`UserPromptSubmit`** (every operator
  turn and arriving message) run `plan_cycle.nudge`, which hands the model the
  busy-path cycle line once per crossing, so every batch ask and filing after
  the crossing comes after the line.
* **`SessionStart`** with `source: compact` hands the model the compaction
  defect line: a cycling verb that compacted says so to the operator in the
  same turn, since the check then reads the shrunken prefix and cannot show
  the missed cycle.

It acts only when `$DS_DAILY_KIND` names a cycling kind (`plan`, `curate`),
which the launchers set, so it is a no-op in every other session. It fails
open: any error writes nothing and exits 0, so it never wedges a session.

Run the built-in cases with `--self-test` (no stdin needed).
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))

ADVISED_EVENTS = ("PostToolUse", "UserPromptSubmit")


def evaluate(payload: dict, env, nudge=None) -> tuple[str, str] | None:
    """``(event, line)`` to hand the model, or ``None`` to write nothing."""
    import plan_cycle as pc

    kind = env.get(pc.KIND_ENV)
    if kind not in pc.CYCLING_KINDS:
        return None
    event = payload.get("hook_event_name")
    if event == "SessionStart":
        if payload.get("source") != "compact":
            return None
        return event, pc.COMPACTED.format(kind=kind)
    if event not in ADVISED_EVENTS:
        return None
    if nudge is None:
        nudge = pc.nudge
    line = nudge(pc.default_repo(), pc.rs.launch_date(), kind)
    return (event, line) if line else None


def render(result: tuple[str, str] | None) -> str:
    if result is None:
        return ""
    event, line = result
    output = {"hookSpecificOutput": {"hookEventName": event, "additionalContext": line}}
    return json.dumps(output) + "\n"


def _self_test() -> int:
    due = lambda repo, date, kind: "cycle due"  # noqa: E731
    calm = lambda repo, date, kind: None  # noqa: E731
    cases = [
        ({}, {"hook_event_name": "PostToolUse"}, due, None),
        ({"DS_DAILY_KIND": "analyze"}, {"hook_event_name": "PostToolUse"}, due, None),
        ({"DS_DAILY_KIND": "curate"}, {"hook_event_name": "PostToolUse"}, calm, None),
        ({"DS_DAILY_KIND": "curate"}, {"hook_event_name": "Stop"}, due, None),
        (
            {"DS_DAILY_KIND": "plan"},
            {"hook_event_name": "SessionStart", "source": "resume"},
            due,
            None,
        ),
        (
            {"DS_DAILY_KIND": "curate"},
            {"hook_event_name": "UserPromptSubmit"},
            due,
            "UserPromptSubmit",
        ),
        (
            {"DS_DAILY_KIND": "plan"},
            {"hook_event_name": "SessionStart", "source": "compact"},
            calm,
            "SessionStart",
        ),
    ]
    failures = []
    for n, (env, payload, nudge, want) in enumerate(cases):
        got = evaluate(payload, env, nudge)
        if (got[0] if got else None) != want:
            failures.append(f"  case {n}: wanted {want}, got {got}")
    if failures:
        sys.stderr.write("self-test FAILED:\n" + "\n".join(failures) + "\n")
        return 1
    sys.stdout.write(f"self-test OK ({len(cases)} cases)\n")
    return 0


def main(argv) -> int:
    if "--self-test" in argv:
        return _self_test()
    try:
        sys.stdout.write(render(evaluate(json.loads(sys.stdin.read()), os.environ)))
    except Exception:
        pass  # Fail open: a read, parse or check problem never wedges a session.
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
