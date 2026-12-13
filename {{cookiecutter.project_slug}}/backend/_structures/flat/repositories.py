"""Data access: the only module that builds SQL queries."""

import uuid
from collections.abc import Sequence
from datetime import UTC, datetime

from sqlmodel import col, delete, func, or_, select, update
from sqlmodel.ext.asyncio.session import AsyncSession

from app.models import Item, Order, RefreshToken, User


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


class ItemRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def get(self, item_id: uuid.UUID) -> Item | None:
        return await self.session.get(Item, item_id)

    async def get_many_for_update(self, item_ids: Sequence[uuid.UUID]) -> dict[uuid.UUID, Item]:
        """Lock the rows so concurrent orders cannot oversell stock."""
        rows = await self.session.exec(
            select(Item).where(col(Item.id).in_(item_ids)).order_by(col(Item.id)).with_for_update()
        )
        return {item.id: item for item in rows.all()}

    async def list_page(
        self, limit: int, offset: int, search: str | None
    ) -> tuple[list[Item], int]:
        query = select(Item)
        if search:
            query = query.where(col(Item.name).ilike(f"%{search}%"))
        total = (await self.session.exec(select(func.count()).select_from(query.subquery()))).one()
        rows = await self.session.exec(query.order_by(col(Item.name)).limit(limit).offset(offset))
        return list(rows.all()), total

    async def get_by_name(self, name: str) -> Item | None:
        return (await self.session.exec(select(Item).where(Item.name == name))).first()

    def add(self, item: Item) -> Item:
        self.session.add(item)
        return item

    async def delete(self, item: Item) -> None:
        await self.session.delete(item)


class OrderRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def get(self, order_id: uuid.UUID, *, for_update: bool = False) -> Order | None:
        query = select(Order).where(Order.id == order_id)
        if for_update:
            query = query.with_for_update()
        return (await self.session.exec(query)).first()

    async def list_page(
        self, limit: int, offset: int, user_id: uuid.UUID | None = None
    ) -> tuple[list[Order], int]:
        query = select(Order)
        if user_id is not None:
            query = query.where(Order.user_id == user_id)
        total = (await self.session.exec(select(func.count()).select_from(query.subquery()))).one()
        rows = await self.session.exec(
            query.order_by(col(Order.created_at).desc()).limit(limit).offset(offset)
        )
        return list(rows.all()), total

    def add(self, order: Order) -> Order:
        self.session.add(order)
        return order
