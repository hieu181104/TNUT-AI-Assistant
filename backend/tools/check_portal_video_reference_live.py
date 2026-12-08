"""Read-only smoke test for a publicly visible TNUT video-only article.

CMD: python tools\\check_portal_video_reference_live.py
Does NOT write to PostgreSQL, create documents, or run embeddings.
"""
from playwright.sync_api import sync_playwright
from services.portal_auto_sync import Candidate
from services.portal_formats import inspect_public_html, inspect_public_video_reference

TITLE = 'Hướng dẫn đăng ký học trên portal tại TNUT'
URL = 'https://portal.tnut.edu.vn/#/home/listbaiviet/hd/page/1/baivietct/-4641017978014781735'

with sync_playwright() as p:
    browser = p.chromium.launch(channel='msedge', headless=True)
    try:
        cand = Candidate(title=TITLE, url=URL, section='hd')
        article = inspect_public_html(browser, cand)
        if article:
            print('HTML_BODY_DETECTED:',len(article))
            raise AssertionError('Expected video-only article; full prose found. Review extraction before ingest.')
        ref = inspect_public_video_reference(browser,cand)
        if not ref:
            raise AssertionError('No verified video iframe found inside public title-bounded article')
        print('VIDEO_REFERENCE:',ref)
        assert '[VIDEO_REFERENCE_ONLY]' in ref
        assert 'https://www.youtube.com/watch?v=7ujV0yw7OYc' in ref
        assert 'BÀI VIẾT LIÊN QUAN' not in ref
        print('PASS: video-only TNUT article eligible for citation-only ingestion')
    finally:
        browser.close()
