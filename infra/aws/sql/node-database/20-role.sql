-- The role node_read: made when missing, then set to exactly its declared
-- attributes and settings, every per-database setting cleared.
DO $$
BEGIN
  IF to_regrole('node_read') IS NULL THEN
    CREATE ROLE node_read LOGIN;
  END IF;
END
$$;

-- The linter's grammar takes no negative connection limit.
-- noqa: disable=PRS
ALTER ROLE node_read WITH LOGIN NOCREATEDB NOCREATEROLE INHERIT
CONNECTION LIMIT -1 VALID UNTIL 'infinity' PASSWORD NULL;
-- noqa: enable=PRS

ALTER ROLE node_read RESET ALL;

DO $$
DECLARE
  d name;
BEGIN
  FOR d IN
    SELECT b.datname FROM pg_db_role_setting s
    JOIN pg_database b ON b.oid = s.setdatabase
    WHERE s.setrole = 'node_read'::regrole
  LOOP
    EXECUTE format('ALTER ROLE node_read IN DATABASE %I RESET ALL', d);
  END LOOP;
END
$$;

ALTER ROLE node_read SET statement_timeout = '30s';

ALTER ROLE node_read SET idle_in_transaction_session_timeout = '60s';
