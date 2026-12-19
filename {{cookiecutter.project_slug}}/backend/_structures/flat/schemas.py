"""Request / response bodies (Pydantic)."""

import uuid
from datetime import datetime
from typing import Annotated, Literal

from pydantic import AfterValidator, BaseModel, ConfigDict, EmailStr, Field

Username = Annotated[
    str,
    Field(min_length=3, max_length=32, pattern=r"^[A-Za-z0-9_.-]+$"),
    AfterValidator(str.lower),
]
Password = Annotated[str, Field(min_length=8, max_length=128)]
Email = Annotated[EmailStr, AfterValidator(str.lower)]


class UserCreate(BaseModel):
    username: Username
    email: Email
    password: Password
    full_name: str | None = Field(default=None, max_length=255)


class UserRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    username: str
    email: str
    full_name: str | None
    is_active: bool
    is_verified: bool
    is_superuser: bool
    created_at: datetime


class UserUpdateMe(BaseModel):
    full_name: str | None = Field(default=None, max_length=255)


class UserAdminUpdate(BaseModel):
    full_name: str | None = Field(default=None, max_length=255)
    is_active: bool | None = None
    is_verified: bool | None = None
    is_superuser: bool | None = None


class PasswordChange(BaseModel):
    current_password: str
    new_password: Password


class TokenPair(BaseModel):
    access_token: str
    refresh_token: str
    token_type: str = "bearer"


class RefreshRequest(BaseModel):
    refresh_token: str


class TokenRequest(BaseModel):
    token: str


class EmailRequest(BaseModel):
    email: Email


class PasswordResetConfirm(BaseModel):
    token: str
    new_password: Password


class ModelList(BaseModel):
    default: str
    models: list[str]


class LLMCheck(BaseModel):
    ok: bool
    model: str
    latency_ms: int
    error: str | None = None


class LLMHealth(BaseModel):
    status: Literal["ok", "error"]
    mode: Literal["proxy", "direct"]
    chat: LLMCheck
    embedding: LLMCheck


Temperature = Annotated[float, Field(ge=0, le=2)]


class ConversationCreate(BaseModel):
    model: str | None = Field(default=None, max_length=255)  # None = LLM_CHAT_MODEL
    system_prompt: str | None = Field(default=None, max_length=20_000)
    temperature: Temperature | None = None


class ConversationUpdate(BaseModel):
    """Only the fields that are sent change."""

    title: str | None = Field(default=None, max_length=255)
    pinned: bool | None = None
    archived: bool | None = None
    model: str | None = Field(default=None, max_length=255)
    system_prompt: str | None = Field(default=None, max_length=20_000)
    temperature: Temperature | None = None


class ConversationRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    title: str | None
    model: str
    system_prompt: str | None
    temperature: float | None
    pinned: bool
    archived_at: datetime | None
    created_at: datetime
    updated_at: datetime
    last_message_at: datetime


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
    created_at: datetime


class ConversationDetail(ConversationRead):
    messages: list[MessageRead]


class MessageCreate(BaseModel):
    content: str = Field(min_length=1, max_length=100_000)
    model: str | None = Field(default=None, max_length=255)  # None = the conversation's model
