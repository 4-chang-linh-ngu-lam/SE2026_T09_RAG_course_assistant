#!/bin/sh
set -eu

psql -v ON_ERROR_STOP=1 --host "${POSTGRES_HOST:-db}" --port "${POSTGRES_INTERNAL_PORT:-5432}" --username "$POSTGRES_ADMIN_USER" --dbname "$POSTGRES_DB" \
  -v admin_user="$POSTGRES_ADMIN_USER" \
  -v database_name="$POSTGRES_DB" \
  -v document_owner="$RAG_DOCUMENT_USER" \
  -v ai_owner="$RAG_AI_USER" \
  -v document_runtime="$RAG_DOCUMENT_RUNTIME_USER" \
  -v document_password="$RAG_DOCUMENT_RUNTIME_PASSWORD" \
  -v ai_runtime="$RAG_AI_RUNTIME_USER" \
  -v ai_password="$RAG_AI_RUNTIME_PASSWORD" <<'SQL'
SELECT format('CREATE ROLE %I LOGIN PASSWORD %L', :'document_runtime', :'document_password')
WHERE NOT EXISTS (SELECT FROM pg_roles WHERE rolname = :'document_runtime') \gexec
SELECT format('ALTER ROLE %I LOGIN PASSWORD %L', :'document_runtime', :'document_password') \gexec
SELECT format('CREATE ROLE %I LOGIN PASSWORD %L', :'ai_runtime', :'ai_password')
WHERE NOT EXISTS (SELECT FROM pg_roles WHERE rolname = :'ai_runtime') \gexec
SELECT format('ALTER ROLE %I LOGIN PASSWORD %L', :'ai_runtime', :'ai_password') \gexec
SELECT format('GRANT CONNECT ON DATABASE %I TO %I', :'database_name', :'document_runtime') \gexec
SELECT format('GRANT CONNECT ON DATABASE %I TO %I', :'database_name', :'ai_runtime') \gexec
SELECT format('REVOKE CREATE ON DATABASE %I FROM %I', :'database_name', :'document_runtime') \gexec
SELECT format('REVOKE CREATE ON DATABASE %I FROM %I', :'database_name', :'ai_runtime') \gexec
SELECT format('GRANT USAGE ON SCHEMA document_data TO %I', :'document_runtime') \gexec
SELECT format('GRANT USAGE ON SCHEMA rag_data TO %I', :'ai_runtime') \gexec
SELECT format('GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA document_data TO %I', :'document_runtime') \gexec
SELECT format('GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA rag_data TO %I', :'ai_runtime') \gexec
SELECT format('REVOKE UPDATE, DELETE ON document_data.operation_audit FROM %I', :'document_runtime') \gexec
SELECT format('ALTER DEFAULT PRIVILEGES FOR ROLE %I IN SCHEMA document_data GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO %I', :'document_owner', :'document_runtime') \gexec
SELECT format('ALTER DEFAULT PRIVILEGES FOR ROLE %I IN SCHEMA rag_data GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO %I', :'ai_owner', :'ai_runtime') \gexec
SQL
