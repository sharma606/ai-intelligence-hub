from datetime import UTC, datetime, timedelta
import re


AI_KEYWORDS = {
    # Models and research
    "ai",
    "agent",
    "benchmark",
    "deep learning",
    "evaluation",
    "fine tuning",
    "foundation model",
    "generative",
    "llm",
    "machine learning",
    "multimodal",
    "model",
    "neural",
    "open source",
    "open weight",
    "reinforcement learning",
    "robotics",
    "synthetic data",
    # Agents, products, and applications
    "copilot",
    "computer vision",
    "enterprise ai",
    "knowledge base",
    "retrieval",
    "tool use",
    "workflow",
    # Infrastructure
    "accelerator",
    "cloud",
    "cuda",
    "data center",
    "datacenter",
    "deployment",
    "edge computing",
    "gpu",
    "inference",
    "latency",
    "mlops",
    "quantization",
    "serving",
    "throughput",
    "tpu",
    # Industry and market signals
    "acquisition",
    "capex",
    "earnings",
    "energy",
    "funding",
    "investment",
    "ipo",
    "partnership",
    "revenue",
    "semiconductor",
    "supply chain",
}


# Word boundaries so "Sailing" does not match "ai". IGNORECASE so NVDA
# in a title matches a ticker stored as NVDA.
def contains_term(text: str, term: str) -> bool:
    pattern = rf"(?<!\w){re.escape(term)}(?!\w)"
    return re.search(pattern, text, flags=re.IGNORECASE) is not None


# Same matcher as contains_term. Kept so the rest of ingestion can stay named.
def _contains_keyword(text: str, keyword: str) -> bool:
    return contains_term(text, keyword)


# Keep recent titles that mention an AI-ish keyword. No date in the feed:
# keep it. Recency is best-effort, not a hard schema.
def is_relevant(
    title: str,
    published_at: datetime | None,
    *,
    now: datetime | None = None,
    max_age_days: int = 30,
) -> bool:
    title_text = title.casefold()
    has_ai_keyword = any(_contains_keyword(title_text, keyword) for keyword in AI_KEYWORDS)
    if not has_ai_keyword:
        return False

    if published_at is None:
        return True

    current_time = now or datetime.now(UTC)
    if published_at.tzinfo is None:
        published_at = published_at.replace(tzinfo=UTC)
    return published_at >= current_time - timedelta(days=max_age_days)
