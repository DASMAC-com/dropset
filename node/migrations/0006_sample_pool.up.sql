-- no-transaction

-- Migration 6: the sample table admits a pool, and the first pool kind, an
-- Orca Whirlpool (docs/node/records.md, "The database"). No column is added
-- and no row is rewritten: a pool sample fills the same columns as a book's,
-- its `kind` naming the pool's kind and its `body` holding what a quote reads.
--
-- A pool body, of any kind, is an object carrying `format`, a whole number
-- from 1. A Whirlpool's also carries the keys `whirlpool_body` lists. That
-- check holds their JSON types, at most six arrays, each array's state word,
-- and at most 88 ticks in a present array; it reads no tick's and no pool
-- value. A path that meets the wrong type answers null, not an error, and
-- each whole test must be true, so a missing or misshapen key is refused by
-- the check's name.
--
-- The checks are added unvalidated in one short transaction and validated
-- after it commits: validating reads every stored row, and does so under a
-- lock that lets reads and inserts through only once the exclusive lock of
-- the first step is gone. So this file runs outside the one transaction the
-- others get. Every step can run twice: a file cut short between the two is
-- applied again from the top.

BEGIN;

ALTER TABLE record_sample DROP CONSTRAINT IF EXISTS shape_known;
ALTER TABLE record_sample DROP CONSTRAINT IF EXISTS kind_known;
ALTER TABLE record_sample DROP CONSTRAINT IF EXISTS pool_body;
ALTER TABLE record_sample DROP CONSTRAINT IF EXISTS whirlpool_body;

ALTER TABLE record_sample ADD CONSTRAINT shape_known
CHECK (shape IN ('book', 'pool')) NOT VALID;

-- Null on a book, which passes; `kind_with_shape` holds the two together.
ALTER TABLE record_sample ADD CONSTRAINT kind_known
CHECK (kind IN ('whirlpool')) NOT VALID;

ALTER TABLE record_sample ADD CONSTRAINT pool_body CHECK (
    shape <> 'pool'
    OR jsonb_path_exists(
        body,
        'strict $.format ? (@ >= 1 && @.floor() == @)',
        '{}',
        TRUE
    ) IS TRUE
) NOT VALID;

ALTER TABLE record_sample ADD CONSTRAINT whirlpool_body CHECK (
    kind IS NULL
    OR kind <> 'whirlpool'
    OR (
        jsonb_typeof(body -> 'pool') = 'object'
        AND jsonb_typeof(body -> 'arrays') = 'array'
        AND jsonb_typeof(body -> 'oracle') IN ('object', 'null')
        AND jsonb_typeof(body -> 'transfer_fee_a') IN ('object', 'null')
        AND jsonb_typeof(body -> 'transfer_fee_b') IN ('object', 'null')
        AND jsonb_typeof(body -> 'epoch') = 'string'
        AND jsonb_typeof(body -> 'base_is_a') = 'boolean'
        AND jsonb_typeof(body -> 'chain_time') = 'number'
        AND jsonb_typeof(body -> 'chain_time_read') = 'number'
        AND jsonb_path_exists(
            body, 'strict $.arrays ? (@.size() <= 6)', '{}', TRUE
        )
        -- The arrays that pass the test are all of them.
        AND jsonb_path_query_array(
            body,
            'strict $.arrays[*] ? (
                @.state == "absent" || @.state == "pending"
                || (@.state == "present" && @.ticks.type() == "array"
                    && @.ticks.size() <= 88)
            )',
            '{}',
            TRUE
        ) = body -> 'arrays'
    ) IS TRUE
) NOT VALID;

COMMIT;

ALTER TABLE record_sample VALIDATE CONSTRAINT shape_known;
ALTER TABLE record_sample VALIDATE CONSTRAINT kind_known;
ALTER TABLE record_sample VALIDATE CONSTRAINT pool_body;
ALTER TABLE record_sample VALIDATE CONSTRAINT whirlpool_body;
