import uuid
from datetime import datetime
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field

Temperature = Annotated[float, Field(ge=0, le=2)]


class ConversationCreate(BaseModel):
    workspace_id: uuid.UUID | None = None  # you must be a member; None = a plain chat
    model: str | None = Field(default=None, max_length=255)  # None = LLM_CHAT_MODEL
    system_prompt: str | None = Field(default=None, max_length=20_000)
    temperature: Temperature | None = None


class ConversationUpdate(BaseModel):
    """Only the fields that are sent change."""

    title: str | None = Field(default=None, max_length=255)
    workspace_id: uuid.UUID | None = None  # null detaches the conversation
    pinned: bool | None = None
    archived: bool | None = None
    model: str | None = Field(default=None, max_length=255)
    system_prompt: str | None = Field(default=None, max_length=20_000)
    temperature: Temperature | None = None


class ConversationRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    workspace_id: uuid.UUID | None
    title: str | None
    model: str
    system_prompt: str | None
    temperature: float | None
    pinned: bool
    archived_at: datetime | None
    created_at: datetime
    updated_at: datetime
    last_message_at: datetime


class Citation(BaseModel):
    """A passage a reply was given; `n` is the number it is cited by, as in [1]."""

    n: int
    chunk_id: uuid.UUID
    document_id: uuid.UUID
    filename: str
    page: int | None
    score: float


class MessageRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    role: str
    content: str
    status: str
    model: str | None
    prompt_tokens: int | None
    completion_tokens: int | None
    cost_usd: float | None
    latency_ms: int | None
    error: str | None
    citations: list[Citation] | None  # None: no retrieval ran for this reply
    created_at: datetime


class ConversationDetail(ConversationRead):
    messages: list[MessageRead]


class MessageCreate(BaseModel):
    content: str = Field(min_length=1, max_length=100_000)
    model: str | None = Field(default=None, max_length=255)  # None = the conversation's model
    # Search the conversation's workspace for context. Ignored without a workspace.
    use_kb: bool = True
