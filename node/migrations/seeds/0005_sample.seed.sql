-- The seed for migration 5: a task-state row at version 4, its stored_at off
-- its default so a lost column cannot hide behind it. The seed runs before
-- the migration, so it cannot reach the sample table; a book sample is
-- written through the sink and read back by the sink's Postgres test.

INSERT INTO record_task_state (
    run, seq, task, kind, previous, state, failure, error, location, failures,
    at, stored_at
) VALUES (
    1765000000000000, 9, 'ingest:kraken', 'ingest', 'running', 'backoff',
    'panicked', 'index out of bounds', 'node/src/ingest.rs:7:9', 2,
    '2026-12-01T00:00:12Z', '2026-12-01T00:00:13Z'
);
