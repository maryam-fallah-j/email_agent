"""Typed Nylas email events shared by the receiver and workflows."""

from pydantic import BaseModel, Field


class EmailSender(BaseModel):
    email: str = Field(min_length=1)
    name: str | None = None


class EmailObject(BaseModel):
    id: str = Field(min_length=1)
    grant_id: str = Field(min_length=1)
    senders: list[EmailSender] = Field(alias="from", min_length=1)
    subject: str | None = None
    body: str | None = None
    snippet: str | None = None


class EmailEventData(BaseModel):
    object: EmailObject


class NylasWebhookEvent(BaseModel):
    id: str = Field(min_length=1)
    type: str = Field(min_length=1)
    data: EmailEventData
