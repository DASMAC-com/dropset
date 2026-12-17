-- cspell:word noqa
-- cspell:word nonnulls

-- Migration 2: the record tables. Four kinds of record kept for good: the
-- node's starts and stops, its gaps, each market's status changes and each
-- trade at a venue (docs/node.md, "The database"). Every row is keyed by its
-- run (the run's start in microseconds, a name, not a time to read) and its
-- sequence in that run, so a row written twice meets its own key: an insert
-- with ON CONFLICT DO NOTHING stores it once, where a plain insert is refused.
-- No table refers to the manifest: a market is stored as its id. A list that
-- grows with the code (event and status words) is checked in code; the checks
-- here hold only each value's shape.

CREATE TABLE record_node (
    run BIGINT NOT NULL,
    seq BIGINT NOT NULL,
    event TEXT NOT NULL,
    at TIMESTAMPTZ NOT NULL,
    version TEXT NOT NULL,
    build TEXT NOT NULL,
    stored_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (run, seq),
    CONSTRAINT event_shape CHECK (event ~ '^[a-z]{1,20}$'),
    CONSTRAINT version_length CHECK (char_length(version) BETWEEN 1 AND 200),
    CONSTRAINT build_length CHECK (char_length(build) BETWEEN 1 AND 200)
);

CREATE TABLE record_gap (
    run BIGINT NOT NULL,
    seq BIGINT NOT NULL,
    dropped_raw BIGINT NOT NULL,
    dropped_kept BIGINT NOT NULL,
    dropped_bytes BIGINT NOT NULL,
    first_seq BIGINT NOT NULL,
    last_seq BIGINT NOT NULL,
    dropped_from TIMESTAMPTZ NOT NULL,
    dropped_to TIMESTAMPTZ NOT NULL,
    stored_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (run, seq),
    CONSTRAINT dropped_raw_not_negative CHECK (dropped_raw >= 0),
    CONSTRAINT dropped_kept_not_negative CHECK (dropped_kept >= 0),
    CONSTRAINT dropped_bytes_not_negative CHECK (dropped_bytes >= 0),
    CONSTRAINT last_seq_not_below_first CHECK (last_seq >= first_seq)
);

CREATE TABLE record_status (
    run BIGINT NOT NULL,
    seq BIGINT NOT NULL,
    market TEXT NOT NULL,
    status TEXT NOT NULL,
    reason TEXT,
    previous TEXT,
    previous_reason TEXT,
    at TIMESTAMPTZ NOT NULL,
    stored_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (run, seq),
    CONSTRAINT market_length CHECK (char_length(market) BETWEEN 1 AND 200),
    CONSTRAINT status_shape CHECK (status ~ '^[a-z][a-z_]{0,39}$'),
    CONSTRAINT reason_shape CHECK (reason ~ '^[a-z][a-z_]{0,39}$'),
    CONSTRAINT previous_shape CHECK (previous ~ '^[a-z][a-z_]{0,39}$'),
    CONSTRAINT previous_reason_shape
    CHECK (previous_reason ~ '^[a-z][a-z_]{0,39}$')
);

-- A market's status at a given time, and its history newest first. Built
-- plainly, not CONCURRENTLY: that cannot run inside the migration's
-- transaction, and the table is new and empty, so the lock holds nothing up.
CREATE INDEX record_status_market_newest_first -- noqa: PG01
ON record_status (market, at DESC);

CREATE TABLE record_print (
    run BIGINT NOT NULL,
    seq BIGINT NOT NULL,
    market TEXT NOT NULL,
    version_generation BIGINT,
    version_count BIGINT,
    version_mark TEXT,
    venue_time TIMESTAMPTZ,
    received TIMESTAMPTZ NOT NULL,
    side TEXT NOT NULL,
    amount_base TEXT NOT NULL,
    amount_quote TEXT NOT NULL,
    base_decimals SMALLINT NOT NULL,
    quote_decimals SMALLINT NOT NULL,
    trade_id TEXT,
    stored_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (run, seq),
    CONSTRAINT market_length CHECK (char_length(market) BETWEEN 1 AND 200),
    CONSTRAINT version_comes_whole CHECK (
        num_nonnulls(version_generation, version_count, version_mark)
        IN (0, 3)
    ),
    CONSTRAINT version_generation_not_negative
    CHECK (version_generation >= 0),
    CONSTRAINT version_count_not_negative CHECK (version_count >= 0),
    CONSTRAINT version_mark_length
    CHECK (char_length(version_mark) BETWEEN 1 AND 200),
    CONSTRAINT side_shape CHECK (side ~ '^[a-z][a-z_]{0,39}$'),
    CONSTRAINT amount_base_shape
    CHECK (amount_base ~ '^(0|[1-9][0-9]{0,38})$'),
    CONSTRAINT amount_quote_shape
    CHECK (amount_quote ~ '^(0|[1-9][0-9]{0,38})$'),
    CONSTRAINT base_decimals_range CHECK (base_decimals BETWEEN 0 AND 36),
    CONSTRAINT quote_decimals_range CHECK (quote_decimals BETWEEN 0 AND 36),
    CONSTRAINT trade_id_length CHECK (char_length(trade_id) BETWEEN 1 AND 200)
);

-- A market's trades between two times, and its latest. No uniqueness on
-- (market, trade_id): a venue can resend a trade, and a unique rule would
-- turn that into a refused batch. Built plainly, as the status index is.
CREATE INDEX record_print_market_newest_first -- noqa: PG01
ON record_print (market, received DESC);
