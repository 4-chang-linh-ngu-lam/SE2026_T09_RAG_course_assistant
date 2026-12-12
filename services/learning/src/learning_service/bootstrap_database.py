"""Opt-in provisioning for a local Learning-owned PostgreSQL database only."""

from psycopg import Error as PsycopgError
from psycopg import connect, sql
from sqlalchemy.engine import make_url

from learning_service.config import Settings, settings

_LOCAL_HOSTS = {"db", "localhost", "127.0.0.1", "::1"}


def provision_local_database(configuration: Settings = settings) -> None:
    if (
        configuration.environment == "production"
        or not configuration.allow_local_database_provisioning
        or configuration.database_url is None
        or configuration.database_admin_url is None
        or configuration.database_password is None
    ):
        raise RuntimeError("Learning DB provisioning requires explicit Development/Testing opt-in")
    admin = make_url(configuration.database_admin_url.get_secret_value())
    learning = make_url(configuration.database_url.get_secret_value())
    if (
        admin.drivername != "postgresql+psycopg"
        or learning.drivername != "postgresql+psycopg"
        or admin.query
        or learning.query
        or admin.host not in _LOCAL_HOSTS
        or admin.database != "postgres"
        or (admin.host, admin.port or 5432) != (learning.host, learning.port or 5432)
        or learning.database != configuration.database_name
        or learning.username != configuration.database_user
        or learning.password != configuration.database_password.get_secret_value()
        or not admin.username
        or admin.username == learning.username
    ):
        raise RuntimeError(
            "Learning DB provisioning URLs do not match the local dedicated database"
        )
    try:
        with connect(
            admin.set(drivername="postgresql").render_as_string(hide_password=False),
            autocommit=True,
        ) as connection:
            admin_user = connection.execute("SELECT current_user").fetchone()[0]
            role = connection.execute(
                "SELECT oid, rolsuper, rolcreatedb, rolcreaterole, rolreplication, rolbypassrls "
                "FROM pg_roles WHERE rolname = %s",
                (admin.username,),
            ).fetchone()
            if admin_user != admin.username or role is None or not role[1]:
                raise RuntimeError("Configured local Learning DB administrator is not verified")
            app_role = connection.execute(
                "SELECT oid, rolcanlogin, rolsuper, rolcreatedb, rolcreaterole, rolreplication, rolbypassrls "
                "FROM pg_roles WHERE rolname = %s",
                (configuration.database_user,),
            ).fetchone()
            if app_role is not None:
                if not app_role[1] or any(app_role[i] for i in range(2, 7)):
                    raise RuntimeError("Existing Learning role is not a restricted login role")
                memberships = connection.execute(
                    "SELECT count(*) FROM pg_auth_members WHERE member=%s OR roleid=%s",
                    (app_role[0], app_role[0]),
                ).fetchone()[0]
                if memberships:
                    raise RuntimeError("Existing Learning role has unexpected memberships")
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
                "SELECT datdba FROM pg_database WHERE datname=%s", (configuration.database_name,)
            ).fetchone()
            if database is None:
                connection.execute(
                    sql.SQL("CREATE DATABASE {} OWNER {}").format(
                        sql.Identifier(configuration.database_name),
                        sql.Identifier(configuration.database_user),
                    )
                )
            elif app_role is None or database[0] != app_role[0]:
                raise RuntimeError("Existing Learning database owner does not match its role")
        with connect(
            learning.set(drivername="postgresql").render_as_string(hide_password=False),
            autocommit=True,
        ) as connection:
            identity = connection.execute("SELECT current_database(), current_user").fetchone()
            if identity != (configuration.database_name, configuration.database_user):
                raise RuntimeError("Learning DB application identity did not verify")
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
            "Learning local DB provisioning failed; connection details were not logged"
        ) from None


if __name__ == "__main__":
    provision_local_database()
    print("Learning local database provisioning completed.")
