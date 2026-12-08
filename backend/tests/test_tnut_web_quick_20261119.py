"""Quick collector: pure helpers, import flow with fakes, and the real browser path on fake pages."""
import pytest

from services import tnut_web_quick as q
from services.tnut_web_discovery import PageParser
from services.tnut_web_ingest import check_article_url

MAIN = "https://tnut.edu.vn/so-tay-sinh-vien-dz2319.html"


# ---------------------------------------------------------------- URL policy
@pytest.mark.parametrize("url, source", [
    ("https://admission.tnut.edu.vn/", "admission"),
    ("https://admission.tnut.edu.vn/nganh", "admission"),
    ("https://admission.tnut.edu.vn/nganh/cong-nghe-thong-tin", "admission"),
    ("https://admission.tnut.edu.vn/thong-bao/hdnh-k62", "admission"),
    ("https://tnut.edu.vn/so-tay-chu-nhiem-lop-co-van-hoc-tap-dz2320.html", "main"),
    ("https://tnut.edu.vn/gioi-thieu-lp21.html", "main"),
    ("https://tnut.edu.vn/ky-thuat-co-khi-lz43.html", "main"),
    ("https://tnut.edu.vn/tuyen-sinh.html", "main"),
])
def test_curated_urls_are_accepted(url, source):
    assert check_article_url(url, source) == url


@pytest.mark.parametrize("url, source", [
    ("https://admission.tnut.edu.vn/nganh/a/b", "admission"),
    ("https://admission.tnut.edu.vn/admin", "admission"),
    ("https://admission.tnut.edu.vn/tu-van?mode=thi", "admission"),
    ("https://admission.tnut.edu.vn.evil.example/nganh", "admission"),
    ("https://tnut.edu.vn/login.html", "main"),
    ("https://tnut.edu.vn/", "main"),
    ("https://portal.tnut.edu.vn/nganh", "admission"),
])
def test_other_urls_are_still_rejected(url, source):
    with pytest.raises(ValueError):
        check_article_url(url, source)


# ---------------------------------------------------------------- helpers
def test_slugify_and_source():
    assert q.slugify("Công nghệ thông tin (Chất lượng cao)") == "cong-nghe-thong-tin-chat-luong-cao"
    assert q.source_for("https://admission.tnut.edu.vn/") == "admission"
    with pytest.raises(ValueError):
        q.source_for("https://example.com/")


def test_title_falls_back_to_html_title_without_site_suffix():
    html = "<html><head><title>Sổ tay sinh viên - Trường Đại học Kỹ thuật Công nghiệp</title></head><body><p>x</p></body></html>"
    parser = PageParser(); parser.feed(html); parser.close()
    assert q.page_title(parser, html) == "Sổ tay sinh viên"


def test_find_files_reads_links_iframes_and_scripts_and_counts_unsupported():
    html = """<a href="/upload/so-tay.pdf">Tải về</a><a href="/upload/mau.doc">mẫu</a>
      <iframe src="/viewer/web/viewer.html?file=/upload/quy-che.pdf"></iframe>
      <a href="/download.php?id=7">Tải về bản đầy đủ</a>
      <a href="https://evil.example/x.pdf">x</a><a href="/upload/danh-sach-sinh-vien.pdf">ds</a>"""
    parser = PageParser(); parser.feed(html); parser.close()
    files, unsupported, hidden = q.find_files(html, parser.links, MAIN, "main")
    assert [f.url for f in files] == ["https://tnut.edu.vn/upload/so-tay.pdf", "https://tnut.edu.vn/upload/quy-che.pdf"]
    assert unsupported == 1 and hidden == ["https://tnut.edu.vn/download.php?id=7"]


def test_clean_lines_drops_carousel_clones_only():
    lines = ["Ngành Cơ khí đào tạo kỹ sư chất lượng cao tại TNUT", "A", "A", "Ngành Cơ khí đào tạo kỹ sư chất lượng cao tại TNUT", "B"]
    assert q.clean_lines(lines) == ["Ngành Cơ khí đào tạo kỹ sư chất lượng cao tại TNUT", "A", "B"]


def test_child_links_keeps_only_cms_pages_not_seen_or_sensitive():
    links = [("/ky-thuat-co-khi-lz43.html", "Kỹ thuật cơ khí"), ("/ky-thuat-co-khi-lz43.html", "dup"),
             ("/tin-tuc.html", "tin"), ("/danh-sach-sinh-vien-dz9.html", "Danh sách sinh viên"),
             ("/file-dz1.pdf", "pdf"), ("/da-lam-dz5.html", "x"), ("https://example.com/a-dz1.html", "off")]
    out = q.child_links(links, "https://tnut.edu.vn/tuyen-sinh.html", {"https://tnut.edu.vn/da-lam-dz5.html"})
    assert [u for u, _ in out] == ["https://tnut.edu.vn/ky-thuat-co-khi-lz43.html"]


def test_snapshot_text_has_title_source_and_is_bounded():
    data = q.snapshot_text("Tiêu đề", "https://tnut.edu.vn/a-dz1.html", ["dòng " + "x" * 200] * 6000 + ["cuối"])
    assert data.startswith("Tiêu đề\nNguồn: https://tnut.edu.vn/a-dz1.html".encode())
    assert len(data) <= q.MAX_SNAPSHOT_BYTES


# ---------------------------------------------------------------- import flow with fakes
class FakeClient:
    def __init__(self, pages):
        self.pages, self.calls = pages, []

    def get_html(self, url, source):
        self.calls.append(url)
        if url not in self.pages:
            raise ValueError("HTTP 404")
        return self.pages[url]

    def can_fetch(self, url):
        return True


def make_deps(pages, *, dry_run=False, persisted=None, downloads=None, fail_download=()):
    persisted = persisted if persisted is not None else []
    downloads = downloads if downloads is not None else []

    def persist_html(article, attachment, path, size, sha):
        persisted.append(("html", article.url, path.read_bytes().decode()))
        return "queued", "11111111-aaaa"

    def persist_file(article, attachment, path, size, sha):
        persisted.append(("file", attachment.url, article.title))
        return "queued", "22222222-bbbb"

    def download(attachment, source, target):
        if attachment.url in fail_download:
            raise ValueError("HTTP 404")
        downloads.append(attachment.url)
        target.write_bytes(b"%PDF-1.4 fake")
        return 13, "0" * 64

    return q.Deps(client=FakeClient(pages), persist_html=persist_html, persist_file=persist_file,
                  download=download, extract_text=lambda html: "Nội dung sổ tay. " * 30, dry_run=dry_run)


PAGE = ("<html><head><title>Sổ tay sinh viên - Trường Đại học Kỹ thuật Công nghiệp</title></head>"
        "<body><h1>Sổ tay sinh viên</h1><p>x</p><a href='/upload/so-tay.pdf'>Tải về</a></body></html>")


def test_page_text_and_attachment_are_both_imported():
    persisted = []
    deps = make_deps({MAIN: PAGE}, persisted=persisted)
    report = q.Report()
    q.process_main_page(deps, report, MAIN)
    kinds = [(p[0], p[1]) for p in persisted]
    assert ("html", MAIN) in kinds and ("file", "https://tnut.edu.vn/upload/so-tay.pdf") in kinds
    assert "Nguồn: " + MAIN in persisted[0][2]
    assert report.counts() == {"queued": 2}


def test_dry_run_writes_nothing():
    persisted = []
    deps = make_deps({MAIN: PAGE}, dry_run=True, persisted=persisted)
    report = q.Report()
    q.process_main_page(deps, report, MAIN)
    assert persisted == [] and report.counts() == {"would_import": 2}


def test_one_failed_download_does_not_stop_the_rest():
    deps = make_deps({MAIN: PAGE}, fail_download={"https://tnut.edu.vn/upload/so-tay.pdf"})
    report = q.Report()
    q.process_main_page(deps, report, MAIN)
    assert report.counts() == {"queued": 1, "failed": 1}


def test_missing_page_is_reported_not_raised():
    report = q.Report()
    q.process_main_page(make_deps({}), report, MAIN)
    assert report.counts() == {"failed": 1}


def test_page_without_text_or_files_is_skipped():
    deps = make_deps({MAIN: "<html><title>Trang trống không có gì cả</title><body></body></html>"})
    deps.extract_text = lambda html: ""
    report = q.Report()
    q.process_main_page(deps, report, MAIN)
    assert report.counts() == {"skipped": 1}


def test_cli_requires_a_target_and_rejects_foreign_urls():
    with pytest.raises(SystemExit):
        q.parse_args([])
    with pytest.raises(SystemExit):
        q.parse_args(["--url", "https://example.com/x-dz1.html"])
    assert q.parse_args(["--all"]).admission is True


def test_tuyen_sinh_children_are_followed_and_capped():
    listing = ("<html><title>Tuyển sinh đại học và sau đại học</title><body><h1>Tuyển sinh</h1>"
               + "".join(f"<a href='/nganh-so-{i}-lz{i}.html'>Ngành {i}</a>" for i in range(5)) + "</body></html>")
    pages = {q.TUYEN_SINH_URL: listing}
    for i in range(5):
        pages[f"https://tnut.edu.vn/nganh-so-{i}-lz{i}.html"] = PAGE.replace("so-tay", f"ctdt-{i}")
    deps = make_deps(pages)
    args = q.parse_args(["--tuyen-sinh", "--no-render-listing", "--max-children", "3"])
    report = q.Report()
    q.run_main_site(deps, report, args, page_factory=None)
    assert sum(1 for o in report.outcomes if o.what == "page_text") == 1 + 3
    assert any("left" in n for n in report.notes)


# ---------------------------------------------------------------- real browser on fake admission pages
def _browser():
    sync_api = pytest.importorskip("playwright.sync_api")
    pw = sync_api.sync_playwright().start()
    try:
        return pw, pw.chromium.launch()
    except Exception:
        pw.stop()
        pytest.skip("no browser")


def _site(page, routes):
    def handler(route):
        path = route.request.url.split("admission.tnut.edu.vn", 1)[1].split("#")[0] or "/"
        body = routes.get(path)
        if body is None:
            return route.fulfill(status=404, body="nope")
        route.fulfill(status=200, content_type="text/html; charset=utf-8", body=body)
    page.route("https://admission.tnut.edu.vn/**", handler)


HOME = """<html lang="vi"><head><title>Tuyển sinh đại học 2026</title>
<meta name="description" content="TNUT tuyển sinh 2026: 22 chương trình, 29 mã xét tuyển, 3.967 chỉ tiêu."></head><body>
<nav><a href="/#nganh">MENU Ngành đào tạo</a></nav>
<section style="opacity:0;transform:translateY(40px)"><h2>Vì sao chọn TNUT</h2><p>Sinh viên được thực tập tại doanh nghiệp từ năm ba và có việc làm sau tốt nghiệp.</p></section>
<section><h2>Phương thức xét tuyển</h2><div class="tabs"><button role="tab">Điểm thi THPT</button><button role="tab">Học bạ</button></div>
<div id="p1">Xét điểm thi tốt nghiệp THPT năm 2026 theo tổ hợp môn.</div><div id="p2" hidden>Xét học bạ lớp 12 với điểm trung bình ba môn.</div></section>
<details><summary>Hồ sơ nhập học gồm gì?</summary><p>Giấy báo trúng tuyển, học bạ bản sao, giấy khai sinh bản sao công chứng.</p></details>
<div class="carousel"><p>Tin nổi bật: Lễ khai giảng năm học mới tại sân trường TNUT.</p><p>Tin nổi bật: Lễ khai giảng năm học mới tại sân trường TNUT.</p></div>
<footer>Địa chỉ: 666 đường 3/2, Tích Lương, Thái Nguyên. Hotline: 0912 847 588</footer>
<script>document.querySelectorAll('[role=tab]').forEach((t,i)=>t.onclick=()=>{
 document.getElementById('p1').hidden=i!==0;document.getElementById('p2').hidden=i!==1;});</script>
</body></html>"""

NGANH_LINKS = """<html><head><title>Ngành đào tạo</title></head><body><h1>Ngành đào tạo</h1>
<a href="/nganh/cong-nghe-thong-tin">Công nghệ thông tin</a><a href="/nganh/co-khi">Cơ khí</a><a href="/tu-van?mode=thi">Tư vấn</a></body></html>"""

MAJOR = """<html><head><title>CNTT</title></head><body><h1>Ngành Công nghệ thông tin</h1>
<p>Chương trình đào tạo kỹ sư công nghệ thông tin gồm 150 tín chỉ, tổ hợp xét tuyển A00, A01, D01, mã ngành 7480201.</p></body></html>"""

NGANH_PANEL = """<html><head><title>Ngành đào tạo</title></head><body><main><h1>Ngành đào tạo</h1>
<ul class="nganh-list"><li class="item" onclick="show('Cơ khí','Ngành Cơ khí đào tạo kỹ sư thiết kế chế tạo máy, mã ngành 7520103, chỉ tiêu 160 sinh viên, tổ hợp A00 A01 D01 và xét học bạ.')">Cơ khí</li>
<li class="item" onclick="show('Điện','Ngành Kỹ thuật điện đào tạo kỹ sư hệ thống điện và tự động hóa, mã ngành 7520201, chỉ tiêu 200 sinh viên, tổ hợp A00 A01.')">Điện</li></ul>
<div id="panel">Chọn một ngành để xem chi tiết…</div></main>
<script>function show(t,d){document.getElementById('panel').innerHTML='<h3>'+t+'</h3><p>'+d+'</p>';}</script></body></html>"""


def _run_admission(routes, tmp_path):
    pw, browser = _browser()
    try:
        page = browser.new_page()
        _site(page, routes)
        persisted = []
        deps = make_deps({}, persisted=persisted)
        report = q.Report()
        args = q.parse_args(["--admission", "--settle-ms", "100"])
        q.run_admission(deps, report, page, args)
        return persisted, report
    finally:
        browser.close(); pw.stop()


def test_admission_home_is_read_as_one_document_with_tabs_details_and_animated_text(tmp_path):
    persisted, report = _run_admission({"/": HOME, "/nganh": NGANH_LINKS,
                                        "/nganh/cong-nghe-thong-tin": MAJOR, "/nganh/co-khi": MAJOR}, tmp_path)
    home = next(p for p in persisted if p[1] == q.ADMISSION_HOME)[2]
    for expected in ("22 chương trình, 29 mã xét tuyển", "thực tập tại doanh nghiệp",      # description + opacity:0 section
                     "Xét điểm thi tốt nghiệp THPT", "Xét học bạ lớp 12",                    # both tabs
                     "giấy khai sinh bản sao công chứng", "Hotline: 0912 847 588"):          # <details> + footer
        assert expected in home, expected
    assert "MENU" not in home                                                              # navigation skipped
    assert home.count("Lễ khai giảng năm học mới") == 1                                    # clones removed
    majors = [p[1] for p in persisted if "/nganh/" in p[1]]
    assert sorted(majors) == ["https://admission.tnut.edu.vn/nganh/co-khi",
                              "https://admission.tnut.edu.vn/nganh/cong-nghe-thong-tin"]
    assert report.counts().get("failed", 0) == 0


def test_admission_majors_are_read_by_clicking_when_there_are_no_links(tmp_path):
    persisted, report = _run_admission({"/": HOME, "/nganh": NGANH_PANEL}, tmp_path)
    majors = {p[1]: p[2] for p in persisted if "/nganh/" in p[1]}
    assert set(majors) == {"https://admission.tnut.edu.vn/nganh/co-khi", "https://admission.tnut.edu.vn/nganh/dien"}
    assert "mã ngành 7520103" in majors["https://admission.tnut.edu.vn/nganh/co-khi"]
    assert "mã ngành 7520201" in majors["https://admission.tnut.edu.vn/nganh/dien"]
    assert "7520201" not in majors["https://admission.tnut.edu.vn/nganh/co-khi"]          # panels do not leak


def test_tuyen_sinh_level_tabs_reveal_links():
    pw, browser = _browser()
    try:
        page = browser.new_page()
        html = """<html><body><h1>Tuyển sinh</h1><a href="/a-lz1.html">CT 1</a>
          <ul><li id="t1">Thạc sĩ</li><li id="t2">Tiến sĩ</li></ul><div id="out"></div>
          <script>document.getElementById('t1').onclick=()=>{out.innerHTML='<a href="/ths-dz9.html">Ths</a>'};
          document.getElementById('t2').onclick=()=>{out.innerHTML+='<a href="/ts-dz10.html">Ts</a>'};</script></body></html>"""
        page.route("https://tnut.edu.vn/**", lambda r: r.fulfill(status=200, content_type="text/html; charset=utf-8", body=html))
        all_links, levels = q.collect_levels_links(page, q.TUYEN_SINH_URL, 100)
        paths = {u.replace("https://tnut.edu.vn", "") for u, _ in all_links}
        assert {"/a-lz1.html", "/ths-dz9.html", "/ts-dz10.html"} <= paths
        by_path = {u.replace("https://tnut.edu.vn", ""): lv for u, lv in levels.items()}
        assert by_path["/ths-dz9.html"] == "Thạc sĩ" and by_path["/ts-dz10.html"] == "Tiến sĩ"
        assert "/a-lz1.html" not in by_path or by_path["/a-lz1.html"]
    finally:
        browser.close(); pw.stop()


# ---------------------------------------------------------------- fixes after the first real dry-run
def test_student_list_files_are_not_imported_even_when_abbreviated():
    html = """<a href="/uploads/dsl.pdf">Tải về</a><a href="/uploads/DSTT_K62.pdf">x</a>
      <a href="/uploads/Danh-sach-thi-lai.pdf">x</a><a href="/uploads/ds-lop.pdf">x</a>
      <a href="/uploads/tkb-tuan-SHCD-K60.pdf">TKB</a><a href="/uploads/Quyet-dinh-123.pdf">QĐ</a>"""
    parser = PageParser(); parser.feed(html); parser.close()
    scan = q.scan_files(html, parser.links, MAIN, "main")
    assert [a.url.rsplit("/", 1)[-1] for a in scan.attachments] == ["tkb-tuan-SHCD-K60.pdf", "Quyet-dinh-123.pdf"]
    assert sorted(scan.skipped_lists) == ["DSTT_K62.pdf", "Danh-sach-thi-lai.pdf", "ds-lop.pdf", "dsl.pdf"]


def test_same_file_with_encoded_and_raw_url_or_www_host_is_listed_once():
    html = """<a href="/uploads/M%C3%A2%CC%83u%201.docx">a</a><a href="/uploads/Mẫu 1.docx">b</a>
      <a href="https://www.tnut.edu.vn/uploads/x/PL1.%20Ng%C3%A0nh.pdf">c</a><a href="/uploads/x/PL1. Ngành.pdf">d</a>"""
    parser = PageParser(); parser.feed(html); parser.close()
    files, _, _ = q.find_files(html, parser.links, MAIN, "main")
    assert len(files) == 2


def test_note_lists_the_download_link_without_extension():
    deps = make_deps({MAIN: PAGE.replace("</body>", "<a href='/get.php?f=1'>Xem online</a></body>")})
    report = q.Report()
    q.process_main_page(deps, report, MAIN)
    assert any("get.php?f=1" in n for n in report.notes)


@pytest.mark.parametrize("base, hint, level, expected", [
    ("Các chương trình Đào tạo và chuẩn đầu ra", "Kỹ thuật ô tô", "", "Kỹ thuật ô tô - Các chương trình Đào tạo và chuẩn đầu ra"),
    ("Kỹ thuật cơ khí", "Kỹ thuật cơ khí", "Thạc sĩ", "Kỹ thuật cơ khí (Thạc sĩ)"),
    ("Kỹ thuật cơ khí", "", "Tiến sĩ", "Kỹ thuật cơ khí (Tiến sĩ)"),
    ("Thông báo tuyển sinh", "Thông báo tuyển sinh thạc sĩ năm 2026 đợt 1", "", "Thông báo tuyển sinh thạc sĩ năm 2026 đợt 1"),
    ("Sổ tay sinh viên", "", "", "Sổ tay sinh viên"),
])
def test_compose_title_makes_generic_titles_unique(base, hint, level, expected):
    assert q.compose_title(base, hint, level) == expected


def test_html_entities_and_uppercase_site_suffix_in_title_tag_are_cleaned():
    html = "<html><head><title>Giới thiệu nh&#224; trường - TRƯỜNG ĐẠI HỌC KỸ THUẬT C&#212;NG NGHIỆP</title></head><body></body></html>"
    parser = PageParser(); parser.feed(html); parser.close()
    assert q.page_title(parser, html) == "Giới thiệu nhà trường"


def test_fetch_with_retry_retries_timeouts_only(monkeypatch):
    monkeypatch.setattr(q.time, "sleep", lambda s: None)
    calls = []

    class Flaky:
        def get_html(self, url, source):
            calls.append(url)
            if len(calls) < 3:
                raise OSError("<urlopen error timed out>")
            return "ok"

    assert q.fetch_with_retry(Flaky(), MAIN, "main") == "ok" and len(calls) == 3

    class Gone:
        def get_html(self, url, source):
            calls.append("x"); raise ValueError("HTTP 404")

    calls.clear()
    with pytest.raises(ValueError):
        q.fetch_with_retry(Gone(), MAIN, "main")
    assert calls == ["x"]


def test_strip_shared_lines_removes_template_text_only():
    shared = "Đăng ký xét tuyển trực tuyến tại cổng tuyển sinh của Trường Đại học Kỹ thuật Công nghiệp"
    pages = [[shared, f"Nội dung riêng của ngành số {i} gồm mã ngành và chỉ tiêu tuyển sinh năm 2026"] for i in range(6)]
    cleaned, removed = q.strip_shared_lines(pages)
    assert removed == 1 and all(shared not in page for page in cleaned)
    assert all(len(page) == 1 for page in cleaned)
    same, none = q.strip_shared_lines(pages[:3])                       # too few pages to judge a template
    assert none == 0 and same == pages[:3]


def test_expected_major_count_and_major_title():
    assert q.expected_major_count(["Hiển thị 29/29 mã xét tuyển"]) == 29
    assert q.expected_major_count(["Danh sách 29 mã xét tuyển / 22 ngành"]) == 29
    assert q.expected_major_count(["không có"]) is None
    assert q.major_title("KỸ THUẬT Ô TÔ & GIAO THÔNG THÔNG MINH", "https://admission.tnut.edu.vn/nganh/kdo2") == \
        "Ngành Kỹ thuật ô tô & giao thông thông minh (mã xét tuyển KDO2)"
    assert q.major_title("Cơ khí", "https://admission.tnut.edu.vn/nganh/co-khi") == "Ngành Cơ khí"


KHOA_PAGE = """<html><head><title>Ngành đào tạo</title></head><body><main><h1>Ngành &amp; chuyên ngành</h1>
<p>Hiển thị 4/4 mã xét tuyển</p><button>Theo Khoa</button><button>Theo Lĩnh vực</button><button>⛶ Toàn màn hình</button>
<button>Khoa Cơ khí</button><button>Khoa Ô tô</button><div id="out"></div></main>
<script>
const data = {'Khoa Cơ khí': [['ktc','Kỹ thuật cơ khí KTC'],['kct','Kỹ thuật Cơ điện tử KCT']],
              'Khoa Ô tô': [['kdo1','Kỹ thuật ô tô điện KDO1'],['cto','Công nghệ kỹ thuật ô tô CTO']]};
const show = k => out.innerHTML = '<h2>'+k+'</h2>' + data[k].map(x => '<a href="/nganh/'+x[0]+'">'+x[1]+'</a>').join('');
document.querySelectorAll('button').forEach(b => { if (data[b.textContent]) b.onclick = () => show(b.textContent); });
show('Khoa Cơ khí');
</script></body></html>"""


def test_admission_majors_are_found_by_clicking_every_faculty_button():
    pw, browser = _browser()
    try:
        page = browser.new_page()
        _site(page, {"/nganh": KHOA_PAGE})
        report = q.Report()
        majors = q.discover_majors(page, make_deps({}), report, settle_ms=100, max_majors=50)
        assert sorted(u.rsplit("/", 1)[-1] for u, _, _ in majors) == ["cto", "kct", "kdo1", "ktc"]
        assert any("all 4 major pages found" in n for n in report.notes)
    finally:
        browser.close(); pw.stop()


def test_nganh_document_carries_an_index_of_every_major():
    routes = {"/": HOME, "/nganh": KHOA_PAGE.replace("<p>Hiển thị 4/4 mã xét tuyển</p>", "<p>Hiển thị 4/4 mã xét tuyển — danh sách ngành tuyển sinh 2026 của trường</p>")}
    for code in ("ktc", "kct", "kdo1", "cto"):
        routes[f"/nganh/{code}"] = MAJOR.replace("Ngành Công nghệ thông tin", f"Kỹ thuật nhóm {len(routes)}")
    persisted, report = _run_admission(routes, None)
    listing = next(p for p in persisted if p[1] == q.ADMISSION_NGANH)[2]
    assert "Kỹ thuật ô tô điện KDO1 -> https://admission.tnut.edu.vn/nganh/kdo1" in listing
    titles = [p[2].split("\n", 1)[0] for p in persisted if "/nganh/" in p[1]]
    assert any(t.endswith("(mã xét tuyển KTC)") for t in titles) and len(titles) == 4
