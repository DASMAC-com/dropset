#!/bin/bash
# Shared palette + emit helpers, sourced by the other iterm-* scripts.
#
# The tab is a coarse attention signal: green when Claude wants a reply (it is
# done, or asking you a question), yellow while a permission dialog waits on you
# (so you go to it quickly), a quiet slate when it has stopped
# but will resume by itself (a background task or scheduled wake-up is in
# flight), and no tint while working or after you acknowledge it with the
# attend shortcut. iTerm mutes the color of a
# non-selected tab and there is no setting to stop it, so the tints are picked
# bright enough to stay legible.
#
# By default only the tab is tinted; the window keeps the profile default. Flip
# PAINT_WINDOW_BG to 1 to also paint the window background per state (the code
# for it is kept intact below).
#
# This file is sourced by the other iterm-* scripts, so several vars it defines
# are referenced only there; silence shellcheck's "appears unused" for the file.
# shellcheck disable=SC2034
PAINT_WINDOW_BG=0

# The five semantic states. The value is the *window-background* hex (used only
# when PAINT_WINDOW_BG=1); bg_to_tab maps each to the tab tint that is always
# applied. Keeping the state keyed by a bg hex preserves the window-bg mode.
STATE_NEUTRAL="16191e"    # working / acknowledged -> no tint
STATE_REPLY="080c2a"      # done, or asking a question -> green (reply wanted)
STATE_PERMISSION="3a2c08" # permission request or file edit -> yellow (go now)
STATE_MARK="082a0c"       # attend mark -> green
STATE_WAITING="141c26"    # stopped, resumes by itself -> slate (no action)

# Where per-TTY state and monitor pid files live. Every script derives its file
# paths from these, so a rename only happens here. The env overrides exist for
# the tests, which must never touch a live session's files.
STATE_PREFIX="${ITERM_STATE_PREFIX:-/tmp/iterm-color-}"
MONITOR_PID_PREFIX="${ITERM_MONITOR_PID_PREFIX:-/tmp/iterm-monitor-}"
# The $ITERM_SESSION_ID (UUID) -> tty map written by shell startup (see the
# session-secrets convention doc, "Shell setup"); read by the attend toggle.
SESSION_TTY_PREFIX="/tmp/iterm-session-tty-"

# How long a permission-prompt yellow may sit UNREFRESHED before the monitor
# heals it back to neutral.
#
# This exists because nothing on the denial path clears yellow. The painter's
# only neutral-painting events are PostToolUse, UserPromptSubmit and a
# non-permission PreToolUse — and a tool that a PreToolUse guard blocks *after*
# the operator has already approved it runs none of them. The tab then stays
# yellow over a session that needs nothing, which is the measured wedge: approve,
# a guard denies, the tool errors red, and the tint never clears.
#
# The heal keys on a fact the painter already relies on elsewhere: the harness
# RE-FIRES permission_prompt periodically while a dialog waits. So a dialog that
# genuinely still wants an answer keeps refreshing this sentinel (first set by
# its PermissionRequest) and never goes stale, while a resolved one — approved
# or denied — stops being re-fired and heals.
#
# The default is deliberately GENEROUS, because the two errors are not
# symmetric. Healing too eagerly drops the yellow on a prompt that really is
# waiting, and a missed prompt stalls the session — strictly worse than a
# lingering tint, which is merely the annoyance being fixed. Two minutes bounds
# the wedge without racing a re-fire interval this integration does not control.
# Raise it with ITERM_PERM_WAIT_STALE_SECONDS if that interval proves longer.
PERM_WAIT_STALE_SECONDS="${ITERM_PERM_WAIT_STALE_SECONDS:-120}"

# Per-tty sentinel recording when a permission-prompt yellow was last refreshed.
perm_wait_path() { printf '%s%s.permwait' "$STATE_PREFIX" "$1"; } # $1 = tty base

# Per-tty sentinel that the tab was marked by a park (`iterm-attend.sh --mark
# --parked`), so the SessionEnd hook re-asserts the mark rather than clearing
# it. Its content is the marked tab's iTerm session UUID (empty when unknown),
# which the reorderer compares to tell a closed parked tab's leftovers from a
# live one when macOS hands the freed tty to a new tab.
parked_path() { printf '%s%s.parked' "$STATE_PREFIX" "$1"; } # $1 = tty base

# Per-tty state file (the color the monitor paints from).
state_file_path() { printf '%s%s' "$STATE_PREFIX" "$1"; } # $1 = tty base

# The one global stamp the reorderer reads as "the operator answered": its
# mtime is the last operator prompt or selector answer in any session. Global,
# not per-tty, since presence is the operator's, whichever tab they typed in.
# Outside STATE_PREFIX, which `iterm-reset-windows.sh` sweeps as tty files.
OPERATOR_PROMPT_STAMP="${ITERM_OPERATOR_PROMPT_STAMP:-/tmp/iterm-operator-prompt}"

# Per-tty marker that the session's next prompt is its launch's first, set by
# SessionStart (startup or resume). A launch passes Claude its boot prompt
# (`/init-pr`, a dispatcher's kick-off), typed by no one, so the painter takes
# that prompt as consuming the marker rather than as the operator's. A launch
# with no boot prompt under-counts the operator's first prompt, the safe side.
boot_prompt_path() { printf '%s%s.boot' "$STATE_PREFIX" "$1"; } # $1 = tty base

# Whether this session is a board tab, the scheduler's, curator's or auditor's:
# `$DROPSET_DAILY_KIND`, which each board-role launcher exports into the client.
daily_tab() {
  case "${DROPSET_DAILY_KIND:-}" in
    # `analyze`: REMOVE-ALIAS(ENG-2989), the pre-rename kind of an older tab.
    schedule | curate | audit | analyze) return 0 ;;
  esac
  return 1
}

# Per-tty record of what started a daily tab's current turn: `message <state>`
# for a cross-session message, the state being the tab's color when it arrived;
# absent for anything else. Rewritten by the prompt that opens a turn (a message
# joining an open turn leaves it, see turn_is_open), so a stale one lasts one
# turn at most.
turn_trigger_path() { printf '%s%s.trigger' "$STATE_PREFIX" "$1"; } # $1 = tty base

# Per-tty open-turn record for a daily tab: an empty file touched at every
# prompt, dropped at the Stop, so a message joining a turn already open (the
# operator's, or another message's) leaves that turn's trigger alone.
turn_open_path() { printf '%s%s.turn' "$STATE_PREFIX" "$1"; } # $1 = tty base

# Whether a turn is already open on tab $1. Keyed on the record alone, not on
# the prompt id: whether a message joining a turn carries that turn's id is
# unobserved. A record a turn left with no Stop (an interrupt) reads as open
# until the next Stop, so that one turn errs green, never quiet.
turn_is_open() { [ -f "$(turn_open_path "$1")" ]; }

# Per-tty needs-the-operator flag, raised by `iterm_api.py need`. A record, not
# a color: a color set mid-turn would be painted over by the next tool call.
need_operator_path() { printf '%s%s.need' "$STATE_PREFIX" "$1"; } # $1 = tty base

# The operator looked at tab $1: stamp presence, and drop the turn's trigger
# and the flag, so the turn (and the next) ends as any other.
operator_looked() {
  : >"$OPERATOR_PROMPT_STAMP"
  rm -f "$(turn_trigger_path "$1")" "$(need_operator_path "$1")"
}

# Whether a Stop on tab $1 ends neutral rather than green: a daily tab whose
# turn a cross-session message started, with no question dialog open and no
# needs-the-operator flag raised. Any other turn ends as it always has.
stop_is_quiet() {
  local kind
  daily_tab || return 1
  read -r kind _ 2>/dev/null <"$(turn_trigger_path "$1")" || return 1
  [ "$kind" = message ] || return 1
  [ -f "$STATE_PREFIX$1.askq" ] && return 1
  [ -f "$(need_operator_path "$1")" ] && return 1
  return 0
}

# The color a quiet Stop on tab $1 paints: the reply or attend-mark green the
# message found on the tab, so an unread reply survives it; else neutral.
quiet_stop_color() {
  local kind prior=""
  read -r kind prior 2>/dev/null <"$(turn_trigger_path "$1")"
  case "$prior" in
    "$STATE_REPLY" | "$STATE_MARK") printf '%s' "$prior" ;;
    *) printf '%s' "$STATE_NEUTRAL" ;;
  esac
}

# Whether a UserPromptSubmit's prompt ($1) is the operator's. The event fires
# for automated wake-ups too, with no payload field telling them apart (shown
# by a logging probe hook). A background task's or Monitor's notification
# arrives as `<task-notification>`, a cross-session message as
# `<cross-session-message`; those wrapper tags are matched here.
#
# A cron, loop or scheduled wake-up fire arrives unwrapped, so its prompt text
# reads like a typed one. Its transcript row tells it apart: given the hook's
# transcript_path ($2) and prompt_id ($3), the prompt's row is found and judged
# by transcript_row_is_automated. The row is written only AFTER the hook
# returns (a probe hook saw no row at fire time, nor 1.5 s into the hook), so
# this waits for it, up to TRANSCRIPT_ROW_WAIT_TICKS tenths of a second, and the
# painter runs it in the background. Fail open: no row in time, or no readable
# transcript, counts as the operator's, so a typed prompt is not missed for
# want of its row; the cost is at worst a spurious presence stamp.
prompt_is_operator() {
  case "$1" in
    "<task-notification"* | "<cross-session-message"*) return 1 ;;
  esac
  local path="${2:-}" id="${3:-}" row="" i
  [ -n "$path" ] && [ -n "$id" ] || return 0
  for ((i = 0; i < TRANSCRIPT_ROW_WAIT_TICKS; i++)); do
    row="$(transcript_prompt_row "$path" "$id")"
    [ -n "$row" ] && break
    sleep 0.1
  done
  ! transcript_row_is_automated "$row"
}

# How long prompt_is_operator waits for the prompt's transcript row, in tenths
# of a second. The row lands as the hook returns, so the default is a wide
# margin; the tests shorten it for the missing-row case.
TRANSCRIPT_ROW_WAIT_TICKS="${ITERM_TRANSCRIPT_ROW_WAIT_TICKS:-50}"

# The transcript row of prompt $2 in transcript $1, empty when not (yet)
# written. Every row of the turn carries the prompt's promptId, tool results
# included, so the FIRST user row is the prompt itself; a typed slash command's
# skill expansion follows it as an isMeta row sharing that id, which must not be
# the one judged. The rows are compact JSON, and a quote inside a string value
# is escaped, so the unescaped key forms match only top-level fields.
transcript_prompt_row() {
  [ -r "$1" ] || return 0
  awk -v key="\"promptId\":\"$2\"" \
    'index($0, key) && index($0, "\"type\":\"user\"") { print; exit }' \
    "$1" 2>/dev/null
}

# Whether a transcript row ($1) is an automated prompt: a scheduled fire's
# turnOrigin, or a meta row. An empty row is not (fail open).
transcript_row_is_automated() {
  case "$1" in
    *'"turnOrigin":"scheduled"'* | *'"isMeta":true'*) return 0 ;;
  esac
  return 1
}

# Clear a permission yellow that has stopped being refreshed. $1 = tty base.
#
# Lives HERE rather than in iterm-monitor.sh so it can be sourced and tested:
# the monitor ends in an infinite poll loop, so sourcing that file to reach this
# function would hang. Behavior is unchanged by the move — it is still the
# monitor that calls it, on the monitor's slow cadence.
#
# Writes the state file rather than painting directly, so the monitor's normal
# change-detection does the paint and there stays one painting path.
#
# All four guards matter, and each is a case that must NOT heal:
#   * no sentinel      — nothing is waiting (a direct yellow carries none, and
#                        its lifetime is not governed by permission re-fires,
#                        so it must never be healed);
#   * state not yellow — a green or neutral tab is not a lingering permission;
#   * unreadable mtime — answer unknown, so leave it alone;
#   * fresh sentinel   — the prompt is still being re-fired, i.e. still waiting.
heal_stale_permission() {
  local tty_base="$1" sentinel state_file mtime now
  [ -n "$tty_base" ] || return 0
  sentinel="$(perm_wait_path "$tty_base")"
  state_file="$(state_file_path "$tty_base")"
  [ -f "$sentinel" ] || return 0
  [ "$(cat "$state_file" 2>/dev/null)" = "$STATE_PERMISSION" ] || return 0
  mtime=$(stat -f %m "$sentinel" 2>/dev/null) || return 0
  [ -n "$mtime" ] || return 0
  now=$(date +%s)
  if [ "$((now - mtime))" -ge "$PERM_WAIT_STALE_SECONDS" ]; then
    rm -f "$sentinel" "$(perm_notified_path "$tty_base")"
    echo "$STATE_NEUTRAL" >"$state_file"
  fi
}

# How long a yellow must stay outstanding before the tab actually turns yellow.
#
# The yellow is keyed on PermissionRequest, which the harness fires only for a
# dialog actually shown to the operator: an auto-approved call fires neither it
# nor permission_prompt, however long it runs. The debounce is what keeps a
# dialog answered at once — the operator already in that tab — from flashing
# yellow and having the reorderer jump the tab to the front. A yellow is only
# ARMED by the painter (a `.permpending` sentinel) and PROMOTED by the monitor
# once it has survived this long; any other paint cancels it. The reorderer
# reads the state file, which is untouched until promotion.
#
# The two errors here are cheap in opposite ways: too short and an answered
# dialog flickers; too long and a waiting one surfaces late. Since the trigger
# no longer fires for auto-approved calls, the window is no longer what stops
# their flicker, so lengthening it cannot fix one. The operator tunes it with
# iterm.perm_debounce_seconds in the dev config; the session launcher
# hands it over as ITERM_PERM_DEBOUNCE_SECONDS, which the monitor reads once at
# start.
PERM_DEBOUNCE_SECONDS="${ITERM_PERM_DEBOUNCE_SECONDS:-5}"

# Per-tty sentinel for an armed-but-not-yet-shown yellow. Its CONTENT is the
# notification text to deliver on promotion (empty until the permission_prompt
# adds it), so the notification is debounced together with the color.
perm_pending_path() { printf '%s%s.permpending' "$STATE_PREFIX" "$1"; } # $1 = tty base

# Per-tty marker that this yellow's notification went out, so a re-fired
# permission_prompt on a yellow already shown does not notify again. Cleared by
# any non-yellow paint and by the heal.
perm_notified_path() { printf '%s%s.permnotified' "$STATE_PREFIX" "$1"; } # $1 = tty base

# Promote an armed yellow that has outlived the debounce. $1 = tty base, $2 =
# tty path (where a painter-owned notification is written; optional).
#
# Writes the state file rather than painting, like the heal, so the monitor's
# change-detection stays the one painting path. A cancelled arm is simply an
# absent sentinel, so there is nothing to compare against here.
promote_pending_permission() {
  local tty_base="$1" tty_path="$2" sentinel mtime now message
  [ -n "$tty_base" ] || return 0
  sentinel="$(perm_pending_path "$tty_base")"
  [ -f "$sentinel" ] || return 0
  mtime=$(stat -f %m "$sentinel" 2>/dev/null) || return 0
  [ -n "$mtime" ] || return 0
  now=$(date +%s)
  [ "$((now - mtime))" -ge "$PERM_DEBOUNCE_SECONDS" ] || return 0
  message="$(cat "$sentinel" 2>/dev/null)"
  # Not atomic against the painter: a cancel landing between this `rm` and the
  # state write below leaves yellow showing until the session's next hook
  # repaints. The window is one process spawn wide, and it self-corrects.
  rm -f "$sentinel"
  echo "$STATE_PERMISSION" >"$(state_file_path "$tty_base")"
  if [ -n "$message" ] && [ -n "$tty_path" ]; then
    : >"$(perm_notified_path "$tty_base")"
    notify_operator "$message" >"$tty_path"
  fi
  return 0
}

# Whether this integration, rather than Claude Code, sends the OS notification.
#
# A hook cannot suppress the harness's own notification, so the only way to
# stop a self-waiting session from notifying is to switch the harness's channel
# off (`preferredNotifChannel` = `notifications_disabled`, user-local) and send
# the notification from here, where needs-operator and self-waiting can be told
# apart. The test reads that setting so the two can never both fire — or both
# stay silent: until the channel is switched off the harness keeps notifying
# exactly as before. ITERM_PAINTER_NOTIFY=1/0 overrides the detection.
painter_owns_notifications() {
  case "${ITERM_PAINTER_NOTIFY:-}" in
    1) return 0 ;;
    0) return 1 ;;
  esac
  grep -qE '"preferredNotifChannel"[[:space:]]*:[[:space:]]*"notifications_disabled"' \
    "${CLAUDE_CONFIG_FILE:-$HOME/.claude.json}" 2>/dev/null
}

# Emit an iTerm OSC 9 notification for $1 when this integration owns
# notifications; nothing otherwise. Control characters are stripped, since an
# ESC or BEL in the text would end the sequence early and leak the rest onto
# the terminal.
notify_operator() {
  painter_owns_notifications || return 0
  local text
  text="$(printf '%s' "$1" | tr -d '\000-\037\177')"
  [ -n "$text" ] || return 0
  printf '\033]9;%s\a' "$text"
}

# Start this tty's monitor unless one is alive. $1 = tty path; the caller has
# set SCRIPT_DIR. Builtins only on the alive path (`read`, `kill -0`), because
# the painter calls this on every hook.
#
# The painter calls it, not only SessionStart, because the debounce made a
# missing monitor dangerous rather than cosmetic: a yellow is only ARMED by the
# painter and nothing but the monitor promotes it, so a session whose monitor
# died — or was stopped to pick up new code, which `iterm_deploy.py` does —
# would never surface a genuine permission prompt. Only a real tty (a character
# device) gets one; anything else has nothing to paint.
ensure_monitor() {
  local tty_path="$1" pid_file pid=""
  [ -c "$tty_path" ] || return 0
  # A pid file whose pid was recycled by an unrelated process would pass
  # `kill -0` and suppress the monitor. Accepted: the files live in /tmp, which
  # a reboot clears, and a reboot is when pids realistically wrap; checking the
  # process's command would cost a spawn on every hook.
  pid_file="$MONITOR_PID_PREFIX${tty_path##*/}.pid"
  [ -f "$pid_file" ] && read -r pid <"$pid_file"
  [ -n "$pid" ] && kill -0 "$pid" 2>/dev/null && return 0
  nohup "$SCRIPT_DIR/iterm-monitor.sh" "$tty_path" &>/dev/null &
  echo "$!" >"$pid_file"
}

# Map a state hex to the *tab* tint hex (or the literal "default" for no tint).
bg_to_tab() {
  case "$1" in
    "$STATE_NEUTRAL") printf 'default' ;;   # working / acknowledged -> no tint
    "$STATE_REPLY") printf '35b54a' ;;      # reply wanted -> green
    "$STATE_PERMISSION") printf 'e0b020' ;; # permission / edit -> yellow
    "$STATE_MARK") printf '35b54a' ;;       # attend mark -> green
    "$STATE_WAITING") printf '5f7186' ;;    # self-waiting -> quiet slate
    *) printf '%s' "$1" ;;                  # unknown: tab = bg
  esac
}

# Emit the iTerm SetColors escape for a state hex (no trailing newline).
# Always tints the tab. When PAINT_WINDOW_BG=1 the window background tracks the
# state; otherwise it is actively held at the profile default, so a color left
# over from a previous paint (or from flipping the flag off) clears itself.
emit_set_colors() { # $1 = state hex
  if [ "$PAINT_WINDOW_BG" = "1" ]; then
    printf '\033]1337;SetColors=tab=%s,bg=%s\a' "$(bg_to_tab "$1")" "$1"
  else
    printf '\033]1337;SetColors=tab=%s,bg=default\a' "$(bg_to_tab "$1")"
  fi
}

# Emit the escape that clears our coloring back to iTerm defaults.
emit_reset() {
  if [ "$PAINT_WINDOW_BG" = "1" ]; then
    printf '\033]1337;SetColors=tab=default,bg=default\a'
  else
    printf '\033]1337;SetColors=tab=default\a'
  fi
}

# Walk up the process tree to this session's controlling TTY and echo its
# /dev/ttys* path (empty + non-zero exit if none is found). Shared by the
# painter and the start/stop hooks so the walk lives in one place. An explicit
# ITERM_TTY_PATH wins, which is how the tests drive the painter end to end — a
# subprocess has no controlling tty to walk up to.
resolve_tty() {
  if [ -n "${ITERM_TTY_PATH:-}" ]; then
    echo "$ITERM_TTY_PATH"
    return 0
  fi
  local pid=$PPID t
  while [ "$pid" -gt 1 ] 2>/dev/null; do
    t=$(ps -o tty= -p "$pid" 2>/dev/null | tr -d ' ')
    if [ -n "$t" ] && [ "$t" != "??" ] && [ -c "/dev/$t" ]; then
      echo "/dev/$t"
      return 0
    fi
    pid=$(ps -o ppid= -p "$pid" 2>/dev/null | tr -d ' ')
  done
  return 1
}
