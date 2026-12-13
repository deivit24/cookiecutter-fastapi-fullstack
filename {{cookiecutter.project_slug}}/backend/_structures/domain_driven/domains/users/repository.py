import uuid

from sqlmodel import col, func, or_, select
from sqlmodel.ext.asyncio.session import AsyncSession

from app.domains.users.models import User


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
