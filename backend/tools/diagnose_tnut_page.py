"""Read-only: show what the quick collector sees on a (JavaScript) TNUT page.

    python -m tools.diagnose_tnut_page --url https://admission.tnut.edu.vn/nganh
    python -m tools.diagnose_tnut_page --url https://admission.tnut.edu.vn/ --save page.txt

Prints title, how many text lines were read, the links found (grouped), and how many
tab / clickable items exist. It never writes to the database.
"""
from __future__ import annotations

import argparse
import sys
from collections import Counter
from pathlib import Path
from urllib.parse import urlsplit

BACKEND = Path(__file__).resolve().parents[1]


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--url", required=True)
    parser.add_argument("--channel", default="msedge")
    parser.add_argument("--settle-ms", type=int, default=2500)
    parser.add_argument("--save", help="write the full extracted text to this file")
    parser.add_argument("--lines", type=int, default=25, help="how many text lines to print")
    args = parser.parse_args(argv)

    sys.path.insert(0, str(BACKEND))
    from services import tnut_web_quick as q
    from services.tnut_web_ingest import check_article_url
    from playwright.sync_api import sync_playwright

    check_article_url(args.url, q.source_for(args.url))
    with sync_playwright() as pw:
        launch = {} if args.channel == "chromium" else {"channel": args.channel}
        browser = pw.chromium.launch(headless=True, **launch)
        try:
            page = browser.new_page()
            data = q.render_page(page, args.url, args.settle_ms)
            lines = q.clean_lines(data["lines"])
            print(f"title      : {data['title']!r}   <title>: {data['doc_title']!r}")
            print(f"text lines : {len(lines)}   chars: {sum(len(x) for x in lines)}")
            for line in lines[: args.lines]:
                print("   |", line[:110])
            groups = Counter()
            samples: dict[str, list[str]] = {}
            for href, text in data["links"]:
                parts = urlsplit(href)
                key = f"{parts.hostname}{'/' + parts.path.strip('/').split('/')[0] if parts.path.strip('/') else '/'}"
                groups[key] += 1
                samples.setdefault(key, []).append(f"{parts.path or '/'}{'#' + parts.fragment if parts.fragment else ''} [{text[:40]}]")
            print("links by section:")
            for key, count in groups.most_common(15):
                print(f"   {count:>3}  {key}   e.g. {samples[key][:2]}")
            print("tab-like elements :", page.locator(q.TAB_SELECTOR).count())
            for name, selector in (("buttons", "main button, button"), ("[role=button]", "[role='button']"),
                                   ("[onclick]", "[onclick]"), ("cards", "[class*='card']"),
                                   ("list items with class", "li[class]")):
                print(f"{name:<18}:", page.locator(selector).count())
            print("major links (/nganh/<slug>):",
                  sorted({urlsplit(h).path for h, _ in data["links"] if q.ADMISSION_MAJOR.match(urlsplit(h).path or "")})[:10] or "none")
            if args.save:
                Path(args.save).write_text("\n".join(lines), encoding="utf-8")
                print("saved text to", args.save)
        finally:
            browser.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
