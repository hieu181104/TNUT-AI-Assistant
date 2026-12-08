from __future__ import annotations

import argparse
import hashlib
import re
import shutil
import sys
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import quote, unquote, urlsplit, urlunsplit
from uuid import uuid4
from zipfile import BadZipFile, ZipFile

from services.tnut_web_discovery import (
    HOSTS, PageParser, SafeClient, admission_article, file_kind,
    normalized, potentially_sensitive, relevant_main_link, safe_url,
)

BASE_DIR = Path(__file__).resolve().parent.parent
STORAGE_DIR = BASE_DIR / "storage" / "documents"
MAX_DOWNLOAD_BYTES = 20 * 1024 * 1024
MAX_ZIP_UNPACKED = 100 * 1024 * 1024
MAX_ZIP_ENTRIES = 2000
MAX_EXISTING_FILES = 5000
SUPPORTED = {"PDF": "pdf", "DOCX": "docx", "PPTX": "pptx"}
MIN_HTML_CHARS = 120
# Pages curated for the quick collector (tnut_web_quick): admission home / majors and the main
# site's CMS pages (-lz<id>.html programs, -dz<id>.html documents, -lp<id>.html static pages).
ADMISSION_PAGE = re.compile(r"/|/nganh/?|/nganh/[A-Za-z0-9_.%\-]{1,120}/?")
MAIN_CMS_PAGE = re.compile(r"/[a-z0-9][a-z0-9\-]{0,200}-(?:lz|dz|lp)\d{1,8}\.html", re.I)


@dataclass(frozen=True)
class Attachment:
    index: int
    kind: str
    url: str
    name: str


@dataclass(frozen=True)
class Article:
    source: str
    url: str
    title: str
    main_text_chars: int
    attachments: tuple[Attachment, ...]


def check_article_url(url: str, source: str) -> str:
    """Only an article page belonging to exactly one configured TNUT source."""
    normalized_url = safe_url(url, source)
    if normalized_url is None or normalized_url != url:
        raise ValueError("Use a canonical HTTPS article URL without queries/fragments")
    if file_kind(url):
        raise ValueError("Use the article page, not the direct attachment URL")
    path = urlsplit(url).path
    if source == "admission" and not (admission_article(url) or ADMISSION_PAGE.fullmatch(path)):
        raise ValueError("The admission URL must be the home page, /nganh[/<slug>] or /thong-bao/<slug>")
    if source == "main" and not (relevant_main_link(path, url) or MAIN_CMS_PAGE.fullmatch(path)):
        raise ValueError("The main TNUT URL must be a relevant public article")
    return url


def sensitive_candidate(title: str) -> bool:
    """Conservative screening only; it cannot prove a file is free of PII."""
    t = normalized(title).replace("đ", "d")
    return potentially_sensitive(title) or any(x in t for x in (
        "danh sach", "bang diem", "diem trung tuyen", "ket qua trung tuyen",
        "ket qua danh gia", "thong tin ca nhan", "ma sinh vien", "can cuoc cong dan",
        "danh-sach", "diem-trung-tuyen", "ket-qua-danh-gia",
    ))


def attachment_name(url: str) -> str:
    raw = unquote(urlsplit(url).path.rsplit("/", 1)[-1])
    return re.sub(r"[\x00-\x1f\x7f]+", " ", raw).strip()[:120]


def parse_article(source: str, article_url: str, html: str) -> Article:
    check_article_url(article_url, source)
    parser = PageParser()
    parser.feed(html)
    parser.close()
    title = parser.title.strip()
    if not title or len(title) > 255:
        raise ValueError("Article has no usable H1 title")
    if sensitive_candidate(title) or sensitive_candidate(article_url):
        raise ValueError("Potential personal-data listing: article excluded")
    attachments = []
    seen = set()
    for href, text in parser.links:
        candidate = safe_url(href, source, article_url)
        if not candidate or candidate in seen:
            continue
        kind = file_kind(candidate)
        if kind not in SUPPORTED:
            continue  # XLSX, DOC and PPT are not processed by this worker.
        if sensitive_candidate(text) or sensitive_candidate(candidate):
            continue
        seen.add(candidate)
        attachments.append(Attachment(len(attachments) + 1, kind, candidate, attachment_name(candidate)))
    return Article(source, article_url, title, parser.approximate_content_chars, tuple(attachments))


def inspect_article(source: str, url: str, client=None) -> tuple[Article, str]:
    check_article_url(url, source)
    client = client or SafeClient()
    html = client.get_html(url, source)  # honors robots.txt, no redirects, limited bytes
    return parse_article(source, url, html), html


def file_transport_url(url: str, source: str) -> str:
    """Percent-encode spaces/non-ASCII in an already allowlisted attachment path."""
    if safe_url(url, source) != url or file_kind(url) not in SUPPORTED:
        raise ValueError("Attachment URL is not an allowed direct TNUT document")
    parsed = urlsplit(url)
    return urlunsplit((parsed.scheme, parsed.netloc,
                       quote(parsed.path, safe="/%:@-._~!$&'()*+,;="), "", ""))


def verify_office_archive(path: Path, kind: str) -> None:
    required = "word/document.xml" if kind == "docx" else "ppt/presentation.xml"
    try:
        with ZipFile(path) as archive:
            entries = archive.infolist()
            if (len(entries) > MAX_ZIP_ENTRIES or
                sum(entry.file_size for entry in entries) > MAX_ZIP_UNPACKED):
                raise ValueError("Office document exceeds expanded-size limits")
            if any(entry.flag_bits & 1 for entry in entries):
                raise ValueError("Encrypted Office archive not supported")
            if required not in archive.namelist():
                raise ValueError("Invalid Office document structure")
            # Check the required XML entry can actually be decompressed.
            with archive.open(required) as stream:
                if not stream.read(100).strip():
                    raise ValueError("Empty Office document XML")
    except BadZipFile as exc:
        raise ValueError("Invalid Office ZIP archive") from exc


def validate_downloaded_file(path: Path, kind: str) -> None:
    if not path.is_file() or not 0 < path.stat().st_size <= MAX_DOWNLOAD_BYTES:
        raise ValueError("Downloaded file missing, empty or too large")
    with path.open("rb") as stream:
        signature = stream.read(8)
    if kind == "pdf":
        if not signature.startswith(b"%PDF-"):
            raise ValueError("Downloaded content is not a PDF")
    elif kind in {"docx", "pptx"}:
        if not signature.startswith(b"PK"):
            raise ValueError("Downloaded content is not an Office ZIP")
        verify_office_archive(path, kind)
    else:
        raise ValueError("File type not supported")


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(128 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def download_file(attachment: Attachment, source: str, output_path: Path, client=None) -> tuple[int, str]:
    """No redirects, credentials or proxies; bounded streaming to temp file."""
    import requests
    from services.trusted_web import validate_trusted_https_url

    url = file_transport_url(attachment.url, source)
    validate_trusted_https_url(url)  # public DNS check (not a firewall substitute)
    robot_client = client or SafeClient()
    if not robot_client.can_fetch(url):
        raise ValueError("Attachment disallowed by robots.txt")
    own_client = client is None
    session = requests.Session() if own_client else client
    if own_client:
        session.trust_env = False
    digest = hashlib.sha256()
    count = 0
    try:
        with session.get(url, stream=True, timeout=(10, 40), allow_redirects=False,
                         headers={"User-Agent": "TNUT-AI-Assistant-ResearchBot/0.1"}) as response:
            if response.status_code != 200:
                raise ValueError(f"HTTP {response.status_code}: redirects and errors are not followed")
            mime = response.headers.get("Content-Type", "").lower()
            if "text/html" in mime or "text/plain" in mime:
                raise ValueError("Server returned HTML/text rather than a document")
            length = response.headers.get("Content-Length")
            if length and int(length) > MAX_DOWNLOAD_BYTES:
                raise ValueError("Content-Length exceeds 20 MiB")
            output_path.parent.mkdir(parents=True, exist_ok=True)
            with output_path.open("xb") as output:
                for block in response.iter_content(chunk_size=64 * 1024):
                    if not block:
                        continue
                    count += len(block)
                    if count > MAX_DOWNLOAD_BYTES:
                        raise ValueError("Download exceeds 20 MiB")
                    digest.update(block)
                    output.write(block)
        validate_downloaded_file(output_path, SUPPORTED[attachment.kind])
        return count, digest.hexdigest()
    except Exception:
        output_path.unlink(missing_ok=True)
        raise
    finally:
        if own_client:
            session.close()


def extract_html_preview(html: str) -> str:
    try:
        import trafilatura
    except ImportError as exc:
        raise RuntimeError("trafilatura is required (already used by the RAG worker)") from exc
    content = trafilatura.extract(html, include_tables=True, output_format="txt") or ""
    if len(content.strip()) < MIN_HTML_CHARS:
        raise ValueError("HTML has insufficient extractable text; use an attachment instead")
    return content.strip()


def _existing_file_path(value: str | None) -> Path | None:
    if not value:
        return None
    allowed = STORAGE_DIR.resolve()
    candidate = (BASE_DIR / value).resolve()
    if not candidate.is_relative_to(allowed) or not candidate.is_file():
        return None
    return candidate


def _matching_binary_document(db, kind: str, digest: str):
    """Best-effort exact-byte duplicate detection across Portal and Web docs.

    No schema changes; this scans existing local stored files. No semantic
    comparison or alternative-source record is created in this version.
    """
    from sqlalchemy import select
    from models.entities import Document
    documents = db.scalars(
        select(Document).where(Document.source_type == kind,
                               Document.storage_path.is_not(None))
        .order_by(Document.created_at.desc()).limit(MAX_EXISTING_FILES + 1)
    ).all()
    if len(documents) > MAX_EXISTING_FILES:
        raise RuntimeError("Too many stored files for exhaustive hash check; aborting to avoid duplicates")
    for doc in documents:
        path = _existing_file_path(doc.storage_path)
        if path and sha256_file(path) == digest:
            return doc
    return None


def ingest_attachment(article: Article, attachment: Attachment,
                      staged: Path, digest: str, size: int) -> tuple[str, str]:
    """Queue exactly ONE file; always inactive, unknown scope.

    PostgreSQL advisory lock serializes this collector's imports for the same
    bytes. Other importers do not necessarily use the same lock.
    """
    from sqlalchemy import select, text
    from db_session import SessionLocal
    from models.entities import Document, DocumentProcessingJob

    kind = SUPPORTED[attachment.kind]
    if size != staged.stat().st_size or sha256_file(staged) != digest:
        raise ValueError("Staged file changed")
    destination = None
    try:
        with SessionLocal.begin() as db:
            # Lock article first (stable ordering), then bytes. This prevents
            # two concurrent Web Collector runs from creating conflicting
            # versions of one attachment.
            db.execute(text("SELECT pg_advisory_xact_lock(hashtext(:key))"),
                       {"key": "tnut-web-article:" + article.url})
            db.execute(text("SELECT pg_advisory_xact_lock(hashtext(:key))"),
                       {"key": "tnut-web:" + digest})
            duplicate = _matching_binary_document(db, kind, digest)
            if duplicate:
                return str(duplicate.id), "duplicate_bytes"
            suffix = attachment.name[:70] or f"file-{attachment.index}.{kind}"
            title = f"{article.title[:160]} - {suffix}"[:255]
            previously_imported = db.scalar(
                select(Document).where(Document.source_url == article.url,
                                       Document.source_type == kind,
                                       Document.title == title)
                .order_by(Document.created_at.desc()).limit(1)
            )
            if previously_imported is not None:
                # V2 has no cross-site version registry. Do not silently create
                # another version=1 when the published file is changed.
                return str(previously_imported.id), "changed_requires_review"
            STORAGE_DIR.mkdir(parents=True, exist_ok=True)
            destination = STORAGE_DIR / f"web_{uuid4().hex}.{kind}"
            shutil.copyfile(staged, destination)
            if destination.stat().st_size != size or sha256_file(destination) != digest:
                raise RuntimeError("Stored file integrity mismatch")
            doc = Document(
                title=title, document_number=None,
                category="web_tuyen_sinh" if article.source == "admission" else "web_tnut",
                source_type=kind, source_url=article.url,
                storage_path=destination.relative_to(BASE_DIR).as_posix(),
                issued_at=None, effective_from=None, effective_to=None,
                scope_type="unknown", version_no=1,
                status="processing", is_active=False, created_by=None,
            )
            db.add(doc)
            db.flush()
            db.add(DocumentProcessingJob(document_id=doc.id,
                                         requested_by=None, job_type="ingest", status="queued"))
            doc_id = str(doc.id)
        return doc_id, "queued"
    except Exception:
        if destination is not None:
            destination.unlink(missing_ok=True)
        raise


def ingest_html(article: Article) -> tuple[str, str]:
    """Queue existing worker's trusted URL parser, not a new HTML parser."""
    from sqlalchemy import select, text
    from db_session import SessionLocal
    from models.entities import Document, DocumentProcessingJob
    with SessionLocal.begin() as db:
        db.execute(text("SELECT pg_advisory_xact_lock(hashtext(:key))"),
                   {"key": "tnut-web-url:" + article.url})
        duplicate = db.scalar(select(Document).where(Document.source_url == article.url,
                                                      Document.source_type == "url")
                              .order_by(Document.created_at.desc()).limit(1))
        if duplicate:
            return str(duplicate.id), "existing_url"
        doc = Document(
            title=article.title, document_number=None,
            category="web_tuyen_sinh" if article.source == "admission" else "web_tnut",
            source_type="url", source_url=article.url,
            storage_path=None, issued_at=None, effective_from=None,
            effective_to=None, scope_type="unknown", version_no=1,
            status="processing", is_active=False, created_by=None,
        )
        db.add(doc)
        db.flush()
        db.add(DocumentProcessingJob(document_id=doc.id,
                                     requested_by=None, job_type="ingest", status="queued"))
        return str(doc.id), "queued"


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--source", choices=sorted(HOSTS), required=True)
    p.add_argument("--article-url", required=True, help="Public article URL from Web Discovery v1")
    p.add_argument("--mode", choices=("attachment", "html"), default="attachment")
    p.add_argument("--attachment-index", type=int, default=1, help="1-based supported file index, default 1")
    group = p.add_mutually_exclusive_group()
    group.add_argument("--probe-file", action="store_true", help="Download and validate file only; NO DB writes")
    group.add_argument("--ingest", action="store_true", help="Explicitly create document and job")
    return p


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)
    try:
        article, html = inspect_article(args.source, args.article_url)
        print(f"ARTICLE [{article.source}] {article.title}")
        print(f"SOURCE_URL {article.url}")
        print(f"MAIN_CONTENT_APPROX_CHARS {article.main_text_chars}")
        print(f"SUPPORTED_ATTACHMENTS {len(article.attachments)}")
        for item in article.attachments:
            print(f"  [{item.index}] {item.kind} {item.name} | {item.url}")

        if args.mode == "html":
            if args.probe_file:
                raise ValueError("--probe-file requires --mode attachment")
            content = extract_html_preview(html)
            print(f"HTML_EXTRACTED_CHARS {len(content)}")
            if not args.ingest:
                print("DRY_RUN: HTML validated; no DB changes")
                return 0
            doc_id, outcome = ingest_html(article)
            print(f"IMPORT {outcome} document={doc_id}; publication=INACTIVE")
            return 0

        if args.attachment_index < 1 or args.attachment_index > len(article.attachments):
            raise ValueError("Invalid attachment index or no supported attachment")
        attachment = article.attachments[args.attachment_index - 1]
        print(f"SELECTED [{attachment.index}] {attachment.kind} {attachment.name}")
        if not (args.probe_file or args.ingest):
            print("DRY_RUN: metadata only; no download or DB changes")
            return 0
        with tempfile.TemporaryDirectory(prefix="tnut_web_ingest_") as directory:
            staged = Path(directory) / f"staged.{SUPPORTED[attachment.kind]}"
            size, digest = download_file(attachment, article.source, staged)
            print(f"VERIFIED type={attachment.kind} bytes={size} SHA256={digest}")
            if not args.ingest:
                print("PROBE_OK: temporary file deleted; no DB changes")
                return 0
            doc_id, outcome = ingest_attachment(article, attachment, staged, digest, size)
            print(f"IMPORT {outcome} document={doc_id}; publication=INACTIVE")
            if outcome == "duplicate_bytes":
                print("NOTE: identical file bytes already stored; alternative source URL is not registered in v2")
            if outcome == "changed_requires_review":
                print("NOTE: same article/file name but different bytes; V2 refuses to overwrite or create a false version")
        return 0
    except (ValueError, RuntimeError, OSError) as exc:
        print(f"ERROR: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
