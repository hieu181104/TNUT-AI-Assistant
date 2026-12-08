### Ngữ cảnh trò chuyện gửi tới LLM
from __future__ import annotations

import re
from dataclasses import dataclass

from services.rag_temporal import extract_academic_year

_COHORT = re.compile(r"(?<![\w])K\s*(\d{2,3})\b|\bkh[oó]a\s*(?:K\s*)?(\d{2,3})\b", re.I)
_FOLLOWUP_START = re.compile(
    r"^(?:thế\s+còn|vậy\s+còn|còn|vậy|thế|đối\s+với|trường\s+hợp|"
    r"nếu|với|như\s+vậy|cụ\s+thể\s+hơn|nói\s+rõ\s+hơn|"
    r"giải\s+thích\s+thêm|mức\s+đó|điều\s+đó)\b", re.I)
_SHORT_FOLLOWUP = re.compile(
    r"^(?:(?:K\s*\d{2,3})|(?:năm\s+học\s+20\d{2}\s*[-–—/]\s*20\d{2}))"
    r"\s*(?:(?:thì\s+sao|như\s+thế\s+nào|bao\s+nhiêu|thì\s+thế\s+nào))?\s*\??$", re.I)
_TOPIC_PATTERNS = (
    ("mức học phí", re.compile(r"học\s*phí|tiền\s*học\s*phí", re.I)),
    ("phương thức xét tuyển", re.compile(r"xét\s*tuyển|tuyển\s*sinh|phương\s*thức\s*tuyển", re.I)),
    ("đăng ký học phần", re.compile(r"đăng\s*ký\s*học|đăng\s*ký\s*tín\s*chỉ", re.I)),
    ("học bổng", re.compile(r"học\s*bổng", re.I)),
    ("lịch thi", re.compile(r"lịch\s*thi|kỳ\s*thi", re.I)),
    ("ký túc xá", re.compile(r"ký\s*túc\s*xá|kí\s*túc\s*xá", re.I)),
)
_KNOWN_GROUPS = (
    "Kinh tế công nghiệp", "Quản lý công nghiệp", "Ngôn ngữ Anh",
    "kỹ thuật", "công nghệ",
)
_STUDY_MODES = (
    "vừa làm vừa học", "đại học chính quy", "đào tạo từ xa", "chính quy",
)


@dataclass(frozen=True)
class MinimalQuestion:
    search_question: str
    academic_year: str | None
    cohort: str | None
    major_group: str | None
    inherited_fields: tuple[str, ...] = ()


def _topic(text: str) -> str | None:
    for name, pattern in _TOPIC_PATTERNS:
        if pattern.search(text):
            return name
    return None


def _cohort(text: str) -> str | None:
    for match in _COHORT.finditer(text):
        suffix = text[match.end():]
        if re.match(r"\s*(?:trở\s+về\s+trước|đổ\s+về\s+trước|trở\s+lên)", suffix, re.I):
            continue  # A range is not a personal cohort.
        return f"K{int(match.group(1) or match.group(2))}"
    return None


def _known_group(text: str) -> str | None:
    lowered = text.casefold()
    for group in _KNOWN_GROUPS:
        if group.casefold() in lowered:
            return group
    return None


def _study_mode(text: str) -> str | None:
    lowered = text.casefold()
    for mode in _STUDY_MODES:
        if mode.casefold() in lowered:
            return mode
    return None


def needs_previous_context(question: str) -> bool:
    """Only short, elliptical questions can inherit previous user metadata."""
    text = question.strip().rstrip("?.! ").strip()
    if _topic(text):
        return False  # Even 'Còn học phí K58?' is self-contained.
    if len(text) > 140:
        return False
    return bool(_FOLLOWUP_START.match(text) or _SHORT_FOLLOWUP.match(question.strip()))


def resolve_question(
    question: str,
    previous_user_questions: list[str] | tuple[str, ...] = (),
    *,
    academic_year: str | None = None,
    cohort: str | None = None,
    major_group: str | None = None,
) -> MinimalQuestion:
    """Return retrieval query + validated fields, never a history transcript.

    Previous questions MUST be newest-first, from the same authenticated session.
    No answer text is accepted or sent. Previous attributes are used only for a
    follow-up and only until the nearest self-contained previous user question.
    """
    current_year = extract_academic_year(question)
    current_cohort = _cohort(question)
    year = current_year or academic_year
    selected_cohort = current_cohort or cohort
    selected_group = major_group

    if not needs_previous_context(question):
        return MinimalQuestion(question, year, selected_cohort, selected_group)

    chain: list[str] = []
    previous_topic = None
    for older in previous_user_questions[:3]:
        if not isinstance(older, str) or not older.strip():
            continue
        chain.append(older)
        previous_topic = _topic(older)
        if previous_topic or not needs_previous_context(older):
            break

    # Do not inherit metadata from an unrelated or unclassified historical query.
    if not previous_topic:
        return MinimalQuestion(question, year, selected_cohort, selected_group)

    inherited: list[str] = ["topic"]
    if not year:
        for old in chain:
            old_year = extract_academic_year(old)
            if old_year:
                year = old_year
                inherited.append("academic_year")
                break
    if not selected_cohort:
        for old in chain:
            old_cohort = _cohort(old)
            if old_cohort:
                selected_cohort = old_cohort
                inherited.append("cohort")
                break

    # Preserve only a whitelist of subject/major/mode hints as *search words*.
    # Never automatically turn these hints into database scope filters.
    old_topic_question = chain[-1]
    group_hint = None if selected_group or _known_group(question) else _known_group(old_topic_question)
    mode_hint = None if _study_mode(question) else _study_mode(old_topic_question)
    hints = [previous_topic, question.strip()]
    if year and not current_year:
        hints.append(f"năm học {year}")
    if selected_cohort and not current_cohort:
        hints.append(f"khóa {selected_cohort}")
    if selected_group:
        hints.append(f"nhóm ngành {selected_group[:100]}")
    elif group_hint:
        hints.append(f"ngành {group_hint}")
    if mode_hint:
        hints.append(mode_hint)
    if group_hint:
        inherited.append("major_hint")
    if mode_hint:
        inherited.append("study_mode")
    return MinimalQuestion("; ".join(hints), year, selected_cohort, selected_group, tuple(inherited))
