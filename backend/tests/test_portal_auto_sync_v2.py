import unittest

from services.portal_auto_sync import (
    Candidate, candidate_identity, detail_url_for_api_item, is_sensitive_list_title,
    listing_urls, normalize_title, parse_args, parse_listing_json,
    section_of_detail_url, title_seen_in_public_page, unique_candidates,
)


class TestPortalAutoSyncV2(unittest.TestCase):
    def test_title_normalization(self):
        self.assertEqual(normalize_title("  Thông báo\n mới   "), "Thông báo mới")

    def test_known_detail_tb(self):
        url = "https://portal.tnut.edu.vn/#/home/listbaiviet/tb/page/1/baivietct/-4998013933754172724"
        self.assertEqual(section_of_detail_url(url), "tb")

    def test_known_detail_hd(self):
        url = "https://portal.tnut.edu.vn/#/home/listbaiviet/hd/page/2/baivietct/123"
        self.assertEqual(section_of_detail_url(url), "hd")

    def test_unsafe_detail(self):
        self.assertIsNone(section_of_detail_url("https://evil.com/#/home/listbaiviet/tb/page/1/baivietct/1"))
        self.assertIsNone(section_of_detail_url("https://portal.tnut.edu.vn/#/login"))

    def test_sensitive_danh_sach(self):
        self.assertTrue(is_sensitive_list_title("Danh sách sinh viên xét chuẩn đầu ra ngoại ngữ"))
        self.assertTrue(is_sensitive_list_title("Danh sách học viên đủ điều kiện"))
        self.assertFalse(is_sensitive_list_title("Thông báo gia hạn nộp học phí"))

    def test_unique_by_url(self):
        a = Candidate("A", "url1", "tb")
        b = Candidate("B", "url1", "tb")
        c = Candidate("C", "url2", "hd")
        self.assertEqual(unique_candidates([a, b, c]), [a, c])

    def test_home_only_default(self):
        self.assertEqual(listing_urls(0, {"tb", "hd"}), ["https://portal.tnut.edu.vn/#/home"])

    def test_extra_list_pages(self):
        result = listing_urls(2, {"tb"})
        self.assertEqual(len(result), 3)
        self.assertIn("https://portal.tnut.edu.vn/#/home/listbaiviet/tb/page/2", result)

    def test_default_read_only(self):
        args = parse_args([])
        self.assertFalse(args.ingest)
        self.assertFalse(args.loop)
        self.assertEqual(args.max_imports, 2)

    def test_ingest_opt_in(self):
        args = parse_args(["--ingest", "--sections", "tb", "--max-posts", "4"])
        self.assertTrue(args.ingest)
        self.assertEqual(args.sections, "tb")


class TestPortalAutoSyncV21(unittest.TestCase):
    @staticmethod
    def sample_payload(records, total_items=30, total_pages=3):
        return {
            "code": 200, "result": True,
            "data": {"total_items": total_items, "total_pages": total_pages,
                     "ds_bai_viet": records},
        }

    def test_api_schema_extracts_titles_and_ids(self):
        records = [
            {"id": -4998013933754172724, "ky_hieu": "tb", "tieu_de": " Thông báo 1099 ",
             "is_hien_thi": True, "tom_tat": "private not printed"},
            {"id": -6748355321470657950, "ky_hieu": "tb", "tieu_de": "Danh sách sinh viên", "is_hien_thi": True},
        ]
        result, total, pages = parse_listing_json(self.sample_payload(records), "tb", 1)
        self.assertEqual((total, pages), (30, 3))
        self.assertEqual(len(result), 2)
        self.assertEqual(result[0].title, "Thông báo 1099")
        self.assertEqual(result[0].url,
                         "https://portal.tnut.edu.vn/#/home/listbaiviet/tb/page/1/baivietct/-4998013933754172724")
        self.assertTrue(is_sensitive_list_title(result[1].title))

    def test_api_filters_non_visible_and_other_section(self):
        records = [
            {"id": 11, "tieu_de": "Ẩn", "is_hien_thi": False},
            {"id": 12, "tieu_de": "Ẩn2", "is_hien_thi": 0},
            {"id": 13, "tieu_de": "Wrong section", "ky_hieu": "hd"},
            {"id": 14, "tieu_de": "Public", "ky_hieu": "tb", "is_hien_thi": True},
        ]
        result, _, _ = parse_listing_json(self.sample_payload(records), "tb", 1)
        self.assertEqual([r.title for r in result], ["Public"])

    def test_api_invalid_ids_not_accepted(self):
        bad = (None, True, 3.14, "A-12", "3/../evil", "123<script>", "1" * 30)
        for ident in bad:
            with self.subTest(ident=ident):
                self.assertIsNone(detail_url_for_api_item("tb", 1, ident))

    def test_api_route_section_and_page_validation(self):
        self.assertIsNone(detail_url_for_api_item("admin", 1, 123))
        self.assertIsNone(detail_url_for_api_item("tb", 0, 123))
        self.assertIsNone(detail_url_for_api_item("tb", 101, 123))
        self.assertIn("/hd/page/2/baivietct/123",
                      detail_url_for_api_item("hd", 2, 123))

    def test_api_bad_json_rejected(self):
        for payload in (None, [], {}, {"data": []}, {"data": {"ds_bai_viet": {}}}):
            with self.subTest(payload=payload):
                with self.assertRaises(ValueError):
                    parse_listing_json(payload, "tb", 1)

    def test_api_bounds_huge_list(self):
        payload = self.sample_payload([{"id": x, "tieu_de": "T"} for x in range(101)])
        with self.assertRaises(ValueError):
            parse_listing_json(payload, "tb", 1)

    def test_unique_by_article_id_across_pages(self):
        a = Candidate("A", detail_url_for_api_item("tb", 1, -100), "tb")
        b = Candidate("B", detail_url_for_api_item("tb", 2, -100), "tb")
        c = Candidate("C", detail_url_for_api_item("hd", 1, -100), "hd")
        self.assertEqual(unique_candidates([a, b, c]), [a, c])
        self.assertEqual(candidate_identity(a), candidate_identity(b))

    def test_api_ignores_missing_title_and_non_object(self):
        records = [{"id": 1}, "private", {"id": 2, "tieu_de": " "},
                   {"id": 3, "tieu_de": "Valid"}]
        items, _, _ = parse_listing_json(self.sample_payload(records), "hd", 3)
        self.assertEqual(len(items), 1)
        self.assertTrue(items[0].url.endswith("/hd/page/3/baivietct/3"))

    def test_api_no_duplicate_id_within_page(self):
        records = [{"id": -100, "tieu_de": "A"}, {"id": "-100", "tieu_de": "B"}]
        items, _, _ = parse_listing_json(self.sample_payload(records), "tb", 1)
        self.assertEqual(len(items), 1)

    def test_api_unknown_totals_not_trusted(self):
        payload = self.sample_payload([{"id": 1, "tieu_de": "A"}], total_items="30", total_pages=-9)
        items, total, pages = parse_listing_json(payload, "tb", 1)
        self.assertEqual(len(items), 1)
        self.assertIsNone(total)
        self.assertIsNone(pages)


class TestPortalAutoSyncV22(unittest.TestCase):
    """False visibility in API does not authorize ingest without public UI proof."""

    @staticmethod
    def payload(records):
        return {"data": {"total_items": len(records), "total_pages": 1,
                         "ds_bai_viet": records}}

    def test_false_visibility_accepted_only_if_anonymous_page_renders_title(self):
        records = [{"id": "-123456789", "ky_hieu": "tb",
                    "tieu_de": "Thông báo kế hoạch học tập K62",
                    "is_hien_thi": False}]
        data = self.payload(records)
        hidden, _, _ = parse_listing_json(data, "tb", 1)
        displayed, _, _ = parse_listing_json(
            data, "tb", 1,
            public_page_text="Trang chủ\nThông báo kế hoạch học tập K62\nTrang 1"
        )
        self.assertEqual(hidden, [])
        self.assertEqual(len(displayed), 1)
        self.assertIn("/tb/page/1/baivietct/-123456789", displayed[0].url)

    def test_false_visibility_not_rendered_is_skipped(self):
        data = self.payload([{"id": 1, "ky_hieu": "tb",
                              "tieu_de": "Thông báo không xuất hiện",
                              "is_hien_thi": False}])
        items, _, _ = parse_listing_json(
            data, "tb", 1, public_page_text="Trang chủ\nDanh sách bài khác")
        self.assertEqual(items, [])

    def test_true_visibility_not_rendered_is_skipped_in_live_mode(self):
        data = self.payload([{"id": 1, "ky_hieu": "hd",
                              "tieu_de": "Hướng dẫn không hiển thị",
                              "is_hien_thi": True}])
        items, _, _ = parse_listing_json(data, "hd", 1,
                                          public_page_text="Trang chủ")
        self.assertEqual(items, [])

    def test_public_title_but_wrong_section_is_skipped(self):
        title = "Thông báo kế hoạch học tập"
        data = self.payload([{"id": 1, "ky_hieu": "hd",
                              "tieu_de": title, "is_hien_thi": False}])
        items, _, _ = parse_listing_json(data, "tb", 1,
                                          public_page_text=title)
        self.assertEqual(items, [])

    def test_rendered_normalization(self):
        self.assertTrue(title_seen_in_public_page(
            "Hướng dẫn\nđăng ký học", "Cổng Portal    Hướng dẫn đăng ký học!"))
        self.assertFalse(title_seen_in_public_page(
            "Hướng dẫn đăng ký học", "Không có bài viết"))
        self.assertFalse(title_seen_in_public_page("", ""))


if __name__ == "__main__":
    unittest.main()
