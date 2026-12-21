-- The statement statistics, the job scheduler and the S3 export, each made
-- when missing, so a hand drop is put back. aws_s3 brings aws_commons, which
-- it needs.
CREATE EXTENSION IF NOT EXISTS pg_stat_statements;

CREATE EXTENSION IF NOT EXISTS aws_s3 CASCADE;

-- pg_cron cannot be made before the instance has loaded its library, which
-- the cluster parameter group's shared_preload_libraries names, and the deploy
-- that attaches the group can run this before the restart that loads it. Until
-- then this only notes the skip; a deploy after the restart, with RoleRevision
-- raised by one, makes it. It is made in this database, which the group's
-- cron.database_name names, so its jobs run here.
DO $$
BEGIN
  IF 'pg_cron' = ANY(string_to_array(
    replace(current_setting('shared_preload_libraries'), ' ', ''), ','))
  THEN
    CREATE EXTENSION IF NOT EXISTS pg_cron;
  ELSE
    RAISE NOTICE 'pg_cron not loaded: restart, then deploy again';
  END IF;
END
$$;
