# Context economy: commands and their output

The command and output levers of
[`context-economy.md`](context-economy.md) → "The levers": what a sweep,
a listing, a log, a suite or a script hands back into the transcript.
The search, read and image levers live in sibling files, indexed there.

## Sweeps, listings and searches

- **Sweep for call sites before compiling, not by compiling.** When a
  change alters a signature, a public type, or a field shape, name the
  consuming files in one call and fix them in one pass:

  ```sh
  python3 .claude/tools/search_source.py '<symbol>' --files-only
  ```

  That is a few hundred tokens; the compile then **verifies** rather than
  **discovers**. Same reasoning as hoisting a repeated sweep into one
  call — run it once, centrally, instead of letting a slow oracle dribble
  the answer out one error at a time.

  State the trigger precisely, because "let the compiler find it" is a
  genuinely good habit for *checking*: the anti-pattern is using it to
  **enumerate**. The tell is consecutive compiles returning the **same
  error class at different sites**. Each of those builds is wall-clock
  plus a result, and the sweep would have named all of them at once.

- **Don't read a file you are about to delete, or one you just
  authored.** Two cases adjacent to "never re-fetch what's already in
  context" — the existing rule warns against re-reading a file to
  *verify an edit*; these are the two neighbors it doesn't name:

  - **The file is being deleted.** A whole-file `Read` (≈2.8k) of a hook
    the diff removes outright bought a body no one would edit. What a
    deletion needs is the *exported symbol names* other modules import,
    so the callers can be found — Grep for those and skip the body.
  - **The file was just authored in this session.** Re-reading a file you
    wrote a few turns ago, to recover exact strings for `Edit` anchors,
    re-buys content already in context (one run spent two calls and ~110
    lines doing exactly that). Anchor from what you wrote; if the stored
    text is genuinely uncertain, slice the one region.

- **The narrowest-form rule covers listing and blob commands too, not
  just greps.** An existence, location, or single-field question
  answered with a full listing or a whole blob slips past a rule that
  reads as being about search:

  - **`git show <ref>:<path>` prints the whole blob** for what is meant
    as a metadata peek. Neither `--no-patch` nor `--stat` helps — each
    suppresses a *diff*, never a blob dump. Take a size from
    `show_at_ref.py --count` (or `wc -c` on the worktree file), and a
    region from its `--grep` / `--section` / `--slice`.
  - **`git diff` on a generated artifact** asks a content question its
    generator already owns: a conformance vector file is bare digits,
    and any header relayout moves all of them. For the families
    `review_diff.py`'s `DIFF_EXCLUDES` names (the lock files,
    `sdk/*/src/generated`, the IDL, `sdk/conformance`, the Grafana SQL
    mirror) the only question is "did it change, and by how much": take
    `git diff --stat` and stop. Where the content has a gate, the gate
    owns it (`make check-conformance-vectors` and `sdk.yml` for the
    vectors and clients, `make dashboard-sql-check` for the SQL mirror);
    a lock file has none and wants only the stat.
  - **`git ls-files '*.json' -- sdk idl target`** to locate one known
    file: `git ls-files sdk/idl` was the question.
  - **`gh cache list --limit 30`** answers nothing a by-key query
    does not, and lacks a field the key query returns. When the
    question names a key, query by key — a listing is for when you do
    not know the key.
  - **`mcp__github__get_latest_release`** overflows the tool-result
    cap: release payloads embed every asset object. For a version or tag
    lookup use the field-selected `gh api` form — see
    `docs/conventions/github-mcp.md` → "A single-scalar commit or
    metadata lookup", which names single-scalar
    lookups as a documented exception to the all-through-MCP rule.

- **When a change renumbers or renames a referenced identifier, write
  the annotate script first — don't open with a pattern sweep.** A
  line-oriented grep cannot see a reference that wraps a line break, and
  it silently misses a stale number that is the *second* entry in a
  list; a script that joins the file and annotates each reference with
  its target's title catches both. The lever is **ordering**, not
  volume: the failure mode is a reference that still matches the pattern
  while pointing at the wrong thing, which no pattern sweep can detect,
  so the exploratory grep round buys nothing you can trust.

- **When the question is "what top-level things exist", list one level.**
  `ls -1R sdk/` returns every generated client file to settle a
  question the top level alone answers. Reach for `ls -1` (or a
  depth-bounded Glob) and recurse only into the one subtree that turns
  out to matter.

- **Reach for the Grep tool first, and hoist a repeated sweep into one
  call.** `grep` has been the most-repeated Bash shape across sessions,
  almost all one-off single-symbol lookups issued in the shell while the
  Grep tool was available. Grep is the cheaper transport (it honors
  gitignore, so it never hands back a match from build output), and it
  is the default even for a lookup you only make once. When a reference
  sweep genuinely does recur — the same symbol across a subsystem, the
  same rule across the convention docs — run it **once** and reuse the
  result set instead of re-issuing a variant per question; that hoisted
  result is also what a sub-agent brief should carry rather than the
  instruction to sweep. The bare-`grep` fallback, for when the Grep tool
  isn't present, and the scope it must be held to are in
  `docs/conventions/shell-commands.md` → "The dedicated Grep / Glob
  tools aren't always present".

  **Scope a hoisted sweep to non-generated paths.** Hoisting is correct
  and *unscoped* hoisting is expensive: the right sweep can return a
  whole regenerated SDK surface no reader needs. Use the committed
  wrapper, which prunes the generated families and the never-search
  trees (`grep -r` does not honor gitignore, and `target/` alone is
  multi-GB) and reduces to one stable allow-rule however the pattern
  varies:

  ```sh
  python3 .claude/tools/search_source.py '<pattern>' --context 2
  ```

  It shares its exclude lists with `review_diff.py`, so there is one
  owner rather than a set re-derived per run;
  `review_diff.py --print-grep-excludes` prints them as `grep` flags for
  the bare-`grep` fallback. The wrapper also **states its truncation**
  when a cap trims the output — a silent cap reads as "searched
  everything", which is worse than no search.

  **Ask for a sweep's narrowest form, too.** Scoping bounds *where* a
  search looks; narrowness bounds *what it hands back*. "Are each of
  these moved symbols still referenced?" is one bit per symbol. Use
  `-l` (files) when the question is existence, and full `-n` lines only
  when the surrounding code actually has to be read. Hoisting a
  *verbose* sweep merely relocates the sink from a sub-agent into the
  main loop, where it is replayed on every later turn.

  **Recursive existence takes `-l`, never `-c`.** `-c` is per-file and
  prints a `:0` line for every file it walks, so a recursive `grep -rc`
  returns the tree listing. `-c` is for counting matches in a named
  file; `grep -rl` or `search_source.py --files-only` answers "which
  files".

## MCP reads and persisted results

- **Query an indexing MCP before grepping a vendored dependency
  checkout — and never with a wide `-A` window.** Where an MCP indexes
  the dependency (`search_code_advanced`), it is the cheaper transport
  than a context-padded sweep of `~/.cargo/git/checkouts` by an order of
  magnitude.

- **Once you know the page, read it rather than searching for it.** The
  same principle inside an MCP: one broad documentation `search` can
  return tens of thousands of characters for facts that amount to two
  table rows. A `search` is for *locating* a page; a targeted read
  (`query_docs_filesystem`, `read_documentation`, `read_sections`) is
  for taking what is on it.

- **A `list_issues`-style call is a titles-only call, and you will pay
  twice.** It returns every description **truncated anyway**, after
  which the one body actually needed still takes its own `get_issue`.
  When the target id is already known, skip the list entirely; when
  genuinely scanning, budget for the follow-up fetch rather than hoping
  the rows will suffice. Each Linear echo is a fixed cost per call, and
  the budget it belongs to is stated in
  `docs/conventions/linear-automation.md`.

  **Field-select it, always — the `fields` argument exists.** For a
  dedup scan or a board read, `identifier`, `title` and `priority`
  suffice; nothing else is looked at. An unfiltered `list_issues`
  measured **~11k per call** against **~600 tokens** for the same
  Backlog listed compactly. Better still, for a whole-board read use the
  tool that does this by construction:

  ```sh
  python3 .claude/tools/board_batch.py list
  ```

  **For the dedup question specifically, probe the fingerprint — don't
  read bodies.** A fingerprint search answers "does an issue already
  cover this?" at roughly **2% of the cost** of reading the body (~200
  tokens against 8.4k) and answers it *more* reliably than skimming a
  long issue. Cap `limit` at what a human would actually scan (~5),
  request the narrowest field set, and reserve the body read for a
  decision that genuinely turns on surrounding text.

- **Never `Read` a harness-persisted tool result whole — extract the one
  field.** When a result exceeds the inline cap the harness writes it to
  disk and shows a preview, which is a *saving*; reading that file back
  whole re-buys everything the spill saved, envelope and metadata
  included. This is the same "never re-fetch what's already in context"
  rule as in `context-economy-reading.md` → "Ask for the narrowest",
  applied to a payload the *session itself* produced — which is why it
  gets missed.

  **Use the committed slice-reader rather than re-authoring one:**

  ```sh
  # Navigate first — a 40-part body becomes a few hundred bytes of map.
  python3 .claude/tools/read_result.py <file> --field description --headings
  # Then take only the part you want.
  python3 .claude/tools/read_result.py <file> --field description \
      --section 'Part 24'
  ```

  `--field` walks the MCP envelope for you, and `--grep` / `--slice` /
  `--count` cover the rest. `--diff <older-file>` answers "what changed
  since I last read this" against a previous spill of the same object —
  worth knowing because re-reading an amended body otherwise costs as
  much as the first read did.

- **Take a file's structure map once, then keep it.** A section map
  (`grep -n '^fn \|^impl '`, or `^#` for a doc) is cheap, but re-deriving
  it on every edit is not. When a file will be edited in more than two
  places, map it once up front and work from that map.

## Logs, suites and builds

- **Route verbose build logs away from context.** Prefer `-q` /
  `--quiet` so a `cargo` / `make` "Compiling …" cascade doesn't land
  inline. For a noisy target with no quiet flag, run it through the
  quiet runner, `python3 .claude/tools/run_quiet.py -- CMD ARGS…`
  (with optional `--tail N` / `--label L`): it captures the output to a
  temp log and prints only a one-line summary on success, or — on
  failure — an index of every `…Failed` hook-result line found anywhere
  in the log, then the failing tail plus the exit code and log path (so
  you can `Read` more by slice). A green build is then paid once, not
  replayed every later turn. (Do this within the shell rules — the
  runner captures inside Python, so the command line carries no
  redirect.)

  **The rule is about any repeated command that is verbose on success —
  not about build cascades, and not only about `cargo` and `make`.**
  `pnpm test` / `pnpm exec` / `pnpm install` / `pnpm build` route
  through the runner exactly as `cargo` and `make` do, as does any other
  tool you are about to invoke repeatedly.

  The runner also **surfaces the failing hook's spelling offenders**
  (`Unknown word (…)`, with the file each was found in) above the tail.
  That is worth knowing because cspell runs the tree in *chunks*, so the
  tail window can show a later, *passing* chunk — reporting
  `Issues found: 0 in 0 files` directly beside a `Failed` hook — while
  the real failure sits in an earlier one.

  **Nothing is printed until the command exits.** Output is captured, so
  polling the log while a *backgrounded* run is still in flight returns
  nothing. Wait for the completion notification instead.

- **Verify at checkpoints, not after every edit — whatever the runner
  is.** A fix-verify loop after single-file edits is what `review-pr`
  already forbids, and the rule's Rust-suite wording does not put a
  frontend test script out of scope. Batch a logical change, then verify
  once.

- **When a suite is fast enough to run whole, run it whole — through the
  wrapper.** This is a **granularity** rule, and it is a different axis
  from the two above it: they cover how *verbose* a command is (wrap it)
  and how *often* to run it (at checkpoints). Neither says anything about
  how much of a suite to run, which is why the narrow form keeps getting
  reached for on the reasonable-sounding grounds that it gives a faster
  signal on the one module being edited.

  The reasoning does not survive measurement: a per-module
  `python3 -m unittest discover … -p test_X.py` call costs about 6× a
  wrapped `make tools-tests` call *per call* for a **narrower** answer,
  because it is not wrapped by default while the `make` target is — and
  it misses a sibling test the edit just broke.

  So for anything under `.claude/tools/`, the post-edit check is:

  ```sh
  make tools-tests
  ```

  Both `tools-tests` and `tools-test` route each unittest run through
  `run_quiet.py` in the recipe itself, so a green tree prints one line
  and a red one its failing `FAIL:` / `ERROR:` headers and the log's
  tail. Never wrap the target by hand (a doubled wrapper hides the inner
  summary behind the outer one); `VERBOSE=1` prints the raw output, as
  CI always does.

  Reserve a `-p test_X.py` discover run for a suite that is genuinely
  slow — this one runs in well under a second. The rule generalizes to
  any test target whose whole-suite runtime is a fraction of a round
  trip: the narrow form only pays when the suite is slow enough that the
  *wall-clock* saving exceeds the context it costs, and a sub-second
  suite never clears that bar.

- **Match the build to the iteration, not to CI.** A production-build
  target exists to *mirror CI* — a full dependency install, a wiped
  output directory, an optimizing compile — which makes it a
  **pre-commit / pre-push check, not an inner-loop tool**. Running
  `make decks-build` after every micro-edit pays for what the running
  dev server (`make decks`) hot-reloads instantly and for free. Iterate
  against the dev target; run the production build **once**, before
  committing.

- **Inspect a run_quiet log by its printed path, not a glob.** When you
  need more than the summary, filter the **specific log path the runner
  printed** for that run — never a `*.log` / `make-*.log` wildcard,
  which matches every historical run in the temp dir and balloons the
  result with cross-run noise. (The runner's `inspect` subcommand
  refuses a second positional for exactly this reason, and offers no
  `--latest`.) And when the run is a **background** quiet-runner task,
  wait for its completion notification, then read the summary **once**
  — don't poll the interim log (it suppresses output mid-run, so
  repeated reads just return "(no output)").

  **Filter in a process, not into the result.** Either
  `run_quiet.py inspect <log> --grep <re>` or the Grep tool; both return
  the answer rather than the matched region. Never a shell `grep` /
  `tail` / `head` on a log — those print the matched region into the
  tool result, where it is then replayed on every later turn. To read a
  *region* rather than search for one, use the Read tool's `offset` /
  `limit`.

  **The reason is context cost, and only that.** Do not argue it from
  permission churn: `firm_core.NO_BARE_WILDCARD` is a deny-list of
  *hazardous programs* and `grep` / `tail` / `head` were never members,
  so the permission floor does **not** refuse them — `Bash(grep:*)` is
  already granted here and prompts for nothing. A lever argued from
  "unfirmable churn" is arguing from something that was measured and
  found false.

  **A compiler or test log is a cascade, so cap the matches.** One
  root cause (a private module) prints seventy identical error
  blocks, and the first three answer the question. Grep it with
  `run_quiet.py inspect <log> --grep <re> --max 3`, then slice-read
  one region — never a shell `grep`, least of all `-A` / `-B`, which
  prints every block. A summary-line grep (`test result`, `Running`)
  that wants only the failures takes `--grep 'FAILED|panicked'`, not
  every per-binary line. A lint log is **not** a cascade: its `Failed`
  lines are one per hook, so that grep stays uncapped.

## Fan-outs, polls and log tails

- **Scope a sub-agent fan-out.** Inlining the same large diff into N
  reviewers pays for N resident copies; scope each agent to its files,
  or have them read one shared file, rather than inlining N times.

- **Polls multiply payload.** A read issued once is cheap; the same
  read polled across a CI / merge wait is paid per poll *and* per
  later turn — that's why `review-pr`'s waits use the compact `gh`
  reads ([`github-mcp.md`](github-mcp.md) → "The CI-wait and PR-state
  reads") rather than the full-object
  MCP calls.

- **When the question is "does property P hold across N sites",
  write the checker — do not dump the sites.** This is the one lever
  here that improves **correctness**, not merely cost, which is why
  it is worth stating separately from the narrowness rules.

  The failure is structural, not a lapse of attention: an eyeball
  sweep over a long list **silently self-limits** — it degrades into
  spot-checking exactly when the list is long enough to matter, and
  reports the same confident verdict either way. A checker does not.
  So report the checker's verdict, not the list it read; and if the
  property is worth verifying more than once, the script belongs
  under `.claude/tools/` with a test (see
  [skill tooling](skill-tooling.md) → "Cover them with stdlib
  `unittest`").

- **Never read a verbose-by-refresh log whole — tail it.** This is a
  distinct class from a build cascade, and it bites hardest because the
  output *looks* like a normal log. A `--watch`-style command re-prints
  its whole table on **every refresh**, so the file grows per poll
  rather than per fact, and only the **last** state informs anything.

  So: for CI waiting use `python3 .claude/tools/wait_for_checks.py`,
  which reports the terminal state and nothing else; for anything else
  in this class — container logs, a progress-bar installer, a
  re-rendering status table — tail it, don't read it. The same shape
  covers a cold `pnpm install`, whose output is nearly all registry
  retries and peer-dependency trees: route it through the quiet runner
  (`python3 .claude/tools/run_quiet.py -- pnpm --dir frontend install`).

  **A log tail's depth follows the log's HOMOGENEITY, not its length.** A
  crash-loop, a retry backoff or a poll loop repeats one line, so
  `--tail 5` is the whole signal; widen only when the tail is
  heterogeneous — a startup sequence, a stack trace, interleaved
  services. Start narrow and widen: re-reading a log is cheap, un-reading
  one is impossible. This is the same shape as taking `--files-only`
  before context on a search, applied to a transport the rules above do
  not reach — a container log is verbose by **repetition** rather than by
  cascade. It covers `docker logs --tail`, a systemd journal read,
  `kubectl logs --tail`, and `tail -n` on any service log alike.

- **After a formatter rewrites a file you are still editing, take ONE
  bounded read covering all the remaining edits' regions.** A formatter
  invalidates every line the session holds for that file, so the next
  anchored `Edit` needs its exact text again — and the
  "before the third slice, sum what you have read" rule
  (`context-economy-reading.md` → "Before the third slice") does not
  fire, because each re-read *feels* individually licensed: something
  just invalidated the previous one, so it reads as a fresh **first**
  read rather than a third slice. Cheaper still where possible: order
  the edits **before** the formatter runs, then let the hook reformat
  once at the end.

## Dry runs, scripts and checkers

- **A DRY RUN or expansion is verbose-on-success too.** The build-log rule above
  is stated by naming runners, and a reader checking `make -n` against that list
  sees `make` and then reasons that `-n` exempts it. It does not. The class by
  **shape** is *any command whose output is a program's own text rather than its
  result* — `make -n`, `make -p`, `git config --list`, `docker compose config` —
  and the follow-up is a grep of the captured log for the one line in question,
  never a read of the result.

  Why it sticks: you are asking a **targeted** question of a
  **whole-program** dump, so the ratio of wanted to bought lines is
  worst precisely when the target is most recursive. Through the
  wrapper plus a two-pattern grep of the log, the same question costs a
  few dozen tokens.

  Two things specific to a dry run, both counterintuitive: `make -n`
  still **executes** `$(MAKE)` sub-make lines, so it is not
  side-effect-free either (one measured `make -n demo` really did tear
  down the keyless collectors), and the cascade scales with the target's
  recursion depth rather than with the question — so the
  cheapest-looking target produces the fattest result.

- **Bound a probe or extraction script's output at both ends.** When
  probing an unfamiliar external API, go **through a filtering script**
  rather than a bare fetch: a bare `curl` of a catalogue returns every
  attribute block to extract a handful of ids. The mirror-image failure
  is a script whose anchors are too loose: an extraction slicing from a
  start marker to a far-off end marker returns mostly unrelated text.
  Print what you need, not the region it lives in.

- **A script you write is a tool-result generator, so give it the same
  narrowest-form discipline you give a search.** The rules above are
  written as if every payload arrives from someone else's command; the
  expensive ones increasingly arrive from a script authored moments
  earlier, and that authoring step is where the blind spot lives. The
  shape is always the same: the script correctly keeps a huge input out
  of context, then **dumps its own intermediate** instead of the answer.

  So, when you write one:

  - **Default to a ranked one-line-per-item summary**, and make detail
    an explicit flag. Not the reverse: a flag that must be remembered to
    *suppress* output is one that will be forgotten.
  - **Emit the answer shape, not the series.** If the question is "when
    did this change", print the change-point and its neighbors; if it is
    "what values occur", print the distinct values with counts.
  - **Park the full series in a scratchpad file** and slice it if the
    summary turns out to be wrong. That keeps the second look cheap
    instead of making the first one expensive.

- **Route Docker image operations away from context too.** A
  `docker compose pull` / `up` / `build` dumps a per-layer
  "Downloading / Extracting / Waiting" progress cascade — the same
  noise class as an unwrapped `cargo` build log.
  Pass **`--quiet-pull`** to `docker compose up` / `create` (it keeps
  the final per-image line and drops the layer churn); a bare
  `docker compose pull` takes plain **`--quiet`** instead. Note
  `--quiet-pull` silences only the *pull* — a target that falls back
  to **building** the image still emits a full BuildKit log, so route
  that one through `python3 .claude/tools/run_quiet.py -- …` (or add
  `--quiet-build`) when you're the one invoking it. This applies to
  shell you author in **skills and Makefile targets**, not just
  ad-hoc calls — though a Makefile recipe a human watches is the one
  place to leave a slow build's output visible, since a silent
  multi-minute build reads as a hang.

- **Don't hand-run a check a hook already owns.** `make lint`
  enforces line length (MD013 for Markdown, the "Lines over 80
  columns" hook for code); a manual `grep -nE '^.{81,}$'` pre-check
  over a doc / Markdown diff just re-buys that result into context.
  Trust the lint hook's output instead of a manual over-80 grep.

  **And a hand-rolled width check is not merely redundant — on this
  repo it is wrong.** `awk 'length($0)>80'` counts **bytes**, and an
  em-dash is three of them, so a compliant line of this repo's
  em-dash-heavy prose is flagged LONG, and refuting the false signal
  costs further calls. The gate owns line width; if you ever genuinely
  want a width probe outside it, it must be character-aware — never a
  byte-length tool.

  Same
  for validating edited JSON: an exit-code-only check
  (`python3 -m json.tool … >/dev/null`, or the check routed through
  `run_quiet`) confirms the file still parses without a full pretty-print
  echo — `json.tool` re-emits the **whole file** into context.
