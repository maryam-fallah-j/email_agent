"""Offline workflow checks using fictional emails and mocked API calls."""

import asyncio
import hashlib
import hmac
import json
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from fastapi import BackgroundTasks, HTTPException
from pydantic import ValidationError
from starlette.requests import Request

from app.email import spam_classifier as spam_workflow
from app.api import local_webhook as webhook_receiver
from app.email.models import NylasWebhookEvent
from app.email.spam_classifier import Classification, classify, is_from_me, is_from_test_sender, load_email


SAMPLE = Path(__file__).resolve().parents[1] / "samples" / "sample_email.json"


class WorkflowTests(unittest.TestCase):
    def setUp(self):
        self.email = load_email(SAMPLE)

    def test_sender_filter(self):
        self.assertTrue(is_from_me(self.email, " Learner@Example.com "))
        self.assertFalse(is_from_me(self.email, "another@example.com"))
        self.assertFalse(is_from_me(self.email, ""))
        self.assertTrue(is_from_test_sender(self.email, "other@example.com", " LEARNER@example.com "))
        self.assertFalse(is_from_test_sender(self.email, "other@example.com", ""))
        multiple = self.email.model_copy(deep=True)
        multiple.senders.append(self.email.senders[0])
        self.assertFalse(is_from_test_sender(multiple, "learner@example.com", "other@example.com"))

    def test_missing_identity_rejected_but_empty_subject_allowed(self):
        payload = json.loads(SAMPLE.read_text())
        payload["data"]["object"]["subject"] = None
        NylasWebhookEvent.model_validate(payload)
        del payload["data"]["object"]["grant_id"]
        with self.assertRaises(ValidationError):
            NylasWebhookEvent.model_validate(payload)

    def test_confidence_and_category_validation(self):
        for confidence in [-0.1, 1.1, float("nan")]:
            with self.assertRaises(ValidationError):
                Classification(category="spam", confidence=confidence)
        with self.assertRaises(ValidationError):
            Classification(category="meeting", confidence=0.5)

    def test_classification_sends_content_without_account_identifiers(self):
        client = Mock()
        expected = Classification(category="spam", confidence=0.98)
        client.responses.parse.return_value = SimpleNamespace(output_parsed=expected)
        self.assertEqual(classify(self.email, client, "test-model"), expected)
        request = client.responses.parse.call_args.kwargs
        content = json.loads(request["input"][1]["content"])
        self.assertEqual(content["body"], self.email.body)
        self.assertNotIn("grant_id", content)
        self.assertNotIn("id", content)
        self.assertFalse(request["store"])

    def test_refusal_and_empty_email_do_not_produce_classification(self):
        client = Mock()
        client.responses.parse.return_value = SimpleNamespace(output_parsed=None)
        with self.assertRaises(ValueError):
            classify(self.email, client, "test-model")
        client.reset_mock()
        empty = self.email.model_copy(update={"subject": None, "body": None, "snippet": None})
        with self.assertRaises(ValueError):
            classify(empty, client, "test-model")
        client.responses.parse.assert_not_called()

    def test_other_sender_skipped_before_constructing_client(self):
        with patch.dict(os.environ, {"EMAIL": "someone-else@example.com"}), patch(
            "sys.argv", ["spam_workflow.py", str(SAMPLE)]
        ), patch.object(spam_workflow, "OpenAI") as client:
            spam_workflow.main()
            client.assert_not_called()

    def test_validate_only_never_constructs_client(self):
        with patch("sys.argv", ["spam_workflow.py", str(SAMPLE), "--validate-only"]), patch.object(
            spam_workflow, "OpenAI"
        ) as client:
            spam_workflow.main()
            client.assert_not_called()

    def test_receiver_checks_signature_then_schema_before_saving(self):
        async def send(body, signature):
            async def receive():
                return {"type": "http.request", "body": body, "more_body": False}
            request = Request({
                "type": "http", "method": "POST", "path": "/events",
                "headers": [(b"x-nylas-signature", signature.encode())],
            }, receive)
            return await webhook_receiver.receive_webhook(request, BackgroundTasks())

        secret = "fake-webhook-secret"
        def signature(body):
            return hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()

        with tempfile.TemporaryDirectory() as directory, patch.dict(
            os.environ, {"NYLAS_WEBHOOK_SECRET": secret}
        ), patch.object(webhook_receiver, "PROJECT_ROOT", Path(directory)):
            valid = SAMPLE.read_bytes()
            for body, signed, status in [(valid, "invalid", 401), (b"{}", signature(b"{}"), 400)]:
                with self.assertRaises(HTTPException) as error:
                    asyncio.run(send(body, signed))
                self.assertEqual(error.exception.status_code, status)
            self.assertFalse((Path(directory) / "requests").exists())
            result = asyncio.run(send(valid, signature(valid)))
            self.assertEqual(result["event_id"], "sample-event-spam")
            captures = list(Path(directory).glob("requests/events/*.json"))
            self.assertEqual(len(captures), 1)
            self.assertEqual(captures[0].read_bytes(), valid)


if __name__ == "__main__":
    unittest.main()
