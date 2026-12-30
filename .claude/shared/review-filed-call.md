**Run one review pass over the whole directory** before anything is filed.
It asks the operator nothing. Invoke the `review-filed` skill over
`<scratch>/filing-<n>`, whose compose step for this site is, whole:

```sh
python3 .claude/tools/filed_review.py compose \
  --bodies <scratch>/filing-<n> --out <scratch>/review-<n>
```

Add `--grep-tool` only when this session has the Grep tool. `<n>` numbers
the pass in this session, so both directories are new and empty. This site
passes no `--spec` and no `--edges`, so no finding is about either. A
caller that passes one renders that text's findings on their own and sends
the block in its curator message, since no task body is theirs:

```sh
python3 .claude/tools/filed_review.py render --input <scratch>/review-<n> \
  --body edges.md --out <scratch>/edges-concerns.md
```

(`--body spec.md` for the spec.) Then, on what the skill hands back:

- **Apply an agreed change** to its body file: a mechanical one silently, a
  taste one named in the curator message with the road not taken.

- **Never apply a change over something the operator specified.** That
  finding travels in the concern block, agreed or not. No render shows a
  refuted or withdrawn one, so name any of those in the curator message.

- **Append each body's concern block**, once per file, and never edit it:

  ```sh
  python3 .claude/tools/filed_review.py render --input <scratch>/review-<n> \
    --body <file>.md --append
  ```

- **Leave a brief unfiled only when you and the reviewer agree** it should
  not exist: a duplicate of a board issue, named by number, or one the code
  already satisfies. Move its file out of the directory, file it nowhere, and
  give the curator the reason. A brief carrying a leftover the operator asked
  for is always filed, with this at the end of its body (only the bullet when
  a block is already there):

  ```markdown
  ## Reviewer concerns

  A reviewer's record, for the operator. The task agent does not act on it.

  - The session and the reviewer would both drop this brief: <reason>. It is
    filed because the operator asked for the leftover.
  ```

- **A failed pass** (the skill retried once): file every brief, each ending
  in this block, written by you since the render cannot:

  ```markdown
  ## Reviewer concerns

  A reviewer's record, for the operator. The task agent does not act on it.

  - The review pass did not complete, so no reviewer checked this brief.
  ```

The curator message names the pass record,
`<scratch>/filing-<n>/review-record.json`. **Record the pass's cost** in your
session account: the three sub-agents' token counts and their dollars.
