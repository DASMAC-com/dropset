-- cspell:word extname
-- cspell:word rolbypassrls
-- cspell:word rolinherit
-- cspell:word rolreplication
-- cspell:word rolsuper
-- cspell:word rolvaliduntil
-- The statement statistics acceptance check, run after a deploy of the
-- database stack through the Data API, in the stack's DatabaseName, as
-- node-read.sql is (see infra/aws/README.md, "The node's database"). It reads
-- only settings and the catalog and returns one row per departure from the
-- declaration, so an empty result is a pass. Run it as the master user: the
-- master's own grants of node_stats (made when it created the role, and SET
-- for the collect job) are the only memberships in node_stats it expects. The
-- telemetry jobs, in cron.job, are checked by hand (the README), since this
-- check cannot name a pg_cron table that may not exist yet.
SELECT
    'shared_preload_libraries' AS object,
    'does not name pg_stat_statements and pg_cron: restart pending?'
    AS violation
WHERE NOT string_to_array(
    replace(current_setting('shared_preload_libraries'), ' ', ''), ','
) @> array['pg_stat_statements', 'pg_cron']
UNION ALL
SELECT
    'track_io_timing',
    'is not on'
WHERE current_setting('track_io_timing') <> 'on'
UNION ALL
SELECT
    'pg_stat_statements.track_utility',
    'is not off'
WHERE current_setting('pg_stat_statements.track_utility', true) <> 'off'
UNION ALL
SELECT
    'cron.database_name',
    'is not this database'
WHERE current_setting('cron.database_name', true) <> current_database()
UNION ALL
SELECT
    e.name,
    'extension missing'
FROM unnest(
    array['pg_stat_statements', 'pg_cron', 'aws_s3', 'aws_commons']
) AS e (name)
WHERE NOT EXISTS (SELECT FROM pg_extension WHERE extname = e.name)
UNION ALL
SELECT
    'node_stats',
    'missing, able to log in, or not holding exactly its declared attributes'
WHERE NOT EXISTS (
    SELECT FROM pg_roles
    WHERE
        rolname = 'node_stats' AND NOT rolcanlogin AND NOT rolcreatedb
        AND NOT rolcreaterole AND NOT rolsuper AND NOT rolreplication
        AND NOT rolbypassrls AND rolinherit AND rolconnlimit = -1
        AND (rolvaliduntil IS NULL OR rolvaliduntil = 'infinity')
)
UNION ALL
SELECT
    'node_stats',
    'cannot read every role''s statement text'
WHERE NOT coalesce(
    pg_has_role(to_regrole('node_stats'), 'pg_read_all_stats', 'USAGE'), false
)
UNION ALL
SELECT
    'node_stats',
    'holds a setting'
WHERE EXISTS (
    SELECT FROM pg_db_role_setting
    WHERE setrole = to_regrole('node_stats')
)
UNION ALL
SELECT
    roleid::regrole::text,
    'a membership other than pg_read_all_stats, or one with admin option'
FROM pg_auth_members
WHERE
    member = to_regrole('node_stats')
    AND (roleid <> 'pg_read_all_stats'::regrole OR admin_option)
UNION ALL
SELECT
    member::regrole::text,
    'is granted node_stats, so it reads the statistics'
FROM pg_auth_members
WHERE
    roleid = to_regrole('node_stats')
    AND member <> to_regrole(current_user)
UNION ALL
SELECT
    c.oid::regclass::text,
    'a grant to node_stats'
FROM pg_class AS c
WHERE
    EXISTS (
        SELECT FROM aclexplode(c.relacl) AS a
        WHERE a.grantee = to_regrole('node_stats')
    )
    OR EXISTS (
        SELECT FROM pg_attribute AS t, aclexplode(t.attacl) AS a
        WHERE t.attrelid = c.oid AND a.grantee = to_regrole('node_stats')
    )
UNION ALL
-- What node_stats owns (the telemetry schema and its functions) and the
-- export's two schemas and two functions are the grants it is declared to
-- hold.
SELECT
    'schemas, routines, the database or default privileges',
    'a grant to node_stats'
WHERE
    EXISTS (
        SELECT FROM pg_namespace AS n, aclexplode(n.nspacl) AS a
        WHERE
            a.grantee = to_regrole('node_stats')
            AND n.nspowner <> to_regrole('node_stats')
            AND NOT (
                n.nspname IN ('aws_s3', 'aws_commons')
                AND a.privilege_type = 'USAGE'
            )
    )
    OR EXISTS (
        SELECT FROM pg_proc AS p, pg_namespace AS n, aclexplode(p.proacl) AS a
        WHERE
            p.pronamespace = n.oid
            AND a.grantee = to_regrole('node_stats')
            AND p.proowner <> to_regrole('node_stats')
            AND NOT (
                (n.nspname = 'aws_s3' AND p.proname = 'query_export_to_s3')
                OR (n.nspname = 'aws_commons' AND p.proname = 'create_s3_uri')
            )
    )
    OR EXISTS (
        SELECT FROM pg_database AS b, aclexplode(b.datacl) AS a
        WHERE
            b.datname = current_database()
            AND a.grantee = to_regrole('node_stats')
    )
    OR EXISTS (
        SELECT FROM pg_default_acl AS d, aclexplode(d.defaclacl) AS a
        WHERE a.grantee = to_regrole('node_stats')
    )
UNION ALL
-- The telemetry job: its schema owned by node_stats, holding its three
-- functions, none SECURITY DEFINER, and no right in either but the owner's.
SELECT
    'telemetry',
    'schema missing or not owned by node_stats'
WHERE NOT EXISTS (
    SELECT FROM pg_namespace
    WHERE nspname = 'telemetry' AND nspowner = to_regrole('node_stats')
)
UNION ALL
SELECT
    'telemetry.' || f.name,
    'function missing, not owned by node_stats, or SECURITY DEFINER'
FROM unnest(
    array['collect', 'statements_reading', 'sizes_reading']
) AS f (name)
WHERE NOT EXISTS (
    SELECT FROM pg_proc AS p
    INNER JOIN pg_namespace AS n ON p.pronamespace = n.oid
    WHERE
        n.nspname = 'telemetry' AND p.proname = f.name
        AND p.proowner = to_regrole('node_stats') AND NOT p.prosecdef
)
UNION ALL
SELECT
    'telemetry',
    'a right held by a role other than node_stats'
WHERE
    EXISTS (
        SELECT FROM pg_namespace AS n,
            aclexplode(coalesce(n.nspacl, acldefault('n', n.nspowner))) AS a
        WHERE n.nspname = 'telemetry' AND a.grantee <> n.nspowner
    )
    OR EXISTS (
        SELECT FROM pg_proc AS p, pg_namespace AS n,
            aclexplode(coalesce(p.proacl, acldefault('f', p.proowner))) AS a
        WHERE
            p.pronamespace = n.oid AND n.nspname = 'telemetry'
            AND a.grantee <> p.proowner
    )
UNION ALL
-- The export writes to the readings bucket as the cluster's role, so a role
-- that could call it could forge a reading: node and node_read reach neither
-- of its schemas.
SELECT
    r.name || ' on ' || s.name,
    'USAGE on an export schema'
FROM unnest(array['node', 'node_read']) AS r (name)
CROSS JOIN unnest(array['aws_s3', 'aws_commons']) AS s (name)
WHERE
    to_regrole(r.name) IS NOT NULL
    AND to_regnamespace(s.name) IS NOT NULL
    AND has_schema_privilege(r.name, s.name, 'USAGE');
