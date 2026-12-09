-- Undoes migration 1: drops the eight manifest tables, newest first, so no
-- table is dropped while another still refers to it. The manifest and its
-- change log go with them (docs/node.md, "The database"). The case-blind
-- symbol index goes with its table: a separate DROP INDEX would have to be
-- CONCURRENTLY to pass the lint, which cannot run inside the migration's
-- transaction.

DROP TABLE manifest_change;
DROP TABLE manifest_retention;
DROP TABLE manifest_fee;
DROP TABLE manifest_market;
DROP TABLE manifest_venue;
DROP TABLE manifest_token;
DROP TABLE manifest_chain;
DROP TABLE manifest_asset;
