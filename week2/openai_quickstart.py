"""Make one simple text-generation request using the OpenAI Responses API."""

import os

from openai import OpenAI, OpenAIError


def main() -> None:
    if not os.getenv("OPENAI_API_KEY"):
        raise SystemExit("Set OPENAI_API_KEY in .env before running this example.")

    client = OpenAI()
    try:
        response = client.responses.create(
            model="gpt-6-astra",
            input="In one sentence, explain what an email webhook does.",
        )
    except OpenAIError as exc:
        raise SystemExit(f"The OpenAI API request failed: {exc}") from exc

    print(response.output_text)


if __name__ == "__main__":
    main()
