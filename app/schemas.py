from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field


# from_attributes lets FastAPI return SQLAlchemy models directly.
class SourceRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    name: str
    type: str
    base_url: str


# API shape for a document. Includes body and analysis fields when present.
class DocumentRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    source_id: int
    title: str
    url: str
    author: str | None
    published_at: datetime | None
    article_html: str | None
    article_text: str | None
    summary: str | None
    why_it_matters: str | None
    topics: list[str] | None
    importance: int | None
    analyzed_at: datetime | None
    document_type: str
    created_at: datetime
    updated_at: datetime


# Counts from one feed pull. fetched is every entry, not only the ones we kept.
class FetchResult(BaseModel):
    source_id: int
    fetched: int
    created: int
    updated: int


# Also used as Gemini's response_schema so the model has to return this shape.
class AnalysisResult(BaseModel):
    summary: str
    why_it_matters: str
    topics: list[str]
    importance: int = Field(ge=1, le=5)


# One saved ticker or keyword for the ranked feed.
class PreferenceRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    user_id: int
    kind: str
    value: str


# POST body for adding a preference. kind is ticker or keyword.
class PreferenceCreate(BaseModel):
    kind: str
    value: str = Field(min_length=1, max_length=255)


# A document plus the ranking score and which preferences matched.
class FeedItemRead(DocumentRead):
    score: float
    matched: list[str]
