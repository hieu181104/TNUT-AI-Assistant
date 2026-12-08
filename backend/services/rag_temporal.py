"""Identify explicit temporal-as-of requests independently of academic years.

A tuition question about an *academic year* is not evidence that the user
wants the state of the database at the beginning of that year.
"""
from __future__ import annotations

import re
from datetime import date

SCHOOL_YEAR = re.compile(r'\bnăm\s*học\s*(20\d\d)\s*[-–—/]\s*(20\d\d)\b', re.I)
HUMAN_DATE = re.compile(r'\b(\d{1,2})[/-](\d{1,2})[/-](20\d\d)\b')
ISO_DATE = re.compile(r'\b(20\d\d)-(\d{2})-(\d{2})\b')
# Dates attached to a document title ("Quyết định ngày ...") are not as-of requests.
AS_OF_INTENT = re.compile(
    r'(?:tra\s*cứu\s*lịch\s*sử|tại\s*ngày|tính\s*đến\s*ngày|'
    r'vào\s*thời\s*điểm|tại\s*thời\s*điểm|ở\s*thời\s*điểm|'
    r'tại\s*mốc\s*ngày|theo\s*mốc\s*ngày)', re.I)


def extract_academic_year(question: str) -> str | None:
    match = SCHOOL_YEAR.search(question)
    if match and int(match[2]) == int(match[1]) + 1:
        return f'{match[1]}-{match[2]}'
    return None


def infer_historical_date(question: str, today: date) -> date | None:
    """Infer only when users *explicitly* request an as-of snapshot.

    UI-selected ``as_of`` is handled separately, by the API. Cohort, issued
    date and academic year never by themselves imply a publication cutoff.
    """
    intent = AS_OF_INTENT.search(question)
    if not intent:
        return None
    # Allow a few words between the intent and requested date.
    tail = question[intent.end():intent.end()+85]
    iso = ISO_DATE.search(tail)
    human = HUMAN_DATE.search(tail) if iso is None else None
    try:
        if iso:
            result = date(int(iso[1]), int(iso[2]), int(iso[3]))
        elif human:
            result = date(int(human[3]), int(human[2]), int(human[1]))
        else:
            return None
    except ValueError:
        return None
    return result if result <= today else None


# A reference to a historical policy or admissions YEAR is not the same as a
# request to reconstruct what was already published on a precise date.
_ARCHIVE_INTENT = re.compile(
    r'\b(?:trước\s+đây|trước\s+kia|đã\s+hết\s+(?:hạn|hiệu\s+lực)|'
    r'quy\s+định\s+cũ|văn\s+bản\s+cũ|năm\s+trước)\b', re.I)
_CALENDAR_YEAR = re.compile(
    r'\b(?:tuyển\s+sinh|chỉ\s+tiêu|nhập\s+học|học\s+phí|thông\s+báo|'
    r'quy\s+định|chính\s+sách|học\s+bổng)\b.{0,65}?\bnăm\s*(20\d{2})\b',
    re.I,
)

def retrospective_window(question: str, academic_year: str | None,
                         today: date) -> tuple[date, date] | None:
    """Opt into retired-but-previously-published evidence only for past topics.

    No inferred publication cutoff: explicit ``as_of`` retains its distinct
    audited semantics. Broad current questions never see retired documents.
    """
    if academic_year:
        match = re.fullmatch(r'(20\d{2})-(20\d{2})', academic_year.strip())
        if match and int(match[2]) == int(match[1]) + 1:
            start, end = date(int(match[1]), 9, 1), date(int(match[2]), 8, 31)
            if end < today:
                return start, end
    year = _CALENDAR_YEAR.search(question or '')
    if year and 2000 <= int(year[1]) < today.year:
        return date(int(year[1]), 1, 1), date(int(year[1]), 12, 31)
    if _ARCHIVE_INTENT.search(question or ''):
        return date(2000, 1, 1), today
    return None
