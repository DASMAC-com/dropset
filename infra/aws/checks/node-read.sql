-- cspell:word evtenabled
-- cspell:word evtname
-- cspell:word rolcanlogin
-- cspell:word rolconnlimit
-- cspell:word rolcreatedb
-- cspell:word rolcreaterole
-- cspell:word rolname
-- cspell:word setconfig
-- The node_read acceptance check, run after a deploy of the database stack
-- through the Data API (see infra/aws/README.md, "The node's database"). It
-- reads only the catalog and returns one row per violation, so an empty
-- result is a pass. Run it in the stack's DatabaseName; it assumes the
-- default ReaderSchema, public.
-- On a table outside the declaration, only node_read's own grants count:
-- what PUBLIC holds (an extension's view, say) is kept by design.
WITH relations AS (
    SELECT
        c.oid,
        c.relname ~ '^(record|manifest)_' AND c.relkind IN ('r', 'p')
        AND n.nspname = 'public' AS readable,
        EXISTS (
            SELECT FROM aclexplode(c.relacl) AS a
            WHERE
                a.grantee = 'node_read'::regrole
                AND a.privilege_type = 'SELECT'
        ) OR EXISTS (
            SELECT FROM pg_attribute AS t, aclexplode(t.attacl) AS a
            WHERE
                t.attrelid = c.oid AND a.grantee = 'node_read'::regrole
                AND a.privilege_type = 'SELECT'
        ) AS granted
    FROM pg_class AS c
    INNER JOIN pg_namespace AS n ON c.relnamespace = n.oid
    WHERE
        c.relkind IN ('r', 'p', 'v', 'm', 'f')
        AND n.nspname NOT IN ('pg_catalog', 'information_schema')
)

SELECT
    oid::regclass::text AS object,
    'SELECT does not match the declaration' AS violation
FROM relations
WHERE
    (readable AND NOT has_table_privilege('node_read', oid, 'SELECT'))
    OR (NOT readable AND granted)
UNION ALL
SELECT
    oid::regclass::text,
    'holds a write privilege'
FROM relations
WHERE
    has_table_privilege('node_read', oid, 'INSERT, UPDATE, DELETE, TRUNCATE')
    OR has_any_column_privilege('node_read', oid, 'INSERT, UPDATE')
UNION ALL
SELECT
    'node_read',
    'missing, unable to log in, or holding a role attribute'
WHERE NOT EXISTS (
    SELECT FROM pg_roles
    WHERE
        rolname = 'node_read' AND rolcanlogin AND NOT rolcreatedb
        AND NOT rolcreaterole AND rolconnlimit = -1
)
UNION ALL
SELECT
    'node_read',
    'settings are not exactly the two declared limits'
WHERE NOT EXISTS (
    SELECT FROM pg_db_role_setting
    WHERE
        setrole = 'node_read'::regrole AND setdatabase = 0
        AND setconfig @> array[
            'statement_timeout=30s', 'idle_in_transaction_session_timeout=60s'
        ]
        AND cardinality(setconfig) = 2
)
OR EXISTS (
    SELECT FROM pg_db_role_setting
    WHERE setrole = 'node_read'::regrole AND setdatabase <> 0
)
UNION ALL
SELECT
    roleid::regrole::text,
    'a membership other than rds_iam, or one with admin option'
FROM pg_auth_members
WHERE
    member = 'node_read'::regrole
    AND (roleid <> 'rds_iam'::regrole OR admin_option)
UNION ALL
SELECT
    'public',
    'CREATE on the reader schema'
WHERE has_schema_privilege('node_read', 'public', 'CREATE')
UNION ALL
SELECT
    current_database()::text,
    'CREATE on the database'
WHERE has_database_privilege('node_read', current_database(), 'CREATE')
UNION ALL
SELECT
    'default privileges',
    'an entry grants node_read something'
WHERE EXISTS (
    SELECT FROM pg_default_acl AS d, aclexplode(d.defaclacl) AS a
    WHERE a.grantee = 'node_read'::regrole
)
UNION ALL
SELECT
    'node_read_select',
    'event trigger missing or disabled'
WHERE NOT EXISTS (
    SELECT FROM pg_event_trigger
    WHERE evtname = 'node_read_select' AND evtenabled <> 'D'
);
