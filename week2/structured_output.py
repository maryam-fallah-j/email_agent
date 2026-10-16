"""Classify a sample email into a Pydantic-validated structure."""

from typing import Literal

from openai import OpenAI, OpenAIError
from pydantic import BaseModel, Field


class EmailClassification(BaseModel):
    category: Literal["meeting", "task", "information", "other"]
    priority: Literal["low", "normal", "high"]
    summary: str = Field(description="A brief summary of the email.")
    needs_reply: bool


SAMPLE_EMAIL = """Hi Sam,
Could you move tomorrow's project check-in from 10:00 to 14:00?
Please let me know. Thanks, Alex"""


def main() -> None:
    client = OpenAI()
    try:
        response = client.responses.parse(
            model="gpt-6-astra",
            input=[
                {
                    "role": "system",
                    "content": "Classify the sample email using the requested fields.",
                },
                {"role": "user", "content": SAMPLE_EMAIL},
            ],
            text_format=EmailClassification,
        )
    except OpenAIError as exc:
        raise SystemExit(f"The OpenAI API request failed: {exc}") from exc

    classification = response.output_parsed
    if classification is None:
        raise SystemExit("The model did not return a parsed email classification.")

    print(classification.model_dump_json(indent=2))


if __name__ == "__main__":
    main()
