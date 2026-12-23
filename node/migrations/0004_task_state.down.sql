-- Undoes migration 4: drops the task-state table, and with it every state
-- change it holds (docs/node/records.md, "The database"). Its index goes with
-- it.

DROP TABLE record_task_state;
