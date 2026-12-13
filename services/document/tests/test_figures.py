"""Question figures are served with exactly the document's class access (P3 image rule)."""

import json
from uuid import UUID

import pymupdf
from conftest import INTERNAL_KEY, bearer, class_documents

from app.model_registry import DocumentVersion

PNG_MAGIC = b"\x89PNG\r\n\x1a\n"


def _pdf_with_figure() -> bytes:
    doc = pymupdf.open()
    page = doc.new_page(width=595, height=842)
    page.insert_text((72, 60), "Hinh 1. So do mach dien")
    page.draw_rect(pymupdf.Rect(100, 100, 400, 300), color=(0, 0, 0), fill=(0.2, 0.4, 0.8))
    data = doc.tobytes()
    doc.close()
    return data


def _set_canonical(db_session, storage, version_id: str) -> None:
    canonical = {
        "schema_version": "idp-canonical-1",
        "pages": [
            {
                "page_number": 1,
                "page_size": [595, 842],
                "blocks": [
                    {
                        "block_id": "b-text",
                        "type": "Text",
                        "text": "Hình 1. Sơ đồ mạch điện",
                        "bbox": [72, 40, 400, 70],
                    },
                    {
                        "block_id": "b-fig",
                        "type": "Picture",
                        "caption": "Hình 1",
                        "bbox": [100, 100, 400, 300],
                    },
                    {"block_id": "b-icon", "type": "Picture", "bbox": [10, 10, 20, 20]},
                ],
            }
        ],
    }
    with db_session() as session:
        version = session.get(DocumentVersion, UUID(version_id))
        version.processing_status = "SUCCESS"
        version.canonical_schema_version = canonical["schema_version"]
        version.canonical_storage_key = f"canonical/{version.id}.json"
        version.canonical_sha256 = storage.save_bytes(
            version.canonical_storage_key, json.dumps(canonical).encode()
        )
        version.acceptance_mode = "AUTO_PUBLISHED"
        session.commit()


def _pdf_document(upload, db_session, storage):
    response = upload(filename="mach-dien.pdf", content=_pdf_with_figure(), mime="application/pdf")
    assert response.status_code == 201, response.text
    document = response.json()
    _set_canonical(db_session, storage, document["latest_version"]["id"])
    return document


def _figure_path(class_id, document, block_id="b-fig"):
    version_id = document["latest_version"]["id"]
    return f"{class_documents(class_id)}/{document['id']}/versions/{version_id}/figures/{block_id}"


def test_figure_follows_class_grant_and_revocation(client, core, upload, db_session, storage):
    document = _pdf_document(upload, db_session, storage)
    path = _figure_path(core.class_id, document)

    # Owner teacher sees the figure of a library document that is not shared yet; students do not.
    assert client.get(path, headers=bearer("primary")).status_code == 200
    assert client.get(path, headers=bearer("student")).status_code == 404

    grants = f"{class_documents(core.class_id)}/grants"
    assert (
        client.post(
            grants, json={"document_id": document["id"]}, headers=bearer("primary")
        ).status_code
        == 201
    )
    shown = client.get(path, headers=bearer("student"))
    assert shown.status_code == 200
    assert shown.headers["content-type"] == "image/png"
    assert "no-store" in shown.headers["cache-control"]
    assert shown.content.startswith(PNG_MAGIC)
    pix = pymupdf.Pixmap(shown.content)
    assert pix.width >= 500 and pix.height >= 350  # 300×200 pt crop rendered at 2×

    # Another class and another school never see it.
    assert (
        client.get(
            _figure_path(core.second_class_id, document), headers=bearer("student")
        ).status_code
        == 404
    )
    assert client.get(path, headers=bearer("outsider")).status_code in (403, 404)

    # Revoking the share hides the figure immediately.
    assert client.delete(f"{grants}/{document['id']}", headers=bearer("primary")).status_code == 204
    assert client.get(path, headers=bearer("student")).status_code == 404


def test_only_real_figure_blocks_are_rendered(client, core, upload, db_session, storage):
    document = _pdf_document(upload, db_session, storage)
    for block_id in ("b-text", "b-icon", "missing", "x" * 300):
        assert (
            client.get(
                _figure_path(core.class_id, document, block_id), headers=bearer("primary")
            ).status_code
            == 404
        )


def test_internal_figure_requires_the_service_key(client, upload, db_session, storage):
    document = _pdf_document(upload, db_session, storage)
    path = f"/internal/v1/documents/{document['id']}/versions/{document['latest_version']['id']}/figures/b-fig"
    assert client.get(path).status_code == 401
    response = client.get(path, headers=INTERNAL_KEY)
    assert response.status_code == 200 and response.content.startswith(PNG_MAGIC)
