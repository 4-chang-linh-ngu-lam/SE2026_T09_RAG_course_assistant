from datetime import UTC, datetime
from uuid import uuid4

import pytest

from document_service.pagination import (
    InvalidDocumentCursor,
    decode_document_cursor,
    encode_document_cursor,
)


def test_cursor_roundtrip_is_opaque_and_bound_to_resource_scope():
    created_at = datetime.now(UTC)
    item_id = uuid4()
    cursor = encode_document_cursor(created_at, item_id, "owner:teacher-1")

    decoded_at, decoded_id = decode_document_cursor(cursor, scope="owner:teacher-1")

    assert decoded_at == created_at
    assert decoded_id == item_id
    assert str(item_id) not in cursor
    with pytest.raises(InvalidDocumentCursor):
        decode_document_cursor(cursor, scope="owner:teacher-2")


@pytest.mark.parametrize("cursor", ["", "not-a-cursor", "!!!!", "A" * 513])
def test_invalid_cursor_is_rejected(cursor):
    with pytest.raises(InvalidDocumentCursor):
        decode_document_cursor(cursor, scope="class:1")
