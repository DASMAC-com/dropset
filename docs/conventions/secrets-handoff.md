# Secrets hand-off: the Bedrock token and the off switch

Three rules of the session secrets hand-off, kept apart from
`docs/conventions/session-secrets.md` → "The hand-off to a dispatched tab",
which holds the rest of the mechanism (the pipe, the fixed list, the taker, the
gate's re-read) and points here.

- **The Bedrock token travels whatever the substrate.** The taker never
  exports it as `AWS_BEARER_TOKEN_BEDROCK`. It parks it in the hand-over
  variable `_DROPSET_HANDOFF_BEDROCK`, which `_dropset_bedrock_env` promotes on
  a Bedrock launch (after recording the prior value, so the restore treats it
  like a read one). A subscription session keeps it parked, carried only to pass
  on, so it cannot switch that session's substrate, and only for the client's
  life (`_dropset_claude` scopes it). A fresh hand-off replaces a parked token.
  The givers send either variable under the token's own name. In the operator's
  shell, the pre-launch and `fleet go` read it into a function-local export
  (`_dropset_handoff_bedrock_read`), scoped to the dispatch call. The
  destructive guard refuses a named read of the hand-over variable too.
- **A refusal drops the parked token.** Every verb that takes the hand-off
  (`issue`, `schedule` and `dev`, `curate`, `analyze`) unsets
  `_DROPSET_HANDOFF_BEDROCK` in an `always` block (`_dropset_handoff_drop`), so
  a launch refused before the client leaves no Bedrock token parked in the tab,
  and nothing is printed. The handed Linear and GitHub values stay exported, as
  a typed launch's do. A retyped verb in that tab reads 1Password again,
  prompting once the tab's sign-in has ended; keeping the token for a
  prompt-free retry was the road not taken.
- **The off switch** is `[fleet] secrets_handoff = 0` in the dev config, default
  on, read by both sides (an unreadable file is off to the giver): no pipe is
  made or read, and every launch reads 1Password itself.
