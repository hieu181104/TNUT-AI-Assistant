import unittest
import contextlib
import io
from uuid import uuid4

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from services.portal_auto_sync import parse_args, Candidate, unique_candidates
from services.portal_version_store import (
    PORTAL_ORIGIN, article_url_pattern, identity_from_url,
    sources, versions, version_decision, metadata,
)


def digest(char: str) -> str:
    return char * 64


class TestPortalV23Identity(unittest.TestCase):
    def test_article_id_stable_across_page_moves(self):
        a = f"{PORTAL_ORIGIN}/#/home/listbaiviet/tb/page/1/baivietct/-5487297464792340022"
        b = a.replace("/page/1/", "/page/24/")
        self.assertEqual(identity_from_url(a), identity_from_url(b))
        self.assertEqual(identity_from_url(a), ("tb", "-5487297464792340022"))

    def test_section_is_part_of_identity(self):
        url = f"{PORTAL_ORIGIN}/#/home/listbaiviet/hd/page/2/baivietct/-123"
        self.assertEqual(identity_from_url(url), ("hd", "-123"))

    def test_invalid_or_nonpublic_routes_rejected(self):
        for value in (
            "https://evil.example/#/home/listbaiviet/tb/page/1/baivietct/123",
            "http://portal.tnut.edu.vn/#/home/listbaiviet/tb/page/1/baivietct/123",
            f"{PORTAL_ORIGIN}/#/home/listbaiviet/tb/page/0/baivietct/1",
            f"{PORTAL_ORIGIN}/#/home/listbaiviet/xx/page/1/baivietct/1",
            f"{PORTAL_ORIGIN}/#/home/listbaiviet/tb/page/1/baivietct/abc",
            f"{PORTAL_ORIGIN}/#/home/listbaiviet/tb/page/1/baivietct/1%",
        ):
            with self.subTest(url=value):
                with self.assertRaises(ValueError):
                    identity_from_url(value)

    def test_like_pattern_exact_article_suffix(self):
        expected = ("https://portal.tnut.edu.vn/#/home/listbaiviet/tb/page/%"
                    "/baivietct/-123")
        self.assertEqual(article_url_pattern("tb", "-123"), expected)
        with self.assertRaises(ValueError):
            article_url_pattern("tb", "2%")

    def test_existing_discovery_dedup_preserved(self):
        base = f"{PORTAL_ORIGIN}/#/home/listbaiviet/tb/page/1/baivietct/-5"
        one = Candidate("First", base, "tb")
        two = Candidate("After page move", base.replace("page/1", "page/2"), "tb")
        self.assertEqual(unique_candidates([one, two]), [one])


class TestPortalV23Versions(unittest.TestCase):
    def test_new_article(self):
        self.assertEqual(version_decision([], digest("a")), "new")

    def test_same_as_current(self):
        self.assertEqual(version_decision([digest("a")], digest("a")), "unchanged")

    def test_updated_pdf(self):
        self.assertEqual(version_decision([digest("a")], digest("b")), "updated")

    def test_existing_historical_pdf_reappears(self):
        self.assertEqual(version_decision([digest("a"), digest("b")], digest("a")),
                         "historical_duplicate")

    def test_current_pdf_unchanged_after_two_versions(self):
        self.assertEqual(version_decision([digest("a"), digest("b")], digest("b")),
                         "unchanged")

    def test_reject_bad_hash(self):
        for value in ("", "0" * 63, "a" * 63 + "g", "A" * 64):
            with self.subTest(value=value[:10]):
                with self.assertRaises(ValueError):
                    version_decision([], value)


class TestPortalV23CLI(unittest.TestCase):
    def test_default_is_read_only(self):
        args = parse_args([])
        self.assertFalse(args.ingest)
        self.assertFalse(args.version_updates)
        self.assertFalse(args.audit_updates)
        self.assertFalse(args.backfill)

    def test_explicit_version_update(self):
        args = parse_args(["--ingest", "--check-updates", "--version-updates"])
        self.assertTrue(args.version_updates)

    def test_audit_updates_is_read_only(self):
        args = parse_args(["--audit-updates"])
        self.assertTrue(args.audit_updates)
        self.assertFalse(args.ingest)

    def test_version_update_requires_explicit_both_flags(self):
        for args in (["--version-updates"], ["--ingest", "--version-updates"],
                     ["--check-updates", "--version-updates"]):
            with self.subTest(args=args), self.assertRaises(SystemExit), \
                    contextlib.redirect_stderr(io.StringIO()):
                parse_args(args)

    def test_no_backfill_combined_with_ingest(self):
        with self.assertRaises(SystemExit), contextlib.redirect_stderr(io.StringIO()):
            parse_args(["--backfill", "--ingest"])

    def test_no_audit_combined_with_ingest(self):
        with self.assertRaises(SystemExit), contextlib.redirect_stderr(io.StringIO()):
            parse_args(["--audit-updates", "--ingest"])


class TestPortalV23Schema(unittest.TestCase):
    def test_postgres_conflict_insert_compiles(self):
        query = postgresql.insert(sources).values(
            section="tb", article_id="-123", latest_source_url="https://example.com"
        ).on_conflict_do_nothing(index_elements=["section", "article_id"])
        compiled = str(query.compile(dialect=postgresql.dialect()))
        self.assertIn("ON CONFLICT (section, article_id) DO NOTHING", compiled)

    def test_unique_identity_and_digest_constraints_on_sqlite(self):
        # SQLite offline check of generic schema constraints, not a substitute
        # for an Alembic migration + PostgreSQL integration test.
        with sqlite_schema() as engine:
            with engine.begin() as connection:
                connection.execute(sources.insert().values(
                    section="tb", article_id="-1", latest_source_url="url"))
                self._doc(connection, uuid4())
                # Use a named document to make uniqueness tests deterministic.
                doc_one = uuid4()
                doc_two = uuid4()
                doc_three = uuid4()
                for doc_id in [doc_one, doc_two, doc_three]:
                    self._doc(connection, doc_id)
                connection.execute(versions.insert().values(
                    id=uuid4(), section="tb", article_id="-1",
                    document_id=doc_one, version_no=1,
                    sha256=digest("a"), file_bytes=100))
                with self.assertRaises(sa.exc.IntegrityError):
                    connection.execute(versions.insert().values(
                        id=uuid4(), section="tb", article_id="-1",
                        document_id=doc_two, version_no=1,
                        sha256=digest("b"), file_bytes=100))
                # A fresh transaction is not required in SQLite for testing
                # uniqueness; constraint failure aborts just the statement.
                with self.assertRaises(sa.exc.IntegrityError):
                    connection.execute(versions.insert().values(
                        id=uuid4(), section="tb", article_id="-1",
                        document_id=doc_three, version_no=2,
                        sha256=digest("a"), file_bytes=100))

    @staticmethod
    def _doc(connection, value):
        connection.execute(metadata.tables["documents"].insert().values(id=value))


class sqlite_schema:
    def __enter__(self):
        # Provide the referenced documents table for SQLite schema tests.
        if "documents" not in metadata.tables:
            sa.Table("documents", metadata, sa.Column("id", sa.Uuid(as_uuid=True),
                                                      primary_key=True))
        self.engine = sa.create_engine("sqlite+pysqlite:///:memory:")
        metadata.create_all(self.engine)
        return self.engine

    def __exit__(self, _type, _value, _tb):
        self.engine.dispose()


if __name__ == "__main__":
    unittest.main()
