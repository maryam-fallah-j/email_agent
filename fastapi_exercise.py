"""Small independent API for learning request validation and responses."""

from fastapi import FastAPI
from pydantic import BaseModel, Field

app = FastAPI(title="Email summary exercise")


class SampleEmail(BaseModel):
    subject: str = Field(min_length=1)
    body: str = Field(min_length=1)


class EmailSummary(BaseModel):
    subject: str
    word_count: int


@app.post("/summarize", response_model=EmailSummary)
def summarize(email: SampleEmail) -> EmailSummary:
    """Practice typed input and output without an LLM or a real inbox."""
    return EmailSummary(subject=email.subject, word_count=len(email.body.split()))
