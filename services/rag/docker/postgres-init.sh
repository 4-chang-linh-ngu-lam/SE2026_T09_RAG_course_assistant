#!/bin/sh
set -eu

psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname "$POSTGRES_DB" \
  -v ai_user="$RAG_AI_USER" \
  -v ai_password="$RAG_AI_PASSWORD" \
  -v document_user="$RAG_DOCUMENT_USER" \
  -v document_password="$RAG_DOCUMENT_PASSWORD" \
  -v database_name="$POSTGRES_DB" <<'SQL'
SELECT format('CREATE ROLE %I LOGIN PASSWORD %L', :'ai_user', :'ai_password')
WHERE NOT EXISTS (SELECT FROM pg_roles WHERE rolname = :'ai_user') \gexec
SELECT format('GRANT CONNECT, CREATE ON DATABASE %I TO %I', :'database_name', :'ai_user') \gexec
SELECT format('CREATE ROLE %I LOGIN PASSWORD %L', :'document_user', :'document_password')
WHERE NOT EXISTS (SELECT FROM pg_roles WHERE rolname = :'document_user') \gexec
SELECT format('GRANT CONNECT, CREATE ON DATABASE %I TO %I', :'database_name', :'document_user') \gexec
SQL
