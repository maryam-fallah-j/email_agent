"""In-memory review workflow; only explicitly confirmed spam can be deleted."""

import hashlib
import os
import secrets
from pathlib import Path
from threading import RLock
from typing import Literal

from nylas import Client
from openai import OpenAI
from pydantic import BaseModel

from app.email.models import EmailObject, NylasWebhookEvent
from app.email.spam_classifier import Classification, EmailCategory, classify, is_from_me, is_from_test_sender


class ReviewError(Exception):
    def __init__(self, message: str, status: int = 409):
        self.message = message
        self.status = status
        super().__init__(message)


class ReviewRecord(BaseModel):
    key: str
    email: EmailObject
    status: Literal[
        "pending", "skipped", "classifying", "classified", "error",
        "deleting", "deleted", "deletion_unknown",
    ] = "pending"
    classification: Classification | None = None
    note: str = "Ready to classify."


class ReviewService:
    def __init__(self):
        self._records: dict[str, ReviewRecord] = {}
        self._confirmations: dict[str, str] = {}
        self._lock = RLock()
        self.csrf_token = secrets.token_urlsafe(32)

    def add(self, event: NylasWebhookEvent) -> tuple[str, bool]:
        """Deduplicate retries and invalidate decisions when email content changes."""
        email = event.data.object
        key = hashlib.sha256(f"{email.grant_id}\0{email.id}".encode()).hexdigest()
        with self._lock:
            previous = self._records.get(key)
            if previous and (
                previous.email == email or previous.status in {"deleting", "deleted", "deletion_unknown"}
            ):
                return key, False
            record = ReviewRecord(key=key, email=email)
            if event.type != "message.created":
                record.status, record.note = "skipped", "Only new-message events are classified."
            elif not os.getenv("EMAIL", "").strip():
                record.status, record.note = "error", "Set EMAIL in .env, then restart."
            elif not is_from_test_sender(
                email, os.environ["EMAIL"], os.getenv("SECOND_SENDER_EMAIL", "")
            ):
                record.status, record.note = "skipped", "Sender does not match either test address."
            self._records[key] = record
            self._confirmations.pop(key, None)
            return key, record.status == "pending"

    def restore(self, directory: Path) -> int:
        """Restore captures for review without making paid calls on startup."""
        invalid = 0
        for path in sorted(directory.glob("*.json"), key=lambda p: p.stat().st_mtime):
            try:
                self.add(NylasWebhookEvent.model_validate_json(path.read_bytes()))
            except (OSError, ValueError):
                invalid += 1
        return invalid

    def records(self) -> list[ReviewRecord]:
        with self._lock:
            return [record.model_copy(deep=True) for record in reversed(self._records.values())]

    def get(self, key: str) -> ReviewRecord:
        with self._lock:
            if key not in self._records:
                raise ReviewError("This email is not in the review list.", 404)
            return self._records[key].model_copy(deep=True)

    def classify_record(self, key: str) -> None:
        with self._lock:
            record = self._records.get(key)
            if not record or record.status not in {"pending", "error"}:
                return
            if not is_from_test_sender(
                record.email, os.getenv("EMAIL", ""), os.getenv("SECOND_SENDER_EMAIL", "")
            ):
                record.status, record.note = "skipped", "Sender does not match either test address."
                return
            record.status, record.note = "classifying", "Classification in progress. Refresh shortly."
            self._confirmations.pop(key, None)
        try:
            with OpenAI(timeout=45, max_retries=0) as client:
                result = classify(record.email, client, os.getenv("OPENAI_MODEL") or "gpt-6-astra")
        except Exception:
            # Provider exceptions can contain email content or credentials.
            with self._lock:
                if self._records.get(key) is record:
                    record.status, record.note = "error", "Classification failed. Check configuration and retry."
            return
        with self._lock:
            if self._records.get(key) is record:
                record.classification = result
                record.status, record.note = "classified", "Review the result before choosing an action."

    def _deletable(self, key: str) -> ReviewRecord:
        record = self._records.get(key)
        if record is None:
            raise ReviewError("This email is not in the review list.", 404)
        if (
            record.status != "classified" or record.classification is None
            or record.classification.category != EmailCategory.SPAM
        ):
            raise ReviewError("Only an email currently classified as spam can be deleted.")
        if not is_from_me(record.email, os.getenv("EMAIL", "")):
            raise ReviewError("This sender is outside the testing filter.", 403)
        grant = os.getenv("NYLAS_GRANT_ID", "")
        if not grant or record.email.grant_id != grant:
            raise ReviewError("The email does not belong to the configured Nylas account.", 403)
        return record

    def confirmation(self, key: str) -> tuple[ReviewRecord, str]:
        with self._lock:
            record = self._deletable(key)
            token = secrets.token_urlsafe(32)
            self._confirmations[key] = token
            return record.model_copy(deep=True), token

    def delete_confirmed(self, key: str, token: str, approved: bool) -> None:
        with self._lock:
            record = self._deletable(key)
            expected = self._confirmations.get(key, "")
            if not approved or not expected or not secrets.compare_digest(expected.encode(), token.encode()):
                raise ReviewError("Open the confirmation page and explicitly approve this email.", 403)
            api_key, api_uri = os.getenv("NYLAS_API_KEY"), os.getenv("NYLAS_API_URI")
            if not api_key or not api_uri:
                raise ReviewError("Set NYLAS_API_KEY and NYLAS_API_URI in .env, then restart.", 503)
            self._confirmations.pop(key)
            record.status, record.note = "deleting", "Deletion in progress."
        try:
            # No hard_delete parameter: use Nylas's ordinary delete operation.
            Client(api_key=api_key, api_uri=api_uri).messages.destroy(
                identifier=record.email.grant_id, message_id=record.email.id,
                overrides={"timeout": 20},
            )
        except Exception:
            with self._lock:
                record.status = "deletion_unknown"
                record.note = "Could not confirm deletion. Check your inbox before taking further action."
            raise ReviewError("Nylas did not confirm deletion. Check your inbox; no automatic retry was made.", 502) from None
        with self._lock:
            record.status, record.note = "deleted", "Nylas confirmed deletion. The local capture is retained."


review_service = ReviewService()
