from __future__ import annotations

import argparse
import hashlib
import html as htmllib
import json
import re
import sys
import tempfile
import time
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import unquote, urljoin, urlsplit

from services.tnut_web_discovery import (PageParser, SafeClient, file_kind, normalized,
                                         safe_url)
from services.tnut_web_ingest import (MAIN_CMS_PAGE, SUPPORTED, Article, Attachment,
                                      attachment_name, check_article_url, sensitive_candidate)

BASE_DIR = Path(__file__).resolve().parent.parent
LOG_DIR = BASE_DIR / "logs" / "tnut_web_quick"

MAIN_PAGES = (
    "https://tnut.edu.vn/so-tay-chu-nhiem-lop-co-van-hoc-tap-dz2320.html",
    "https://tnut.edu.vn/quy-che-dao-tao-trinh-do-dai-hoc-hinh-thuc-vua-lam-vua-hoc-cua-truong-dai-hoc-ky-thuat-cong-nghiep-dz13993.html",
    "https://tnut.edu.vn/so-tay-sinh-vien-dz2319.html",
    "https://tnut.edu.vn/quy-che-tuyen-sinh-va-dao-tao-trinh-do-thac-si-dz9601.html",
    "https://tnut.edu.vn/quy-che-tuyen-sinh-va-dao-tao-trinh-do-tien-si-dz9600.html",
    "https://tnut.edu.vn/quy-che-dao-tao-trinh-do-dai-hoc-theo-he-thong-tin-chi-dz2347.html",
    "https://tnut.edu.vn/quy-che-to-chuc-dao-tao-chuong-trinh-tien-tien-giao-duc-dai-hoc-theo-he-thong-tin-chi-dz2346.html",
    "https://tnut.edu.vn/gioi-thieu-lp21.html",
    "https://tnut.edu.vn/lich-su-lp22.html",
    "https://tnut.edu.vn/tam-nhin-lp23.html",
    "https://tnut.edu.vn/gioi-thieu-ve-giang-duong-dz2630.html",
    "https://tnut.edu.vn/gioi-thieu-ky-tuc-xa-dz2631.html",
    "https://tnut.edu.vn/gioi-thieu-co-so-vat-chat-truong-dai-hoc-ky-thuat-cong-nghiep-thai-nguyen-dz2629.html",
)
TUYEN_SINH_URL = "https://tnut.edu.vn/tuyen-sinh.html"
ADMISSION_HOME = "https://admission.tnut.edu.vn/"
ADMISSION_NGANH = "https://admission.tnut.edu.vn/nganh"
ADMISSION_MAJOR = re.compile(r"^/nganh/[A-Za-z0-9_.%\-]{1,120}/?$")
MIN_TEXT_CHARS = 120
MAX_SNAPSHOT_BYTES = 780_000
FILE_REF = re.compile(r"""["'(=]\s*([^"'()<>\s]+?\.(?:pdf|docx|pptx))(?:\?[^"'()<>\s]*)?\s*["')]""", re.I)
DOWNLOAD_WORDS = ("tai ve", "download", "xem online", "tep dinh kem", "tai file", "xem file")
# File names that are abbreviations of "danh sách ..." (e.g. dsl.pdf, DSTT_K62.pdf): lists of students.
LIST_ABBREVIATION = re.compile(r"(?:^|[^a-z0-9])(?:ds|dsl|dstt|dsach|dssv|dsthi)(?:[^a-z0-9]|$)", re.I)


# --------------------------------------------------------------------------- pure helpers
def slugify(text: str) -> str:
    text = unicodedata.normalize("NFD", text.casefold().replace("đ", "d"))
    text = "".join(c for c in text if unicodedata.category(c) != "Mn")
    return re.sub(r"[^a-z0-9]+", "-", text).strip("-")[:80] or "trang"


def source_for(url: str) -> str:
    host = (urlsplit(url).hostname or "").lower()
    if host == "admission.tnut.edu.vn":
        return "admission"
    if host in ("tnut.edu.vn", "www.tnut.edu.vn"):
        return "main"
    raise ValueError(f"Host not allowed for the quick collector: {host}")


def page_title(parser: PageParser, html: str) -> str:
    """H1 first, then og:title / <title> without the site-name suffix."""
    h1 = htmllib.unescape(parser.title).strip()
    if 8 <= len(h1) <= 255:
        return h1
    for pattern in (r'<meta[^>]+property=["\']og:title["\'][^>]+content=["\']([^"\']+)',
                    r"<title[^>]*>(.*?)</title>"):
        match = re.search(pattern, html, re.I | re.S)
        if match:
            title = re.sub(r"\s+", " ", htmllib.unescape(match.group(1))).strip()
            title = re.split(r"\s+[|–—-]\s+(?=[^|–—-]*(?:Trường|TNUT|Đại học|Cổng)[^|]*$)", title,
                             flags=re.I)[0]
            if 8 <= len(title) <= 255:
                return title
    return ""


def looks_like_student_list(url: str, text: str = "") -> bool:
    name = unquote(urlsplit(url).path.rsplit("/", 1)[-1])
    stem = name.rsplit(".", 1)[0]
    return bool(LIST_ABBREVIATION.search(stem)) or sensitive_candidate(text) or sensitive_candidate(name)


def file_key(url: str) -> str:
    """Identity of a file regardless of percent-encoding, Unicode composition or www. host."""
    return unicodedata.normalize("NFC", unquote(urlsplit(url).path)).casefold()


@dataclass
class FileScan:
    attachments: list[Attachment]
    unsupported: int                 # .doc/.xls/.ppt ... the worker cannot read
    hidden: list[str]                # 'download' links without a file extension (not followed)
    skipped_lists: list[str]         # file names that look like student lists (not imported)


def find_files(html: str, links: list[tuple[str, str]], page_url: str, source: str) -> tuple[list[Attachment], int, list[str]]:
    scan = scan_files(html, links, page_url, source)
    return scan.attachments, scan.unsupported, scan.hidden


def scan_files(html: str, links: list[tuple[str, str]], page_url: str, source: str) -> FileScan:
    found: dict[str, str] = {}
    unsupported = 0
    skipped_lists: list[str] = []
    candidates = [(href, text) for href, text in links]
    # PDF viewers: viewer.html?file=/upload/x.pdf  -> the real file is the value after "=".
    candidates += [(unquote(m.group(1)).rsplit("=", 1)[-1], "") for m in FILE_REF.finditer(html)]
    for href, text in candidates:
        url = safe_url(href, source, page_url)
        if not url:
            continue
        kind = file_kind(url)
        if kind is None:
            continue
        if kind not in SUPPORTED:
            unsupported += 1
            continue
        if looks_like_student_list(url, text):
            name = unquote(url).rsplit("/", 1)[-1]
            if name not in skipped_lists:
                skipped_lists.append(name)
            continue
        key = file_key(url)
        if all(file_key(known) != key for known in found):                # %C3%A2 vs â vs a+^+~ = same file
            found[url] = kind
    attachments = [Attachment(i, kind, url, attachment_name(url))
                   for i, (url, kind) in enumerate(found.items(), 1)]
    hidden = [urljoin(page_url, href or "") for href, text in links
              if any(w in normalized(text) for w in DOWNLOAD_WORDS)
              and not file_kind(urljoin(page_url, href or ""))]
    return FileScan(attachments, unsupported, hidden, skipped_lists)


def clean_lines(lines: list[str]) -> list[str]:
    """Drop carousel clones: an identical line of 30+ chars is kept once; short lines are not repeated back-to-back."""
    seen: set[str] = set()
    out: list[str] = []
    for raw in lines:
        line = re.sub(r"\s+", " ", raw).strip()
        if not line:
            continue
        if len(line) >= 30:
            if line in seen:
                continue
            seen.add(line)
        elif out and out[-1] == line:
            continue
        out.append(line)
    return out


def snapshot_text(title: str, url: str, body_lines: list[str]) -> bytes:
    text = f"{title}\nNguồn: {url}\n\n" + "\n".join(clean_lines(body_lines))
    data = text.encode("utf-8")
    if len(data) > MAX_SNAPSHOT_BYTES:
        data = data[:MAX_SNAPSHOT_BYTES].decode("utf-8", "ignore").rsplit("\n", 1)[0].encode("utf-8")
    return data


def child_links(links: list[tuple[str, str]], page_url: str, already: set[str]) -> list[tuple[str, str]]:
    """Program/document pages of the main site found in a listing page."""
    out: dict[str, str] = {}
    for href, text in links:
        url = safe_url(href, "main", page_url)
        if (not url or url in already or url == page_url or file_kind(url)
                or not MAIN_CMS_PAGE.fullmatch(urlsplit(url).path)):
            continue
        if sensitive_candidate(text) or sensitive_candidate(url):
            continue
        out.setdefault(url, text)
    return list(out.items())


# --------------------------------------------------------------------------- results
@dataclass
class Outcome:
    url: str
    what: str                 # page_text | file:<name>
    state: str                # queued | linked_existing | blocked | failed | skipped | would_import
    note: str = ""


@dataclass
class Report:
    outcomes: list[Outcome] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

    def add(self, url, what, state, note=""):
        self.outcomes.append(Outcome(url, what, state, note))
        label = what if len(what) < 70 else what[:67] + "..."
        print(f"  {state.upper():<15} {label} | {url}" + (f" | {note}" if note else ""), flush=True)

    def counts(self) -> dict:
        out: dict[str, int] = {}
        for o in self.outcomes:
            out[o.state] = out.get(o.state, 0) + 1
        return out


@dataclass
class Deps:
    client: object
    persist_html: object
    persist_file: object
    download: object
    extract_text: object
    dry_run: bool = False
    max_files_per_page: int = 12
    deadline: float = 0.0

    def out_of_time(self) -> bool:
        return bool(self.deadline) and time.monotonic() > self.deadline


def default_deps(args) -> Deps:
    from services.tnut_web_approved_ingest import persist_approved_file, persist_approved_html
    from services.tnut_web_ingest import download_file, extract_html_preview
    return Deps(client=SafeClient(min_interval=args.delay), persist_html=persist_approved_html,
                persist_file=persist_approved_file, download=download_file,
                extract_text=extract_html_preview, dry_run=args.dry_run,
                max_files_per_page=args.max_files_per_page,
                deadline=time.monotonic() + args.time_budget_min * 60 if args.time_budget_min else 0.0)


# --------------------------------------------------------------------------- persistence of one page
def import_text(deps: Deps, report: Report, *, source: str, url: str, title: str, data: bytes) -> None:
    if deps.dry_run:
        report.add(url, "page_text", "would_import", f"{len(data)} bytes | {title[:60]}")
        return
    article = Article(source, url, title[:255], len(data), ())
    attachment = Attachment(1, "HTML", url, "HTML snapshot")
    sha = hashlib.sha256(data).hexdigest()
    try:
        with tempfile.TemporaryDirectory(prefix="tnut_quick_") as folder:
            path = Path(folder) / "snapshot.txt"
            path.write_bytes(data)
            outcome, doc_id = deps.persist_html(article, attachment, path, len(data), sha)
        report.add(url, "page_text", "queued" if outcome == "queued" else "linked_existing", doc_id[:8])
    except Exception as exc:  # noqa: BLE001 - one bad page must not stop the batch
        state = "blocked" if type(exc).__name__ == "ApprovalBlocked" else "failed"
        report.add(url, "page_text", state, f"{type(exc).__name__}: {str(exc)[:140]}")


def import_files(deps: Deps, report: Report, *, source: str, url: str, title: str,
                 attachments: list[Attachment], chars: int) -> None:
    chosen = attachments[: deps.max_files_per_page]
    if len(attachments) > len(chosen):
        report.notes.append(f"{url}: {len(attachments) - len(chosen)} more file(s) not imported (--max-files-per-page)")
    article = Article(source, url, title[:255], chars, tuple(attachments))
    for attachment in chosen:
        what = f"file:{attachment.name or attachment.url.rsplit('/', 1)[-1]}"
        if deps.dry_run:
            report.add(url, what, "would_import", attachment.url)
            continue
        try:
            with tempfile.TemporaryDirectory(prefix="tnut_quick_") as folder:
                staged = Path(folder) / f"download.{SUPPORTED[attachment.kind]}"
                size, sha = deps.download(attachment, source, staged)
                outcome, doc_id = deps.persist_file(article, attachment, staged, size, sha)
            report.add(url, what, "queued" if outcome == "queued" else "linked_existing", doc_id[:8])
        except Exception as exc:  # noqa: BLE001
            state = "blocked" if type(exc).__name__ == "ApprovalBlocked" else "failed"
            report.add(url, what, state, f"{type(exc).__name__}: {str(exc)[:140]}")


# --------------------------------------------------------------------------- main-site pages (plain HTTP)
GENERIC_TITLES = ("các chương trình đào tạo và chuẩn đầu ra",)
SHORT_TEXT_WITH_FILES = 250      # a page that only restates its title while the files carry the content


def fetch_with_retry(client, url: str, source: str, attempts: int = 3) -> str:
    for attempt in range(1, attempts + 1):
        try:
            return client.get_html(url, source)
        except Exception as exc:  # noqa: BLE001
            transient = "timed out" in str(exc).lower() or "HTTP 5" in str(exc) or "reset" in str(exc).lower()
            if attempt == attempts or not transient:
                raise
            time.sleep(1.5 * attempt)
    raise RuntimeError("unreachable")


def compose_title(base: str, hint: str = "", level: str = "") -> str:
    """Pages of the main site often share a generic <h1>; the link text and the level tab identify them."""
    title = base.strip()
    hint = " ".join((hint or "").split())
    if hint and 4 <= len(hint) <= 120 and (title.casefold() in GENERIC_TITLES or hint.casefold() not in title.casefold()
                                           and title.casefold() not in hint.casefold()):
        title = f"{hint} - {title}" if title else hint
    elif hint and title.casefold() in hint.casefold() and len(hint) > len(title):
        title = hint
    if level and level.casefold() not in title.casefold():
        title = f"{title} ({level})"
    return title[:255]


def process_main_page(deps: Deps, report: Report, url: str, *, html: str | None = None,
                      hint: str = "", level: str = "") -> list[tuple[str, str]]:
    """Fetch (or reuse) one tnut.edu.vn page; import its text and attachments. Returns its links."""
    source = "main"
    try:
        check_article_url(url, source)
        html = html if html is not None else fetch_with_retry(deps.client, url, source)
    except Exception as exc:  # noqa: BLE001
        report.add(url, "page", "failed", f"{type(exc).__name__}: {str(exc)[:140]}")
        return []
    parser = PageParser()
    parser.feed(html)
    parser.close()
    base = page_title(parser, html)
    if not base:
        report.add(url, "page", "skipped", "no usable title")
        return parser.links
    title = compose_title(base, hint, level)
    if sensitive_candidate(title):
        report.add(url, "page", "skipped", "looks like a personal-data listing")
        return parser.links
    scan = scan_files(html, parser.links, url, source)
    attachments, unsupported, hidden = scan.attachments, scan.unsupported, scan.hidden
    if unsupported:
        report.notes.append(f"{url}: {unsupported} DOC/PPT/XLS file(s) not supported by the worker (convert to PDF/DOCX)")
    if hidden:
        report.notes.append(f"{url}: {len(hidden)} 'download' link(s) without a file extension (not followed), e.g. {hidden[0][:120]}")
    for name in scan.skipped_lists:
        report.notes.append(f"{url}: file skipped, looks like a student list: {name}")
    text = ""
    try:
        text = deps.extract_text(html)
    except Exception:  # noqa: BLE001 - e.g. page that is only an embedded PDF
        text = ""
    enough = len(text.strip()) >= MIN_TEXT_CHARS
    if enough and attachments and len(text.strip()) < SHORT_TEXT_WITH_FILES:
        report.add(url, "page_text", "skipped", "only restates the title; its files are imported instead")
    elif enough:
        import_text(deps, report, source=source, url=url, title=title,
                    data=snapshot_text(title, url, text.splitlines()))
    elif not attachments:
        report.add(url, "page", "skipped", "no readable text and no supported attachment")
    if attachments:
        import_files(deps, report, source=source, url=url, title=title,
                     attachments=attachments, chars=len(text))
    return parser.links


# --------------------------------------------------------------------------- browser part
TEXT_JS = r"""
() => {
  const SKIP = new Set(['SCRIPT','STYLE','NOSCRIPT','TEMPLATE','CANVAS','SVG','IFRAME','VIDEO','AUDIO','PATH','HEAD']);
  const BLOCK = new Set(['ADDRESS','ARTICLE','ASIDE','BLOCKQUOTE','DIV','DL','DT','DD','FIELDSET','FIGCAPTION',
    'FIGURE','FOOTER','FORM','H1','H2','H3','H4','H5','H6','HEADER','HR','LI','MAIN','OL','P','PRE','SECTION',
    'TABLE','TR','UL','BR','OPTION','SUMMARY','DETAILS']);
  const out = []; let cur = '';
  const flush = () => { const t = cur.replace(/\s+/g, ' ').trim(); if (t) out.push(t); cur = ''; };
  const walk = (el) => {
    if (el.nodeType === 3) { cur += el.nodeValue; return; }
    if (el.nodeType !== 1 || SKIP.has(el.tagName.toUpperCase())) return;
    const cs = getComputedStyle(el);
    // opacity:0 / transform (scroll animations) is kept on purpose; display:none is not content.
    if (cs.display === 'none' || cs.visibility === 'hidden') return;
    if (el.matches('nav,[role="navigation"],[class*="cookie"],[aria-hidden="true"]:not(i)')) return;
    const block = BLOCK.has(el.tagName.toUpperCase()) || ['block','flex','grid','list-item','table-row'].includes(cs.display);
    if (block) flush();
    if (['TD','TH'].includes(el.tagName.toUpperCase())) cur += ' | ';
    for (const child of el.childNodes) walk(child);
    if (block) flush();
  };
  walk(document.body); flush();
  const meta = document.querySelector('meta[name="description"],meta[property="og:description"]');
  const h1 = [...document.querySelectorAll('h1')].map(e => e.innerText.replace(/\s+/g,' ').trim()).find(t => t.length >= 8);
  return {lines: out, title: h1 || document.title || '', description: meta ? (meta.content || '').trim() : '',
          doc_title: document.title || ''};
}
"""

LINKS_JS = r"""
(visibleOnly) => [...document.querySelectorAll('a[href],a[*|href]')].map(a => {
  const raw = a.getAttribute('href') || a.getAttribute('xlink:href') || '';
  let href = '';
  try { href = new URL(raw, location.href).href; } catch (e) { return null; }   // also SVG <a>
  if (visibleOnly && !a.getClientRects().length) return null;
  return [href, (a.textContent || a.getAttribute('title') || '').replace(/\s+/g,' ').trim()];
}).filter(Boolean)
"""

REVEAL_JS = r"""
() => {
  document.querySelectorAll('details:not([open])').forEach(d => d.setAttribute('open', ''));
  let n = 0;
  document.querySelectorAll('[aria-expanded="false"]').forEach(e => { if (n < 40 && e.getClientRects().length) { e.click(); n++; } });
  return n;
}
"""

TAB_SELECTOR = ('[role="tab"],[data-toggle="tab"],[data-bs-toggle="tab"],[data-tab],.tabs button,'
                '.tab-list button,[class*="tab-btn"],[class*="tab_btn"],[class*="nav-tabs"] a,[class*="nav-tabs"] button')
LEVEL_TAB = re.compile(r"^(đại học\s+)?(chính quy|liên kết|từ xa|vừa làm vừa học)$|^(thạc sĩ|tiến sĩ|cao học|nghiên cứu sinh)$", re.I)


def scroll_and_settle(page, settle_ms: int) -> None:
    try:
        page.wait_for_load_state("networkidle", timeout=15000)
    except Exception:  # noqa: BLE001 - long-polling pages never go idle
        pass
    height = page.evaluate("document.body ? document.body.scrollHeight : 0")
    for y in range(0, int(height) + 900, 700):          # trigger scroll animations / lazy blocks
        page.evaluate("(y) => window.scrollTo(0, y)", y)
        page.wait_for_timeout(180)
    page.evaluate("window.scrollTo(0, 0)")
    page.wait_for_timeout(settle_ms)


def render_page(page, url: str, settle_ms: int = 2500, click_tabs: bool = True) -> dict:
    """Open a page in the browser and return {title, lines, links}. Text of every tab is merged."""
    response = page.goto(url, wait_until="domcontentloaded", timeout=45000)
    if response is None or response.status != 200:
        raise RuntimeError(f"HTTP {response.status if response else '?'}")
    scroll_and_settle(page, settle_ms)
    page.evaluate(REVEAL_JS)
    page.wait_for_timeout(300)
    data = page.evaluate(TEXT_JS)
    lines = list(data["lines"])
    if click_tabs:
        tabs = page.locator(TAB_SELECTOR)
        for index in range(min(tabs.count(), 12)):
            try:
                tab = tabs.nth(index)
                if not tab.is_visible():
                    continue
                tab.click(timeout=2500)
                page.wait_for_timeout(500)
                lines += page.evaluate(TEXT_JS)["lines"]
            except Exception:  # noqa: BLE001 - a tab that cannot be clicked is just skipped
                continue
    links = [(h, t) for h, t in page.evaluate(LINKS_JS, False)]
    description = data.get("description") or ""
    if description:
        lines.insert(0, description)
    return {"title": data["title"], "doc_title": data["doc_title"], "lines": lines, "links": links}


def collect_levels_links(page, url: str, settle_ms: int) -> tuple[list[tuple[str, str]], dict[str, str]]:
    """tuyen-sinh.html: level tabs ('Thạc sĩ', 'Tiến sĩ', 'Liên kết', ...) have no href; click each.

    Returns (all links, {href: level tab label under which the link was visible}).
    """
    page.goto(url, wait_until="domcontentloaded", timeout=45000)
    scroll_and_settle(page, settle_ms)
    links: dict[str, str] = {h: t for h, t in page.evaluate(LINKS_JS, False)}
    levels: dict[str, str] = {}
    candidates = page.locator("a,button,li,span,div,[role='tab']")
    clicked: set[str] = set()
    for index in range(min(candidates.count(), 600)):
        if len(clicked) >= 12:
            break
        try:
            node = candidates.nth(index)
            text = " ".join((node.inner_text(timeout=300) or "").split())
            if len(text) > 30 or not LEVEL_TAB.match(text) or text in clicked or not node.is_visible():
                continue
            node.click(timeout=2000)
            clicked.add(text)
            page.wait_for_timeout(600)
            for href, label in page.evaluate(LINKS_JS, True):     # only what this tab shows
                links.setdefault(href, label)
                levels.setdefault(href, text)
            for href, label in page.evaluate(LINKS_JS, False):
                links.setdefault(href, label)
        except Exception:  # noqa: BLE001
            continue
    return list(links.items()), levels


def process_rendered_page(deps: Deps, report: Report, page, url: str, *, settle_ms: int,
                          title_override: str | None = None, extra_lines: list[str] | None = None) -> dict | None:
    source = source_for(url)
    try:
        check_article_url(url, source)
        if not deps.client.can_fetch(url):
            report.add(url, "page_text", "skipped", "blocked by robots.txt")
            return None
        rendered = render_page(page, url, settle_ms)
    except Exception as exc:  # noqa: BLE001
        report.add(url, "page_text", "failed", f"{type(exc).__name__}: {str(exc)[:140]}")
        return None
    title = (title_override or rendered["title"] or rendered["doc_title"]).strip()[:255]
    lines = clean_lines([*rendered["lines"], *(extra_lines or [])])
    body_chars = sum(len(x) for x in lines)
    if len(title) < 8 or body_chars < MIN_TEXT_CHARS:
        report.add(url, "page_text", "skipped", f"too little content (title={len(title)} chars, text={body_chars})")
        return rendered
    import_text(deps, report, source=source, url=url, title=title, data=snapshot_text(title, url, lines))
    return rendered


def harvest_major_links(page, found: dict[str, tuple[str, str | None]]) -> int:
    before = len(found)
    known = {u.lower() for u in found}
    for href, text in page.evaluate(LINKS_JS, False):
        parts = urlsplit(href)
        if parts.hostname == "admission.tnut.edu.vn" and ADMISSION_MAJOR.match(parts.path or ""):
            url = "https://admission.tnut.edu.vn" + parts.path.rstrip("/")
            if url.lower() not in known:
                known.add(url.lower())
                found[url] = (text, None)
    return len(found) - before


def scroll_harvest(page, found, settle_ms: int) -> None:
    """Lists may be virtualised / animated in: collect links at every scroll position, not once."""
    try:
        page.wait_for_load_state("networkidle", timeout=15000)
    except Exception:  # noqa: BLE001
        pass
    height = int(page.evaluate("document.body ? document.body.scrollHeight : 0"))
    for y in range(0, height + 900, 500):
        page.evaluate("(y) => window.scrollTo(0, y)", y)
        page.wait_for_timeout(200)
        harvest_major_links(page, found)
    page.evaluate("window.scrollTo(0, 0)")
    page.wait_for_timeout(settle_ms)
    harvest_major_links(page, found)


SKIP_BUTTON = re.compile(r"màn hình|zoom|dark|sáng|tối|menu|đăng ký|zalo|facebook|hotline", re.I)


def expected_major_count(lines: list[str]) -> int | None:
    for line in lines:
        match = re.search(r"(\d{1,3})\s*(?:/\s*(\d{1,3})\s*)?mã xét tuyển", line, re.I)
        if match:
            return int(match.group(2) or match.group(1))
    return None


def discover_majors(page, deps: Deps, report: Report, *, settle_ms: int, max_majors: int) -> list[tuple[str, str, str | None]]:
    """Return [(url, title, panel_text)] for every major reachable from /nganh.

    1) real links /nganh/<slug>, collected while scrolling and after clicking every filter/group
       button ("Theo Khoa", "Theo Lĩnh vực", each faculty ...);
    2) fallback: click each selectable item and read the detail panel.
    """
    found: dict[str, tuple[str, str | None]] = {}
    try:
        page.goto(ADMISSION_NGANH, wait_until="domcontentloaded", timeout=45000)
        scroll_harvest(page, found, settle_ms)
        page.evaluate(REVEAL_JS)
        harvest_major_links(page, found)
        expected = expected_major_count(page.evaluate(TEXT_JS)["lines"])
        labels: list[str] = []
        buttons = page.locator("button,[role='button'],[onclick]")
        for index in range(min(buttons.count(), 60)):
            try:
                label = " ".join((buttons.nth(index).inner_text(timeout=300) or "").split())
            except Exception:  # noqa: BLE001
                continue
            if 2 <= len(label) <= 60 and not SKIP_BUTTON.search(label) and label not in labels:
                labels.append(label)
        for label in labels[:40]:
            if expected and len(found) >= expected:
                break
            try:
                page.locator("button,[role='button'],[onclick]").filter(has_text=label).first.click(timeout=2000)
                page.wait_for_timeout(700)
                harvest_major_links(page, found)
                if not urlsplit(page.url).path.rstrip("/").endswith("/nganh") and urlsplit(page.url).path.rstrip("/") != "/nganh":
                    page.goto(ADMISSION_NGANH, wait_until="domcontentloaded", timeout=45000)
                    scroll_harvest(page, found, settle_ms // 2)
            except Exception:  # noqa: BLE001 - an unclickable button is not an error
                continue
        if expected and len(found) != expected:
            report.notes.append(f"admission /nganh says {expected} admission codes; {len(found)} major pages found")
        elif expected:
            report.notes.append(f"admission /nganh: all {expected} major pages found")
    except Exception as exc:  # noqa: BLE001
        report.notes.append(f"{ADMISSION_NGANH}: {type(exc).__name__}: {str(exc)[:100]}")
    if found:
        return [(u, t, p) for u, (t, p) in list(found.items())[:max_majors]]

    # ---- fallback: items that open a detail panel when clicked
    report.notes.append("No /nganh/<slug> links found: reading majors by clicking list items (panel mode)")
    try:
        page.goto(ADMISSION_NGANH, wait_until="domcontentloaded", timeout=45000)
        scroll_and_settle(page, settle_ms)
    except Exception as exc:  # noqa: BLE001
        report.notes.append(f"{ADMISSION_NGANH}: {type(exc).__name__}: {str(exc)[:100]}")
        return []
    selector = ('main [role="button"],main button,main [onclick],main li[class],main [class*="card"],'
                '[id*="nganh"] [role="button"],[id*="nganh"] button,[id*="nganh"] [class*="card"],'
                '[id*="nganh"] li,[class*="nganh"] li,[class*="nganh"] button,[class*="major"] li')
    items = page.locator(selector)
    total = min(items.count(), 400)
    panels: dict[str, str] = {}
    base_lines = set(page.evaluate(TEXT_JS)["lines"])
    for index in range(total):
        if len(panels) >= max_majors:
            break
        try:
            item = items.nth(index)
            label = " ".join((item.inner_text(timeout=400) or "").split())
            if not 4 <= len(label) <= 120 or label in panels or not item.is_visible():
                continue
            item.click(timeout=2000)
            page.wait_for_timeout(700)
            lines = page.evaluate(TEXT_JS)["lines"]
            added = [x for x in lines if x not in base_lines]
            if sum(len(x) for x in added) >= 80:
                panels[label.split("\n")[0][:110]] = "\n".join(added)
                base_lines.update(lines)
            harvest_major_links(page, found)
        except Exception:  # noqa: BLE001
            continue
    result = [(u, t, p) for u, (t, p) in found.items()]
    for label, panel in panels.items():
        url = f"https://admission.tnut.edu.vn/nganh/{slugify(label)}"
        if url not in found:
            result.append((url, label, panel))
    return result[:max_majors]


SHARED_LINE_MIN_CHARS = 40
SHARED_LINE_SHARE = 0.9


def strip_shared_lines(pages: list[list[str]]) -> tuple[list[list[str]], int]:
    """Template text repeated on (nearly) every major page would fill every search result with the same chunk."""
    if len(pages) < 5:
        return pages, 0
    counts: dict[str, int] = {}
    for lines in pages:
        for line in set(clean_lines(lines)):
            if len(line) >= SHARED_LINE_MIN_CHARS:
                counts[line] = counts.get(line, 0) + 1
    shared = {line for line, n in counts.items() if n >= SHARED_LINE_SHARE * len(pages)}
    return [[x for x in lines if re.sub(r"\s+", " ", x).strip() not in shared] for lines in pages], len(shared)


def major_title(raw: str, url: str = "") -> str:
    title = " ".join(raw.split())
    if title.isupper():
        title = title.capitalize()
    title = title if title.casefold().startswith("ngành") else f"Ngành {title}"
    code = urlsplit(url).path.rstrip("/").rsplit("/", 1)[-1]
    if re.fullmatch(r"[A-Za-z]{2,6}\d{0,2}", code) and code.upper() not in title.upper().replace("(", " ").replace(")", " ").split():
        title += f" (mã xét tuyển {code.upper()})"
    return title[:255]


def run_admission(deps: Deps, report: Report, page, args) -> None:
    print("\n== admission.tnut.edu.vn ==", flush=True)
    home = process_rendered_page(deps, report, page, ADMISSION_HOME, settle_ms=args.settle_ms,
                                 title_override="Tuyển sinh đại học 2026 - Trang chủ tuyển sinh TNUT (admission.tnut.edu.vn)")
    if home is None or deps.out_of_time():
        return
    majors = discover_majors(page, deps, report, settle_ms=args.settle_ms, max_majors=args.max_majors)
    print(f"  majors found: {len(majors)}", flush=True)
    # the /nganh page itself: its text plus an index of EVERY major (code, name, address of its page)
    index = ["Danh mục ngành và mã xét tuyển năm 2026 (mỗi dòng: tên ngành/mã - trang chi tiết):"]
    index += [f"- {' '.join(label.split())} -> {url}" for url, label, _ in majors]
    process_rendered_page(deps, report, page, ADMISSION_NGANH, settle_ms=args.settle_ms,
                          title_override="Ngành đào tạo tuyển sinh 2026 - Danh sách ngành và mã xét tuyển (admission.tnut.edu.vn/nganh)",
                          extra_lines=index if majors else None)
    if not majors:
        report.notes.append("admission /nganh: no major pages found; run: python -m tools.diagnose_tnut_page "
                            "--url https://admission.tnut.edu.vn/nganh and send the output")
        return
    # read every major first, so text shared by all pages can be detected and dropped
    pages: list[tuple[str, str, list[str]]] = []
    for url, label, panel in majors:
        if deps.out_of_time():
            report.notes.append("time budget reached while reading majors")
            break
        if panel is not None:
            pages.append((url, major_title(label), panel.splitlines()))
            continue
        try:
            check_article_url(url, "admission")
            if not deps.client.can_fetch(url):
                report.add(url, "page_text", "skipped", "blocked by robots.txt")
                continue
            rendered = render_page(page, url, args.settle_ms)
        except Exception as exc:  # noqa: BLE001
            report.add(url, "page_text", "failed", f"{type(exc).__name__}: {str(exc)[:140]}")
            continue
        title = major_title(rendered["title"] or label or rendered["doc_title"], url)
        pages.append((url, title, rendered["lines"]))
    cleaned, removed = strip_shared_lines([lines for _, _, lines in pages])
    if removed:
        report.notes.append(f"admission majors: {removed} shared template line(s) (on >=90% of major pages) removed from each major")
    for (url, title, _), lines in zip(pages, cleaned):
        lines = clean_lines(lines)
        if sum(len(x) for x in lines) < MIN_TEXT_CHARS:
            report.add(url, "page_text", "skipped", "too little content")
            continue
        import_text(deps, report, source="admission", url=url, title=title, data=snapshot_text(title, url, lines))


def run_main_site(deps: Deps, report: Report, args, page_factory) -> None:
    done: set[str] = set()
    curated = [*(MAIN_PAGES if args.main else ()), *[u for u in args.extra_urls if source_for(u) == "main"]]
    if curated:
        print("\n== tnut.edu.vn (curated pages) ==", flush=True)
        for url in curated:
            if deps.out_of_time():
                report.notes.append("time budget reached in curated pages")
                break
            if url in done:
                continue
            done.add(url)
            process_main_page(deps, report, url)
    if args.tuyen_sinh:
        print("\n== tnut.edu.vn/tuyen-sinh.html (+ linked program pages) ==", flush=True)
        done.add(TUYEN_SINH_URL)
        links = process_main_page(deps, report, TUYEN_SINH_URL)
        levels: dict[str, str] = {}
        if not args.no_render_listing:
            try:
                rendered_links, levels = collect_levels_links(page_factory(), TUYEN_SINH_URL, args.settle_ms)
                links = list({**dict(links), **dict(rendered_links)}.items())
            except Exception as exc:  # noqa: BLE001
                report.notes.append(f"tuyen-sinh tabs not clicked: {type(exc).__name__}: {str(exc)[:100]}")
        children = child_links(links, TUYEN_SINH_URL, done)
        print(f"  linked program/document pages: {len(children)} (importing up to {args.max_children})"
              f"; level tabs recognised for {len(levels)} link(s)", flush=True)
        for url, text in children[: args.max_children]:
            if deps.out_of_time():
                report.notes.append("time budget reached in tuyen-sinh pages")
                break
            done.add(url)
            process_main_page(deps, report, url, hint=text, level=levels.get(url, ""))
        if len(children) > args.max_children:
            report.notes.append(f"{len(children) - args.max_children} linked pages left (raise --max-children)")


def write_log(report: Report, args) -> Path:
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    path = LOG_DIR / "last_run.json"
    payload = {"finished": time.strftime("%Y-%m-%d %H:%M:%S"), "dry_run": args.dry_run,
               "counts": report.counts(), "notes": report.notes,
               "outcomes": [o.__dict__ for o in report.outcomes]}
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8")
    return path


def parse_args(argv=None):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--all", action="store_true", help="--main + --tuyen-sinh + --admission")
    p.add_argument("--main", action="store_true", help="the 13 curated tnut.edu.vn pages")
    p.add_argument("--tuyen-sinh", action="store_true", help="tuyen-sinh.html and the pages it links to")
    p.add_argument("--admission", action="store_true", help="admission.tnut.edu.vn home, /nganh and majors")
    p.add_argument("--url", dest="extra_urls", action="append", default=[], help="extra page (repeatable)")
    p.add_argument("--dry-run", action="store_true", help="fetch and report, write nothing to the database")
    p.add_argument("--max-children", type=int, default=120)
    p.add_argument("--max-majors", type=int, default=80)
    p.add_argument("--max-files-per-page", type=int, default=12)
    p.add_argument("--delay", type=float, default=0.4, help="seconds between HTTP requests (default 0.4)")
    p.add_argument("--settle-ms", type=int, default=2500, help="wait after scrolling for animations")
    p.add_argument("--time-budget-min", type=int, default=45)
    p.add_argument("--channel", default="msedge", help="browser channel; 'chromium' = bundled")
    p.add_argument("--no-render-listing", action="store_true", help="do not click level tabs on tuyen-sinh.html")
    a = p.parse_args(argv)
    if a.all:
        a.main = a.tuyen_sinh = a.admission = True
    if not (a.main or a.tuyen_sinh or a.admission or a.extra_urls):
        p.error("choose --all, --main, --tuyen-sinh, --admission or --url")
    if not (1 <= a.max_children <= 300 and 1 <= a.max_majors <= 200 and 1 <= a.max_files_per_page <= 20):
        p.error("--max-children 1..300, --max-majors 1..200, --max-files-per-page 1..20")
    if not 0.0 <= a.delay <= 10.0:
        p.error("--delay 0..10")
    for url in a.extra_urls:
        try:
            check_article_url(url, source_for(url))
        except ValueError as exc:
            p.error(f"--url {url}: {exc}")
    return a


def main(argv=None, deps: Deps | None = None, page_factory=None) -> int:
    args = parse_args(argv)
    deps = deps or default_deps(args)
    report = Report()
    browser_ctx = None
    pw = None
    try:
        if page_factory is None and (args.admission or (args.tuyen_sinh and not args.no_render_listing)):
            from playwright.sync_api import sync_playwright
            pw = sync_playwright().start()
            launch = {} if args.channel == "chromium" else {"channel": args.channel}
            browser_ctx = pw.chromium.launch(headless=True, **launch)
            page_factory = lambda: browser_ctx.new_page()  # noqa: E731
        if args.main or args.tuyen_sinh or args.extra_urls:
            run_main_site(deps, report, args, page_factory)
        if args.admission:
            run_admission(deps, report, page_factory(), args)
        for url in args.extra_urls:
            if source_for(url) == "admission" and not args.admission:
                process_rendered_page(deps, report, page_factory(), url, settle_ms=args.settle_ms)
    finally:
        if browser_ctx is not None:
            browser_ctx.close()
        if pw is not None:
            pw.stop()
    counts = report.counts()
    print("\n== SUMMARY ==", flush=True)
    print(json.dumps(counts, ensure_ascii=False), flush=True)
    for note in report.notes:
        print("NOTE", note, flush=True)
    log = write_log(report, args)
    print(f"LOG {log}", flush=True)
    if not args.dry_run and counts.get("queued"):
        print("NEXT: run run_tnut_worker_burst.cmd (OCR/embedding), then publish each document in "
              "Admin -> Documents (documents are INACTIVE until reviewed).", flush=True)
    return 1 if counts.get("failed") else 0


if __name__ == "__main__":
    raise SystemExit(main())
