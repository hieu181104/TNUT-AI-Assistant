"""Read-only smoke test for public K62 Portal HTML after hotfix.

Run from the backend folder:
  python tools/check_portal_html_hotfix.py
No database writes, ingest jobs, or file downloads.
"""
from playwright.sync_api import sync_playwright
from pathlib import Path
import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from services.portal_auto_sync import Candidate
from services.portal_formats import inspect_public_html

URL = (
    'https://portal.tnut.edu.vn/#/home/listbaiviet/tb/page/1/'
    'baivietct/-4679097598996381459'
)
TITLE = (
    'Thông báo Về việc đăng ký tự học tiếng Anh tại phòng máy '
    'Nhà thư viện dành cho sinh viên khóa K62'
)


def main():
    with sync_playwright() as p:
        b = p.chromium.launch(channel='msedge', headless=True)
        try:
            result = inspect_public_html(b, Candidate(TITLE, URL, 'tb'))
        finally:
            b.close()
    if not result:
        print('NOT_HTML: no safely bounded article was detected (no import performed)')
        return 1
    print('ARTICLE_LENGTH:', len(result))
    print('ARTICLE_PREVIEW:', result[:650])
    if not result.startswith(TITLE):
        print('FAIL: extracted text did not start with the expected article title')
        return 1
    if any(token in result for token in ('Cổng thông tin tuyển sinh', 'Design byaqtech.vn', 'Quên mật khẩu?')):
        print('FAIL: navigation/login text appears inside the extracted article')
        return 1
    print('PASS: title-anchored HTML extracted without visible navigation/login chrome')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
