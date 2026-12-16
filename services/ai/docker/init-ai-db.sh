#!/bin/sh
set -eu

: "${PGUSER:?Set PGUSER}" "${AI_DB_USER:?Set AI_DB_USER}" \
    "${AI_DB_PASSWORD:?Set AI_DB_PASSWORD}"

AI_DB_RUNTIME_USER="${AI_DB_RUNTIME_USER:-}"
AI_DB_RUNTIME_PASSWORD="${AI_DB_RUNTIME_PASSWORD:-}"

exec psql -X -v ON_ERROR_STOP=1 \
    -v ai_user="$AI_DB_USER" -v ai_pass="$AI_DB_PASSWORD" \
    -v ai_runtime_user="$AI_DB_RUNTIME_USER" -v ai_runtime_pass="$AI_DB_RUNTIME_PASSWORD" <<'SQL'
-- ai-db-init and document-db-init run at the same time and both GRANT/REVOKE on the
-- database row: serialize them (session lock, released when psql exits), or one fails
-- with "tuple concurrently updated".
SELECT pg_advisory_lock(73170016) \gset

BEGIN;

-- A dedicated login must never change the bootstrap role or be able to assume another role.
SELECT :'ai_user' = current_user::text
    OR octet_length(:'ai_user') > current_setting('max_identifier_length')::integer
    OR EXISTS (
        SELECT 1
        FROM pg_roles AS r
        WHERE r.rolname = :'ai_user'
          AND (r.rolsuper OR EXISTS (SELECT 1 FROM pg_auth_members WHERE member = r.oid))
    ) AS invalid_ai_role
\gset
\if :invalid_ai_role
DO $$ BEGIN
    RAISE EXCEPTION 'AI_DB_USER must identify a separate, unprivileged role without memberships';
END $$;
\endif

SELECT format('%s ROLE %I WITH LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT NOREPLICATION NOBYPASSRLS PASSWORD %L',
    CASE WHEN EXISTS (SELECT 1 FROM pg_roles WHERE rolname = :'ai_user')
         THEN 'ALTER' ELSE 'CREATE' END,
    :'ai_user', :'ai_pass')
\gexec

SELECT format('GRANT CONNECT ON DATABASE %I TO %I', current_database(), :'ai_user'),
       format('CREATE SCHEMA IF NOT EXISTS ai AUTHORIZATION %I', :'ai_user'),
       format('ALTER SCHEMA ai OWNER TO %I', :'ai_user'),
       format('GRANT USAGE, CREATE ON SCHEMA ai TO %I', :'ai_user'),
       format('ALTER ROLE %I SET search_path = ai', :'ai_user'),
       format('REVOKE ALL ON SCHEMA public FROM %I', :'ai_user')
\gexec

-- Ensure zero privileges on sibling microservice schemas (core, document, learning).
SELECT EXISTS (
    SELECT 1 FROM information_schema.schemata WHERE schema_name = 'core'
) AS core_schema_exists
\gset
\if :core_schema_exists
SELECT format('REVOKE ALL ON SCHEMA core FROM %I', :'ai_user'),
       format('REVOKE ALL ON ALL TABLES IN SCHEMA core FROM %I', :'ai_user'),
       format('REVOKE ALL ON ALL SEQUENCES IN SCHEMA core FROM %I', :'ai_user'),
       format('ALTER DEFAULT PRIVILEGES IN SCHEMA core REVOKE ALL ON TABLES FROM %I', :'ai_user')
\gexec
\endif

SELECT EXISTS (
    SELECT 1 FROM information_schema.schemata WHERE schema_name = 'document'
) AS document_schema_exists
\gset
\if :document_schema_exists
SELECT format('REVOKE ALL ON SCHEMA document FROM %I', :'ai_user'),
       format('REVOKE ALL ON ALL TABLES IN SCHEMA document FROM %I', :'ai_user'),
       format('REVOKE ALL ON ALL SEQUENCES IN SCHEMA document FROM %I', :'ai_user'),
       format('ALTER DEFAULT PRIVILEGES IN SCHEMA document REVOKE ALL ON TABLES FROM %I', :'ai_user')
\gexec
\endif

SELECT EXISTS (
    SELECT 1 FROM information_schema.schemata WHERE schema_name = 'learning'
) AS learning_schema_exists
\gset
\if :learning_schema_exists
SELECT format('REVOKE ALL ON SCHEMA learning FROM %I', :'ai_user'),
       format('REVOKE ALL ON ALL TABLES IN SCHEMA learning FROM %I', :'ai_user'),
       format('REVOKE ALL ON ALL SEQUENCES IN SCHEMA learning FROM %I', :'ai_user'),
       format('ALTER DEFAULT PRIVILEGES IN SCHEMA learning REVOKE ALL ON TABLES FROM %I', :'ai_user')
\gexec
\endif

SELECT EXISTS (
    SELECT 1
    FROM pg_namespace AS n
    CROSS JOIN pg_roles AS r
    WHERE r.rolname = :'ai_user'
      AND n.nspname IN ('core', 'document', 'learning')
      AND (has_schema_privilege(r.oid, n.oid, 'USAGE, CREATE') OR n.nspowner = r.oid)
) AS ai_has_sibling_access
\gset
\if :ai_has_sibling_access
DO $$ BEGIN
    RAISE EXCEPTION 'AI role still has privileges on a sibling microservice schema';
END $$;
\endif

-- Optional split-role hardening: DML-only runtime role (distinct from AI_DB_USER migrator/owner).
SELECT :'ai_runtime_user' <> '' AND :'ai_runtime_user' <> :'ai_user' AS split_ai_runtime_role
\gset
\if :split_ai_runtime_role
SELECT :'ai_runtime_pass' = ''
    OR :'ai_runtime_user' = current_user::text
    OR octet_length(:'ai_runtime_user') > current_setting('max_identifier_length')::integer
    OR EXISTS (
        SELECT 1
        FROM pg_roles AS r
        WHERE r.rolname = :'ai_runtime_user'
          AND (r.rolsuper OR EXISTS (SELECT 1 FROM pg_auth_members WHERE member = r.oid))
    ) AS invalid_ai_runtime_role
\gset
\if :invalid_ai_runtime_role
DO $$ BEGIN
    RAISE EXCEPTION 'AI_DB_RUNTIME_USER must have a password and identify a separate unprivileged role';
END $$;
\endif

SELECT format('%s ROLE %I WITH LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT NOREPLICATION NOBYPASSRLS PASSWORD %L',
    CASE WHEN EXISTS (SELECT 1 FROM pg_roles WHERE rolname = :'ai_runtime_user')
         THEN 'ALTER' ELSE 'CREATE' END,
    :'ai_runtime_user', :'ai_runtime_pass')
\gexec

SELECT format('GRANT CONNECT ON DATABASE %I TO %I', current_database(), :'ai_runtime_user'),
       format('REVOKE CREATE ON DATABASE %I FROM %I', current_database(), :'ai_runtime_user'),
       format('REVOKE ALL ON SCHEMA public FROM %I', :'ai_runtime_user'),
       format('REVOKE CREATE ON SCHEMA ai FROM %I', :'ai_runtime_user'),
       format('GRANT USAGE ON SCHEMA ai TO %I', :'ai_runtime_user'),
       format('GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA ai TO %I', :'ai_runtime_user'),
       format('GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA ai TO %I', :'ai_runtime_user'),
       format('ALTER DEFAULT PRIVILEGES FOR ROLE %I IN SCHEMA ai GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO %I', :'ai_user', :'ai_runtime_user'),
       format('ALTER DEFAULT PRIVILEGES FOR ROLE %I IN SCHEMA ai GRANT USAGE, SELECT ON SEQUENCES TO %I', :'ai_user', :'ai_runtime_user'),
       format('ALTER ROLE %I SET search_path = ai', :'ai_runtime_user')
\gexec

SELECT EXISTS (
    SELECT 1 FROM information_schema.tables
    WHERE table_schema = 'ai' AND table_name = 'generation_provenance'
) AS ai_provenance_exists
\gset
\if :ai_provenance_exists
SELECT format('REVOKE UPDATE, DELETE ON TABLE ai.generation_provenance FROM %I', :'ai_runtime_user')
\gexec
\endif

SELECT EXISTS (
    SELECT 1
    FROM pg_namespace AS n
    CROSS JOIN pg_roles AS r
    WHERE r.rolname = :'ai_runtime_user'
      AND (
          (n.nspname IN ('core', 'document', 'learning') AND (has_schema_privilege(r.oid, n.oid, 'USAGE, CREATE') OR n.nspowner = r.oid))
          OR (n.nspname = 'ai' AND has_schema_privilege(r.oid, n.oid, 'CREATE'))
      )
) AS invalid_runtime_privs
\gset
\if :invalid_runtime_privs
DO $$ BEGIN
    RAISE EXCEPTION 'AI runtime role has disallowed DDL or cross-schema privileges';
END $$;
\endif
\endif

COMMIT;
SQL
