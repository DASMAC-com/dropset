-- cspell:word evtenabled
-- cspell:word evtname
-- cspell:word rolcanlogin
-- cspell:word rolname
-- The node_read acceptance check, run after a deploy of the database stack
-- through the Data API (see infra/aws/README.md, "The node's database"). It
-- reads only the catalog and returns one row per violation, so an empty
-- result is a pass. Run it in the stack's DatabaseName; it assumes the
-- default ReaderSchema, public.
WITH relations AS (
    SELECT
        c.oid,
        c.relname ~ '^(record|manifest)_' AND c.relkind IN ('r', 'p')
        AND n.nspname = 'public' AS readable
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
WHERE has_table_privilege('node_read', oid, 'SELECT') <> readable
UNION ALL
SELECT
    oid::regclass::text,
    'holds a write privilege'
FROM relations
WHERE has_table_privilege(
    'node_read', oid, 'INSERT, UPDATE, DELETE, TRUNCATE'
)
UNION ALL
SELECT
    'node_read',
    'missing, or unable to log in'
WHERE NOT EXISTS (
    SELECT FROM pg_roles
    WHERE rolname = 'node_read' AND rolcanlogin
)
UNION ALL
SELECT
    'node_read_select',
    'event trigger missing or disabled'
WHERE NOT EXISTS (
    SELECT FROM pg_event_trigger
    WHERE evtname = 'node_read_select' AND evtenabled <> 'D'
);
