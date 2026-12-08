import os
import re
from dataclasses import dataclass
from pathlib import Path

import pymupdf
from docx import Document as OpenDocx
from docx.table import Table
from docx.text.paragraph import Paragraph

MAX_PAGES = 200
MAX_TEXT_CHARS = 400_000
MAX_CHUNKS = 500
CHUNK_CHARS = 1200
CHUNK_OVERLAP = 180


@dataclass(frozen=True)
class TextChunk:
    content: str
    page_number: int | None


def _clean(value: str) -> str:
    value = value.replace("\x00", " ").replace("\r\n", "\n").replace("\r", "\n")
    value = re.sub(r"[ \t\f\v]+", " ", value)
    value = re.sub(r"\n[ \t]+", "\n", value)
    return re.sub(r"\n{3,}", "\n\n", value).strip()


def _checked_total(total: int, text: str) -> int:
    total += len(text)
    if total > MAX_TEXT_CHARS:
        raise ValueError(f"Extracted text exceeds {MAX_TEXT_CHARS} characters")
    return total


def _pdf_pages(path: Path) -> list[tuple[int | None, str]]:
    result = []
    total = 0
    with pymupdf.open(str(path)) as pdf:
        if pdf.needs_pass:
            raise ValueError("Password-protected PDF is not supported")
        if pdf.page_count > MAX_PAGES:
            raise ValueError(f"PDF exceeds {MAX_PAGES} pages")
        for index, page in enumerate(pdf):
            text = _clean(page.get_text("text", sort=True))
            # OCR only pages without sufficient extractable text.
            # Set ENABLE_PDF_OCR=false for machines without Vietnamese tessdata.
            if len(text) < 40 and os.getenv("ENABLE_PDF_OCR", "true").lower() == "true":
                lang = os.getenv("OCR_LANG", "vie+eng")
                tessdata = os.getenv("TESSDATA_PREFIX") or None
                try:
                    ocr_textpage = page.get_textpage_ocr(
                        language=lang, dpi=160, full=True, tessdata=tessdata
                    )
                    recognized = _clean(page.get_text("text", textpage=ocr_textpage, sort=True))
                    if len(recognized) > len(text):
                        text = recognized
                except Exception as exc:
                    # A completely image-only page must not be silently ignored.
                    # A digital page with a very short heading may keep its text.
                    if not text:
                        raise ValueError(
                            f"OCR unavailable on PDF page {index+1}; "
                            "install Tesseract language files vie+eng and set TESSDATA_PREFIX"
                        ) from exc
            total = _checked_total(total, text)
            if text:
                result.append((index + 1, text))
    return result


def _docx_pages(path: Path) -> list[tuple[int | None, str]]:
    doc = OpenDocx(str(path))
    blocks, total = [], 0
    for part in doc.iter_inner_content():
        if isinstance(part, Paragraph):
            text = _clean(part.text)
        elif isinstance(part, Table):
            text = _clean("\n".join(" | ".join(_clean(c.text) for c in r.cells) for r in part.rows))
        else:
            continue
        if text:
            total = _checked_total(total, text)
            blocks.append(text)
    return [(None, "\n\n".join(blocks))] if blocks else []


def _pptx_shape_text(shape) -> list[str]:
    pieces: list[str] = []
    if getattr(shape, "has_text_frame", False):
        text = _clean(shape.text_frame.text)
        if text:
            pieces.append(text)
    if getattr(shape, "has_table", False):
        for row in shape.table.rows:
            line = " | ".join(_clean(cell.text) for cell in row.cells)
            if line.strip(" |"):
                pieces.append(line)
    # Also collect text from grouped shapes.
    if hasattr(shape, "shapes"):
        for child in shape.shapes:
            pieces.extend(_pptx_shape_text(child))
    return pieces


def _pptx_pages(path: Path) -> list[tuple[int | None, str]]:
    from pptx import Presentation

    presentation = Presentation(str(path))
    if len(presentation.slides) > MAX_PAGES:
        raise ValueError(f"PPTX exceeds {MAX_PAGES} slides")
    result = []
    total = 0
    for slide_number, slide in enumerate(presentation.slides, 1):
        pieces = []
        for shape in slide.shapes:
            pieces.extend(_pptx_shape_text(shape))
        text = _clean("\n\n".join(pieces))
        total = _checked_total(total, text)
        if text:
            # Reuse page_number to represent the slide number for PPTX.
            result.append((slide_number, text))
    return result


def extract_pages(path: Path, source_type: str) -> list[tuple[int | None, str]]:
    if source_type == "pdf":
        return _pdf_pages(path)
    if source_type == "docx":
        return _docx_pages(path)
    if source_type == "pptx":
        return _pptx_pages(path)
    if source_type == "text":
        if path.stat().st_size > 800_000:
            raise ValueError("Text snapshot exceeds 800 KB")
        content = _clean(path.read_text(encoding="utf-8", errors="strict"))
        if len(content) > MAX_TEXT_CHARS:
            raise ValueError("Text snapshot exceeds character limit")
        return [(None, content)] if content else []
    raise ValueError("Only PDF, DOCX, PPTX and approved text snapshots can be extracted")


def _split(text: str) -> list[str]:
    parts = []
    start = 0
    while start < len(text):
        end = min(start + CHUNK_CHARS, len(text))
        if end < len(text):
            candidate = max(text.rfind("\n", start + 650, end),
                            text.rfind(" ", start + 650, end))
            if candidate > start:
                end = candidate + 1
        chunk = text[start:end].strip()
        if chunk:
            parts.append(chunk)
        if end == len(text):
            break
        start = max(start + 1, end - CHUNK_OVERLAP)
    return parts


def split_pages(pages: list[tuple[int | None, str]]) -> list[TextChunk]:
    result = [TextChunk(chunk, page) for page, content in pages for chunk in _split(_clean(content))]
    if not result:
        raise ValueError("No readable text found; check OCR/language or file contents")
    if len(result) > MAX_CHUNKS:
        raise ValueError(f"More than {MAX_CHUNKS} chunks; split the document")
    return result


def extract_chunks(path: Path, source_type: str) -> list[TextChunk]:
    return split_pages(extract_pages(path, source_type))


def extract_url_chunks(url: str) -> list[TextChunk]:
    from services.trusted_web import fetch_trusted_html
    text = fetch_trusted_html(url)
    return split_pages([(None, text)])
