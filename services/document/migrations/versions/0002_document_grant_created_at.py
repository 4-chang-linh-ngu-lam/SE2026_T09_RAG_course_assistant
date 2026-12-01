"""Add the grant creation timestamp already owned by the Document model."""

import sqlalchemy as sa
from alembic import op

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None

SCHEMA = "document"


def upgrade() -> None:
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


def downgrade() -> None:
    op.drop_column("document_grants", "created_at", schema=SCHEMA)
