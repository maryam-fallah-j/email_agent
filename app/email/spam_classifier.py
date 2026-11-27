"""Validate and classify a saved email event without changing the inbox."""

import argparse
import os
from enum import Enum
from pathlib import Path

from openai import OpenAI, OpenAIError
from pydantic import BaseModel, Field, ValidationError

from app.email.models import EmailObject, NylasWebhookEvent
from app.prompts import SPAM_CLASSIFICATION_PROMPT


class EmailCategory(str, Enum):
    SPAM = "spam"
    NOT_SPAM = "not_spam"


class Classification(BaseModel):
    category: EmailCategory
    confidence: float = Field(ge=0, le=1, allow_inf_nan=False)


def load_email(path: Path) -> EmailObject:
    event = NylasWebhookEvent.model_validate_json(path.read_bytes())
    if event.type != "message.created":
        raise ValueError("Only message.created events can enter this workflow.")
    return event.data.object


def is_from_me(email: EmailObject, own_address: str) -> bool:
    """Match one sender against one address; used by local deletion safeguards."""
    address = own_address.strip().casefold()
    return bool(address) and len(email.senders) == 1 and (
        email.senders[0].email.strip().casefold() == address
    )


def is_from_test_sender(email: EmailObject, first: str, second: str = "") -> bool:
    """Limit test processing to either configured sender within one inbox."""
    return is_from_me(email, first) or is_from_me(email, second)


def classify(email: EmailObject, client: OpenAI, model: str) -> Classification:
    if not any((email.subject, email.body, email.snippet)):
        raise ValueError("The event has no email content to classify.")
    response = client.responses.parse(
        model=model,
        input=[
            {"role": "system", "content": SPAM_CLASSIFICATION_PROMPT},
            {
                "role": "user",
                "content": email.model_dump_json(
                    include={"senders", "subject", "body", "snippet"}, by_alias=True
                ),
            },
        ],
        text_format=Classification,
        store=False,
    )
    if response.output_parsed is None:
        raise ValueError("The model did not return a classification; no action taken.")
    return response.output_parsed


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("event", type=Path, help="Path to a saved Nylas event JSON file")
    parser.add_argument(
        "--validate-only", action="store_true",
        help="Check the event locally without sending email content to OpenAI",
    )
    args = parser.parse_args()
    try:
        email = load_email(args.event)
    except (OSError, ValueError) as exc:
        # Pydantic errors may include private input values; do not print them.
        message = (
            "Saved event does not match the email schema."
            if isinstance(exc, ValidationError)
            else str(exc)
        )
        parser.exit(1, f"Could not load email: {message}\n")

    if args.validate_only:
        print("Valid message.created event: email fields parsed successfully.")
        return

    own_address = os.getenv("EMAIL", "")
    if not own_address.strip():
        parser.exit(1, "Set EMAIL in .env before running classification.\n")
    if not is_from_test_sender(email, own_address, os.getenv("SECOND_SENDER_EMAIL", "")):
        print("Skipped: sender does not match either test address. No OpenAI request made.")
        return
    if not os.getenv("OPENAI_API_KEY"):
        parser.exit(1, "Set OPENAI_API_KEY in .env before running classification.\n")
    try:
        with OpenAI() as client:
            result = classify(email, client, os.getenv("OPENAI_MODEL") or "gpt-6-astra")
    except OpenAIError:
        parser.exit(1, "OpenAI request failed. Check your API configuration and connection.\n")
    except ValidationError:
        parser.exit(1, "The model returned an invalid classification.\n")
    except ValueError as exc:
        parser.exit(1, f"Classification failed: {exc}\n")
    print(result.model_dump_json(indent=2))


if __name__ == "__main__":
    main()
