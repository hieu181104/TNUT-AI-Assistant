from __future__ import annotations

import shutil
from pathlib import Path
from uuid import uuid4

import sqlalchemy as sa

from services.portal_collector import BASE_DIR, STORAGE
from services.portal_version_store import identity_from_url

METADATA = sa.MetaData()
EXTRA = sa.Table('portal_extra_versions', METADATA,
    sa.Column('id', sa.Uuid(as_uuid=True), primary_key=True),
    sa.Column('section', sa.String(2), nullable=False),
    sa.Column('article_id', sa.String(25), nullable=False),
    sa.Column('kind', sa.String(8), nullable=False),
    sa.Column('version_no', sa.Integer, nullable=False),
    sa.Column('document_id', sa.Uuid(as_uuid=True),
              sa.ForeignKey('documents.id', ondelete='RESTRICT'), nullable=False, unique=True),
    sa.Column('sha256', sa.String(64), nullable=False),
    sa.Column('file_bytes', sa.Integer, nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.func.now()),
    sa.UniqueConstraint('section','article_id','kind','version_no', name='uq_portal_extra_version'),
    sa.UniqueConstraint('section','article_id','kind','sha256', name='uq_portal_extra_digest'),
    sa.CheckConstraint("kind IN ('html','docx','pptx')", name='ck_portal_extra_kind'),
    sa.CheckConstraint('file_bytes > 0', name='ck_portal_extra_size'),
)


def save_extra(*, post_url: str, kind: str, stage: Path, title: str,
               category: str, allow_update: bool = False,
               audit_only: bool = False, session_factory=None) -> tuple[str | None, str]:
    from db_session import SessionLocal
    from models.entities import Document, DocumentProcessingJob
    from services.portal_version_store import sha256_file

    section, article_id = identity_from_url(post_url)
    if kind not in ('html','docx','pptx'):
        raise ValueError('Unsupported Portal extra format')
    if not title.strip() or len(title) > 255 or not category.strip():
        raise ValueError('Invalid public Portal metadata')
    if not stage.is_file() or stage.stat().st_size < (120 if kind == 'html' else 20):
        raise ValueError('Empty Portal snapshot')
    size, digest = stage.stat().st_size, sha256_file(stage)
    if size > (800_000 if kind == 'html' else 20*1024*1024):
        raise ValueError('Portal snapshot too large')
    factory = session_factory or SessionLocal
    dest = None
    try:
        with factory.begin() as db:
            if db.get_bind().dialect.name != 'postgresql':
                raise ValueError('Portal import requires PostgreSQL')
            db.execute(sa.text('SELECT pg_advisory_xact_lock(hashtext(:k))'),
                       {'k': f'portal-extra:{section}:{article_id}:{kind}'})
            records = db.execute(sa.select(EXTRA)
                .where(EXTRA.c.section==section, EXTRA.c.article_id==article_id,
                       EXTRA.c.kind==kind).order_by(EXTRA.c.version_no.desc())).mappings().all()
            if records:
                latest = records[0]
                if digest == latest['sha256']:
                    return str(latest['document_id']), 'unchanged'
                if any(r['sha256']==digest for r in records):
                    return None, 'historical_duplicate'
                if not allow_update:
                    return str(latest['document_id']), 'changed'
                old_id, version = latest['document_id'], int(latest['version_no'])+1
            else:
                # Never silently duplicate an old non-registry Portal document.
                old_record = db.scalar(sa.select(Document.id)
                    .where(Document.source_url==post_url,
                           Document.source_type==('text' if kind=='html' else kind))
                    .limit(1))
                if old_record:
                    return str(old_record), 'legacy_requires_review'
                old_id, version = None, 1
            if audit_only:
                return (str(old_id) if old_id else None), ('changed' if records else 'new_unregistered')
            STORAGE.mkdir(parents=True, exist_ok=True)
            extension = 'txt' if kind == 'html' else kind
            dest = STORAGE / f'portal_{kind}_{uuid4().hex}.{extension}'
            shutil.copyfile(stage, dest)
            if dest.stat().st_size != size or sha256_file(dest)!=digest:
                raise ValueError('Portal snapshot integrity mismatch')
            doc = Document(title=title.strip(),document_number=None,category=category,
                source_type='text' if kind=='html' else kind, source_url=post_url,
                storage_path=dest.relative_to(BASE_DIR).as_posix(),
                issued_at=None,effective_from=None,effective_to=None,
                scope_type='unknown', version_no=version,
                replaces_document_id=old_id, status='processing',is_active=False,
                created_by=None)
            db.add(doc);db.flush()
            db.add(DocumentProcessingJob(document_id=doc.id,job_type='ingest',status='queued',requested_by=None))
            db.execute(EXTRA.insert().values(id=uuid4(),section=section,article_id=article_id,
                kind=kind,version_no=version,document_id=doc.id,sha256=digest,file_bytes=size))
            doc_id = str(doc.id)
        return doc_id, ('version_queued' if old_id else 'queued')
    except Exception:
        if dest is not None:
            dest.unlink(missing_ok=True)
        raise
