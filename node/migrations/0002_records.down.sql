-- Undoes migration 2: drops the four record tables, and with them every record
-- they hold (docs/node.md, "The database"). No table refers to another, so the
-- order is free; each index goes with its table, since a separate DROP INDEX
-- would have to be CONCURRENTLY to pass the lint, which cannot run inside the
-- migration's transaction.

DROP TABLE record_print;
DROP TABLE record_status;
DROP TABLE record_gap;
DROP TABLE record_node;
