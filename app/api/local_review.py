"""Local-only review routes. The webhook server does not mount these routes."""

import secrets
from urllib.parse import parse_qs

from fastapi import BackgroundTasks, FastAPI, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from jinja2 import Environment, FileSystemLoader, select_autoescape
from starlette.concurrency import run_in_threadpool
from starlette.middleware.trustedhost import TrustedHostMiddleware

from app import APP_ROOT
from app.inbox_review.workflow import ReviewError, review_service
from app.knowledge.models import SearchRequest
from app.knowledge.service import run_query
from pydantic import ValidationError

review_app = FastAPI(title="Email review", docs_url=None, redoc_url=None, openapi_url=None)
review_app.add_middleware(TrustedHostMiddleware, allowed_hosts=["localhost", "127.0.0.1"])
templates = Environment(
    loader=FileSystemLoader(APP_ROOT / "templates"), autoescape=select_autoescape(["html"]),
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


@review_app.get("/knowledge", response_class=HTMLResponse)
def knowledge():
    return render_knowledge()


def render_knowledge(**context):
    return HTMLResponse(templates.get_template("email_knowledge.html").render(
        csrf=review_service.csrf_token, **context,
    ))


@review_app.post("/knowledge/{operation}", response_class=HTMLResponse)
async def query_knowledge(operation: str, request: Request):
    if operation not in {"search", "ask"}:
        raise ReviewError("Unknown search operation.", 404)
    fields = await approved_form(request)
    try:
        query = SearchRequest.model_validate({k: v for k, v in fields.items() if k != "csrf" and v})
    except ValidationError:
        raise ReviewError("Enter a question, a limit from 1 to 10, and a similarity from 0 to 1.", 422) from None
    try:
        result = await run_in_threadpool(run_query, query, answer=operation == "ask")
    except Exception:
        raise ReviewError("Search could not complete. Check PostgreSQL and OpenAI configuration, then retry.", 503) from None
    return render_knowledge(query=query, answer=result.answer if operation == "ask" else None,
                            sources=result.sources if operation == "ask" else result)


@review_app.post("/api/{operation}")
async def query_api(operation: str, query: SearchRequest, request: Request):
    if operation not in {"search", "ask"}:
        raise ReviewError("Unknown search operation.", 404)
    if request.headers.get("origin") not in {"http://127.0.0.1:8001", "http://localhost:8001"}:
        raise ReviewError("Submit this request from the local review server.", 403)
    if not secrets.compare_digest(request.headers.get("x-csrf-token", "").encode(),
                                  review_service.csrf_token.encode()):
        raise ReviewError("Load /knowledge and use its CSRF token.", 403)
    try:
        return await run_in_threadpool(run_query, query, answer=operation == "ask")
    except Exception:
        raise ReviewError("Search could not complete. Check PostgreSQL and OpenAI configuration, then retry.", 503) from None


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
