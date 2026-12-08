"""Bulk publication CLI: screening rules and the dry-run / apply flow (no database needed)."""
import pytest

from tools import publish_web_documents as pub


class HTTPError(Exception):
    def __init__(self, detail):
        self.detail = detail


class FakeSession:
    rollbacks = 0

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def rollback(self):
        FakeSession.rollbacks += 1


def rows(*items):
    return lambda db, args: [(pub.Row(f"id-{i}", title, kind, "https://tnut.edu.vn/x-dz1.html"), text)
                             for i, (title, kind, text) in enumerate(items)]


def args(*extra):
    return pub.parse_args(["--admin", "thanh", *extra])


APPLY = ("--apply", "--confirm-read-extracted-content", "--confirm-no-private-data", "--confirm-validity-and-scope")


def execute(argv, items, *, blocking=None, refuse=(), published=None):
    published = published if published is not None else []

    def publish_fn(doc_id, payload, db, admin):
        if doc_id in refuse:
            raise HTTPError("Existing active document: explicit replacement consent required")
        published.append((doc_id, payload))

    return pub.run(args(*argv), session_factory=FakeSession, publish_fn=publish_fn,
                   readiness_fn=lambda db, doc_id: (blocking or {}).get(doc_id, []),
                   load_admin=lambda db, name: object() if name == "thanh" else None,
                   loader=rows(*items), approval_factory=lambda note: {"scope": "general", "note": note},
                   http_error=HTTPError), published


# ---------------------------------------------------------------- screening
@pytest.mark.parametrize("title, expected", [
    ("Thông báo tuyển sinh năm 2026", None),
    ("Thông báo tuyển sinh thạc sĩ năm 2024", 2024),
    ("Thông báo tuyển sinh năm học 2019 - 2020", 2020),
    ("Kế hoạch năm học 2025 - 2026", None),
    ("Quy chế đào tạo 2021", None),                    # regulations without "năm YYYY" are not announcements
])
def test_outdated_year(title, expected):
    assert pub.outdated_year(title, 2025) == expected


def test_personal_data_signals():
    ids = "\n".join(f"{i} {10000000 + i} Nguyễn Văn A" for i in range(1, 8))
    assert "student numbers" in pub.personal_data_signal(ids)
    assert "ID numbers" in pub.personal_data_signal("CCCD 001203004567, 001203004568, 001203004569")
    assert "birth" in pub.personal_data_signal("Họ tên. Ngày sinh. " * 9)
    assert pub.personal_data_signal("Hotline 0912 847 588. Phiếu ghi họ tên, ngày sinh, địa chỉ liên hệ.") is None


def test_screen_reasons():
    ok = dict(oldest_year=2025, include_old=False)
    assert pub.screen("Giới thiệu Ký túc xá", "nội dung", **ok) is None
    assert "personal-data" in pub.screen("Danh sách sinh viên trúng tuyển", "x", **ok)
    assert "outdated" in pub.screen("Thông báo tuyển sinh năm 2019", "x", **ok)
    assert pub.screen("Thông báo tuyển sinh năm 2019", "x", oldest_year=2025, include_old=True) is None


# ---------------------------------------------------------------- flow
ITEMS = [("Giới thiệu Ký túc xá", "text", "Ký túc xá có 3 khu nhà ở."),
         ("Danh sách thi lại - dsl.pdf", "pdf", "x"),
         ("Thông báo tuyển sinh năm 2018", "text", "x"),
         ("Sổ tay sinh viên - so-tay.pdf", "pdf", "Chương 1"),
         ("Hướng dẫn nhập học K60", "text", "x")]


def test_dry_run_publishes_nothing(capsys):
    code, published = execute([], ITEMS, blocking={"id-4": ["A processing job is still running"]})
    out = capsys.readouterr().out
    assert code == 0 and published == []
    assert "publishable now : 2" in out and "skipped by screen: 2" in out and "not ready yet    : 1" in out
    assert "DRY RUN" in out


def test_apply_requires_all_three_confirmations(capsys):
    code, published = execute(["--apply", "--confirm-no-private-data"], ITEMS)
    assert code == 2 and published == []
    assert "three confirmations" in capsys.readouterr().err


def test_apply_publishes_only_screened_ready_documents_as_general():
    code, published = execute(list(APPLY), ITEMS, blocking={"id-4": ["Missing or incomplete chunk embeddings"]})
    assert code == 0
    assert [doc_id for doc_id, _ in published] == ["id-0", "id-3"]
    assert all(payload["scope"] == "general" and "thanh" in payload["note"] and len(payload["note"]) >= 15
               for _, payload in published)


def test_include_old_publishes_outdated_announcements_but_never_personal_lists():
    _, published = execute([*APPLY, "--include-old"], ITEMS)
    assert [d for d, _ in published] == ["id-0", "id-2", "id-3", "id-4"]


def test_one_refused_document_does_not_stop_the_rest(capsys):
    code, published = execute(list(APPLY), ITEMS, refuse={"id-0"})
    out = capsys.readouterr().out
    assert code == 1 and [d for d, _ in published] == ["id-3", "id-4"]
    assert "Published: 2   Refused/failed: 1" in out and "replacement consent" in out


def test_unknown_admin_is_rejected(capsys):
    code, _ = pub.run(pub.parse_args(["--admin", "ghost"]), session_factory=FakeSession, publish_fn=None,
                      readiness_fn=None, load_admin=lambda db, n: None, loader=rows(),
                      approval_factory=lambda note: None, http_error=HTTPError), None
    assert code == 2 and "no active admin" in capsys.readouterr().err


def test_note_is_audit_friendly():
    note = pub.reviewer_note("thanh", "Đã đọc lại 10 trang.")
    assert "thanh" in note and "scope general" in note and note.endswith("Đã đọc lại 10 trang.")
