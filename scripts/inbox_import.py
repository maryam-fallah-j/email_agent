"""Import the current Nylas inbox into local email search, on explicit request."""

import os

from nylas import Client
from openai import OpenAI

from app.storage.database import get_engine, initialize_database
from app.email.models import NylasWebhookEvent
from app.email.repository import EmailRepository


def import_inbox(nylas, repository, embeddings, grant_id: str) -> dict[str, int]:
    folders = nylas.folders.list(grant_id).data
    inbox = next((folder for folder in folders if folder.name and folder.name.casefold() == "inbox"), None)
    if inbox is None:
        raise ValueError("Nylas did not return an Inbox folder.")

    counts = {"seen": 0, "indexed": 0, "skipped": 0, "failed": 0}
    cursor = None
    seen_cursors = set()
    while True:
        params = {"in": inbox.id, "limit": 200}
        if cursor:
            params["page_token"] = cursor
        page = nylas.messages.list(grant_id, query_params=params)
        for message in page.data:
            counts["seen"] += 1
            try:
                senders = [{"email": sender.email, "name": sender.name}
                           for sender in (message.from_ or []) if sender.email]
                if not message.id or not senders:
                    counts["skipped"] += 1
                    continue
                event = NylasWebhookEvent.model_validate({
                    "id": f"inbox-import-{message.id}",
                    "type": "message.created",
                    "data": {"object": {
                        "id": message.id, "grant_id": grant_id, "from": senders,
                        "subject": message.subject, "body": message.body,
                        "snippet": message.snippet,
                    }},
                })
                key = repository.save(event)
                repository.embed_pending(key, embeddings)
                counts["indexed"] += 1
            except Exception:
                # Provider errors can include private message data. Report counts only.
                counts["failed"] += 1
        print(counts, flush=True)
        cursor = page.next_cursor
        if not cursor:
            return counts
        if cursor in seen_cursors:
            raise RuntimeError("Nylas returned a repeated page cursor.")
        seen_cursors.add(cursor)


if __name__ == "__main__":
    grant_id = os.getenv("NYLAS_GRANT_ID")
    if not grant_id or not os.getenv("NYLAS_API_KEY") or not os.getenv("NYLAS_API_URI"):
        raise SystemExit("Set NYLAS_GRANT_ID, NYLAS_API_KEY, and NYLAS_API_URI in .env.")
    try:
        initialize_database()
        nylas = Client(api_key=os.environ["NYLAS_API_KEY"], api_uri=os.environ["NYLAS_API_URI"])
        with OpenAI(timeout=45) as embeddings:
            result = import_inbox(nylas, EmailRepository(get_engine()), embeddings, grant_id)
    except Exception:
        raise SystemExit("Inbox import stopped. Check Nylas, PostgreSQL, and OpenAI settings.") from None
    raise SystemExit(1 if result["failed"] else 0)
