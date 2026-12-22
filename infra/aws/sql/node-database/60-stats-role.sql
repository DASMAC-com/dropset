-- The role node_stats, which the statistics job runs as: made when missing,
-- then set to exactly its declared attributes and settings, every
-- per-database setting cleared. It cannot log in: no LOGIN, no password and
-- no rds_iam.
DO $$
BEGIN
  IF to_regrole('node_stats') IS NULL THEN
    CREATE ROLE node_stats NOLOGIN;
  END IF;
END
$$;

-- The linter's grammar takes no negative connection limit.
-- noqa: disable=PRS
ALTER ROLE node_stats WITH NOLOGIN NOCREATEDB NOCREATEROLE INHERIT
CONNECTION LIMIT -1 VALID UNTIL 'infinity' PASSWORD NULL;
-- noqa: enable=PRS

ALTER ROLE node_stats RESET ALL;

DO $$
DECLARE
  d name;
BEGIN
  FOR d IN
    SELECT b.datname FROM pg_db_role_setting s
    JOIN pg_database b ON b.oid = s.setdatabase
    WHERE s.setrole = 'node_stats'::regrole
  LOOP
    EXECUTE format('ALTER ROLE node_stats IN DATABASE %I RESET ALL', d);
  END LOOP;
END
$$;

-- Each membership is revoked as its grantor; pg_read_all_stats, which lets it
-- read every role's statement text in pg_stat_statements, is granted again.
DO $$
DECLARE
  m record;
BEGIN
  FOR m IN
    SELECT pg_get_userbyid(roleid) AS granted,
    pg_get_userbyid(grantor) AS grantor
    FROM pg_auth_members
    WHERE member = 'node_stats'::regrole
  LOOP
    PERFORM pg_temp.node_read_as(m.grantor,
    format('REVOKE %I FROM node_stats CASCADE', m.granted));
  END LOOP;
END
$$;

GRANT pg_read_all_stats TO node_stats;

-- node_stats granted to another role would hand it the statistics, so each
-- such grant is revoked as its grantor. The master's own are kept: a role made
-- by a non-superuser is granted to its maker with admin option, which the
-- statements above need to alter it, and 70-telemetry.sql grants it SET
-- (without inherit) for the collect job.
DO $$
DECLARE
  m record;
BEGIN
  FOR m IN
    SELECT pg_get_userbyid(member) AS member,
    pg_get_userbyid(grantor) AS grantor
    FROM pg_auth_members
    WHERE roleid = 'node_stats'::regrole
    AND member <> to_regrole(current_user)
  LOOP
    PERFORM pg_temp.node_read_as(m.grantor,
    format('REVOKE node_stats FROM %I CASCADE', m.member));
  END LOOP;
END
$$;

-- Every grant node_stats holds on a schema, the database, a routine, a table
-- or a column, and every default privilege naming it, is revoked, each as the
-- object's owner, so it holds nothing on a record_ or manifest_ table. What it
-- owns (the telemetry schema and its functions, 70-telemetry.sql) keeps its
-- owner's rights; 70-telemetry.sql grants what the export needs again.
DO $$
DECLARE
  o record;
BEGIN
  FOR o IN
    SELECT pg_get_userbyid(n.nspowner) AS owner, n.nspname
    FROM pg_namespace n
    WHERE n.nspowner <> 'node_stats'::regrole
    AND EXISTS (SELECT FROM aclexplode(n.nspacl) a
    WHERE a.grantee = 'node_stats'::regrole)
  LOOP
    PERFORM pg_temp.node_read_as(o.owner, format(
    'REVOKE ALL ON SCHEMA %I FROM node_stats CASCADE', o.nspname));
  END LOOP;
  FOR o IN
    SELECT pg_get_userbyid(b.datdba) AS owner, b.datname
    FROM pg_database b, aclexplode(b.datacl) a
    WHERE b.datname = current_database()
    AND a.grantee = 'node_stats'::regrole
  LOOP
    PERFORM pg_temp.node_read_as(o.owner, format(
    'REVOKE ALL ON DATABASE %I FROM node_stats CASCADE', o.datname));
  END LOOP;
  FOR o IN
    SELECT DISTINCT pg_get_userbyid(p.proowner) AS owner,
    p.oid::regprocedure AS fn
    FROM pg_proc p, aclexplode(p.proacl) a
    WHERE a.grantee = 'node_stats'::regrole
    AND p.proowner <> 'node_stats'::regrole
  LOOP
    PERFORM pg_temp.node_read_as(o.owner, format(
    'REVOKE ALL ON ROUTINE %s FROM node_stats CASCADE', o.fn));
  END LOOP;
  FOR o IN
    SELECT pg_get_userbyid(c.relowner) AS owner, c.oid::regclass AS rel
    FROM pg_class c
    WHERE EXISTS (SELECT FROM aclexplode(c.relacl) a
    WHERE a.grantee = 'node_stats'::regrole)
    OR EXISTS (SELECT FROM pg_attribute t, aclexplode(t.attacl) a
    WHERE t.attrelid = c.oid AND a.grantee = 'node_stats'::regrole)
  LOOP
    PERFORM pg_temp.node_read_as(o.owner, format(
    'REVOKE ALL ON TABLE %s FROM node_stats CASCADE', o.rel));
  END LOOP;
  FOR o IN
    SELECT DISTINCT pg_get_userbyid(d.defaclrole) AS owner,
    d.defaclnamespace AS nsp, d.defaclobjtype AS kind
    FROM pg_default_acl d, aclexplode(d.defaclacl) a
    WHERE a.grantee = 'node_stats'::regrole
  LOOP
    PERFORM pg_temp.node_read_as(o.owner, format(
    'ALTER DEFAULT PRIVILEGES %s REVOKE ALL ON %s FROM node_stats',
    CASE WHEN o.nsp = 0 THEN ''
    ELSE format('IN SCHEMA %s', o.nsp::regnamespace) END,
    CASE o.kind WHEN 'r' THEN 'TABLES' WHEN 'S' THEN 'SEQUENCES'
    WHEN 'f' THEN 'FUNCTIONS' WHEN 'T' THEN 'TYPES'
    WHEN 'L' THEN 'LARGE OBJECTS' ELSE 'SCHEMAS' END));
  END LOOP;
END
$$;
