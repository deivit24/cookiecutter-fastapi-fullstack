import uuid
from collections import Counter
from decimal import Decimal

from sqlmodel.ext.asyncio.session import AsyncSession

from app.core.exceptions import BadRequest, Conflict, NotFound
from app.core.schemas import Page
from app.domains.items.repository import ItemRepository
from app.domains.orders.models import Order, OrderLine, OrderStatus
from app.domains.orders.repository import OrderRepository
from app.domains.orders.schemas import OrderCreate, OrderRead
from app.domains.orders.tasks import send_order_confirmation
from app.domains.users.models import User

# Which status changes are allowed, and from where.
TRANSITIONS: dict[OrderStatus, set[OrderStatus]] = {
    OrderStatus.PENDING: {OrderStatus.PAID, OrderStatus.CANCELLED},
    OrderStatus.PAID: {OrderStatus.SHIPPED, OrderStatus.CANCELLED},
    OrderStatus.SHIPPED: set(),
    OrderStatus.CANCELLED: set(),
}


class OrderService:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session
        self.orders = OrderRepository(session)
        self.items = ItemRepository(session)

    async def create_order(self, user: User, data: OrderCreate) -> Order:
        quantities: Counter[uuid.UUID] = Counter()
        for line in data.lines:
            quantities[line.item_id] += line.quantity

        items = await self.items.get_many_for_update(list(quantities))
        order = Order(user_id=user.id)
        total = Decimal("0")
        for item_id, quantity in quantities.items():
            item = items.get(item_id)
            if item is None:
                raise NotFound(f"Item {item_id} not found")
            if item.stock < quantity:
                raise Conflict(f"Not enough stock for '{item.name}' ({item.stock} left)")
            item.stock -= quantity
            total += item.price * quantity
            order.lines.append(
                OrderLine(
                    item_id=item.id, item_name=item.name, unit_price=item.price, quantity=quantity
                )
            )
        order.total = total
        self.orders.add(order)
        await self.session.commit()

        send_order_confirmation.delay(
            user.email,
            user.username,
            str(order.id),
            str(order.total),
            [f"{line.quantity} x {line.item_name} @ {line.unit_price}" for line in order.lines],
        )
        return order

    async def list_orders(
        self, user: User, limit: int, offset: int, all_users: bool
    ) -> Page[OrderRead]:
        owner = None if (all_users and user.is_superuser) else user.id
        orders, total = await self.orders.list_page(limit, offset, user_id=owner)
        items = [OrderRead.model_validate(o) for o in orders]
        return Page(items=items, total=total, limit=limit, offset=offset)

    async def get_order(
        self, user: User, order_id: uuid.UUID, *, for_update: bool = False
    ) -> Order:
        order = await self.orders.get(order_id, for_update=for_update)
        # 404 (not 403) for other people's orders: don't reveal that they exist.
        if order is None or (order.user_id != user.id and not user.is_superuser):
            raise NotFound("Order not found")
        return order

    async def cancel_order(self, user: User, order_id: uuid.UUID) -> Order:
        order = await self.get_order(user, order_id, for_update=True)
        if order.status != OrderStatus.PENDING:
            raise BadRequest("Only pending orders can be cancelled")
        return await self._set_status(order, OrderStatus.CANCELLED)

    async def update_status(self, user: User, order_id: uuid.UUID, status: OrderStatus) -> Order:
        order = await self.get_order(user, order_id, for_update=True)
        return await self._set_status(order, status)

    async def _set_status(self, order: Order, status: OrderStatus) -> Order:
        if status not in TRANSITIONS[OrderStatus(order.status)]:
            raise BadRequest(f"Cannot change order from '{order.status}' to '{status}'")
        if status == OrderStatus.CANCELLED:
            await self._restock(order)
        order.status = status
        await self.session.commit()
        return order

    async def _restock(self, order: Order) -> None:
        ids = [line.item_id for line in order.lines if line.item_id is not None]
        items = await self.items.get_many_for_update(ids)
        for line in order.lines:
            if line.item_id in items:
                items[line.item_id].stock += line.quantity
