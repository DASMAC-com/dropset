-- The telemetry job (T1 to T12): a schema of functions owned by node_stats,
-- which build the day's readings as JSON and write each to the readings
-- bucket, and two daily pg_cron jobs. Nothing here resets the statement
-- counters. A hand change of the schema's owner is put back by dropping it:
-- it holds functions only, made again below.
DO $$
BEGIN
  IF EXISTS (SELECT FROM pg_namespace WHERE nspname = 'telemetry'
  AND nspowner <> 'node_stats'::regrole) THEN
    DROP SCHEMA telemetry CASCADE;
  END IF;
END
$$;

-- The master may act as node_stats, to make its schema and functions and for
-- the collect job to switch to it, but inherits none of its rights.
-- 60-stats-role.sql keeps it, as it keeps every grant of node_stats to the
-- master.
-- The linter's grammar has no grant options.
-- noqa: disable=PRS
GRANT node_stats TO current_user WITH INHERIT FALSE, SET TRUE;
-- noqa: enable=PRS

CREATE SCHEMA IF NOT EXISTS telemetry AUTHORIZATION node_stats;

-- What the export needs: its two schemas and its two functions, granted as
-- their owner, whatever their signatures in this extension version.
DO $$
DECLARE
  o record;
BEGIN
  FOR o IN
    SELECT pg_get_userbyid(n.nspowner) AS owner, n.nspname
    FROM pg_namespace n
    WHERE n.nspname IN ('aws_s3', 'aws_commons')
  LOOP
    PERFORM pg_temp.node_read_as(o.owner, format(
    'GRANT USAGE ON SCHEMA %I TO node_stats', o.nspname));
  END LOOP;
  FOR o IN
    SELECT pg_get_userbyid(p.proowner) AS owner, p.oid::regprocedure AS fn
    FROM pg_proc p
    JOIN pg_namespace n ON n.oid = p.pronamespace
    WHERE (n.nspname = 'aws_s3' AND p.proname = 'query_export_to_s3')
    OR (n.nspname = 'aws_commons' AND p.proname = 'create_s3_uri')
  LOOP
    PERFORM pg_temp.node_read_as(o.owner, format(
    'GRANT EXECUTE ON FUNCTION %s TO node_stats', o.fn));
  END LOOP;
END
$$;

-- The functions are made as node_stats, so it owns them.
SET LOCAL ROLE node_stats;

-- The statements reading (K1, W1 to W3): the 200 statements of this
-- database with the greatest total time, then one sum of every other. The
-- counters are Postgres's running totals; no difference is worked out here.
CREATE OR REPLACE FUNCTION telemetry.statements_reading()
RETURNS jsonb
LANGUAGE sql
STABLE
SET search_path = pg_catalog
AS $$
  WITH s AS (
    SELECT
      left(q.query, 1000) AS text,
      pg_get_userbyid(q.userid) AS role,
      q.calls,
      q.total_exec_time,
      q.mean_exec_time,
      q.rows,
      q.shared_blks_read,
      q.shared_blks_hit,
      q.shared_blk_read_time,
      q.shared_blk_write_time,
      q.shared_blks_dirtied,
      q.wal_bytes,
      row_number() OVER (ORDER BY q.total_exec_time DESC) AS rank
    FROM public.pg_stat_statements AS q
    INNER JOIN pg_database AS d ON q.dbid = d.oid
    WHERE d.datname = current_database()
  )
  SELECT jsonb_build_object(
    'version', 1,
    'taken_at', to_char(
      now() AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS"Z"'
    ),
    'sql_hash',
    '__SQL_HASH__',
    'statements', coalesce((
      SELECT jsonb_agg(jsonb_build_object(
        'text', s.text,
        'role', s.role,
        'calls', s.calls,
        'total_ms', round(s.total_exec_time::numeric, 3),
        'mean_ms', round(s.mean_exec_time::numeric, 3),
        'rows', s.rows,
        'blocks_read', s.shared_blks_read,
        'blocks_hit', s.shared_blks_hit,
        'io_read_ms', round(s.shared_blk_read_time::numeric, 3),
        'io_write_ms', round(s.shared_blk_write_time::numeric, 3),
        'blocks_dirtied', s.shared_blks_dirtied,
        'wal_bytes', s.wal_bytes
      ) ORDER BY s.rank)
      FROM s WHERE s.rank <= 200
    ), '[]'::jsonb),
    'rest', (
      SELECT jsonb_build_object(
        'count', count(*),
        'calls', coalesce(sum(s.calls), 0),
        'total_ms', round(coalesce(sum(s.total_exec_time), 0)::numeric, 3),
        'rows', coalesce(sum(s.rows), 0),
        'blocks_read', coalesce(sum(s.shared_blks_read), 0),
        'blocks_hit', coalesce(sum(s.shared_blks_hit), 0),
        'io_read_ms', round(
          coalesce(sum(s.shared_blk_read_time), 0)::numeric, 3
        ),
        'io_write_ms', round(
          coalesce(sum(s.shared_blk_write_time), 0)::numeric, 3
        ),
        'blocks_dirtied', coalesce(sum(s.shared_blks_dirtied), 0),
        'wal_bytes', coalesce(sum(s.wal_bytes), 0)
      )
      FROM s WHERE s.rank > 200
    )
  )
$$;

-- The sizes reading (Z1 to Z4): the database, every table of the reader
-- schema (each day partition under its own name) and every index there with
-- its use count. A table never analyzed (a partitioned parent among them)
-- has the row estimate -1, as Postgres keeps it.
CREATE OR REPLACE FUNCTION telemetry.sizes_reading()
RETURNS jsonb
LANGUAGE sql
STABLE
SET search_path = pg_catalog
AS $$
  SELECT jsonb_build_object(
    'version', 1,
    'taken_at', to_char(
      now() AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS"Z"'
    ),
    'sql_hash',
    '__SQL_HASH__',
    'database_bytes', pg_database_size(current_database()),
    'tables', coalesce((
      SELECT jsonb_agg(jsonb_build_object(
        'name', c.relname,
        'rows_estimate', c.reltuples::bigint,
        'table_bytes', pg_table_size(c.oid),
        'index_bytes', pg_indexes_size(c.oid)
      ) ORDER BY c.relname)
      FROM pg_class AS c
      INNER JOIN pg_namespace AS n ON c.relnamespace = n.oid
      WHERE n.nspname = '__SCHEMA__' AND c.relkind IN ('r', 'p')
    ), '[]'::jsonb),
    'indexes', coalesce((
      SELECT jsonb_agg(jsonb_build_object(
        'name', i.indexrelname,
        'table', i.relname,
        'bytes', pg_relation_size(i.indexrelid),
        'scans', i.idx_scan
      ) ORDER BY i.indexrelname)
      FROM pg_stat_all_indexes AS i
      WHERE i.schemaname = '__SCHEMA__'
    ), '[]'::jsonb)
  )
$$;

-- T6, T7: writes each reading to <kind>/<YYYY-MM-DD>.json, the day in UTC,
-- with the caller's own rights (no SECURITY DEFINER). Each kind is its own
-- block, so a failure leaves no object for that kind's day and does not stop
-- the other; once both are tried, any failure is raised, each kind's error
-- named, so the job's run reads failed with the reason (an object written
-- stays). Where aws_s3 is absent (a database off AWS) it writes nothing and
-- says so, without an error; the readings still come from the two functions
-- above. The CSV options use two control characters as quote
-- and delimiter, so the one JSON column is written as it stands.
CREATE OR REPLACE FUNCTION telemetry.collect()
RETURNS text
LANGUAGE plpgsql
SET search_path = pg_catalog
AS $$
DECLARE
  day text := to_char(now() AT TIME ZONE 'UTC', 'YYYY-MM-DD');
  kind text;
  wrote text[] := '{}';
  failed text[] := '{}';
BEGIN
  IF to_regnamespace('aws_s3') IS NULL THEN
    RETURN 'aws_s3 absent: no reading written';
  END IF;
  FOREACH kind IN ARRAY ARRAY['statements', 'sizes'] LOOP
    BEGIN
      EXECUTE 'SELECT aws_s3.query_export_to_s3($1, '
      || 'aws_commons.create_s3_uri($2, $3, $4), $5)'
      USING format('SELECT telemetry.%I_reading()::text', kind),
      '__BUCKET__', format('%s/%s.json', kind, day), '__REGION__',
      format('format csv, delimiter %L, quote %L', chr(2), chr(1));
      wrote := wrote || kind;
    EXCEPTION WHEN OTHERS THEN
      failed := failed || format('%s: %s', kind, SQLERRM);
    END;
  END LOOP;
  IF cardinality(failed) > 0 THEN
    RAISE EXCEPTION 'telemetry %: failed %', day,
    array_to_string(failed, '; ');
  END IF;
  RETURN format('%s: wrote %s', day, array_to_string(wrote, ', '));
END
$$;

-- T1: node_stats alone holds a right in the schema and its functions. Every
-- other grantee's, PUBLIC's default EXECUTE included, is revoked, so node and
-- node_read hold none, and a hand grant is put back.
DO $$
DECLARE
  g record;
BEGIN
  FOR g IN
    SELECT DISTINCT a.grantee FROM pg_namespace n,
    aclexplode(coalesce(n.nspacl, acldefault('n', n.nspowner))) a
    WHERE n.nspname = 'telemetry' AND a.grantee <> n.nspowner
  LOOP
    EXECUTE format('REVOKE ALL ON SCHEMA telemetry FROM %s',
    CASE WHEN g.grantee = 0 THEN 'PUBLIC'
    ELSE quote_ident(pg_get_userbyid(g.grantee)) END);
  END LOOP;
  FOR g IN
    SELECT DISTINCT p.oid::regprocedure AS fn, a.grantee FROM pg_proc p,
    aclexplode(coalesce(p.proacl, acldefault('f', p.proowner))) a
    WHERE p.pronamespace = 'telemetry'::regnamespace
    AND a.grantee <> p.proowner
  LOOP
    EXECUTE format('REVOKE ALL ON FUNCTION %s FROM %s', g.fn,
    CASE WHEN g.grantee = 0 THEN 'PUBLIC'
    ELSE quote_ident(pg_get_userbyid(g.grantee)) END);
  END LOOP;
END
$$;

RESET ROLE;

-- T8, K3, T9: the two daily jobs, in this database, each set to its declared
-- schedule and command and made active, so a hand edit or drop is put back.
-- The master owns them: pg_cron runs a job as a background worker, which a
-- role that cannot log in may not open, so the collect job switches to
-- node_stats itself. The trim sees only the master's own jobs' runs (pg_cron's
-- row security), which are these two; a run that never ended goes by its
-- start. Until pg_cron is made (50-extensions.sql) this only notes the skip.
DO $$
DECLARE
  j record;
  id bigint;
BEGIN
  IF to_regnamespace('cron') IS NULL THEN
    RAISE NOTICE 'pg_cron absent: telemetry jobs not scheduled';
    RETURN;
  END IF;
  FOR j IN
    SELECT * FROM (VALUES
    ('telemetry-collect', '10 0 * * *',
    'SET ROLE node_stats; SELECT telemetry.collect()'),
    ('telemetry-trim-cron-history', '20 0 * * *',
    'DELETE FROM cron.job_run_details WHERE coalesce(end_time, '
    || 'start_time) < now() - interval ''30 days''')
    ) AS v (name, schedule, command)
  LOOP
    id := cron.schedule_in_database(j.name, j.schedule, j.command,
    current_database());
    PERFORM cron.alter_job(id, schedule := j.schedule,
    command := j.command, database := current_database(),
    active := true);
  END LOOP;
END
$$;
