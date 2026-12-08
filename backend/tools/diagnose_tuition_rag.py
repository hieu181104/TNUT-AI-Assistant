"""Read-only diagnostics for published academic-year documents.

CMD: python -m tools.diagnose_tuition_rag --year 2025-2026
"""
import argparse
from datetime import date

from sqlalchemy import func, select

from db_session import SessionLocal
from models.entities import Document, DocumentChunk
from services.semantic_search import _academic_year_interval


def main():
    parser = argparse.ArgumentParser(description='Read-only RAG eligibility inspection')
    parser.add_argument('--year', default='2025-2026', help='YYYY-YYYY')
    parser.add_argument('--title', default='học phí', help='Title fragment')
    args = parser.parse_args()
    period = _academic_year_interval(args.year)
    if period is None:
        parser.error('year must be a consecutive YYYY-YYYY academic year')
    start, end = period
    with SessionLocal() as db:
        documents = db.scalars(select(Document).where(
            Document.title.ilike(f'%{args.title}%')
        ).order_by(Document.created_at.desc()).limit(30)).all()
        print('ACADEMIC_YEAR:', args.year, 'PERIOD:', start, end)
        print('MATCHING_DOCUMENTS:', len(documents))
        for doc in documents:
            total = db.scalar(select(func.count()).select_from(DocumentChunk)
                .where(DocumentChunk.document_id == doc.id)) or 0
            active = db.scalar(select(func.count()).select_from(DocumentChunk)
                .where(DocumentChunk.document_id == doc.id, DocumentChunk.is_active.is_(True))) or 0
            overlaps = (doc.effective_from is None or doc.effective_from <= end) and (
                        doc.effective_to is None or doc.effective_to >= start)
            eligible = doc.status == 'ready' and doc.is_active and active > 0 and overlaps
            print('\nTITLE:', doc.title)
            print('DOC_ID:', doc.id, 'VERSION:', doc.version_no)
            print('STATUS:', doc.status, 'ACTIVE:', doc.is_active, 'SCOPE:', doc.scope_type)
            print('ISSUED_AT:', doc.issued_at, 'EFFECTIVE_FROM:', doc.effective_from,
                  'EFFECTIVE_TO:', doc.effective_to, 'CREATED_AT:', doc.created_at)
            print('CHUNKS:', total, 'ACTIVE_CHUNKS:', active,
                  'EFFECTIVE_OVERLAP:', overlaps, 'ELIGIBLE_CANDIDATE:', eligible)
            if doc.created_at and doc.created_at.date() > date(2025, 9, 1):
                print('AS_OF_NOTE: This document did not exist in the system on 2025-09-01;'
                      ' do not expect it in an actual 2025-09-01 publication snapshot.')
        if not documents:
            print('No title match. Check that document is in this database and spelling matches.')


if __name__ == '__main__':
    main()
