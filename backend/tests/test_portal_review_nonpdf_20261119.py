"""Portal HTML / DOCX / PPTX documents must be reviewable, like Portal PDFs."""
import pytest

pytest.importorskip("fastapi")
pytest.importorskip("sqlalchemy")

from routers.admin_portal_review import is_portal_document

PORTAL = "https://portal.tnut.edu.vn/#/home/listbaiviet/tb/page/1/baivietct/-123"


@pytest.mark.parametrize("kind", ["pdf", "text", "docx", "pptx"])
def test_portal_documents_of_every_imported_kind_can_be_reviewed(kind):
    assert is_portal_document(kind, PORTAL)


@pytest.mark.parametrize("kind, url", [
    ("pdf", "https://tnut.edu.vn/file.pdf"),                       # not the Portal
    ("pdf", "https://portal.tnut.edu.vn.evil.example/x"),          # look-alike host
    ("text", "https://admission.tnut.edu.vn/thong-bao/x"),         # web documents have their own review
    ("video", PORTAL),                                            # unknown kind
    ("pdf", None), (None, PORTAL), ("pdf", ""),
])
def test_other_documents_are_not_reviewable_here(kind, url):
    assert not is_portal_document(kind, url)
