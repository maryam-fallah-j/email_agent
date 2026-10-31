"""Typed inputs, retrieved evidence, and grounded answers."""

from pydantic import BaseModel, ConfigDict, Field


class SearchRequest(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")
    question: str = Field(min_length=1, max_length=2000)
    limit: int = Field(default=5, ge=1, le=10)
    sender: str | None = Field(default=None, min_length=1, max_length=320)
    min_similarity: float = Field(default=0.3, ge=0, le=1, allow_inf_nan=False)


class Source(BaseModel):
    number: int
    chunk_id: int
    email_id: str
    subject: str | None
    sender: str
    content: str
    similarity: float


class GroundedAnswer(BaseModel):
    supported: bool
    answer: str
    cited_numbers: list[int]


class AskResponse(BaseModel):
    answer: str
    sources: list[Source] = Field(default_factory=list)
