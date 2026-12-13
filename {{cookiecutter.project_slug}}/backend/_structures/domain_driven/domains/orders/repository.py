import uuid

from sqlmodel import col, func, select
from sqlmodel.ext.asyncio.session import AsyncSession

from app.domains.orders.models import Order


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
