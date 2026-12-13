"""Database tables (SQLModel, table=True)."""

import uuid
from datetime import datetime
from decimal import Decimal
from enum import StrEnum

from sqlalchemy import DateTime, String
from sqlmodel import Field, Relationship, SQLModel

from app.core.models import Timestamps, UUIDPrimaryKey, utcnow


class User(UUIDPrimaryKey, Timestamps, table=True):
    __tablename__ = "users"

    username: str = Field(max_length=32, unique=True, index=True)
    email: str = Field(max_length=255, unique=True, index=True)
    full_name: str | None = Field(default=None, max_length=255)
    hashed_password: str
    is_active: bool = True
    is_verified: bool = False
    is_superuser: bool = False


class RefreshToken(SQLModel, table=True):
    """One row per issued refresh token, so tokens can be rotated and revoked."""

    __tablename__ = "refresh_tokens"

    jti: str = Field(primary_key=True, max_length=64)
    user_id: uuid.UUID = Field(foreign_key="users.id", index=True, ondelete="CASCADE")
    expires_at: datetime = Field(sa_type=DateTime(timezone=True))
    revoked_at: datetime | None = Field(default=None, sa_type=DateTime(timezone=True))
    created_at: datetime = Field(default_factory=utcnow, sa_type=DateTime(timezone=True))


class Item(UUIDPrimaryKey, Timestamps, table=True):
    __tablename__ = "items"

    name: str = Field(max_length=255, index=True)
    description: str | None = None
    price: Decimal = Field(max_digits=10, decimal_places=2)
    stock: int = 0
    image_key: str | None = Field(default=None, max_length=512)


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
