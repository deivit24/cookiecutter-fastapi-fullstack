"""Demo data for local development. Safe to run repeatedly."""

from decimal import Decimal

from sqlmodel.ext.asyncio.session import AsyncSession

from app.core.security import hash_password
from app.domains.items.models import Item
from app.domains.items.repository import ItemRepository
from app.domains.orders.repository import OrderRepository
from app.domains.orders.schemas import OrderCreate, OrderLineCreate
from app.domains.orders.service import OrderService
from app.domains.users.models import User
from app.domains.users.repository import UserRepository

DEMO_USERNAME = "demo"
DEMO_PASSWORD = "demo-password"

DEMO_ITEMS = [
    ("Mechanical Keyboard", "Hot-swappable, 75% layout.", "129.00", 25),
    ("Wireless Mouse", "Ergonomic, 70 hour battery.", "49.90", 40),
    ("USB-C Hub", "7-in-1 with HDMI and SD reader.", "39.00", 60),
    ("27-inch Monitor", "1440p IPS, 144 Hz.", "289.00", 10),
    ("Laptop Stand", "Aluminium, adjustable height.", "34.50", 35),
    ("Noise-cancelling Headphones", "Over-ear, 30 hour battery.", "199.00", 15),
]


async def seed_database(session: AsyncSession) -> None:
    users = UserRepository(session)
    items = ItemRepository(session)

    demo = await users.get_by_username(DEMO_USERNAME)
    if demo is None:
        demo = users.add(
            User(
                username=DEMO_USERNAME,
                email=f"{DEMO_USERNAME}@example.com",
                full_name="Demo User",
                hashed_password=hash_password(DEMO_PASSWORD),
                is_verified=True,
            )
        )

    created: list[Item] = []
    for name, description, price, stock in DEMO_ITEMS:
        if await items.get_by_name(name) is None:
            created.append(
                items.add(
                    Item(name=name, description=description, price=Decimal(price), stock=stock)
                )
            )
    await session.commit()

    _, demo_orders = await OrderRepository(session).list_page(1, 0, user_id=demo.id)
    if demo_orders == 0 and len(created) >= 2:
        order = OrderCreate(
            lines=[
                OrderLineCreate(item_id=created[0].id, quantity=1),
                OrderLineCreate(item_id=created[1].id, quantity=2),
            ]
        )
        await OrderService(session).create_order(demo, order)
