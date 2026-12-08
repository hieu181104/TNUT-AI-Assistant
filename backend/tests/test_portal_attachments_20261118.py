"""Linked Portal files + image-only articles (image -> PDF -> existing OCR pipeline)."""
import base64
import io
import sys
from pathlib import Path
from types import ModuleType, SimpleNamespace
from zipfile import ZipFile

import pytest
from PIL import Image, ImageDraw

from services import portal_attachments as pa
from services import portal_skip_cache as cache

PDF_URL = "https://portal.tnut.edu.vn/api/fileManager/file/2024/2026/09/TB_CongBoDanhMucNenTangHocSo_04092026.pdf"
IMG_URL = "https://portal.tnut.edu.vn/api/fileManager/file/2026/09/quyet_dinh.jpg"


def jpeg(w=900, h=1200, text="QUYET DINH"):
    image = Image.new("RGB", (w, h), "white")
    ImageDraw.Draw(image).text((40, 40), text, fill="black")
    buf = io.BytesIO()
    image.save(buf, "JPEG")
    return buf.getvalue()


class FakeResponse:
    def __init__(self, status=200, body=b"", headers=None):
        self.status_code, self.body, self.headers = status, body, headers or {}

    def __enter__(self): return self
    def __exit__(self, *a): return False
    def iter_content(self, chunk_size): yield self.body


class FakeSession:
    def __init__(self, *responses):
        self.responses, self.urls, self.headers = list(responses), [], {}

    def get(self, url, **kwargs):
        assert kwargs.get("allow_redirects") is False
        self.urls.append(url)
        return self.responses.pop(0)

    def close(self): pass


# ---------------------------------------------------------------- URL policy
@pytest.mark.parametrize("url", [
    PDF_URL,
    "https://portal.tnut.edu.vn/api/fileManager/file/2026/09/B%C3%A1o_c%C3%A1o.DOCX",
])
def test_portal_file_urls_accepted(url):
    assert pa.check_portal_file_url(url) == url


@pytest.mark.parametrize("url", [
    "http://portal.tnut.edu.vn/api/fileManager/file/a.pdf",                 # not https
    "https://portal.tnut.edu.vn.evil.com/api/fileManager/file/a.pdf",      # look-alike host
    "https://evil.com/api/fileManager/file/a.pdf",
    "https://user:pw@portal.tnut.edu.vn/api/fileManager/file/a.pdf",
    "https://portal.tnut.edu.vn:8443/api/fileManager/file/a.pdf",
    "https://portal.tnut.edu.vn/api/fileManager/file/a.pdf?token=1",        # query string
    "https://portal.tnut.edu.vn/api/fileManager/file/../../admin/a.pdf",    # traversal
    "https://portal.tnut.edu.vn/api/fileManager/file//a.pdf",
    "https://portal.tnut.edu.vn/api/other/a.pdf",
    "https://portal.tnut.edu.vn/api/fileManager/file/a.exe",
    "https://portal.tnut.edu.vn/api/fileManager/file/a.pdf#frag",
])
def test_portal_file_urls_rejected(url):
    with pytest.raises(ValueError):
        pa.check_portal_file_url(url)


def test_drive_link_ids():
    assert pa.drive_id_from_link("https://drive.google.com/file/d/AbC_123-xyz/view?usp=sharing") == "AbC_123-xyz"
    assert pa.drive_id_from_link("https://drive.google.com/file/d/AbC/preview") == "AbC"
    assert pa.drive_id_from_link("https://drive.google.com.evil.com/file/d/AbC/view") is None
    assert pa.drive_id_from_link("https://drive.google.com/drive/folders/AbC") is None


def test_select_media_filters_icons_other_hosts_and_unrelated_links():
    raw = {"links": [{"href": PDF_URL}, {"href": "https://portal.tnut.edu.vn/#/home"},
                     {"href": "https://drive.google.com/file/d/ZZZ/view"}],
           "images": [{"src": IMG_URL, "w": 1200, "h": 1600},
                      {"src": "https://portal.tnut.edu.vn/assets/logo.png", "w": 64, "h": 64},
                      {"src": "https://evil.com/x.jpg", "w": 1200, "h": 1600}],
           "text_chars": 12}
    media = pa.select_media(raw)
    assert media["files"] == [PDF_URL] and media["drive_ids"] == ["ZZZ"]
    assert media["images"] == [IMG_URL]
    assert media["rejected_images"] == ["evil.com/x.jpg (1200x1600)"]


def test_pdf_preferred_over_other_linked_files():
    docx = "https://portal.tnut.edu.vn/api/fileManager/file/2026/a.docx"
    assert pa.select_media({"links": [{"href": docx}, {"href": PDF_URL}]})["files"][0] == PDF_URL


# ---------------------------------------------------------------- downloads
def test_download_portal_file_classifies_by_content(tmp_path, monkeypatch):
    formats = ModuleType("services.portal_formats")
    formats.classify_attachment = lambda path: "docx"
    monkeypatch.setitem(sys.modules, "services.portal_formats", formats)
    body = b"PK\x03\x04" + b"x" * 40
    kind, size, digest = pa.download_portal_file(
        "https://portal.tnut.edu.vn/api/fileManager/file/a.docx", tmp_path / "f.bin",
        session=FakeSession(FakeResponse(200, body)))
    assert (kind, size) == ("docx", len(body)) and len(digest) == 64


def test_redirect_to_another_host_is_refused(tmp_path):
    session = FakeSession(FakeResponse(302, headers={"Location": "https://evil.com/a.pdf"}))
    with pytest.raises(ValueError):
        pa.download_portal_file(PDF_URL, tmp_path / "f.bin", session=session)
    assert session.urls == [PDF_URL] and not (tmp_path / "f.bin").exists()


def test_http_error_and_oversize_are_refused(tmp_path):
    with pytest.raises(ValueError):
        pa.download_portal_file(PDF_URL, tmp_path / "f", session=FakeSession(FakeResponse(404)))
    with pytest.raises(ValueError):
        pa.download_portal_file(PDF_URL, tmp_path / "f", session=FakeSession(
            FakeResponse(200, b"x", {"Content-Length": str(pa.MAX_FILE_BYTES + 1)})))


def test_fetch_image_from_portal_and_data_uri():
    blob = jpeg()
    assert pa.fetch_image(IMG_URL, session=FakeSession(FakeResponse(200, blob))) == blob
    uri = "data:image/jpeg;base64," + base64.b64encode(blob).decode()
    assert pa.fetch_image(uri) == blob
    with pytest.raises(ValueError):
        pa.fetch_image("https://evil.com/a.jpg", session=FakeSession(FakeResponse(200, blob)))


# ---------------------------------------------------------------- image -> PDF
def test_images_to_pdf_is_deterministic_and_multi_page(tmp_path):
    import time
    blob = jpeg()
    first = pa.images_to_pdf([blob, blob], tmp_path / "a.pdf")
    time.sleep(1.1)                                    # timestamps must not leak into the file
    second = pa.images_to_pdf([blob, blob], tmp_path / "b.pdf")
    assert first == second
    data = (tmp_path / "a.pdf").read_bytes()
    assert data.startswith(b"%PDF-") and data.count(b"/Type /Page\n") == 2


def test_transparent_png_is_flattened_on_white(tmp_path):
    rgba = Image.new("RGBA", (800, 600), (0, 0, 0, 0))
    buf = io.BytesIO(); rgba.save(buf, "PNG")
    pa.images_to_pdf([buf.getvalue()], tmp_path / "t.pdf")
    assert (tmp_path / "t.pdf").stat().st_size > 100


@pytest.mark.parametrize("blobs", [[], [b"not an image"], [jpeg()] * (pa.MAX_IMAGES + 1)])
def test_images_to_pdf_rejects_bad_input(tmp_path, blobs):
    with pytest.raises(Exception):
        pa.images_to_pdf(blobs, tmp_path / "x.pdf")


def test_gif_is_rejected(tmp_path):
    buf = io.BytesIO(); Image.new("RGB", (800, 600)).save(buf, "GIF")
    with pytest.raises(ValueError):
        pa.images_to_pdf([buf.getvalue()], tmp_path / "x.pdf")


# ---------------------------------------------------------------- the real page script
def test_media_script_ignores_sidebar_and_small_images():
    sync_api = pytest.importorskip("playwright.sync_api")
    big = Image.new("RGB", (700, 500), "white")
    buf = io.BytesIO(); big.save(buf, "PNG")
    uri = "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode()
    title = "Thông báo công bố danh mục nền tảng học liệu số"
    html = f"""
    <nav><a href="{PDF_URL.replace('TB_Cong', 'NAV_')}">menu file</a></nav>
    <div class="post"><div class="head"><div class="tieude">{title}</div><a href="#/home">Quay lại</a></div>
      <div class="body"><p>Xem chi tiết thông báo: <a href="{PDF_URL}">TB_CongBo.pdf</a></p>
      <img src="{uri}">
      <img src="data:image/png;base64,iVBORw0KGgo=" width="20" height="20"></div>
    </div>
    <aside class="lienquan"><a href="https://portal.tnut.edu.vn/api/fileManager/file/x/other.pdf">khác</a>
      <img src="{uri}"></aside>"""
    with sync_api.sync_playwright() as pw:
        try:
            browser = pw.chromium.launch()
        except Exception:
            pytest.skip("no browser")
        page = browser.new_page()
        page.set_content(html)
        raw = page.evaluate(pa.MEDIA_JS, title)
        empty = page.evaluate(pa.MEDIA_JS, "Một tiêu đề không tồn tại trên trang")
        browser.close()
    media = pa.select_media(raw)
    assert media["files"] == [PDF_URL]                     # nav + sidebar files ignored
    assert len(media["images"]) == 1 and media["images"][0].startswith("data:image/png")
    assert 20 < raw["text_chars"] < 120
    assert empty["found"] is False


def _eval_media(html, title):
    sync_api = pytest.importorskip("playwright.sync_api")
    with sync_api.sync_playwright() as pw:
        try:
            browser = pw.chromium.launch()
        except Exception:
            pytest.skip("no browser")
        page = browser.new_page()
        page.set_content(html)
        raw = page.evaluate(pa.MEDIA_JS, title)
        browser.close()
    return raw


def _data_uri(w=745, h=1200):
    buf = io.BytesIO(); Image.new("RGB", (w, h), "white").save(buf, "PNG")
    return "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode()


TITLE = "Quyết định về việc công nhận sinh viên tốt nghiệp đợt tháng 10 năm 2026"


def test_media_script_real_portal_layout_main_sidebar_open():
    """Real DOM (from --debug-dom): everything sits in <main class="right-content sidebar-open">."""
    uri = _data_uri()
    related = "<ul>" + "".join(f"<li><a href='#/home/x/{i}'>Bài viết khác số {i} " + "chữ " * 20 + "</a></li>"
                               for i in range(6)) + "</ul>"
    html = f"""<app-root><div class="layout-container"><div class="main-content">
      <main class="right-content sidebar-open"><app-tinbaiviet-chitiet><div class="card shadow">
      <div class="card-body px-3"><div class="container-fluid"><h3>{TITLE}</h3><span>18/11/2026</span>
      <div class="ck-content content-preview"><figure class="image"><img src="{uri}"></figure></div></div>
      {related}</div></div></app-tinbaiviet-chitiet></main></div></div></app-root>"""
    raw = _eval_media(html, TITLE)
    assert raw["found"] and raw["strategy"] == "title"
    media = pa.select_media(raw)
    assert len(media["images"]) == 1 and media["text_chars"] < pa.MAX_TEXT_FOR_IMAGE_ARTICLE
    assert pa.choose_source(media)[0] == "image"


def test_media_script_real_portal_layout_file_link():
    link = ('<p><a href="' + PDF_URL + '">Xem chi tiết Thông báo &gt;&gt;&gt;</a></p>')
    html = f"""<main class="right-content sidebar-open"><div class="card-body"><div class="container-fluid">
      <h3>{TITLE}</h3><div class="ck-content">{link}</div></div>
      <ul><li><a href="#/home/x/1">Bài viết liên quan khác</a></li></ul></div></main>"""
    for title in (TITLE, TITLE[:45] + "…"):                 # exact and shortened list title
        media = pa.select_media(_eval_media(html, title))
        assert media["files"] == [PDF_URL]
        assert pa.choose_source(media)[0] == "portal_file"


def test_media_script_deeply_nested_media_is_found_from_the_title():
    uri = _data_uri()
    deep = f"<div>{'<div>' * 14}<img src='{uri}'>{'</div>' * 14}</div>"
    html = f"<div><div><h3>{TITLE}</h3></div>{deep}</div>"
    raw = _eval_media(html, TITLE)
    assert raw["found"] and raw["strategy"] == "title"
    assert pa.choose_source(pa.select_media(raw))[0] == "image"


def test_media_script_image_strategy_with_truncated_list_title():
    uri = _data_uri()
    html = f"<div><h2>{TITLE}</h2><div><div><div><img src='{uri}'></div></div></div></div>"
    raw = _eval_media(html, TITLE[:50] + "…")          # list page shows a shortened title
    assert raw["found"]
    assert len(pa.select_media(raw)["images"]) == 1


def test_media_script_image_strategy_ignores_sidebar_images_and_keeps_prose_out():
    uri = _data_uri()
    prose = "Nội dung thông báo dài. " * 30
    html = f"""<div class="wrap"><h3>{TITLE}</h3><p>{prose}</p><img src="{uri}"></div>
      <aside class="lienquan"><img src="{uri}"></aside>"""
    raw = _eval_media(html, TITLE)
    media = pa.select_media(raw)
    assert len(media["images"]) == 1                    # the aside copy is not counted
    assert media["text_chars"] >= pa.MAX_TEXT_FOR_IMAGE_ARTICLE
    assert pa.choose_source(media) is None              # long prose => HTML article path


def test_media_script_never_matches_images_when_title_is_absent():
    uri = _data_uri()
    raw = _eval_media(f"<div><h3>Tiêu đề hoàn toàn khác</h3><img src='{uri}'></div>", TITLE)
    assert raw["found"] is False and not pa.select_media(raw)["images"]


# ---------------------------------------------------------------- sync_candidate wiring
@pytest.fixture
def sync(monkeypatch, tmp_path):
    from services import portal_auto_sync as pas

    store = ModuleType("services.portal_version_store")
    store.read_latest = lambda url: None
    store.mark_seen = lambda url: None
    store.version_decision = lambda *a, **k: None
    saved = {}

    def save_pdf_version(**kwargs):
        saved.update(kwargs)
        saved["bytes"] = kwargs["staged_pdf"].read_bytes()
        return "doc-1", "queued"
    store.save_pdf_version = save_pdf_version
    collector = ModuleType("services.portal_collector")
    collector.STAGING = tmp_path
    collector.download_public_pdf = lambda *a, **k: (_ for _ in ()).throw(AssertionError("Drive PDF not expected"))
    nonpdf = ModuleType("services.portal_nonpdf")
    extras = []
    nonpdf.save_extra = lambda **k: (extras.append(k) or ("doc-x", "queued"))
    formats = ModuleType("services.portal_formats")
    formats.inspect_public_html = lambda b, c: None
    formats.inspect_public_video_reference = lambda b, c: None
    for name, module in (("services.portal_version_store", store), ("services.portal_collector", collector),
                         ("services.portal_nonpdf", nonpdf), ("services.portal_formats", formats)):
        monkeypatch.setitem(sys.modules, name, module)
    monkeypatch.setattr(cache, "CACHE_FILE", tmp_path / "cache.json")
    monkeypatch.setattr(pas, "portal_existing_document", lambda url: None)
    monkeypatch.setattr(pas, "find_duplicate_content", lambda digest, size: None)
    monkeypatch.setattr(pas, "inspect_drive_id", lambda browser, candidate: None)
    return pas, saved, extras


def candidate(pas):
    return pas.Candidate("Thông báo công bố danh mục nền tảng học liệu số",
                         "https://portal.tnut.edu.vn/#/home/listbaiviet/tb/page/2/baivietct/-7977197546092273786", "tb")


def test_linked_portal_pdf_is_downloaded_and_imported(sync, monkeypatch, capsys):
    pas, saved, _ = sync
    monkeypatch.setattr(pa, "inspect_article_media", lambda b, c: pa.select_media(
        {"links": [{"href": PDF_URL}], "text_chars": 40}))

    def fake_download(url, target, session=None):
        assert url == PDF_URL
        target.write_bytes(b"%PDF-1.4 fake")
        return "pdf", 13, "a" * 64
    monkeypatch.setattr(pa, "download_portal_file", fake_download)
    assert pas.sync_candidate(None, candidate(pas), check_updates=False) == "queued"
    assert saved["digest"] == "a" * 64 and saved["bytes"] == b"%PDF-1.4 fake"
    assert "[portal_file]" in capsys.readouterr().out


def test_image_only_article_becomes_pdf_for_ocr(sync, monkeypatch, capsys):
    pas, saved, _ = sync
    blob = jpeg()
    monkeypatch.setattr(pa, "inspect_article_media", lambda b, c: pa.select_media(
        {"images": [{"src": IMG_URL, "w": 1200, "h": 1600}], "text_chars": 0}))
    monkeypatch.setattr(pa, "fetch_image", lambda src, session=None: blob)
    assert pas.sync_candidate(None, candidate(pas), check_updates=False) == "queued"
    assert saved["bytes"].startswith(b"%PDF-")
    assert "[image]" in capsys.readouterr().out


def test_large_image_with_long_text_is_left_to_html_path(sync, monkeypatch):
    pas, saved, _ = sync
    monkeypatch.setattr(pa, "inspect_article_media", lambda b, c: pa.select_media(
        {"images": [{"src": IMG_URL, "w": 1200, "h": 1600}], "text_chars": 2500}))
    assert pas.sync_candidate(None, candidate(pas), check_updates=False) == "not_pdf"
    assert not saved


def test_linked_docx_needs_include_office(sync, monkeypatch):
    pas, _, extras = sync
    docx = "https://portal.tnut.edu.vn/api/fileManager/file/2026/a.docx"
    monkeypatch.setattr(pa, "inspect_article_media", lambda b, c: pa.select_media({"links": [{"href": docx}]}))

    def fake_download(url, target, session=None):
        target.write_bytes(b"PK")
        return "docx", 2, "b" * 64
    monkeypatch.setattr(pa, "download_portal_file", fake_download)
    assert pas.sync_candidate(None, candidate(pas), check_updates=False) == "not_pdf"
    assert pas.sync_candidate(None, candidate(pas), check_updates=False, include_office=True,
                              use_skip_cache=False) == "queued"
    assert extras and extras[0]["kind"] == "docx"


def test_old_cache_entries_do_not_hide_newly_supported_articles(tmp_path):
    f = tmp_path / "c.json"
    url = candidate(SimpleNamespace(Candidate=lambda *a: SimpleNamespace(url=a[1]))).url
    cache.remember_unusable(url, "no_html_or_video", ["pdf", "html", "office"], path=f)   # written by the old version
    new_caps = cache.capabilities(True, True)
    assert "portal_file" in new_caps and "image" in new_caps
    assert cache.known_unusable(url, new_caps, path=f) is None
