"""Create the Learning-owned schema.

Revision ID: 0001_learning_schema
Revises:
"""

from alembic import op

import learning_service.models  # noqa: F401
from learning_service.db import Base

revision = "0001_learning_schema"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("CREATE SCHEMA IF NOT EXISTS learning")
    Base.metadata.create_all(bind=op.get_bind(), checkfirst=True)


def downgrade() -> None:
    Base.metadata.drop_all(bind=op.get_bind(), checkfirst=True)
    op.execute("DROP SCHEMA IF EXISTS learning")
