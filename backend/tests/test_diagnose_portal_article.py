import pytest

from tools.diagnose_portal_article import SIGNALS_JS, URL_IN_LOG, classify


def test_classify_variants():
    assert any("DRIVE_IFRAME" in v for v in classify({"iframes": ["drive.google.com/file/d/<id>/preview"]}))
    assert any("YOUTUBE_IFRAME" in v for v in classify({"iframes": ["www.youtube.com/embed/<id>"]}))
    link = classify({"links": ["drive.google.com/file/d/<id>/view"]})
    assert any("LINK_ATTACHMENT" in v for v in link)
    assert any("HTML_TEXT" in v for v in classify({"selectors": {".ql-editor": 900}}))
    assert any("CLICK_TO_REVEAL" in v for v in classify({"clickable": ["Tải file đính kèm"]}))
    assert classify({})[0].startswith("NOTHING_USABLE")


def test_log_url_regex():
    line = "SKIP no supported public Drive attachment: https://portal.tnut.edu.vn/#/home/listbaiviet/tb/page/2/baivietct/-6763839198368511134"
    assert URL_IN_LOG.search(line).group(0).endswith("-6763839198368511134")


def test_signals_script_in_real_browser():
    sync_api = pytest.importorskip("playwright.sync_api")
    html = ("<div><p>Nội dung</p><iframe src='https://drive.google.com/file/d/AAAAAAAAAAAAAAAAAAAAAAAAA/preview?x=secret'></iframe>"
            "<a href='https://docs.google.com/document/d/BBBBBBBBBBBBBBBBBBBBBBBBB/edit'>Tải file</a>"
            "<a href='#/home/x'>menu</a><span>Tải file đính kèm</span></div>")
    with sync_api.sync_playwright() as pw:
        try:
            browser = pw.chromium.launch()
        except Exception:
            pytest.skip("no browser")
        page = browser.new_page()
        page.set_content(html)
        signals = page.evaluate(SIGNALS_JS)
        browser.close()
    assert signals["iframes"] == ["drive.google.com/file/d/<id>/preview"]     # query string never exposed
    assert signals["links"] == ["docs.google.com/document/d/<id>/edit"]
    assert signals["clickable"]


def test_classify_portal_file_link_and_image_article():
    link = classify({"links": ["portal.tnut.edu.vn/api/fileManager/file/2024/2026/09/TB.pdf"]})
    assert any(v.startswith("PORTAL_FILE_LINK") for v in link)
    image = classify({"images": ["portal.tnut.edu.vn/api/fileManager/file/2026/<id>.jpg (1200x1600)"]})
    assert any(v.startswith("IMAGE_ARTICLE") for v in image)
    other = classify({"images": ["cdn.example.com/a.jpg (1200x1600)"]})
    assert any(v.startswith("IMAGE_OTHER_HOST") for v in other)


def test_data_uri_images_are_reported_as_supported_with_their_mime():
    verdicts = classify({"images": ["data:image/jpeg (745x1200)", "data:image/png (1000x944)"]})
    assert any(v.startswith("IMAGE_ARTICLE") for v in verdicts)
    assert not any(v.startswith("IMAGE_OTHER_HOST") for v in verdicts)
    assert any(v.startswith("IMAGE_OTHER_HOST") for v in classify({"images": ["data:image/svg+xml (800x600)"]}))


def test_collector_view_verdicts():
    from services import portal_attachments as pa
    img = {"images": [{"src": "data:image/png;base64,AAAA", "w": 745, "h": 1200}]}
    short = classify({"collector": {"title": "t", "media": pa.select_media({**img, "text_chars": 20})}, "collector_checked": True})
    long_ = classify({"collector": {"title": "t", "media": pa.select_media({**img, "text_chars": 900})}, "collector_checked": True})
    none = classify({"collector": None, "collector_checked": True})
    assert any(v.startswith("COLLECTOR_WOULD_IMPORT via image") for v in short)
    assert any(v.startswith("COLLECTOR_WOULD_NOT_USE_IMAGES") for v in long_)
    assert any(v.startswith("COLLECTOR_VIEW") for v in none)


def test_collector_view_in_a_real_browser():
    sync_api = pytest.importorskip("playwright.sync_api")
    import base64, io
    from PIL import Image
    from tools.diagnose_portal_article import collector_view
    buf = io.BytesIO(); Image.new("RGB", (745, 1200), "white").save(buf, "PNG")
    uri = "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode()
    html = ("<nav><h2>Menu chính của cổng thông tin</h2></nav><div><h2>Quyết định về việc ban hành quy chế đào tạo</h2>"
            f"<img src='{uri}'></div>")
    with sync_api.sync_playwright() as pw:
        try:
            browser = pw.chromium.launch()
        except Exception:
            pytest.skip("no browser")
        page = browser.new_page(); page.set_content(html)
        view = collector_view(page)
        browser.close()
    assert view and view["title"].startswith("Quyết định") and len(view["media"]["images"]) == 1
    assert view["media"]["text_chars"] == 0
