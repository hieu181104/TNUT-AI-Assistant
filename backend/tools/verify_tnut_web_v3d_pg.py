"""PostgreSQL integration safety harness for TNUT Web Collector v3d.

Run from backend root:
    python -m tools.verify_tnut_web_v3d_pg --check
    python -m tools.verify_tnut_web_v3d_pg --run

This program NEVER connects to the configured production database. It derives
its URL, changes only the database name to tnut_ai_v3d_test, and verifies
current_database() on the server before any write. It runs using one outer
PostgreSQL transaction that is ALWAYS rolled back. All fixture files live in
an automatically removed subdirectory of backend/storage/documents.

This is a DB+transaction test only; it does NOT enqueue jobs for the real worker.
"""
from __future__ import annotations

import argparse
import hashlib
import tempfile
from pathlib import Path
from unittest.mock import patch
from uuid import UUID, uuid4

import sqlalchemy as sa
from sqlalchemy.orm import Session

TEST_DB = 'tnut_ai_v3d_test'
CHECK_TABLES = (
    'documents', 'document_chunks', 'document_processing_jobs',
    'web_article_sources', 'web_attachments', 'web_attachment_versions',
)
ARTICLE_URL = (
    'https://tnut.edu.vn/'
    'chuong-trinh-dao-tao-tu-xa-ky-thuat-xay-dung-dz15179.html'
)
FILE_URL = (
    'https://tnut.edu.vn/uploads/art/files/202406/15179/'
    'v3d-postgres-integration-fixture.pdf'
)


def check(condition: bool, message: str) -> None:
    if not condition:
        raise AssertionError(message)


def count(db: Session, table) -> int:
    return int(db.scalar(sa.select(sa.func.count()).select_from(table)))


def get_test_engine():
    """Inspect existing config URL, but never connect to it."""
    from db_session import SessionLocal

    configured = getattr(SessionLocal, 'kw', {}).get('bind')
    if configured is None or not isinstance(configured, sa.engine.Engine):
        raise RuntimeError('Cannot locate the existing SQLAlchemy Engine in db_session.SessionLocal')
    source_url = configured.url
    if source_url.get_backend_name() != 'postgresql':
        raise RuntimeError('Expected PostgreSQL as the Backend database')
    if source_url.database not in ('tnut_ai', TEST_DB):
        raise RuntimeError('Unexpected configured database name; refusing to derive test connection')

    # Never call configured.connect(): its configured database is production.
    test_url = source_url.set(database=TEST_DB)
    check(test_url.database == TEST_DB, 'Test DB URL assembly failed')
    return sa.create_engine(test_url, pool_pre_ping=True)


def verify_server_and_schema(conn) -> dict[str, int]:
    actual = conn.scalar(sa.text('SELECT current_database()'))
    check(actual == TEST_DB, f'Refusing to run: server connected to {actual!r}, not {TEST_DB!r}')
    result = {}
    for table in CHECK_TABLES:
        exists = conn.scalar(sa.text('SELECT to_regclass(:t)'), {'t': 'public.' + table})
        check(exists is not None, f'Missing table in test DB: {table}')
        # Table identifiers are fixed constants in this source, not user input.
        result[table] = int(conn.scalar(sa.text(f'SELECT count(*) FROM public.{table}')))
    return result


def make_test_pdf(label: str) -> bytes:
    # Deliberately a small synthetic PDF-header fixture: never run OCR/worker.
    return ('%PDF-1.4\n% TNUT-V3D-TEST-ONLY: ' + label + '\n%%EOF\n').encode('utf-8')


def run_test(conn) -> None:
    from models.entities import Document, DocumentProcessingJob
    from services import tnut_web_versioning as versioning
    from services.tnut_web_ingest import Article, Attachment, BASE_DIR, STORAGE_DIR
    from services.tnut_web_registry import (
        articles, attachments, versions, register_existing, load_history,
    )

    # One outer transaction, never committed. Session.commit() only releases a
    # savepoint and remains reversible by outer.rollback().
    outer = conn.begin()
    try:
        baseline_counts = verify_server_and_schema(conn)
        check(all(n == 0 for n in baseline_counts.values()),
              'Test DB already contains documents or registry rows; no writes made. '
              'Use a fresh, empty test DB.')
        STORAGE_DIR.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix='.v3d_pg_test_', dir=str(STORAGE_DIR)) as temp_name:
            test_storage = Path(temp_name)
            old_path = test_storage / 'v1.pdf'
            staged_v2 = test_storage / 'staged_v2.pdf'
            staged_v3 = test_storage / 'staged_v3.pdf'
            old_bytes = make_test_pdf('version-1')
            v2_bytes = make_test_pdf('version-2')
            v3_bytes = make_test_pdf('version-3')
            old_path.write_bytes(old_bytes)
            staged_v2.write_bytes(v2_bytes)
            staged_v3.write_bytes(v3_bytes)
            old_sha = hashlib.sha256(old_bytes).hexdigest()
            v2_sha = hashlib.sha256(v2_bytes).hexdigest()
            v3_sha = hashlib.sha256(v3_bytes).hexdigest()
            attachment = Attachment(1, 'PDF', FILE_URL, 'v3d-postgres-integration-fixture.pdf')
            article = Article('main', ARTICLE_URL, 'TNUT v3d PostgreSQL integration fixture', 0, (attachment,))
            with patch.object(versioning, 'STORAGE_DIR', test_storage):
                with Session(bind=conn, join_transaction_mode='create_savepoint') as db:
                    baseline = Document(
                        id=uuid4(), title='v3d TEST baseline', document_number=None,
                        category='web_tnut', source_type='pdf', source_url=ARTICLE_URL,
                        storage_path=old_path.relative_to(BASE_DIR).as_posix(),
                        issued_at=None, effective_from=None, effective_to=None,
                        scope_type='general', version_no=1,
                        replaces_document_id=None, status='ready',
                        is_active=True, created_by=None,
                    )
                    db.add(baseline)
                    db.flush()
                    registered = register_existing(
                        db, article, attachment, old_sha, len(old_bytes), baseline.id)
                    check(registered == 'registered', 'Could not create test registry baseline')
                    db.commit()  # Releases SAVEPOINT, not the outer transaction.
                    print('[OK] Version 1 seeded into test DB (transaction only)')

                    approved = versioning.ExpectedChange(baseline.id, old_sha, v2_sha)
                    outcome, detail = versioning.create_review_version(
                        db, article, attachment, staged_v2,
                        v2_sha, len(v2_bytes), approved)
                    check(outcome == 'version_queued' and detail and '|' in detail,
                          f'Expected version_queued, got {outcome!r}')
                    new_id_text, output_file = detail.split('|', 1)
                    new_id = UUID(new_id_text)
                    stored = Path(output_file).resolve()
                    check(stored.is_relative_to(test_storage.resolve()),
                          'Service created a file outside the isolated test directory')
                    db.commit()
                    v2 = db.get(Document, new_id)
                    check(v2 is not None and v2.version_no == 2, 'Version 2 document missing')
                    check(v2.replaces_document_id == baseline.id, 'Version 2 predecessor incorrect')
                    check(v2.status == 'processing' and not v2.is_active,
                          'New version must be inactive, status=processing')
                    check(v2.scope_type == 'unknown', 'New version should require scope review')
                    old_db = db.get(Document, baseline.id)
                    check(old_db.status == 'ready' and old_db.is_active,
                          'Version 1 publication unexpectedly changed')
                    check(old_path.read_bytes() == old_bytes, 'Version 1 file was modified')
                    check(count(db, DocumentProcessingJob) == 1, 'Expected one processing job')
                    histories = load_history(db, article.source, article.url, attachment.url)
                    check([h.version_no for h in histories] == [1, 2], 'Registry version sequence incorrect')
                    check([h.sha256 for h in histories] == [old_sha, v2_sha], 'Registry hashes incorrect')
                    print('[OK] Version 2 queued with one job, version 1 preserved')

                    # Replay identical data. No extra job or registry record.
                    replay, _ = versioning.create_review_version(
                        db, article, attachment, staged_v2,
                        v2_sha, len(v2_bytes), approved)
                    check(replay == 'unchanged', f'Replay should be unchanged, got {replay}')
                    db.commit()
                    check(count(db, DocumentProcessingJob) == 1, 'Replay added a duplicate job')
                    check(count(db, versions) == 2, 'Replay added an extra registry version')
                    print('[OK] Identical replay did not create duplicate document/job/version')

                    # Explicit baseline approval must match latest registered hash.
                    v2.status = 'ready'  # test data only; DO NOT run the worker.
                    db.commit()
                    rejected = False
                    try:
                        versioning.create_review_version(
                            db, article, attachment, staged_v3,
                            v3_sha, len(v3_bytes),
                            versioning.ExpectedChange(new_id, '0' * 64, v3_sha))
                    except ValueError as exc:
                        rejected = 'baseline changed' in str(exc)
                    check(rejected, 'Mismatched approved SHA did not fail closed')
                    db.rollback()  # rollback failed attempt's savepoint
                    check(count(db, versions) == 2 and count(db, DocumentProcessingJob) == 1,
                          'Rejected upgrade unexpectedly wrote records')
                    print('[OK] Invalid baseline approval rejected without side effects')

                    # Start another version but roll back before commit; verify all
                    # three DB inserts disappear together. Remove its sandbox file.
                    expected_v3 = versioning.ExpectedChange(new_id, v2_sha, v3_sha)
                    rolled, v3_detail = versioning.create_review_version(
                        db, article, attachment, staged_v3,
                        v3_sha, len(v3_bytes), expected_v3)
                    check(rolled == 'version_queued', 'Rollback fixture did not create version 3')
                    temp_v3_path = Path(v3_detail.split('|', 1)[1])
                    check(temp_v3_path.resolve().is_relative_to(test_storage.resolve()),
                          'Version 3 file escaped test directory')
                    db.flush()
                    check(count(db, versions) == 3 and count(db, DocumentProcessingJob) == 2,
                          'Failed to stage version 3 DB rows before rollback')
                    db.rollback()
                    temp_v3_path.unlink(missing_ok=True)
                    check(count(db, versions) == 2 and count(db, DocumentProcessingJob) == 1,
                          'PostgreSQL rollback did not remove version 3 rows')
                    print('[OK] Forced rollback removed version 3 DB rows')

                    # A version chain linked from another website must be reviewed.
                    v2 = db.get(Document, new_id)
                    v2.source_url = 'https://portal.tnut.edu.vn/#/home'
                    db.commit()
                    cross, _ = versioning.create_review_version(
                        db, article, attachment, staged_v3,
                        v3_sha, len(v3_bytes), expected_v3)
                    check(cross == 'cross_source_requires_review',
                          f'Cross-source upgrade not blocked: {cross}')
                    check(count(db, versions) == 2 and count(db, DocumentProcessingJob) == 1,
                          'Cross-source attempt made unexpected changes')
                    print('[OK] Cross-source change requires manual review')

                    # Extra evidence that the fixture is local only.
                    check(count(db, articles) == 1 and count(db, attachments) == 1,
                          'Unexpected extra article/attachment registry rows')
        print('[OK] All temporary fixture files have been removed')
    finally:
        if outer.is_active:
            outer.rollback()  # absolute guard: never preserve test records

    remaining = verify_server_and_schema(conn)
    check(all(n == 0 for n in remaining.values()),
          f'Outer rollback did not restore empty database: {remaining}')
    print('[OK] Outer transaction rolled back: test database has zero fixture rows')


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument('--check', action='store_true', help='Read-only DB name/schema/counts check')
    mode.add_argument('--run', action='store_true', help='Run transaction-only integration tests')
    args = parser.parse_args()

    engine = get_test_engine()
    try:
        with engine.connect() as conn:
            status = verify_server_and_schema(conn)
            print('[OK] Connected to database:', TEST_DB)
            print('Test DB row counts:', status)
            if args.check:
                print('CHECK_ONLY: no writes')
                return 0
            check(all(n == 0 for n in status.values()),
                  'Test DB must be empty before --run; refusing to proceed')
            # SQLAlchemy SELECT starts an implicit transaction. Close it before
            # run_test() explicitly opens the always-rolled-back outer transaction.
            conn.rollback()
            run_test(conn)
            print('PASS: v3d PostgreSQL integration tests completed; no test data retained')
            return 0
    finally:
        engine.dispose()


if __name__ == '__main__':
    raise SystemExit(main())
