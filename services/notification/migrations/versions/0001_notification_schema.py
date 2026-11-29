"""Create the Notification-owned schema and tables.

Revision ID: 0001_notification_schema
Revises:
"""

from alembic import op

import notification_service.models  # noqa: F401
from notification_service.db import Base

revision = "0001_notification_schema"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("CREATE SCHEMA IF NOT EXISTS notification")
    Base.metadata.create_all(bind=op.get_bind(), checkfirst=True)


def downgrade() -> None:
    Base.metadata.drop_all(bind=op.get_bind(), checkfirst=True)
    op.execute("DROP SCHEMA IF EXISTS notification")
