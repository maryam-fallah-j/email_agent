"""Extract the four review fields from a typed email without inbox actions."""

from typing import Literal
from html.parser import HTMLParser

from pydantic import BaseModel, Field

from app.email.models import EmailObject
from app.prompts import EMAIL_ANALYSIS_PROMPT


class EmailText(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts = []
        self.hidden = 0

    def handle_starttag(self, tag, attrs):
        if tag in {"script", "style"}:
            self.hidden += 1
        if tag in {"br", "p", "div", "li", "tr"}:
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if tag in {"script", "style"}:
            self.hidden = max(0, self.hidden - 1)
        if tag in {"p", "div", "li", "tr"}:
            self.parts.append("\n")

    def handle_data(self, data):
        if not self.hidden:
            self.parts.append(data)


class EmailClassification(BaseModel):
    category: Literal["meeting", "task", "information", "other"]
    priority: Literal["low", "normal", "high"]
    summary: str = Field(description="A brief summary of the email.", min_length=1)
    needs_reply: bool


def analyze(email: EmailObject, client, model: str) -> EmailClassification:
    parser = EmailText()
    parser.feed(email.body or email.snippet or "")
    body = " ".join(" ".join(parser.parts).split())[:12000]
    subject = (email.subject or "")[:500]
    if not body and not subject:
        return EmailClassification(category="other", priority="normal",
                                   summary="No text available to summarize.", needs_reply=False)
    response = client.responses.parse(
        model=model, store=False, text_format=EmailClassification,
        input=[{"role": "system", "content": EMAIL_ANALYSIS_PROMPT},
               {"role": "user", "content": f"Subject: {subject}\nBody: {body}"}],
    )
    result = response.output_parsed
    if result is None:
        raise ValueError("The model did not return structured email fields.")
    return EmailClassification.model_validate(result)
