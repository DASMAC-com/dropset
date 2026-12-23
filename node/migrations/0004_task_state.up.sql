-- cspell:word noqa

-- Migration 4: the task-state table. One row per change of a supervised task's
-- state, kept for good, so a failing or parked task can be seen and charted
-- outside the log (docs/node/records.md, "The database"). Keyed by run and
-- sequence as the other record tables are. The state, kind and failure words
-- grow with the code and are checked there; the checks here hold only each
-- value's shape. No table refers to the manifest.

CREATE TABLE record_task_state (
    run BIGINT NOT NULL,
    seq BIGINT NOT NULL,
    task TEXT NOT NULL,
    kind TEXT NOT NULL,
    previous TEXT,
    state TEXT NOT NULL,
    failure TEXT,
    error TEXT,
    location TEXT,
    failures BIGINT NOT NULL,
    at TIMESTAMPTZ NOT NULL,
    stored_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (run, seq),
    CONSTRAINT task_length CHECK (char_length(task) BETWEEN 1 AND 200),
    CONSTRAINT kind_shape CHECK (kind ~ '^[a-z][a-z_]{0,39}$'),
    CONSTRAINT previous_shape CHECK (previous ~ '^[a-z][a-z_]{0,39}$'),
    CONSTRAINT state_shape CHECK (state ~ '^[a-z][a-z_]{0,39}$'),
    CONSTRAINT failure_shape CHECK (failure ~ '^[a-z][a-z_]{0,39}$'),
    CONSTRAINT error_length CHECK (char_length(error) BETWEEN 1 AND 300),
    CONSTRAINT location_length CHECK (char_length(location) BETWEEN 1 AND 500),
    CONSTRAINT failures_not_negative CHECK (failures >= 0)
);

-- A task's history newest first, and its state at a given time. Built
-- plainly, not CONCURRENTLY: that cannot run inside the migration's
-- transaction, and the table is new and empty, so the lock holds nothing up.
CREATE INDEX record_task_state_task_newest_first -- noqa: PG01
ON record_task_state (task, at DESC);
