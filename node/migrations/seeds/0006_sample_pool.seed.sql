-- cspell:word noqa

-- The seed for migration 6: a book sample at version 5, in a day made for it,
-- its stored_at off its default so a lost column cannot hide behind it. It is
-- the row the new checks are validated over. The seed runs before the
-- migration, so it cannot hold a pool sample; a Whirlpool's is written
-- through the sink and read back by the sink's Postgres test.

CREATE TABLE record_sample_20261201 PARTITION OF record_sample -- noqa: PRS
FOR VALUES FROM ('2026-12-01 00:00:00+00') TO ('2026-12-02 00:00:00+00');

INSERT INTO record_sample (
    run, seq, market, version_generation, version_count, version_mark, at,
    venue_time, received, base_decimals, quote_decimals, shape, kind, body,
    stored_at
) VALUES (
    1765000000000000, 10, 'kraken:ETH-USDC', 0, 6, 'sequence:41',
    '2026-12-01T00:00:14Z', NULL, '2026-12-01T00:00:13Z', 18, 6, 'book', NULL,
    '{
        "format": 1, "price_decimals": 2,
        "bids": [["18446744073709551615", "5"]], "asks": []
    }',
    '2026-12-01T00:00:15Z'
);
