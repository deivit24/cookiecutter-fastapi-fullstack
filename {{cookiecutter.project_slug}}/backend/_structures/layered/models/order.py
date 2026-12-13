import uuid
from decimal import Decimal
from enum import StrEnum

from sqlalchemy import String
from sqlmodel import Field, Relationship

from app.core.models import Timestamps, UUIDPrimaryKey


class OrderStatus(StrEnum):
    PENDING = "pending"
    PAID = "paid"
    SHIPPED = "shipped"
    CANCELLED = "cancelled"


class Order(UUIDPrimaryKey, Timestamps, table=True):
    __tablename__ = "orders"

    user_id: uuid.UUID = Field(foreign_key="users.id", index=True, ondelete="CASCADE")
    status: str = Field(default=OrderStatus.PENDING, sa_type=String(20), index=True)
    total: Decimal = Field(default=Decimal("0"), max_digits=12, decimal_places=2)

    lines: list["OrderLine"] = Relationship(
        back_populates="order",
        sa_relationship_kwargs={"lazy": "selectin", "cascade": "all, delete-orphan"},
    )


class OrderLine(UUIDPrimaryKey, table=True):
    __tablename__ = "order_lines"

    # Set through `order.lines.append(...)`, hence the None default.
    order_id: uuid.UUID | None = Field(
        default=None, foreign_key="orders.id", index=True, ondelete="CASCADE", nullable=False
    )
    item_id: uuid.UUID | None = Field(foreign_key="items.id", ondelete="SET NULL")
    # Snapshot of the item at order time: later edits to the item don't change history.
    item_name: str = Field(max_length=255)
    unit_price: Decimal = Field(max_digits=10, decimal_places=2)
    quantity: int

    order: Order | None = Relationship(back_populates="lines")
