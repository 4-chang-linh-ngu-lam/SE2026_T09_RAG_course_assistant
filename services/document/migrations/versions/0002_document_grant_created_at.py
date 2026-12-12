"""Add audit timestamps missing from the Document model's initial schema."""

import sqlalchemy as sa
from alembic import op

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None

SCHEMA = "document"


def upgrade() -> None:
    op.add_column(
        "document_versions",
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        schema=SCHEMA,
    )
    op.add_column(
        "document_grants",
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        schema=SCHEMA,
    )
    op.add_column(
        "document_grants",
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        schema=SCHEMA,
    )


def downgrade() -> None:
    op.drop_column("document_grants", "updated_at", schema=SCHEMA)
    op.drop_column("document_grants", "created_at", schema=SCHEMA)
    op.drop_column("document_versions", "updated_at", schema=SCHEMA)
