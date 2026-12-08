from __future__ import annotations

import argparse
import hashlib
import re
import shutil
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from urllib.parse import urljoin, urlsplit
from uuid import uuid4

import pymupdf
import requests
from playwright.sync_api import sync_playwright
from sqlalchemy import select

BASE_DIR = Path(__file__).resolve().parent.parent
STORAGE = BASE_DIR / "storage" / "documents"
STAGING = BASE_DIR / "storage" / "portal_staging"
MAX_DOWNLOAD = 20 * 1024 * 1024
MAX_PAGES = 200
PORTAL_HOST = "portal.tnut.edu.vn"
DRIVE_FILE_PATH = re.compile(r"/file/d/([A-Za-z0-9_-]+)/(?:preview|view)/?$")
POST_FRAGMENT = re.compile(
    r"^/home/listbaiviet/(?:tb|hd)/page/[0-9]+/baivietct/-?[0-9]+/?$"
)


@dataclass(frozen=True)
class PortalAttachment:
    post_url: str
    drive_preview_url: str
    drive_file_id: str


def check_post_url(url: str) -> str:
    parsed = urlsplit(url)
    if (parsed.scheme != "https" or parsed.hostname != PORTAL_HOST
            or parsed.username or parsed.password or parsed.port not in (None, 443)
            or parsed.path not in ("", "/")
            or not POST_FRAGMENT.fullmatch(parsed.fragment)):
        raise ValueError("Only public TNUT Portal article-detail HTTPS URLs are allowed")
    return url


def drive_id_from_preview(preview_url: str) -> str:
    parsed = urlsplit(preview_url)
    if (parsed.scheme != "https" or parsed.hostname != "drive.google.com"
            or parsed.username or parsed.password or parsed.port not in (None, 443)
            or parsed.query or parsed.fragment):
        raise ValueError("Untrusted Google Drive preview URL")
    match = DRIVE_FILE_PATH.fullmatch(parsed.path)
    if not match:
        raise ValueError("Unexpected Google Drive iframe path")
    return match.group(1)


def inspect_public_article(url: str) -> PortalAttachment:
    check_post_url(url)
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(channel="msedge", headless=True)
        try:
            page = browser.new_page()
            response = page.goto(url, wait_until="domcontentloaded", timeout=45000)
            if not response or response.status != 200:
                raise RuntimeError(f"Portal page unavailable: HTTP {response.status if response else '?'}")
            iframe = page.locator("iframe[src*='drive.google.com/file/d/']").first
            iframe.wait_for(state="attached", timeout=30000)
            preview_url = iframe.get_attribute("src")
            if not preview_url:
                raise RuntimeError("No public Google Drive preview src found")
            return PortalAttachment(url, preview_url, drive_id_from_preview(preview_url))
        finally:
            browser.close()


def check_download_url(url: str) -> None:
    parsed = urlsplit(url)
    host = (parsed.hostname or "").lower()
    if (parsed.scheme != "https" or parsed.username or parsed.password
            or parsed.port not in (None, 443)
            or not (host in {"drive.google.com", "drive.usercontent.google.com"}
                    or host.endswith(".googleusercontent.com"))):
        raise ValueError(f"Blocked download host: {host}")


def download_public_pdf(drive_file_id: str, target: Path) -> tuple[int, str]:
    if not re.fullmatch(r"[A-Za-z0-9_-]+", drive_file_id):
        raise ValueError("Invalid Drive file ID")
    target.parent.mkdir(parents=True, exist_ok=True)
    url = f"https://drive.google.com/uc?export=download&id={drive_file_id}"
    session = requests.Session()
    session.headers["User-Agent"] = "TNUT-AI-Assistant-Portal-Collector-Dev/1.0"
    digest = hashlib.sha256()
    try:
        for _ in range(6):
            check_download_url(url)
            with session.get(url, stream=True, timeout=(10, 45), allow_redirects=False) as resp:
                if resp.status_code in (301, 302, 303, 307, 308):
                    next_url = resp.headers.get("Location")
                    if not next_url:
                        raise RuntimeError("Redirect without Location")
                    url = urljoin(url, next_url)
                    continue
                if resp.status_code != 200:
                    raise RuntimeError(f"Public PDF download returned HTTP {resp.status_code}")
                if resp.headers.get("Content-Length") and int(resp.headers["Content-Length"]) > MAX_DOWNLOAD:
                    raise RuntimeError("PDF too large")
                total = 0
                try:
                    with target.open("xb") as output:
                        for block in resp.iter_content(chunk_size=64 * 1024):
                            if not block:
                                continue
                            if not total and not block.startswith(b"%PDF-"):
                                raise RuntimeError("Download did not return a PDF (maybe HTML or permission page)")
                            total += len(block)
                            if total > MAX_DOWNLOAD:
                                raise RuntimeError("PDF exceeds 20 MiB")
                            digest.update(block)
                            output.write(block)
                    if total == 0:
                        raise RuntimeError("Empty PDF")
                    with pymupdf.open(target) as pdf:
                        if pdf.needs_pass or not (1 <= len(pdf) <= MAX_PAGES):
                            raise RuntimeError("Encrypted or unsupported PDF page count")
                    return total, digest.hexdigest()
                except Exception:
                    target.unlink(missing_ok=True)
                    raise
        raise RuntimeError("Too many redirects")
    finally:
        session.close()


def ingest_to_rag_queue(
    *, post_url: str, staged_pdf: Path, title: str,
    category: str, document_number: str | None, issued_at: date | None,
) -> tuple[str, str]:
    """Queue one source PDF. Scope unknown => worker cannot auto-publish it."""
    from db_session import SessionLocal
    from models.entities import Document, DocumentProcessingJob

    if not title.strip() or len(title) > 255:
        raise ValueError("Title must contain 1..255 characters")
    if not category.strip() or len(category) > 100:
        raise ValueError("Category must contain 1..100 characters")
    if document_number and len(document_number) > 100:
        raise ValueError("Document number too long")
    STORAGE.mkdir(parents=True, exist_ok=True)
    destination = STORAGE / f"portal_{uuid4().hex}.pdf"
    with SessionLocal() as db:
        existing = db.scalar(select(Document).where(Document.source_url == post_url).limit(1))
        if existing:
            return str(existing.id), "already_exists"
        shutil.copy2(staged_pdf, destination)
        try:
            doc = Document(
                title=title.strip(), document_number=document_number,
                category=category.strip(), source_type="pdf",
                source_url=post_url,
                storage_path=destination.relative_to(BASE_DIR).as_posix(),
                issued_at=issued_at, scope_type="unknown", version_no=1,
                status="processing", is_active=False, created_by=None,
            )
            db.add(doc)
            db.flush()
            db.add(DocumentProcessingJob(
                document_id=doc.id, requested_by=None,
                job_type="ingest", status="queued",
            ))
            db.commit()
            return str(doc.id), "queued"
        except Exception:
            db.rollback()
            destination.unlink(missing_ok=True)
            raise


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", required=True, help="Public Portal article-detail URL")
    parser.add_argument("--title", required=True, help="Admin-reviewed announcement title")
    parser.add_argument("--category", default="thong_bao_portal")
    parser.add_argument("--document-number", default=None)
    parser.add_argument("--issued-at", type=date.fromisoformat, default=None,
                        help="Issue date YYYY-MM-DD, only after checking original PDF")
    parser.add_argument("--ingest", action="store_true",
                        help="Queue the PDF into PostgreSQL (default: download and inspect only)")
    args = parser.parse_args()
    check_post_url(args.url)
    attachment = inspect_public_article(args.url)
    STAGING.mkdir(parents=True, exist_ok=True)
    staged_pdf = STAGING / f"portal_check_{uuid4().hex}.pdf"
    try:
        size, digest = download_public_pdf(attachment.drive_file_id, staged_pdf)
        print("Portal source:", args.url)
        print("Google Drive preview:", attachment.drive_preview_url)
        print("Downloaded PDF:", staged_pdf)
        print("Size:", size, "bytes")
        print("SHA256:", digest)
        if not args.ingest:
            print("DRY-RUN: no database changes. Re-run with --ingest to queue it.")
            return
        document_id, state = ingest_to_rag_queue(
            post_url=args.url, staged_pdf=staged_pdf,
            title=args.title, category=args.category,
            document_number=args.document_number, issued_at=args.issued_at,
        )
        print("Document ID:", document_id)
        print("Import result:", state)
        print("Publication: INACTIVE until OCR/metadata are reviewed by an admin")
    finally:
        if args.ingest:
            staged_pdf.unlink(missing_ok=True)


if __name__ == "__main__":
    main()
