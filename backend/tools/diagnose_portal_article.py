"""Read-only: show WHAT a Portal article contains and which collector stage can use it.

Use it on articles that the sync reported as
"SKIP no supported public Drive attachment".  It never downloads files and never
touches the database; it only opens the public page and prints the *shape* of the
embedded/linked content (host + path, long IDs masked).

CMD (backend folder, venv active):
    python -m tools.diagnose_portal_article --from-log skipped.txt --limit 6
    python -m tools.diagnose_portal_article --url "https://portal.tnut.edu.vn/#/home/listbaiviet/tb/page/1/baivietct/-123"
"""
from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
URL_IN_LOG = re.compile(r"https://portal\.tnut\.edu\.vn/#/home/listbaiviet/(?:tb|hd)/page/\d+/baivietct/-?\d+")

# Runs inside the page. Returns only masked "shapes", never query strings.
SIGNALS_JS = r"""
() => {
  const shape = (raw) => {
    try {
      const u = new URL(raw, location.href);
      if (u.protocol === 'data:') return 'data:' + (String(raw).slice(5).split(/[;,]/)[0] || '?');
      if (u.hostname === location.hostname && u.pathname === '/' && !u.search) return null;
      return u.hostname + u.pathname.replace(/[A-Za-z0-9_-]{20,}/g, '<id>');
    } catch (e) { return null; }
  };
  const uniq = (a) => [...new Set(a.filter(Boolean))].slice(0, 15);
  const clickable = [...document.querySelectorAll('a,button,[role="button"],span,div,li')]
    .filter(el => el.getClientRects().length && el.children.length < 3)
    .map(el => (el.innerText || '').replace(/\s+/g, ' ').trim())
    .filter(t => t.length >= 3 && t.length <= 60 &&
                 /(tải|download|đính kèm|tệp|tập tin|xem file|xem chi tiết|mở file|file)/i.test(t));
  return {
    iframes: uniq([...document.querySelectorAll('iframe[src]')].map(e => shape(e.getAttribute('src')))),
    links: uniq([...document.querySelectorAll('a[href]')].map(e => e.getAttribute('href'))
      .filter(h => h && !h.startsWith('#') && !h.startsWith('javascript:')).map(shape)),
    media: ['video', 'embed', 'object', 'audio'].map(t => [t, document.querySelectorAll(t).length])
      .filter(x => x[1] > 0),
    images: uniq([...document.querySelectorAll('img')].filter(i => i.getClientRects().length &&
      i.naturalWidth >= 300 && i.naturalHeight >= 200)
      .map(i => (shape(i.currentSrc || i.src) || '?') + ' (' + i.naturalWidth + 'x' + i.naturalHeight + ')')),
    clickable: uniq(clickable),
    body_chars: (document.body ? document.body.innerText : '').length,
    selectors: {},
  };
}
"""

EXTERNAL_FILE = re.compile(r"(drive\.google\.com|docs\.google\.com|onedrive|sharepoint|dropbox|"
                           r"\.(pdf|docx?|pptx?|xlsx?)(?:$|/))", re.I)


def classify(signals: dict) -> list[str]:
    """Pure function: map observed page content to what the collector can do."""
    verdicts = []
    frames = signals.get("iframes", [])
    if any(f.startswith("drive.google.com/file/d/") for f in frames):
        verdicts.append("DRIVE_IFRAME: collector can import it (PDF; DOCX/PPTX need --include-office)")
    if any(re.match(r"(www\.)?(youtube\.com|youtube-nocookie\.com)/embed/", f) for f in frames):
        verdicts.append("YOUTUBE_IFRAME: needs --include-html (saved as a video reference)")
    other_frames = [f for f in frames if not f.startswith(("drive.google.com/file/d/", "www.youtube", "youtube"))]
    if other_frames:
        verdicts.append(f"OTHER_IFRAME (not supported): {', '.join(other_frames[:3])}")
    file_links = [l for l in signals.get("links", []) if EXTERNAL_FILE.search(l)]
    portal_links = [l for l in file_links if l.startswith("portal.tnut.edu.vn/api/fileManager/file/")]
    other_links = [l for l in file_links if l not in portal_links]
    if portal_links:
        verdicts.append(f"PORTAL_FILE_LINK: supported (downloaded + imported): {', '.join(portal_links[:3])}")
    if other_links:
        verdicts.append(f"LINK_ATTACHMENT (Drive /view links are supported, other hosts are NOT): {', '.join(other_links[:4])}")
    big_images = signals.get("images", [])
    if big_images:
        ok = [i for i in big_images if i.startswith("portal.tnut.edu.vn/api/fileManager/")
              or re.match(r"data:image/(png|jpeg|jpg|webp) ", i)]
        if ok:
            verdicts.append(f"IMAGE_ARTICLE: supported when the article has little text (image -> PDF -> OCR): {', '.join(ok[:3])}")
        else:
            verdicts.append(f"IMAGE_OTHER_HOST (NOT imported, host/path not allowed): {', '.join(big_images[:3])}")
    view = signals.get("collector")
    if view:
        from services import portal_attachments as pa
        media = view["media"]
        choice = pa.choose_source(media)
        counts = (f"files={len(media['files'])} drive={len(media['drive_ids'])} "
                  f"images={len(media['images'])} text_chars={media['text_chars']} "
                  f"found_by={media.get('strategy') or '-'}")
        if choice:
            verdicts.append(f"COLLECTOR_WOULD_IMPORT via {choice[0]} ({counts})")
        elif media["images"]:
            verdicts.append(f"COLLECTOR_WOULD_NOT_USE_IMAGES: article text is {media['text_chars']} chars "
                            f"(limit {pa.MAX_TEXT_FOR_IMAGE_ARTICLE}) so it is treated as an HTML article ({counts})")
        else:
            verdicts.append(f"COLLECTOR_VIEW: nothing importable in the article region ({counts})")
    elif signals.get("collector_checked"):
        verdicts.append("COLLECTOR_VIEW: article title element not found or no file/image inside the article region")
    if signals.get("clickable") and not any(v.startswith(("PORTAL_FILE_LINK", "DRIVE_IFRAME")) for v in verdicts):
        verdicts.append(f"CLICK_TO_REVEAL? buttons/links: {', '.join(signals['clickable'][:4])}")
    article = max(signals.get("selectors", {}).values(), default=0)
    if article >= 120:
        verdicts.append(f"HTML_TEXT: ~{article} chars of article text; needs --include-html")
    if not verdicts:
        verdicts.append("NOTHING_USABLE: no iframe, file link or substantial article text found")
    return verdicts


TITLE_CANDIDATES_JS = r"""
() => {
  const clean = v => String(v || '').replace(/\s+/g, ' ').trim();
  const out = [];
  const add = t => { t = clean(t); if (t.length >= 12 && t.length <= 255 && !out.includes(t)) out.push(t); };
  for (const el of document.querySelectorAll('h1,h2,h3,h4,h5,[class*="tieude"],[class*="title"],[class*="tit"]')) {
    if (!el.getClientRects().length || el.closest('nav,header,footer,aside,[role="navigation"]')) continue;
    add(el.innerText);
  }
  add(document.title);
  for (const part of document.title.split(/\s[|\-–—]\s/)) add(part);
  return out.slice(0, 14);
}
"""

# Read-only DOM trace: where are the large images and what surrounds them?
DEBUG_DOM_JS = r"""
() => {
  const clean = v => String(v || '').replace(/\s+/g, ' ').trim();
  const BAD = 'nav,header,footer,aside,[role="navigation"],[class*="lienquan"],[class*="lien-quan"],[class*="related"],[class*="sidebar"]';
  const label = el => el.tagName.toLowerCase() +
    (el.className && typeof el.className === 'string' ? '.' + el.className.trim().split(/\s+/).slice(0, 2).join('.').slice(0, 40) : '') +
    '[text=' + clean(el.innerText).length + (el.matches(BAD) ? ',BAD' : '') + ']';
  return [...document.querySelectorAll('img')]
    .filter(i => i.getClientRects().length && i.naturalWidth >= 300 && i.naturalHeight >= 200).slice(0, 4)
    .map(img => {
      const chain = [];
      let node = img.parentElement;
      for (let d = 0; node && d < 14 && node !== document.documentElement; d++, node = node.parentElement) chain.push(label(node));
      return {size: img.naturalWidth + 'x' + img.naturalHeight, chain};
    });
}
"""


def collector_view(page, title: str | None = None) -> dict | None:
    """Run the collector's own page script; --title emulates the title taken from the list page."""
    from services import portal_attachments as pa

    titles = [title] if title else page.evaluate(TITLE_CANDIDATES_JS)
    for candidate in titles:
        raw = page.evaluate(pa.MEDIA_JS, candidate)
        if raw.get("found"):
            return {"title": candidate[:80], "media": pa.select_media(raw)}
    return None


def diagnose(page, url: str, wait_ms: int = 15000, title: str | None = None) -> dict:
    from playwright.sync_api import TimeoutError as PWTimeout

    page.goto(url, wait_until="domcontentloaded", timeout=45000)
    try:  # same wait the collector uses, but longer: shows whether 12 s was too short
        page.locator("iframe[src*='drive.google.com/file/d/']").first.wait_for(state="attached", timeout=wait_ms)
    except PWTimeout:
        page.wait_for_timeout(3000)
    signals = page.evaluate(SIGNALS_JS)
    signals["collector"] = collector_view(page, title)
    signals["collector_checked"] = True
    try:
        from services.portal_formats import ARTICLE_SELECTORS
    except Exception:  # noqa: BLE001 - tool must still work without the full venv
        ARTICLE_SELECTORS = ()
    for selector in ARTICLE_SELECTORS:
        node = page.locator(selector).first
        if node.count():
            signals["selectors"][selector] = len(node.inner_text(timeout=5000))
    return signals


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--url")
    parser.add_argument("--from-log", help="Text file containing 'SKIP no supported public Drive attachment: URL' lines")
    parser.add_argument("--limit", type=int, default=6)
    parser.add_argument("--channel", default="msedge", help="Browser channel (default msedge, same as the collector); 'chromium' = bundled")
    parser.add_argument("--title", help="Exact article title as shown in the Portal list (what the collector searches for)")
    parser.add_argument("--debug-dom", action="store_true", help="Print the ancestors of the large images (to see why the article region is not found)")
    parser.add_argument("--screenshot-dir", help="Optional folder to save one PNG per article")
    args = parser.parse_args(argv)

    urls: list[str] = []
    if args.url:
        urls.append(args.url)
    if args.from_log:
        text = Path(args.from_log).read_text(encoding="utf-8", errors="replace")
        for line in text.splitlines():
            if "no supported public Drive attachment" in line:
                m = URL_IN_LOG.search(line)
                if m and m.group(0) not in urls:
                    urls.append(m.group(0))
    urls = urls[: max(1, args.limit)]
    if not urls:
        parser.error("give --url or --from-log with SKIP lines")

    sys.path.insert(0, str(BACKEND))
    from services.portal_collector import check_post_url
    from playwright.sync_api import sync_playwright

    with sync_playwright() as pw:
        launch = {} if args.channel == "chromium" else {"channel": args.channel}
        browser = pw.chromium.launch(headless=True, **launch)
        try:
            for number, url in enumerate(urls, 1):
                check_post_url(url)
                page = browser.new_page()
                try:
                    print(f"\n[{number}/{len(urls)}] {url}")
                    signals = diagnose(page, url, title=args.title)
                    print(f"  iframes : {signals['iframes'] or '-'}")
                    print(f"  links   : {signals['links'] or '-'}")
                    print(f"  media   : {signals['media'] or '-'}")
                    print(f"  images  : {signals['images'] or '-'}")
                    print(f"  buttons : {signals['clickable'] or '-'}")
                    print(f"  article text chars by selector: {signals['selectors'] or '-'}  (body {signals['body_chars']})")
                    for verdict in classify(signals):
                        print("  =>", verdict)
                    if args.debug_dom:
                        print("  titles tried :", page.evaluate(TITLE_CANDIDATES_JS)[:6])
                        for trace in page.evaluate(DEBUG_DOM_JS):
                            print(f"  image {trace['size']} ancestors (inner -> outer):")
                            for level in trace["chain"]:
                                print("     ", level)
                    if args.screenshot_dir:
                        out = Path(args.screenshot_dir)
                        out.mkdir(parents=True, exist_ok=True)
                        page.screenshot(path=str(out / f"article_{number}.png"), full_page=True)
                except Exception as exc:  # noqa: BLE001
                    print(f"  ERROR {type(exc).__name__}: {str(exc)[:200]}")
                finally:
                    page.close()
        finally:
            browser.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
