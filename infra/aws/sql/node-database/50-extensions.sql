-- The statement statistics, the job scheduler and the S3 export, each made
-- when missing, so a hand drop is put back. aws_s3 brings aws_commons, which
-- it needs.
CREATE EXTENSION IF NOT EXISTS pg_stat_statements;

CREATE EXTENSION IF NOT EXISTS aws_s3 CASCADE;

-- pg_cron can be made only once the instance has loaded its library, which
-- the cluster parameter group's shared_preload_libraries names, and only in
-- the database the running cron.database_name names, which the group sets to
-- this one, so its jobs run here. Both take effect at a restart, and the
-- deploy that changes the group can run this before it. Until then this only
-- notes the skip; a deploy after the restart, with RoleRevision raised by
-- one, makes it.
DO $$
BEGIN
  IF 'pg_cron' = ANY(string_to_array(
    replace(current_setting('shared_preload_libraries'), ' ', ''), ','))
  AND current_setting('cron.database_name', true) = current_database()
  THEN
    CREATE EXTENSION IF NOT EXISTS pg_cron;
  ELSE
    RAISE NOTICE 'pg_cron not loaded here: restart, then deploy again';
  END IF;
END
$$;
