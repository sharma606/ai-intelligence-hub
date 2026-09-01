from datetime import UTC, datetime
from time import struct_time

import httpx
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from app.database import Base
from app.main import analyze_document, create_preference, fetch_document_content, list_feed
from app.models import Document, Preference, Source, User
from app.schemas import AnalysisResult, PreferenceCreate
from app.services import ingestion
from app.services.ingestion import fetch_source, parse_published
from app.services.cache import AnalysisCache, analysis_cache_key
from app.services.relevance import is_relevant


# In-memory stand-in so cache tests do not need a real Redis.
class FakeRedis:
    def __init__(self):
        self.data: dict[str, str] = {}
        self.ttls: dict[str, int | None] = {}

    def get(self, key: str) -> str | None:
        return self.data.get(key)

    # ex is the TTL in seconds, same kwarg real Redis uses.
    def set(self, name: str, value: str, ex: int | None = None) -> None:
        self.data[name] = value
        self.ttls[name] = ex


# Must mention an AI-ish word. Holiday posts should not get stored.
def test_relevance_requires_ai_keyword():
    assert is_relevant("AI model release", None)
    assert is_relevant("New GPU inference platform", None)
    assert is_relevant("AI company reports new revenue", None)
    assert not is_relevant("Company holiday schedule", None)


# "Sailing" contains "ai" as letters, not as a word.
def test_relevance_does_not_match_ai_inside_another_word():
    assert not is_relevant("Sailing schedule", None)


# Older than 30 days is dropped even if the title is on-topic.
def test_relevance_rejects_old_documents():
    now = datetime(2026, 8, 16, tzinfo=UTC)
    old_date = datetime(2026, 7, 1, tzinfo=UTC)
    assert not is_relevant("New AI model", old_date, now=now)


# feedparser times are naive struct_time; we store them as UTC.
def test_parse_published_returns_utc_datetime():
    entry = {"published_parsed": struct_time((2026, 8, 14, 0, 0, 0, 0, 0, 0))}
    result = parse_published(entry)
    assert result.year == 2026
    assert result.tzinfo == UTC


# HTTP is mocked; we only care that the helper returns response.text.
def test_fetch_article_page_returns_html(monkeypatch):
    class MockResponse:
        text = "<html><article>Hello</article></html>"

        def raise_for_status(self):
            pass

    monkeypatch.setattr(httpx, "get", lambda *args, **kwargs: MockResponse())
    assert ingestion.fetch_article_page("https://example.com/article") == "<html><article>Hello</article></html>"


# Same link in a later feed should update the title, not insert row 2.
def test_repeated_ingestion_updates_by_url_without_duplicates(monkeypatch):
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    feed_versions = [
        b"""<rss><channel><item><title>AI first title</title><link>https://example.com/article</link><description>First feed text</description></item></channel></rss>""",
        b"""<rss><channel><item><title>AI updated title</title><link>https://example.com/article</link><description>Updated feed text</description></item></channel></rss>""",
    ]

    class MockResponse:
        def __init__(self, content):
            self.content = content

        def raise_for_status(self):
            pass

    with Session(engine) as session:
        source = Source(name="Test feed", type="atom", base_url="https://example.com/feed.xml")
        session.add(source)
        session.commit()
        monkeypatch.setattr(httpx, "get", lambda *args, **kwargs: MockResponse(feed_versions.pop(0)))

        first = fetch_source(session, source)
        second = fetch_source(session, source)

        documents = session.scalars(select(Document)).all()
        assert first == {"fetched": 1, "created": 1, "updated": 0}
        assert second == {"fetched": 1, "created": 0, "updated": 1}
        assert len(documents) == 1
        assert documents[0].title == "AI updated title"


# fetch-content should persist both the raw HTML and the extracted text.
def test_article_html_is_stored_on_document(monkeypatch):
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)

    with Session(engine) as session:
        document = Document(
            source_id=1,
            title="Test article",
            url="https://example.com/article",
            document_type="article",
        )
        source = Source(id=1, name="Test feed", type="atom", base_url="https://example.com/feed.xml")
        session.add_all([source, document])
        session.commit()
        monkeypatch.setattr("app.main.fetch_article_page", lambda url: "<html><article>Page</article></html>")

        result = fetch_document_content(document.id, session)

        assert result.article_html == "<html><article>Page</article></html>"
        assert result.article_text == "Page"


# Postgres should get the analysis even when Redis is disabled.
def test_analysis_is_saved_on_document(monkeypatch):
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)

    with Session(engine) as session:
        source = Source(id=1, name="Test feed", type="atom", base_url="https://example.com/feed.xml")
        document = Document(
            source_id=1,
            title="AI article",
            url="https://example.com/article",
            article_text="Article text",
            document_type="article",
        )
        session.add_all([source, document])
        session.commit()
        monkeypatch.setattr("app.main.get_analysis_cache", lambda: AnalysisCache(None))
        monkeypatch.setattr(
            "app.main.analyze_text",
            lambda text: AnalysisResult(
                summary="Short summary",
                why_it_matters="Useful context",
                topics=["inference"],
                importance=4,
            ),
        )

        result = analyze_document(document.id, session)

        assert result.summary == "Short summary"
        assert result.topics == ["inference"]
        assert result.importance == 4
        assert result.analyzed_at is not None


# Shared fixture row for the cache tests below.
def _analysis_document(session: Session) -> Document:
    source = Source(id=1, name="Test feed", type="atom", base_url="https://example.com/feed.xml")
    document = Document(
        source_id=1,
        title="AI article",
        url="https://example.com/article",
        article_text="Article text",
        document_type="article",
    )
    session.add_all([source, document])
    session.commit()
    return document


# First analyze should hit Gemini (mocked) and write Redis with a 24h TTL.
def test_analysis_cache_miss_calls_llm_and_stores_result(monkeypatch):
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    fake_redis = FakeRedis()
    calls: list[str] = []

    monkeypatch.setattr("app.main.get_analysis_cache", lambda: AnalysisCache(fake_redis))
    monkeypatch.setattr(
        "app.main.analyze_text",
        lambda text: calls.append(text) or AnalysisResult(
            summary="Short summary",
            why_it_matters="Useful context",
            topics=["inference"],
            importance=4,
        ),
    )

    with Session(engine) as session:
        document = _analysis_document(session)
        result = analyze_document(document.id, session)

        assert len(calls) == 1
        assert result.summary == "Short summary"
        cache_key = analysis_cache_key(document.id, "Article text")
        cached = fake_redis.get(cache_key)
        assert cached is not None
        assert "Short summary" in cached
        assert fake_redis.ttls[cache_key] == 86400


# Second analyze should reuse Redis and not call Gemini again.
def test_analysis_cache_hit_skips_llm(monkeypatch):
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    fake_redis = FakeRedis()
    calls: list[str] = []
    cached_result = AnalysisResult(
        summary="Cached summary",
        why_it_matters="Cached context",
        topics=["agents"],
        importance=5,
    )

    monkeypatch.setattr("app.main.get_analysis_cache", lambda: AnalysisCache(fake_redis))
    monkeypatch.setattr(
        "app.main.analyze_text",
        lambda text: calls.append(text) or cached_result,
    )

    with Session(engine) as session:
        document = _analysis_document(session)
        analyze_document(document.id, session)
        result = analyze_document(document.id, session)

        assert len(calls) == 1
        assert result.summary == "Cached summary"
        assert result.topics == ["agents"]
        assert result.importance == 5


# Key includes a hash of article_text, so a better extract must re-analyze.
def test_analysis_cache_misses_when_article_text_changes(monkeypatch):
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    fake_redis = FakeRedis()
    calls: list[str] = []

    monkeypatch.setattr("app.main.get_analysis_cache", lambda: AnalysisCache(fake_redis))
    monkeypatch.setattr(
        "app.main.analyze_text",
        lambda text: calls.append(text) or AnalysisResult(
            summary=f"Summary for {text}",
            why_it_matters="Useful context",
            topics=["inference"],
            importance=3,
        ),
    )

    with Session(engine) as session:
        document = _analysis_document(session)
        analyze_document(document.id, session)
        document.article_text = "Updated article text"
        session.commit()
        result = analyze_document(document.id, session)

        assert calls == ["Article text", "Updated article text"]
        assert result.summary == "Summary for Updated article text"


# NVDA in the title should outrank a generic AI article with the same date.
def test_feed_ranks_ticker_match_above_unrelated_article():
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    now = datetime(2026, 8, 28, tzinfo=UTC)

    with Session(engine) as session:
        user = User(name="akshay")
        source = Source(id=1, name="Test feed", type="atom", base_url="https://example.com/feed.xml")
        session.add_all([user, source])
        session.commit()
        session.add(Preference(user_id=user.id, kind="ticker", value="NVDA"))
        session.add_all(
            [
                Document(
                    source_id=1,
                    title="NVDA reports record data center revenue",
                    url="https://example.com/nvda",
                    published_at=now,
                    document_type="article",
                    created_at=now,
                    updated_at=now,
                ),
                Document(
                    source_id=1,
                    title="New AI model release",
                    url="https://example.com/model",
                    published_at=now,
                    document_type="article",
                    created_at=now,
                    updated_at=now,
                ),
            ]
        )
        session.commit()

        feed = list_feed(limit=20, offset=0, session=session)

        assert feed[0].title.startswith("NVDA")
        assert "ticker:NVDA" in feed[0].matched
        assert feed[0].score > feed[1].score


# Tickers are stored uppercase so nvda and NVDA are the same preference.
def test_create_preference_normalizes_ticker():
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)

    with Session(engine) as session:
        session.add(User(name="akshay"))
        session.commit()
        result = create_preference(PreferenceCreate(kind="ticker", value="nvda"), session)
        assert result.kind == "ticker"
        assert result.value == "NVDA"
