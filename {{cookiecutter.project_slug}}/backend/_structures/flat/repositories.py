"""Data access: the only module that builds SQL queries."""

import uuid
from collections.abc import Iterable
from datetime import UTC, datetime

from sqlalchemy import ColumnElement
from sqlmodel import col, delete, func, or_, select, update
from sqlmodel.ext.asyncio.session import AsyncSession

from app.models import (
    Conversation,
    Document,
    DocumentChunk,
    DocumentStatus,
    Message,
    MessageRole,
    MessageStatus,
    RefreshToken,
    User,
    Workspace,
    WorkspaceInvite,
    WorkspaceMember,
)


class UserRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def get(self, user_id: uuid.UUID) -> User | None:
        return await self.session.get(User, user_id)

    async def get_by_email(self, email: str) -> User | None:
        result = await self.session.exec(select(User).where(User.email == email.lower()))
        return result.first()

    async def get_by_username(self, username: str) -> User | None:
        result = await self.session.exec(select(User).where(User.username == username.lower()))
        return result.first()

    async def get_by_login(self, login: str) -> User | None:
        """Look a user up by username *or* email."""
        login = login.lower()
        result = await self.session.exec(
            select(User).where(or_(User.username == login, User.email == login))
        )
        return result.first()

    async def list_page(self, limit: int, offset: int) -> tuple[list[User], int]:
        total = (await self.session.exec(select(func.count()).select_from(User))).one()
        rows = await self.session.exec(
            select(User).order_by(col(User.created_at)).limit(limit).offset(offset)
        )
        return list(rows.all()), total

    def add(self, user: User) -> User:
        self.session.add(user)
        return user


class RefreshTokenRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def get(self, jti: str) -> RefreshToken | None:
        return await self.session.get(RefreshToken, jti)

    def add(self, token: RefreshToken) -> RefreshToken:
        self.session.add(token)
        return token

    async def revoke_all_for_user(self, user_id: uuid.UUID) -> None:
        await self.session.exec(
            update(RefreshToken)
            .where(col(RefreshToken.user_id) == user_id, col(RefreshToken.revoked_at).is_(None))
            .values(revoked_at=datetime.now(UTC))
        )

    async def purge_expired(self) -> int:
        now = datetime.now(UTC)
        result = await self.session.exec(
            delete(RefreshToken).where(
                or_(col(RefreshToken.expires_at) < now, col(RefreshToken.revoked_at).is_not(None))
            )
        )
        return result.rowcount


class WorkspaceRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def get(self, workspace_id: uuid.UUID) -> Workspace | None:
        """The workspace, unless it was deleted."""
        result = await self.session.exec(
            select(Workspace).where(
                Workspace.id == workspace_id, col(Workspace.deleted_at).is_(None)
            )
        )
        return result.first()

    async def get_by_slug(self, slug: str) -> Workspace | None:
        result = await self.session.exec(
            select(Workspace).where(Workspace.slug == slug, col(Workspace.deleted_at).is_(None))
        )
        return result.first()

    async def get_personal(self, owner_id: uuid.UUID) -> Workspace | None:
        result = await self.session.exec(
            select(Workspace).where(
                Workspace.owner_id == owner_id, col(Workspace.is_personal).is_(True)
            )
        )
        return result.first()

    async def list_for_user(self, user_id: uuid.UUID) -> list[tuple[Workspace, str]]:
        """The workspaces `user_id` belongs to, with their role: personal first, then by name."""
        result = await self.session.exec(
            select(Workspace, WorkspaceMember.role)
            .join(WorkspaceMember, col(WorkspaceMember.workspace_id) == Workspace.id)
            .where(WorkspaceMember.user_id == user_id, col(Workspace.deleted_at).is_(None))
            .order_by(col(Workspace.is_personal).desc(), col(Workspace.name))
        )
        return list(result.all())

    async def deleted_before(self, cutoff: datetime) -> list[Workspace]:
        result = await self.session.exec(
            select(Workspace).where(col(Workspace.deleted_at) < cutoff)
        )
        return list(result.all())

    def add(self, workspace: Workspace) -> Workspace:
        self.session.add(workspace)
        return workspace

    async def delete(self, workspace: Workspace) -> None:
        """Hard delete: members, invites and documents go with it (ON DELETE CASCADE)."""
        await self.session.delete(workspace)


class WorkspaceMemberRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def get(self, workspace_id: uuid.UUID, user_id: uuid.UUID) -> WorkspaceMember | None:
        return await self.session.get(WorkspaceMember, (workspace_id, user_id))

    async def list_with_users(self, workspace_id: uuid.UUID) -> list[tuple[WorkspaceMember, User]]:
        result = await self.session.exec(
            select(WorkspaceMember, User)
            .join(User, col(User.id) == WorkspaceMember.user_id)
            .where(WorkspaceMember.workspace_id == workspace_id)
            .order_by(col(WorkspaceMember.created_at))
        )
        return list(result.all())

    def add(self, member: WorkspaceMember) -> WorkspaceMember:
        self.session.add(member)
        return member

    async def delete(self, member: WorkspaceMember) -> None:
        await self.session.delete(member)


class WorkspaceInviteRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def get_by_token_hash(self, token_hash: str) -> WorkspaceInvite | None:
        result = await self.session.exec(
            select(WorkspaceInvite).where(WorkspaceInvite.token_hash == token_hash)
        )
        return result.first()

    async def get_in_workspace(
        self, workspace_id: uuid.UUID, invite_id: uuid.UUID
    ) -> WorkspaceInvite | None:
        result = await self.session.exec(
            select(WorkspaceInvite).where(
                WorkspaceInvite.id == invite_id, WorkspaceInvite.workspace_id == workspace_id
            )
        )
        return result.first()

    async def list_pending(self, workspace_id: uuid.UUID, now: datetime) -> list[WorkspaceInvite]:
        result = await self.session.exec(
            select(WorkspaceInvite)
            .where(
                WorkspaceInvite.workspace_id == workspace_id,
                col(WorkspaceInvite.accepted_at).is_(None),
                col(WorkspaceInvite.expires_at) > now,
            )
            .order_by(col(WorkspaceInvite.created_at).desc())
        )
        return list(result.all())

    async def delete_pending_for_email(self, workspace_id: uuid.UUID, email: str) -> None:
        """Drop earlier unanswered invites, so only the newest link works."""
        await self.session.exec(
            delete(WorkspaceInvite).where(
                col(WorkspaceInvite.workspace_id) == workspace_id,
                col(WorkspaceInvite.email) == email,
                col(WorkspaceInvite.accepted_at).is_(None),
            )
        )

    def add(self, invite: WorkspaceInvite) -> WorkspaceInvite:
        self.session.add(invite)
        return invite

    async def delete(self, invite: WorkspaceInvite) -> None:
        await self.session.delete(invite)


# Statuses an ingest task may (re)start from: a retry finds its own `processing`.
INGESTIBLE = (DocumentStatus.QUEUED, DocumentStatus.PROCESSING)


class DocumentRepository:
    """Every query here skips soft-deleted documents unless its name says otherwise."""

    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def get(self, document_id: uuid.UUID) -> Document | None:
        result = await self.session.exec(
            select(Document).where(Document.id == document_id, col(Document.deleted_at).is_(None))
        )
        return result.first()

    async def get_including_deleted(self, document_id: uuid.UUID) -> Document | None:
        return await self.session.get(Document, document_id)

    async def get_by_sha256(self, workspace_id: uuid.UUID, sha256: str) -> Document | None:
        result = await self.session.exec(
            select(Document).where(
                Document.workspace_id == workspace_id,
                Document.sha256 == sha256,
                col(Document.deleted_at).is_(None),
            )
        )
        return result.first()

    async def list_for_workspace(
        self, workspace_id: uuid.UUID, status: str | None = None
    ) -> list[Document]:
        """Newest first."""
        query = select(Document).where(
            Document.workspace_id == workspace_id, col(Document.deleted_at).is_(None)
        )
        if status:
            query = query.where(Document.status == status)
        result = await self.session.exec(query.order_by(col(Document.created_at).desc()))
        return list(result.all())

    async def lock(self, document_id: uuid.UUID) -> Document | None:
        """The document, row-locked until the transaction ends (None if gone or deleted)."""
        result = await self.session.exec(
            select(Document)
            .where(Document.id == document_id, col(Document.deleted_at).is_(None))
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        return result.first()

    async def claim(self, document_id: uuid.UUID) -> bool:
        """Mark a queued document `processing`. False if it isn't waiting to be ingested."""
        result = await self.session.exec(
            update(Document)
            .where(
                col(Document.id) == document_id,
                col(Document.status).in_(INGESTIBLE),
                col(Document.deleted_at).is_(None),
            )
            .values(status=DocumentStatus.PROCESSING, error=None)
        )
        return result.rowcount == 1

    async def fail(self, document_id: uuid.UUID, error: str) -> None:
        await self.session.exec(
            update(Document)
            .where(col(Document.id) == document_id, col(Document.deleted_at).is_(None))
            .values(status=DocumentStatus.FAILED, error=error)
        )

    async def soft_delete_in_workspace(self, workspace_id: uuid.UUID, now: datetime) -> None:
        await self.session.exec(
            update(Document)
            .where(col(Document.workspace_id) == workspace_id, col(Document.deleted_at).is_(None))
            .values(deleted_at=now)
        )

    async def fail_processing_before(self, cutoff: datetime, error: str) -> int:
        result = await self.session.exec(
            update(Document)
            .where(
                col(Document.status) == DocumentStatus.PROCESSING,
                col(Document.updated_at) < cutoff,
                col(Document.deleted_at).is_(None),
            )
            .values(status=DocumentStatus.FAILED, error=error)
        )
        return result.rowcount

    async def queued_before(self, cutoff: datetime) -> list[uuid.UUID]:
        result = await self.session.exec(
            select(Document.id).where(
                Document.status == DocumentStatus.QUEUED,
                col(Document.updated_at) < cutoff,
                col(Document.deleted_at).is_(None),
            )
        )
        return list(result.all())

    async def purgeable_including_deleted(
        self, deleted_before: datetime, abandoned_before: datetime
    ) -> list[Document]:
        """Deleted documents, and uploads that were started but never completed."""
        result = await self.session.exec(
            select(Document).where(
                or_(
                    col(Document.deleted_at) < deleted_before,
                    (col(Document.status) == DocumentStatus.PENDING_UPLOAD)
                    & (col(Document.created_at) < abandoned_before),
                )
            )
        )
        return list(result.all())

    async def existing_ids_including_deleted(self, ids: Iterable[uuid.UUID]) -> set[uuid.UUID]:
        wanted = list(ids)
        if not wanted:
            return set()
        result = await self.session.exec(select(Document.id).where(col(Document.id).in_(wanted)))
        return set(result.all())

    async def any_in_workspace_including_deleted(self, workspace_id: uuid.UUID) -> bool:
        result = await self.session.exec(
            select(Document.id).where(Document.workspace_id == workspace_id).limit(1)
        )
        return result.first() is not None

    def add(self, document: Document) -> Document:
        self.session.add(document)
        return document

    async def delete(self, document: Document) -> None:
        """Hard delete. Its chunks go with it (ON DELETE CASCADE)."""
        await self.session.delete(document)


class ChunkRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def replace_for_document(
        self, document_id: uuid.UUID, chunks: list[DocumentChunk]
    ) -> None:
        """Swap a document's chunks. Run it in the transaction that marks the document ready."""
        await self.session.exec(
            delete(DocumentChunk).where(col(DocumentChunk.document_id) == document_id)
        )
        self.session.add_all(chunks)

    async def list_page(
        self, document_id: uuid.UUID, *, limit: int, offset: int
    ) -> tuple[list[DocumentChunk], int]:
        condition = col(DocumentChunk.document_id) == document_id
        total = (
            await self.session.exec(
                select(func.count()).select_from(DocumentChunk).where(condition)
            )
        ).one()
        rows = await self.session.exec(
            select(DocumentChunk)
            .where(condition)
            .order_by(col(DocumentChunk.ordinal))
            .limit(limit)
            .offset(offset)
        )
        return list(rows.all()), total


class ConversationRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def get(self, conversation_id: uuid.UUID) -> Conversation | None:
        return await self.session.get(Conversation, conversation_id)

    async def get_for_user(
        self, conversation_id: uuid.UUID, user_id: uuid.UUID
    ) -> Conversation | None:
        """The conversation, only if `user_id` owns it."""
        result = await self.session.exec(
            select(Conversation).where(
                Conversation.id == conversation_id, Conversation.user_id == user_id
            )
        )
        return result.first()

    async def list_page(
        self,
        user_id: uuid.UUID,
        *,
        archived: bool,
        query: str | None,
        workspace_id: uuid.UUID | None = None,
        limit: int,
        offset: int,
    ) -> tuple[list[Conversation], int]:
        """A user's conversations: pinned first, then the most recently active."""
        archived_at = col(Conversation.archived_at)
        conditions: list[ColumnElement[bool]] = [
            col(Conversation.user_id) == user_id,
            archived_at.is_not(None) if archived else archived_at.is_(None),
        ]
        if query:
            conditions.append(col(Conversation.title).icontains(query, autoescape=True))
        if workspace_id:
            conditions.append(col(Conversation.workspace_id) == workspace_id)
        total = (
            await self.session.exec(
                select(func.count()).select_from(Conversation).where(*conditions)
            )
        ).one()
        rows = await self.session.exec(
            select(Conversation)
            .where(*conditions)
            .order_by(col(Conversation.pinned).desc(), col(Conversation.last_message_at).desc())
            .limit(limit)
            .offset(offset)
        )
        return list(rows.all()), total

    def add(self, conversation: Conversation) -> Conversation:
        self.session.add(conversation)
        return conversation

    async def delete(self, conversation: Conversation) -> None:
        await self.session.delete(conversation)

    async def detach_workspace(self, workspace_id: uuid.UUID) -> None:
        """Turn a deleted workspace's conversations into plain chats."""
        await self.session.exec(
            update(Conversation)
            .where(col(Conversation.workspace_id) == workspace_id)
            .values(workspace_id=None)
        )


class MessageRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def get(self, message_id: uuid.UUID) -> Message | None:
        return await self.session.get(Message, message_id)

    async def get_in_conversation(
        self, conversation_id: uuid.UUID, message_id: uuid.UUID
    ) -> Message | None:
        result = await self.session.exec(
            select(Message).where(
                Message.id == message_id, Message.conversation_id == conversation_id
            )
        )
        return result.first()

    async def list_for_conversation(self, conversation_id: uuid.UUID) -> list[Message]:
        """Every message, oldest first."""
        result = await self.session.exec(
            select(Message)
            .where(Message.conversation_id == conversation_id)
            .order_by(col(Message.created_at))
        )
        return list(result.all())

    async def recent_history(self, conversation_id: uuid.UUID, limit: int) -> list[Message]:
        """The last `limit` messages worth sending back to the model, newest first.

        Failed and empty replies are left out; a stopped reply keeps the text it got to.
        """
        result = await self.session.exec(
            select(Message)
            .where(
                Message.conversation_id == conversation_id,
                col(Message.role).in_([MessageRole.USER, MessageRole.ASSISTANT]),
                col(Message.status).in_([MessageStatus.COMPLETE, MessageStatus.CANCELLED]),
                Message.content != "",
            )
            .order_by(col(Message.created_at).desc())
            .limit(limit)
        )
        return list(result.all())

    async def first_messages(self, conversation_id: uuid.UUID, limit: int) -> list[Message]:
        """The opening complete messages, oldest first (what a title is written from)."""
        result = await self.session.exec(
            select(Message)
            .where(
                Message.conversation_id == conversation_id,
                Message.status == MessageStatus.COMPLETE,
            )
            .order_by(col(Message.created_at))
            .limit(limit)
        )
        return list(result.all())

    def add(self, message: Message) -> Message:
        self.session.add(message)
        return message

    async def fail_streaming_before(self, cutoff: datetime, error: str) -> int:
        """Mark replies still `streaming` that started before `cutoff` as failed."""
        result = await self.session.exec(
            update(Message)
            .where(col(Message.status) == MessageStatus.STREAMING, col(Message.created_at) < cutoff)
            .values(status=MessageStatus.ERROR, error=error)
        )
        return result.rowcount
