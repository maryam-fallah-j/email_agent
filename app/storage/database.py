"""PostgreSQL email storage and pgvector schema; no connection at import time."""

import os
from functools import lru_cache

from pgvector.sqlalchemy import Vector
from sqlalchemy import Boolean, DateTime, Float, ForeignKey, Index, Integer, String, Text, UniqueConstraint, create_engine, func, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship

EMBEDDING_MODEL = "text-embedding-3-small"
EMBEDDING_DIMENSIONS = 1536


class Base(DeclarativeBase):
    pass


class WebhookInbox(Base):
    """Durable signed captures awaiting cloud processing; no container files required."""

    __tablename__ = "webhook_inbox"
    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    payload: Mapped[str] = mapped_column(Text)
    received_at = mapped_column(DateTime(timezone=True), server_default=func.now())
    processed_at = mapped_column(DateTime(timezone=True), nullable=True)


class EmailDocument(Base):
    __tablename__ = "email_documents"
    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    grant_id: Mapped[str] = mapped_column(Text, index=True)
    email_id: Mapped[str] = mapped_column(Text)
    subject: Mapped[str | None] = mapped_column(Text)
    sender: Mapped[str] = mapped_column(Text, index=True)
    content_hash: Mapped[str] = mapped_column(String(64))
    event: Mapped[dict] = mapped_column(JSONB)
    chunks: Mapped[list["EmailChunk"]] = relationship(cascade="all, delete-orphan")
    __table_args__ = (UniqueConstraint("grant_id", "email_id"),)


class EmailAnalysis(Base):
    __tablename__ = "email_analyses"
    document_key: Mapped[str] = mapped_column(
        ForeignKey("email_documents.key", ondelete="CASCADE"), primary_key=True)
    content_hash: Mapped[str] = mapped_column(String(64))
    category: Mapped[str] = mapped_column(String(20))
    priority: Mapped[str] = mapped_column(String(10))
    summary: Mapped[str] = mapped_column(Text)
    needs_reply: Mapped[bool] = mapped_column(Boolean)
    analyzed_at = mapped_column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())


class SpamAnalysis(Base):
    __tablename__ = "spam_analyses"
    document_key: Mapped[str] = mapped_column(
        ForeignKey("email_documents.key", ondelete="CASCADE"), primary_key=True)
    content_hash: Mapped[str] = mapped_column(String(64))
    category: Mapped[str] = mapped_column(String(10))
    confidence: Mapped[float] = mapped_column(Float)
    classified_at = mapped_column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())


class EmailChunk(Base):
    __tablename__ = "email_chunks"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    document_key: Mapped[str] = mapped_column(ForeignKey("email_documents.key", ondelete="CASCADE"), index=True)
    position: Mapped[int] = mapped_column(Integer)
    content: Mapped[str] = mapped_column(Text)
    embedding_model: Mapped[str] = mapped_column(Text, default=EMBEDDING_MODEL)
    embedding: Mapped[list[float] | None] = mapped_column(Vector(EMBEDDING_DIMENSIONS))
    __table_args__ = (
        UniqueConstraint("document_key", "position"),
        Index("ix_email_chunks_embedding", "embedding", postgresql_using="hnsw",
              postgresql_ops={"embedding": "vector_cosine_ops"}),
    )


@lru_cache
def get_engine():
    url = os.getenv("DATABASE_URL", "")
    if not url:
        raise ValueError("Set DATABASE_URL in .env to enable email search.")
    if url.startswith("postgresql://"):
        url = url.replace("postgresql://", "postgresql+psycopg://", 1)
    if not url.startswith("postgresql+psycopg://"):
        raise ValueError("DATABASE_URL must use PostgreSQL with psycopg.")
    return create_engine(url, pool_pre_ping=True, pool_size=3, max_overflow=2,
                         connect_args={"connect_timeout": 5}, hide_parameters=True)


def initialize_database(engine=None):
    engine = engine if engine is not None else get_engine()
    with engine.begin() as connection:
        connection.execute(text("CREATE EXTENSION IF NOT EXISTS vector"))
    Base.metadata.create_all(engine)
    # Supabase exposes public-schema tables through its Data API. With no policies,
    # RLS denies anon/authenticated roles; the owning PostgreSQL connection still works.
    with engine.begin() as connection:
        for table in Base.metadata.sorted_tables:
            connection.execute(text(f'ALTER TABLE "{table.name}" ENABLE ROW LEVEL SECURITY'))


if __name__ == "__main__":
    initialize_database()
    print("Email tables and pgvector are ready.")
