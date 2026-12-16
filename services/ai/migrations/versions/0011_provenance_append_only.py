"""Keep ai.generation_provenance append-only for every role except its owner.

``docker/init-ai-db.sh`` revokes UPDATE/DELETE from the runtime role only when the table
already exists, but on a fresh database it runs before the migrations: the table is then
created later and the schema's default privileges grant the runtime role UPDATE/DELETE.
This migration closes that gap by revoking both from every non-owner grantee (and PUBLIC),
whatever the runtime role is called. Foreign-key cascades still run as the owner.
"""

from alembic import op

revision = "0011_provenance_append_only"
down_revision = "0010_figure_readings"
branch_labels = None
depends_on = None


def upgrade() -> None:
    if op.get_bind().dialect.name != "postgresql":
        return
    op.execute(
        """
        DO $$
        DECLARE
            grantee_name text;
        BEGIN
            IF to_regclass('ai.generation_provenance') IS NULL THEN
                RETURN;
            END IF;
            REVOKE UPDATE, DELETE, TRUNCATE ON TABLE ai.generation_provenance FROM PUBLIC;
            FOR grantee_name IN
                SELECT DISTINCT p.grantee
                FROM information_schema.role_table_grants AS p
                JOIN pg_class AS c ON c.relname = p.table_name
                JOIN pg_namespace AS n ON n.oid = c.relnamespace AND n.nspname = p.table_schema
                WHERE p.table_schema = 'ai'
                  AND p.table_name = 'generation_provenance'
                  AND p.privilege_type IN ('UPDATE', 'DELETE', 'TRUNCATE')
                  AND p.grantee <> pg_get_userbyid(c.relowner)
                  AND p.grantee <> 'PUBLIC'
            LOOP
                EXECUTE format(
                    'REVOKE UPDATE, DELETE, TRUNCATE ON TABLE ai.generation_provenance FROM %I',
                    grantee_name
                );
            END LOOP;
        END $$;
        """
    )


def downgrade() -> None:
    # Privileges are not restored: re-granting UPDATE/DELETE on an audit table is never
    # what a rollback of application code needs.
    pass
