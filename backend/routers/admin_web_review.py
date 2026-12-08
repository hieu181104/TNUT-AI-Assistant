from __future__ import annotations

from typing import Annotated, Literal
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from db_session import get_db
from models.entities import Document, DocumentChunk, DocumentProcessingJob

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field

from models.entities import User
from routers.auth import get_current_admin
from services.tnut_web_approvals import (
    ReviewDecisionError, approval_db, approve_ingest, get_approval,
    get_case, list_approvals, retry_failed,
)
from services.tnut_web_review_queue import case_counts, change_status, fetch_rows
from services.tnut_web_review_activity import list_activity_rows
from services.tnut_web_version_review import approve_version, get_version_approval, version_summary

router = APIRouter(prefix="/admin/web-review", tags=["Admin - Web Review"])
Admin = Annotated[User, Depends(get_current_admin)]
DB = Annotated[Session, Depends(get_db)]


class MarkDecision(BaseModel):
    status: Literal["reviewed", "dismissed", "pending"]
    note: str = Field(default="", max_length=2000)


class ImportApproval(BaseModel):
    confirmed_checked_original: bool
    confirmed_no_personal_data: bool
    confirmed_official_source: bool
    reviewer_note: str = Field(min_length=10, max_length=2000)


class VersionApproval(ImportApproval):
    confirmed_compared_previous_version: bool
    confirmed_version_change_required: bool


def conflict(exc: Exception):
    raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.get("/summary")
def summary(_admin: Admin):
    with approval_db() as db:
        states = {s: 0 for s in ("approved", "processing", "queued", "linked_existing", "failed", "blocked")}
        for row in db.execute("SELECT state, COUNT(*) AS n FROM web_ingest_approvals GROUP BY state"):
            states[row["state"]] = row["n"]
        return {"review_inbox": case_counts(db), "ingest_approvals": states,
                "version_approvals": version_summary(db)}


@router.get("/cases")
def cases(_admin: Admin, status: Literal["pending", "reviewed", "dismissed", "resolved", "all"] = "pending",
          limit: int = Query(default=50, ge=1, le=200)):
    with approval_db() as db:
        rows = [dict(row) for row in fetch_rows(db, status, limit)]
        return {"counts": case_counts(db), "items": rows}


@router.get("/approval-activity")
def approval_activity(
    _admin: Admin, db: DB,
    hours: int = Query(24, ge=1, le=8760),
    offset: int = Query(0, ge=0),
    limit: int = Query(30, ge=1, le=100),
    kind: Literal["all", "ingest", "version"] = "all",
):
    """Read-only approval history with document/job states; never activates RAG."""
    with approval_db() as inbox:
        version_summary(inbox)  # Initialize version table if still absent.
        total, items = list_activity_rows(inbox, hours=hours, offset=offset,
                                          limit=limit, kind=kind)

    ids = set()
    for item in items:
        try:
            if item["document_id"]:
                ids.add(UUID(item["document_id"]))
        except ValueError:
            pass
    if ids:
        docs = {doc.id: doc for doc in db.scalars(
            select(Document).where(Document.id.in_(ids))
        ).all()}
        jobs = {}
        for job in db.scalars(select(DocumentProcessingJob).where(
            DocumentProcessingJob.document_id.in_(ids)
        ).order_by(DocumentProcessingJob.created_at.desc(), DocumentProcessingJob.id.desc())):
            jobs.setdefault(job.document_id, job)
        chunks = {doc_id: (int(count), int(active or 0)) for doc_id, count, active in db.execute(
            select(DocumentChunk.document_id, func.count(DocumentChunk.id),
                   func.count(DocumentChunk.id).filter(DocumentChunk.is_active.is_(True)))
            .where(DocumentChunk.document_id.in_(ids))
            .group_by(DocumentChunk.document_id)
        )}
    else:
        docs, jobs, chunks = {}, {}, {}

    for item in items:
        try:
            document_id = UUID(item["document_id"]) if item["document_id"] else None
        except ValueError:
            document_id = None
        document = docs.get(document_id)
        job = jobs.get(document_id)
        total_chunks, active_chunks = chunks.get(document_id, (0, 0))
        item.update(
            document_title=document.title if document else None,
            document_status=document.status if document else None,
            is_active=document.is_active if document else None,
            scope_type=document.scope_type if document else None,
            latest_job_id=str(job.id) if job else None,
            latest_job_status=job.status if job else None,
            latest_job_error=job.error_message if job else None,
            chunks=total_chunks,
            active_chunks=active_chunks,
        )
    return {"total": total, "offset": offset, "limit": limit,
            "hours": hours, "kind": kind, "items": items}


@router.get("/cases/{case_id}")
def case_details(case_id: str, _admin: Admin):
    try:
        with approval_db() as db:
            row = get_case(db, case_id)
            if not row:
                raise HTTPException(404, "Case not found")
            return {"case": row, "approval": get_approval(db, case_id),
                    "version_approval": get_version_approval(db, case_id)}
    except ReviewDecisionError as exc:
        raise HTTPException(422, str(exc)) from exc


@router.post("/cases/{case_id}/mark")
def mark(case_id: str, data: MarkDecision, _admin: Admin):
    try:
        with approval_db() as db:
            row = get_case(db, case_id)
            if not row:
                raise HTTPException(404, "Case not found")
            if get_approval(db, case_id) is not None or get_version_approval(db, case_id) is not None:
                conflict(ReviewDecisionError("Cannot change review status after an ingestion approval"))
            if not change_status(db, case_id, data.status):
                raise HTTPException(404, "Case not found")
            if data.note.strip():
                with db:
                    db.execute("UPDATE review_cases SET reviewer_note=? WHERE case_id=?", (data.note.strip(), case_id))
            return {"case_id": case_id, "review_status": data.status}
    except ReviewDecisionError as exc:
        raise HTTPException(422, str(exc)) from exc


@router.post("/cases/{case_id}/approve-ingest")
def approve(case_id: str, payload: ImportApproval, admin: Admin):
    if not all((payload.confirmed_checked_original,
                payload.confirmed_no_personal_data, payload.confirmed_official_source)):
        raise HTTPException(422, "Confirm original content, privacy and official source before approving")
    try:
        with approval_db() as db:
            decision = approve_ingest(db, case_id, str(admin.id), payload.reviewer_note)
            return {"message": "Approved for INACTIVE ingestion, not for RAG publication", "approval": decision}
    except ReviewDecisionError as exc:
        conflict(exc)


@router.get("/approvals")
def approvals(_admin: Admin, state: Literal["approved", "processing", "queued", "linked_existing", "failed", "blocked", "all"] = "all",
              limit: int = Query(default=50, ge=1, le=200)):
    with approval_db() as db:
        return {"items": list_approvals(db, state, limit)}


@router.post("/approvals/{case_id}/retry-failed")
def retry(case_id: str, _admin: Admin):
    try:
        with approval_db() as db:
            return {"approval": retry_failed(db, case_id)}
    except ReviewDecisionError as exc:
        conflict(exc)


@router.post("/cases/{case_id}/approve-version")
def approve_changed_version(case_id: str, payload: VersionApproval, admin: Admin):
    """Explicit approval for a changed same-source URL and an exact previous version."""
    if not all((payload.confirmed_checked_original, payload.confirmed_no_personal_data,
                payload.confirmed_official_source, payload.confirmed_compared_previous_version,
                payload.confirmed_version_change_required)):
        raise HTTPException(422, "Verify both versions, source, privacy, and necessity of change")
    try:
        with approval_db() as db:
            decision = approve_version(db, case_id, str(admin.id), payload.reviewer_note)
            return {"message": "Changed version approved for INACTIVE processing only",
                    "version_approval": decision}
    except (ReviewDecisionError, ValueError) as exc:
        conflict(exc)


@router.get("/version-approvals")
def version_approvals(_admin: Admin, state: Literal["approved", "processing", "queued", "failed", "blocked", "all"] = "all",
                      limit: int = Query(50, ge=1, le=200)):
    with approval_db() as db:
        version_summary(db)
        if state == 'all':
            rows = db.execute("SELECT * FROM web_version_approvals ORDER BY approved_at_utc DESC LIMIT ?", (limit,))
        else:
            rows = db.execute("SELECT * FROM web_version_approvals WHERE state=? ORDER BY approved_at_utc DESC LIMIT ?", (state, limit))
        return {"items": [dict(r) for r in rows]}


@router.post('/approvals/{case_id}/retry-blocked-html')
def retry_blocked_html(case_id: str, _admin: Admin):
    """Administrator-initiated legacy recovery if and only if SHA still matches."""
    from services.tnut_web_html_recovery import recover_blocked_html
    try:
        return recover_blocked_html(case_id)
    except ValueError as exc:
        raise HTTPException(409, str(exc)[:180]) from exc


@router.post('/cases/{case_id}/refresh-html')
def refresh_html_evidence(case_id: str, _admin: Admin):
    """Verify current official HTML and open a NEW SHA-bound pending case.

    Never reuse an approval or silently ingest updated text.
    """
    from hashlib import sha256
    from services.tnut_web_ingest import inspect_article, extract_html_preview, Article, Attachment, check_article_url
    from services.tnut_web_html_ops import classify_html
    from services.tnut_web_review_queue import upsert_case
    from services.tnut_html_snapshot import store_snapshot
    with approval_db() as db:
        old = get_case(db, case_id)
        approval = get_approval(db, case_id)
        if old is None: raise HTTPException(404, 'Case not found')
        if old['file_kind'] != 'html' or not approval or approval['state'] != 'blocked':
            raise HTTPException(409, 'Refresh is only available for blocked approved HTML evidence')
        if 'HTML text changed after review' not in (approval.get('last_error') or ''):
            raise HTTPException(409, 'This block reason requires separate investigation')
    check_article_url(old['article_url'], old['source'])
    try:
        article, html = inspect_article(old['source'], old['article_url'])
        if article.url != old['article_url'] or article.source != old['source'] or article.attachments:
            raise ValueError('HTML source identity or attachment type changed')
        content = extract_html_preview(html)
        if not 120 <= len(content) <= 400_000:
            raise ValueError('HTML extracted text outside safe bounds')
        sha = sha256(content.encode('utf-8')).hexdigest()
        if sha == old['sha256']:
            raise HTTPException(409, 'HTML digest matches old approved case; investigate prior temporary mismatch')
        result = classify_html(article, content)
        if result['status'] not in ('new_unregistered','changed_requires_review'):
            raise HTTPException(409, 'HTML is not eligible for a new reviewed case')
        attachment = Attachment(1, 'HTML', article.url, 'HTML: ' + article.title[:110])
        with approval_db() as db:
            new_id, created = upsert_case(db, article=article, attachment=attachment, audit=result)
            store_snapshot(db, new_id, content.encode('utf-8'))
        if new_id == case_id:
            raise HTTPException(409, 'No new case was created')
        return {'previous_case_id': case_id, 'new_case_id': new_id,
                'new_case': created, 'sha256': sha, 'detection_kind': result['status'],
                'message': 'Review the NEW case and approve it separately; no ingestion happened'}
    except HTTPException:
        raise
    except (OSError, ValueError) as exc:
        raise HTTPException(409, 'Cannot refresh HTML evidence: ' + str(exc)[:160]) from exc
