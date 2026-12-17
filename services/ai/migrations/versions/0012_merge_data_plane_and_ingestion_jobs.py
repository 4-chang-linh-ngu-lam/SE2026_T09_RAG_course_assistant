"""Merge data-plane provenance head and document ingestion jobs head."""

from __future__ import annotations

revision = "0012_merge_data_plane_and_ingestion_jobs"
down_revision = ("0010_ai_document_ingestion_jobs", "0011_provenance_append_only")
branch_labels = None
depends_on = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
