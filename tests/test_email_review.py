"""Exercise public and local routes using fictional messages and mocked APIs."""

import asyncio
import hashlib
import hmac
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.parse import urlencode

from app.api import local_review as review_app
from app.inbox_review import workflow as review_service
from app.api import local_webhook as webhook_receiver
from app.email.models import NylasWebhookEvent
from exercises.fastapi_exercise import app as exercise_app
from app.inbox_review.workflow import ReviewError, ReviewService
from app.email.spam_classifier import Classification


SAMPLE = Path(__file__).resolve().parents[1] / "samples" / "sample_email.json"


async def request(app, method, path, body=b"", headers=None, port=8001):
    """Minimal ASGI client, avoiding an extra testing dependency."""
    messages = []
    received = False

    async def receive():
        nonlocal received
        if not received:
            received = True
            return {"type": "http.request", "body": body, "more_body": False}
        await asyncio.Event().wait()

    async def send(message):
        messages.append(message)

    scope = {
        "type": "http", "asgi": {"version": "3.0", "spec_version": "2.4"},
        "method": method, "scheme": "http", "path": path, "raw_path": path.encode(),
        "query_string": b"", "root_path": "", "http_version": "1.1",
        "server": ("127.0.0.1", port), "client": ("127.0.0.1", 12345),
        "headers": [(k.lower().encode(), v.encode()) for k, v in (
            {"host": f"127.0.0.1:{port}", **(headers or {})}
        ).items()],
    }
    await app(scope, receive, send)
    start = next(m for m in messages if m["type"] == "http.response.start")
    content = b"".join(m.get("body", b"") for m in messages if m["type"] == "http.response.body")
    return start["status"], content.decode(), dict(start["headers"])


class ReviewTests(unittest.TestCase):
    def setUp(self):
        self.environment = patch.dict(os.environ, {
            "EMAIL": "learner@example.com", "NYLAS_GRANT_ID": "sample-grant",
            "SECOND_SENDER_EMAIL": "",
            "NYLAS_API_KEY": "fake-key", "NYLAS_API_URI": "https://api.example.com",
            "NYLAS_WEBHOOK_SECRET": "fake-secret",
        })
        self.environment.start()
        self.addCleanup(self.environment.stop)
        self.service = ReviewService()
        self.event = NylasWebhookEvent.model_validate_json(SAMPLE.read_bytes())
        self.key, _ = self.service.add(self.event)
        self.local = patch.object(review_app, "review_service", self.service)
        self.public = patch.object(webhook_receiver, "review_service", self.service)
        self.local.start()
        self.public.start()
        self.addCleanup(self.local.stop)
        self.addCleanup(self.public.stop)

    def classified(self, category="spam"):
        with patch.object(review_service, "OpenAI"), patch.object(
            review_service, "classify", return_value=Classification(category=category, confidence=0.9)
        ):
            self.service.classify_record(self.key)

    def form(self, path, fields=None, origin="http://127.0.0.1:8001"):
        return asyncio.run(request(
            review_app.review_app, "POST", path,
            urlencode({"csrf": self.service.csrf_token, **(fields or {})}).encode(),
            {"origin": origin, "content-type": "application/x-www-form-urlencoded"},
        ))

    def test_local_page_escapes_email_html_and_public_port_has_no_review_routes(self):
        event = self.event.model_copy(deep=True)
        event.data.object.subject = '<script>alert("email")</script>'
        self.service.add(event)
        status, page, headers = asyncio.run(request(review_app.review_app, "GET", "/"))
        self.assertEqual(status, 200)
        self.assertIn("&lt;script&gt;", page)
        self.assertNotIn("<script>", page)
        self.assertEqual(headers[b"cache-control"], b"no-store")
        for path in ["/", f"/confirm/{self.key}", f"/delete/{self.key}"]:
            status, _, _ = asyncio.run(request(webhook_receiver.app, "GET", path, port=8000))
            self.assertEqual(status, 404)

    def test_confirmed_deletion_calls_nylas_once_and_replay_is_blocked(self):
        self.classified()
        status, page, _ = asyncio.run(request(review_app.review_app, "GET", f"/confirm/{self.key}"))
        self.assertEqual(status, 200)
        self.assertIn('name="approved"', page)
        token = self.service._confirmations[self.key]
        fields = {"confirmation": token, "approved": "yes"}
        with patch.object(review_service, "Client") as client:
            status, _, _ = self.form(f"/delete/{self.key}", fields)
            self.assertEqual(status, 303)
            client.return_value.messages.destroy.assert_called_once_with(
                identifier="sample-grant", message_id="sample-message-spam", overrides={"timeout": 20},
            )
            status, _, _ = self.form(f"/delete/{self.key}", fields)
            self.assertEqual(status, 409)
            self.assertEqual(client.return_value.messages.destroy.call_count, 1)
        self.assertEqual(self.service.get(self.key).status, "deleted")

    def test_approval_csrf_and_origin_are_required(self):
        self.classified()
        _, token = self.service.confirmation(self.key)
        fields = {"confirmation": token, "approved": "yes"}
        with patch.object(review_service, "Client") as client:
            for submitted, origin in [
                ({"confirmation": token}, "http://127.0.0.1:8001"),
                ({**fields, "csrf": "wrong"}, "http://127.0.0.1:8001"),
                (fields, "https://untrusted.example"),
                ({**fields, "confirmation": "wrong"}, "http://127.0.0.1:8001"),
            ]:
                status, _, _ = self.form(f"/delete/{self.key}", submitted, origin)
                self.assertEqual(status, 403)
            client.assert_not_called()

    def test_pending_not_spam_unknown_and_wrong_account_cannot_be_deleted(self):
        with patch.object(review_service, "Client") as client:
            for category in [None, "not_spam"]:
                if category:
                    self.classified(category)
                status, _, _ = self.form(f"/delete/{self.key}", {"approved": "yes"})
                self.assertEqual(status, 409)
            status, _, _ = self.form("/delete/unknown", {"approved": "yes"})
            self.assertEqual(status, 404)
            # A separately classified email from a different account remains blocked.
            event = self.event.model_copy(deep=True)
            event.data.object.grant_id = "different-account"
            key, _ = self.service.add(event)
            with patch.object(review_service, "OpenAI"), patch.object(
                review_service, "classify", return_value=Classification(category="spam", confidence=0.9)
            ):
                self.service.classify_record(key)
            with self.assertRaises(ReviewError) as error:
                self.service.confirmation(key)
            self.assertEqual(error.exception.status, 403)
            client.assert_not_called()

    def test_second_sender_can_be_classified_but_not_deleted(self):
        with patch.dict(os.environ, {"SECOND_SENDER_EMAIL": "second@example.com"}):
            event = self.event.model_copy(deep=True)
            event.data.object.id = "fictional-second-sender"
            event.data.object.senders[0].email = "second@example.com"
            key, pending = self.service.add(event)
            self.assertTrue(pending)
            with patch.object(review_service, "OpenAI"), patch.object(
                review_service, "classify", return_value=Classification(category="spam", confidence=0.9)
            ):
                self.service.classify_record(key)
            self.assertEqual(self.service.get(key).status, "classified")
            with self.assertRaises(ReviewError) as error:
                self.service.confirmation(key)
            self.assertEqual(error.exception.status, 403)

    def test_changed_content_invalidates_classification_and_confirmation(self):
        self.classified()
        _, token = self.service.confirmation(self.key)
        changed = self.event.model_copy(deep=True)
        changed.data.object.body = "A different fictional message."
        self.service.add(changed)
        self.assertEqual(self.service.get(self.key).status, "pending")
        with patch.object(review_service, "Client") as client:
            status, _, _ = self.form(f"/delete/{self.key}", {"confirmation": token, "approved": "yes"})
            self.assertEqual(status, 409)
            client.assert_not_called()

    def test_provider_failure_is_not_automatically_retried(self):
        self.classified()
        _, token = self.service.confirmation(self.key)
        with patch.object(review_service, "Client") as client:
            client.return_value.messages.destroy.side_effect = TimeoutError("fake provider error")
            status, page, _ = self.form(f"/delete/{self.key}", {"confirmation": token, "approved": "yes"})
            self.assertEqual(status, 502)
            self.assertIn("no automatic retry", page)
            self.assertNotIn("fake provider error", page)
            self.assertEqual(self.service.get(self.key).status, "deletion_unknown")
            self.form(f"/delete/{self.key}", {"confirmation": token, "approved": "yes"})
            client.return_value.messages.destroy.assert_called_once()

    def test_classification_failure_and_other_sender_never_enable_delete(self):
        with patch.object(review_service, "OpenAI", side_effect=RuntimeError("fake-secret")):
            self.service.classify_record(self.key)
        self.assertEqual(self.service.get(self.key).status, "error")
        self.assertNotIn("fake-secret", self.service.get(self.key).note)
        event = self.event.model_copy(deep=True)
        event.data.object.senders[0].email = "other@example.com"
        self.service.add(event)
        with patch.object(review_service, "OpenAI") as client:
            self.service.classify_record(self.key)
            client.assert_not_called()
        self.assertEqual(self.service.get(self.key).status, "skipped")

    def test_signed_webhook_classifies_after_save_and_deduplicates_retry(self):
        service = ReviewService()
        body = SAMPLE.read_bytes()
        signature = hmac.new(b"fake-secret", body, hashlib.sha256).hexdigest()
        with tempfile.TemporaryDirectory() as directory, patch.object(
            webhook_receiver, "PROJECT_ROOT", Path(directory)
        ), patch.object(webhook_receiver, "review_service", service), patch.object(
            review_service, "OpenAI"
        ), patch.object(review_service, "classify", return_value=Classification(category="spam", confidence=0.9)) as classifier:
            for _ in range(2):
                status, _, _ = asyncio.run(request(
                    webhook_receiver.app, "POST", "/events", body,
                    {"x-nylas-signature": signature}, port=8000,
                ))
                self.assertEqual(status, 200)
            classifier.assert_called_once()
            self.assertEqual(service.get(self.key).status, "classified")
            self.assertEqual(len(list(Path(directory).glob("requests/events/*.json"))), 2)

    def test_saved_captures_restore_without_paid_calls(self):
        with tempfile.TemporaryDirectory() as directory, patch.object(review_service, "OpenAI") as client:
            Path(directory, "valid.json").write_bytes(SAMPLE.read_bytes())
            Path(directory, "invalid.json").write_text("{}")
            service = ReviewService()
            self.assertEqual(service.restore(Path(directory)), 1)
            self.assertEqual(service.records()[0].status, "pending")
            client.assert_not_called()

    def test_exercise_accepts_typed_request_and_rejects_missing_body(self):
        for payload, expected_status in [
            ({"subject": "Check-in", "body": "Meet tomorrow at two"}, 200),
            ({"subject": "Check-in"}, 422),
        ]:
            status, content, _ = asyncio.run(request(
                exercise_app, "POST", "/summarize", json.dumps(payload).encode(),
                {"content-type": "application/json"}, port=8002,
            ))
            self.assertEqual(status, expected_status)
            if status == 200:
                self.assertEqual(json.loads(content)["word_count"], 4)


if __name__ == "__main__":
    unittest.main()
