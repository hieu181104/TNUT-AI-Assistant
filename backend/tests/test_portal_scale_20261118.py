"""Scan 10+ pages per run: cheap skips, skip cache, limits and time budget."""
import sys
from pathlib import Path
from types import ModuleType, SimpleNamespace

import pytest

from services import portal_ops as ops
from services import portal_skip_cache as cache

URL = "https://portal.tnut.edu.vn/#/home/listbaiviet/tb/page/3/baivietct/-6763839198368511134"
SAME_ARTICLE_OTHER_PAGE = "https://portal.tnut.edu.vn/#/home/listbaiviet/tb/page/1/baivietct/-6763839198368511134"


# ---------- limits -----------------------------------------------------------
def test_ten_plus_pages_and_five_to_ten_imports_are_accepted():
    a = ops.parse_args(["--sync", "--import-new", "--list-pages", "12", "--max-posts", "150",
                        "--max-imports", "8", "--include-html", "--include-office"])
    assert (a.list_pages, a.max_posts, a.max_imports) == (12, 150, 8)


def test_full_crawl_is_still_rejected():
    with pytest.raises(SystemExit):
        ops.parse_args(["--sync", "--list-pages", "33"])
    with pytest.raises(SystemExit):
        ops.parse_args(["--sync", "--max-posts", "400"])


def test_worker_five_jobs_per_run_is_accepted():
    a = ops.parse_args(["--worker", "--max-jobs", "5", "--max-worker-seconds", "3600"])
    assert a.max_jobs == 5


def test_ops_forwards_time_budget_and_cache_flag():
    seen = {}
    fake = SimpleNamespace(parse_args=lambda argv: seen.setdefault("argv", argv) and SimpleNamespace(),
                           run_cycle=lambda args: {})
    old = sys.modules.get("services.portal_auto_sync")
    sys.modules["services.portal_auto_sync"] = fake
    try:
        ops.run_sync(ops.parse_args(["--sync", "--import-new", "--max-minutes", "90", "--ignore-skip-cache"]))
    finally:
        if old is not None:
            sys.modules["services.portal_auto_sync"] = old
        else:
            del sys.modules["services.portal_auto_sync"]
    argv = seen["argv"]
    assert argv[argv.index("--max-minutes") + 1] == "90" and "--ignore-skip-cache" in argv


# ---------- skip cache -------------------------------------------------------
def test_cache_is_keyed_by_article_not_page_number(tmp_path):
    f = tmp_path / "c.json"
    cache.remember_unusable(URL, "no_drive_attachment", ["pdf"], path=f)
    assert cache.known_unusable(SAME_ARTICLE_OTHER_PAGE, ["pdf"], path=f) == "no_drive_attachment"


def test_cache_does_not_hide_articles_when_new_capabilities_are_enabled(tmp_path):
    f = tmp_path / "c.json"
    cache.remember_unusable(URL, "no_drive_attachment", ["pdf"], path=f)       # checked with flags OFF
    assert cache.known_unusable(URL, ["pdf", "html", "office"], path=f) is None  # flags ON -> re-check
    cache.remember_unusable(URL, "no_html_or_video", ["pdf", "html", "office"], path=f)
    assert cache.known_unusable(URL, ["pdf", "html"], path=f) == "no_html_or_video"


def test_cache_entries_expire(tmp_path, monkeypatch):
    f = tmp_path / "c.json"
    cache.remember_unusable(URL, "x", ["pdf"], path=f, now=1_000_000)
    assert cache.known_unusable(URL, ["pdf"], path=f, now=1_000_000 + 13 * 86400) == "x"
    assert cache.known_unusable(URL, ["pdf"], path=f, now=1_000_000 + 15 * 86400) is None
    monkeypatch.setenv("PORTAL_SKIP_CACHE_DAYS", "0")
    assert cache.known_unusable(URL, ["pdf"], path=f, now=1_000_000) is None   # 0 = cache disabled


def test_corrupt_cache_file_is_ignored(tmp_path):
    f = tmp_path / "c.json"
    f.write_text("{not json", encoding="utf-8")
    assert cache.known_unusable(URL, ["pdf"], path=f) is None
    cache.remember_unusable(URL, "x", ["pdf"], path=f)
    assert cache.known_unusable(URL, ["pdf"], path=f) == "x"


# ---------- sync_candidate wiring -------------------------------------------
@pytest.fixture
def sync(monkeypatch, tmp_path):
    """portal_auto_sync.sync_candidate with DB/browser/network replaced by fakes."""
    from services import portal_auto_sync as pas

    calls = {"inspect": 0}
    store = ModuleType("services.portal_version_store")
    store.read_latest = lambda url: None
    store.mark_seen = lambda url: None
    store.save_pdf_version = store.version_decision = lambda *a, **k: None
    collector = ModuleType("services.portal_collector")
    collector.STAGING = tmp_path
    collector.download_public_pdf = lambda *a, **k: None
    formats = ModuleType("services.portal_formats")
    formats.inspect_public_html = lambda browser, candidate: None
    formats.inspect_public_video_reference = lambda browser, candidate: None
    monkeypatch.setitem(sys.modules, "services.portal_formats", formats)
    nonpdf = ModuleType("services.portal_nonpdf")
    nonpdf.save_extra = lambda **k: (None, "queued")
    monkeypatch.setitem(sys.modules, "services.portal_nonpdf", nonpdf)
    monkeypatch.setitem(sys.modules, "services.portal_version_store", store)
    monkeypatch.setitem(sys.modules, "services.portal_collector", collector)
    monkeypatch.setattr(cache, "CACHE_FILE", tmp_path / "cache.json")
    monkeypatch.setattr(pas, "portal_existing_document", lambda url: None)

    from services import portal_attachments
    monkeypatch.setattr(portal_attachments, "inspect_article_media",
                        lambda browser, candidate: portal_attachments.select_media({}))

    def fake_inspect(browser, candidate):
        calls["inspect"] += 1
        return None                      # article has no Drive iframe
    monkeypatch.setattr(pas, "inspect_drive_id", fake_inspect)
    return pas, calls


def cand(pas):
    return pas.Candidate("Thông báo thử nghiệm dài đủ", URL, "tb")


def test_already_imported_html_article_is_skipped_without_opening_browser(sync, monkeypatch):
    pas, calls = sync
    monkeypatch.setattr(pas, "portal_existing_document", lambda url: ("doc-1", "storage/x.txt", "t"))
    assert pas.sync_candidate(None, cand(pas), check_updates=False, include_html=True, include_office=True) == "existing"
    assert calls["inspect"] == 0


def test_include_office_no_longer_redownloads_known_pdfs(sync, monkeypatch):
    pas, calls = sync
    store = sys.modules["services.portal_version_store"]
    store.read_latest = lambda url: SimpleNamespace(storage_path="storage/documents/a.pdf", document_id="d", sha256="s")
    monkeypatch.setattr(pas, "resolve_stored_pdf", lambda p: Path("a.pdf"))
    assert pas.sync_candidate(None, cand(pas), check_updates=False, include_office=True) == "existing"
    assert calls["inspect"] == 0


def test_unusable_article_is_inspected_once_then_cached(sync):
    pas, calls = sync
    assert pas.sync_candidate(None, cand(pas), check_updates=False) == "not_pdf"
    assert pas.sync_candidate(None, cand(pas), check_updates=False) == "cached_skip"
    assert calls["inspect"] == 1
    # enabling new capabilities re-inspects exactly once more
    assert pas.sync_candidate(None, cand(pas), check_updates=False, include_html=True) == "not_html"
    assert calls["inspect"] == 2
    assert pas.sync_candidate(None, cand(pas), check_updates=False, include_html=True) == "cached_skip"


def test_ignore_skip_cache_forces_a_recheck(sync):
    pas, calls = sync
    pas.sync_candidate(None, cand(pas), check_updates=False)
    pas.sync_candidate(None, cand(pas), check_updates=False, use_skip_cache=False)
    assert calls["inspect"] == 2
