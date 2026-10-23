"""Local-only review routes. The webhook server does not mount these routes."""

import secrets
from pathlib import Path
from urllib.parse import parse_qs

from fastapi import BackgroundTasks, FastAPI, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from jinja2 import Environment, FileSystemLoader, select_autoescape
from starlette.concurrency import run_in_threadpool
from starlette.middleware.trustedhost import TrustedHostMiddleware

from review_service import ReviewError, review_service

review_app = FastAPI(title="Email review", docs_url=None, redoc_url=None, openapi_url=None)
review_app.add_middleware(TrustedHostMiddleware, allowed_hosts=["localhost", "127.0.0.1"])
templates = Environment(
    loader=FileSystemLoader(Path(__file__).parent), autoescape=select_autoescape(["html"]),
)


def render(**context) -> HTMLResponse:
    return HTMLResponse(templates.get_template("email_review.html").render(
        csrf=review_service.csrf_token, **context,
    ))


@review_app.middleware("http")
async def protect_response(request: Request, call_next):
    response = await call_next(request)
    response.headers.update({
        "Cache-Control": "no-store", "Referrer-Policy": "no-referrer",
        "X-Content-Type-Options": "nosniff",
        "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; form-action 'self'; frame-ancestors 'none'; base-uri 'none'",
    })
    return response


@review_app.exception_handler(ReviewError)
async def review_error(request: Request, exc: ReviewError):
    response = render(mode="error", error=exc.message)
    response.status_code = exc.status
    return response


async def approved_form(request: Request) -> dict[str, str]:
    if request.headers.get("origin") not in {"http://127.0.0.1:8001", "http://localhost:8001"}:
        raise ReviewError("Submit this action from the local review page.", 403)
    if request.headers.get("content-type", "").split(";")[0] != "application/x-www-form-urlencoded":
        raise ReviewError("Use the form on the review page.", 415)
    body = bytearray()
    async for chunk in request.stream():
        body.extend(chunk)
        if len(body) > 4096:
            raise ReviewError("The submitted form is too large.", 413)
    try:
        values = parse_qs(body.decode("utf-8"), strict_parsing=True)
    except (ValueError, UnicodeError):
        raise ReviewError("Invalid form.", 400) from None
    if any(len(value) != 1 for value in values.values()):
        raise ReviewError("Invalid form.", 400)
    fields = {name: value[0] for name, value in values.items()}
    if not secrets.compare_digest(fields.get("csrf", "").encode(), review_service.csrf_token.encode()):
        raise ReviewError("The page expired. Reload the review page and try again.", 403)
    return fields


@review_app.get("/", response_class=HTMLResponse)
def index():
    return render(mode="list", records=review_service.records())


@review_app.post("/classify/{key}")
async def classify_saved(key: str, request: Request, background_tasks: BackgroundTasks):
    await approved_form(request)
    review_service.get(key)
    background_tasks.add_task(review_service.classify_record, key)
    return RedirectResponse("/", status_code=303)


@review_app.get("/confirm/{key}", response_class=HTMLResponse)
def confirm_delete(key: str):
    record, token = review_service.confirmation(key)
    return render(mode="confirm", record=record, token=token)


@review_app.post("/delete/{key}")
async def delete_email(key: str, request: Request):
    fields = await approved_form(request)
    await run_in_threadpool(
        review_service.delete_confirmed, key,
        fields.get("confirmation", ""), fields.get("approved") == "yes",
    )
    return RedirectResponse("/", status_code=303)
