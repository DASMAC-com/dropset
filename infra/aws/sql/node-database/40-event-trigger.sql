-- The event trigger grants SELECT on each record_ or manifest_ table a
-- migration creates later in the reader schema, as its creator.
CREATE SCHEMA IF NOT EXISTS node_read_trigger;

-- Fails the deploy if another role made the schema first.
ALTER SCHEMA node_read_trigger OWNER TO current_user;

-- It never fails a migration: it does nothing while node_read does not exist,
-- and turns any failure into a warning. Not SECURITY DEFINER, so it grants as
-- the table's creator, which owns it; its search_path is pinned, since it
-- runs in every role's DDL.
CREATE OR REPLACE FUNCTION node_read_trigger.grant_select()
RETURNS event_trigger
LANGUAGE plpgsql
SET search_path = pg_catalog
AS $$
DECLARE
  t regclass;
BEGIN
  IF to_regrole('node_read') IS NULL THEN
    RETURN;
  END IF;
  FOR t IN
    SELECT c.oid::regclass
    FROM pg_event_trigger_ddl_commands() d
    JOIN pg_class c ON c.oid = d.objid
    JOIN pg_namespace n ON n.oid = c.relnamespace
    WHERE d.object_type = 'table'
    AND n.nspname = '__SCHEMA__'
    AND c.relname ~ '^(record|manifest)_'
  LOOP
    EXECUTE format('GRANT SELECT ON TABLE %s TO node_read', t);
  END LOOP;
EXCEPTION WHEN OTHERS THEN
  RAISE WARNING 'node_read_select: %', SQLERRM;
END
$$;

-- The linter's grammar has no DROP EVENT TRIGGER.
-- noqa: disable=PRS
DROP EVENT TRIGGER IF EXISTS node_read_select;
-- noqa: enable=PRS

CREATE EVENT TRIGGER node_read_select ON ddl_command_end
WHEN TAG IN ('CREATE TABLE', 'CREATE TABLE AS', 'SELECT INTO')
EXECUTE FUNCTION node_read_trigger.grant_select();
