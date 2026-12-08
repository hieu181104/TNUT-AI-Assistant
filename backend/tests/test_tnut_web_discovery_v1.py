import unittest
from services.tnut_web_discovery import (
    PageParser, SafeClient, admission_article, crawl, file_kind,
    normalized, potentially_sensitive, relevant_main_link, safe_url,
)

LIST = '''<html><body><main><h1>Thông báo & Tin tức</h1>
<a href="/thong-bao/hoc-phi-2026-2027">Quy định mức học phí</a>
<a href="/thong-bao/danh-sach-trung-tuyen">Danh sách thí sinh trúng tuyển 2026</a>
<a href="https://evil.example/secret">external</a>
<a href="javascript:alert(1)">bad</a>
</main></body></html>'''
ARTICLE = '''<html><body><header>HEADER</header><main>
<h1>Quy định mức học phí 2026</h1><p>Quy định này áp dụng cho sinh viên.</p>
<a href="/uploads/1816.pdf">Tải PDF</a>
<a href="/uploads/huong-dan.docx">Word</a>
<a href="https://evil.example/a.pdf">not allowed</a>
</main></body></html>'''
SENSITIVE = '''<html><body><main><h1>Danh sách thí sinh trúng tuyển đại học</h1>
<p>Dữ liệu cá nhân không được đưa vào báo cáo.</p><a href="/uploads/private.pdf">Tải về</a>
</main></body></html>'''
MAIN = '''<html><body><a href="/cong-khai.html">Công khai</a>
<a href="/dao-tao.html">Đào tạo</a>
<a href="/images/cover.png">image</a></body></html>'''
MAIN_SUB = '''<html><body><main><h1>Công khai thông tin đào tạo</h1>
<a href="/uploads/noi-quy.pptx">Tệp PPTX</a></main></body></html>'''

class FakeClient:
    def __init__(self, values):
        self.values = values
        self.called = []
    def get_html(self, url, source):
        self.called.append(url)
        return self.values[url]


class DiscoveryTests(unittest.TestCase):
    def test_normalization(self):
        self.assertEqual(normalized('  DANH   SÁCH  '), 'danh sach')
    def test_sensitive(self):
        self.assertTrue(potentially_sensitive('Danh sách thí sinh trúng tuyển'))
        self.assertFalse(potentially_sensitive('Thông báo điểm trúng tuyển'))
    def test_reject_external_host(self):
        self.assertIsNone(safe_url('https://admission.tnut.edu.vn.evil.com/thong-bao/x', 'admission'))
    def test_reject_http(self):
        self.assertIsNone(safe_url('http://admission.tnut.edu.vn/thong-bao/x', 'admission'))
    def test_reject_private_routes(self):
        self.assertIsNone(safe_url('/admin/secrets', 'admission'))
    def test_reject_userinfo(self):
        self.assertIsNone(safe_url('https://x@admission.tnut.edu.vn/thong-bao/x', 'admission'))
    def test_reject_redirect_like_url(self):
        self.assertIsNone(safe_url('//external.example/a.pdf', 'admission'))
    def test_drop_tracking_parameters(self):
        self.assertEqual(safe_url('/thong-bao/a?utm_medium=x#p', 'admission'), 'https://admission.tnut.edu.vn/thong-bao/a')
    def test_extension_detection(self):
        self.assertEqual(file_kind('https://tnut.edu.vn/x.PPTX'), 'PPTX')
        self.assertIsNone(file_kind('https://tnut.edu.vn/x?filename=a.pdf'))
    def test_article_route(self):
        self.assertTrue(admission_article('https://admission.tnut.edu.vn/thong-bao/hoc-phi'))
        self.assertFalse(admission_article('https://admission.tnut.edu.vn/thong-bao'))
    def test_page_parser(self):
        p=PageParser(); p.feed(ARTICLE)
        self.assertEqual(p.title, 'Quy định mức học phí 2026')
        self.assertEqual(len(p.links), 3)
        self.assertGreater(p.approximate_content_chars, 20)
    def test_admission_discovery(self):
        client=FakeClient({
            'https://admission.tnut.edu.vn/thong-bao': LIST,
            'https://admission.tnut.edu.vn/thong-bao/hoc-phi-2026-2027': ARTICLE,
            'https://admission.tnut.edu.vn/thong-bao/danh-sach-trung-tuyen': SENSITIVE,
        })
        result=crawl('admission', client=client)
        self.assertEqual(result.pages_fetched, 2)
        self.assertEqual(result.skipped_sensitive, 1)
        self.assertEqual(len(result.articles), 1)
        self.assertEqual({x['type'] for x in result.articles[0].attachments}, {'PDF','DOCX'})
        self.assertTrue(all('evil.example' not in x for x in client.called))
        self.assertFalse(any('danh-sach-trung-tuyen' in x for x in client.called))
        self.assertTrue(all('private.pdf' not in str(x) for x in result.articles))
    def test_page_limit(self):
        client=FakeClient({
            'https://admission.tnut.edu.vn/thong-bao':LIST,
            'https://admission.tnut.edu.vn/thong-bao/hoc-phi-2026-2027':ARTICLE,
            'https://admission.tnut.edu.vn/thong-bao/danh-sach-trung-tuyen': SENSITIVE,
        })
        result=crawl('admission', client=client, max_pages=1)
        self.assertEqual(result.pages_fetched, 1)
        self.assertEqual(len(result.articles), 0)
    def test_main_crawl(self):
        client=FakeClient({
            'https://tnut.edu.vn/':MAIN,
            'https://tnut.edu.vn/cong-khai.html':MAIN_SUB,
            'https://tnut.edu.vn/dao-tao.html':'<html><main><h1>Chương trình đào tạo</h1></main></html>',
        })
        result=crawl('main', client=client, max_pages=3)
        self.assertEqual(result.pages_fetched,3)
        self.assertEqual(len(result.articles),2)
        self.assertEqual(result.articles[0].attachments[0]['type'], 'PPTX')
    def test_no_outside_seed(self):
        with self.assertRaises(ValueError):
            crawl('admission', client=FakeClient({}), seed_url='https://portal.tnut.edu.vn/')
    def test_not_follow_file_as_html(self):
        client=FakeClient({'https://admission.tnut.edu.vn/thong-bao':LIST.replace('</main>', '<a href="/uploads/file.pdf">Tải PDF</a></main>'),
                           'https://admission.tnut.edu.vn/thong-bao/hoc-phi-2026-2027':ARTICLE,
                           'https://admission.tnut.edu.vn/thong-bao/danh-sach-trung-tuyen': SENSITIVE})
        crawl('admission', client=client)
        self.assertFalse(any(u.endswith('.pdf') for u in client.called))
    def test_main_relevance(self):
        self.assertTrue(relevant_main_link('Đào tạo', 'https://tnut.edu.vn/dao-tao.html'))
        self.assertFalse(relevant_main_link('Ảnh', 'https://tnut.edu.vn/images/avatar.png'))
    def test_robots_parser(self):
        from urllib.robotparser import RobotFileParser
        p=RobotFileParser(); p.parse(['User-agent: *', 'Disallow: /secret'])
        self.assertTrue(p.can_fetch('TNUT-AI-Assistant-ResearchBot/0.1', 'https://tnut.edu.vn/'))
        self.assertFalse(p.can_fetch('TNUT-AI-Assistant-ResearchBot/0.1', 'https://tnut.edu.vn/secret/a'))

if __name__ == '__main__': unittest.main()
