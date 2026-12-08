from dataclasses import dataclass
import re
from datetime import date, datetime, timedelta, timezone
from uuid import UUID

from sqlalchemy import Integer, and_, cast, exists, func, or_, select, true
from sqlalchemy.orm import Session

from models.entities import (Document, DocumentChunk, DocumentScope,
                             DocumentProcessingJob, RagLifecycleEvent)
from services.embedding_service import embed_texts
from services.rag_history import (ACTIVE_ACTIONS, eligible_snapshot, end_of_day_utc,
    scope_label, valid_on_date, valid_during_window)

VN_TZ = timezone(timedelta(hours=7))


@dataclass(frozen=True)
class SearchContext:
    academic_year: str | None = None
    cohort: str | None = None
    major_group: str | None = None
    as_of: date | None = None
    archive_window: tuple[date, date] | None = None

    def normalized(self) -> "SearchContext":
        def clean(value: str | None) -> str | None:
            return value.strip() or None if value is not None else None
        return SearchContext(
            academic_year=clean(self.academic_year),
            cohort=clean(self.cohort),
            major_group=clean(self.major_group),
            as_of=self.as_of,
            archive_window=self.archive_window,
        )

    @property
    def broad(self) -> bool:
        return not any((self.academic_year, self.cohort, self.major_group))


@dataclass(frozen=True)
class SearchHit:
    chunk_id: UUID
    document_id: UUID
    document_title: str
    document_number: str | None
    version_no: int
    page_number: int | None
    section_reference: str | None
    content: str
    cosine_distance: float
    cosine_similarity: float
    source_url: str | None = None
    scope_description: str | None = None
    effective_from: date | None = None
    effective_to: date | None = None
    is_historical: bool = False


def _scope_field_match(column, value: str | None, *, cohort: bool = False):
    unrestricted = or_(column.is_(None), func.btrim(column) == "")
    # If a cohort/major was not specified, include all those groups and let
    # the answer name each scope. Unspecified does not mean unrestricted rule.
    if value is None:
        return true()
    exact = func.lower(func.btrim(column)) == value.casefold()
    if not cohort:
        return or_(unrestricted, exact)
    import re
    match = re.fullmatch(r'[Kk]\s*(\d{2,3})', value)
    if not match:
        return or_(unrestricted, exact)
    # PostgreSQL regex guards numeric parsing; unknown expressions are never
    # broadly matched. Literal cohort ranges are evaluated in the query layer,
    # not left to a prompt instruction the LLM may never get to see.
    number = int(match[1])
    bound = cast(func.substring(column, r'\d{2,3}'), Integer)
    earlier = and_(column.op('~*')(
        r'^\s*k\s*\d{2,3}\s*(?:trở\s+về\s+trước|đổ\s+về\s+trước)\s*$'),
        bound >= number)
    later = and_(column.op('~*')(
        r'^\s*k\s*\d{2,3}\s*trở\s+lên\s*$'),
        bound <= number)
    return or_(unrestricted, exact, earlier, later)


def _current_scope_filter(context: SearchContext):
    # Without a personal context, general questions should include ALL valid
    # specific-scope docs so the assistant can summarize the whole table.
    valid_rule = or_(
        func.nullif(func.btrim(DocumentScope.academic_year), '').is_not(None),
        func.nullif(func.btrim(DocumentScope.cohort), '').is_not(None),
        func.nullif(func.btrim(DocumentScope.major_group), '').is_not(None),
    )
    if context.broad:
        matching = valid_rule
    else:
        matching = and_(valid_rule,
            _scope_field_match(DocumentScope.academic_year, context.academic_year),
            _scope_field_match(DocumentScope.cohort, context.cohort, cohort=True),
            _scope_field_match(DocumentScope.major_group, context.major_group))
    scope_match = exists(select(DocumentScope.id).where(
        DocumentScope.document_id == Document.id, matching))
    return or_(Document.scope_type == 'general',
               and_(Document.scope_type == 'specific', scope_match))


def _academic_year_interval(value: str | None) -> tuple[date, date] | None:
    """Standard Vietnamese academic year, inclusive September--August."""
    if not value:
        return None
    import re
    match = re.fullmatch(r'(20\d{2})-(20\d{2})', value)
    if not match or int(match[2]) != int(match[1]) + 1:
        return None
    return date(int(match[1]), 9, 1), date(int(match[2]), 8, 31)


def _eligibility_filters(context: SearchContext):
    # Queries about a *past academic year* still use currently published
    # evidence; never silently switch to the archive "as-of" search. Filter
    # by the requested academic year's effective interval, not today's date.
    if context.as_of is None:
        today = datetime.now(VN_TZ).date()
        period = context.archive_window or _academic_year_interval(context.academic_year)
        start, end = period if period else (today, today)
        return (
            Document.status == 'ready',
            Document.is_active.is_(True),
            DocumentChunk.is_active.is_(True),
            or_(Document.effective_from.is_(None), Document.effective_from <= end),
            or_(Document.effective_to.is_(None), Document.effective_to >= start),
            _current_scope_filter(context),
        )

    # For an historical date do NOT use current activation/status/chunk flags.
    # A version is eligible only if its *last recorded* lifecycle event at
    # that date is publish/activate. Old manual docs without audit history are
    # deliberately excluded (cannot establish their past publication state).
    cutoff = end_of_day_utc(context.as_of)
    last_action = (select(RagLifecycleEvent.action)
        .where(RagLifecycleEvent.document_id == Document.id,
               RagLifecycleEvent.created_at < cutoff)
        .order_by(RagLifecycleEvent.created_at.desc(), RagLifecycleEvent.id.desc())
        .limit(1).correlate(Document).scalar_subquery())
    last_successful_job = (select(DocumentProcessingJob.id)
        .where(DocumentProcessingJob.document_id == Document.id,
               DocumentProcessingJob.status == 'success',
               DocumentProcessingJob.finished_at < cutoff)
        .order_by(DocumentProcessingJob.finished_at.desc(),
                  DocumentProcessingJob.created_at.desc())
        .limit(1).correlate(Document).scalar_subquery())
    return (
        Document.created_at < cutoff,
        last_action.in_(tuple(ACTIVE_ACTIONS)),
        DocumentChunk.processing_job_id == last_successful_job,
    )


def _prefer_academic_year(rows, context: SearchContext):
    """Small relevance bonus for exact school-year titles, never a hard filter.

    Semantic distance remains the main relevance signal. This reduces the
    chance that a tuition decree with the exact year in its title is displaced
    by an otherwise similar decree from a different academic year.
    """
    if not context.academic_year:
        return rows
    return sorted(rows, key=lambda r: float(r.distance) - (
        0.06 if context.academic_year in (r.document_title or '') else 0.0))


# Vector similarity alone often ranks the newer K62 formula above the
# "K61 trở về trước" rates when a student asks about K58. Boost passages
# containing a matching *published range heading* within already eligible
# search results. Never invent a mapping or broaden publication filters.
_TUITION_INTENT = re.compile(r"học\s*phí|mức\s*thu\s*học\s*phí", re.I)
_COHORT_LABEL = re.compile(r"\bK\s*(\d{2,3})\b", re.I)
_COHORT_RANGE = re.compile(
    r"\bK\s*(\d{2,3})\s*(trở\s+về\s+trước|đổ\s+về\s+trước|trở\s+lên)",
    re.I,
)


def _matching_cohort_evidence(content: str, cohort: int) -> tuple[bool, bool]:
    """(matching label/range, contains an explicit cohort label)."""
    content = content or ""
    mentioned = bool(_COHORT_LABEL.search(content))
    for match in _COHORT_RANGE.finditer(content):
        bound = int(match.group(1))
        direction = match.group(2).casefold()
        if (("trước" in direction and cohort <= bound) or
                ("lên" in direction and cohort >= bound)):
            return True, mentioned
    # Only exact labels are eligible for direct cohort matches. A passage
    # naming K62 alone is NOT the same as one covering K58.
    return any(int(match.group(1)) == cohort
               for match in _COHORT_LABEL.finditer(content)), mentioned


def _prefer_tuition_cohort(rows, context: SearchContext, question: str):
    """Soft rerank of policy passages; existing eligibility still applies."""
    cohort_match = _COHORT_LABEL.fullmatch(context.cohort or "")
    if not cohort_match or not _TUITION_INTENT.search(question or ""):
        return rows
    cohort = int(cohort_match.group(1))

    def score(row):
        matched, mentioned = _matching_cohort_evidence(row.content, cohort)
        tuition_bonus = 0.14 if matched else (-0.03 if mentioned else 0)
        year_bonus = (0.06 if context.academic_year and
                      context.academic_year in (row.document_title or "") else 0)
        return float(row.distance) - tuition_bonus - year_bonus

    return sorted(rows, key=score)


def _diversify(rows, limit):
    """Prioritize different sources, then fill by similarity within each source."""
    chosen, seen, used_ids = [], set(), set()
    for row in rows:
        if row.document_id not in seen:
            chosen.append(row)
            seen.add(row.document_id)
            used_ids.add(row.chunk_id)
        if len(chosen) == limit:
            return chosen
    for row in rows:
        if row.chunk_id not in used_ids:
            chosen.append(row)
        if len(chosen) == limit:
            break
    return chosen


def _retired_publication_filters():
    """Inactive versions are safe for retrospective topics only when audited.

    Deactivation (typically replacement/expiration) is accepted; an explicit
    withdrawal is *not* accepted. Never use unchecked pending or failed chunks.
    """
    last_action = (select(RagLifecycleEvent.action)
        .where(RagLifecycleEvent.document_id == Document.id)
        .order_by(RagLifecycleEvent.created_at.desc(), RagLifecycleEvent.id.desc())
        .limit(1).correlate(Document).scalar_subquery())
    last_successful_job = (select(DocumentProcessingJob.id)
        .where(DocumentProcessingJob.document_id == Document.id,
               DocumentProcessingJob.status == 'success')
        .order_by(DocumentProcessingJob.finished_at.desc(),
                  DocumentProcessingJob.created_at.desc())
        .limit(1).correlate(Document).scalar_subquery())
    return and_(
        Document.is_active.is_(False),
        Document.status.in_(('ready', 'archived')),
        last_action == 'deactivate',
        DocumentChunk.processing_job_id == last_successful_job,
    )


def _choose_list_rows(rows, limit):
    """Keep multiple passages from relevant documents for enumeration.

    Search relevance is still used, but a one-chunk-per-document rule hides
    most of a long table. A bounded 3 passages/document prevents one huge PDF
    from crowding out every other source. This is NOT proof of full coverage.
    """
    chosen, per_doc = [], {}
    for row in rows:
        count = per_doc.get(row.document_id, 0)
        if count < 3:
            chosen.append(row)
            per_doc[row.document_id] = count + 1
        if len(chosen) >= limit:
            return chosen
    for row in rows:
        if row.chunk_id not in {hit.chunk_id for hit in chosen}:
            chosen.append(row)
        if len(chosen) >= limit:
            break
    return chosen


def search_chunks(db: Session, question: str, *, top_k: int = 5,
                  context: SearchContext | None = None,
                  list_mode: bool = False) -> list[SearchHit]:
    question = question.strip()
    if not question or len(question) > 2000:
        raise ValueError('Question must be between 1 and 2000 characters')
    if not 1 <= top_k <= 20:
        raise ValueError('top_k must be between 1 and 20')
    context = (context or SearchContext()).normalized()
    filters = _eligibility_filters(context)
    if context.as_of is None and context.archive_window is not None:
        # Keep ordinary eligibility unchanged for current questions.
        filters = (or_(and_(*filters), _retired_publication_filters()),)
    eligible_chunk = db.scalar(
        select(DocumentChunk.id).join(Document, DocumentChunk.document_id == Document.id)
        .where(*filters).limit(1))
    if eligible_chunk is None:
        return []

    vector = embed_texts([question], batch_size=1)[0]
    distance = DocumentChunk.embedding.cosine_distance(vector).label('distance')
    stmt = (select(
            DocumentChunk.id.label('chunk_id'), DocumentChunk.content,
            DocumentChunk.page_number, DocumentChunk.section_reference,
            Document.id.label('document_id'), Document.title.label('document_title'),
            Document.document_number, Document.version_no, Document.source_url,
            Document.effective_from, Document.effective_to,
            Document.is_active.label('currently_active'), distance,
        ).join(Document, DocumentChunk.document_id == Document.id)
        .where(*filters)
        .order_by(distance.asc(), DocumentChunk.id.asc())
        .limit(min(140, top_k * 12) if (context.as_of is not None or context.archive_window)
               else min(100, top_k * 8)))
    rows = db.execute(stmt).all()
    if not rows:
        return []
    ids = set(row.document_id for row in rows)
    labels = {}
    retrospective_ids = set()
    if context.as_of is None and context.archive_window is not None:
        window_start, window_end = context.archive_window
        # Read ONLY the last *approved publication* snapshot, not today's
        # mutable scope/dates. SQL has already excluded withdrawn versions.
        for doc_id in {r.document_id for r in rows if not r.currently_active}:
            event = db.scalar(select(RagLifecycleEvent)
                .where(RagLifecycleEvent.document_id == doc_id,
                       RagLifecycleEvent.action.in_(tuple(ACTIVE_ACTIONS)))
                .order_by(RagLifecycleEvent.created_at.desc(),
                          RagLifecycleEvent.id.desc()).limit(1))
            if event is not None:
                labels[doc_id] = event.scope_snapshot
        filtered = []
        for row in rows:
            if row.currently_active:
                filtered.append(row)
            elif row.document_id in labels and (
                eligible_snapshot(labels[row.document_id], context) and
                valid_during_window(labels[row.document_id], window_start, window_end,
                                    row.effective_from, row.effective_to)
            ):
                filtered.append(row)
                retrospective_ids.add(row.document_id)
        rows = filtered
    if context.as_of is not None:
        cutoff = end_of_day_utc(context.as_of)
        for doc_id in ids:
            event = db.scalar(select(RagLifecycleEvent)
                .where(RagLifecycleEvent.document_id == doc_id,
                       RagLifecycleEvent.created_at < cutoff)
                .order_by(RagLifecycleEvent.created_at.desc(), RagLifecycleEvent.id.desc())
                .limit(1))
            if event and event.action in ACTIVE_ACTIONS:
                labels[doc_id] = event.scope_snapshot
        rows = [r for r in rows if r.document_id in labels and
                eligible_snapshot(labels[r.document_id], context) and
                valid_on_date(labels[r.document_id],context.as_of,
                              r.effective_from,r.effective_to)]
        scopes = {doc_id: scope_label(snapshot) for doc_id, snapshot in labels.items()}
    else:
        scopes = {doc_id: 'Ngừng kích hoạt; thông tin lịch sử — ' + scope_label(labels[doc_id])
                  for doc_id in retrospective_ids}
        rules = db.execute(select(DocumentScope).where(
            DocumentScope.document_id.in_(ids - retrospective_ids))).scalars().all()
        for rule in rules:
            parts = [f'{k}={v}' for k,v in (
                ('Năm học',rule.academic_year),('Khóa',rule.cohort),
                ('Nhóm ngành',rule.major_group)) if v]
            if parts:
                scopes[rule.document_id] = (scopes.get(rule.document_id, '') +
                                            ('; ' if scopes.get(rule.document_id) else '') +
                                            ', '.join(parts))[:500]
    rows = _prefer_academic_year(rows, context)
    rows = _prefer_tuition_cohort(rows, context, question)
    rows = (_choose_list_rows(rows, top_k) if list_mode
            else (_diversify(rows, top_k) if context.broad else rows[:top_k]))
    return [SearchHit(
        chunk_id=r.chunk_id, document_id=r.document_id,
        document_title=r.document_title, document_number=r.document_number,
        version_no=r.version_no, page_number=r.page_number,
        section_reference=r.section_reference, content=r.content,
        cosine_distance=float(r.distance), cosine_similarity=1.0-float(r.distance),
        source_url=r.source_url, scope_description=scopes.get(r.document_id),
        effective_from=r.effective_from, effective_to=r.effective_to,
        is_historical=r.document_id in retrospective_ids)
        for r in rows]
