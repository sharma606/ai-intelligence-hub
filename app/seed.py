from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import Preference, Source, User


INITIAL_SOURCE = {
    "name": "Hugging Face Blog",
    "type": "atom",
    "base_url": "https://huggingface.co/blog/feed.xml",
}

INITIAL_USER_NAME = "akshay"

# Tickers are holdings. Keywords catch tech-blog wording (HF rarely says "NVDA").
INITIAL_PREFERENCES = [
    ("ticker", "NVDA"),
    ("ticker", "AMD"),
    ("ticker", "AVGO"),
    ("ticker", "TSM"),
    ("ticker", "MSFT"),
    ("keyword", "nvidia"),
    ("keyword", "gpu"),
    ("keyword", "semiconductor"),
    ("keyword", "inference"),
    ("keyword", "datacenter"),
]


# Idempotent. Adds the seeded HF feed if it is missing.
def ensure_initial_source(session: Session) -> None:
    existing = session.scalar(select(Source).where(Source.name == INITIAL_SOURCE["name"]))
    if existing is None:
        session.add(Source(**INITIAL_SOURCE))
        session.commit()


# Create the personal user and seed default tickers/keywords if missing.
def ensure_initial_user(session: Session) -> None:
    user = session.scalar(select(User).where(User.name == INITIAL_USER_NAME))
    if user is None:
        user = User(name=INITIAL_USER_NAME)
        session.add(user)
        session.commit()

    existing = {
        (pref.kind, pref.value)
        for pref in session.scalars(select(Preference).where(Preference.user_id == user.id))
    }
    created = False
    for kind, value in INITIAL_PREFERENCES:
        if (kind, value) not in existing:
            session.add(Preference(user_id=user.id, kind=kind, value=value))
            created = True
    if created:
        session.commit()
