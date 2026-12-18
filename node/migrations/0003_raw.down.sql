-- cspell:word relispartition

-- Undoes migration 3: drops the two raw tables, and with them every raw
-- message they hold (docs/node/records.md, "The database"). Dropping the
-- exchange table drops each day partition the retention job made. A day the
-- job detached and had not yet dropped is no longer a partition, so it is
-- dropped by name here, whatever days there are. Each index goes with its
-- table.

DO $$
DECLARE
    day_table TEXT;
BEGIN
    FOR day_table IN
        SELECT c.relname FROM pg_class AS c
        WHERE
            c.relnamespace = 'public'::regnamespace
            AND c.relkind = 'r'
            AND c.relname ~ '^record_raw_exchange_[0-9]{8}$'
            AND NOT c.relispartition
    LOOP
        EXECUTE format('DROP TABLE %I', day_table);
    END LOOP;
END
$$;

DROP TABLE record_raw_chain;
DROP TABLE record_raw_exchange;
