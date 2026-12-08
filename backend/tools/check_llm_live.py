"""Live check of the LLM answer path (uses your real Groq key; costs ~5-8K tokens).

CMD (from the backend folder, venv active):
    python -m tools.check_llm_live            # full answer-path check (~5-8K tokens)
    python -m tools.check_llm_live --probe    # tiny calls: which Groq JSON mode works (~2K tokens)

It does NOT touch the database. It sends synthetic sources (fake numbers, only to
test formatting) through the real generate_answer() and reports whether a list
answer comes back complete, how many tokens were used, and whether .env is sane.
"""
import logging
import os
import re
import sys
import time
from pathlib import Path
from types import SimpleNamespace

BACKEND = Path(__file__).resolve().parents[1]

MAJORS = [
    "Công nghệ thông tin", "Kỹ thuật cơ khí", "Kỹ thuật điện", "Kỹ thuật điều khiển và tự động hóa",
    "Kỹ thuật điện tử - viễn thông", "Kỹ thuật ô tô", "Kỹ thuật vật liệu", "Kỹ thuật xây dựng",
    "Quản lý công nghiệp", "Kế toán", "Kỹ thuật môi trường", "Logistics và quản lý chuỗi cung ứng",
    "Kỹ thuật cơ điện tử", "Khoa học dữ liệu", "Trí tuệ nhân tạo", "Kỹ thuật công nghiệp",
    "Quản trị kinh doanh", "Tài chính - Ngân hàng", "Kỹ thuật hóa học", "Công nghệ chế tạo máy",
]


def check_env_file() -> list[str]:
    problems = []
    env = BACKEND / ".env"
    if not env.exists():
        return [f"Không thấy file {env}"]
    for number, line in enumerate(env.read_text(encoding="utf-8").splitlines(), 1):
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        # two settings glued on one line, e.g. ...openai/v1LLM_MAX_TOKENS=750
        if re.search(r"=.*[a-z0-9/\"']([A-Z][A-Z0-9_]{3,})=", stripped):
            problems.append(f".env dòng {number}: có vẻ 2 biến dính vào nhau -> tách thành 2 dòng")
    return problems


def probe() -> int:
    """Try the same tiny request in 5 provider configurations and print what comes back."""
    import json

    sys.path.insert(0, str(BACKEND))
    from services import rag_llm

    key, model, base_url = rag_llm.llm_configuration()
    client = rag_llm._cached_client(key, base_url)
    system = ("Bạn là trợ lý. Chỉ dùng retrieved_sources. Trả đúng một JSON object với answer_status "
              "('answered'), answer (string, ghi [n] sau thông tin) và source_numbers (mảng số nguyên).")
    user = json.dumps({"question": "Năm 2026 có mấy phương thức xét tuyển?",
                       "retrieved_sources": [{"number": 1, "content": "Năm 2026 xét tuyển theo 4 phương thức."}]},
                      ensure_ascii=False)
    schema = {"type": "json_schema", "json_schema": {"name": "t", "strict": True, "schema": rag_llm.TNUT_ANSWER_SCHEMA}}
    variants = [
        ("A strict schema + reasoning_effort=none", {"response_format": schema, "reasoning_effort": "none"}),
        ("B strict schema, no reasoning_effort   ", {"response_format": schema}),
        ("C json_object + reasoning_effort=none  ", {"response_format": {"type": "json_object"}, "reasoning_effort": "none"}),
        ("D plain text + reasoning_effort=none   ", {"reasoning_effort": "none"}),
        ("E plain text, no reasoning_effort      ", {}),
    ]
    print(f"MODEL={model}  BASE_URL={base_url}\n")
    for name, extra in variants:
        try:
            response = client.chat.completions.create(
                model=model, temperature=0.1, max_tokens=400,
                messages=[{"role": "system", "content": system}, {"role": "user", "content": user}], **extra)
            choice = response.choices[0]
            text = choice.message.content or ""
            tokens = getattr(getattr(response, "usage", None), "completion_tokens", None)
            print(f"{name} -> OK  finish={choice.finish_reason} out_tokens={tokens} chars={len(text)}")
            print("     ", text[:140].replace("\n", " "))
        except Exception as exc:  # noqa: BLE001
            print(f"{name} -> LỖI {type(exc).__name__}: {str(exc)[:260]}")
        time.sleep(1)
    return 0


def main() -> int:
    if "--probe" in sys.argv:
        return probe()
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    sys.path.insert(0, str(BACKEND))
    from services import rag_llm

    for problem in check_env_file():
        print("CẢNH BÁO:", problem)

    try:
        _key, model, base_url = rag_llm.llm_configuration()
    except rag_llm.LLMConfigurationError as exc:
        print("LỖI CẤU HÌNH:", exc)
        return 2
    print(f"MODEL={model} BASE_URL={base_url}")
    for name in ("LLM_MAX_TOKENS", "LLM_LIST_MAX_TOKENS", "LLM_GROQ_OUTPUT_CAP",
                 "LLM_RAG_CONTEXT_CHARS", "LLM_LIST_CONTEXT_CHARS", "LLM_JSON_MODE"):
        print(f"  {name} = {os.getenv(name, '(mặc định trong code)')}")

    table = "\n".join(
        f"{i}. Mã ngành 74{8000 + i}: {name} - {60 + i * 5} chỉ tiêu" for i, name in enumerate(MAJORS, 1)
    )
    hit = SimpleNamespace(
        document_title="Ngành và chỉ tiêu tuyển sinh năm 2026 (DỮ LIỆU KIỂM THỬ)", document_number=None,
        version_no=1, page_number=1, section_reference=None, scope_description=None,
        effective_from=None, effective_to=None,
        content="Danh sách ngành và chỉ tiêu tuyển sinh đại học chính quy năm 2026:\n" + table,
    )
    other = SimpleNamespace(
        document_title="Phương thức xét tuyển 2026 (DỮ LIỆU KIỂM THỬ)", document_number=None,
        version_no=1, page_number=1, section_reference=None, scope_description=None,
        effective_from=None, effective_to=None,
        content="Năm 2026 xét tuyển theo 4 phương thức: điểm thi tốt nghiệp THPT, học bạ, V-SAT, xét tuyển thẳng.",
    )

    failures = 0
    for question in ("Các ngành tuyển sinh năm 2026", "Năm 2026 có những phương thức xét tuyển nào?"):
        print("\n" + "=" * 70 + f"\nCÂU HỎI: {question}")
        started = time.perf_counter()
        try:
            result = rag_llm.generate_answer(question, [hit, other], [], {})
        except Exception as exc:  # noqa: BLE001
            print(f"THẤT BẠI: {type(exc).__name__}: {str(exc)[:300]}")
            failures += 1
            continue
        print(f"({time.perf_counter() - started:.1f}s, status={result.answer_status}, nguồn={result.source_numbers})")
        print(result.answer)
        if rag_llm.is_list_question(question):
            missing = [m for m in MAJORS if m not in result.answer]
            truncated_note = "chưa hiển thị hết" in result.answer
            print(f"\n=> Có {len(MAJORS) - len(missing)}/{len(MAJORS)} ngành trong câu trả lời; "
                  f"ghi chú cắt bớt: {'CÓ' if truncated_note else 'không'}")
            if missing:
                failures += 1
    print("\nKẾT QUẢ:", "ĐẠT" if failures == 0 else f"CÓ {failures} VẤN ĐỀ (xem log phía trên)")
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
