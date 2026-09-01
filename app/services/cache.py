import hashlib
import logging
import os

from redis import Redis

from app.schemas import AnalysisResult


logger = logging.getLogger(__name__)

# 24h default. Restarting Redis wipes this cache; that is fine, Postgres still has the row.
ANALYSIS_CACHE_TTL_SECONDS = int(os.getenv("ANALYSIS_CACHE_TTL_SECONDS", "86400"))


# Hash the body so a re-extract of different text misses cache instead of
# returning the old summary.
def analysis_cache_key(document_id: int, article_text: str) -> str:
    digest = hashlib.sha256(article_text.encode("utf-8")).hexdigest()
    return f"analysis:{document_id}:{digest}"


# None if REDIS_URL is missing so local tests can skip Redis.
def get_redis_client() -> Redis | None:
    url = os.getenv("REDIS_URL")
    if not url:
        return None
    return Redis.from_url(url, decode_responses=True)


# Thin Redis wrapper. Fail open: a down cache never blocks analyze.
class AnalysisCache:
    # redis_client=None means skip cache and still call Gemini.
    def __init__(
        self,
        redis_client: Redis | None,
        ttl_seconds: int = ANALYSIS_CACHE_TTL_SECONDS,
    ) -> None:
        self.redis_client = redis_client
        self.ttl_seconds = ttl_seconds

    # Return the cached Gemini result, or None on miss / Redis error.
    def get_analysis(self, document_id: int, article_text: str) -> AnalysisResult | None:
        if self.redis_client is None:
            return None
        key = analysis_cache_key(document_id, article_text)
        try:
            raw = self.redis_client.get(key)
        except Exception:
            logger.warning("Redis cache read failed for %s", key, exc_info=True)
            return None
        if raw is None:
            return None
        return AnalysisResult.model_validate_json(raw)

    # Store JSON with a TTL. Swallow Redis errors so analyze still succeeds.
    def set_analysis(self, document_id: int, article_text: str, result: AnalysisResult) -> None:
        if self.redis_client is None:
            return
        key = analysis_cache_key(document_id, article_text)
        try:
            self.redis_client.set(key, result.model_dump_json(), ex=self.ttl_seconds)
        except Exception:
            logger.warning("Redis cache write failed for %s", key, exc_info=True)


# App wiring: one cache object per analyze request.
def get_analysis_cache() -> AnalysisCache:
    return AnalysisCache(get_redis_client())
