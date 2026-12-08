from __future__ import annotations

import base64
import hashlib
import io
import re
import time
from pathlib import Path
from urllib.parse import urljoin, urlsplit

PORTAL_HOST = "portal.tnut.edu.vn"
FILE_PATH = re.compile(r"^/api/fileManager/file/[A-Za-z0-9_%\-./]+$")
IMAGE_PATH = re.compile(r"^/api/fileManager/[A-Za-z0-9_%\-./]+$")
FILE_EXTENSIONS = ("pdf", "docx", "pptx")
IMAGE_EXTENSIONS = ("jpg", "jpeg", "png", "webp")
DRIVE_LINK = re.compile(r"^https://drive\.google\.com/file/d/([A-Za-z0-9_-]+)/(?:view|preview)/?$")
DATA_IMAGE = re.compile(r"^data:image/(?:png|jpeg|jpg|webp);base64,([A-Za-z0-9+/=\s]+)$")

MAX_FILE_BYTES = 20 * 1024 * 1024
MAX_IMAGE_BYTES = 8 * 1024 * 1024
MAX_IMAGES = 6
MIN_IMAGE_W, MIN_IMAGE_H = 500, 300      # skip icons, logos, thumbnails
MAX_IMAGE_PIXELS = 40_000_000
MAX_TEXT_FOR_IMAGE_ARTICLE = 300         # more prose than this => treat as an HTML article
PDF_PAGE_WIDTH_PX = 1654                 # A4 at 200 dpi


# --------------------------------------------------------------------------- URL policy
def _checked(url: str, path_re: re.Pattern, extensions: tuple[str, ...]) -> str:
    try:
        parsed = urlsplit(url)
        port = parsed.port
    except ValueError as exc:
        raise ValueError("Malformed Portal file URL") from exc
    if (parsed.scheme != "https" or parsed.hostname != PORTAL_HOST or parsed.username
            or parsed.password or port not in (None, 443) or parsed.query or parsed.fragment):
        raise ValueError("Only plain HTTPS Portal file URLs are allowed")
    path = parsed.path
    if (not path_re.fullmatch(path) or ".." in path or "//" in path
            or path.rsplit(".", 1)[-1].lower() not in extensions):
        raise ValueError("Portal file path is not an allowed fileManager path")
    return url


def check_portal_file_url(url: str) -> str:
    return _checked(url, FILE_PATH, FILE_EXTENSIONS)


def check_portal_image_url(url: str) -> str:
    return _checked(url, IMAGE_PATH, IMAGE_EXTENSIONS)


def drive_id_from_link(url: str) -> str | None:
    """Google Drive *link* (not iframe). A ?usp=sharing query is harmless and dropped."""
    parsed = urlsplit(url or "")
    bare = f"{parsed.scheme}://{parsed.netloc}{parsed.path}"
    match = DRIVE_LINK.fullmatch(bare)
    return match.group(1) if match and not parsed.username else None


def _shape(url: str) -> str:
    """host + path with long IDs masked; never the query string (safe to print)."""
    if url.startswith("data:"):
        return "data:image/…"
    parts = urlsplit(url)
    return f"{parts.hostname}{re.sub(r'[A-Za-z0-9_-]{20,}', '<id>', parts.path)}"


# --------------------------------------------------------------------------- page extraction
# Runs in the page and returns raw data only; every decision is made in Python below.
# Two strategies, because the Portal's Angular layout is not under our control:
#   "title": find the element showing exactly the article title, then climb to the smallest
#            ancestor that holds a file link or a large image (ignores nav / sidebars).
#   "image": if that finds nothing (title element shaped differently or truncated), start from each large image / file link instead and
#            climb to the smallest ancestor whose text contains the title.
MEDIA_JS = r"""
(title) => {
  const clean = v => String(v || '').replace(/\s+/g, ' ').trim();
  const lower = v => clean(v).toLocaleLowerCase();
  const wanted = lower(title);
  const empty = {links: [], images: [], text_chars: 0, found: false, strategy: ''};
  if (wanted.length < 8 || !document.body) return empty;
  // NB: no [class*="sidebar"]: the real Portal marks its whole <main> as "sidebar-open".
  const BAD = 'nav,header,footer,aside,[role="navigation"],[class*="lienquan"],[class*="lien-quan"],' +
              '[class*="related"]';
  const BAD_STRICT = BAD;
  const RELEVANT_LINK = /\/api\/fileManager\/|drive\.google\.com\/file\/d\//i;
  const media = (node, bad) => ({
    links: [...node.querySelectorAll('a[href]')]
      .filter(a => !a.closest(bad) && RELEVANT_LINK.test(a.href))
      .map(a => ({href: a.href, text: clean(a.innerText).slice(0, 80)})),
    images: [...node.querySelectorAll('img')]
      .filter(i => !i.closest(bad) && i.getClientRects().length &&
                   i.naturalWidth >= 300 && i.naturalHeight >= 200)
      .map(i => ({src: i.currentSrc || i.src, w: i.naturalWidth, h: i.naturalHeight})),
  });

  // ---- strategy 1: from the title element upwards
  let best = null;
  const anchors = [...document.body.querySelectorAll('*')].filter(el =>
    el.getClientRects().length && !el.closest(BAD) && el.children.length < 10 &&
    lower(el.innerText) === wanted);
  for (const anchor of anchors.slice(0, 25)) {
    let node = anchor;
    for (let depth = 0; node && depth <= 12; depth++, node = node.parentElement) {
      if (node === document.body || node === document.documentElement) break;
      if (node.matches(BAD)) break;
      if (node.querySelector('input[type="password"]')) break;
      const text = clean(node.innerText);
      if (text.length > 8000) break;
      // Only RELEVANT media decides where to stop climbing, so a "back" link next to the
      // title cannot hide a file/image that sits in a sibling block.
      const found = media(node, BAD);
      if (!found.links.length && !found.images.length) continue;
      const value = {...found, text_chars: lower(text).replace(wanted, '').trim().length,
                     found: true, strategy: 'title'};
      if (!best || text.length < best.len) best = {len: text.length, value};
      break;
    }
  }
  if (best) return best.value;

  // ---- strategy 2: from the large images / file links upwards, until the title is inside the region
  const prefix = wanted.replace(/[.…\s]+$/, '').slice(0, 40);
  if (prefix.length < 8) return empty;
  const starts = [
    ...[...document.body.querySelectorAll('img')].filter(i => i.naturalWidth >= 300 && i.naturalHeight >= 200),
    ...[...document.body.querySelectorAll('a[href]')].filter(a => RELEVANT_LINK.test(a.href)),
  ].filter(el => !el.closest(BAD_STRICT) && el.getClientRects().length);
  for (const start of starts.slice(0, 10)) {
    let node = start.parentElement;
    for (let depth = 0; node && depth <= 14; depth++, node = node.parentElement) {
      if (node === document.body || node === document.documentElement) break;
      if (node.matches(BAD_STRICT)) break;
      if (node.querySelector('input[type="password"]')) break;
      const text = clean(node.innerText);
      if (text.length > 8000) break;
      if (!lower(text).includes(prefix)) continue;
      const found = media(node, BAD_STRICT);
      const low = lower(text);
      const rest = low.includes(wanted) ? low.replace(wanted, '').trim().length
                                        : Math.max(0, low.length - wanted.length);
      return {...found, text_chars: rest, found: true, strategy: 'image'};
    }
  }
  return empty;
}
"""


def select_media(raw: dict) -> dict:
    """Pure filter: raw page data -> what the collector may download."""
    files: list[str] = []
    drive_ids: list[str] = []
    for link in (raw or {}).get("links", []):
        href = str(link.get("href", ""))
        try:
            files.append(check_portal_file_url(href))
            continue
        except ValueError:
            pass
        drive_id = drive_id_from_link(href)
        if drive_id:
            drive_ids.append(drive_id)
    files = sorted(dict.fromkeys(files), key=lambda u: not u.lower().endswith(".pdf"))[:5]

    images: list[str] = []
    rejected: list[str] = []
    for image in (raw or {}).get("images", []):
        src = str(image.get("src", ""))
        w, h = int(image.get("w") or 0), int(image.get("h") or 0)
        if w < MIN_IMAGE_W or h < MIN_IMAGE_H:
            continue                                    # icon / logo / not loaded yet
        if DATA_IMAGE.fullmatch(src):
            images.append(src)
            continue
        try:
            images.append(check_portal_image_url(src))
        except ValueError:
            rejected.append(f"{_shape(src)} ({w}x{h})")
    return {
        "files": files,
        "drive_ids": list(dict.fromkeys(drive_ids))[:3],
        "images": list(dict.fromkeys(images))[:MAX_IMAGES],
        "rejected_images": rejected[:5],
        "text_chars": int((raw or {}).get("text_chars", 0)),
        "strategy": str((raw or {}).get("strategy", "")),
    }


def choose_source(media: dict) -> tuple[str, object] | None:
    """Single decision point shared by the collector and the diagnose tool."""
    if media["drive_ids"]:
        return "drive_link", media["drive_ids"][0]
    if media["files"]:
        return "portal_file", media["files"][0]
    if media["images"] and media["text_chars"] < MAX_TEXT_FOR_IMAGE_ARTICLE:
        return "image", media["images"]
    return None


def inspect_article_media(browser, candidate) -> dict:
    """Open the public article and list downloadable files / document images (read-only)."""
    from playwright.sync_api import TimeoutError as PWTimeout
    from services.portal_collector import check_post_url

    check_post_url(candidate.url)
    empty = select_media({})
    page = browser.new_page()
    try:
        response = page.goto(candidate.url, wait_until="domcontentloaded", timeout=35000)
        if response is None or response.status != 200:
            raise RuntimeError("Portal article unavailable")
        try:
            page.wait_for_function(
                "(t) => document.body && document.body.innerText.replace(/\\s+/g,' ')"
                ".toLocaleLowerCase().includes(t.toLocaleLowerCase())",
                arg=candidate.title, timeout=10000)
        except PWTimeout:
            return empty
        media = empty
        for _ in range(5):                      # images/links render a moment after the text
            media = select_media(page.evaluate(MEDIA_JS, candidate.title))
            if media["files"] or media["drive_ids"] or media["images"]:
                break
            page.wait_for_timeout(1000)
        return media
    finally:
        page.close()


# --------------------------------------------------------------------------- downloads
def _fetch(url: str, check, max_bytes: int, session=None) -> bytes:
    """GET with manual redirects; every hop must pass the same allow-list."""
    import requests

    own = session is None
    session = session or requests.Session()
    session.headers["User-Agent"] = "TNUT-AI-Assistant-Portal-Collector/2.1"
    try:
        for _ in range(4):
            check(url)
            with session.get(url, stream=True, timeout=(10, 45), allow_redirects=False) as resp:
                if resp.status_code in (301, 302, 303, 307, 308):
                    location = resp.headers.get("Location")
                    if not location:
                        raise ValueError("Redirect without Location")
                    url = urljoin(url, location)
                    continue
                if resp.status_code != 200:
                    raise ValueError(f"Portal file download returned HTTP {resp.status_code}")
                if int(resp.headers.get("Content-Length") or 0) > max_bytes:
                    raise ValueError("Portal file exceeds the size limit")
                data = bytearray()
                for block in resp.iter_content(chunk_size=64 * 1024):
                    data.extend(block)
                    if len(data) > max_bytes:
                        raise ValueError("Portal file exceeds the size limit")
                if not data:
                    raise ValueError("Empty Portal file")
                return bytes(data)
        raise ValueError("Too many redirects")
    finally:
        if own:
            session.close()


def download_portal_file(url: str, target: Path, session=None) -> tuple[str, int, str]:
    """Download an allow-listed Portal file; return (kind, size, sha256) for pdf/docx/pptx."""
    from services.portal_formats import classify_attachment

    data = _fetch(url, check_portal_file_url, MAX_FILE_BYTES, session)
    target.parent.mkdir(parents=True, exist_ok=True)
    try:
        with target.open("xb") as handle:
            handle.write(data)
        kind = classify_attachment(target)      # magic bytes + safety limits
    except Exception:
        target.unlink(missing_ok=True)
        raise
    return kind, len(data), hashlib.sha256(data).hexdigest()


def fetch_image(src: str, session=None) -> bytes:
    match = DATA_IMAGE.fullmatch(src)
    if match:
        data = base64.b64decode(re.sub(r"\s+", "", match.group(1)), validate=True)
        if not data or len(data) > MAX_IMAGE_BYTES:
            raise ValueError("Embedded image outside size limits")
        return data
    return _fetch(src, check_portal_image_url, MAX_IMAGE_BYTES, session)


def images_to_pdf(blobs: list[bytes], target: Path) -> tuple[int, str]:
    """Pack document images into one deterministic A4-width PDF for the OCR pipeline.

    Same input bytes -> same PDF bytes (no dates, no random /ID), so version checks stay stable.
    """
    from PIL import Image, ImageOps

    if not 1 <= len(blobs) <= MAX_IMAGES:
        raise ValueError("Unsupported number of images")
    pages = []
    for blob in blobs:
        if len(blob) > MAX_IMAGE_BYTES:
            raise ValueError("Image too large")
        with Image.open(io.BytesIO(blob)) as probe:
            if probe.format not in ("JPEG", "PNG", "WEBP"):
                raise ValueError("Unsupported image format")
            if probe.width * probe.height > MAX_IMAGE_PIXELS:
                raise ValueError("Image has too many pixels")
            image = ImageOps.exif_transpose(probe)
            image.load()
        if image.mode in ("RGBA", "LA", "P"):
            image = image.convert("RGBA")
            flat = Image.new("RGB", image.size, "white")     # transparent -> white, not black
            flat.paste(image, mask=image.getchannel("A"))
            image = flat
        else:
            image = image.convert("RGB")
        height = round(image.height * PDF_PAGE_WIDTH_PX / image.width)
        if not 100 <= height <= 9000:
            raise ValueError("Image proportions are not a document page")
        pages.append(image.resize((PDF_PAGE_WIDTH_PX, height), Image.LANCZOS))
    target.parent.mkdir(parents=True, exist_ok=True)
    # Pillow stamps the file name and the current time into the PDF; pin both.
    fixed = time.gmtime(946684800)                     # 2000-01-01 00:00:00 UTC
    pages[0].save(target, "PDF", save_all=True, append_images=pages[1:], resolution=200.0,
                  quality=92, title="portal", creationDate=fixed, modDate=fixed)
    data = target.read_bytes()
    # Belt and braces across Pillow versions: same-length replacement keeps xref offsets valid.
    pinned = re.sub(rb"\(D:\d{14}Z\)", b"(D:20000101000000Z)", data)
    if pinned != data:
        target.write_bytes(pinned)
        data = pinned
    if not data.startswith(b"%PDF-") or len(data) > MAX_FILE_BYTES:
        target.unlink(missing_ok=True)
        raise ValueError("Generated PDF outside safe bounds")
    return len(data), hashlib.sha256(data).hexdigest()
