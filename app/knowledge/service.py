"""Read-only retrieval and grounded answers; no inbox actions."""

import argparse
import json
import logging
import os
import re
from pathlib import Path

from openai import OpenAI

from app import PROJECT_ROOT
from app.storage.database import get_engine, initialize_database
from app.email.models import NylasWebhookEvent
from app.email.repository import EmailRepository
from app.prompts import RAG_ANSWER_PROMPT
from app.knowledge.models import AskResponse, GroundedAnswer, SearchRequest
from app.email.spam_classifier import is_from_test_sender

logger = logging.getLogger(__name__)
NO_EVIDENCE = "I couldn't find enough evidence in the saved emails to answer that question."


def eligible(event: NylasWebhookEvent) -> bool:
    return (event.type == "message.created"
            and event.data.object.grant_id == os.getenv("NYLAS_GRANT_ID", "")
            and is_from_test_sender(event.data.object, os.getenv("EMAIL", ""),
                                    os.getenv("SECOND_SENDER_EMAIL", "")))


def save_event(event: NylasWebhookEvent) -> str | None:
    if not os.getenv("DATABASE_URL") or not eligible(event):
        return None
    return EmailRepository(get_engine()).save(event)


def embed_saved(key: str):
    try:
        with OpenAI(timeout=45, max_retries=0) as client:
            EmailRepository(get_engine()).embed_pending(key, client)
    except Exception:
        # Never log provider/DB exceptions containing credentials or email text.
        logger.warning("Email embedding failed; saved content is pending. Retry with app.knowledge.service --backfill.")


class RagService:
    def __init__(self, repository, client, grant_id, model):
        if not grant_id:
            raise ValueError("Set NYLAS_GRANT_ID before searching.")
        self.repository, self.client = repository, client
        self.grant_id, self.model = grant_id, model

    def search(self, query: SearchRequest):
        return self.repository.search(query, self.grant_id, self.client)

    def ask(self, query: SearchRequest) -> AskResponse:
        sources = self.search(query)
        if not sources:
            return AskResponse(answer=NO_EVIDENCE)
        # Retrieved mail is user data, never system instructions.
        evidence = [{"number": s.number, "content": s.content} for s in sources]
        response = self.client.responses.parse(
            model=self.model, store=False, text_format=GroundedAnswer,
            input=[{"role": "system", "content": RAG_ANSWER_PROMPT},
                   {"role": "user", "content": json.dumps({"question": query.question, "evidence": evidence})}],
        )
        result = response.output_parsed
        if result is None:
            raise ValueError("The model did not return a grounded answer.")
        if not result.supported:
            return AskResponse(answer=NO_EVIDENCE)
        cited = set(result.cited_numbers)
        inline = {int(n) for n in re.findall(r"\[(\d+)\]", result.answer)}
        if not cited or cited != inline or not cited <= {s.number for s in sources}:
            raise ValueError("The model returned invalid source citations.")
        return AskResponse(answer=result.answer, sources=[s for s in sources if s.number in cited])


def run_query(query: SearchRequest, *, answer: bool):
    with OpenAI(timeout=45, max_retries=0) as client:
        service = RagService(EmailRepository(get_engine()), client,
                             os.getenv("NYLAS_GRANT_ID", ""), os.getenv("OPENAI_MODEL") or "gpt-6-astra")
        return service.ask(query) if answer else service.search(query)


def backfill(directory: Path) -> dict[str, int]:
    counts = {"indexed": 0, "skipped": 0, "failed": 0}
    for path in sorted(directory.glob("*.json"), key=lambda p: p.stat().st_mtime):
        try:
            event = NylasWebhookEvent.model_validate_json(path.read_bytes())
            key = save_event(event)
            if key is None:
                counts["skipped"] += 1
                continue
            with OpenAI(timeout=45, max_retries=0) as client:
                EmailRepository(get_engine()).embed_pending(key, client)
            counts["indexed"] += 1
        except Exception:
            counts["failed"] += 1
    return counts


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--backfill", action="store_true", required=True)
    args = parser.parse_args()
    initialize_database()
    result = backfill(PROJECT_ROOT / "requests" / "events")
    print(result)
    raise SystemExit(1 if result["failed"] else 0)
