"""Normalize, durably store, embed and retrieve captured email passages."""

import hashlib
import math
from dataclasses import dataclass

from sqlalchemy import select, text
from sqlalchemy.orm import Session

from app.storage.database import EMBEDDING_DIMENSIONS, EMBEDDING_MODEL, EmailAnalysis, EmailChunk, EmailDocument, SpamAnalysis
from app.email.models import NylasWebhookEvent
from app.email.spam_classifier import classify
from app.email.structured_output import EmailText, analyze
from app.knowledge.models import SearchRequest, Source


def passages(event: NylasWebhookEvent) -> list[str]:
    email = event.data.object
    parser = EmailText()
    parser.feed(email.body or email.snippet or "")
    content = " ".join(" ".join(parser.parts).split())
    # Character chunks are bounded even for non-English text, with overlap.
    prefix = f"Subject: {(email.subject or '(no subject)')[:500]}\n"
    if not content:
        return [prefix] if email.subject else []
    return [prefix + content[start:start + 1800] for start in range(0, len(content), 1600)]


def create_embedding(client, content: str) -> list[float]:
    response = client.embeddings.create(
        model=EMBEDDING_MODEL, dimensions=EMBEDDING_DIMENSIONS, input=content,
    )
    vector = response.data[0].embedding
    if len(vector) != EMBEDDING_DIMENSIONS or not all(math.isfinite(x) for x in vector) or not any(vector):
        raise ValueError("The embedding provider returned an invalid vector.")
    return vector


@dataclass(frozen=True)
class AnalysisView:
    email_id: str
    subject: str | None
    sender: str
    category: str
    priority: str
    summary: str
    needs_reply: bool


@dataclass(frozen=True)
class SpamView:
    email_id: str
    subject: str | None
    sender: str
    category: str
    confidence: float


class EmailRepository:
    def __init__(self, engine):
        self.engine = engine

    @staticmethod
    def lock(db, key):
        # Serialize concurrent deliveries for the same account/message, including first insert.
        db.execute(text("SELECT pg_advisory_xact_lock(:key)"),
                   {"key": int(key[:16], 16) - 2**63})

    def save(self, event: NylasWebhookEvent) -> str:
        email = event.data.object
        key = hashlib.sha256(f"{email.grant_id}\0{email.id}".encode()).hexdigest()
        chunks = passages(event)
        digest = hashlib.sha256(event.model_dump_json(by_alias=True).encode()).hexdigest()
        with Session(self.engine, join_transaction_mode="create_savepoint") as db, db.begin():
            self.lock(db, key)
            document = db.get(EmailDocument, key)
            if document and document.content_hash == digest:
                return key
            if document is None:
                document = EmailDocument(key=key)
                db.add(document)
            document.grant_id, document.email_id = email.grant_id, email.id
            document.subject = email.subject
            document.sender = email.senders[0].email.strip().casefold()
            document.event = event.model_dump(by_alias=True)
            document.content_hash = digest
            # Flush removal before replacement to respect the position uniqueness constraint.
            document.chunks.clear()
            db.flush()
            document.chunks = [EmailChunk(position=i, content=content) for i, content in enumerate(chunks)]
        return key

    def embed_pending(self, key, client):
        # Persisted pending chunks survive API failures and can be retried by backfill.
        with Session(self.engine, join_transaction_mode="create_savepoint") as db, db.begin():
            self.lock(db, key)
            chunks = db.scalars(select(EmailChunk).where(
                EmailChunk.document_key == key, EmailChunk.embedding.is_(None),
            ).order_by(EmailChunk.position)).all()
            for chunk in chunks:
                chunk.embedding = create_embedding(client, chunk.content)

    def analyze_pending(self, key, client, model):
        with Session(self.engine, join_transaction_mode="create_savepoint") as db, db.begin():
            self.lock(db, key)
            document = db.get(EmailDocument, key)
            if document is None:
                raise ValueError("Saved email is missing.")
            existing = db.get(EmailAnalysis, key)
            if existing is not None and existing.content_hash == document.content_hash:
                return
            email = NylasWebhookEvent.model_validate(document.event).data.object
            result = analyze(email, client, model)
            if existing is None:
                existing = EmailAnalysis(document_key=key)
                db.add(existing)
            existing.content_hash = document.content_hash
            existing.category = result.category
            existing.priority = result.priority
            existing.summary = result.summary
            existing.needs_reply = result.needs_reply

    def classify_spam_pending(self, key, client, model):
        with Session(self.engine, join_transaction_mode="create_savepoint") as db, db.begin():
            self.lock(db, key)
            document = db.get(EmailDocument, key)
            if document is None:
                raise ValueError("Saved email is missing.")
            existing = db.get(SpamAnalysis, key)
            if existing is not None and existing.content_hash == document.content_hash:
                return
            email = NylasWebhookEvent.model_validate(document.event).data.object
            if not any((email.subject, email.body, email.snippet)):
                return
            result = classify(email, client, model)
            if existing is None:
                existing = SpamAnalysis(document_key=key)
                db.add(existing)
            existing.content_hash = document.content_hash
            existing.category = result.category.value
            existing.confidence = result.confidence

    def list_analyses(self, grant_id: str, senders: list[str], limit: int = 50) -> list[AnalysisView]:
        allowed = [sender.strip().casefold() for sender in senders if sender.strip()]
        if not grant_id or not allowed:
            return []
        statement = (select(EmailAnalysis, EmailDocument)
                     .join(EmailDocument, EmailDocument.key == EmailAnalysis.document_key)
                     .where(EmailDocument.grant_id == grant_id,
                            EmailDocument.sender.in_(allowed),
                            EmailAnalysis.content_hash == EmailDocument.content_hash)
                     .order_by(EmailAnalysis.analyzed_at.desc(), EmailDocument.key)
                     .limit(limit))
        with Session(self.engine, join_transaction_mode="create_savepoint") as db:
            return [AnalysisView(email_id=doc.email_id, subject=doc.subject,
                                 sender=doc.sender, category=row.category,
                                 priority=row.priority, summary=row.summary,
                                 needs_reply=row.needs_reply)
                    for row, doc in db.execute(statement)]

    def list_spam_analyses(self, grant_id: str, senders: list[str], limit: int = 50) -> list[SpamView]:
        allowed = [sender.strip().casefold() for sender in senders if sender.strip()]
        if not grant_id or not allowed:
            return []
        statement = (select(SpamAnalysis, EmailDocument)
                     .join(EmailDocument, EmailDocument.key == SpamAnalysis.document_key)
                     .where(EmailDocument.grant_id == grant_id,
                            EmailDocument.sender.in_(allowed),
                            SpamAnalysis.content_hash == EmailDocument.content_hash)
                     .order_by(SpamAnalysis.classified_at.desc(), EmailDocument.key)
                     .limit(limit))
        with Session(self.engine, join_transaction_mode="create_savepoint") as db:
            return [SpamView(email_id=doc.email_id, subject=doc.subject,
                             sender=doc.sender, category=row.category,
                             confidence=row.confidence)
                    for row, doc in db.execute(statement)]

    def search(self, query: SearchRequest, grant_id: str, client) -> list[Source]:
        vector = create_embedding(client, query.question)
        distance = EmailChunk.embedding.cosine_distance(vector)
        statement = select(EmailChunk, EmailDocument, distance.label("distance")).join(
            EmailDocument, EmailDocument.key == EmailChunk.document_key,
        ).where(
            EmailDocument.grant_id == grant_id,
            EmailChunk.embedding.is_not(None), EmailChunk.embedding_model == EMBEDDING_MODEL,
            distance <= 1 - query.min_similarity,
        )
        if query.sender:
            statement = statement.where(EmailDocument.sender == query.sender.strip().casefold())
        statement = statement.order_by(distance, EmailChunk.id).limit(query.limit)
        with Session(self.engine, join_transaction_mode="create_savepoint") as db:
            return [Source(number=n, chunk_id=chunk.id, email_id=doc.email_id,
                           subject=doc.subject, sender=doc.sender, content=chunk.content,
                           similarity=max(-1.0, min(1.0, 1 - dist)))
                    for n, (chunk, doc, dist) in enumerate(db.execute(statement), 1)]
