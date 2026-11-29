"""Explicit local-only provisioning for the dedicated Notification database."""

from psycopg import Error as PsycopgError
from psycopg import connect, sql
from sqlalchemy.engine import URL, make_url

from notification_service.config import Settings, settings

_LOCAL_HOSTS = {"db", "localhost", "127.0.0.1", "::1"}


def _urls(configuration: Settings) -> tuple[URL, URL]:
    if (
        configuration.environment == "production"
        or not configuration.allow_local_database_provisioning
    ):
        raise RuntimeError("Notification database provisioning requires local-only opt-in")
    if not configuration.database_admin_url or not configuration.database_url:
        raise RuntimeError("Notification admin and application database URLs are required")
    admin = make_url(configuration.database_admin_url.get_secret_value())
    app = make_url(configuration.database_url.get_secret_value())
    if admin.drivername != "postgresql+psycopg" or app.drivername != "postgresql+psycopg":
        raise RuntimeError("Notification provisioning requires PostgreSQL psycopg URLs")
    if admin.query or app.query or admin.host not in _LOCAL_HOSTS:
        raise RuntimeError(
            "Provisioning only accepts a local PostgreSQL instance without URL options"
        )
    if admin.database != "postgres" or (admin.host, admin.port or 5432) != (
        app.host,
        app.port or 5432,
    ):
        raise RuntimeError(
            "Notification admin/app URLs must target the same local PostgreSQL instance"
        )
    if app.database != configuration.database_name or app.username != configuration.database_user:
        raise RuntimeError(
            "Notification database URL identity does not match its dedicated settings"
        )
    if (
        not configuration.database_password
        or app.password != configuration.database_password.get_secret_value()
    ):
        raise RuntimeError("Notification URL and database password settings do not match")
    if not admin.username or admin.username == app.username:
        raise RuntimeError("Notification provisioning requires a separate PostgreSQL administrator")
    return admin, app


def provision_local_database(configuration: Settings = settings) -> None:
    admin, app = _urls(configuration)
    admin_conn = admin.set(drivername="postgresql").render_as_string(hide_password=False)
    app_conn = app.set(drivername="postgresql").render_as_string(hide_password=False)
    try:
        with connect(admin_conn, autocommit=True) as connection:
            current_user = connection.execute("SELECT current_user").fetchone()[0]
            admin_role = connection.execute(
                "SELECT rolsuper FROM pg_roles WHERE rolname = %s", (admin.username,)
            ).fetchone()
            if current_user != admin.username or admin_role is None or not admin_role[0]:
                raise RuntimeError("Local provisioning requires the configured database superuser")

            role = connection.execute(
                "SELECT oid, rolcanlogin, rolsuper, rolcreatedb, rolcreaterole, "
                "rolreplication, rolbypassrls FROM pg_roles WHERE rolname = %s",
                (configuration.database_user,),
            ).fetchone()
            if role is not None:
                if not role[1] or any(role[index] for index in (2, 3, 4, 5, 6)):
                    raise RuntimeError("Existing Notification role is not a restricted login role")
                memberships = connection.execute(
                    "SELECT count(*) FROM pg_auth_members WHERE member = %s OR roleid = %s",
                    (role[0], role[0]),
                ).fetchone()[0]
                if memberships:
                    raise RuntimeError("Existing Notification role has unexpected memberships")
            else:
                connection.execute(
                    sql.SQL(
                        "CREATE ROLE {} LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE "
                        "NOREPLICATION NOBYPASSRLS PASSWORD {}"
                    ).format(
                        sql.Identifier(configuration.database_user),
                        sql.Literal(configuration.database_password.get_secret_value()),
                    )
                )

            database = connection.execute(
                "SELECT datdba FROM pg_database WHERE datname = %s",
                (configuration.database_name,),
            ).fetchone()
            if database is None:
                connection.execute(
                    sql.SQL("CREATE DATABASE {} OWNER {}").format(
                        sql.Identifier(configuration.database_name),
                        sql.Identifier(configuration.database_user),
                    )
                )
            elif role is None or database[0] != role[0]:
                raise RuntimeError("Existing Notification database owner does not match its role")
            if database is not None:
                grants = connection.execute(
                    "SELECT acl.grantee FROM pg_database AS d CROSS JOIN LATERAL "
                    "aclexplode(COALESCE(d.datacl, acldefault('d', d.datdba))) AS acl "
                    "WHERE d.datname = %s",
                    (configuration.database_name,),
                ).fetchall()
                if any(row[0] not in {0, role[0]} for row in grants):
                    raise RuntimeError("Existing Notification database grants unexpected access")

        with connect(app_conn, autocommit=True) as connection:
            database_name, current_user = connection.execute(
                "SELECT current_database(), current_user"
            ).fetchone()
            if (database_name, current_user) != (
                configuration.database_name,
                configuration.database_user,
            ):
                raise RuntimeError("Notification database connection identity mismatch")
            grants = connection.execute(
                "SELECT acl.grantee FROM pg_database AS d CROSS JOIN LATERAL "
                "aclexplode(COALESCE(d.datacl, acldefault('d', d.datdba))) AS acl "
                "WHERE d.datname = current_database()"
            ).fetchall()
            allowed = {
                0,
                connection.execute(
                    "SELECT oid FROM pg_roles WHERE rolname = current_user"
                ).fetchone()[0],
            }
            if any(row[0] not in allowed for row in grants):
                raise RuntimeError("Notification database has grants to an unapproved role")
            connection.execute(
                sql.SQL("REVOKE ALL PRIVILEGES ON DATABASE {} FROM PUBLIC").format(
                    sql.Identifier(configuration.database_name)
                )
            )
            connection.execute(
                sql.SQL("GRANT CONNECT ON DATABASE {} TO {}").format(
                    sql.Identifier(configuration.database_name),
                    sql.Identifier(configuration.database_user),
                )
            )
    except PsycopgError:
        raise RuntimeError(
            "Notification database provisioning failed; connection details were not logged"
        ) from None


if __name__ == "__main__":
    provision_local_database()
    print("Notification local database provisioning completed.")
