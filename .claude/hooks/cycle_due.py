#!/usr/bin/env python3
"""Run the daily roles' cycle check on the busy path, not only at idle points.

The scheduler and the curator cycle when `daily_cycle.py check` reads `due`, and
the skills ran that check only at an idle point. A curator that went batch to
batch all day reached none, so the check never ran and the harness compacted
the session instead. A hook cannot be skipped by a session that never idles:

* **`PreToolUse` on `AskUserQuestion`** withholds every ask while the session
  is due and has recorded no hold of its own (`daily_cycle.ask_gate`), its
  reason the busy-path cycle line, so no batch ask reaches the operator ahead
  of the cycle ask, whichever call first saw the crossing.
* **`PostToolUse`** (every tool) and **`UserPromptSubmit`** (every operator
  turn and arriving message) hand the model the same line as context, so the
  filings and dispatches after a crossing come after it. `daily_cycle.nudge`
  dedups: one line per crossing.
* **`PreCompact`** records its trigger, and **`SessionStart`** with `source:
  compact` hands the model the defect line on an `auto` one: a cycling verb
  that compacted says so to the operator in that turn. A `manual` compaction
  is the operator's lever, so it gets no line.
* **`SessionStart`** on `startup` / `resume` with senders held by another
  session (the replacement's first boot) hands the model the release line; a
  resume of the holding session itself gets the finish-the-cycle line.

A sub-agent's tool call (a payload carrying `agent_id`) is skipped, so a lens
never uses up the main session's crossing. It acts only when `$DROPSET_DAILY_KIND`
names a cycling kind (`schedule`, `curate`, and the retired `plan`), which the launchers set, so it is a
no-op in every other session. It fails open: any error writes nothing and exits
0, so it never wedges a session.

Run the built-in cases with `--self-test` (no stdin needed).
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))

ADVISED_EVENTS = ("PostToolUse", "UserPromptSubmit")
ASK_TOOL = "AskUserQuestion"


def evaluate(
    payload: dict, env, nudge=None, repo=None, gate=None
) -> tuple[str, str] | None:
    """``(event, line)`` to hand the model, or ``None`` to write nothing."""
    import daily_cycle as pc

    kind = env.get(pc.KIND_ENV)
    if kind not in pc.CYCLING_KINDS or payload.get("agent_id"):
        return None
    repo = repo or pc.default_repo()
    date = pc.rs.launch_date()
    event = payload.get("hook_event_name")
    if event == "PreCompact":
        pc.record_compact(repo, kind, str(payload.get("trigger") or "auto"))
        return None
    if event == "SessionStart":
        source = payload.get("source")
        if source == "compact":
            if pc.take_compact(repo, kind) == "manual":
                return None
            return event, pc.COMPACTED.format(kind=kind)
        if source not in ("startup", "resume"):
            return None
        if pc.pending_release(repo, date, kind):
            return event, pc.RELEASE.format(kind=kind)
        if source == "resume" and pc.mid_cycle(repo, date, kind):
            return event, pc.MID_CYCLE.format(kind=kind)
        return None
    if event == "PreToolUse":
        if payload.get("tool_name") != ASK_TOOL:
            return None
        line = (gate or pc.ask_gate)(repo, date, kind)
    elif event in ADVISED_EVENTS:
        line = (nudge or pc.nudge)(repo, date, kind)
    else:
        return None
    return (event, line) if line else None


def render(result: tuple[str, str] | None) -> str:
    """The hook's stdout: a withheld ask on `PreToolUse`, else context."""
    if result is None:
        return ""
    event, line = result
    if event == "PreToolUse":
        spec = {"permissionDecision": "deny", "permissionDecisionReason": line}
    else:
        spec = {"additionalContext": line}
    return json.dumps({"hookSpecificOutput": {"hookEventName": event, **spec}}) + "\n"


def _self_test() -> int:
    import tempfile

    def due(repo, date, kind):
        return "cycle due"

    def calm(repo, date, kind):
        return None

    ask = {"hook_event_name": "PreToolUse", "tool_name": ASK_TOOL}
    curate = {"DROPSET_DAILY_KIND": "curate"}
    plan = {"DROPSET_DAILY_KIND": "plan"}
    cases = [
        ({}, {"hook_event_name": "PostToolUse"}, due, None),
        (
            {"DROPSET_DAILY_KIND": "analyze"},
            {"hook_event_name": "PostToolUse"},
            due,
            None,
        ),
        (curate, {"hook_event_name": "PostToolUse"}, calm, None),
        (curate, {"hook_event_name": "PostToolUse", "agent_id": "a1"}, due, None),
        (curate, {"hook_event_name": "Stop"}, due, None),
        (curate, {"hook_event_name": "PreToolUse", "tool_name": "Bash"}, due, None),
        (curate, ask, due, "PreToolUse"),
        (plan, {"hook_event_name": "SessionStart", "source": "startup"}, due, None),
        (curate, {"hook_event_name": "UserPromptSubmit"}, due, "UserPromptSubmit"),
        (plan, {"hook_event_name": "PreCompact", "trigger": "manual"}, due, None),
        (plan, {"hook_event_name": "SessionStart", "source": "compact"}, calm, None),
        (
            plan,
            {"hook_event_name": "SessionStart", "source": "compact"},
            calm,
            "SessionStart",
        ),
    ]
    failures = []
    with tempfile.TemporaryDirectory() as tmp:
        for n, (env, payload, nudge, want) in enumerate(cases):
            got = evaluate(payload, env, nudge, repo=Path(tmp), gate=nudge)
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
