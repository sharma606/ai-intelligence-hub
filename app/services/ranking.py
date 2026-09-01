from datetime import UTC, datetime, timedelta

from app.models import Document, Preference
from app.services.relevance import contains_term


TICKER_WEIGHT = 3.0
KEYWORD_WEIGHT = 1.0
TOPIC_WEIGHT = 0.5
RECENCY_DAYS = 30
ALLOWED_PREFERENCE_KINDS = {"ticker", "keyword"}


# Lowercase kind, strip value. Tickers are stored uppercase.
def normalize_preference(kind: str, value: str) -> tuple[str, str]:
    kind = kind.strip().lower()
    value = value.strip()
    if kind not in ALLOWED_PREFERENCE_KINDS:
        raise ValueError("kind must be ticker or keyword")
    if not value:
        raise ValueError("value is required")
    if kind == "ticker":
        return kind, value.upper()
    return kind, value.casefold()


# Title + topics + summary. That is what we match preferences against.
def _haystack(document: Document) -> str:
    parts = [document.title]
    if document.topics:
        parts.extend(document.topics)
    if document.summary:
        parts.append(document.summary)
    return " ".join(parts)


# 1.0 if published today, 0.0 at RECENCY_DAYS old. Missing dates get a
# small bump so undated rows are not ranked above a fresh match.
def recency_score(published_at: datetime | None, now: datetime) -> float:
    if published_at is None:
        return 0.2
    if published_at.tzinfo is None:
        published_at = published_at.replace(tzinfo=UTC)
    age = now - published_at
    if age < timedelta(0):
        return 1.0
    fraction = 1 - (age / timedelta(days=RECENCY_DAYS))
    return max(0.0, min(1.0, fraction))


# Recency plus ticker/keyword hits. Returns the score and labels.
def score_document(
    document: Document,
    preferences: list[Preference],
    *,
    now: datetime | None = None,
) -> tuple[float, list[str]]:
    current_time = now or datetime.now(UTC)
    text = _haystack(document)
    matched: list[str] = []
    match_points = 0.0

    for preference in preferences:
        if not contains_term(text, preference.value):
            continue
        label = f"{preference.kind}:{preference.value}"
        if label in matched:
            continue
        matched.append(label)
        if preference.kind == "ticker":
            match_points += TICKER_WEIGHT
        else:
            match_points += KEYWORD_WEIGHT
            if document.topics and any(contains_term(topic, preference.value) for topic in document.topics):
                match_points += TOPIC_WEIGHT

    return recency_score(document.published_at, current_time) + match_points, matched


# Sort key helper: missing dates sink below dated ones.
def _sort_published(published_at: datetime | None) -> datetime:
    if published_at is None:
        return datetime.min.replace(tzinfo=UTC)
    if published_at.tzinfo is None:
        return published_at.replace(tzinfo=UTC)
    return published_at


# Highest score first. Tie-break on published_at so newer articles win ties.
def rank_documents(
    documents: list[Document],
    preferences: list[Preference],
    *,
    now: datetime | None = None,
) -> list[tuple[Document, float, list[str]]]:
    current_time = now or datetime.now(UTC)
    ranked = [
        (document, *score_document(document, preferences, now=current_time))
        for document in documents
    ]
    ranked.sort(
        key=lambda item: (item[1], _sort_published(item[0].published_at)),
        reverse=True,
    )
    return ranked
