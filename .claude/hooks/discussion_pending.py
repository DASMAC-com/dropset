#!/usr/bin/env python3
"""Tell the curator about a discussion comment without being asked to look.

The operator's ruling: the curator reads the day's discussion by itself, on every
arriving message and before every return to the operator, and the operator never
says a comment was written. The read is `ratify_staged.pending_discussions`, one
`{id, count, token}` per read discussion holding an open thread, no comment text.

* **`UserPromptSubmit`** (every operator turn and arriving message) hands the
  model a pending line as context.
* **`Stop`** holds the stop with the pending line as its reason, so the curator
  answers the thread in that turn.

One announcement per change: a discussion's token (its open threads and their
replies) is kept per event, so a comment already announced is not announced again
until its thread changes, and a stop is held at most once per token, so a reply
that fails cannot loop the session. A floor of `FLOOR_SECONDS` between reads means
a burst of messages costs one Linear call; a call inside the floor reads nothing.

It acts only when `$DROPSET_DAILY_KIND` reads `curate` and the call is not a
sub-agent's (a payload carrying `agent_id`), and imports nothing otherwise. It
fails open: any error writes nothing and exits 0. Its state is
`ratify-discussion-hook.json` in the substrate directory.

Run the built-in cases with `--self-test` (no stdin needed).
"""

from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))

KIND_ENV = "DROPSET_DAILY_KIND"
KIND = "curate"
FLOOR_SECONDS = 60
STATE = "ratify-discussion-hook.json"
# Event -> the ledger holding the token last announced on it.
LEDGERS = {"UserPromptSubmit": "announced", "Stop": "held"}
LINE = (
    "Discussion {id}: {count} open thread(s) waiting. Read it with "
    "`python3 .claude/tools/ratify_staged.py discussions` and answer in this turn."
)


def evaluate(payload, env, state, now, fetch, save) -> tuple[str, str] | None:
    """``(event, line)`` to hand the model, or ``None`` to write nothing.

    ``state`` is mutated and handed to ``save`` before the read (so a failing
    read still counts against the floor) and again after the ledger moves.
    """
    event = payload.get("hook_event_name")
    if env.get(KIND_ENV) != KIND or payload.get("agent_id") or event not in LEDGERS:
        return None
    if event == "Stop" and payload.get("stop_hook_active"):
        return None
    # One floor per event, so a prompt's read never skips the stop that follows.
    stamp = f"checked_{event}"
    if now - float(state.get(stamp) or 0) < FLOOR_SECONDS:
        return None
    state[stamp] = now
    save(state)
    pending = fetch()
    ledger = state.setdefault(LEDGERS[event], {})
    fresh = [p for p in pending if ledger.get(p["id"]) != p["token"]]
    # Keep only what is still pending, so the ledger never outgrows the day.
    state[LEDGERS[event]] = {p["id"]: p["token"] for p in pending}
    save(state)
    if not fresh:
        return None
    return event, "\n".join(LINE.format(**p) for p in fresh)


def render(result: tuple[str, str] | None) -> str:
    """The hook's stdout: a held stop on `Stop`, else added context."""
    if result is None:
        return ""
    event, line = result
    if event == "Stop":
        return json.dumps({"decision": "block", "reason": line}) + "\n"
    spec = {"hookEventName": event, "additionalContext": line}
    return json.dumps({"hookSpecificOutput": spec}) + "\n"


def _real():
    import board_batch
    import ratify_staged as rs

    try:
        state = rs.read_json_store(STATE)
    except Exception:
        state = {}

    def save(data):
        rs.write_json_store(STATE, data)

    def fetch():
        key = board_batch.env_var("DROPSET_LINEAR_API_KEY")
        return rs.pending_discussions(key, board_batch.linear_project())

    return state, fetch, save


def _self_test() -> int:
    saved = []
    thread = [{"id": "ENG-1", "count": 1, "token": "a"}]
    curate = {KIND_ENV: KIND}
    prompt = {"hook_event_name": "UserPromptSubmit"}
    stop = {"hook_event_name": "Stop"}

    def run(env, payload, state, now, pending):
        return evaluate(payload, env, state, now, lambda: pending, saved.append)

    def boom():
        raise AssertionError("a non-curator session read")

    cases = [
        (run(curate, prompt, {}, 100, thread) or ("",))[0] == "UserPromptSubmit",
        run(curate, prompt, {"announced": {"ENG-1": "a"}}, 100, thread) is None,
        run(curate, prompt, {"checked_UserPromptSubmit": 90}, 100, thread) is None,
        run(curate, stop, {"checked_UserPromptSubmit": 90}, 100, thread) is not None,
        run(curate, prompt, {}, 100, []) is None,
        run(curate, dict(prompt, agent_id="x"), {}, 100, thread) is None,
        run(curate, dict(stop, stop_hook_active=True), {}, 100, thread) is None,
        (run(curate, stop, {}, 100, thread) or ("",))[0] == "Stop",
        evaluate(prompt, {}, {}, 100, boom, boom) is None,
    ]
    if not all(cases):
        sys.stderr.write(f"self-test FAILED: {cases}\n")
        return 1
    sys.stdout.write(f"self-test OK ({len(cases)} cases)\n")
    return 0


def main(argv) -> int:
    if "--self-test" in argv:
        return _self_test()
    try:
        payload = json.loads(sys.stdin.read())
        if os.environ.get(KIND_ENV) == KIND and not payload.get("agent_id"):
            state, fetch, save = _real()
            result = evaluate(payload, os.environ, state, time.time(), fetch, save)
            sys.stdout.write(render(result))
    except Exception:
        pass  # Fail open: a read, parse or check problem never wedges a session.
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
