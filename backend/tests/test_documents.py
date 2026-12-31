from __future__ import annotations

import base64

from fastapi.testclient import TestClient
from sqlalchemy.orm import sessionmaker

from app.database import TenantSession
from app.main import app
from tests.test_commerce import development_headers

PDF = b"%PDF-1.4\n1 0 obj<<>>endobj\ntrailer<<>>\n%%EOF"


def upload(client: TestClient, content: bytes, content_type: str = "application/pdf") -> int:
    return client.post(
        "/api/v1/clients/client_a/documents",
        headers=development_headers(),
        json={
            "filename": "../old waiver.pdf",
            "content_type": content_type,
            "category": "waiver",
            "content_base64": base64.b64encode(content).decode(),
        },
    ).status_code


def test_upload_list_download_and_archive(seeded_factory: sessionmaker[TenantSession]) -> None:
    with TestClient(app) as client:
        assert upload(client, PDF) == 201
        assert upload(client, b"not a pdf at all") == 422
        assert upload(client, PDF, "text/html") == 422
        listed = client.get("/api/v1/clients/client_a/documents", headers=development_headers())
        assert listed.status_code == 200
        [document] = listed.json()
        assert document["filename"] == "old waiver.pdf"
        assert document["size_bytes"] == len(PDF)
        assert "content" not in document
        file = client.get(
            f"/api/v1/client-documents/{document['id']}/file", headers=development_headers()
        )
        assert file.status_code == 200
        assert file.content == PDF
        assert file.headers["x-content-type-options"] == "nosniff"
        assert file.headers["content-disposition"].startswith("attachment")
        archived = client.delete(
            f"/api/v1/client-documents/{document['id']}", headers=development_headers()
        )
        assert archived.status_code == 204
        assert (
            client.get(
                f"/api/v1/client-documents/{document['id']}/file", headers=development_headers()
            ).status_code
            == 404
        )
        assert (
            client.get("/api/v1/clients/client_a/documents", headers=development_headers()).json()
            == []
        )
