from contextlib import asynccontextmanager
from datetime import UTC, datetime
import logging

import httpx
from fastapi import Depends, FastAPI, HTTPException, Query
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.database import Base, SessionLocal, engine, get_session
from app.models import Document, Preference, Source, User
from app.schemas import (
    AnalysisResult,
    DocumentRead,
    FeedItemRead,
    FetchResult,
    PreferenceCreate,
    PreferenceRead,
    SourceRead,
)
from app.seed import ensure_initial_source, ensure_initial_user
from app.services.analysis import AnalysisError, analyze_text
from app.services.article_text import extract_article_text
from app.services.cache import get_analysis_cache
from app.services.ingestion import fetch_article_page, fetch_source
from app.services.ranking import normalize_preference, rank_documents


logging.basicConfig(level=logging.INFO)


# create_all is enough while we have no migration tool. Seed the HF feed
# and default tickers so a fresh compose up has something to fetch.
@asynccontextmanager
async def lifespan(_: FastAPI):
    Base.metadata.create_all(bind=engine)
    with SessionLocal() as session:
        ensure_initial_source(session)
        ensure_initial_user(session)
    yield


app = FastAPI(title="TickerBrief", lifespan=lifespan)
logger = logging.getLogger(__name__)


# Cheap liveness check for compose / Docker.
@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


# Feeds we can poll. Right now that is just the seeded HF blog.
@app.get("/sources", response_model=list[SourceRead])
def list_sources(session: Session = Depends(get_session)):
    return session.scalars(select(Source).order_by(Source.id)).all()


# Pull the Atom feed, filter titles, upsert documents by URL.
@app.post("/sources/{source_id}/fetch", response_model=FetchResult)
def ingest_source(source_id: int, session: Session = Depends(get_session)):
    source = session.get(Source, source_id)
    if source is None:
        raise HTTPException(status_code=404, detail="Source not found")
    try:
        result = fetch_source(session, source)
    except (httpx.HTTPError, ValueError) as exc:
        raise HTTPException(status_code=502, detail=f"Source fetch failed: {exc}") from exc
    return FetchResult(source_id=source.id, **result)


# Newest first. nullslast keeps undated rows from jumping to the top.
@app.get("/documents", response_model=list[DocumentRead])
def list_documents(
    limit: int = Query(default=20, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    session: Session = Depends(get_session),
):
    statement = (
        select(Document)
        .order_by(Document.published_at.desc().nullslast(), Document.id.desc())
        .offset(offset)
        .limit(limit)
    )
    return session.scalars(statement).all()


# Personal app: one seeded user. Endpoints do not take a user id.
def _default_user(session: Session) -> User:
    user = session.scalar(select(User).order_by(User.id))
    if user is None:
        raise HTTPException(status_code=500, detail="No user has been seeded")
    return user


# Document fields plus the ranking score and which preferences hit.
def _to_feed_item(document: Document, score: float, matched: list[str]) -> FeedItemRead:
    return FeedItemRead(
        **DocumentRead.model_validate(document).model_dump(),
        score=score,
        matched=matched,
    )


# Tickers and keywords used to score the feed.
@app.get("/preferences", response_model=list[PreferenceRead])
def list_preferences(session: Session = Depends(get_session)):
    user = _default_user(session)
    return session.scalars(
        select(Preference).where(Preference.user_id == user.id).order_by(Preference.id)
    ).all()


# Add a ticker or keyword. Duplicate (kind, value) returns the existing row.
@app.post("/preferences", response_model=PreferenceRead)
def create_preference(payload: PreferenceCreate, session: Session = Depends(get_session)):
    try:
        kind, value = normalize_preference(payload.kind, payload.value)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    user = _default_user(session)
    existing = session.scalar(
        select(Preference).where(
            Preference.user_id == user.id,
            Preference.kind == kind,
            Preference.value == value,
        )
    )
    if existing is not None:
        return existing

    preference = Preference(user_id=user.id, kind=kind, value=value)
    session.add(preference)
    session.commit()
    session.refresh(preference)
    return preference


# Ranked document list. Higher score means more preference hits.
@app.get("/feed", response_model=list[FeedItemRead])
def list_feed(
    limit: int = Query(default=20, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    session: Session = Depends(get_session),
):
    user = _default_user(session)
    preferences = session.scalars(select(Preference).where(Preference.user_id == user.id)).all()
    documents = session.scalars(select(Document)).all()
    ranked = rank_documents(documents, list(preferences))
    page = ranked[offset : offset + limit]
    return [_to_feed_item(document, score, matched) for document, score, matched in page]


# One document, including html/text/analysis if we already fetched them.
@app.get("/documents/{document_id}", response_model=DocumentRead)
def get_document(document_id: int, session: Session = Depends(get_session)):
    document = session.get(Document, document_id)
    if document is None:
        raise HTTPException(status_code=404, detail="Document not found")
    return document


# Second pipeline step: download the article HTML and store readable text.
@app.post("/documents/{document_id}/fetch-content", response_model=DocumentRead)
def fetch_document_content(document_id: int, session: Session = Depends(get_session)):
    document = session.get(Document, document_id)
    if document is None:
        raise HTTPException(status_code=404, detail="Document not found")
    try:
        document.article_html = fetch_article_page(document.url)
        document.article_text = extract_article_text(document.article_html)
    except httpx.HTTPError as exc:
        raise HTTPException(status_code=502, detail=f"Article fetch failed: {exc}") from exc
    session.commit()
    session.refresh(document)
    return document


# Third step: Gemini summary. Redis is only a cache. Postgres is the source of
# truth, so we always write the result onto the document.
@app.post("/documents/{document_id}/analyze", response_model=DocumentRead)
def analyze_document(document_id: int, session: Session = Depends(get_session)):
    document = session.get(Document, document_id)
    if document is None:
        raise HTTPException(status_code=404, detail="Document not found")
    if not document.article_text:
        raise HTTPException(status_code=400, detail="Fetch article content before analysis")

    cache = get_analysis_cache()
    result: AnalysisResult | None = cache.get_analysis(document.id, document.article_text)
    if result is None:
        try:
            result = analyze_text(document.article_text)
        except AnalysisError as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc
        cache.set_analysis(document.id, document.article_text, result)

    document.summary = result.summary
    document.why_it_matters = result.why_it_matters
    document.topics = result.topics
    document.importance = result.importance
    document.analyzed_at = datetime.now(UTC)
    session.commit()
    session.refresh(document)
    return document
