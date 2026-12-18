-- The seed for migration 3: one record of each kind at version 2, each
-- stored_at off its default so a lost column cannot hide behind it. The seed
-- runs before the migration, so it cannot reach the raw tables or make a day
-- partition; the Postgres tests make one through the retention job.

INSERT INTO record_node (run, seq, event, at, version, build, stored_at)
VALUES (
    1765000000000000, 1, 'started', '2026-12-01T00:00:00Z', '0.1.0', 'abc',
    '2026-12-01T00:00:01Z'
);

INSERT INTO record_gap (
    run, seq, dropped_raw, dropped_kept, dropped_bytes, first_seq, last_seq,
    dropped_from, dropped_to, stored_at
) VALUES (
    1765000000000000, 2, 3, 0, 120, 3, 5, '2026-12-01T00:00:02Z',
    '2026-12-01T00:00:03Z', '2026-12-01T00:00:04Z'
);

INSERT INTO record_status (
    run, seq, market, status, reason, previous, previous_reason, at, stored_at
) VALUES (
    1765000000000000, 6, 'kraken:ETH-USDC', 'live', NULL, 'syncing', NULL,
    '2026-12-01T00:00:05Z', '2026-12-01T00:00:06Z'
);

INSERT INTO record_print (
    run, seq, market, version_generation, version_count, version_mark,
    venue_time, received, side, amount_base, amount_quote, base_decimals,
    quote_decimals, trade_id, stored_at
) VALUES (
    1765000000000000, 7, 'kraken:ETH-USDC', 0, 12, 'sequence:12',
    '2026-12-01T00:00:07Z', '2026-12-01T00:00:08Z', 'buy_base', '1000000',
    '3000000000', 6, 6, 't-1', '2026-12-01T00:00:09Z'
);
