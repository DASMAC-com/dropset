# Session costing

How a session's dollar figure is made, where it travels, and how it is
held to the bill. The rules for spending less are in
[`context-economy.md`](context-economy.md) → "Session length is itself a
cost lever" and "The levers"; this page covers only the
pricing.

## How a session is priced

A session is priced from its own transcript. Every reply records four
token counts: fresh input, output, cache read and cache write. Each
reply is priced at the configured rates of the model that sent it, and
sub-agents are priced the same way from their own transcripts. Replies
are counted once per message id, because a streamed reply is written
once per content block.

Rates come from the dev config's `models.rates` table. Each entry is
keyed by the model id and holds four dollars-per-million figures:
fresh `input`, `output`, `cache_read`, one-hour `cache_write_1h`. No
price is committed to the repo. A model with no entry is **refused**,
never priced at another model's rate: its tokens are left out of the
sum and named, and with no rated model (or an unreadable dev config)
the figure is withheld. A cold reload is priced only when every model
in it has an entry.

## Why prefix and turns drive cost

Every turn re-sends the whole conversation. The cached part of that
prefix replays at the cache-read rate, which is cheap but not free, so
a session costs roughly its average prefix times its turns, and cost
grows about quadratically with session length. A turn after a gap
longer than the one-hour cache TTL finds the cache gone and re-writes
the prefix at the cache-write rate: a **cold reload**, which the close
block counts and prices.

## The two substrates

A Bedrock session is billed by AWS. A subscription session is priced at the same
Bedrock rates, labelled `at Bedrock rates, not billed` in its cost block; the
metrics block carries no label. Its figure is what the work would have cost, and
it never enters the Bedrock total that is compared with the bill. The substrate
comes from the launch marker, never from the transcript's model id.

## The path

- **Transcript**: the token counts per reply, written by the harness.
- **Close block**: `session_metrics.py --cost-line`, which `close_session.py`
  appends to the issue. Its first row names each priced model's standing
  in the true-up record.
- **Digest**: `session_metrics.py digest`, written by the
  upkeep pass. It prices every session since the last digest, and its
  header carries the rate calibration.
- **Reconcile**: `fleet_cost.py reconcile` compares the metered Bedrock
  total with Cost Explorer over complete UTC days, and its `rates <day>`
  subcommand derives the rates the bill implies per model.
- **True-up record**: `true_up.py`, at
  `.claude/session-metrics/true-up.jsonl` in the base repo. The upkeep
  pass writes one row per settled day: the drift, and each billed model's
  verdict (`reproduced`, `missed`, `unjudged` when an unrecognized usage
  type billed, `unrated` when the model has no line), with the rates its
  bill implies. A day already recorded is replaced. A failed AWS read
  writes no row, and an older day is never written, because purged
  transcripts make it meter low.

A settled day is a complete UTC day at least two days old. The day
before today is provisional and is never recorded.

The record feeds two readers. A model's **standing** is judged on its
newest entry that reproduced or missed: `reproduced <day>` or
`missed on <day>`; a model billed only unjudged or unrated reads
`billed on <day>, never reproduced`, and one with no entry `unchecked`.
The close block's first row carries each priced model's standing. The
digest header adds three lines under its rate calibration: the drift
range over the seven days ending at the latest settled day, naming
each day missing from the record and flagging a flag held on two or
more consecutive days; each configured model's standing; and the line
to paste for a model unrated or missed. With no record file the drift
line reads `no record`.

## Pricing a new model

Add the model's entry to `models.rates` (the launch's rate warning still reads
`DROPSET_MODEL_RATES`, the same figures one line a model, until the shell moves
to the dev config). If its rates are not known, wait one settled day on which it
billed. The upkeep report and the digest header then print the exact line the
bill implies, for a model with no line or one whose line missed, ready to paste.
Nothing writes the runtime config for you.

## The two thresholds

- **A close estimate may run 1 to 2 percent under** the next digest's
  figure, because the turns after the close report are not in it.
- **A day's drift flags past 15 percent.** Drift is the metered Bedrock
  total against the billed total, after an allowance of about 8 percent
  for the permission classifier, which bills on the session's model and
  appears in no transcript. The digest names a flag that has held on
  consecutive days.
