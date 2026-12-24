-- cspell:word noqa

-- Migration 5: the sample table. Each row is the whole book the node held for
-- one market at one instant, copied by the sampler every sample interval, and
-- kept for good: once the exchange raw rows are let go, the samples are the
-- only stored picture of each book (docs/node/records.md, "The database").
-- Keyed, like the other record tables, by run and sequence, so a batch written
-- twice stores once.
--
-- One table holds every shape of sample. `shape` names it and `body` holds
-- it, under a check of its own per shape; `kind` is null on a book. The table
-- admits only the shapes and kinds it has a check for: this file admits the
-- book alone and no kind. Admitting another is a later migration that adds
-- that shape's body check and replaces the named `shape_known` and
-- `kind_known` checks, which leaves the table's rows where they are.
--
-- A book body is `format` (1), `price_decimals` and the two level lists,
-- `bids` and `asks`, each level a pair of price and size, best first. Both are
-- strings of digits: a price is 64 bits unsigned, more than BIGINT holds, and
-- a JSON number past 2^53 is misread by many readers.
--
-- The table is cut into one partition per UTC day of `at`, named
-- record_sample_YYYYMMDD. This file makes none: the retention job makes
-- today's and the next seven days' in the run that makes the exchange raw
-- table's. There is no default partition, so a sample for a day not yet made
-- is refused, and the sink answers that as storage not yet available. The
-- partition column leads the key, as PostgreSQL requires; a batch written
-- twice carries the same `at`, so it still meets its own key.
--
-- The SQL lint does not parse this statement's PARTITION BY, so the statement
-- is marked unparsable to it; PostgreSQL itself runs it in the container
-- tests.

CREATE TABLE record_sample ( -- noqa: PRS
    run BIGINT NOT NULL,
    seq BIGINT NOT NULL,
    market TEXT NOT NULL,
    version_generation BIGINT NOT NULL,
    version_count BIGINT NOT NULL,
    version_mark TEXT NOT NULL,
    at TIMESTAMPTZ NOT NULL,
    venue_time TIMESTAMPTZ,
    received TIMESTAMPTZ NOT NULL,
    base_decimals SMALLINT NOT NULL,
    quote_decimals SMALLINT NOT NULL,
    shape TEXT NOT NULL,
    kind TEXT,
    body JSONB NOT NULL,
    stored_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (at, run, seq),
    CONSTRAINT market_length CHECK (char_length(market) BETWEEN 1 AND 200),
    CONSTRAINT version_generation_not_negative
    CHECK (version_generation >= 0),
    CONSTRAINT version_count_not_negative CHECK (version_count >= 0),
    CONSTRAINT version_mark_length
    CHECK (char_length(version_mark) BETWEEN 1 AND 200),
    CONSTRAINT base_decimals_range CHECK (base_decimals BETWEEN 0 AND 36),
    CONSTRAINT quote_decimals_range CHECK (quote_decimals BETWEEN 0 AND 36),
    CONSTRAINT shape_known CHECK (shape IN ('book')),
    -- No kind is admitted yet; the migration admitting one lists them here.
    CONSTRAINT kind_known CHECK (kind IS NULL),
    -- A book has no kind, and every other shape has one.
    CONSTRAINT kind_with_shape CHECK ((shape = 'book') = (kind IS NULL)),
    -- A body whose field is missing reads as null, which a check passes, so
    -- the whole test must be true.
    CONSTRAINT book_body CHECK (
        shape <> 'book'
        OR (
            jsonb_typeof(body -> 'format') = 'number'
            AND jsonb_typeof(body -> 'price_decimals') = 'number'
            AND jsonb_typeof(body -> 'bids') = 'array'
            AND jsonb_typeof(body -> 'asks') = 'array'
        ) IS TRUE
    )
) PARTITION BY RANGE (at);

-- A block-range index on at, small, since samples arrive in time order, and
-- one on (market, at) for a market's samples between two times. Built
-- plainly, not CONCURRENTLY: that cannot run inside the migration's
-- transaction, and the table is new and empty. Each partition the job makes
-- takes both on.
CREATE INDEX record_sample_at -- noqa: PG01
ON record_sample USING brin (at);

CREATE INDEX record_sample_market_at -- noqa: PG01
ON record_sample (market, at);
