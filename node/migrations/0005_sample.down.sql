-- Undoes migration 5: drops the sample table, and with it every sample it
-- holds (docs/node/records.md, "The database"). Dropping it drops each day
-- partition the retention job made, which never detaches one. Each index
-- goes with its table.

DROP TABLE record_sample;
