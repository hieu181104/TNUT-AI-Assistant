"""Offline tests; no TNUT network traffic and no PostgreSQL writes."""
import io
from contextlib import redirect_stderr, redirect_stdout
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from zipfile import ZipFile

from services.tnut_web_ingest import (
    Article, Attachment, MAX_DOWNLOAD_BYTES,
    check_article_url, download_file, file_transport_url, main, parse_article,
    sensitive_candidate, sha256_file, validate_downloaded_file,
)

ADMISSION = "https://admission.tnut.edu.vn/thong-bao/tai-lieu-huong-dan-su-dung-cong-thong-tin-dang-ky-xet-tuyen"
MAIN = "https://tnut.edu.vn/chuong-trinh-dao-tao-tu-xa-ky-thuat-xay-dung-dz15179.html"
PAGE = '''<html><body><main><h1>Tài liệu hướng dẫn cổng đăng ký xét tuyển</h1>
<p>Đây là thông tin học vụ công khai dành cho thí sinh.</p>
<a href="/uploads/huong-dan.docx">File hướng dẫn Word</a>
<a href="/uploads/huong-dan.docx">Trùng link</a>
<a href="/uploads/quy-dinh.pdf">Tài liệu PDF</a>
<a href="/uploads/ket-qua-danh-gia-sinh-vien.pdf">Nhạy cảm</a>
<a href="/uploads/bang-tinh.xlsx">Chưa hỗ trợ</a>
<a href="https://evil.com/evil.pdf">Ngoài TNUT</a>
</main></body></html>'''


def office_bytes(required: str) -> bytes:
    output = io.BytesIO()
    with ZipFile(output, 'w') as z:
        z.writestr(required, '<document>ok</document>')
    return output.getvalue()


class FakeResponse:
    status_code = 200
    def __init__(self, blocks, mime="application/octet-stream", header_size=None):
        self.blocks = blocks
        self.headers = {"Content-Type": mime}
        if header_size is not None:
            self.headers["Content-Length"] = str(header_size)
    def __enter__(self):
        return self
    def __exit__(self, *unused):
        return False
    def iter_content(self, chunk_size=65536):
        return iter(self.blocks)


class FakeClient:
    def __init__(self, response):
        self.response = response
        self.calls = []
    def can_fetch(self, url):
        return True
    def get(self, url, **kwargs):
        self.calls.append((url, kwargs))
        return self.response


class ValidationTests(unittest.TestCase):
    def test_accept_admission_article(self):
        self.assertEqual(check_article_url(ADMISSION, 'admission'), ADMISSION)

    def test_accept_main_article(self):
        self.assertEqual(check_article_url(MAIN, 'main'), MAIN)

    def test_reject_offsite_article(self):
        with self.assertRaises(ValueError):
            check_article_url('https://attacker.example/thong-bao/x', 'admission')

    def test_reject_portal_as_admission(self):
        with self.assertRaises(ValueError):
            check_article_url('https://portal.tnut.edu.vn/#/home', 'admission')

    def test_reject_raw_file_as_article(self):
        with self.assertRaises(ValueError):
            check_article_url('https://admission.tnut.edu.vn/uploads/a.pdf', 'admission')

    def test_reject_private_sensitive_title(self):
        self.assertTrue(sensitive_candidate('Danh sách sinh viên trúng tuyển'))
        self.assertTrue(sensitive_candidate('Thông báo điểm trúng tuyển năm 2026'))
        self.assertFalse(sensitive_candidate('Tài liệu hướng dẫn cổng đăng ký'))

    def test_extract_only_supported_attachments(self):
        doc = parse_article('admission', ADMISSION, PAGE)
        self.assertEqual([a.kind for a in doc.attachments], ['DOCX', 'PDF'])
        self.assertEqual([a.index for a in doc.attachments], [1, 2])
        self.assertEqual(doc.title, 'Tài liệu hướng dẫn cổng đăng ký xét tuyển')

    def test_no_heading_rejected(self):
        with self.assertRaisesRegex(ValueError, 'H1'):
            parse_article('admission', ADMISSION, '<html><body><p>text</p></body></html>')

    def test_encoded_unicode_filename(self):
        url = 'https://tnut.edu.vn/uploads/Quyết định đào tạo.pdf'
        self.assertIn('%E1%BA%BF', file_transport_url(url, 'main'))
        self.assertIn('%20', file_transport_url(url, 'main'))

    def test_reject_attachment_offsite(self):
        with self.assertRaises(ValueError):
            file_transport_url('https://external.example/secret.pdf', 'admission')

    def test_validate_pdf(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / 'x.pdf'
            p.write_bytes(b'%PDF-1.7\n' + b'0' * 10)
            validate_downloaded_file(p, 'pdf')
            self.assertEqual(len(sha256_file(p)), 64)

    def test_html_disguised_as_pdf_rejected(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / 'x.pdf'
            p.write_bytes(b'<html>Error</html>')
            with self.assertRaisesRegex(ValueError, 'not a PDF'):
                validate_downloaded_file(p, 'pdf')

    def test_valid_docx(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / 'x.docx'
            p.write_bytes(office_bytes('word/document.xml'))
            validate_downloaded_file(p, 'docx')

    def test_invalid_docx_rejected(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / 'x.docx'
            p.write_bytes(office_bytes('xl/workbook.xml'))
            with self.assertRaisesRegex(ValueError, 'structure'):
                validate_downloaded_file(p, 'docx')

    def test_valid_pptx(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / 'x.pptx'
            p.write_bytes(office_bytes('ppt/presentation.xml'))
            validate_downloaded_file(p, 'pptx')

    def test_download_rejects_redirect(self):
        fake = FakeClient(FakeResponse([]))
        fake.response.status_code = 302
        attachment = Attachment(1, 'PDF', 'https://admission.tnut.edu.vn/uploads/test.pdf', 'test.pdf')
        with tempfile.TemporaryDirectory() as d, patch.dict(sys.modules, {
            'services.trusted_web': SimpleNamespace(validate_trusted_https_url=lambda url: url),
        }):
            path = Path(d) / 'x.pdf'
            with self.assertRaisesRegex(ValueError, '302'):
                download_file(attachment, 'admission', path, client=fake)
            self.assertFalse(path.exists())
            self.assertFalse(fake.calls[0][1]['allow_redirects'])

    def test_download_valid_pdf(self):
        payload = b'%PDF-1.4\nSome bytes'
        fake = FakeClient(FakeResponse([payload]))
        attachment = Attachment(1, 'PDF', 'https://admission.tnut.edu.vn/uploads/test.pdf', 'test.pdf')
        with tempfile.TemporaryDirectory() as d, patch.dict(sys.modules, {
            'services.trusted_web': SimpleNamespace(validate_trusted_https_url=lambda url: url),
        }):
            path = Path(d) / 'x.pdf'
            size, digest = download_file(attachment, 'admission', path, client=fake)
            self.assertEqual(size, len(payload))
            self.assertEqual(digest, sha256_file(path))

    def test_download_limit_before_open(self):
        fake = FakeClient(FakeResponse([], header_size=MAX_DOWNLOAD_BYTES + 1))
        attachment = Attachment(1, 'PDF', 'https://admission.tnut.edu.vn/uploads/test.pdf', 'test.pdf')
        with tempfile.TemporaryDirectory() as d, patch.dict(sys.modules, {
            'services.trusted_web': SimpleNamespace(validate_trusted_https_url=lambda url: url),
        }):
            with self.assertRaisesRegex(ValueError, '20 MiB'):
                download_file(attachment, 'admission', Path(d) / 'x.pdf', client=fake)

    def test_preview_does_not_download_or_touch_db(self):
        a = parse_article('admission', ADMISSION, PAGE)
        with patch('services.tnut_web_ingest.inspect_article', return_value=(a, PAGE)), \
             patch('services.tnut_web_ingest.download_file', side_effect=AssertionError('download forbidden')), \
             patch('services.tnut_web_ingest.ingest_attachment', side_effect=AssertionError('db forbidden')):
            with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
                self.assertEqual(main(['--source', 'admission', '--article-url', ADMISSION]), 0)

    def test_unsupported_attachment_index_is_safe(self):
        a = parse_article('admission', ADMISSION, PAGE)
        with patch('services.tnut_web_ingest.inspect_article', return_value=(a, PAGE)), \
             patch('services.tnut_web_ingest.ingest_attachment', side_effect=AssertionError('db forbidden')):
            with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
                self.assertEqual(main(['--source', 'admission', '--article-url', ADMISSION,
                                       '--attachment-index', '99', '--ingest']), 1)


if __name__ == '__main__':
    unittest.main()
