Standing lines (every task launch):

- Rebase onto current main first.
- Docs move with behavior: a PR that changes behavior the program spec
  (`docs/program/`) or interface docs describe updates those docs in the
  same PR.
- The doc cap is live: a PR that grows a frozen convention doc fails lint,
  and one that shrinks it lowers the ceiling with the size tool's write flag.
