# MCP server sets

Every launch loads only the MCP servers its session needs. A session's
**MCP server set** is the union of three inputs and nothing else: its
role's default, the `**Servers**:` line of its issue body, and its
per-session record. Every role's default is **empty**: the board tools reach
Linear with the API key, so no role loads `linear`, and no role has a dev
config knob.

`_dropset_claude`, where every launch ends, asks
`.claude/tools/mcp_server_set.py` to write the set file — the named user-scope
entries from the client's user config, in the `mcpServers` shape, at
`.claude/session-substrate/mcp/<key>.json` (the session's marker key, `/` and
other unsafe characters turned to `-`), mode 600 — then runs its `check` as the
start check, refusing a file that differs from the resolved set, and passes
`--strict-mcp-config --mcp-config <file>`. The `issue resume` picker, which
skips `_dropset_claude`, passes the task set. A launch naming no role refuses
rather than loading every MCP server. The tool refuses a name no configured MCP
server carries (listing those that are) and an entry holding a literal secret in
a header, argument, environment value, URL query or URL userinfo (a
`${NAME:-default}` fallback counts as literal): the fix is a `${NAME}`
reference, which the client expands from the launch environment, so no secret
reaches the set file. The hosted (claude.ai) connectors are off for every
session (the strict pair drops them) and cannot be named for one.

The set is fixed for the client's life: changing it is a quit and a
reopen, which resumes the session under the new set with its history
intact. Never use the in-session `/mcp` toggle — it is written per
project path and outlives the session.

**The record** is `<key>.servers` beside the substrate marker (a name per
line; a daily role's key is `sessions/<id>`, a legacy marker's its
`eng-<n>` key), which every launch and reopen reads and
`mcp_server_set.py record` writes. Three ways in, one record:

- **The body line**, `**Servers**: <name>, <name>` (names have no dot, which
  Linear would turn into a link), read once at a first launch by `verb_check.py`
  (a last `servers=<a>,<b>` word beside the title token) and copied in.
- **Trailing words** after any launch verb, repeatable: `issue 1234 +aws-docs`,
  `schedule bedrock +linear`. `+<name>` adds to the record and launches or
  reopens with it; `-<name>` removes one (never a role default's); a later bare
  `issue <n>` keeps the record. An unknown name refuses, listing the configured
  ones; `issue resume` takes none.
- **Dispatch**: `session_dispatch.py` types the same trailing words, and
  `validate()` mirrors the shell (the `tests/issue_grammar.py` table pins
  both), so the scheduler can start an issue with a server on.

A new launch starts its record from the body line and the typed words; a
cycle relaunch of a daily role carries the last cycle's record forward. The
purge removes the record and the set file with the number's other markers.

No role default names `aws-docs` or `aws-mcp`: AWS work carries the body
line (`linear-filing.md` → "The Servers field").

**THE STOP RULE.** A session that lacks an MCP server it needs stops, names
the server and prints the exact reopen line (`issue <n> +<name>`). It never
works around it: no web fetch of the same pages, no hand-built API call, no
settings edit. A sub-agent has its session's set and the same rule
(`sub-agent-brief.md` → "Prepend this standing brief").
