import json
import os
import tempfile
import unittest
from pathlib import Path

from services.document_parser import extract_chunks
from services.rag_llm import LLMResponseError, parse_response
from services.source_links import public_source_url


class UpgradeTests(unittest.TestCase):
    def test_citation_is_added_when_missing(self):
        raw = json.dumps({
            "answer": "Sinh vien dang ky theo lich dao tao.",
            "answer_status": "answered",
            "source_numbers": [1],
        })
        self.assertTrue(parse_response(raw, 1, "mock").answer.endswith("[1]"))

    def test_unverified_citation_rejected(self):
        raw = json.dumps({
            "answer": "Khong dung [2]", "answer_status": "answered", "source_numbers": [1]
        })
        with self.assertRaises(LLMResponseError):
            parse_response(raw, 1, "mock")

    def test_only_approved_https_links(self):
        self.assertEqual(public_source_url("https://tnut.edu.vn/tin-tuc"), "https://tnut.edu.vn/tin-tuc")
        self.assertIsNone(public_source_url("http://127.0.0.1:8000/secret"))
        self.assertIsNone(public_source_url("https://example.com"))

    def test_pptx_slides(self):
        from pptx import Presentation
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "example.pptx"
            prs = Presentation()
            slide = prs.slides.add_slide(prs.slide_layouts[6])
            textbox = slide.shapes.add_textbox(0, 0, 1000000, 300000)
            textbox.text = "Noi dung thong bao dao tao tren trang slide mot. " * 3
            prs.save(path)
            chunks = extract_chunks(path, "pptx")
            self.assertEqual(chunks[0].page_number, 1)
            self.assertIn("thong bao", chunks[0].content)

    def test_docx(self):
        from docx import Document
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "example.docx"
            doc = Document()
            doc.add_paragraph("Sinh vien dang ky hoc phan theo lich cua nha truong.")
            doc.save(path)
            chunks = extract_chunks(path, "docx")
            self.assertEqual(len(chunks), 1)

    def test_digital_pdf(self):
        import pymupdf
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "example.pdf"
            doc = pymupdf.open()
            page = doc.new_page()
            page.insert_text((45, 45), "Student course registration information is available in the portal.")
            doc.save(str(path))
            doc.close()
            chunks = extract_chunks(path, "pdf")
            self.assertEqual(chunks[0].page_number, 1)


if __name__ == "__main__":
    unittest.main()
