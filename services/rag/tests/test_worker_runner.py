from __future__ import annotations

import uuid
from datetime import UTC, datetime

from services.rag.worker.executor import _json_result


def test_job_result_normalizes_repository_uuid_and_datetime_values():
    document_id = uuid.uuid4()
    version_id = uuid.uuid4()
    published_at = datetime.now(UTC)

    result = _json_result(
        {
            "document_id": document_id,
            "published": {
                "id": version_id,
                "updated_at": published_at,
            },
        }
    )

    assert result == {
        "document_id": str(document_id),
        "published": {"id": str(version_id), "updated_at": published_at.isoformat()},
    }
