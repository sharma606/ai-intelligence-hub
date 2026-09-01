import os

from sqlalchemy import create_engine
from sqlalchemy.orm import DeclarativeBase, sessionmaker


# Compose overrides this with the db hostname. Local pytest uses sqlite instead.
DATABASE_URL = os.getenv(
    "DATABASE_URL", "postgresql+psycopg://postgres:postgres@localhost:5432/ai_intelligence"
)

# pool_pre_ping drops dead connections so the first request after idle doesn't 500.
engine = create_engine(DATABASE_URL, pool_pre_ping=True)
SessionLocal = sessionmaker(bind=engine, autocommit=False, autoflush=False)


# Shared metadata for Source / Document / User. create_all uses this.
class Base(DeclarativeBase):
    pass


# FastAPI dependency: one session per request, always closed afterward.
def get_session():
    session = SessionLocal()
    try:
        yield session
    finally:
        session.close()
