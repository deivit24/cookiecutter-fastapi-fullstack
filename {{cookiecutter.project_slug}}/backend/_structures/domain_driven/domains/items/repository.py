import uuid
from collections.abc import Sequence

from sqlmodel import col, func, select
from sqlmodel.ext.asyncio.session import AsyncSession

from app.domains.items.models import Item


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
