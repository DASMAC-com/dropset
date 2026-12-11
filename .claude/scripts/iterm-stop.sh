#!/bin/bash
# Stop this session's monitor and reset colors -- or, on a parked tab, keep its
# green mark. Called by the SessionEnd hook.

# shellcheck source=.claude/scripts/iterm-colors.sh
# shellcheck disable=SC1090,SC1091
SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
source "$SCRIPT_DIR/iterm-colors.sh"

# Find the controlling TTY from the process tree.
TTY_PATH=$(resolve_tty) || exit 0
TTY_NAME=$(basename "$TTY_PATH")

PID_FILE="$MONITOR_PID_PREFIX$TTY_NAME.pid"

if [ -f "$PID_FILE" ]; then
  kill "$(cat "$PID_FILE")" 2>/dev/null
  rm -f "$PID_FILE"
fi

PARKED_FILE="$(parked_path "$TTY_NAME")"
if [ -f "$PARKED_FILE" ]; then
  # A park marked this tab and then ended its client, so the green mark must
  # outlive the session: the operator closes the tab by hand. Re-assert it
  # rather than merely leaving the state, so the result does not depend on what
  # the session's last hook painted. The sentinel stays; `iterm-start.sh`, the
  # attend shortcut or any plain `--mark`, the window reset and the reorderer's
  # stale check clear it.
  echo "$STATE_MARK" >"$(state_file_path "$TTY_NAME")"
  emit_set_colors "$STATE_MARK" >"/dev/$TTY_NAME"
else
  # Clear our tab tint (and window background if it was enabled).
  emit_reset >"/dev/$TTY_NAME"
  rm -f "$STATE_PREFIX$TTY_NAME"
fi

# The sticky-green and permission-wait sentinels belong to the session that just
# ended, so they go on both branches, a parked tab included, while `.parked`
# deliberately stays with the mark it guards (a debounce arm is left for
# `iterm-start.sh`, which drops it, as before). Leaving them behind
# outlives the session that owned them: a stale sticky-green would suppress the
# next session's first permission prompt, and a stale permission-wait timestamp
# would be read by the next session's heal check. `iterm-start.sh` also clears
# them, so this is the belt to that braces — a session that ends cleanly should
# not depend on the next one tidying up after it.
rm -f "$STATE_PREFIX$TTY_NAME.askq"
rm -f "$STATE_PREFIX$TTY_NAME.permwait"
rm -f "$STATE_PREFIX$TTY_NAME.trigger" "$STATE_PREFIX$TTY_NAME.need" \
  "$STATE_PREFIX$TTY_NAME.turn"
