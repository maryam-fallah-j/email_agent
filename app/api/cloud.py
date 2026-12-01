"""Password-protected, read-only email search and signed public webhooks."""

import base64
import binascii
import hashlib
import hmac
import os
from contextlib import asynccontextmanager
from urllib.parse import parse_qs, urlsplit

import uvicorn
from fastapi import BackgroundTasks, FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, PlainTextResponse
from jinja2 import Environment, FileSystemLoader, select_autoescape
from pydantic import ValidationError
from starlette.concurrency import run_in_threadpool

from app import APP_ROOT
from app.email.cloud_ingestion import capture, process_capture
from app.storage.database import initialize_database
from app.email.models import NylasWebhookEvent
from app.email.repository import EmailRepository
from app.storage.database import get_engine
from app.knowledge.models import SearchRequest
from app.knowledge.service import eligible, run_query

templates = Environment(loader=FileSystemLoader(APP_ROOT / "templates"),
                        autoescape=select_autoescape(["html"]))


def validate_configuration():
    required = ("APP_PASSWORD", "DATABASE_URL", "OPENAI_API_KEY", "NYLAS_GRANT_ID",
                "NYLAS_WEBHOOK_SECRET", "EMAIL")
    missing = [name for name in required if not os.getenv(name, "").strip()]
    if missing:
        raise ValueError("Missing cloud configuration: " + ", ".join(missing))
    if len(os.environ["APP_PASSWORD"]) < 16:
        raise ValueError("APP_PASSWORD must contain at least 16 characters.")
    url = urlsplit(os.environ["DATABASE_URL"].replace("postgresql+psycopg://", "postgresql://", 1))
    if url.hostname not in {"localhost", "127.0.0.1", "db"}:
        options = parse_qs(url.query)
        if options.get("sslmode", [""])[0] not in {"require", "verify-ca", "verify-full"}:
            raise ValueError("Hosted DATABASE_URL must require TLS (sslmode=require or stronger).")


@asynccontextmanager
async def lifespan(application):
    validate_configuration()
    await run_in_threadpool(initialize_database)
    yield


app = FastAPI(title="Email assistant", lifespan=lifespan,
              docs_url=None, redoc_url=None, openapi_url=None)


def csrf_token():
    # Stable across restarts and replicas, without storing browser sessions in RAM.
    return hmac.new(os.environ.get("APP_PASSWORD", "").encode(),
                    b"email-agent-cloud-form-v1", hashlib.sha256).hexdigest()


@app.middleware("http")
async def authenticate(request: Request, call_next):
    password = os.getenv("APP_PASSWORD", "")
    if request.url.path not in {"/events", "/health", "/healthz"}:
        if len(password) < 16:
            return JSONResponse({"detail": "Cloud access is not configured."}, status_code=503)
        valid = False
        try:
            scheme, encoded = request.headers.get("authorization", "").split(" ", 1)
            decoded = base64.b64decode(encoded, validate=True).decode("utf-8")
            _, supplied = decoded.split(":", 1)
            valid = scheme.lower() == "basic" and hmac.compare_digest(supplied.encode(), password.encode())
        except (ValueError, UnicodeError, binascii.Error):
            pass
        if not valid:
            return JSONResponse({"detail": "Authentication required."}, status_code=401,
                                headers={"WWW-Authenticate": 'Basic realm="Email assistant", charset="UTF-8"',
                                         "Cache-Control": "no-store"})
    response = await call_next(request)
    response.headers.update({
        "Cache-Control": "no-store", "Referrer-Policy": "no-referrer",
        "X-Content-Type-Options": "nosniff",
        "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; form-action 'self'; frame-ancestors 'none'; base-uri 'none'",
    })
    return response


@app.get("/health")
@app.get("/healthz")
def health():
    return {"status": "ok"}


@app.get("/events", response_class=PlainTextResponse)
def challenge(challenge: str | None = None):
    if challenge is None:
        raise HTTPException(400, "Missing webhook challenge.")
    return PlainTextResponse(challenge)


@app.post("/events")
async def receive(request: Request, background_tasks: BackgroundTasks):
    secret = os.getenv("NYLAS_WEBHOOK_SECRET", "")
    if not secret:
        raise HTTPException(503, "Webhook verification is not configured.")
    raw = bytearray()
    async for part in request.stream():
        raw.extend(part)
        if len(raw) > 2_000_000:
            raise HTTPException(413, "Webhook is too large.")
    signature = hmac.new(secret.encode(), raw, hashlib.sha256).hexdigest()
    if not hmac.compare_digest(signature.encode(), request.headers.get("x-nylas-signature", "").encode()):
        raise HTTPException(401, "Invalid webhook signature.")
    try:
        event = NylasWebhookEvent.model_validate_json(bytes(raw))
    except ValueError:
        raise HTTPException(400, "Invalid email event.") from None
    if not eligible(event):
        return {"status": "skipped"}
    try:
        key = await run_in_threadpool(capture, bytes(raw))
    except Exception:
        raise HTTPException(503, "Email storage unavailable; retry delivery.") from None
    background_tasks.add_task(process_capture, key)
    return {"status": "received", "event_id": event.id}


def render(**context):
    return HTMLResponse(templates.get_template("email_knowledge.html").render(
        csrf=csrf_token(), cloud=True, **context))


@app.get("/", response_class=HTMLResponse)
@app.get("/knowledge", response_class=HTMLResponse)
def knowledge():
    return render()


@app.get("/analyses", response_class=HTMLResponse)
async def analyses():
    try:
        rows = await run_in_threadpool(
            EmailRepository(get_engine()).list_analyses,
            os.getenv("NYLAS_GRANT_ID", ""),
            [os.getenv("EMAIL", ""), os.getenv("SECOND_SENDER_EMAIL", "")],
        )
    except Exception:
        raise HTTPException(503, "Email results unavailable. Retry later.") from None
    return HTMLResponse(templates.get_template("email_analyses.html").render(rows=rows))


@app.get("/spam", response_class=HTMLResponse)
async def spam():
    try:
        rows = await run_in_threadpool(
            EmailRepository(get_engine()).list_spam_analyses,
            os.getenv("NYLAS_GRANT_ID", ""),
            [os.getenv("EMAIL", ""), os.getenv("SECOND_SENDER_EMAIL", "")],
        )
    except Exception:
        raise HTTPException(503, "Spam results unavailable. Retry later.") from None
    return HTMLResponse(templates.get_template("email_spam.html").render(rows=rows))


def verify_form_origin(request: Request):
    # Browsers supply Origin on POST; compare with a configured origin if provided,
    # otherwise the HTTPS service origin supplied by Cloud Run's ingress.
    origin = os.getenv("APP_ORIGIN", "").rstrip("/") or str(request.base_url).rstrip("/")
    if request.headers.get("origin") != origin:
        raise HTTPException(403, "Submit from the email assistant page.")


async def execute(query, operation):
    if operation not in {"search", "ask"}:
        raise HTTPException(404, "Unknown operation.")
    try:
        return await run_in_threadpool(run_query, query, answer=operation == "ask")
    except Exception:
        raise HTTPException(503, "Search unavailable. Check configuration and retry.") from None


@app.post("/knowledge/{operation}", response_class=HTMLResponse)
async def query_form(operation: str, request: Request):
    # The hidden CSRF token protects this form even when Origin is unavailable.
    # The JSON API still requires an exact Origin match.
    if request.headers.get("content-type", "").split(";")[0] != "application/x-www-form-urlencoded":
        raise HTTPException(415, "Use the search form.")
    body = bytearray()
    async for part in request.stream():
        body.extend(part)
        if len(body) > 16_384:
            raise HTTPException(413, "Form is too large.")
    try:
        values = parse_qs(body.decode("utf-8"), strict_parsing=True)
        if any(len(v) != 1 for v in values.values()):
            raise ValueError()
        fields = {k: v[0] for k, v in values.items()}
        if not hmac.compare_digest(fields.pop("csrf", "").encode(), csrf_token().encode()):
            raise HTTPException(403, "Reload the search page and retry.")
        query = SearchRequest.model_validate({k: v for k, v in fields.items() if v})
    except (ValueError, UnicodeError, ValidationError):
        raise HTTPException(422, "Invalid search form.") from None
    result = await execute(query, operation)
    return render(query=query, answer=result.answer if operation == "ask" else None,
                  sources=result.sources if operation == "ask" else result)


@app.post("/api/{operation}")
async def query_api(operation: str, query: SearchRequest, request: Request):
    verify_form_origin(request)
    if not hmac.compare_digest(request.headers.get("x-csrf-token", "").encode(), csrf_token().encode()):
        raise HTTPException(403, "Load /knowledge and use its form token.")
    return await execute(query, operation)


if __name__ == "__main__":
    uvicorn.run("app.api.cloud:app", host="0.0.0.0", port=int(os.getenv("PORT", "8080")),
                access_log=False, proxy_headers=True)
