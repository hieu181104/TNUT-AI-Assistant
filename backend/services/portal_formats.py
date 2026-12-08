from __future__ import annotations

import hashlib
import re
from pathlib import Path
from urllib.parse import urljoin, urlsplit
from zipfile import BadZipFile, ZipFile

import requests
import pymupdf
from services.portal_collector import (check_post_url, check_download_url,
                                       MAX_DOWNLOAD, MAX_PAGES)
from services.portal_auto_sync import Candidate, normalize_title

# Intended to target visible Angular article content, not the portal navigation.
ARTICLE_SELECTORS = (
    '.baivietct .noidung', '.baivietct .noi_dung', '.chi-tiet-bai-viet .noi-dung',
    '.noidung_baiviet', '.noi_dung_bai_viet', '.article-content',
    '.ql-editor', '.post-detail__content', '.bai-viet-chi-tiet',
)


# Sidebar headings observed in the public TNUT Portal UI. HTML fallback must
# never turn related-post titles into the body of an actual article.
_RELATED_POSTS_HEADING = re.compile(
    r"(?<!\w)(?:CÁC\s+)?BÀI\s+VIẾT\s+LIÊN\s+QUAN(?!\w)", re.I
)


def clean_article_text(title: str, article_text: str) -> str:
    """Return actual article prose, excluding Portal's related-post sidebar.

    Fail closed when the article contains only its heading and related-post
    links (including video-only posts). Never substitute the full <body>.
    """
    heading = normalize_title(title)
    clean = normalize_title(article_text)
    marker = _RELATED_POSTS_HEADING.search(clean)
    if marker:
        clean = clean[:marker.start()].rstrip()
    if clean.casefold().startswith(heading.casefold()):
        rest = clean[len(heading):].strip()
        # Portal can render the same heading twice: outer post title + inner
        # article title. Keep one canonical title in the saved snapshot.
        while rest.casefold().startswith(heading.casefold()):
            rest = rest[len(heading):].strip()
        clean = f'{heading} {rest}'.strip()
        substantive_text = rest
    else:
        substantive_text = clean
    # At least 120 characters and 20 words of actual article text, not
    # merely the heading or a menu containing many unrelated post links.
    if len(substantive_text) < 120 or len(substantive_text.split()) < 20:
        raise ValueError('Portal HTML has no substantial article body')
    return clean


def check_visible_content(title: str, body_text: str, article_text: str) -> str:
    body = normalize_title(body_text)
    if normalize_title(title).casefold() not in body.casefold():
        raise ValueError('Portal public article title differs from listing')
    clean = clean_article_text(title, article_text)
    if not 120 <= len(clean) <= 400_000:
        raise ValueError('Portal HTML article has insufficient/excessive content')
    if len(clean.encode('utf-8')) > 800_000:
        raise ValueError('Portal HTML article exceeds safe snapshot size')
    return clean


# Title-anchored fallback for Angular Portal layouts where the article body is
# not labelled with one of ARTICLE_SELECTORS. It never snapshots the full body.
_TITLE_ANCHORED_EXTRACTOR = r"""
(title) => {
  const clean = (value) => String(value || '').replace(/\s+/g, ' ').trim();
  const wanted = clean(title).toLocaleLowerCase();
  if (!wanted || wanted.length < 12 || !document.body) return null;
  const anchors = [...document.body.querySelectorAll('*')].filter(el => {
    if (!el.getClientRects().length) return false;
    if (el.closest('nav, header, footer, [role="navigation"]')) return false;
    const t = clean(el.innerText).toLocaleLowerCase();
    // Require a title-only element, not a broad container containing the title.
    return t === wanted && el.children.length < 10;
  });
  let best = null;
  for (const anchor of anchors.slice(0, 25)) {
    let node = anchor;
    for (let depth = 0; node && depth <= 9; depth++, node = node.parentElement) {
      if (node === document.body || node === document.documentElement) break;
      if (node.matches('nav, header, footer, [role="navigation"]')) break;
      if (node.querySelector('input[type="password"], nav, [role="navigation"]')) continue;
      const text = clean(node.innerText);
      const from = text.toLocaleLowerCase().indexOf(wanted);
      if (from < 0) continue;
      const article = text.slice(from);
      const remainder = article.slice(clean(title).length).trim();
      if (remainder.length < 120 || article.length > 400000) continue;
      if (remainder.split(/\s+/).length < 25) continue;
      // The shortest bounded article container is least likely to contain
      // unrelated sidebars, header links, login fields, or footer navigation.
      if (!best || article.length < best.length) {
        best = { text: article, length: article.length };
      }
    }
  }
  return best ? best.text : null;
}
"""


def _inspect_title_anchored_html(page, title: str) -> str | None:
    """Read only a title-bounded, visible DOM subtree (never body.inner_text)."""
    return page.evaluate(_TITLE_ANCHORED_EXTRACTOR, title)


def inspect_public_html(browser, candidate: Candidate) -> str | None:
    """Snapshot a public HTML detail region; fail closed for unrelated page UI."""
    check_post_url(candidate.url)
    page = browser.new_page()
    try:
        response = page.goto(candidate.url, wait_until='domcontentloaded', timeout=35000)
        if response is None or response.status != 200:
            raise RuntimeError('Portal article unavailable')
        # Wait for the Angular article route rather than reading the shell too early.
        from playwright.sync_api import TimeoutError as PlaywrightTimeout
        try:
            page.wait_for_function(
                "(title) => document.body && "
                "document.body.innerText.replace(/\\s+/g, ' ').toLocaleLowerCase()"
                ".includes(title.toLocaleLowerCase())",
                arg=candidate.title, timeout=10000)
        except PlaywrightTimeout:
            return None
        body_text = page.locator('body').inner_text(timeout=8000)
        for selector in ARTICLE_SELECTORS:
            node = page.locator(selector).first
            if node.count():
                candidate_text = node.inner_text(timeout=8000)
                try:
                    return check_visible_content(candidate.title, body_text, candidate_text)
                except ValueError:
                    continue
        # Dynamic Angular layouts often have a visible title, but no stable
        # class name around the post body. The fallback scopes by that title.
        candidate_text = _inspect_title_anchored_html(page, candidate.title)
        if not candidate_text:
            return None
        try:
            return check_visible_content(candidate.title, body_text, candidate_text)
        except ValueError:
            return None
    finally:
        page.close()



# Video-only Portal articles remain valuable *references* even without a
# transcript. Only explicit, visible YouTube embeds belonging to the verified
# title-bounded article container are eligible. Never infer video contents.
_VIDEO_EMBED_RE = re.compile(r"/embed/([A-Za-z0-9_-]{11})/?$")
_VIDEO_REFERENCE_MARKER = "[VIDEO_REFERENCE_ONLY]"


def youtube_watch_url(iframe_src: str) -> str | None:
    """Normalize a trusted public YouTube iframe URL without fetching it."""
    if not isinstance(iframe_src, str) or len(iframe_src) > 1500:
        return None
    try:
        parsed = urlsplit(iframe_src.strip())
        port = parsed.port
    except ValueError:
        return None
    if parsed.scheme != 'https' or parsed.hostname not in (
        'www.youtube.com', 'youtube.com', 'www.youtube-nocookie.com'
    ) or parsed.username or parsed.password or port not in (None, 443):
        return None
    match = _VIDEO_EMBED_RE.fullmatch(parsed.path)
    if not match:
        return None
    return f'https://www.youtube.com/watch?v={match.group(1)}'


def build_video_reference(title: str, post_url: str, iframe_urls: list[str]) -> str | None:
    """Create a *link-only* searchable snapshot, not a fake video transcript."""
    check_post_url(post_url)
    heading = normalize_title(title)
    if not 8 <= len(heading) <= 255:
        return None
    videos = list(dict.fromkeys(filter(None, (youtube_watch_url(x) for x in iframe_urls))))[:3]
    if not videos:
        return None
    return (
        f'{_VIDEO_REFERENCE_MARKER}\n'
        f'Tiêu đề bài viết: {heading}\n'
        'Loại nguồn: Bài viết công khai trên TNUT Portal chứa video YouTube; '
        'không có bản ghi nội dung video được xác minh.\n'
        f'Bài viết gốc trên TNUT Portal: {post_url}\n'
        + ''.join(f'Liên kết video YouTube {i}: {url}\n' for i, url in enumerate(videos, 1))
        + 'Giới hạn nguồn: Chỉ được trích dẫn tiêu đề, sự tồn tại của video và các đường dẫn trên. '
        'Không suy đoán các bước thao tác, thời lượng, lời thoại hoặc nội dung chi tiết trong video.\n'
    )


# Return iframe src values only when they are visible and belong to a bounded
# DOM ancestor of an element showing exactly the listed public article title.
# Do not collect all iframes from <body>, as this might include unrelated media.
_TITLE_ANCHORED_VIDEO_EXTRACTOR = r"""
(title) => {
  const clean = v => String(v || '').replace(/\s+/g,' ').trim();
  const wanted = clean(title).toLocaleLowerCase();
  if (wanted.length < 8 || !document.body) return [];
  const anchors = [...document.body.querySelectorAll('*')].filter(el => {
    if (!el.getClientRects().length || el.closest('nav,header,footer,[role="navigation"]')) return false;
    return el.children.length < 10 && clean(el.innerText).toLocaleLowerCase() === wanted;
  });
  let best = null;
  for (const anchor of anchors.slice(0, 25)) {
    let node = anchor;
    for (let depth = 0; node && depth <= 9; depth++, node = node.parentElement) {
      if (node === document.body || node === document.documentElement) break;
      if (node.matches('nav,header,footer,[role="navigation"]')) break;
      if (node.querySelector('input[type="password"],nav,[role="navigation"]')) continue;
      const text = clean(node.innerText);
      if (text.toLocaleLowerCase().indexOf(wanted) < 0 || text.length > 5000) continue;
      const frames = [...node.querySelectorAll('iframe[src]')].filter(el => el.getClientRects().length);
      if (!frames.length || frames.length > 4) continue;
      const urls = frames.map(el => el.getAttribute('src')).filter(Boolean);
      if (!best || text.length < best.length) best = {urls, length:text.length};
    }
  }
  return best ? best.urls : [];
}
"""


def inspect_public_video_reference(browser, candidate: Candidate) -> str | None:
    """Return citation-only metadata for a video-only, publicly visible article.

    This is deliberately called only when normal article prose extraction fails.
    The resulting text is for retrieval of a source/video link, never for
    invented detailed instructions.
    """
    check_post_url(candidate.url)
    page = browser.new_page()
    try:
        response = page.goto(candidate.url, wait_until='domcontentloaded', timeout=35000)
        if response is None or response.status != 200:
            return None
        from playwright.sync_api import TimeoutError as PlaywrightTimeout
        try:
            page.wait_for_function(
                "(title) => document.body && document.body.innerText"
                ".replace(/\\s+/g, ' ').toLocaleLowerCase()"
                ".includes(title.toLocaleLowerCase())",
                arg=candidate.title, timeout=10000)
        except PlaywrightTimeout:
            return None
        body = normalize_title(page.locator('body').inner_text(timeout=8000))
        if normalize_title(candidate.title).casefold() not in body.casefold():
            return None
        iframe_sources = page.evaluate(_TITLE_ANCHORED_VIDEO_EXTRACTOR, candidate.title)
        if not isinstance(iframe_sources, list):
            return None
        return build_video_reference(candidate.title, candidate.url,
                                     iframe_sources[:4])
    finally:
        page.close()

def classify_attachment(path: Path) -> str:
    size = path.stat().st_size
    if size < 20 or size > MAX_DOWNLOAD:
        raise ValueError('Downloaded Portal file outside safe bounds')
    with path.open('rb') as handle:
        signature = handle.read(8)
    if signature.startswith(b'%PDF-'):
        with pymupdf.open(path) as pdf:
            if pdf.needs_pass or not (1 <= len(pdf) <= MAX_PAGES):
                raise ValueError('Portal PDF unreadable or too many pages')
        return 'pdf'
    if signature.startswith(b'PK'):
        try:
            with ZipFile(path) as z:
                items = z.infolist()
                if len(items) > 2000 or sum(x.file_size for x in items)>100*1024*1024:
                    raise ValueError('Office ZIP exceeds safe limits')
                if any(x.flag_bits & 1 for x in items):
                    raise ValueError('Encrypted Office file not supported')
                entries = set(z.namelist())
                for required, kind in (('word/document.xml', 'docx'),
                                       ('ppt/presentation.xml', 'pptx')):
                    if required in entries:
                        with z.open(required) as stream:
                            if not stream.read(100).strip():
                                raise ValueError('Empty Office document XML')
                        return kind
        except BadZipFile as exc:
            raise ValueError('Corrupt Office archive') from exc
    raise ValueError('Unsupported public Portal attachment (PDF/DOCX/PPTX only)')


def download_public_attachment(file_id: str, target: Path) -> tuple[str,int,str]:
    """Same strict public Google Drive redirect policy as PDF collector."""
    import re
    if not re.fullmatch(r'[A-Za-z0-9_-]+', file_id):
        raise ValueError('Invalid Drive file ID')
    target.parent.mkdir(parents=True,exist_ok=True)
    url = f'https://drive.google.com/uc?export=download&id={file_id}'
    session=requests.Session()
    session.headers['User-Agent']='TNUT-AI-Assistant-Portal-Collector/2.0'
    try:
        for _ in range(6):
            check_download_url(url)
            with session.get(url,stream=True,timeout=(10,45),allow_redirects=False) as response:
                if response.status_code in (301,302,303,307,308):
                    next_url=response.headers.get('Location')
                    if not next_url: raise ValueError('Redirect without Location')
                    url=urljoin(url,next_url)
                    continue
                if response.status_code != 200:
                    raise ValueError('Public Drive file not downloadable')
                if int(response.headers.get('Content-Length') or 0)>MAX_DOWNLOAD:
                    raise ValueError('Public Drive file exceeds 20 MiB')
                digest=hashlib.sha256();size=0
                try:
                    with target.open('xb') as output:
                        for block in response.iter_content(chunk_size=65536):
                            if not block: continue
                            size+=len(block)
                            if size>MAX_DOWNLOAD: raise ValueError('Public file exceeds size limit')
                            output.write(block);digest.update(block)
                    kind=classify_attachment(target)
                    return kind,size,digest.hexdigest()
                except Exception:
                    target.unlink(missing_ok=True)
                    raise
        raise ValueError('Too many public Drive redirects')
    finally:
        session.close()
