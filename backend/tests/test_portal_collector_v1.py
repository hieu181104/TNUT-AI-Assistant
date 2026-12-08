import unittest

from services.portal_collector import (
    check_download_url,
    check_post_url,
    drive_id_from_preview,
)


class TestPortalCollector(unittest.TestCase):
    def test_known_post(self):
        url = "https://portal.tnut.edu.vn/#/home/listbaiviet/tb/page/1/baivietct/-4998013933754172724"
        self.assertEqual(check_post_url(url), url)

    def test_reject_external_post(self):
        with self.assertRaises(ValueError):
            check_post_url("https://example.com/#/home/listbaiviet/tb/page/1/baivietct/22")

    def test_drive_preview(self):
        self.assertEqual(
            drive_id_from_preview("https://drive.google.com/file/d/16t2BydIg5p3GnzepY4SKAf4nMDxDW-Dv/preview"),
            "16t2BydIg5p3GnzepY4SKAf4nMDxDW-Dv",
        )

    def test_reject_unrelated_drive_url(self):
        with self.assertRaises(ValueError):
            drive_id_from_preview("https://drive.google.com/drive/my-drive")

    def test_reject_external_pdf_download(self):
        with self.assertRaises(ValueError):
            check_download_url("https://127.0.0.1/private.pdf")

    def test_allow_known_google_download_hosts(self):
        for url in ["https://drive.google.com/uc?export=download&id=x",
                    "https://drive.usercontent.google.com/download?id=x",
                    "https://doc-12-34.googleusercontent.com/file"]:
            check_download_url(url)


if __name__ == "__main__":
    unittest.main()
