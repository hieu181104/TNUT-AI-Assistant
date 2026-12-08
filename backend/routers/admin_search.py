from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field, ConfigDict
from sqlalchemy.orm import Session

from db_session import get_db
from models.entities import User
from routers.auth import get_current_admin
from services.semantic_search import SearchContext, search_chunks

router = APIRouter(prefix="/admin/search", tags=["Admin - Semantic Search"])
DB = Annotated[Session, Depends(get_db)]
Admin = Annotated[User, Depends(get_current_admin)]


class SearchRequest(BaseModel):
    question: str = Field(min_length=1, max_length=2000)
    top_k: int = Field(default=5, ge=1, le=20)
    academic_year: str | None = Field(default=None, max_length=9)
    cohort: str | None = Field(default=None, max_length=20)
    major_group: str | None = Field(default=None, max_length=100)


class SearchItem(BaseModel):
    model_config = ConfigDict(from_attributes=True)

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


class SearchResponse(BaseModel):
    question: str
    total: int
    results: list[SearchItem]


@router.post("/preview", response_model=SearchResponse)
def preview_search(payload: SearchRequest, db: DB, _admin: Admin):
    hits = search_chunks(
        db,
        payload.question,
        top_k=payload.top_k,
        context=SearchContext(
            academic_year=payload.academic_year,
            cohort=payload.cohort,
            major_group=payload.major_group,
        ),
    )
    return SearchResponse(
        question=payload.question,
        total=len(hits),
        results=[SearchItem.model_validate(hit) for hit in hits],
    )
