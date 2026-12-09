-- cspell:word nonnulls

-- Migration 1: the manifest tables. What the node is told to watch, and the
-- log of every change made to it (docs/node.md, "The database"). Each check
-- refuses a row the node could not use, so a bad row fails at the insert.

CREATE TABLE manifest_asset (
    symbol TEXT PRIMARY KEY,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT symbol_shape CHECK (symbol ~ '^[A-Za-z][A-Za-z0-9]{1,9}$')
);

-- Two symbols that differ only by capitals would name one asset twice.
CREATE UNIQUE INDEX manifest_asset_symbol_ignoring_case
ON manifest_asset (lower(symbol));

CREATE TABLE manifest_chain (
    name TEXT PRIMARY KEY,
    kind TEXT NOT NULL,
    chain_id BIGINT,
    confirmations INTEGER NOT NULL DEFAULT 0,
    undo_depth INTEGER NOT NULL,
    poll_secs INTEGER,
    data_fee TEXT NOT NULL DEFAULT 'none',
    gas_asset TEXT NOT NULL REFERENCES manifest_asset (symbol),
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT name_shape CHECK (name ~ '^[a-z][a-z0-9]{1,19}$'),
    CONSTRAINT kind_shape CHECK (kind ~ '^[a-z][a-z0-9]{1,19}$'),
    CONSTRAINT chain_id_positive CHECK (chain_id > 0),
    CONSTRAINT confirmations_not_negative CHECK (confirmations >= 0),
    CONSTRAINT undo_depth_not_negative CHECK (undo_depth >= 0),
    CONSTRAINT poll_secs_positive CHECK (poll_secs > 0),
    CONSTRAINT data_fee_shape CHECK (data_fee ~ '^[a-z][a-z0-9_]{1,19}$')
);

CREATE TABLE manifest_token (
    asset TEXT NOT NULL REFERENCES manifest_asset (symbol),
    chain TEXT NOT NULL REFERENCES manifest_chain (name),
    address TEXT NOT NULL,
    decimals SMALLINT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (asset, chain),
    CONSTRAINT address_is_unique_on_chain UNIQUE (chain, address),
    CONSTRAINT address_shape CHECK (address ~ '^[0-9A-Za-z]{32,66}$'),
    CONSTRAINT hex_address_is_lower_case
    CHECK (address !~ '^0x' OR address = lower(address)),
    CONSTRAINT decimals_range CHECK (decimals BETWEEN 0 AND 36)
);

CREATE TABLE manifest_venue (
    name TEXT PRIMARY KEY,
    exchange TEXT NOT NULL,
    chain TEXT REFERENCES manifest_chain (name),
    contracts JSONB NOT NULL DEFAULT '{}',
    depth INTEGER,
    reconcile_secs INTEGER,
    active BOOLEAN NOT NULL DEFAULT TRUE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT exchange_shape
    CHECK (exchange ~ '^[a-z][a-z0-9]*(-[a-z0-9]+)*$'),
    CONSTRAINT name_is_derived
    CHECK (name = exchange || coalesce('-' || chain, '')),
    CONSTRAINT contracts_is_object
    CHECK (jsonb_typeof(contracts) = 'object'),
    CONSTRAINT contracts_need_a_chain
    CHECK (chain IS NOT NULL OR contracts = '{}'),
    CONSTRAINT depth_positive CHECK (depth > 0),
    CONSTRAINT reconcile_secs_positive CHECK (reconcile_secs > 0)
);

CREATE TABLE manifest_market (
    id TEXT PRIMARY KEY,
    venue TEXT NOT NULL REFERENCES manifest_venue (name),
    base TEXT NOT NULL REFERENCES manifest_asset (symbol),
    quote TEXT NOT NULL REFERENCES manifest_asset (symbol),
    address TEXT,
    base_decimals SMALLINT,
    quote_decimals SMALLINT,
    key_fee INTEGER,
    key_tick_spacing INTEGER,
    active BOOLEAN NOT NULL DEFAULT TRUE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT id_is_derived CHECK (
        id = venue || ':' || coalesce(address, base || '-' || quote)
    ),
    CONSTRAINT base_and_quote_differ CHECK (base <> quote),
    CONSTRAINT address_shape CHECK (address ~ '^[0-9A-Za-z]{32,66}$'),
    CONSTRAINT hex_address_is_lower_case
    CHECK (address !~ '^0x' OR address = lower(address)),
    CONSTRAINT decimals_come_as_a_pair
    CHECK (num_nonnulls(base_decimals, quote_decimals) IN (0, 2)),
    CONSTRAINT base_decimals_range
    CHECK (base_decimals BETWEEN 0 AND 36),
    CONSTRAINT quote_decimals_range
    CHECK (quote_decimals BETWEEN 0 AND 36),
    CONSTRAINT key_comes_as_a_pair
    CHECK (num_nonnulls(key_fee, key_tick_spacing) IN (0, 2)),
    CONSTRAINT key_fee_not_negative CHECK (key_fee >= 0),
    CONSTRAINT key_tick_spacing_positive CHECK (key_tick_spacing > 0)
);

CREATE TABLE manifest_fee (
    venue TEXT NOT NULL REFERENCES manifest_venue (name),
    market TEXT REFERENCES manifest_market (id),
    taker_ppb INTEGER NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT one_fee_per_scope
    UNIQUE NULLS NOT DISTINCT (venue, market),
    CONSTRAINT market_is_of_venue
    CHECK (market IS NULL OR starts_with(market, venue || ':')),
    CONSTRAINT taker_ppb_range
    CHECK (taker_ppb BETWEEN 0 AND 1000000000)
);

CREATE TABLE manifest_retention (
    venue TEXT REFERENCES manifest_venue (name),
    after_days INTEGER NOT NULL,
    keep TEXT NOT NULL,
    cuts_every_secs INTEGER,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT one_rule_per_age
    UNIQUE NULLS NOT DISTINCT (venue, after_days),
    CONSTRAINT keep_shape CHECK (keep ~ '^[a-z]{1,20}$'),
    CONSTRAINT after_days_not_negative CHECK (after_days >= 0),
    CONSTRAINT cuts_every_secs_positive CHECK (cuts_every_secs > 0)
);

CREATE TABLE manifest_change (
    id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    batch UUID NOT NULL,
    at TIMESTAMPTZ NOT NULL DEFAULT now(),
    command TEXT NOT NULL,
    tbl TEXT NOT NULL,
    row_key TEXT NOT NULL,
    before JSONB,
    after JSONB,
    build TEXT NOT NULL,
    note TEXT,
    CONSTRAINT something_changed
    CHECK (num_nonnulls(before, after) >= 1)
);
