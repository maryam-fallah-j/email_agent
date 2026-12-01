"""Week 4 checks: fictional mail and mocked OpenAI, plus opt-in real pgvector."""

import asyncio
import hashlib
import hmac
import json
import os
from types import SimpleNamespace
from unittest.mock import Mock, patch
from urllib.parse import urlencode

import pytest
from sqlalchemy import create_engine, func, select, text
from sqlalchemy.orm import Session

from app.knowledge import service as rag_service
from app.api import local_review as review_app
from app.api import local_webhook as webhook_receiver
from app.storage.database import EMBEDDING_DIMENSIONS, EmailAnalysis, EmailChunk, EmailDocument, SpamAnalysis, initialize_database
from app.email.spam_classifier import Classification, EmailCategory
from app.email.structured_output import EmailClassification
from app.email.models import NylasWebhookEvent
from app.email.repository import EmailRepository, create_embedding, passages
from app.knowledge.models import GroundedAnswer, SearchRequest, Source
from app.knowledge.service import NO_EVIDENCE, RagService
from tests.test_email_review import request


def event(message="meeting", body="The fictional team meeting starts at 14:00 in Berlin.", grant="fake-grant"):
    return NylasWebhookEvent.model_validate({
        "id": "fake-event-" + message, "type": "message.created",
        "data": {"object": {"id": message, "grant_id": grant,
                             "from": [{"email": "learner@example.com"}],
                             "subject": "Fictional " + message, "body": body}},
    })


def vector(axis=0):
    values = [0.0] * EMBEDDING_DIMENSIONS
    values[axis] = 1.0
    return values


def embedding_client(axis=0):
    client = Mock()
    client.embeddings.create.return_value = SimpleNamespace(data=[SimpleNamespace(embedding=vector(axis))])
    return client


def source(number=1):
    return Source(number=number, chunk_id=number, email_id="meeting", subject="Fictional meeting",
                  sender="learner@example.com", content="Meeting starts at 14:00.", similarity=0.9)


def service(sources=None, answer=None):
    repo, client = Mock(), Mock()
    repo.search.return_value = sources if sources is not None else [source()]
    client.responses.parse.return_value = SimpleNamespace(output_parsed=answer)
    return RagService(repo, client, "fake-grant", "fake-model")


def test_chunking_strips_markup_scripts_and_preserves_boundary_overlap():
    chunks = passages(event(body="<style>hidden</style><script>bad()</script><p>" + "a" * 4000 + "</p>"))
    assert len(chunks) == 3
    assert all("hidden" not in chunk and "bad()" not in chunk and "<p>" not in chunk for chunk in chunks)
    assert all(len(chunk) <= 2310 for chunk in chunks)
    original = "".join(chunk.split("\n", 1)[1][:1600] for chunk in chunks)
    assert original == "a" * 4000


@pytest.mark.parametrize("bad", [[], [float("nan")] * EMBEDDING_DIMENSIONS,
                                   [0.0] * EMBEDDING_DIMENSIONS, [1.0]])
def test_invalid_vectors_rejected(bad):
    client = embedding_client()
    client.embeddings.create.return_value.data[0].embedding = bad
    with pytest.raises(ValueError):
        create_embedding(client, "fictional email")


def test_grounded_answer_returns_exact_cited_passages_and_untrusted_context():
    rag = service([source(1), source(2)], GroundedAnswer(
        supported=True, answer="The meeting is at 14:00 [2].", cited_numbers=[2, 2],
    ))
    result = rag.ask(SearchRequest(question="When is the meeting?"))
    assert result.sources == [source(2)]
    kwargs = rag.client.responses.parse.call_args.kwargs
    assert kwargs["store"] is False
    assert "Meeting starts" not in kwargs["input"][0]["content"]
    assert "Meeting starts" in kwargs["input"][1]["content"]
    rag.repository.search.assert_called_once_with(SearchRequest(question="When is the meeting?"), "fake-grant", rag.client)


@pytest.mark.parametrize("answer,numbers", [("At noon [99]", [99]), ("At noon", [1]),
                                           ("At noon [1]", []), ("At noon [2]", [1])])
def test_fabricated_missing_or_inconsistent_citations_rejected(answer, numbers):
    rag = service(answer=GroundedAnswer(supported=True, answer=answer, cited_numbers=numbers))
    with pytest.raises(ValueError, match="citations"):
        rag.ask(SearchRequest(question="When?"))


def test_no_evidence_skips_generation_and_unsupported_answer_abstains():
    rag = service([])
    assert rag.ask(SearchRequest(question="Unknown?")).answer == NO_EVIDENCE
    rag.client.responses.parse.assert_not_called()
    rag = service(answer=GroundedAnswer(supported=False, answer="invented", cited_numbers=[99]))
    result = rag.ask(SearchRequest(question="Unsupported?"))
    assert result.answer == NO_EVIDENCE and result.sources == []


def test_model_refusal_fails_closed():
    with pytest.raises(ValueError):
        service(answer=None).ask(SearchRequest(question="When?"))


@pytest.mark.parametrize("fields", [{"question": " "}, {"question": "x", "limit": 11},
                                    {"question": "x", "min_similarity": float("nan")},
                                    {"question": "x", "grant_id": "other-account"}])
def test_query_validation(fields):
    with pytest.raises(ValueError):
        SearchRequest.model_validate(fields)


def test_indexing_preserves_current_test_sender_and_account_scope():
    with patch.dict(os.environ, {"DATABASE_URL": "fake", "NYLAS_GRANT_ID": "fake-grant",
                               "EMAIL": "learner@example.com", "SECOND_SENDER_EMAIL": "second@example.com"}), patch.object(
        rag_service, "EmailRepository"
    ) as repository, patch.object(rag_service, "get_engine"):
        assert rag_service.save_event(event(grant="other")) is None
        wrong_sender = event()
        wrong_sender.data.object.senders[0].email = "outsider@example.com"
        assert rag_service.save_event(wrong_sender) is None
        wrong_type = event()
        wrong_type.type = "message.updated"
        assert rag_service.save_event(wrong_type) is None
        repository.assert_not_called()
        rag_service.save_event(event())
        second = event(message="second")
        second.data.object.senders[0].email = "SECOND@EXAMPLE.COM"
        rag_service.save_event(second)
        assert repository.return_value.save.call_count == 2


def test_local_search_forms_escape_content_and_require_csrf():
    csrf = review_app.review_service.csrf_token
    payload = urlencode({"csrf": csrf, "question": "meeting?"}).encode()
    headers = {"origin": "http://127.0.0.1:8001", "content-type": "application/x-www-form-urlencoded"}
    with patch.object(review_app, "run_query", return_value=[source().model_copy(update={"content": "<script>bad()</script>"})]) as query:
        status, page, _ = asyncio.run(request(review_app.review_app, "POST", "/knowledge/search", payload, headers))
        assert status == 200 and "&lt;script&gt;" in page and "<script>" not in page
        status, _, _ = asyncio.run(request(review_app.review_app, "POST", "/knowledge/search", payload.replace(csrf.encode(), b"wrong"), headers))
        assert status == 403
        assert query.call_count == 1


def test_json_api_is_local_validated_and_protected():
    headers = {"origin": "http://127.0.0.1:8001", "content-type": "application/json",
               "x-csrf-token": review_app.review_service.csrf_token}
    with patch.object(review_app, "run_query", return_value=[source()]) as query:
        status, body, _ = asyncio.run(request(review_app.review_app, "POST", "/api/search", b'{"question":"meeting?"}', headers))
        assert status == 200 and json.loads(body)[0]["email_id"] == "meeting"
        status, _, _ = asyncio.run(request(review_app.review_app, "POST", "/api/search", b'{"question":"meeting?"}', {**headers, "origin": "https://bad.example"}))
        assert status == 403 and query.call_count == 1
        for path in ["/knowledge", "/api/search", "/api/ask"]:
            status, _, _ = asyncio.run(request(webhook_receiver.app, "POST", path, port=8000))
            assert status == 404


def test_storage_failure_retains_raw_capture_and_returns_retryable_status(tmp_path):
    body = event().model_dump_json(by_alias=True).encode()
    signature = hmac.new(b"fake-secret", body, hashlib.sha256).hexdigest()
    with patch.dict(os.environ, {"NYLAS_WEBHOOK_SECRET": "fake-secret"}), patch.object(
        webhook_receiver, "PROJECT_ROOT", tmp_path
    ), patch.object(webhook_receiver, "save_event", side_effect=RuntimeError("private-db-credential")):
        status, content, _ = asyncio.run(request(webhook_receiver.app, "POST", "/events", body, {"x-nylas-signature": signature}, port=8000))
        assert status == 503 and "private-db" not in content
        assert len(list(tmp_path.glob("requests/events/*.json"))) == 1


def test_unsigned_webhook_cannot_reach_database():
    with patch.dict(os.environ, {"NYLAS_WEBHOOK_SECRET": "fake-secret"}), patch.object(webhook_receiver, "save_event") as save:
        status, _, _ = asyncio.run(request(webhook_receiver.app, "POST", "/events", event().model_dump_json(by_alias=True).encode(), port=8000))
        assert status == 401
        save.assert_not_called()


def test_valid_webhook_stores_before_embedding_and_invalid_payload_is_rejected(tmp_path):
    payload = event().model_dump_json(by_alias=True).encode()
    actions = []
    headers = lambda body: {"x-nylas-signature": hmac.new(b"fake-secret", body, hashlib.sha256).hexdigest()}
    def save(typed_event):
        assert isinstance(typed_event, NylasWebhookEvent)
        assert list(tmp_path.glob("requests/events/*.json"))
        actions.append("save")
        return "fake-key"
    with patch.dict(os.environ, {"NYLAS_WEBHOOK_SECRET": "fake-secret", "EMAIL": "someone-else@example.com"}), patch.object(
        webhook_receiver, "PROJECT_ROOT", tmp_path
    ), patch.object(webhook_receiver, "save_event", side_effect=save), patch.object(
        webhook_receiver, "embed_saved", side_effect=lambda key: actions.append("embed")
    ):
        status, _, _ = asyncio.run(request(webhook_receiver.app, "POST", "/events", b"{}", headers(b"{}"), port=8000))
        assert status == 400 and actions == []
        status, _, _ = asyncio.run(request(webhook_receiver.app, "POST", "/events", payload, headers(payload), port=8000))
        assert status == 200 and actions == ["save", "embed"]


def test_backfill_counts_invalid_and_skipped_captures_without_leaking_content(tmp_path):
    (tmp_path / "fake.json").write_text(event().model_dump_json(by_alias=True))
    (tmp_path / "broken.json").write_text('{"private-content":"fictional"}')
    with patch.object(rag_service, "save_event", return_value=None), patch.object(rag_service, "OpenAI") as client:
        assert rag_service.backfill(tmp_path) == {"indexed": 0, "skipped": 1, "failed": 1}
        client.assert_not_called()


@pytest.fixture
def postgres():
    url = os.getenv("TEST_DATABASE_URL")
    if not url:
        pytest.skip("Set TEST_DATABASE_URL to an isolated PostgreSQL/pgvector test database.")
    # A fresh schema isolates tests even from other tables in the supplied database.
    import uuid
    schema = "test_rag_" + uuid.uuid4().hex
    engine = create_engine(url)
    with engine.begin() as db:
        db.execute(text("CREATE EXTENSION IF NOT EXISTS vector"))
        db.execute(text(f'CREATE SCHEMA "{schema}"'))
    isolated = create_engine(url, connect_args={"options": f"-csearch_path={schema},public"})
    initialize_database(isolated)
    try:
        yield isolated
    finally:
        isolated.dispose()
        with engine.begin() as db:
            db.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
        engine.dispose()


def test_pgvector_ingestion_deduplication_updates_and_recovery(postgres):
    repo, client = EmailRepository(postgres), embedding_client()
    original = event(body="<p>Fictional meeting at 14:00.</p>")
    key = repo.save(original)
    repo.embed_pending(key, client)
    repo.save(original)
    repo.embed_pending(key, client)
    assert client.embeddings.create.call_count == 1
    with Session(postgres) as db:
        assert db.scalar(select(func.count()).select_from(EmailDocument)) == 1
        stored = db.get(EmailDocument, key)
        assert NylasWebhookEvent.model_validate(stored.event) == original
    repo.save(event(body="The fictional meeting moved to 16:00."))
    client.embeddings.create.side_effect = RuntimeError("fake API failure")
    with pytest.raises(RuntimeError):
        repo.embed_pending(key, client)
    with Session(postgres) as db:
        chunks = db.scalars(select(EmailChunk)).all()
        assert len(chunks) == 1 and chunks[0].embedding is None and "16:00" in chunks[0].content
    client.embeddings.create.side_effect = None
    repo.embed_pending(key, client)
    assert repo.search(SearchRequest(question="When?"), "fake-grant", client)[0].email_id == "meeting"


def test_pgvector_structured_results_are_scoped_and_refresh_on_change(postgres):
    repo, client = EmailRepository(postgres), embedding_client()
    client.responses.parse.return_value = SimpleNamespace(output_parsed=EmailClassification(
        category="meeting", priority="normal", summary="Meeting at 14:00.", needs_reply=True))
    key = repo.save(event())
    repo.analyze_pending(key, client, "fake-model")
    repo.analyze_pending(key, client, "fake-model")
    assert client.responses.parse.call_count == 1
    assert len(repo.list_analyses("fake-grant", ["learner@example.com"])) == 1
    assert repo.list_analyses("other-grant", ["learner@example.com"]) == []
    assert repo.list_analyses("fake-grant", ["other@example.com"]) == []
    repo.save(event(body="The fictional meeting moved to 16:00."))
    assert repo.list_analyses("fake-grant", ["learner@example.com"]) == []
    repo.analyze_pending(key, client, "fake-model")
    assert client.responses.parse.call_count == 2
    with Session(postgres) as db:
        assert db.scalar(select(func.count()).select_from(EmailAnalysis)) == 1


def test_pgvector_spam_results_are_scoped_and_refresh_on_change(postgres):
    repo, client = EmailRepository(postgres), embedding_client()
    client.responses.parse.return_value = SimpleNamespace(output_parsed=Classification(
        category=EmailCategory.SPAM, confidence=0.9))
    key = repo.save(event())
    repo.classify_spam_pending(key, client, "fake-model")
    repo.classify_spam_pending(key, client, "fake-model")
    assert client.responses.parse.call_count == 1
    rows = repo.list_spam_analyses("fake-grant", ["learner@example.com"])
    assert len(rows) == 1 and rows[0].category == "spam"
    assert repo.list_spam_analyses("other-grant", ["learner@example.com"]) == []
    assert repo.list_spam_analyses("fake-grant", ["other@example.com"]) == []
    repo.save(event(body="The fictional meeting moved to 16:00."))
    assert repo.list_spam_analyses("fake-grant", ["learner@example.com"]) == []
    repo.classify_spam_pending(key, client, "fake-model")
    assert client.responses.parse.call_count == 2
    with Session(postgres) as db:
        assert db.scalar(select(func.count()).select_from(SpamAnalysis)) == 1


def test_pgvector_cosine_ranking_filters_scope_and_threshold(postgres):
    repo = EmailRepository(postgres)
    for message, axis, grant in [("meeting", 0, "fake-grant"), ("invoice", 1, "fake-grant"), ("private", 0, "other")]:
        key = repo.save(event(message, grant=grant))
        repo.embed_pending(key, embedding_client(axis))
    query = SearchRequest(question="meeting time", min_similarity=0)
    results = repo.search(query, "fake-grant", embedding_client())
    assert [s.email_id for s in results] == ["meeting", "invoice"]
    assert results[0].similarity == pytest.approx(1)
    assert [s.email_id for s in repo.search(query.model_copy(update={"min_similarity": 0.5}), "fake-grant", embedding_client())] == ["meeting"]
    assert repo.search(query.model_copy(update={"sender": "unknown@example.com"}), "fake-grant", embedding_client()) == []
    assert repo.search(query, "missing-grant", embedding_client()) == []


def test_pgvector_rag_end_to_end_with_citations(postgres):
    repo, client = EmailRepository(postgres), embedding_client()
    repo.embed_pending(repo.save(event()), client)
    client.responses.parse.return_value = SimpleNamespace(output_parsed=GroundedAnswer(
        supported=True, answer="The meeting starts at 14:00 in Berlin [1].", cited_numbers=[1],
    ))
    result = RagService(repo, client, "fake-grant", "fake-model").ask(SearchRequest(question="When and where is the meeting?"))
    assert result.sources[0].email_id == "meeting"
    assert "14:00" in result.sources[0].content and "[1]" in result.answer


def test_pgvector_concurrent_delivery_keeps_one_document_and_one_embedding(postgres):
    from concurrent.futures import ThreadPoolExecutor
    repo, client = EmailRepository(postgres), embedding_client()
    def ingest(_):
        repo.embed_pending(repo.save(event()), client)
    with ThreadPoolExecutor(max_workers=3) as pool:
        list(pool.map(ingest, range(3)))
    with Session(postgres) as db:
        assert db.scalar(select(func.count()).select_from(EmailDocument)) == 1
        assert db.scalar(select(func.count()).select_from(EmailChunk)) == 1
    assert client.embeddings.create.call_count == 1
