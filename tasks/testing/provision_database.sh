#!/bin/sh
set -eu

if [ "${LUMI_ENVIRONMENT:-}" != "testing" ] && [ "${LUMI_ENVIRONMENT:-}" != "development" ]; then
  echo "Database provisioning is restricted to isolated Development/Testing environments." >&2
  exit 2
fi
case "${PGHOST:-}" in
  db|localhost|127.0.0.1|::1) ;;
  *) echo "Database provisioning only accepts the local Compose database host." >&2; exit 2 ;;
esac

case "${APP_DB_NAME:-}" in
  ''|*[!a-z0-9_]*|[!a-z]*) echo "Invalid Testing database name." >&2; exit 2 ;;
esac
case "${APP_DB_USER:-}" in
  ''|*[!a-z0-9_]*|[!a-z]*) echo "Invalid Testing database role name." >&2; exit 2 ;;
esac
case "${APP_DB_PASSWORD:-}" in
  ''|*[!a-f0-9]*) echo "Invalid generated Testing database password." >&2; exit 2 ;;
esac

admin_is_superuser=$(psql --no-psqlrc --tuples-only --no-align --set=ON_ERROR_STOP=1 \
  --dbname=postgres --command="SELECT rolsuper FROM pg_roles WHERE rolname = current_user")
if [ "$admin_is_superuser" != "t" ]; then
  echo "Testing database provisioning requires the configured disposable-cluster administrator." >&2
  exit 3
fi

role_flags=$(psql --no-psqlrc --tuples-only --no-align --set=ON_ERROR_STOP=1 \
  --dbname=postgres --command="SELECT concat(rolcanlogin::int, rolsuper::int, rolcreatedb::int, rolcreaterole::int, rolreplication::int, rolbypassrls::int) FROM pg_roles WHERE rolname = '$APP_DB_USER'")
if [ -n "$role_flags" ]; then
  if [ "$role_flags" != "100000" ]; then
    echo "Existing Testing application role has unexpected login or elevated privileges." >&2
    exit 3
  fi
  role_oid=$(psql --no-psqlrc --tuples-only --no-align --set=ON_ERROR_STOP=1 \
    --dbname=postgres --command="SELECT oid FROM pg_roles WHERE rolname = '$APP_DB_USER'")
  memberships=$(psql --no-psqlrc --tuples-only --no-align --set=ON_ERROR_STOP=1 \
    --dbname=postgres --command="SELECT count(*) FROM pg_auth_members WHERE member = $role_oid OR roleid = $role_oid")
  if [ "$memberships" != "0" ]; then
    echo "Existing Testing application role has unexpected memberships." >&2
    exit 3
  fi
  PGPASSWORD="$POSTGRES_PASSWORD" psql --no-psqlrc --set=ON_ERROR_STOP=1 \
    --dbname=postgres <<'SQL'
\getenv app_user APP_DB_USER
\getenv app_password APP_DB_PASSWORD
ALTER ROLE :"app_user" PASSWORD :'app_password';
SQL
else
  PGPASSWORD="$POSTGRES_PASSWORD" psql --no-psqlrc --set=ON_ERROR_STOP=1 \
    --dbname=postgres <<'SQL'
\getenv app_user APP_DB_USER
\getenv app_password APP_DB_PASSWORD
CREATE ROLE :"app_user" LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS PASSWORD :'app_password';
SQL
  role_oid=$(psql --no-psqlrc --tuples-only --no-align --set=ON_ERROR_STOP=1 \
    --dbname=postgres --command="SELECT oid FROM pg_roles WHERE rolname = '$APP_DB_USER'")
fi

db_owner=$(psql --no-psqlrc --tuples-only --no-align --set=ON_ERROR_STOP=1 \
  --dbname=postgres --command="SELECT datdba FROM pg_database WHERE datname = '$APP_DB_NAME'")
if [ -z "$db_owner" ]; then
  psql --no-psqlrc --set=ON_ERROR_STOP=1 \
    --dbname=postgres --command="CREATE DATABASE $APP_DB_NAME OWNER $APP_DB_USER"
elif [ "$db_owner" != "$role_oid" ]; then
  echo "Existing Testing database owner does not match its application role." >&2
  exit 3
else
  unexpected_grants=$(psql --no-psqlrc --tuples-only --no-align --set=ON_ERROR_STOP=1 \
    --dbname=postgres --command="SELECT count(*) FROM pg_database AS d CROSS JOIN LATERAL aclexplode(COALESCE(d.datacl, acldefault('d', d.datdba))) AS acl WHERE d.datname = '$APP_DB_NAME' AND acl.grantee NOT IN (0, $role_oid)")
  if [ "$unexpected_grants" != "0" ]; then
    echo "Existing Testing database grants access to an unapproved role." >&2
    exit 3
  fi
fi

psql --no-psqlrc --set=ON_ERROR_STOP=1 --dbname=postgres \
  --command="REVOKE ALL PRIVILEGES ON DATABASE $APP_DB_NAME FROM PUBLIC"
psql --no-psqlrc --set=ON_ERROR_STOP=1 --dbname=postgres \
  --command="GRANT CONNECT ON DATABASE $APP_DB_NAME TO $APP_DB_USER"

printf '{"status":"database_ready","environment":"%s"}\n' "$LUMI_ENVIRONMENT"
