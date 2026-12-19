"""Data access: the only module that builds SQL queries."""

import uuid
from datetime import UTC, datetime

from sqlmodel import col, delete, func, or_, select, update
from sqlmodel.ext.asyncio.session import AsyncSession

from app.models import RefreshToken, User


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
