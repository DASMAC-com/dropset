**Board-tool call shapes** — copy whole, never probe `--help`:

```sh
python3 .claude/tools/board_batch.py state --id ENG-<n> --state '<State>'
python3 .claude/tools/board_batch.py list --state Todo --compact
python3 .claude/tools/board_batch.py edges --pairs <scratch>/pairs.json
python3 .claude/tools/board_batch.py edges --blocker ENG-<a>[,…] \
  --blocked ENG-<b>[,…] [--remove]
python3 .claude/tools/board_batch.py inherit --from ENG-<n> \
  [--parent-children] [--strike-child ENG-<c>] [--strike-target ENG-<t>] \
  [--strike-pair ENG-<a> ENG-<b>] [--no-parent-edges]
python3 .claude/tools/linear_issue.py read ENG-<n> --out <scratch>/<n>.md
python3 .claude/tools/linear_issue.py comments ENG-<n> \
  --out <scratch>/<n>-comments.md [--grep '<re>']
python3 .claude/tools/linear_issue.py append --id ENG-<n> \
  --file <scratch>/<file>
python3 .claude/tools/linear_issue.py create --body-dir <scratch>/<dir> \
  --state Backlog [--parent ENG-<n>] [--claude-urgent]
python3 .claude/tools/linear_patch.py patch --ops <scratch>/ops.json ENG-<n>
python3 .claude/tools/session_dispatch.py [--wait <min>] \
  [--kickoff <n>=<scratch>/<file>] issue <n>
```

**The `--milestone 'Session pending'` flag is a plan session's ratify
review alone** (`ratify-staged` has its call): `create` refuses it from
a task, chore or unset role. A task
or chore session's follow-up, hand-over or meta filing goes to Backlog
with no milestone, then one message to the curator.

`--compact` lists id, priority and title, no blocked-by lists: the
read for building an edge file. `--pairs`: a JSON list of
`{"blocker": "ENG-<a>", "blocked": …}`.
Comma-listed or repeated, `--blocker` / `--blocked` place their
product, existing edges skipped. `inherit --dry-run`
previews; `--parent-children` places the set, every
strike flag repeatable. A `--body-dir` file is a
`title:` line, optional `state:` /
`milestone:` / `priority:` / `verb:` / `substrate:` / `parent:`
lines, a blank line, the body; a priority is 0–4 or a name
(`urgent`, `high`, `medium`, `low`, `none`). `comments` spills the
whole thread and prints a count line, plus the matching paragraphs
under `--grep`. `--kickoff` boots that `issue <n>` with the file's
text, one flag per issue. Every write takes `--dry-run`; every flag
precedes a dispatched verb.
