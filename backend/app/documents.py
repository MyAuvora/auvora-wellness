"""Files kept on a client's profile: paper waivers, agreements and other documents."""

from __future__ import annotations

import base64
import binascii
import re
from datetime import datetime, timezone
from enum import Enum
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Response, status
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select

from .audit import record_audit_event
from .authorization import Permission
from .database import TenantSession
from .dependencies import Principal, get_db, require_permission
from .models import Client, ClientDocument, generate_id

router = APIRouter(prefix="/api/v1", tags=["documents"])

MAX_DOCUMENT_BYTES = 10 * 1024 * 1024
FILE_SIGNATURES: dict[str, tuple[bytes, ...]] = {
    "application/pdf": (b"%PDF-",),
    "image/png": (b"\x89PNG\r\n\x1a\n",),
    "image/jpeg": (b"\xff\xd8\xff",),
    "image/webp": (b"RIFF",),
    "image/heic": (b"ftypheic", b"ftypheix", b"ftypmif1", b"ftyphevc"),
}


class DocumentCategory(str, Enum):
    WAIVER = "waiver"
    AGREEMENT = "agreement"
    MEDICAL_CLEARANCE = "medical_clearance"
    IDENTIFICATION = "identification"
    OTHER = "other"


class ClientDocumentCreate(BaseModel):
    filename: str = Field(min_length=1, max_length=255)
    content_type: str = Field(max_length=100)
    category: DocumentCategory = DocumentCategory.OTHER
    note: str = Field(default="", max_length=1000)
    content_base64: str = Field(min_length=4, max_length=(MAX_DOCUMENT_BYTES * 4) // 3 + 8)


class ClientDocumentResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    client_id: str
    category: str
    filename: str
    content_type: str
    size_bytes: int
    note: str
    uploaded_by_user_id: str | None
    created_at: datetime


def _matches_signature(content_type: str, content: bytes) -> bool:
    signatures = FILE_SIGNATURES.get(content_type)
    if signatures is None:
        return False
    if content_type == "image/heic":
        return content[4:12] in signatures
    if content_type == "image/webp":
        return content.startswith(b"RIFF") and content[8:12] == b"WEBP"
    return content.startswith(signatures)


def _safe_filename(filename: str) -> str:
    name = filename.replace("\\", "/").rsplit("/", 1)[-1]
    name = re.sub(r"[^A-Za-z0-9._ -]+", "_", name).strip(" .") or "document"
    return name[:255]


def _documents(database: TenantSession, client_id: str) -> list[ClientDocumentResponse]:
    rows = database.scalars(
        select(ClientDocument)
        .where(ClientDocument.client_id == client_id, ClientDocument.archived_at.is_(None))
        .order_by(ClientDocument.created_at.desc())
    )
    return [ClientDocumentResponse.model_validate(row) for row in rows]


def _file_response(document: ClientDocument) -> Response:
    return Response(
        content=document.content,
        media_type=document.content_type,
        headers={
            "Content-Disposition": f'attachment; filename="{_safe_filename(document.filename)}"',
            "X-Content-Type-Options": "nosniff",
            "Cache-Control": "private, no-store",
        },
    )


def _live_document(database: TenantSession, document_id: str) -> ClientDocument:
    document = database.get(ClientDocument, document_id)
    if document is None or document.archived_at is not None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Document not found")
    return document


@router.get("/clients/{client_id}/documents", response_model=list[ClientDocumentResponse])
def list_client_documents(
    client_id: str,
    principal: Annotated[Principal, Depends(require_permission(Permission.CLIENT_READ))],
    database: Annotated[TenantSession, Depends(get_db)],
) -> list[ClientDocumentResponse]:
    if database.get(Client, client_id) is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Client not found")
    return _documents(database, client_id)


@router.post(
    "/clients/{client_id}/documents", response_model=ClientDocumentResponse, status_code=201
)
def upload_client_document(
    client_id: str,
    request: ClientDocumentCreate,
    principal: Annotated[Principal, Depends(require_permission(Permission.CLIENT_MANAGE))],
    database: Annotated[TenantSession, Depends(get_db)],
) -> ClientDocumentResponse:
    if database.get(Client, client_id) is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Client not found")
    content_type = request.content_type.strip().lower()
    if content_type not in FILE_SIGNATURES:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_ENTITY, "Upload a PDF, JPG, PNG, WEBP or HEIC file"
        )
    try:
        content = base64.b64decode(request.content_base64, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "File data is invalid") from exc
    if not content:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "The file is empty")
    if len(content) > MAX_DOCUMENT_BYTES:
        raise HTTPException(status.HTTP_413_REQUEST_ENTITY_TOO_LARGE, "Files can be up to 10 MB")
    if not _matches_signature(content_type, content):
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_ENTITY, "The file contents do not match its type"
        )
    document = ClientDocument(
        id=generate_id("document"),
        organization_id=principal.organization_id,
        client_id=client_id,
        category=request.category.value,
        filename=_safe_filename(request.filename),
        content_type=content_type,
        size_bytes=len(content),
        content=content,
        note=request.note.strip(),
        uploaded_by_user_id=principal.user_id,
    )
    database.add(document)
    database.flush()
    record_audit_event(
        database,
        principal,
        action="client_document.upload",
        entity_type="client_document",
        entity_id=document.id,
        detail={"client_id": client_id, "category": document.category, "bytes": len(content)},
    )
    return ClientDocumentResponse.model_validate(document)


@router.get("/client-documents/{document_id}/file")
def download_client_document(
    document_id: str,
    principal: Annotated[Principal, Depends(require_permission(Permission.CLIENT_READ))],
    database: Annotated[TenantSession, Depends(get_db)],
) -> Response:
    document = _live_document(database, document_id)
    record_audit_event(
        database,
        principal,
        action="client_document.download",
        entity_type="client_document",
        entity_id=document.id,
        detail={"client_id": document.client_id},
    )
    return _file_response(document)


@router.delete("/client-documents/{document_id}", status_code=204)
def archive_client_document(
    document_id: str,
    principal: Annotated[Principal, Depends(require_permission(Permission.CLIENT_MANAGE))],
    database: Annotated[TenantSession, Depends(get_db)],
) -> Response:
    document = _live_document(database, document_id)
    document.archived_at = datetime.now(timezone.utc)
    record_audit_event(
        database,
        principal,
        action="client_document.archive",
        entity_type="client_document",
        entity_id=document.id,
        detail={"client_id": document.client_id},
    )
    return Response(status_code=204)


def _portal_client(
    principal: Annotated[Principal, Depends(require_permission(Permission.CLIENT_PORTAL))],
) -> Principal:
    if principal.client_id is None:
        raise HTTPException(
            status.HTTP_403_FORBIDDEN, "Signed-in account is not linked to a client"
        )
    return principal


@router.get("/client-portal/documents", response_model=list[ClientDocumentResponse])
def list_my_documents(
    principal: Annotated[Principal, Depends(_portal_client)],
    database: Annotated[TenantSession, Depends(get_db)],
) -> list[ClientDocumentResponse]:
    assert principal.client_id is not None
    return _documents(database, principal.client_id)


@router.get("/client-portal/documents/{document_id}/file")
def download_my_document(
    document_id: str,
    principal: Annotated[Principal, Depends(_portal_client)],
    database: Annotated[TenantSession, Depends(get_db)],
) -> Response:
    document = _live_document(database, document_id)
    if document.client_id != principal.client_id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Document not found")
    return _file_response(document)
