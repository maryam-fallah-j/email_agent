"""Receive and verify Nylas webhook notifications."""

import hashlib
import hmac
import os
from pathlib import Path
from uuid import uuid4

import uvicorn
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import PlainTextResponse
from pydantic import BaseModel, ConfigDict

app = FastAPI(
    title="Nylas Webhook Receiver",
    docs_url=None,
    redoc_url=None,
    openapi_url=None,
)


class NylasWebhookEvent(BaseModel):
    """Typed envelope for a Nylas webhook notification."""

    model_config = ConfigDict(extra="allow")

    id: str
    type: str
    data: dict[str, object]


@app.get("/events", response_class=PlainTextResponse)
def verify_webhook_challenge(challenge: str | None = None):
    """Echo Nylas's challenge to prove the webhook URL is reachable."""
    if challenge is None:
        raise HTTPException(status_code=400, detail="Missing webhook challenge.")
    return PlainTextResponse(challenge)


@app.post("/events")
async def receive_webhook(request: Request):
    """Verify and save a raw Nylas notification."""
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

    event_directory = Path(__file__).parent / "requests" / "events"
    event_directory.mkdir(parents=True, exist_ok=True)
    event_path = event_directory / f"{uuid4().hex}.json"
    event_path.write_bytes(raw_body)

    try:
        event = NylasWebhookEvent.model_validate_json(raw_body)
    except ValueError as exc:
        raise HTTPException(
            status_code=400,
            detail="Webhook body is not a valid Nylas event.",
        ) from exc

    return {"status": "received", "event_id": event.id, "event_type": event.type}


if __name__ == "__main__":
    uvicorn.run(app, host="127.0.0.1", port=8000, access_log=False)
