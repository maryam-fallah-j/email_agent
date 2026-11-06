"""Receive and verify Nylas webhook notifications."""

import asyncio
import hashlib
import hmac
import os
import signal
from contextlib import contextmanager
from uuid import uuid4

import uvicorn
from fastapi import BackgroundTasks, FastAPI, HTTPException, Request
from fastapi.responses import PlainTextResponse

from app import PROJECT_ROOT
from app.email.models import NylasWebhookEvent
from app.api.local_review import review_app
from app.inbox_review.workflow import review_service
from app.knowledge.service import embed_saved, save_event
from app.storage.database import initialize_database
from starlette.concurrency import run_in_threadpool

app = FastAPI(
    title="Nylas Webhook Receiver",
    docs_url=None,
    redoc_url=None,
    openapi_url=None,
)


@app.get("/events", response_class=PlainTextResponse)
def verify_webhook_challenge(challenge: str | None = None):
    """Echo Nylas's challenge to prove the webhook URL is reachable."""
    if challenge is None:
        raise HTTPException(status_code=400, detail="Missing webhook challenge.")
    return PlainTextResponse(challenge)


@app.post("/events")
async def receive_webhook(request: Request, background_tasks: BackgroundTasks):
    """Verify, validate, and save before scheduling classification."""
    webhook_secret = os.getenv("NYLAS_WEBHOOK_SECRET")
    if not webhook_secret:
        raise HTTPException(
            status_code=503,
            detail="Set NYLAS_WEBHOOK_SECRET in .env, then restart the receiver.",
        )

    raw_body = await request.body()
    received_signature = request.headers.get("X-Nylas-Signature", "")
    expected_signature = hmac.new(
        webhook_secret.encode("utf-8"),
        raw_body,
        hashlib.sha256,
    ).hexdigest()
    if not hmac.compare_digest(expected_signature, received_signature):
        raise HTTPException(status_code=401, detail="Invalid Nylas webhook signature.")

    try:
        event = NylasWebhookEvent.model_validate_json(raw_body)
    except ValueError as exc:
        raise HTTPException(
            status_code=400,
            detail="Webhook body is not a valid Nylas event.",
        ) from exc

    event_directory = PROJECT_ROOT / "requests" / "events"
    event_directory.mkdir(parents=True, exist_ok=True)
    event_path = event_directory / f"{uuid4().hex}.json"
    event_path.write_bytes(raw_body)

    try:
        document_key = await run_in_threadpool(save_event, event)
    except Exception:
        raise HTTPException(status_code=503, detail="Email storage unavailable; raw capture retained.") from None
    if document_key:
        background_tasks.add_task(embed_saved, document_key)

    key, should_classify = review_service.add(event)
    if should_classify:
        background_tasks.add_task(review_service.classify_record, key)

    return {"status": "received", "event_id": event.id, "event_type": event.type}


async def serve():
    """Share review state across two separately bound HTTP servers."""
    if os.getenv("DATABASE_URL"):
        await run_in_threadpool(initialize_database)
    invalid = review_service.restore(PROJECT_ROOT / "requests" / "events")
    if invalid:
        print(f"Skipped {invalid} invalid saved event(s).")
    print("Email review: http://127.0.0.1:8001 — tunnel only port 8000")
    servers = []

    class CompanionServer(uvicorn.Server):
        @contextmanager
        def capture_signals(self):
            # One shared handler below shuts both servers down together.
            yield

    host = os.getenv("APP_BIND_HOST", "127.0.0.1")
    for application, port in [(app, 8000), (review_app, 8001)]:
        servers.append(CompanionServer(uvicorn.Config(
            application, host=host, port=port, access_log=False,
        )))
    loop = asyncio.get_running_loop()

    def stop_servers():
        force = all(server.should_exit for server in servers)
        for server in servers:
            server.should_exit = True
            server.force_exit = force

    for sig in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(sig, stop_servers)
    try:
        await asyncio.gather(*(server.serve() for server in servers))
    finally:
        for server in servers:
            server.should_exit = True
        for sig in (signal.SIGINT, signal.SIGTERM):
            loop.remove_signal_handler(sig)


if __name__ == "__main__":
    asyncio.run(serve())
