-- The pg_temp helper runs a grant as the owner of its object, which only an
-- owner (or a member) may grant on.
CREATE OR REPLACE FUNCTION pg_temp.node_read_as(who name, stmt text)
RETURNS void
LANGUAGE plpgsql
AS $$
DECLARE
  added boolean;
BEGIN
  IF who = 'pg_database_owner' THEN
    SELECT pg_get_userbyid(datdba) INTO who FROM pg_database
    WHERE datname = current_database();
  END IF;
  added := NOT pg_has_role(who, 'SET');
  IF added THEN
    EXECUTE format(
    'GRANT %I TO CURRENT_USER WITH INHERIT FALSE, SET TRUE', who);
  END IF;
  EXECUTE format('SET LOCAL ROLE %I', who);
  EXECUTE stmt;
  RESET ROLE;
  IF added THEN
    EXECUTE format('REVOKE %I FROM CURRENT_USER', who);
  END IF;
END
$$;

-- Each membership is revoked as its grantor, the only role (with its members)
-- that may; rds_iam is granted again without admin option.
DO $$
DECLARE
  m record;
BEGIN
  FOR m IN
    SELECT pg_get_userbyid(roleid) AS granted,
    pg_get_userbyid(grantor) AS grantor
    FROM pg_auth_members
    WHERE member = 'node_read'::regrole
  LOOP
    PERFORM pg_temp.node_read_as(m.grantor,
    format('REVOKE %I FROM node_read CASCADE', m.granted));
  END LOOP;
END
$$;

GRANT rds_iam TO node_read;

-- Every grant node_read holds on a schema, the database, a routine, a table
-- or a column, and every default privilege naming it, is revoked; USAGE on
-- the reader schema and SELECT on its record_ and manifest_ tables are
-- granted again. __SCHEMA__ comes from the stack's ReaderSchema, whose pattern
-- admits only a bare lowercase identifier.
DO $$
DECLARE
  o record;
BEGIN
  FOR o IN
    SELECT pg_get_userbyid(n.nspowner) AS owner, n.nspname,
    n.nspname = '__SCHEMA__' AS readable
    FROM pg_namespace n
    WHERE EXISTS (SELECT FROM aclexplode(n.nspacl) a
    WHERE a.grantee = 'node_read'::regrole)
    OR (n.nspname = '__SCHEMA__'
    AND NOT has_schema_privilege('node_read', n.oid, 'USAGE'))
  LOOP
    PERFORM pg_temp.node_read_as(o.owner,
    format('REVOKE ALL ON SCHEMA %I FROM node_read CASCADE',
    o.nspname));
    IF o.readable THEN
      PERFORM pg_temp.node_read_as(o.owner,
      format('GRANT USAGE ON SCHEMA %I TO node_read', o.nspname));
    END IF;
  END LOOP;
  FOR o IN
    SELECT pg_get_userbyid(b.datdba) AS owner, b.datname
    FROM pg_database b, aclexplode(b.datacl) a
    WHERE b.datname = current_database()
    AND a.grantee = 'node_read'::regrole
    AND a.privilege_type <> 'CONNECT'
  LOOP
    PERFORM pg_temp.node_read_as(o.owner, format(
    'REVOKE CREATE, TEMPORARY ON DATABASE %I FROM node_read CASCADE',
    o.datname));
  END LOOP;
  FOR o IN
    SELECT DISTINCT pg_get_userbyid(p.proowner) AS owner,
    p.oid::regprocedure AS fn
    FROM pg_proc p, aclexplode(p.proacl) a
    WHERE a.grantee = 'node_read'::regrole
  LOOP
    PERFORM pg_temp.node_read_as(o.owner,
    format('REVOKE ALL ON ROUTINE %s FROM node_read CASCADE', o.fn));
  END LOOP;
  FOR o IN
    SELECT pg_get_userbyid(c.relowner) AS owner, c.oid::regclass AS rel,
    c.relkind IN ('r', 'p') AND n.nspname = '__SCHEMA__'
    AND c.relname ~ '^(record|manifest)_' AS readable
    FROM pg_class c
    JOIN pg_namespace n ON n.oid = c.relnamespace
    WHERE (c.relkind IN ('r', 'p') AND n.nspname = '__SCHEMA__'
    AND c.relname ~ '^(record|manifest)_')
    OR EXISTS (SELECT FROM aclexplode(c.relacl) a
    WHERE a.grantee = 'node_read'::regrole)
    OR EXISTS (SELECT FROM pg_attribute t, aclexplode(t.attacl) a
    WHERE t.attrelid = c.oid AND a.grantee = 'node_read'::regrole)
  LOOP
    PERFORM pg_temp.node_read_as(o.owner,
    format('REVOKE ALL ON TABLE %s FROM node_read CASCADE', o.rel));
    IF o.readable THEN
      PERFORM pg_temp.node_read_as(o.owner,
      format('GRANT SELECT ON TABLE %s TO node_read', o.rel));
    END IF;
  END LOOP;
  FOR o IN
    SELECT DISTINCT pg_get_userbyid(d.defaclrole) AS owner,
    d.defaclnamespace AS nsp, d.defaclobjtype AS kind
    FROM pg_default_acl d, aclexplode(d.defaclacl) a
    WHERE a.grantee = 'node_read'::regrole
  LOOP
    PERFORM pg_temp.node_read_as(o.owner, format(
    'ALTER DEFAULT PRIVILEGES %s REVOKE ALL ON %s FROM node_read',
    CASE WHEN o.nsp = 0 THEN ''
    ELSE format('IN SCHEMA %s', o.nsp::regnamespace) END,
    CASE o.kind WHEN 'r' THEN 'TABLES' WHEN 'S' THEN 'SEQUENCES'
    WHEN 'f' THEN 'FUNCTIONS' WHEN 'T' THEN 'TYPES'
    WHEN 'L' THEN 'LARGE OBJECTS' ELSE 'SCHEMAS' END));
  END LOOP;
END
$$;

DROP FUNCTION pg_temp.node_read_as(name, text);
