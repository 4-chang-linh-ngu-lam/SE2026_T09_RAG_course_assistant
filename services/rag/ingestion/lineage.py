"""Read-only provenance views across Document and AI metadata."""

from __future__ import annotations

import uuid


class LineageService:
    def __init__(self, documents, indexing):
        self.documents = documents
        self.indexing = indexing

    def document(self, document_id: uuid.UUID | str) -> dict:
        document = self.documents.get_document(document_id)
        if document is None:
            raise ValueError("document not found")
        versions = self.documents.lineage_for_document(document_id)
        runs = self.indexing.lineage_for_versions(
            [str(version["id"]) for version in versions]
        )
        return {
            "document": document,
            "versions": versions,
            "indexing_runs": runs,
            "certifies_authorization": False,
        }
