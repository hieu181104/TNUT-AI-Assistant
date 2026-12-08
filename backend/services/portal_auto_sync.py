from __future__ import annotations

import argparse
import hashlib
import re
import time
import unicodedata
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit
from uuid import uuid4

HOME_URL = "https://portal.tnut.edu.vn/#/home"
PORTAL_ORIGIN = "https://portal.tnut.edu.vn"
# Verified against the HTML supplied by the user on 08 Nov 2026. Portal may change.
TITLE_SELECTOR = ".tieude_cus .tieude"
DETAIL_URL_RE = re.compile(
    r"^https://portal\.tnut\.edu\.vn/#/home/listbaiviet/(?:tb|hd)/page/"
    r"\d+/baivietct/-?\d+/?$"
)
MAX_TITLES_PER_PAGE = 25
MAX_HASH_COMPARE_FILES = 1000
LIST_API_PATH = "/api/web/w-locdsbaidangbykyhieu"
MAX_API_ITEMS_PER_PAGE = 50


@dataclass(frozen=True)
class Candidate:
    title: str
    url: str
    section: str  # tb = thong bao, hd = huong dan


def normalize_title(value: str) -> str:
    return " ".join(value.split()).strip()


def is_sensitive_list_title(title: str) -> bool:
    """Conservative heuristic: do not automatically ingest student name lists."""
    no_accents = "".join(
        c for c in unicodedata.normalize("NFD", title.lower())
        if unicodedata.category(c) != "Mn"
    ).replace("đ", "d")
    return "danh sach" in no_accents and any(
        keyword in no_accents
        for keyword in ("sinh vien", "hoc vien", "thi sinh", "nguoi hoc")
    )


def section_of_detail_url(url: str) -> str | None:
    if not DETAIL_URL_RE.fullmatch(url):
        return None
    # Do not trust a vaguely matching URL; reuse the v1 URL policy at runtime.
    return urlsplit(url).fragment.split("/")[3]


def listing_urls(list_pages: int, sections: set[str]) -> list[str]:
    urls = [HOME_URL]
    for section in ("tb", "hd"):
        if section in sections:
            for page in range(1, list_pages + 1):
                urls.append(f"{PORTAL_ORIGIN}/#/home/listbaiviet/{section}/page/{page}")
    return urls


def candidate_identity(item: Candidate) -> tuple[str, str]:
    """A post keeps its ID even when it shifts from page 1 to page 2."""
    match = re.search(r"/baivietct/(-?\d+)/?$", item.url)
    if match and section_of_detail_url(item.url):
        return item.section, match.group(1)
    return item.section, item.url


def unique_candidates(items: list[Candidate]) -> list[Candidate]:
    seen: set[tuple[str, str]] = set()
    result: list[Candidate] = []
    for item in items:
        key = candidate_identity(item)
        if key not in seen:
            seen.add(key)
            result.append(item)
    return result


def detail_url_for_api_item(section: str, page_number: int, post_id: object) -> str | None:
    """Build the observed Angular detail route; reject malformed IDs."""
    if section not in {"tb", "hd"} or not 1 <= page_number <= 100:
        return None
    if isinstance(post_id, bool):
        return None
    if not isinstance(post_id, (str, int)):
        return None
    raw = str(post_id)
    if not re.fullmatch(r"-?[0-9]{1,20}", raw):
        return None
    url = (
        f"{PORTAL_ORIGIN}/#/home/listbaiviet/{section}/page/{page_number}"
        f"/baivietct/{raw}"
    )
    return url if section_of_detail_url(url) else None


def title_seen_in_public_page(title: str, public_page_text: str) -> bool:
    """Check the post title was visibly rendered to an anonymous Portal visitor.

    Browser's body.inner_text() excludes display:none content.  This is a
    conservative eligibility check: the listing API alone is not proof that
    the website intended to publish a record.
    """
    if not isinstance(title, str) or not isinstance(public_page_text, str):
        return False
    clean_title = normalize_title(title).casefold()
    clean_page = normalize_title(public_page_text).casefold()
    return len(clean_title) >= 8 and clean_title in clean_page


def parse_listing_json(payload: object, section: str, page_number: int,
                       max_items: int = MAX_API_ITEMS_PER_PAGE,
                       *, public_page_text: str | None = None
                       ) -> tuple[list[Candidate], int | None, int | None]:
    """Parse the *observed* w-locdsbaidangbykyhieu JSON shape.

    Does not log summaries, video data, personal records or API request bodies.

    If public_page_text is supplied by an anonymous Playwright listing page,
    only entries visibly rendered on that page can become candidates.
    A false is_hien_thi flag alone does NOT authorize ingest. The flag's
    semantics are unverified, so for false records public UI evidence is
    mandatory. Calls without evidence remain fail-closed for false records.
    """
    if not isinstance(payload, dict) or not isinstance(payload.get("data"), dict):
        raise ValueError("Unexpected Portal list response: missing data object")
    data = payload["data"]
    records = data.get("ds_bai_viet")
    if not isinstance(records, list) or len(records) > 100:
        raise ValueError("Unexpected Portal list response: ds_bai_viet array")
    total_items = data.get("total_items")
    if type(total_items) is not int or total_items < 0:
        total_items = None
    total_pages = data.get("total_pages")
    if type(total_pages) is not int or not 0 <= total_pages <= 10000:
        total_pages = None

    found: list[Candidate] = []
    for record in records[:max_items]:
        if not isinstance(record, dict):
            continue
        visible = record.get("is_hien_thi")
        marked_not_visible = visible is False or (type(visible) is int and visible == 0)
        # Never accept a record explicitly marked non-visible unless its title
        # is *also* present in the actual anonymously rendered public listing.
        # When live-page proof is provided, apply it to ALL API candidates.
        ky_hieu = record.get("ky_hieu")
        if isinstance(ky_hieu, str) and ky_hieu.lower() in {"tb", "hd"}:
            if ky_hieu.lower() != section:
                continue
        title = record.get("tieu_de")
        if not isinstance(title, str):
            continue
        title = normalize_title(title)
        if not 1 <= len(title) <= 255:
            continue
        if public_page_text is None:
            if marked_not_visible:
                continue
        elif not title_seen_in_public_page(title, public_page_text):
            continue
        url = detail_url_for_api_item(section, page_number, record.get("id"))
        if url:
            found.append(Candidate(title, url, section))
    return unique_candidates(found), total_items, total_pages


def is_public_listing_response(response) -> bool:
    parts = urlsplit(response.url)
    return (
        parts.scheme == "https" and parts.hostname == "portal.tnut.edu.vn"
        and parts.path == LIST_API_PATH and response.request.method == "POST"
        and response.status == 200
    )


def _read_public_listing_view(page, payload: object, section: str,
                              page_number: int) -> str:
    """Read ONLY the visibly rendered body, after Angular has painted the list.

    The API can contain items that are not displayed publicly. Requiring a
    matching public DOM title avoids treating an API response as publication.
    """
    from playwright.sync_api import TimeoutError as PWTimeout

    expected = f"/home/listbaiviet/{section}/page/{page_number}"
    if urlsplit(page.url).fragment != expected:
        page.wait_for_url(
            lambda url: urlsplit(str(url)).fragment == expected,
            timeout=12000,
        )

    if not isinstance(payload, dict) or not isinstance(payload.get("data"), dict):
        return ""
    records = payload["data"].get("ds_bai_viet")
    if not isinstance(records, list):
        return ""

    # No raw API values are logged. Only use titles to check whether the
    # anonymous page actually renders them in readable text.
    targets = [normalize_title(x.get("tieu_de", "")) for x in records[:50]
               if isinstance(x, dict) and isinstance(x.get("tieu_de"), str)
               and not is_sensitive_list_title(x["tieu_de"])]
    targets = [x for x in targets if 8 <= len(x) <= 255]
    if targets:
        try:
            page.wait_for_function(
                r"""titles => {
                    const body = document.body ? document.body.innerText : '';
                    const norm = s => s.replace(/\s+/g, ' ').trim().toLocaleLowerCase();
                    const text = norm(body);
                    return titles.some(title => text.includes(norm(title)));
                }""",
                arg=targets,
                timeout=7000,
            )
        except PWTimeout:
            # A failed render check must never be overridden by API data.
            pass
    return page.locator("body").inner_text(timeout=8000)


def fetch_listing_with_public_view(browser, section: str,
                                   page_number: int) -> tuple[object, str]:
    """Capture Portal's own list API and the anonymous UI for the same route.

    No handcrafted POST body, credentials, browser storage or private APIs.
    """
    from playwright.sync_api import TimeoutError as PWTimeout

    page = browser.new_page(accept_downloads=False)
    route = f"{PORTAL_ORIGIN}/#/home/listbaiviet/{section}/page/{page_number}"
    try:
        try:
            with page.expect_response(is_public_listing_response, timeout=18000) as info:
                response = page.goto(route, wait_until="domcontentloaded", timeout=35000)
                if response is not None and response.status != 200:
                    raise RuntimeError(f"Portal returned HTTP {response.status}")
            payload = info.value.json()
        except PWTimeout:
            if page_number != 1:
                raise RuntimeError("Portal list API did not respond for this page") from None
            print(f"INFO list API not seen via direct route [{section}]; "
                  "retrying Xem tiep", flush=True)
            page.goto(HOME_URL, wait_until="domcontentloaded", timeout=35000)
            more = page.get_by_text(re.compile(r"^\s*Xem\s+tiếp\s*$", re.I))
            more.first.wait_for(state="visible", timeout=15000)
            button_index = 0 if section == "tb" else 1
            if more.count() <= button_index:
                raise RuntimeError("Cannot find the public Xem tiep control")
            with page.expect_response(is_public_listing_response, timeout=18000) as info:
                more.nth(button_index).click(timeout=12000)
            payload = info.value.json()

        visible_page_text = _read_public_listing_view(
            page, payload, section, page_number)
        return payload, visible_page_text
    finally:
        page.close()


def fetch_listing_json(browser, section: str, page_number: int) -> object:
    """Compatibility wrapper for existing read-only diagnostics."""
    payload, _visible_page_text = fetch_listing_with_public_view(
        browser, section, page_number)
    return payload


def discover_api_lists(browser, *, sections: set[str], list_pages: int,
                       max_posts: int, delay_seconds: float) -> list[Candidate]:
    """Find list articles from public POST JSON; no HTML title selector needed."""
    results: list[Candidate] = []
    for section in ("tb", "hd"):
        if section not in sections:
            continue
        for page_num in range(1, list_pages + 1):
            if len(results) >= max_posts:
                return unique_candidates(results)
            try:
                payload, rendered_text = fetch_listing_with_public_view(
                    browser, section, page_num)
                candidates, total_items, total_pages = parse_listing_json(
                    payload, section, page_num, public_page_text=rendered_text)
            except Exception as exc:
                print(f"WARN list API [{section}] page={page_num}: "
                      f"{type(exc).__name__}: {str(exc)[:200]}", flush=True)
                break
            data = payload.get("data", {}) if isinstance(payload, dict) else {}
            records = data.get("ds_bai_viet", [])
            visible_in_ui = sum(
                title_seen_in_public_page(x.get("tieu_de", ""), rendered_text)
                for x in records if isinstance(x, dict)
            )
            print(f"LIST_API [{section}] page={page_num} | "
                  f"valid_items={len(candidates)} "
                  f"rendered_in_public_ui={visible_in_ui} "
                  f"total_items={total_items} total_pages={total_pages}",
                  flush=True)
            if records and not visible_in_ui:
                print(f"WARN [{section}] API returned records, but no titles "
                      "were confirmed in the public page; skipping API items", flush=True)
            for candidate in candidates:
                if len(results) >= max_posts:
                    break
                results.append(candidate)
                if is_sensitive_list_title(candidate.title):
                    print(f"FOUND_API [{section}] (potential personal-data list)", flush=True)
                else:
                    print(f"FOUND_API [{section}] {candidate.title[:95]}", flush=True)
            if total_pages is not None and page_num >= total_pages:
                break
            if not candidates:
                break
            if delay_seconds:
                time.sleep(delay_seconds)
    return unique_candidates(results)

def discover_home(browser, *, sections: set[str],
                  max_posts: int, delay_seconds: float) -> list[Candidate]:
    """Read the homepage titles by clicking, preserving the proven v2 behavior."""
    from playwright.sync_api import TimeoutError as PWTimeout
    from services.portal_collector import check_post_url

    results: list[Candidate] = []
    visited = set()
    page = browser.new_page()
    try:
        for listing_url in [HOME_URL]:
            if len(results) >= max_posts:
                break
            try:
                response = page.goto(listing_url, wait_until="domcontentloaded", timeout=35000)
                if response is not None and response.status != 200:
                    print(f"WARN listing not available: {listing_url}", flush=True)
                    continue
                titles_locator = page.locator(TITLE_SELECTOR)
                titles_locator.first.wait_for(state="visible", timeout=15000)
                titles = [normalize_title(t) for t in
                          titles_locator.all_inner_texts()[:MAX_TITLES_PER_PAGE]]
            except Exception as exc:
                print(f"WARN cannot read listing {listing_url}: {type(exc).__name__}: {exc}", flush=True)
                continue

            print(f"LIST {listing_url} | {len(titles)} potential titles", flush=True)
            for index, title in enumerate(titles):
                if len(results) >= max_posts:
                    break
                if not title or len(title) > 255:
                    continue
                try:
                    # Angular destroys/recreates elements after navigation. Return
                    # to the listing before clicking the next indexed title.
                    response = page.goto(listing_url, wait_until="domcontentloaded", timeout=35000)
                    if response is not None and response.status != 200:
                        raise RuntimeError("listing re-open failed")
                    title_loc = page.locator(TITLE_SELECTOR)
                    title_loc.nth(index).wait_for(state="visible", timeout=10000)
                    if normalize_title(title_loc.nth(index).inner_text()) != title:
                        # A live update reordered the list. Avoid clicking wrong post.
                        print(f"WARN title changed at index {index}; skipped", flush=True)
                        continue
                    title_loc.nth(index).click(timeout=10000)
                    page.wait_for_url(DETAIL_URL_RE, timeout=12000)
                    detail_url = page.url
                    check_post_url(detail_url)
                    section = section_of_detail_url(detail_url)
                    if section in sections and detail_url not in visited:
                        visited.add(detail_url)
                        results.append(Candidate(title, detail_url, section))
                        if is_sensitive_list_title(title):
                            print(f"FOUND [{section}] (potential personal-data list)", flush=True)
                        else:
                            print(f"FOUND [{section}] {title[:95]}", flush=True)
                    if delay_seconds:
                        page.wait_for_timeout(int(delay_seconds * 1000))
                except PWTimeout:
                    print(f"WARN title click/route timeout: {title[:95]}", flush=True)
                except Exception as exc:
                    print(f"WARN cannot inspect title {title[:75]}: {type(exc).__name__}: {exc}", flush=True)
    finally:
        page.close()
    return unique_candidates(results)


def portal_existing_document(post_url: str):
    """Return minimal existing DB record; no connection during dry-run."""
    from sqlalchemy import select
    from db_session import SessionLocal
    from models.entities import Document

    # Same article ID may appear at different page numbers as new posts arrive.
    route = re.fullmatch(
        r"https://portal\.tnut\.edu\.vn/#/home/listbaiviet/(tb|hd)/page/"
        r"[0-9]+/baivietct/(-?[0-9]+)", post_url)
    with SessionLocal() as db:
        query = select(Document).where(Document.source_url == post_url)
        if route:
            section, article_id = route.groups()
            query = select(Document).where(
                Document.source_url.like(
                    f"{PORTAL_ORIGIN}/#/home/listbaiviet/{section}/page/%"
                    f"/baivietct/{article_id}"
                )
            )
        row = db.scalar(query.order_by(Document.created_at.desc()).limit(1))
        if row is None:
            return None
        return (str(row.id), row.storage_path, row.title)


def file_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(65536), b""):
            h.update(block)
    return h.hexdigest()


def resolve_stored_pdf(storage_path: str | None) -> Path | None:
    """Only read paths within our private storage/documents directory."""
    if not storage_path:
        return None
    from services.portal_collector import BASE_DIR, STORAGE
    path = (BASE_DIR / storage_path).resolve()
    if not path.is_relative_to(STORAGE.resolve()) or path.suffix.lower() != ".pdf":
        return None
    return path if path.is_file() else None


def find_duplicate_content(digest: str, size: int) -> str | None:
    """Pilot SHA-256 dedupe across Portal PDF files already stored on this host.

    For a large production DB, replace this O(N) scan with indexed content_hash.
    """
    from sqlalchemy import select
    from db_session import SessionLocal
    from models.entities import Document

    with SessionLocal() as db:
        rows = db.scalars(
            select(Document)
            .where(Document.source_type == "pdf")
            .where(Document.source_url.like("https://portal.tnut.edu.vn/%"))
            .order_by(Document.created_at.desc())
            .limit(MAX_HASH_COMPARE_FILES + 1)
        ).all()
    if len(rows) > MAX_HASH_COMPARE_FILES:
        raise RuntimeError(
            "Too many existing Portal documents for safe SHA comparison; "
            "add an indexed content_hash field before continuing"
        )
    for doc in rows:
        path = resolve_stored_pdf(doc.storage_path)
        if path and path.stat().st_size == size and file_sha256(path) == digest:
            return str(doc.id)
    return None


def inspect_drive_id(browser, candidate: Candidate) -> str | None:
    """Return Drive ID if public article embeds an allowed preview URL."""
    from playwright.sync_api import TimeoutError as PWTimeout
    from services.portal_collector import check_post_url, drive_id_from_preview

    check_post_url(candidate.url)
    page = browser.new_page()
    try:
        response = page.goto(candidate.url, wait_until="domcontentloaded", timeout=35000)
        if not response or response.status != 200:
            raise RuntimeError(f"Portal detail returned {response.status if response else '?'}")
        iframe = page.locator("iframe[src*='drive.google.com/file/d/']").first
        try:
            iframe.wait_for(state="attached", timeout=12000)
        except PWTimeout:
            return None
        # Safety check: synthesized API article URL must actually display the
        # matching public title before any PDF is downloaded or queued.
        body_text = normalize_title(page.locator("body").inner_text(timeout=8000))
        if normalize_title(candidate.title) not in body_text:
            raise RuntimeError("Portal detail title does not match list API title")
        src = iframe.get_attribute("src")
        return drive_id_from_preview(src) if src else None
    finally:
        page.close()


def sync_candidate(browser, candidate: Candidate, *, check_updates: bool,
                   version_updates: bool = False,
                   audit_only: bool = False,
                   include_html: bool = False, include_office: bool = False,
                   use_skip_cache: bool = True) -> str:
    """Sync a public PDF by stable (section, article_id) + immutable SHA-256.

    - Without --check-updates: no download for existing articles.
    - With --check-updates: report changed attachments, no replacement.
    - With --version-updates: queue a new *inactive* Document version.
    - With --audit-updates: read-only audit, never write to PostgreSQL.
    """
    from services.portal_collector import STAGING, download_public_pdf
    from services.portal_version_store import (
        read_latest, mark_seen, save_pdf_version, version_decision,
    )

    if is_sensitive_list_title(candidate.title):
        print("SKIP possible personal-data list (title withheld)", flush=True)
        return "sensitive"

    existing = read_latest(candidate.url)
    if existing and resolve_stored_pdf(existing.storage_path) is None:
        print(f"MISSING_FILE document={existing.document_id}: "
              "repair original PDF before checking updates", flush=True)
        return "missing_file"
    if existing and not check_updates and not audit_only:
        mark_seen(candidate.url)
        print(f"SKIP stable article ID: {candidate.url} (document {existing.document_id})",
              flush=True)
        return "existing"
    if not existing and audit_only:
        print(f"AUDIT_NEW (not imported): {candidate.url}", flush=True)
        return "new_unregistered"
    if not existing and not check_updates:
        # HTML / DOCX / PPTX snapshots and legacy documents are not in the PDF
        # registry: one cheap DB lookup avoids re-opening them in the browser.
        known = portal_existing_document(candidate.url)
        if known:
            print(f"SKIP already imported (document {known[0]}): {candidate.url}", flush=True)
            return "existing"
    from services import portal_skip_cache
    caps = portal_skip_cache.capabilities(include_html, include_office)
    if use_skip_cache and not check_updates:
        cached = portal_skip_cache.known_unusable(candidate.url, caps)
        if cached:
            print(f"SKIP checked before ({cached}); --ignore-skip-cache to re-check: {candidate.url}",
                  flush=True)
            return "cached_skip"

    file_id = inspect_drive_id(browser, candidate)
    portal_file_url: str | None = None
    image_sources: list[str] = []
    origin = "drive"
    if not file_id:
        # No Drive iframe: the article may only LINK to a file (Portal fileManager or a
        # Drive /view link), or consist of a scanned document shown as an image.
        from services import portal_attachments
        media = portal_attachments.inspect_article_media(browser, candidate)
        choice = portal_attachments.choose_source(media)
        if choice is None:
            if media["images"]:
                print(f"NOTE article has large image(s) but {media['text_chars']} chars of text; "
                      f"treated as an HTML article: {candidate.url}", flush=True)
            if media["rejected_images"]:
                print(f"NOTE large image(s) not imported (host/path not allowed): "
                      f"{', '.join(media['rejected_images'])} | {candidate.url}", flush=True)
        else:
            origin, payload = choice
            if origin == "drive_link":
                file_id = payload
            elif origin == "portal_file":
                portal_file_url = payload
                if len(media["files"]) > 1:
                    print(f"NOTE {len(media['files'])} files linked; importing the first "
                          f"(PDF preferred): {candidate.url}", flush=True)
            else:
                image_sources = payload
    if not (file_id or portal_file_url or image_sources):
        if not include_html:
            print(f"SKIP no supported public Drive attachment: {candidate.url}", flush=True)
            portal_skip_cache.remember_unusable(candidate.url, "no_drive_attachment", caps)
            return "not_pdf"
        from services.portal_formats import inspect_public_html
        from services.portal_nonpdf import save_extra
        text = inspect_public_html(browser, candidate)
        is_video_reference = False
        if not text:
            from services.portal_formats import inspect_public_video_reference
            text = inspect_public_video_reference(browser, candidate)
            is_video_reference = bool(text)
        if not text:
            print(f"SKIP no safe Portal HTML/video reference element: {candidate.url}", flush=True)
            portal_skip_cache.remember_unusable(candidate.url, "no_html_or_video", caps)
            return "not_html"
        STAGING.mkdir(parents=True, exist_ok=True)
        stage = STAGING / f"portal_html_{uuid4().hex}.txt"
        try:
            stage.write_text(text, encoding='utf-8')
            doc_id, result = save_extra(post_url=candidate.url, kind='html', stage=stage,
                title=candidate.title,
                category='huong_dan_portal' if candidate.section=='hd' else 'thong_bao_portal',
                allow_update=version_updates, audit_only=audit_only)
            label = "VIDEO_REF" if is_video_reference else "HTML"
            print(f"{label} {result}: doc={doc_id} article={candidate.url}", flush=True)
            return result
        finally:
            stage.unlink(missing_ok=True)

    STAGING.mkdir(parents=True, exist_ok=True)
    staged_pdf = STAGING / f"portal_v23_{uuid4().hex}.bin"
    try:
        kind = 'pdf'
        if image_sources:
            from services import portal_attachments
            blobs = [portal_attachments.fetch_image(src) for src in image_sources]
            size, digest = portal_attachments.images_to_pdf(blobs, staged_pdf)
        elif portal_file_url:
            from services import portal_attachments
            kind, size, digest = portal_attachments.download_portal_file(portal_file_url, staged_pdf)
        elif include_office:
            from services.portal_formats import download_public_attachment
            kind, size, digest = download_public_attachment(file_id, staged_pdf)
        else:
            size, digest = download_public_pdf(file_id, staged_pdf)
        if kind != 'pdf':
            if not include_office:
                print(f"SKIP {kind.upper()} attachment (needs --include-office): {candidate.url}", flush=True)
                portal_skip_cache.remember_unusable(candidate.url, f"{kind}_needs_include_office", caps)
                return "not_pdf"
            from services.portal_nonpdf import save_extra
            doc_id, result = save_extra(post_url=candidate.url, kind=kind, stage=staged_pdf,
                title=f'{candidate.title} ({kind.upper()})'[:255],
                category='huong_dan_portal' if candidate.section=='hd' else 'thong_bao_portal',
                allow_update=version_updates,audit_only=audit_only)
            print(f"{kind.upper()} {result}: doc={doc_id} article={candidate.url}",flush=True)
            return result
        if existing:
            outcome = version_decision([existing.sha256], digest)
            if outcome == "unchanged":
                if not audit_only:
                    mark_seen(candidate.url)
                print(f"UNCHANGED doc={existing.document_id} SHA256={digest}", flush=True)
                return "unchanged"
            if audit_only or not version_updates:
                if not audit_only:
                    mark_seen(candidate.url)
                print(f"CHANGED article={candidate.url} SHA256={digest} "
                      "(previous document untouched; no new version queued)", flush=True)
                return "changed"
        else:
            duplicate_id = find_duplicate_content(digest, size)
            if duplicate_id:
                print(f"SKIP identical PDF SHA256={digest} in document {duplicate_id}",
                      flush=True)
                return "duplicate_sha"

        doc_id, result = save_pdf_version(
            post_url=candidate.url, staged_pdf=staged_pdf,
            title=candidate.title,
            category=("huong_dan_portal" if candidate.section == "hd"
                      else "thong_bao_portal"),
            digest=digest, size=size, allow_update=version_updates,
        )
        if result in {"queued", "version_queued"}:
            print(f"IMPORT {result} [{origin}]: doc={doc_id} SHA256={digest} bytes={size} "
                  f"| {candidate.title[:95]}", flush=True)
        else:
            print(f"SKIP {result}: document={doc_id} article={candidate.url}",
                  flush=True)
        return result
    finally:
        staged_pdf.unlink(missing_ok=True)


def run_cycle(args) -> dict[str, int]:
    from playwright.sync_api import sync_playwright

    sections = {"tb", "hd"} if args.sections == "both" else {args.sections}
    counts: dict[str, int] = {}
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(channel="msedge", headless=True)
        try:
            candidates = discover_home(
                browser, sections=sections,
                max_posts=args.max_posts, delay_seconds=args.delay_seconds,
            )
            if args.list_pages and len(candidates) < args.max_posts:
                api_candidates = discover_api_lists(
                    browser, sections=sections, list_pages=args.list_pages,
                    max_posts=args.max_posts, delay_seconds=args.delay_seconds,
                )
                candidates = unique_candidates(candidates + api_candidates)[:args.max_posts]
            print(f"DISCOVERED {len(candidates)} distinct public articles", flush=True)
            max_minutes = getattr(args, "max_minutes", 0) or 0
            deadline = time.monotonic() + max_minutes * 60 if max_minutes else None
            for cand in candidates:
                if deadline is not None and args.ingest and time.monotonic() > deadline:
                    print(f"Reached --max-minutes={max_minutes}; remaining articles wait for the next run",
                          flush=True)
                    break
                if not args.ingest and not args.audit_updates:
                    label = "SKIP_SENSITIVE" if is_sensitive_list_title(cand.title) else "PREVIEW"
                    if label == "SKIP_SENSITIVE":
                        print(f"{label} [{cand.section}] (title and URL withheld)", flush=True)
                    else:
                        print(f"{label} [{cand.section}] {cand.title}\n    {cand.url}", flush=True)
                    counts[label] = counts.get(label, 0) + 1
                    continue
                if args.ingest and (counts.get("queued", 0) +
                                    counts.get("version_queued", 0)) >= args.max_imports:
                    print("Reached --max-imports; remaining posts were not ingested", flush=True)
                    break
                try:
                    result = sync_candidate(
                        browser, cand,
                        check_updates=args.check_updates or args.audit_updates,
                        version_updates=args.version_updates,
                        audit_only=args.audit_updates,
                        include_html=getattr(args, 'include_html', False),
                        include_office=getattr(args, 'include_office', False),
                        use_skip_cache=not getattr(args, 'ignore_skip_cache', False),
                    )
                    counts[result] = counts.get(result, 0) + 1
                except Exception as exc:
                    counts["failed"] = counts.get("failed", 0) + 1
                    print(f"ERROR {cand.url}: {type(exc).__name__}: {exc}", flush=True)
            print(f"SUMMARY {counts}", flush=True)
            return counts
        finally:
            browser.close()


def parse_args(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ingest", action="store_true",
                        help="Download new public PDFs and create queued jobs; OFF by default")
    parser.add_argument("--backfill", action="store_true",
                        help="One-time registration of existing v1/v2.2 Portal PDFs; no reprocessing")
    parser.add_argument("--audit-updates", action="store_true",
                        help="Read-only: download/compare existing PDFs; NEVER queue jobs")
    parser.add_argument("--version-updates", action="store_true",
                        help="With --ingest --check-updates: queue changed PDF as inactive version")
    parser.add_argument("--sections", choices=("tb", "hd", "both"), default="both")
    parser.add_argument("--list-pages", type=int, default=0,
                        help="Additional public API list pages per section; 0=homepage only")
    parser.add_argument("--max-posts", type=int, default=12,
                        help="Maximum detail articles to discover per cycle (default 12)")
    parser.add_argument("--max-imports", type=int, default=2,
                        help="Maximum new PDF jobs per cycle (default 2)")
    parser.add_argument("--include-html", action="store_true",
                        help="Capture verified public HTML-only detail text as inactive snapshots")
    parser.add_argument("--include-office", action="store_true",
                        help="Accept public Drive DOCX/PPTX as well as PDF; inactive import")
    parser.add_argument("--ignore-skip-cache", action="store_true",
                        help="Re-inspect articles previously found to have nothing importable")
    parser.add_argument("--max-minutes", type=int, default=0,
                        help="Stop starting new articles after N minutes (0 = no limit)")
    parser.add_argument("--check-updates", action="store_true",
                        help="Compare existing post PDF SHA256 (report changes, never overwrite)")
    parser.add_argument("--delay-seconds", type=float, default=1.0,
                        help="Delay after each title click; default 1 second")
    parser.add_argument("--loop", action="store_true", help="Run repeatedly in THIS terminal")
    parser.add_argument("--every-minutes", type=int, default=360,
                        help="Polling period for --loop; minimum 30 minutes")
    args = parser.parse_args(argv)
    if args.backfill and (args.ingest or args.audit_updates or args.loop
                          or args.check_updates or args.version_updates):
        parser.error("--backfill cannot be combined with ingest, audit or loop")
    if args.audit_updates and (args.ingest or args.version_updates or args.loop):
        parser.error("--audit-updates is read-only; cannot combine with ingest or loop")
    if args.version_updates and not (args.ingest and args.check_updates):
        parser.error("--version-updates requires --ingest --check-updates")
    if not 0 <= args.list_pages <= 20:
        parser.error("--list-pages must be 0..20")
    if not 1 <= args.max_posts <= 250:
        parser.error("--max-posts must be 1..250")
    if not 0 <= args.max_minutes <= 600:
        parser.error("--max-minutes must be 0..600")
    if not 1 <= args.max_imports <= 10:
        parser.error("--max-imports must be 1..10")
    if not 0.5 <= args.delay_seconds <= 30:
        parser.error("--delay-seconds must be 0.5..30")
    if args.loop and args.every_minutes < 30:
        parser.error("--every-minutes must be >= 30")
    return args


def main(argv=None):
    args = parse_args(argv)
    if args.backfill:
        from services.portal_version_store import backfill_existing
        print(f"BACKFILL_SUMMARY {backfill_existing()}", flush=True)
        return
    if args.loop:
        print("Scheduled sync is running in this terminal; Ctrl+C to stop", flush=True)
    while True:
        try:
            run_cycle(args)
        except Exception as exc:
            print(f"CYCLE_FAILED: {type(exc).__name__}: {exc}", flush=True)
            if not args.loop:
                raise
        if not args.loop:
            break
        try:
            time.sleep(args.every_minutes * 60)
        except KeyboardInterrupt:
            print("Portal sync stopped", flush=True)
            break


if __name__ == "__main__":
    main()
