from __future__ import annotations

import argparse
import json
import re
import sys
import time
import unicodedata
from collections import Counter, deque
from dataclasses import asdict, dataclass, field
from html.parser import HTMLParser
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urljoin, urlsplit, urlunsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener
from urllib.robotparser import RobotFileParser

USER_AGENT = "TNUT-AI-Assistant-ResearchBot/0.1 (read-only; academic project)"
HOSTS = {
    "admission": frozenset({"admission.tnut.edu.vn"}),
    "main": frozenset({"tnut.edu.vn", "www.tnut.edu.vn"}),
}
SEEDS = {
    "admission": "https://admission.tnut.edu.vn/thong-bao",
    "main": "https://tnut.edu.vn/",
}
FILE_EXT = {".pdf": "PDF", ".docx": "DOCX", ".pptx": "PPTX", ".doc": "DOC", ".ppt": "PPT", ".xlsx": "XLSX"}
BLOCKED_PATH = ("/admin", "/login", "/dang-nhap", "/dangnhap", "/api/", "/account/", "/tai-khoan", "/profile")
MAX_HTML_BYTES = 1_500_000
MAX_ROBOTS_BYTES = 200_000


def normalized(text: str) -> str:
    text = unicodedata.normalize("NFD", text.casefold())
    return re.sub(r"\s+", " ", "".join(c for c in text if unicodedata.category(c) != "Mn")).strip()


def potentially_sensitive(title: str) -> bool:
    t = normalized(title)
    return any(k in t for k in (
        "danh sach sinh vien", "danh sach thi sinh", "danh sach hoc vien",
        "danh sach trung tuyen", "danh sach xet", "danh sach du",
        "ket qua danh gia nang luc", "bang diem ca nhan", "ma sinh vien",
        "ds sv", "ds thi sinh", "bang diem sinh vien", "diem thi sinh vien",
    ))


def safe_url(candidate: str, source: str, base: str | None = None) -> str | None:
    if source not in HOSTS or not isinstance(candidate, str):
        return None
    raw = candidate.strip()
    if not raw or raw.startswith(("#", "javascript:", "mailto:", "tel:", "data:", "//")):
        # Protocol-relative URLs are intentionally not followed.
        return None
    try:
        url = urljoin(base or SEEDS[source], raw)
        p = urlsplit(url)
        if p.scheme != "https" or (p.hostname or "").lower() not in HOSTS[source]:
            return None
        if p.username or p.password or p.port not in (None, 443):
            return None
        path = p.path or "/"
        if any(path.lower().startswith(pre) for pre in BLOCKED_PATH):
            return None
        # Drop fragments and query strings; this collector never follows query-driven pagination.
        return urlunsplit(("https", p.netloc.lower(), path, "", ""))
    except (ValueError, TypeError):
        return None


def file_kind(url: str) -> str | None:
    path = urlsplit(url).path.lower()
    return next((kind for extension, kind in FILE_EXT.items() if path.endswith(extension)), None)


def admission_article(url: str) -> bool:
    return bool(re.fullmatch(r"/thong-bao/[^/]+/?", urlsplit(url).path, re.IGNORECASE))


def relevant_main_link(text: str, url: str) -> bool:
    # Main TNUT website has a different information architecture. This is a candidate filter only.
    haystack = normalized(text + " " + urlsplit(url).path)
    keywords = ("tuyen sinh", "dao tao", "cong khai", "tin tuc", "thong bao",
                "quy che", "quy dinh", "quyet dinh", "hoc phi", "van ban",
                "huong dan", "tuyen-sinh", "dao-tao", "cong-khai", "tin-tuc",
                "thong-bao", "hoc-phi", "quyet-dinh", "van-ban")
    return any(k in haystack for k in keywords)


class PageParser(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.links: list[tuple[str, str]] = []
        self._current_link: dict | None = None
        self._h1_depth = 0
        self._h1: list[str] = []
        self._skip_level = 0
        self._content_depth = 0
        self._content_text: list[str] = []
        self._body_text: list[str] = []
        self._stack: list[str] = []

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        self._stack.append(tag)
        if tag in {"script", "style", "noscript", "svg"}:
            self._skip_level += 1
        if tag in {"main", "article"}:
            self._content_depth += 1
        if tag == "h1" and not self._skip_level:
            self._h1_depth += 1
        if tag == "a":
            self._current_link = {"href": a.get("href", ""), "text": []}

    def handle_startendtag(self, tag, attrs):
        # e.g. <img/>; does not alter the stack.
        pass

    def handle_data(self, data):
        if self._skip_level:
            return
        clean = " ".join(data.split())
        if not clean:
            return
        if self._current_link is not None:
            self._current_link["text"].append(clean)
        if self._h1_depth:
            self._h1.append(clean)
        if self._content_depth:
            self._content_text.append(clean)
        if "body" in self._stack:
            self._body_text.append(clean)

    def handle_endtag(self, tag):
        if tag == "a" and self._current_link is not None:
            self.links.append((self._current_link["href"], " ".join(self._current_link["text"]).strip()))
            self._current_link = None
        if tag == "h1" and self._h1_depth:
            self._h1_depth -= 1
        if tag in {"main", "article"} and self._content_depth:
            self._content_depth -= 1
        if tag in {"script", "style", "noscript", "svg"} and self._skip_level:
            self._skip_level -= 1
        if tag in self._stack:
            idx = len(self._stack) - 1 - self._stack[::-1].index(tag)
            self._stack = self._stack[:idx]

    @property
    def title(self) -> str:
        return " ".join(self._h1).strip()

    @property
    def approximate_content_chars(self) -> int:
        return len(" ".join(self._content_text))


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class SafeClient:
    """Fixed-host, no-redirect, robots-aware client. No PDF bytes are fetched."""
    def __init__(self, min_interval: float = 1.25, timeout: float = 12.0):
        self.opener = build_opener(NoRedirect())
        self.min_interval = max(min_interval, 0.0)
        self.timeout = timeout
        self.last_fetch = 0.0
        self.robots: dict[str, RobotFileParser | None] = {}

    def _open(self, url: str, max_bytes: int, allow_404: bool = False) -> tuple[int, str, bytes]:
        delay = self.min_interval - (time.monotonic() - self.last_fetch)
        if delay > 0:
            time.sleep(delay)
        self.last_fetch = time.monotonic()
        req = Request(url, headers={"User-Agent": USER_AGENT, "Accept": "text/html, text/plain;q=0.5"})
        try:
            with self.opener.open(req, timeout=self.timeout) as response:
                code = response.status
                ctype = response.headers.get("Content-Type", "")
                payload = response.read(max_bytes + 1)
        except HTTPError as exc:
            if allow_404 and exc.code in (404, 410):
                return exc.code, "", b""
            raise ValueError(f"HTTP {exc.code} (redirects or errors not followed)") from exc
        if len(payload) > max_bytes:
            raise ValueError("Page/robots exceeded size limit")
        return code, ctype, payload

    def can_fetch(self, url: str) -> bool:
        parts = urlsplit(url)
        origin = f"{parts.scheme}://{parts.netloc}"
        if origin not in self.robots:
            status, _, body = self._open(f"{origin}/robots.txt", MAX_ROBOTS_BYTES, allow_404=True)
            if status in (404, 410):
                self.robots[origin] = None
            elif status == 200:
                rp = RobotFileParser()
                rp.parse(body.decode("utf-8", "replace").splitlines())
                self.robots[origin] = rp
            else:
                raise ValueError(f"robots.txt returned HTTP {status}")
        rp = self.robots[origin]
        return True if rp is None else rp.can_fetch(USER_AGENT, url)

    def get_html(self, url: str, source: str) -> str:
        if safe_url(url, source) != url:
            raise ValueError("Disallowed target URL")
        if not self.can_fetch(url):
            raise ValueError("Blocked by robots.txt")
        code, ctype, data = self._open(url, MAX_HTML_BYTES)
        if code != 200 or "text/html" not in ctype.lower():
            raise ValueError(f"Not a successful HTML response (HTTP {code}, type={ctype[:55]})")
        match = re.search(r"charset\s*=\s*([^;\s]+)", ctype, re.IGNORECASE)
        charset = match.group(1).strip('\"\'') if match else "utf-8"
        try:
            return data.decode(charset, "replace")
        except LookupError:
            return data.decode("utf-8", "replace")


@dataclass
class ArticlePreview:
    source: str
    title: str
    url: str
    kind: str
    main_text_chars: int
    attachments: list[dict] = field(default_factory=list)
    possible_attachments: int = 0
    note: str = "metadata-only; not verified for RAG"


@dataclass
class ScanResult:
    source: str
    seed: str
    pages_fetched: int = 0
    candidates_seen: int = 0
    skipped_sensitive: int = 0
    articles: list[ArticlePreview] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)


def read_page(client, url: str, source: str) -> PageParser:
    html = client.get_html(url, source)
    p = PageParser()
    p.feed(html)
    p.close()
    return p


def crawl(source: str, *, client=None, max_pages: int = 12, max_articles: int = 10,
          seed_url: str | None = None) -> ScanResult:
    if source not in HOSTS:
        raise ValueError("Unknown source")
    seed = safe_url(seed_url or SEEDS[source], source)
    if not seed:
        raise ValueError("Invalid or off-site seed URL")
    max_pages = min(max(1, max_pages), 30)
    max_articles = min(max(1, max_articles), 30)
    client = client or SafeClient()
    result = ScanResult(source=source, seed=seed)
    queue = deque([seed])
    seen: set[str] = set()
    queued: set[str] = {seed}
    articles_seen: set[str] = set()
    while queue and result.pages_fetched < max_pages and len(result.articles) < max_articles:
        url = queue.popleft()
        if url in seen:
            continue
        seen.add(url)
        try:
            p = read_page(client, url, source)
        except (ValueError, HTTPError, URLError, TimeoutError, OSError) as exc:
            result.errors.append(f"SKIP {url}: {type(exc).__name__}: {str(exc)[:120]}")
            continue
        result.pages_fetched += 1
        if source == "admission":
            is_article = admission_article(url)
        else:
            is_article = url != seed and (bool(p.title) and relevant_main_link(p.title, url))
        if is_article and url not in articles_seen:
            result.candidates_seen += 1
            articles_seen.add(url)
            title = p.title or next((t for _, t in p.links if t), "") or "(untitled)"
            if potentially_sensitive(title):
                result.skipped_sensitive += 1
                # Do not expose private-data listing URL or its title in preview.
            else:
                attachments: list[dict] = []
                seen_files: set[str] = set()
                possible = 0
                for href, text in p.links:
                    target = safe_url(href, source, url)
                    if not target:
                        continue
                    kind = file_kind(target)
                    if kind and target not in seen_files:
                        seen_files.add(target)
                        attachments.append({"type": kind, "url": target})
                    elif not kind and any(k in normalized(text) for k in ("tai ve", "xem online", "tep dinh kem", "download")):
                        possible += 1
                result.articles.append(ArticlePreview(
                    source=source, title=title[:200], url=url,
                    kind="HTML", main_text_chars=p.approximate_content_chars,
                    attachments=attachments[:15], possible_attachments=possible,
                ))
        for href, link_title in p.links:
            target = safe_url(href, source, url)
            if not target or target in seen or target in queued or file_kind(target):
                continue
            if source == "admission":
                # Only article URLs under /thong-bao, plus the seed.
                follow = admission_article(target)
            else:
                follow = relevant_main_link(link_title, target)
            if follow:
                # Exclude obvious personal-data listings before opening their detail page.
                if potentially_sensitive(link_title):
                    result.skipped_sensitive += 1
                    queued.add(target)
                    continue
                queued.add(target)
                queue.append(target)
                if len(queued) >= 150:
                    break
    return result


def arguments(argv=None):
    parser = argparse.ArgumentParser(description="Read-only official TNUT website discovery (no DB, no downloads).")
    parser.add_argument("--source", choices=["admission", "main", "both"], default="admission")
    parser.add_argument("--max-pages", type=int, default=12, help="Maximum HTML pages per source; hard capped at 30")
    parser.add_argument("--max-articles", type=int, default=10, help="Maximum article previews per source; hard capped at 30")
    parser.add_argument("--seed-url", help="Optional HTTPS page on selected official host (not used with --source both)")
    parser.add_argument("--report", help="Optional local JSON report path. Defaults to stdout only.")
    return parser.parse_args(argv)


def main(argv=None) -> int:
    args = arguments(argv)
    if args.seed_url and args.source == "both":
        print("ERROR: --seed-url requires --source admission or --source main", file=sys.stderr)
        return 2
    sources = ["admission", "main"] if args.source == "both" else [args.source]
    results = []
    for source in sources:
        result = crawl(source, max_pages=args.max_pages, max_articles=args.max_articles,
                       seed_url=args.seed_url)
        results.append(result)
        print(f"\nSOURCE {source}: seed={result.seed} html_pages={result.pages_fetched} "
              f"articles={len(result.articles)} sensitive_skipped={result.skipped_sensitive}")
        for art in result.articles:
            print(f"  ARTICLE [{art.kind}] {art.title[:105]}")
            print(f"    {art.url}")
            print(f"    main_text_chars={art.main_text_chars} confirmed_attachments={len(art.attachments)} "
                  f"possible_untyped={art.possible_attachments}")
            for attachment in art.attachments:
                print(f"    FILE [{attachment['type']}] {attachment['url']}")
        for error in result.errors[:12]:
            print(f"  WARNING {error}")
        if not result.articles:
            print("  NOTE: no article candidates; check seed navigation, robots, or site-specific HTML/JavaScript.")
    if args.report:
        # This writes a local *metadata* JSON only; it never imports into the TNUT database.
        output = Path(args.report).expanduser()
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(json.dumps([asdict(r) for r in results], ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"LOCAL_REPORT {output.resolve()}")
    print("\nDRY_RUN_ONLY: no document downloads, database changes, chunks, embeddings, or activation.")
    return 0 if any(r.pages_fetched for r in results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
