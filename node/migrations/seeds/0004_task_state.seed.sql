-- The seed for migration 4: a chain raw row at version 3, its stored_at off
-- its default so a lost column cannot hide behind it. The seed runs before
-- the migration, so it cannot reach the task-state table; its rows are
-- written and read back by the Postgres record test.

INSERT INTO record_raw_chain (
    run, seq, venue, market, received, bytes, stored_at
) VALUES (
    1765000000000000, 8, 'aerodrome-base', 'aerodrome-base:WETH-USDC',
    '2026-12-01T00:00:10Z', '\x00ff'::bytea, '2026-12-01T00:00:11Z'
);
