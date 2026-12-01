"""Durable webhook processing and an explicit retry job for Cloud Run."""

import argparse
import hashlib
import logging
import os

from openai import OpenAI
from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.storage.database import WebhookInbox, get_engine, initialize_database
from app.email.models import NylasWebhookEvent
from app.email.repository import EmailRepository
from app.knowledge.service import eligible

logger = logging.getLogger(__name__)


def capture(raw: bytes) -> str:
    key = hashlib.sha256(raw).hexdigest()
    with Session(get_engine()) as db, db.begin():
        db.execute(insert(WebhookInbox).values(key=key, payload=raw.decode("utf-8"))
                   .on_conflict_do_nothing(index_elements=[WebhookInbox.key]))
    return key


def process_capture(key: str) -> bool:
    """A crash or API failure leaves the capture pending for a later retry."""
    engine = get_engine()
    try:
        with Session(engine) as db, db.begin():
            row = db.scalar(select(WebhookInbox).where(WebhookInbox.key == key)
                            .with_for_update())
            if row is None or row.processed_at is not None:
                return True
            event = NylasWebhookEvent.model_validate_json(row.payload)
            if eligible(event):
                # Share this transaction/connection, including the capture lock.
                # Nested repository sessions must not consume additional pool slots.
                repository = EmailRepository(db.connection())
                document_key = repository.save(event)
                with OpenAI(timeout=30, max_retries=0) as client:
                    repository.embed_pending(document_key, client)
                    repository.analyze_pending(document_key, client,
                                               os.getenv("OPENAI_MODEL") or "gpt-6-astra")
                    repository.classify_spam_pending(document_key, client,
                                                     os.getenv("OPENAI_MODEL") or "gpt-6-astra")
            row.processed_at = func.now()
        return True
    except Exception:
        # Provider and database exceptions may contain private text or credentials.
        logger.warning("Cloud email processing failed; capture retained for retry.")
        return False


def retry_pending(limit: int = 100) -> dict[str, int]:
    with Session(get_engine()) as db:
        keys = list(db.scalars(select(WebhookInbox.key)
                    .where(WebhookInbox.processed_at.is_(None))
                    .order_by(WebhookInbox.received_at, WebhookInbox.key).limit(limit)))
    completed = sum(process_capture(key) for key in keys)
    return {"processed": completed, "failed": len(keys) - completed}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--retry-pending", action="store_true", required=True)
    parser.add_argument("--limit", type=int, default=100, choices=range(1, 1001), metavar="1..1000")
    args = parser.parse_args()
    initialize_database()
    result = retry_pending(args.limit)
    print(result)
    raise SystemExit(1 if result["failed"] else 0)
