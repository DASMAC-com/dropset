# Captured venue frames

Raw frames and REST replies from the public, unauthenticated feeds of Kraken
and Coinbase Advanced Trade. No API key was used. The 2026-12-21 files were
written by
`cargo run -p dropset-feeds --features http --example capture_venue_frames`
(see that file's header), each run opening at most one socket per venue. The
2026-11-25 books came from its predecessor, which opened all its sockets in
one run; the tool takes each book feed in a run of its own.

Each line is `<receive unix micros>\t<text>`, the frame or reply text byte
for byte as received. A REST reply is one line.

## The books, 2026-11-25

Captured from 00:53 UTC, all sockets at once.

| File                                 | Feed                                                    | Pairs                                              |
| ------------------------------------ | ------------------------------------------------------- | -------------------------------------------------- |
| `kraken_book_depth10.tsv`            | Kraken WebSocket v2 `book`, depth 10                    | `EURC/USD`, `EURC/EUR`, `TGBP/USD`                 |
| `kraken_book_depth100.tsv`           | Kraken WebSocket v2 `book`, depth 100                   | same                                               |
| `coinbase_advanced_trade_level2.tsv` | Coinbase `level2`, with `heartbeats` on the same socket | `EURC-USDC`, `TGBP-USDC`, `XSGD-USDC`, `AUDD-USDC` |

The capture ran until every pair had at least 200 updates. To keep the repo
small, each file keeps, per pair, its acknowledgement, its snapshot and its
first 200 update messages, and ends at the last such frame. Status and
heartbeat frames in that span are kept. Frames are dropped whole and never
edited, so every pair's frames are an unbroken prefix of what it received and
replay from its snapshot. What they lack:

- The trim leaves gaps in the Coinbase file's `sequence_num`, which numbers
  every frame on the socket; the whole stretch below has none.
- The Kraken `instrument` snapshot the depth-10 socket received was dropped
  (it is on file whole below). The precision fields it gave were:

| Pair       | `price_precision` | `qty_precision` | `price_increment` |
| ---------- | ----------------- | --------------- | ----------------- |
| `EURC/EUR` | 4                 | 8               | 0.0001            |
| `EURC/USD` | 5                 | 8               | 0.00001           |
| `TGBP/USD` | 5                 | 8               | 0.00001           |

`node/tests/kraken_book_checksum.rs` replays both Kraken files and reproduces
every `checksum` in them.

## Trades, listings, refusals and a whole stretch, 2026-12-21

Captured from 21:54 UTC, untrimmed: every file holds every frame from
connect to its stop.

| File                                 | What it holds                                                                                                                     |
| ------------------------------------ | --------------------------------------------------------------------------------------------------------------------------------- |
| `kraken_trade.tsv`                   | Kraken `trade` with `snapshot`, `EURC/USD`, `EURC/EUR`, `TGBP/USD`: the status frame, the ack, the snapshot, 10 minutes of prints |
| `coinbase_market_trades.tsv`         | Coinbase `market_trades` with `heartbeats`, `EURC-USDC`, `TGBP-USDC`: both acknowledgements, the snapshot, 10 minutes of prints   |
| `kraken_trade_refused.tsv`           | Kraken `trade` subscribe for `NOSUCH/USD`: the status frame and the failed ack                                                    |
| `coinbase_market_trades_refused.tsv` | Coinbase `market_trades` subscribe for `NOSUCH-USDC`: its one answer in a minute                                                  |
| `kraken_instrument.tsv`              | Kraken `instrument` with `snapshot`: the status frame, the ack and the snapshot of every asset and pair                           |
| `kraken_asset_pairs.tsv`             | Kraken REST `AssetPairs?pair=EURCUSD,EURCEUR,TGBPUSD`                                                                             |
| `coinbase_product_eurc_usdc.tsv`     | Coinbase REST `/api/v3/brokerage/market/products/EURC-USDC`                                                                       |
| `coinbase_product_tgbp_usdc.tsv`     | Coinbase REST `/api/v3/brokerage/market/products/TGBP-USDC`                                                                       |
| `coinbase_level2.tsv`                | Coinbase `level2` with `heartbeats`, `EURC-USDC`, `TGBP-USDC`, from connect until each had 40 updates                             |
| `coinbase_level2_gap.tsv`            | `coinbase_level2.tsv` with line 91, one `l2_data` update, removed after capture                                                   |

What they show, and what they lack:

- In the 10 minutes, `TGBP/USD` printed nothing live on Kraken and `TGBP-USDC`
  printed in two update events on Coinbase; the Kraken snapshot carries
  `TGBP/USD`'s recent prints. Both venues printed live on their `EURC`
  products, so a print's shape is on file and no busier product was added.
- Coinbase does not refuse an unknown product: the subscribe is answered with a
  `subscriptions` frame listing nothing, and no `error` frame follows.
- The Kraken `instrument` snapshot lists every pair on the venue, about
  570 KB; it is kept whole, as received. The capture stops at the snapshot,
  so the file holds no `instrument` update.

`node/tests/coinbase_sequence.rs` asserts the whole stretch's `sequence_num`
runs from 0 with no gap and that the gap copy has exactly one.
