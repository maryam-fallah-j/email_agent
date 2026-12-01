"""Deployment checks use fictional mail; no real API calls or inbox actions."""

import asyncio
import base64
import hashlib
import hmac
import json
import os
import runpy
from types import SimpleNamespace
from unittest.mock import patch
from urllib.parse import urlencode

import pytest
from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

from app.api import cloud as cloud_app
from app.email import cloud_ingestion as cloud_ingestion
from app.storage.database import EmailAnalysis, EmailChunk, SpamAnalysis, WebhookInbox
from app.email.spam_classifier import Classification, EmailCategory
from app.email.structured_output import EmailClassification
from app.knowledge.models import AskResponse
from tests.test_email_review import request
from tests.test_rag import embedding_client, event, postgres, source

PASSWORD = "fictional-cloud-password-12345"
ORIGIN = "http://127.0.0.1:8080"


def test_cloud_entrypoint_uses_importable_app():
    with patch.object(cloud_app.uvicorn, "run") as run:
        runpy.run_path(cloud_app.__file__, run_name="__main__")
    assert run.call_args.args[0] == "app.api.cloud:app"


@pytest.fixture(autouse=True)
def config(monkeypatch):
    for key, value in {
        "APP_PASSWORD": PASSWORD, "APP_ORIGIN": ORIGIN,
        "DATABASE_URL": "postgresql://fake:fake@localhost/fake",
        "NYLAS_WEBHOOK_SECRET": "fake-webhook-secret", "NYLAS_GRANT_ID": "fake-grant",
        "EMAIL": "learner@example.com", "SECOND_SENDER_EMAIL": "", "OPENAI_API_KEY": "fake-key",
    }.items():
        monkeypatch.setenv(key, value)


def headers(**extra):
    auth = base64.b64encode(("learner:" + PASSWORD).encode()).decode()
    return {"authorization": "Basic " + auth, **extra}


def send(method, path, body=b"", supplied_headers=None):
    return asyncio.run(request(cloud_app.app, method, path, body, supplied_headers, port=8080))


def signed(body):
    return {"x-nylas-signature": hmac.new(b"fake-webhook-secret", body, hashlib.sha256).hexdigest()}


@pytest.mark.parametrize("path", ["/", "/knowledge", "/analyses", "/spam", "/api/search", "/delete/fake", "/docs"])
def test_every_non_public_route_requires_password(path):
    status, _, response_headers = send("GET", path)
    assert status == 401
    assert b"www-authenticate" in response_headers
    wrong = base64.b64encode(b"user:wrong").decode()
    assert send("GET", path, supplied_headers={"authorization": "Basic " + wrong})[0] == 401


@pytest.mark.parametrize("authorization", ["Basic @@@", "Bearer abc", "Basic /w==", "Basic dXNlcg=="])
def test_malformed_authentication_is_rejected(authorization):
    assert send("GET", "/", supplied_headers={"authorization": authorization})[0] == 401


def test_public_health_and_private_search_no_action_routes():
    assert send("GET", "/health")[0] == 200
    assert send("GET", "/healthz")[0] == 200
    status, page, response_headers = send("GET", "/", supplied_headers=headers())
    assert status == 200 and "Search saved emails" in page
    assert "Back to email review" not in page
    assert response_headers[b"cache-control"] == b"no-store"
    for path in ["/delete/fake", "/confirm/fake", "/classify/fake"]:
        assert send("POST", path, supplied_headers=headers())[0] == 404


def test_analyses_page_escapes_saved_summary():
    from app.email.repository import AnalysisView
    row = AnalysisView(email_id="fake", subject="<script>bad()</script>",
                       sender="learner@example.com", category="task", priority="normal",
                       summary="<b>fictional</b>", needs_reply=True)
    with patch.object(cloud_app, "get_engine", return_value="fake"), patch.object(
        cloud_app.EmailRepository, "list_analyses", return_value=[row]
    ):
        status, page, response_headers = send("GET", "/analyses", supplied_headers=headers())
    assert status == 200 and "&lt;script&gt;" in page and "<script>" not in page
    assert "&lt;b&gt;fictional&lt;/b&gt;" in page and "Needs reply" in page
    assert response_headers[b"cache-control"] == b"no-store"


def test_spam_page_is_read_only_and_escapes_email_subject():
    from app.email.repository import SpamView
    row = SpamView(email_id="fake", subject="<script>bad()</script>",
                   sender="learner@example.com", category="spam", confidence=0.85)
    with patch.object(cloud_app, "get_engine", return_value="fake"), patch.object(
        cloud_app.EmailRepository, "list_spam_analyses", return_value=[row]
    ):
        status, page, response_headers = send("GET", "/spam", supplied_headers=headers())
    assert status == 200 and "&lt;script&gt;" in page and "<script>" not in page
    assert "Model confidence 85%" in page and "Delete" not in page
    assert response_headers[b"cache-control"] == b"no-store"


def test_missing_or_short_password_fails_closed(monkeypatch):
    monkeypatch.setenv("APP_PASSWORD", "")
    assert send("GET", "/")[0] == 503
    with pytest.raises(ValueError, match="APP_PASSWORD"):
        cloud_app.validate_configuration()
    monkeypatch.setenv("APP_PASSWORD", "short")
    with pytest.raises(ValueError, match="16"):
        cloud_app.validate_configuration()


def test_hosted_database_requires_tls_and_startup_initializes(monkeypatch):
    monkeypatch.setenv("DATABASE_URL", "postgresql://fake:fake@pooler.example/postgres")
    with pytest.raises(ValueError, match="TLS"):
        cloud_app.validate_configuration()
    monkeypatch.setenv("DATABASE_URL", "postgresql://fake:fake@pooler.example/postgres?sslmode=require")
    cloud_app.validate_configuration()
    async def startup():
        async with cloud_app.lifespan(cloud_app.app):
            pass
    with patch.object(cloud_app, "initialize_database") as initialize:
        asyncio.run(startup())
        initialize.assert_called_once()


def test_cloud_forms_and_api_require_password_origin_and_csrf_and_escape_mail():
    body = urlencode({"csrf": cloud_app.csrf_token(), "question": "When?"}).encode()
    valid = headers(origin=ORIGIN, **{"content-type": "application/x-www-form-urlencoded"})
    dangerous = source().model_copy(update={"content": "<script>fictional()</script>"})
    with patch.object(cloud_app, "run_query", return_value=[dangerous]) as query:
        status, page, _ = send("POST", "/knowledge/search", body, valid)
        assert status == 200 and "&lt;script&gt;" in page and "<script>" not in page
        without_origin = {key: value for key, value in valid.items() if key != "origin"}
        assert send("POST", "/knowledge/search", body, without_origin)[0] == 200
        assert send("POST", "/knowledge/search", body, {**valid, "origin": "null"})[0] == 200
        assert send("POST", "/knowledge/search", body.replace(cloud_app.csrf_token().encode(), b"bad"), valid)[0] == 403
        assert query.call_count == 3
    valid = headers(origin=ORIGIN, **{"content-type": "application/json", "x-csrf-token": cloud_app.csrf_token()})
    with patch.object(cloud_app, "run_query", return_value=AskResponse(answer="At 14:00 [1].", sources=[source()])):
        status, result, _ = send("POST", "/api/ask", b'{"question":"When?"}', valid)
        assert status == 200 and json.loads(result)["sources"][0]["email_id"] == "meeting"
        assert send("POST", "/api/ask", b'{"question":"When?"}', {**valid, "origin": "https://bad.example"})[0] == 403
        assert send("POST", "/api/ask", b'{"question":"When?"}', {**valid, "x-csrf-token": "bad"})[0] == 403


def test_webhook_signed_and_durable_before_processing_without_basic_auth():
    body = event().model_dump_json(by_alias=True).encode()
    actions = []
    with patch.object(cloud_app, "capture", side_effect=lambda raw: actions.append("capture") or "key") as capture, patch.object(
        cloud_app, "process_capture", side_effect=lambda key: actions.append("process")
    ):
        assert send("POST", "/events", body)[0] == 401
        capture.assert_not_called()
        assert send("POST", "/events", body, signed(body))[0] == 200
        assert actions == ["capture", "process"]
        capture.assert_called_once_with(body)
        other = event(grant="other").model_dump_json(by_alias=True).encode()
        assert json.loads(send("POST", "/events", other, signed(other))[1])["status"] == "skipped"
        assert capture.call_count == 1


def test_webhook_accepts_configured_second_sender_only_from_same_grant(monkeypatch):
    monkeypatch.setenv("SECOND_SENDER_EMAIL", "second@example.com")
    second = event(message="second")
    second.data.object.senders[0].email = "second@example.com"
    raw = second.model_dump_json(by_alias=True).encode()
    with patch.object(cloud_app, "capture", return_value="key") as capture, patch.object(
        cloud_app, "process_capture"
    ):
        assert send("POST", "/events", raw, signed(raw))[0] == 200
        capture.assert_called_once_with(raw)
        second.data.object.grant_id = "another-grant"
        wrong_grant = second.model_dump_json(by_alias=True).encode()
        assert json.loads(send("POST", "/events", wrong_grant, signed(wrong_grant))[1])["status"] == "skipped"
        assert capture.call_count == 1


def test_storage_failure_returns_retryable_status_without_private_details():
    body = event().model_dump_json(by_alias=True).encode()
    with patch.object(cloud_app, "capture", side_effect=RuntimeError("private-db-password")), patch.object(
        cloud_app, "process_capture"
    ) as process:
        status, result, _ = send("POST", "/events", body, signed(body))
        assert status == 503 and "private-db" not in result
        process.assert_not_called()


def test_pgvector_capture_survives_failed_processing_then_retries_once(postgres):
    raw = event().model_dump_json(by_alias=True).encode()
    with patch.object(cloud_ingestion, "get_engine", return_value=postgres), patch.object(cloud_ingestion, "OpenAI") as factory:
        client = embedding_client()
        factory.return_value.__enter__.return_value = client
        key = cloud_ingestion.capture(raw)
        assert cloud_ingestion.capture(raw) == key
        client.embeddings.create.side_effect = RuntimeError("fictional-provider-failure")
        assert cloud_ingestion.process_capture(key) is False
        with Session(postgres) as db:
            assert db.get(WebhookInbox, key).payload == raw.decode()
            assert db.get(WebhookInbox, key).processed_at is None
        client.embeddings.create.side_effect = None
        client.responses.parse.side_effect = [
            SimpleNamespace(output_parsed=EmailClassification(
                category="meeting", priority="normal", summary="Meeting at 14:00.", needs_reply=True)),
            SimpleNamespace(output_parsed=Classification(category=EmailCategory.NOT_SPAM,
                                                          confidence=0.8)),
        ]
        assert cloud_ingestion.retry_pending() == {"processed": 1, "failed": 0}
        assert cloud_ingestion.process_capture(key) is True
        assert client.embeddings.create.call_count == 2
        assert client.responses.parse.call_count == 2
        with Session(postgres) as db:
            assert db.scalar(select(func.count()).select_from(WebhookInbox)) == 1
            assert db.get(WebhookInbox, key).processed_at is not None
            assert db.scalar(select(func.count()).select_from(EmailChunk)) == 1
            assert db.scalar(select(func.count()).select_from(EmailAnalysis)) == 1
            assert db.scalar(select(func.count()).select_from(SpamAnalysis)) == 1
            assert all(db.scalars(text("SELECT relrowsecurity FROM pg_class WHERE relname IN ('webhook_inbox','email_chunks','email_documents')")))
