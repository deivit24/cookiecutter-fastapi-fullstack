"""Database tables (SQLModel, table=True)."""

import uuid
from datetime import datetime
from decimal import Decimal
from enum import StrEnum
from typing import Any

from pgvector.sqlalchemy import HALFVEC, Vector
from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    Column,
    Computed,
    DateTime,
    Index,
    Numeric,
    SmallInteger,
    String,
    Text,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, TSVECTOR
from sqlmodel import Field, SQLModel

from app.core.config import settings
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


class WorkspaceRole(StrEnum):
    """Viewers read and chat, editors also upload and delete, admins and owners manage members."""

    VIEWER = "viewer"
    EDITOR = "editor"
    ADMIN = "admin"
    OWNER = "owner"

    @property
    def rank(self) -> int:
        return list(WorkspaceRole).index(self)


class Workspace(UUIDPrimaryKey, Timestamps, table=True):
    """A shared space with its own knowledge base. Every user also gets a personal one."""

    __tablename__ = "workspaces"
    __table_args__ = (
        Index(
            "uq_workspaces_personal_owner_id",
            "owner_id",
            unique=True,
            postgresql_where=text("is_personal"),
        ),
    )

    name: str = Field(max_length=100)
    slug: str = Field(max_length=120, unique=True)
    description: str | None = Field(default=None, max_length=1000)
    owner_id: uuid.UUID = Field(foreign_key="users.id", index=True, ondelete="CASCADE")
    # Created with the account; it can't be deleted. Its slug is "personal-<user id hex>".
    is_personal: bool = False
    default_model: str | None = Field(default=None, max_length=255)
    system_prompt: str | None = Field(default=None, sa_type=Text)
    deleted_at: datetime | None = Field(default=None, sa_type=DateTime(timezone=True))


class WorkspaceMember(SQLModel, table=True):
    __tablename__ = "workspace_members"

    workspace_id: uuid.UUID = Field(
        foreign_key="workspaces.id", primary_key=True, ondelete="CASCADE"
    )
    user_id: uuid.UUID = Field(
        foreign_key="users.id", primary_key=True, index=True, ondelete="CASCADE"
    )
    # A plain string (not a database enum), so adding a role needs no migration.
    role: str = Field(sa_type=String(16))
    created_at: datetime = Field(
        default_factory=utcnow, sa_type=DateTime(timezone=True), nullable=False
    )


class WorkspaceInvite(UUIDPrimaryKey, table=True):
    """An emailed invitation. Only a hash of its token is stored, like a password."""

    __tablename__ = "workspace_invites"

    workspace_id: uuid.UUID = Field(foreign_key="workspaces.id", index=True, ondelete="CASCADE")
    email: str = Field(max_length=255)
    role: str = Field(sa_type=String(16))
    token_hash: str = Field(max_length=64, unique=True)
    invited_by: uuid.UUID | None = Field(default=None, foreign_key="users.id", ondelete="SET NULL")
    expires_at: datetime = Field(sa_type=DateTime(timezone=True))
    accepted_at: datetime | None = Field(default=None, sa_type=DateTime(timezone=True))
    created_at: datetime = Field(
        default_factory=utcnow, sa_type=DateTime(timezone=True), nullable=False
    )


STORAGE_PREFIX = "documents/"

# pgvector indexes `vector` up to 2000 dimensions; past that, half precision up to 4000.
VECTOR_INDEX_LIMIT = 2000
USE_HALFVEC = settings.EMBEDDING_DIMENSIONS > VECTOR_INDEX_LIMIT
EMBEDDING_OPS = "halfvec_cosine_ops" if USE_HALFVEC else "vector_cosine_ops"
# The column type. Queries cast the query vector to it, so `<=>` matches the index's operator.
EMBEDDING_TYPE = (
    HALFVEC(settings.EMBEDDING_DIMENSIONS) if USE_HALFVEC else Vector(settings.EMBEDDING_DIMENSIONS)
)


class DocumentStatus(StrEnum):
    PENDING_UPLOAD = "pending_upload"  # row created, waiting for the browser's upload
    QUEUED = "queued"
    PROCESSING = "processing"
    READY = "ready"
    FAILED = "failed"


class Document(UUIDPrimaryKey, Timestamps, table=True):
    """An uploaded file in a workspace's knowledge base."""

    __tablename__ = "documents"
    __table_args__ = (
        Index("ix_documents_workspace_id_status", "workspace_id", "status"),
        # The same file once per workspace (deleted ones don't count).
        Index(
            "uq_documents_workspace_id_sha256",
            "workspace_id",
            "sha256",
            unique=True,
            postgresql_where=text("deleted_at IS NULL"),
        ),
    )

    workspace_id: uuid.UUID = Field(foreign_key="workspaces.id", ondelete="CASCADE")
    uploaded_by: uuid.UUID | None = Field(default=None, foreign_key="users.id", ondelete="SET NULL")
    filename: str = Field(max_length=255)
    content_type: str = Field(max_length=255)
    size_bytes: int = Field(sa_type=BigInteger)
    sha256: str = Field(max_length=64)
    storage_key: str = Field(max_length=512)  # the original; extracted text sits next to it
    status: str = Field(default=DocumentStatus.PENDING_UPLOAD, sa_type=String(16))
    error: str | None = Field(default=None, sa_type=Text)
    page_count: int | None = None
    token_count: int | None = None
    chunk_count: int = 0
    # What the chunks were embedded with, so a model change can find what to re-embed.
    embedding_model: str | None = Field(default=None, max_length=255)
    embedding_dimensions: int | None = None
    deleted_at: datetime | None = Field(default=None, sa_type=DateTime(timezone=True))


def original_key(workspace_id: uuid.UUID, document_id: uuid.UUID) -> str:
    """Where an upload is stored: documents/<workspace>/<document>/original."""
    return f"{STORAGE_PREFIX}{workspace_id}/{document_id}/original"


def extracted_key(document: Document) -> str:
    """The extracted Markdown, next to the original, so re-chunking needs no parsing."""
    return document.storage_key.rsplit("/", 1)[0] + "/extracted.md"


def document_id_from_key(key: str) -> uuid.UUID | None:
    """The document an object under STORAGE_PREFIX belongs to (for the orphan cleanup)."""
    parts = key.removeprefix(STORAGE_PREFIX).split("/")
    try:
        return uuid.UUID(parts[1]) if len(parts) >= 3 else None
    except ValueError:
        return None


class DocumentChunk(UUIDPrimaryKey, table=True):
    """One embedded piece of a document. Retrieval always filters on `workspace_id`."""

    __tablename__ = "document_chunks"
    __table_args__ = (
        Index(
            "ix_document_chunks_embedding",
            "embedding",
            postgresql_using="hnsw",
            postgresql_with={"m": 16, "ef_construction": 64},
            postgresql_ops={"embedding": EMBEDDING_OPS},
        ),
    )

    document_id: uuid.UUID = Field(foreign_key="documents.id", index=True, ondelete="CASCADE")
    workspace_id: uuid.UUID = Field(foreign_key="workspaces.id", index=True, ondelete="CASCADE")
    ordinal: int
    content: str = Field(sa_type=Text)
    token_count: int
    # Page numbers and heading path. The column is "metadata", a reserved name in SQLModel.
    meta: dict[str, Any] = Field(
        default_factory=dict, sa_column=Column("metadata", JSONB, nullable=False)
    )
    embedding: Any = Field(sa_type=EMBEDDING_TYPE, nullable=False)
    created_at: datetime = Field(
        default_factory=utcnow, sa_type=DateTime(timezone=True), nullable=False
    )


# Full-text search column for hybrid retrieval, filled by Postgres. It is not an ORM field, so
# inserts never send it; queries use `document_chunks_tsv`. Always present, so turning
# RAG_HYBRID_SEARCH on needs no migration.
document_chunks_tsv = Column(
    "content_tsv", TSVECTOR, Computed("to_tsvector('english', content)", persisted=True)
)
DocumentChunk.__table__.append_column(document_chunks_tsv)  # type: ignore[attr-defined]
Index("ix_document_chunks_content_tsv", document_chunks_tsv, postgresql_using="gin")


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
    """One chat thread, owned by one user. With a workspace, the user must stay a member."""

    __tablename__ = "conversations"
    __table_args__ = (
        Index(
            "ix_conversations_user_id_last_message_at",
            "user_id",
            text("last_message_at DESC"),
        ),
    )

    user_id: uuid.UUID = Field(foreign_key="users.id", ondelete="CASCADE")
    # None: a plain chat. With a workspace, replies may draw on its documents.
    workspace_id: uuid.UUID | None = Field(
        default=None, foreign_key="workspaces.id", index=True, ondelete="SET NULL"
    )
    title: str | None = Field(default=None, max_length=255)
    model: str = Field(max_length=255)
    system_prompt: str | None = Field(default=None, sa_type=Text)
    temperature: float | None = None
    pinned: bool = False
    archived_at: datetime | None = Field(default=None, sa_type=DateTime(timezone=True))
    last_message_at: datetime = Field(
        default_factory=utcnow, sa_type=DateTime(timezone=True), nullable=False
    )
    # Rolling summary of the oldest messages of a branch, written by chat.summarize_conversation
    # when the history stops fitting. It covers every message up to and including
    # `summary_upto_message_id` (no foreign key: messages already reference conversations),
    # and is only used while that message is on the branch being answered.
    summary: str | None = Field(default=None, sa_type=Text)
    summary_upto_message_id: uuid.UUID | None = None


class Message(UUIDPrimaryKey, table=True):
    """A user prompt or an assistant reply. Replies are inserted as `streaming`, then finished.

    Messages form a tree through `parent_id`: a reply's parent is its question, a question's
    parent is the reply it follows (None for the first one). Editing a question or
    regenerating a reply adds a sibling, and a branch is read by walking up from its leaf.
    """

    __tablename__ = "messages"
    __table_args__ = (
        Index("ix_messages_conversation_id_created_at", "conversation_id", "created_at"),
    )

    conversation_id: uuid.UUID = Field(foreign_key="conversations.id", ondelete="CASCADE")
    parent_id: uuid.UUID | None = Field(
        default=None, foreign_key="messages.id", index=True, ondelete="CASCADE"
    )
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
    # The passages a reply was given, numbered as cited in it: [{n, chunk_id, document_id,
    # filename, page, score}]. None: no retrieval ran; []: it ran and found nothing.
    citations: list[dict[str, Any]] | None = Field(
        default=None, sa_column=Column(JSONB, nullable=True)
    )
    # Why the knowledge base couldn't be searched for this reply (it was answered without it).
    retrieval_error: str | None = Field(default=None, sa_type=Text)
    created_at: datetime = Field(
        default_factory=utcnow, sa_type=DateTime(timezone=True), nullable=False
    )

    @property
    def in_history(self) -> bool:
        """Whether the model sees this message again: failed and empty replies are left out,
        a stopped reply keeps the text it got to."""
        return (
            self.role in (MessageRole.USER, MessageRole.ASSISTANT)
            and self.status in (MessageStatus.COMPLETE, MessageStatus.CANCELLED)
            and self.content != ""
        )


class MessageFeedback(Timestamps, table=True):
    """A thumbs up (+1) or down (-1) on a reply, with an optional comment. One per user."""

    __tablename__ = "message_feedback"
    __table_args__ = (CheckConstraint("rating IN (-1, 1)", name="ck_message_feedback_rating"),)

    message_id: uuid.UUID = Field(foreign_key="messages.id", primary_key=True, ondelete="CASCADE")
    user_id: uuid.UUID = Field(
        foreign_key="users.id", primary_key=True, index=True, ondelete="CASCADE"
    )
    rating: int = Field(sa_type=SmallInteger)
    comment: str | None = Field(default=None, sa_type=Text)
