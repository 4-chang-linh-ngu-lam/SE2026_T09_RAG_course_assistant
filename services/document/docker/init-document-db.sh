#!/bin/sh
set -eu

: "${PGUSER:?Set PGUSER}" "${DOCUMENT_DB_USER:?Set DOCUMENT_DB_USER}" \
    "${DOCUMENT_DB_PASSWORD:?Set DOCUMENT_DB_PASSWORD}"

DOCUMENT_DB_RUNTIME_USER="${DOCUMENT_DB_RUNTIME_USER:-}"
DOCUMENT_DB_RUNTIME_PASSWORD="${DOCUMENT_DB_RUNTIME_PASSWORD:-}"

exec psql -X -v ON_ERROR_STOP=1 \
    -v doc_user="$DOCUMENT_DB_USER" -v doc_pass="$DOCUMENT_DB_PASSWORD" \
    -v doc_runtime_user="$DOCUMENT_DB_RUNTIME_USER" -v doc_runtime_pass="$DOCUMENT_DB_RUNTIME_PASSWORD" <<'SQL'
-- ai-db-init and document-db-init run at the same time and both GRANT/REVOKE on the
-- database row: serialize them (session lock, released when psql exits), or one fails
-- with "tuple concurrently updated".
SELECT pg_advisory_lock(73170016) \gset

BEGIN;

-- A dedicated login must never change the bootstrap role or be able to assume another role.
SELECT :'doc_user' = current_user::text
    OR octet_length(:'doc_user') > current_setting('max_identifier_length')::integer
    OR EXISTS (
        SELECT 1
        FROM pg_roles AS r
        WHERE r.rolname = :'doc_user'
          AND (r.rolsuper OR EXISTS (SELECT 1 FROM pg_auth_members WHERE member = r.oid))
    ) AS invalid_document_role
\gset
\if :invalid_document_role
DO $$ BEGIN
    RAISE EXCEPTION 'DOCUMENT_DB_USER must identify a separate, unprivileged role without memberships';
END $$;
\endif

SELECT format('%s ROLE %I WITH LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT NOREPLICATION NOBYPASSRLS PASSWORD %L',
    CASE WHEN EXISTS (SELECT 1 FROM pg_roles WHERE rolname = :'doc_user')
         THEN 'ALTER' ELSE 'CREATE' END,
    :'doc_user', :'doc_pass')
\gexec

-- PostgreSQL checks database CREATE even when Alembic's CREATE SCHEMA IF NOT EXISTS is a no-op.
SELECT format('GRANT CONNECT, CREATE ON DATABASE %I TO %I', current_database(), :'doc_user'),
       format('CREATE SCHEMA IF NOT EXISTS document AUTHORIZATION %I', :'doc_user'),
       format('ALTER SCHEMA document OWNER TO %I', :'doc_user'),
       format('GRANT USAGE, CREATE ON SCHEMA document TO %I', :'doc_user'),
       format('ALTER ROLE %I SET search_path = document', :'doc_user'),
       format('REVOKE ALL ON SCHEMA public FROM %I', :'doc_user')
\gexec

SELECT EXISTS (
    SELECT 1 FROM information_schema.schemata WHERE schema_name = 'core'
) AS core_schema_exists
\gset
\if :core_schema_exists
SELECT format('REVOKE ALL ON SCHEMA core FROM %I', :'doc_user'),
       format('REVOKE ALL ON ALL TABLES IN SCHEMA core FROM %I', :'doc_user'),
       format('REVOKE ALL ON ALL SEQUENCES IN SCHEMA core FROM %I', :'doc_user'),
       format('ALTER DEFAULT PRIVILEGES IN SCHEMA core REVOKE ALL ON TABLES FROM %I', :'doc_user')
\gexec

-- Fail on residual access (for example, a legacy grant to PUBLIC).
SELECT has_schema_privilege(r.oid, n.oid, 'USAGE, CREATE') OR n.nspowner = r.oid
    AS document_has_core_access
FROM pg_roles AS r CROSS JOIN pg_namespace AS n
WHERE r.rolname = :'doc_user' AND n.nspname = 'core'
\gset
\if :document_has_core_access
DO $$ BEGIN
    RAISE EXCEPTION 'Document role still has privileges on the Core schema';
END $$;
\endif
\endif

-- Optional split-role hardening: DML-only runtime role (distinct from DOCUMENT_DB_USER migrator/owner).
SELECT :'doc_runtime_user' <> '' AND :'doc_runtime_user' <> :'doc_user' AS split_doc_runtime_role
\gset
\if :split_doc_runtime_role
SELECT :'doc_runtime_pass' = ''
    OR :'doc_runtime_user' = current_user::text
    OR octet_length(:'doc_runtime_user') > current_setting('max_identifier_length')::integer
    OR EXISTS (
        SELECT 1
        FROM pg_roles AS r
        WHERE r.rolname = :'doc_runtime_user'
          AND (r.rolsuper OR EXISTS (SELECT 1 FROM pg_auth_members WHERE member = r.oid))
    ) AS invalid_doc_runtime_role
\gset
\if :invalid_doc_runtime_role
DO $$ BEGIN
    RAISE EXCEPTION 'DOCUMENT_DB_RUNTIME_USER must have a password and identify a separate unprivileged role';
END $$;
\endif

SELECT format('%s ROLE %I WITH LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT NOREPLICATION NOBYPASSRLS PASSWORD %L',
    CASE WHEN EXISTS (SELECT 1 FROM pg_roles WHERE rolname = :'doc_runtime_user')
         THEN 'ALTER' ELSE 'CREATE' END,
    :'doc_runtime_user', :'doc_runtime_pass')
\gexec

SELECT format('GRANT CONNECT ON DATABASE %I TO %I', current_database(), :'doc_runtime_user'),
       format('REVOKE CREATE ON DATABASE %I FROM %I', current_database(), :'doc_runtime_user'),
       format('REVOKE ALL ON SCHEMA public FROM %I', :'doc_runtime_user'),
       format('REVOKE CREATE ON SCHEMA document FROM %I', :'doc_runtime_user'),
       format('GRANT USAGE ON SCHEMA document TO %I', :'doc_runtime_user'),
       format('GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA document TO %I', :'doc_runtime_user'),
       format('GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA document TO %I', :'doc_runtime_user'),
       format('ALTER DEFAULT PRIVILEGES FOR ROLE %I IN SCHEMA document GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO %I', :'doc_user', :'doc_runtime_user'),
       format('ALTER DEFAULT PRIVILEGES FOR ROLE %I IN SCHEMA document GRANT USAGE, SELECT ON SEQUENCES TO %I', :'doc_user', :'doc_runtime_user'),
       format('ALTER ROLE %I SET search_path = document', :'doc_runtime_user')
\gexec

SELECT EXISTS (
    SELECT 1 FROM information_schema.tables
    WHERE table_schema = 'document' AND table_name = 'audit_events'
) AS doc_audit_exists
\gset
\if :doc_audit_exists
SELECT format('REVOKE UPDATE, DELETE ON TABLE document.audit_events FROM %I', :'doc_runtime_user')
\gexec
\endif

SELECT EXISTS (
    SELECT 1
    FROM pg_namespace AS n
    CROSS JOIN pg_roles AS r
    WHERE r.rolname = :'doc_runtime_user'
      AND (
          (n.nspname IN ('core', 'ai', 'learning') AND (has_schema_privilege(r.oid, n.oid, 'USAGE, CREATE') OR n.nspowner = r.oid))
          OR (n.nspname = 'document' AND has_schema_privilege(r.oid, n.oid, 'CREATE'))
      )
) AS invalid_doc_runtime_privs
\gset
\if :invalid_doc_runtime_privs
DO $$ BEGIN
    RAISE EXCEPTION 'Document runtime role has disallowed DDL or cross-schema privileges';
END $$;
\endif
\endif

COMMIT;
SQL
