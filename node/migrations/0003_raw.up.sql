-- cspell:word noqa

-- Migration 3: the raw tables. Each message exactly as a venue sent it: an
-- exchange's kept as long as the retention rules say, a chain's kept for good
-- (docs/node/records.md, "The database"). They are for looking back and for
-- replay, not analysis, so they carry little built for querying. Keyed, like
-- the other record tables, by run and sequence, so a batch written twice
-- stores once.
--
-- The exchange table is cut into one partition per UTC day, named
-- record_raw_exchange_YYYYMMDD. This file makes none: the node's retention job
-- makes today's and the next seven days' at each run, and drops a day whole
-- once every venue has let it go. There is no default partition, so a row for
-- a day not yet made is refused, and the sink answers that as storage not yet
-- available rather than as a bad row. PostgreSQL requires the partition column
-- in the key; a batch written twice carries the same received, so it still
-- meets its own key.
--
-- The SQL lint does not parse this statement's PARTITION BY, so the statement
-- is marked unparsable to it; PostgreSQL itself runs it in the container
-- tests.

CREATE TABLE record_raw_exchange ( -- noqa: PRS
    run BIGINT NOT NULL,
    seq BIGINT NOT NULL,
    venue TEXT NOT NULL,
    market TEXT,
    received TIMESTAMPTZ NOT NULL,
    bytes BYTEA COMPRESSION lz4 NOT NULL,
    stored_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (received, run, seq),
    CONSTRAINT venue_length CHECK (char_length(venue) BETWEEN 1 AND 100),
    CONSTRAINT market_length CHECK (char_length(market) BETWEEN 1 AND 200)
) PARTITION BY RANGE (received);

-- The one index beyond the key: a block-range index on received, small,
-- since rows arrive in time order. Built plainly, not CONCURRENTLY: that
-- cannot run inside the migration's transaction, and the table is new and
-- empty. Each partition the job makes takes it on.
CREATE INDEX record_raw_exchange_received -- noqa: PG01
ON record_raw_exchange USING brin (received);

CREATE TABLE record_raw_chain (
    run BIGINT NOT NULL,
    seq BIGINT NOT NULL,
    venue TEXT NOT NULL,
    market TEXT,
    received TIMESTAMPTZ NOT NULL,
    bytes BYTEA COMPRESSION lz4 NOT NULL,
    stored_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (run, seq),
    CONSTRAINT venue_length CHECK (char_length(venue) BETWEEN 1 AND 100),
    CONSTRAINT market_length CHECK (char_length(market) BETWEEN 1 AND 200)
);

-- A market's chain events between two times. Built plainly, as above.
CREATE INDEX record_raw_chain_market_received -- noqa: PG01
ON record_raw_chain (market, received);
