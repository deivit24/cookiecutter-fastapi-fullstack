"""Database tables (SQLModel, table=True)."""

import uuid
from datetime import datetime
from decimal import Decimal
from enum import StrEnum

from sqlalchemy import DateTime, Index, Numeric, String, Text, text
from sqlmodel import Field, SQLModel

from app.core.models import Timestamps, UUIDPrimaryKey, utcnow


class User(UUIDPrimaryKey, Timestamps, table=True):
    __tablename__ = "users"

    username: str = Field(max_length=32, unique=True, index=True)
    email: str = Field(max_length=255, unique=True, index=True)
    full_name: str | None = Field(default=None, max_length=255)
    hashed_password: str
    is_active: bool = True
    is_verified: bool = False
    is_superuser: bool = False


class RefreshToken(SQLModel, table=True):
    """One row per issued refresh token, so tokens can be rotated and revoked."""

    __tablename__ = "refresh_tokens"

    jti: str = Field(primary_key=True, max_length=64)
    user_id: uuid.UUID = Field(foreign_key="users.id", index=True, ondelete="CASCADE")
    expires_at: datetime = Field(sa_type=DateTime(timezone=True))
    revoked_at: datetime | None = Field(default=None, sa_type=DateTime(timezone=True))
    created_at: datetime = Field(default_factory=utcnow, sa_type=DateTime(timezone=True))


class MessageRole(StrEnum):
    SYSTEM = "system"
    USER = "user"
    ASSISTANT = "assistant"
    TOOL = "tool"


class MessageStatus(StrEnum):
    STREAMING = "streaming"
    COMPLETE = "complete"
    ERROR = "error"
    CANCELLED = "cancelled"


class Conversation(UUIDPrimaryKey, Timestamps, table=True):
    """One chat thread, owned by one user. Workspaces (and summaries) come in later phases."""

    __tablename__ = "conversations"
    __table_args__ = (
        Index(
            "ix_conversations_user_id_last_message_at",
            "user_id",
            text("last_message_at DESC"),
        ),
    )

    user_id: uuid.UUID = Field(foreign_key="users.id", ondelete="CASCADE")
    title: str | None = Field(default=None, max_length=255)
    model: str = Field(max_length=255)
    system_prompt: str | None = Field(default=None, sa_type=Text)
    temperature: float | None = None
    pinned: bool = False
    archived_at: datetime | None = Field(default=None, sa_type=DateTime(timezone=True))
    last_message_at: datetime = Field(
        default_factory=utcnow, sa_type=DateTime(timezone=True), nullable=False
    )


class Message(UUIDPrimaryKey, table=True):
    """A user prompt or an assistant reply. Replies are inserted as `streaming`, then finished."""

    __tablename__ = "messages"
    __table_args__ = (
        Index("ix_messages_conversation_id_created_at", "conversation_id", "created_at"),
    )

    conversation_id: uuid.UUID = Field(foreign_key="conversations.id", ondelete="CASCADE")
    # Plain strings (not database enums), so adding a value needs no migration.
    role: str = Field(sa_type=String(16))
    content: str = Field(default="", sa_type=Text)
    status: str = Field(default=MessageStatus.COMPLETE, sa_type=String(16))
    model: str | None = Field(default=None, max_length=255)
    prompt_tokens: int | None = None
    completion_tokens: int | None = None
    cost_usd: Decimal | None = Field(default=None, sa_type=Numeric(12, 6))
    latency_ms: int | None = None
    error: str | None = Field(default=None, sa_type=Text)
    created_at: datetime = Field(
        default_factory=utcnow, sa_type=DateTime(timezone=True), nullable=False
    )
