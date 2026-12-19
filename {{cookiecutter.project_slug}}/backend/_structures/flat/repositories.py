"""Data access: the only module that builds SQL queries."""

import uuid
from datetime import UTC, datetime

from sqlalchemy import ColumnElement
from sqlmodel import col, delete, func, or_, select, update
from sqlmodel.ext.asyncio.session import AsyncSession

from app.models import Conversation, Message, MessageRole, MessageStatus, RefreshToken, User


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
