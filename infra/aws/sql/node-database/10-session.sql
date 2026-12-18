-- The transaction's own bounds: a deploy waits at most this long on a lock,
-- and no statement runs longer than this.
SET LOCAL lock_timeout = '10s';

SET LOCAL statement_timeout = '20s';
