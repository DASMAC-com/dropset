**Board-tool call shapes** — copy whole, never probe `--help`:

```sh
python3 .claude/tools/board_batch.py state --id ENG-<n> --state '<State>'
python3 .claude/tools/board_batch.py edges --pairs <file>
python3 .claude/tools/board_batch.py edges --blocker ENG-<a> \
  --blocked ENG-<b> [--remove]
python3 .claude/tools/board_batch.py edges --blocker ENG-<a>,ENG-<b> \
  --blocked ENG-<c>,ENG-<d>,ENG-<e> [--remove]
python3 .claude/tools/board_batch.py inherit --from ENG-<n> \
  [--parent-children] [--strike-child ENG-<c>] [--strike-target ENG-<t>] \
  [--strike-pair ENG-<a> ENG-<b>] [--no-parent-edges]
python3 .claude/tools/linear_issue.py read ENG-<n> --out <file>
python3 .claude/tools/linear_issue.py comments ENG-<n> --out <file> \
  [--grep '<re>']
python3 .claude/tools/linear_issue.py append --id ENG-<n> --file <file>
python3 .claude/tools/linear_issue.py create --body-dir <dir> \
  --state Backlog --milestone 'Session pending' [--parent ENG-<n>]
python3 .claude/tools/linear_patch.py patch --ops <file> ENG-<n>
python3 .claude/tools/session_dispatch.py [--wait <min>] \
  [--kickoff <n>=<file>] task <n>
```

`--pairs`: a JSON list of `{"blocker": "ENG-<a>", "blocked": …}`.
The set form (`--blocker` / `--blocked` repeatable or comma-listed)
places every blocker × blocked edge, skips existing ones and prints
one summary line — no pair file for a mass placement. `inherit` bare
prints the preview line; `--parent-children` places the set, every
strike flag repeatable. A `--body-dir` file is a
`title:` line, optional `state:` /
`milestone:` / `priority:` / `verb:` / `substrate:` / `parent:`
lines, a blank line, the body; a priority is 0–4 or a name
(`urgent`, `high`, `medium`, `low`, `none`). `comments` spills the
whole thread and prints a count line, plus the matching paragraphs
under `--grep`. `--kickoff` boots that
issue's `task` / `chore` / `architect` with the file's text, one flag
per verb. Every write takes `--dry-run`; every flag precedes a
dispatched verb.
