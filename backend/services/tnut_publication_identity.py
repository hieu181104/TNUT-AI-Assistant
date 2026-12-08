from __future__ import annotations

from fastapi import HTTPException
from sqlalchemy import select

from models.entities import Document
from services.tnut_web_registry import versions, attachments


def publication_family(db, document: Document):
    """Return (advisory-lock key, document ids) for one exact attachment family."""
    if document.source_type == 'text':
        ids = db.scalars(select(Document.id).where(
            Document.source_type == 'text', Document.source_url == document.source_url,
            Document.category == document.category,
        )).all()
        return 'html:' + document.category + ':' + document.source_url, set(ids)

    attachment_ids = db.scalars(select(versions.c.attachment_id).where(
        versions.c.document_id == document.id).distinct()).all()
    if len(attachment_ids) != 1:
        raise HTTPException(409, 'Cannot verify exact attachment identity for this document; review registry links first')
    attachment_id = attachment_ids[0]
    ids = db.scalars(select(versions.c.document_id).where(
        versions.c.attachment_id == attachment_id).distinct()).all()
    return 'attachment:' + str(attachment_id), set(ids)


def registered_attachment(db, document: Document):
    """Return official exact PDF/DOCX/PPTX file URL for Admin preview, if unambiguous."""
    if document.source_type == 'text':
        return None
    rows = db.execute(select(attachments.c.file_url, attachments.c.file_name)
        .select_from(versions.join(attachments, versions.c.attachment_id == attachments.c.id))
        .where(versions.c.document_id == document.id).distinct()).all()
    if len(rows) == 1:
        return {'url': rows[0][0], 'name': rows[0][1]}
    return None
